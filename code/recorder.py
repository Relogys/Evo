"""录像共用的部分：设置（Options、options_from）、码率、找游戏窗口、跑 ffmpeg（录完转 MP4、剪高光、缩略图）、读 MP4 的时长、
录像文件夹超过上限时删最旧的（见 docs/录像.md）。

录一局的不在这里：录制策略"Evo"用 Evo 带的精简 OBS 录（obs_engine.EmbeddedRecording，2026-11-30 起），"OBS"用玩家自己的 OBS 录
（obs_control.ObsRecording）。0.7.0–0.7.6 Evo 自己用 ffmpeg 抓画面（Windows Graphics Capture / 桌面复制）、显卡编码、分段写、
拼 MP4（recorder.Recording），2026-11-30 用户定了换成内置 OBS 以后删掉了（A 卡、驱动版本、5060 这些兼容性问题交给 OBS），
做法和踩过的坑在 git 历史里。ffmpeg.exe 照旧带着（tools/build_ffmpeg.py 编的精简版）：转 MP4、剪高光、截缩略图。
"""

import ctypes
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

import game_lang
import modes
import paths
import process_info

CONFIG_NAME = "recording.json"
FALLBACK_CODEC = "h264"  # 选的编码格式这台电脑编不了时改用它（哪里都能放）
# Windows Graphics Capture 抓的时候，Windows 在被抓的窗口（或屏幕）外面画一圈黄框，告诉用户正在被录。从这个版本号起
# （Windows 11 都是）程序能关掉它；Windows 10（最高 19045）关不掉，玩家打游戏时一直看得到（2026-11-29 群友反馈，
# 用户选了 Windows 10 上改用桌面复制：没有黄框，录整个主屏幕；内置 OBS 也照这样，见 obs_engine）
BORDERLESS_BUILD = 20348
CUSTOM = "custom"  # 画质"自定义"：按玩家选的码率（kbps）录（2026-11-28）
# 录像文件夹里 _ 开头的子文件夹是录的时候的临时文件，不是录像（录像页不列、超过上限不算）：_recording_obs 是内置 OBS
# 录到一半的（obs_engine.TEMP_DIR_NAME），_recording 是 0.7.6 以前 Evo 自己录时的分段。录像都在"年-月"的文件夹里
TEMP_PREFIX = "_"
KEEP_KIND = "edit"  # 旁边 .json 的 highlight.kind 是它的录像（快速剪辑，highlights.save_edit）超过上限时不自动删（kept）
HIGHLIGHT_DIR = "highlights"
MONTH_DIR = re.compile(r"[0-9]{4}-[0-9]{2}")
PATH_COMPONENT = re.compile(r'[^\\/:*?"<>|\x00-\x1f]+')
CLIP_NAMES = {  # 生成片段的文件名；.json 损坏时也用这些名称找回所属的整局。
    "kill": "击杀", "knock": "击倒", "assist_knock": "助攻击倒", "assist": "助攻", "champion": "冠军",
    "knocked": "倒地", "revived": "被扶起", "respawned": "被复活", "dead": "成盒",
}
EDIT_NAME = "剪辑"
CLIP_SUFFIX = re.compile(r"_(" + "|".join(map(re.escape, (*CLIP_NAMES.values(), EDIT_NAME))) + r")[1-9][0-9]*$")
CREATE_NO_WINDOW = 0x08000000
_FFMPEG_SLOTS = threading.BoundedSemaphore(2)  # 限制同时跑的 ffmpeg 个数，防局末收尾与缩略图并发抢核/抢盘
_DECODER_CACHE_LOCK = threading.Lock()
_DECODER_CACHE = {}
_DECODER_CACHE_MAX = 16
_DECODER_FAIL_TTL = 60.0
_DECODER_LINE = re.compile(r"^\s*[VAS.][F.][S.][X.][B.][D.]\s+([A-Za-z0-9_]+)\b")
_NO_DECODER_RE = re.compile(r"no decoder found|decoder\b[^\n]*\bnot found|unknown decoder", re.I)
SIDECAR_TRIES, SIDECAR_WAIT = 4, 0.02  # 换 .json 时碰到别人正在读它：隔 20 毫秒再试，最多 4 次（见 _replace）


def load_rules():
    return game_lang.load(CONFIG_NAME)


def _log():
    """写进 Evo 的运行记录（托盘程序的 logger）。"""
    import logging

    return logging.getLogger("evo").info


def find_ffmpeg(data_dir=None):
    """ffmpeg.exe 的路径，找不到返回 None。依次看：Evo 自带的（安装包里 Evo\\ffmpeg\\ffmpeg.exe，
    tools/build_ffmpeg.py 编的精简版，0.7.0 起正式版也带）、数据文件夹里的 ffmpeg\\ffmpeg.exe、
    环境变量 EVO_FFMPEG、PATH、winget 装的（Gyan.FFmpeg，开发时用）。GitHub 上的源码没有编好的：一般都找不到。

    2026-12-06（维护者 #75 的意见）：以前第一个候选是设置里的 `recording_ffmpeg`，可 Evo 从来没写过这个键——
    它只会被别人塞进数据文件夹的 settings.json 决定，而且白名单改个名就能绕过，所以**干脆不读它了**。
    数据文件夹里的 `ffmpeg\\ffmpeg.exe` 照旧认：那是玩家自己放的。"""
    for path in (paths.EXE_DIR / "ffmpeg" / "ffmpeg.exe",
                 Path(data_dir) / "ffmpeg" / "ffmpeg.exe" if data_dir else None,
                 os.environ.get("EVO_FFMPEG")):
        if path and Path(path).is_file():
            return str(path)
    which = shutil.which("ffmpeg")
    if which and Path(which).is_file():
        return str(which)
    pattern = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\ffmpeg.exe")
    for path in sorted(glob.glob(pattern))[-1:]:
        if path and Path(path).is_file():
            return str(path)
    return None


def run_ffmpeg(ffmpeg, args, timeout=30, cwd=None):
    """跑一条 ffmpeg 命令（不弹窗口），返回 (退出码, 标准错误的文字)。超时返回 (None, "超时")。
    只给 Evo 自己起的 ffmpeg 限视频线程、降优先级、开省电限速并限并发，不碰玩家的 OBS、游戏。"""
    # 只限滤镜线程（-filter_threads 是全局选项）；不加 -threads：放在 -i 前会限解码器，
    # 实测 2560×1440 缩略图墙钟 206→412 ms 翻倍、CPU 仅降约 20%；峰值由低优先级 + EcoQoS + 并发上限控制
    command = [ffmpeg, "-hide_banner", "-filter_threads", "1", *args]
    flags = CREATE_NO_WINDOW | process_info.BELOW_NORMAL_PRIORITY_CLASS
    with _FFMPEG_SLOTS:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                                creationflags=flags)
        try:
            process_info.throttle(proc.pid, handle=getattr(proc, "_handle", None))
            _, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return None, "超时"
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
            raise
    return proc.returncode, stderr.decode("utf-8", "replace")


def ffmpeg_supports_decoder(ffmpeg, codec):
    """检查给定 ffmpeg 可执行文件是否编译了指定解码器，结果按文件指纹缓存。"""
    if not ffmpeg or not codec:
        return False
    # 此处有意为之 仅认磁盘真实文件不查 PATH 避免单测假路径串读宿主 ffmpeg
    try:
        resolved = Path(ffmpeg).resolve()
        st = resolved.stat()
    except OSError:
        return False
    key = (str(resolved), st.st_mtime_ns, st.st_size)
    now = time.monotonic()
    with _DECODER_CACHE_LOCK:
        entry = _DECODER_CACHE.get(key)
        if entry is not None:
            decoders, expires = entry
            if expires is None or now < expires:
                return bool(decoders and str(codec).strip().lower() in decoders)
            _DECODER_CACHE.pop(key, None)
    parsed = None
    try:
        proc = subprocess.run(
            [str(resolved), "-hide_banner", "-decoders"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            creationflags=CREATE_NO_WINDOW | process_info.BELOW_NORMAL_PRIORITY_CLASS,
        )
        if proc.returncode == 0:
            text = proc.stdout.decode("utf-8", "replace")
            found = frozenset(
                m.group(1).lower()
                for line in text.splitlines()
                if (m := _DECODER_LINE.match(line))
            )
            if found:
                parsed = found
    except (OSError, subprocess.TimeoutExpired):
        parsed = None
    expires = None if parsed is not None else (time.monotonic() + _DECODER_FAIL_TTL)
    with _DECODER_CACHE_LOCK:
        _DECODER_CACHE.pop(key, None)
        if len(_DECODER_CACHE) >= _DECODER_CACHE_MAX:
            _DECODER_CACHE.pop(next(iter(_DECODER_CACHE)))
        _DECODER_CACHE[key] = (parsed, expires)
    return bool(parsed and str(codec).strip().lower() in parsed)


SOURCE_KEY = "recording_source"
SOURCES = ("window", "desktop")  # window = 只录 Apex 的窗口（WGC，默认，仅 Win11）；desktop = 录整个屏幕（桌面复制，游戏所在的那块）


@dataclass
class Options:
    """怎么录（设置页的选项，没设过的用 config/recording.json 的默认）。"""
    source: str = "window"  # window = 只抓游戏窗口（默认，2026-11-20 用户定的；找不到、Windows 10 时录整个屏幕）；desktop = 录整个屏幕（游戏所在的那块）
    size: str = "1080p"  # config 里 sizes 的一项：native / 1080p / 720p（默认 1080p 60 帧标准：2026-11-20 用户看样片选的）
    fps: int = 60
    codec: str = "h264"  # config 里 encoders 的一项：h264（默认）/ hevc（2026-12-09 加的）/ av1（2026-11-26：先在游戏里试过 AV1 再说）
    quality: str = "standard"  # config 里 bits_per_pixel 的一项：best / high / standard / small；或 custom（按 kbps 录）
    kbps: int = 12000  # 画质选 custom 时的码率（config 的 custom_kbps 里的一项，2026-11-28）
    audio: bool = True
    audio_source: str = "game"  # 声音：game = 只录 Apex；system = 电脑上所有的声音（系统内录，2026-11-21 用户要的两档）
    # 电脑上所有的声音录哪个播放设备（2026-12-02 用户要的：NGENUITY、Sonar 这类耳机软件把游戏和语音分成几个设备，
    # 只录 Windows 默认的那个录不到队友语音）：设备 ID（obs_engine.playback_devices），"" = Windows 默认；名字写日志用
    audio_device: str = ""
    audio_device_name: str = ""
    mic: bool = False  # 同时录麦克风（默认关）：开了以后第 1 条音轨是混好的，原声各自另存一条
    mic_volume: int = 100  # 麦克风的音量（%，设置页的滑块，0–200）
    # 录哪个麦克风（反馈版 #19，2026-12-05：电脑上有几个麦克风时，Windows 默认的不一定是玩家说话用的那个）：
    # 设备 ID（obs_engine.microphones），"" = Windows 默认；名字写日志用
    mic_device: str = ""
    mic_device_name: str = ""


AUDIO_SOURCES = ("game", "system")
# 从哪里开始录（设置页，2026-12-01 用户要的）：drop = 跳伞时（默认）：认出左下角你的传奇才开录，不录选传奇那一段；
# select = 选传奇时：看到开局画面就开录（以前一直是这样）。记录程序（match_recording）照这个开录，设置页（panel_recordings）显示、保存
START_KEY = "recording_start"
START_POINTS = ("drop", "select")


def start_point(settings):
    """设置里的录制起点（drop / select），没设过、不认得的是 drop。"""
    value = settings.get(START_KEY)
    return value if value in START_POINTS else START_POINTS[0]


# 录哪些模式（设置页的三个勾，2026-12-04 网友 PR #39 加的，比如只录排位）：排位 / 匹配 / 外卡（开局横幅、外卡圆标认得出的
# 只有这三种），没设过 = 全都录（和以前一样）。认不出模式的局照常录（2026-12-05 维护者定的），所以"其他"总算勾上、
# 页面上不给勾。怎么认这一局是什么模式见 match_recording.MatchRecorder._match_mode
MODES_KEY = "recording_modes"
CHOOSABLE_MODES = (modes.RANKED, modes.PUBS, modes.WILDCARD)


def wanted_modes(settings):
    """设置里勾了哪些模式（set，总带着"其他"）。没设过、不是列表的 = 全都勾；不认得的值不算。"""
    value = settings.get(MODES_KEY)
    if not isinstance(value, list):
        return set(modes.MODES)
    return {m for m in value if m in CHOOSABLE_MODES} | {modes.OTHER}

MIC_VOLUME = (0, 200, 5)  # 麦克风音量滑块：最小、最大、一格（%）
TRACK_TITLES = {"mix": "混音", "game": "游戏", "system": "电脑上所有的声音", "mic": "麦克风"}  # MP4 里每条音轨的名字


def track_title_args(tracks):
    """给 MP4 里每条音轨写上名字的 ffmpeg 参数（tracks：.json 里 audio 的 tracks，如 ["mix", "game", "mic"]）。
    title 在 MP4 里是 name；有的播放器显示 handler_name，两个都写。剪高光（highlights.py）时照抄整局的。"""
    args = []
    for i, title in enumerate(tracks or []):
        name = TRACK_TITLES.get(title, title)
        args += [f"-metadata:s:a:{i}", f"title={name}", f"-metadata:s:a:{i}", f"handler_name={name}"]
    return args


AUDIO_DEVICE_KEY = "recording_audio_device"  # {"id": 设备 ID, "name": 名字}；没有 = Windows 默认（2026-12-02）
MIC_DEVICE_KEY = "recording_mic_device"  # 录哪个麦克风，写法同上（反馈版 #19，2026-12-05）


def device_choice(settings, key=AUDIO_DEVICE_KEY):
    """设置里选的播放设备（key 换成 MIC_DEVICE_KEY 是麦克风）(ID, 名字)，没选（Windows 默认）、不对的是 ("", "")。"""
    value = settings.get(key)
    if isinstance(value, dict) and isinstance(value.get("id"), str) and value["id"]:
        return value["id"], str(value.get("name") or "")
    return "", ""


def options_from(settings, rules=None):
    """设置（settings.json 的内容）→ Options。没设过的、配置里已经没有的那一档（比如以前的 "low"）用默认。"""
    rules = rules or load_rules()
    default = Options()
    mic_device, mic_device_name = device_choice(settings, MIC_DEVICE_KEY)

    def pick(key, allowed, fallback, cast=str):
        try:
            value = cast(settings.get(key))
        except (TypeError, ValueError):
            return fallback
        return value if value in allowed else fallback
    return Options(source=pick(SOURCE_KEY, SOURCES, default.source),
                   size=pick("recording_size", rules["sizes"], default.size),
                   fps=pick("recording_fps", rules["fps"], default.fps, int),
                   codec=pick("recording_codec", rules["encoders"], default.codec),
                   quality=pick("recording_quality", [*rules["bits_per_pixel"], CUSTOM], default.quality),
                   kbps=pick("recording_kbps", rules["custom_kbps"], rules["custom_kbps_default"], int),
                   audio=bool(settings.get("recording_audio", default.audio)),
                   audio_source=pick("recording_audio_source", AUDIO_SOURCES, default.audio_source),
                   audio_device=device_choice(settings)[0], audio_device_name=device_choice(settings)[1],
                   mic=settings.get("recording_mic") is True,
                   mic_volume=pick("recording_mic_volume", range(MIC_VOLUME[0], MIC_VOLUME[1] + 1), default.mic_volume, int),
                   mic_device=mic_device, mic_device_name=mic_device_name)


_user32 = ctypes.WinDLL("user32")
_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]


def find_window(pid):
    """pid 这个进程最大的那个看得见的顶层窗口（窗口句柄），没有返回 None。

    只问 Windows"这个窗口归哪个进程"（GetWindowThreadProcessId），不打开那个进程（原则 1）。不用 ffmpeg 的
    window_exe：它要对每个窗口的进程（包括 Apex）打开一个查询句柄读程序名（2026-11-20 看 ffmpeg 源码发现的）。
    进程号由记录程序给（game_detect 从进程列表里找的，也不打开进程）。"""
    if not pid:
        return None
    try:
        import observer_testlab
    except ImportError:
        observer_testlab = None
    if observer_testlab is not None:
        target = observer_testlab.get_active_test_target()
        if target and int(target.get("pid") or 0) == int(pid) and int(target.get("hwnd") or 0) > 0:
            return int(target["hwnd"])
    found = []

    def visit(hwnd, _):
        owner = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _user32.IsWindowVisible(hwnd):
            rect = wintypes.RECT()
            if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                area = (rect.right - rect.left) * (rect.bottom - rect.top)
                if area > 0:
                    found.append((area, hwnd))
        return True

    _user32.EnumWindows(_ENUM_PROC(visit), 0)
    return max(found)[1] if found else None


def window_capture_has_border(build=None):
    """这台电脑用 Windows Graphics Capture 抓的时候，屏幕上会不会有关不掉的黄框（Windows 10）。build：Windows 的版本号。"""
    return (sys.getwindowsversion().build if build is None else build) < BORDERLESS_BUILD


def bitrate(rules, width, height, fps, codec, quality, kbps=None):
    """码率（bps）= 宽 × 高 × 帧数 × 每像素的位数 × 编码格式的系数（见 config/recording.json）。
    画质选自定义（CUSTOM）时就是玩家选的 kbps，不管分辨率、帧数、编码格式（像 Outplayed 那样，2026-11-28）。"""
    if quality == CUSTOM:
        return int((kbps or rules["custom_kbps_default"]) * 1000)
    return int(width * height * fps * rules["bits_per_pixel"][quality] * rules["codec_factor"][codec])


def mp4_duration(path):
    """MP4 有多长（秒），读不出返回 None。只读文件开头（录像拼好时加了 +faststart）的 moov/mvhd，不用 ffmpeg。"""
    import struct
    try:
        with open(path, "rb") as f:
            while True:
                head = f.read(8)
                if len(head) < 8:
                    return None
                size, kind = struct.unpack(">I4s", head)
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0] - 8
                if kind == b"moov":
                    body = f.read(min(size - 8, 1 << 16))
                    at = body.find(b"mvhd")
                    if at < 0:
                        return None
                    version = body[at + 4]
                    if version == 1:
                        scale, length = struct.unpack(">IQ", body[at + 24:at + 36])
                    else:
                        scale, length = struct.unpack(">II", body[at + 16:at + 24])
                    return length / scale if scale else None
                if size < 8:
                    return None
                f.seek(size - 8, 1)
    except (OSError, struct.error, IndexError):
        return None


FILE_ATTRIBUTE_HIDDEN = 0x2
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
try:  # 自己加载一份：ctypes.windll.kernel32 是大家共用的，别的库可能改过函数的参数类型
    _k32 = ctypes.WinDLL("kernel32")
    _k32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    _k32.GetFileAttributesW.restype = wintypes.DWORD
    _k32.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    _k32.SetFileAttributesW.restype = wintypes.BOOL
except (AttributeError, OSError):
    _k32 = None


def set_hidden(path, hidden=True):
    """把文件设成隐藏（hidden=False 去掉隐藏）。录像旁边的 .json、.jpg 用（2026-12-01 用户定的，反馈版 #12："每个视频
    都会额外生成一个图片和 .json，太影响找素材"；录像页要用，不能删，设成隐藏以后资源管理器默认看不到）。
    文件不在、设不了返回 False。"""
    if _k32 is None:
        return False
    attrs = _k32.GetFileAttributesW(str(path))
    if attrs == INVALID_FILE_ATTRIBUTES:
        return False
    want = attrs | FILE_ATTRIBUTE_HIDDEN if hidden else attrs & ~FILE_ATTRIBUTE_HIDDEN
    return want == attrs or bool(_k32.SetFileAttributesW(str(path), want))


def is_hidden(path):
    """文件在、而且是隐藏的。"""
    attrs = _k32.GetFileAttributesW(str(path)) if _k32 is not None else INVALID_FILE_ATTRIBUTES
    return attrs != INVALID_FILE_ATTRIBUTES and bool(attrs & FILE_ATTRIBUTE_HIDDEN)


def trial_description(video):
    """试录摘要用成片的旁注，反映实际录到的规格以及黑屏、中途停止。"""
    try:
        meta = json.loads(video.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    duration = meta.get("duration") or mp4_duration(video)
    detail = [f"{duration:.1f} 秒"] if duration else []
    size = meta.get("size")
    if size:
        detail.append(f"{size[0]}×{size[1]}")
    if meta.get("encoder"):
        detail.append(meta["encoder"])
    detail.append(f"{video.stat().st_size / 2**20:.1f} MB")
    if (meta.get("obs") or {}).get("stopped_early"):
        detail.append("中途停止")
    if meta.get("black"):
        detail.append("画面全黑")
    return " · ".join(detail)


def write_sidecar(video, meta):
    """写录像旁边同名的 .json（事件、选项……），写完设成隐藏（#12）。已经是隐藏的先去掉隐藏再写：Windows 上覆盖写
    一个隐藏文件会被拒绝（PermissionError）。返回 .json 的路径。

    先写 `.json.tmp` 再换过去（2026-12-06）：写到一半被杀、断电，不会留下一个截断的 .json——那样这一局录像在录像页里
    没有事件、没有名次和传奇，剪不了高光，"按条件保留"也判不了。"""
    path = Path(video).with_suffix(".json")
    set_hidden(path, False)
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        _replace(temp, path)  # 换过去的是个新文件，隐藏属性要在换完以后重设
    except OSError:
        temp.unlink(missing_ok=True)  # 换不过去：别把写了一半的 .tmp 留在录像文件夹里
        # 原来那个 .json 别因为这次失败变成可见的（复核 2026-12-06）；设不回去也照样抛出原来那个异常
        try:
            set_hidden(path, True)
        except OSError:
            pass
        raise
    set_hidden(path, True)
    return path


def _replace(temp, path, tries=SIDECAR_TRIES, wait=SIDECAR_WAIT):
    """把 temp 换到 path 上（os.replace）。别人正打开着 path 读（录像页、资源管理器、记录程序自己在读另一局的 .json）
    时 Windows 上 os.replace 抛 PermissionError，以前直接把 add_events 带崩、记录程序整个停下（2026-12-06 维护者
    反映的）；隔 20 毫秒再试，最多 4 次。还是不行就抛出去，由调用方决定（add_events 接住、记一行日志）。"""
    for attempt in range(1, tries + 1):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt >= tries:
                raise
            time.sleep(wait)


def hide_sidecars(videos):
    """以前的录像旁边还没隐藏的 .json、.jpg 设成隐藏（#12：0.7.7 以前录的；录像页打开、录完一局清理时做）。"""
    for video in videos:
        for extra in (Path(video).with_suffix(".json"), Path(video).with_suffix(".jpg")):
            set_hidden(extra, True)


def make_thumbnail(ffmpeg, video, at, out=None, width=480):
    """在录像的 at 秒处截一张小图（JPG，宽 width），存在录像旁边同名的 .jpg（设成隐藏，#12）。成功返回路径。"""
    out = Path(out or Path(video).with_suffix(".jpg"))
    set_hidden(out, False)  # 已经有一张隐藏的：ffmpeg 覆盖写会被拒绝
    code, _ = run_ffmpeg(ffmpeg, ["-y", "-loglevel", "error", "-ss", f"{max(0.0, at):.2f}", "-i", str(video),
                                  "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(out)], timeout=60)
    if code == 0 and out.exists():
        set_hidden(out, True)
        return out
    return None


# 录完看录像是不是整段全黑（2026-12-05 用户定的方案 D：反馈版 #117、#137、#162 都是"录像黑屏、声音正常"，
# 玩家打完才发现）：均匀抽几帧，每帧都几乎是纯黑才算。黑画面录出来亮度是 16（有限范围）或 0，一点起伏都没有；
# 游戏里再暗的画面也有界面、准星，标准差不会这么小
BLACK_SAMPLES = 8
BLACK_MEAN = 24  # 一帧的平均亮度（0–255）不到这个
BLACK_STDEV = 3.0  # 而且亮度的标准差不到这个，算黑的


def _probe_frame_luma(ffmpeg, video, at):
    """抽单帧亮度并标记明确缺解码器，供 black_video 首帧早退避免空跑。"""
    code, err = run_ffmpeg(ffmpeg, ["-loglevel", "info", "-skip_frame", "nokey", "-noaccurate_seek",
                                    "-ss", f"{max(0.0, at):.2f}", "-i", str(video), "-map", "0:v:0", "-frames:v", "1",
                                    "-vf", "scale=320:-2,showinfo", "-f", "null", "-"], timeout=60)
    m = re.search(r"mean:\[(\d+(?:\.\d+)?)[^\]]*\]\s*stdev:\[(\d+(?:\.\d+)?)", err or "")
    if code == 0 and m:
        return (float(m.group(1)), float(m.group(2))), False
    return None, bool(code not in (0, None) and _NO_DECODER_RE.search(err or ""))


def frame_luma(ffmpeg, video, at):
    """录像 at 秒附近那个关键帧的亮度 (平均, 标准差)（0–255，ffmpeg 的 showinfo 算的：Evo 带的精简 ffmpeg 里有它，
    没有输出原始画面的格式）；读不出返回 None。只解关键帧（-skip_frame nokey、不精确跳转），一帧零点几秒。"""
    return _probe_frame_luma(ffmpeg, video, at)[0]


def is_black(luma):
    mean, stdev = luma
    return mean < BLACK_MEAN and stdev < BLACK_STDEV


def black_video(ffmpeg, video, duration, samples=BLACK_SAMPLES):
    """录像是不是整段全黑：在中间 90% 里均匀抽 samples 帧，碰到一帧不黑马上说不是（正常的录像只读一帧）；
    读出来的不少于一半、每帧都黑才算黑。返回 {"black": True / False, "frames": 读出来几帧}；
    没有 ffmpeg、ffmpeg 缺少对应解码器或读不出来返回 None。"""
    if not ffmpeg or not duration or duration <= 0:
        return None
    read = 0
    for i in range(samples):
        luma, unsupported = _probe_frame_luma(ffmpeg, video, duration * (0.05 + 0.9 * (i + 0.5) / samples))
        if unsupported:
            return None
        if luma is None:
            continue
        read += 1
        if not is_black(luma):
            return {"black": False, "frames": read}
    return {"black": True, "frames": read} if read * 2 >= samples else None


THUMB_PRIORITY = ("champion", "kill", "knock")


def thumbnail_time(events, duration):
    """缩略图截哪一刻：优先取冠军、击杀、击倒中最高优先级类别的最后一次事件前 1 秒，否则取末次事件前 1 秒，无事件取 40% 处。"""
    valid = [
        e for e in (events or ())
        if isinstance(e, dict) and isinstance(e.get("t"), (int, float))
        and not isinstance(e.get("t"), bool) and math.isfinite(e["t"])
    ]
    for kind in THUMB_PRIORITY:
        hits = [e["t"] for e in valid if e.get("kind") == kind]
        if hits:
            return max(0.0, hits[-1] - 1.0)
    if valid:
        return max(0.0, valid[-1]["t"] - 1.0)
    return max(0.0, (duration or 0) * 0.4)


def safe_name(text):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", str(text)).strip("_") or "录像"


class RecordingUnavailable(Exception):
    """这台电脑录不了（找不到 ffmpeg、内置 OBS，没有硬件编码器，OBS 连不上……），说明在 str(e) 里。"""


def video_files(out_dir):
    """录像文件夹里的录像：按月份分的文件夹（年-月）里的整局录像，和「highlights」文件夹（和月份文件夹同级）里的片段
    ——都是一层子文件夹，下面这个遍历两处都看得到（2026-12-06 加了「highlights」文件夹）。不算 _ 开头的临时文件夹
    （内置 OBS 正在录的、以前没拼完的分段）。"""
    root = Path(out_dir).resolve()
    return [video for parent in Path(out_dir).glob("*")
            if not parent.name.startswith(TEMP_PREFIX) and parent.resolve() == root / parent.name
            for video in parent.glob("*.mp4")]


def group_path(video, meta):
    """一局的整局路径。旧片段和整局同目录，新片段用安全的 highlight.of_dir 指向整局的文件夹。"""
    video = Path(video)
    highlight = meta.get("highlight") if isinstance(meta, dict) else None
    if not isinstance(highlight, dict):
        return video
    name = highlight.get("of")
    if not isinstance(name, str) or not PATH_COMPONENT.fullmatch(name) or Path(name).suffix.lower() != ".mp4":
        return video
    if "of_dir" not in highlight:
        return video.with_name(name) if video.parent.name.lower() != HIGHLIGHT_DIR else video
    parent = _group_folder(video, highlight["of_dir"])
    return parent / name if parent is not None else video


def _group_folder(video, name):
    if (not isinstance(name, str) or not PATH_COMPONENT.fullmatch(name) or name.endswith((".", " "))
            or name.startswith(TEMP_PREFIX) or name.lower() == HIGHLIGHT_DIR):
        return None
    base = video.parent.parent
    if video.parent.name.lower() == HIGHLIGHT_DIR and name == base.name and not MONTH_DIR.fullmatch(name):
        return base  # 手动放在月份文件夹之外的整局，片段放在旁边的 highlights。
    parent = base / name
    return parent if parent.resolve().parent == base.resolve() else None


def filename_group(video):
    """旁注读不出归属时，用 Evo 生成片段的名字推回整局和片段类型。"""
    suffix = CLIP_SUFFIX.search(video.stem)
    if suffix is None:
        return video, None
    stem = video.stem[:suffix.start()]
    parent = video.parent
    if parent.name.lower() == HIGHLIGHT_DIR:
        parent = _group_folder(video, stem[:7]) if MONTH_DIR.fullmatch(stem[:7]) else None
    return (parent / (stem + ".mp4") if parent is not None else video), suffix[1]


def is_favorite(full):
    """整局旁边的收藏标记也保护它的片段，只有高光时也能收藏。"""
    try:
        Path(full).with_suffix(".favorite").lstat()
    except FileNotFoundError:
        return False
    return True


def favorite_owner(full):
    """返回自动收藏的战绩编号。旧标记、手动收藏或无法识别的内容都不能由战绩页移除。"""
    marker = Path(full).with_suffix(".favorite")
    if marker.is_symlink():
        return None
    try:
        with marker.open("rb") as f:
            match = re.fullmatch(rb"match:([0-9]+)", f.read(64))
    except FileNotFoundError:
        return None
    return int(match[1]) if match else None


def set_favorite(full, enabled, *, match_id=None):
    """调用方持有 library_lock：收藏标记独立于会被赛后识别更新的 .json。"""
    marker = Path(full).with_suffix(".favorite")
    if not enabled:
        marker.unlink(missing_ok=True)
        return
    try:
        with marker.open("xb") as f:
            if match_id is not None:
                f.write(f"match:{match_id}".encode("ascii"))
    except FileExistsError:
        if match_id is not None or favorite_owner(full) is None:
            return
        # 明确选择保留录像后转为手动收藏，原子替换，始终保有标记。
        with tempfile.NamedTemporaryFile(dir=marker.parent, delete=False) as f:
            temp = Path(f.name)
        try:
            _replace(temp, marker)
        finally:
            temp.unlink(missing_ok=True)
    set_hidden(marker)


@contextmanager
def library_lock(video):
    """收藏和删除共用录像目录下的锁。锁被占用时立即报错，调用方提示重试或跳过。"""
    import msvcrt

    lock_path = Path(video).parent.parent / ".evo-recordings.lock"
    with lock_path.open("a+b") as lock:
        set_hidden(lock_path)
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def kept(video):
    """超过上限时保留已收藏的整局和片段，以及快速剪辑。"""
    favorite, edit, _ = _protection(Path(video))
    return favorite or edit


def _protection(video):
    """返回收藏、快速剪辑、是否遇到异常的 .json。读取收藏标记失败时由调用方决定。"""
    bad = False
    try:
        meta = json.loads(video.with_suffix(".json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        meta = None
    except (OSError, ValueError):
        meta, bad = None, True
    else:
        bad = not isinstance(meta, dict)
    hl = meta.get("highlight") if isinstance(meta, dict) else None
    edit = isinstance(hl, dict) and hl.get("kind") == KEEP_KIND
    group = group_path(video, meta)
    if group != video:
        return is_favorite(video) or is_favorite(group), edit, bad
    group, kind = filename_group(video)
    edit = edit or kind == EDIT_NAME
    bad = bad or hl is not None or kind is not None or video.parent.name.lower() == HIGHLIGHT_DIR
    return is_favorite(video) or (group != video and is_favorite(group)), edit, bad


def protected_usage(videos):
    """收藏和免清理所占的字节数；同一个 MP4 既收藏又是快速剪辑时只计一次。"""
    favorites = protected = 0
    for video in videos:
        video = Path(video)
        try:
            favorite, edit, _ = _protection(video)
            if not (favorite or edit):
                continue
            size = video.stat().st_size
        except OSError:
            continue
        protected += size
        if favorite:
            favorites += size
    return favorites, protected


def enforce_limit(out_dir, max_bytes, log=print):
    """录像文件夹超过上限时，从最旧的录像删起（MP4 和同名的 .json、.jpg 一起删），直到不超过。返回删掉的 MP4。
    快速剪辑与收藏的整局及片段算进已用的空间，清理时跳过。"""
    videos = sorted(video_files(out_dir), key=lambda p: p.stat().st_mtime)
    hide_sidecars(videos)  # 以前录的旁边的 .json、.jpg 也藏起来（#12）
    total = sum(p.stat().st_size for p in videos)
    protected = 0
    removed, stuck, unreadable = [], [], []
    for video in videos:
        if total < max_bytes:
            break
        try:
            with library_lock(video):
                favorite, edit, bad = _protection(video)
                if bad:
                    unreadable.append(video.name)
                if favorite or edit:
                    protected += video.stat().st_size
                    continue
                if total == max_bytes:
                    continue
                size = video.stat().st_size
                video.unlink()
                for path in (video.with_suffix(".json"), video.with_suffix(".jpg")):  # 事件、缩略图
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
        except OSError as e:
            # 录像目录锁或 MP4 被占用时跳过，等下一次清理。
            # 以前这里没包 try，一次删不掉就把后台线程带走（日志里什么都没有），录像上限形同虚设（2026-12-06）
            stuck.append(f"{video.name}（{e}）")
            continue
        total -= size
        removed.append(video)
    if stuck:  # 合成一行：整个文件夹都删不掉时（比如没有权限）不至于每局刷几十行
        more = " 等" if len(stuck) > 2 else ""
        log(f"录像：{len(stuck)} 个删不掉（录像目录可能正忙，或文件正在播放），跳过、下次再删：{'；'.join(stuck[:2])}{more}")
    # 清理在每局录完后跑：最新的那个就是刚录完的这一局（或它的高光）。收藏和剪辑快占满上限时连它也删，日志要说清楚，
    # 不能写成"删掉最旧的"（2026-12-08 审 #84：收藏没到上限、差不到一局时，新录的照样被删，玩家看不出来）
    newest_gone = bool(removed) and videos[-1] in removed
    if removed:
        log(f"录像：超过上限 {max_bytes / 2 ** 30:.0f} GB，" + (
            f"删掉 {len(removed)} 个，连最新录的 {videos[-1].name} 也删了" if newest_gone else f"删掉最旧的 {len(removed)} 个"))
    if unreadable:
        log(f"录像：{len(unreadable)} 个录像的 .json 读不到或归属不正确，按文件名检查收藏和剪辑：{'；'.join(unreadable[:2])}")
    if protected and (protected >= max_bytes or newest_gone):
        log(f"录像：收藏和快速剪辑共 {protected / 2 ** 30:.1f} GB，"
            + ("已达到硬盘上限" if protected >= max_bytes else "加上新录的一局就超过硬盘上限")
            + "，新录的未收藏录像可能被清理。可调大上限或取消部分收藏。")
    return removed
