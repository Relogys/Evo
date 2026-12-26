"""赛事 OB 专版第 3 波收官契约测试：自定义直播间零 SSRF、Wave 2 真机补齐、多视角联动、构建零字节裁剪与轻导入红线"""

from __future__ import annotations

import ast
import atexit
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.request

from _bootstrap import CODE, ROOT, ensure_path

ensure_path(CODE, ROOT / "tests", ROOT / "tools")

_TEST_DATA_DIR = tempfile.mkdtemp(prefix="evo-observer-w3-")
os.environ["EVO_DATA_DIR"] = _TEST_DATA_DIR
atexit.register(shutil.rmtree, _TEST_DATA_DIR, True)

import esports_data  # noqa: E402
import game_detect  # noqa: E402
import observer_rooms  # noqa: E402
import observer_testlab  # noqa: E402
import panel_app  # noqa: E402
import panel_esports  # noqa: E402
import paths  # noqa: E402
import recorder  # noqa: E402
import storage  # noqa: E402

HEAVY_MODULES = ("cv2", "numpy", "rapidocr", "onnxruntime", "dxcam")


def _sample_esports_data() -> dict:
    return {
        "version": 1,
        "updated": "2026-12-24T12:00:00+08:00",
        "platforms": {"douyu": True, "huya": True, "bilibili": True, "douyin": True, "twitch": True},
        "players": [
            {"id": "douyu-520013", "name": "Alpha", "team": "TeamA", "platform": "douyu", "room": "520013", "liquipedia": ""},
            {"id": "bilibili-7734200", "name": "Beta", "team": "TeamB", "platform": "bilibili", "room": "7734200", "liquipedia": ""},
        ],
        "events": [
            {
                "id": "ev-live-1",
                "name": "ALGS APAC",
                "type": "联赛",
                "stage": "决赛",
                "start": "2026-12-24T00:00:00+08:00",
                "end": "2026-12-25T23:59:59+08:00",
                "teams": ["TeamA", "TeamB"],
                "main": [
                    {"id": "twitch-playapex", "name": "官方主舞台", "platform": "twitch", "room": "playapex"},
                ],
            }
        ],
        "teams": {},
        "streamers": [],
    }


class TestObserverRoomsZeroSSRF(unittest.TestCase):
    """1. 5 平台纯本地白名单解析零 SSRF + 原子读写 + 批量导入导出"""

    def test_parse_five_platforms_and_reject_unsafe_urls_with_zero_network(self):
        def _forbid_net(*_args, **_kwargs):
            raise AssertionError("parse_stream_url 严禁发起任何网络请求")

        with patch.object(urllib.request, "urlopen", side_effect=_forbid_net), patch.object(
            socket, "create_connection", side_effect=_forbid_net
        ):
            self.assertEqual(observer_rooms.parse_stream_url("https://live.bilibili.com/7734200"), ("bilibili", "7734200"))
            self.assertEqual(observer_rooms.parse_stream_url("https://live.bilibili.com/blanc/123456?liteVersion=true"), ("bilibili", "123456"))
            self.assertEqual(observer_rooms.parse_stream_url("https://live.douyin.com/Apex_OB01"), ("douyin", "Apex_OB01"))
            self.assertEqual(observer_rooms.parse_stream_url("https://www.douyu.com/520013"), ("douyu", "520013"))
            self.assertEqual(observer_rooms.parse_stream_url("https://www.douyu.com/topic/algs?rid=998877"), ("douyu", "998877"))
            self.assertEqual(observer_rooms.parse_stream_url("https://www.huya.com/660001"), ("huya", "660001"))
            self.assertEqual(observer_rooms.parse_stream_url("https://www.twitch.tv/PlayApex"), ("twitch", "playapex"))

            bad_urls = [
                "",
                "ftp://live.bilibili.com/12345",
                "file:///etc/passwd",
                "javascript:alert(1)",
                "http://127.0.0.1/12345",
                "http://192.168.1.1/12345",
                "http://[::1]/12345",
                "https://localhost/12345",
                "https://evil.example.com/12345",
                "https://live.bilibili.com.evil.com/12345",
                "https://user:pass@live.bilibili.com/12345",
                "https://live.bilibili.com:8443/12345",
                "https://live.bilibili.com/not_a_number",
                "https://www.douyu.com/abc",
                "https://www.huya.com/not_digits",
                "https://www.twitch.tv/bad-name!",
                "https://live.bilibili.com/12345\r\nevil",
            ]
            for bad in bad_urls:
                with self.assertRaises(ValueError, msg=f"应拒收非法链接: {bad!r}"):
                    observer_rooms.parse_stream_url(bad)

    def test_rooms_atomic_persistence_dedup_and_batch_import_export(self):
        with tempfile.TemporaryDirectory(prefix="evo-ob-rooms-") as tmp:
            rec1, rooms = observer_rooms.add_room("https://live.bilibili.com/7734200", "OB-1 主视角", "ob", data_dir=tmp)
            self.assertEqual(rec1["id"], "ob-bilibili-7734200")
            self.assertTrue(esports_data.ID_RE.fullmatch(rec1["id"]))
            self.assertEqual(len(rooms), 1)

            # 同 (platform, room) 去重原位更新
            rec1_upd, rooms = observer_rooms.add_room("https://live.bilibili.com/7734200", "OB-1 改名", "ob", data_dir=tmp)
            self.assertEqual(len(rooms), 1)
            self.assertEqual(rec1_upd["name"], "OB-1 改名")

            # 纯文本批量导入 + 混合非法行容错
            batch = "\n".join([
                "# 轮班表",
                "ob, OB-2 副视角, https://www.douyu.com/topic/algs?rid=998877",
                "选手, 焦点队员, https://www.twitch.tv/ImperialHal__",
                "ob, 坏链接, http://127.0.0.1/999",
            ])
            imported, errs = observer_rooms.import_rooms_text(batch, data_dir=tmp)
            self.assertEqual(len(imported), 3)
            self.assertEqual(len(errs), 1)
            self.assertEqual([r["role"] for r in imported], ["ob", "ob", "player"])

            # 导出文本与 JSON 再替换导入闭环
            exported_txt = observer_rooms.export_rooms_text(imported)
            self.assertIn("https://live.bilibili.com/7734200", exported_txt)
            self.assertIn("https://www.twitch.tv/imperialhal__", exported_txt)

            exported_json = observer_rooms.export_rooms_json(imported)
            reimported, errs2 = observer_rooms.import_rooms_text(exported_json, replace=True, data_dir=tmp)
            self.assertEqual(errs2, [])
            self.assertEqual(len(reimported), 3)

            deleted, after_del = observer_rooms.delete_room(rec1["id"], data_dir=tmp)
            self.assertTrue(deleted)
            self.assertEqual(len(after_del), 2)


class TestWave2RealMachinePatches(unittest.TestCase):
    """2. Wave 2 零 Apex 真机联测 3 处补齐项"""

    def test_game_detect_and_recorder_find_window_hit_ob_target_and_restore(self):
        with tempfile.TemporaryDirectory(prefix="evo-ob-target-") as tmp:
            fake_pid = os.getpid() + 12345
            fake_hwnd = 0x55AA10
            observer_testlab.write_test_target(
                tmp, hwnd=fake_hwnd, pid=fake_pid, title="PotPlayer OB Replay", process_name="potplayermini64.exe"
            )
            fake_procs = [(fake_pid, "potplayermini64.exe"), (4321, "explorer.exe")]

            with ExitStack() as stack:
                stack.enter_context(patch.object(paths, "DATA_DIR", Path(tmp)))
                stack.enter_context(patch.dict(os.environ, {"EVO_OBSERVER_MODE": "1"}, clear=False))
                stack.enter_context(patch.object(game_detect, "processes", return_value=fake_procs))
                stack.enter_context(patch.object(observer_testlab, "is_pid_alive", return_value=True))
                stack.enter_context(patch.object(observer_testlab, "is_hwnd_valid", return_value=True))

                # OB 专版 + 有效测试目标 -> 无 r5apex.exe 也视为运行中，且 find_window 精确命中 HWND
                self.assertTrue(game_detect.game_running())
                self.assertEqual(recorder.find_window(fake_pid), fake_hwnd)

                # 关闭 OB 专版 -> 100% 锁死 r5apex.exe
                with patch.dict(os.environ, {"EVO_OBSERVER_MODE": "0", "EVO_OB_EDITION": "0"}, clear=False):
                    self.assertFalse(game_detect.game_running())

                # 停止窗口测试清理目标 -> 恢复 False
                observer_testlab.clear_test_target(tmp)
                self.assertFalse(game_detect.game_running())

    def test_panel_observer_window_start_rejects_self_pid_and_invalid_hwnd(self):
        storage.connect(storage.DB_PATH).close()
        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]
        headers = {"Host": "127.0.0.1:8765"}

        with patch.dict(os.environ, {"EVO_OBSERVER_MODE": "1"}, clear=False):
            with client.post(
                "/observer/test/window/start",
                data={"token": token, "hwnd": "12345", "pid": str(os.getpid()), "title": "Evo Self"},
                headers=headers,
            ) as resp:
                self.assertEqual(resp.status_code, 400)
                self.assertIn("自身", resp.get_json()["error"])

            with patch.object(sys, "platform", "win32"), patch.object(
                observer_testlab, "is_hwnd_valid", return_value=False
            ):
                with client.post(
                    "/observer/test/window/start",
                    data={"token": token, "hwnd": "99999", "pid": str(os.getpid() + 99), "title": "Closed"},
                    headers=headers,
                ) as resp:
                    self.assertEqual(resp.status_code, 400)
                    self.assertIn("句柄无效", resp.get_json()["error"])


class TestEsportsObIntegration(unittest.TestCase):
    """3. #303 多视角 OB 联动 + 副屏胶囊 + 普通版零回归"""

    def setUp(self):
        storage.connect(storage.DB_PATH).close()
        self.client = panel_app.app.test_client()
        self.token = panel_app.app.config["TOKEN"]
        self.headers = {"Host": "127.0.0.1:8765"}
        self.tmp_dir = tempfile.mkdtemp(prefix="evo-ob-esports-")
        self.addCleanup(shutil.rmtree, self.tmp_dir, True)

    def test_ob_rooms_routes_and_esports_multiview_integration(self):
        sample = _sample_esports_data()
        with ExitStack() as stack:
            stack.enter_context(patch.object(paths, "DATA_DIR", Path(self.tmp_dir)))
            stack.enter_context(patch.dict(os.environ, {"EVO_OBSERVER_MODE": "1"}, clear=False))
            stack.enter_context(
                patch.object(
                    esports_data,
                    "get_cached_or_refresh",
                    return_value={"data": sample, "ok": True, "fetched_at": 1766548800, "refreshing": False},
                )
            )
            stack.enter_context(patch.object(esports_data, "cached", return_value={"data": sample, "fetched_at": 1766548800}))

            # 1) CSRF 保护与新增自定义 OB/选手房
            with self.client.post(
                "/observer/rooms/add",
                data={"url": "https://www.douyu.com/881001", "name": "OB-1 主控", "role": "ob"},
                headers=self.headers,
            ) as resp:
                self.assertEqual(resp.status_code, 403)

            with self.client.post(
                "/observer/rooms/add",
                data={"token": self.token, "url": "https://www.douyu.com/881001", "name": "OB-1 主控", "role": "ob"},
                headers=self.headers,
            ) as resp:
                self.assertEqual(resp.status_code, 200)
                ob1_id = resp.get_json()["room"]["id"]

            with self.client.post(
                "/observer/rooms/add",
                data={"token": self.token, "url": "https://www.twitch.tv/focus_player", "name": "焦点选手X", "role": "player"},
                headers=self.headers,
            ) as resp:
                self.assertEqual(resp.status_code, 200)
                p1_id = resp.get_json()["room"]["id"]

            # 2) /esports 页面包含「赛事 OB」条、双 OB 按钮、管理直播间链接与副屏胶囊
            with self.client.get("/esports", headers=self.headers) as resp:
                self.assertEqual(resp.status_code, 200)
                html = resp.get_data(as_text=True)
                self.assertIn("es-ob-section", html)
                self.assertIn("OB-1 主控", html)
                self.assertIn("双 OB 同看", html)
                self.assertIn("带上在播 OB 进多视角", html)
                self.assertIn("data-ob-capsule", html)
                self.assertIn("side-ob-badge", html)

            # 3) /esports/custom/watch?ids=...&grid=2 与 ?grid=9(非法回退1) + 角色分组
            with self.client.get(f"/esports/custom/watch?ids={ob1_id},{p1_id}&grid=2", headers=self.headers) as resp:
                self.assertEqual(resp.status_code, 200)
                html = resp.get_data(as_text=True)
                self.assertIn('"initial_grid": 2', html)
                self.assertIn("OB 视角", html)
                self.assertIn("焦点队伍 / 选手", html)
                self.assertIn("data-ob-capsule", html)

            with self.client.get(f"/esports/custom/watch?ids={ob1_id}&grid=9", headers=self.headers) as resp:
                self.assertEqual(resp.status_code, 200)
                self.assertIn('"initial_grid": 1', resp.get_data(as_text=True))

            # 4) /esports/custom/status 与 _player() 播放查表支持自定义 OB 房
            fake_found = {
                ob1_id: {"state": "live", "loop": False, "title": "ALGS OB", "since": 1766548800, "avatar": "", "unreachable": False},
                p1_id: {"state": "offline", "loop": False, "title": "", "since": None, "avatar": "", "unreachable": False},
            }
            with patch.object(panel_esports, "players_status", return_value=fake_found):
                with self.client.get(f"/esports/custom/status?ids={ob1_id},{p1_id}", headers=self.headers) as resp:
                    self.assertEqual(resp.status_code, 200)
                    body = resp.get_json()
                    self.assertEqual(body["players"][ob1_id]["state"], "live")
                    self.assertEqual(body["players"][p1_id]["state"], "offline")

            found_player = panel_esports._player(ob1_id)
            self.assertIsNotNone(found_player)
            self.assertEqual(found_player["platform"], "douyu")
            self.assertEqual(found_player["room"], "881001")

            # 5) 普通版（ob_edition=False）无自定义 OB 房、无副屏胶囊
            with patch.dict(os.environ, {"EVO_OBSERVER_MODE": "0", "EVO_OB_EDITION": "0"}, clear=False):
                self.assertIsNone(panel_esports._player(ob1_id))
                with self.client.get("/esports", headers=self.headers) as resp:
                    html = resp.get_data(as_text=True)
                    self.assertNotIn("OB-1 主控", html)
                    self.assertNotIn("data-ob-capsule", html)
                    self.assertNotIn("side-ob-badge", html)


class TestBuildPruningAndReleaseGuard(unittest.TestCase):
    """4. tools/evo.spec 零字节裁剪与 build.py/release.py 发版护栏"""

    def _eval_spec(self, ob_env: str):
        spec_path = ROOT / "tools" / "evo.spec"
        spec_src = spec_path.read_text(encoding="utf-8")

        captured = {}

        class _FakeAnalysis:
            def __init__(self, scripts, pathex=None, datas=None, excludes=None, **_kwargs):
                self.scripts = scripts
                self.pathex = pathex
                self.excludes = list(excludes or [])
                self.binaries = [("opencv_videoio_ffmpeg.dll", "x", "BINARY"), ("keep.dll", "y", "BINARY")]
                self.datas = [
                    ("config/observer.json", str(ROOT / "config" / "observer.json"), "DATA"),
                    ("config\\templates\\observer\\champ.png", str(ROOT / "config" / "templates" / "observer" / "champ.png"), "DATA"),
                    ("panel/templates/_observer_views.html", str(ROOT / "panel" / "templates" / "_observer_views.html"), "DATA"),
                    ("panel\\templates\\_settings_observer.html", str(ROOT / "panel" / "templates" / "_settings_observer.html"), "DATA"),
                    ("panel/templates/_observer_bar.html", str(ROOT / "panel" / "templates" / "_observer_bar.html"), "DATA"),
                    ("config/watch.json", str(ROOT / "config" / "watch.json"), "DATA"),
                    ("panel/templates/settings.html", str(ROOT / "panel" / "templates" / "settings.html"), "DATA"),
                ]
                self.pure = []
                captured["analysis"] = self

        ns = {
            "__file__": str(spec_path),
            "SPECPATH": str(spec_path.parent),
            "Analysis": _FakeAnalysis,
            "PYZ": lambda pure: pure,
            "EXE": lambda *a, **kw: None,
            "COLLECT": lambda *a, **kw: None,
        }

        fake_hooks = type(sys)("PyInstaller.utils.hooks")
        fake_hooks.collect_data_files = lambda _name: []
        fake_hooks.copy_metadata = lambda _name: []
        fake_utils = type(sys)("PyInstaller.utils")
        fake_utils.hooks = fake_hooks
        fake_pi = type(sys)("PyInstaller")
        fake_pi.utils = fake_utils

        with patch.dict(
            sys.modules,
            {"PyInstaller": fake_pi, "PyInstaller.utils": fake_utils, "PyInstaller.utils.hooks": fake_hooks},
        ), patch.dict(os.environ, {"EVO_OB_EDITION": ob_env}, clear=False):
            exec(compile(spec_src, str(spec_path), "exec"), ns)
        return ns, captured["analysis"]

    def test_evo_spec_zero_byte_pruning_when_ob_disabled(self):
        ns_off, analysis_off = self._eval_spec("0")
        self.assertFalse(ns_off["WITH_OBSERVER"])
        for mod in ("observer_mode", "observer_testlab", "observer_rooms", "panel_observer"):
            self.assertIn(mod, analysis_off.excludes)
        remaining_dests = {d[0].replace("\\", "/") for d in analysis_off.datas}
        self.assertEqual(remaining_dests, {"config/watch.json", "panel/templates/settings.html"})

        ns_on, analysis_on = self._eval_spec("1")
        self.assertTrue(ns_on["WITH_OBSERVER"])
        for mod in ("observer_mode", "observer_testlab", "observer_rooms", "panel_observer"):
            self.assertNotIn(mod, analysis_on.excludes)
        self.assertEqual(len(analysis_on.datas), 7)

    def test_build_and_release_guard_blocks_stable_version_for_ob_edition(self):
        import build as build_tool
        import release as release_tool

        # 正式版本号 + EVO_OB_EDITION=1 -> 立即硬拦截
        with self.assertRaises(SystemExit):
            build_tool.check_observer_edition_version("0.8.9", {"EVO_OB_EDITION": "1"})
        with self.assertRaises(release_tool.Stop):
            release_tool.check_observer_edition_version("0.8.9", {"EVO_OB_EDITION": "1"})

        # 测试版本号 + EVO_OB_EDITION=1 -> 放行
        build_tool.check_observer_edition_version("0.8.9b1", {"EVO_OB_EDITION": "1"})
        release_tool.check_observer_edition_version("0.8.9b1", {"EVO_OB_EDITION": "1"})

        # 未开启 EVO_OB_EDITION -> 正式版本号放行
        build_tool.check_observer_edition_version("0.8.9", {})
        release_tool.check_observer_edition_version("0.8.9", {})


class TestLightweightTopLevelImports(unittest.TestCase):
    """5. 子进程与 AST 验证 6 个关键模块顶层零重型视觉/OCR 依赖"""

    def test_static_and_subprocess_light_imports(self):
        targets = (
            "evo_app",
            "panel_app",
            "observer_mode",
            "observer_testlab",
            "observer_rooms",
            "panel_observer",
        )
        for mod_name in targets:
            src = (CODE / f"{mod_name}.py").read_text(encoding="utf-8")
            tree = ast.parse(src, filename=f"{mod_name}.py")
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, HEAVY_MODULES, f"{mod_name}.py 顶层禁止导入 {top}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, HEAVY_MODULES, f"{mod_name}.py 顶层禁止导入 {top}")

        # 子进程实际导入校验（在当前环境直接验证跨平台模块）
        probe = (
            "import json, sys; "
            "import observer_mode, observer_testlab, observer_rooms, panel_observer, panel_app; "
            f"loaded = [m for m in {list(HEAVY_MODULES)!r} if m in sys.modules]; "
            "print(json.dumps(loaded))"
        )
        existing_pypath = os.environ.get("PYTHONPATH", "").strip()
        pypath = f"{CODE}{os.pathsep}{existing_pypath}" if existing_pypath else str(CODE)
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": pypath, "EVO_DATA_DIR": _TEST_DATA_DIR},
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        loaded = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(loaded, [], f"子进程顶层加载了重型依赖: {loaded}")


def main() -> bool:
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return result.wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
