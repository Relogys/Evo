"""赛事 OB 专版第 1 波集成契约测试 覆盖版本开关 采集旁路与切屏防抖 录屏契约 面板隔离与视图渲染"""

import ast
import atexit
from contextlib import closing
from datetime import datetime, timedelta
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from _bootstrap import CODE, ROOT, ensure_path, wait_until

ensure_path(CODE, ROOT / "tests")

_TEST_DATA_DIR = tempfile.mkdtemp(prefix="evo-observer-int-")
os.environ["EVO_DATA_DIR"] = _TEST_DATA_DIR
atexit.register(shutil.rmtree, _TEST_DATA_DIR, True)

import app_settings  # noqa: E402
import game_accounts  # noqa: E402
import highlights  # noqa: E402
import match_recording  # noqa: E402
import obs_control  # noqa: E402
import observer_mode  # noqa: E402
import panel_app  # noqa: E402
import panel_recordings  # noqa: E402
import paths  # noqa: E402
import platform_account  # noqa: E402
import recorder  # noqa: E402
import recording_accounts  # noqa: E402
import storage  # noqa: E402


HEAVY_MODULES = ("cv2", "numpy", "rapidocr", "onnxruntime", "dxcam")


class _SynthFrame:
    """无重依赖纯合成帧 用于驱动 ObserverSession 而不依赖 cv2 或真实截屏"""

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
    """记录 ObserverSession 调用的轻量录屏替身"""

    def __init__(self):
        self.starts = 0
        self.events = []
        self.polls = 0
        self.knocks = 0
        self.finishes = []
        self.observer_active = False

    def start_observer(self):
        self.starts += 1
        self.observer_active = True
        return True

    def mark_observer_event(self, kind, **extra):
        self.events.append((kind, extra))

    def watch_observer_knock(self, hud, frame, tick):
        del hud, frame, tick
        self.knocks += 1

    def poll_observer(self, tick):
        del tick
        self.polls += 1

    def finish_observer(self, *, camera_views=None, end_reason=None):
        self.finishes.append((list(camera_views or []), end_reason))
        self.observer_active = False
        return True


class _StubObsRecording:
    """替代真实 OBS 进程 用于验证 MatchRecorder 赛事 OB 会话豁免与参数传递"""

    def __init__(self, video_path: Path):
        self.video_path = video_path
        self.out_dir = video_path.parent.parent
        self.events = []
        self.finished_info = None
        self.aborted = False
        self.alive = True
        self.failed_reason = None

    def start(self, pid=None):
        del pid
        return True

    def mark(self, kind, **extra):
        self.events.append((kind, extra))

    def abort(self):
        self.aborted = True
        self.alive = False

    def finish(self, info=None):
        self.finished_info = dict(info or {})
        self.alive = False
        return self.video_path


class _StubObs:
    @staticmethod
    def running(_settings=None):
        return True

    @staticmethod
    def strategy(settings=None):
        return obs_control.strategy(settings)


class _StubEngine:
    @staticmethod
    def recover_leftovers(*_a, **_kw):
        return None


def _make_minimal_mp4(path: Path) -> None:
    """写入极简合法 ftyp 头 MP4 占位文件供桌面面板读取与渲染"""
    path.parent.mkdir(parents=True, exist_ok=True)
    ftyp = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41"
    path.write_bytes(ftyp + b"\x00" * 1024)


def _ident(platform: str, raw_id: str, persona: str):
    return platform_account.PlatformIdentity(
        platform=platform,
        identity_key=platform_account.hash_identity(platform, raw_id),
        persona_hint=persona,
        source="test",
    )


def _top_level_imports(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"))
    found = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found


class ObserverIntegrationTest(unittest.TestCase):
    def test_1_edition_switch_source_default_off_and_lightweight_imports(self):
        # 非冻结源码运行默认关闭 仅显式 env 或 setting 才开启
        self.assertFalse(observer_mode.is_ob_edition_enabled(settings={}, environ={}, frozen=False))
        self.assertTrue(observer_mode.is_ob_edition_enabled(settings={}, environ={"EVO_OBSERVER_MODE": "1"}, frozen=False))
        self.assertTrue(observer_mode.is_ob_edition_enabled(settings={}, environ={"EVO_OB_EDITION": "1"}, frozen=False))
        self.assertTrue(observer_mode.is_ob_edition_enabled(settings={"observer_mode_enabled": True}, environ={}, frozen=False))
        # 冻结版默认开启
        self.assertTrue(observer_mode.is_ob_edition_enabled(settings={}, environ={}, frozen=True))
        self.assertFalse(observer_mode.is_ob_edition_enabled(settings={"observer_mode_enabled": False}, environ={}, frozen=True))

        # 静态与运行期双重验证顶层轻量导入红线 不得拉入重型视觉/推理库
        for mod_name in ("observer_mode", "evo_app", "panel_app"):
            top = _top_level_imports(CODE / f"{mod_name}.py")
            bad = sorted(top.intersection(HEAVY_MODULES))
            self.assertEqual(bad, [], f"{mod_name}.py 顶层存在重型静态导入: {bad}")

        for mod_name in ("observer_mode", "panel_app"):
            code = f"import sys, {mod_name}; print(','.join(m for m in {HEAVY_MODULES!r} if m in sys.modules))"
            out = subprocess.run(
                [sys.executable, "-c", code],
                cwd=CODE,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            loaded = [m for m in out.stdout.strip().split(",") if m]
            self.assertEqual(loaded, [], f"导入 {mod_name} 不得带入重型库: {loaded}")

    def test_2_session_bypass_debounce_30s_and_zero_sqlite_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "evo_ob_test.db"
            with closing(storage.connect(db_path)) as conn:
                self.assertEqual(storage.SCHEMA_VERSION, 12)
                before_count = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]

            clock = [100.0]
            rec = _FakeRecorder()
            cfg = {
                "base_resolution": [1920, 1080],
                "detection": {
                    "debug_block_roi": [0, 29, 288, 53],
                    "anchor": ["top", "left"],
                    "keywords": ["NAME:", "POS:"],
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
                },
                "session": {
                    "alt_tab_debounce_seconds": 30.0,
                    "end_screens": {
                        "champion": {"enabled": True, "roi": [560, 330, 800, 330], "anchor": "top", "keywords": ["CHAMPION", "冠军"]},
                        "bottom_rank1": {"enabled": True, "roi": [870, 957, 180, 56], "anchor": "bottom", "keywords": ["#1", "第一名"]},
                        "custom_scoreboard": {"enabled": True, "roi": [520, 110, 880, 120], "anchor": "top", "keywords": ["比赛结果"]},
                    },
                },
            }

            def fake_preprocess(piece, mode):
                return (piece.tag, piece.box, mode)

            def fake_ocr(item):
                tag, box, _mode = item
                if tag == "ob_alpha":
                    if box == (0, 29, 288, 82):
                        return [("NAME: PlayerAlpha", 0.96), ("POS: 12 34 56", 0.95)]
                    if box == (0, 28, 420, 48):
                        return [("NAME: PlayerAlpha", 0.96)]
                if tag == "ob_beta":
                    if box == (0, 29, 288, 82):
                        return [("NAME: PlayerBeta", 0.96), ("POS: 12 34 56", 0.95)]
                    if box == (0, 28, 420, 48):
                        return [("NAME: PlayerBeta", 0.96)]
                if tag == "champion_end":
                    if box == (560, 330, 1360, 660):
                        return [("你是冠军 CHAMPION", 0.97)]
                return []

            session = observer_mode.ObserverSession(
                cfg=cfg,
                data_dir=tmp_dir,
                preprocess_fn=fake_preprocess,
                clock=lambda: clock[0],
            )
            try:
                # 连续 2 帧确认开录 确认期即早返回 期间不写入个人对局表
                bypass1 = session.process_frame(_SynthFrame(tag="ob_alpha"), 100.0, hud=None, ocr_fn=fake_ocr, recording=rec)
                self.assertTrue(bypass1)
                self.assertEqual(rec.starts, 0)

                clock[0] = 100.4
                bypass2 = session.process_frame(_SynthFrame(tag="ob_alpha"), 100.4, hud=None, ocr_fn=fake_ocr, recording=rec)
                self.assertTrue(bypass2)
                self.assertEqual(rec.starts, 1)
                self.assertTrue(session.is_active)
                self.assertTrue(session.worker.wait_idle(2.0))

                status = observer_mode.read_observer_runtime_status(tmp_dir)
                self.assertIsNotNone(status)
                self.assertTrue(status["active"])
                self.assertEqual(status["state"], "recording")

                # 切屏丢失前台 25 秒内保持录制并刷新 debounce_remaining
                clock[0] = 110.0
                act_lost = session.on_foreground_lost(110.0, rec)
                self.assertEqual(act_lost.action, "continue")
                self.assertEqual(session.sm.state, observer_mode.STATE_DEBOUNCING)
                clock[0] = 135.0
                act_mid = session.on_foreground_lost(135.0, rec)
                self.assertEqual(act_mid.action, "continue")
                deb_status = observer_mode.read_observer_runtime_status(tmp_dir)
                self.assertEqual(deb_status["state"], "debouncing")
                self.assertAlmostEqual(deb_status["debounce_remaining"], 5.0, places=1)
                self.assertEqual(len(rec.finishes), 0)

                # 30 秒内切回 OB 画面恢复录制 并切换选手名
                clock[0] = 136.0
                self.assertTrue(
                    session.process_frame(_SynthFrame(tag="ob_beta"), 136.0, hud=None, ocr_fn=fake_ocr, recording=rec)
                )
                self.assertEqual(session.sm.state, observer_mode.STATE_RECORDING)
                self.assertTrue(session.worker.wait_idle(2.0))

                # 再次切屏超过 30 秒通过无帧推进正常收尾
                clock[0] = 140.0
                self.assertEqual(session.on_foreground_lost(140.0, rec).action, "continue")
                clock[0] = 170.5
                act_timeout = session.on_foreground_lost(170.5, rec)
                self.assertEqual(act_timeout.action, "finish")
                self.assertFalse(session.is_active)
                self.assertEqual(len(rec.finishes), 1)
                views, reason = rec.finishes[0]
                self.assertEqual(reason, "debounce_timeout")
                self.assertEqual([v["name"] for v in views], ["PlayerAlpha", "PlayerBeta"])

                # 第二局由冠军结算画面立即收尾 命中修正后的 [560, 330, 800, 330] ROI
                clock[0] = 200.0
                session.process_frame(_SynthFrame(tag="ob_alpha"), 200.0, hud=None, ocr_fn=fake_ocr, recording=rec)
                clock[0] = 200.4
                self.assertTrue(
                    session.process_frame(_SynthFrame(tag="ob_alpha"), 200.4, hud=None, ocr_fn=fake_ocr, recording=rec)
                )
                self.assertTrue(session.worker.wait_idle(2.0))
                clock[0] = 210.0
                self.assertTrue(
                    session.process_frame(_SynthFrame(tag="champion_end"), 210.0, hud=None, ocr_fn=fake_ocr, recording=rec)
                )
                self.assertFalse(session.is_active)
                self.assertEqual(len(rec.finishes), 2)
                self.assertEqual(rec.finishes[1][1], "champion")
                self.assertIn(("champion", {}), rec.events)
            finally:
                session.force_finish(clock[0], rec, reason="test_cleanup")

            self.assertIsNone(observer_mode.read_observer_runtime_status(tmp_dir))

            # 个人 SQLite matches 表保持零写入
            with closing(sqlite3.connect(db_path)) as conn:
                after_count = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
            self.assertEqual(before_count, after_count)

    def test_3_match_recorder_and_obs_control_observer_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec_dir = Path(tmp) / "recs"
            rec_dir.mkdir(parents=True, exist_ok=True)
            video = rec_dir / "2026-12" / "2026-12-20_120000.mp4"
            _make_minimal_mp4(video)

            stub = _StubObsRecording(video)
            # 故意开启最严苛的个人保留过滤规则与模式白名单 验证 OB 全部豁免
            fake_settings = {
                "recording_enabled": True,
                "recording_dir": str(rec_dir),
                "recording_strategy": "obs",
                "recording_modes": ["ranked"],
                "recording_keep_only": True,
                "recording_keep_rules": {"min_kills": 20, "max_placement": 1},
            }
            mr = match_recording.MatchRecorder(
                log=lambda _msg: None,
                settings=lambda: dict(fake_settings),
                data_dir=Path(tmp),
                find_pid=lambda: 1234,
                obs_factory=lambda *_a, **_kw: stub,
                obs=_StubObs,
                engine=_StubEngine,
                account=lambda: {"label": "PersonalShouldNotWrite", "fp": "123456"},
            )
            self.assertTrue(mr.start_observer())
            if mr._starting is not None:
                self.assertTrue(mr._starting["done"].wait(3.0))
            mr._drain_start()
            self.assertTrue(mr.observer_active)
            self.assertEqual(mr.pending, [])

            mr.mark_observer_event("knock")
            mr.mark_observer_event("kill")  # 非白名单必须丢弃
            mr.mark_observer_event("assist_knock")
            mr.mark_observer_event("camera_view", name="PlayerAlpha")  # 严禁写入 events
            mr.mark_observer_event("champion")
            self.assertEqual([k for k, _ in stub.events], ["knock", "assist_knock", "champion"])

            views = [{"from": 0.0, "to": 45.0, "name": "PlayerAlpha", "source": "camera_view"}]
            mr.finish_observer(camera_views=views, end_reason="champion")
            self.assertTrue(wait_until(lambda: stub.finished_info is not None, timeout=3.0))
            self.assertFalse(mr.observer_active)
            self.assertIsNotNone(stub.finished_info)
            self.assertIs(stub.finished_info["observer"], True)
            self.assertEqual(stub.finished_info["camera_views"], views)
            self.assertEqual(stub.finished_info["observer_end_reason"], "champion")
            self.assertNotIn("account", stub.finished_info)
            self.assertFalse(stub.aborted)

            # 直接验证 ObsRecording.finish(info) 落盘 sidecar 契约
            raw_video = Path(tmp) / "obs_raw.mkv"
            _make_minimal_mp4(raw_video)
            obs_rec = obs_control.ObsRecording("ffmpeg", recorder.Options(), rec_dir, log=lambda _m: None)
            obs_rec.started = datetime(2026, 12, 20, 13, 0, 0)
            obs_rec.t0 = 100.0
            obs_rec.events = [
                {"t": 12.0, "kind": "knock"},
                {"t": 18.0, "kind": "kill"},
                {"t": 25.0, "kind": "assist_knock"},
                {"t": 40.0, "kind": "champion"},
            ]
            obs_rec._stop = lambda: raw_video

            def _fake_ffmpeg(_exe, args, timeout=0):
                del timeout
                out_path = Path(args[-1])
                shutil.copyfile(raw_video, out_path)
                return (0, "")

            with patch.object(recorder, "run_ffmpeg", side_effect=_fake_ffmpeg), patch.object(
                recorder, "make_thumbnail", return_value=None
            ):
                saved = obs_rec.finish({
                    "observer": True,
                    "camera_views": [{"from": 0.0, "to": 50.0, "name": "PlayerZ", "source": "camera_view"}],
                    "observer_end_reason": "bottom_rank1",
                    "account": {"label": "ShouldBeStripped", "fp": "deadbeef"},
                })
            self.assertIsNotNone(saved)
            sidecar = highlights.read_meta(saved)
            self.assertIs(sidecar["observer"], True)
            self.assertEqual(sidecar["observer_end_reason"], "bottom_rank1")
            self.assertEqual(sidecar["camera_views"], [{"from": 0.0, "to": 50.0, "name": "PlayerZ", "source": "camera_view"}])
            self.assertNotIn("account", sidecar)
            self.assertNotIn("account", sidecar.get("match", {}))
            self.assertEqual([e["kind"] for e in sidecar["events"]], ["knock", "assist_knock", "champion"])

    def test_4_panel_recordings_and_recording_accounts_isolation(self):
        folder = paths.DATA_DIR / "observer-int-isolation"
        rec_dir = folder / "recordings"
        rec_dir.mkdir(parents=True, exist_ok=True)
        db_path = folder / "evo_ob_iso.db"

        steam_id = _ident("steam", "76561198000099901", "PersonalMain")
        started = datetime(2026, 12, 20, 15, 0, 0)
        with closing(storage.connect(db_path)) as conn:
            acct_1 = game_accounts.resolve_platform_account(conn, steam_id, player_name="PersonalMain")
            storage.insert_match(conn, {
                "started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
                "ended_at": (started + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"),
                "player_name": "PersonalMain",
                "account_id": acct_1,
                "mode": "ranked",
                "map": "世界边缘",
                "legend": "恶灵",
                "placement": 2,
                "kills": 4,
                "damage": 1200,
            })

        # 在与个人对局完全重合的时间窗写入 OB 录像 验证不会被 attach_matches 或账号认领污染
        ob_video = rec_dir / "2026-12" / f"{started:%Y-%m-%d_%H%M%S}_ob.mp4"
        _make_minimal_mp4(ob_video)
        recorder.write_sidecar(ob_video, {
            "version": 1,
            "video": ob_video.name,
            "started": started.isoformat(timespec="seconds"),
            "ended": (started + timedelta(minutes=5)).isoformat(timespec="seconds"),
            "duration": 300.0,
            "observer": True,
            "observer_end_reason": "champion",
            "camera_views": [
                {"from": 0.0, "to": 120.0, "name": "ProPlayerA", "source": "camera_view"},
                {"from": 120.0, "to": 300.0, "name": "ProPlayerB", "source": "camera_view"},
            ],
            "match": {},
            "events": [{"t": 60.0, "kind": "knock"}],
        })

        # 同目录再放一条个人未归属录像 对比 unowned_count
        unowned_video = rec_dir / "2026-12" / "2026-12-20_160000_personal.mp4"
        _make_minimal_mp4(unowned_video)
        recorder.write_sidecar(unowned_video, {
            "version": 1,
            "video": unowned_video.name,
            "started": "2026-12-20T16:00:00",
            "ended": "2026-12-20T16:05:00",
            "duration": 300.0,
            "match": {"legend": "寻血猎犬"},
            "events": [],
        })

        items = [panel_recordings.load(ob_video), panel_recordings.load(unowned_video)]
        ob_item = next(i for i in items if i["path"] == ob_video)
        self.assertTrue(ob_item["observer"])
        self.assertEqual(ob_item["title"], "赛事 OB")
        self.assertEqual(len(ob_item["camera_views"]), 2)
        self.assertIsNone(ob_item["sidecar_account"])

        with patch.dict(panel_app.app.config, {"DB": db_path}), panel_app.app.app_context():
            panel_recordings.attach_matches(items)
        self.assertIsNone(ob_item["match"])

        cards = panel_recordings.groups(items)
        with closing(storage.connect(db_path)) as conn:
            accounts = game_accounts.list_accounts(conn)
            view = {"accounts": accounts, "account_id": acct_1}
            filtered, unowned_count, unowned_ids = recording_accounts.filter_cards_for_view(
                cards,
                view,
                db_name=db_path.name,
                only_unowned=False,
                conn=conn,
            )
            # 切换个人账号过滤时 OB 录像始终可见 且绝不计入 unowned_count
            filtered_ids = [c["id"] for c in filtered]
            self.assertIn(ob_item["id"], filtered_ids)
            self.assertEqual(unowned_count, 1)
            ob_gid = f"{ob_video.parent.name}/{ob_video.stem}"
            self.assertNotIn(ob_gid, unowned_ids)

            # 尝试认领 OB 录像必须被拒绝且不修改 sidecar
            target_account = next(a for a in accounts if a["id"] == acct_1)
            claimed = recording_accounts.claim_groups(
                [ob_gid],
                target_account,
                folder=rec_dir,
                db_name=db_path.name,
                resolve_group_files=lambda _gid: [ob_video],
            )
            self.assertEqual(claimed, 0)
        after_meta = highlights.read_meta(ob_video)
        self.assertNotIn("account", after_meta)
        self.assertNotIn("account", after_meta.get("match", {}))

    def test_5_flask_panel_recordings_and_watch_observer_views(self):
        folder = paths.DATA_DIR / "observer-int-flask"
        rec_dir = folder / "recordings"
        rec_dir.mkdir(parents=True, exist_ok=True)
        db_path = folder / "evo_ob_flask.db"
        with closing(storage.connect(db_path)):
            pass

        xss_name = '<img src=x onerror="alert(1)">'
        ob_video = rec_dir / "2026-12" / "2026-12-20_180000_ob_match.mp4"
        _make_minimal_mp4(ob_video)
        recorder.write_sidecar(ob_video, {
            "version": 1,
            "video": ob_video.name,
            "started": "2026-12-20T18:00:00",
            "ended": "2026-12-20T18:04:00",
            "duration": 240.0,
            "observer": True,
            "observer_end_reason": "champion",
            "camera_views": [
                {"from": 0.0, "to": 90.0, "name": "Alpha_IGL", "source": "camera_view"},
                {"from": 90.0, "to": 160.0, "name": xss_name, "source": "camera_view"},
                {"from": 160.0, "to": 240.0, "name": "Alpha_IGL", "source": "camera_view"},
            ],
            "match": {},
            "events": [{"t": 42.0, "kind": "knock"}, {"t": 235.0, "kind": "champion"}],
        })

        app_settings.set_value("recording_dir", str(rec_dir))
        app_settings.set_value("recording_enabled", True)

        with patch.dict(panel_app.app.config, {"DB": db_path}):
            client = panel_app.app.test_client()
            with client.get("/recordings") as resp:
                self.assertEqual(resp.status_code, 200)
                list_html = resp.get_data(as_text=True)
                self.assertIn("赛事 OB", list_html)
                self.assertIn("rec-tag-observer", list_html)
                self.assertIn("赛事 OB 视角", list_html)

            rel = f"2026-12/{ob_video.stem}"
            with client.get(f"/recordings/watch?v={rel}") as resp:
                self.assertEqual(resp.status_code, 200)
                watch_html = resp.get_data(as_text=True)
                self.assertIn('id="rec-ob-views"', watch_html)
                self.assertIn("Alpha_IGL", watch_html)
                self.assertIn("不代表个人击杀归属", watch_html)
                self.assertIn("1:30", watch_html)
                # XSS 防护 不得出现未转义 HTML 标签
                self.assertNotIn(xss_name, watch_html)
                self.assertIn("&lt;img src=x onerror=", watch_html)


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ObserverIntegrationTest)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
