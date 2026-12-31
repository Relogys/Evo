"""Evo 窗口的启动画面（splash.py、app_window.py 的 page_shown / remember_theme、base.html 里调它们的那几句）。

- 颜色、标题栏的尺寸和面板的样式表（style.css）一样：网页换上来时标题栏不跳
- 主题：面板选的深色 / 浅色照用；跟随系统、没记过时看 Windows 的深浅色
- 位置：图标、字、加载条在标题栏下面居中，按 Windows 的缩放比例放大；加载条走动的那一段不出条
- 那行字：assets/splash/ 里的小字体文件真的有 TAGLINE 里的每个字（缺字会画成方框）
- 真的用 WinForms 画一张（不显示窗口）：标题栏、图标、加载条都画上了；拿掉以后控件也没了
- 自定义标题栏的 WinForms 窗体在显示前就有可用的系统最小化命令
- 窗口记主题：只记认得的值，没变就不写 settings.json；网页画好、换主题时会调

运行：python tests/test_splash.py
"""

import ctypes
import inspect
import re
import threading
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fake_game import ROOT, report  # 要在项目代码之前导入（设置临时数据文件夹）
from _bootstrap import panel_css

from PIL import Image, ImageChops, ImageFont  # noqa: E402

import app_window  # noqa: E402
import splash  # noqa: E402

CSS = panel_css()
BASE = (ROOT / "panel" / "templates" / "base.html").read_text(encoding="utf-8")
CSS_NAMES = {"bg": "--bg", "titlebar": "--titlebar-bg", "border": "--border", "muted": "--muted", "track": "--nav-on-bg"}


def css_block(selector):
    start = CSS.index(selector + " {")
    return CSS[start:CSS.index("\n}", start)]


def css_var(block, name):
    return re.search(rf"{re.escape(name)}:\s*(#[0-9A-Fa-f]{{6}})", block).group(1).upper()


def style_checks():
    blocks = {"dark": css_block(':root, [data-theme="dark"]'), "light": css_block('[data-theme="light"]')}
    same = all(splash.THEMES[theme][key].upper() == css_var(blocks[theme], name)
               for theme in blocks for key, name in CSS_NAMES.items())
    titlebar = re.search(r"\.titlebar \{[^}]*height: (\d+)px", CSS).group(1)
    button = re.search(r"\.win-btn \{[^}]*width: (\d+)px", CSS).group(1)
    pad = re.search(r"\.titlebar-drag \{[^}]*gap: (\d+)px; padding-left: (\d+)px", CSS).groups()
    name = re.search(r"\.titlebar-name \{[^}]*font-size: (\d+)px; letter-spacing: (\d+)px", CSS).groups()
    return {
        "两个主题的颜色和 style.css 一样（底色、标题栏、边框、灰字、加载条的底）": same,
        "标题栏高度、按钮宽度、图标和字的间距、EVO 的字号和字间距和 style.css 一样":
        (int(titlebar), int(button), int(pad[0]), int(pad[1]), int(name[0]), int(name[1]))
        == (splash.TITLEBAR_H, splash.WIN_BTN_W, splash.TITLE_GAP, splash.TITLE_PAD,
            splash.TITLE_FONT[1], splash.TITLE_FONT[2]),
    }


def theme_checks():
    with mock.patch.object(splash.winreg, "OpenKey", side_effect=OSError("没有这一项")):
        unreadable = splash.windows_light()
    return {
        "面板选了深色 / 浅色：照用，不管 Windows": splash.resolve_theme("dark", light=True) == "dark"
        and splash.resolve_theme("light", light=False) == "light",
        "跟随系统、没记过、记的值认不得：看 Windows 的深浅色":
        [splash.resolve_theme(c, light=True) for c in ("system", None, "blue")] == ["light"] * 3
        and [splash.resolve_theme(c, light=False) for c in ("system", None, "blue")] == ["dark"] * 3,
        "读不到 Windows 的设置：当深色": unreadable is False,
    }


def layout_checks():
    sizes = {"icon": 48, "tagline": (90, 14)}
    at = splash.layout(1280, 860, 1.0, sizes)
    ix, iy = at["icon"]
    tx, ty = at["tagline"]
    bx, by, bw, bh = at["bar"]
    group_top, group_bottom = iy, by + bh
    hi = splash.layout(1600, 1075, 1.25, {"icon": 60, "tagline": (112, 18)})
    segs = [splash.bar_segment(t / 100, 56) for t in range(0, 300)]
    shown = [s for s in segs if s]
    return {
        "图标、字、加载条左右居中": ix + 24 == 640 and tx + 45 == 640 and bx + bw // 2 == 640,
        "从上到下：图标、字、加载条，中间隔开": iy + 48 < ty and ty + 14 < by,
        "一组东西在标题栏下面上下居中":
        abs((group_top - at["titlebar"]) - (860 - group_bottom)) <= 1 and group_top > at["titlebar"],
        "标题栏 34 像素，三个按钮各 46 像素靠右": at["titlebar"] == 34 and at["buttons"] == [1280 - 138, 1280 - 92, 1280 - 46],
        "缩放 125%：标题栏、按钮、加载条跟着放大，边框还是 1 像素":
        hi["titlebar"] == round(34 * 1.25) and hi["buttons"][2] == 1600 - round(46 * 1.25)
        and hi["bar"][2] == round(splash.BAR_W * 1.25) and hi["line"] == 1,
        "缩放 200%：边框 2 像素": splash.layout(2560, 1720, 2.0, sizes)["line"] == 2,
        "加载条：走动的那一段从不出条，一趟里有在动": all(0 <= a < b <= 56 for a, b in shown)
        and len({a for a, _ in shown}) > 10,
        "加载条：刚开始那一刻还在条外面（从左边进来）": segs[0] is None,
    }


def notdef_mask(font):
    return font.getmask("￿")  # 字体里一定没有的字：画出来的就是"缺字"的样子


def has_glyph(font, ch):
    mask, missing = font.getmask(ch), notdef_mask(font)
    if mask.getbbox() is None:
        return False
    if mask.size != missing.size:
        return True
    a, b = Image.new("L", mask.size), Image.new("L", missing.size)
    a.putdata(list(mask))
    b.putdata(list(missing))
    return ImageChops.difference(a, b).getbbox() is not None


def font_checks():
    present = all(has_glyph(ImageFont.truetype(str(splash.FONT_DIR / f), 40), ch)
                  for text, f, _, _ in splash.TAGLINE for ch in text)
    detects_missing = not has_glyph(ImageFont.truetype(str(splash.FONT_DIR / splash.TAGLINE[0][1]), 40), "Q")
    small = sum((splash.FONT_DIR / f).stat().st_size for _, f, _, _ in splash.TAGLINE)
    img = splash.text_image([(t, splash.FONT_DIR / f, z, s) for t, f, z, s in splash.TAGLINE], 1.0, "#9AA3B2",
                            splash.TAGLINE_GAP)
    img2 = splash.text_image([(t, splash.FONT_DIR / f, z, s) for t, f, z, s in splash.TAGLINE], 2.0, "#9AA3B2",
                             splash.TAGLINE_GAP)
    font, size, spacing = splash.TITLE_FONT
    title = splash.text_image([("EVO", font, size, spacing)], 1.0, "#9AA3B2")
    return {
        "那行字的每个字字体里都有（不会画成方框）": present,
        "（检查本身有效：字体里没有的字认得出来）": detects_missing,
        "字体文件很小（只含用到的几个字）": small < 20_000,
        "许可证在旁边": (splash.FONT_DIR / "OFL.txt").is_file(),
        "那行字画出来了：透明底、有字，200% 时大约两倍大": img.getchannel("A").getbbox() is not None
        and img.getpixel((0, 0))[3] == 0 and 1.8 < img2.width / img.width < 2.2,
        "标题栏的 EVO 用面板的 Chakra Petch 画得出来": title.getchannel("A").getbbox() is not None,
    }


def draw_checks():
    """真的建一个 WinForms 窗口（不显示），盖上启动画面，画进一张图里看。WinForms 要在 STA 线程里。"""
    result = {}

    def run():
        from System.Drawing import Bitmap, Rectangle, Size
        from System.Windows.Forms import Form, FormBorderStyle

        form = Form()
        form.FormBorderStyle = getattr(FormBorderStyle, "None")
        form.ClientSize = Size(1280, 860)
        form.CreateControl()
        app_window._native_frame(form)
        user32 = ctypes.WinDLL("user32")
        user32.GetSystemMenu.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.GetSystemMenu.restype = wintypes.HMENU
        user32.GetMenuState.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
        user32.GetMenuState.restype = wintypes.UINT
        menu = user32.GetSystemMenu(form.Handle.ToInt64(), False)
        sc_minimize = 0xF020
        disabled_or_grayed = 0x0003  # GetMenuState 找不到命令会返回全 1，也会落在这里
        result["可以最小化"] = bool(menu) and not (user32.GetMenuState(menu, sc_minimize, 0) & disabled_or_grayed)
        hwnd, win = wintypes.HWND(form.Handle.ToInt64()), app_window._user32
        form.UpdateStyles()  # WinForms 把样式整体写回去
        style = win.GetWindowLongPtrW(hwnd, app_window.GWL_STYLE)
        result["冲不掉"] = style & app_window.NATIVE_STYLE == app_window.NATIVE_STYLE
        result["可边缘缩放"] = bool(style & app_window.WS_THICKFRAME)
        ex_before = win.GetWindowLongPtrW(hwnd, -20)
        win.SetWindowLongPtrW(hwnd, -20, ex_before)  # 扩展样式原样写一遍：不能跟着加
        result["扩展样式不动"] = win.GetWindowLongPtrW(hwnd, -20) == ex_before
        sp = splash.Splash(form, "dark")
        sp.scale = 1.0  # 不管这台电脑的缩放，按 100% 画
        result["盖上了"] = form.Controls.Count == 1 and form.Controls[0].Equals(sp.box)  # pythonnet 每次包一层新的，不能用 is
        bmp = Bitmap(1280, 860)
        sp.box.Size = Size(1280, 860)
        sp.box.DrawToBitmap(bmp, Rectangle(0, 0, 1280, 860))

        def px(x, y):
            c = bmp.GetPixel(x, y)
            return "#%02X%02X%02X" % (c.R, c.G, c.B)

        at = splash.layout(1280, 860, 1.0, {"icon": sp.images["icon"].Width,
                                            "tagline": (sp.images["tagline"].Width, sp.images["tagline"].Height)})
        bx, by, bw, _ = at["bar"]
        result["px"] = {
            "titlebar": px(600, 10), "border": px(600, at["titlebar"] - 1), "bg": px(100, 400),
            "icon": px(at["icon"][0] + sp.images["icon"].Width // 2, at["icon"][1] + sp.images["icon"].Height // 2), "track": px(bx + bw - 1, by),
            "close": [px(1280 - 23 + d, 17 + d) for d in range(-3, 4)],
        }
        sp._remove_now()
        result["拿掉了"] = form.Controls.Count == 0
        form.Dispose()

    from webview.platforms import winforms  # noqa: F401  加载 pythonnet 和 WinForms（和窗口进程里一样）

    import System.Threading as T

    error = []

    def guarded():
        try:
            run()
        except Exception as e:  # noqa: BLE001
            error.append(repr(e))

    thread = T.Thread(T.ThreadStart(guarded))
    thread.SetApartmentState(T.ApartmentState.STA)
    thread.Start()
    thread.Join()
    if error:
        print("  画的时候出错：", error[0])
        return {"真的用 WinForms 画得出来": False}
    p, c = result["px"], splash.THEMES["dark"]
    return {
        "无边框窗口显示前已有可用的系统最小化命令": result["可以最小化"],
        "WinForms 把样式整体写回去（UpdateStyles）也冲不掉": result["冲不掉"],
        "带 WS_CAPTION 时保留 WS_THICKFRAME 以支持边缘缩放": result["可边缘缩放"],
        "别人改扩展样式时不插手": result["扩展样式不动"],
        "盖在窗口上（拿掉以前是窗口里唯一的控件）": result["盖上了"],
        "标题栏、下边框、底色的颜色对": (p["titlebar"], p["border"], p["bg"]) == (c["titlebar"], c["border"], c["bg"]),
        "中间画了图标（不是底色）": p["icon"] != c["bg"],
        "画了加载条的底": p["track"] == c["track"],
        "右上角画了关闭的叉": any(v != c["titlebar"] for v in p["close"]),
        "拿掉以后控件也没了": result["拿掉了"],
    }


class FakeSplash:
    def __init__(self):
        self.removed = 0

    def remove(self):
        self.removed += 1


def api_checks():
    api = app_window.WindowApi()
    writes = []
    stored = {"window_theme": "dark"}
    with mock.patch.object(app_window.app_settings, "get", lambda k, d=None: stored.get(k, d)), \
         mock.patch.object(app_window.app_settings, "set_value",
                           lambda k, v: (writes.append((k, v)), stored.__setitem__(k, v))):
        api.remember_theme("dark")  # 没变
        api.remember_theme("blue")  # 认不得
        api.remember_theme(None)
        api.remember_theme("light")
        api.page_shown("light")  # 没有启动画面也不出错
        fake = FakeSplash()
        api._splash = fake
        api.page_shown("system")
        api.page_shown("system")
    # CoreWebView2 就绪时卸载 pywebview 未使用的通配资源回调，避免切页阻塞 UI 线程
    detached = []

    class FakeEvent:
        def __init__(self, name):
            self.name = name

        def __isub__(self, fn):
            detached.append((self.name, fn))
            return self

        def __iadd__(self, fn):
            detached.append(("add:" + self.name, fn))
            return self

    core = SimpleNamespace(
        WebResourceRequested=FakeEvent("req"),
        WebResourceResponseReceived=FakeEvent("resp"),
        ContainsFullScreenElementChanged=FakeEvent("fs"),
        RemoveWebResourceRequestedFilter=lambda uri, ctx: detached.append(("filter", uri)),
    )
    req_cb, resp_cb = object(), object()
    browser = SimpleNamespace(on_web_resource_request=req_cb, on_web_resource_response=resp_cb, webview=SimpleNamespace(CoreWebView2=core))
    api2 = app_window.WindowApi()
    api2._window = SimpleNamespace(native=SimpleNamespace(browser=browser))
    fake_core_mod = SimpleNamespace(CoreWebView2WebResourceContext=SimpleNamespace(All=0))
    with mock.patch.dict("sys.modules", {"Microsoft": SimpleNamespace(), "Microsoft.Web": SimpleNamespace(),
                                         "Microsoft.Web.WebView2": SimpleNamespace(),
                                         "Microsoft.Web.WebView2.Core": fake_core_mod}):
        api2._on_core_ready(SimpleNamespace(CoreWebView2=core), SimpleNamespace(IsSuccess=True))
    return {
        "主题没变、认不得的值：不写 settings.json；变了才写": writes == [("window_theme", "light"), ("window_theme", "system")],
        "网页画好了：拿掉启动画面（调几次都行）": fake.removed == 2,
        "CoreWebView2 就绪后卸载未使用的全资源拦截回调并挂全屏监听": (
            ("req", req_cb) in detached and ("resp", resp_cb) in detached
            and ("filter", "*") in detached and api2._fullscreen_hooked and api2._resource_hooks_detached
        ),
        "base.html：网页画好以后调 page_shown，带上现在选的主题": "api().page_shown(evoTheme())" in BASE
        and "requestAnimationFrame" in BASE,
        "base.html：换主题时告诉窗口": "winApi.remember_theme(choice)" in BASE,
        "app_window.run 用记下的主题定底色、在窗口显示之前盖上启动画面":
        "splash.resolve_theme(app_settings.get(\"window_theme\"))" in Path(app_window.__file__).read_text(encoding="utf-8")
        and "before_show" in Path(app_window.__file__).read_text(encoding="utf-8"),
    }


def focus_checks():
    from webview.event import Event
    from webview.platforms import winforms

    def run_once(game_on):
        window = mock.Mock()
        window.events.before_show = Event(window, True)
        window.events.shown = Event(window, True)
        window.events.loaded = Event(window, True)
        focus = threading.Event()
        focus.set()  # 窗口还在启动时，托盘已经要求把窗口调到前台
        order = []
        prio_calls = []

        def show(*args, **kwargs):
            order.append("显示窗口")
            window.events.shown.set()

        watcher = mock.Mock()
        watcher.sync_once.side_effect = lambda: prio_calls.append(
            app_window.process_info.BELOW_NORMAL_PRIORITY_CLASS
            if game_on else app_window.process_info.NORMAL_PRIORITY_CLASS)

        real_thread = app_window.threading.Thread

        def fake_thread(*args, **kwargs):
            if kwargs.get("name") == "focus":
                t = mock.Mock()
                t.start.side_effect = lambda: order.append("监听托盘")
                return t
            return real_thread(*args, **kwargs)

        with mock.patch.object(winforms, "renderer", "edgechromium"), \
             mock.patch.object(app_window, "_PriorityWatcher", return_value=watcher), \
             mock.patch.object(app_window.webview, "create_window", return_value=window), \
             mock.patch.object(app_window.webview, "start", side_effect=show), \
             mock.patch.object(app_window.WindowApi, "_bring_to_front"), \
             mock.patch.object(app_window.threading, "Thread", side_effect=fake_thread):
            app_window.run("http://127.0.0.1:5000/", focus)
        return order, prio_calls, watcher

    order_off, prio_off, watcher_off = run_once(False)
    order_on, prio_on, watcher_on = run_once(True)

    # 真实 _PriorityWatcher 接入 app_window.run：验证按游戏运行状态设启动优先级
    real_prio = {}
    for label, running in (("off", False), ("on", True)):
        w = mock.Mock()
        w.events.before_show = Event(w, True)
        w.events.shown = Event(w, True)
        w.events.loaded = Event(w, True)
        seen = []
        with mock.patch.object(winforms, "renderer", "edgechromium"), \
             mock.patch.object(app_window.game_detect, "game_running", return_value=running), \
             mock.patch.object(app_window.process_info, "snapshot", return_value={}), \
             mock.patch.object(app_window.process_info, "set_priority", side_effect=lambda p: seen.append(p) or True), \
             mock.patch.object(app_window.webview, "create_window", return_value=w), \
             mock.patch.object(app_window.webview, "start"):
            app_window.run("http://127.0.0.1:5000/")
        real_prio[label] = seen

    return {
        "启动时已有托盘信号，也要等窗口显示后才开始监听": order_off == ["显示窗口", "监听托盘"] and order_on == ["显示窗口", "监听托盘"],
        "窗口进程启动和退出时正确驱动 PriorityWatcher 同步与停止": (
            watcher_off.sync_once.call_count == 1 and watcher_off.start.call_count == 1 and watcher_off.stop.call_count == 1
            and watcher_on.sync_once.call_count == 1 and watcher_on.start.call_count == 1 and watcher_on.stop.call_count == 1
            and prio_off == [app_window.process_info.NORMAL_PRIORITY_CLASS]
            and prio_on == [app_window.process_info.BELOW_NORMAL_PRIORITY_CLASS]),
        "启动时 Apex 未运行设为 NORMAL，运行中设为 BELOW_NORMAL": (
            real_prio["off"] == [app_window.process_info.NORMAL_PRIORITY_CLASS]
            and real_prio["on"] == [app_window.process_info.BELOW_NORMAL_PRIORITY_CLASS]),
    }


def priority_checks():
    Proc = app_window.process_info.Proc
    normal = app_window.process_info.NORMAL_PRIORITY_CLASS
    below = app_window.process_info.BELOW_NORMAL_PRIORITY_CLASS

    state = {"running": False, "procs": {}}
    self_calls, proc_calls, exe_args = [], [], []

    def fake_own(procs, root, exe_path=None):
        exe_args.append(exe_path)
        return app_window.evo_usage.own_descendants(procs, root, exe_path=exe_path)

    def make_procs(extra=None):
        procs = {
            100: Proc(100, 1, "python.exe", 10, 0.0, 10.0),
            101: Proc(101, 100, "msedgewebview2.exe", 20, 0.0, 10.0),
            # 外部/游戏进程（即使挂在子进程树下也不能打开）
            200: Proc(200, 100, "r5apex.exe", 30, 0.0, 10.0),
            201: Proc(201, 100, "r5apex_dx12.exe", 31, 0.0, 10.0),
            202: Proc(202, 100, "chrome.exe", 32, 0.0, 10.0),
            203: Proc(203, 100, "msedge.exe", 33, 0.0, 10.0),
            204: Proc(204, 100, "obs64.exe", 34, 0.0, 10.0),
            # 非后代进程
            300: Proc(300, 1, "msedgewebview2.exe", 40, 0.0, 10.0),
        }
        if extra:
            procs.update(extra)
        return procs

    watcher = app_window._PriorityWatcher(
        root=100,
        interval=0.05,
        game_running=lambda: state["running"],
        snapshot=lambda: state["procs"],
        own_descendants=fake_own,
        set_priority=lambda p: (self_calls.append(p), True)[1],
        set_process_priority=lambda pid, p: (proc_calls.append((pid, p)), True)[1],
    )
    state["procs"] = make_procs()
    # off -> 稳态无重复调用 -> 新子进程加入 -> on -> PID 复用 -> 子进程退出清理 -> off
    r1 = watcher.sync_once()
    r2 = watcher.sync_once()
    state["procs"] = make_procs({102: Proc(102, 101, "msedgewebview2.exe", 50, 0.0, 10.0)})
    r3 = watcher.sync_once()
    state["running"] = True
    r4 = watcher.sync_once()
    r5 = watcher.sync_once()
    # PID 102 复用（created 变更）
    state["procs"] = make_procs({102: Proc(102, 101, "msedgewebview2.exe", 99, 0.0, 10.0)})
    r6 = watcher.sync_once()
    # PID 102 退出：应从 _applied 移除
    state["procs"] = make_procs()
    watcher.sync_once()
    pruned = 102 not in watcher._applied
    state["running"] = False
    r7 = watcher.sync_once()

    touched_pids = {pid for pid, _ in proc_calls}
    principle1_ok = (
        all(arg is None for arg in exe_args)
        and touched_pids.isdisjoint({100, 200, 201, 202, 203, 204, 300})
        and touched_pids == {101, 102}
    )

    # 防御性检查：即使 own_descendants 意外返回游戏进程名，也不得调用 set_process_priority
    game_guard_calls = []
    guard_watcher = app_window._PriorityWatcher(
        root=100,
        game_running=lambda: True,
        snapshot=lambda: {
            100: Proc(100, 1, "python.exe", 10, 0.0, 10.0),
            200: Proc(200, 100, "r5apex.exe", 20, 0.0, 10.0),
            201: Proc(201, 100, "r5apex_dx12.exe", 21, 0.0, 10.0),
        },
        own_descendants=lambda _p, _r, exe_path=None: {100, 200, 201},
        set_priority=lambda _p: True,
        set_process_priority=lambda pid, p: game_guard_calls.append((pid, p)) or True,
    )
    guard_watcher.sync_once()

    # process_info.set_process_priority 句柄关闭与非法 PID 检查
    fake_k32 = mock.Mock()
    fake_k32.OpenProcess.return_value = 777
    fake_k32.SetPriorityClass.return_value = 1
    with mock.patch.object(app_window.process_info, "_kernel32", fake_k32):
        ok_res = app_window.process_info.set_process_priority(1234, below)
        bad_results = [
            app_window.process_info.set_process_priority(bad, below)
            for bad in (False, True, 0, -5, "abc", None)
        ]
        open_calls_after_bad = fake_k32.OpenProcess.call_count
        closed_on_ok = fake_k32.CloseHandle.call_args_list == [mock.call(777)]
        fake_k32.SetPriorityClass.side_effect = OSError("denied")
        err_res = app_window.process_info.set_process_priority(1234, normal)
        closed_on_err = fake_k32.CloseHandle.call_args_list == [mock.call(777), mock.call(777)]

    # set_low_priority 保持兼容，委派给 set_priority(BELOW_NORMAL_PRIORITY_CLASS)
    with mock.patch.object(app_window.process_info, "set_priority") as set_prio:
        app_window.process_info.set_low_priority()
        compat_ok = set_prio.call_args_list == [mock.call(below)]

    # 瞬时快照为空时不清空 _applied；受限子进程返回 False 也记录避免稳态每 5 秒重试；set_priority 失败下次重试
    self_results = [False, True]
    self_attempts, denied_attempts = [], []
    edge_state = {"running": False, "procs": {100: Proc(100, 1, "python.exe", 10, 0.0, 10.0),
                                              105: Proc(105, 100, "msedgewebview2.exe", 55, 0.0, 10.0)}}
    edge_watcher = app_window._PriorityWatcher(
        root=100,
        game_running=lambda: edge_state["running"],
        snapshot=lambda: edge_state["procs"],
        own_descendants=app_window.evo_usage.own_descendants,
        set_priority=lambda p: (self_attempts.append(p), self_results.pop(0))[1],
        set_process_priority=lambda pid, p: (denied_attempts.append((pid, p)), False)[1],
    )
    edge_watcher.sync_once()
    applied_after_denied = dict(edge_watcher._applied)
    edge_state["procs"] = {}
    edge_watcher.sync_once()  # 瞬时空快照：不得清空 _applied
    applied_after_empty = dict(edge_watcher._applied)
    edge_state["procs"] = {100: Proc(100, 1, "python.exe", 10, 0.0, 10.0),
                           105: Proc(105, 100, "msedgewebview2.exe", 55, 0.0, 10.0)}
    edge_watcher.sync_once()  # 恢复快照：受限子进程不重调，自身因上次失败重试一次并成功
    self_after_retry = edge_watcher._self_priority

    # TypeError 同样被 set_priority / set_process_priority 兜住返回 False
    type_k32 = mock.Mock()
    type_k32.OpenProcess.return_value = 888
    type_k32.SetPriorityClass.side_effect = TypeError("bad type")
    with mock.patch.object(app_window.process_info, "_kernel32", type_k32):
        type_err_self = app_window.process_info.set_priority(normal)
        type_err_proc = app_window.process_info.set_process_priority(1234, normal)
        type_err_closed = type_k32.CloseHandle.call_args_list == [mock.call(888)]

    return {
        "PriorityWatcher 按 Apex off->on->off 切换且稳态零重复调用": (
            (r1, r2, r3, r4, r5, r6, r7) == (normal, normal, normal, below, below, below, normal)
            and self_calls == [normal, below, normal]
            and proc_calls == [
                (101, normal),
                (102, normal),
                (101, below),
                (102, below),
                (102, below),
                (101, normal),
            ]
            and pruned),
        "PriorityWatcher 绝不打开游戏进程/chrome/msedge/obs64/非后代进程（exe_path=None + 游戏进程名兜底拦截）": (
            principle1_ok and game_guard_calls == []),
        "PriorityWatcher 空快照保留 _applied、受限子进程稳态不重试、自身失败下次重试": (
            applied_after_denied == {105: (55, normal)}
            and applied_after_empty == applied_after_denied
            and denied_attempts == [(105, normal)]
            and self_attempts == [normal, normal]
            and self_after_retry == normal),
        "process_info.set_process_priority 校验非法 PID、finally 必关句柄、兜住 TypeError 且 set_low_priority 向后兼容": (
            ok_res is True and bad_results == [False] * 6 and open_calls_after_bad == 1
            and closed_on_ok and err_res is False and closed_on_err and compat_ok
            and type_err_self is False and type_err_proc is False and type_err_closed),
    }


def memory_target_checks():
    levels = []

    class FakeCore:
        @property
        def MemoryUsageTargetLevel(self):
            return levels[-1] if levels else None

        @MemoryUsageTargetLevel.setter
        def MemoryUsageTargetLevel(self, value):
            levels.append(value)

    class TrackingForm:
        def __init__(self, core_obj):
            self.WindowState = 0
            self.browser_reads = 0
            self._browser = SimpleNamespace(webview=SimpleNamespace(CoreWebView2=core_obj))

        @property
        def browser(self):
            self.browser_reads += 1
            return self._browser

    fake_forms = SimpleNamespace(FormWindowState=SimpleNamespace(Normal=0, Minimized=1, Maximized=2))
    fake_wv2 = SimpleNamespace(CoreWebView2MemoryUsageTargetLevel=SimpleNamespace(Normal="normal", Low="low"))
    core = FakeCore()
    form = TrackingForm(core)
    api = app_window.WindowApi()
    api._window = SimpleNamespace(native=form)
    with mock.patch.dict("sys.modules", {
        "System": SimpleNamespace(), "System.Windows": SimpleNamespace(),
        "System.Windows.Forms": fake_forms,
        "Microsoft": SimpleNamespace(), "Microsoft.Web": SimpleNamespace(),
        "Microsoft.Web.WebView2": SimpleNamespace(), "Microsoft.Web.WebView2.Core": fake_wv2,
    }):
        api._on_resize(form, None)
        reads_after_init = form.browser_reads
        api._on_resize(form, None)
        api._on_resize(form, None)
        reads_after_drag = form.browser_reads
        form.WindowState = 1
        api._on_resize(form, None)
        api._on_resize(form, None)
        form.WindowState = 0
        api._on_resize(form, None)

    # 旧版运行时抛 COM 或 NotImplemented 等非 AttributeError 异常时 仅记一次日志并熔断后续重试
    set_attempts = []

    class BrokenCore:
        @property
        def MemoryUsageTargetLevel(self):
            return None

        @MemoryUsageTargetLevel.setter
        def MemoryUsageTargetLevel(self, value):
            set_attempts.append(value)
            raise RuntimeError("ICoreWebView2_19 not implemented")

    broken_form = TrackingForm(BrokenCore())
    broken_api = app_window.WindowApi()
    broken_api._window = SimpleNamespace(native=broken_form)
    with mock.patch.dict("sys.modules", {
        "System": SimpleNamespace(), "System.Windows": SimpleNamespace(),
        "System.Windows.Forms": fake_forms,
        "Microsoft": SimpleNamespace(), "Microsoft.Web": SimpleNamespace(),
        "Microsoft.Web.WebView2": SimpleNamespace(), "Microsoft.Web.WebView2.Core": fake_wv2,
    }), mock.patch.object(app_window.logging, "getLogger") as get_logger:
        broken_api._on_resize(broken_form, None)
        broken_form.WindowState = 1
        broken_api._on_resize(broken_form, None)
        broken_form.WindowState = 0
        broken_api._on_resize(broken_form, None)
        info_calls = get_logger.return_value.info.call_count

    return {
        f"最小化切换 WebView2 低内存水位、正常态拖动短路不重复查 CoreWebView2、还原恢复正常（levels={levels}, reads={reads_after_init}->{reads_after_drag}）":
        levels == ["normal", "low", "normal"] and reads_after_init == reads_after_drag,
        f"旧版 WebView2 抛运行时异常时仅记一次日志并熔断后续重试（attempts={len(set_attempts)}, logs={info_calls}, unsupported={broken_api._memory_target_unsupported}）":
        len(set_attempts) == 1 and info_calls == 1 and broken_api._memory_target_unsupported,
    }


def restore_checks():
    api = app_window.WindowApi()
    form = mock.Mock(Visible=True)
    topmost = mock.PropertyMock(return_value=False)
    type(form).TopMost = topmost
    form.Handle.ToInt64.return_value = 42
    api._window = mock.Mock(native=form)

    def open_window(*, minimized, allowed):
        win32 = mock.Mock()
        win32.IsIconic.return_value = minimized
        win32.SetForegroundWindow.return_value = allowed
        with mock.patch.object(api, "_on_ui", side_effect=lambda callback: callback()), \
             mock.patch.object(app_window, "_user32", win32):
            api._bring_to_front()
        return win32

    restored = open_window(minimized=True, allowed=True)
    visible = open_window(minimized=False, allowed=True)
    denied = open_window(minimized=True, allowed=False)
    flash = denied.FlashWindowEx.call_args
    return {
        "最小化时先用 SW_RESTORE 还原原来的状态，再请 Windows 激活窗口":
        restored.mock_calls == [mock.call.IsIconic(42), mock.call.ShowWindow(42, app_window.SW_RESTORE),
                                mock.call.SetForegroundWindow(42)],
        "窗口已显示时只请求激活": visible.mock_calls == [mock.call.IsIconic(42), mock.call.SetForegroundWindow(42)]
        and not form.Show.called and not form.Activate.called,
        "托盘唤回时不临时置顶": not topmost.called,
        "Windows 拒绝激活时停止任务栏闪烁": flash is not None
        and flash.args[0]._obj.hwnd == 42 and flash.args[0]._obj.dwFlags == app_window.FLASHW_STOP,
    }


def maximized_client_checks():
    params = app_window._NcCalcSizeParams()
    params.rgrc[0] = wintypes.RECT(2551, -9, 4179, 2497)
    work = wintypes.RECT(2560, 0, 4160, 2488)
    win32 = mock.Mock()
    win32.IsZoomed.return_value = True

    def get_monitor(rect, _nearest):
        return 7 if (rect._obj.left, rect._obj.right) == (2551, 4179) else 8

    def get_info(monitor, info):
        if monitor != 7:
            return False
        info._obj.rcWork = work
        return True

    win32.MonitorFromRect.side_effect = get_monitor
    win32.GetMonitorInfoW.side_effect = get_info
    with mock.patch.object(app_window, "_user32", win32):
        app_window._frame_proc(42, app_window.WM_NCCALCSIZE, 1, ctypes.addressof(params), 0, 0)
    rect = params.rgrc[0]
    return {"最大化从托盘还原时，客户区使用窗口目标位置所在屏幕的工作区":
            (rect.left, rect.top, rect.right, rect.bottom) == (work.left, work.top, work.right, work.bottom)}


def navigation_recovery_checks():
    api = app_window.WindowApi("http://127.0.0.1:5001/")
    browser = mock.Mock(Source=mock.Mock(Scheme="http", Authority="127.0.0.1:5001"))
    form = mock.Mock(browser=mock.Mock(webview=browser), Visible=True)
    api._window = mock.Mock(native=form)
    disconnected = mock.Mock(IsSuccess=False, WebErrorStatus="Timeout")
    with mock.patch.object(api, "_on_ui", side_effect=lambda callback: callback()), \
         mock.patch.object(app_window, "_user32", mock.Mock(IsIconic=lambda _hwnd: False)):
        api._on_navigation_completed(browser, disconnected)
        api._bring_to_front()
        api._bring_to_front()
        connection_retry = browser.Reload.call_count == 1
        api._on_navigation_completed(browser, disconnected)
        api._on_navigation_starting(browser, None)
        api._bring_to_front()
        pending = browser.Reload.call_count == 1
        browser.Source.Authority = "127.0.0.1:5000"
        api._on_navigation_completed(browser, disconnected)
        api._bring_to_front()
        same_origin = browser.Reload.call_count == 1
    return {
        "本机面板连接超时后从托盘唤回时重新加载一次": connection_retry,
        "正在加载时唤回不重复刷新": pending,
        "不同端口的连接失败不重试": same_origin,
    }


def js_api_facade_checks():
    from webview.event import Event
    from webview.platforms import winforms

    expected_methods = {
        "begin_drag",
        "begin_resize",
        "toggle_maximize",
        "is_maximized",
        "platform_login",
        "page_shown",
        "remember_theme",
        "minimize",
        "close",
        "pick_folder",
        "save_image",
        "allow_foreground",
        "reload_panel",
        "open_panel_in_browser",
    }
    forbidden_attrs = (
        "_fail_init",
        "_on_init_timeout",
        "_start_watchdog",
        "_cancel_watchdog",
        "_mark_ready",
        "_sync_memory_target",
        "_on_resize",
        "_window",
        "_init_lock",
    )

    window = mock.Mock(native=None)
    window.events.before_show = Event(window, True)
    window.events.shown = Event(window, True)
    window.events.loaded = Event(window, True)
    window.create_file_dialog.return_value = ("D:/EvoData",)
    captured = {}

    def fake_create_window(*args, **kwargs):
        captured["js_api"] = kwargs.get("js_api")
        return window

    writes = []
    stored = {"window_theme": "dark"}
    forwarded = {}

    def fake_start(*args, **kwargs):
        js_api = captured["js_api"]
        js_api.remember_theme("light")
        js_api.page_shown("system")
        js_api.minimize()
        js_api.close()
        forwarded["folder"] = js_api.pick_folder("C:/")
        forwarded["minimize"] = window.minimize.call_count
        forwarded["close"] = window.destroy.call_count

    with mock.patch.object(winforms, "renderer", "edgechromium"), \
         mock.patch.object(app_window, "_PriorityWatcher"), \
         mock.patch.object(app_window.app_settings, "get", lambda k, d=None: stored.get(k, d)), \
         mock.patch.object(app_window.app_settings, "set_value",
                           lambda k, v: (writes.append((k, v)), stored.__setitem__(k, v))), \
         mock.patch.object(app_window.webview, "create_window", side_effect=fake_create_window), \
         mock.patch.object(app_window.webview, "start", side_effect=fake_start):
        app_window.run("http://127.0.0.1:5000/")

    js_api = captured["js_api"]
    exposed = {name for name in dir(js_api) if not (name.startswith("__") and name.endswith("__"))}
    ref_api = app_window.WindowApi()
    no_private_or_dict = (
        exposed == expected_methods
        and not any(hasattr(js_api, name) for name in forbidden_attrs)
        and not hasattr(js_api, "__dict__")
        and not isinstance(js_api, app_window.WindowApi)
    )
    forwarding_ok = (
        writes == [("window_theme", "light"), ("window_theme", "system")]
        and forwarded == {"folder": "D:/EvoData", "minimize": 1, "close": 1}
        and all(
            inspect.signature(getattr(js_api, name)) == inspect.signature(getattr(ref_api, name))
            for name in expected_methods
        )
    )
    return {
        "js_api 门面仅暴露 12 个公开桥接方法，不暴露下划线内部方法、状态属性、__dict__ 或 WindowApi 实例":
        no_private_or_dict,
        "js_api 门面正常转发公开方法至底层 WindowApi 并保留签名与返回值": forwarding_ok,
    }


def main():
    print("Evo 窗口的启动画面：网页出来之前不是一块黑")
    checks = {}
    for part in (style_checks, theme_checks, layout_checks, font_checks, draw_checks, api_checks, focus_checks):
        checks.update(part())
    for part in (restore_checks, maximized_client_checks, navigation_recovery_checks, memory_target_checks,
                 js_api_facade_checks, priority_checks):
        checks.update(part())
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() is not False else 1)
