"""赛事 OB 专版独立模块契约测试（连续帧确认、30 秒切屏防抖、1 秒低频后台 OCR、sidecar 契约与轻量导入）。"""

import json
import subprocess
import sys
import threading
import unittest

from _bootstrap import CODE, ROOT, ensure_path

ensure_path(CODE)

import observer_mode


HEAVY_MODULES = ("cv2", "numpy", "rapidocr", "onnxruntime", "dxcam")


class _SyntheticFrame:
    """无重依赖纯合成帧 用于验证 1920x1080 基准 ROI 裁剪与坐标缩放"""

    def __init__(self, height: int, width: int, channels: int = 3, tag: str = "frame"):
        self.shape = (height, width, channels)
        self.tag = tag
        self.crops = []

    def __getitem__(self, key):
        ys, xs = key
        y0 = 0 if ys.start is None else ys.start
        y1 = self.shape[0] if ys.stop is None else ys.stop
        x0 = 0 if xs.start is None else xs.start
        x1 = self.shape[1] if xs.stop is None else xs.stop
        box = (x0, y0, x1, y1)
        self.crops.append(box)
        return _SyntheticCrop(box, self.tag)


class _SyntheticCrop:
    def __init__(self, box, tag):
        self.box = box
        self.tag = tag
        x0, y0, x1, y1 = box
        self.shape = (max(0, y1 - y0), max(0, x1 - x0), 3)


class ObserverModeTest(unittest.TestCase):
    def test_config_loading_and_roi_scaling(self):
        cfg_path = ROOT / "config" / "observer.json"
        self.assertTrue(cfg_path.is_file(), f"缺少配置文件 {cfg_path}")
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg = observer_mode.load_observer_config()
        self.assertEqual(cfg["base_resolution"], [1920, 1080])
        self.assertEqual(cfg["detection"]["debug_block_roi"], [0, 29, 288, 53])
        self.assertEqual(cfg["name_ocr"]["roi"], [0, 28, 420, 20])
        self.assertAlmostEqual(cfg["name_ocr"]["interval_seconds"], 1.0)
        self.assertAlmostEqual(cfg["name_ocr"]["fallback_min_score"], 0.85)
        self.assertAlmostEqual(cfg["session"]["alt_tab_debounce_seconds"], 30.0)
        self.assertEqual(cfg["session"]["end_screens"]["champion"]["roi"], [560, 330, 800, 330])
        self.assertEqual(cfg["session"]["end_screens"]["champion"]["anchor"], "top")
        self.assertEqual(cfg["session"]["end_screens"]["bottom_rank1"]["roi"], [870, 957, 180, 56])
        self.assertEqual(raw["detection"]["min_debug_keywords"], 2)

        # 1920x1080 原比例保持像素一致
        self.assertEqual(
            observer_mode.scale_roi((1080, 1920, 3), [0, 28, 420, 20], anchor=["top", "left"]),
            (0, 28, 420, 48),
        )
        # 2560x1440 按 4/3 倍等比换算
        self.assertEqual(
            observer_mode.scale_roi((1440, 2560, 3), [0, 28, 420, 20], anchor=["top", "left"]),
            (0, 37, 560, 64),
        )
        # 2560x1600 16:10 贴下边区域按高度偏移
        rank_box_16_10 = observer_mode.scale_roi((1600, 2560, 3), [870, 957, 180, 56], anchor="bottom")
        self.assertEqual(rank_box_16_10, (1160, 1436, 1400, 1511))

    def test_confirm_frames_and_reject_ordinary_spectating(self):
        self.assertTrue(observer_mode.is_observer_frame(["NAME: PlayerAlpha", "POS: 10 20 30"]))
        self.assertFalse(observer_mode.is_observer_frame(["NAME: PlayerAlpha"]))
        # 普通玩家成盒观战或小队淘汰必须严格拒录
        self.assertFalse(observer_mode.is_observer_frame(["NAME: PlayerAlpha", "POS: 10 20 30"], spectating=True))
        self.assertFalse(observer_mode.is_observer_frame(["NAME: PlayerAlpha", "POS: 10 20 30"], squad_out=True))

        sm = observer_mode.ObserverStateMachine({"detection": {"confirm_frames": 3}, "session": {"alt_tab_debounce_seconds": 30.0}})
        self.assertFalse(sm.is_recording)
        self.assertFalse(sm.should_bypass_personal_match())

        # 仅连续 2 帧后中断不得开录
        self.assertEqual(sm.update(1.0, is_ob=True).action, "none")
        self.assertEqual(sm.state, observer_mode.STATE_CONFIRMING)
        self.assertEqual(sm.update(1.3, is_ob=True).action, "none")
        self.assertEqual(sm.update(1.6, is_ob=False).action, "none")
        self.assertEqual(sm.state, observer_mode.STATE_IDLE)

        # 普通成盒观战即使传入 is_ob=True 也必须拒录并归零确认计数
        self.assertEqual(sm.update(2.0, is_ob=True, spectating=True).action, "none")
        self.assertEqual(sm.state, observer_mode.STATE_IDLE)
        self.assertEqual(sm.update(2.3, is_ob=True, squad_out=True).action, "none")
        self.assertEqual(sm.state, observer_mode.STATE_IDLE)

        # 连续 3 帧有效 OB 信号触发开录
        self.assertEqual(sm.update(3.0, is_ob=True).action, "none")
        self.assertEqual(sm.update(3.3, is_ob=True).action, "none")
        started = sm.update(3.6, is_ob=True)
        self.assertEqual(started.action, "start")
        self.assertEqual(sm.state, observer_mode.STATE_RECORDING)
        self.assertTrue(sm.is_recording)
        self.assertTrue(sm.should_bypass_personal_match())

    def test_debounce_30s_and_frameless_tick_and_end_screens(self):
        sm = observer_mode.ObserverStateMachine({"detection": {"confirm_frames": 2}, "session": {"alt_tab_debounce_seconds": 30.0}})
        sm.update(10.0, is_ob=True)
        self.assertEqual(sm.update(10.3, is_ob=True).action, "start")

        # 切屏丢失前台 29.9 秒内不断录 且通过无帧推进入口保持倒计时
        act_lost = sm.on_foreground_lost(20.0)
        self.assertEqual(act_lost.action, "continue")
        self.assertEqual(sm.state, observer_mode.STATE_DEBOUNCING)
        self.assertTrue(sm.is_recording)

        act_mid = sm.tick_without_frame(49.9)
        self.assertEqual(act_mid.action, "continue")
        self.assertEqual(sm.state, observer_mode.STATE_DEBOUNCING)
        self.assertAlmostEqual(act_mid.elapsed_debounce, 29.9, places=3)

        # 30 秒内切回 OB 画面恢复录制态
        act_back = sm.update(49.95, is_ob=True)
        self.assertEqual(act_back.action, "continue")
        self.assertEqual(act_back.reason, "debounce_recovered")
        self.assertEqual(sm.state, observer_mode.STATE_RECORDING)

        # 再次切屏满 30 秒通过 tick_without_frame 正常收尾
        sm.on_foreground_lost(60.0)
        self.assertEqual(sm.tick_without_frame(89.5).action, "continue")
        finished = sm.tick_without_frame(90.0)
        self.assertEqual(finished.action, "finish")
        self.assertEqual(finished.reason, "debounce_timeout")
        self.assertEqual(sm.state, observer_mode.STATE_IDLE)
        self.assertFalse(sm.is_recording)

        # 冠军 底部排名 #1 自定义房记分板 大厅立即触发正常收尾
        for reason in ("champion", "bottom_rank1", "custom_scoreboard", "lobby"):
            sm.update(100.0, is_ob=True)
            self.assertEqual(sm.update(100.3, is_ob=True).action, "start")
            end_act = sm.update(105.0, is_ob=False, end_reason=reason)
            self.assertEqual(end_act.action, "finish")
            self.assertEqual(end_act.reason, reason)
            self.assertEqual(sm.state, observer_mode.STATE_IDLE)

    def test_name_prefix_cleaning_and_fallback_ocr(self):
        cases = {
            "NAME: PlayerAlpha": "PlayerAlpha",
            "NAME：PlayerBeta": "PlayerBeta",
            "NAME PlayerGamma": "PlayerGamma",
            "NAME;PlayerDelta": "PlayerDelta",
            "NAME.PlayerEpsilon": "PlayerEpsilon",
            "NAME|PlayerZeta": "PlayerZeta",
            "NAMEPlayerSticky": "PlayerSticky",
            "name : 选手甲_01": "选手甲_01",
            "NAME: NAMELESS": "NAMELESS",
            "NAME:": None,
            "POS: 123.4": None,
            "": None,
        }
        for raw, expected in cases.items():
            self.assertEqual(observer_mode.clean_observer_name(raw), expected, raw)

        # 主路径低置信度 < 0.85 时触发 inv_2x 回退并采用高分结果
        modes_seen = []

        def fake_preprocess(piece, mode):
            modes_seen.append(mode)
            return (piece.tag, mode)

        def fake_ocr(item):
            _tag, mode = item
            if mode == "gray":
                return [("NAME: Blur", 0.62)]
            return [("NAME: ClearName", 0.94)]

        frame = _SyntheticFrame(1080, 1920)
        name, score = observer_mode.read_observer_name(frame, fake_ocr, preprocess_fn=fake_preprocess)
        self.assertEqual(modes_seen, ["gray", "inv_2x"])
        self.assertEqual(name, "ClearName")
        self.assertAlmostEqual(score, 0.94, places=3)
        self.assertEqual(frame.crops, [(0, 28, 420, 48)])

    def test_background_ocr_throttle_lock_free_and_interval_merge(self):
        clock_now = [0.0]
        ocr_calls = []
        lock_was_free = []
        entered_ocr = threading.Event()
        release_ocr = threading.Event()
        worker_ref = [None]

        results_by_tag = {
            "f0": ("PlayerAlpha", 0.95),
            "f1": ("PlayerAlpha", 0.92),
            "f2": (None, 0.30),
            "f3": ("PlayerAlpha", 0.91),
            "f4": ("PlayerBeta", 0.93),
        }

        def fake_reader(frame):
            # 在 OCR 推理期间尝试非阻塞获取 worker 锁 验证锁外执行
            acquired = worker_ref[0]._lock.acquire(blocking=False)
            lock_was_free.append(acquired)
            if acquired:
                worker_ref[0]._lock.release()
            ocr_calls.append(frame.tag)
            if frame.tag == "f0":
                entered_ocr.set()
                release_ocr.wait(2.0)
            return results_by_tag[frame.tag]

        worker = observer_mode.ObserverNameWorker(fake_reader, interval_seconds=1.0, clock=lambda: clock_now[0])
        worker_ref[0] = worker

        try:
            # t=0.0 接受第 1 帧并在后台线程执行 OCR 期间不持锁
            self.assertTrue(worker.submit(_SyntheticFrame(1080, 1920, tag="f0"), t=0.0))
            self.assertTrue(entered_ocr.wait(2.0), "后台 OCR 未启动")
            # 1 秒节流窗内新帧被节流丢弃
            clock_now[0] = 0.5
            self.assertFalse(worker.submit(_SyntheticFrame(1080, 1920, tag="f1"), t=0.5))
            release_ocr.set()
            self.assertTrue(worker.wait_idle(2.0))

            # t=1.0 同名合并到同一区间
            clock_now[0] = 1.0
            self.assertTrue(worker.submit(_SyntheticFrame(1080, 1920, tag="f1"), t=1.0))
            self.assertTrue(worker.wait_idle(2.0))

            # t=2.0 低置信空读不得打断正在持续的镜头区间
            clock_now[0] = 2.0
            self.assertTrue(worker.submit(_SyntheticFrame(1080, 1920, tag="f2"), t=2.0))
            self.assertTrue(worker.wait_idle(2.0))

            # t=3.0 回到同名继续合并为单区间
            clock_now[0] = 3.0
            self.assertTrue(worker.submit(_SyntheticFrame(1080, 1920, tag="f3"), t=3.0))
            self.assertTrue(worker.wait_idle(2.0))

            # t=4.0 切换新选手开启新区间
            clock_now[0] = 4.0
            self.assertTrue(worker.submit(_SyntheticFrame(1080, 1920, tag="f4"), t=4.0))
            self.assertTrue(worker.wait_idle(2.0))

            views = worker.close(end_t=6.5, timeout=2.0)
        finally:
            worker.close(timeout=2.0)

        self.assertEqual(ocr_calls, ["f0", "f1", "f2", "f3", "f4"])
        self.assertTrue(lock_was_free and all(lock_was_free), f"OCR 执行期间仍持有锁: {lock_was_free}")
        self.assertEqual(
            views,
            [
                {"from": 0.0, "to": 4.0, "name": "PlayerAlpha", "source": "camera_view"},
                {"from": 4.0, "to": 6.5, "name": "PlayerBeta", "source": "camera_view"},
            ],
        )

    def test_sidecar_contract_and_zero_pollution(self):
        import tempfile
        from pathlib import Path

        base = {
            "duration": 120.0,
            "account": {"label": "PersonalMain", "fp": "abcdef123456"},
            "match": {
                "map": "World's Edge",
                "account": {"label": "NestedPersonal", "fp": "999999"},
            },
            "events": [
                {"t": 10.0, "kind": "knock"},
                {"t": 12.0, "kind": "camera_view", "name": "PlayerAlpha"},
                {"t": 20.0, "kind": "assist_knock"},
                {"t": 50.0, "kind": "kill"},
                {"t": 115.0, "kind": "champion"},
            ],
        }
        views = [{"from": 0.0, "to": 60.0, "name": "PlayerAlpha", "source": "camera_view"}]
        meta = observer_mode.build_observer_sidecar(base, camera_views=views, end_reason="champion")

        self.assertIs(meta["observer"], True)
        self.assertEqual(meta["camera_views"], views)
        self.assertNotIn("account", meta)
        self.assertNotIn("account", meta["match"])
        self.assertEqual([e["kind"] for e in meta["events"]], ["knock", "assist_knock", "champion"])
        self.assertTrue(observer_mode.is_observer_meta(meta))
        self.assertTrue(observer_mode.is_observer_meta({"match": {"observer": True}}))
        self.assertTrue(observer_mode.should_skip_personal_match_attach(meta))
        self.assertFalse(observer_mode.is_observer_meta({"duration": 100.0}))
        self.assertFalse(observer_mode.should_skip_personal_match_attach({"observer": False}))

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            self.assertIsNone(observer_mode.read_observer_runtime_status(data_dir))
            payload = {"state": "recording", "current_player": "PlayerAlpha", "debounce_remaining": 0.0}
            observer_mode.write_observer_runtime_status(data_dir, payload)
            loaded = observer_mode.read_observer_runtime_status(data_dir)
            self.assertEqual(loaded, payload)
            observer_mode.write_observer_runtime_status(data_dir, None)
            self.assertIsNone(observer_mode.read_observer_runtime_status(data_dir))

    def test_edition_switch_and_lightweight_import(self):
        # 源码运行默认关闭 仅显式 env 或设置启用
        self.assertFalse(observer_mode.is_ob_edition_enabled(environ={}, frozen=False))
        self.assertTrue(observer_mode.is_ob_edition_enabled(environ={"EVO_OBSERVER_MODE": "1"}, frozen=False))
        self.assertTrue(observer_mode.is_ob_edition_enabled(environ={"EVO_OB_EDITION": "1"}, frozen=False))
        self.assertTrue(observer_mode.is_ob_edition_enabled(settings={"observer_mode_enabled": True}, environ={}, frozen=False))
        self.assertFalse(observer_mode.is_ob_edition_enabled(settings={"observer_mode_enabled": True}, environ={"EVO_OBSERVER_MODE": "0"}, frozen=False))
        # 冻结版默认开启 显式关闭后失效
        self.assertTrue(observer_mode.is_ob_edition_enabled(environ={}, frozen=True))
        self.assertFalse(observer_mode.is_ob_edition_enabled(environ={"EVO_OBSERVER_MODE": "0"}, frozen=True))
        self.assertTrue(observer_mode.is_ob_edition_enabled(settings={"observer_mode_enabled": False}, environ={"EVO_OBSERVER_MODE": "1"}, frozen=True))
        self.assertFalse(observer_mode.is_ob_edition_enabled(settings={"observer_mode_enabled": False}, environ={}, frozen=True))

        code = f"import sys, observer_mode; print(','.join(m for m in {HEAVY_MODULES!r} if m in sys.modules))"
        out = subprocess.run([sys.executable, "-c", code], cwd=CODE, capture_output=True, text=True, encoding="utf-8", check=True)
        loaded = [m for m in out.stdout.strip().split(",") if m]
        self.assertEqual(loaded, [], f"导入 observer_mode 不得带入重型库: {loaded}")


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ObserverModeTest)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
