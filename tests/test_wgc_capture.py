"""截屏方式（wgc_capture.py）：默认截整个屏幕，设置页可以改成只抓 Apex 的窗口；什么时候退回截整个屏幕，日志里写清楚。

- 截屏方式（2026-12-02）：没选过是截整个屏幕（不去找窗口、不建只抓窗口）；选了只抓窗口才只抓；记录中途改了，
  几秒内换过去（两个方向都写日志）；Windows 10 上选了只抓窗口照旧截整个屏幕；读设置出错照旧
- 设置页"截屏方式"下拉框：默认截整个屏幕，能存、改了就存；Windows 10 上只抓窗口那一项是灰的、硬存也不存
- 能不能只抓窗口：Windows 10（版本号 20348 以前）关不掉黄框，不用；太旧的 Windows 抓不了窗口
- 窗口模式时只要画游戏的那一块（去掉标题栏、边框），全屏、无边框窗口时是整张
- 选了只抓窗口时（2026-11-30 起的做法）GameCamera：找到窗口就只抓窗口（截整个屏幕的那个关掉）；没找到先截整个屏幕，过几秒再找，窗口出来了换过去；
  窗口没了、出错了退回截整个屏幕（出错 3 次不再用）；Apex 一直在前台却 20 秒没有像样的画面（独占全屏？）不再用，
  切出去、最小化时不算；"本次记录"一行写用了哪几种
- 截整个屏幕时 dxcam 连续 5 秒每张都出错（2026-12-05 群友日志：恢复失败以后每张都报 'NoneType' … AcquireNextFrame）：
  先重建一次，还是这样就这次记录改用 mss（重建截屏对象时也不回 dxcam）；出错几秒又好了不管；本来就是 mss 时不换
- 记录程序很久没看到游戏（NoGameWatch）：对局中 3 分钟没认出自己的界面和任何画面、Apex 在前台 → 写一行、重建截屏对象；
  这中间 dxcam 访问丢失过 → 要求新开记录程序；切出去、不在对局中时不管，每段只做一次；
  Evo 自己卡住（两张隔了 5 秒以上）的时间最多算 5 秒（2026-12-02 日志 EU8PH6），一直很慢时照样会重建
- 处理一张画面特别慢（SlowFrames）：超过 10 秒写一行慢在哪几步、CPU 用了多少；每 5 分钟的「占用」写这一段最慢的一张
- dxcam 自己恢复截屏的说明也写进日志，访问丢失单独数
- 真的抓一个小窗口：尺寸是窗口里面的大小（不含标题栏），颜色对（Windows 10 上跳过）

运行：python tests/test_wgc_capture.py
"""

import ctypes
import logging
import subprocess
import sys
import time
from datetime import datetime
from unittest import mock

from fake_game import _TEMP, report  # 要在项目代码之前导入（设置临时数据文件夹）

import numpy as np  # noqa: E402
import cv2  # noqa: E402

import app_settings  # noqa: E402
import capture  # noqa: E402
import live_collect  # noqa: E402
import panel_app  # noqa: E402
import recorder  # noqa: E402
import storage  # noqa: E402
import wgc_capture  # noqa: E402
import wgc_winrt  # noqa: E402

GOOD = np.full((90, 160, 3), 120, np.uint8)
DARK = np.zeros((90, 160, 3), np.uint8)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeWindowCamera:
    """假的只抓窗口：按 frames 依次给（"error" = 出错，"gone" = 窗口没了），给完了一直给最后一张。"""

    opened = []

    def __init__(self, hwnd, frames=None):
        self.hwnd, self.frames = hwnd, list(frames if frames is not None else [GOOD])
        self.width, self.height, self.notes, self.released = 160, 90, [], False
        FakeWindowCamera.opened.append(self)

    def grab(self, new_frame_only=True):
        item = self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]
        if isinstance(item, str) and item == "error":
            raise OSError("测试：显卡重置")
        if isinstance(item, str) and item == "gone":
            raise wgc_capture.WindowGone("测试：窗口没了")
        return item

    def release(self):
        self.released = True


class FakeScreen:
    def __init__(self, method="dxcam"):
        self.method, self.width, self.height, self.released = method, 2560, 1440, False

    def grab(self, new_frame_only=True):
        return DARK

    def release(self):
        self.released = True


def make(window, build=26200, frames=None, front=lambda: True, screen_error=None, prefer=wgc_capture.WINDOW):
    """建一个用假东西的 GameCamera。window：list，window[0] 是现在 Apex 的窗口句柄（None = 没有）。
    prefer：设置页的截屏方式（字符串，或者每次问都调用一下的函数；None = 真的读设置）。"""
    logs, clock, screens = [], Clock(), []

    def open_screen(log, restart):
        if screen_error is not None:
            raise screen_error
        screens.append((FakeScreen(), restart))
        return screens[-1][0], {"截法": "dxcam"}

    ask = prefer if prefer is None or callable(prefer) else (lambda: prefer)
    cam = wgc_capture.GameCamera(logs.append, prefer=ask, find_window=lambda: window[0], in_front=front, clock=clock,
                                 build=build, open_window=lambda hwnd: FakeWindowCamera(hwnd, frames),
                                 open_screen=open_screen)
    return cam, logs, clock, screens


def tick(cam, clock, seconds=0.3, times=1):
    frame = None
    for _ in range(times):
        clock.now += seconds
        frame = cam.grab()
    return frame


def rules_checks():
    out = {}
    out["Windows 11（版本号 22631、26200）：能只抓窗口"] = (wgc_capture.supported(22631) == (True, None)
                                                  and wgc_capture.supported(26200)[0])
    ok, why = wgc_capture.supported(19045)
    out[f"Windows 10（19045）：不用，原因是黄框关不掉（{why}）"] = not ok and "黄框" in why
    ok, why = wgc_capture.supported(17763)
    out[f"太旧的 Windows（17763）：抓不了窗口（{why}）"] = not ok and "1903" in why
    # 窗口模式：外框 (100, 100)–(1702, 1032)，客户区 (101, 131)–(1701, 1031)（标题栏 31、边框 1）
    out["窗口模式：去掉标题栏和边框"] = wgc_capture.client_box((100, 100, 1702, 1032), (101, 131, 1701, 1031),
                                                     (1602, 932)) == (1, 31, 1600, 900)
    out["全屏、无边框窗口：整张"] = wgc_capture.client_box((0, 0, 2560, 1440), (0, 0, 2560, 1440),
                                                (2560, 1440)) == (0, 0, 2560, 1440)
    out["读不到客户区（最小化等）：整张"] = wgc_capture.client_box((0, 0, 800, 600), None, (800, 600)) == (0, 0, 800, 600)
    out["客户区比抓到的画面还大（窗口正在变大小）：不越界"] = wgc_capture.client_box(
        (0, 0, 1000, 700), (0, 30, 1280, 750), (1000, 700)) == (0, 30, 1000, 670)
    return out


def choice_checks():
    """设置页的截屏方式：默认截整个屏幕；选了只抓窗口才只抓；记录中途改了几秒内换过去。"""
    out = {}
    default = wgc_capture.choice()
    app_settings.set_value(wgc_capture.SETTING_KEY, "window")
    picked = wgc_capture.choice()
    app_settings.set_value(wgc_capture.SETTING_KEY, "乱写的")
    bogus = wgc_capture.choice()
    app_settings.set_value(wgc_capture.SETTING_KEY, wgc_capture.SCREEN)
    out[f"设置：没选过是截整个屏幕，选了只抓窗口是只抓窗口，不认识的当截整个屏幕（{default}、{picked}、{bogus}）"] = (
        default == bogus == "screen" and picked == "window")

    window = [111]
    opened = len(FakeWindowCamera.opened)
    cam, logs, clock, screens = make(window, prefer=None)  # 真的读设置（上面改回了截整个屏幕）
    tick(cam, clock, seconds=6, times=3)
    out[f"默认截整个屏幕：Apex 的窗口在也不去只抓，日志写着（{logs}）"] = (
        cam.method == "dxcam" and len(FakeWindowCamera.opened) == opened and len(screens) == 1
        and screens[0][1] is True and logs == ["截屏：截整个主显示器（dxcam；设置页的截屏方式是\"截整个屏幕\"）"])

    try:
        make([111], screen_error=capture.NeedRestart("测试：刚设成节能"), prefer="screen")
        restarted = False
    except capture.NeedRestart:
        restarted = True
    out["截整个屏幕时 dxcam 要新开记录程序（刚设成「节能」）：照旧抛出 NeedRestart"] = restarted

    want = ["screen"]
    cam, logs, clock, screens = make(window, prefer=lambda: want[0])
    want[0] = "window"
    tick(cam, clock, times=10)  # 3 秒：还没到看设置的时候
    still = cam.method
    tick(cam, clock, times=10)
    out[f"记录中途改成只抓窗口：5 秒内换过去，截整个屏幕的关掉（{logs[1:]}）"] = (
        still == "dxcam" and cam.method == "wgc" and screens[0][0].released
        and logs[1] == "截屏：设置页改成了\"只抓 Apex 的窗口\"" and "截屏：只抓 Apex 的窗口（Windows Graphics Capture" in logs[2])
    want[0] = "screen"
    tick(cam, clock, seconds=6)
    out[f"又改回截整个屏幕：换回去，只抓窗口的关掉（{logs[-1]}）"] = (
        cam.method == "dxcam" and FakeWindowCamera.opened[-1].released
        and logs[-1] == "截屏：设置页改成了\"截整个屏幕\"，换成截整个主显示器（dxcam）")
    out[f"\"本次记录\"写用了哪几种（{cam.summary()}）"] = cam.summary() == "截屏用了 只抓 Apex 的窗口、dxcam"

    window = [None]
    want = ["screen"]
    cam, logs, clock, screens = make(window, prefer=lambda: want[0])
    want[0] = "window"
    tick(cam, clock, seconds=6)
    no_window = cam.method
    window[0] = 222
    tick(cam, clock, seconds=6)
    out[f"改成只抓窗口时还没有 Apex 的窗口：先照旧截整个屏幕，窗口出来了换过去（{logs[1:]}）"] = (
        no_window == "dxcam" and "还没找到 Apex 的窗口" in logs[2] and cam.method == "wgc" and cam.hwnd == 222)

    want = ["screen"]
    cam, logs, clock, screens = make([111], build=19045, prefer=lambda: want[0])
    want[0] = "window"
    tick(cam, clock, seconds=6)
    tick(cam, clock, seconds=6)
    out[f"Windows 10 上改成只抓窗口：照旧截整个屏幕，说一次为什么（{logs[1:]}）"] = (
        cam.method == "dxcam" and len(logs) == 2 and "黄框" in logs[1] and "照旧截整个主显示器" in logs[1])

    want = ["window"]
    cam, logs, clock, screens = make([111], frames=["error"], prefer=lambda: want[0])
    tick(cam, clock, seconds=6, times=3)  # 出错 3 次：这次记录不再用
    blocked = cam.blocked is not None
    want[0] = "screen"
    tick(cam, clock, seconds=6)
    want[0] = "window"
    opened = len(FakeWindowCamera.opened)
    tick(cam, clock, seconds=6)
    out["只抓窗口出错太多次不再用以后，玩家在设置页重新选了只抓窗口：再试一次"] = (
        blocked and len(FakeWindowCamera.opened) == opened + 1)

    def broken():
        raise OSError("测试：设置文件读不了")

    cam, logs, clock, screens = make([111], prefer=broken)
    tick(cam, clock, seconds=6)
    out["读设置出错：当作截整个屏幕，之后读不了也照旧，不报错"] = cam.method == "dxcam"

    cam, logs, clock, screens = make([111], prefer="screen")
    opened = len(FakeWindowCamera.opened)
    cam.reset("对局中很久没看到游戏")
    out[f"截整个屏幕时重建：只重建截整个屏幕的，不去只抓窗口（{logs[-1]}）"] = (
        cam.method == "dxcam" and len(screens) == 2 and screens[0][0].released and screens[1][1] is False
        and len(FakeWindowCamera.opened) == opened and "对局中很久没看到游戏，重新建截屏对象" in logs[-1])
    return out


def panel_checks():
    """设置页"识别"一栏的"截屏方式"下拉框。"""
    out = {}
    panel_app.app.config["DB"] = str(_TEMP / "panel.db")
    storage.connect(panel_app.app.config["DB"]).close()
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    page = client.get("/settings").get_data(as_text=True)
    out["设置页：有\"截屏方式\"下拉框，默认截整个屏幕（推荐），改了就存"] = (
        'for="capture-select"' in page and '<option value="screen" selected>截整个屏幕（推荐）</option>' in page
        and 'id="capture-form" data-autosave' in page and 'id="capture-status"' in page)
    saved = client.post("/settings/capture-method", data={"token": token, "method": "window"}, follow_redirects=True)
    out["选只抓窗口保存：记进设置，页面上选中，顶部提示"] = (
        app_settings.get(wgc_capture.SETTING_KEY) == "window" and wgc_capture.choice() == "window"
        and '<option value="window" selected>只抓 Apex 的窗口</option>' in saved.get_data(as_text=True)
        and "截屏方式已改成&#34;只抓 Apex 的窗口&#34;" in saved.get_data(as_text=True))
    quick = client.post("/settings/capture-method", data={"token": token, "method": "screen"},
                        headers={"X-Evo-Fetch": "1"})
    out["改了就存（X-Evo-Fetch）：回 JSON、不跳页面"] = (
        quick.status_code == 200 and quick.get_json() == {"ok": True, "text": "已保存：正在记录的话，几秒内就换过去", "reload": False}
        and wgc_capture.choice() == "screen")
    out["不认识的值：拒绝"] = client.post("/settings/capture-method", data={"token": token, "method": "gdi"}).status_code == 400
    out["没带口令：拒绝"] = client.post("/settings/capture-method", data={"method": "window"}).status_code != 302

    old = recorder.window_capture_has_border
    recorder.window_capture_has_border = lambda build=None: True  # 当作 Windows 10
    app_settings.set_value(wgc_capture.SETTING_KEY, "window")  # 数据文件夹从 Windows 11 的电脑上搬过来的
    try:
        win10 = client.get("/settings").get_data(as_text=True)
        app_settings.set_value(wgc_capture.SETTING_KEY, "screen")
        refused = client.post("/settings/capture-method", data={"token": token, "method": "window"},
                              headers={"X-Evo-Fetch": "1"})
    finally:
        recorder.window_capture_has_border = old
    out["Windows 10：只抓窗口那一项是灰的、写着用不了，设置里存着只抓窗口也显示截整个屏幕；硬要存也不存"] = (
        '<option value="window" disabled>只抓 Apex 的窗口（Windows 10 上用不了）</option>' in win10
        and '<option value="screen" selected>' in win10
        and refused.status_code == 400 and "黄框" in refused.get_json()["text"] and wgc_capture.choice() == "screen")
    return out


def camera_checks():
    out = {}
    window = [111]
    cam, logs, clock, screens = make(window)
    frame = tick(cam, clock)
    out[f"找到了 Apex 的窗口：只抓窗口，不建截整个屏幕的（{logs}）"] = (
        cam.method == "wgc" and cam.label == "只抓 Apex 的窗口" and frame is GOOD and screens == []
        and "截屏：只抓 Apex 的窗口（Windows Graphics Capture，游戏画面 160×90）" in logs[0])

    cam, logs, clock, screens = make([111], build=19045)
    out[f"Windows 10：截整个屏幕，日志写着黄框关不掉；第一次建的时候可以要求新开记录程序（{logs}）"] = (
        cam.method == "dxcam" and cam.label == "dxcam" and screens[0][1] is True and len(logs) == 1
        and "没有只抓 Apex 的窗口（Windows 10 上只抓窗口时屏幕上会有一圈黄框" in logs[0] and tick(cam, clock) is DARK)

    try:
        make([None], screen_error=capture.NeedRestart("测试：刚设成节能"))
        restarted = False
    except capture.NeedRestart:
        restarted = True
    out["没找到窗口、dxcam 要新开记录程序（刚设成「节能」）：照旧抛出 NeedRestart"] = restarted

    window = [None]
    cam, logs, clock, screens = make(window)
    first = tick(cam, clock)
    window[0] = 222
    tick(cam, clock, times=10)  # 3 秒：还没到再找的时候
    still = cam.method
    tick(cam, clock, times=10)
    out[f"刚启动没找到窗口：先截整个屏幕，过 5 秒再找，窗口出来了换成只抓窗口、截整个屏幕的关掉（{logs}）"] = (
        first is DARK and "还没找到 Apex 的窗口，过几秒再找" in logs[0] and still == "dxcam" and cam.method == "wgc"
        and cam.hwnd == 222 and screens[0][0].released)

    window[0] = 333
    tick(cam, clock, seconds=6)
    out["Apex 换了窗口：跟着换"] = cam.method == "wgc" and cam.hwnd == 333 and FakeWindowCamera.opened[-2].released
    window[0] = None
    tick(cam, clock, seconds=6)
    out[f"窗口没了：截整个屏幕，日志写着（{logs[-1]}）"] = (
        cam.method == "dxcam" and "Apex 的窗口没了，先截整个主显示器（dxcam），过几秒再找" in logs[-1])
    out[f"\"本次记录\"写用了哪几种（{cam.summary()}）"] = cam.summary() == "截屏用了 只抓 Apex 的窗口、dxcam"

    cam, logs, clock, screens = make([111], frames=[GOOD, "gone", GOOD])
    tick(cam, clock)
    got = tick(cam, clock)
    out[f"抓的时候发现窗口没了（找窗口还是旧的，又建一次）：这张不给（{logs}）"] = got is None and cam.method == "wgc"

    window = [111]
    cam, logs, clock, screens = make(window, frames=["error"])
    got = tick(cam, clock)
    out[f"只抓窗口出错：这张就从截整个屏幕拿，日志写着出错和\"过几秒再试\"（{logs[-1]}）"] = (
        got is DARK and cam.method == "dxcam" and "只抓 Apex 的窗口出错（OSError: 测试：显卡重置），改成截整个主显示器（dxcam），过几秒再试"
        in logs[-1] and screens[0][1] is False)
    tick(cam, clock, seconds=6)
    tick(cam, clock, seconds=6)
    out[f"出错 3 次：这次记录不再用只抓窗口（{logs[-1]}）"] = (
        cam.blocked is not None and "这次记录不再用只抓窗口" in logs[-1] and cam.fallbacks == 3)
    opened = len(FakeWindowCamera.opened)
    tick(cam, clock, seconds=6)
    out["不再用以后不再去建"] = len(FakeWindowCamera.opened) == opened and cam.method == "dxcam"

    front = [False]
    cam, logs, clock, screens = make([111], frames=[GOOD] + [None] * 400, front=lambda: front[0])
    tick(cam, clock, times=200)  # 60 秒没有新画面，Apex 不在前台（切出去、最小化）
    away = cam.method
    front[0] = True
    tick(cam, clock, times=50)  # 回到前台 15 秒
    back = cam.method
    tick(cam, clock, times=50)
    out[f"切出去时没有新画面不算；回到前台 20 秒还是没有：退回截整个屏幕、不再用（{logs[-1]}）"] = (
        away == "wgc" and back == "wgc" and cam.method == "dxcam" and cam.blocked
        and "已经 20 秒没截到画面（Apex 一直在前台，可能是独占全屏），改成截整个主显示器（dxcam），这次记录不再用只抓窗口" in logs[-1])

    cam, logs, clock, screens = make([111], frames=[GOOD] + [DARK] * 100 + [GOOD] * 5)
    tick(cam, clock, times=110)
    out["全黑一会儿（30 秒以内，比如加载）又有画面：照旧只抓窗口"] = cam.method == "wgc"

    cam, logs, clock, screens = make([111])
    cam.reset("对局中很久没看到游戏")
    out[f"重建：重新找窗口、重新只抓（{logs[-2:]}）"] = (
        cam.method == "wgc" and FakeWindowCamera.opened[-2].released
        and "对局中很久没看到游戏，重新找 Apex 的窗口、重新开始只抓窗口" in logs[-2])
    cam.release()
    out["用完：都关掉"] = FakeWindowCamera.opened[-1].released and cam.wgc is None
    return out


class BrokenScreen(FakeScreen):
    """坏掉的 dxcam（2026-12-05 群友日志：恢复失败以后每张都报这个）；good_after：截这么多次以后又好了（None = 一直坏）。"""

    def __init__(self, method="dxcam", good_after=None):
        super().__init__(method)
        self.calls, self.good_after = 0, good_after

    def grab(self, new_frame_only=True):
        self.calls += 1
        if self.good_after is not None and self.calls > self.good_after:
            return GOOD
        raise AttributeError("'NoneType' object has no attribute 'AcquireNextFrame'")

    def release(self):
        self.released = True
        raise RuntimeError("测试：坏掉的 dxcam 关的时候也出错")


def screen_error_checks():
    """截整个屏幕时 dxcam 一直出错：先重建一次，还是这样就这次记录改用 mss。"""
    out = {}

    def make_screen(screens, mss_frames=None):
        """screens：每次建截整个屏幕的对象时依次给的 (对象, 截法)。返回 (cam, logs, clock, 建过的, 建过的 mss)。"""
        logs, clock, built, msses = [], Clock(), [], []

        def open_screen(log, restart):
            screen, method = screens.pop(0)
            built.append(screen)
            return screen, {"截法": method}

        def open_mss():
            msses.append(FakeScreen("mss"))
            return msses[-1]

        cam = wgc_capture.GameCamera(logs.append, prefer=lambda: wgc_capture.SCREEN, find_window=lambda: None,
                                     in_front=lambda: True, clock=clock, build=26200, open_screen=open_screen,
                                     open_mss=open_mss)
        return cam, logs, clock, built, msses

    def grab_all(cam, clock, seconds=1.0, times=1):
        got, errors = [], []
        for _ in range(times):
            clock.now += seconds
            try:
                got.append(cam.grab())
            except Exception as e:  # noqa: BLE001 和记录程序一样：出错这一张跳过
                errors.append(f"{type(e).__name__}: {e}")
        return got, errors

    cam, logs, clock, built, msses = make_screen([(BrokenScreen(), "dxcam"), (BrokenScreen(), "dxcam")])
    _, early = grab_all(cam, clock, times=5)  # 第 1 张出错起算，到第 5 张才 4 秒
    before = (len(built), cam.method, list(logs))
    _, errors1 = grab_all(cam, clock)  # 5 秒：重建
    rebuilt = (len(built), cam.method, built[0].released)
    _, errors2 = grab_all(cam, clock, times=6)  # 重建的也一直坏：再 5 秒改用 mss
    got, errors3 = grab_all(cam, clock, times=3)
    out[f"dxcam 每张都出错，4 秒以内照旧只是跳过（{before[2][1:]}）"] = (
        len(early) == 5 and before[:2] == (1, "dxcam") and len(before[2]) == 1)
    out[f"一直出错满 5 秒：关掉坏的（关的时候出错也不要紧）、重建一次，日志写着（{logs[1]}）"] = (
        rebuilt == (2, "dxcam", True) and len(errors1) == 1
        and "截屏：dxcam 连续 5 秒每张都出错（AttributeError: 'NoneType' object has no attribute 'AcquireNextFrame'），"
            "重新建截屏对象" in logs[1])
    out[f"重建的还是一直出错：这次记录改用 mss，之后截得到（{logs[-1]}）"] = (
        cam.method == "mss" and cam.label == "mss" and len(msses) == 1 and built[1].released
        and len(errors2) == 6 and errors3 == [] and all(f is DARK for f in got)
        and "dxcam 重建以后还是连续 5 秒每张都出错" in logs[-1] and "这次记录改用 mss" in logs[-1])
    out[f"\"本次记录\"写着中途改用 mss（{cam.summary()}）"] = (
        cam.summary() == "截屏用了 dxcam、mss（dxcam 一直出错，中途改用 mss）")
    cam.reset("对局中很久没看到游戏")
    out["改用 mss 以后，很久没看到游戏重建截屏对象时也不再回 dxcam"] = (
        cam.method == "mss" and len(built) == 2 and len(msses) == 2 and msses[0].released)

    cam, logs, clock, built, msses = make_screen([(BrokenScreen(), "dxcam"), (FakeScreen(), "dxcam")])
    got, errors = grab_all(cam, clock, times=10)
    out[f"重建一次就好了：照旧用 dxcam，不换 mss（{logs[1:]}）"] = (
        cam.method == "dxcam" and len(built) == 2 and msses == [] and len(errors) == 6 and got[-1] is DARK
        and len(logs) == 2 and cam.summary() == "截屏用了 dxcam")

    cam, logs, clock, built, msses = make_screen([(BrokenScreen(), "dxcam"), (FakeScreen("mss"), "mss")])
    grab_all(cam, clock, times=8)
    out["重建时 dxcam 建不起来（capture.open_camera 自己换了 mss）：就用它，不算\"中途改用\""] = (
        cam.method == "mss" and msses == [] and cam.dxcam_broken is None and cam.summary() == "截屏用了 dxcam、mss")

    cam, logs, clock, built, msses = make_screen([(BrokenScreen(good_after=3), "dxcam")])
    grab_all(cam, clock, times=3)
    grab_all(cam, clock, times=3)  # 又截到了：从头算
    grab_all(cam, clock, seconds=0.3, times=40)
    out["出错几秒又截到了（切分辨率等）：不重建"] = len(built) == 1 and len(logs) == 1 and cam.method == "dxcam"

    cam, logs, clock, built, msses = make_screen([(BrokenScreen(), "dxcam")])
    grab_all(cam, clock, times=3)
    timing = cam.screen_error_since
    cam.screen.good_after = 3  # 第 4 张好了
    got, errors = grab_all(cam, clock)
    out["截到一张就清掉出错的计时"] = timing == 1001.0 and errors == [] and cam.screen_error_since is None

    cam, logs, clock, built, msses = make_screen([(BrokenScreen("mss"), "mss")])
    _, errors = grab_all(cam, clock, times=30)
    out["本来就是 mss 时一直出错（锁屏时 BitBlt 失败等）：不换、不重建，只是跳过"] = (
        len(errors) == 30 and len(built) == 1 and len(logs) == 1 and cam.method == "mss")
    return out


def no_game_checks():
    out = {}
    t0 = datetime(2026, 11, 30, 14, 28, 23)
    logs, asked = [], []

    def front():
        asked.append(1)
        return True

    watch = live_collect.NoGameWatch(logs.append, in_front=front)
    got = [watch.update(True, True, 0, t0)]
    got += [watch.update(False, True, s, t0, label="只抓 Apex 的窗口") for s in range(1, 179)]
    early = [g for g in got if g]
    got = [watch.update(False, True, s, t0, label="只抓 Apex 的窗口") for s in range(181, 400)]
    out[f"对局中 3 分钟没看到游戏、Apex 在前台：写一行、重建截屏对象，这一段只做一次（{logs}）"] = (
        early == [] and got.count("reset") == 1 and len(logs) == 1 and "对局中已经 3 分钟没看到游戏" in logs[0]
        and "截屏：只抓 Apex 的窗口" in logs[0] and len(asked) == 1)
    watch.update(True, True, 400, t0)
    again = [watch.update(False, True, s, t0) for s in range(401, 600)]
    out["又看到游戏以后从头算"] = again.count("reset") == 1

    logs = []
    watch = live_collect.NoGameWatch(logs.append, in_front=lambda: True)
    watch.update(True, True, 0, t0, losses=1)
    got = [watch.update(False, True, s, t0, losses=3, label="dxcam") for s in range(1, 200)]
    out[f"这中间 dxcam 访问丢失过：要求新开记录程序（{logs}）"] = (
        got.count("restart") == 1 and "这中间截屏访问丢失过" in logs[0])

    asked = []
    watch = live_collect.NoGameWatch(logs.append, in_front=lambda: asked.append(1) or False)
    watch.update(True, True, 0, t0)
    got = [watch.update(False, True, s / 10, t0) for s in range(10, 3000)]  # 每 0.1 秒一张，到 300 秒
    out[f"切出去了（不在前台）：不管，最多每 30 秒问一次（问了 {len(asked)} 次）"] = not any(got) and len(asked) == 4

    watch = live_collect.NoGameWatch(logs.append, in_front=lambda: True)
    watch.update(True, False, 0, t0)
    got = [watch.update(False, False, s, t0) for s in range(1, 400)]
    out["不在对局中（大厅里逛商店等）：不管"] = not any(got)

    # 2026-12-02 日志 EU8PH6：认出开局画面的那一张，上一局收尾拖了 5 分钟，卡完只看了半分钟
    logs = []
    watch = live_collect.NoGameWatch(logs.append, in_front=lambda: True)
    watch.update(True, True, 0, t0)
    got = [watch.update(False, True, 285 + s, t0, label="只抓 Apex 的窗口") for s in range(0, 31)]
    calm = not any(got)
    got = [watch.update(False, True, 315 + s, t0, label="只抓 Apex 的窗口") for s in range(1, 200)]
    out[f"Evo 自己卡了 5 分钟、卡完半分钟没认出：不算 5 分钟，不重建；真看满 3 分钟才重建，日志写明卡住的没算（{logs}）"] = (
        calm and got.count("reset") == 1 and got.index("reset") >= 140 and len(logs) == 1
        and "对局中已经 3 分钟没看到游戏" in logs[0] and "没在看画面的 5 分钟没算进去" in logs[0])

    watch = live_collect.NoGameWatch(logs.append, in_front=lambda: True)
    watch.update(True, True, 0, t0)
    got = [watch.update(False, True, s * 6, t0) for s in range(1, 60)]  # 一直很慢：每 6 秒才处理完一张
    out["一直很慢（每 6 秒一张）：每张最多算 5 秒，照样会重建"] = got.count("reset") == 1 and got.index("reset") == 35
    return out


def slow_frame_checks():
    out = {}
    clock, cpu, logs = [100.0], [5.0], []
    slow = live_collect.SlowFrames(logs.append, clock=lambda: clock[0], cpu=lambda: cpu[0])

    def step(name, seconds, used=0.0):
        clock[0] += seconds
        cpu[0] += used
        slow.lap(name)

    slow.start()
    step("截屏", 0.02)
    step("认画面", 0.05)
    step("对局中的数据", 20, 1.0)
    step("经验值页、开局和上一局收尾", 290, 2.0)
    took = slow.finish()
    line = logs[0] if logs else ""
    out[f"一张处理了 310 秒：写一行，慢的几步从慢到快，写 CPU 用了多少、其余时间在等（{line}）"] = (
        len(logs) == 1 and round(took) == 310 and "这一张处理了 310 秒" in line
        and "慢在：经验值页、开局和上一局收尾 290 秒、对局中的数据 20 秒；" in line and "认画面" not in line
        and "CPU 用了 3.0 秒" in line and "其余时间在等" in line)

    logs.clear()
    slow.start()
    step("截屏", 0.02)
    step("认画面", 0.3, 0.3)
    out["平时一张不到 1 秒：不写"] = round(slow.finish(), 2) == 0.32 and logs == []

    slow.start()
    step("认画面", 12, 11.5)
    slow.finish()
    out[f"一直在算（CPU 跟时间差不多）：不说在等（{logs}）"] = len(logs) == 1 and "其余时间在等" not in logs[0]

    logs = []
    usage = live_collect.Usage(logs.append)
    usage.tick(10, True, took=0.3)
    usage.tick(11, True, took=285.4)
    usage.mark = (live_collect.perf_counter() - 420, live_collect.process_time())
    usage.tick(12, True, took=0.2)
    first = logs[0] if logs else ""
    usage.mark = (live_collect.perf_counter() - 300, live_collect.process_time())
    usage.tick(13, True, took=0.4)
    second = logs[1] if len(logs) > 1 else ""
    out[f"每 5 分钟的「占用」：这一段最慢的一张超过 1 秒才写，写完从头算（{first} / {second}）"] = (
        len(logs) == 2 and "最慢的一张 285 秒" in first and "最慢的一张" not in second)
    return out


def dxcam_log_checks():
    logs, clock = [], [100.0]
    handler = capture.DxcamWarnings.attach(logs.append, clock=lambda: clock[0])
    try:
        logging.getLogger("dxcam.core.dxgi_duplicator").warning(
            "Desktop duplication access loss/system transition detected (HRESULT=0x%08X). "
            "Triggering output-change recovery.", 0x887A0026)
        logging.getLogger("dxcam.dxcam").warning("Output change/access loss detected (backend=%s, output=%dx%d).",
                                                 "dxgi", 2560, 1440)
        logging.getLogger("dxcam.dxcam").info("Output recovery: %dx%d@%d -> %dx%d@%d, region=%s.",
                                              2560, 1440, 0, 2560, 1440, 0, (0, 0, 2560, 1440))
        logging.getLogger("dxcam.dxcam").info("Dropping released DXCamera instance for device=%s.", 0)
    finally:
        handler.detach()
    return {f"dxcam 恢复截屏的说明也写进日志，别的普通信息不写；访问丢失单独数（{logs}）": (
        len(logs) == 3 and logs[2].endswith("dxcam 恢复：Output recovery: 2560x1440@0 -> 2560x1440@0, region=(0, 0, 2560, 1440).")
        and handler.count == 2 and handler.losses == 2)}


WINDOW = """
import tkinter as tk
root = tk.Tk()
root.title("Evo WGC test")
root.geometry("400x300+120+120")
root.configure(bg="#3366cc")
root.mainloop()
"""


def real_checks():
    ok, why = wgc_capture.supported()
    if not ok:
        print(f"（跳过真的抓窗口：{why}）")
        return {}
    user32 = ctypes.windll.user32
    proc = subprocess.Popen([sys.executable, "-I", "-c", WINDOW])
    try:
        hwnd = 0
        for _ in range(100):
            hwnd = user32.FindWindowW(None, "Evo WGC test")
            if hwnd:
                break
            time.sleep(0.1)
        time.sleep(0.8)
        cam = wgc_capture.WgcWindowCamera(hwnd)
        frame = None
        for _ in range(40):
            frame = cam.grab()
            if frame is not None:
                break
            time.sleep(0.05)
        size = cam._client_size()
        cam.release()
    finally:
        proc.kill()
        proc.wait(timeout=10)
    shape = None if frame is None else frame.shape
    color = None if frame is None else frame[shape[0] // 2, shape[1] // 2].tolist()
    return {f"真的抓一个小窗口：大小是窗口里面的（{shape}，客户区 {size}），颜色对（{color}，应为 [204, 102, 51]）": (
        frame is not None and size is not None and shape[:2] == (size[1], size[0])
        and all(abs(a - b) <= 2 for a, b in zip(color, [204, 102, 51])))}


def collect_threads_checks():
    """从真正的采集入口启动：截屏对象建立前就限制线程，重开记录也生效。"""
    checks = {}
    previous = cv2.getNumThreads()

    class StopBeforeCapture(Exception):
        pass

    def open_camera(log):
        checks[f"从 {start_threads} 个线程启动记录，建截屏对象前 OpenCV 已限制为单线程"] = cv2.getNumThreads() == 1
        raise StopBeforeCapture

    try:
        for start_threads in (4, 2):
            cv2.setNumThreads(start_threads)
            with mock.patch.object(wgc_capture, "GameCamera", side_effect=open_camera):
                try:
                    live_collect.collect(log=lambda text: None)
                except StopBeforeCapture:
                    pass
        # 和玩家同尺寸的帧：线程数变化不能改变交给识别的像素。
        bgra = np.random.default_rng(67).integers(0, 256, (1600, 2560, 4), dtype=np.uint8)
        cv2.setNumThreads(4)
        parallel = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
        cv2.setNumThreads(1)
        serial = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
        checks["2560×1600 的截图转色，单线程和多线程逐像素一致"] = np.array_equal(parallel, serial)
    finally:
        cv2.setNumThreads(previous)
    return checks


def module_split_checks():
    """纯拆分边界契约：wgc_winrt 不回导 wgc_capture/capture/recorder，且导入时不提前拉起 dxcam。"""
    import ast
    from pathlib import Path
    import wgc_winrt

    tree = ast.parse(Path(wgc_winrt.__file__).read_text(encoding="utf-8"), filename="wgc_winrt.py")
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    top_mods = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_mods.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_mods.add(node.module.split(".")[0])
    return {
        "拆分边界：wgc_winrt 不回导 wgc_capture/capture/recorder，顶层不提前导入 dxcam": (
            not (mods & {"wgc_capture", "capture", "recorder"})
            and "dxcam" not in top_mods
            and wgc_capture.WgcWindowCamera is wgc_winrt.WgcWindowCamera
            and wgc_capture.WindowGone is wgc_winrt.WindowGone
        ),
    }


def wgc_tuning_contract_checks():
    """契约测试：WGC 限频 250ms 对齐主循环采样，且保持 20 秒无帧回退阈值（前台 8–20 秒内恢复不回退）。"""
    import inspect

    out = {}
    default_ms = inspect.signature(wgc_winrt.WgcWindowCamera.__init__).parameters["min_update_ms"].default
    out["契约：WGC 限频调整为 250ms（Win11 24H2+ 生效）且保持 INTERVAL_BUILD 与 FRESH_WAIT 不变"] = (
        wgc_winrt.MIN_UPDATE_MS == 250
        and wgc_capture.MIN_UPDATE_MS == 250
        and default_ms == 250
        and int(default_ms * 10000) == 2500000
        and wgc_winrt.INTERVAL_BUILD == 26100
        and wgc_winrt.FRESH_WAIT == 0.05
    )

    cam, _, clock, screens = make([111], build=26100, frames=[GOOD] + [None] * 50 + [GOOD] * 5, front=lambda: True)
    tick(cam, clock, times=1)
    tick(cam, clock, times=50)  # 前台连续 15 秒无新画面 位于 8–20 秒区间内
    mid_method, mid_blocked = cam.method, cam.blocked
    tick(cam, clock, times=5)  # 画面正常恢复
    out["契约：NO_FRAME_SECONDS 保持 20 秒，前台 8–20 秒内画面正常恢复不应回退"] = (
        wgc_capture.GameCamera.NO_FRAME_SECONDS == 20
        and mid_method == "wgc"
        and mid_blocked is None
        and cam.method == "wgc"
        and cam.blocked is None
        and cam.front_since is None
        and screens == []
    )
    return out


def switch_single_find_contract_checks():
    """契约测试：SCREEN 切 WINDOW 同轮只查一次窗口且只建连一次，瞬时失败保留 3 次间隔（10 秒）容错。"""
    out = {}

    def open_screen_stub(log, restart):
        return FakeScreen(), {"截法": "dxcam"}

    # 路径一：切到 WINDOW 时 open_window 瞬时失败
    logs, clock = [], Clock()
    want = [wgc_capture.SCREEN]
    find_calls, open_calls = [], []

    def find_window_fail():
        find_calls.append(clock())
        return 111

    def open_window_fail(hwnd):
        open_calls.append((clock(), hwnd))
        raise OSError("测试：WGC 瞬时建连失败")

    cam = wgc_capture.GameCamera(
        logs.append,
        prefer=lambda: want[0],
        find_window=find_window_fail,
        in_front=lambda: True,
        clock=clock,
        build=26200,
        open_window=open_window_fail,
        open_screen=open_screen_stub,
    )
    want[0] = wgc_capture.WINDOW
    tick(cam, clock, seconds=wgc_capture.GameCamera.CHECK_SECONDS)  # t=1005.0 第 1 次检查
    first_snap = (
        len(find_calls),
        len(open_calls),
        cam.failures,
        cam.blocked,
        cam.method,
        sum("建不起来" in line for line in logs),
    )
    tick(cam, clock, seconds=wgc_capture.GameCamera.CHECK_SECONDS)  # t=1010.0 第 2 次检查
    second_snap = (len(find_calls), len(open_calls), cam.failures, cam.blocked)
    tick(cam, clock, seconds=wgc_capture.GameCamera.CHECK_SECONDS)  # t=1015.0 第 3 次检查
    third_snap = (len(find_calls), len(open_calls), cam.failures, cam.blocked is not None, logs[-1])
    out[f"契约：SCREEN 切 WINDOW 遇瞬时建连失败，单轮仅查窗建连 1 次，满 3 次间隔（10 秒）才停用（{first_snap} / {second_snap}）"] = (
        first_snap == (1, 1, 1, None, "dxcam", 1)
        and second_snap == (2, 2, 2, None)
        and third_snap[:4] == (3, 3, 3, True)
        and "这次记录不再用只抓窗口" in third_snap[4]
        and open_calls[-1][0] - open_calls[0][0] == wgc_capture.GameCamera.CHECK_SECONDS * 2
    )

    # 路径二：切到 WINDOW 时 open_window 正常成功
    logs, clock = [], Clock()
    want = [wgc_capture.SCREEN]
    find_calls, open_calls = [], []

    def find_window_ok():
        find_calls.append(clock())
        return 222

    def open_window_ok(hwnd):
        open_calls.append((clock(), hwnd))
        return FakeWindowCamera(hwnd, [GOOD])

    cam = wgc_capture.GameCamera(
        logs.append,
        prefer=lambda: want[0],
        find_window=find_window_ok,
        in_front=lambda: True,
        clock=clock,
        build=26200,
        open_window=open_window_ok,
        open_screen=open_screen_stub,
    )
    want[0] = wgc_capture.WINDOW
    tick(cam, clock, seconds=wgc_capture.GameCamera.CHECK_SECONDS)
    out[f"契约：SCREEN 切 WINDOW 正常建连时，单轮仅枚举窗口 1 次且建连 1 次（find={len(find_calls)} open={len(open_calls)}）"] = (
        len(find_calls) == 1
        and len(open_calls) == 1
        and cam.method == "wgc"
        and cam.hwnd == 222
        and cam.failures == 0
        and cam.blocked is None
    )
    return out


def window_gone_log_contract_checks():
    """契约测试：WindowGone 后找到窗口但重连失败不输出窗口没了矛盾日志，窗口真消失时照旧输出。"""
    out = {}

    def open_screen_stub(log, restart):
        return FakeScreen(), {"截法": "dxcam"}

    # 路径一：WindowGone 后找到窗口但重连失败（未触顶）
    logs, clock = [], Clock()
    attempts = [0]

    def open_once_then_fail(hwnd):
        attempts[0] += 1
        if attempts[0] == 1:
            return FakeWindowCamera(hwnd, [GOOD, "gone"])
        raise OSError("测试：WindowGone 重连失败")

    cam = wgc_capture.GameCamera(
        logs.append,
        prefer=lambda: wgc_capture.WINDOW,
        find_window=lambda: 111,
        in_front=lambda: True,
        clock=clock,
        build=26200,
        open_window=open_once_then_fail,
        open_screen=open_screen_stub,
    )
    tick(cam, clock)
    logs_before = len(logs)
    got_retry = tick(cam, clock)
    retry_logs = logs[logs_before:]
    out[f"契约：WindowGone 后重连失败（未触顶）仅由 _failed 记录原因，不输出窗口没了矛盾日志（{retry_logs}）"] = (
        got_retry is DARK
        and cam.method == "dxcam"
        and cam.failures == 1
        and cam.blocked is None
        and len(retry_logs) == 1
        and "建不起来" in retry_logs[0]
        and all("Apex 的窗口没了" not in line and "过几秒再找" not in line for line in retry_logs)
    )

    # 路径二：WindowGone 后重连失败并触达 MAX_FAILURES 永久停用 WGC
    logs, clock = [], Clock()
    seq = [
        lambda hwnd: FakeWindowCamera(hwnd, ["error"]),
        lambda hwnd: FakeWindowCamera(hwnd, ["error"]),
        lambda hwnd: FakeWindowCamera(hwnd, [GOOD, "gone"]),
        lambda hwnd: (_ for _ in ()).throw(OSError("测试：WindowGone 重连触顶")),
    ]

    cam = wgc_capture.GameCamera(
        logs.append,
        prefer=lambda: wgc_capture.WINDOW,
        find_window=lambda: 111,
        in_front=lambda: True,
        clock=clock,
        build=26200,
        open_window=lambda hwnd: seq.pop(0)(hwnd),
        open_screen=open_screen_stub,
    )
    tick(cam, clock)  # failures -> 1
    tick(cam, clock, seconds=wgc_capture.GameCamera.CHECK_SECONDS)  # failures -> 2
    tick(cam, clock, seconds=wgc_capture.GameCamera.CHECK_SECONDS)  # 重建成功并抓到 GOOD
    logs_before = len(logs)
    got_blocked = tick(cam, clock)  # 触发 WindowGone 后重连失败 -> failures == 3 且 blocked 置位
    blocked_logs = logs[logs_before:]
    out[f"契约：WindowGone 后重连失败触达 MAX_FAILURES 停用时，不输出过几秒再找矛盾日志（{blocked_logs}）"] = (
        got_blocked is DARK
        and cam.method == "dxcam"
        and cam.failures == wgc_capture.GameCamera.MAX_FAILURES
        and cam.blocked is not None
        and len(blocked_logs) == 1
        and "这次记录不再用只抓窗口" in blocked_logs[0]
        and all("Apex 的窗口没了" not in line and "过几秒再找" not in line for line in blocked_logs)
    )

    # 路径三：WindowGone 后窗口真的消失（find_window 返回 None）
    window = [111]
    cam, logs, clock, _ = make(window, frames=[GOOD, "gone"])
    tick(cam, clock)
    window[0] = None
    logs_before = len(logs)
    got_gone = tick(cam, clock)
    gone_logs = logs[logs_before:]
    out[f"契约：WindowGone 后窗口确实消失时，仍正常退回全屏并输出窗口没了日志（{gone_logs}）"] = (
        got_gone is DARK
        and cam.method == "dxcam"
        and cam.failures == 0
        and cam.blocked is None
        and len(gone_logs) == 1
        and "Apex 的窗口没了" in gone_logs[0]
        and "过几秒再找" in gone_logs[0]
    )
    return out


def main():
    print("截屏方式（wgc_capture.py）：默认截整个屏幕、可选只抓窗口；只抓窗口什么时候退回；很久没看到游戏时重建截屏对象")
    checks = {**module_split_checks(), **rules_checks(), **wgc_tuning_contract_checks(),
              **switch_single_find_contract_checks(), **window_gone_log_contract_checks(),
              **choice_checks(), **panel_checks(), **camera_checks(), **screen_error_checks(),
              **no_game_checks(),
              **slow_frame_checks(), **dxcam_log_checks(),
              **collect_threads_checks(), **real_checks()}
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
