"""赛事 OB 专版第 2 波契约测试 覆盖运行态节流 离线 MP4 回放 桌面窗口实机联测 面板路由与轻导入红线"""

from __future__ import annotations

import ast
import atexit
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from _bootstrap import CODE, ROOT, ensure_path

ensure_path(CODE, ROOT / "tests")

_TEST_DATA_DIR = tempfile.mkdtemp(prefix="evo-observer-testlab-")
os.environ["EVO_DATA_DIR"] = _TEST_DATA_DIR
atexit.register(shutil.rmtree, _TEST_DATA_DIR, True)

import game_window  # noqa: E402
import observer_mode  # noqa: E402
import observer_testlab  # noqa: E402
import panel_app  # noqa: E402
import paths  # noqa: E402
import storage  # noqa: E402

HEAVY_MODULES = ("cv2", "numpy", "rapidocr", "onnxruntime", "dxcam")


class _SynthFrame:
    """无重依赖纯合成帧"""

    def __init__(self, height: int = 1080, width: int = 1920, tag: str = "frame"):
        self.shape = (height, width, 3)
        self.tag = tag

    def __getitem__(self, key):
        ys, xs = key
        y0 = 0 if ys.start is None else ys.start
        y1 = self.shape[0] if ys.stop is None else ys.stop
        x0 = 0 if xs.start is None else xs.start
        x1 = self.shape[1] if xs.stop is None else xs.stop
        return _SynthCrop((x0, y0, x1, y1), self.tag)


class _SynthCrop:
    def __init__(self, box, tag):
        self.box = box
        self.tag = tag
        x0, y0, x1, y1 = box
        self.shape = (max(0, y1 - y0), max(0, x1 - x0), 3)


class _FakeRecorder:
    def __init__(self):
        self.observer_active = False
        self.starts = 0
        self.finishes = []

    def start_observer(self):
        self.starts += 1
        self.observer_active = True
        return True

    def watch_observer_knock(self, hud, frame, tick):
        del hud, frame, tick

    def poll_observer(self, tick):
        del tick

    def finish_observer(self, *, camera_views=None, end_reason=None):
        self.finishes.append((list(camera_views or []), end_reason))
        self.observer_active = False
        return True


def _top_level_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found


def _test_cfg() -> dict:
    return {
        "base_resolution": [1920, 1080],
        "detection": {
            "debug_block_roi": [0, 29, 288, 53],
            "anchor": ["top", "left"],
            "debug_keywords": ["NAME", "POS", "ANG", "VEL"],
            "min_debug_keywords": 2,
            "confirm_frames": 2,
            "require_not_spectating": False,
            "require_not_squad_out": False,
        },
        "name_ocr": {
            "roi": [0, 28, 420, 20],
            "anchor": ["top", "left"],
            "interval_seconds": 1.0,
            "fallback_min_score": 0.85,
            "min_score": 0.55,
        },
        "session": {
            "alt_tab_debounce_seconds": 30.0,
            "end_screens": {
                "champion": {
                    "enabled": True,
                    "roi": [560, 330, 800, 330],
                    "anchor": "top",
                    "keywords": ["CHAMPION", "冠軍", "冠军"],
                },
                "bottom_rank1": {"enabled": False},
                "custom_scoreboard": {"enabled": False},
                "lobby": {"enabled": True, "screens": ["lobby"]},
            },
        },
    }


def _fake_preprocess(piece, mode):
    return (piece.tag, piece.box, mode)


def _fake_ocr(item):
    tag, box, _mode = item
    if tag == "ob_alpha":
        if box == (0, 29, 288, 82):
            return [("NAME: PlayerAlpha", 0.96), ("POS: 12 34 56", 0.95)]
        if box == (0, 28, 420, 48):
            return [("NAME: PlayerAlpha", 0.96)]
    if tag == "ob_beta":
        if box == (0, 29, 288, 82):
            return [("NAME: PlayerBeta", 0.96), ("POS: 78 90 12", 0.95)]
        if box == (0, 28, 420, 48):
            return [("NAME: PlayerBeta", 0.96)]
    if tag == "champion" and box == (560, 330, 1360, 660):
        return [("TEAM ALPHA 是 冠軍", 0.97)]
    return []


class ObserverTestLabContractTest(unittest.TestCase):
    def test_1_runtime_status_sync_throttling(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            clock = [10.0]
            rec = _FakeRecorder()
            session = observer_mode.ObserverSession(
                cfg=_test_cfg(),
                data_dir=data_dir,
                clock=lambda: clock[0],
                preprocess_fn=_fake_preprocess,
            )

            writes: list[dict] = []
            orig_write = observer_mode.write_observer_runtime_status

            def spy_write(d, payload):
                writes.append(dict(payload) if isinstance(payload, dict) else {"cleared": True})
                return orig_write(d, payload)

            with patch.object(observer_mode, "write_observer_runtime_status", side_effect=spy_write):
                # 连续 2 帧确认开录：第 2 帧进入 recording 立即落盘 1 次
                session.process_frame(_SynthFrame(tag="ob_alpha"), 10.0, hud=None, ocr_fn=_fake_ocr, recording=rec)
                session.process_frame(_SynthFrame(tag="ob_alpha"), 10.3, hud=None, ocr_fn=_fake_ocr, recording=rec)
                self.assertEqual(len(writes), 1)
                self.assertTrue(session.worker.wait_idle(timeout=3.0))

                # current_player 从 None 变为 PlayerAlpha：即使间隔 <2s 也立即落盘
                clock[0] = 10.6
                session.process_frame(_SynthFrame(tag="ob_alpha"), 10.6, hud=None, ocr_fn=_fake_ocr, recording=rec)
                self.assertEqual(len(writes), 2)
                self.assertEqual(writes[-1]["current_player"], "PlayerAlpha")

                # 状态与选手未变、间隔 <2.0s：节流不重复写盘
                for tick in (10.9, 11.2, 11.5, 11.8, 12.1, 12.4):
                    clock[0] = tick
                    session.process_frame(_SynthFrame(tag="ob_alpha"), tick, hud=None, ocr_fn=_fake_ocr, recording=rec)
                self.assertEqual(len(writes), 2)

                # 间隔 >=2.0s（12.7 - 10.6 >= 2.0）：定期写盘 1 次
                clock[0] = 12.7
                session.process_frame(_SynthFrame(tag="ob_alpha"), 12.7, hud=None, ocr_fn=_fake_ocr, recording=rec)
                self.assertEqual(len(writes), 3)

                # 切屏失焦状态从 recording 变为 debouncing：即使 <2.0s 也立即落盘
                clock[0] = 13.0
                session.on_foreground_lost(13.0, rec)
                self.assertEqual(len(writes), 4)
                self.assertEqual(writes[-1]["state"], observer_mode.STATE_DEBOUNCING)

                # 防抖期间状态与选手未变、<2.0s 不重复写盘
                session.on_foreground_lost(13.3, rec)
                session.on_foreground_lost(13.6, rec)
                self.assertEqual(len(writes), 4)

                # 清理收尾
                session.force_finish(14.0, rec, reason="stop")

    def test_2_mp4_path_validation_replay_cancel_and_zero_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "evo_testlab.db"
            with closing(storage.connect(db_path)) as conn:
                self.assertEqual(storage.SCHEMA_VERSION, 12)
                before_matches = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]

            # 1) 严格路径校验：空值、NUL 字节、非法后缀、缺失文件、目录、路径穿越
            for bad in ("", "   ", "a\x00b.mp4", str(tmp_dir / "demo.mkv"), str(tmp_dir / "missing.mp4"), str(tmp_dir)):
                with self.assertRaises(ValueError, msg=f"应拒绝非法路径: {bad!r}"):
                    observer_testlab.validate_mp4_path(bad)
            sample_mp4 = tmp_dir / "match_ob.mp4"
            sample_mp4.write_bytes(b"fake-mp4")
            traversal = str(tmp_dir / "sub" / ".." / "match_ob.mp4")
            with self.assertRaises(ValueError):
                observer_testlab.validate_mp4_path(traversal)
            self.assertEqual(observer_testlab.validate_mp4_path(sample_mp4), sample_mp4.resolve())

            # 2) 后台锁外抽帧与回放，输出开录/防抖/收尾/camera_views 与可选测试 sidecar
            sequence = [
                "ob_alpha",  # t=0.0 confirming
                "ob_alpha",  # t=1.0 start -> recording + PlayerAlpha
                "ob_alpha",  # t=2.0 recording
                "desktop",   # t=3.0 debounce_start
                "desktop",   # t=4.0 debouncing
                "ob_beta",   # t=5.0 debounce_recovered + PlayerBeta
                "ob_beta",   # t=6.0 recording
                "champion",  # t=7.0 finish (champion)
            ]
            lock_free_checks = []
            runner: observer_testlab.Mp4ReplayRunner

            def fake_extractor(_mp4, out_dir, _step, _cancel, *, ffmpeg_path):
                del ffmpeg_path
                acquired = runner._lock.acquire(blocking=False)
                if acquired:
                    runner._lock.release()
                lock_free_checks.append(("extract", acquired))
                files = []
                for idx, tag in enumerate(sequence):
                    p = out_dir / f"frame_{idx:06d}.jpg"
                    p.write_text(tag, encoding="utf-8")
                    files.append(p)
                return files

            def fake_loader(path: Path):
                return _SynthFrame(tag=path.read_text(encoding="utf-8"))

            def lock_checking_ocr(item):
                acquired = runner._lock.acquire(blocking=False)
                if acquired:
                    runner._lock.release()
                lock_free_checks.append(("ocr", acquired))
                return _fake_ocr(item)

            rec_dir = tmp_dir / "recordings"
            runner = observer_testlab.Mp4ReplayRunner(
                data_dir=tmp_dir,
                ffmpeg_finder=lambda _d: "/fake/ffmpeg",
                frame_extractor=fake_extractor,
                frame_loader=fake_loader,
                ocr_factory=lambda: lock_checking_ocr,
                preprocess_fn=_fake_preprocess,
                cfg=_test_cfg(),
            )
            runner.start(sample_mp4, step_seconds=1.0, write_sidecar=True, recordings_dir=rec_dir)
            self.assertTrue(runner.wait(timeout=5.0))
            st = runner.status()
            self.assertEqual(st["status"], "done")
            self.assertTrue(lock_free_checks and all(ok for _, ok in lock_free_checks))

            res = st["result"]
            self.assertEqual(res["started_at_sec"], 1.0)
            self.assertEqual(res["debounce_hits"], 1)
            self.assertAlmostEqual(res["debounce_total_sec"], 2.0, places=2)
            self.assertEqual(res["end_reason"], "champion")
            self.assertEqual(res["ended_at_sec"], 7.0)
            self.assertEqual([v["name"] for v in res["camera_views"]], ["PlayerAlpha", "PlayerBeta"])
            self.assertEqual(res["event_count"], 1)
            self.assertEqual(res["events"][0]["kind"], "champion")

            # 可选测试 sidecar 仅含 observer=true JSON，绝不写 SQLite matches
            sidecar_path = Path(res["sidecar_path"])
            self.assertTrue(sidecar_path.is_file())
            sc_data = json.loads(sidecar_path.read_text(encoding="utf-8"))
            self.assertTrue(sc_data["observer"])
            self.assertTrue(sc_data["testlab"])
            self.assertNotIn("account", sc_data)

            with closing(storage.connect(db_path)) as conn:
                after_matches = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
                self.assertEqual(after_matches, before_matches)

            # 3) 取消中断
            gate = threading.Event()

            def blocking_extractor(_mp4, out_dir, _step, cancel_ev, *, ffmpeg_path):
                del ffmpeg_path
                gate.set()
                while not cancel_ev.is_set():
                    time.sleep(0.01)
                return []

            cancel_runner = observer_testlab.Mp4ReplayRunner(
                data_dir=tmp_dir,
                ffmpeg_finder=lambda _d: "/fake/ffmpeg",
                frame_extractor=blocking_extractor,
                frame_loader=fake_loader,
                ocr_factory=lambda: _fake_ocr,
                preprocess_fn=_fake_preprocess,
                cfg=_test_cfg(),
            )
            cancel_runner.start(sample_mp4, step_seconds=0.3)
            self.assertTrue(gate.wait(timeout=3.0))
            cancel_runner.cancel()
            self.assertTrue(cancel_runner.wait(timeout=5.0))
            self.assertEqual(cancel_runner.status()["status"], "cancelled")

    def test_3_window_enumeration_transient_binding_and_standard_isolation(self):
        # 1) 桌面窗口枚举过滤：排除自身 PID、最小化、不可见、无标题与极小浮窗
        my_pid = os.getpid()
        candidates = [
            {"hwnd": 101, "title": "Evo Panel", "pid": my_pid, "width": 1280, "height": 800, "visible": True, "minimized": False},
            {"hwnd": 102, "title": "Minimized Player", "pid": 4001, "width": 1920, "height": 1080, "visible": True, "minimized": True},
            {"hwnd": 103, "title": "Tiny Toast", "pid": 4002, "width": 180, "height": 90, "visible": True, "minimized": False},
            {"hwnd": 104, "title": "", "pid": 4003, "width": 1920, "height": 1080, "visible": True, "minimized": False},
            {"hwnd": 105, "title": "PotPlayer - ALGS_OB.mp4", "pid": 4004, "width": 1920, "height": 1080, "visible": True, "minimized": False},
            {"hwnd": 106, "title": "VLC Media Player", "pid": 4005, "width": 1280, "height": 720, "visible": True, "minimized": False},
        ]
        windows = observer_testlab.list_visible_windows(
            exclude_pid=my_pid,
            candidates=candidates,
            processes_fn=lambda: [(4004, "potplayermini64.exe"), (4005, "vlc.exe")],
        )
        self.assertEqual([w["hwnd"] for w in windows], [105, 106])
        self.assertEqual(windows[0]["process_name"], "potplayermini64.exe")

        # 2) 瞬态 observer_test_target.json 读写、失效 PID 自动清理与停止恢复默认
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            bound = observer_testlab.write_test_target(
                data_dir,
                hwnd=5555,
                pid=4004,
                title="PotPlayer - ALGS_OB.mp4",
                process_name="potplayermini64.exe",
                owner_pid=999999,
            )
            self.assertEqual(bound["hwnd"], 5555)
            target_file = observer_testlab.test_target_path(data_dir)
            self.assertTrue(target_file.is_file())

            # owner_pid 存活 + hwnd 有效 -> 可读
            loaded = observer_testlab.read_test_target(
                data_dir, pid_alive_fn=lambda p: p == 999999, hwnd_valid_fn=lambda h: h == 5555
            )
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["hwnd"], 5555)

            # owner_pid 已不存在 -> 自动忽略并清理文件
            stale = observer_testlab.read_test_target(
                data_dir, pid_alive_fn=lambda _p: False, hwnd_valid_fn=lambda _h: True
            )
            self.assertIsNone(stale)
            self.assertFalse(target_file.exists())

            # OB 关闭（普通版）即使文件存在也恒返回 None，常规 r5apex.exe 零变动
            observer_testlab.write_test_target(
                data_dir, hwnd=5555, pid=4004, title="PotPlayer", owner_pid=my_pid
            )
            self.assertIsNone(
                observer_testlab.get_active_test_target(
                    data_dir=data_dir,
                    settings={},
                    environ={},
                    frozen=False,
                    pid_alive_fn=lambda _p: True,
                    hwnd_valid_fn=lambda _h: True,
                )
            )
            active = observer_testlab.get_active_test_target(
                data_dir=data_dir,
                settings={},
                environ={"EVO_OBSERVER_MODE": "1"},
                frozen=False,
                pid_alive_fn=lambda _p: True,
                hwnd_valid_fn=lambda _h: True,
            )
            self.assertIsNotNone(active)
            self.assertEqual(active["hwnd"], 5555)

            # ScreenForegroundGate：测试态命中目标 hwnd，停止后回落常规 game_pid
            gate = game_window.ScreenForegroundGate(clock=lambda: 100.0)
            with (
                patch.object(game_window, "_observer_test_target", return_value=active),
                patch.object(game_window._user32, "GetForegroundWindow", return_value=5555),
            ):
                self.assertTrue(gate.check())

            observer_testlab.clear_test_target(data_dir)
            self.assertFalse(target_file.exists())
            with (
                patch.object(game_window, "_observer_test_target", return_value=None),
                patch.object(game_window, "game_pid", return_value=None) as mock_game_pid,
                patch.object(game_window._user32, "GetForegroundWindow", return_value=0),
            ):
                self.assertIsNone(gate.check())
                self.assertTrue(mock_game_pid.called)

    def test_4_panel_observer_routes_csrf_and_settings_rendering(self):
        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]

        # 模板静态红线：零 .innerHTML，接入 __evoPageSignal 与 __evoPageCleanup
        tpl_text = (paths.PANEL_DIR / "templates" / "_settings_observer.html").read_text(encoding="utf-8")
        self.assertNotIn(".innerHTML", tpl_text)
        self.assertIn("__evoPageSignal", tpl_text)
        self.assertIn("__evoPageCleanup", tpl_text)

        # ob_edition=False：/settings 不渲染测试台，/observer/status 拒绝
        with patch.dict(os.environ, {"EVO_OBSERVER_MODE": "0"}, clear=False):
            with client.get("/settings", base_url="http://127.0.0.1") as resp:
                self.assertEqual(resp.status_code, 200)
                html = resp.get_data(as_text=True)
                self.assertNotIn("observer-testlab-card", html)
                self.assertNotIn("赛事 OB 专版 · 测试台", html)
            with client.get("/observer/status", base_url="http://127.0.0.1") as resp:
                self.assertEqual(resp.status_code, 403)

        # ob_edition=True：/settings 渲染测试台，POST 缺 token 403，带 token 正常响应
        with patch.dict(os.environ, {"EVO_OBSERVER_MODE": "1"}, clear=False):
            with client.get("/settings", base_url="http://127.0.0.1") as resp:
                self.assertEqual(resp.status_code, 200)
                html = resp.get_data(as_text=True)
                self.assertIn("observer-testlab-card", html)
                self.assertIn("赛事 OB 专版 · 测试台", html)

            # CSRF 校验：不带 token 必须 403
            for ep in ("/observer/test/mp4/start", "/observer/test/mp4/cancel",
                       "/observer/test/window/start", "/observer/test/window/stop"):
                with client.post(ep, data={}, base_url="http://127.0.0.1") as resp:
                    self.assertEqual(resp.status_code, 403, f"{ep} 缺少 CSRF token 应返回 403")

            with client.get("/observer/status", base_url="http://127.0.0.1") as resp:
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertTrue(data["ok"])
                self.assertIn("mp4_job", data)

            with client.get("/observer/test/windows", base_url="http://127.0.0.1") as resp:
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertTrue(data["ok"])
                self.assertIsInstance(data["windows"], list)

            with client.post(
                "/observer/test/mp4/start",
                data={"token": token, "path": "invalid.txt"},
                base_url="http://127.0.0.1",
            ) as resp:
                self.assertEqual(resp.status_code, 400)
                self.assertFalse(resp.get_json()["ok"])

            with patch.object(observer_testlab, "is_hwnd_valid", return_value=True):
                with client.post(
                    "/observer/test/window/start",
                    data={"token": token, "hwnd": "7777", "pid": "8888", "title": "<script>alert(1)</script>"},
                    base_url="http://127.0.0.1",
                ) as resp:
                    self.assertEqual(resp.status_code, 200)
                    data = resp.get_json()
                    self.assertTrue(data["ok"])
                    self.assertEqual(data["target"]["hwnd"], 7777)

            with client.post(
                "/observer/test/window/stop",
                data={"token": token},
                base_url="http://127.0.0.1",
            ) as resp:
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.get_json()["ok"])
                self.assertIsNone(observer_testlab.read_test_target(paths.DATA_DIR))

            with client.post(
                "/observer/test/mp4/cancel",
                data={"token": token},
                base_url="http://127.0.0.1",
            ) as resp:
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.get_json()["ok"])

    def test_5_subprocess_lightweight_imports(self):
        # 静态检查顶层导入
        for mod_name in ("evo_app", "panel_app", "observer_mode", "observer_testlab", "panel_observer"):
            top = _top_level_imports(CODE / f"{mod_name}.py")
            bad = sorted(top.intersection(HEAVY_MODULES))
            self.assertEqual(bad, [], f"{mod_name}.py 顶层存在重型静态导入: {bad}")

        # 子进程实测运行期导入不加载 cv2/numpy/rapidocr/onnxruntime/dxcam
        mods = ("evo_app", "panel_app", "observer_mode", "observer_testlab", "panel_observer")
        if sys.platform != "win32":
            # Linux 沙盒缺少 pystray/webview（仅 evo_app 需要），其余 4 个模块均直接子进程实测
            mods = ("panel_app", "observer_mode", "observer_testlab", "panel_observer")
        import_stmt = ", ".join(mods)
        code = (
            f"import sys, {import_stmt}; "
            f"print(','.join(m for m in {HEAVY_MODULES!r} if m in sys.modules))"
        )
        out = subprocess.run(
            [sys.executable, "-c", code],
            cwd=CODE,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        loaded = [m for m in out.stdout.strip().split(",") if m]
        self.assertEqual(loaded, [], f"子进程导入 {import_stmt} 不得加载重型库: {loaded}")

    def test_6_default_ocr_fn_uses_create_engine_with_small_crop_params(self):
        # 延迟导入 ocr 保持测试文件顶层零重依赖 同时校验真实工厂名与小框参数
        import ocr

        sentinel = object()
        with patch.object(ocr, "create_engine", return_value=sentinel) as mock_create:
            engine = observer_testlab._default_ocr_fn()
        self.assertIs(engine, sentinel)
        mock_create.assert_called_once_with(ocr.SMALL_CROP_PARAMS)


def main() -> bool:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ObserverTestLabContractTest)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return result.wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
