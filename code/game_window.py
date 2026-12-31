"""Apex 的窗口开在哪块显示器上、有没有铺满；设置页"截屏方式"存在哪、怎么读。截整个主显示器时（capture.py；默认就是，
设置页可以改成只抓 Apex 的窗口，见 wgc_capture.py，那时副屏、窗口模式都认得出），按整个屏幕找游戏界面：游戏开在副屏、
开成窗口模式（没铺满主显示器）时什么画面都认不出、记不到战绩，日志里也看不出原因（2026-11-29 一位玩家打了一局排位
没记录、没提示音，查日志时分不清）。所以：
- 总览页顶部醒目地提示（panel_app 的 GET /game/screen，页面看得见时每 10 秒问一次；2026-11-29 用户定的）
- 托盘程序在游戏开着时跟着查进程（每 5 秒）看一眼，挪到副屏、挪回主显示器、没铺满、铺满了时写进日志（ScreenWatch）
- 记录程序很久截不到新画面时问一句 Apex 在不在前台（game_in_front，写进日志）

只问 Windows"这个窗口归哪个进程、在哪块显示器上、里面多大、哪个窗口在前台"（EnumWindows、GetWindowThreadProcessId、
MonitorFromWindow、GetClientRect、GetForegroundWindow），显示器的分辨率问显示设置（EnumDisplaySettings），
不打开游戏进程、不读写它（原则 1）。进程号从进程列表里找（game_detect）。没铺满时再看一眼 Apex 的视频设置里是不是
窗口模式（原则 1 的例外，只读，见 game_aspect.py）。

用法：python code/game_window.py   → 打印 Apex 现在开在哪块显示器上、有没有铺满
"""

import ctypes
import re
import time
from contextlib import contextmanager
from ctypes import wintypes

import game_aspect
import game_detect
from evo_log import EVO_LOGI, EVO_LOGW
from recorder import find_window

MONITOR_DEFAULTTOPRIMARY = 1
MONITOR_DEFAULTTONEAREST = 2
MONITORINFOF_PRIMARY = 1
ENUM_CURRENT_SETTINGS = -1
SM_CMONITORS = 80
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
FILL_SLACK = 2  # 游戏画面和主显示器每条边差几个像素以内都算铺满
WINDOWED_CHECKS = 3  # 连续这么多次（托盘程序每 5 秒一次，约 15 秒）都没铺满才写日志：游戏刚启动时窗口大小可能还在变
OVERLAY_MAX_RATIO = 0.25  # 游戏未最小化时，主屏前台小窗宽高均低于屏幕该比例视为悬浮通知不暂停
# 设置页"截屏方式"（2026-12-02 用户定的，记录程序怎么用见 wgc_capture.GameCamera）。放在这里而不是 wgc_capture.py：
# 设置页（面板进程）要读写它，wgc_capture 一 import 就带上 OpenCV、dxcam，面板用不着
CAPTURE_KEY = "capture_method"
CAPTURE_SCREEN, CAPTURE_WINDOW, CAPTURE_OBS = "screen", "window", "obs"  # 截整个屏幕（默认）、只抓 Apex 的窗口、从 OBS 截屏
CAPTURE_CHOICES = (CAPTURE_SCREEN, CAPTURE_WINDOW, CAPTURE_OBS)
HDR_ON, HDR_OFF, HDR_UNKNOWN = "on", "off", "unknown"
HDR_STATUSES = (HDR_ON, HDR_OFF, HDR_UNKNOWN)
HDR_LABELS = {HDR_ON: "开", HDR_OFF: "关", HDR_UNKNOWN: "未知"}
RESOLUTION_KEY = "screen_resolution"
RESOLUTION_AUTO = "auto"
RESOLUTION_MIN, RESOLUTION_MAX = 640, 15360
RESOLUTION_PRESETS = ((1920, 1080), (2560, 1440), (2560, 1600), (3440, 1440), (3840, 2160), (1920, 1440), (1920, 1200))
_RESOLUTION_RE = re.compile(r"\s*([0-9]+)\s*[xX×]\s*([0-9]+)\s*")


def capture_choice():
    """设置页选的截屏方式：CAPTURE_SCREEN（默认）、CAPTURE_WINDOW 或 CAPTURE_OBS；没选过、读不到、不认识的都当截整个屏幕。"""
    import app_settings  # 用到才 import（它要数据文件夹的位置）

    value = app_settings.get(CAPTURE_KEY, CAPTURE_SCREEN)
    return value if value in CAPTURE_CHOICES else CAPTURE_SCREEN


def parse_resolution(value):
    """解析屏幕分辨率设置或输入，合法范围返回 (宽, 高)，否则返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        match = _RESOLUTION_RE.fullmatch(value)
        if not match:
            return None
        w, h = int(match.group(1)), int(match.group(2))
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        w, h = value
        if isinstance(w, bool) or isinstance(h, bool) or not isinstance(w, int) or not isinstance(h, int):
            return None
    else:
        return None
    if not (RESOLUTION_MIN <= w <= RESOLUTION_MAX and RESOLUTION_MIN <= h <= RESOLUTION_MAX):
        return None
    return w, h


def resolution_choice():
    """设置页选的屏幕分辨率：auto（默认）或 WxH；没选过、读不到或格式损坏都回退为 auto。"""
    import app_settings  # 懒导入避免影响仅读显示器的调用方

    value = app_settings.get(RESOLUTION_KEY, RESOLUTION_AUTO)
    if value == RESOLUTION_AUTO:
        return RESOLUTION_AUTO
    parsed = parse_resolution(value)
    return f"{parsed[0]}x{parsed[1]}" if parsed is not None else RESOLUTION_AUTO


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


class DEVMODEW(ctypes.Structure):
    """显示设置（只用到分辨率）。中间打印机 / 显示器共用的那一段用不到，按 16 个字节占位；整个结构 220 字节。"""
    _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD), ("dmDriverExtra", wintypes.WORD),
                ("dmFields", wintypes.DWORD), ("_position", ctypes.c_byte * 16), ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32), ("dmLogPixels", wintypes.WORD),
                ("dmBitsPerPel", wintypes.DWORD), ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
                ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD), ("dmMediaType", wintypes.DWORD),
                ("dmDitherType", wintypes.DWORD), ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
                ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD)]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.MonitorFromWindow.restype = wintypes.HMONITOR
_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.MonitorFromPoint.restype = wintypes.HMONITOR
_user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
_user32.GetMonitorInfoW.restype = wintypes.BOOL
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFOEXW)]
_user32.EnumDisplaySettingsW.restype = wintypes.BOOL
_user32.EnumDisplaySettingsW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DEVMODEW)]
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetClientRect.restype = wintypes.BOOL
_user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.ClientToScreen.restype = wintypes.BOOL
_user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_user32.IsIconic.restype = wintypes.BOOL
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_set_dpi_context = getattr(_user32, "SetThreadDpiAwarenessContext", None)  # Windows 10 1607 起才有
if _set_dpi_context is not None:
    _set_dpi_context.restype = ctypes.c_void_p
    _set_dpi_context.argtypes = [ctypes.c_void_p]


@contextmanager
def physical_pixels():
    """这一段里问到的窗口、显示器位置都按实际像素算（不受 Windows 显示缩放影响），出来以后还原。
    托盘程序有时认得清缩放、有时不认（匿名统计会把它设成认得清），游戏窗口和显示器的大小要在同一种算法下比。"""
    old = _set_dpi_context(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) if _set_dpi_context is not None else None
    try:
        yield
    finally:
        if old:
            _set_dpi_context(old)


def monitor_info(hmonitor):
    """一块显示器：{"primary": 是不是主显示器, "size": (宽, 高) 实际像素（不受缩放影响），读不到为 None,
    "rect": (左, 上, 右, 下) 在屏幕上的位置}；读不到返回 None。"""
    if not hmonitor:
        return None
    info = MONITORINFOEXW()
    info.cbSize = ctypes.sizeof(MONITORINFOEXW)
    if not _user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
        return None
    mode = DEVMODEW()
    mode.dmSize = ctypes.sizeof(DEVMODEW)
    size = None
    if _user32.EnumDisplaySettingsW(info.szDevice, ENUM_CURRENT_SETTINGS, ctypes.byref(mode)):
        size = (mode.dmPelsWidth, mode.dmPelsHeight)
    r = info.rcMonitor
    return {"primary": bool(info.dwFlags & MONITORINFOF_PRIMARY), "size": size, "rect": (r.left, r.top, r.right, r.bottom),
            "device": info.szDevice or None}


def window_rect(hwnd):
    """窗口外框在屏幕上的位置 (左, 上, 右, 下)；读不到返回 None。"""
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return (rect.left, rect.top, rect.right, rect.bottom)


def process_name(pid):
    """按进程号查小写进程名（只用 Toolhelp32 进程快照，不打开外部进程）。"""
    if not pid:
        return None
    return next((name for p, name in game_detect.processes() if p == pid), None)


def client_rect(hwnd):
    """窗口里面画游戏的那一块（不算标题栏和边框）在屏幕上的位置 (左, 上, 右, 下)；最小化了、读不到返回 None。"""
    if _user32.IsIconic(hwnd):
        return None
    rect, corner = wintypes.RECT(), wintypes.POINT(0, 0)
    if not _user32.GetClientRect(hwnd, ctypes.byref(rect)) or not _user32.ClientToScreen(hwnd, ctypes.byref(corner)):
        return None
    if rect.right <= 0 or rect.bottom <= 0:
        return None
    return (corner.x, corner.y, corner.x + rect.right, corner.y + rect.bottom)


def covers(inner, outer, slack=FILL_SLACK):
    """inner 是不是和 outer 一样大、一样位置（每条边差 slack 像素以内）。"""
    return all(abs(a - b) <= slack for a, b in zip(inner, outer))


def window_monitor(hwnd):
    """这个窗口在哪块显示器上（跨两块时算占得多的那块；最小化了算还原以后的位置），见 monitor_info。"""
    return monitor_info(_user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST))


def primary_monitor():
    return monitor_info(_user32.MonitorFromPoint(wintypes.POINT(0, 0), MONITOR_DEFAULTTOPRIMARY))


def detected_screen_size():
    """主显示器真实物理分辨率（EnumDisplaySettingsW + Per-Monitor V2），读不到返回 None。"""
    try:
        with physical_pixels():
            mon = primary_monitor()
            if mon and mon.get("size"):
                w, h = int(mon["size"][0]), int(mon["size"][1])
                if w > 0 and h > 0:
                    return w, h
            mode = DEVMODEW()
            mode.dmSize = ctypes.sizeof(DEVMODEW)
            if _user32.EnumDisplaySettingsW(None, ENUM_CURRENT_SETTINGS, ctypes.byref(mode)):
                if mode.dmPelsWidth > 0 and mode.dmPelsHeight > 0:
                    return int(mode.dmPelsWidth), int(mode.dmPelsHeight)
    except (AttributeError, OSError):
        return None
    return None


def effective_screen_size(detected=None):
    """优先返回设置页有效的手动屏幕分辨率，否则返回实测主显示器物理分辨率。"""
    parsed = parse_resolution(resolution_choice())
    if parsed is not None:
        return parsed
    return detected if detected is not None else detected_screen_size()


def monitor_count():
    return _user32.GetSystemMetrics(SM_CMONITORS)


def game_pid(names=game_detect.GAME_PROCESSES):
    wanted = {n.lower() for n in names}
    return next((pid for pid, name in game_detect.processes() if name in wanted), None)


def hdr_label(status):
    """将三态 HDR 状态格式化为日志/文案标签：开 / 关 / 未知。"""
    return HDR_LABELS.get(status, HDR_LABELS[HDR_UNKNOWN])


def _normalize_hdr_text(text):
    """把 pc_info._hdr() 的中文结果归一化为三态：on / off / unknown（读不到绝不误判为 off）。"""
    if text == "开":
        return HDR_ON
    if text in ("关（支持 HDR）", "不支持"):
        return HDR_OFF
    return HDR_UNKNOWN


def hdr_status(device=None, *, paths_fn=None):
    """读取指定显示器（默认主显示器）的 Windows HDR 三态状态：on / off / unknown。
    底层复用 pc_info.display_paths()（Win32 DisplayConfigGetDeviceInfo），全显卡通用且不注入游戏；
    无法读取时返回 unknown，不误判为关闭。"""
    try:
        target = device
        if target is None:
            mon = primary_monitor()
            target = mon.get("device") if mon else None
        if not target:
            return HDR_UNKNOWN
        if paths_fn is None:
            import pc_info
            paths_fn = pc_info.display_paths
        entry = paths_fn().get(target)
        if not isinstance(entry, dict):
            return HDR_UNKNOWN
        return _normalize_hdr_text(entry.get("hdr"))
    except (AttributeError, OSError, TypeError, ValueError):
        return HDR_UNKNOWN


def game_hdr_status(screen=None, *, look=None, status_fn=None):
    """读取游戏所在显示器（游戏未运行时回退主显示器）的 Windows HDR 三态状态：on / off / unknown。"""
    read_hdr = status_fn or hdr_status
    if screen is None and look is not None:
        try:
            screen = look()
        except OSError:
            return HDR_UNKNOWN
    if isinstance(screen, dict):
        preset = screen.get("hdr")
        if preset in HDR_STATUSES:
            return preset
        if "device" in screen:
            return read_hdr(screen.get("device"))
        return read_hdr(None) if status_fn is not None else HDR_UNKNOWN
    return read_hdr(None)


def game_screen(names=game_detect.GAME_PROCESSES):
    """Apex 的窗口在哪块显示器上：{"primary": 在不在主显示器上, "size": 那块的分辨率, "primary_size": 主显示器的,
    "monitors": 一共几块, "fills": 游戏画面铺没铺满那块显示器（最小化了、读不到为 None）, "game_size": 游戏画面多大,
    "game_offset": 客户区左上角相对显示器左上角的像素偏移 (x, y), "device": 显示器设备名,
    "hdr": 该显示器的 Windows HDR 三态状态（on / off / unknown）}。
    游戏没开、窗口还没出来返回 None。"""
    with physical_pixels():
        hwnd = find_window(game_pid(names))
        mon = window_monitor(hwnd) if hwnd else None
        if mon is None:
            return None
        primary = mon if mon["primary"] else (primary_monitor() or {"size": None})
        inner = client_rect(hwnd)
    device = mon.get("device")
    return {"primary": mon["primary"], "size": mon["size"], "primary_size": primary["size"], "monitors": monitor_count(),
            "fills": None if inner is None else covers(inner, mon["rect"]),
            "game_size": None if inner is None else (inner[2] - inner[0], inner[3] - inner[1]),
            "game_offset": None if inner is None else (inner[0] - mon["rect"][0], inner[1] - mon["rect"][1]),
            "device": device, "hdr": hdr_status(device)}


def video_mode(cfg=None):
    """Apex 视频设置里的显示模式："全屏" / "无边框窗口" / "窗口"，读不到为 None（原则 1 的例外，只读，见 game_aspect.py）。
    DX12 全屏时 fullscreen、nowindowborder 都是 1；无边框窗口只有 nowindowborder 是 1（同 telemetry.ping_payload）。"""
    try:
        cfg = game_aspect.read_video_config() if cfg is None else cfg
    except ValueError:  # 文件坏了（UTF-16 解不开）：当作读不到，不能让总览页打不开
        return None
    if not cfg or "setting.fullscreen" not in cfg:
        return None
    if cfg["setting.fullscreen"] == "1":
        return "全屏"
    return "无边框窗口" if cfg.get("setting.nowindowborder") == "1" else "窗口"


def windowed_mode(screen, read_mode=None):
    """游戏开在主显示器上、没最小化，游戏画面却没铺满主显示器（多半是窗口模式，Evo 认不出画面）：返回 Apex 视频设置里的
    显示模式（"窗口"，读不到为 "读不到"）；没这回事返回 None。视频设置里写的是全屏、无边框窗口时也返回 None：
    全屏切出去、窗口还没缩小的那一下（拉伸分辨率时）也可能没铺满，不能当成窗口模式。
    视频设置只在没铺满时才读（平时不读文件）。read_mode：默认 video_mode（测试换成假的）。"""
    if not screen or not screen["primary"] or screen.get("fills") is not False:
        return None
    mode = (read_mode or video_mode)()
    if mode in ("全屏", "无边框窗口"):
        return None
    return mode or "读不到"


def size_text(size):
    return f"{size[0]}×{size[1]}" if size else "分辨率没读到"


def sizes_hint(screen):
    """总览页提示条上帮玩家认出是哪块屏幕的一句话；两块一样大（认不出来）或读不到时为空。"""
    if not screen["size"] or not screen["primary_size"] or screen["size"] == screen["primary_size"]:
        return ""
    return f"游戏现在在 {size_text(screen['size'])} 的那块屏幕上，主显示器是 {size_text(screen['primary_size'])}。"


def _offset_text(screen):
    """客户区相对显示器的像素偏移说明；偏移在容差内或缺失时返回空串。"""
    offset = screen.get("game_offset") if screen else None
    if not offset or len(offset) != 2:
        return ""
    ox, oy = int(offset[0]), int(offset[1])
    if abs(ox) > FILL_SLACK or abs(oy) > FILL_SLACK:
        return f"（左上角偏移 {ox:+d}, {oy:+d} px）"
    return ""


def windowed_hint(screen):
    """窗口模式的提示条上写游戏画面多大的一句话；读不到时为空。"""
    if not screen.get("game_size") or not screen["primary_size"]:
        return ""
    offset = _offset_text(screen)
    if screen["game_size"] == screen["primary_size"] and offset:
        return f"游戏画面尺寸与主显示器同为 {size_text(screen['game_size'])}，但窗口位置有偏移{offset}，未与屏幕对齐。"
    return f"游戏画面现在是 {size_text(screen['game_size'])}，主显示器是 {size_text(screen['primary_size'])}{offset}。"


def hdr_hint(screen, status):
    """总览页与开箱页 HDR 提示条的紧凑屏幕说明；非开启状态为空。"""
    if status != HDR_ON:
        return ""
    if screen is not None and not screen.get("primary"):
        size = size_text(screen.get("size")) if screen.get("size") else ""
        return f"游戏副屏{f' {size}' if size else ''}。"
    size = screen.get("size") if screen is not None else None
    return f"主屏 {size_text(size)}。" if size else "主屏。"


def panel_view(look=None, read_mode=None, hdr_fn=None):
    """总览页与开箱页的提示条用：{"off_primary": 游戏开着、窗口不在主显示器上, "hint": sizes_hint,
    "windowed": 在主显示器上但没铺满（windowed_mode）, "windowed_hint": windowed_hint,
    "hdr": 是否确认开启 Windows HDR, "hdr_status": "on" / "off" / "unknown", "hdr_hint": hdr_hint}。
    读不到当作没事（不提示，且 hdr_status 返回 unknown 不误判为 off）。
    look：默认 game_screen（运行时再取，测试可以换掉模块里的 game_screen）；read_mode：见 windowed_mode。"""
    try:
        screen = (look or game_screen)()
        small = windowed_mode(screen, read_mode) is not None
    except OSError:
        return {"off_primary": False, "hint": "", "windowed": False, "windowed_hint": "",
                "hdr": False, "hdr_status": HDR_UNKNOWN, "hdr_hint": ""}
    off = screen is not None and not screen["primary"]
    if screen is None:
        hdr = (hdr_fn(None) if hdr_fn is not None else (hdr_status(None) if look is None else HDR_UNKNOWN))
    else:
        hdr = game_hdr_status(screen, status_fn=hdr_fn)
    if hdr not in HDR_STATUSES:
        hdr = HDR_UNKNOWN
    return {"off_primary": off, "hint": sizes_hint(screen) if off else "",
            "windowed": small, "windowed_hint": windowed_hint(screen) if small else "",
            "hdr": hdr == HDR_ON, "hdr_status": hdr, "hdr_hint": hdr_hint(screen, hdr)}


_UNSET = object()


def game_in_front(names=game_detect.GAME_PROCESSES):
    """Apex 在不在前台（前台窗口归不归 Apex 的进程）：True / False；游戏没开返回 None。只问 Windows，不打开游戏进程。"""
    pid = game_pid(names)
    if not pid:
        return None
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return False
    owner = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    return owner.value == pid


def screen_shows_game(names=game_detect.GAME_PROCESSES, *, pid=_UNSET, hwnd=None, detail=None):
    """主显示器是否仍可能露出 Apex 画面 True 放行 False 暂停 None 游戏未运行或读不到放行"""
    try:
        if pid is _UNSET:
            pid = game_pid(names)
        if not pid:
            return None
        fg = _user32.GetForegroundWindow()
        owner_val = None
        if fg:
            owner = wintypes.DWORD()
            _user32.GetWindowThreadProcessId(fg, ctypes.byref(owner))
            owner_val = owner.value
            if owner_val == pid:
                return True
        apex_hwnd = hwnd if hwnd is not None else find_window(pid)
        if apex_hwnd and _user32.IsIconic(apex_hwnd):
            if detail is not None:
                detail.update(minimized=True, fg_pid=owner_val, ratio=None)
            return False
        if not fg:
            if detail is not None:
                detail.update(minimized=False, fg_pid=None, ratio=None)
            return False
        with physical_pixels():
            mon = window_monitor(fg)
            rect = window_rect(fg) if (mon is not None and mon["primary"]) else None
        ratio = None
        if mon is not None and mon["primary"] and rect is not None:
            if apex_hwnd and not _user32.IsWindowVisible(fg):
                return True
            w, h = rect[2] - rect[0], rect[3] - rect[1]
            if apex_hwnd and (w <= 0 or h <= 0):
                return True
            mon_w = mon["rect"][2] - mon["rect"][0]
            mon_h = mon["rect"][3] - mon["rect"][1]
            if (mon_w <= 0 or mon_h <= 0) and mon.get("size"):
                mon_w, mon_h = mon["size"]
            if mon_w > 0 and mon_h > 0:
                if apex_hwnd and w < mon_w * OVERLAY_MAX_RATIO and h < mon_h * OVERLAY_MAX_RATIO:
                    return True
                ratio = (max(0, round(w * 100 / mon_w)), max(0, round(h * 100 / mon_h)))
        if mon is None or mon["primary"]:
            if detail is not None:
                detail.update(minimized=False, fg_pid=owner_val, ratio=ratio)
            return False
        # 此处有意为之 双屏玩家前台在副屏且游戏未最小化时主屏仍露出游戏
        return True
    except (AttributeError, OSError):
        return None


class ScreenForegroundGate:
    """整屏采集循环用的低开销主屏前台守卫 缓存进程号与句柄减少快照扫描"""

    def __init__(self, names=game_detect.GAME_PROCESSES, refresh_seconds=2.0, clock=time.monotonic):
        self.names = names
        self.refresh_seconds = refresh_seconds
        self.clock = clock
        self._pid = None
        self._hwnd = None
        self._next_refresh = None
        self.last_pause = None

    def check(self):
        try:
            fg = _user32.GetForegroundWindow()
            if fg and self._pid is not None:
                owner = wintypes.DWORD()
                _user32.GetWindowThreadProcessId(fg, ctypes.byref(owner))
                if owner.value == self._pid:
                    self.last_pause = None
                    return True
            now = self.clock()
            if self._next_refresh is None or now >= self._next_refresh:
                self._pid = game_pid(self.names)
                self._hwnd = find_window(self._pid) if self._pid else None
                self._next_refresh = now + self.refresh_seconds
            detail = {}
            shown = screen_shows_game(self.names, pid=self._pid, hwnd=self._hwnd, detail=detail)
            self.last_pause = detail if shown is False else None
            return shown
        except (AttributeError, OSError):
            self.last_pause = None
            return None

    def pause_description(self):
        """格式化最近一次暂停原因（仅查进程快照，不读窗口标题、不打开外部进程）。"""
        if self.last_pause is None:
            return ""
        info = self.last_pause
        name = process_name(info.get("fg_pid")) or "未知进程"
        parts = ["游戏已最小化"] if info.get("minimized") else []
        parts.append(f"前台 {name}")
        ratio = info.get("ratio")
        if ratio is not None:
            parts.append(f"占比 {ratio[0]}%×{ratio[1]}%")
        return "，".join(parts)


class ScreenWatch:
    """托盘程序在游戏开着时每次查进程调用一次 check()（约 5 秒），游戏关了调用 reset()。只在变了的时候写日志：
    第一次看到窗口（有几块显示器时才写）、挪到副屏、挪回主显示器；在主显示器上没铺满（连续 WINDOWED_CHECKS 次才写）、
    又铺满了。最小化了（切出去）不算。look：game_screen，read_mode：见 windowed_mode（测试换成假的）。"""

    def __init__(self, look=game_screen, read_mode=None, in_front=None):
        self.look, self.read_mode, self.in_front = look, read_mode, in_front
        self.last = None  # 上次看到的：None 还没看到窗口 / True 在主显示器上 / False 在副屏上
        self.last_hdr = None  # 上次看到的游戏所在显示器 HDR 状态：None / "on" / "off" / "unknown"
        self.small = 0  # 连续几次在主显示器上没铺满
        self.small_logged = False  # 写过"没铺满"、还没写"铺满了"
        self.shifted_fullscreen = 0  # 全屏/无边框配置下连续未对齐次数
        self.shifted_fullscreen_logged = False  # 已记录全屏持续偏移诊断提示

    def reset(self):
        self.last, self.last_hdr, self.small, self.small_logged = None, None, 0, False
        self.shifted_fullscreen, self.shifted_fullscreen_logged = 0, False

    def check(self, names=game_detect.GAME_PROCESSES):
        try:
            screen = self.look(names)
            mode = windowed_mode(screen, self.read_mode)
        except OSError:
            return
        if screen is None:
            return
        if screen["primary"] != self.last:
            if not screen["primary"]:
                EVO_LOGW("game_window", f"⚠ Apex 的窗口在副屏上（{size_text(screen['size'])}，主显示器 {size_text(screen['primary_size'])}）："
                         "Evo 只截主显示器，这时认不出画面、记不到战绩。总览页上有提示")
            elif self.last is False:
                EVO_LOGI("game_window", "Apex 的窗口回到了主显示器上")
            elif screen["monitors"] > 1:
                EVO_LOGI("game_window", f"Apex 的窗口在主显示器上（一共 {screen['monitors']} 块显示器，Evo 只截主显示器）")
            self.last = screen["primary"]
        self._check_hdr(screen)
        self._check_fill(screen, mode, names=names)

    def _check_hdr(self, screen):
        status = screen.get("hdr")
        if status not in HDR_STATUSES or status == self.last_hdr:
            return
        if status == HDR_ON:
            where = "主屏" if screen.get("primary", True) else "游戏副屏"
            EVO_LOGW("game_window", f"Windows HDR 已开启（{where} {size_text(screen.get('size'))}）｜截屏易过曝，可能影响开箱与大厅识别（Win+Alt+B 开关）")
        elif self.last_hdr == HDR_ON and status == HDR_OFF:
            EVO_LOGI("game_window", "Windows HDR 已关闭")
        elif self.last_hdr == HDR_ON and status == HDR_UNKNOWN:
            EVO_LOGI("game_window", "Windows HDR 状态未知")
        self.last_hdr = status

    def _fill_detail(self, screen):
        offset = _offset_text(screen)
        if screen.get("game_size") and screen["game_size"] == screen.get("primary_size") and offset:
            return f"游戏画面尺寸与主显示器同为 {size_text(screen['game_size'])}，但窗口位置有偏移{offset}"
        return f"游戏画面 {size_text(screen['game_size'])}，主显示器 {size_text(screen['primary_size'])}{offset}"

    def _is_game_in_front(self, names):
        try:
            return self.in_front() if self.in_front is not None else game_in_front(names)
        except (AttributeError, OSError):
            return None

    def _check_fill(self, screen, mode, names=game_detect.GAME_PROCESSES):
        if mode is not None:
            self.shifted_fullscreen = 0
            self.small += 1
            if self.small == WINDOWED_CHECKS:
                why = "Apex 视频设置里是窗口模式" if mode == "窗口" else "多半是窗口模式，Apex 的视频设置没读到"
                EVO_LOGW("game_window", f"⚠ Apex 的游戏画面没铺满主显示器（{why}；{self._fill_detail(screen)}）："
                         "Evo 按整个屏幕找游戏界面，这时认不出画面、记不到战绩。总览页上有提示")
                self.small_logged = True
            return
        self.small = 0
        if self.small_logged and screen["primary"] and screen.get("fills"):
            EVO_LOGI("game_window", "Apex 的游戏画面铺满了主显示器")
            self.small_logged = False
        if screen["primary"] and screen.get("fills") is False and self._is_game_in_front(names) is True:
            self.shifted_fullscreen += 1
            if self.shifted_fullscreen == WINDOWED_CHECKS * 2 and not self.shifted_fullscreen_logged:
                EVO_LOGW("game_window", f"⚠ Apex 视频设置显示为全屏/无边框，但画面持续未与主显示器对齐（{self._fill_detail(screen)}）："
                         "可能是按了 Alt+Enter 临时切窗或窗口标题栏偏移导致画面未对齐")
                self.shifted_fullscreen_logged = True
            return
        self.shifted_fullscreen = 0
        if screen["primary"] and screen.get("fills"):
            self.shifted_fullscreen_logged = False


if __name__ == "__main__":
    found = game_screen()
    if found is None:
        print(f"没找到 Apex 的窗口（游戏没开，或者窗口还没出来）。一共 {monitor_count()} 块显示器。")
    else:
        where = "主显示器" if found["primary"] else "副屏"
        fill = {True: "铺满了", False: "没铺满", None: "看不出（最小化了？）"}[found["fills"]]
        print(f"Apex 的窗口在{where}上（{size_text(found['size'])}），主显示器 {size_text(found['primary_size'])}，"
              f"一共 {found['monitors']} 块显示器")
        print(f"游戏画面 {size_text(found['game_size'])}，{fill}那块显示器；Apex 视频设置：{video_mode() or '读不到'}；"
              f"现在{'在' if game_in_front() else '不在'}前台")
