"""内置 OBS 录像：录制策略"Evo"用 Evo 带的一份精简 OBS 录（2026-11-30 用户定的，见 docs/录像.md"内置 OBS"）。

站在 OBS 的肩膀上：显卡编码（N 卡、A 卡、Intel）、抓窗口、录声音这些兼容性问题交给 OBS（Evo 自己用 ffmpeg 录时
A 卡、驱动版本、5060 都踩过坑）。精简版是 tools/obs_lite.py 做的：安装包里 Evo\\obs，源码运行时 dist\\obs。玩家看不到它：
- 一局开始时：把设置页的画质（分辨率、帧数、编码格式、码率、B 帧）和声音翻译成 OBS 的设置（便携模式，设置在它自己的
  文件夹里，不碰玩家自己装的 OBS），隐藏启动（没有窗口、没有托盘图标，2026-11-30 实测），让它开始录；打完让它停、关掉它
  （开着不录也占约 200 MB 内存，启动只要约 1.5 秒）
- 怎么控制它：不用 OBS 自带的控制接口 obs-websocket（它监听所有网卡，Windows 会弹防火墙窗口，2026-11-30 实测），
  用 Evo 自己的小插件（tools/obs_evo_control.c，精简版里顶替 obs-websocket）：一条本机命名管道（名字每次随机，
  启动时放在环境变量 EVO_OBS_PIPE 里），每次连接发一行命令（status / start / stop / size / swap）、收一行 JSON
- 抓画面只用窗口采集（Windows Graphics Capture）和显示器采集（桌面复制），不用会注入游戏的"游戏采集"（原则 1）。
  Windows 10 上窗口采集有黄框（recorder.window_capture_has_border），直接用显示器采集；窗口采集抓不到画面时也换成显示器采集。
  OBS 在显卡上缩放，显示器采集也能缩成 1080p（Evo 自己的桌面复制不能缩放）。
  注意：OBS 找窗口时会对各个窗口的进程打开一个只能查程序名的句柄（任务管理器也这样，不读内存）；Evo 自己的 ffmpeg 录法是绕开这一步的
- 编码器：先探一遍这台电脑上的 OBS 能用哪些（启动一次、读它日志里的 Available Encoders，每次运行记录程序探一次；
  N 卡插件的检测超时这类靠不住的结果不记住、开录时再探，见 unsure），按 config/recording.json 的 obs_encoders 挑；
  AMD、Intel 的只在 OBS 用的就是这家的显卡时才用（fits：N 卡驱动太旧时不退到核显，反馈版 #102）。不能先写一个 OBS 用不了的编码器：它启动时会弹"缺少编码器"的窗
- 显卡：录整个屏幕时 OBS 要跑在接屏幕的那块显卡上（不然桌面复制全黑，反馈版 #117、#137）：开始录之前看它日志里用的哪块，
  不对就在 Windows 图形设置里给 obs64.exe 选对的那块、再启动一次（adapter_check、obs_gpu）
- 声音：只录 Apex（应用音频采集）/ 电脑上所有的声音（桌面音频），麦克风另开；开了麦克风时第 1 条音轨是混好的，原声各一条
  （麦克风音量在 OBS 里是整个源的音量：混音和麦克风那条都跟着变，Evo 自己录时只改混音里的）
- 录完：沿用 obs_control.ObsRecording（停下、原样转成 MP4 放进保存位置、写 .json；对局中被停了照常收那段）
- 设置页：检测编码器（probe，结果记进设置，打开设置页不用每次启动 OBS）、测试麦克风（MicCheck：启动一次 OBS 只录麦克风）
- Evo 崩了时 OBS 录到一半的文件：下次开录前转成 MP4 收进录像页（recover_leftovers，名字后面加"_未完成"）
- 设置页（面板进程）和记录程序（记录子进程）可能同时启动内置 OBS：改它的设置文件到它读完设置之间加锁（config_lock）
"""

import contextlib
import ctypes
import ctypes.wintypes as wt
import json
import msvcrt
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import obs_control
import paths
import process_info
import recorder
import system_load

DIR_ENV = "EVO_OBS_DIR"  # 精简版 OBS 的文件夹（不设时找 Evo\obs、dist\obs）
PROFILE = COLLECTION = "Evo"
TEMP_DIR_NAME = "_recording_obs"  # OBS 录的时候文件放在录像文件夹里的这个子文件夹（转成 MP4 以后删掉）
VIDEO, FALLBACK, GAME_AUDIO, MIC = "游戏画面", "整个屏幕", "游戏声音", "麦克风"  # OBS 里源的名字（日志里看得到）
START_SECONDS = 20  # 启动 OBS 到开始录最多等多久
STOP_SECONDS = 30  # 让 OBS 停下、写完文件最多等多久
STATUS_SECONDS = 5  # 对局中多久问一次 OBS 还在不在录
PROBE_SECONDS = 25  # 探编码器时等 OBS 启动好最多等多久
CAPTURE_CHECK_SECONDS = 3  # 开始录以后等窗口采集出画面最多等多久，等不到换成显示器采集
QUIT_SECONDS = 5  # 结束 OBS 以后等它退出最多等多久
PIPE_ENV = "EVO_OBS_PIPE"  # 控制插件的命名管道的名字（tools/obs_evo_control.c 读这个环境变量）
GAME_WINDOW_ENV = "EVO_OBS_GAME_WINDOW"  # 内置 OBS 拿走前台时控制插件把前台还给这个窗口（句柄的十进制数，2026-12-01）
LOCK_SECONDS = 60  # 等别的进程用完 OBS 的设置文件最多等多久
CALM_SECONDS = 8  # 启动内置 OBS 以后这么久里看着它：别在任务栏上闪、别抢游戏的前台（calm_obs_windows，反馈版 #26）
CALM_STEP = 0.05
LEFTOVER_SUFFIX = "_未完成"  # Evo 崩了、OBS 录到一半的文件转成 MP4 时名字后面加的（和 Evo 自己录时拼回来的一样）
HANDLED_MARKER_SUFFIX = ".done"  # 已入库或已丢弃但删除失败的原文件墓碑后缀 防止下次被 recover_leftovers 复活
# OBS 的 N 卡插件编译用的 NVENC 版本 → 要的最低驱动（NVIDIA 的 Video Codec SDK 说明）。OBS 33.0.1 是 13.0：驱动 570 以上
# （2026-11-30 查的；Evo 自己的精简版 ffmpeg 当初特意用 12.1 的头文件，531.61 就行）
NVENC_MIN_DRIVER = {"13.0": "570.0", "12.2": "551.76", "12.1": "531.61", "12.0": "522.25"}
# 内置 OBS（33.0.1）的 N 卡插件编译用的 NVENC 版本。探编码器时驱动太旧，N 卡插件的测试程序（obs-nvenc-test.exe）只回一句
# "outdated_driver"，OBS 日志里没有"NVENC version: … (compiled)"那一行，就按这个换算（换 OBS 版本时跟着改）
NVENC_COMPILED = "13.0"
# N 卡插件探显卡失败时 OBS 日志里写的（OBS 33 的 obs-nvenc.dll：测试程序回的原因，如 outdated_driver、no_devices、
# no_supported_devices、nvenc_lib；测试程序崩了、启动不了另有一句）
NVENC_TEST_FAILED = re.compile(r"\[NVENC\] Test process failed: (\S+)")
NVENC_TEST_OTHER = {"NVENC test subprocess crashed": "test_crashed", "Failed to launch the NVENC test process": "test_not_started"}
# N 卡插件探显卡失败、但没给出确定原因的几种（原因 → 日志里怎么说）。OBS 33.0.1 的 obs-nvenc-test.exe 写死只等 2.5 秒
# （main 里 f.wait_for(2.5s)），超时直接退出、不写原因，OBS 记"unknown"。2026-12-02 反馈版 #71：记录程序在 Apex 刚启动那几秒探，
# 显卡正忙，2.8 秒超时，只探出 x264；结果被记了一整场，后面十几局一局都没录（同一台电脑关了游戏再探 0.25 秒就过了）
UNSURE_NVENC = {"unknown": "检测程序超时了，OBS 只等 2.5 秒，多半是游戏刚启动、显卡正忙",
                "test_crashed": "检测程序崩了", "test_not_started": "检测程序没启动起来"}
PROBE_TRIES = 3  # 探的结果靠不住（unsure）时不记住、要用时再探；一次记录里最多探这么多次，之后照最后一次的记住
# 显卡的厂家编号（DXGI 的 VendorId）→ 这家显卡的编码器（family 的说法）。AMD、Intel 的编码器只在内置 OBS 用的就是
# 这家的显卡时才用（2026-12-03 用户定的，反馈版 #102）：RTX 4070 笔记本 + AMD 610M 核显、N 卡驱动太旧，N 卡编码器用不了，
# Evo 挑了核显的 AMF，OBS 在 N 卡上、每一帧都要拷到核显编码，游戏掉帧，设置页还不说驱动太旧。N 卡编码器照旧哪种都用
CORE_FAMILIES = ("amf", "qsv")
VENDOR_FAMILY = {0x10DE: "nvenc", 0x1002: "amf", 0x8086: "qsv"}
# 内置 OBS 不联网：启动时把代理设成本机一个没人听的端口（OBS 联网用的 libcurl 认这几个环境变量），它自己的更新检查
# （rtmp-services 的推流平台列表、win-capture 的游戏采集兼容名单，2026-11-30 实测会连 OBS 官网）一下就失败，录像用不着网
NO_NETWORK_PROXY = "http://127.0.0.1:9"
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
NORMAL_PRIORITY_CLASS, CREATE_NEW_PROCESS_GROUP = 0x20, 0x200  # 内置 OBS 用"正常"：降到"低于正常"本机实测过不行（launch）
TRACK_NAMES = recorder.TRACK_TITLES  # 每条音轨的名字（和 Evo 自己录的一样）

_user32 = ctypes.windll.user32


def find_dir(environ=None):
    """精简版 OBS 的文件夹（里面有 bin\\64bit\\obs64.exe），找不到返回 None。依次看：环境变量 EVO_OBS_DIR、
    Evo 旁边的 obs（安装包里）、项目的 dist\\obs（源码运行时，tools/obs_lite.py 做的）。"""
    environ = environ if environ is not None else os.environ
    for folder in (environ.get(DIR_ENV), paths.EXE_DIR / "obs", paths.APP_DIR / "dist" / "obs"):
        if folder and (Path(folder) / "bin" / "64bit" / "obs64.exe").is_file():
            return Path(folder)
    return None


def exe_path(obs_dir):
    return Path(obs_dir) / "bin" / "64bit" / "obs64.exe"


def config_dir(obs_dir):
    return Path(obs_dir) / "config" / "obs-studio"  # 便携模式：设置在 OBS 自己的文件夹里


@contextlib.contextmanager
def config_lock(obs_dir, timeout=LOCK_SECONDS):
    """改内置 OBS 的设置文件、启动它、等它读完设置这一段要排队：设置页（面板进程，探编码器、测试麦克风）和记录程序
    （开局录像）可能同时启动它，便携版的设置只有一份。用一个锁文件（msvcrt.locking，别的进程也认），超时返回 False，调用方需按 fail-closed 中止操作。"""
    folder = config_dir(obs_dir)
    folder.mkdir(parents=True, exist_ok=True)
    f = open(folder / "evo.lock", "a+b")
    locked = False
    deadline = time.monotonic() + timeout
    try:
        while not locked:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
        yield locked
    finally:
        if locked:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        f.close()


# ---------- 编码器 ----------

def family(encoder):
    """OBS 的编码器名 → 显卡厂家（nvenc / amf / qsv），用来找 config 里的 b_frames、obs_encoder_settings。"""
    for name in ("nvenc", "amf", "qsv"):
        if name in encoder:
            return name
    return None


def is_hevc(encoder):
    """这个编码器编的是不是 H.265（h265_texture_amf、hevc_amf、obs_nvenc_hevc_tex …）。
    AMF 的参数名跟着编码格式变前缀（EnableVBAQ / HevcEnableVBAQ、EnablePreAnalysis / HevcEnablePreAnalysis），
    传错前缀 AMF 会回 AMF_INVALID_ARG，所以要按这个挑。"""
    name = encoder.lower()
    return "h265" in name or "hevc" in name


def is_av1(encoder):
    """这个编码器编的是不是 AV1（av1_texture_amf、av1_amf、obs_nvenc_av1_tex …）。
    OBS 33 的 AMF 插件中 filler_data / vbaq / me_quarter_pel 仅适用于 AVC/HEVC，AV1 仅传 enforce_hrd。"""
    return "av1" in encoder.lower()


def parse_encoders(log_text):
    """OBS 日志里 Available Encoders 下面列的视频编码器（["obs_nvenc_h264_tex", ...]）。"""
    found, inside = [], False
    for line in log_text.splitlines():
        if "Video Encoders:" in line:
            inside = True
        elif "Audio Encoders:" in line or "Startup complete" in line:
            if inside:
                break
        elif inside:
            m = re.search(r"\t- (\S+) \(", line)
            if m:
                found.append(m.group(1))
    return found


def fits(encoder, gpu):
    """这个编码器能不能给用 gpu（OBS 用的那块显卡的厂家，family 的说法；不知道是 None）的内置 OBS 用：
    AMD、Intel 的只在 OBS 用的就是这家的显卡时才用（CORE_FAMILIES，多半是核显：交给别的显卡编码，每一帧都要拷过去）；
    N 卡的、不知道 OBS 用哪块显卡时照旧都用。"""
    kind = family(encoder)
    return gpu is None or kind not in CORE_FAMILIES or kind == gpu


def skipped_encoders(available, gpu):
    """OBS 列出来、但因为不是 OBS 用的那块显卡的而不用的编码器（fits）。"""
    return [e for e in available if not fits(e, gpu)]


def pick_encoder(rules, codec, available, gpu=None, prefer=None):
    """按 config 的 obs_encoders 顺序（NVIDIA > AMD > Intel）挑第一个这台电脑的 OBS 有的、能给 OBS 用的那块显卡用的（fits）。
    prefer（nvenc / amf / qsv）：这家的排到最前面（OBS 照 Windows 图形设置跑在核显上时先用核显自己的，见 obs_gpu）。
    返回 (编码格式, 编码器)；选了 AV1、显卡编不了时改用 H.264（和 Evo 自己录一样，不要整局不录）；一个都没有返回 (codec, None)。"""
    table = rules.get("obs_encoders", {})
    for want in (codec, recorder.FALLBACK_CODEC) if codec != recorder.FALLBACK_CODEC else (codec,):
        for encoder in sorted(table.get(want, []), key=lambda e: prefer is not None and family(e) != prefer):
            if encoder in available and fits(encoder, gpu):
                return want, encoder
    return codec, None


def encoder_settings(rules, encoder, kbps, quality=None):
    """recordEncoder.json 的内容：照 0.7.6 以前 Evo 自己录时给 ffmpeg 的（平均码率、最高 1.5 倍、每 2 秒一个
    关键帧、B 帧按厂家），再加上 config 的 obs_encoder_settings 与按画质档位覆盖的 obs_encoder_quality_overrides。"""
    kind = family(encoder)
    base = rules.get("obs_encoder_settings", {}).get(kind, {})
    override = rules.get("obs_encoder_quality_overrides", {}).get(kind, {}).get(quality) if quality else None
    configured = {**base, **(override if isinstance(override, dict) else {})}
    out = dict(configured)
    if kind == "nvenc":
        # OBS 33 的 N 卡插件（obs_nvenc_*_tex）读 preset 和 adaptive_quantization；
        # preset2 / psycho_aq 是旧插件（jim_nvenc）的键，保留兼容但新键优先。
        preset = configured.get("preset") or configured.get("preset2")
        if preset:
            out["preset"] = preset
        if isinstance(configured.get("lookahead"), bool):
            out["lookahead"] = configured["lookahead"]
        aq = configured.get("adaptive_quantization")
        if not isinstance(aq, bool):
            aq = configured.get("psycho_aq")
        if isinstance(aq, bool):
            out["adaptive_quantization"] = aq
    elif kind == "amf":
        # OBS 33 的 AMF 插件（texture-amf.cpp）：顶层只读 rate_control / bitrate / cqp / preset /
        # keyint_sec / pre_analysis / profile / bf，别的 AMF 参数走 ffmpeg_opts 字符串（日志里叫 params:），
        # 键名是全小写下划线（见 texture-amf-opts.hpp 的 amf_apply_opt，比如 enforce_hrd=true vbaq=true）。
        # 不传 usage=transcoding：OBS 已经设过一次，ffmpeg_opts 最后再设会把码率、帧数、关键帧冲回默认值。
        # 写成驼峰顶层键会被当 AMF 原生属性透传，回 AMF_INVALID_ARG（以前日志里那六条就是这么来的，2026-12-09 核实）。
        # ffmpeg_opts_hevc 只有 H.265 认（profile_tier 等），H.264 传了会透传报错；
        # ffmpeg_opts_av1 只有 AV1 认（enforce_hrd，不传 filler_data/vbaq/me_quarter_pel），所以按编码器挑。
        hevc_only = str(out.pop("ffmpeg_opts_hevc", "") or "").strip()
        av1_only = str(out.pop("ffmpeg_opts_av1", "") or "").strip()
        if is_av1(encoder):
            common = av1_only
        else:
            common = str(out.get("ffmpeg_opts") or "").strip()
            if is_hevc(encoder) and hevc_only:
                common = " ".join(part for part in (common, hevc_only) if part)
        if common:
            out["ffmpeg_opts"] = common
        else:
            out.pop("ffmpeg_opts", None)
    # GTX 900、10 系不支持 HEVC B 帧且 OBS 33 不会自动降，H.265 可在 config 里用 b_frames_hevc 覆盖
    hevc_bf = rules.get("b_frames_hevc", {}) if is_hevc(encoder) else {}
    bf = int(hevc_bf[kind]) if kind in hevc_bf else int(rules.get("b_frames", {}).get(kind, 0))
    out.update({"bitrate": int(kbps), "max_bitrate": int(kbps * 1.5), "keyint_sec": int(rules.get("keyframe_seconds", 2)),
                "bf": bf})
    return out


def nvenc_failure(log_text):
    """OBS 的 N 卡插件探显卡失败的原因（"outdated_driver"、"no_devices"……），没失败（或者没有 N 卡插件的消息）返回 None。
    没有 N 卡的电脑上也是 no_devices 之类：只写进日志帮着排查，不拿来判断。"""
    m = NVENC_TEST_FAILED.search(log_text)
    if m:
        return m.group(1)
    return next((reason for text, reason in NVENC_TEST_OTHER.items() if text in log_text), None)


def nvenc_driver_needed(log_text):
    """OBS 日志里 N 卡插件说驱动太旧时，要的最低驱动版本（"570.0"）；没说太旧返回 None。认不出编译版本时返回 "新版"。
    两种说法：探编码器时是测试程序回的"outdated_driver"（2026-12-01 反馈版 #28、#40：驱动 531–569 的 N 卡笔记本，
    0.7.6 还能录，Evo 只说"没有能用的显卡硬件编码器"，因为以前只认下面那种）；开始录时才发现的是
    "Current driver version does not support this NVENC version" / 界面文字的键 OutdatedDriver。"""
    if ("does not support this NVENC version" not in log_text and "OutdatedDriver" not in log_text
            and nvenc_failure(log_text) != "outdated_driver"):
        return None
    m = re.search(r"NVENC version: (\d+\.\d+) \(compiled\)", log_text)
    return NVENC_MIN_DRIVER.get(m.group(1) if m else NVENC_COMPILED, "新版")


def nvenc_note(reason):
    """N 卡插件探显卡失败的原因，写进 evo.log 的样子（"N 卡插件：unknown，检测程序超时了……"）；没有原因返回 ""。"""
    if not reason:
        return ""
    return f"N 卡插件：{reason}" + (f"，{UNSURE_NVENC[reason]}" if reason in UNSURE_NVENC else "")


def unsure(result):
    """探的结果靠不住：没探出 N 卡的编码器，而且 N 卡插件的检测程序超时 / 崩了 / 没启动起来（UNSURE_NVENC：只探出核显的
    AMF、QSV 也算，2026-12-03：OBS 在 N 卡上时核显的不用，见 fits）；或者 OBS 没启动好、一个显卡硬件编码器都没有。
    驱动太旧（outdated_driver）、没有 N 卡（no_devices）这些是确定的，不算。"""
    if any(family(e) == "nvenc" for e in result["encoders"]):
        return False
    if result.get("nvenc") in UNSURE_NVENC:
        return True
    return not result["started"] and not any(family(e) for e in result["encoders"])


def no_encoder_text(result, gpu=None):
    """开录时挑不出显卡硬件编码器：日志"录像：录不了（…）"括号里写的。写上 N 卡插件的原因，结果靠不住、下一局还会再探时说一句
    （2026-12-02 反馈版 #71：以前只写"没有能用的显卡硬件编码器"，看不出是 N 卡检测超时）；有核显的编码器、因为 OBS
    用的不是那块显卡没用（gpu，见 fits）时也说一句。"""
    head = (f"NVIDIA 显卡驱动太旧，内置 OBS 要 {result['driver']} 以上" if result.get("driver")
            else "这台电脑上没有能用的显卡硬件编码器")
    notes = [n for n in (nvenc_note(result.get("nvenc")), skipped_text(skipped_encoders(result["encoders"], gpu))) if n]
    text = f"{head}（内置 OBS 找到的：{', '.join(result['encoders']) or '一个都没有'}" + "".join(f"；{n}" for n in notes) + "）"
    return text + ("，下一局开局时再探一次" if result.get("retry") else "")


def skipped_text(skipped):
    """没用的核显编码器（skipped_encoders）写进 evo.log 的样子；没有返回 ""。"""
    return f"没用 {', '.join(skipped)}：不是录像用的那块显卡，交给它编码每一帧都要拷过去，游戏会卡" if skipped else ""


_probe_lock = threading.Lock()
_probing = {}  # OBS 文件夹路径映射到单飞事件与结果 避免在 IO 期间持锁
_probed = {}  # OBS 的文件夹 → 探的结果（每次运行记录程序探一次；结果靠不住时不记，见 unsure；设置页"重新检测"时 fresh=True 再探）
_probe_tries = {}  # OBS 的文件夹 → 这次运行已经探了几次（结果靠不住时要用再探，最多 PROBE_TRIES 次）


def probe(obs_dir, log=print, timeout=PROBE_SECONDS, fresh=False, adapter=None):
    """这台电脑上的内置 OBS 能用哪些视频编码器：用一份只有 x264（一定有）的设置隐藏启动一次，读它日志里列的，关掉。
    返回 {"encoders": [...], "driver": N 卡驱动太旧时要的版本或 None, "started": OBS 启动好了没有,
    "nvenc": N 卡插件探显卡失败的原因或 None（nvenc_failure，写进 evo.log 帮着排查）,
    "retry": 结果靠不住、没记住，下次要用时会再探, "loaded": 这次 OBS 实际用的显卡（loaded_adapter，日志里没写是 None）}。
    adapter：写进 AdapterIdx 的编号（warm_up 顺便看显卡时给，和开录时写的一样；编码器列表和它无关）。
    记录程序在后台先探（warm_up，第一次认出大厅时），开局时就不用等。每次运行只探一次、结果记住；但结果靠不住时
    （unsure：N 卡插件的检测程序超时……，2026-12-02 反馈版 #71）不记住，开录时再探，一次运行最多探 PROBE_TRIES 次。"""
    key = str(Path(obs_dir).resolve())
    while True:
        with _probe_lock:
            if key in _probed and not fresh:
                return _probed[key]
            inflight = _probing.get(key)
            if inflight is None:
                inflight = {"event": threading.Event(), "result": None}
                _probing[key] = inflight
                break
        inflight["event"].wait()
        if not fresh and inflight["result"] is not None:
            return inflight["result"]

    result = None
    log_lines = []
    try:
        found, text = [], ""
        with config_lock(obs_dir, timeout=LOCK_SECONDS) as locked:
            if not locked:
                log_lines.append("录像：内置 OBS 设置文件正被占用，跳过本次编码器探测")
                result = {"encoders": [], "driver": None, "started": False, "nvenc": None,
                          "retry": True, "loaded": None, "busy": True}
                return result
            write_config(obs_dir, probe_plan(adapter))
            logs = config_dir(obs_dir) / "logs"
            before = set(logs.glob("*.txt")) if logs.exists() else set()
            try:
                proc = launch(obs_dir)
            except OSError as e:
                log_lines.append(f"录像：内置 OBS 打不开（{e.strerror or e}）")
                result = {"encoders": [], "driver": None, "started": False, "nvenc": None, "loaded": None}
                return result
            try:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline and proc.poll() is None:
                    time.sleep(0.1)
                    new = sorted(set(logs.glob("*.txt")) - before) if logs.exists() else []
                    if new:
                        text = new[-1].read_text(encoding="utf-8", errors="replace")
                        if "Startup complete" in text:
                            found = parse_encoders(text)
                            break
            finally:
                quit_obs(proc)
        result = {"encoders": found, "driver": nvenc_driver_needed(text), "started": "Startup complete" in text,
                  "nvenc": nvenc_failure(text), "retry": False, "loaded": loaded_adapter(text)}
        if not found:
            log_lines.append("录像：没探出内置 OBS 能用的编码器" + ("（OBS 没启动好）" if not result["started"] else ""))
        with _probe_lock:
            if fresh:
                _probed[key] = result
            else:
                tries = _probe_tries[key] = _probe_tries.get(key, 0) + 1
                hardware = [e for e in found if family(e)]
                if unsure(result):
                    result["retry"] = tries < PROBE_TRIES
                    why = nvenc_note(result["nvenc"]) or "OBS 没启动好"
                    what = f"N 卡的编码器（只探到 {', '.join(hardware)}；" if hardware else "显卡硬件编码器（"
                    log_lines.append(f"录像：这次没探出{what}{why}），" + (
                        "开局时再探一次" if result["retry"] else f"已经探了 {tries} 次，这次记录先当作没有"))
                elif tries > 1 and hardware:
                    log_lines.append(f"录像：又探了一次编码器（第 {tries} 次），这次探到了显卡硬件编码器：{', '.join(hardware)}")
                if not result["retry"]:
                    _probed[key] = result
        return result
    finally:
        with _probe_lock:
            inflight["result"] = result
            if _probing.get(key) is inflight:
                _probing.pop(key, None)
            inflight["event"].set()
        for line in log_lines:
            log(line)


def available_encoders(obs_dir, log=print, timeout=PROBE_SECONDS, fresh=False):
    """内置 OBS 能用的视频编码器（probe 的 encoders）。"""
    return probe(obs_dir, log=log, timeout=timeout, fresh=fresh)["encoders"]


def warm_up(log=print, check_gpu=False):
    """记录程序在后台先探编码器（第一次认出大厅、或开始记录一阵以后，见 match_recording；找不到内置 OBS 就什么都不做）。
    check_gpu（look_at_gpus 说要看：几块显卡能选、录整个屏幕）：同一次启动顺便看内置 OBS 用的显卡对不对，不多开一次 OBS。
    这次启动写上和开录时一样的 AdapterIdx（obs_gpu），对不上就在 Windows 图形设置里给 obs64.exe 选接屏幕的那块（fix_obs_gpu），
    不重启它：下一局开录时 OBS 一启动就在那块上，开局时不用再关了重开。查显卡出了想不到的错只说一句，开录前还会再看一次。"""
    obs_dir = find_dir()
    if obs_dir is None:
        return
    monitor = adapter = None
    if check_gpu:
        try:
            monitor = monitor_of(None)
            adapter = obs_gpu(obs_dir, monitor)["adapter"]
        except Exception as e:
            check_gpu = False
            log(f"录像：在后台看内置 OBS 用的显卡时出错（{type(e).__name__}: {e}），不影响录像")
    result = probe(obs_dir, log=log, adapter=adapter)
    if check_gpu:
        try:
            fix_obs_gpu(obs_dir, result.get("loaded"), monitor, log, "下一局开录时它就用这块显卡（现在不用重启它）")
        except Exception as e:
            log(f"录像：在后台看内置 OBS 用的显卡时出错（{type(e).__name__}: {e}），不影响录像")


# ---------- 抓画面 ----------

def window_spec(title, cls, exe):
    """OBS 认窗口的写法 "标题:类名:程序名"，里面的 # 和 : 要换成 #22、#3A（OBS window-helpers.c 的规矩）。"""
    def esc(text):
        return (text or "").replace("#", "#22").replace(":", "#3A")
    return f"{esc(title)}:{esc(cls)}:{esc(exe)}"


def window_info(hwnd):
    """(标题, 类名, 内容区的宽, 高)：只问 Windows 窗口的事，不打开游戏进程（原则 1）。内容区按真实像素（不受缩放比例影响）。"""
    title, cls = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
    _user32.GetWindowTextW(hwnd, title, 256)
    _user32.GetClassNameW(hwnd, cls, 256)
    rect = wt.RECT()
    old = None
    try:
        old = _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # 按每个显示器的真实像素量
    except AttributeError:
        pass
    try:
        _user32.GetClientRect(hwnd, ctypes.byref(rect))
    finally:
        if old:
            _user32.SetThreadDpiAwarenessContext(old)
    return title.value, cls.value, rect.right - rect.left, rect.bottom - rect.top


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("DeviceName", wt.WCHAR * 32), ("DeviceString", wt.WCHAR * 128),
                ("StateFlags", wt.DWORD), ("DeviceID", wt.WCHAR * 128), ("DeviceKey", wt.WCHAR * 128)]


class DEVMODEW(ctypes.Structure):
    _fields_ = [("dmDeviceName", wt.WCHAR * 32), ("dmSpecVersion", wt.WORD), ("dmDriverVersion", wt.WORD),
                ("dmSize", wt.WORD), ("dmDriverExtra", wt.WORD), ("dmFields", wt.DWORD), ("dmPositionX", wt.LONG),
                ("dmPositionY", wt.LONG), ("dmDisplayOrientation", wt.DWORD), ("dmDisplayFixedOutput", wt.DWORD),
                ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short), ("dmFormName", wt.WCHAR * 32),
                ("dmLogPixels", wt.WORD), ("dmBitsPerPel", wt.DWORD), ("dmPelsWidth", wt.DWORD),
                ("dmPelsHeight", wt.DWORD), ("dmDisplayFlags", wt.DWORD), ("dmDisplayFrequency", wt.DWORD),
                ("rest", ctypes.c_byte * 64)]


def primary_monitor():
    """主显示器：(OBS 显示器采集用的编号（设备接口名，"\\\\?\\DISPLAY#…"）, 宽, 高)，按真实像素。找不到返回 (None, None, None)。
    Evo 只截主显示器（Apex 开在副屏上记不到）；录像录整个屏幕时录游戏所在的那块（monitor_device），找不到游戏窗口才录主显示器。"""
    adapter = DISPLAY_DEVICEW()
    adapter.cb = ctypes.sizeof(adapter)
    i = 0
    while _user32.EnumDisplayDevicesW(None, i, ctypes.byref(adapter), 0):
        i += 1
        if not adapter.StateFlags & 0x4:  # DISPLAY_DEVICE_PRIMARY_DEVICE
            continue
        monitor = DISPLAY_DEVICEW()
        monitor.cb = ctypes.sizeof(monitor)
        mode = DEVMODEW()
        mode.dmSize = ctypes.sizeof(DEVMODEW) - 64
        width = height = None
        if _user32.EnumDisplaySettingsW(adapter.DeviceName, -1, ctypes.byref(mode)):  # ENUM_CURRENT_SETTINGS
            width, height = mode.dmPelsWidth, mode.dmPelsHeight
        if _user32.EnumDisplayDevicesW(adapter.DeviceName, 0, ctypes.byref(monitor), 1):  # EDD_GET_DEVICE_INTERFACE_NAME
            return monitor.DeviceID or None, width, height
        return None, width, height
    return None, None, None


def monitor_device(hmonitor):
    """这块显示器（HMONITOR）：和 primary_monitor 一样返回 (OBS 显示器采集用的编号, 宽, 高)，按真实像素。
    录整个屏幕时录游戏所在的那块（Apex 开在副屏上不能录成主屏）。读不到返回 (None, None, None)，调用的改录主显示器。"""
    if not hmonitor:
        return None, None, None
    try:
        user32 = ctypes.WinDLL("user32")  # 自己加载一份，设参数类型不影响别人（同 screen_luid）
        user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.c_void_p]
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(wt.HMONITOR(hmonitor), ctypes.byref(info)):
            return None, None, None
        mode = DEVMODEW()
        mode.dmSize = ctypes.sizeof(DEVMODEW) - 64
        width = height = None
        if user32.EnumDisplaySettingsW(info.szDevice, -1, ctypes.byref(mode)):  # ENUM_CURRENT_SETTINGS
            width, height = mode.dmPelsWidth, mode.dmPelsHeight
        monitor = DISPLAY_DEVICEW()
        monitor.cb = ctypes.sizeof(monitor)
        if user32.EnumDisplayDevicesW(info.szDevice, 0, ctypes.byref(monitor), 1):  # EDD_GET_DEVICE_INTERFACE_NAME
            return monitor.DeviceID or None, width, height
        return None, width, height
    except (OSError, ctypes.ArgumentError, ValueError):
        return None, None, None


class DXGI_OUTPUT_DESC(ctypes.Structure):
    _fields_ = [("DeviceName", wt.WCHAR * 32), ("DesktopCoordinates", wt.RECT), ("AttachedToDesktop", wt.BOOL),
                ("Rotation", ctypes.c_int), ("Monitor", wt.HMONITOR)]


class DXGI_ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [("Description", wt.WCHAR * 128), ("VendorId", wt.UINT), ("DeviceId", wt.UINT), ("SubSysId", wt.UINT),
                ("Revision", wt.UINT), ("DedicatedVideoMemory", ctypes.c_size_t), ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t), ("AdapterLuid", ctypes.c_int64), ("Flags", wt.UINT)]


def _com(obj, index, *args, argtypes=()):
    """调 COM 对象虚表里第 index 个函数（DXGI 的几个接口不用 comtypes 也能调）。"""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(vtbl[index])(obj, *args)


def _release(obj):
    if obj:
        ctypes.WINFUNCTYPE(wt.ULONG, ctypes.c_void_p)(
            ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents[2])(obj)


def adapters():
    """DXGI 列出来的显卡 [(编号, 名字, [接着的显示器 HMONITOR], 厂家编号 VendorId, LUID, 型号编号 DeviceId, 专用显存字节)]，
    做法和 OBS 一样（CreateDXGIFactory1 + EnumAdapters1；软件模拟的也在里面，编号不跳）。出错返回 []。
    注意：顺序是 Evo 这个进程看到的。双显卡的电脑上每个进程看到的顺序跟着它在 Windows 图形设置里的选择变，
    接着屏幕的显示器也可能列在独显下面（反馈版 #117：OBS 那边第 0 块是 N 卡，两块显示器都列在 N 卡下面，
    其实接在核显上），所以编号不一定是 OBS 的 AdapterIdx，真正接屏幕的是哪块看 screen_luid。"""
    out = []
    factory = ctypes.c_void_p()
    iid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le)  # IDXGIFactory1
    try:  # 自己加载一份 dxgi：ctypes.windll.dxgi 是大家共用的，dxcam 改过它的参数类型（按值传 GUID），照那样调会崩
        dxgi = ctypes.WinDLL("dxgi")
        dxgi.CreateDXGIFactory1.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        dxgi.CreateDXGIFactory1.restype = ctypes.c_long
        if dxgi.CreateDXGIFactory1(ctypes.addressof(iid), ctypes.byref(factory)) != 0 or not factory:
            return out
    except (OSError, AttributeError):
        return out
    try:
        index = 0
        while True:
            adapter = ctypes.c_void_p()
            try:  # IDXGIFactory1::EnumAdapters1（虚表第 12 个），列完了返回 DXGI_ERROR_NOT_FOUND（ctypes 抛 OSError）
                _com(factory, 12, index, ctypes.byref(adapter), argtypes=(wt.UINT, ctypes.POINTER(ctypes.c_void_p)))
            except OSError:
                break
            desc, monitors = DXGI_ADAPTER_DESC1(), []
            try:
                _com(adapter, 10, ctypes.byref(desc), argtypes=(ctypes.POINTER(DXGI_ADAPTER_DESC1),))  # GetDesc1
                n = 0
                while True:
                    output = ctypes.c_void_p()
                    try:  # IDXGIAdapter::EnumOutputs（第 7 个）
                        _com(adapter, 7, n, ctypes.byref(output), argtypes=(wt.UINT, ctypes.POINTER(ctypes.c_void_p)))
                    except OSError:
                        break
                    od = DXGI_OUTPUT_DESC()
                    try:
                        _com(output, 7, ctypes.byref(od), argtypes=(ctypes.POINTER(DXGI_OUTPUT_DESC),))  # IDXGIOutput::GetDesc
                        monitors.append(od.Monitor)
                    except OSError:
                        pass
                    finally:
                        _release(output)
                    n += 1
            except OSError:
                pass
            finally:
                _release(adapter)
            out.append((index, desc.Description, monitors, desc.VendorId, desc.AdapterLuid, desc.DeviceId,
                        desc.DedicatedVideoMemory))
            index += 1
    finally:
        _release(factory)
    return out


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", ctypes.c_byte * 16), ("pid", wt.DWORD)]


def _guid(text):
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def playback_devices():
    """正在用的播放设备 [{"id": 设备 ID（OBS 的 wasapi_output_capture 的 device_id 就是它）, "name": 名字,
    "default": 是不是 Windows 默认的}]，按 Windows 列的顺序。只读 Windows 的音频设备列表（MMDevice 接口），不录、不改；
    设置页列给玩家选、开录时核对选的还在不在（2026-12-02）。只在本机用，不进匿名统计。出错返回 []（或读到的那几个）。"""
    return _audio_devices(0, 0)  # eRender；OBS 录默认播放设备用 eConsole（Windows 声音设置里的"默认设备"）


def microphones():
    """正在用的麦克风，和 playback_devices 一样（id 就是 OBS 的 wasapi_input_capture 的 device_id；反馈版 #19，2026-12-05）。
    "default" 是 Windows 的"默认通信设备"：OBS 的 device_id "default" 录麦克风时用的是它（OBS 33.0.1 源码
    plugins/win-wasapi/win-wasapi.cpp：输入用 eCommunications、输出用 eConsole），设置页写"现在是：…"要和 OBS 真录的对上。"""
    return _audio_devices(1, 2)  # eCapture、eCommunications


def _audio_devices(flow, role):
    """读 Windows 的音频设备列表：flow 0 = 播放（eRender）、1 = 录音（eCapture）；role 是认哪一个为默认（0 eConsole、2 eCommunications）。"""
    ole32 = ctypes.WinDLL("ole32")
    hr = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED；已经初始化过（别的模式）也照样往下做
    out, enum = [], ctypes.c_void_p()
    try:
        if ole32.CoCreateInstance(ctypes.byref(_guid("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 1,  # MMDeviceEnumerator
                                  ctypes.byref(_guid("A95664D2-9614-4F35-A746-DE8DB63617E6")), ctypes.byref(enum)) != 0:
            return out
        default_id = None
        device = ctypes.c_void_p()
        try:  # IMMDeviceEnumerator::GetDefaultAudioEndpoint(flow, role)
            _com(enum, 4, flow, role, ctypes.byref(device), argtypes=(ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)))
            default_id = _device_id(ole32, device)
        except OSError:
            pass
        finally:
            _release(device)
        found = ctypes.c_void_p()  # EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE)
        _com(enum, 3, flow, 1, ctypes.byref(found), argtypes=(ctypes.c_int, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)))
        try:
            count = wt.UINT()
            _com(found, 3, ctypes.byref(count), argtypes=(ctypes.POINTER(wt.UINT),))
            for i in range(count.value):
                device = ctypes.c_void_p()
                _com(found, 4, i, ctypes.byref(device), argtypes=(wt.UINT, ctypes.POINTER(ctypes.c_void_p)))
                try:
                    did = _device_id(ole32, device)
                    out.append({"id": did, "name": _device_name(ole32, device) or did, "default": did == default_id})
                finally:
                    _release(device)
        finally:
            _release(found)
    except OSError:
        pass
    finally:
        _release(enum)
        if hr in (0, 1):  # S_OK、S_FALSE：这一次初始化了，要配一次
            ole32.CoUninitialize()
    return out


def _device_id(ole32, device):
    """IMMDevice::GetId（虚表第 5 个）。"""
    text = ctypes.c_void_p()
    _com(device, 5, ctypes.byref(text), argtypes=(ctypes.POINTER(ctypes.c_void_p),))
    try:
        return ctypes.wstring_at(text.value)
    finally:
        ole32.CoTaskMemFree(text)


def _device_name(ole32, device):
    """设备的名字（PKEY_Device_FriendlyName，"耳机 (HyperX Cloud III)" 这样），读不出返回 ""。"""
    store = ctypes.c_void_p()
    try:  # IMMDevice::OpenPropertyStore(STGM_READ)
        _com(device, 4, 0, ctypes.byref(store), argtypes=(wt.DWORD, ctypes.POINTER(ctypes.c_void_p)))
    except OSError:
        return ""
    value = (ctypes.c_byte * 24)()  # PROPVARIANT
    key = PROPERTYKEY(_guid("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14)
    try:  # IPropertyStore::GetValue
        _com(store, 5, ctypes.byref(key), ctypes.byref(value), argtypes=(ctypes.POINTER(PROPERTYKEY), ctypes.c_void_p))
        if ctypes.c_ushort.from_buffer(value).value == 31:  # VT_LPWSTR
            return ctypes.wstring_at(ctypes.c_void_p.from_buffer(value, 8).value)
        return ""
    except OSError:
        return ""
    finally:
        ole32.PropVariantClear(ctypes.byref(value))
        _release(store)


def monitor_of(hwnd=None):
    """窗口在哪块显示器上（HMONITOR）；hwnd 是 None 时是主显示器。"""
    if hwnd:
        return _user32.MonitorFromWindow(wt.HWND(hwnd), 2)  # MONITOR_DEFAULTTONEAREST
    return _user32.MonitorFromPoint(wt.POINT(0, 0), 1)  # MONITOR_DEFAULTTOPRIMARY


def adapter_for(monitor, found=None):
    """接着这块显示器的那块显卡 (编号, 名字)；找不到返回 (None, None)。双显卡笔记本上 OBS 默认用 0 号，常常是核显
    （反馈版 #4、#10 那几台 DXGI 列的第一个是 AMD 核显），而游戏的显示器可能接在 N 卡上：每一帧都要跨显卡拷，N 卡编码器
    也用不上显存直通。OBS 对笔记本的建议是录屏幕时用显示器接的那块（2026-12-01 用户同意改）。"""
    index, name, _ = gpu_for(monitor, found)
    return index, name


def gpu_for(monitor, found=None):
    """接着这块显示器的那块显卡 (编号, 名字, 厂家)；厂家是这家显卡的编码器（nvenc / amf / qsv，VENDOR_FAMILY；
    认不出是 None），挑编码器用（fits）。找不到返回 (None, None, None)。"""
    if not monitor:
        return None, None, None
    for index, name, monitors, *vendor in (found if found is not None else adapters()):
        if monitor in monitors:
            return index, name, VENDOR_FAMILY.get(vendor[0]) if vendor else None
    return None, None, None


# ---------- 内置 OBS 跑在哪块显卡上（反馈版 #117、#137，2026-12-05 用户定的方案 A） ----------
# 录整个屏幕用的是桌面复制（DXGI），它只能在接着屏幕的那块显卡上做：双显卡笔记本上 OBS 跑在没接屏幕的显卡上时，
# 桌面复制建不起来（DXGI_ERROR_UNSUPPORTED，微软 KB3019314），OBS 只在调试日志里说一句，录出来整局全黑、声音正常。
# Evo 照自己进程里 DXGI 的顺序写 AdapterIdx 靠不住（adapters 的说明），所以看 OBS 日志里实际用的哪块（loaded_adapter），
# 和真正接屏幕的那块（screen_gpu）对不上时，在 Windows 图形设置里给 Evo 带的 obs64.exe 选接屏幕的那块（节能 / 高性能，
# fix_obs_gpu）；之后每次都照这个设置，不再写 AdapterIdx（obs_gpu）。对得上的电脑（现在录得好好的）什么都不改。
# 分三步、不堆在一起（2026-12-05 用户定的）：① 看到 Apex 启动时只问 Windows（look_at_gpus）；② 在后台探编码器那次启动
# 顺便看、对不上就改设置，不重启（warm_up，第一次认出大厅时）；③ 开录前再看一次（_adapter_check），没经过 ② 就开局时
# 在这里改、再启动一次。

POWER_SAVING, HIGH_PERFORMANCE = "1", "2"  # Windows 图形设置里的「节能」「高性能」（capture.GPU_PREF_NAMES）
QDC_ONLY_ACTIVE_PATHS = 2
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9
DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL = 11
DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO_2 = 15
COLOR_MODE_HDR = 2
SDR_WHITE_RANGE = (80, 480)


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wt.DWORD), ("HighPart", wt.LONG)]


class DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    # sourceInfo（LUID、id、modeInfoIdx、statusFlags）+ targetInfo（LUID、id、modeInfoIdx、outputTechnology、rotation、
    # scaling、refreshRate 两个数、scanLineOrdering、targetAvailable、statusFlags）+ flags，一共 72 字节
    _fields_ = [("sourceAdapter", LUID), ("sourceId", ctypes.c_uint32), ("sourceRest", ctypes.c_uint32 * 2),
                ("targetAdapter", LUID), ("targetId", ctypes.c_uint32), ("targetRest", ctypes.c_uint32 * 9),
                ("flags", ctypes.c_uint32)]


class DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int32), ("size", ctypes.c_uint32), ("adapterId", LUID), ("id", ctypes.c_uint32)]


class DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32), ("adapterId", LUID), ("id", ctypes.c_uint32),
                ("viewGdiDeviceName", wt.WCHAR * 32)]


class DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO(ctypes.Structure):
    _fields_ = [("header", DISPLAYCONFIG_DEVICE_INFO_HEADER), ("value", ctypes.c_uint32),
                ("colorEncoding", ctypes.c_int32), ("bitsPerColorChannel", ctypes.c_uint32)]


class DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO_2(ctypes.Structure):
    _fields_ = [("header", DISPLAYCONFIG_DEVICE_INFO_HEADER), ("value", ctypes.c_uint32),
                ("colorEncoding", ctypes.c_int32), ("bitsPerColorChannel", ctypes.c_uint32),
                ("activeColorMode", ctypes.c_uint32)]


class DISPLAYCONFIG_SDR_WHITE_LEVEL(ctypes.Structure):
    _fields_ = [("header", DISPLAYCONFIG_DEVICE_INFO_HEADER), ("SDRWhiteLevel", ctypes.c_uint32)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD),
                ("szDevice", wt.WCHAR * 32)]


DISPLAYCONFIG_MODE_INFO = ctypes.c_byte * 64  # 只是给 QueryDisplayConfig 放东西，里面的不读


def _luid(value):
    """LUID 结构 → 一个整数（和 DXGI_ADAPTER_DESC1.AdapterLuid 读成 c_int64 的一样）。"""
    return (value.HighPart << 32) | value.LowPart


def _display_user32():
    """加载独立的 user32 句柄并声明显示查询函数的 64 位参数与返回类型。"""
    user32 = ctypes.WinDLL("user32")  # 独立句柄 设参数类型不影响全局
    if isinstance(user32, ctypes.CDLL):
        user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.c_void_p]
        user32.GetMonitorInfoW.restype = wt.BOOL
        user32.GetDisplayConfigBufferSizes.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                                                       ctypes.POINTER(ctypes.c_uint32)]
        user32.GetDisplayConfigBufferSizes.restype = ctypes.c_long
        user32.QueryDisplayConfig.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
                                              ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_void_p]
        user32.QueryDisplayConfig.restype = ctypes.c_long
        user32.DisplayConfigGetDeviceInfo.argtypes = [ctypes.c_void_p]
        user32.DisplayConfigGetDeviceInfo.restype = ctypes.c_long
    return user32


def _display_path(user32, monitor):
    """按 HMONITOR 匹配活动显示路径 DISPLAYCONFIG_PATH_INFO，找不到返回 None。"""
    info = MONITORINFOEXW()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetMonitorInfoW(wt.HMONITOR(monitor), ctypes.byref(info)):
        return None
    n_paths, n_modes = ctypes.c_uint32(), ctypes.c_uint32()
    if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), ctypes.byref(n_modes)):
        return None
    paths_ = (DISPLAYCONFIG_PATH_INFO * max(1, n_paths.value))()
    modes = (DISPLAYCONFIG_MODE_INFO * max(1, n_modes.value))()
    if user32.QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), paths_, ctypes.byref(n_modes),
                                 modes, None):
        return None
    target_device = info.szDevice.casefold()
    for path in paths_[:n_paths.value]:
        name = DISPLAYCONFIG_SOURCE_DEVICE_NAME()
        name.type, name.size = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME, ctypes.sizeof(name)
        name.adapterId, name.id = path.sourceAdapter, path.sourceId
        if user32.DisplayConfigGetDeviceInfo(ctypes.byref(name)) == 0 and name.viewGdiDeviceName.casefold() == target_device:
            return path
    return None


def screen_luid(monitor):
    """真正接着这块显示器（HMONITOR）的显卡的 LUID（QueryDisplayConfig：Windows 自己记的显示路径，不受 DXGI 列法影响）。
    查不出来返回 None。"""
    if not monitor:
        return None
    try:
        user32 = _display_user32()
        path = _display_path(user32, monitor)
        return _luid(path.sourceAdapter) if path is not None else None
    except (OSError, AttributeError, ctypes.ArgumentError, ValueError):
        return None


def _hdr_enabled(user32, adapter_id, target_id):
    """判断显示目标当前是否启用 HDR（优先查 Win11 24H2+ 区分自动颜色管理，失败再回退旧结构）。"""
    info2 = DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO_2()
    info2.header = DISPLAYCONFIG_DEVICE_INFO_HEADER(
        DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO_2, ctypes.sizeof(info2), adapter_id, target_id)
    if user32.DisplayConfigGetDeviceInfo(ctypes.byref(info2)) == 0:
        return info2.activeColorMode == COLOR_MODE_HDR
    info1 = DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO()
    info1.header = DISPLAYCONFIG_DEVICE_INFO_HEADER(
        DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO, ctypes.sizeof(info1), adapter_id, target_id)
    if user32.DisplayConfigGetDeviceInfo(ctypes.byref(info1)) == 0:
        return bool(info1.value & 2)
    return False


def sdr_white_level(monitor):
    """读取显示器当前 Windows HDR 的 SDR 内容亮度（80–480 nits）；未开 HDR 或失败返回 None。"""
    if not monitor:
        return None
    try:
        user32 = _display_user32()
        path = _display_path(user32, monitor)
        if path is None or not _hdr_enabled(user32, path.targetAdapter, path.targetId):
            return None
        white = DISPLAYCONFIG_SDR_WHITE_LEVEL()
        white.header = DISPLAYCONFIG_DEVICE_INFO_HEADER(
            DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL, ctypes.sizeof(white), path.targetAdapter, path.targetId)
        if user32.DisplayConfigGetDeviceInfo(ctypes.byref(white)) != 0 or white.SDRWhiteLevel == 0:
            return None
        nits = round(white.SDRWhiteLevel * 80 / 1000)
        return int(max(SDR_WHITE_RANGE[0], min(SDR_WHITE_RANGE[1], nits)))
    except (OSError, AttributeError, ctypes.ArgumentError, ValueError):
        return None


def _valid_sdr_white(value):
    """规范化 SDR 内容亮度值，仅接受 80 到 480 的纯整数，其余返回 None。"""
    return value if type(value) is int and SDR_WHITE_RANGE[0] <= value <= SDR_WHITE_RANGE[1] else None


def gpu_luids():
    """(「节能」那块显卡的 LUID, 「高性能」那块的)：Windows 图形设置里这两项各让程序用哪块（IDXGIFactory6 的
    EnumAdapterByGpuPreference，不受各个程序自己的设置影响）。只有一块显卡时两个一样；Windows 太旧、查不出来返回 (None, None)。"""
    factory = ctypes.c_void_p()
    iid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("c1b6694f-ff09-44a9-b03c-77900a0a1d17").bytes_le)  # IDXGIFactory6
    adapter_iid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("29038f61-3839-4626-91fd-086879011a05").bytes_le)
    try:
        dxgi = ctypes.WinDLL("dxgi")
        dxgi.CreateDXGIFactory1.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        dxgi.CreateDXGIFactory1.restype = ctypes.c_long
        if dxgi.CreateDXGIFactory1(ctypes.addressof(iid), ctypes.byref(factory)) != 0 or not factory:
            return None, None
    except (OSError, AttributeError):
        return None, None
    out = []
    try:
        for pref in (1, 2):  # DXGI_GPU_PREFERENCE_MINIMUM_POWER、HIGH_PERFORMANCE
            adapter = ctypes.c_void_p()
            try:  # IDXGIFactory6::EnumAdapterByGpuPreference（虚表第 29 个），第 0 块就是这一项选的显卡
                _com(factory, 29, 0, pref, ctypes.addressof(adapter_iid), ctypes.byref(adapter),
                     argtypes=(wt.UINT, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)))
                desc = DXGI_ADAPTER_DESC1()
                _com(adapter, 10, ctypes.byref(desc), argtypes=(ctypes.POINTER(DXGI_ADAPTER_DESC1),))  # GetDesc1
                out.append(desc.AdapterLuid)
            except OSError:
                out.append(None)
            finally:
                _release(adapter)
    finally:
        _release(factory)
    return tuple(out)


def gpu_by_luid(luid, found=None):
    """LUID 是这个的显卡：{"luid", "name", "vendor", "pci"（"10de:1f9d"，和 OBS 日志里写的一样）}；找不到返回 None。"""
    if luid is None:
        return None
    for item in (found if found is not None else adapters()):
        if len(item) >= 6 and item[4] == luid:
            return {"luid": luid, "name": item[1].strip(), "vendor": item[3], "pci": f"{item[3]:04x}:{item[5]:04x}"}
    return None


def screen_gpu(monitor, found=None):
    """真正接着这块显示器的显卡（gpu_by_luid 的样子）；查不出来返回 None。"""
    return gpu_by_luid(screen_luid(monitor), found)


def loaded_adapter(log_text):
    """OBS 日志里它用的那块显卡：{"index", "name", "pci"（日志里 Available Video Adapters 下面列的 PCI ID，没有是 None）}；
    日志里还没写（"Loading up D3D11 on adapter …"）返回 None。"""
    m = re.search(r"Loading up D3D11 on adapter (.+?) \((\d+)\)", log_text or "")
    if not m:
        return None
    index, pci, current = int(m.group(2)), {}, None
    for line in log_text[:m.start()].splitlines():
        a = re.search(r"\tAdapter (\d+): ", line)
        if a:
            current = int(a.group(1))
            continue
        p = re.search(r"PCI ID:\s*([0-9a-fA-F]{4}:[0-9a-fA-F]{4})", line)
        if p and current is not None:
            pci[current] = p.group(1).lower()
    return {"index": index, "name": m.group(1).strip(), "pci": pci.get(index)}


def same_gpu(obs, screen):
    """OBS 用的那块（loaded_adapter）是不是接屏幕的那块（screen_gpu）：两边都有 PCI ID 时比 PCI ID，不然比名字。"""
    if obs.get("pci") and screen.get("pci"):
        return obs["pci"] == screen["pci"]
    return obs["name"] == screen["name"]


def wanted_preference(screen_luid_, low, high):
    """要让程序跑在 LUID 是 screen_luid_ 的显卡上，Windows 图形设置该选哪项：接屏幕的是「节能」那块选 "1"，是「高性能」
    那块选 "2"；只有一块显卡、都不是、查不出来返回 None（选不了）。"""
    if screen_luid_ is None or low is None or high is None or low == high:
        return None
    return POWER_SAVING if screen_luid_ == low else HIGH_PERFORMANCE if screen_luid_ == high else None


def adapter_check(obs, screen, low, high, current):
    """内置 OBS 用的显卡对不对（录整个屏幕时看）。obs：这次启动的 OBS 用的显卡（loaded_adapter，日志里没写是 None）；
    screen：接屏幕的显卡（screen_gpu，查不出来是 None）；low、high：gpu_luids；current：obs64.exe 现在的 Windows 图形设置
    （"1" / "2" / None…）。返回 (结论, 要选的图形设置, OBS 用的显卡名)：结论是
    "ok"（对得上，或者看不出来：什么都不做）、"switch"（对不上：图形设置选 pref）、
    "stuck"（对不上、又换不了：只有一块显卡能选，或者已经选过了还是不对）。"""
    if obs is None or screen is None or same_gpu(obs, screen):
        return "ok", None, obs and obs["name"]
    pref = wanted_preference(screen["luid"], low, high)
    if pref is None or current == pref:
        return "stuck", pref, obs["name"]
    return "switch", pref, obs["name"]


def obs_preference(obs_dir):
    """Evo 带的 obs64.exe 在 Windows 图形设置里选的（"1" 节能 / "2" 高性能 / "0" 让 Windows 决定；没设过、找不到是 None）。"""
    if obs_dir is None:
        return None
    import capture  # 用到时才加载（它要 numpy）

    return capture.gpu_preference(exe_path(obs_dir))


def set_obs_preference(obs_dir, pref):
    """在 Windows 图形设置里给 Evo 带的 obs64.exe 选显卡（"1" 节能 / "2" 高性能；只影响当前 Windows 用户，只改这一项）。
    写不进去抛出 OSError。"""
    import capture

    capture.set_preference(exe_path(obs_dir), pref)


def pref_name(pref):
    """"1" → 节能（capture.GPU_PREF_NAMES）；None → 没设过。"""
    import capture

    return capture.GPU_PREF_NAMES.get(pref, "没设过")


def fix_obs_gpu(obs_dir, obs, monitor, log, then):
    """内置 OBS 用的显卡（obs：loaded_adapter）不是接着这块显示器（monitor）的那块时（adapter_check），在 Windows 图形设置里
    给 Evo 带的 obs64.exe 选接屏幕的那块，日志里说为什么、改了什么，最后接上 then（接下来怎么办）。返回接屏幕的显卡
    （screen_gpu 的样子，已经改好了）；对得上、看不出来、换不了返回 None（换不了时日志里说一句）。
    在后台先探编码器时（warm_up）和开录前（EmbeddedRecording._adapter_check）都用它。"""
    screen = screen_gpu(monitor)
    low, high = gpu_luids() if screen else (None, None)
    current = obs_preference(obs_dir)
    verdict, pref, name = adapter_check(obs, screen, low, high, current)
    if verdict == "ok":
        return None
    where = f"录像：内置 OBS 用的显卡（{name}）不是接着屏幕的那块（{screen['name']}），录整个屏幕会是黑的"
    if verdict == "stuck":
        why = (f"已经在 Windows 图形设置里给它选过「{pref_name(pref)}」了还是这样" if pref
               else "这台电脑没法在 Windows 图形设置里换")
        log(f"{where}（{why}）")
        return None
    try:
        set_obs_preference(obs_dir, pref)
    except OSError as e:
        log(f"{where}；想在 Windows 图形设置里给 obs64.exe 选「{pref_name(pref)}」，写不进去（{e}）")
        return None
    if obs_preference(obs_dir) != pref:
        log(f"{where}；想在 Windows 图形设置里给 obs64.exe 选「{pref_name(pref)}」，写了没生效")
        return None
    log(f"{where}（双显卡的电脑上桌面复制只能在接屏幕的显卡上做）。已在 Windows 的图形设置里把 Evo 带的 "
        f"obs64.exe 设成「{pref_name(pref)}」（原来是{pref_name(current)}；只改了这一项，不碰游戏和别的程序），{then}")
    return screen


def look_at_gpus(log=print, whole_screen=True):
    """记录程序一开始（看到 Apex 启动）在后台看一眼显卡，日志里写一行，以后排查用。2026-12-05 用户定的：查显卡拆成三步、
    不堆在一起，这是第一步，只问 Windows（有几块显卡、屏幕接在哪块上、obs64.exe 在图形设置里选过没有），不开 OBS、不占显卡，
    几十毫秒；第二步在后台探编码器时顺便看（warm_up），第三步开录前看（_adapter_check）。
    whole_screen：开录时会录整个屏幕（显示器采集：Windows 10、设置里选了录整个屏幕）。
    返回第二步要不要看（warm_up 的 check_gpu）：几块显卡能选、录整个屏幕时 True；只有一块显卡、只抓游戏窗口（窗口采集
    跨显卡也抓得到）、找不到内置 OBS 时 False；查不出几块（Windows 太旧）照 whole_screen。出了想不到的错只说一句，照 whole_screen。"""
    try:
        obs_dir = find_dir()
        if obs_dir is None:
            return False
        found = adapters()
        screen = screen_gpu(monitor_of(None), found)
        low, high = gpu_luids()

        def name(luid):
            return (gpu_by_luid(luid, found) or {}).get("name", "查不出名字")

        if low is not None and low == high:
            log(f"录像：看了一下显卡：这台电脑只有一块（{name(low)}），不用看内置 OBS 用的哪块")
            return False
        parts = [f"屏幕接在 {screen['name']} 上" if screen else "查不出屏幕接在哪块显卡上"]
        if low is not None:
            parts.append(f"Windows 图形设置里「节能」是 {name(low)}、「高性能」是 {name(high)}")
        parts.append(f"Evo 带的 obs64.exe 的图形设置：{pref_name(obs_preference(obs_dir))}")
        then = ("在后台探编码器时顺便看内置 OBS 用的是哪块" if whole_screen
                else "录的是游戏窗口（窗口采集不挑显卡），不用看内置 OBS 用的哪块")
        log("录像：看了一下显卡：" + "；".join(parts) + "。" + then)
        return whole_screen
    except Exception as e:
        log(f"录像：看显卡时出错（{type(e).__name__}: {e}），不影响录像")
        return whole_screen


def obs_gpu(obs_dir, monitor, found=None):
    """内置 OBS 这次用哪块显卡：{"adapter": 写进 AdapterIdx 的编号（None 不写）, "gpu": 那块显卡的厂家（fits 用）,
    "prefer": 先用哪家的编码器（pick_encoder；None 照 config 的顺序）}。
    obs64.exe 在 Windows 图形设置里选过「节能」/「高性能」（多半是 Evo 发现它跑错了显卡选的，见上面）：OBS 用那块（排第 0），
    不写 AdapterIdx，先用那块显卡自己的编码器（核显上的 OBS 交给 N 卡编码，每一帧都要拷过去）；
    没选过：照旧找接着这块显示器的显卡（gpu_for），编码器照 config 的顺序（现在录得好的电脑不变）。
    查图形设置时出了想不到的错（兜底）：也照旧。"""
    try:
        pref = obs_preference(obs_dir)
        if pref in (POWER_SAVING, HIGH_PERFORMANCE):
            luid = gpu_luids()[0 if pref == POWER_SAVING else 1]
            gpu = gpu_by_luid(luid, found)
            kind = VENDOR_FAMILY.get(gpu["vendor"]) if gpu else None
            return {"adapter": None, "gpu": kind, "prefer": kind}
    except Exception:
        pass
    adapter, _, kind = gpu_for(monitor, found)
    return {"adapter": adapter, "gpu": kind, "prefer": None}


# ---------- 写 OBS 的设置 ----------

def probe_plan(adapter=None):
    """探编码器用的设置：空场景、x264（obs-x264 一定在，不会弹"缺少编码器"）。adapter：写进 AdapterIdx 的编号（None 不写）。"""
    return {"canvas": (1280, 720), "output": (1280, 720), "fps": 30, "encoder": "obs_x264", "encoder_settings": {},
            "rec_dir": None, "tracks": 1, "track_names": {}, "sources": [], "adapter": adapter}


def even(n):
    return max(2, int(n) // 2 * 2)


def write_config(obs_dir, plan):
    """按 plan 写精简版 OBS 的设置（便携模式，都在 OBS 自己的文件夹里）：配置文件 Evo（画面、输出、编码器）、
    场景集合 Evo（源）、界面（不弹首次设置向导、关的时候不问、不放托盘图标）。"""
    conf = config_dir(obs_dir)
    profile, scenes = conf / "basic" / "profiles" / PROFILE, conf / "basic" / "scenes"
    for folder in (profile, scenes):
        folder.mkdir(parents=True, exist_ok=True)
    video = f"\n[Video]\nAdapterIdx={plan['adapter']}\n" if plan.get("adapter") is not None else ""  # 用哪块显卡（adapter_for）
    (conf / "user.ini").write_text("[General]\nFirstRun=true\nConfirmOnExit=false\n\n[BasicWindow]\n"
                                   "SysTrayEnabled=false\nSysTrayWhenStarted=false\nPreviewEnabled=false\n" + video,
                                   encoding="utf-8")
    (conf / "global.ini").write_text("[General]\nEnableAutoUpdates=false\nMaxLogs=5\nProcessPriority=Normal\n",
                                     encoding="utf-8")
    (cw, ch), (ow, oh) = plan["canvas"], plan["output"]
    rec_dir = str(plan["rec_dir"] or conf).replace("\\", "\\\\")
    names = "".join(f"Track{i}Name={name}\n" for i, name in sorted(plan["track_names"].items()))
    sdr_white = _valid_sdr_white(plan.get("sdr_white_level"))
    # 此处有意为之 同步系统 SDR 内容亮度而非设 force_sdr 保留 OBS 色调映射高光滚降防止过曝
    sdr_line = f"SdrWhiteLevel={sdr_white}\n" if sdr_white is not None else ""
    (profile / "basic.ini").write_text(f"""[General]
Name={PROFILE}

[Video]
BaseCX={cw}
BaseCY={ch}
OutputCX={ow}
OutputCY={oh}
FPSType=1
FPSInt={plan['fps']}
ScaleType=bicubic
ColorFormat=NV12
ColorSpace=709
ColorRange=Partial
{sdr_line}
[Audio]
SampleRate=48000
ChannelSetup=Stereo

[Output]
Mode=Advanced
FilenameFormatting=%CCYY-%MM-%DD %hh-%mm-%ss

[AdvOut]
RecType=Standard
RecFilePath={rec_dir}
RecFormat2=hybrid_mp4
RecEncoder={plan['encoder']}
RecAudioEncoder=ffmpeg_aac
RecTracks={plan['tracks']}
RecUseRescale=false
Track1Bitrate=160
Track2Bitrate=160
Track3Bitrate=160
{names}""", encoding="utf-8")
    (profile / "recordEncoder.json").write_text(json.dumps(plan["encoder_settings"]), encoding="utf-8")
    sources, items = [], []
    for n, src in enumerate(plan["sources"], 1):
        sid = str(uuid.uuid4())
        sources.append({"id": src["kind"], "versioned_id": src["kind"], "name": src["name"], "uuid": sid,
                        "settings": src["settings"], "enabled": True, "mixers": src.get("mixers", 0),
                        "volume": src.get("volume", 1.0), "muted": False})
        item = {"name": src["name"], "source_uuid": sid, "visible": src.get("visible", True), "locked": True, "id": n}
        if src.get("video"):  # 画面等比放进画布（多出来的留黑边），在显卡上用双三次缩放（和 Evo 自己录一样）
            item.update({"pos": {"x": 0.0, "y": 0.0}, "scale": {"x": 1.0, "y": 1.0}, "align": 5, "bounds_type": 2,
                         "bounds_align": 0, "bounds": {"x": float(cw), "y": float(ch)}, "scale_filter": 2})
        items.append(item)
    sources.append({"id": "scene", "versioned_id": "scene", "name": COLLECTION, "uuid": str(uuid.uuid4()),
                    "settings": {"id_counter": len(items), "custom_size": False, "items": items}})
    scene = {"name": COLLECTION, "current_scene": COLLECTION, "current_program_scene": COLLECTION,
             "scene_order": [{"name": COLLECTION}], "sources": sources, "transitions": [],
             "current_transition": "Fade", "transition_duration": 300}
    (scenes / f"{COLLECTION}.json").write_text(json.dumps(scene, ensure_ascii=False, indent=1), encoding="utf-8")


def canvas_size(box, size):
    """画布（= 录出来的视频）多大。设置页选的档（box，如 1080p 是 [1920, 1080]）按高度算，宽度跟着游戏画面（窗口、屏幕）
    的比例（2026-12-01 用户定的，反馈版 #6、#23：16:10 录成 1728×1080、4:3 录成 1440×1080、21:9 的 3440×1440 录成
    2580×1080，文件里没有黑边、画面不变形；以前一律 16:9、两边留黑边）。差不多就是这一档的比例（差不到 1%）就用这一档。
    原画面（box 是 None）就是窗口、屏幕的大小。都凑成双数。"""
    w, h = size
    if not box:
        return even(w), even(h)
    if not w or not h or abs(w / h - box[0] / box[1]) < 0.01 * box[0] / box[1]:
        return even(box[0]), even(box[1])
    return even(round(box[1] * w / h)), even(box[1])


def make_plan(rules, options, encoder, capture, rec_dir):
    """把 Evo 的设置（recorder.Options）翻译成 OBS 的：
    capture = {"mode": "window" / "monitor", "spec": 窗口的写法, "size": 窗口内容区或主显示器的 (宽, 高),
               "monitor_id": 主显示器的编号, "hmonitor": 游戏所在的显示器（HMONITOR）,
               "adapter": 用哪块显卡（OBS 的 AdapterIdx，没有就让 OBS 自己定）, "gpu" / "prefer": 挑编码器时用（obs_gpu）}。
    返回 write_config 用的 plan（还带着给 .json 用的码率、音轨）。"""
    canvas = canvas_size(rules["sizes"].get(options.size), capture["size"])
    bps = recorder.bitrate(rules, *canvas, options.fps, options.codec, options.quality, options.kbps)
    display = {"kind": "monitor_capture", "name": FALLBACK, "video": True,
               "settings": {"monitor_id": capture.get("monitor_id") or "", "method": 1, "capture_cursor": False}}
    if capture["mode"] == "window":  # 窗口采集为主，显示器采集先藏着：窗口抓不到画面时换过去
        sources = [{"kind": "window_capture", "name": VIDEO, "video": True,
                    "settings": {"window": capture["spec"], "method": 2, "priority": 2, "cursor": False,
                                 "client_area": True}},
                   {**display, "visible": False}]
    else:
        sources = [display]
    sound = None
    if options.audio and rules.get("audio", True):
        if options.audio_source == "system":
            sound = ("system", {"kind": "wasapi_output_capture", "name": GAME_AUDIO,  # 设置里选的播放设备（没选是默认）
                                "settings": {"device_id": options.audio_device or "default"}})
        elif capture.get("spec"):
            sound = ("game", {"kind": "wasapi_process_output_capture", "name": GAME_AUDIO,
                              "settings": {"window": capture["spec"], "priority": 2}})
    mic = {"kind": "wasapi_input_capture", "name": MIC, "settings": {"device_id": options.mic_device or "default"},  # 选的麦克风（反馈版 #19）
           "volume": options.mic_volume / 100} if options.audio and options.mic else None
    tracks, names = [], {}
    if sound and mic:  # 第 1 条混好的，后面原声各一条（和 Evo 自己录一样）
        tracks = ["mix", sound[0], "mic"]
        sources += [{**sound[1], "mixers": 1 | 2}, {**mic, "mixers": 1 | 4}]
    elif sound or mic:
        one = sound or ("mic", mic)
        tracks = [one[0]]
        sources.append({**one[1], "mixers": 1})
    names = {i: TRACK_NAMES.get(t, t) for i, t in enumerate(tracks, 1)}
    return {"canvas": canvas, "output": canvas, "fps": options.fps, "encoder": encoder, "adapter": capture.get("adapter"),
            "encoder_settings": encoder_settings(rules, encoder, bps / 1000, quality=options.quality), "rec_dir": rec_dir,
            "tracks": (1 << max(1, len(tracks))) - 1, "track_names": names, "sources": sources,
            "bitrate": bps, "audio_tracks": tracks, "sdr_white_level": _valid_sdr_white(capture.get("sdr_white_level"))}


# ---------- 启动、关掉 OBS ----------

def launch_env(pipe=None, environ=None, game_window=None):
    """启动内置 OBS 用的环境变量：Evo 的照抄，代理换成不通的（不联网），带上控制插件的管道名（没有就不带）、
    前台被 OBS 拿走时还给哪个窗口（game_window，多半是游戏；没有就不带）。"""
    environ = environ if environ is not None else os.environ
    env = {k: v for k, v in environ.items() if k not in (PIPE_ENV, GAME_WINDOW_ENV) and k.lower() not in PROXY_VARS}
    env.update({"http_proxy": NO_NETWORK_PROXY, "https_proxy": NO_NETWORK_PROXY, "all_proxy": NO_NETWORK_PROXY})
    if pipe:
        env[PIPE_ENV] = pipe
    if game_window:
        env[GAME_WINDOW_ENV] = str(int(game_window))
    return env


def focus_text(status):
    """控制插件说的"前台被 OBS 拿走了几次、还回去几次"→ 日志里的一句；没被拿走过返回 None（2026-12-01，用户打游戏时
    碰到 Apex 像被切到后台：tools/obs_evo_control.c 在 OBS 里面看着前台，在它手里就还给游戏）。"""
    taken = int(status.get("fg_taken") or 0)
    if not taken:
        return None
    returned, failed = int(status.get("fg_returned") or 0), int(status.get("fg_failed") or 0)
    if returned and not failed:
        how = f"OBS 自己马上还给了游戏（{returned} 次）"
    elif returned:
        how = f"OBS 自己还给了游戏 {returned} 次，还有 {failed} 次没还成"
    else:
        how = f"没还成（{failed} 次）" if failed else "没有游戏窗口可还"
    return f"录像：内置 OBS 启动时拿走了前台（{taken} 次），{how}"


def launch(obs_dir, pipe=None, game_window=None):
    """隐藏启动精简版 OBS（没有窗口：托盘图标关着、启动时让 Windows 藏起来，2026-11-30 实测）。pipe：控制插件开的命名管道
    的名字（不给就不开，探编码器时）。优先级"正常"（记录程序是"低于正常"，子进程默认跟着低）：2026-12-07 本机实测过降到
    "低于正常"（用户想让游戏优先）：CPU 占满时录像大半帧卡住、像幻灯片，游戏那边量不出变化；从启动就低的话 N 卡插件的检测
    还会超时、录不了（数据见 docs/录像.md"一局怎么录"第 5 步）；
    放进作业对象：Evo 崩了、被结束，OBS 也跟着退。"""
    exe = exe_path(obs_dir)
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0  # SW_HIDE
    env = launch_env(pipe, game_window=game_window)
    proc = subprocess.Popen([str(exe), "--portable", "--multi", "--disable-updater", "--disable-shutdown-check",
                             "--disable-missing-files-check", "--profile", PROFILE, "--collection", COLLECTION],
                            cwd=str(exe.parent), startupinfo=info, creationflags=CREATE_NEW_PROCESS_GROUP | NORMAL_PRIORITY_CLASS,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    process_info.kill_with_me(proc)
    return proc


class PipeError(Exception):
    """连不上控制插件的管道、回答不对。"""


def pipe_request(pipe, command, timeout=2.0):
    """给控制插件发一行命令，收一行 JSON（dict）。管道还没开（OBS 刚启动）、正忙时 timeout 秒内再试；
    连上了却一直不回（OBS 卡住、崩了在等人点崩溃提示）也只等到 timeout，不跟着卡死（读写在另一个线程里做）。"""
    path = rf"\\.\pipe\{pipe}"
    deadline = time.monotonic() + timeout
    box = {}

    def talk():
        while True:
            try:
                with open(path, "r+b", buffering=0) as f:
                    f.write((command + "\n").encode("utf-8"))
                    data = b""
                    while not data.endswith(b"\n"):
                        chunk = f.read(4096)
                        if not chunk:
                            break
                        data += chunk
                box["data"] = data
                return
            except OSError as e:
                if time.monotonic() >= deadline:
                    box["error"] = e
                    return
                time.sleep(0.05)

    worker = threading.Thread(target=talk, name="内置 OBS 的管道", daemon=True)
    worker.start()
    worker.join(max(0.1, deadline - time.monotonic()) + 0.5)
    if "data" in box:
        try:
            return json.loads(box["data"].decode("utf-8"))
        except ValueError:
            raise PipeError(f"内置 OBS 的回答不对（{box['data'][:80]!r}）") from None
    if "error" in box:
        raise PipeError(f"连不上内置 OBS（{box['error'].strerror or box['error']}）")
    raise PipeError("内置 OBS 没有回答")


def windows_of(pid, visible_only=False):
    """pid 这个进程的顶层窗口。"""
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        owner = wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and (not visible_only or _user32.IsWindowVisible(hwnd)):
            found.append(hwnd)
        return True
    _user32.EnumWindows(visit, 0)
    return found


class FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("hwnd", wt.HWND), ("dwFlags", wt.DWORD), ("uCount", wt.UINT), ("dwTimeout", wt.DWORD)]


FLASHW_STOP, GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = 0, -20, 0x80, 0x40000
_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
_user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]


def _title(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def _owner_pid(hwnd):
    owner = wt.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    return owner.value


def _make_tool_window(hwnd):
    """设成工具窗口（WS_EX_TOOLWINDOW）、去掉"放上任务栏"（WS_EX_APPWINDOW）：任务栏上不放它。"""
    ex = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)


def calm_obs_windows(pid, before, seconds=CALM_SECONDS, step=CALM_STEP, alive=lambda: True):
    """内置 OBS 启动收尾时会让它藏着的主窗口要前台（2026-12-01 实测：OBS 日志"Switched to scene"以后约 0.1 秒；
    托盘图标开着、启动时缩到托盘也一样）。玩家正在打游戏时 Windows 不给，改成在任务栏上闪它（外壳通知 HSHELL_FLASH
    每秒一次），任务栏为了显示它会盖在无边框全屏的游戏上（反馈版 #26"开启录制之后底下任务栏一直存在"）；一阵没动
    键鼠时 Windows 给了，游戏就没了前台。这几秒里（每 step 秒看一次）：
    - 它的主窗口（标题"OBS "开头的）一出现就设成工具窗口（WS_EX_TOOLWINDOW）：任务栏上没有它，实测只闪一下就不再闪
    - 每秒让它别闪一次（FlashWindowEx FLASHW_STOP；每叫一次任务栏刷新一下，所以不叫得太勤）
    - 前台被它拿走了，还给原来那个窗口 before（多半是游戏；只是把前台还回去，不碰游戏、不模拟按键）
    返回 {"tool": 设了几个工具窗口, "stopped": 让它停了几次, "restored": 还回去几次}。"""
    out = {"tool": 0, "stopped": 0, "restored": 0}
    done, next_stop = set(), 0.0
    end = time.monotonic() + seconds
    while time.monotonic() < end and alive():
        mains = [h for h in windows_of(pid) if _title(h).startswith("OBS ")]
        for hwnd in mains:
            if hwnd not in done:  # 跨进程改样式要等 OBS 处理完消息才返回（它加载时主线程忙）：放到别的线程里，不耽误下面的
                done.add(hwnd)
                out["tool"] += 1
                threading.Thread(target=_make_tool_window, args=(hwnd,), name="内置 OBS 主窗口不上任务栏",
                                 daemon=True).start()
        if mains and time.monotonic() >= next_stop:
            next_stop = time.monotonic() + 1.0
            for hwnd in mains:
                info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, FLASHW_STOP, 0, 0)
                _user32.FlashWindowEx(ctypes.byref(info))
                out["stopped"] += 1
        front = _user32.GetForegroundWindow()
        if before and front and front != before and _owner_pid(front) == pid and _user32.IsWindow(before):
            if _user32.SetForegroundWindow(before):
                out["restored"] += 1
        time.sleep(step)
    return out


def quit_obs(proc, wait=QUIT_SECONDS):
    """关掉 OBS：结束它的进程。只在不录的时候关（录好的文件已经写完）：给隐藏的 OBS 发"关闭窗口"它不理
    （2026-11-30 实测：5 秒也不退），正在录时它还会把主窗口亮出来问"确定退出吗"；启动参数 --disable-shutdown-check
    让它下次启动时不因为上次没正常退出而问要不要进安全模式。"""
    if proc is None or proc.poll() is not None:
        return
    proc.kill()
    try:
        proc.wait(wait)
    except subprocess.TimeoutExpired:
        pass


_OBS_LOG_TS_RE = re.compile(r"^\d{2}:\d{2}:\d{2}\.\d{3}:\s*")
_OBS_DIRECT_ERROR_RE = re.compile(
    r"encoding\s+overloaded|out\s+of\s+memory|out_of_memory|e_outofmemory|"
    r"device\s+(?:removed|hung|reset)|dxgi_error_\w+|nv_enc_err_\w+|"
    r"no\s+space|disk\s+full|write\s+failed|failed\s+to\b|error:",
    re.IGNORECASE,
)
_OBS_DOMAIN_RE = re.compile(
    r"\b(?:nvenc|amf|qsv|encoder|vram|d3d11|dxgi|capture|disk)\b",
    re.IGNORECASE,
)
_OBS_FAULT_RE = re.compile(
    r"\b(?:error|fail(?:ed|ure)?|overload(?:ed)?|removed|hung|reset|lost|full|"
    r"space|oom|timeout|timed\s+out|denied|unable|cannot|unsupported|crash(?:ed)?|abort(?:ed)?)\b",
    re.IGNORECASE,
)
_OBS_SESSION_BOUNDARY_RE = re.compile(
    r"====\s*(?:Recording Start|Startup complete)\s*====",
    re.IGNORECASE,
)
_OBS_EXPECTED_NOISE_RE = re.compile(
    r"failed\s+to\s+(?:initialize\s+module|load\b.*?\btext\s+for\s+module)|"
    r"127\.0\.0\.1(?::|\s+port\s+)9\b|rtmp-services|update_hook_file:\s*source\s+graphics-hook",
    re.IGNORECASE,
)


def _read_log_tail(path, max_bytes=32768):
    """安全读取 OBS 日志尾部字节并按 UTF-8 解码，文件缺失或读取失败返回空串。"""
    if not path or max_bytes <= 0:
        return ""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            raw = f.read(max_bytes)
    except OSError:
        return ""
    if size > max_bytes and b"\n" in raw:
        raw = raw.split(b"\n", 1)[1]
    return raw.decode(encoding="utf-8", errors="replace")


def extract_obs_errors(log_text, max_lines=3, max_chars=240):
    """从 OBS 日志文本尾部提取去重且定长的关键报错行，不匹配正常启动日志。"""
    if not log_text or max_lines <= 0 or max_chars <= 0:
        return []
    picked = []
    seen = set()
    for raw in reversed(log_text.splitlines()):
        line = _OBS_LOG_TS_RE.sub("", " ".join(raw.split())).strip()
        if not line:
            continue
        # 倒序扫描遇到录制开始或启动完成标记即止 避免把精简版内置 OBS 启动噪声误报成自停原因
        if _OBS_SESSION_BOUNDARY_RE.search(line):
            break
        if _OBS_EXPECTED_NOISE_RE.search(line):
            continue
        if not (_OBS_DIRECT_ERROR_RE.search(line)
                or (_OBS_DOMAIN_RE.search(line) and _OBS_FAULT_RE.search(line))):
            continue
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        picked.append(line)
        if len(picked) >= max_lines:
            break
    if not picked:
        return []
    trimmed = []
    used = 0
    sep_len = 3  # 拼入单行告警时的分隔符长度
    for line in picked:
        budget = max_chars - used - (sep_len if trimmed else 0)
        if budget <= 0:
            break
        if len(line) > budget:
            if budget <= 3:
                break
            line = line[:budget - 3].rstrip() + "..."
        trimmed.append(line)
        used += len(line) + (sep_len if len(trimmed) > 1 else 0)
    trimmed.reverse()
    return trimmed


# ---------- 录一局 ----------

class EmbeddedRecording(obs_control.ObsRecording):
    """用内置 OBS 录一局（start / poll / mark / hud_change / finish / abort，match_recording 这样用）。
    记事件、转 MP4、写 .json 沿用 obs_control.ObsRecording；开始、停止、问状态走控制插件的管道（不用 obs-websocket）。"""

    LABEL = "内置 OBS"

    def __init__(self, ffmpeg, options, out_dir, log=print, rules=None, obs_dir=None, clock=time.time,
                 find_pid_name=None):
        super().__init__(ffmpeg, options, out_dir, log=log, rules=rules, settings={}, clock=clock)
        self.rules = rules or recorder.load_rules()
        self.obs_dir = Path(obs_dir) if obs_dir else find_dir()
        self.proc = None
        self.pipe = None
        self.plan = None
        self.capture_mode = None
        self.rec_dir = self.out_dir / TEMP_DIR_NAME
        self.find_pid_name = find_pid_name or _process_name
        self.calm, self.calmed = None, {}  # 看着内置 OBS 别闪任务栏、别抢前台的线程和它的结果（calm_obs_windows）
        self.focus_said = 0  # 控制插件说的前台被拿走的次数，日志里已经说到第几次（_note_focus）
        self.gpu = None  # OBS 用的显卡（它日志里的 "Loading up D3D11 on adapter …"）
        self.log_path = None  # 本次会话最终生效的 OBS 日志路径
        self._logs_before = None  # 启动前已有的 OBS 日志集合 回退时只在新增文件里找
        self.lost_reason = None  # 异常自停时的结构化诊断结果
        self._cancel = None

    # ---------- 开始 ----------

    def _is_cancelled(self, cancel=None):
        ev = self._cancel if cancel is None else cancel
        return ev is not None and ev.is_set()

    def start(self, apex_pid=None, cancel=None):
        prev_cancel = self._cancel
        self._cancel = cancel
        try:
            if self._is_cancelled(cancel):
                return
            if not self.ffmpeg:
                raise recorder.RecordingUnavailable("找不到录像要用的组件（ffmpeg，录完转 MP4 要用）")
            if self.obs_dir is None:
                raise recorder.RecordingUnavailable("找不到内置的 OBS（Evo\\obs）：重新安装 Evo 试试")
            opts = self.options
            found = probe(self.obs_dir, log=self.log)  # 后台探过、结果靠得住就直接用；靠不住（检测超时……）这时再探一次
            if self._is_cancelled(cancel):
                return
            if found.get("busy"):
                raise recorder.RecordingUnavailable("内置 OBS 设置文件正被占用，稍后再试")
            capture = self._capture(apex_pid)  # 先定抓哪里：OBS 用哪块显卡跟着它，核显的编码器只给用那块核显的 OBS（fits）
            self._choose(found, capture)
            self._check_device(opts)
            if self._is_cancelled(cancel):
                return
            self.rec_dir.mkdir(parents=True, exist_ok=True)
            self.plan = make_plan(self.rules, opts, self.encoder, capture, self.rec_dir)
            self.capture_mode = capture["mode"]
            logs = config_dir(self.obs_dir) / "logs"
            front = _user32.GetForegroundWindow()  # 多半是游戏：内置 OBS 抢走前台时还给它（calm_obs_windows）
            game = recorder.find_window(apex_pid) if apex_pid else None
            game = game or (front if front and _owner_pid(front) != os.getpid() else None)  # 控制插件在 OBS 里面还前台用

            def attempt():
                nonlocal capture
                if self._is_cancelled(cancel):
                    return {"cancelled": True}, set()
                self.pipe = f"evo-obs-{os.getpid()}-{secrets.token_hex(8)}"
                check = self._adapter_check(capture) if capture["mode"] == "monitor" else None
                status, before = self._open(logs, front, game, check)
                if status.get("cancelled"):
                    return status, before
                if status.get("switch"):  # OBS 跑在没接屏幕的显卡上（录出来会全黑）：图形设置改好了，换个编码器再启动一次
                    expect = status["expect"]
                    quit_obs(self.proc)
                    if self._is_cancelled(cancel):
                        return {"cancelled": True}, before
                    capture = {**capture, **obs_gpu(self.obs_dir, capture.get("hmonitor"))}
                    self._choose(found, capture)
                    self.plan = make_plan(self.rules, opts, self.encoder, capture, self.rec_dir)
                    self.pipe = f"evo-obs-{os.getpid()}-{secrets.token_hex(8)}"
                    status, before = self._open(logs, front, game, None)
                    if status.get("cancelled"):
                        return status, before
                    gpu = loaded_adapter(self._log_text(logs, before))
                    if gpu and not same_gpu(gpu, expect):
                        self.log(f"录像：换了图形设置，内置 OBS 还是用的 {gpu['name']}，录出来可能还是黑的")
                return status, before

            with config_lock(self.obs_dir, timeout=LOCK_SECONDS) as locked:
                if self._is_cancelled(cancel):
                    return
                if not locked:
                    raise recorder.RecordingUnavailable("内置 OBS 设置文件正被占用，稍后再试")
                try:
                    status, before = attempt()
                except recorder.RecordingUnavailable as e:
                    if self._is_cancelled(cancel):
                        self._clear_session_log()
                        quit_obs(self.proc)
                        return
                    if opts.codec == recorder.FALLBACK_CODEC or self.proc is None:
                        raise
                    self.log(f"录像：{opts.codec} 开录失败（{e}），改用 {recorder.FALLBACK_CODEC} 再试一次")
                    opts.codec = recorder.FALLBACK_CODEC
                    self._choose(found, capture)
                    self.plan = make_plan(self.rules, opts, self.encoder, capture, self.rec_dir)
                    status, before = attempt()
            if status.get("cancelled") or self._is_cancelled(cancel):
                self._clear_session_log()
                quit_obs(self.proc)
                return
            self.t0 = status["started_at"]  # 控制插件记的开始录的时刻（Unix 时间，和 time.time 同一个钟）
            self.version = self._version(logs, before)
            self.started = datetime.now()
            self.size = tuple(self.plan["output"])
            self._next_status = time.monotonic() + STATUS_SECONDS
            if self.capture_mode == "window":
                self._check_window()
            if self._is_cancelled(cancel):
                self._clear_session_log()
                quit_obs(self.proc)
                return
            self.log(self.start_text(self.plan["fps"]))
            threading.Thread(target=self._log_load, name="开录时的内存、显存", daemon=True).start()  # 第一次读约 0.5 秒，不拖开录
            self._note_focus(status)
        finally:
            self._cancel = prev_cancel

    def _log_load(self):
        """开录时电脑还剩多少内存、显存用了多少（system_load；查"开了录像游戏卡"用，读不到的项不写）。"""
        try:
            load = system_load.snapshot_text()
        except Exception:  # noqa: BLE001  只是写日志，出错不管
            return
        if load:
            self.log(f"录像：开录时电脑：{load}")

    def _choose(self, found, capture):
        """挑编码器（self.encoder）：按 OBS 用的那块显卡（capture 的 gpu、prefer，见 obs_gpu）。这台电脑编不了设置里选的
        格式时改用 H.264（改 self.options.codec）；一个都用不了抛出 RecordingUnavailable。"""
        opts = self.options
        codec, encoder = pick_encoder(self.rules, opts.codec, found["encoders"], capture.get("gpu"), capture.get("prefer"))
        if encoder is None:
            raise recorder.RecordingUnavailable(no_encoder_text(found, capture.get("gpu")))
        if codec != opts.codec:
            self.log(f"录像：这台电脑编不了 {opts.codec}，改用 {codec}")
            opts.codec = codec
        self.encoder = encoder

    def _clear_session_log(self):
        self.log_path = None
        self._logs_before = None

    def _open(self, logs, front, game, check, cancel=None):
        """写设置、隐藏启动内置 OBS、让它开始录（_begin）。返回 (状态, 启动前就有的 OBS 日志)。
        check（_adapter_check）说要换显卡时 OBS 还没开始录，状态是 check 给的（{"switch": True, ...}）。"""
        self._clear_session_log()
        if self._is_cancelled(cancel):
            return {"cancelled": True}, set()
        self.proc = None
        write_config(self.obs_dir, self.plan)
        before = set(logs.glob("*.txt")) if logs.exists() else set()
        if self._is_cancelled(cancel):
            return {"cancelled": True}, before
        self._logs_before = before
        try:
            self.proc = launch(self.obs_dir, self.pipe, game_window=game)
        except OSError as e:
            raise recorder.RecordingUnavailable(f"内置 OBS 打不开（{e.strerror or e}）") from None
        proc = self.proc
        self.calm = threading.Thread(target=lambda: self.calmed.update(calm_obs_windows(
            proc.pid, front, alive=lambda: proc.poll() is None)), name="内置 OBS 别闪任务栏", daemon=True)
        self.calm.start()
        try:
            cb = check and (lambda: check(self._log_text(logs, before)))
            status = self._begin(cb, cancel=cancel) if cancel is not None else self._begin(cb)
        except recorder.RecordingUnavailable:
            quit_obs(self.proc)
            raise
        if status.get("cancelled"):
            quit_obs(self.proc)
        return status, before

    def _adapter_check(self, capture):
        """录整个屏幕时给 _begin 的检查（OBS 启动好、开始录之前做一次）：OBS 用的显卡不是接屏幕的那块时（fix_obs_gpu），
        在 Windows 图形设置里给 obs64.exe 选接屏幕的那块，返回 {"switch": True, "expect": 接屏幕的显卡}（start 再启动一次）；
        对得上、看不出来、换不了返回 None（照常开始录；换不了时日志里说一句）。"""
        def check(log_text):
            screen = fix_obs_gpu(self.obs_dir, loaded_adapter(log_text), capture.get("hmonitor"), self.log, "重新启动它")
            return {"switch": True, "expect": screen} if screen else None
        return check

    def _log_text(self, logs, before):
        """这次启动的 OBS 的日志（启动前没有的最新一份）；没有、读不出返回 ""。"""
        try:
            new = sorted(set(logs.glob("*.txt")) - before)
            if not new:
                return ""
            self.log_path = new[-1]
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _session_log_path(self):
        """返回本次会话的 OBS 日志路径；启动期未捕获时仅在本次新增日志中回退查找，找不到返回 None。"""
        if self.log_path is not None:
            return self.log_path
        if self.obs_dir is None or self._logs_before is None:
            return None
        logs = config_dir(self.obs_dir) / "logs"
        try:
            new = sorted(set(logs.glob("*.txt")) - self._logs_before) if logs.exists() else []
            return new[-1] if new else None
        except OSError:
            return None

    def _note_focus(self, status):
        """控制插件说前台被 OBS 拿走了（比上次说的多），日志里写一句：拿走几次、OBS 自己还回去没有。"""
        taken = int((status or {}).get("fg_taken") or 0)
        if taken > self.focus_said:
            self.focus_said = taken
            text = focus_text(status)
            if text:
                self.log(text)

    def _check_device(self, opts):
        """录电脑上所有的声音、设置里选了播放设备：现在没连着（耳机拔了）就这一局录 Windows 默认的，日志里说一句。
        录麦克风、设置里选了麦克风也一样（反馈版 #19）。读不出设备列表（[]）时照设置的录。"""
        if opts.audio and opts.audio_source == "system" and opts.audio_device:
            ids = {d["id"] for d in playback_devices()}
            if ids and opts.audio_device not in ids:
                self.log(f"录像：设置里选的播放设备（{opts.audio_device_name or opts.audio_device}）现在没连着，"
                         "这一局录 Windows 默认的播放设备")
                opts.audio_device = opts.audio_device_name = ""
        if opts.audio and opts.mic and opts.mic_device:
            ids = {d["id"] for d in microphones()}
            if ids and opts.mic_device not in ids:
                self.log(f"录像：设置里选的麦克风（{opts.mic_device_name or opts.mic_device}）现在没连着，"
                         "这一局录 Windows 默认的麦克风")
                opts.mic_device = opts.mic_device_name = ""

    def _ask(self, command, timeout=2.0):
        return pipe_request(self.pipe, command, timeout)

    def _begin(self, check=None, cancel=None):
        """等 OBS 加载完，让它开始录，等到真的开始了（控制插件记下了开始的时刻）。返回那时的状态。
        check：加载完、开始录之前做一次的检查（_adapter_check）；它返回东西时不开始录，直接返回它。"""
        ev = self._cancel if cancel is None else cancel
        deadline = time.monotonic() + START_SECONDS
        status, asked = {}, None
        while time.monotonic() < deadline:
            if ev is not None and ev.is_set():
                quit_obs(self.proc)
                return {"cancelled": True}
            if self.proc.poll() is not None:
                raise recorder.RecordingUnavailable("内置 OBS 启动以后马上退出了")
            try:
                status = self._ask("status", timeout=1)
            except PipeError:
                if ev is not None:
                    if ev.wait(0.1):
                        quit_obs(self.proc)
                        return {"cancelled": True}
                else:
                    time.sleep(0.1)
                continue
            if status.get("active") and status.get("started_at"):
                return status
            if asked is not None and status.get("stopped_at") and not status.get("active"):
                raise recorder.RecordingUnavailable("内置 OBS 开始录失败了")
            if status.get("ready") and check is not None:
                try:
                    verdict = check()
                except Exception as e:  # 兜底（2026-12-05 用户要的）：检查本身出了想不到的错，当作对得上，照常录
                    verdict = None
                    self.log(f"录像：检查内置 OBS 用的显卡时出错（{type(e).__name__}: {e}），照常录")
                check = None
                if verdict:
                    return verdict
            if status.get("ready") and (asked is None or time.monotonic() - asked > 3):  # 3 秒还没开始就再说一次
                try:
                    self._ask("start")
                except PipeError:
                    if ev is not None:
                        if ev.wait(0.1):
                            quit_obs(self.proc)
                            return {"cancelled": True}
                    else:
                        time.sleep(0.1)
                    continue
                asked = time.monotonic()
            if ev is not None:
                if ev.wait(0.1):
                    quit_obs(self.proc)
                    return {"cancelled": True}
            else:
                time.sleep(0.1)
        why = "没加载完" if not status.get("ready") else "没有开始录"
        raise recorder.RecordingUnavailable(f"内置 OBS {START_SECONDS} 秒内{why}")

    def _version(self, logs, before):
        """这次启动的 OBS 日志里写的版本（"33.0.1"），顺便记下它用的显卡（self.gpu，开录日志里写）。"""
        text = self._log_text(logs, before)
        gpu = loaded_adapter(text)
        self.gpu = gpu["name"] if gpu else None
        m = re.search(r"OBS (\d+\.\d+\.\d+)", text)
        return m.group(1) if m else ""

    def _capture(self, apex_pid):
        """抓哪里：默认只抓游戏窗口（窗口采集，2026-11-20 用户定的；Windows 10 有黄框、找不到窗口时改录整个屏幕）；
        设置里选了录整个屏幕时用显示器采集（桌面复制）。录整个屏幕录的是游戏所在的那块显示器，找不到游戏窗口才录主显示器。
        无论哪种抓法，只要找得到窗口都带上 spec：录整个屏幕时「只录 Apex 的声音」也要认这个窗口。"""
        hwnd = recorder.find_window(apex_pid)
        spec = game = None
        if hwnd:
            title, cls, w, h = window_info(hwnd)
            spec = window_spec(title, cls, self.find_pid_name(apex_pid) or "")  # 声音只录 Apex 时也要认这个窗口
            game = monitor_of(hwnd)
        place = monitor_device(game) if game else (None, None, None)
        if place[0]:  # 游戏所在的那块显示器
            screen, (monitor_id, mw, mh) = game, place
        else:
            screen, (monitor_id, mw, mh) = monitor_of(None), primary_monitor()
        if hwnd and self.options.source == "window":
            if recorder.window_capture_has_border():
                self.log("录像：Windows 10 只抓游戏窗口时屏幕上会有一圈黄框（系统画的，关不掉），改录整个屏幕")
            elif w > 0 and h > 0:
                return {"mode": "window", "spec": spec, "size": (w, h), "monitor_id": monitor_id, "hmonitor": game,
                        "sdr_white_level": sdr_white_level(game), **obs_gpu(self.obs_dir, game)}
            else:
                self.log("录像：游戏窗口现在没有大小（最小化了？），改录整个屏幕")
        elif self.options.source == "window":
            self.log("录像：找不到游戏的窗口，改录整个主显示器")
        return {"mode": "monitor", "spec": spec, "size": (mw or 1920, mh or 1080), "monitor_id": monitor_id,
                "hmonitor": screen, "sdr_white_level": sdr_white_level(screen), **obs_gpu(self.obs_dir, screen)}

    def _check_window(self, cancel=None):
        """窗口采集出画面了没有（源的宽度不是 0）；等不到换成显示器采集（藏着的那个），录像不要整局黑屏。"""
        ev = self._cancel if cancel is None else cancel
        try:
            deadline = time.monotonic() + CAPTURE_CHECK_SECONDS
            while time.monotonic() < deadline:
                if ev is not None and ev.is_set():
                    quit_obs(self.proc)
                    return
                if self._ask(f"size {VIDEO}").get("width"):
                    return
                if ev is not None:
                    if ev.wait(0.25):
                        quit_obs(self.proc)
                        return
                else:
                    time.sleep(0.25)
            if ev is not None and ev.is_set():
                quit_obs(self.proc)
                return
            if self._ask(f"swap {COLLECTION} {VIDEO} {FALLBACK}").get("ok"):
                self.capture_mode = "monitor"
                self.log("录像：只抓游戏窗口抓不到画面，改录整个屏幕")
        except PipeError as e:
            if ev is not None and ev.is_set():
                quit_obs(self.proc)
                return
            self.log(f"录像：看不出窗口采集有没有画面（{e}），照旧录")

    def start_text(self, fps):
        where = "只抓游戏窗口" if self.capture_mode == "window" else "整个屏幕"
        bf = self.plan["encoder_settings"].get("bf")
        o = self.options
        device = {"system": f"（{o.audio_device_name or o.audio_device}）" if o.audio_device else "",
                  "mic": f"（{o.mic_device_name or o.mic_device}）" if o.mic_device else ""}  # 选了设备时写上是哪个
        sounds = "和".join(TRACK_NAMES.get(t, t) + device.get(t, "") for t in self.plan["audio_tracks"] if t != "mix")
        gpu = f"显卡 {self.gpu}，" if self.gpu else ""
        sdr_white = _valid_sdr_white(self.plan.get("sdr_white_level"))
        hdr = f"，HDR 白点 {sdr_white} nits" if sdr_white is not None else ""
        return (f"录像：开始（内置 OBS {self.version}，{where}，{self.size[0]}×{self.size[1]} {fps:g} 帧，{self.encoder}，{gpu}"
                f"{self.plan['bitrate'] / 1e6:.0f} Mbps，{f'B 帧 {bf}' if bf else '不开 B 帧'}{'，录' + sounds if sounds else ''}{hdr}）")

    def black_hint(self):
        """录出来全黑时日志里接着说的：内置 OBS 用的哪块显卡、录的哪里（排查用），请玩家发日志。"""
        where = "只抓游戏窗口" if self.capture_mode == "window" else "整个屏幕"
        gpu = f"内置 OBS 用的显卡是 {self.gpu}，" if self.gpu else ""
        return f"{gpu}录的是{where}。请在 Evo 的反馈里发日志，好查是哪里抓不到画面"

    def meta_extra(self):
        """写进 .json 的（和 Evo 自己录的一样的几项，录像页、剪高光用）。"""
        tracks = self.plan["audio_tracks"] if self.plan else []
        return {"options": {"source": "window" if self.capture_mode == "window" else "desktop", "engine": "obs"},
                "encoder": self.encoder, "b_frames": (self.plan or {}).get("encoder_settings", {}).get("bf"),
                "bitrate": (self.plan or {}).get("bitrate"), "audio": {"tracks": tracks} if tracks else None,
                "obs": {"embedded": True, "gpu": self.gpu}}

    def remux_extra(self):
        """转 MP4 时给每条音轨写上名字（混音 / 游戏 / 电脑上所有的声音 / 麦克风，和 Evo 自己录的一样），只有第 1 条是默认：
        OBS 录的每条都叫"OBS Audio Handler"、都标成默认（2026-11-30 用户打的那一局），别的播放器里分不出。"""
        tracks = self.plan["audio_tracks"] if self.plan else []
        if not tracks:
            return []
        return [*recorder.track_title_args(tracks),
                *[x for i in range(len(tracks)) for x in (f"-disposition:a:{i}", "default" if i == 0 else "0")]]

    # ---------- 对局中、停下 ----------

    def poll(self):
        """对局中每秒一次：每 STATUS_SECONDS 秒问一次 OBS 还在不在录。不在录了（OBS 崩了、编码出错停了）只说一次，
        录到的那段照常收（和玩家在自己的 OBS 里停了一样），并在锁外采集本次 OBS 日志尾部报错。"""
        proc = self.proc
        if proc is None or self.lost or time.monotonic() < self._next_status:
            return None
        self._next_status = time.monotonic() + STATUS_SECONDS
        try:
            status = self._ask("status")
        except PipeError as e:
            status = {}
            why = "内置 OBS 退出了" if proc.poll() is not None else str(e)
            quit_obs(proc)  # 卡住了、崩了在等人点提示：结束它（提示框跟着没了，不挡游戏）
        else:
            why = "内置 OBS 自己停了"
            self._note_focus(status)
        if not status.get("active"):
            self.lost = True
            self.lost_path = Path(status["path"]) if status.get("path") else self._newest_file()
            log_path = self._session_log_path()
            errors = extract_obs_errors(_read_log_tail(log_path))
            self.lost_reason = {
                "reason": why,
                "errors": errors,
                "log_path": str(log_path) if log_path else None,
            }
            detail = f"{why}；OBS 日志：{' | '.join(errors)}" if errors else why
            self.log(f"录像：OBS 不录了（{detail}），这一局后面的录不到" + ("，录到的那段照常存" if self.lost_path else ""))
            return self.lost_reason
        return None

    def _on_source_unlink_failed(self, source, err):
        """内置 OBS 原文件重试删除仍失败时写入 .done 墓碑，仅限 _recording_obs 内部文件。"""
        target = Path(source)
        try:
            in_rec_dir = target.parent == self.rec_dir or target.parent.resolve() == self.rec_dir.resolve()
        except OSError:
            in_rec_dir = target.parent == self.rec_dir
        if in_rec_dir:
            reason = str(err.strerror or err) if err is not None else ""
            _mark_source_handled(target, reason=reason, log=self.log)

    def _newest_file(self):
        if not self.rec_dir.exists():
            return None
        files = [
            p for p in self.rec_dir.glob("*")
            if p.is_file() and not _is_handled_marker(p) and not _handled_marker(p).exists()
        ]
        return max(files, key=lambda p: p.stat().st_mtime) if files else None

    def _stop(self):
        """让 OBS 停下、等它写完文件（控制插件说停了、文件大小不再变），关掉 OBS，返回录好的文件。"""
        if self.proc is None:
            return None
        path = self.lost_path if self.lost else None
        if not self.lost and self.proc.poll() is None:
            try:
                self._ask("stop")
                deadline = time.monotonic() + STOP_SECONDS
                while time.monotonic() < deadline:
                    status = self._ask("status")
                    if not status.get("active") and status.get("stopped_at"):
                        path = Path(status["path"]) if status.get("path") else None
                        break
                    time.sleep(0.1)
                else:
                    self.log(f"录像：内置 OBS {STOP_SECONDS} 秒还没停下")
            except PipeError as e:
                self.log(f"录像：让内置 OBS 停下时出错（{e}）")
        path = path or self._newest_file()
        if path is not None:
            last, steady = -1, 0
            for _ in range(30):
                try:
                    size = path.stat().st_size
                except OSError:
                    break
                steady = steady + 1 if size == last else 0
                if steady >= 2:
                    break
                last = size
                time.sleep(0.1)
        quit_obs(self.proc)
        self.proc = None
        return path


# ---------- 设置页"测试麦克风" ----------

MIC_PLAN_SIZE = (320, 180)  # 测试麦克风时 OBS 也要录画面：画布小、空场景，x264 编（一定有，这么小几乎不占 CPU）


def mic_plan(rec_dir, device=""):
    """测试麦克风用的设置：只有麦克风一个源（音量 100%：页面按滑块的音量放），一条音轨。device：麦克风的 ID，"" = Windows 默认。"""
    return {"canvas": MIC_PLAN_SIZE, "output": MIC_PLAN_SIZE, "fps": 30, "encoder": "obs_x264",
            "encoder_settings": {"rate_control": "CBR", "bitrate": 200, "keyint_sec": 2},
            "rec_dir": rec_dir, "tracks": 1, "track_names": {1: TRACK_NAMES["mic"]},
            "sources": [{"kind": "wasapi_input_capture", "name": MIC, "settings": {"device_id": device or "default"},
                         "volume": 1.0, "mixers": 1}]}


class MicCheck(threading.Thread):
    """用内置 OBS 录 seconds 秒麦克风（2026-11-30 用户定的：测试麦克风也用内置 OBS 录，和对局里录的一样）。
    device：录哪个麦克风（设置页下拉框里选的，反馈版 #19），"" = Windows 默认。
    state：starting（OBS 在启动，约 1–2 秒）→ recording（left 还剩几秒、level 实时音量峰值 0–1）→ done（path 录好的文件）/ error。"""

    def __init__(self, obs_dir, folder, seconds, poll=0.1, device=""):
        super().__init__(name="内置 OBS 测试麦克风", daemon=True)
        self.obs_dir, self.folder, self.seconds, self.poll = Path(obs_dir), Path(folder), seconds, poll
        self.device = device
        self.state, self.error, self.path, self.level, self.until = "starting", None, None, 0.0, None
        self.pipe = f"evo-obs-mic-{os.getpid()}-{secrets.token_hex(6)}"

    def status(self):
        if self.state == "recording":
            return {"state": "recording", "left": max(0.0, round(self.until - time.monotonic(), 1)), "level": self.level}
        if self.state == "error":
            return {"state": "error", "error": self.error}
        return {"state": self.state}

    def run(self):
        proc = None
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with config_lock(self.obs_dir, timeout=LOCK_SECONDS) as locked:
                if not locked:
                    raise RuntimeError("内置 OBS 设置文件正被占用，请稍后再试")
                write_config(self.obs_dir, mic_plan(self.folder, self.device))
                proc = launch(self.obs_dir, self.pipe)
                started = self._start(proc)
            self.until = time.monotonic() + self.seconds
            self.state = "recording"
            while time.monotonic() < self.until:
                try:
                    self.level = float(pipe_request(self.pipe, f"level {MIC}", timeout=1).get("peak") or 0)
                except PipeError:
                    pass
                time.sleep(self.poll)
            path = self._stop(started)
            if path is None or not path.is_file() or path.stat().st_size == 0:
                raise RuntimeError("没录到")
            self.path, self.state = path, "done"
        except (OSError, PipeError, RuntimeError) as e:
            self.error = str(e) if not isinstance(e, OSError) else f"内置 OBS 打不开（{e.strerror or e}）"
            self.state = "error"
        finally:
            quit_obs(proc)

    def _start(self, proc):
        deadline, asked = time.monotonic() + START_SECONDS, None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("内置 OBS 启动以后马上退出了")
            try:
                status = pipe_request(self.pipe, "status", timeout=1)
            except PipeError:
                time.sleep(0.1)
                continue
            if status.get("active") and status.get("started_at"):
                return status
            if status.get("ready") and (asked is None or time.monotonic() - asked > 3):
                pipe_request(self.pipe, "start")
                asked = time.monotonic()
            time.sleep(0.1)
        raise RuntimeError(f"内置 OBS {START_SECONDS} 秒内没开始录")

    def _stop(self, started):
        pipe_request(self.pipe, "stop")
        deadline = time.monotonic() + STOP_SECONDS
        while time.monotonic() < deadline:
            status = pipe_request(self.pipe, "status")
            if not status.get("active") and status.get("stopped_at"):
                return Path(status["path"]) if status.get("path") else None
            time.sleep(0.1)
        raise RuntimeError("内置 OBS 停不下来")


class RecordingCheck(threading.Thread):
    """设置页试录。持续录制，收到停止请求后保存或丢弃。"""

    def __init__(self, settings, folder, data_dir, obs_dir=None, log=print):
        super().__init__(name="试录", daemon=True)
        self.settings, self.folder = settings, Path(folder)
        self._control = threading.Lock()
        self._stop_requested = threading.Event()
        self._keep = True
        self.data_dir, self.obs_dir, self.log = data_dir, obs_dir, log
        self.strategy = obs_control.strategy(settings)
        self.label = "你自己的 OBS" if self.strategy == "obs" else "Evo 内置 OBS"
        self.state, self.error, self.path, self.summary = "starting", None, None, None
        self.started_at = None

    def stop(self, keep):
        with self._control:
            if self.state != "recording" and not (self.state == "starting" and not keep):
                return False
            self._keep = keep
            self.state = "saving"
            self._stop_requested.set()
            return True

    def status(self):
        state = self.state
        if state == "recording":
            return {"state": state, "elapsed": round(time.monotonic() - self.started_at, 1)}
        if state == "done":
            return {"state": state, "summary": self.summary}
        if state == "error":
            return {"state": state, "error": self.error}
        return {"state": state}

    def _detail(self, message):
        self.log(f"试录：{message.removeprefix('录像：')}")

    def _connect_obs(self, conf):
        if obs_control.running():
            return obs_control.connect(conf)
        exe = obs_control.find_exe(self.settings)
        if exe is None:
            raise obs_control.ObsError("找不到 OBS，请先在录制设置里点「从 OBS 读取」")
        if not obs_control.launch(exe):
            raise obs_control.ObsError("打不开 OBS")
        deadline, error = time.monotonic() + START_SECONDS, None
        while time.monotonic() < deadline and not self._stop_requested.is_set():
            try:
                return obs_control.connect(conf, timeout=1)
            except obs_control.ObsError as e:
                error = str(e)
                self._stop_requested.wait(0.5)
        if self._stop_requested.is_set():
            raise obs_control.ObsError("试录已取消")
        raise obs_control.ObsError(f"OBS 打开后未能连接（{error}）")

    def run(self):
        import game_detect

        watch, load, recording = None, "", False
        try:
            ffmpeg = recorder.find_ffmpeg(self.data_dir)
            if not ffmpeg:
                raise recorder.RecordingUnavailable("找不到录像要用的组件（ffmpeg）")
            rules = recorder.load_rules()
            options = recorder.options_from(self.settings, rules)
            if self.strategy == "obs":
                rec = obs_control.ObsRecording(ffmpeg, options, self.folder, log=self._detail, rules=rules,
                                               settings=self.settings, connector=self._connect_obs)
            else:
                rec = EmbeddedRecording(ffmpeg, options, self.folder, log=self._detail, rules=rules,
                                        obs_dir=self.obs_dir)
            apex_pid = next((pid for pid, name in game_detect.processes() if name in game_detect.GAME_PROCESSES), None)
            if self._stop_requested.is_set():
                return
            rec.start(apex_pid)
            recording = True
            with self._control:
                if self._stop_requested.is_set():
                    self.state = "saving"
                    keep = self._keep
                else:
                    self.started_at = time.monotonic()
                    self.state = "recording"
                    keep = None
            if keep is False:
                rec.abort()
                recording = False
                return
            watch = system_load.Watch(include_external_obs=self.strategy == "obs")
            watch.start()
            while not rec.lost and not self._stop_requested.wait(1):
                rec.poll()
            with self._control:
                self.state = "saving"
                keep = self._keep
            load = watch.text()
            if not keep:
                rec.abort()
                recording = False
                return
            video = rec.finish()
            recording = False
            if video is None or not video.is_file():
                raise recorder.RecordingUnavailable("没有生成试录视频")
            self.summary = f"{self.label} · {recorder.trial_description(video)}"
            self.path = video
        except Exception as e:  # 后台出错时让页面给出原因，也记进 evo.log
            self.error = " ".join(str(e).split()) or type(e).__name__
            if recording:
                try:
                    rec.abort()
                except Exception as stop_error:
                    self._detail(f"收尾失败（{stop_error}）")
        finally:
            if watch is not None:
                watch.close()
            if not self._keep:
                # 此处有意为之 Windows 播放占用临时目录时跳过 留待下次试录或退出清理
                shutil.rmtree(self.folder, ignore_errors=True)
            if self.error:
                state, result = "error", f"{self.label} · 失败：{self.error}"
            elif not self._keep:
                state, result = "discarded", f"{self.label} · 已丢弃"
            else:
                state, result = "done", f"成功 · {self.summary}"
            self.log(f"试录结果：{result}" + (f" · {load}" if load else ""))
            self.state = state


# ---------- Evo 崩了以后 ----------

def _handled_marker(source):
    """返回原文件对应的已处理墓碑路径（<source.name>.done）。"""
    target = Path(source)
    return target.with_name(target.name + HANDLED_MARKER_SUFFIX)


def _is_handled_marker(path):
    """判断路径是否为 .done 已处理墓碑标记。"""
    return Path(path).name.endswith(HANDLED_MARKER_SUFFIX)


def _mark_source_handled(source, reason="", log=None):
    """为删除失败的内置 OBS 原文件写入 .done 墓碑，不持 config_lock，写入失败仅记日志。"""
    target = Path(source)
    marker = _handled_marker(target)
    payload = json.dumps(
        {
            "handled_at": datetime.now().isoformat(timespec="seconds"),
            "source": target.name,
            "reason": str(reason or ""),
        },
        ensure_ascii=False,
    )
    try:
        marker.write_text(payload, encoding="utf-8")
        return marker
    except OSError as e:
        if log is not None:
            log(f"录像：写入原文件已处理标记失败（{e.strerror or e}），还在 {marker}")
        return None


def recover_leftovers(ffmpeg, out_dir, log=print, before=None):
    """Evo 崩了、被结束时内置 OBS 录到一半的文件（录像文件夹里的 _recording_obs）：转成 MP4 放进月份文件夹
    （名字照开始的时刻、后面加"_未完成"，旁边一个只有基本信息的 .json，没有事件），转好了删掉原文件；空文件直接删掉。
    已带 .done 墓碑的源文件跳过转封装并在锁释放后清理，孤立的 .done 标记顺手回收。
    记录程序第一次开录以后在后台做一次：before 是这一局开录前的时刻（time.time），这以后还在写的（就是这一局）不动。
    返回转好的 MP4。"""
    folder = Path(out_dir) / TEMP_DIR_NAME
    done = []
    for source in sorted(folder.glob("*")) if folder.exists() else []:
        if not source.is_file():
            continue
        if _is_handled_marker(source):
            origin = source.with_name(source.name.removesuffix(HANDLED_MARKER_SUFFIX))
            if not origin.exists():
                try:
                    source.unlink(missing_ok=True)
                except OSError as e:
                    log(f"录像：孤立残留标记删不掉（{e.strerror or e}），还在 {source}")
            continue
        try:
            stat = source.stat()
        except OSError:
            continue
        if before is not None and stat.st_mtime >= before:
            continue
        marker = _handled_marker(source)
        if marker.exists():
            removed, err = obs_control.unlink_with_retry(source)
            if removed:
                try:
                    marker.unlink(missing_ok=True)
                except OSError as e:
                    log(f"录像：残留标记删不掉（{e.strerror or e}），还在 {marker}")
            else:
                # 此处有意为之 原文件仍被占用时保留墓碑 确保后续会话继续跳过不复活
                log(f"录像：已处理的原文件仍删不掉（{err.strerror or err}），保留标记继续跳过 {source}")
            continue
        if stat.st_size == 0:
            try:
                source.unlink(missing_ok=True)
            except OSError as e:
                log(f"录像：空的残留文件删不掉（{e.strerror or e}），还在 {source}")
            continue
        try:
            started = datetime.strptime(source.stem, "%Y-%m-%d %H-%M-%S")
        except ValueError:
            started = datetime.fromtimestamp(stat.st_mtime)
        month = Path(out_dir) / started.strftime("%Y-%m")
        month.mkdir(parents=True, exist_ok=True)
        out = month / f"{started:%Y-%m-%d_%H%M%S}{LEFTOVER_SUFFIX}.mp4"
        code, err = recorder.run_ffmpeg(ffmpeg, ["-y", "-loglevel", "error", "-i", str(source), "-map", "0:v", "-map", "0:a?",
                                                 "-c", "copy", "-movflags", "+faststart", str(out)], timeout=1800)
        if code != 0 or not out.exists():
            out.unlink(missing_ok=True)
            log(f"录像：上次没录完的 {source.name} 转不成 MP4，留着（{(err or '').strip().splitlines()[-1:] or code}）")
            continue
        duration = round(recorder.mp4_duration(out) or 0, 2)
        meta = {"version": 1, "video": out.name, "started": started.isoformat(timespec="seconds"), "match": {},
                "first_frame": 0.0, "events": [], "outages": [], "hud_changes": [], "duration": duration,
                "options": {"engine": "obs"}, "obs": {"embedded": True, "file": source.name, "unfinished": True}}
        recorder.write_sidecar(out, meta)
        recorder.make_thumbnail(ffmpeg, out, min(5.0, duration / 2))
        removed, unlink_err = obs_control.unlink_with_retry(source)
        if not removed:
            log(f"录像：恢复后的原文件删不掉（{unlink_err.strerror or unlink_err}），还在 {source}")
            _mark_source_handled(source, reason=str(unlink_err.strerror or unlink_err), log=log)
        log(f"录像：上次没录完的拼好了 {out}（{duration:.0f} 秒）")
        done.append(out)
    return done


def _process_name(pid):
    """进程号 → 程序名（r5apex_dx12.exe），从进程列表里找，不打开那个进程（原则 1）。"""
    if not pid:
        return None
    import game_detect
    return next((name for p, name in game_detect.processes() if p == pid), None)
