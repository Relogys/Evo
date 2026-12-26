"""Evo 窗口的"录像"页（2026-11-20 用户要求；录像怎么录见 recorder.py、match_recording.py、docs/录像.md）：整局录像的列表和播放。

列表 /recordings（recordings.html）
- 每局一张卡片：缩略图（录完时截的；没有的话第一次打开时用 ffmpeg 截，存在录像旁边）、时长、传奇、模式和地图、时间，
  对上的那一局战绩（名次徽章、击杀、伤害）和事件数。从新到旧。上面一行：共几个、占多大、上限、"打开文件夹"
- 上次 Evo 崩了拼回来的（名字带"_未完成"，没有 .json）也列出来，标"未完成"
- "批量删除"（2026-11-29 用户要求，delete_many）：点了进入多选，点卡片勾选，底下一条写已选几局、共多大；确认以后勾的每一局
  连同高光片段、快速剪辑一起删（用户定的"这一局全删"）
- 筛选（反馈版 #87、#209、#224、#228：高光、剪辑不好找，要能挑着看；服务端做、网址参数：刷新和分享链接都还在）：
  类型（全部 / 有高光 / 有剪辑 / 没剪过的整局）、日期（从、到，也有"最近 7 天 / 30 天"快捷）、传奇、模式、地图，
  几个条件能叠加；上面写"筛出 N 个 / 共 M 个"，有"清除筛选"。选项都从现有的录像里去重（不硬编码），
  模式、地图取自对上的战绩（matches 表的 mode、map）；和 beta 的"只看收藏"（?favorites=1）叠加，
  收藏状态从整局旁边的 .favorite 读（recorder.is_favorite）。两个筛选互相带着：列表头的"全部 / 只看收藏"
  带着现在的筛选条件（filter_href），筛选表单带着 favorites=1 的隐藏项，换来换去不丢条件（2026-12-08 审 PR #103）
- 名次、击杀、伤害区间（PR #120，网址参数 pmin / pmax、kmin / kmax、dmin / dmax，RANGE_FIELDS）在同一个筛选表单里：
  看对上的战绩（match_of），填了某一项时没对上战绩、那一项读不出的局不算符合（原则 4：不当 0 算）
- 会回到列表的表单（星标、批量删除、右键删除、按日期清理、打开文件夹）都带着这一页的网址（隐藏的 next，`list_back`：
  只认 /recordings 开头，和 show() 里 next 的写法一样）；做完回到同样的筛选，不再跳回"全部"。播放页的链接、表单带着
  列表的全部筛选条件（list_args），从播放页回来也还是同样的筛选
- "导出 JSON"（export_json，PR #120）：和战绩页的"导出 CSV"一样是个下载链接，导出这一页筛出来的（多选里点的导出：
  勾的那几局，g），每一局连同高光片段、快速剪辑和各自的事件节点；不写本机路径（带 Windows 用户名，审 #120 时用户定的）
- "删除筛选结果…"（PR #120）：有筛选条件时才有，删筛出来的那几局（id 写在表单里），收藏的、快速剪辑跳过
  （delete_many 带 protect=1，和按日期清理同一个判断），确认框写清几局收藏、几个快速剪辑不删
- 右键卡片（反馈版 #87、#209、#224、#228）：自己写的一层 div 菜单（不用第三方库），里面"删除这个录像"；确认框写明文件名、
  多大、不能恢复，照原来的删除接口走（delete_many，一局全删）；删完刷新列表、停在原来的滚动位置（sessionStorage 的
  evo-rec-keep，连这一页的网址一起记，列表换了就不停在旧位置）
- "按日期清理…"（delete_range，反馈版 #87、#209、#224、#228；按钮和"批量删除"并排）：选一个日期区间，先看会删掉几局、
  共多大（dry=1，回 JSON），**预览把那几局的 id 一起回给页面，确认时只删这几个 id**（都要还在录像文件夹里、开始时刻还在
  这次选的区间里；预览以后刚录完的一局不会被删）；**收藏的和快速剪辑跳过**（和超过上限的自动清理一样，在锁里看
  recorder.kept），跳过的另起一句写清有几个、多大，大小不算它们（"共 5.0 GB。收藏的 2 局、快速剪辑 1 个（60 MB）不删。"，
  不再套在括号里）。只删录像文件、sidecar、缩略图，数据库里的战绩一律不碰
播放 /recordings/watch?v=<文件夹/文件名>（年-月，或「highlights」）（recordings_watch.html）
- 播放器（不自动播放）、下面自己画的时间轴：事件标在对应的位置（击倒对手、助攻击倒、倒地、被扶起、成盒、被复活、冠军、击杀、助攻），
  断掉的那几段画成斜线；点事件从它前 EVENT_LEAD 秒开始放。挨得很近的几个（相隔不到 GROUP_GAP 的时长、至少 GROUP_MIN_SECONDS 秒，
  在进度条上会叠在一起）合成一个标记：上下分成几段颜色、角上写个数，悬停写出全部，点了从第一个前 EVENT_LEAD 秒开始放（2026-11-21
  用户选的）。事件也按时间一条一条列在下面（按钮，键盘、读屏软件都能用）
- 网址带 t=秒：从那一刻开始（战绩页以后可以直接跳到某个事件）
- "在资源管理器中显示"、"删除"（先确认；删 MP4 和同名的 .json、.jpg）
高光片段（highlights.py，2026-11-21）：片段也是一个录像（旁边的 .json 里有 highlight），按它是哪一局的（highlight.of）
和整局归成一组。2026-12-06 起新的片段存在录像根目录的「highlights」文件夹里（和月份文件夹同级，不和整局放一起），
归组看 .json 的 highlight.of_dir（整局在哪个月份文件夹）；以前的片段还在整局旁边（load 的 group 按片段自己的文件夹算）：
- 列表一局一张卡片（groups）：有片段的写"高光 N 段"；整局删了（只录高光）的标"只有高光"，点了放第一段
- 播放页下面"高光片段"：这一局的每一段（缩略图、名字"击杀 1"、在整局里的哪一段、时长、里面的事件），正在放的那段标出来；
  整局录像上"保存高光"（POST /recordings/highlights，按设置页现在勾的切，整局留着；已经存过的不能再点，2026-11-21 用户定的）
- 快速剪辑（2026-11-26，highlights.save_edit）：整局录像的播放页上挑几段、排好先后，导出成一个视频（POST /recordings/edit，
  页面用脚本提交、回答 JSON），也是这一局的一个片段（名字"剪辑 1"，排在自动剪的高光后面，不算"存过高光"，不自动删）
录像文件 /recordings/video?v=…（send_file 支持 Range：播放器能拖进度条）、缩略图 /recordings/thumb?v=…
和战绩对上：按时间（.json 里的开始时刻 + 时长），战绩里那一局的结束时刻落在录像里（往后留 MATCH_SLACK）就算同一局。
不改数据库。战绩页有录像的局显示一个小按钮（match_links）
导航上的"录像"：设置里打开了录像、或者已经有录像时才显示（visible）：没打开的玩家看不到这一页（内测中）
设置页的"录像"一栏（_settings_recording.html，模板里调 recording_settings()）：找不到 ffmpeg、也没开着时整栏不显示（0.7.0b 只有测试版
带 ffmpeg；0.7.0 起正式版也带，2026-11-21 用户定的，照旧标"实验"）。开关（默认关，原则 2）；打开以后才显示画质
（分辨率、帧数、画质（四档后面写码率，或者"自定义"选 kbps，2026-11-28）、编码格式，下面估一局多大）、硬盘上限、保存位置。打开时检测一次这台电脑能用哪些显卡硬件编码器
（CHECK_KEY，记在 settings.json；用真的抓屏画面检测，check_encoders），没有 ffmpeg、没有硬件编码器时打不开，开关下面写原因
（N 卡驱动太旧时说要更新到哪一版）、放"重新检测"按钮（/settings/recording/recheck，2026-11-28）。编码格式（H.264 / H.265 / AV1，H.265 2026-12-09 加，AV1 2026-11-26 加回来）只有一种时
不显示那一项；有几种时显卡编不了的那种不能选，Evo 窗口放不了 AV1 / H.265 时（页面脚本问 WebView2）对应格式也不能选。录制模式（整局录像 / 只录高光）、高光包括哪些事件、每种事件前后录几秒
（滑块，2026-11-21 用户要的），一起保存（/settings/recording/highlights）。
改了从下一局开始生效（match_recording 每局开录时才读设置）。保存的结果写在那一项下面（NOTE_KEY），不用页面最上面的提示
（保存完跳回这一栏，最上面看不到）
这个文件不加载识别用的库。规则见 docs/面板.md"录像页"。
"""

import atexit
import ctypes
import json
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from flask import (Blueprint, Response, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file,
                   session, url_for)
from werkzeug.http import http_date, parse_date, parse_etags

import account_store
import app_settings
import data_move
import game_accounts
import highlights
import modes
import obs_control
import obs_engine
import paths
import recorder
import recording_accounts
import recording_move
import recording_waveform
import storage
from panel_common import LEGEND_ICONS, account_view, db_path, match_visible, screen_size, selected_account_id
from paths import DATA_DIR, EXE_DIR, local_absolute

# 写进数据文件夹的 logs/evo.log（evo_app 设好的）。不用 Flask 的 current_app.logger：它只输出到控制台，安装版没有控制台，
# 写了等于没写（2026-11-29：5060 的玩家升到 0.7.5 检测不过，发来的 evo.log 里看不到原因）
log = logging.getLogger("evo")

bp = Blueprint("recordings", __name__)
EVENTS = {  # 事件 → (显示名, 样式)：颜色以外还写着名字（时间轴上悬停、下面的列表），不只靠颜色分
    "knocked": ("倒地", "ev-knocked"),
    "revived": ("被扶起", "ev-revived"),
    "dead": ("成盒", "ev-dead"),
    "respawned": ("被复活", "ev-respawned"),
    "knock": ("击倒", "ev-knock"),
    "assist_knock": ("助攻击倒", "ev-assist-knock"),
    "champion": ("冠军", "ev-champion"),
    "kill": ("击杀", "ev-kill"),
    "assist": ("助攻", "ev-assist"),
}
EVENT_LEAD = 3  # 点事件时从它前几秒开始放：看得到是怎么发生的
GROUP_GAP = 0.024  # 进度条上相隔不到时长的这么多（约一个标记宽：标记 2026-11-21 换成 22 像素的圆形图标）的事件合成一个标记
GROUP_MIN_SECONDS = 1.0  # 再短的录像，相隔这么近的也合成一个
# 合成一个的标记画哪个事件的图标：越靠前越要紧（击杀不会被旁边的击倒、助攻盖住）
MARK_PRIORITY = ("ev-champion", "ev-kill", "ev-dead", "ev-respawned", "ev-knocked", "ev-revived", "ev-knock", "ev-assist-knock",
                 "ev-assist")
MATCH_SLACK = timedelta(minutes=2)  # 战绩里那一局的结束时刻比录像的结尾晚这么多以内，也算同一局（结算画面上才记下）
MODES = modes.LABELS  # 模式的值 → 显示的名字（排位、匹配、外卡、其他；见 modes.py）
DEFAULT_LIMIT_GB = 30  # 和 match_recording.DEFAULT_LIMIT_GB 一样（那个文件加载识别用的库，这里不导入）

# ---- 设置页"录像"一栏 ----
ENABLED_KEY = "recording_enabled"  # 和 match_recording.SETTING 一样
CHECK_KEY = "recording_check"  # {"obs": 内置 OBS 的文件夹, "version": CHECK_VERSION, "encoders": OBS 列出的视频编码器,
# "why": 都不能用时给玩家看的原因, "h264": 挑中的编码器或 None, …（config 里每种编码格式一项）,
# "skipped": 有核显的编码器、因为 OBS 用的不是那块显卡没用时才有（obs_engine.fits）}：打开录像时检测，
# 内置 OBS 换了、检测的做法变了（version）重新检测
CHECK_VERSION = 6  # 2: 2026-11-28 用真的画面检测；3: 2026-11-29 Windows 10 用桌面复制检测；4: 2026-11-30 改成问内置 OBS（obs_engine.probe）；
# 5: 2026-12-03 核显的编码器只给用那块核显的 OBS（反馈版 #102：记着 h264_texture_amf 的要重新检测）；
# 6: 2026-12-09 加了 H.265（检测结果按编码格式各存一项，老结果里没有 hevc，要重新检测）
NOTE_KEY = "recording_note"  # 刚保存的结果 {"where": 哪一项, "text": …, "error": 是不是出错}，显示在那一项下面一次
NO_OBS = "找不到内置的 OBS（Evo 文件夹里的 obs），请重新安装 Evo"
OBS_BUSY = "内置 OBS 正被占用，请稍后再试"
DRIVER_TOO_OLD = "NVIDIA 显卡驱动太旧，请更新至 {} 以上，更新以后请点击重新检测"  # 2026-11-28 用户定的说法
# Windows 10 上录像改用桌面复制（recorder.window_capture_has_border，2026-11-29）：开着录像时写在开关下面（用户写的原文）
WIN10_NOTE = "你当前的系统为 Windows 10，使用游戏窗口录制会导致出现黄色边框，已自动使用桌面复制的录制策略。"
NO_ENCODER = "这台电脑上没有能用的显卡硬件编码器（NVIDIA、AMD、Intel），暂时无法录制"  # 2026-11-29 用户改的说法
SIZE_NAMES = {"native": "原画面", "1080p": "1080p（推荐）", "720p": "720p"}
QUALITY_NAMES = {"best": "很高", "high": "高", "standard": "标准（推荐）", "small": "省空间", recorder.CUSTOM: "自定义"}
CODEC_NAMES = {"h264": "H.264", "hevc": "H.265", "av1": "AV1"}
CODEC_NEEDS = {
    "hevc": "（要 GTX 900、RX 400、Intel 6 代酷睿核显及以后的显卡）",
    "av1": "（要 RTX 40、RX 7000、Intel Arc 及以后的显卡）",
}  # 显卡编不了时写在原因后面
AUDIO_SOURCE_NAMES = {"game": "只录 Apex 的声音", "system": "电脑上所有的声音"}  # 2026-11-21 用户定的两档
SOURCE_NAMES = {"window": "只录 Apex 的窗口", "desktop": "录整个屏幕"}  # 录制画面（说法对齐识别的"截屏方式"）
# 电脑上所有的声音录哪个播放设备（2026-12-02 用户要的）：下面那句是用户改定的说法
DEVICE_HINT = "建议选择和你的游戏、语音软件一样的输出设备"
PLAYBACK_DEVICES = None  # 测试用：换掉列播放设备（默认 obs_engine.playback_devices）
MICROPHONES = None  # 测试用：换掉列麦克风（默认 obs_engine.microphones）
RECORDING_BUSY = None  # 测试用：替换录像活跃检查（默认检查试录与对局录像）
MIC_TEST_SECONDS = 5  # 测试麦克风录几秒（2026-11-21 用户要的，像 Zoom 那样：录一段、按滑块的音量放给自己听）
MIC_TEST_DIR = Path(tempfile.gettempdir())  # 测试录音只放临时文件夹：每次一个新文件（上一段可能还被播放占着，Windows 删不掉），
# 旧的能删就删，面板关掉时再删一遍
MIC_CHECK = None  # 测试用：换掉测试麦克风（默认 obs_engine.MicCheck：启动一次内置 OBS 只录麦克风）
RECORD_TEST_DIR = MIC_TEST_DIR
RECORD_TEST_CLOSE_TIMEOUT = 5.0
FAMILY_NAMES = {"nvenc": "NVIDIA", "amf": "AMD", "qsv": "Intel"}
MATCH_MINUTES = 20  # 估一局多大时按多少分钟算（打满一局约 20 分钟）
LIMIT_RANGE = (1, 10000)  # 硬盘上限能填多少（GB）
START_NAMES = {"drop": "跳伞时", "select": "选传奇时"}  # 从哪里开始录（2026-12-01 用户要的，默认跳伞时；recorder.START_POINTS）
START_DESCS = {"drop": "认出左下角你的传奇时开始录，不录选传奇那一段；认不出时，开局 2 分钟后照样开始录",
               "select": "看到开局画面就开始录，选传奇那一段也录进去"}
# 录哪些模式（2026-12-04 网友 PR #39 加的）下面那一行：认不出模式的局照常录（2026-12-05 维护者定的）
MODES_DESC = "只录勾上的模式；认不出是什么模式的局（比如 Evo 在对局中途才打开）照样录"
MODE_NAMES = {"full": "整局录像", "highlights": "只录高光"}  # 录制模式（2026-11-21 用户定的，默认整局）
STRATEGY_NAMES = {"evo": "Evo", "obs": "OBS"}  # 录制策略（2026-11-29 用户定的）：Evo 自己录 / 用玩家自己的 OBS 录
HIGHLIGHT_NAMES = {"knocked": "自己倒地"}  # 设置页"高光包括"里和事件名不一样的（倒地 → 自己倒地，免得以为是击倒对手）
CLIP_NOTE_KEY = "recording_clip_note"  # 刚点完"保存高光"的结果，显示在播放页"高光片段"下面一次
# 删录像（delete / delete_many / delete_range）只删电脑上的文件：matches、readings、teammates 一行都不动，
# 战绩页照样列出那一局，只是没有"看录像"按钮了。从收藏夹、旧链接点到已经删掉的录像时写这句话。
RECORDING_GONE = "找不到这个录像（可能已经删掉了）。"


def folder():
    """录像文件夹：设置里选的，没选是数据文件夹里的 recordings。"""
    return Path(app_settings.get("recording_dir") or DATA_DIR / "recordings")


_ENTRIES_CACHE_LOCK = threading.Lock()
_ENTRIES_CACHE = {}
_ENCODER_PROBE_LOCK = threading.Lock()
_OBS_DESC_LOCK = threading.Lock()
_OBS_DESC_CACHE = {}
_OBS_DESC_TTL = 15.0
_REAL_OBS_DESCRIBE = obs_control.describe
_REAL_OBS_RUNNING = obs_control.running
_REAL_OBS_FIND_EXE = obs_control.find_exe
_REAL_VIDEOS_FN = None


def _invalidate_entries_cache():
    """清空录像目录索引缓存 供写入口调用"""
    with _ENTRIES_CACHE_LOCK:
        _ENTRIES_CACHE.clear()


def _invalidate_obs_desc_cache():
    """清空 OBS 状态短缓存"""
    with _OBS_DESC_LOCK:
        _OBS_DESC_CACHE.clear()


def has_videos(base):
    """快速判断录像目录内是否存在任意非临时 mp4 文件"""
    base = Path(base)
    if not base.is_dir():
        return False
    root = base.resolve()
    try:
        with os.scandir(base) as top:
            for parent in top:
                if parent.name.startswith(recorder.TEMP_PREFIX):
                    continue
                try:
                    if not parent.is_dir(follow_symlinks=False):
                        continue
                    parent_path = Path(parent.path)
                    if parent_path.resolve() != root / parent.name:
                        continue
                    with os.scandir(parent_path) as sub:
                        for entry in sub:
                            if entry.name.lower().endswith(".mp4") and entry.is_file(follow_symlinks=False):
                                return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def visible():
    """用过录像吗：设置里打开了录像，或者文件夹里已经有录像。没用过时战绩页不扫录像文件夹（match_links）。
    以前导航上的"录像"也看它，2026-12-01 起录像页常驻侧边栏（panel_app.nav_items）。"""
    return bool(app_settings.get("recording_enabled")) or has_videos(folder())


def _videos(base):
    if not base.is_dir():
        return []
    # 按月份分文件夹里的整局录像 + 「highlights」文件夹里的片段（都是一层子文件夹）；_ 开头的临时文件夹不算
    return recorder.video_files(base)


_REAL_VIDEOS_FN = _videos


def _scan_library(base):
    """单次扫描录像目录 收集快照 mp4 文件信息 缩略图时间戳与收藏标记集合"""
    base = Path(base)
    if not base.is_dir():
        return (), [], frozenset()
    root = base.resolve()
    snap = []
    videos = []
    fav_paths = set()
    try:
        with os.scandir(base) as top:
            parents = sorted(top, key=lambda e: e.name)
    except OSError:
        return (), [], frozenset()
    for parent in parents:
        if parent.name.startswith(recorder.TEMP_PREFIX):
            continue
        try:
            if not parent.is_dir(follow_symlinks=False):
                continue
            parent_path = Path(parent.path)
            if parent_path.resolve() != root / parent.name:
                continue
            with os.scandir(parent_path) as sub:
                children = sorted(sub, key=lambda e: e.name)
        except OSError:
            continue
        jpg_mtimes = {}
        mp4s = []
        for entry in children:
            name_low = entry.name.lower()
            if not name_low.endswith((".mp4", ".json", ".favorite", ".jpg")):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            snap.append((parent.name, entry.name, st.st_mtime_ns, st.st_size))
            if name_low.endswith(".mp4"):
                mp4s.append((Path(entry.path), st))
            elif name_low.endswith(".jpg"):
                jpg_mtimes[os.path.normcase(entry.name[:-4])] = st.st_mtime_ns
            elif name_low.endswith(".favorite"):
                fav_paths.add(os.path.normcase(str(Path(entry.path))))
        for video_path, st in mp4s:
            videos.append((video_path, st, jpg_mtimes.get(os.path.normcase(video_path.stem))))
    return tuple(snap), videos, frozenset(fav_paths)


def clock(seconds):
    """4:02、1:02:03。"""
    seconds = max(0, int(seconds or 0))
    h, rest = divmod(seconds, 3600)
    return f"{h}:{rest // 60:02d}:{rest % 60:02d}" if h else f"{rest // 60}:{rest % 60:02d}"


def size_text(n):
    return f"{n / 2 ** 30:.1f} GB" if n >= 2 ** 30 else f"{n / 2 ** 20:.0f} MB"


def when_text(dt):
    if dt.date() == date.today():
        return f"今天 {dt:%H:%M}"
    if dt.date() == date.today() - timedelta(days=1):
        return f"昨天 {dt:%H:%M}"
    return f"{dt:%m-%d %H:%M}"


def _started(video, meta, mtime=None):
    if meta.get("started"):
        try:
            return datetime.fromisoformat(meta["started"])
        except ValueError:
            pass
    try:
        return datetime.strptime(video.stem[:17], "%Y-%m-%d_%H%M%S")
    except ValueError:
        return datetime.fromtimestamp(video.stat().st_mtime if mtime is None else mtime)


def _thumb_url(rid, thumb_mtime):
    base = f"/recordings/thumb?v={quote(rid, safe='/')}"
    return f"{base}&t={thumb_mtime}" if thumb_mtime is not None else base


def _is_observer_meta(meta):
    """判断录像 sidecar 是否为赛事 OB 录像 兼容顶层与 match 嵌套标记"""
    if not isinstance(meta, dict):
        return False
    if meta.get("observer"):
        return True
    match_meta = meta.get("match")
    return isinstance(match_meta, dict) and bool(match_meta.get("observer"))


def _parse_camera_views(raw):
    """规范化赛事 OB 镜头视角区间列表 过滤非法条目并按起始秒排序"""
    if not isinstance(raw, list):
        return []
    views = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        start = entry.get("from")
        end = entry.get("to")
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(start, (int, float)) or isinstance(start, bool):
            continue
        if not isinstance(end, (int, float)) or isinstance(end, bool):
            end = start
        start_f = max(0.0, float(start))
        end_f = max(start_f, float(end))
        views.append({
            "from": round(start_f, 3),
            "to": round(end_f, 3),
            "from_clock": clock(start_f),
            "to_clock": clock(end_f),
            "name": name.strip(),
            "source": str(entry.get("source") or "camera_view"),
        })
    views.sort(key=lambda item: (item["from"], item["to"]))
    return views


def load(video, *, video_stat=None, thumb_mtime=None):
    """一个录像的信息（字典）。"""
    st = video_stat if video_stat is not None else video.stat()
    size = st.st_size
    sidecar_stat = recording_accounts._sidecar_stat(video)
    meta = highlights.read_meta(video)
    if not isinstance(meta, dict):
        meta = {}
    started = _started(video, meta, mtime=st.st_mtime)
    duration = meta.get("duration") or recorder.mp4_duration(video) or 0
    if not isinstance(duration, (int, float)):
        duration = 0
    # sidecar 改坏了按没有处理 不让列表页整体报错
    raw_events = meta.get("events") if isinstance(meta.get("events"), list) else []
    events = []
    for e in sorted((e for e in raw_events if isinstance(e, dict)), key=lambda e: e.get("t") or 0):
        if e.get("kind") in EVENTS and isinstance(e.get("t"), (int, float)):
            label, css = EVENTS[e["kind"]]
            if e["kind"] in ("kill", "assist") and (e.get("count") or 1) > 1:
                label = f"{label} ×{e['count']}"
            count = e.get("count") if isinstance(e.get("count"), int) and e["count"] > 1 else 1
            events.append({"kind": e["kind"], "count": count,
                           "t": e["t"], "clock": clock(e["t"]), "label": label, "css": css,
                           "left": min(100.0, max(0.0, e["t"] / duration * 100)) if duration else 0})
    marks = group_marks(events, duration)
    raw_outages = meta.get("outages") if isinstance(meta.get("outages"), list) else []
    outages = []
    for item in raw_outages:
        if isinstance(item, (list, tuple)) and len(item) == 2 and all(isinstance(x, (int, float)) for x in item):
            a, b = item
            if duration and b > a:
                outages.append({"left": a / duration * 100, "width": max(0.4, (b - a) / duration * 100), "seconds": b - a})
    match_meta = meta.get("match") if isinstance(meta.get("match"), dict) else {}
    is_observer = _is_observer_meta(meta)
    camera_views = _parse_camera_views(meta.get("camera_views")) if is_observer else []
    legend = None if is_observer else match_meta.get("legend")
    # 高光片段 开始时刻和哪一局都按整局算
    hl_raw = meta.get("highlight") if isinstance(meta.get("highlight"), dict) else None
    hl = meta["highlight"] if highlights.is_clip(meta) and hl_raw is not None else None
    span = (hl.get("of_duration") if hl and isinstance(hl.get("of_duration"), (int, float)) else None) or duration
    clip = None
    if hl:
        # from / to / index 不是数（改坏的 .json）当没有：groups() 排序、clock() 都不再抛错
        start, stop = highlights._sort_number(hl.get("from")), highlights._sort_number(hl.get("to"))
        edit = hl.get("kind") == highlights.EDIT_KIND  # 快速剪辑（2026-11-26）：几段接起来的，"整局的 3 段"
        pieces = hl.get("pieces") if edit and isinstance(hl.get("pieces"), list) else []
        clip = {"name": spaced(hl.get("name") or "高光"), "index": highlights._sort_number(hl.get("index")), "from": start,
                "edit": edit,
                "range": f"{len(pieces)} 段" if edit else f"{clock(start)}–{clock(stop)}",
                "kinds": list(dict.fromkeys(e["css"] for e in events))}
    full = recorder.group_path(video, meta)
    fn_group, fn_kind = recorder.filename_group(video)
    edit_meta = bool(hl_raw and hl_raw.get("kind") == recorder.KEEP_KIND)
    is_edit = edit_meta or (full == video and fn_kind == recorder.EDIT_NAME)
    protect_group = full if full != video else fn_group
    group = f"{full.parent.name}/{full.stem}"
    rid = f"{video.parent.name}/{video.stem}"
    first_frame = meta.get("first_frame") if isinstance(meta.get("first_frame"), (int, float)) else 0
    return {
        "id": rid, "path": video, "started": started,
        "end": started + timedelta(seconds=first_frame + span),
        "when": when_text(started), "duration": duration, "clock": clock(duration),
        "size": size, "size_text": size_text(size),
        "legend": legend, "title": "赛事 OB" if is_observer else (legend or "录像"), "unfinished": "_未完成" in video.stem,
        "observer": is_observer, "camera_views": camera_views,
        "black": bool(meta.get("black")),  # 录完抽帧看出整段全黑（obs_control.ObsRecording.finish）
        "embedded": bool(isinstance(meta.get("obs"), dict) and meta["obs"].get("embedded")),  # 内置 OBS 录的（黑屏时说的话不一样）
        "events": events, "marks": marks, "outages": outages, "match": None,
        "sidecar_account": None if is_observer else recording_accounts.extract_sidecar_account(meta), "match_account": None,
        "sidecar_stat": sidecar_stat, "full_path": full,
        "protect_group": protect_group, "is_edit": is_edit,
        "thumb_mtime": thumb_mtime, "thumb_url": _thumb_url(rid, thumb_mtime),
        "clip": clip, "group": group,
    }


def spaced(name):
    """"击杀1" → "击杀 1"（汉字和数字之间空一格，和面板别处一样）。"""
    return re.sub(r"(\D)(\d)", r"\1 \2", name)


def groups(items):
    """列表页一局一张卡片：整局录像和它的高光片段归成一组。每组是领头的那个（有整局是整局，没有是第一段）加上
    "clips"（片段，按在整局里的先后）、"only_clips"（整局删了）、"group_size"（整局和片段一共多大）。"""
    by = {}
    for r in items:
        g = by.setdefault(r["group"], {"full": None, "clips": []})
        if r["clip"]:
            g["clips"].append(r)
        else:
            g["full"] = r
    out = []
    for g in by.values():
        clips = sorted(g["clips"], key=lambda r: (r["clip"]["edit"], r["clip"]["index"] if r["clip"]["edit"] else r["clip"]["from"]))
        lead = g["full"] or clips[0]
        card = {**lead, "clips": clips, "only_clips": g["full"] is None,
                "group_size": sum(r["size"] for r in clips) + (g["full"]["size"] if g["full"] else 0),
                "edit_count": sum(1 for r in clips if r["clip"]["edit"])}
        card["group_size_text"] = size_text(card["group_size"])
        if card["only_clips"]:  # 只有高光：时长写几段加起来的
            card["clock"] = clock(sum(r["duration"] for r in clips))
        out.append(card)
    return sorted(out, key=lambda r: r["started"], reverse=True)


def group_marks(events, duration):
    """时间轴上的标记：events（按时间排好）里挨得很近的（和组内第一个相隔不到 GROUP_GAP 的时长、至少 GROUP_MIN_SECONDS 秒）
    合成一个。每个标记 {"t": 第一个的时刻, "left": 位置, "events": [...], "css": 画哪个事件（MARK_PRIORITY 里最靠前的），
    "label": 悬停写的}。"""
    gap = max(GROUP_MIN_SECONDS, (duration or 0) * GROUP_GAP)
    groups = []
    for e in events:
        if groups and e["t"] - groups[-1][0]["t"] <= gap:  # 按组首锚点判距 避免相邻事件链式滚雪球并保持单图标防重叠
            groups[-1].append(e)
        else:
            groups.append([e])
    def rank(e):
        return MARK_PRIORITY.index(e["css"]) if e["css"] in MARK_PRIORITY else len(MARK_PRIORITY)

    return [{"t": g[0]["t"], "left": g[0]["left"], "events": g, "css": min(g, key=rank)["css"],
             "label": f"{g[0]['label']} {g[0]['clock']}" if len(g) == 1 else " · ".join(f"{e['clock']} {e['label']}" for e in g)}
            for g in groups]


def _entries_with_favorites():
    """带目录快照内存缓存读取录像条目与收藏标记集合 锁内仅做纯内存读写"""
    base = folder()
    if _videos is not _REAL_VIDEOS_FN:
        videos = _videos(base)
        recorder.hide_sidecars(videos)
        items = []
        for video in videos:
            try:
                items.append(load(video))
            except FileNotFoundError:
                continue
        items.sort(key=lambda r: r["started"], reverse=True)
        favs = frozenset(
            os.path.normcase(str(v.with_suffix(".favorite")))
            for v in videos
            if v.with_suffix(".favorite").exists()
        )
        return items, favs

    resolved_key = os.path.normcase(str(base.resolve())) if base.exists() else os.path.normcase(str(base))
    today = date.today()
    snapshot, video_entries, fav_paths = _scan_library(base)
    with _ENTRIES_CACHE_LOCK:
        cached = _ENTRIES_CACHE.get(resolved_key)
        if cached is not None and cached[0] == snapshot and cached[1] == today:
            return [dict(item) for item in cached[2]], cached[3]

    # 快照变化后在锁外补藏旧旁车并重读元数据
    recorder.hide_sidecars([v for v, _, _ in video_entries])
    items = []
    for video_path, st, thumb_mtime in video_entries:
        try:
            items.append(load(video_path, video_stat=st, thumb_mtime=thumb_mtime))
        except FileNotFoundError:
            continue
    items.sort(key=lambda r: r["started"], reverse=True)
    frozen = tuple(dict(item) for item in items)
    with _ENTRIES_CACHE_LOCK:
        _ENTRIES_CACHE[resolved_key] = (snapshot, today, frozen, fav_paths)
    return items, fav_paths


def entries():
    """全部录像，从新到旧。以前录的旁边还没隐藏的 .json、.jpg 顺便藏起来（反馈版 #12，2026-12-01 用户定的）。"""
    items, _ = _entries_with_favorites()
    return items


def _db():
    if "db" not in g:
        g.db = storage.connect(account_store.active_db(current_app.config["DB"]))  # panel_app 在请求结束时关掉
    return g.db


def attach_matches(items):
    """给每个录像找战绩里的那一局（结束时刻落在录像里，往后留 MATCH_SLACK），找到的放进 item["match"]。"""
    if not items:
        return items
    personal = [r for r in items if not r.get("observer")]
    if not personal:
        return items
    lo = min(r["started"] for r in personal)
    hi = max(r["end"] for r in personal) + MATCH_SLACK
    rows = _db().execute(
        "SELECT match_id, placement, kills, damage, mode, map, legend, edited, ended_at, account_id, player_name FROM matches "
        "WHERE ended_at BETWEEN ? AND ? ORDER BY ended_at",
        (f"{lo:%Y-%m-%d %H:%M:%S}", f"{hi:%Y-%m-%d %H:%M:%S}")).fetchall()
    ended_at = [(datetime.strptime(m["ended_at"], "%Y-%m-%d %H:%M:%S"), m) for m in rows]  # 点一次星标也要找一遍，别每个录像都重新换算
    for r in personal:
        best = None
        for ended, m in ended_at:
            if r["started"] <= ended <= r["end"] + MATCH_SLACK:
                gap = abs((ended - r["end"]).total_seconds())
                if best is None or gap < best[0]:
                    best = (gap, m)
        if best:
            m = best[1]
            r["match"] = {"id": m["match_id"], "placement": m["placement"], "kills": m["kills"],
                          "damage": m["damage"], "mode": MODES.get(m["mode"]), "map": m["map"]}
            r["match_account"] = {"account_id": m["account_id"], "player_name": m["player_name"]}
            # 录像旁边记的是录的时候认出的传奇；玩家在战绩页改过传奇（认错了、没认出）时以改后的为准
            hand_fixed = "legend" in (m["edited"] or "").split(",")
            r["legend"] = m["legend"] if hand_fixed else (r["legend"] or m["legend"])
            r["title"] = r["legend"] or "录像"
    return items


def _is_isolated_db():
    return recording_accounts.is_isolated_db(db_path())


def _match_recordings():
    """战绩页的播放和收藏选同一份录像：优先整局，只有高光时选第一段。只找现在看的游戏账号的录像。"""
    if not visible():
        return {}
    view = account_view()
    resolver = recording_accounts.cached_resolver(
        _db(), view["accounts"], db_name=db_path().name, isolated=_is_isolated_db()
    )
    target_id = view.get("account_id")
    links = {}
    for r in attach_matches(entries()):
        if not r["match"]:
            continue
        acct_id, foreign = resolver.resolve_item(r)
        if foreign or (target_id is not None and acct_id != target_id):
            continue
        rank = (1, r["clip"]["from"]) if r["clip"] else (0, 0)
        if r["match"]["id"] not in links or rank < links[r["match"]["id"]][0]:
            links[r["match"]["id"]] = (rank, r)
    return {mid: item for mid, (_, item) in links.items()}


def match_links(rows):
    """战绩页：{战绩编号: 录像的 id}（有录像的局）。"""
    videos = _match_recordings()
    return {row["match_id"]: videos[row["match_id"]]["id"] for row in rows if row["match_id"] in videos}


def _inside(rid):
    """网址里的录像 id（文件夹/文件名：年-月，或「highlights」）→ 录像文件夹里那个 MP4 的路径（文件可能不存在）；
    指到录像文件夹以外、分段文件夹里的返回 None。"""
    if not rid or "\\" in rid or rid.count("/") != 1:
        return None
    base = folder().resolve()
    video = (base / f"{rid}.mp4").resolve()
    if video.parent.parent != base or video.parent.name.startswith(recorder.TEMP_PREFIX):
        return None
    return video


def resolve(rid):
    """网址里的录像 id（年-月/文件名）→ MP4 的路径；不在录像文件夹里、不存在都返回 None（不让网址指到别的文件）。"""
    video = _inside(rid)
    return video if video is not None and video.is_file() else None


def group_files(group):
    """列表上一张卡片（一局；id 是整局录像的 id，整局删了也照样是它）的全部录像：整局（还在的话）和它的高光片段、快速剪辑。
    接受卡片 id 或调用方已校验的整局路径。"""
    full = group if isinstance(group, Path) else _inside(group)
    if full is None:
        return []
    return ([full] if full.is_file() else []) + highlights.existing(full)


def _badge(placement):
    if placement is None:
        return "p-none"
    return "p1" if placement == 1 else "p2" if placement <= 3 else "p3" if placement <= 10 else "p4"


def _event_summary(events):
    kills = sum(e.get("count", 1) for e in events if e.get("kind") == "kill")
    knocks = sum(e.get("count", 1) for e in events if e.get("kind") == "knock")
    champion = any(e.get("kind") == "champion" for e in events)
    return {"total": len(events), "kills": kills, "knocks": knocks, "champion": champion}


def _decorate(r):
    """模板要用的几项：传奇小头像、名次徽章、副标题、事件摘要计数。"""
    m = r["match"]
    r["legend_icon"] = LEGEND_ICONS.get(r["legend"])
    r["badge"] = _badge(m["placement"]) if m else None
    r["subtitle"] = " · ".join(x for x in ((m or {}).get("mode"), (m or {}).get("map"), r["when"]) if x)
    r["event_summary"] = _event_summary(r["events"])
    return r


# ---------- 列表页的筛选（反馈版 #87、#209、#224、#228） ----------
# 全在服务端做：条件就是网址参数，刷新、分享链接都还在。选项从现有的录像里去重，不硬编码
QUICK_DAYS = (7, 30)  # "最近 7 天 / 30 天"快捷（从今天算起的自然日，含今天）
FILTER_KINDS = (("", "全部"), ("clips", "有高光"), ("edits", "有剪辑"), ("full", "没剪过的整局"))
# 名次、击杀、伤害区间（PR #120）：(对上的战绩里的哪一项, 下限的网址参数, 上限的网址参数, 能填的最小, 最大)
RANGE_FIELDS = (("placement", "pmin", "pmax", 1, 60), ("kills", "kmin", "kmax", 0, 999), ("damage", "dmin", "dmax", 0, 999999))
# 列表的筛选条件都有哪些网址参数：进播放页、在播放页里点来点去都带着，回列表还是同样的筛选（list_args）
LIST_KEYS = ("favorites", "unowned", "type", "legend", "mode", "map", "from", "to", "days", "pmin", "pmax", "kmin", "kmax", "dmin", "dmax")


def is_favorite(card):
    """这一局收藏了没有：PR #84（已合进 beta）收藏的是**整局录像旁边的 `.favorite` 文件**，
    `load()` 的结果里没有 favorite 这一项，所以问 recorder（`is_favorite(_full_path(card))`；
    只有高光、整局已经删了的，看的就是那个整局路径）。
    读不到（OSError）时当作收藏的：按日期清理时宁可不删。"""
    try:
        return recorder.is_favorite(_full_path(card))
    except OSError:
        return True


def parse_day(value):
    """表单、网址里的一个日期（年-月-日）；空着、认不出的返回 None。"""
    try:
        return datetime.strptime(str(value or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_bound(value, low, high):
    """区间框里填的一个数（名次、击杀、伤害）：只认非负整数，超出 low…high 的按 low / high 算；空着、认不出的返回 None（不限）。"""
    text = str(value or "").strip()
    if not re.fullmatch(r"[0-9]{1,9}", text):
        return None
    return max(low, min(high, int(text)))


def read_filters():
    """现在的筛选条件（网址参数）：type（clips / edits / full，空 = 全部）、legend、mode、map（显示的名字）、
    from / to（日期，含当天）、days（最近几天，给了就把 from / to 换成那一天到今天的）；
    placement / kills / damage（PR #120）：(下限, 上限)，网址参数 pmin / pmax、kmin / kmax、dmin / dmax，
    没填的一头是 None，下限比上限大时对调。空着的、认不出的当没选。"""
    kind = request.args.get("type") or ""
    cond = {"type": kind if kind in dict(FILTER_KINDS) else "",
            "legend": (request.args.get("legend") or "").strip(), "mode": (request.args.get("mode") or "").strip(),
            "map": (request.args.get("map") or "").strip(),
            "from": parse_day(request.args.get("from")), "to": parse_day(request.args.get("to")), "days": None}
    days = request.args.get("days", type=int)
    if days in QUICK_DAYS:
        cond["days"] = days
        cond["from"] = date.today() - timedelta(days=days - 1)
        cond["to"] = date.today()
    for field, low_key, high_key, low, high in RANGE_FIELDS:
        a, b = parse_bound(request.args.get(low_key), low, high), parse_bound(request.args.get(high_key), low, high)
        cond[field] = (b, a) if a is not None and b is not None and a > b else (a, b)
    return cond


def filtering(cond):
    """有没有选筛选条件（不算"只看收藏"）：有才出"删除筛选结果…"。"""
    return any(cond[key] for key in ("type", "legend", "mode", "map", "from", "to")) or any(
        cond[field] != (None, None) for field, *_ in RANGE_FIELDS)


def filter_href(changes):
    """在现在的筛选条件上改几项（值是 None / 空 = 去掉这一项）：类型、快捷日期这些链接用。"""
    args = request.args.to_dict()
    for key, value in changes.items():
        if value in (None, ""):
            args.pop(key, None)
        else:
            args[key] = value
    return url_for("recordings.page", **args)


def match_of(card):
    """这张卡片对上的战绩：整局的，没有就取第一个对上战绩的片段（模式和地图写在这上面）。"""
    return card["match"] or next((c["match"] for c in card["clips"] if c["match"]), None)


def card_matches(card, cond):
    """这张卡片符不符合筛选条件：类型、日期、传奇、模式、地图、名次 / 击杀 / 伤害区间，几个条件叠加（都要满足）。
    区间看对上的战绩（match_of）：填了某一项的区间时，没对上战绩、或者那一项读不出（None）的局不算符合（原则 4：不当 0 算）。"""
    if cond["type"] == "clips" and not any(not c["clip"]["edit"] for c in card["clips"]):
        return False
    if cond["type"] == "edits" and not card["edit_count"]:
        return False
    if cond["type"] == "full" and (card["only_clips"] or card["clips"]):  # 整局还在、也没剪过
        return False
    day = card["started"].date()
    if (cond["from"] and day < cond["from"]) or (cond["to"] and day > cond["to"]):
        return False
    if cond["legend"] and card["legend"] != cond["legend"]:
        return False
    match = match_of(card) or {}
    for field, *_ in RANGE_FIELDS:
        low, high = cond[field]
        value = match.get(field)
        if (low is not None or high is not None) and (
                value is None or (low is not None and value < low) or (high is not None and value > high)):
            return False
    return (not cond["mode"] or match.get("mode") == cond["mode"]) and (not cond["map"] or match.get("map") == cond["map"])


def filter_options(cards, cond):
    """筛选下拉里能选的：从现有的录像里去重，按从新到旧第一次出现的先后。模式按 modes.py 里的顺序。
    现在还选着的值即使已经没有录像了也留着（删完最后一局，下拉里照样显示"恶灵"，不会跳回"全部传奇"）。"""
    def unique(values):
        return list(dict.fromkeys(v for v in values if v))

    modes_found = unique((match_of(c) or {}).get("mode") for c in cards)
    legends = unique(c["legend"] for c in cards)
    maps = unique((match_of(c) or {}).get("map") for c in cards)
    modes = [name for name in MODES.values() if name in modes_found]
    for value, options in ((cond["legend"], legends), (cond["mode"], modes), (cond["map"], maps)):
        if value and value not in options:
            options.append(value)
    return {"legends": legends, "modes": modes, "maps": maps}


def _account_scope_cards(cards, *, only_unowned=False, view=None, path_stamp=None, cache_epoch=None):
    view = view if view is not None else account_view()
    cur_db = db_path()
    return recording_accounts.filter_cards_for_view(
        cards, view, db_name=cur_db.name, only_unowned=only_unowned, isolated=_is_isolated_db(),
        conn=_db(), path_stamp=path_stamp, cache_epoch=cache_epoch,
        db_file=cur_db if path_stamp is not None else None,
    )


def _single_match_account(video, meta):
    """按单个录像起止时间窗查匹配战绩 避免缩略图和视频流扫描整目录"""
    meta = meta if isinstance(meta, dict) else {}
    if _is_observer_meta(meta):
        return None
    started = _started(video, meta)
    duration = meta.get("duration") if isinstance(meta.get("duration"), (int, float)) else None
    if duration is None:
        duration = recorder.mp4_duration(video) or 0
    hl = meta.get("highlight") if highlights.is_clip(meta) and isinstance(meta.get("highlight"), dict) else None
    span = (hl.get("of_duration") if hl and isinstance(hl.get("of_duration"), (int, float)) else None) or duration
    first_frame = meta.get("first_frame") if isinstance(meta.get("first_frame"), (int, float)) else 0
    end = started + timedelta(seconds=first_frame + span)
    rows = _db().execute(
        "SELECT account_id, player_name, ended_at FROM matches WHERE ended_at BETWEEN ? AND ? ORDER BY ended_at",
        (f"{started:%Y-%m-%d %H:%M:%S}", f"{end + MATCH_SLACK:%Y-%m-%d %H:%M:%S}"),
    ).fetchall()
    best = None
    for m in rows:
        ended = datetime.strptime(m["ended_at"], "%Y-%m-%d %H:%M:%S")
        if started <= ended <= end + MATCH_SLACK:
            gap = abs((ended - end).total_seconds())
            if best is None or gap < best[0]:
                best = (gap, m)
    if best is None:
        return None
    m = best[1]
    return {"account_id": m["account_id"], "player_name": m["player_name"]}


def _fast_account_context():
    """缩略图与视频流高频路由优先零连库复用文件指纹缓存，未命中时再回退开库。"""
    cur_db = db_path()
    iso = _is_isolated_db()
    if "db" not in g and "account_view" not in g:
        stamp, cached_accounts = game_accounts.cached_accounts_for_path(cur_db)
        if cached_accounts is not None:
            target_id = selected_account_id(cached_accounts, cur_db.name)
            resolver = recording_accounts.cached_resolver_for_stamp(
                stamp, cached_accounts, db_name=cur_db.name, isolated=iso
            )
            return stamp, resolver, target_id, iso
    view = account_view()
    conn = _db()
    stamp = game_accounts.path_change_stamp(cur_db)
    resolver = recording_accounts.cached_resolver(conn, view["accounts"], db_name=cur_db.name, isolated=iso)
    return stamp, resolver, view.get("account_id"), iso


def _video_visible_fast(path):
    """单文件快速权限复核 供缩略图与视频流高频路由使用 未归属非外部录像放行便于 unowned 查看"""
    if path is None:
        return False
    stamp, resolver, target_id, iso = _fast_account_context()
    acct_id, foreign = recording_accounts.cached_video_owner(
        stamp, path, resolver, match_lookup=_single_match_account, isolated=iso
    )
    if foreign:
        return False
    if acct_id is None:
        return True
    return target_id is None or acct_id == target_id


def _recording_visible(path):
    """按当前账号视图复核整组录像是否可见 未归属非外部录像允许在 unowned 视图下观看和删除"""
    if path is None:
        return False
    target = Path(path)
    try:
        full = recorder.group_path(target, highlights.read_meta(target)) if target.is_file() else target
    except Exception:  # noqa: BLE001 sidecar 损坏时按 target 本身找组
        full = target
    files = group_files(full) or group_files(target)
    if not files:
        return False
    try:
        items = [load(f) for f in files]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
    cards = groups(attach_matches(items))
    if not cards:
        return False
    view = account_view()
    resolver = recording_accounts.cached_resolver(
        _db(), view["accounts"], db_name=db_path().name, isolated=_is_isolated_db()
    )
    acct_id, foreign = resolver.resolve_card(cards[0])
    if foreign:
        return False
    if acct_id is None:
        return True
    target_id = view.get("account_id")
    return target_id is None or acct_id == target_id


@bp.route("/recordings")
def page():
    """列表：先按 beta（PR #84）的收藏筛选（`?favorites=1`），再按我们自己的筛选条件（type / from / to / days /
    legend / mode / map）过一遍，两个筛选叠加。收藏状态从整局录像旁边的 `.favorite` 读（`recorder.is_favorite`）：
    读不到的那局不出星标、也不算进“只看收藏”，红字说一声。
    “筛出 N 个 / 共 M 个”里的 M 是收藏筛选之后的卡片数（换类型、日期时 M 不变，N 变）。
    列表头的“全部 / 只看收藏”带着现在的筛选条件（`all_href` / `fav_href`），筛选表单带着 favorites=1 的隐藏项；
    会回到列表的表单带着这一页的网址（`list_url`），删除、星标以后回来还是同样的筛选（2026-12-08 审 PR #103）。"""
    view = account_view()
    pre_epoch = recording_accounts.video_cache_epoch()
    pre_stamp = game_accounts.path_change_stamp(db_path())
    raw_items, fav_paths = _entries_with_favorites()
    items = attach_matches(raw_items)
    cond = read_filters()
    favorites_only = _favorites_filter() is not None
    only_unowned = bool(view["accounts"]) and request.args.get("unowned") == "1"
    raw_cards, unreadable = _cards(items)
    cards, unowned_count, _ = _account_scope_cards(
        raw_cards, only_unowned=only_unowned, view=view, path_stamp=pre_stamp, cache_epoch=pre_epoch
    )
    # 在只看收藏里取消后，刚操作的录像已经不在筛选结果里。
    changed = session.pop("recording_favorite", None)
    shortcut = None
    if changed:
        card = next((c for c in cards if c["group"] == changed["group"]), None)
        if card and card["match"] and card["favorite"] == changed["enabled"]:
            row = storage.get_match(_db(), card["match"]["id"])
            if match_visible(row) and bool(row["favorite"]) != card["favorite"]:
                shortcut = {**changed, "match_id": row["match_id"]}
    if favorites_only:
        cards = [c for c in cards if c["favorite"]]
    if unreadable:
        flash("部分录像的收藏状态读不到，请重试。", "error")
    shown = [_decorate(c) for c in cards if card_matches(c, cond)]
    total = sum(r["size"] for r in items)
    limit = limit_gb()
    default_claim = view["current"] or (view["accounts"][0] if view["accounts"] else None)
    return render_template("recordings.html", items=shown, all_count=len(cards), any_cards=bool(cards), filters=cond,
                           shortcut=shortcut,
                           # 导出 JSON（PR #120）：导出的就是这一页筛出来的，网址参数原样带过去
                           export_href=url_for("recordings.export_json", **request.args.to_dict()),
                           purge=_purge_plan(shown) if filtering(cond) else None,
                           kinds=[(key, name, filter_href({"type": key}), key == cond["type"])
                                  for key, name in FILTER_KINDS],
                           quick=[(f"{d} 天", filter_href({"days": d, "from": None, "to": None})) for d in QUICK_DAYS],
                           clear_href=url_for("recordings.page", favorites=_favorites_filter(),
                                              unowned="1" if only_unowned else None),
                           # 列表头的"全部 / 只看收藏"带着现在的筛选条件（反过来筛选表单带着 favorites=1）：
                           # 两边换来换去不丢条件（2026-12-08 审 PR #103，docs/面板.md 写的"URL 上一起带着"）
                           all_href=filter_href({"favorites": None}), fav_href=filter_href({"favorites": "1"}),
                           unowned_count=unowned_count, only_unowned=only_unowned,
                           unowned_href=filter_href({"unowned": "1", "favorites": None}),
                           owned_href=filter_href({"unowned": None}),
                           default_claim_id=default_claim["id"] if default_claim else None,
                           # 会回到列表的表单都带这一页的网址（list_back 只认 /recordings 开头）
                           list_url=request.full_path.rstrip("?"),
                           choices=filter_options(cards, cond), total=size_text(total), limit=f"{limit:g} GB",
                           enabled=bool(app_settings.get("recording_enabled")),
                           favorites_only=favorites_only, has_recordings=bool(items), list_args=list_args(),
                           **_protected_space_from_items(items, fav_paths, limit, one_match_bytes()))


@bp.post("/recordings/claim-unowned")
def claim_unowned():
    view = account_view()
    target = next((a for a in view["accounts"] if str(a["id"]) == request.form.get("account", "")), None)
    if target is None:
        flash("请选择要认领到的游戏账号。", "error")
        return redirect(list_back())
    cur_db_name = db_path().name
    iso = _is_isolated_db()
    _, _, unowned_ids = recording_accounts.filter_cards_for_view(
        groups(attach_matches(entries())), view, db_name=cur_db_name, isolated=iso, conn=_db()
    )
    if "g" in request.form:
        picked = request.form.get("g", "").strip()
        targets = [picked] if picked and picked in unowned_ids else []
    else:
        targets = unowned_ids
    skipped = []
    busy = []
    try:
        moved = recording_accounts.claim_groups(
            targets, target, folder=folder(), db_name=cur_db_name, resolve_group_files=group_files,
            resolver=recording_accounts.cached_resolver(_db(), view["accounts"], db_name=cur_db_name, isolated=iso),
            skipped_out=skipped, busy_out=busy,
        )
    except OSError as err:
        log.warning("录像：认领未归属录像失败：%s", err)
        flash("认领未归属录像失败：录像目录可能正忙或无写入权限，请稍后重试。", "error")
        return redirect(list_back())
    if moved:
        _invalidate_entries_cache()
        notes = []
        if busy:
            notes.append(f"{len(busy)} 局正被其他程序占用，已跳过未改写")
        if skipped:
            notes.append(f"{len(skipped)} 局信息文件损坏，已跳过未改写")
        extra = f"（另有{'，'.join(notes)}）" if notes else ""
        flash(f"已将 {moved} 局未归属录像认领到 {target['display_name']}{extra}。", "ok")
    elif busy and skipped:
        flash(f"有 {len(busy)} 局录像的信息文件正被其他程序占用、{len(skipped)} 局已损坏，均已跳过，请稍后重试。", "error")
    elif busy:
        flash(f"有 {len(busy)} 局录像的信息文件正被其他程序占用或暂时无法读取，已跳过，请稍后重试。", "error")
    elif skipped:
        flash(f"有 {len(skipped)} 局录像的信息文件已损坏，为防止丢失原数据已跳过。", "error")
    else:
        flash("没有待认领的未归属录像。", "info")
    return redirect(list_back())


def _cards(items, favorites_only=False):
    """列表的卡片（一局一张，groups），带上收藏状态（"favorite"：整局旁边的 `.favorite`，读不到是 None）；
    favorites_only 时只留收藏的。返回（卡片, 有没有读不到收藏状态的）。列表和导出 JSON 都用这个。"""
    cards, unreadable = [], False
    for card in groups(items):
        try:
            card["favorite"] = recorder.is_favorite(_full_path(card))
        except OSError:
            card["favorite"] = None
            unreadable = True
        if card["favorite"] or not favorites_only:
            cards.append(card)
    return cards, unreadable


def _purge_plan(cards):
    """"删除筛选结果…"（PR #120）的确认框要的：筛出来的这些里会删的几局（id）、一共多大、包括几段高光，和不删的那句
    （aside，"收藏的 2 局、快速剪辑 1 个（60 MB）不删。"）。**收藏的、快速剪辑不删**，和按日期清理一个规矩、一样的判断
    （收藏看卡片的 favorite，读不到的也不删；快速剪辑看 `_range_plan` → `recorder.kept`）。一局也删不了时是 None（不出按钮）。"""
    ids, size, clips, favorites, cuts = [], 0, 0, 0, []
    for card in cards:
        if card["favorite"] is not False:
            favorites += 1
            continue
        drop, keep = _range_plan(card)
        cuts += keep
        if drop:
            ids.append(card["group"])
            size += sum(bytes_ for _, bytes_ in drop)
            clips += sum(1 for video, _ in drop if video != _full_path(card))
    if not ids:
        return None
    return {"ids": ids, "count": len(ids), "size": size_text(size), "clips": clips, "aside": _range_aside(favorites, cuts)}


def _event_nodes(events):
    """导出 JSON 里一个视频的事件节点（PR #120）：类型、中文名、在视频里第几秒、时:分:秒、一下子几个。"""
    return [{"kind": e["kind"], "label": EVENTS[e["kind"]][0], "t": round(float(e["t"]), 3), "clock": e["clock"],
             "count": e.get("count") or 1} for e in events if e.get("kind") in EVENTS]


def build_export_payload(cards, cond, favorites_only, picked=False, now=None):
    """导出 JSON 的内容（PR #120）：每一局的整局录像、对上的战绩、事件节点，和它的高光片段、快速剪辑（各自的事件节点）。
    filters 写的是导出时的筛选条件；picked 是在"批量删除"的多选里勾了几局导出的。
    **不写本机路径**：完整路径带着 Windows 用户名，玩家把文件发出去就带出去了（审 #120 时用户定的）；file 是录像文件夹里的
    相对位置（"2026-12/….mp4"、"highlights/….mp4"）。只剩高光的局（整局删了）整局那几项（id、file、duration、size）是 null，
    不指到第一段高光上，高光都在 clips 里。"""
    recordings = []
    for c in cards:
        whole = not c["only_clips"]
        clips = [{"id": cl["id"], "file": f"{cl['id']}.mp4",
                  "name": cl["clip"]["name"], "edit": bool(cl["clip"]["edit"]), "from": cl["clip"]["from"],
                  "duration": round(float(cl["duration"]), 3), "duration_clock": cl["clock"], "size": cl["size"],
                  "nodes": _event_nodes(cl["events"])} for cl in c["clips"]]
        recordings.append({
            "id": c["id"] if whole else None, "group": c["group"], "file": f"{c['id']}.mp4" if whole else None,
            "started_at": c["started"].isoformat(timespec="seconds"),
            "duration": round(float(c["duration"]), 3) if whole else None, "duration_clock": c["clock"] if whole else None,
            "size": c["size"] if whole else None, "group_size": c["group_size"], "legend": c["legend"],
            "favorite": c.get("favorite"), "only_clips": not whole, "unfinished": bool(c["unfinished"]),
            "black": bool(c["black"]), "match": c["match"],
            "nodes": _event_nodes(c["events"]) if whole else [], "clips": clips})

    def bounds(field):
        return {"min": cond[field][0], "max": cond[field][1]}
    return {
        "version": 1,
        "exported_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "picked": picked,
        "filters": {"favorites": favorites_only, "type": cond["type"] or None, "legend": cond["legend"] or None,
                    "mode": cond["mode"] or None, "map": cond["map"] or None,
                    "from": cond["from"].isoformat() if cond["from"] else None,
                    "to": cond["to"].isoformat() if cond["to"] else None,
                    "placement": bounds("placement"), "kills": bounds("kills"), "damage": bounds("damage")},
        "count": len(recordings),
        "recordings": recordings,
    }


@bp.route("/recordings/export")
def export_json():
    """列表页的"导出 JSON"（PR #120）：把这一页筛出来的录像（网址参数和列表一样：筛选条件、favorites），或者多选里勾的几局
    （g，可以好几个；给了 g 就只看 g），连同每个视频的事件节点导出成一个 JSON 文件（另存为）。只读，不改任何东西，
    和战绩页的"导出 CSV"（/export.csv）一样是个链接。"""
    items = attach_matches(entries())
    cond = read_filters()
    favorites_only = _favorites_filter() is not None
    only_unowned = bool(account_view()["accounts"]) and request.args.get("unowned") == "1"
    picked = list(dict.fromkeys(request.args.getlist("g")))
    if picked:
        scoped, _, _ = _account_scope_cards(_cards(items)[0], only_unowned=only_unowned)
        by_group = {c["group"]: c for c in scoped}
        chosen = [by_group[gid] for gid in picked if gid in by_group]
    else:
        scoped, _, _ = _account_scope_cards(_cards(items, favorites_only)[0], only_unowned=only_unowned)
        chosen = [c for c in scoped if card_matches(c, cond)]
    if not chosen:
        flash("没有可导出的录像。", "error")
        return redirect(filter_href({"g": None}))
    body = json.dumps(build_export_payload(chosen, cond, favorites_only, picked=bool(picked)), ensure_ascii=False, indent=2)
    name = f"evo-recordings-{datetime.now():%Y%m%d-%H%M%S}.json"
    return Response(body, mimetype="application/json; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


def _protected_space_from_items(items, fav_paths, limit, match):
    """基于缓存条目与扫描收藏集合统计保护空间 避免重复读取 json 与 stat"""
    favorite = protected = 0
    for r in items:
        v = r["path"]
        g = r.get("protect_group") or v
        is_fav = (
            os.path.normcase(str(v.with_suffix(".favorite"))) in fav_paths
            or (g != v and os.path.normcase(str(g.with_suffix(".favorite"))) in fav_paths)
        )
        if not (is_fav or r.get("is_edit")):
            continue
        protected += r["size"]
        if is_fav:
            favorite += r["size"]
    cap = limit * 2 ** 30
    return {"favorite_used": size_text(favorite), "protected_used": size_text(protected), "match_size": size_text(match),
            "protected_at_limit": protected > 0 and protected + match >= cap, "protected_over": protected >= cap}


def _favorites_filter():
    return "1" if request.values.get("favorites") == "1" else None


def list_args():
    """列表的筛选条件（LIST_KEYS，网址参数或表单里的，原样带着）：从列表点进播放页、在播放页里换片段、看整局、保存高光、
    快速剪辑、删除，都带着，点"‹ 录像"回去还是同样的筛选（审 PR #120 时加的：原来只带"只看收藏"，类型、区间这些
    回去就没了）。值认不认得由列表页的 read_filters() 管，这里不改。"""
    out = {}
    for key in LIST_KEYS:
        value = (request.values.get(key) or "").strip()
        if value and (key not in ("favorites", "unowned") or value == "1"):
            out[key] = value
    return out


def _list_url(value):
    """只认这一页的网址（/recordings 开头，照 show() 里 next 的写法）：没带、带了别的（网址、别的页）返回 None，
    不让表单把玩家带到别处（2026-12-08 审 PR #103）。"""
    back = (value or "").strip()
    if not back.startswith("/recordings") or "//" in back or "\\" in back:
        return None
    return back


def list_back():
    """表单带回来的"这一页的网址"（会回到列表的表单都有隐藏的 next，值就是这一页的网址）：只认 /recordings 开头，
    照 show() 里 next 的写法；没带、带了别的（网址、别的页）就回到不带筛选的列表（收藏筛选照表单里的 favorites）。
    这样在筛选过的列表里星标、批量删除、右键删除、按日期清理，回来还是同样的筛选，不再跳回"全部"
    （2026-12-08 审 PR #103）。"""
    return _list_url(request.form.get("next")) or url_for("recordings.page", favorites=_favorites_filter())


def _set_group_favorite(group, enabled, *, match_id=None, remove_owner=None):
    full = _inside(group)
    if full is None or not full.parent.parent.is_dir() or not _recording_visible(full):
        return False
    with recorder.library_lock(full):
        if not _recording_visible(full):  # 锁内再核 间隙里被认领走的组不打星
            return False
        if recorder.group_path(full, highlights.read_meta(full)) != full or not group_files(full):
            return False
        if enabled:
            full.parent.mkdir(exist_ok=True)
        if remove_owner is not None and recorder.favorite_owner(full) != remove_owner:
            return False
        recorder.set_favorite(full, enabled, match_id=match_id)
        _invalidate_entries_cache()
        return True


def favorite_for_match(match_id, enabled, choice=None, expected_id=None):
    """只询问这局自动收藏的录像。移除前在锁内再次核对来源。"""
    try:
        video = _match_recordings().get(match_id)
        if expected_id and (video is None or video["id"] != expected_id):
            return {"warning": "战绩收藏已更新。对应录像已变化，未修改录像收藏。"}
        if video is None:
            return {}
        group = video["group"]
        if enabled:
            updated = _set_group_favorite(group, True, match_id=match_id)
        else:
            full = _inside(group)
            if not full or not recorder.is_favorite(full):
                return {}
            if recorder.favorite_owner(full) != match_id:
                return {"kept": video["id"]}
            if not choice:
                return {"confirm": video["id"]}
            updated = (_set_group_favorite(group, True) if choice == "keep" else
                       _set_group_favorite(group, False, remove_owner=match_id))
        if not updated:
            return {"warning": "战绩收藏已更新。录像或收藏状态已变化，请到录像页确认。"}
    except OSError as e:
        log.warning("录像：随对局更新收藏失败：%s", e)
        return {"warning": "战绩收藏已更新，但更新录像收藏失败，请到录像页重试。"}
    return {}


@bp.post("/recordings/favorite")
def favorite():
    state = request.form.get("favorite")
    if state not in ("0", "1"):
        abort(400)
    back = list_back()  # 星标以后回到同样的筛选（表单带着这一页的网址；没带就照旧的收藏筛选）
    try:
        if _set_group_favorite(request.form.get("g"), state == "1"):
            session["recording_favorite"] = {"group": request.form["g"], "enabled": state == "1"}
            return redirect(back)
    except OSError as e:
        log.warning("录像：收藏状态保存失败：%s", e)
        flash("没能保存收藏状态，录像目录可能正忙，请稍后重试。", "error")
    else:
        flash("找不到这局录像（可能已经删掉了）。", "error")
    return redirect(back)


@bp.post("/recordings/favorite/match")
def favorite_match():
    """录像页的快捷操作只改战绩。重新核对录像、关联对局和星标，过期提示不能改错局。"""
    state = request.form.get("favorite")
    group = request.form.get("g")
    mid = request.form.get("match_id", type=int)
    if state not in ("0", "1") or not mid or not group:
        abort(400)
    card = next((c for c in groups(attach_matches(entries())) if c["group"] == group), None)
    if not card or not card["match"] or card["match"]["id"] != mid:
        abort(409)
    if recorder.is_favorite(_full_path(card)) != (state == "1"):
        abort(409)
    if not match_visible(storage.get_match(_db(), mid)):  # 别的标签页切了游戏账号
        abort(404)
    storage.update_match(_db(), mid, {"favorite": int(state)})
    return "", 204


def _full_path(item):
    """这个录像是哪一局的整局录像（片段的 highlight.of；整局就是它自己）的路径；那个文件可能已经删了。"""
    return folder() / f"{item['group']}.mp4"


def _jpg_mtime(video):
    try:
        return video.with_suffix(".jpg").stat().st_mtime_ns
    except OSError:
        return None


@bp.route("/recordings/watch")
def watch():
    video = resolve(request.args.get("v"))
    if video is None or not _recording_visible(video):
        flash(RECORDING_GONE, "error")
        return redirect(url_for("recordings.page", **list_args()))
    item = _decorate(attach_matches([load(video, thumb_mtime=_jpg_mtime(video))])[0])
    start = request.args.get("t", type=float)
    full = _full_path(item)
    clips = [load(c, thumb_mtime=_jpg_mtime(c)) for c in highlights.existing(full)]
    note = session.pop(CLIP_NOTE_KEY, None)
    return render_template("recordings_watch.html", item=item, lead=EVENT_LEAD, list_args=list_args(),
                           start=start if start is not None and 0 <= start < item["duration"] else None,
                           clips=clips, full_id=item["group"] if full.is_file() else None,
                           clip_total=clock(sum(c["duration"] for c in clips)),
                           clip_size=size_text(sum(c["size"] for c in clips)),
                           can_save=not item["clip"] and not item["unfinished"] and bool(item["events"]),
                           saved_auto=any(not c["clip"]["edit"] for c in clips),
                           edit=edit_view(video, item),
                           merge_max=highlights.EDIT_MAX_PIECES,
                           clip_note=note if isinstance(note, dict) else None)


def edit_view(video, item):
    """播放页"快速剪辑"要的（整局录像、高光片段与已保存剪辑均支持）：关键帧（直接读 MP4 的索引，不到 0.1 秒；读不出是空的，
    页面就不挪，导出时照样挪）、整局录像的"把高光都加进来"建议区间（片段返回空列表）、最多几段、每段至少多长。"""
    if not item["duration"]:
        return None
    keys = highlights.keyframe_times(video) or []
    picks = []
    if not item["clip"]:
        meta = highlights.read_meta(video) or {}
        events = sorted((e for e in meta.get("events") or [] if isinstance(e.get("t"), (int, float))), key=lambda e: e["t"])
        picks = highlights.plan(events, item["duration"], highlights.choices(app_settings.load()), keys or None)
    return {"keyframes": [round(k, 6) for k in keys], "suggested": [[round(p["start"], 3), round(p["end"], 3)] for p in picks],
            "max_pieces": highlights.EDIT_MAX_PIECES, "min_seconds": highlights.EDIT_MIN_SECONDS}


@bp.post("/recordings/highlights")
def save_clips():
    """整局录像上的"保存高光"：按设置页现在勾的事件、前后秒数切，整局留着。已经存过的不再切（2026-11-21 用户定的：按钮不能点）。"""
    rid = request.form.get("v")
    path = resolve(rid)
    if path is None or not _recording_visible(path):
        flash("找不到这个录像（可能已经删掉了）。", "error")
        return redirect(url_for("recordings.page", **list_args()))

    def done(text, error=False):
        session[CLIP_NOTE_KEY] = {"text": text, "error": error}
        return redirect(url_for("recordings.watch", v=rid, **list_args()) + "#h-clips")
    if highlights.existing(path, edits=False):  # 自己剪过（快速剪辑）不算存过高光
        return done("这一局已经存过高光了", error=True)
    try:
        clips = highlights.save(_ffmpeg(), path, highlights.choices(app_settings.load()), log=lambda line: None)
    except highlights.HighlightError as e:
        return done(f"没存成：{e}", error=True)
    if not clips:
        return done("这一局没有设置页里勾选的事件，没有存", error=True)
    _invalidate_entries_cache()
    seconds = sum(recorder.mp4_duration(c) or 0 for c in clips)
    return done(f"存好了 {len(clips)} 段高光（共 {clock(seconds)}，{size_text(sum(c.stat().st_size for c in clips))}）")


@bp.post("/recordings/edit")
def save_edit():
    """快速剪辑的"导出"（2026-11-26）：页面用脚本提交 pieces（JSON：[[起, 止], …]，按玩家排的先后），回答 JSON：
    成了 {"ok": true, "url": 新剪辑的播放页}（页面跳过去，那里写着剪好了），不成 {"ok": false, "error": 原因}（挑好的几段留在页面上）。"""
    rid = request.form.get("v")
    path = resolve(rid)
    if path is None or not _recording_visible(path):
        return jsonify({"ok": False, "error": "找不到这个录像（可能已经删掉了）"}), 404
    try:
        pieces = json.loads(request.form.get("pieces") or "null")
    except ValueError:
        pieces = None
    try:
        out = highlights.save_edit(_ffmpeg(), path, pieces, log=lambda line: None)
    except highlights.HighlightError as e:
        return jsonify({"ok": False, "error": f"没剪成：{e}"}), 400
    _invalidate_entries_cache()
    seconds = recorder.mp4_duration(out) or 0
    count = len(pieces)
    session[CLIP_NOTE_KEY] = {"text": f"剪好了：{count} 段接成一个视频（{clock(seconds)}，{size_text(out.stat().st_size)}）。"
                                      "剪辑的不会因为硬盘超过上限被自动删掉", "error": False}
    return jsonify({"ok": True, "url": url_for("recordings.watch", v=f"{out.parent.name}/{out.stem}", **list_args())})


@bp.post("/recordings/merge")
def merge_clips():
    """同局多片段无损合并：页面用脚本提交 clips（JSON：["highlights/xxx", …]，按玩家排的先后），
    返回与 /recordings/edit 一致的 JSON 结构。"""
    raw = request.form.get("clips")
    if raw is not None:
        try:
            rids = json.loads(raw)
        except ValueError:
            rids = None
    else:
        rids = request.form.getlist("v")
    if not isinstance(rids, list) or not all(isinstance(x, str) for x in rids) or len(rids) < 2:
        return jsonify({"ok": False, "error": "没合上：至少选 2 段才能合并"}), 400
    if len(rids) > highlights.EDIT_MAX_PIECES:
        return jsonify({"ok": False, "error": f"没合上：最多合并 {highlights.EDIT_MAX_PIECES} 段"}), 400
    paths = []
    for rid in rids:
        path = resolve(rid)
        if path is None or not _recording_visible(path):
            return jsonify({"ok": False, "error": "找不到所选的录像片段（可能已经删掉了）"}), 404
        paths.append(path)
    try:
        out = highlights.merge_clips(_ffmpeg(), paths, log=lambda line: None)
    except highlights.HighlightError as e:
        return jsonify({"ok": False, "error": f"没合上：{e}"}), 400
    _invalidate_entries_cache()
    seconds = recorder.mp4_duration(out) or 0
    session[CLIP_NOTE_KEY] = {"text": f"合并好了：{len(paths)} 段接成一个视频（{clock(seconds)}，{size_text(out.stat().st_size)}）。"
                                      "剪辑的不会因为硬盘超过上限被自动删掉", "error": False}
    return jsonify({"ok": True, "url": url_for("recordings.watch", v=f"{out.parent.name}/{out.stem}", **list_args())})


VIDEO_STREAM_CHUNK_SIZE = 256 * 1024


def _stream_video_file(path, *, mimetype="video/mp4", cache_control="private, max-age=60",
                       chunk_size=VIDEO_STREAM_CHUNK_SIZE):
    """按 256 KB 分块流式返回本地视频，支持单段 Range / If-Range / 304 与 HEAD。"""
    try:
        st = path.stat()
    except (FileNotFoundError, PermissionError, OSError):
        abort(404)
    if not stat.S_ISREG(st.st_mode):
        abort(404)
    size = st.st_size
    mtime = int(st.st_mtime)
    etag_token = f"{st.st_mtime_ns:x}-{size:x}"
    etag_header = f'"{etag_token}"'
    base_headers = {
        "Accept-Ranges": "bytes",
        "ETag": etag_header,
        "Last-Modified": http_date(mtime),
        "Cache-Control": cache_control,
    }
    inm = request.headers.get("If-None-Match")
    if inm is not None:
        if parse_etags(inm).contains_weak(etag_token):
            return Response(status=304, headers=base_headers)
    else:
        ims = request.headers.get("If-Modified-Since")
        if ims is not None:
            ims_dt = parse_date(ims)
            if ims_dt is not None and mtime <= int(ims_dt.timestamp()):
                return Response(status=304, headers=base_headers)

    def _range_416():
        headers_416 = dict(base_headers)
        headers_416["Content-Range"] = f"bytes */{size}"
        return Response(status=416, headers=headers_416)

    def _if_range_matches(raw):
        raw = raw.strip()
        if not raw or raw.startswith(("W/", "w/")):
            return False
        if raw.startswith('"'):
            return raw == etag_header
        dt = parse_date(raw)
        return dt is not None and int(dt.timestamp()) == mtime

    status = 200
    start = 0
    length = size
    headers = dict(base_headers)
    range_header = request.headers.get("Range")
    if range_header:
        if_range = request.headers.get("If-Range")
        if if_range is None or _if_range_matches(if_range):
            raw_range = range_header.strip()
            if "=" in raw_range:
                unit, spec = raw_range.split("=", 1)
                if unit.strip().lower() == "bytes" and "," not in spec:
                    spec = spec.strip()
                    if size == 0 or "-" not in spec:
                        return _range_416()
                    first_str, last_str = spec.split("-", 1)
                    first_str, last_str = first_str.strip(), last_str.strip()
                    if (first_str and not (first_str.isascii() and first_str.isdigit())) or (
                        last_str and not (last_str.isascii() and last_str.isdigit())
                    ):
                        return _range_416()
                    if not first_str and not last_str:
                        return _range_416()
                    if not first_str:
                        suffix = int(last_str)
                        if suffix <= 0:
                            return _range_416()
                        start = max(0, size - suffix)
                        end = size - 1
                    else:
                        start = int(first_str)
                        if start >= size:
                            return _range_416()
                        if last_str:
                            end = int(last_str)
                            if start > end:
                                return _range_416()
                            end = min(end, size - 1)
                        else:
                            end = size - 1
                    status = 206
                    length = end - start + 1
                    headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(length)
    if request.method == "HEAD" or length == 0:
        return Response(status=status, mimetype=mimetype, headers=headers)
    try:
        fp = path.open("rb")
    except (FileNotFoundError, PermissionError, OSError):
        abort(404)
    if start > 0:
        try:
            fp.seek(start)
        except OSError:
            fp.close()
            abort(404)

    def _generate():
        remaining = length
        try:
            while remaining > 0:
                chunk = fp.read(min(chunk_size, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
        finally:
            fp.close()

    try:
        resp = Response(_generate(), status=status, mimetype=mimetype, headers=headers, direct_passthrough=True)
        resp.call_on_close(fp.close)
        return resp
    except Exception:
        fp.close()
        raise


@bp.route("/recordings/video")
def video():
    path = resolve(request.args.get("v"))
    if path is None or not _video_visible_fast(path):
        abort(404)
    return _stream_video_file(path)


_THUMB_FAIL_LOCK = threading.Lock()
_THUMB_FAIL_CACHE = {}  # 按视频与 ffmpeg 文件指纹缓存补截失败时间
_THUMB_FAIL_TTL = 600.0
_THUMB_FAIL_MAX = 512


def _thumb_fail_key(video, ffmpeg):
    try:
        vst = video.stat()
    except OSError:
        return None
    try:
        fres = Path(ffmpeg).resolve()
        fst = fres.stat()
        ff_sig = (str(fres), fst.st_mtime_ns, fst.st_size)
    except OSError:
        ff_sig = (str(ffmpeg), 0, 0)
    return (str(video), vst.st_mtime_ns, vst.st_size, ff_sig)


def _is_thumb_failed(key):
    if key is None:
        return False
    now = time.monotonic()
    with _THUMB_FAIL_LOCK:
        at = _THUMB_FAIL_CACHE.get(key)
        if at is None:
            return False
        if now - at < _THUMB_FAIL_TTL:
            return True
        _THUMB_FAIL_CACHE.pop(key, None)
        return False


def _mark_thumb_failed(key):
    if key is None:
        return
    now = time.monotonic()
    with _THUMB_FAIL_LOCK:
        _THUMB_FAIL_CACHE.pop(key, None)
        if len(_THUMB_FAIL_CACHE) >= _THUMB_FAIL_MAX:
            expired = [k for k, at in _THUMB_FAIL_CACHE.items() if now - at >= _THUMB_FAIL_TTL]
            for k in expired:
                _THUMB_FAIL_CACHE.pop(k, None)
            if len(_THUMB_FAIL_CACHE) >= _THUMB_FAIL_MAX:
                _THUMB_FAIL_CACHE.pop(next(iter(_THUMB_FAIL_CACHE)))
        _THUMB_FAIL_CACHE[key] = now


def _clear_thumb_failed(video):
    target = str(video)
    with _THUMB_FAIL_LOCK:
        for k in [k for k in _THUMB_FAIL_CACHE if k[0] == target]:
            _THUMB_FAIL_CACHE.pop(k, None)


@bp.route("/recordings/thumb")
def thumb():
    path = resolve(request.args.get("v"))
    if path is None or not _video_visible_fast(path):
        abort(404)
    jpg = path.with_suffix(".jpg")
    try:
        jpg_stat = jpg.stat()
    except FileNotFoundError:
        ffmpeg = recorder.find_ffmpeg(DATA_DIR)
        if not ffmpeg:
            abort(404)
        fail_key = _thumb_fail_key(path, ffmpeg)
        if _is_thumb_failed(fail_key):
            abort(404)
        item = load(path)
        if not recorder.make_thumbnail(
                ffmpeg, path, recorder.thumbnail_time(item["events"], item["duration"])):
            _mark_thumb_failed(fail_key)
            abort(404)
        _clear_thumb_failed(path)
        _invalidate_entries_cache()
        try:
            jpg_stat = jpg.stat()
        except OSError:
            abort(404)
    except OSError:
        abort(404)
    req_t = (request.args.get("t") or "").strip()
    if req_t and req_t.isascii() and req_t.isdigit() and int(req_t) == jpg_stat.st_mtime_ns:
        resp = send_file(jpg, mimetype="image/jpeg", max_age=31536000, conditional=True)
        resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        return resp
    return send_file(jpg, mimetype="image/jpeg", max_age=300, conditional=True)


@bp.route("/recordings/waveform")
def waveform():
    """录像播放页时间轴与快速剪辑的音频峰值包络（recording_waveform.py）：无音轨或异常返回 ok=false，由页面静默降级。"""
    if not secrets.compare_digest(request.args.get("t", "").encode(), current_app.config["TOKEN"].encode()):
        abort(403)
    request_id = request.args.get("request_id")
    if request_id is not None and not re.fullmatch(r"[0-9a-f]{32}", request_id):
        abort(400)
    path = resolve(request.args.get("v"))
    if path is None or not _video_visible_fast(path):
        abort(404)
    meta = highlights.read_meta(path)
    duration = (meta.get("duration") if isinstance(meta, dict) else None) or recorder.mp4_duration(path) or None
    data = recording_waveform.get_waveform(path, _ffmpeg(), duration=duration, data_dir=DATA_DIR,
                                           request_id=request_id)
    resp = jsonify(data)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/recordings/waveform/cancel")
def waveform_cancel():
    """离页仅撤销该次请求，避免旧页面的延迟通知中断新页面。"""
    request_id = request.form.get("request_id", "")
    if not re.fullmatch(r"[0-9a-f]{32}", request_id):
        abort(400)
    path = resolve(request.form.get("v"))
    if path is not None and _video_visible_fast(path):
        recording_waveform.cancel(path, request_id=request_id)
    return "", 204


def _delete_video(video):
    _clear_thumb_failed(video)
    recording_waveform.delete_cache(video, DATA_DIR)
    video.unlink()
    for extra in (video.with_suffix(".json"), video.with_suffix(".jpg")):
        try:
            extra.unlink(missing_ok=True)
        except OSError:
            pass  # 只剩一个小文件：列表只看 MP4
    recording_accounts._clear_video_owner_cache()
    _invalidate_entries_cache()


def _clear_empty_favorite(full):
    try:
        inferred, _ = recorder.filename_group(full)
        for group in dict.fromkeys((full, inferred)):
            if recorder.is_favorite(group) and not group.is_file() and not highlights.has_group_clip(group):
                recorder.set_favorite(group, False)
    except OSError as e:
        log.warning("录像：没能移除已删除录像的收藏标记：%s", e)


@bp.post("/recordings/delete")
def delete():
    """删除一个录像文件（播放页的"删除"）。只删电脑上的 MP4 和同名的 .json、.jpg：数据库里的那一局一行都不动
    （见 RECORDING_GONE）。要删战绩得去战绩页那局点"删除这一局"（panel_app.delete）。"""
    path = resolve(request.form.get("v"))
    if path is None or not _recording_visible(path):
        flash(RECORDING_GONE, "error")
        return redirect(url_for("recordings.page", **list_args()))
    try:
        with recorder.library_lock(path):
            if not _recording_visible(path):  # 锁内再核 间隙里被认领走的组不删
                flash(RECORDING_GONE, "error")
                return redirect(url_for("recordings.page", **list_args()))
            full = recorder.group_path(path, highlights.read_meta(path))
            _delete_video(path)
            _clear_empty_favorite(full)
    except OSError:
        flash("删不掉：录像目录可能正忙，也可能是文件正在播放。请稍后重试，正在播放时请先关闭播放器。", "error")
        return redirect(url_for("recordings.watch", v=request.form.get("v"), **list_args()))
    flash(f"删掉了 {path.name}", "ok")
    back = request.form.get("back")  # 删一段高光：回到整局（或者这一局别的片段）那一页（录像的 id）
    if back and resolve(back):
        return redirect(url_for("recordings.watch", v=back, **list_args()) + "#h-clips")
    return redirect(url_for("recordings.page", **list_args()))


def _kept(video):
    """按日期清理时这个文件留不留下：收藏的整局和片段、快速剪辑，和超过上限的自动清理（`recorder.enforce_limit`）
    一样跳过。读不到（OSError）算留下：宁可不删。"""
    try:
        return recorder.kept(video)
    except OSError:
        return True


def _delete_group(gid, skip_protected=False):
    """删一局（卡片的 group）：整局录像连它的高光片段、快速剪辑，每个 MP4 连同同名的 .json、.jpg。
    照 beta（PR #84）改过的批量删除做：整件事在 `recorder.library_lock` 里（收藏、超过上限的自动清理用的是同一把锁），
    删干净以后把已经没有文件的收藏标记去掉（`_clear_empty_favorite`）。**右键删除和按日期清理都走这一个函数**。
    `skip_protected=True`（按日期清理）时先看 `recorder.kept(video)`：**收藏的和快速剪辑留着不删**，免得刚剪好的
    片段被日期清理带走；留下的在提示里说清楚，大小也不算它们。
    返回（删干净了没有, 腾出多少字节, 留下的 [(文件名, 字节)]）；这一局一个文件都没有时第一项是 None（当没这一局）。
    有文件删不掉（正被别的程序占用）时算没删完，别的照删。只碰录像文件夹里的文件（group_files 走 _inside 校验），
    数据库一行不碰。"""
    full = gid if isinstance(gid, Path) else _inside(gid)
    if full is None or not full.parent.parent.is_dir():
        return None, 0, []
    whole, freed, kept = True, 0, []
    try:
        with recorder.library_lock(full):
            videos = group_files(full)
            if not videos:
                return None, 0, []
            if not _recording_visible(full):
                return None, 0, []  # 锁内复核 间隙里被认领走的组不删
            for video in videos:
                try:
                    size = video.stat().st_size
                    if skip_protected and _kept(video):
                        kept.append((video.name, size))
                        continue
                    _delete_video(video)
                except FileNotFoundError:
                    continue
                except OSError:
                    whole = False
                    continue
                freed += size
            if whole:
                _clear_empty_favorite(full)
    except OSError:
        whole = False
    return whole, freed, kept


@bp.post("/recordings/delete-many")
def delete_many():
    """列表页的"批量删除"（2026-11-29 用户要求）：勾的每一局（g，可以有好几个，卡片的 group）连同它的高光片段、快速剪辑一起删
    （用户定的"这一局全删"；每个 MP4 和同名的 .json、.jpg）。这一局有哪些文件由这里按 id 重新找（group_files），不信页面传的文件名。
    有文件删不掉（正被别的程序占用）的那一局算没删完，剩下的照删。右键菜单的“删除这个录像”也走这里（一个 g），
    整件事（锁、删文件、清掉空的收藏标记）在 `_delete_group` 里。
    带 protect=1（"删除筛选结果…"，PR #120）时**收藏的、快速剪辑不删**，和按日期清理一样：收藏的整局（连它的片段）
    先跳过，别的在锁里对每个文件看 `recorder.kept`（`_delete_group(skip_protected=True)`）；没删的另起一句写清。
    批量删除、右键删除不带 protect：勾了就删（#84：手动删照样能删收藏的）。"""
    protect = request.form.get("protect") == "1"
    done = failed = freed = favorites = 0
    cuts = []
    for gid in dict.fromkeys(request.form.getlist("g")):
        full = _inside(gid)
        if full is None or not _recording_visible(full):
            continue  # 不在当前视图的录像跳过 不越界删
        if protect and full is not None and _favorite_or_unknown(full):
            favorites += 1
            continue
        whole, bytes_freed, kept = _delete_group(gid, skip_protected=protect)
        if whole is None:
            continue
        freed += bytes_freed
        if kept and _favorite_or_unknown(full):  # 这几秒里刚被收藏：整局连片段都留着，算收藏的
            favorites += 1
            continue
        cuts += kept
        if protect and whole and not bytes_freed:  # 只剩快速剪辑，一个文件也没删：不算删了一局
            continue
        done += whole
        failed += not whole
    aside = _range_aside(favorites, cuts)
    if done or failed:
        log.info("录像：%s %d 局，%d 局有文件删不掉，腾出 %s", "删除筛选结果" if protect else "批量删除", done, failed,
                 size_text(freed))
    if failed:
        flash(f"删掉了 {done} 局录像（共 {size_text(freed)}）；{failed} 局有文件删不掉（录像目录可能正忙，或文件被占用），还留着。"
              + aside, "error")
    elif done:
        flash(f"删掉了 {done} 局录像，腾出 {size_text(freed)}" + (f"。{aside}" if aside else ""), "ok")
    elif aside:
        flash(f"没有删掉录像。{aside}", "error")
    else:
        flash("没有删掉录像：选的录像可能已经删掉了。", "error")
    return redirect(list_back())


def _favorite_or_unknown(full):
    """这一局收藏了没有（整局旁边的 .favorite）；读不到当收藏的：宁可不删。"""
    try:
        return recorder.is_favorite(full)
    except OSError:
        return True


def _range_plan(card):
    """按日期清理时这一局删哪些、留哪些：两份 [(路径, 字节)]。留的是收藏的整局和片段、快速剪辑
    （和超过上限的自动清理一样，见 `_kept`）。预览按这时候算；真删的时候 `_delete_group(skip_protected=True)`
    在锁里再看一遍，这几秒里刚剪好的也不删。"""
    drop, keep = [], []
    for video in group_files(_full_path(card)):
        try:
            size = video.stat().st_size
        except OSError:
            continue
        (keep if _kept(video) else drop).append((video, size))
    return drop, keep


def _range_aside(favorites, cuts, stale=0):
    """按日期清理的回话里“没删的”那几句，单独成句（不再套在原来那句话的括号里、不括号套括号）：
    “收藏的 2 局、快速剪辑 1 个（60 MB）不删。”；几局已经不在这段时间里（预览以后删掉了、或者改了日期）另起一句。
    2026-12-08 审 PR #103 的文案意见：`共 5.0 GB（2 局是收藏的，1 个快速剪辑（共 60 MB），没删）` 改成
    `共 5.0 GB。收藏的 2 局、快速剪辑 1 个（60 MB）不删。`"""
    parts = []
    if favorites:
        parts.append(f"收藏的 {favorites} 局")
    if cuts:
        parts.append(f"快速剪辑 {len(cuts)} 个（{size_text(sum(size for _, size in cuts))}）")
    sentences = [f"{'、'.join(parts)}不删。"] if parts else []
    if stale:
        sentences.append(f"另外 {stale} 局已经不在这段时间里，没有删。")
    return "".join(sentences)


def _range_cards(start, end):
    """开始时刻落在 start 到 end 里的卡片 限定在当前游戏账号范围"""
    only_unowned = bool(account_view()["accounts"]) and request.values.get("unowned") == "1"
    scoped, _, _ = _account_scope_cards(groups(attach_matches(entries())), only_unowned=only_unowned)
    return [c for c in scoped if start <= c["started"].date() <= end]


@bp.post("/recordings/delete-range")
def delete_range():
    """列表页的“按日期清理…”（反馈版 #87、#209、#224、#228：一次删掉自己不要的那一段时间的录像）：开始时刻落在这段时间里的
    录像整局删掉（连高光片段，和批量删除一样“这一局全删”）。**收藏的、快速剪辑跳过**（`_delete_group(skip_protected=True)`
    在锁里对每个文件看 `recorder.kept`——收藏也是这时候才定，和 `recorder.enforce_limit` 一样——跳过的在提示里写清有几个、
    多大，大小不算它们）。
    **预览和确认删的是同一批**（2026-12-08 维护者试出来的：预览 1 局、确认时按日期又找一遍，刚录完的一局也被删了）：
    预览（dry=1）不删，把要删的那几局的 id（卡片的 group）一起回给页面（`ids`）；确认时只删页面带回来的这几个 id
    （`id` 可以好几个），每个都要重新校验：还在录像文件夹里（`_inside`）、开始时刻还落在这次填的日期区间里
    （`_range_cards`），不在的不删、说出来。没带 id（没先看一遍）就不删。
    两个日期都要（年-月-日、含当天），开始不能晚于结束，认不出就不删、说出来。带 X-Evo-Fetch: 1 时删完也回 JSON，
    页面不刷新；表单带来 next（这一页的网址）时做完回到同样的筛选（`list_back`）。
    只能删录像文件夹里的录像，不看页面传的文件名：只删 MP4、sidecar、缩略图，数据库里的战绩一律不碰。"""
    start, end = parse_day(request.form.get("from")), parse_day(request.form.get("to"))
    dry = request.form.get("dry") == "1"
    is_fetch = request.headers.get("X-Evo-Fetch") == "1"
    if start is None or end is None or start > end:
        text = "日期不对：请选一个开始日期和一个结束日期（开始不能晚于结束）。"
        if is_fetch:
            return jsonify({"ok": False, "text": text, "count": 0, "size": 0})
        flash(text, "error")
        return redirect(list_back())

    chosen = _range_cards(start, end)
    ids = list(dict.fromkeys(request.form.getlist("id")))
    if dry:  # 只看，不删：把要删的那几局的 id 一起回给页面，确认时只删这几个
        favorites, doomed, cuts = [], [], []
        size = 0
        for card in chosen:
            if is_favorite(card):
                favorites.append(card)
                continue
            drop, keep = _range_plan(card)
            cuts += keep  # 这一局里的快速剪辑：不删，别算进大小
            if drop:
                doomed.append(card["group"])
                size += sum(bytes_ for _, bytes_ in drop)
        aside = _range_aside(len(favorites), cuts)
        text = ((f"会删掉 {len(doomed)} 局录像，共 {size_text(size)}。" if doomed
                 else "这段时间没有要删的录像。") + aside)
        if is_fetch:
            return jsonify({"ok": True, "text": text, "count": len(doomed), "size": size, "ids": doomed})
        flash(text, "ok")
        return redirect(list_back())
    if not ids:
        text = "先点“查看会删掉什么”，看看这一段时间会删掉哪几局，再来删。"
        if is_fetch:
            return jsonify({"ok": False, "text": text, "count": 0, "size": 0, "ids": []})
        flash(text, "error")
        return redirect(list_back())

    cards = {card["group"]: card for card in chosen}
    done = failed = freed = stale = favorites_kept = 0
    cuts = []
    for gid in ids:
        card, full = cards.get(gid), _inside(gid)
        if card is None or full is None:  # 预览以后删掉了、改了日期、或者不在录像文件夹里：不删
            stale += 1
            continue
        whole, bytes_freed, kept = _delete_group(full, skip_protected=True)
        if whole is None:
            stale += 1
            continue
        freed += bytes_freed
        for name, size in kept:  # 锁里发现是快速剪辑（或这一局刚被收藏）：没删，单独说
            if name == full.name:
                favorites_kept += 1
            else:
                cuts.append((name, size))
        done += 1 if whole and bytes_freed else 0
        failed += not whole
    aside = _range_aside(favorites_kept, cuts, stale)
    if failed:
        text = (f"删掉了 {done} 局录像（共 {size_text(freed)}）；{failed} 局有文件删不掉（可能正被别的程序占用），"
                f"还留着。")
    elif done:
        text = f"删掉了 {done} 局录像，腾出 {size_text(freed)}。"
    else:
        text = "没有删掉录像：这段时间的录像可能已经删掉了。"
    text += aside
    log.info("录像：按日期清理 %s 到 %s，删了 %d 局，%d 局没删干净，腾出 %s", start, end, done, failed, size_text(freed))
    if is_fetch:
        return jsonify({"ok": not failed, "text": text, "count": done, "size": freed})
    flash(text, "ok" if done else "error")
    return redirect(list_back())


def _select_in_explorer(path):
    shell = ctypes.OleDLL("shell32")
    ole = ctypes.OleDLL("ole32")
    ole.CoTaskMemFree.restype = None
    ole.CoUninitialize.restype = None
    item = ctypes.c_void_p()
    ole.CoInitialize(None)
    try:
        shell.SHParseDisplayName(ctypes.c_wchar_p(str(path)), None, ctypes.byref(item), 0, None)
        shell.SHOpenFolderAndSelectItems(item, 0, None, 0)
    finally:
        ole.CoTaskMemFree(item)
        ole.CoUninitialize()


def _open_file_location(path):
    """在资源管理器中选中文件，失败时退回打开所在目录；返回是否已精确选中。"""
    try:
        _select_in_explorer(path)
        return True
    except OSError:
        os.startfile(path.parent)
        return False


@bp.post("/recordings/show")
def show():
    """在资源管理器里打开录像文件夹；带 v 时选中那个录像。"""
    rid = request.form.get("v")
    back = request.form.get("next", "")
    if not back.startswith(("/recordings", "/settings")):
        back = url_for("recordings.page")
    try:
        if not rid:
            base = folder()
            base.mkdir(parents=True, exist_ok=True)
            os.startfile(base)
        else:
            path = resolve(rid)
            if path is None or not _recording_visible(path):
                flash("找不到这个录像（可能已经删掉了）。", "error")
                return redirect(url_for("recordings.page"))
            if not _open_file_location(path):
                flash("已打开录像所在文件夹，但 Windows 未能选中该文件。", "error")
    except OSError:
        log.warning("录像：打不开录像位置", exc_info=True)
        flash("无法打开录像位置，请检查录像保存目录是否可用。", "error")
    return redirect(back)


# ---------- 设置页"录像"一栏 ----------

_REAL_FIND_FFMPEG = recorder.find_ffmpeg
_FFMPEG_CACHE = (None, 0.0, None)  # (key, monotonic, path)
_FFMPEG_CACHE_TTL = 15.0


def _ffmpeg():
    global _FFMPEG_CACHE
    if recorder.find_ffmpeg is not _REAL_FIND_FFMPEG:
        return recorder.find_ffmpeg(DATA_DIR)
    key = (str(DATA_DIR), str(paths.EXE_DIR), os.environ.get("EVO_FFMPEG"),
           os.environ.get("PATH"), os.environ.get("LOCALAPPDATA"))
    now = time.monotonic()
    cached_key, at, cached_path = _FFMPEG_CACHE
    if cached_key == key and (now - at) < _FFMPEG_CACHE_TTL:
        if cached_path is None or Path(cached_path).is_file():
            return cached_path
    found = recorder.find_ffmpeg(DATA_DIR)
    _FFMPEG_CACHE = (key, now, found)
    return found


def _obs_dir():
    return obs_engine.find_dir()


def check_encoders(obs_dir):
    """检测这台电脑上每种编码格式能用的硬件编码器，记进设置里：隐藏启动一次内置 OBS、读它日志里列的
    （obs_engine.probe，约 1–6 秒），和录的时候挑编码器是同一份结果、同一个顺序（config 的 obs_encoders）。
    每次都重新探（玩家可能刚更新了驱动）。N 卡驱动太旧时 OBS 的日志里写着，换算成要的最低版本（DRIVER_TOO_OLD）。
    核显的编码器只给用那块核显的 OBS（obs_engine.fits；OBS 用哪块显卡按主显示器接的那块算，和录整个屏幕时一样）：
    N 卡驱动太旧时不显示成"AMD 显卡"，照样说驱动太旧（反馈版 #102）。
    每次检测都在 evo.log 里写一行（check_log_text）：玩家说检测不过时，发来日志就看得出 OBS 列了哪些。"""
    rules = recorder.load_rules()
    result = obs_engine.probe(obs_dir, log=log.warning, fresh=True)
    if result.get("busy"):
        # 锁超时时不覆盖 CHECK_KEY 避免把已有检测结果清成无可用编码器
        found = {"obs": str(obs_dir), "version": CHECK_VERSION, "encoders": [], "busy": True, "why": OBS_BUSY}
        for codec in rules["encoders"]:
            found[codec] = None
        log.warning(check_log_text(found, rules))
        return found
    where = obs_engine.obs_gpu(obs_dir, obs_engine.monitor_of(None))  # 和开录时一样（图形设置给 OBS 选过显卡时照那块）
    gpu = where["gpu"]
    found = {"obs": str(obs_dir), "version": CHECK_VERSION, "encoders": result["encoders"], "why": None}
    if result.get("nvenc"):  # N 卡插件探显卡失败的原因（只写进 evo.log 帮着排查）
        found["nvenc"] = result["nvenc"]
    skipped = obs_engine.skipped_encoders(result["encoders"], gpu)
    if skipped:
        found["skipped"] = skipped
    for codec in rules["encoders"]:
        picked = obs_engine.pick_encoder(rules, codec, result["encoders"], gpu, where["prefer"])
        found[codec] = picked[1] if picked[0] == codec else None
    if not found.get(recorder.FALLBACK_CODEC):
        if result["driver"]:
            found["why"] = DRIVER_TOO_OLD.format(result["driver"])
        elif not result["started"]:
            found["why"] = "内置 OBS 启动不了，请重新安装 Evo 试试"
    (log.info if found.get(recorder.FALLBACK_CODEC) else log.warning)(check_log_text(found, rules))
    app_settings.set_value(CHECK_KEY, found)
    return found


def check_log_text(found, rules):
    """检测完记进 evo.log 的一行：每种编码格式用哪个编码器；都不能用时写上原因和 OBS 列出来的。
    OBS 的 N 卡插件探显卡失败时把它说的原因也写上（"N 卡插件：outdated_driver"）：反馈版 #28 那份日志里只看得到
    "没有能用的"，看不出 N 卡为什么不行。"""
    head = "录像：检测显卡硬件编码器（内置 OBS）："
    nvenc = f"（N 卡插件：{found['nvenc']}）" if found.get("nvenc") else ""
    picked = "、".join(f"{CODEC_NAMES.get(c, c)} 用 {found.get(c) or '不能用'}" for c in rules["encoders"])
    if found.get(recorder.FALLBACK_CODEC):
        return head + picked + nvenc
    skipped = f"（{obs_engine.skipped_text(found['skipped'])}）" if found.get("skipped") else ""  # 没用的核显编码器（#102）
    return (head + (found.get("why") or NO_ENCODER) + "（OBS 列出的：" + (", ".join(found["encoders"]) or "一个都没有") + "）"
            + nvenc + skipped)


def _read_cached_encoders(obs_dir):
    found = app_settings.get(CHECK_KEY)
    if (isinstance(found, dict) and found.get("obs") == str(obs_dir) and found.get("version") == CHECK_VERSION
            and all(c in found for c in recorder.load_rules()["encoders"])):
        return found
    return None


def encoders(obs_dir, run=False):
    """记着的检测结果（内置 OBS 换了地方、检测的做法变了、配置里多了一种编码格式的不算）；没有时 run=True 就现在检测，
    否则返回 None（不知道）。"""
    found = _read_cached_encoders(obs_dir)
    if found is not None or not (run and obs_dir):
        return found
    with _ENCODER_PROBE_LOCK:
        # 获锁后重检持久化结果 防止冷态并发探针重复启动内置 OBS
        found = _read_cached_encoders(obs_dir)
        if found is not None:
            return found
        return check_encoders(obs_dir)


def no_encoder_why(found):
    """检测下来一个能用的都没有时给玩家看的原因。"""
    return (found or {}).get("why") or NO_ENCODER


def current_options(rules=None):
    """设置里现在的画质（和开录时一样按 recorder.options_from：没设过的、配置里已经没有的那一档用默认）。"""
    opts = recorder.options_from(app_settings.load(), rules)
    return {"source": opts.source, "size": opts.size, "fps": opts.fps, "quality": opts.quality, "kbps": opts.kbps,
            "codec": opts.codec, "audio_source": opts.audio_source, "mic": opts.mic, "mic_volume": opts.mic_volume}


def limit_gb():
    try:
        return float(app_settings.get("recording_limit_gb", DEFAULT_LIMIT_GB))
    except (TypeError, ValueError):
        return float(DEFAULT_LIMIT_GB)


def match_bytes(rate):
    """按这个码率（bps）录一局（MATCH_MINUTES 分钟）大约多少字节。"""
    return rate / 8 * MATCH_MINUTES * 60


def one_match_bytes(rules=None, native=None):
    """按设置里现在的画质估一局多大（和设置页"一局约 X"同一个算法）。收藏和快速剪辑再加上这一局就超过上限时，
    新录的那局录完会马上被清理，录像页、设置页提前提醒（_protected_space）。估不出来时当 0：退回"收藏和剪辑 ≥ 上限"才提醒。"""
    try:
        rules = rules or recorder.load_rules()
        opts = current_options(rules)
        if native is None:
            native = screen_size() or (1920, 1080)
        width, height = rules["sizes"][opts["size"]] or native
        return match_bytes(recorder.bitrate(rules, width, height, opts["fps"], opts["codec"], opts["quality"], opts["kbps"]))
    except (OSError, KeyError, TypeError, ValueError):
        return 0


def estimate(rules, native, size, fps, quality, codec, limit, kbps=None):
    """这样设大约多大：码率、一局（MATCH_MINUTES 分钟）多少 GB、上限能存几局。自定义码率时不管分辨率、帧数、编码格式。"""
    width, height = rules["sizes"][size] or native
    rate = recorder.bitrate(rules, width, height, fps, codec, quality, kbps)
    per_match = match_bytes(rate)
    keep = int(limit * 2 ** 30 // per_match)
    head = f"按 {rate // 1000} kbps 算" if quality == recorder.CUSTOM else f"按 {width} × {height} 算约 {rate / 1e6:.1f} Mbps"
    return (f"{head}，一局（{MATCH_MINUTES} 分钟）约 {size_text(per_match)}；"
            f"硬盘上限 {limit:g} GB 约能存 {keep} 局")


def quality_labels(rules, native, size, fps, codec):
    """画质下拉框里每一档写的字：四档后面写出这样设的码率（2026-11-28：玩家能和 Outplayed 等别的软件比），自定义不写。"""
    width, height = rules["sizes"][size] or native
    labels = {}
    for quality in [*rules["bits_per_pixel"], recorder.CUSTOM]:
        name = QUALITY_NAMES.get(quality, quality)
        if quality != recorder.CUSTOM:  # "标准（推荐）· 5.6 Mbps"：全角括号后面不再空一格
            name += ("" if name.endswith("）") else " ") + f"· {recorder.bitrate(rules, width, height, fps, codec, quality) / 1e6:.1f} Mbps"
        labels[quality] = name
    return labels


def folder_problem(raw):
    r"""选的保存位置能不能用：不能用返回原因（和"更改数据位置"一样检查：完整路径、不在程序文件夹里、能写入）。
    2026-12-06：写成 `D:\Evo 录像` 这样的完整路径就行，网络盘也认；只拒 `\\?\` / `\\.\` 开头的设备路径和相对路径
    （`data_move._inside` 比较前先 norm_path，程序文件夹检查绕不过去）。"""
    if not raw:
        return "请先选一个文件夹"
    target = Path(raw)
    if not target.is_absolute() or not target.drive:
        return "请写完整的路径，比如 D:\\Evo 录像"
    if not local_absolute(raw):
        return "请写完整的路径，比如 D:\\Evo 录像（\\\\?\\、\\\\.\\ 开头的和相对路径不行）"
    if data_move._inside(target, EXE_DIR):
        return "这里在 Evo 的程序文件夹里，换新版本时会被一起删掉，请选程序文件夹外面的地方"
    return data_move._writable(target)


def _same(a, b):
    return paths.same_path(a, b)


def _free_text(base):
    try:
        free = shutil.disk_usage(data_move._existing_ancestor(base)).free
    except OSError:
        return None
    return f"{base.drive.rstrip(':')} 盘还剩 {size_text(free)}" if base.drive else None


def _obs_desc_stubbed():
    return (
        obs_control.describe is not _REAL_OBS_DESCRIBE
        or obs_control.running is not _REAL_OBS_RUNNING
        or obs_control.find_exe is not _REAL_OBS_FIND_EXE
    )


def _obs_desc_key(obs_conf, settings):
    if obs_conf is None:
        return None
    raw_conf = (settings or {}).get(obs_control.CONF_KEY)
    exe = str(raw_conf.get("exe") or "") if isinstance(raw_conf, dict) else ""
    return (obs_conf.get("port"), obs_conf.get("password"), exe)


def _peek_obs_describe(obs_conf, settings=None):
    key = _obs_desc_key(obs_conf, settings)
    if key is None:
        return None
    now = time.monotonic()
    with _OBS_DESC_LOCK:
        entry = _OBS_DESC_CACHE.get(key)
        if entry is not None and (now - entry[0]) < _OBS_DESC_TTL:
            return dict(entry[1])
    return None


def _obs_describe(obs_conf, settings=None, fresh=False):
    """在 panel 层缓存 obs_control.describe 15 秒 避免冷启或重复进设置页阻塞握手"""
    if obs_conf is None or _obs_desc_stubbed():
        return obs_control.describe(obs_conf, settings=settings)
    key = _obs_desc_key(obs_conf, settings)
    if not fresh:
        cached = _peek_obs_describe(obs_conf, settings=settings)
        if cached is not None:
            return cached
    result = obs_control.describe(obs_conf, settings=settings)
    with _OBS_DESC_LOCK:
        _OBS_DESC_CACHE[key] = (time.monotonic(), dict(result))
    return result


def _codec_options(rules, found):
    return [{"value": k, "name": CODEC_NAMES.get(k, k), "ready": found is None or bool(found.get(k)),
             "why": f"这台电脑的显卡编不了 {CODEC_NAMES.get(k, k)}{CODEC_NEEDS.get(k, '')}"}
            for k in rules["encoders"]]


@bp.app_template_global("recording_settings")
def settings_view():
    """设置页"录像"一栏要显示的（_settings_recording.html）。首屏只读缓存，绝不同步启动内置 OBS。"""
    rules = recorder.load_rules()
    settings = app_settings.load()
    enabled = bool(settings.get(ENABLED_KEY))
    strategy = obs_control.strategy(settings)
    ffmpeg = _ffmpeg()  # 录完转 MP4、剪高光、缩略图要用
    obs_dir = _obs_dir()  # 录制策略"Evo"用内置 OBS 录（2026-11-30）
    # 首屏渲染只读持久化缓存 冷态交由前端异步请求 recording_probe
    found = encoders(obs_dir, run=False) if obs_dir and strategy == "evo" else None
    encoder_pending = bool(enabled and ffmpeg and obs_dir and strategy == "evo" and found is None)
    blocked = None
    if not ffmpeg:
        blocked = "找不到录像要用的组件（ffmpeg）"
    elif not obs_dir and strategy == "evo":
        blocked = NO_OBS
    elif found and not found.get(recorder.FALLBACK_CODEC):
        blocked = no_encoder_why(found)
    encoder = found.get(recorder.FALLBACK_CODEC) if found else None
    native = screen_size() or (1920, 1080)  # 原画面按屏幕分辨率估（全屏时游戏窗口就这么大）
    limit = limit_gb()
    opts = current_options(rules)
    estimates = {f"{size}|{fps}|{quality}|{codec}": estimate(rules, native, size, fps, quality, codec, limit)
                 for size in rules["sizes"] for fps in rules["fps"]
                 for quality in rules["bits_per_pixel"] for codec in rules["encoders"]}
    # 自定义码率只看 kbps：键是 custom|kbps（页面脚本选了自定义时这样查）
    estimates.update({f"{recorder.CUSTOM}|{kbps}": estimate(rules, native, opts["size"], opts["fps"], recorder.CUSTOM,
                                                            opts["codec"], limit, kbps) for kbps in rules["custom_kbps"]})
    # 画质下拉框每一档的字（四档后面写码率）按分辨率、帧数、编码格式变：先都算好，页面脚本换
    labels = {f"{size}|{fps}|{codec}": quality_labels(rules, native, size, fps, codec)
              for size in rules["sizes"] for fps in rules["fps"] for codec in rules["encoders"]}
    shown_labels = labels[f"{opts['size']}|{opts['fps']}|{opts['codec']}"]
    custom = opts["quality"] == recorder.CUSTOM
    base = folder()
    items, fav_paths = _entries_with_favorites()
    used = sum(r["size"] for r in items)
    protected_space = _protected_space_from_items(items, fav_paths, limit, one_match_bytes(rules, native))
    note = session.pop(NOTE_KEY, None)
    picked = highlights.choices(settings, rules)
    keep = highlights.keep_rules(settings)
    obs_conf = obs_control.saved_conf(settings)
    window_ok = not recorder.window_capture_has_border()
    source_choice = opts["source"] if window_ok else "desktop"
    devices_pending = mics_pending = obs_pending = False
    devices = mics = []
    if enabled and strategy == "evo":
        if PLAYBACK_DEVICES is not None:
            devices = device_options(settings)
        else:
            cached_dev = obs_engine.peek_audio_devices(0, 0)
            if cached_dev is not None:
                devices = device_options(settings, found=cached_dev)
            else:
                devices_pending = True
        if MICROPHONES is not None:
            mics = mic_options(settings)
        else:
            cached_mic = obs_engine.peek_audio_devices(1, 2)
            if cached_mic is not None:
                mics = mic_options(settings, found=cached_mic)
            else:
                mics_pending = True
    obs_state = None
    if strategy == "obs":
        if obs_conf is None or _obs_desc_stubbed():
            obs_state = _obs_describe(obs_conf, settings=settings)
        else:
            cached_obs = _peek_obs_describe(obs_conf, settings=settings)
            if cached_obs is not None:
                obs_state = cached_obs
            elif not obs_control.running():
                obs_state = _obs_describe(obs_conf, settings=settings)
            else:
                obs_pending = True
                obs_state = {"ok": False, "text": "正在检测 OBS 连接状态…"}
    probe_pending = bool(encoder_pending or devices_pending or mics_pending or obs_pending)
    return {
        # 剪高光（2026-11-21）：录制模式、高光包括哪些事件、每种事件前后录几秒（滑块）
        "mode": highlights.mode(settings), "modes": [{"value": k, "name": MODE_NAMES.get(k, k)} for k in highlights.MODES],
        "hl_events": [{"kind": k, "name": HIGHLIGHT_NAMES.get(k) or EVENTS.get(k, (k, ""))[0], "css": EVENTS.get(k, ("", ""))[1], **c}
                      for k, c in picked.items()],
        "hl_max": highlights.config(rules).get("max_seconds", 60),
        # 整局录像按条件保留（2026-12-04）：整局模式下可选只保留吃鸡 / 击杀≥N / 击倒 / 助攻，不满足则自动删整局
        "keep_rules": {
            "enabled": keep["enabled"],
            "preset": keep.get("preset"),
            "min_kills": keep["min_kills"],
            "min_kills_range": highlights.KEEP_MIN_KILLS_RANGE,
            "events": [{"kind": k, "name": highlights.KEEP_LABELS[k], "css": EVENTS.get(k, ("", ""))[1],
                        "on": k in keep["events"]} for k in highlights.KEEP_EVENTS],
        },
        "shown": bool(ffmpeg) or enabled,  # 没带 ffmpeg（GitHub 上的源码没编过）：没开着就整栏不显示（开着时照样显示，能关掉）
        "enabled": enabled, "blocked": blocked,
        "encoder_pending": encoder_pending,
        "devices_pending": devices_pending,
        "mics_pending": mics_pending,
        "obs_pending": obs_pending,
        "probe_pending": probe_pending,
        # 录制策略（2026-11-29）：选 OBS 时画质、声音、麦克风那几项不显示（OBS 里设置），下面写 OBS 连没连上
        "strategy": strategy, "strategies": [{"value": k, "name": STRATEGY_NAMES.get(k, k)} for k in obs_control.STRATEGIES],
        "start": recorder.start_point(settings), "start_desc": START_DESCS[recorder.start_point(settings)],
        "starts": [{"value": k, "name": START_NAMES.get(k, k)} for k in recorder.START_POINTS],
        # 录哪些模式（2026-12-04）：排位、匹配、外卡三个勾（名字和战绩页的模式一样，modes.LABELS）
        "game_modes": [{"value": k, "name": modes.LABELS[k], "on": k in recorder.wanted_modes(settings)}
                       for k in recorder.CHOOSABLE_MODES],
        "modes_desc": MODES_DESC,
        "obs": obs_state,
        "obs_read": obs_conf is not None,
        "encoder": f"{family_name(encoder)} 显卡" if encoder else None,
        "win10_note": WIN10_NOTE if not window_ok else None,
        "source": source_choice,
        "sources": [{"value": k, "disabled": k == "window" and not window_ok,
                     "name": f"{SOURCE_NAMES[k]}（Windows 10 上用不了）" if k == "window" and not window_ok else SOURCE_NAMES[k]}
                    for k in recorder.SOURCES],
        "recheck": bool(blocked and ffmpeg and obs_dir),  # 检测不过：开关下面放"重新检测"按钮
        "sizes": [{"value": k, "name": SIZE_NAMES.get(k, k)} for k in rules["sizes"]],
        "fps": rules["fps"],
        "qualities": [{"value": k, "name": shown_labels[k]} for k in [*rules["bits_per_pixel"], recorder.CUSTOM]],
        "quality_labels": labels, "kbps_choices": rules["custom_kbps"], "custom": custom,
        "codecs": _codec_options(rules, found),
        "hevc_decode_ready": recorder.ffmpeg_supports_decoder(ffmpeg, "hevc"),
        "audio_sources": [{"value": k, "name": AUDIO_SOURCE_NAMES.get(k, k)} for k in recorder.AUDIO_SOURCES],
        "devices": devices, "device_hint": DEVICE_HINT,
        "mics": mics,  # 录哪个麦克风（反馈版 #19）
        "mic_volume_range": recorder.MIC_VOLUME, "mic_test_seconds": MIC_TEST_SECONDS,
        "current": opts, "estimates": estimates,
        "estimate": estimates.get(f"{recorder.CUSTOM}|{opts['kbps']}" if custom
                                  else f"{opts['size']}|{opts['fps']}|{opts['quality']}|{opts['codec']}"),
        "limit": f"{limit:g}", "limit_range": LIMIT_RANGE,
        "count": len(items), "used": size_text(used), "free": _free_text(base),
        **protected_space,
        "folder": str(base), "custom_folder": bool(app_settings.get("recording_dir")),
        "move": recording_move.state(),
        "note": note if isinstance(note, dict) else None,
    }


@bp.get("/settings/recording-probe")
def recording_probe():
    """设置页录像栏异步探针 一次性回填编码器 音频设备 OBS 状态与最新空间占用"""
    fresh = request.args.get("fresh") == "1"
    rules = recorder.load_rules()
    settings = app_settings.load()
    enabled = bool(settings.get(ENABLED_KEY))
    strategy = obs_control.strategy(settings)
    ffmpeg = _ffmpeg()
    obs_dir = _obs_dir()
    found = encoders(obs_dir, run=enabled and bool(ffmpeg)) if obs_dir and strategy == "evo" else None
    blocked = None
    if not ffmpeg:
        blocked = "找不到录像要用的组件（ffmpeg）"
    elif not obs_dir and strategy == "evo":
        blocked = NO_OBS
    elif found and not found.get(recorder.FALLBACK_CODEC):
        blocked = no_encoder_why(found)
    encoder = found.get(recorder.FALLBACK_CODEC) if found else None
    devices = mics = []
    if enabled and strategy == "evo":
        dev_list = _playback_devices(fresh=fresh)
        mic_list = _microphones(fresh=fresh)
        devices = device_options(settings, found=dev_list)
        mics = mic_options(settings, found=mic_list)
    obs_conf = obs_control.saved_conf(settings)
    obs_state = _obs_describe(obs_conf, settings=settings, fresh=fresh) if strategy == "obs" else None
    base = folder()
    limit = limit_gb()
    native = screen_size() or (1920, 1080)
    items, fav_paths = _entries_with_favorites()
    used = sum(r["size"] for r in items)
    protected_space = _protected_space_from_items(items, fav_paths, limit, one_match_bytes(rules, native))
    resp = jsonify({
        "ok": True,
        "strategy": strategy,
        "enabled": enabled,
        "encoder": f"{family_name(encoder)} 显卡" if encoder else None,
        "encoder_pending": False,
        "blocked": blocked,
        "recheck": bool(blocked and ffmpeg and obs_dir),
        "codecs": _codec_options(rules, found),
        "devices": devices,
        "mics": mics,
        "obs": obs_state,
        "count": len(items),
        "used": size_text(used),
        "free": _free_text(base),
        **protected_space,
    })
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _playback_devices(fresh=False):
    if PLAYBACK_DEVICES is not None:
        return PLAYBACK_DEVICES()
    return obs_engine.playback_devices(fresh=fresh)


def _microphones(fresh=False):
    if MICROPHONES is not None:
        return MICROPHONES()
    return obs_engine.microphones(fresh=fresh)


def device_options(settings, found=None):
    """设置页"录哪个播放设备"的下拉框：第一项 Windows 默认（写着现在默认的是哪个），后面是正在用的播放设备；
    选过的设备现在没连着时也列出来（写"没连着"），免得玩家以为设置丢了。[{"value": 设备 ID 或 "", "name", "selected"}]。"""
    found = _playback_devices() if found is None else found
    return _device_list(found, *recorder.device_choice(settings))


def mic_options(settings, found=None):
    """设置页"麦克风设备"的下拉框（反馈版 #19），写法和 device_options 一样："Windows 默认（现在是：…）"写的是
    Windows 的默认通信设备，OBS 录默认麦克风用的就是它（obs_engine.microphones）。"""
    found = _microphones() if found is None else found
    return _device_list(found, *recorder.device_choice(settings, recorder.MIC_DEVICE_KEY))


def _device_list(found, chosen, chosen_name):
    default = next((d["name"] for d in found if d.get("default")), None)
    out = [{"value": "", "name": f"Windows 默认（现在是：{default}）" if default else "Windows 默认", "selected": not chosen}]
    out += [{"value": d["id"], "name": d["name"], "selected": d["id"] == chosen} for d in found]
    if chosen and not any(d["id"] == chosen for d in found):
        out.append({"value": chosen, "name": f"{chosen_name or chosen}（没连着，录的时候用 Windows 默认）", "selected": True})
    return out


class MicTest:
    """设置页的"测试麦克风"：用内置 OBS 录 MIC_TEST_SECONDS 秒默认麦克风（2026-11-30 用户定的，和对局里录的一样；
    obs_engine.MicCheck：先启动 OBS 约 1–2 秒，页面写"正在准备"，录的时候带实时音量），录完页面取回去按滑块的音量放。
    一次只录一段。录好的放临时文件夹，每次一个新文件夹（上一段可能还被播放占着，Windows 删不掉）。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.check, self.count = None, 0

    def clean(self, keep=None):
        """删掉以前的测试录音（被占着删不掉的跳过，下次再删）。"""
        for old in MIC_TEST_DIR.glob(f"evo_mic_test_{os.getpid()}_*"):
            if old != keep:
                shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)

    def start(self, device=""):
        """device：录哪个麦克风（""= Windows 默认）；现在没连着的录 Windows 默认，和对局里一样（obs_engine._check_device）。"""
        with self.lock:
            if self.check is not None and self.check.state in ("starting", "recording"):
                return "正在录，等这一段录完"
            obs_dir = _obs_dir()
            if obs_dir is None:
                return NO_OBS
            if device:
                ids = {d["id"] for d in _microphones()}
                device = device if not ids or device in ids else ""
            self.count += 1
            folder = MIC_TEST_DIR / f"evo_mic_test_{os.getpid()}_{self.count}"
            self.clean()
            self.check = (MIC_CHECK or obs_engine.MicCheck)(obs_dir, folder, MIC_TEST_SECONDS, device=device)
            self.check.start()
            return None

    @property
    def path(self):
        return self.check.path if self.check is not None else None

    def status(self):
        if self.check is None:
            return {"state": "idle"}
        status = self.check.status()
        if status["state"] == "recording":
            status["level"] = round(status.get("level", 0.0), 3)
        if status["state"] == "done" and not (self.path and self.path.exists()):
            return {"state": "idle"}
        return status


mic_test = MicTest()
atexit.register(mic_test.clean)


class RecordingTest:
    """设置页的试录。一次录一段，临时文件与对局录像分开。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.check = None
        self.prefix = f"evo_record_test_{os.getpid()}_"
        self.closing = False

    def clean(self, keep=None):
        for folder in RECORD_TEST_DIR.glob(f"{self.prefix}*"):
            if folder != keep:
                # 此处有意为之 Windows 播放占用临时目录时跳过 留待下次试录或退出清理
                shutil.rmtree(folder, ignore_errors=True)

    def start(self):
        with self.lock:
            if self.closing:
                return "Evo 正在退出"
            if self.check is not None and self.check.is_alive():
                return "正在试录，等这一段录完"
            self.clean()
            try:
                folder = Path(tempfile.mkdtemp(prefix=self.prefix, dir=RECORD_TEST_DIR))
            except OSError as e:
                log.info("试录结果：失败：无法创建临时目录（%s）", e)
                return "无法创建试录的临时目录"
            self.check = obs_engine.RecordingCheck(app_settings.load(), folder, DATA_DIR,
                                                   obs_dir=_obs_dir(), log=log.info)
            self.check.start()
            return None

    def stop(self, keep):
        with self.lock:
            return self.check is not None and self.check.stop(keep)

    def delete(self):
        with self.lock:
            check = self.check
            if check is None:
                return "当前没有可删除的试录"
            if check.state in ("starting", "recording", "saving"):
                return "正在试录，请先停止或取消"
            if check.state != "done" or check.path is None:
                return "当前没有可删除的试录"
            folder = check.folder
            path = check.path
        # 此处有意为之 锁外等待刚结束的线程退出并删除目录 避免状态刚切为 done 时误判仍在运行或文件锁重试阻塞查询
        if check.is_alive():
            check.join(timeout=0.5)
        if check.is_alive():
            return "正在试录，请先停止或取消"
        if not path.is_file():
            with self.lock:
                if self.check is check:
                    self.check = None
            return "当前没有可删除的试录"
        for attempt in range(5):
            try:
                shutil.rmtree(folder)
                break
            except FileNotFoundError:
                break
            except OSError:
                if attempt < 4:
                    time.sleep(0.05)
        if folder.exists():
            # 此处有意为之 Windows 播放句柄释放滞后时跳过残留 留待下次试录或退出清理
            shutil.rmtree(folder, ignore_errors=True)
        with self.lock:
            if self.check is check:
                self.check = None
        return None

    def close(self, timeout=None):
        wait = RECORD_TEST_CLOSE_TIMEOUT if timeout is None else timeout
        with self.lock:
            already_closing = self.closing
            self.closing = True
            check = self.check
            if check is not None:
                check.stop(keep=False)
        # 此处有意为之 仅首次关闭按超时等待 避免 evo_app 与 atexit 二次阻塞退出
        if check is not None and check.is_alive() and not already_closing:
            check.join(timeout=wait)
            if check.is_alive():
                log.warning("试录：退出时等待试录收尾超时（%.1f 秒），跳过等待", wait)
        keep = check.folder if check is not None and check.is_alive() else None
        self.clean(keep=keep)

    def status(self):
        with self.lock:
            return self.check.status() if self.check is not None else {"state": "idle"}


recording_test = RecordingTest()
atexit.register(recording_test.close)


def _done(where, text, error=False, reload=False, **extra):
    """存完一项（或没存上）：结果写在那一项下面。设置页改了就存（带 X-Evo-Fetch: 1，2026-11-28）时回 JSON、不刷新页面
    （reload：页面上别处也要变，脚本重新打开这一页）；不然记进 session（rec.note，只显示一次），跳回这一栏。"""
    if request.headers.get("X-Evo-Fetch") == "1":
        return jsonify({"ok": not error, "text": text, "reload": reload}), (400 if error else 200)
    session[NOTE_KEY] = {"where": where, "text": text, "error": error, **extra}
    return redirect(url_for("settings.page") + "#h-video")


@bp.post("/settings/recording")
def toggle():
    """打开、关掉录像。打开时先看有没有 ffmpeg、内置 OBS，检测显卡硬件编码器，都有才打开。"""
    on = request.form.get("on") == "1"
    if on:
        ffmpeg = _ffmpeg()
        own_obs = obs_control.strategy(app_settings.load()) == "obs"
        # 开关下面的这几句 2026-11-29 用户改的（以前是"打开了：从下一局开始录……""关掉了：以后不录……""打不开：……"）
        if not ffmpeg or (not own_obs and not _obs_dir()):
            return _done("toggle", "无法开启", error=True)  # 开关下面一直写着原因（找不到 ffmpeg / 内置 OBS），这里不重复
        found = None if own_obs else check_encoders(_obs_dir())  # 用玩家自己的 OBS 录：不用检测
        if found is not None and not found.get(recorder.FALLBACK_CODEC):
            return _done("toggle", "无法开启：" + (found.get("why") or "这台电脑上没有能用的显卡硬件编码器"), error=True)
    app_settings.set_value(ENABLED_KEY, on)
    return _done("toggle", "已开启" if on else "已关闭")


@bp.post("/settings/recording/recheck")
def recheck():
    """重新检测显卡硬件编码器：检测不过时开关下面有这个按钮（2026-11-28：玩家更新了驱动以后点，不用等 ffmpeg 换了）。"""
    ffmpeg, obs_dir = _ffmpeg(), _obs_dir()
    if not ffmpeg:
        return _done("toggle", "找不到录像要用的组件（ffmpeg）", error=True)
    if not obs_dir:
        return _done("toggle", NO_OBS, error=True)
    found = check_encoders(obs_dir)
    if found.get("busy"):
        return _done("toggle", found["why"], error=True)
    encoder = found.get(recorder.FALLBACK_CODEC)
    if not encoder:
        return _done("toggle", "重新检测了一遍，依旧无法使用", error=True)
    return _done("toggle", f"检测通过：这台电脑用 {family_name(encoder)} 显卡编码，现在可以正常录制")


@bp.post("/settings/recording/strategy")
def save_strategy():
    """录制策略：Evo（内置 OBS 录）/ OBS（用玩家自己的 OBS 录，2026-11-29）。设置页改了就存，存好了页面重新打开（要显示、藏起几项）。"""
    value = request.form.get("strategy")
    if value not in obs_control.STRATEGIES:
        return _done("strategy", "没保存：选项不对，刷新一下页面再试", error=True)
    app_settings.set_value(obs_control.STRATEGY_KEY, value)
    if value == "obs":  # 2026-11-29 用户改的说法
        return _done("strategy", "已更改为使用自己的 OBS 软件录制：画质、声音和其他参数请直接在 OBS 里设置", reload=True)
    # 改回 Evo 只写"已保存"（和别的设置改了就存一样）：原来那句"已更改为使用 Evo 自研方案录制"2026-11-30 用户去掉了（里面是内置 OBS 了）
    return _done("strategy", "已保存", reload=True)


@bp.post("/settings/recording/start")
def save_start():
    """从哪里开始录：跳伞时（默认）/ 选传奇时（2026-12-01 用户要的）。设置页改了就存，从下一局开始生效；下面那行说明跟着换。"""
    value = request.form.get("start")
    if value not in recorder.START_POINTS:
        return _done("start", "没保存：选项不对，刷新一下页面再试", error=True)
    app_settings.set_value(recorder.START_KEY, value)
    return _done("start", "已保存，从下一局开始生效", reload=True)


@bp.post("/settings/recording/source")
def save_source():
    """录制画面：只录 Apex 的窗口（窗口采集，默认，仅 Windows 11）/ 录整个屏幕（桌面复制，游戏所在的那块）。改了就存，从下一局开始生效。"""
    value = request.form.get("source")
    if value not in recorder.SOURCES:
        return _done("source", "没保存：选项不对，刷新一下页面再试", error=True)
    if value == "window" and recorder.window_capture_has_border():
        return _done("source", "没保存：Windows 10 上只抓窗口时屏幕上会有一圈黄框（系统画的，关不掉）", error=True)
    app_settings.set_value(recorder.SOURCE_KEY, value)
    return _done("source", "已保存，从下一局开始生效")


@bp.post("/settings/recording/modes")
def save_modes():
    """录哪些模式：排位 / 匹配 / 外卡三个勾（2026-12-04 网友 PR #39 加的，比如只录排位），默认全勾。改了就存，从下一局开始生效。
    认不出模式的局照常录（2026-12-05 维护者定的），所以没有"其他"这个勾。
    全勾上时不记（和没设过一样：以后加了新模式也录）；一个都不勾存不上（要不录就关掉录像），页面重新打开、勾回存着的。"""
    picked = request.form.getlist("modes")
    if any(m not in recorder.CHOOSABLE_MODES for m in picked):
        return _done("modes", "没保存：选项不对，刷新一下页面再试", error=True)
    if not picked:
        return _done("modes", "没保存：至少要勾一种模式", error=True, reload=True)
    chosen = [m for m in recorder.CHOOSABLE_MODES if m in picked]  # 按页面上的顺序存
    app_settings.set_value(recorder.MODES_KEY, None if len(chosen) == len(recorder.CHOOSABLE_MODES) else chosen)
    return _done("modes", "已保存，从下一局开始生效")


@bp.post("/settings/recording/obs/read")
def read_obs():
    """"从 OBS 读取"（2026-11-29 用户要的按钮）：读 OBS 自己存的控制接口设置（端口、密码），存进设置；OBS 开着就试着连。
    只读 OBS 的设置文件，不改它；控制接口没打开时告诉玩家在 OBS 里怎么打开。以实际连上为准（obs_control.find_settings：
    12-01 玩家用便携版 OBS，读到的是一份旧设置，明明连上了还说"控制接口还没打开"）。"""
    found = obs_control.find_settings(app_settings.load())
    if found is None:
        return _done("obs", "没找到 OBS 的设置：装了 OBS 吗？要 28 以上的版本（2022 年 8 月以后的）", error=True)
    app_settings.set_value(obs_control.CONF_KEY, found["conf"])
    _invalidate_obs_desc_cache()
    if found["version"] is not None:
        return _done("obs", f"读到了，已连上 OBS {found['version']}".rstrip())
    if not found["enabled"]:
        return _done("obs", f"读到了，但 OBS 的控制接口还没打开：{obs_control.ENABLE_HINT}，点\"确定\"以后再点一次\"从 OBS 读取\"",
                     error=True)
    if found["error"] is None:
        return _done("obs", "读到了。OBS 现在没开着，Apex 启动时 Evo 会帮你打开")
    return _done("obs", f"读到了，但连不上：{found['error']}", error=True)


def family_name(encoder):
    """obs_nvenc_h264_tex → NVIDIA（内置 OBS 的编码器名）；h264_nvenc → NVIDIA（ffmpeg 的，以前检测记下的）。"""
    return FAMILY_NAMES.get(obs_engine.family(encoder) or encoder.rsplit("_", 1)[-1], encoder)


@bp.post("/settings/recording/quality")
def save_quality():
    rules = recorder.load_rules()
    form = request.form
    size, fps, quality, codec = form.get("size"), form.get("fps", type=int), form.get("quality"), form.get("codec")
    kbps = form.get("kbps", type=int)  # 画质选自定义时的码率（2026-11-28）
    audio_source = form.get("audio_source", recorder.Options.audio_source)
    if size not in rules["sizes"] or fps not in rules["fps"] or quality not in [*rules["bits_per_pixel"], recorder.CUSTOM] \
            or codec not in rules["encoders"] or audio_source not in recorder.AUDIO_SOURCES \
            or (quality == recorder.CUSTOM and kbps not in rules["custom_kbps"]):
        return _done("quality", "没保存：选项不对，刷新一下页面再试", error=True)
    if kbps in rules["custom_kbps"]:  # 没选自定义时也记下码率框里的数：下次选自定义时还是它
        app_settings.set_value("recording_kbps", kbps)
    # 问内置 OBS 的检测结果（0.7.7 这里漏改、还传着 ffmpeg 的路径：拿它当 OBS 的文件夹建设置文件夹出错，
    # 画质、声音一项都存不上，页面上只写"没保存"；反馈版 #5、#13，2026-12-01）
    found = encoders(_obs_dir(), run=True)
    if found and found.get("busy"):
        return _done("quality", "没保存：" + found["why"], error=True)
    if found and not found.get(codec):
        return _done("quality", f"没保存：这台电脑的显卡编不了 {CODEC_NAMES.get(codec, codec)}", error=True)
    device = form.get("audio_device")
    if device is not None:  # 录哪个播放设备（2026-12-02）：""= Windows 默认；只认列出来的（或原来选的、现在没连着的）
        names = {o["value"]: o["name"] for o in device_options(app_settings.load())}
        if device not in names:
            return _done("quality", "没保存：这个播放设备现在没有了，刷新一下页面再选", error=True)
    for key, value in (("recording_size", size), ("recording_fps", fps), ("recording_quality", quality),
                       ("recording_codec", codec), ("recording_audio_source", audio_source)):
        app_settings.set_value(key, value)
    if device is not None and device != recorder.device_choice(app_settings.load())[0]:
        found = {d["id"]: d["name"] for d in _playback_devices()}
        app_settings.set_value(recorder.AUDIO_DEVICE_KEY, {"id": device, "name": found.get(device, "")} if device else None)
    return _done("quality", "保存了：从下一局开始按这个录")


@bp.post("/settings/recording/highlights")
def save_highlights():
    """录制模式、高光包括哪些事件、每种事件前后录几秒，一起保存（玩家改的存 settings.json，默认在 config/recording.json）。
    页面上改动时自动以 X-Evo-Fetch: 1 异步保存（不刷新页面）；reset=1（高级选项里的"恢复默认"）：秒数改回默认，勾的照表单上的。
    只录高光时至少要勾一种。"""
    is_fetch = request.headers.get("X-Evo-Fetch") == "1"

    def fail(msg):
        if is_fetch:
            return jsonify({"ok": False, "error": msg}), 400
        return _done("highlights", msg, error=True)

    rules = recorder.load_rules()
    cfg = highlights.config(rules)
    form, top = request.form, cfg.get("max_seconds", 60)
    mode = form.get("mode")
    if mode not in highlights.MODES:
        return fail("没保存：选项不对，刷新一下页面再试")
    reset = bool(form.get("reset"))
    picked = {}
    for kind, default in cfg["events"].items():
        seconds = {}
        for key in ("before", "after"):
            value = default[key] if reset else form.get(f"{key}_{kind}", type=float)
            if value is None or not 0 <= value <= top:
                return fail(f"没保存：前后几秒要在 0 到 {top} 之间")
            seconds[key] = int(value) if value == int(value) else value
        picked[kind] = {"on": form.get(f"on_{kind}") == "1", **seconds}
    if mode == "highlights" and not any(c["on"] for c in picked.values()):
        return fail("没保存：只录高光时至少要勾一种事件")
    app_settings.set_value(highlights.MODE_KEY, mode)
    app_settings.set_value(highlights.CHOICES_KEY, picked)
    text = "每种事件前后录几秒改回默认了" if reset else ("保存了：从下一局开始只录高光" if mode == "highlights" else "保存了")
    if is_fetch:
        return jsonify({"ok": True, "text": text, "picked": picked})
    return _done("highlights", text)


@bp.post("/settings/recording/keep")
def save_keep():
    """整局录像的保留条件（2026-12-04）：keep_mode=all（全部保留）/ wins（只保留吃鸡局，2026-12-08）/
    filtered（只保留满足任一条件的局）。filtered 时至少要勾一种条件（吃鸡 / 有击杀 / 有击倒 / 有助攻），
    min_kills 限在 KEEP_MIN_KILLS_RANGE。wins 是预设：存成普通规则（enabled=True、events=["champion"]），
    只多一个 preset 字段记来源——玩家不用先选"满足条件"再手动取消勾"有击杀"。"""
    is_fetch = request.headers.get("X-Evo-Fetch") == "1"

    def fail(msg):
        if is_fetch:
            return jsonify({"ok": False, "error": msg}), 400
        return _done("keep", msg, error=True)

    form = request.form
    keep_mode = form.get("keep_mode")
    if keep_mode not in ("all", "wins", "filtered"):
        return fail("没保存：选项不对，刷新一下页面再试")
    lo, hi = highlights.KEEP_MIN_KILLS_RANGE
    min_kills = form.get("min_kills", type=int)
    if min_kills is None:
        min_kills = highlights.keep_rules(app_settings.load())["min_kills"]
    if not lo <= min_kills <= hi:
        return fail(f"没保存：最少击杀数要在 {lo} 到 {hi} 之间")
    picked = [k for k in highlights.KEEP_EVENTS if form.get(f"keep_{k}") == "1"]
    if keep_mode == "filtered" and not picked:
        return fail("没保存：按条件保留时至少要勾一项")
    if keep_mode == "wins":
        saved = {"enabled": True, "events": list(highlights.KEEP_PRESET_EVENTS["wins"]),
                 "min_kills": min_kills, "preset": "wins"}
    else:
        saved = {"enabled": keep_mode == "filtered",
                 "events": picked or list(highlights.KEEP_DEFAULT_EVENTS),
                 "min_kills": min_kills}
    app_settings.set_value(highlights.KEEP_RULES_KEY, saved)
    if keep_mode == "wins":
        text = f"已保存：从下一局开始只保留{highlights.describe_keep(saved)}的整局录像"
    elif saved["enabled"]:
        text = f"已保存：从下一局开始只保留满足「{highlights.describe_keep(saved)}」的整局录像"
    else:
        text = "已保存：整局录像恢复为全部保留"
    if is_fetch:
        return jsonify({"ok": True, "text": text, "rules": saved})
    return _done("keep", text)


@bp.post("/settings/recording/mic")
def save_mic():
    """录不录麦克风（开关）。开关自己写着已开启 / 已关闭，下面不另写结果（2026-11-21 用户删了"打开了：从下一局开始录麦克风"）。"""
    app_settings.set_value("recording_mic", request.form.get("on") == "1")
    return redirect(url_for("settings.page") + "#h-video")


@bp.post("/settings/recording/mic-volume")
def save_mic_volume():
    """麦克风音量滑块：松手时页面用脚本提交（不刷新页面），回答存下的值；没有脚本时跳回设置页。"""
    lo, hi, _ = recorder.MIC_VOLUME
    value = request.form.get("volume", type=int)
    if value is None or not lo <= value <= hi:
        if request.headers.get("X-Evo-Fetch") == "1":
            return jsonify({"ok": False}), 400
        return _done("mic", f"没保存：音量要在 {lo}% 到 {hi}% 之间", error=True)
    app_settings.set_value("recording_mic_volume", value)
    if request.headers.get("X-Evo-Fetch") == "1":
        return jsonify({"ok": True, "volume": value})
    return _done("mic", "保存了")


@bp.post("/settings/recording/mic-device")
def save_mic_device():
    """录哪个麦克风（反馈版 #19，2026-12-05）：改了就存（data-autosave）。""= Windows 默认；只认下拉框里列出来的
    （正在用的麦克风，或原来选的、现在没连着的）。"""
    device = request.form.get("device", "")
    if device not in {o["value"] for o in mic_options(app_settings.load())}:
        return _done("mic", "没保存：这个麦克风现在没有了，刷新一下页面再选", error=True)
    if device != recorder.device_choice(app_settings.load(), recorder.MIC_DEVICE_KEY)[0]:
        found = {d["id"]: d["name"] for d in _microphones()}
        app_settings.set_value(recorder.MIC_DEVICE_KEY, {"id": device, "name": found.get(device, "")} if device else None)
    return _done("mic", "保存了：从下一局开始录这个麦克风")


@bp.post("/settings/recording/mic-test")
def start_mic_test():
    """开始测试麦克风：录 MIC_TEST_SECONDS 秒。回答 {ok, seconds} 或 {ok: false, error}。
    录下拉框里现在选的那个麦克风（页面带上 device；没带时录设置里存的）。"""
    device = request.form.get("device")
    if device is None or device not in {o["value"] for o in mic_options(app_settings.load())}:
        device = recorder.device_choice(app_settings.load(), recorder.MIC_DEVICE_KEY)[0]
    problem = mic_test.start(device)
    if problem:
        return jsonify({"ok": False, "error": problem})
    return jsonify({"ok": True, "seconds": MIC_TEST_SECONDS})


@bp.get("/settings/recording/mic-test")
def mic_test_status():
    """测试录到哪了：{state: starting（内置 OBS 在启动）/ recording（还剩几秒、音量 0–1）/ done / error / idle}。"""
    return jsonify(mic_test.status())


@bp.get("/settings/recording/mic-test-audio")
def mic_test_audio():
    """测试录好的那一段（内置 OBS 录的 MP4：画面是空的，声音是 AAC）：页面取回去按滑块的音量放。"""
    if mic_test.status()["state"] != "done":
        abort(404)
    return send_file(mic_test.path, mimetype="audio/mp4", max_age=0)


@bp.post("/settings/recording/test")
def start_record_test():
    problem = recording_test.start()
    if problem:
        return jsonify({"ok": False, "error": problem})
    return jsonify({"ok": True})


@bp.post("/settings/recording/test/stop")
def stop_record_test():
    keep = request.form.get("keep")
    if keep not in ("0", "1"):
        return jsonify({"ok": False, "error": "请选择保存或丢弃试录"}), 400
    if not recording_test.stop(keep == "1"):
        return jsonify({"ok": False, "error": "当前没有正在录制的试录"})
    return jsonify({"ok": True})


@bp.post("/settings/recording/test/delete")
def delete_record_test():
    problem = recording_test.delete()
    if problem:
        return jsonify({"ok": False, "error": problem})
    return jsonify({"ok": True})


@bp.post("/settings/recording/test/open-folder")
def open_record_test_folder():
    with recording_test.lock:
        check = recording_test.check
        path = check.path if check is not None and check.state == "done" else None
    # 此处有意为之 锁外校验文件与调资源管理器 避免阻塞试录状态查询
    if path is None or not path.is_file():
        return jsonify({"ok": False, "error": "当前没有可打开的试录文件"})
    try:
        _open_file_location(path.resolve())
    except OSError:
        log.warning("试录：打不开试录所在目录", exc_info=True)
        return jsonify({"ok": False, "error": "无法打开试录所在目录"})
    return jsonify({"ok": True})


@bp.get("/settings/recording/test")
def record_test_status():
    return jsonify(recording_test.status())


@bp.get("/settings/recording/test-video")
def record_test_video():
    with recording_test.lock:
        check = recording_test.check
        path = check.path if check is not None and check.state == "done" else None
    # 此处有意为之 锁外校验与发送视频 避免 Range 播放持锁阻塞试录状态查询与停止
    if path is None or not path.is_file():
        abort(404)
    try:
        return send_file(path, mimetype="video/mp4", conditional=True, max_age=0)
    except (FileNotFoundError, PermissionError):
        abort(404)


@bp.post("/settings/recording/limit")
def save_limit():
    gb = request.form.get("gb", type=float)
    lo, hi = LIMIT_RANGE
    if gb is None or not lo <= gb <= hi:
        return _done("limit", f"没保存：要填 {lo} 到 {hi} 之间的数", error=True)
    app_settings.set_value("recording_limit_gb", int(gb) if gb == int(gb) else gb)
    used = sum(r["size"] for r in entries())
    # 画质下面那一行"硬盘上限 30 GB 约能存 38 局"按上限算：改了就存时页面重新打开一次（reload）
    if used > gb * 2 ** 30:  # 现在不删（和平时一样，录完一局才删）：先说清楚
        return _done("limit", f"保存了。现在的录像共 {size_text(used)}，超过了上限：录完下一局时会从最旧的删起，跳过已收藏的录像和快速剪辑", reload=True)
    return _done("limit", "保存了", reload=True)


@bp.post("/settings/recording/folder")
def save_folder():
    """换保存位置（reset=1：回到数据文件夹里的 recordings）。已经录好的不搬，说清楚还在哪。"""
    old = folder()
    if request.form.get("reset"):
        app_settings.set_value("recording_dir", None)
    else:
        raw = (request.form.get("folder") or "").strip().strip('"')
        problem = folder_problem(raw)
        if problem:
            return _done("folder", problem, error=True, chosen=raw)  # 填的留在输入框里，改一改再保存
        app_settings.set_value("recording_dir", None if _same(raw, DATA_DIR / "recordings") else str(Path(raw)))
    if _same(old, folder()):
        return _done("folder", "保存位置没变")
    _invalidate_entries_cache()
    left = len(_videos(old))
    text = "改回默认位置了" if request.form.get("reset") else "保存了"
    text += "：从下一局开始存到这里"
    if left:
        text += (f"。原来的 {left} 个录像没有搬，还在 {old}；若手动搬运，请直接搬运整个 YYYY-MM（按月份）和 highlights 文件夹"
                 "（含隐藏的 .json、.favorite 旁车文件），切勿只复制 .mp4，否则事件时间轴、高光关联与收藏标记会丢失")
    return _done("folder", text, reload=True)


def _recording_busy_reason():
    """正在试录、对局录像或已有迁移任务进行中时返回拒绝原因，否则返回 None。"""
    if RECORDING_BUSY is not None:
        return RECORDING_BUSY()
    if recording_test.status().get("state") in ("starting", "recording", "saving"):
        return "正在试录，请先停止试录后再迁移录像"
    hooks = getattr(data_move, "_hooks", None)
    if app_settings.get(ENABLED_KEY) and hooks is not None and hooks["game_running"]():
        return "正在运行游戏且已开启录像，请等对局结束并关闭游戏后再迁移"
    if recording_move.busy():
        return "正在迁移录像，请稍候"
    return None


def _move_target_from_request():
    if request.form.get("reset"):
        return str(DATA_DIR / "recordings")
    return (request.form.get("folder") or "").strip().strip('"')


@bp.post("/settings/recording/move/check")
def check_recording_move():
    """预检旧录像迁移：返回待搬迁文件数、总大小、目标盘余量、冲突与忙碌状态。"""
    raw = _move_target_from_request()
    info = recording_move.check(raw, current=folder(), exe_dir=EXE_DIR)
    blocked = _recording_busy_reason()
    info["blocked"] = blocked
    info["total_text"] = size_text(info["total_bytes"]) if info["total_bytes"] else "0 MB"
    info["free_text"] = size_text(info["free_bytes"]) if info["free_bytes"] is not None else None
    ok = not info["problem"] and not blocked
    return jsonify({"ok": ok, **info}), (200 if ok else 400)


@bp.post("/settings/recording/move/start")
def start_recording_move():
    """启动后台旧录像迁移；正在录像或试录中直接拒绝。"""
    blocked = _recording_busy_reason()
    if blocked:
        return jsonify({"ok": False, "error": blocked}), 409
    raw = _move_target_from_request()
    try:
        state = recording_move.start(raw, current=folder(), exe_dir=EXE_DIR, default_dir=DATA_DIR / "recordings")
    except recording_move.MoveError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    _invalidate_entries_cache()
    return jsonify({"ok": True, "state": state})


@bp.get("/settings/recording/move/progress")
def recording_move_progress():
    """轮询旧录像后台迁移进度。"""
    return jsonify(recording_move.state())
