"""Apex 的窗口开在哪块显示器上（game_window.py）：Evo 只截主显示器，游戏开在副屏时记不到，总览页醒目地提示、日志里写清楚
（2026-11-29 一位玩家打了排位没记录、没提示音，日志里分不清是不是开在了副屏）。

- 真的问 Windows：显示设置的结构 220 字节、主显示器读得到分辨率；开一个测试窗口，按进程号找到它，它在主显示器上；
  游戏没开时返回空
- 提示条上那句"游戏在哪块屏幕上"：两块一样大、读不到时不写；读出错当作没事（不提示）
- 日志（ScreenWatch）：只在变了的时候写（有几块显示器时第一次看到窗口、挪到副屏、挪回来），一块显示器时不写；游戏关了从头算
- 窗口模式（在主显示器上、游戏画面没铺满，Apex 视频设置里也不是全屏 / 无边框窗口）：连续 3 次才写日志（刚启动时窗口
  大小还在变），最小化了不算，铺满了再写一行；视频设置里是全屏、无边框窗口时不算（全屏切出去的那一下）
- 托盘程序：游戏开着才看，出了没想到的错只写一次、这次游戏开着时不再看，关了游戏重新看
- 总览页：开在副屏上、开成窗口模式时最上面有提示条（没有对局时也有），没事时藏着；GET /game/screen 给页面问

运行：python tests/test_game_window.py
"""

import ctypes
import logging
import subprocess
import sys
import time
from unittest import mock

from _bootstrap import evo_log_list
from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings  # noqa: E402
import evo_app  # noqa: E402
import game_window  # noqa: E402
import panel_app  # noqa: E402
import panel_common  # noqa: E402
import panel_recordings  # noqa: E402
import storage  # noqa: E402
from recorder import find_window  # noqa: E402

WINDOW_CHILD = r"""
import tkinter as tk
root = tk.Tk()
root.title("Evo 显示器测试窗口")
root.geometry("400x300+40+40")
root.after(8000, root.destroy)
print("ready", flush=True)
root.mainloop()
"""

OFF = {"primary": False, "size": (1920, 1080), "primary_size": (2560, 1440), "monitors": 2, "fills": True,
       "game_size": (1920, 1080)}
ON = {"primary": True, "size": (2560, 1440), "primary_size": (2560, 1440), "monitors": 2, "fills": True,
      "game_size": (2560, 1440)}
ALONE = {"primary": True, "size": (1920, 1080), "primary_size": (1920, 1080), "monitors": 1, "fills": True,
         "game_size": (1920, 1080)}
WIN = {"primary": True, "size": (2560, 1440), "primary_size": (2560, 1440), "monitors": 1, "fills": False,
       "game_size": (1600, 900)}  # 窗口模式：在主显示器上，游戏画面没铺满
ICON = {**WIN, "fills": None, "game_size": None}  # 最小化了（切出去）
QUIET = {"off_primary": False, "hint": "", "windowed": False, "windowed_hint": "",
         "hdr": False, "hdr_status": game_window.HDR_UNKNOWN, "hdr_hint": ""}


def windows_checks(out):
    primary = game_window.primary_monitor()
    out[f"显示设置的结构 220 字节（{ctypes.sizeof(game_window.DEVMODEW)}），主显示器读得到分辨率（{primary}）"] = (
        ctypes.sizeof(game_window.DEVMODEW) == 220 and primary["primary"] and primary["size"][0] > 0)
    base = getattr(sys, "_base_executable", sys.executable)  # 虚拟环境的 python.exe 会再开一个真正的 Python：窗口在那个进程里
    child = subprocess.Popen([base, "-c", WINDOW_CHILD], stdout=subprocess.PIPE, text=True)
    pid = game_window.game_pid
    try:
        child.stdout.readline()
        time.sleep(0.5)
        hwnd = find_window(child.pid)
        game_window.game_pid = lambda names=None: child.pid  # 把测试窗口当成游戏
        found = game_window.game_screen()
    finally:
        game_window.game_pid = pid
        child.kill()
    out[f"测试窗口（{hwnd}）在主显示器上：{found}"] = (
        bool(hwnd) and found is not None and found["primary"] and found["size"] == primary["size"]
        and found["primary_size"] == primary["size"] and found["monitors"] == game_window.monitor_count() >= 1)
    out["测试窗口（400×300）没铺满主显示器，读得出它里面多大"] = (
        found is not None and found["fills"] is False and 0 < found["game_size"][0] < primary["size"][0])
    out["游戏没开：返回空，提示条不显示，也不知道 Apex 在不在前台"] = (
        game_window.game_screen({"no-such-game.exe"}) is None and game_window.panel_view(lambda: None) == QUIET
        and game_window.game_in_front({"no-such-game.exe"}) is None)


def hint_checks(out):
    off = game_window.panel_view(lambda: OFF)
    out[f"开在副屏上：提示，写上两块屏幕的分辨率（{off}）"] = (
        off["off_primary"] and off["hint"] == "游戏现在在 1920×1080 的那块屏幕上，主显示器是 2560×1440。")
    same = game_window.panel_view(lambda: {**OFF, "size": (2560, 1440)})
    unknown = game_window.panel_view(lambda: {**OFF, "size": None})
    out["两块一样大、分辨率读不到：照样提示，只是不写是哪块"] = (
        same == {**QUIET, "off_primary": True} and unknown == {**QUIET, "off_primary": True})

    def broken():
        raise OSError("读不到")

    out["在主显示器上、读出错：不提示"] = (game_window.panel_view(lambda: ON)["off_primary"] is False
                                  and game_window.panel_view(broken)["off_primary"] is False)


def windowed_checks(out):
    out["铺没铺满：每条边差 2 像素以内算铺满"] = (
        game_window.covers((0, 0, 2560, 1440), (0, 0, 2560, 1440))
        and game_window.covers((1, 0, 2560, 1442), (0, 0, 2560, 1440))
        and not game_window.covers((0, 31, 2560, 1471), (0, 0, 2560, 1440))
        and not game_window.covers((0, 0, 1600, 900), (0, 0, 2560, 1440)))
    modes = [game_window.video_mode(cfg) for cfg in (
        {"setting.fullscreen": "1", "setting.nowindowborder": "1"}, {"setting.fullscreen": "0", "setting.nowindowborder": "1"},
        {"setting.fullscreen": "0", "setting.nowindowborder": "0"}, {"setting.defaultres": "2560"})]
    read = game_window.game_aspect.read_video_config

    def corrupt(path=None):
        raise UnicodeDecodeError("utf-16", b"\xff", 0, 1, "测试：文件坏了")

    try:
        game_window.game_aspect.read_video_config = corrupt
        broken = game_window.video_mode()
    finally:
        game_window.game_aspect.read_video_config = read
    out[f"Apex 视频设置里的显示模式：全屏、无边框窗口、窗口，没有这一项、文件坏了算读不到（{modes}）"] = (
        modes == ["全屏", "无边框窗口", "窗口", None] and broken is None)

    def mode(value):
        return lambda: value

    out["没铺满、视频设置里是窗口模式（或读不到）：算窗口模式"] = (
        game_window.windowed_mode(WIN, mode("窗口")) == "窗口" and game_window.windowed_mode(WIN, mode(None)) == "读不到")
    out["视频设置里是全屏、无边框窗口：不算（全屏切出去、窗口还没缩小的那一下）"] = (
        game_window.windowed_mode(WIN, mode("全屏")) is None and game_window.windowed_mode(WIN, mode("无边框窗口")) is None)

    def never():
        raise AssertionError("铺满了、在副屏上、最小化了时不该读视频设置")

    out["铺满了、在副屏上（另有提示）、最小化了、游戏没开：不算，也不读视频设置"] = all(
        game_window.windowed_mode(s, never) is None for s in (ON, {**OFF, "fills": False}, ICON, None))
    view = game_window.panel_view(lambda: WIN, mode("窗口"))
    out[f"提示条：窗口模式时提示，写上游戏画面多大（{view}）"] = view == {
        **QUIET, "windowed": True, "windowed_hint": "游戏画面现在是 1600×900，主显示器是 2560×1440。"}
    out["提示条：视频设置里是全屏时不提示"] = game_window.panel_view(lambda: WIN, mode("全屏")) == QUIET

    logs, reads = evo_log_list(), []

    def counted():
        reads.append(1)
        return "窗口"

    seen = iter([WIN, WIN, ON, WIN, WIN, WIN, WIN, ICON, WIN, ON, ON])
    watch = game_window.ScreenWatch(look=lambda names: next(seen), read_mode=counted)
    for _ in range(11):
        watch.check()
    out[f"日志：刚启动时没铺满一两次不写；连续 3 次才写一行，最小化了不算，铺满了再写一行（{logs}）"] = (
        len(logs) == 2 and logs[0] == "Apex 的游戏画面没铺满主显示器（Apex 视频设置里是窗口模式；游戏画面 1600×900，"
        "主显示器 2560×1440）：Evo 按整个屏幕找游戏界面，这时认不出画面、记不到战绩。总览页上有提示"
        and logs[1] == "Apex 的游戏画面铺满了主显示器" and len(reads) == 7)
    unknown = evo_log_list()
    watch = game_window.ScreenWatch(look=lambda names: WIN, read_mode=mode(None))
    for _ in range(3):
        watch.check()
    out["视频设置读不到：照样写，说明是\"多半是窗口模式\""] = (
        len(unknown) == 1 and "多半是窗口模式，Apex 的视频设置没读到" in unknown[0])
    fine = evo_log_list()
    watch = game_window.ScreenWatch(look=lambda names: WIN, read_mode=mode("全屏"))
    for _ in range(5):
        watch.check()
    out["视频设置里是全屏：一直没铺满也不写"] = fine == []


def watch_checks(out):
    logs, seen = evo_log_list(), iter([None, ON, ON, OFF, OFF, ON, OFF])
    watch = game_window.ScreenWatch(look=lambda names: next(seen))
    for _ in range(7):
        watch.check()
    out[f"日志只在变了时写：第一次看到窗口、挪到副屏、挪回来（{logs}）"] = (
        len(logs) == 4 and "一共 2 块显示器" in logs[0] and logs[1].startswith("Apex 的窗口在副屏上（1920×1080，主显示器 2560×1440）")
        and logs[2] == "Apex 的窗口回到了主显示器上" and "副屏" in logs[3])
    watch.reset()
    watch.look = lambda names: OFF
    watch.check()
    out["游戏关了从头算：下次开在副屏上再写一次"] = len(logs) == 5 and "副屏" in logs[4]
    alone = evo_log_list()
    single = game_window.ScreenWatch(look=lambda names: ALONE)
    single.check()
    out["只有一块显示器：不写"] = alone == []


def tray_checks(out):
    calls, logs = [], []

    class Watch:
        def __init__(self):
            self.fail = False

        def reset(self):
            calls.append("reset")

        def check(self, names):
            calls.append("check")
            if self.fail:
                raise RuntimeError("没想到的错")

    class Catch(logging.Handler):
        def emit(self, record):
            logs.append(record.getMessage())

    handler = Catch()
    logging.getLogger("evo").addHandler(handler)
    try:
        rec = evo_app.Recorder()
        rec.screen = Watch()
        rec._watch_screen(False)
        rec._watch_screen(True)
        rec.screen.fail = True
        rec._watch_screen(True)
        rec._watch_screen(True)  # 出过错：这次游戏开着时不再看
        rec._watch_screen(False)
        rec.screen.fail = False
        rec._watch_screen(True)
    finally:
        logging.getLogger("evo").removeHandler(handler)
    out[f"托盘程序：游戏开着才看，出错只写一次、这次不再看，关了游戏重新看（{calls}，{logs}）"] = (
        calls == ["reset", "check", "check", "reset", "check"] and len(logs) == 1 and "这次游戏开着时不再看" in logs[0])


def panel_checks(out):
    client = panel_app.app.test_client()
    look, read, read_hdr = game_window.game_screen, game_window.video_mode, game_window.hdr_status
    try:
        game_window.hdr_status = lambda device=None, **kw: game_window.HDR_UNKNOWN
        game_window.video_mode = lambda cfg=None: "窗口"
        game_window.game_screen = lambda names=None: OFF
        page = client.get("/").get_data(as_text=True)
        bar = page[page.find("data-game-screen"):page.find("</div>", page.find("data-game-screen"))]
        api = client.get("/game/screen").get_json()
        game_window.game_screen = lambda names=None: None
        hidden = client.get("/").get_data(as_text=True)
        api_off = client.get("/game/screen").get_json()
        game_window.game_screen = lambda names=None: WIN
        small = client.get("/").get_data(as_text=True)
        small_bar = small[small.find("data-game-windowed"):small.find("</div>", small.find("data-game-windowed"))]
        api_small = client.get("/game/screen").get_json()
    finally:
        game_window.game_screen, game_window.video_mode, game_window.hdr_status = look, read, read_hdr
    out["总览页：开在副屏上时最上面有提示条（没有对局时也有），写着怎么办和是哪块屏幕"] = (
        'role="alert" data-game-screen>' in page and "Apex 开在了副屏上，Evo 现在记不到战绩" in bar
        and "设为主显示器" in bar and "1920×1080" in bar and page.find("data-game-screen") < page.find("还没有任何对局"))
    out["在主显示器上、游戏没开：提示条藏着（页面每 10 秒问 /game/screen，挪过去就出现）"] = (
        "data-game-screen hidden>" in hidden and "data-game-windowed hidden>" in hidden and "/game/screen" in hidden)
    out["窗口模式：最上面有另一条提示条，写着怎么改和游戏画面多大；副屏那条藏着"] = (
        'role="alert" data-game-windowed>' in small and "Apex 开在了窗口模式，Evo 现在记不到战绩" in small_bar
        and "全屏或无边框窗口" in small_bar and "1600×900" in small_bar and "data-game-screen hidden>" in small
        and "data-game-windowed hidden>" in page)
    out[f"GET /game/screen 给页面问（{api}、{api_off}、{api_small}）"] = (
        api == {**QUIET, "off_primary": True, "hint": "游戏现在在 1920×1080 的那块屏幕上，主显示器是 2560×1440。"}
        and api_off == QUIET and api_small["windowed"] is True and "1600×900" in api_small["windowed_hint"])


def resolution_checks(out):
    dpi_calls = []
    real_ctx = game_window.physical_pixels

    def tracked_ctx():
        dpi_calls.append("enter")
        return real_ctx()

    with (mock.patch.object(game_window, "physical_pixels", side_effect=tracked_ctx),
          mock.patch.object(game_window, "primary_monitor", return_value={"primary": True, "size": (2560, 1440), "rect": (0, 0, 2560, 1440)}),
          mock.patch.object(game_window._user32, "GetSystemMetrics", return_value=3200) as metrics_mock):
        got = game_window.detected_screen_size()
    out["detected_screen_size 走 Per-Monitor V2 与主显示器物理分辨率，不受 GetSystemMetrics 缩放锁存影响"] = (
        got == (2560, 1440) and dpi_calls == ["enter"] and not metrics_mock.called)

    def fake_enum(_dev, _mode_num, devmode_ptr):
        mode = ctypes.cast(devmode_ptr, ctypes.POINTER(game_window.DEVMODEW)).contents
        mode.dmPelsWidth = 2560
        mode.dmPelsHeight = 1440
        return 1

    with (mock.patch.object(game_window, "primary_monitor", return_value=None),
          mock.patch.object(game_window._user32, "EnumDisplaySettingsW", side_effect=fake_enum)):
        fallback = game_window.detected_screen_size()
    with (mock.patch.object(game_window, "primary_monitor", return_value={"primary": True, "size": None, "rect": (0, 0, 0, 0)}),
          mock.patch.object(game_window._user32, "EnumDisplaySettingsW", return_value=0)):
        missing = game_window.detected_screen_size()
    out["detected_screen_size 主显示器读不到时回退 EnumDisplaySettingsW，全失败返回 None"] = (
        fallback == (2560, 1440) and missing is None)

    valid = {
        "x": game_window.parse_resolution("2560x1440"),
        "mul": game_window.parse_resolution("2560×1440"),
        "space": game_window.parse_resolution(" 2560 × 1440 "),
        "list": game_window.parse_resolution([1920, 1080]),
        "tuple": game_window.parse_resolution((3840, 2160)),
    }
    invalid = [game_window.parse_resolution(v) for v in (
        True, False, [True, 1080], ["2560", "1440"], "639x1080", "15361x1080", "2560x639", "2560x15361", "auto", "", None, 123)]
    out[f"parse_resolution 支持文本/列表/元组并拒绝非法类型与越界值（{valid}）"] = (
        valid == {"x": (2560, 1440), "mul": (2560, 1440), "space": (2560, 1440), "list": (1920, 1080), "tuple": (3840, 2160)}
        and all(v is None for v in invalid))

    prev = app_settings.get(game_window.RESOLUTION_KEY)
    try:
        app_settings.set_value(game_window.RESOLUTION_KEY, "1920 × 1080")
        manual_choice = game_window.resolution_choice()
        with (mock.patch.object(game_window, "detected_screen_size", return_value=(2560, 1440)),
              mock.patch.object(panel_recordings, "PLAYBACK_DEVICES", return_value=[]),
              mock.patch.object(panel_recordings, "MICROPHONES", return_value=[]),
              mock.patch.object(panel_recordings, "_ffmpeg", return_value=None),
              panel_app.app.test_request_context()):
            manual_size = panel_common.screen_size()
            manual_est = panel_recordings.settings_view()["estimates"]["native|60|standard|h264"]
        app_settings.set_value(game_window.RESOLUTION_KEY, "bad-value")
        corrupt_choice = game_window.resolution_choice()
        with (mock.patch.object(game_window, "detected_screen_size", return_value=(2560, 1440)),
              mock.patch.object(panel_recordings, "PLAYBACK_DEVICES", return_value=[]),
              mock.patch.object(panel_recordings, "MICROPHONES", return_value=[]),
              mock.patch.object(panel_recordings, "_ffmpeg", return_value=None),
              panel_app.app.test_request_context()):
            auto_size = panel_common.screen_size()
            auto_est = panel_recordings.settings_view()["estimates"]["native|60|standard|h264"]
        app_settings.set_value(game_window.RESOLUTION_KEY, [True, 1080])
        bool_choice = game_window.resolution_choice()
        out["panel_common.screen_size 与录像原画面估算优先手动设置，损坏或 auto 时回退实时检测"] = (
            manual_choice == "1920x1080" and manual_size == (1920, 1080) and "1920 × 1080" in manual_est
            and corrupt_choice == "auto" and bool_choice == "auto"
            and auto_size == (2560, 1440) and "2560 × 1440" in auto_est)
    finally:
        app_settings.set_value(game_window.RESOLUTION_KEY, prev)


def foreground_gate_checks(out):
    """主屏前台守卫 screen_shows_game 与 ScreenForegroundGate 快路径 最小化 双屏 异常兜底契约"""
    def fake_owner(pid_map):
        def _fill(hwnd, ptr):
            ctypes.cast(ptr, ctypes.POINTER(ctypes.c_ulong)).contents.value = pid_map.get(hwnd, 0)
            return 1
        return _fill

    primary_mon = {"primary": True, "size": (2560, 1440), "rect": (0, 0, 2560, 1440)}
    second_mon = {"primary": False, "size": (1920, 1080), "rect": (2560, 0, 4480, 1080)}
    clock_now = [10.0]

    # 1. 游戏未开 返回 None 且缓存周期内不重复扫进程
    with (mock.patch.object(game_window, "game_pid", return_value=None) as pid_mock,
          mock.patch.object(game_window._user32, "GetForegroundWindow", return_value=100)):
        direct_none = game_window.screen_shows_game()
        gate = game_window.ScreenForegroundGate(refresh_seconds=2.0, clock=lambda: clock_now[0])
        g1 = gate.check()
        clock_now[0] = 10.5
        g2 = gate.check()
        none_calls = pid_mock.call_count
    out[f"主屏前台守卫：游戏未开返回 None 且缓存期内不重扫（direct={direct_none}, g={g1}/{g2}, calls={none_calls}）"] = (
        direct_none is None and g1 is None and g2 is None and none_calls == 2)

    # 2. 前台即游戏 快路径复用缓存 PID 不重复扫进程
    with (mock.patch.object(game_window, "game_pid", return_value=4242) as pid_mock,
          mock.patch.object(game_window, "find_window", return_value=500),
          mock.patch.object(game_window._user32, "GetForegroundWindow", return_value=500),
          mock.patch.object(game_window._user32, "GetWindowThreadProcessId", side_effect=fake_owner({500: 4242})),
          mock.patch.object(game_window._user32, "IsIconic", return_value=0)):
        gate = game_window.ScreenForegroundGate(refresh_seconds=2.0, clock=lambda: clock_now[0])
        clock_now[0] = 20.0
        r1 = gate.check()
        clock_now[0] = 25.0
        r2 = gate.check()
        fast_calls = pid_mock.call_count
    out[f"主屏前台守卫：前台为游戏时快路径复用 PID 零重扫（r={r1}/{r2}, calls={fast_calls}）"] = (
        r1 is True and r2 is True and fast_calls == 1)

    # 3. 主屏被外部窗口盖住 返回 False
    with (mock.patch.object(game_window, "game_pid", return_value=4242),
          mock.patch.object(game_window, "find_window", return_value=500),
          mock.patch.object(game_window, "window_monitor", return_value=primary_mon),
          mock.patch.object(game_window._user32, "GetForegroundWindow", return_value=999),
          mock.patch.object(game_window._user32, "GetWindowThreadProcessId", side_effect=fake_owner({999: 8888})),
          mock.patch.object(game_window._user32, "IsIconic", return_value=0)):
        covered = game_window.screen_shows_game()
    out[f"主屏前台守卫：主屏被外部窗口盖住返回 False（got={covered}）"] = covered is False

    # 4. 游戏最小化 即使前台窗口在副屏也返回 False
    with (mock.patch.object(game_window, "game_pid", return_value=4242),
          mock.patch.object(game_window, "find_window", return_value=500),
          mock.patch.object(game_window, "window_monitor", return_value=second_mon),
          mock.patch.object(game_window._user32, "GetForegroundWindow", return_value=999),
          mock.patch.object(game_window._user32, "GetWindowThreadProcessId", side_effect=fake_owner({999: 8888})),
          mock.patch.object(game_window._user32, "IsIconic", return_value=1)):
        minimized = game_window.screen_shows_game()
    out[f"主屏前台守卫：游戏最小化返回 False（got={minimized}）"] = minimized is False

    # 5. 双屏 前台在副屏且游戏未最小化 返回 True
    with (mock.patch.object(game_window, "game_pid", return_value=4242),
          mock.patch.object(game_window, "find_window", return_value=500),
          mock.patch.object(game_window, "window_monitor", return_value=second_mon),
          mock.patch.object(game_window._user32, "GetForegroundWindow", return_value=999),
          mock.patch.object(game_window._user32, "GetWindowThreadProcessId", side_effect=fake_owner({999: 8888})),
          mock.patch.object(game_window._user32, "IsIconic", return_value=0)):
        dual_ok = game_window.screen_shows_game()
    out[f"主屏前台守卫：双屏前台在副屏且游戏未最小化返回 True（got={dual_ok}）"] = dual_ok is True

    # 6. 系统调用异常 fail-open 返回 None
    with mock.patch.object(game_window, "game_pid", side_effect=OSError("boom")):
        err_open = game_window.screen_shows_game()
    out[f"主屏前台守卫：系统调用异常 fail-open 返回 None（got={err_open}）"] = err_open is None


def offset_and_shifted_fullscreen_checks(out):
    """契约测试：同分辨率窗口偏移输出坐标消除矛盾文案，全屏配置持续偏移低噪诊断，无偏移与瞬态回归不变。"""
    shifted = {
        "primary": True,
        "size": (1920, 1080),
        "primary_size": (1920, 1080),
        "monitors": 1,
        "fills": False,
        "game_size": (1920, 1080),
        "game_offset": (0, 31),
    }
    hint = game_window.windowed_hint(shifted)
    hint_ok = (
        "+0, +31 px" in hint
        and "同为 1920×1080" in hint
        and "窗口位置有偏移" in hint
        and hint != "游戏画面现在是 1920×1080，主显示器是 1920×1080。"
    )
    logs_win = evo_log_list()
    watch_win = game_window.ScreenWatch(look=lambda names: shifted, read_mode=lambda: "窗口")
    for _ in range(game_window.WINDOWED_CHECKS):
        watch_win.check()
    log_win_ok = (
        len(logs_win) == 1
        and "+0, +31 px" in logs_win[0]
        and "同为 1920×1080" in logs_win[0]
    )
    logs_fs = evo_log_list()
    watch_fs = game_window.ScreenWatch(
        look=lambda names: shifted,
        read_mode=lambda: "全屏",
        in_front=lambda: True,
    )
    for _ in range(game_window.WINDOWED_CHECKS * 2 - 1):
        watch_fs.check()
    before_threshold = len(logs_fs) == 0
    watch_fs.check()
    at_threshold = len(logs_fs) == 1 and "+0, +31 px" in logs_fs[0] and "Alt+Enter" in logs_fs[0]
    watch_fs.check()
    once_only = len(logs_fs) == 1
    out[f"窗口偏移坐标提示与全屏持续偏移低噪诊断（hint={hint_ok}, win={log_win_ok}, fs={before_threshold}/{at_threshold}/{once_only}）"] = (
        hint_ok and log_win_ok and before_threshold and at_threshold and once_only
    )

    win_zero = {**WIN, "game_offset": (0, 0)}
    out["无偏移 1600×900 提示文案与全屏切出瞬态契约保持不变"] = (
        game_window.windowed_hint(win_zero) == "游戏画面现在是 1600×900，主显示器是 2560×1440。"
        and game_window.windowed_mode(shifted, lambda: "全屏") is None
    )


def hdr_checks(out):
    paths_map = {
        r"\\.\DISPLAY1": {"hdr": "开"},
        r"\\.\DISPLAY2": {"hdr": "关（支持 HDR）"},
        r"\\.\DISPLAY3": {"hdr": "不支持"},
        r"\\.\DISPLAY4": {"hdr": "读不到"},
    }
    read_map = lambda: paths_map
    out["Windows HDR 三态归一化：开/关/不支持/读不到与异常绝不把未知误判为关闭"] = (
        game_window.hdr_status(r"\\.\DISPLAY1", paths_fn=read_map) == game_window.HDR_ON
        and game_window.hdr_status(r"\\.\DISPLAY2", paths_fn=read_map) == game_window.HDR_OFF
        and game_window.hdr_status(r"\\.\DISPLAY3", paths_fn=read_map) == game_window.HDR_OFF
        and game_window.hdr_status(r"\\.\DISPLAY4", paths_fn=read_map) == game_window.HDR_UNKNOWN
        and game_window.hdr_status(r"\\.\DISPLAY9", paths_fn=read_map) == game_window.HDR_UNKNOWN
        and game_window.hdr_status(r"\\.\DISPLAY1", paths_fn=lambda: (_ for _ in ()).throw(OSError("denied")))
        == game_window.HDR_UNKNOWN
    )

    on_hdr = {**ON, "size": (3440, 1440), "hdr": game_window.HDR_ON}
    off_hdr = {**OFF, "hdr": game_window.HDR_ON}
    sdr = {**ON, "hdr": game_window.HDR_OFF}
    unk = {**ON, "hdr": game_window.HDR_UNKNOWN}
    v_on = game_window.panel_view(lambda: on_hdr)
    v_sec = game_window.panel_view(lambda: off_hdr)
    v_sdr = game_window.panel_view(lambda: sdr)
    v_unk = game_window.panel_view(lambda: unk)
    v_idle_on = game_window.panel_view(lambda: None, hdr_fn=lambda _dev: game_window.HDR_ON)
    out["panel_view 正确返回三态 HDR 与主/副屏紧凑文案，未知与关闭均不误弹提示"] = (
        v_on["hdr"] is True and v_on["hdr_status"] == "on" and v_on["hdr_hint"] == "主屏 3440×1440。"
        and v_sec["hdr"] is True and v_sec["hdr_hint"] == "游戏副屏 1920×1080。"
        and v_sdr["hdr"] is False and v_sdr["hdr_status"] == "off" and v_sdr["hdr_hint"] == ""
        and v_unk["hdr"] is False and v_unk["hdr_status"] == "unknown" and v_unk["hdr_hint"] == ""
        and v_idle_on["hdr"] is True and v_idle_on["hdr_status"] == "on"
    )

    logs = evo_log_list()
    seq = iter([
        {**ALONE, "hdr": game_window.HDR_OFF},
        {**ALONE, "hdr": game_window.HDR_ON},
        {**ALONE, "hdr": game_window.HDR_ON},
        {**ALONE, "hdr": game_window.HDR_OFF},
        {**ALONE, "hdr": game_window.HDR_ON},
        {**ALONE, "hdr": game_window.HDR_UNKNOWN},
    ])
    watch = game_window.ScreenWatch(look=lambda _names: next(seq))
    for _ in range(6):
        watch.check()
    watch.reset()
    watch.look = lambda _names: {**ALONE, "hdr": game_window.HDR_ON}
    watch.check()
    out[f"ScreenWatch 仅在 HDR 状态变化时写高密度日志（{logs}）"] = (
        len(logs) == 5
        and "Windows HDR 已开启（主屏 1920×1080）｜" in logs[0]
        and logs[1] == "Windows HDR 已关闭"
        and "Windows HDR 已开启" in logs[2]
        and logs[3] == "Windows HDR 状态未知"
        and "Windows HDR 已开启" in logs[4]
    )

    client = panel_app.app.test_client()
    look, read_hdr = game_window.game_screen, game_window.hdr_status
    try:
        game_window.game_screen = lambda names=None: on_hdr
        ov_on = client.get("/").get_data(as_text=True)
        pk_on = client.get("/packs").get_data(as_text=True)
        api_on = client.get("/game/screen").get_json()
        game_window.game_screen = lambda names=None: sdr
        ov_off = client.get("/").get_data(as_text=True)
        pk_off = client.get("/packs").get_data(as_text=True)
        api_sdr = client.get("/game/screen").get_json()
    finally:
        game_window.game_screen, game_window.hdr_status = look, read_hdr
    out["总览页与开箱页按 /game/screen 实时显示或隐藏 HDR 提示条"] = (
        'role="alert" data-game-hdr>' in ov_on and "主屏 3440×1440。" in ov_on
        and 'role="alert" data-game-hdr>' in pk_on and "Win + Alt + B" in pk_on
        and api_on["hdr"] is True and api_on["hdr_status"] == "on"
        and "data-game-hdr hidden>" in ov_off and "data-game-hdr hidden>" in pk_off
        and api_sdr["hdr"] is False and api_sdr["hdr_status"] == "off"
    )


def main():
    print("Apex 的窗口开在哪块显示器上、有没有铺满（真的问 Windows、提示条那句话、窗口模式、日志、托盘程序、总览页）")
    db = panel_app.app.config["DB"]
    path = storage.DB_PATH.parent / "game-window-test.db"
    path.unlink(missing_ok=True)
    storage.connect(path).close()
    panel_app.app.config.update(DB=path, TESTING=True)
    out = {}
    try:
        windows_checks(out)
        hint_checks(out)
        windowed_checks(out)
        watch_checks(out)
        tray_checks(out)
        panel_checks(out)
        resolution_checks(out)
        foreground_gate_checks(out)
        offset_and_shifted_fullscreen_checks(out)
        hdr_checks(out)
    finally:
        panel_app.app.config["DB"] = db
    return report(out)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
