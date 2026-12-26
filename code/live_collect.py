"""实战采集（模型的主循环）：打游戏时在后台运行，按画面识别、记录每一局。流程和
规则见 docs/对局全流程图.md。

只截屏，不碰游戏（唯一的例外：读 Apex 自己的视频设置文件，知道游戏画面是 16:9、16:10、4:3 还是 5:4；文件里的只当初值，
一直拿游戏画面核对，见 game_aspect.py）。
截屏见 wgc_capture.py（2026-12-02 起：默认截整个主显示器，见 capture.py：dxcam，双显卡的笔记本上先把 Evo 设成「节能」，
还不行改用 mss；设置页"截屏方式"可以改成只抓 Apex 的窗口，记录中途改了几秒内换过去）。拿不到新画面时沿用上一张，
连续 2 分钟没有新画面在日志里写一行（截屏卡住了？见 StaleWatch），截到的新画面连续 1 分钟全黑也写一行（见 BlackWatch）；
dxcam 自己的警告也写进日志；截屏出错时同一种错 1 分钟只写一次（见 GrabErrors）；
对局中很久没看到游戏、Apex 却在前台时写一行并重建截屏对象（截到的不是游戏画面？见 NoGameWatch；Evo 自己卡住的时间不算）；
处理一张画面特别慢时写一行慢在哪几步（见 SlowFrames）。
每截一张，先判断是哪个画面（见 screens.py：先比外观，几毫秒；像了才用识别引擎读关键字确认，
停在同一个画面上、关键字那一块没变就不再读），
再交给对应的部分。识别引擎（OCR）用到时才加载，闲置 2 分钟后释放；对局中交火时一律不用引擎（原则 3）：
- 大厅：读玩家名、段位和段内分数，连续两次一样就记下，并用它校准前后两次大厅之间各局的 RP（见 lobby.py、calibration.py）。
  回到大厅也算上一局结束
- 开局画面：上一局收尾；读本局的模式和地图（见 match_start.py），两项都读到就不再读
- 选角色等别的画面、对局中：都不是上面这些画面。左下角认得出自己的传奇 = 自己的界面：认自己和队友的传奇、
  记下存活 / 倒地 / 成盒，右上角那一块存在内存里（见 in_match.py、hud.py）。对局中截图加快到每 0.3 秒一张
- 淘汰画面（"排名第 X"）、冠军横幅（"捍卫者"）、总结页、经验值页、右下角的"返回大厅"按钮（小队已淘汰，比如全队被淘汰后观战对手；
  自己先成盒、队友还活着时没有这个按钮）：这一局结束了。对局中存下的右上角（击杀、助攻、老板分、伤害、RP、剩余小队数）
  和队友名字等回到大厅、下一局开局时再读，交给 PostMatch（见 in_match.py）
  - 淘汰画面：读名次，读到就不再读（见 eliminated.py）；冠军横幅：记第 1 名
  - 总结页：改成每 0.3 秒检查一次，读全了就存一局（见 SummaryWatcher；没变的项不重读）。左右两张卡片上的队友
    （见 teammates.py）、中间卡片上自己的名字、顶部是不是"捍卫者"先把截图留着，回到大厅、下一局开局时再读（2026-11-01）
  - 经验值页：每 0.3 秒截一张，离开时识别最后一帧（数字有动画，最后一帧才是最终结果），补上 RP、段位
  - 停在总结页、还没存下时只读总结页（2026-10-27 用户决定：笔记本上读一次要好几秒，玩家常常没等读完就离开了）：
    对局中存下的右上角见上；从经验值页切到总结页时，经验值页的最后一帧先留着，总结页存下了（或者离开了）再读
- 各来源读到的数都记进 readings 表，每一项最后用哪个来源的数见 post_match.py（总结页、经验值页读得清楚时以它们为准，
  没有时用对局中的）
- 录像（见 match_recording.py、recorder.py；设置里打开才录，默认关）：一局开始用独立的 ffmpeg 进程录，倒地、成盒等记进事件，
  结束后在后台拼成 MP4。识别照旧用 dxcam 截图，和录像各抓各的
- 提示音（见 SoundCues、sounds.py；设置页能关）：小队打完了响一声提醒去总结页，总结页读完了响一声，经验值页读全了响一声
- 读结算画面、大厅时不让 Windows 降频（见 FullSpeed）：笔记本上识别可能慢 10 倍以上，玩家等不到提示音就离开了

数据存在数据文件夹（见 paths.py；用源码运行时就是项目文件夹）的 data/evo.db（用 python code/storage.py 查看），
截图存在 captures/live/<开始时间>/<画面类型>/（summary、xp、hud……，见 screenshots.SHOT_TYPES）。截图留不留见 screenshots.py：
- 默认识别完就删：只存总结页、经验值页（离开前最后一帧），一局结束时只留总结页截图（转成 JPG）和"待确认"的局要用的
- 保留全部截图（攒测试集用；用源码运行时永远保留全部）：经验值页、开局画面、大厅、淘汰画面、冠军横幅也存，
  进入时一张、离开前最后一帧一张；每局结束时还存最后一张自己的界面（hud_时间_last.png，校准对局中的区域用）
- 设置页的"保留全部截图"开关：每局结束时看一眼，改了从下一局开始生效（见 collect 里的 round_end）
每 5 分钟和记录结束时，日志里写一行 CPU、内存占用（方便实测对局中每 0.3 秒一张对 CPU 的影响）；每 5 分钟那一行下面
再写一行"电脑："：可用内存、显存、各块显卡忙不忙、Apex 和内置 OBS 的 CPU、内存（system_load.py，查"开录像卡"用）。
每局对局中 Evo 全部进程的 CPU、内存记进最近 10 局（总览页的「Evo 占用」、匿名统计用，见 evo_usage.py）。

运行：python code/live_collect.py
停止：在终端按 Ctrl+C，或到达 --minutes 设定的时长后自动停止
"""

import argparse
import gc
import sqlite3
import time
import traceback
from datetime import datetime
from functools import partial
from pathlib import Path
from time import perf_counter, process_time  # 单独导入：测试会把本文件的 time 换成假时钟，这两个仍是真的

import cv2

import account_store
import calibration
import capture
import evo_usage
import game_accounts
import game_window
import layout
import match_recording
import modes
import game_lang
import ranks
import recording_accounts
import screenshots
import season_import
import sounds
import storage
import system_load
import wgc_capture
try:
    import observer_mode
except ImportError:
    observer_mode = None
from eliminated import read_eliminated
from game_aspect import MEMORY_NAME as ASPECT_MEMORY, AspectGuess, AspectWatcher, name as aspect_name
from hud import Hud
from in_match import END_SCREENS, STATE_ALIVE, STATE_DEAD, STATE_KNOCKED, InMatchWatcher
from lobby import LobbyReader, LobbyWatcher
from match_start import read_match_start
from ocr import SMALL_CROP_PARAMS, LazyEngine, load_config
from pack_watcher import PackWatcher
from paths import CAPTURES_DIR
from player_name import PlayerNameReader
from post_match import SAME_MATCH_SECONDS, SOURCE_CHAMPION, SOURCE_SUMMARY, PostMatch
from process_info import memory_mb, set_full_speed, set_low_priority
from screens import GameScreens
from status_log import StatusTracker
from summary_page import (KEY_FIELDS, detect_mode, is_champion, read_summary, show, skip_fields, summary_problems,
                          summary_readings, summary_to_match)
from teammates import describe, read_teammates
from ui_calibration.live_auto import CORE_READY_MESSAGE, LiveCalibrationManager
from ui_calibration.resolver import FAILURE_THRESHOLD, RoiResolver, is_official_aspect
from xp_page import numbers_moved, numbers_snapshot, read_rp, read_xp

LATE_FIELDS = ("placement", "squad_kills")  # 总结页上晚 1–2 秒才滑进来的项
STUCK_SECONDS, STUCK_READS = 4, 4  # 总结页看了这么多秒、读了这么多次还没读全：这套区域读不出来，换另一套
ROI_CHECK_SECONDS = 2  # 隔多久看一次校准配置有没有变
MODEL_IDLE_SECONDS = 120  # 识别模型闲置这么久就释放
NO_SCREEN_WARNING_MINUTES = 45  # 这么久一个画面都没认出来，在日志里提醒（可能是游戏更新了界面，参照图过时了）
STALE_WARNING_MINUTES = 2  # 这么久一张新画面都没截到，在日志里写一行（截屏卡住了，或者切出去了、屏幕没动；见 StaleWatch）
BLACK_WARNING_SECONDS = 60  # 截到的新画面这么久都是全黑，在日志里写一行（截到的多半不是游戏；见 BlackWatch）
GRAB_ERROR_REPEAT_SECONDS = 60  # 同一种截屏错误这么久只写一次（见 GrabErrors）
NO_GAME_MINUTES = 3  # 对局中这么久没看到游戏、Apex 却在前台：截到的多半不是游戏画面（见 NoGameWatch）
NO_GAME_ASK_SECONDS = 30  # 那时最多每隔这么久问一次 Apex 在不在前台（问一次要列一遍进程）
NO_GAME_GAP_SECONDS = 5  # 两张之间隔得比这还久（Evo 自己卡住、没在看画面）：这一段最多算这么多秒"没看到游戏"
SLOW_FRAME_SECONDS = 10  # 处理一张画面超过这么久：日志写一行慢在哪几步（见 SlowFrames）
USAGE_EVERY_SECONDS = 300  # 每隔这么久在日志里写一行 CPU、内存占用
HEARTBEAT_SECONDS = 25  # 采集主循环心跳间隔（供托盘程序检测卡住的子进程）
DB_LOCK_RETRIES = (0.1, 0.25, 0.5)  # 数据库被暂时占用时的退避重试间隔
DB_LOCK_LOG_REPEAT_SECONDS = 30  # 数据库占用告警节流间隔


def _is_sqlite_busy(err):
    if not isinstance(err, sqlite3.OperationalError):
        return False
    msg = str(err).lower()
    return "locked" in msg or "busy" in msg


class _RetryingConnection:
    """包装 sqlite3.Connection，对短暂锁冲突做有界退避重试，非锁错误立即抛出。"""

    def __init__(self, conn, log=None, retries=DB_LOCK_RETRIES, sleep=None, clock=None):
        self._conn = conn
        self._log = log or (lambda _msg: None)
        self._retries = retries
        self._sleep = sleep if sleep is not None else (lambda s: time.sleep(s))
        self._clock = clock if clock is not None else (lambda: time.monotonic())
        self._last_warn = None

    def _warn(self, message):
        now = self._clock()
        if self._last_warn is None or now - self._last_warn >= DB_LOCK_LOG_REPEAT_SECONDS:
            self._last_warn = now
            self._log(message)

    def _call(self, name, *args, **kwargs):
        fn = getattr(self._conn, name)
        for attempt in range(len(self._retries) + 1):
            try:
                return fn(*args, **kwargs)
            except sqlite3.OperationalError as err:
                if not _is_sqlite_busy(err) or attempt >= len(self._retries):
                    raise
                delay = self._retries[attempt]
                self._warn(f"⚠ 数据库暂时被占用（{err}），{delay:.2f}s 后重试（第 {attempt + 1} 次）")
                self._sleep(delay)

    def execute(self, *args, **kwargs):
        return self._call("execute", *args, **kwargs)

    def executemany(self, *args, **kwargs):
        return self._call("executemany", *args, **kwargs)

    def executescript(self, *args, **kwargs):
        return self._call("executescript", *args, **kwargs)

    def commit(self):
        return self._call("commit")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self._conn.rollback()
        return False

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _connect_with_retry(db_path, log):
    for attempt in range(len(DB_LOCK_RETRIES) + 1):
        try:
            raw = storage.connect(db_path)
            return _RetryingConnection(raw, log=log, clock=lambda: time.monotonic())
        except sqlite3.OperationalError as err:
            if not _is_sqlite_busy(err) or attempt >= len(DB_LOCK_RETRIES):
                raise
            delay = DB_LOCK_RETRIES[attempt]
            log(f"⚠ 打开数据库时暂时被占用（{err}），{delay:.2f}s 后重试（第 {attempt + 1} 次）")
            time.sleep(delay)


def same_match(a, b, min_fields=4, split_kda=False):
    """两次读数是不是同一局：两边都读到的项全部相同（至少要有 min_fields 项可比）。
    用于在总结页和经验值页之间来回切换、回到大厅后重新打开上一局时，避免同一局被存好几次。
    split_kda：击杀/助攻/击倒（values 里的 kda，一起读出来的）按三项算，名次、小队总击杀还没读到也能凑够 min_fields。
    条件更宽，两局数字碰巧一样的可能大一些，只在这一局还没收尾、刚存下不久时用（见 SummaryWatcher._same_round_recent）。"""
    if a is None or b is None:
        return False

    def items(v):
        if not split_kda:
            return v
        kills, assists, knockdowns = v.get("kda") or (None, None, None)
        return {**{k: x for k, x in v.items() if k != "kda"}, "kills": kills, "assists": assists, "knockdowns": knockdowns}

    a, b = items(a), items(b)
    both = [k for k in a if a[k] is not None and b.get(k) is not None]
    return len(both) >= min_fields and all(a[k] == b[k] for k in both)


class ShotErrors:
    """截图写盘失败按错误类别限频，防止磁盘满或目录被锁时因每帧文件名不同绕过限频并冲穿日志轮转。"""

    def __init__(self, log, clock=time.monotonic, repeat_seconds=GRAB_ERROR_REPEAT_SECONDS):
        self.log = log
        self.clock = clock
        self.repeat_seconds = repeat_seconds
        self.seen = {}  # 错误类别键映射上次写盘时刻与跳过次数

    @staticmethod
    def _error_key(err):
        # 此处有意为之 按异常类型与系统错误码归类 不含动态文件名 防止逐帧路径变化绕过限频并撑爆字典
        return (
            type(err).__name__,
            getattr(err, "errno", None),
            getattr(err, "winerror", None),
            getattr(err, "strerror", None) or str(err),
        )

    def emit(self, text, err=None):
        if self.log is None:
            return
        key = self._error_key(err) if err is not None else text
        now = self.clock()
        last = self.seen.get(key)
        if last is not None and now - last[0] < self.repeat_seconds:
            last[1] += 1
            return
        more = f"（上次写到现在又出现 {last[1]} 次）" if last and last[1] else ""
        self.seen[key] = [now, 0]
        self.log(f"{text}{more}")

    def __call__(self, text):
        self.emit(text)


def _log_shot_error(log, text, err):
    if isinstance(log, ShotErrors):
        log.emit(text, err)
    elif log:
        log(text)


def save_png(path, frame, log=None):
    """存一张 PNG，返回存下了没有。

    存不下（磁盘满、被杀软或网盘独占着、目录没权限）只记一行日志、返回 False，不把异常抛出去：
    记录程序的主循环只接 KeyboardInterrupt，任何一处截图存不下都会把整个记录进程带走（2026-12-06）。
    复核指出：只在总结页那两处包 try 不够，进入/离开画面、经验值页、对局中的 HUD 一样会崩，所以在这里统一收口。"""
    try:
        cv2.imencode(".png", frame)[1].tofile(path)
        return True
    except (OSError, cv2.error) as e:
        _log_shot_error(log, f"⚠ 截图没存下（{e}），跳过这一张", e)
        return False


def _shot(path, frame, log, errors=None):
    """建目录 + 存一张截图，返回存下了没有。任何存不下的情况（目录没权限、磁盘满、被独占）都只记一行日志——
    记录程序的主循环只接 KeyboardInterrupt，一处截图失败就把整个过程带走（2026-12-06）。
    save_png 自己已经收口，这里再兜住 mkdir 和别的意外。"""
    err_log = errors if errors is not None else log
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return save_png(path, frame, err_log)
    except OSError as e:
        _log_shot_error(err_log, f"⚠ 截图没存下（{e}），跳过这一张", e)
        return False


def drop_shot(path):
    """截图没存下时把这个（可能写了一半的）文件删掉：留着只会变成战绩页上的一个坏图标（2026-12-06）。"""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


class SummaryWatcher:
    """总结页：名次、击杀/助攻/击倒、伤害都读到了，并且连续两次相同（名次会晚 1–2 秒滑进来，数字也可能有动画），
    就保存截图、把这一局写进数据库（冠军的总结页没有名次：其他数字连续两次相同、顶部是"捍卫者"就算读全）。还没读全就离开了、等太久、或者停止记录时，用读得最全的一次存下，标记"待确认"
    （缺的项之后能用别的来源补上就取消，见 post_match.settle）。在总结页和别的画面之间来回切换，同一局不重复存；
    没读全就切走、很快又回到同一张时，把新读到的项补进原来那一局（见 _upgrade_if_same_page）。
    同一次停留里，和上一张比没变的项不再识别、沿用上次的（2026-11-01，见 summary_page.read_field）：
    数字停住了，第二张几乎不用读，名次滑进来时只重读名次那几项。
    存下时只读自己的数据（2026-11-01 用户同意）：两名队友、自己的名字、顶部是不是"捍卫者"先把截图留在内存里，
    回到大厅、下一局开局时再读（catch_up）。笔记本上读这些要 5–7 秒，读的时候不截图，玩家翻到经验值页、
    离开都截不到（经验值页最后一帧还在动画里，RP 明细读不全，见 docs/识别经验.md）。
    补全过的局，留在内存里的换成补全时那一帧，先前那一帧也留着：没读准的队友项、名字再拿它补（_use_newer_frame）。"""

    def __init__(self, engine, cfg, conn, post, run_dir, log, timeout, names=None, on_read=None, roi_resolver=None,
                 on_roi_fallback=None, shot_errors=None):
        """on_read(时间)：关键项读全、连续两次相同时调用（总结页读完了的提示音）；没读全就离开、等太久都不调用。"""
        self.engine, self.cfg, self.conn, self.post = engine, cfg, conn, post
        self.run_dir, self.log, self.timeout, self.names = run_dir, log, timeout, names
        self.shot_errors = shot_errors if shot_errors is not None else ShotErrors(log)
        self.on_read = on_read
        self.roi_resolver = roi_resolver
        self.on_roi_fallback = on_roi_fallback
        self.on_roi_suspended = None
        self.saved = 0  # 这次记录存下了几局
        self.name_reads = 0  # 读了几次中间卡片上的名字（统计用）
        self.fields_read, self.fields_reused = 0, 0  # 总结页上识别了几项、没变沿用了几项（统计用）
        self.visit = None  # 这一次停在总结页的情况：开始时间、上一次的读数、读得最全的一次、每一项上次读的那一小块
        self.done = False  # 这一次总结页已经存过了
        self.last_saved = None  # 最近存进数据库的那一局的读数（切到别的页再切回来时，用来认出是同一局）
        self.last_saved_id = None  # 最近存进数据库那一局的编号
        self.last_saved_when = None  # 这一局最后一次写进数据库的时间（判断又看到的总结页隔了多久）
        self.last_saved_results = None  # 这一局每一项的读数（补全时，这次没读到的项沿用这里的）
        self.last_saved_image = None  # 这一局总结页截图的位置（补全时换成新读到的这一张，位置和名字不变）
        self.last_saved_partial = False  # 这一局存下时读数有问题（待确认），很快又读到同一张时要补全
        self.last_saved_mode = None  # 这一局存下时认出的轮换玩法（补全时它的末几项照旧不写，见 modes.is_rotational）
        # 存下了、还没读队友和名字的总结页（编号、截图、时间、每一项上次读的那一小块、要不要看"捍卫者"；
        # 补全过的还有 fallback：先前那一帧）
        self.later = []

    @property
    def waiting(self):
        """正停在总结页、这一局还没存下。"""
        return self.visit is not None and not self.done

    def update(self, on_summary, frame, now):
        """每截一帧调用一次。on_summary：这一帧是不是总结页。"""
        if not on_summary:
            if self.waiting:
                self._record_best("总结页停留太短，名次等数据可能没读全，请核对")
            self.visit, self.done = None, False
            return
        if self.done:
            return
        if self.visit is None:
            self.visit = {"start": time.monotonic(), "last": None, "best": None, "core_stable": False, "memo": {},
                          "reads": 0, "stuck": False, "tried_ids": ()}
        visit = self.visit
        overrides, size, aspect = None, frame.shape[1::-1], layout.game_aspect()
        if self.roi_resolver is not None:
            resolved = self.roi_resolver.resolve_summary(size, self.cfg["language"], aspect, layout.bars(), cfg=self.cfg)
            # 先用官方区域读，几秒还没读全再换校准过的区域；玩家自己保存的校准反过来，先用他的
            calibrated = resolved.active and (not self.roi_resolver.official_first
                                              or resolved.user_saved != visit["stuck"])
            overrides = resolved.field_rois if calibrated else None
            roi_ids = resolved.profile_ids if calibrated else ()
            revision = self.roi_resolver.revision
            if (overrides, roi_ids, revision) != (
                    visit.get("roi_overrides"), visit.get("roi_ids", ()), visit.get("roi_revision")):
                # 新区域的读数从这一帧开始比较，旧区域的缓存清掉；先前读得最全的那一次留着，新区域读得更全才换
                visit.update(roi_overrides=overrides, roi_ids=roi_ids, roi_revision=revision,
                             memo={}, last=None, core_stable=False)
            if calibrated:
                visit["tried_ids"] = roi_ids
        results, problems = read_summary(self.engine, frame, self.cfg, memo=visit["memo"], roi_overrides=overrides)
        reused = sum(bool(r.get("reused")) for r in results.values())
        self.fields_reused += reused
        self.fields_read += len(results) - reused
        values = {name: r["value"] for name, r in results.items()}
        filled = sum(v is not None for v in values.values())
        visit["reads"] += 1
        regions = {name: visit.get(name) for name in ("roi_overrides", "roi_ids", "roi_revision")}
        if visit["best"] is None or filled > visit["best"][0] or (
                filled == visit["best"][0] and regions == visit["best_regions"]):
            visit["best"], visit["best_regions"] = (filled, results, problems, frame.copy(), now), regions
        complete = all(values[k] is not None for k in KEY_FIELDS)
        # 除名次、小队总击杀以外的数字都读到了，且和上一次相同
        core = {k: v for k, v in values.items() if k not in LATE_FIELDS}
        if visit["last"] is not None and all(v is not None for v in core.values()) \
                and core == {k: v for k, v in visit["last"].items() if k not in LATE_FIELDS}:
            visit["core_stable"] = True

        # 冠军的总结页顶部是"捍卫者"、没有"第 X 名"，名次永远读不到：其他数字稳定了就算读完（第 1 名由冠军横幅补上，
        # 和以前离开时才存一样，只是存得早，"总结页读完了"的提示音也能响）
        champion = (not complete and visit["core_stable"] and values["placement"] is None and "banner" in self.cfg
                    and is_champion(self.engine, frame, self.cfg, visit["memo"], roi_overrides=overrides))
        if (complete and values == visit["last"]) or champion:  # 关键项都读到了，且连续两次相同
            # 轮换玩法只在要存下时认（两行标签要识别两次）：认出来模式记成它，配置里的末几项不写进普通字段
            self._record(results, problems, frame, now, champion=champion,
                         summary_mode=detect_mode(self.engine, frame, self.cfg, visit["memo"]))
            self.done = True
            if self.roi_resolver is not None and not overrides:
                self.roi_resolver.note_official("summary", size, aspect, True)
            if self.on_read is not None:
                self.on_read(now)
        elif time.monotonic() - visit["start"] > self.timeout:
            self._record_best(f"在总结页等了 {self.timeout:g} 秒，数字仍没读全或不稳定，请核对")
            self.done = True
        elif (self.roi_resolver is not None and not complete and not visit["stuck"] and visit["reads"] >= STUCK_READS
              and time.monotonic() - visit["start"] >= STUCK_SECONDS):
            visit["stuck"] = True
            if not overrides:
                self.roi_resolver.note_official("summary", size, aspect, False)
        visit["last"] = values

    def finish(self):
        """停止记录时：如果正停在还没存下的总结页，先存下。"""
        if self.waiting:
            self._record_best("总结页停留太短，名次等数据可能没读全，请核对")
            self.done = True

    def catch_up(self):
        """读存下时先留着的：两名队友、自己的名字、顶部是不是"捍卫者"，交给 PostMatch（on_summary_later）。
        回到大厅、下一局开局、对局中认出了新的一局、停止记录时调用，要在对局中的数据交给 PostMatch 之前（队友要和它对上）。"""
        while self.later:
            job = self.later.pop(0)
            frame, when, fallback = job["frame"], job["when"], job.get("fallback")
            row = storage.get_match(self.conn, job["match_id"])
            if row is None:
                continue
            # 读不准的项留空，不因为队友标待确认；补全过的局先读补全时那一帧，没读准的项再拿先前那一帧补
            mates = read_teammates(self.engine, frame, self.cfg, row["mode"], fallback=fallback,
                                   roi_overrides=job.get("roi_overrides"))
            if mates:
                self.log(f"队友（编号 {job['match_id']}）：" + "｜".join(describe(mate) for mate in mates))
            name = None
            if self.names is not None:
                found = None
                name_roi = (job.get("roi_overrides") or {}).get("player_name")
                for shot in (frame, fallback):
                    if shot is None or found:
                        continue
                    self.name_reads += 1
                    found = self.names.read(shot, "summary", pixel_roi=name_roi)
                name = found[0] if found else None
            champion = job["banner"] and is_champion(self.engine, frame, self.cfg, job["memo"],
                                                     roi_overrides=job["roi_overrides"])
            self.post.on_summary_later(job["match_id"], when, mates, name, champion)

    def _record(self, results, problems, frame, when, note=None, champion=False, summary_mode=None):
        """把一次总结页的读数存进数据库（只是自己的数据；队友、名字等 catch_up 再读）。如果和上一局是同一局（来回切页），就不重复存。
        champion：已经看过顶部，是"捍卫者"（冠军的总结页没有名次，存之前要看）。
        summary_mode：总结页最后两行认出的轮换玩法（见 summary_page.detect_mode）。
        这一局是轮换玩法（总结页标签或开局横幅认出）：模式记成它，配置里不写进普通字段的项（如外卡的
        最后两行）留空，队友那些项也不读（见 teammates.read_teammates）。"""
        values = {name: r["value"] for name, r in results.items()}
        # 总结页标签漏读时，沿用开局横幅读到的轮换玩法，按该模式处理专属字段。
        banner_mode = self.post.info.get("mode")
        mode = summary_mode or (banner_mode if modes.is_rotational(banner_mode) else None)
        if self._upgrade_if_same_page(results, frame, when, summary_mode):
            if champion:
                self.post.on_champion(when, SOURCE_SUMMARY)
            return
        # 数字都一样就是同一局，不管隔了多久、回没回过大厅（可以在大厅里重新打开上一局）；宽一些的条件只在刚存下不久时用
        if same_match(values, self.last_saved) or (
                self._same_round_recent(when) and same_match(values, self.last_saved, split_kda=True)):
            self.log(f"[{when:%H:%M:%S}] 回到了同一局的总结页，不重复保存")
            return
        if note:
            problems = problems + [note]
        name = f"{self.saved + 1:02d}_{when:%H%M%S}.png"
        image_path = screenshots.path_for(self.run_dir, name)
        skip = skip_fields(self.cfg, mode)
        match = summary_to_match(results, problems, f"{when:%Y-%m-%d %H:%M:%S}", image_path, mode, skip)
        # 先入库、再存截图（2026-12-06）：截图存不下（磁盘满、被杀毒软件锁住、目录没权限）时，
        # 以前是这一步的异常把整局一起带走——战绩页看不到这一局，异常还会冲出主循环把记录进程干掉
        match_id = storage.insert_match(self.conn, match)
        saved = _shot(image_path, frame, self.log, self.shot_errors)
        if not saved:
            # 截图没存下时把这一局的截图位置清空（2026-12-06）：不然战绩页按这个位置去找一个不存在的文件，
            # 显示的是个坏图标。之后又读到同一页、补全数字时如果这次存下了，位置会照原路径写回去
            self.log("           ⚠ 这一局照样记着，截图位置先清空")
            drop_shot(image_path)
            storage.update_match(self.conn, match_id, {"evidence_path": None})
        readings, scores = summary_readings(results, skip)
        storage.save_readings(self.conn, match_id, SOURCE_SUMMARY, readings, f"{when:%Y-%m-%d %H:%M:%S}", scores)
        self.saved += 1
        self.last_saved, self.last_saved_results, self.last_saved_image = values, results, image_path
        self.last_saved_id, self.last_saved_when = match_id, when
        self.last_saved_partial = bool(problems)
        self.last_saved_mode = mode
        record_lines = [
            f"[{when:%H:%M:%S}] 第 {self.saved} 局（编号 {match_id}）：第 {show(values['placement'])} 名，"
            f"击杀/助攻/击倒 {show(values['kda'])}，伤害 {show(values['damage'])}"
            + (f"（{modes.label(mode)}）" if mode else "")
        ]
        # 此处有意为之 问题明细并入同一条多行记录 倒序导出时父行始终留在子行上方
        record_lines.extend(f"           ⚠ {p}" for p in problems)
        self.log("\n".join(record_lines))
        self.post.on_summary_saved(match_id, values, when)
        if summary_mode:  # 总结页两行标签认出的；开局横幅认出的模式 insert 时已经写了
            self.post.on_summary_mode(match_id, summary_mode, when)
        if champion:
            self.post.on_champion(when, SOURCE_SUMMARY)
        self.later.append({"match_id": match_id, "frame": frame.copy(), "when": when,
                           "memo": self.visit["memo"] if self.visit else {},
                           "roi_overrides": self.visit.get("roi_overrides") if self.visit else None,
                           "banner": "banner" in self.cfg and not champion})
        self._record_roi_result(results, frame, champion)

    def _record_roi_result(self, results, frame, champion, *, count_failure=True):
        """更新本局采用的配置，回看同一局时只用完整读数清零。"""
        roi_ids = self.visit.get("tried_ids") if self.visit else None
        if not roi_ids:
            return
        used = bool(self.visit.get("roi_ids"))  # 存下的读数是用这份配置读的，不是官方区域读的
        missing = {name for name in KEY_FIELDS if results[name]["status"] != "ok" or results[name]["value"] is None}
        if missing == {"placement"} and "banner" in self.cfg:
            if champion or is_champion(self.engine, frame, self.cfg, self.visit["memo"],
                                       roi_overrides=self.visit["roi_overrides"]):
                missing.clear()
        if not count_failure and (missing or not used):
            return
        if self.roi_resolver.record_result(roi_ids, used and not missing, revision=self.visit["roi_revision"]):
            self.log(f"           UI 校准连续 {FAILURE_THRESHOLD} 局未能正确读出总结页关键项，"
                     "已暂停使用对应配置，改用其他已验证区域或官方区域。原配置已保留，可在识别校准中心重新验证")
            if self.on_roi_suspended is not None:
                self.on_roi_suspended(roi_ids)
            if self.on_roi_fallback is not None:
                self.on_roi_fallback()

    def _same_round_recent(self, when):
        """刚存下的这一局还没收尾（没回大厅、没开下一局），而且离上次写进数据库不超过 SAME_MATCH_SECONDS 秒。
        这时又看到的总结页只可能是同一局，可以用宽一些的条件认（same_match 的 split_kda、_upgrade_if_same_page）；
        一局收尾以后就不行了：两局数字碰巧一样时，不能把新的一局当成上一局。"""
        return (self.last_saved_id is not None and self.post.match_id == self.last_saved_id
                and (when - self.last_saved_when).total_seconds() <= SAME_MATCH_SECONDS)

    def _upgrade_if_same_page(self, results, frame, when, summary_mode=None):
        """上一次没读全就存下了（待确认），这一局还没收尾、很快又读到同一张总结页：把新读到的项补进那一局，不新插一局。
        返回 True：这次读数处理完了（有新内容就补上，没有就什么都不动）；False：不是这种情况，照常往下走。
        名次、小队总击杀、急救、重生等都可能晚 1–2 秒才画出来，第一次可能是空的，所以不要求"两边都读到且相同"，
        只要没有反证：两次都读到伤害或生存时间而且不一样，那是另一张总结页。
        这次没读到的项保留上次的（第二次可能停得更短、读得更少）。截图换成这一张，位置和名字不变（名字要对得上
        screenshots.SUMMARY_NAME，总结页截图才会一直留着）；结束时间不变，模式、地图等第一次存下时已经写好了，只更新总结页那几项。
        summary_mode：这一次也认出是某个轮换玩法（第一次没认出来时补上模式，见 post_match.on_summary_mode）。"""
        mode = summary_mode or self.last_saved_mode
        mode_changed = mode != self.last_saved_mode
        if not self._same_round_recent(when) or not (self.last_saved_partial or mode_changed):
            return False
        for key in ("damage", "survival_time"):
            old, new = self.last_saved[key], results[key]["value"]
            if old is not None and new is not None and old != new:
                return False
        merged = {name: r if r["value"] is not None else self.last_saved_results[name] for name, r in results.items()}
        values = {name: r["value"] for name, r in merged.items()}
        if not self.last_saved_partial and not same_match(
                {name: r["value"] for name, r in results.items()}, self.last_saved):
            return False
        numbers_changed = self.last_saved_partial and values != self.last_saved
        if not numbers_changed and not mode_changed:
            self.log(f"[{when:%H:%M:%S}] 回到了同一局的总结页，不重复保存")
            return True
        skip = skip_fields(self.cfg, mode)
        if numbers_changed:
            problems = summary_problems(merged)
            # 补的那张截图也可能存不下（磁盘满、被杀毒软件锁住、目录没权限）。以前这里没包 try：一个 OSError 冲出
            # 主循环，记录进程整个被带走，连这次补上的项也一起丢了（2026-12-06）。现在失败只记日志，项照样写进库；
            # 截图位置清空（tofile 已经把这一格截断了，留着就是坏图标）。位置照旧记在 self.last_saved_image 里，
            # 以后某一页存下了会照原路径写回去
            shot_kept = _shot(self.last_saved_image, frame, self.log, self.shot_errors)
            if not shot_kept:
                self.log("           ⚠ 补全时总结页的截图没存下，补上的项照常写进库，截图位置清空")
                drop_shot(self.last_saved_image)
            fields = summary_to_match(merged, problems, None, self.last_saved_image if shot_kept else None, mode, skip)
            del fields["ended_at"]
            fields.pop("mode", None)
            self._use_newer_frame(frame)
        else:
            merged, values = self.last_saved_results, self.last_saved
            fields = dict.fromkeys(skip)
        if mode_changed:
            fields["mode"] = mode
        storage.update_match(self.conn, self.last_saved_id, fields)
        readings, scores = summary_readings(merged, skip)
        storage.save_readings(self.conn, self.last_saved_id, SOURCE_SUMMARY, readings,
                              f"{when:%Y-%m-%d %H:%M:%S}", scores)
        self.last_saved, self.last_saved_results, self.last_saved_when = values, merged, when
        self.last_saved_mode = mode
        if mode_changed:
            self.log(f"[{when:%H:%M:%S}] 总结页：补认{modes.label(mode)}（编号 {self.last_saved_id}）")
        if numbers_changed:
            self.last_saved_partial = bool(problems)
            upgrade_lines = [
                f"[{when:%H:%M:%S}] 又读到同一局的总结页（上次没读全），补全编号 {self.last_saved_id}："
                f"第 {show(values['placement'])} 名"
            ]
            upgrade_lines.extend(f"           ⚠ {p}" for p in problems)
            self.log("\n".join(upgrade_lines))
            self.post.on_summary_upgraded(self.last_saved_id, values, when)
            self._record_roi_result(results, frame, False, count_failure=False)
        return True

    def _use_newer_frame(self, frame):
        """补全了同一局（_upgrade_if_same_page）：还没读的队友、名字改用补全时这一帧，先前那一帧留着补没读准的项。
        起因（2026-12-06，一位玩家 12-05 的日志）：没读全就切走时存下的那一帧上，左边队友的击杀/助攻/击倒没读准
        （切页的动画，或者卡片背景上飘动的彩带挡着）；4 秒后切回来补全了名次、截图也换了，队友却照旧从先前那一帧读，
        这一栏留空。
        只留两帧（这一帧和上一帧，2560×1440 的一帧约 11 MB），读完队友就丢；已经读过队友的局（回过大厅等）不再重读。"""
        for job in self.later:
            if job["match_id"] == self.last_saved_id:
                job["fallback"], job["frame"] = job["frame"], frame.copy()
                if self.visit is not None:  # "捍卫者"那一块也按这一帧看：沿用这一次停留里读过的小块
                    job["memo"] = self.visit["memo"]

    def _record_best(self, note):
        """数字没等到读全：用这次停留里读得最全的一次存下（会标记待确认）。
        如果只是名次还没滑进来、其他数字已经连续两次一致，就只标"名次没读到"（经验值页、淘汰画面可以补上），不加 note。"""
        _, results, problems, frame, when = self.visit["best"]
        self.visit.update(self.visit["best_regions"])  # 队友、名字也用读得最全那一次的区域
        self._record(results, problems, frame, when, None if self.visit["core_stable"] else note,
                     summary_mode=detect_mode(self.engine, frame, self.cfg, self.visit["memo"]))


class SoundCues:
    """提示音（2026-10-21 用户决定，声音和开关见 sounds.py）：每一局每一声最多响一次，下一局开局、回到大厅时重新算。
    - 对局结束：进入淘汰画面、冠军横幅、右下角"返回大厅"按钮（小队打完了）时，提醒去总结页。
      这一局已经到过总结页或经验值页就不响（已经在那里了，比如从总结页切回"实况"又看到"返回大厅"）；
      自己先成盒、队友还活着时没有这几个画面，不响；提前回大厅、成盒后直接进了下一局也不响
    - 总结页读完了：SummaryWatcher 读全、存下这一局时（summary_read）；停留太短没读全、等太久都不响
    - 经验值页：这一局的经验值页第一次读全时（xp_read，ScreenWatcher 告诉它：数字停下来读了那一张，或者离开时读最后一帧；
      2026-11-04 用户决定，以前是一进经验值页就响，数字还在跳就说"已记录"）"""

    MATCH_END = ("eliminated", "champion", "squad_out")

    def __init__(self, log, play=None):
        self.log = log
        self.play = play or sounds.play
        self.current = None  # 上一帧是哪个画面（只在进入画面时判断）
        self.played = set()  # 这一局已经响过的
        self.on_pages = False  # 这一局已经到过总结页或经验值页

    def update(self, screen, now):
        """每截一帧调用一次。screen：这一帧是哪个画面（总结页也算），都不是则为 None。"""
        if screen == self.current:
            return
        self.current = screen
        if screen in ("match_start", "lobby"):
            self.played.clear()
            self.on_pages = False
        elif screen in self.MATCH_END and not self.on_pages:
            self._cue("match_end", now)
        elif screen in ("summary", "xp"):
            self.on_pages = True

    def summary_read(self, now):
        self.on_pages = True
        self._cue("summary", now)

    def xp_read(self, now):
        self.on_pages = True
        self._cue("xp", now)

    def _cue(self, name, now):
        if name in self.played:
            return
        self.played.add(name)  # 关着时也算响过：这一局中途打开开关，不补响
        if self.play(name):
            self.log(f"[{now:%H:%M:%S}] 提示音：{sounds.SOUNDS[name]}")


class FullSpeed:
    """读结算画面、大厅时不让 Windows 降频（2026-10-27 用户决定，见 process_info.set_full_speed）。
    两位笔记本玩家的识别比台式机慢 10–15 倍（总结页读完要十几秒，提示音很晚），怀疑是 Windows 给没有窗口的记录程序
    降了频。优先级、线程数不变，同样的活干得快；这时游戏在菜单里，不影响帧数。
    进入下面这些画面时打开；离开后 HOLD_SECONDS 秒（离开经验值页时还要读最后一帧）、或者对局中认出自己的传奇时交还。"""

    SCREENS = ("eliminated", "champion", "squad_out", "summary", "xp", "lobby")
    HOLD_SECONDS = 10

    def __init__(self, log, apply=None):
        self.log = log
        self.apply = apply or set_full_speed
        self.on = False
        self.until = None  # 离开这些画面后，到这个时刻交还
        self.announced = False

    def update(self, screen, in_match):
        """每截一帧调用一次（在读这一帧之前）。screen：这一帧是哪个画面；in_match：对局中认出过自己的传奇。"""
        if screen in self.SCREENS:
            self.until = time.monotonic() + self.HOLD_SECONDS
            if not self.on:
                self._set(True)
        elif self.on and (in_match or time.monotonic() >= self.until):
            self._set(False)

    def stop(self):
        if self.on:
            self._set(False)

    def _set(self, on):
        ok = self.apply(on)
        self.on = on
        if not self.announced:
            self.announced = True
            self.log("读结算画面、大厅时不让 Windows 降频（对局中照旧由 Windows 决定）" if ok
                     else "这台电脑的 Windows 不能设置省电限速，照常运行")


class StaleWatch:
    """连续 STALE_WARNING_MINUTES 分钟没截到新画面时在日志里写一行，又截到了再写一行（2026-11-29）。
    记录程序只在游戏开着时运行，Apex 一直在动，在前台时每秒都该有新画面：一直没有 = 截屏卡住了（dxcam 不报错，
    一直给缓存的旧图，以前日志里和"画面认不出"一模一样）。写的时候问一句 Apex 在不在前台：玩家切到别的窗口、
    屏幕一点没动时也会没有新画面，那不是卡住。in_front：game_window.game_in_front（测试换成假的）。"""

    def __init__(self, log, in_front=None):
        self.log = log
        self.in_front = in_front or game_window.game_in_front
        self.since = None  # 从这一刻起一直没有新画面（time.monotonic()）
        self.last_fresh = None  # 上一张新画面是几点截的（datetime）
        self.warned = False

    def update(self, fresh, tick, now):
        """每截一张调用一次。fresh：这张是不是新画面（capture.FreshFrames.fresh）；tick：time.monotonic()；now：datetime。"""
        if fresh:
            if self.warned:
                self.log(f"[{now:%H:%M:%S}] 截屏恢复了：{(tick - self.since) / 60:.0f} 分钟没截到新画面以后，又截到了")
            self.since, self.last_fresh, self.warned = None, now, False
            return
        if self.since is None:
            self.since = tick
        if self.warned or tick - self.since < STALE_WARNING_MINUTES * 60:
            return
        self.warned = True
        old = f"一直在看 {self.last_fresh:%H:%M:%S} 那张旧图" if self.last_fresh else "这次记录还一张新画面都没截到"
        try:
            front = self.in_front()
        except OSError:
            front = None
        why = {True: "Apex 在前台，多半是截屏卡住了（dxcam 不报错，一直给上一张）",
               False: "Apex 现在不在前台（切到了别的窗口、屏幕一点没动时也会这样，不一定是卡住）",
               None: "没看出 Apex 在不在前台"}[front]
        self.log(f"[{now:%H:%M:%S}] ⚠ 已经 {STALE_WARNING_MINUTES} 分钟没截到新画面，{old}：{why}")


class BlackWatch:
    """截到的新画面连续 BLACK_WARNING_SECONDS 秒都是全黑时在日志里写一行，又截到有东西的画面再写一行（2026-12-02 用户要的）。
    以前全黑的画面照样算"新画面"：反馈版 #90、#74 和 2FEPU3 截整个屏幕时一直有新画面，却一个画面都认不出，日志里看不出
    截到的是不是黑屏。只看新画面（沿用上一张的不算，那是 StaleWatch 管的）。写的时候问一句 Apex 在不在前台。
    游戏自己的黑屏（加载、过场）只有几秒，1 分钟不会误报。in_front：game_window.game_in_front（测试换成假的）。"""

    def __init__(self, log, in_front=None):
        self.log = log
        self.in_front = in_front or game_window.game_in_front
        self.since = None  # 从这一刻起截到的新画面一直是全黑（time.monotonic()）
        self.warned = False

    def update(self, fresh, dark, tick, now, label=""):
        """每截一张调用一次。fresh、dark：capture.FreshFrames 的（这张是不是新画面、新画面是不是全黑）；
        tick：time.monotonic()；now：datetime；label：现在的截法（写进日志）。"""
        if not fresh:
            return
        if not dark:
            if self.warned:
                self.log(f"[{now:%H:%M:%S}] 截屏又截到画面了：全黑了 {(tick - self.since) / 60:.0f} 分钟以后")
            self.since, self.warned = None, False
            return
        if self.since is None:
            self.since = tick
        if self.warned or tick - self.since < BLACK_WARNING_SECONDS:
            return
        self.warned = True
        try:
            front = self.in_front()
        except OSError:
            front = None
        why = {True: "Apex 在前台，截到的多半不是游戏画面",
               False: "Apex 现在不在前台（锁屏、切到全黑的窗口时也会这样）",
               None: "没看出 Apex 在不在前台"}[front]
        how = f"（截屏：{label}）" if label else ""
        self.log(f"[{now:%H:%M:%S}] ⚠ 已经 {BLACK_WARNING_SECONDS // 60} 分钟截到的都是全黑的画面{how}：{why}")


class GrabErrors:
    """截屏出错（截屏对象抛异常，这一张跳过）时写日志：同一种错 GRAB_ERROR_REPEAT_SECONDS 秒内只写一次，下次写时带上
    中间又出了几次；有没写进日志的错、后来又截到了，写一行从几点起连着出错几次（2026-12-05 群友日志：dxcam 坏了以后每张都出错，
    每秒一行"截屏出错，跳过"，4 个多小时 1.4 万行；日志只留 3 个文件，前几天的都被挤掉了）。
    count：这次记录一共出错几次（"本次记录"那一行写）。"""

    def __init__(self, log):
        self.log = log
        self.count = 0
        self.seen = {}  # 一种错（类型和说明）→ [上次写进日志的时刻（time.monotonic()）, 之后又出了几次]
        self.streak = 0  # 连着出错几次（截到一张就从头算）
        self.hidden = 0  # 其中几次没写进日志
        self.since = None  # 这一串错从几点开始（datetime）

    def error(self, e, tick, now):
        """截屏抛了异常时调用。e：异常；tick：time.monotonic()；now：datetime。"""
        self.count += 1
        self.streak += 1
        if self.since is None:
            self.since = now
        key = f"{type(e).__name__}: {e}"
        last = self.seen.get(key)
        if last is not None and tick - last[0] < GRAB_ERROR_REPEAT_SECONDS:
            last[1] += 1
            self.hidden += 1
            return
        more = f"（上次写到现在又出现 {last[1]} 次）" if last and last[1] else ""
        self.seen[key] = [tick, 0]
        self.log(f"[{now:%H:%M:%S}] 截屏出错，跳过：{e}{more}")

    def ok(self, now):
        """截到了（没抛异常）时调用。每次的错都写进日志了就不用再写（下面的日志照常接着）。"""
        if self.hidden:
            self.log(f"[{now:%H:%M:%S}] 截屏又截到了：从 {self.since:%H:%M:%S} 起连着出错 {self.streak} 次以后")
        self.streak, self.hidden, self.since = 0, 0, None


class NoGameWatch:
    """对局中很久没看到游戏（没认出自己的界面、观战，也没认出任何画面），Apex 却在前台：截到的多半不是游戏画面
    （2026-11-30 日志 2FEPU3：dxcam 一次访问丢失以后，新画面照样有、却再也不是能认的游戏画面，Evo 卡在"对局中"82 分钟，
    "截屏卡住"和"45 分钟没认出画面"两种提醒都没出）。update 返回要怎么办，由记录程序去做：
    "reset" = 写一行日志、重建一次截屏对象（GameCamera.reset）；"restart" = 看到游戏以后 dxcam 报过访问丢失：
    截整个屏幕时要新开记录程序（同一个进程里 dxcam 只认得启动时找到的那几块显卡，自己恢复、重建都还是那块）。
    没看到游戏的这一段只做一次，又看到游戏以后从头算。in_front：game_window.game_in_front（测试换成假的）。
    "多久"只算真正在看画面的时间：两张之间隔了 NO_GAME_GAP_SECONDS 秒以上（Evo 自己卡住了，没在看）的那段最多算这么多
    （2026-12-02 日志 EU8PH6：Evo 有 5 分钟整个慢下来，卡完只看了半分钟就被当成"5 分钟没看到游戏"，
    把一个好好的只抓窗口重建了，新建的截不到画面，后面 3 小时一局没记）。"""

    def __init__(self, log, in_front=None):
        self.log = log
        self.in_front = in_front or game_window.game_in_front
        self.seen = None  # 最近一次看到游戏（time.monotonic()）
        self.last = None  # 上一张的时刻
        self.watched = 0.0  # 从那以后真正在看画面、却没看到游戏的秒数
        self.skipped = 0.0  # 这中间 Evo 自己卡住、没在看画面的秒数（不算进 watched，写进日志）
        self.losses_at_seen = 0  # 那时 dxcam 访问丢失了几次
        self.resets = 0
        self.next_watched = NO_GAME_MINUTES * 60
        self.next_ask = None

    def update(self, saw, active, tick, now, losses=0, label=""):
        """每截一张调用一次。saw：这张认出了画面或自己的界面；active：在不在对局中；tick：time.monotonic()；now：datetime；
        losses：dxcam 到现在访问丢失了几次（capture.DxcamWarnings.losses）；label：现在的截法（写进日志）。"""
        if saw or self.seen is None:
            self.seen = self.last = tick
            self.watched = self.skipped = 0.0
            self.losses_at_seen = losses
            self.resets = 0
            self.next_watched = NO_GAME_MINUTES * 60
            self.next_ask = None
            return None
        gap = max(0.0, tick - self.last)
        self.last = tick
        self.watched += min(gap, NO_GAME_GAP_SECONDS)
        self.skipped += max(0.0, gap - NO_GAME_GAP_SECONDS)
        if not active or self.watched < self.next_watched:
            return None
        if self.next_ask is not None and tick < self.next_ask:
            return None
        self.next_ask = tick + NO_GAME_ASK_SECONDS
        try:
            front = self.in_front()
        except OSError:
            front = None
        if front is not True:  # 切出去了：本来就看不到游戏
            return None
        self.next_watched = self.watched + NO_GAME_MINUTES * 60
        lost = losses > self.losses_at_seen
        escalate = lost or self.resets >= 1
        if not escalate:
            self.resets += 1
        skipped = f"；中间 Evo 自己卡住、没在看画面的 {self.skipped / 60:.0f} 分钟没算进去" if self.skipped >= 60 else ""
        reason = "；这中间截屏访问丢失过" if lost else ("；重建截屏后仍未恢复" if escalate else "")
        self.log(f"[{now:%H:%M:%S}] ⚠ 对局中已经 {self.watched / 60:.0f} 分钟没看到游戏（没认出自己的界面、观战，"
                 f"也没认出任何画面），Apex 却在前台：截到的可能不是游戏画面（截屏：{label}"
                 f"{reason}{skipped}）")
        return "restart" if escalate else "reset"


class SlowFrames:
    """处理一张画面（从截屏到处理完，不算两张之间等的时间）超过 SLOW_FRAME_SECONDS 秒时写一行日志：慢在哪几步、
    这段时间 Evo 用了多少 CPU（2026-12-02 日志 EU8PH6：Evo 有 5 分钟整个慢下来，平时 1–2 秒做完的上一局收尾拖了 5 分多钟、
    CPU 只有 5%，日志里看不出在等什么）。每一张用了几秒交给 Usage，"占用"那一行写这一段最长的一张。
    用法：每一张开头 start()，每做完一步 lap(这一步叫什么)，最后 finish() 返回这一张用了几秒。
    clock：默认本文件的 time.monotonic（测试换成假时钟时也跟着换）；cpu：process_time。"""

    def __init__(self, log, clock=None, cpu=process_time):
        self.log = log
        self.clock = clock or time.monotonic
        self.cpu = cpu
        self.began = self.last = self.cpu_began = None
        self.started = None  # 这一张是几点截的（datetime，写日志用）
        self.steps = []  # [(这一步叫什么, 几秒)]

    def start(self):
        self.began = self.last = self.clock()
        self.cpu_began = self.cpu()
        self.started = datetime.now()
        self.steps = []

    def lap(self, name):
        now = self.clock()
        self.steps.append((name, now - self.last))
        self.last = now

    def finish(self):
        took = self.clock() - self.began
        if took >= SLOW_FRAME_SECONDS:
            cpu = self.cpu() - self.cpu_began
            slow = sorted((s for s in self.steps if s[1] >= 0.5), key=lambda s: -s[1])[:4]
            where = "、".join(f"{name} {seconds:.0f} 秒" for name, seconds in slow) or "没有哪一步特别慢"
            waiting = "（其余时间在等：硬盘、显卡或别的程序）" if cpu < took / 2 else ""
            self.log(f"[{self.started:%H:%M:%S}] ⚠ 这一张处理了 {took:.0f} 秒（平时不到 1 秒），慢在：{where}；"
                     f"这段时间 Evo 的 CPU 用了 {cpu:.1f} 秒{waiting}")
        return took


class ScreenWatcher:
    """经验值页、开局画面、大厅、淘汰画面、冠军横幅（见 config/screens.json）。
    经验值页的数字有动画：数字停下来（xp.json 的 still：那几格的像素和上一张差不多，不用识别引擎）就先读 RP 那四格，
    对上了马上告诉 on_read（响"经验值页"那一声，2026-11-04 用户决定），再读整页；这次停留没读全的话，
    离开时再读最后一帧（读全了也响）。
    进入开局画面或大厅表示上一局彻底结束；
    在开局画面读本局的模式和地图，读到就不再读；在淘汰画面读名次，这一次停留里读到就不再读，交给 PostMatch 归到这一局；
    进入冠军横幅告诉 PostMatch 记第 1 名。
    截图：保留全部时，进入时存一张、离开前最后一帧再存一张；经验值页读的每一张都存（没有总结页的局要拿它当识别依据，
    读完以后照常清理），离开时的最后一帧只在要读它时存；大厅、开局画面、淘汰画面、冠军横幅不存。"""

    def __init__(self, engine, screens, xp_cfg, start_cfg, elim_cfg, post, run_dir, log, keep_all=True,
                 busy=lambda: False, on_read=None, xp_regions=None, shot_errors=None):
        """busy()：总结页正在读、还没存下。这时经验值页先不读（离开时的最后一帧先留着），等 busy() 不再为真再读。
        on_read(时间)：这一局的经验值页第一次读全（提示音）。"""
        self.engine, self.screens, self.xp_cfg, self.start_cfg = engine, screens, xp_cfg, start_cfg
        self.elim_cfg = elim_cfg
        self.post, self.run_dir, self.log, self.keep_all = post, run_dir, log, keep_all  # 每局结束时可能改（round_end）
        self.shot_errors = shot_errors if shot_errors is not None else ShotErrors(log)
        self.busy = busy
        self.on_read = on_read
        self.xp_regions = xp_regions
        self.xp_user_regions = False  # 经验值页的校准区域是玩家自己保存的：先用它读（平时先用官方区域）
        self.xp_profile_ids = ()
        self.xp_profile_revision = None
        self.on_xp_profile = None
        self.on_xp_official = None  # 每次停留最多反馈一次官方区域的 RP 校验结果
        self.xp_environment = None
        self.current = None  # 现在停在哪个画面（None = 都不是）
        self.last = None  # 这个画面最近的一帧和时间，离开时存下来
        self.frames = 0  # 在这个画面已经看到了几帧
        self.enter_path = None  # 进入这个画面时存的截图（没存为 None）
        self.placement = None  # 这一次停在淘汰画面读到的名次
        self.held = None  # 末帧连同本次访问的环境 官方读数和回调一起保留
        self._reset_xp()

    def _reset_xp(self):
        """这一次停在经验值页的状态（进入别的画面时清掉）。时间用 time.monotonic()（测试时是假时钟）。"""
        self.still = None  # 数字可能停下来的这一段：(开头那张的几格, 开头的时刻)
        self.xp_reads = 0  # 这次停留读了几次
        self.xp_official_ok = None  # None 表示没在数字稳定后试过官方区域
        self.xp_cal_ok = None  # None 表示没在数字稳定后试过校准区域
        self.xp_tried_ids = ()
        self.xp_tried_rev = None
        self.xp_read_at = None  # 上一次读的时刻
        self.xp_full = False  # 这次停留读全了（离开时就不用再读最后一帧）

    def update(self, screen, frame, now, *, calibrated_xp_rois=None):
        """每截一帧调用一次。screen：这一帧是哪个画面（如 "xp"），都不是则为 None。"""
        self._read_held()
        if screen != self.current:
            self.leave()
            if screen in ("match_start", "lobby"):
                self.post.finish(returned_to_lobby=screen == "lobby")
            if screen == "champion":
                self.post.on_champion(now, SOURCE_CHAMPION)
            self.enter_path = None
            if screen is not None and self.keep_all:
                name = f"{screen}_{now:%H%M%S}_enter.png"
                self.enter_path = screenshots.path_for(self.run_dir, name)
                if _shot(self.enter_path, frame, self.log, self.shot_errors):
                    self.log(f"[{now:%H:%M:%S}] 进入{self._label(screen)}，已存截图")
                else:
                    self.log(f"[{now:%H:%M:%S}] 进入{self._label(screen)}，截图没存下")
                    self.enter_path = None  # 没存下：离开时别把一个不存在的位置交出去当证据
            elif screen is not None:
                self.log(f"[{now:%H:%M:%S}] 进入{self._label(screen)}")
            self.current, self.frames, self.placement = screen, 0, None
            self._reset_xp()
        if screen is not None:
            self.last = (frame.copy(), now)
            self.frames += 1
        if screen == "xp":
            self._watch_xp(frame, now, calibrated_rois=calibrated_xp_rois)
        if screen == "match_start" and not self.post.info_complete():
            self.post.on_match_start(read_match_start(self.engine, frame, self.start_cfg), now)
        if screen == "eliminated" and self.placement is None:
            self._read_placement(frame, now)

    def leave(self):
        """离开当前画面：存下最后一帧（保留全部时，只看到一帧的话进入时已经存过了；否则只存要读的经验值页）；
        如果是经验值页、这次停留还没读全，识别最后一帧（总结页正在读时先留着）。"""
        if self.current is not None:
            last_frame, last_time = self.last
            path = self.enter_path
            read_last = self.current == "xp" and not self.xp_full
            if (self.frames > 1) if self.keep_all else read_last:
                name = f"{self.current}_{last_time:%H%M%S}_leave.png"
                path = screenshots.path_for(self.run_dir, name)
                if _shot(path, last_frame, self.log, self.shot_errors):
                    self.log(f"[{last_time:%H:%M:%S}] 离开{self._label(self.current)}，已存最后一帧")
                else:
                    self.log(f"[{last_time:%H:%M:%S}] 离开{self._label(self.current)}，截图没存下")
                    path = None
            if read_last:
                self.held = (last_frame, path, last_time, self.xp_environment, self.xp_cfg,
                             self.xp_official_ok, self.on_xp_official,
                             self.xp_cal_ok, self.xp_tried_ids, self.xp_tried_rev, self.on_xp_profile)
            elif self.current == "xp":
                if self.xp_official_ok is not None and self.on_xp_official is not None:
                    self.on_xp_official(last_frame, self.xp_official_ok)
                if self.xp_cal_ok is not None and self.xp_tried_ids and self.on_xp_profile is not None:
                    self.on_xp_profile(self.xp_tried_ids, self.xp_cal_ok, self.xp_tried_rev)
        self._read_held()

    def _watch_xp(self, frame, now, *, calibrated_rois=None):
        """停在经验值页：数字停下来了（那几格和这一段开头那张差不多、过了 still.seconds 秒）就读这一张。
        先只读 RP 那四格：对上了、是这一局的，马上响提示音，再存截图、读整页（2026-11-04：读整页、存截图要将近一秒，
        玩家看到数字停了常常马上就走，听起来像"切出去才响"）；四格对不上（动画还没播完）就不读整页，过一会儿再试。"""
        rule = self.xp_cfg["still"]
        tick = time.monotonic()
        rois = calibrated_rois
        if calibrated_rois is None:
            rois = self.xp_regions(frame, self.xp_environment) if self.xp_regions is not None else None
            snapshot = numbers_snapshot(frame, self.xp_cfg, field_rois=rois)
            if self.still is None or numbers_moved(self.still[0], snapshot, self.xp_cfg):
                self.still = (snapshot, tick)  # 还在动：从这一张重新算
                return
            if (self.xp_full or tick - self.still[1] < rule["seconds"] - 0.01 or self.xp_reads >= rule["max_reads"]
                    or (self.xp_read_at is not None and tick - self.xp_read_at < rule["retry_seconds"])):
                return
        if self.busy():
            return
        self.xp_reads += 1
        self.xp_read_at = tick
        if self.xp_regions is not None and calibrated_rois is None:
            rois = self.xp_regions(frame, self.xp_environment, probe=True)
        # 刚在这一页校准出来的（官方区域认不出这一页）先用它读
        for rois in self._xp_orders(rois, calibrated_first=calibrated_rois is not None):
            rp, known = read_rp(self.engine, frame, self.xp_cfg, field_rois=rois)
            if rois is None:
                self.xp_official_ok = bool(self.xp_official_ok) or rp is not None
            elif self.xp_profile_ids:
                self.xp_tried_ids = self.xp_profile_ids
                self.xp_tried_rev = self.xp_profile_revision
                if rp is None:
                    self.xp_cal_ok = bool(self.xp_cal_ok)
            if rp is not None:
                break
        else:
            return  # 顶部的数字和三个合计还对不上：动画多半还没播完
        self.log(f"[{now:%H:%M:%S}] 经验值页的数字停下了，RP {rp:+d} 对上了")
        if self.on_read is not None and self.post.xp_pending():
            self.on_read(now)
        path = screenshots.path_for(self.run_dir, f"xp_{now:%H%M%S}_still.png")
        saved = _shot(path, frame, self.log, self.shot_errors)
        reading, problems = read_xp(self.engine, frame, self.xp_cfg, known=known, field_rois=rois)
        if rois is not None and self.xp_tried_ids:
            self.xp_cal_ok = bool(self.xp_cal_ok) or (not problems)
        first_full = self.post.on_xp(reading, problems, path if saved else None, now)
        self.xp_full = not problems
        if self.xp_full and self.xp_cfg["fields"]["progress"].get("layout_from_next_rank"):
            best = self.post.xp[0] if self.post.xp is not None else reading
            self.xp_full = ranks.score(best.get("rank_tier"), best.get("rank_division"), best.get("rank_progress")) is not None
        if first_full and self.on_read is not None:
            self.on_read(now)  # 这一局第一次读全（上面没响过的话，比如在大厅里打开的、只有经验值页的局）

    def _xp_orders(self, rois, *, calibrated_first=False):
        """经验值页先后用哪几套区域读：先官方的，读不出来再用校准过的；玩家自己保存的校准反过来。"""
        if not rois:
            return (None,)
        return (rois, None) if self.xp_user_regions or calibrated_first else (None, rois)

    def _read_held(self):
        """识别先留着的经验值页最后一帧（总结页正在读时不读）。"""
        if self.held is None or self.busy():
            return
        held = self.held
        self.held = None
        if len(held) >= 11:
            frame, path, when, environment, cfg, official_ok, report, cal_ok, cal_ids, cal_rev, cal_report = held[:11]
        else:
            frame, path, when, environment, cfg, official_ok, report = held
            cal_ok = cal_report = None
            cal_ids, cal_rev = (), None
        rois = self.xp_regions(frame, environment, probe=True, exiting=True) if self.xp_regions is not None else None
        tries = []
        for rois in self._xp_orders(rois):
            tries.append(read_xp(self.engine, frame, cfg, field_rois=rois))
            if rois is None:
                # 末帧可能仍在播放动画 只有稳定帧也试过才记失败 0 分和负分同样有效
                result = tries[-1][0]
                delta = result.get("rp_delta")
                if delta is not None and delta == result.get("rp_shown"):
                    official_ok = True
            else:
                if not tries[-1][1] and tries[-1][0].get("rp_delta") is not None:
                    if not cal_ids and self.xp_profile_ids:
                        cal_ids, cal_rev = self.xp_profile_ids, self.xp_profile_revision
                        cal_ok = True
                    elif cal_ids and self.xp_profile_ids == cal_ids and self.xp_profile_revision == cal_rev:
                        cal_ok = True
            if not tries[-1][1]:
                break
        if official_ok is not None and report is not None:
            report(frame, official_ok)
        if cal_ok is not None and cal_ids and cal_report is not None:
            cal_report(cal_ids, cal_ok, cal_rev)
        reading, problems = min(tries, key=lambda read: len(read[1]))
        if self.post.on_xp(reading, problems, path, when) and self.on_read is not None:
            self.on_read(when)

    def _read_placement(self, frame, now):
        """读淘汰画面上的名次。没读出来时只在第一帧提示一次，之后每帧再试。"""
        reading = read_eliminated(self.engine, frame, self.elim_cfg)
        self.placement = reading["placement"]
        if self.placement is not None:
            self.log(f"[{now:%H:%M:%S}] 淘汰画面：排名第 {self.placement}")
            self.post.on_eliminated(self.placement, reading["score"], now)
        elif self.frames == 1:
            self.log(f"[{now:%H:%M:%S}] 淘汰画面：没读出名次（原文：{reading['raw'] or '无'}），下一帧再读")

    def _label(self, screen):
        return self.screens["screens"][screen]["label"]


class SeasonWatcher:
    """录入历史赛季数据（2026-11-01 用户定的，见 season_import.py、season_stats.py）：设置页按了"录入历史赛季数据"以后
    的几分钟里，认出游戏里的数据页（右边的下拉菜单收着）就读，存成待核对，玩家在 Evo 窗口的"赛季"页面核对、保存：
    - 右边一栏（玩家在下拉菜单里选的赛季）：连续两张读到的一样（刚切过来数字可能还在变）、没被鼠标弹出的说明框挡住，
      就存下、响一声（"总结页读完了"那一声）。这一次录入里读过、数字没变的不再存、不再响；0 局的赛季不记
    - 中间一栏（大逃杀生涯合计）：同样连续两张一样就存，每次录入存一次
    - 只读自己的：页面上的名字要是 Evo 认识的自己的名字（对局里出现过的）；Evo 还没记过一局时都算自己的
    对局中不读。认这一页、读数都只在录入模式里做，平时一点不多花。"""

    OWNER_SECONDS = 30  # 读过一次页面上的名字，这么久之内回到数据页（比如下拉菜单收起来）不再读

    def __init__(self, engine, conn, post, log, play=None):
        self.engine, self.conn, self.post, self.log = engine, conn, post, log
        self.play = play or sounds.play
        self.pages = {}  # 语言 → 数据页识别器，首次用到时才加载规则和参照图
        self.until = None
        self.saved = 0  # 这一次录入存了几项
        self._reset()

    def _reset(self):
        self.memo = {}  # 每种语言各自缓存上次读过的区域
        self.last = {}  # 每一栏上一张读到的语言、哪一项和读数，连续两张一样才存
        self.stored = {}  # 这一次录入存过的：哪一项 → 读数（数字没变就不再存）
        self.said = set()  # 已经在日志里说过的（被挡住、0 局、不是自己的），每项只说一次
        self.owner = None  # 页面上的名字和它是不是自己：(名字, 是不是自己, 读的时刻)
        self.showing = False  # 上一张是数据页（截图加快）

    @property
    def on(self):
        return self.until is not None

    def check_mode(self, now, refresh):
        """设置每隔几秒刷新一次，每轮截图都检查是否已经到期。"""
        until = season_import.until() if refresh else self.until
        if until is None or now >= until:
            if self.on:
                self.stop(now)
            return
        if not self.on:
            self.log(f"[{now:%H:%M:%S}] 录入历史赛季数据：开始（{until:%H:%M} 结束）。"
                     "在游戏里打开数据页，一个一个点下拉菜单里的赛季")
            self.saved = 0
            self._reset()
        self.until = until

    def stop(self, now):
        """录入模式结束了（到时间、点了"结束"、停止记录）。"""
        if self.on:
            self.log(f"[{now:%H:%M:%S}] 录入历史赛季数据：结束，这次存了 {self.saved} 项待核对"
                     + ("，到 Evo 窗口的\"赛季\"页面核对、保存" if self.saved else ""))
        self.until = None
        self._reset()

    def skip_frame(self):
        self.showing = False
        self.last.clear()

    def _find_page(self, frame, languages):
        """自动语言尚未确定时，也让数据页参与识别。两个语言都认出角标时，以能读出赛季标题的为准。"""
        from season_stats import SeasonPage
        first = None
        for lang in languages:
            if lang not in self.pages:
                self.pages[lang] = SeasonPage(self.engine, lang=lang)
            page = self.pages[lang]
            if not page.on_page(frame):
                continue
            label = page.label(frame, self.memo.setdefault(lang, {}))
            if label[0] is not None:
                return lang, label
            if first is None:  # 赛季标题读不出时，仍可读中间的生涯合计
                first = lang, label
        return first

    def update(self, screen, frame, now, in_match, languages):
        """screen 为 None 且不在对局中时，才尝试识别录入模式的数据页。"""
        if screen is not None or in_match:
            self.skip_frame()
            return
        found = self._find_page(frame, languages)
        if found is None:
            self.skip_frame()
            return
        self.showing = True
        lang, (season, kind, season_name, _) = found
        if not self._own(self.pages[lang], frame, now):
            self.last.clear()
            return
        if season is not None:
            self._panel("season", (season, kind), season_name, frame, now, lang)
        else:
            self.last.pop("season", None)
        self._panel("career", (None, "career"), "大逃杀", frame, now, lang)

    def _own(self, page, frame, now):
        """页面上的名字是不是自己（结果留 OWNER_SECONDS 秒）。"""
        if self.owner is None or (now - self.owner[2]).total_seconds() > self.OWNER_SECONDS:
            name = page.name(frame)
            mine = {storage.untagged_key(k) for k in storage.known_names(self.conn)} | (
                {storage.untagged_key(self.post.player_name)} if self.post.player_name else set())
            own = name is not None and (not mine or any(
                storage.same_name(storage.untagged_key(name), known) for known in mine))  # 数据页上的名字不带战队标签
            self.owner = (name, own, now)
            if not own:
                self._say(("owner", name), now, f"数据页上是 {name or '（名字没读出来）'}，不是 Evo 认识的你的名字，不读"
                          "（只录自己的；好友资料页也是这一页）")
        else:
            self.owner = (*self.owner[:2], now)
        return self.owner[1]

    def _panel(self, panel, key, season_name, frame, now, lang):
        from season_stats import check, empty, show
        reading = self.pages[lang].read(frame, panel, self.memo[lang])
        what = "生涯合计" if key[0] is None else f"第 {key[0]} 赛季 {'排位' if key[1] == 'ranked' else '全部'}"
        if reading["obscured"]:
            self.last.pop(panel, None)
            self._say(("obscured", key), now, f"数据页（{what}）被鼠标弹出的说明框挡住了，把鼠标移开一点")
            return
        values = reading["values"]
        if not values:
            self.last.pop(panel, None)
            self._say(("blank", key), now, f"数据页（{what}）没读到数字，继续等待读取")
            return
        current = (lang, key, values)
        stable = self.last.get(panel) == current
        self.last[panel] = current
        if not stable or self.stored.get(key) == values:
            return
        values, approx, problems = check(values, reading["approx"])
        if empty(values):
            self.stored[key] = reading["values"]
            self._say(("empty", key), now, f"数据页：{what} 0 局，不记")
            return
        stat_id = storage.save_season_pending(self.conn, {
            "player_name": self.owner[0], "account_id": self.post.account_id,
            "season": key[0], "kind": key[1], "season_name": season_name,
            **values, "approx": sorted(approx), "read_at": f"{now:%Y-%m-%d %H:%M:%S}",
            "review_note": "\n".join(problems) or None})
        self.stored[key] = reading["values"]  # 拒绝降级也记住当前读数 避免稳定残缺帧重复校验与查库
        if stat_id is None:
            return
        self.saved += 1
        self.log(f"[{now:%H:%M:%S}] 数据页：{what} 存成待核对（{show(values, approx)}）")
        for p in problems:
            self.log(f"           ⚠ {p}")
        if key[0] is not None:
            self.play("summary")

    def _say(self, what, now, text):
        if what not in self.said:
            self.said.add(what)
            self.log(f"[{now:%H:%M:%S}] {text}")


class Usage:
    """CPU、内存占用：每 USAGE_EVERY_SECONDS 秒在日志里写一行，记录结束时写整段的平均。"""

    def __init__(self, log, watch=None, alert=None, engine=None):
        self.log = log
        self.watch = watch  # system_load.Watch：占用那一行下面再写一行"电脑："（内存、显存、显卡、Apex 和内置 OBS 的占用）
        self.alert = alert  # system_load.FullAlert：对局中内存、显存连着两次快满时在消息中心记一条（要和 watch 一起给）
        self.engine = engine  # ocr.LazyEngine 可选 用于每 5 分钟附带本段模型加载释放增量与驻留态
        if watch is not None:
            watch.start()
        self.start = self.mark = (perf_counter(), process_time())
        self.frames = self.stale = self.black = 0  # 上次写的时候截了几张、其中几次没有新画面、新画面里几张全黑
        self.ocr_mark = (engine.loads, engine.releases, engine.calls) if engine is not None else (0, 0, 0)
        self.longest = 0.0  # 这一段处理得最慢的一张用了几秒（SlowFrames）

    def tick(self, frames, in_match, stale=0, label="", black=0, took=0.0):
        """stale：到现在一共几次没有新画面；label：现在的截法；black：到现在新画面里一共几张全黑；
        took：刚处理完的这一张用了几秒（SlowFrames.finish）。写的是最近这一段的：
        几张新画面（其中几张全黑）、截法（2026-11-30：日志 2FEPU3 里看不出截到的是不是新画面、是不是游戏），
        最慢的一张超过 1 秒时也写（2026-12-02：日志 EU8PH6 里 Evo 卡了 5 分钟，只能从"最近 7 分钟"看出来）。"""
        self.longest = max(self.longest, took)
        wall, cpu = perf_counter(), process_time()
        if wall - self.mark[0] >= USAGE_EVERY_SECONDS:
            share = (cpu - self.mark[1]) / (wall - self.mark[0]) * 100
            shots, fresh = frames - self.frames, (frames - stale) - (self.frames - self.stale)
            dark = black - self.black
            rate = "对局中 0.3s/帧" if in_match else "平时 1s/帧"
            dark_part = f"（全黑 {dark} 张）" if dark else ""
            parts = [
                f"占用：{(wall - self.mark[0]) / 60:.0f} 分钟 CPU 平均 {share:.0f}% 个核",
                f"内存 {memory_mb()[0]:.0f} MB",
                rate,
                f"共截 {frames}｜本段截 {shots} 新 {fresh}{dark_part}",
            ]
            if label:
                parts.append(f"截屏:{label}")
            if self.engine is not None:
                dl = self.engine.loads - self.ocr_mark[0]
                dr = self.engine.releases - self.ocr_mark[1]
                dc = self.engine.calls - self.ocr_mark[2]
                self.ocr_mark = (self.engine.loads, self.engine.releases, self.engine.calls)
                if dl or dr or dc or self.engine.loaded:
                    parts.append(f"OCR 载{dl}/释{dr}/调{dc}({'常驻' if self.engine.loaded else '已释'})")
            if self.longest >= 1:
                parts.append(f"最慢的一张 {self.longest:.0f} 秒")
            lines = ["｜".join(parts)]
            self.mark = (wall, cpu)
            self.frames, self.stale, self.black = frames, stale, black
            self.longest = 0.0
            pc = self.watch.text() if self.watch is not None else ""
            if pc:
                lines.append(f"           {pc}")
                sent = self.alert.check(self.watch.full, in_match, self.watch.recording) if self.alert is not None else []
                if sent:
                    names = {"memory": "内存", "vram": "显存"}
                    lines.append(f"           已在消息中心提醒玩家：对局中{'、'.join(names[k] for k in sent)}快用完了")
            # 此处有意为之 占用与电脑明细并成单条多行块 防止倒序导出时子行翻到父行上方
            self.log("\n".join(lines))

    def total(self):
        wall, cpu = perf_counter() - self.start[0], process_time() - self.start[1]
        return f"CPU 平均 {cpu / wall * 100:.0f}% 个核" if wall > 0 else "CPU -"


def classify(feed, have_screen, last_screen, detect, frame, *, context=None, last_context=None):
    """这次画面属于哪一种 画面没变且识别上下文未变时复用上次结论

    返回 (结论, 是否已有结论, 是否复用缓存)
    """
    if have_screen and not feed.fresh and context == last_context:
        return last_screen, True, True
    return detect(frame), True, False


class CalibrationAspectWatcher(AspectWatcher):
    def _memory_key(self):
        # 历史投票只在官方候选和截图比例中选择，无法判断拉伸后的非官方全屏比例。
        if not is_official_aspect(self.file_aspect):
            return None
        return super()._memory_key()


def collect(db_path=None, interval=1.0, fast=0.3, summary_timeout=10.0, match_interval=None,
            stop=None, deadline=None, log=print, status=None, keep_all=None, game_aspect=None, usage_root=None):
    """采集主循环：一直截屏、识别、记录，直到下面任何一种情况发生，然后安全收尾（没存完的局存下、释放截屏和识别模型）：
    - stop（threading.Event）被设置：托盘程序在游戏关闭、暂停或退出时用它喊停
    - 到达 deadline（time.monotonic() 的时刻）
    - 在终端按 Ctrl+C
    interval：平时每隔几秒截一张；fast：停在总结页、数字还没读全时，和停在经验值页时；match_interval：对局中（默认看 config/hud.json，0.3 秒）
    log：输出一行文字的函数（终端里是 print，托盘程序里写进日志文件）
    status：字典，记下的局数会实时写进 status["saved"]（托盘图标显示用）
    keep_all：保留全部截图。None = 按设置页的开关（screenshots.keep_all()），每局结束时再看一眼，
    改了从下一局开始生效；True / False = 整次记录都这样（测试时直接指定）
    game_aspect：游戏画面比例。None = 按设置页（默认自动检测，读 Apex 的视频设置文件；文件里没有能用的全屏分辨率时
    看游戏画面认，见 game_aspect.py），每隔几秒看一眼；"16:10" 等 = 整次记录都这样（测试时直接指定）
    usage_root：量对局中的占用时从哪个进程算起（托盘程序传它自己的进程号，连同窗口一起算）；None = 只算记录程序自己
    返回这次一共记下了几局。"""
    # 截图转色、缩放和模板匹配都用 OpenCV；默认会按 CPU 核数开线程。
    # 每 0.3 秒一张时，多线程唤醒的开销反而更大，也会和游戏抢 CPU。
    # 必须在建截屏对象之前设置：WGC、dxcam 的转色同样会用到它。
    cv2.setNumThreads(1)
    set_low_priority()
    dx_warnings = capture.DxcamWarnings.attach(log)  # dxcam 自己的警告写进日志（以前没人接，截屏卡住时日志里看不出来）
    # 先建截屏对象（按设置页的截屏方式，默认截整个屏幕，见 wgc_capture.py）：建不起来（或要新开进程才生效，
    # capture.NeedRestart）就不建这次的截图文件夹
    try:
        camera = wgc_capture.GameCamera(log)
    except BaseException:
        dx_warnings.detach()
        raise
    feed = capture.FreshFrames(camera)  # 拿不到新画面时沿用上一张，但记下来（StaleWatch 写日志）
    stale = StaleWatch(log)
    black = BlackWatch(log)
    grab_errors = GrabErrors(log)  # 截屏出错：同一种 1 分钟只写一次
    no_game = NoGameWatch(log)
    slow = SlowFrames(log)  # 处理一张特别慢时写日志：慢在哪几步
    db_path = account_store.active_db(db_path)
    usage = Usage(log, watch=system_load.Watch(), alert=system_load.FullAlert())
    meter = evo_usage.MatchMeter(usage_root, log, evo_usage.usage_path(db_path))  # 用真的时钟：CPU 占用要按真的时间算
    run_dir = CAPTURES_DIR / "live" / datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    conn = _connect_with_retry(db_path, log)
    checkpoints = StatusTracker(log, conn)
    if calibration.clear_old_flags(conn):  # 以前大厅校准对不上标的待确认（2026-11-11 起改成战绩页显示校准行）
        log("以前因为大厅校准对不上标成待确认的局，已经取消（现在战绩页单独显示一行校准分数）")
    for line in calibration.drop_misreads(conn):  # 以前读错的大厅读数（前后一样、夹在中间不一样的）：删掉
        log(line)
    for line in calibration.fix_rps(conn):  # 以前的局：每一小段只缺一局 RP 的，按前后的段位补上、改过来
        log(line)
    filled = calibration.fill_ranks(conn)  # 以前没有段位的局：用前后的大厅、经验值页和各局 RP 补上
    if filled:
        log(f"以前没有段位的 {len(filled)} 局补上了段位（其中 {sum(not full for _, full, _ in filled)} 局只补了大段），"
            f"编号 {'、'.join(str(i) for i, _, _ in filled)}")

    def keep_now():
        return screenshots.keep_all() if keep_all is None else keep_all

    keep = keep_now()
    tidied = {"deleted": 0, "converted": 0, "freed": 0}  # 这次记录识别完删掉的截图、转成 JPG 的总结页截图
    protect = set()  # 中途关掉"保留全部截图"时，关之前存下的截图：不删（以前存下的不自动删）
    summary = None

    def latest_match_id():
        """仅在占用真正提交时按需查最新局号 避免无提交帧产生多余查询或计数漂移。"""
        try:
            row = conn.execute("SELECT MAX(match_id) FROM matches").fetchone()
            return row[0] if row else None
        except sqlite3.Error:
            return None

    def round_end():
        """一局彻底结束（下一局开局、回到大厅，或停止记录）：先结算本局占用、看一眼"保留全部截图"开关
        （设置页改了，从下一局开始生效），再删掉这次记录里不需要的截图（只留"待确认"的局要用的）。开着时什么都不删。"""
        nonlocal keep, other, summary
        if summary is not None:
            # 此处有意为之 刚落库即在切屏日志前提交本局占用 避免连续无总结页局丢失 pending 或误归下一局
            meter.commit_round(summary.saved + post.inserted, match_id=latest_match_id)
        if keep_now() != keep:
            keep = other.keep_all = not keep
            if keep:
                log("           设置页打开了\"保留全部截图\"：从下一局开始全部保留，刚结束的这一局也不删")
            else:
                protect.update(p.resolve() for p in run_dir.rglob("*.png"))
                log(f"           设置页关掉了\"保留全部截图\"：从下一局开始识别完就删，之前存下的 {len(protect)} 张不删")
        if keep:
            return
        done = screenshots.tidy(conn, run_dir, protect)
        if done.deleted or done.converted:
            tidied["deleted"] += done.deleted
            tidied["converted"] += done.converted
            tidied["freed"] += done.freed
            log(f"           识别完删掉 {done.deleted} 张截图，总结页截图 {done.converted} 张转成 JPG"
                f"（腾出 {done.freed / 2 ** 20:.0f} MB）")

    name_cfg = load_config("player_name.json")
    post = PostMatch(conn, log=log, name_slip=name_cfg["slip_similarity"], on_round_end=round_end,
                     on_match_saved=checkpoints.on_match_saved)

    # clock 用 lambda 包一层：测试时会把本文件的 time 换成假时钟
    engine = LazyEngine(SMALL_CROP_PARAMS, MODEL_IDLE_SECONDS, clock=lambda: time.monotonic(), log=log)
    usage.engine = engine
    detector = GameScreens(engine, log=lambda message: log(f"[{datetime.now():%H:%M:%S}] {message}"))
    roi_resolver = RoiResolver(official_first=True, check_seconds=ROI_CHECK_SECONDS, clock=lambda: time.monotonic())

    def calibration_milestone(milestone, _size):
        sound, message = {
            "core_ready": ("summary", CORE_READY_MESSAGE),
            "prompt_pack": ("summary", "提示音：本局自动适配已完成，请前往游戏内「组合包」页面开启 1 个组合包以完成开箱区域适配"),
            "full_ready": ("xp", "提示音：全套页面（战绩 + 开箱）自动适配已完成"),
        }[milestone]
        log(message)
        if sounds.enabled():
            sounds.play(sound)

    live_cal = LiveCalibrationManager(store=roi_resolver.store, resolver=roi_resolver, engine=engine, log=log,
                                      on_milestone=calibration_milestone, clock=lambda: time.monotonic())
    refresh_rois = True
    screen_rois = {}
    roi_rev = 0
    hud_seen, hud_counted, hud_profiles = False, 0, ()  # 这一局认出过自己的传奇没有、算到第几局；对局界面用的是哪几份校准

    def refresh_summary_rois():
        nonlocal refresh_rois, live_cal
        refresh_rois = True
        live_cal.refresh()

    def set_screen_roi(language, resolved, name):
        nonlocal detector, roi_rev
        overrides = screen_rois.setdefault(language, {})
        box = resolved.field_rois.get(name)
        if box is None:
            overrides.pop(name, None)
        else:
            overrides[name] = box
        detector.set_roi_overrides(overrides, language)
        roi_rev += 1

    def xp_regions(frame, environment, *, probe=False, exiting=False):
        nonlocal live_cal, in_match, other
        if environment is None:
            return None
        language, ratio, bars = environment
        resolved = None
        if probe and not in_match.active:  # 对局中不跑校准（原则 2）
            resolved = live_cal.maybe_calibrate_xp(frame, screen="xp", language=language, bars=bars, aspect=ratio,
                                                  now_ts=time.monotonic(), exiting=exiting)
            if resolved is not None:
                set_screen_roi(language, resolved, "xp_screen")
        if resolved is None:
            resolved = roi_resolver.resolve_xp(frame.shape[1::-1], language, ratio, bars)
        other.xp_profile_ids = resolved.profile_ids
        other.xp_profile_revision = roi_resolver.revision
        other.xp_user_regions = resolved.user_saved or not roi_resolver.official_first
        return resolved.field_rois or None

    def note_official(page, frame, success=True):
        """官方区域读了一次这个画面：读出来没有（读得出来的画面不用校准，见 resolver.official_regions_fail）。"""
        roi_resolver.note_official(page, frame.shape[1::-1], layout.game_aspect(), success)

    def finish_hud_calibration():
        nonlocal in_match, live_cal
        if not in_match.active and live_cal.maybe_calibrate_buffered_hud(
                language=lang, replay=in_match.replay_hud_frame) is not None:
            refresh_summary_rois()

    def before_hud_hand_over():
        nonlocal summary, in_match, live_cal
        summary.catch_up()
        if in_match.ending == "stop":
            live_cal.discard_hud_frames()
        else:
            finish_hud_calibration()

    def sample_hud(frame, now, tick, ratio, bars):
        nonlocal in_match, live_cal, hud
        if in_match.done:
            return False
        state = in_match.state if in_match.saw_game else None
        sampled = live_cal.buffer_hud_frame(frame, hud=hud, in_match=True, confirmed_alive=state == STATE_ALIVE,
                                            spectating=state == STATE_DEAD, knocked=state == STATE_KNOCKED,
                                            language=lang, bars=bars, aspect=ratio, now_ts=tick)
        if sampled and state != STATE_ALIVE:
            in_match.note_calibration_alive(now)
        return sampled

    lang = detector.lang  # 各部分现在用哪种游戏语言的规则（见 game_lang.py）
    hud = Hud(engine, lang=lang)
    match_interval = hud.cfg["match_interval"] if match_interval is None else match_interval
    cues = SoundCues(log)
    speed = FullSpeed(log)
    shot_errors = ShotErrors(log)
    def report_profile_result(page_label, profile_ids, success, revision=None):
        nonlocal live_cal
        if roi_resolver.record_result(profile_ids, success, revision=revision):
            log(f"           UI 校准连续 {FAILURE_THRESHOLD} 局未能正确读出{page_label}，"
                "已暂停使用对应配置，改用其他已验证区域或官方区域。原配置已保留，可在识别校准中心重新验证")
            live_cal.on_profile_suspended(profile_ids)
            refresh_summary_rois()

    summary = SummaryWatcher(engine, load_config("summary.json", lang), conn, post, run_dir, log, summary_timeout,
                             PlayerNameReader(engine, name_cfg), on_read=cues.summary_read, roi_resolver=roi_resolver,
                             on_roi_fallback=refresh_summary_rois, shot_errors=shot_errors)
    summary.on_roi_suspended = live_cal.on_profile_suspended

    def screens_busy():
        nonlocal summary
        return summary.waiting

    other = ScreenWatcher(engine, detector.cfg, load_config("xp.json", lang), load_config("match_start.json", lang),
                          load_config("eliminated.json", lang), post, run_dir, log, keep_all=keep,
                          busy=screens_busy,
                          on_read=cues.xp_read, xp_regions=xp_regions, shot_errors=shot_errors)
    other.on_xp_profile = lambda ids, ok, rev=None: report_profile_result("经验值页", ids, ok, revision=rev)

    def save_hud(frame, name):
        path = screenshots.path_for(run_dir, name)
        _shot(path, frame, log, shot_errors)

    def keep_screens():
        nonlocal other
        return other.keep_all

    in_match = InMatchWatcher(hud, post, log, name_cfg, save=save_hud,
                              keep_all=keep_screens, before_hand_over=before_hud_hand_over,
                              before_next_match=checkpoints.before_next_match)
    lobby = LobbyWatcher(LobbyReader(engine, load_config("lobby.json", lang)), post, conn, log,
                         on_official=partial(note_official, "lobby"))
    seasons = SeasonWatcher(engine, conn, post, log)  # 录入历史赛季数据（设置页的按钮）
    packs = PackWatcher(engine, conn, log, roi_resolver=roi_resolver, auto_calibrator=live_cal)
    platform_session = game_accounts.PlatformSession(conn, log=log)

    def _sync_post_account(acct_id):
        try:
            post.set_account_id(acct_id)
        except sqlite3.Error as err:
            log(f"平台账号：同步会话账号失败，稍后重试（{err}）")

    init_acct, _, _ = platform_session.refresh(in_match=False, force=True, player_name=post.player_name)
    if init_acct is not None:
        _sync_post_account(init_acct)

    def _resolve_pack_account():
        acct_id = platform_session.ensure_resolved(post.player_name)
        if acct_id is not None and acct_id != post.account_id:
            _sync_post_account(acct_id)
        return acct_id

    def _recording_account_meta():
        acct_id = post.account_id
        identity = platform_session.identity
        if acct_id is None and identity is not None and post.player_name:
            # 平台身份暂挂时绝不绕过同平台占用约束按游戏名猜号，先走正式解析
            acct_id = platform_session.ensure_resolved(post.player_name)
            if acct_id is not None:
                _sync_post_account(acct_id)
        if acct_id is None and identity is None:
            try:
                acct_id = game_accounts.resolve_recording_account_id(
                    conn, match_id=post.match_id, player_name=post.player_name
                )
            except sqlite3.Error:
                acct_id = None
        return recording_accounts.build_account_meta(
            acct_id,
            identity=identity,
            player_name=post.player_name,
            db_name=Path(db_path).name,
        )

    # 录像开关默认关闭 mode 取开局横幅模式 place 取本局名次供删前核对防误删
    recording = match_recording.MatchRecorder(
        log,
        mode=lambda: post.info.get("mode"),
        account=_recording_account_meta,
        place=post.place,
    )
    ob_session = None
    if observer_mode is not None and observer_mode.is_ob_edition_enabled(recording.settings()):
        ob_session = observer_mode.ObserverSession(
            data_dir=recording.data_dir,
            log=log,
            clock=lambda: time.monotonic(),
        )

    def season_languages():
        nonlocal detector
        preferred = detector.lang
        if detector.locked:
            return (preferred,)
        return (preferred, *(lang for lang in detector.detectors if lang != preferred))

    def probe_unknown_page(frame, ratio, bars, tick):
        nonlocal live_cal
        for page, probe, field in (("lobby", live_cal.maybe_calibrate_lobby, "lobby_screen"),
                                   ("xp", live_cal.maybe_calibrate_xp, "xp_screen")):
            for candidate in season_languages():
                calibrated = probe(frame, screen=None, language=candidate, bars=bars, aspect=ratio, now_ts=tick)
                if calibrated is not None:
                    set_screen_roi(candidate, calibrated, field)
                    return page, candidate, calibrated
        return None

    def aspect_sources():
        """看游戏画面认比例时比哪些画面：认定了游戏语言就只比这种语言的；录入模式里加上数据页。"""
        nonlocal detector, seasons
        found = [detector.detectors[detector.lang]] if detector.locked else list(detector.detectors.values())
        if seasons.on:
            found.extend(seasons.pages[lang].detector for lang in season_languages() if lang in seasons.pages)
        return found

    # 游戏画面比例：视频设置文件里没有能用的全屏分辨率时看游戏画面认（左下角的传奇、各种画面），有也拿游戏画面核对
    # （进入画面时看一眼，对不上才核对）；看画面认出、换成的记在数据库旁边，下次直接用；用的比例记在截图文件夹里
    # （测试按它读截图）。见 game_aspect.py
    aspect = CalibrationAspectWatcher(log, clock=lambda: time.monotonic(), fixed=game_aspect,
                                      guess=AspectGuess(hud.legends, aspect_sources),
                                      record=run_dir / screenshots.ASPECT_RECORD, now=lambda: datetime.now(),
                                      memory=Path(db_path).parent / ASPECT_MEMORY)
    geometry_logged = set()
    watched_geometry = None

    def apply_fitted_geometry(size):
        nonlocal aspect, live_cal
        if aspect.fixed or aspect.manual:
            return False
        target = live_cal.target_aspect
        current = target or layout.game_aspect() or size[0] / size[1]
        fitted = next((value for candidate in season_languages()
                       if (value := live_cal.fitted_geometry(size, language=candidate, aspect=current)) is not None), None)
        if fitted is None:
            return target is not None
        ratio, margins = fitted
        ratio = target or ratio
        if ratio is not None:
            layout.set_game_aspect(ratio)
        layout.set_bars(margins)
        key = size, ratio, margins
        if key not in geometry_logged:
            geometry_logged.add(key)
            message = f"已沿用已校准的画面比例（{aspect_name(ratio or size[0] / size[1])}）用于开局画面与对局识别"
            log(message)
            aspect._write(message)
        return True

    def use_language(lang):
        """认定了游戏语言（或认出画面的语言变了，见 screens.GameScreens）：各部分换成这种语言的识别规则。"""
        nonlocal summary, other, detector, hud, in_match, lobby
        names = load_config("player_name.json", lang)
        summary.cfg, summary.names.cfg = load_config("summary.json", lang), names
        other.screens = detector.cfg
        other.xp_cfg, other.start_cfg, other.elim_cfg = (load_config(n, lang) for n in
                                                         ("xp.json", "match_start.json", "eliminated.json"))
        hud.use_language(lang)
        hud.field_rois = {}
        in_match.name_place = names["places"]["hud"]
        lobby.reader.cfg = load_config("lobby.json", lang)

    log(f"开始记录｜{'游戏窗口' if camera.method == 'wgc' else '屏幕'} {camera.width}x{camera.height}（截屏：{camera.label}）"
        f"｜频率 {match_interval:g}s/{interval:g}s｜库 {Path(db_path).resolve()}")
    if len(detector.detectors) > 1:
        log(f"认得出的游戏语言：{'、'.join(game_lang.label(x) for x in detector.detectors)}（认出第一个画面时定下来）")
    log(f"截图保存到: {run_dir.resolve()}（{'保留全部' if keep else '仅留总结页与待确认'}）")
    if detector.missing:
        log(f"⚠ 这些画面没有参照图，每次都要跑识别：{'、'.join(detector.missing)}（见 screens.py）")
    if hud.legends.missing:
        log(f"⚠ 这些传奇没有参照图，认不出来：{'、'.join(hud.legends.name(k) for k in hud.legends.missing)}"
            "（见 legends.py）")
    if hud.missing:
        log(f"⚠ 对局中缺参照图：{'、'.join(hud.missing)}（认不出观战、读不出伤害，见 hud.py）")

    def keep_going():
        return not (stop is not None and stop.is_set()) and (deadline is None or time.monotonic() < deadline)

    def total():
        nonlocal summary
        return summary.saved + post.inserted

    frames, last_seen, warned = 0, time.monotonic(), False  # 截了几帧；最近一次认出画面的时刻
    next_lang_check = time.monotonic()  # 下一次看设置页"游戏语言"的时刻
    roi_environment = None
    hud_after_results = False
    fg_gate = game_window.ScreenForegroundGate(clock=lambda: time.monotonic())
    fg_paused = False
    fg_pause_at = None
    lobby_tried = None
    lobby_ranked = False
    squad_out_pending = False
    last_heartbeat = time.monotonic()
    last_db_lock_log = None

    def emit_heartbeat(now_tick, force=False):
        nonlocal last_heartbeat
        if status is not None and (force or now_tick - last_heartbeat >= HEARTBEAT_SECONDS):
            last_heartbeat = now_tick
            status["heartbeat"] = now_tick

    def _log_db_busy(err):
        nonlocal last_db_lock_log
        now_tick = time.monotonic()
        if last_db_lock_log is None or now_tick - last_db_lock_log >= DB_LOCK_LOG_REPEAT_SECONDS:
            last_db_lock_log = now_tick
            log(f"⚠ 数据库持续被占用（{err}），跳过本帧写入，继续记录")

    def _guard_db(fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
            return True
        except sqlite3.OperationalError as err:
            if not _is_sqlite_busy(err):
                raise
            if getattr(conn, "in_transaction", False):
                conn.rollback()
            _log_db_busy(err)
            return False

    try:
        last_screen, have_screen, screen_key = None, False, None
        detecting_screen = False
        finishing_xp = False

        def _warn_mid_match():
            nonlocal in_match
            # 此处有意为之 仅在纯对局帧内告警 排除切屏检查与经验值页末帧补读防转场误报
            return in_match.active and not detecting_screen and not finishing_xp and last_screen is None

        engine.warn_if = _warn_mid_match
        emit_heartbeat(time.monotonic(), force=True)

        while keep_going():
            tick = time.monotonic()
            slow.start()
            on_summary = on_xp = False
            fg_ok = fg_gate.check() if camera.method != "wgc" else True
            if fg_ok is False:
                now = datetime.now()
                if not fg_paused:
                    fg_paused = True
                    fg_pause_at = tick
                    if status is not None:
                        status["fg_paused"] = True
                    desc = fg_gate.pause_description()
                    why = f"（{desc}）" if desc else ""
                    log(f"[{now:%H:%M:%S}] 游戏不在主屏前台{why}，整屏截屏暂停识别（保留当前缓冲）")
                seasons.skip_frame()
                last_screen, have_screen, screen_key = None, False, None
                squad_out_pending = False
                live_cal.reset_page_probe_baseline()
                live_cal.reset_probe_baseline()
                if speed.on:
                    speed.update(None, True)
                if ob_session is not None:
                    ob_session.on_foreground_lost(tick, recording)
                recording.tick_tail()
                engine.release_if_idle()
                usage.tick(frames, in_match.active, feed.stale, camera.label, feed.black, took=slow.finish())
                meter.tick(in_match.active, total(), match_id=latest_match_id)
                if status is not None:
                    status["saved"] = total()
                emit_heartbeat(tick)
                time.sleep(max(0, interval - (time.monotonic() - tick)))
                continue
            try:
                frame = feed.grab()  # 没有新画面时是上一张（和以前 dxcam 的 new_frame_only=False 一样）
            except Exception as e:  # 切换分辨率、切出游戏等情况，跳过这一次
                grab_errors.error(e, tick, datetime.now())  # 同一种错 1 分钟只写一次
                feed.fresh = False
                frame = None
            else:
                grab_errors.ok(datetime.now())
                stale.update(feed.fresh, tick, datetime.now())  # 很久没截到新画面：写进日志（截屏卡住了？）
                black.update(feed.fresh, feed.dark, tick, datetime.now(), camera.label)  # 截到的一直是全黑：写进日志
            slow.lap("截屏")

            now = datetime.now()
            refresh = not in_match.active and tick >= next_lang_check
            if refresh:  # 游戏语言和录入模式：即使暂时拿不到画面，也继续看设置
                next_lang_check = tick + game_lang.CHECK_SECONDS
                detector.use_choice(game_lang.choice())
                refresh_summary_rois()
            seasons.check_mode(now, refresh)
            if frame is None or not feed.fresh:
                seasons.skip_frame()
            if fg_paused:
                fg_paused = False
                if fg_pause_at is not None:
                    last_seen += max(0.0, tick - fg_pause_at)
                    fg_pause_at = None
                if status is not None:
                    status["fg_paused"] = False
                log(f"[{now:%H:%M:%S}] 游戏回到前台，恢复识别")
            if frame is not None:
                frames += 1
                if ob_session is not None and ob_session.process_frame(
                    frame,
                    tick,
                    hud=hud,
                    ocr_fn=engine,
                    recording=recording,
                    detector=detector,
                    aspect=layout.game_aspect(),
                    bars=layout.bars(),
                ):
                    # 此处有意为之 OB 帧早返回硬旁路个人对局、总结页、校准与 no_game 重启 保证零战绩污染
                    last_seen, warned = tick, False
                    engine.release_if_idle()
                    usage.tick(frames, False, feed.stale, camera.label, feed.black, took=slow.finish())
                    if status is not None:
                        status["saved"] = total()
                    emit_heartbeat(tick)
                    time.sleep(max(0, match_interval - (time.monotonic() - tick)))
                    continue
                size = frame.shape[1::-1]
                live_cal.discard_hud_frames_if_size_changed(size)
                fitted = False
                if not in_match.active:
                    if watched_geometry is not None:
                        layout.set_game_aspect(watched_geometry[0])
                        layout.set_bars(watched_geometry[1])
                    aspect.check(frame)  # 游戏画面比例（16:10、4:3 时界面摆法不一样，见 layout.py）
                    if refresh_rois:
                        live_cal.refresh_hud_profiles()
                    live_cal.on_frame(frame, language=detector.lang if detector.locked else None,
                                      aspect=layout.game_aspect(), bars=layout.bars(),
                                      inspect_video_config=not (aspect.fixed or aspect.manual))
                    watched_geometry = layout.game_aspect(), layout.bars()
                    fitted = apply_fitted_geometry(size)
                game_ratio, bars = layout.game_aspect(), layout.bars()
                environment = frame.shape[:2], game_ratio, bars
                if not in_match.active and (refresh_rois or environment != roi_environment):
                    refresh_rois, roi_environment = False, environment
                    # 自动识别语言时，各语言分别用自己的区域比轮廓、读关键字。
                    for candidate in detector.detectors:
                        cfg = summary.cfg if candidate == lang else None
                        resolved = roi_resolver.resolve_summary(size, candidate, game_ratio, bars, cfg=cfg)
                        set_screen_roi(candidate, resolved, "screen_summary")
                        set_screen_roi(candidate, roi_resolver.resolve_lobby(size, candidate, game_ratio, bars),
                                       "lobby_screen")
                        set_screen_roi(candidate, roi_resolver.resolve_xp(size, candidate, game_ratio, bars), "xp_screen")
                    hud_resolved = roi_resolver.resolve_hud(size, lang, game_ratio, bars)
                    hud.field_rois, hud_profiles = hud_resolved.field_rois, hud_resolved.profile_ids
                elif in_match.active and environment != roi_environment and screen_rois:
                    # 尺寸改变时先沿用官方区，离开对局后再读配置仓库。
                    hud.field_rois, hud_profiles = {}, ()
                    for candidate in screen_rois:
                        detector.set_roi_overrides(None, candidate)
                    screen_rois.clear()
                    roi_rev += 1
                    refresh_rois = True
                checked_own = in_match.active
                own_legend = hud.own_legend(frame) if checked_own else None
                hud_seen = hud_seen or own_legend is not None
                context = (detector.lang, detector.locked, detector.choice, environment, roi_rev)
                confirm_squad_out = False
                if own_legend is not None:
                    # 此处有意为之 认出自己 HUD 时跳过画面检测 清空缓存上下文防后续静态帧复用假 None
                    screen, have_screen, screen_key = None, False, None
                    squad_out_pending = False
                else:
                    detecting_screen = True
                    try:
                        screen, have_screen, reused = classify(
                            feed, have_screen, last_screen, detector.detect, frame,
                            context=context, last_context=screen_key)
                    finally:
                        detecting_screen = False
                    if not reused:
                        screen_key = (detector.lang, detector.locked, detector.choice, environment, roi_rev)
                    if (screen == "squad_out" and in_match.active
                            and in_match.votes and in_match.state != STATE_DEAD):
                        # 首帧的观战标签也可能是全队淘汰后的，不据此判定自己先成盒。旧帧不算确认。
                        if not feed.fresh or not squad_out_pending:
                            squad_out_pending = squad_out_pending or feed.fresh
                            screen, have_screen, screen_key = None, False, None
                        else:
                            squad_out_pending = False
                    elif feed.fresh:
                        # 直接切到赛后页面也能确认上一帧的返回大厅按钮。保留页面本身供后续读取。
                        confirm_squad_out = squad_out_pending and screen in ("summary", "xp")
                        squad_out_pending = False
                last_screen = screen
                if detector.lang != lang:
                    lang = detector.lang
                    use_language(lang)
                    refresh_summary_rois()
                    if not in_match.active:
                        hud_resolved = roi_resolver.resolve_hud(size, lang, game_ratio, bars)
                        hud.field_rois, hud_profiles = hud_resolved.field_rois, hud_resolved.profile_ids
                slow.lap("认画面")
                match_updated = False
                if screen in END_SCREENS and in_match.active:
                    # 赛后画面先结束对局，当帧即可参与校准探测。
                    _guard_db(in_match.update, "squad_out" if confirm_squad_out else screen, frame, now)
                    match_updated = True
                elif screen is None and not in_match.active and feed.fresh and not seasons.on and not packs.active:
                    # 没认出开局横幅时先查自己的 HUD，进入对局的这帧也不能跑校准 OCR。
                    _guard_db(summary.update, False, frame, now)
                    _guard_db(in_match.update, screen, frame, now)
                    match_updated = True
                sampled_hud = False
                can_sample_hud = screen is None and feed.fresh and not seasons.on and not packs.active
                if can_sample_hud and match_updated:
                    sampled_hud = sample_hud(frame, now, tick, game_ratio, bars)
                hud_busy = in_match.active or (screen is None and in_match.saw_game)
                lobby_rois = None
                calibrated_xp_rois = None
                if not hud_busy and not sampled_hud and feed.fresh and not seasons.on and not packs.active:
                    if screen is None:
                        if found := probe_unknown_page(frame, game_ratio, bars, tick):
                            screen, language, calibrated = found
                            rois = calibrated.field_rois
                            last_screen, have_screen = screen, False
                            match_updated = False
                            if language != lang:
                                detector.lang = lang = language
                                use_language(lang)
                                refresh_summary_rois()
                            if screen == "lobby":
                                lobby_rois = rois
                                lobby.user_regions = calibrated.user_saved or not roi_resolver.official_first
                                if calibrated.profile_ids and rois:
                                    lobby_tried = (calibrated.profile_ids, roi_resolver.revision,
                                                   lobby.user_regions, "lobby_panel" in rois)
                            elif screen == "xp":
                                calibrated_xp_rois = rois
                                other.xp_profile_ids = calibrated.profile_ids
                                other.xp_profile_revision = roi_resolver.revision
                                other.xp_user_regions = calibrated.user_saved or not roi_resolver.official_first
                    elif screen == "lobby":
                        calibrated = live_cal.maybe_calibrate_lobby(frame, screen=screen, language=lang, bars=bars,
                                                                   aspect=game_ratio, now_ts=tick)
                        if calibrated is not None:
                            set_screen_roi(lang, calibrated, "lobby_screen")
                            lobby_rois = calibrated.field_rois
                            lobby.user_regions = calibrated.user_saved or not roi_resolver.official_first
                            if calibrated.profile_ids and lobby_rois:
                                lobby_tried = (calibrated.profile_ids, roi_resolver.revision,
                                               lobby.user_regions, "lobby_panel" in lobby_rois)
                if screen is not None or hud_busy or sampled_hud or seasons.on or packs.active:
                    live_cal.reset_page_probe_baseline()
                if hud_busy or sampled_hud:
                    live_cal.reset_probe_baseline()
                    live_cal.restart_probes()
                elif feed.fresh and not seasons.on and (screen is not None or not packs.active):
                    calibrated = live_cal.maybe_calibrate_summary(frame, screen=screen, in_match=False, language=lang,
                                                                  bars=bars, aspect=game_ratio, now_ts=tick)
                    if calibrated is not None:
                        set_screen_roi(lang, calibrated, "screen_summary")
                        if screen in (None, "squad_out"):
                            screen, match_updated = "summary", False
                            last_screen, have_screen = screen, False
                else:
                    live_cal.reset_probe_baseline()
                if not in_match.active and screen in ("lobby", "summary", "xp"):
                    fitted = apply_fitted_geometry(size)
                    game_ratio, bars = layout.game_aspect(), layout.bars()
                on_summary, on_xp = screen == "summary", screen == "xp"
                speed.update(screen, hud_busy)  # 读结算画面、大厅时不让 Windows 降频
                cues.update(screen, now)  # 提示音：小队打完了（总结页读完了由 summary、经验值页读全了由 other 告诉它）
                if not in_match.active:
                    def _refresh_account():
                        acct_id, _, _ = platform_session.refresh(in_match=False, player_name=post.player_name)
                        if acct_id != post.account_id:  # 关掉开关或探测落空变 None 时清旧号旧名
                            _sync_post_account(acct_id)
                    _guard_db(_refresh_account)
                if on_summary or not match_updated:
                    _guard_db(summary.update, on_summary, frame, now)  # 没读全就离开时先存总结页，再交对局中的数据
                if summary.saved != hud_counted:  # 又存下一局：这一局里认出过自己的传奇没有（看对局界面的区域好不好用）
                    if hud_profiles:
                        if roi_resolver.record_result(hud_profiles, hud_seen):
                            log("           对局界面的校准连续几局没认出来，已暂停使用，改用官方区域")
                            live_cal.on_profile_suspended(hud_profiles)
                            refresh_summary_rois()
                    else:
                        note_official("hud", frame, hud_seen)
                    hud_seen, hud_counted = False, summary.saved
                slow.lap("总结页")
                if screen in ("match_start", "lobby"):
                    _guard_db(summary.catch_up)  # 存总结页时先留着的队友、名字：回到大厅、下一局开局时读，在交对局中的数据之前
                    slow.lap("队友和名字")
                hud_after_results |= on_summary or on_xp
                left_results = not summary.waiting and not (on_summary or on_xp) and hud_after_results
                if left_results:
                    finish_hud_calibration()
                    hud_after_results = False
                if not match_updated and not squad_out_pending:
                    if checked_own:
                        _guard_db(in_match.update, screen, frame, now, own_legend=own_legend)
                    else:
                        _guard_db(in_match.update, screen, frame, now)
                    if can_sample_hud and in_match.active:
                        sample_hud(frame, now, tick, game_ratio, bars)
                slow.lap("对局中的数据")
                recording.update(screen, in_match, frame)  # 录像：一局开始开录、记事件（含中间那一行的'击倒'）、结束后在后台拼 MP4
                slow.lap("录像")
                # 仅非对局态提前结算本局占用 避免下一局 match_start 在 post.finish 前清掉上一局 pending
                if not in_match.active:
                    meter.tick(False, total(), match_id=latest_match_id)
                if screen == "lobby" and other.current != "lobby":
                    lobby_ranked = bool(
                        post.info.get("mode") == modes.RANKED
                        or post.xp is not None
                        or (post.hud is not None and modes.RANKED in (post.hud.get("modes") or ()))
                    )
                elif screen != "lobby":
                    lobby_tried = None
                if on_xp:
                    other.xp_environment = lang, game_ratio, bars
                    # 总结页忙时补读会延后 仍记在这次访问的比例上
                    other.on_xp_official = lambda image, ok, ratio=game_ratio, ctx=(lang, bars): (
                        roi_resolver.note_official("xp", image.shape[1::-1], ratio, ok, context=ctx))
                finishing_xp = other.current == "xp" or other.held is not None
                try:
                    _guard_db(other.update, None if on_summary else screen, frame, now,
                              calibrated_xp_rois=calibrated_xp_rois)
                finally:
                    finishing_xp = False
                if left_results or screen in ("lobby", "match_start"):
                    live_cal.finish_match_calibration()
                slow.lap("经验值页、开局和上一局收尾")
                if screen == "lobby" and not in_match.active and lobby_rois is None and not lobby.done:
                    lobby_resolved = roi_resolver.resolve_lobby(size, lang, game_ratio, bars)
                    lobby_rois = lobby_resolved.field_rois or None
                    lobby.user_regions = lobby_resolved.user_saved or not roi_resolver.official_first
                    if lobby_resolved.profile_ids and lobby_rois:
                        lobby_tried = (lobby_resolved.profile_ids, roi_resolver.revision,
                                       lobby.user_regions, "lobby_panel" in lobby_rois)
                was_done, saved_before = lobby.done, lobby.saved
                lobby_ok = _guard_db(lobby.update, screen, frame, now, field_rois=lobby_rois)
                if lobby_ok and not was_done and lobby.done and lobby_tried:
                    profile_ids, rev, user_regions, has_panel = lobby_tried
                    if lobby.saved > saved_before:
                        result = True if lobby.calibrated else (False if user_regions else None)
                    else:
                        give_up = lobby.reader.cfg.get("give_up_blank_reads")
                        if lobby.tries >= lobby.max_reads:
                            result = False
                        elif give_up and lobby.blank >= give_up:
                            result = False if (has_panel and lobby_ranked) else None
                        else:
                            result = None
                    if result is not None:
                        report_profile_result("大厅", profile_ids, result, revision=rev)
                slow.lap("大厅")
                if seasons.on and feed.fresh:
                    _guard_db(seasons.update, screen, frame, now, in_match.active, season_languages())
                if not in_match.active and not fitted:
                    aspect.verify(frame, screen, False)
                    watched_geometry = layout.game_aspect(), layout.bars()
                # 两次奖励画面必须是新截到的，缓存帧不能参与开箱核对。
                if feed.fresh:
                    _guard_db(packs.update, frame, now, player_name=post.player_name, account_id=post.account_id,
                              resolve_account=_resolve_pack_account, tick=tick,
                              in_match=in_match.active or in_match.saw_game,
                              screen=screen, season_importing=seasons.on)
                slow.lap("数据页、画面比例和开箱")
                if screen is not None or in_match.saw_game:
                    last_seen, warned = tick, False
                elif not warned and tick - last_seen > NO_SCREEN_WARNING_MINUTES * 60:
                    log(f"⚠ 已经 {NO_SCREEN_WARNING_MINUTES} 分钟没认出任何画面（大厅、开局、淘汰画面、冠军横幅、总结页、"
                        "经验值页）。如果这段时间打完过对局，可能是游戏更新了界面：用 python code/screens.py 截图.png 检查，"
                        "必要时重新生成参照图")
                    warned = True
                action = no_game.update(screen is not None or in_match.saw_game, in_match.active, tick, now,
                                        dx_warnings.losses, camera.label)
                if action == "restart":
                    raise capture.NeedRestart("截屏：对局中很久没看到游戏，新开记录程序重新找显卡或截屏会话")
                if action == "reset":
                    camera.reset("对局中很久没看到游戏")
                    slow.lap("重建截屏")
            saved = total()
            checkpoints.observe(last_screen if frame is not None else None, in_match, packs, seasons, post,
                                now=now, tick=tick, fresh=feed.fresh, active_frame=frame is not None and not feed.dark)
            engine.release_if_idle()
            usage.tick(frames, in_match.active, feed.stale, camera.label, feed.black, took=slow.finish())
            meter.tick(in_match.active, saved, match_id=latest_match_id)

            if status is not None:
                status["saved"] = saved
            emit_heartbeat(tick)
            if (on_summary and summary.waiting) or on_xp or seasons.showing:
                wait = fast  # 在总结页等数字读全时、经验值页上（离开前最后一帧要尽量是动画播完的）、录入模式里停在数据页时，检查得快一些
            elif in_match.active:
                wait = match_interval
            elif not on_summary and packs.active:
                wait = packs.wait
            else:
                wait = interval
            time.sleep(max(0, wait - (time.monotonic() - tick)))
    except KeyboardInterrupt:
        log("已手动停止。")
    finally:
        engine.warn_if = None  # 收尾阶段允许补读总结页与对局末帧 不按对局中误载告警
        now = datetime.now()

        def step(what, action):
            """收尾时一步出错不能把后面全跳过（2026-12-06）：以前是一条线串下来的，`summary.finish()` 一抛，
            后面的停录像、交数据、关数据库全被跳过——内置 OBS 停不下来、这一局的右上角数据也没交出去。
            日志里带上 traceback（维护者的要求）：只知道"哪个名字出错"看不出是哪一行。"""
            try:
                return action()
            except Exception as e:  # noqa: BLE001
                log(f"收尾：{what}出错（{e!r}），接着收别的\n{traceback.format_exc().rstrip()}")
                return None

        # 收尾的顺序（2026-12-06 维护者定的）：先把这一局的战绩存下来，最后才停录像、拼 MP4。
        # 存战绩的几步都很快（读总结页、交一局的数据）；停录像最慢——等后台拼 MP4、剪高光，还要把没读完的击杀那一行
        # 读出来（最多 close_seconds 秒）。托盘到点就强杀记录程序（evo_app.Recorder._stop_collect 等 100 秒），
        # 录像放最前面的话，最后一局的战绩还没交出去就被砍掉了。维护者模拟过一次：录像在前存下 0 局，改到这个顺序
        # 以后和 main 一样存下 1 局。录像多录这零点几秒不影响什么（多录的尾巴本来就会被剪掉）
        step("收总结页", summary.finish)
        step("补读总结页", summary.catch_up)
        step("收对局中那一局", partial(in_match.stop, now))
        step("收大厅、经验值页", other.leave)
        step("记下这一局名次", recording.note_place)
        step("交这一局的数据", post.finish)
        step("收状态打点", partial(checkpoints.finish, now))
        step("提示剩余校准步骤", live_cal.finish_match_calibration)
        step("收开箱", partial(packs.finish, now))  # 不用 lambda：后面 del 了 packs，ruff 会误报 F821
        step("放掉留着的对局截图", live_cal.discard_hud_frames)
        if ob_session is not None:
            step("收赛事 OB 录像", lambda: ob_session.force_finish(time.monotonic(), recording, reason="stop"))
        step("停录像、拼 MP4", recording.close)  # 最慢的一步放在战绩之后：强杀时先保战绩
        step("收占用统计", lambda: meter.finish(total(), match_id=latest_match_id))
        step("收游戏画面比例", aspect.reset)
        step("收赛季", partial(seasons.stop, now))
        step("收速度", speed.stop)
        step("关截屏", camera.release)
        step("摘掉 dxcam 的日志", dx_warnings.detach)
        step("关数据库", conn.close)
        left = sum(1 for p in run_dir.rglob("*") if p.is_file() and p.suffix.lower() in (".png", ".jpg"))
        step("删空的分类文件夹", lambda: screenshots.prune(run_dir))  # 删掉空的分类文件夹；一张截图都没留下时，这次记录的文件夹也删掉
        saved = total()
        per_call = f"（平均每次 {engine.busy / engine.calls:.2f} 秒）" if engine.calls else ""
        notes = [f"{feed.stale} 次没有新画面，沿用上一张"] if feed.stale else []
        if feed.black:
            notes.append(f"新画面里全黑 {feed.black} 张")
        no_new = f"（{'；'.join(notes)}）" if notes else ""
        dx_note = f"，dxcam 警告 {dx_warnings.count} 次" if dx_warnings.count else ""
        error_note = f"，另有 {grab_errors.count} 次截屏出错（跳过）" if grab_errors.count else ""
        log(f"本次记录：截屏 {frames} 次{no_new}{error_note}{dx_note}｜{camera.summary()}"
            f"｜外观匹配 {detector.looked_alike + detector.unchanged}（复用 {detector.unchanged}）"
            f"｜识别 {engine.calls} 次{per_call}、加载 {engine.loads} 次"
            f"｜认传奇 {in_match.checks} 次、右上角 {in_match.top_reads} 块"
            f"｜玩家名 {post.player_name or '未认出'}（读 {summary.name_reads + in_match.name_reads} 次，对局中 {in_match.name_reads} 次）"
            f"｜总结页读了 {summary.fields_read} 项（没变沿用 {summary.fields_reused} 项）"
            f"｜大厅 {lobby.saved}/{lobby.reads} 次｜{usage.total()}｜内存峰值 {memory_mb()[1]:.0f} MB")
        kinds = "保留全部" if keep else "总结页截图、待确认的局要用的" + ("、关掉开关之前存下的" if protect else "")
        log(f"截图：留下 {left} 张（{kinds}）"
            + (f"，识别完删掉 {tidied['deleted']} 张、总结页截图 {tidied['converted']} 张转成 JPG"
               f"（腾出 {tidied['freed'] / 2 ** 20:.0f} MB）" if tidied["deleted"] or tidied["converted"] or not keep else ""))
        del engine, detector, camera, feed, summary, other, in_match, hud, lobby, aspect, cues, speed, seasons, packs, live_cal, checkpoints  # 释放识别模型和截屏
        gc.collect()
        if status is not None:
            status["fg_paused"] = False
    if status is not None:
        status["saved"] = saved
    return saved


def main():
    parser = argparse.ArgumentParser(description="打游戏时自动识别每一局并存进数据库")
    parser.add_argument("--interval", type=float, default=1, help="平时每隔几秒检查一次（默认 1）")
    parser.add_argument("--fast", type=float, default=0.3, help="在总结页、数字还没存下时，和在经验值页时，每隔几秒检查一次（默认 0.3）")
    parser.add_argument("--match-interval", type=float, default=None,
                        help="对局中每隔几秒截一张（默认看 config/hud.json 的 match_interval，0.3）")
    parser.add_argument("--summary-timeout", type=float, default=10,
                        help="在总结页最多等几秒让数字读全，超时就先存下并标记待确认（默认 10）")
    parser.add_argument("--minutes", type=float, default=240, help="最多运行几分钟（默认 240）")
    parser.add_argument("--db", type=Path, default=None, help="数据库文件（默认跟随当前登录账户隔离）")
    args = parser.parse_args()

    print("按 Ctrl+C 停止。\n")
    saved = collect(db_path=args.db, interval=args.interval, fast=args.fast, summary_timeout=args.summary_timeout,
                    match_interval=args.match_interval, deadline=time.monotonic() + args.minutes * 60)
    mem_now, mem_peak = memory_mb()
    print(f"\n本次共保存 {saved} 局。内存: 现在 {mem_now:.0f} MB，峰值 {mem_peak:.0f} MB")
    print("查看数据库里的记录: python code/storage.py")


if __name__ == "__main__":
    main()
