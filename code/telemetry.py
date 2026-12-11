"""匿名统计（0.3.7 起，2026-10-22 用户决定）：用户同意了，才把对局数据发给开发者，用来统计有多少人在用、
大家用哪些传奇，以及改进识别。默认不发。

- 第一次打开时页面顶部问一次（在"自动检查新版本""开机自动启动"之后，一次只问一件事）；设置页"匿名统计"里
  可以随时关掉。没回答、点了"不了"、关掉以后，一个请求都不发（0.3.7、0.3.8 设置页还能看发送内容的原样、
  删除已发送的数据，2026-10-24 用户决定去掉）
- 只发同意以后结束的局（同意的时间记在 telemetry_since；关掉再打开，从重新打开时算起）
- 发给 https://stats.evotracker.cn（Cloudflare Worker + D1 数据库，代码在 server/stats/）。托盘程序启动 1 分钟后
  发一次，之后每小时一次（evo_app.start_telemetry；没有新的局、今天的日活也发过了就不联网）；在设置页同意时马上发一次。连不上就等下一次，不提示
- 日活：每天第一次发送时带上一份"今天在用"（ping），一天只算一次。那天没发出去（连不上）就记着，下次连上时补发
  （2026-10-24 用户决定；最多补 MAX_PING_DAYS 天，补发的日活带的画面设置是补发时的）
- 每局结束 SETTLE_MINUTES 分钟以后才发（大厅校准、用户修正多半已经做完）。发过的局记下摘要（data/telemetry_sent.json），
  之后这一局又变了（大厅校准、用户在战绩页改了）就再发一次，服务器上覆盖原来的那一行

发送的内容只有这些（ping_payload、match_payload；python code/telemetry.py 打印原样）：
- 每次：匿名编号、Evo 版本号
- 日活：日期、屏幕分辨率、Apex 视频设置里的分辨率和显示模式（全屏 / 无边框 / 窗口）、设置页选的游戏画面比例
- 每局：对局编号（由匿名编号和本机的局号算出来的一串乱码，只用来覆盖同一局）、日期、记这一局的 Evo 版本号、
  模式、地图、自己的传奇、两名队友的传奇、名次、击杀/助攻/击倒、伤害、RP 变化、段位（只有大段，如"钻石"）、
  RP 从哪个画面来、是否待确认、用户在战绩页改过哪几项（不发改成了什么）；0.3.8 之后的版本还有两名队友这一局的
  击杀/助攻/击倒、伤害（mate_stats，和 mates 一一对应；总结页上读的，没有总结页的局是空的。2026-10-24 用户决定：
  数据页"全体玩家"按全队三个人算，用过的人不用重新问）；0.4.2 起还有自己每把武器拿在手上几秒（weapons，
  如 {"r301": 192}；只算第一次拿到武器 60 秒以后的，和数据页"最常用武器"一样。2026-10-28 用户决定：数据页"全体玩家"
  显示大家常用的武器，用过的人不用重新问）。没读出来的项是空的（null）
- 每局对局中 Evo 自己的占用（usage，2026-11-15 用户决定；只发同意以后的、最近 10 局里还没发过的，见 evo_usage.py）：
  一串乱码的编号、日期、Evo 版本号、这一段多少分钟、Evo 平均占一个核的百分之几（和电脑有几个核无关）、
  内存的平均和最高（MB）。整台电脑的 CPU、有几个核这些不发
- 2026-11-30 用户决定加的（开店、找赞助商要更细的数据），都跟日活一起发，一天不多发请求：
  - 电脑和设置（profile，每份日活带一份，profile_payload）：显卡型号、CPU 型号、内存档位（如 16 GB）、主显示器刷新率、
    是不是笔记本（有没有电池）（pc_info.py，启动后第一次用到时读一次）；游戏语言（设置页选的，自动识别时是日志里
    最近一次认出的）、时区（比 UTC 快几分钟）；录像开没开、录制策略、绑没绑派圈助手、开机自启；
    "你是从哪儿知道 Evo 的"的答案（总览页顶部问一次，只问开了匿名统计的人；跳过就是空的）
  - 每天的使用情况（daily，那一天过完以后跟下一份日活一起发，daily_pending）：Evo 窗口里每个页面在前台的秒数和
    打开次数（只发页面名，窗口最小化、在后面时不算）、看直播每个平台播了多少秒（不发看的是谁）、从 Evo 跳到浏览器
    去哪个平台看了几次、那天各个小时开了几局（开局时间 = 结束时间减去存活时间）、赞助位每一条（按清单里的编号）
    展示、点击、关掉了几次（promo，2026-12-03，给赞助商看的数；没放赞助时没有这一项）。本机先按天累加在
    data/telemetry_daily.json（add_activity），服务器回答里说收下了（"daily"）才删；老的服务器不认识，就留着下次再发
不发：游戏名、ID、队友的名字和 ID、截图、日志、备注（可能有用户自己写的字）、文件路径、看了哪个主播、
电脑的名字和序列号这类能认出是哪台电脑的信息。
服务器不存 IP 地址（Cloudflare 本身能看到，见隐私政策）。

用到的设置（app_settings）：
- telemetry_consent：True 同意 / False 不同意；还没问过时没有这一项
- telemetry_since：同意的时间（只发这之后结束的局）
- telemetry_id：匿名编号（随机生成，和游戏账号、电脑都无关）
- telemetry_ping_day：上次发送日活的日期
- telemetry_ping_missed：用了 Evo、日活还没发出去的日期（从早到晚）
- telemetry_last：上次发送的时间和结果（只记下来，排查问题用）
- telemetry_daily_from：从哪天起记每天的使用情况（更新到这一版以后第一次发送、或者打开匿名统计的那天）
- telemetry_daily_done：服务器收下了哪天（含）以前的使用情况
- telemetry_source："你是从哪儿知道 Evo 的"的答案（SOURCES 里的一个，跳过是 "skip"；没问过时没有这一项）

测试时把 STATS_URL 换成本机的测试地址（或者设环境变量 EVO_STATS_URL）。
用法：python code/telemetry.py   → 打印会发送的内容（不发送）
"""

import ctypes
import hashlib
import json
import os
import re
import secrets
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import app_settings
import evo_usage
import game_aspect
import game_lang
import net_route
import pc_info
import storage
from paths import DB_PATH, LOG_DIR
from post_match import in_stats

DEFAULT_STATS_URL = "https://stats.evotracker.cn"  # 正式地址：只有它连不上时，地图轮换、全体玩家才走国内备用线路（net_route）
STATS_URL = os.environ.get("EVO_STATS_URL", DEFAULT_STATS_URL).rstrip("/")
CONSENT_KEY, SINCE_KEY, ID_KEY = "telemetry_consent", "telemetry_since", "telemetry_id"
PING_KEY, LAST_KEY = "telemetry_ping_day", "telemetry_last"
MISSED_KEY = "telemetry_ping_missed"
MAX_PING_DAYS = 30  # 没发出去的日活最多补这么多天（更早的不补）
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
SENT_PATH = DB_PATH.parent / "telemetry_sent.json"  # 发过的局：{对局编号: 摘要}。和数据库放在一起，搬数据文件夹时一起搬
SETTLE_MINUTES = 60  # 一局结束这么久以后才发
BATCH = 100  # 一次请求最多带几局（服务器也只收这么多）
TIMEOUT = 15  # 秒：和检查新版本一样，国内有的网络到 Cloudflare 绕得远
MAX_REPLY = 64 * 1024
MATCH_FIELDS = ("placement", "kills", "assists", "knockdowns", "damage", "rp_delta")
EDITED_FIELDS = frozenset((*MATCH_FIELDS, "participation"))  # 旧版统计服务接受的修正字段；新字段等服务更新后再发
MATE_FIELDS = ("kills", "assists", "knockdowns", "damage")  # 队友每局发的数字（没有名字和 ID）
COUNT_AFTER = game_lang.load("weapons.json")["count_after_seconds"]  # 武器只算第一次拿到武器多少秒以后的（同数据页）
_lock = threading.Lock()  # 托盘的定时发送和设置页的按钮可能同时来，一次只让一个发
# 每天的使用情况、来源问卷（2026-11-30）
DAILY_PATH = DB_PATH.parent / "telemetry_daily.json"  # {日期: {"pages": {页面: [秒数, 打开次数]}, "live": {平台: 秒数}, "jump": {平台: 次数},
#                                                      "promo": {赞助编号: [侧边栏展示, 侧边栏点击, 总览页展示, 总览页点击, 关掉]}}}
DAILY_FROM_KEY, DAILY_DONE_KEY, SOURCE_KEY = "telemetry_daily_from", "telemetry_daily_done", "telemetry_source"
SOURCES = ("bilibili", "douyin", "xiaoheihe", "qq", "friend", "other")  # 问卷的选项（页面上的名字见 panel_app.SOURCE_LABELS）
SKIPPED = "skip"
MAX_DAILY_DAYS = 30  # 使用情况最多攒这么多天（服务器一直没收下时，更早的丢掉）
DAY_SECONDS = 86400
MAX_REPORT_SECONDS = 600  # 页面一次报上来的秒数最多算这么多（正常一分钟报一次）
MAX_JUMPS = 1000
KEY = re.compile(r"[a-z][a-z_]{0,23}")  # 页面名、平台名的写法（服务器也这样查）
PROMO_KEY = re.compile(r"[a-z][a-z0-9_]{0,23}")  # 赞助的编号（promo_data.ID_RE，服务器也这样查）
PROMO_FIELDS = 5  # 每条赞助每天的 [侧边栏展示, 侧边栏点击, 总览页展示, 总览页点击, 关掉]
MAX_PROMO, MAX_PROMO_COUNT = 20, 100000  # 一天最多记几条赞助、每个数最多多少
# Evo 窗口里的页面：网址对应的 Flask 端点 → 发出去的页面名（不在这里的页面不记）
PAGES = {"overview": "overview", "matches": "matches", "recordings.page": "recordings", "recordings.watch": "recording_play",
         "stats": "stats", "seasons.page": "seasons", "esports.page": "esports", "esports.watch": "esports_watch",
         "esports.streamers": "streamers", "esports.scrims": "esports_scrims", "tools.page": "tools", "tools.launch": "launch_options",
         "messages.page": "messages", "feedback.page": "feedback", "settings.page": "settings"}
LANG_LINE = re.compile(r"游戏语言：(.+?)（(?:从|设置页选的)")  # 记录程序认出游戏语言时写的日志（screens.GameScreens）
LOG_TAIL = 512 * 1024  # 找游戏语言时只读日志最后这么多字节
_daily_lock = threading.Lock()  # 面板报页面时长（每分钟）和发送时删掉收下的日子可能同时来


class SendError(Exception):
    pass


def now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------- 同意 ----------

def consent():
    """True 同意 / False 不同意 / None 还没问过。"""
    value = app_settings.get(CONSENT_KEY)
    return value if isinstance(value, bool) else None


def _valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def install_id():
    """匿名编号：第一次用到时随机生成，之后一直用这个。"""
    value = app_settings.get(ID_KEY)
    if not _valid_id(value):
        value = secrets.token_hex(16)
        app_settings.set_value(ID_KEY, value)
    return value


def set_consent(on):
    """页面顶部的提问、设置页的开关。打开时从现在算起：之前结束的局、之前没发出去的日活都不发。"""
    app_settings.set_value(CONSENT_KEY, bool(on))
    app_settings.set_value(MISSED_KEY, None)
    clear_daily()  # 本机攒着的使用情况：关掉时删掉，打开时从今天重新记
    if on:
        install_id()
        app_settings.set_value(SINCE_KEY, now_text())
        app_settings.set_value(DAILY_FROM_KEY, now_text()[:10])


# ---------- 发送的内容 ----------

def screen_size():
    """主显示器的实际分辨率（不受 Windows 显示缩放影响，和设置页显示的一样）。读不到返回 None。"""
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware()
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    except (AttributeError, OSError):
        return None


def ping_payload(day):
    """日活：今天在用 Evo，加上和识别有关的画面设置。"""
    cfg = game_aspect.read_video_config() or {}
    w, h = cfg.get("setting.defaultres", ""), cfg.get("setting.defaultresheight", "")
    mode = None
    if "setting.fullscreen" in cfg:  # DX12 全屏时 fullscreen、nowindowborder 都是 1；无边框窗口只有 nowindowborder 是 1
        mode = ("fullscreen" if cfg["setting.fullscreen"] == "1"
                else "borderless" if cfg.get("setting.nowindowborder") == "1" else "windowed")
    size = screen_size()
    return {"day": day, "screen": f"{size[0]}x{size[1]}" if size else None,
            "game_res": f"{int(w)}x{int(h)}" if w.isdigit() and h.isdigit() else None,
            "game_mode": mode, "aspect": game_aspect.choice()}


def detected_language(log_dir=None):
    """记录程序最近一次认出（或设置页选定）的游戏语言：读 Evo 自己的日志最后一段（screens.GameScreens 写的
    "游戏语言：繁體中文（从大厅认出）"）。没找到返回 None。"""
    names = {game_lang.label(lang): lang for lang in game_lang.KNOWN}
    for name in ("evo.log", "evo.log.1"):
        path = Path(log_dir or LOG_DIR) / name
        try:
            with open(path, "rb") as f:
                f.seek(max(0, path.stat().st_size - LOG_TAIL))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        found = LANG_LINE.findall(text)
        if found:
            return names.get(found[-1].strip())
    return None


def game_language():
    """游戏语言：设置页选了哪种就是哪种；自动识别时是日志里最近一次认出的（还没认出过是 "auto"）。"""
    choice = game_lang.choice()
    return choice if choice != game_lang.AUTO else (detected_language() or game_lang.AUTO)


def tz_minutes():
    """这台电脑的时区：比 UTC 快几分钟（北京时间是 480）。"""
    offset = datetime.now().astimezone().utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else None


def _feature(func):
    try:
        return func()
    except Exception:  # noqa: BLE001  读不到哪一项就空着
        return None


def _autostart_on():
    import autostart  # 用到时才加载（读注册表）

    return autostart.status()["on"] if autostart.unavailable() is None else None  # 用源码运行时设不了：空着


def _paiquan_bound():
    try:  # 绑定派圈助手（cloud_sync.py）只在开发者电脑上和 0.5.0 起的安装包里有，GitHub 上的 Evo 没有：空着
        import cloud_sync
    except ImportError:
        return None
    return cloud_sync.bound()


def source_answer():
    """"你是从哪儿知道 Evo 的"的答案：SOURCES 里的一个；没答、跳过是 None。"""
    value = app_settings.get(SOURCE_KEY)
    return value if value in SOURCES else None


def ask_source():
    """总览页顶部要不要问"你是从哪儿知道 Evo 的"：开了匿名统计、还没答过也没跳过（2026-11-30 用户定的：没开统计的不问）。"""
    return consent() is True and app_settings.get(SOURCE_KEY) not in (*SOURCES, SKIPPED)


def set_source(value):
    """问卷的回答：SOURCES 里的一个，或者 SKIPPED（跳过）。别的值不记，返回 False。"""
    if value not in (*SOURCES, SKIPPED):
        return False
    app_settings.set_value(SOURCE_KEY, value)
    return True


def profile_payload():
    """电脑和设置（每份日活带一份）：配置、游戏语言、时区、几个功能开没开、问卷的答案。"""
    settings = app_settings.load()
    strategy = settings.get("recording_strategy")
    return {**pc_info.profile(), "lang": _feature(game_language), "tz": _feature(tz_minutes),
            "recording": bool(settings.get("recording_enabled")),
            "rec_strategy": strategy if strategy in ("evo", "obs") else "evo",  # 同 obs_control.strategy
            "paiquan": _feature(_paiquan_bound), "autostart": _feature(_autostart_on), "source": source_answer()}


def match_key(install, row):
    """对局编号：一串乱码，服务器只用它来认出"又发了同一局"。本机的局号和时间不直接发出去。"""
    raw = f"{install}|{row['match_id']}|{row['ended_at'] or row['started_at'] or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def weapon_payload(conn, match_id):
    """一局每把武器拿在手上几秒（取整），只算第一次拿到武器 COUNT_AFTER 秒以后的，和数据页"最常用武器"一样。
    这一局没记下武器（0.4.0 以前的局、一把都没认出）是 None；记下了、但那以后一秒都没有是 {}。"""
    holds = storage.weapon_holds_of(conn, match_id)
    if not holds:
        return None
    seconds = storage.counted_weapon_seconds(holds, COUNT_AFTER).get(match_id, {})
    return {w: round(s) for w, s in sorted(seconds.items()) if round(s) > 0}


def match_payload(conn, row, install):
    """一局要发的内容（只有这些项）。"""
    mates = storage.teammates_of(conn, row["match_id"])[:2]
    edited = sorted({f for f in (row["edited"] or "").split(",") if f in EDITED_FIELDS})
    return {"k": match_key(install, row), "day": (row["ended_at"] or "")[:10] or None, "version": row["app_version"],
            "mode": row["mode"], "map": row["map"], "legend": row["legend"], "mates": [m["legend"] for m in mates],
            # 队友的数据单独放一项：老的统计服务器不认识它，照样收下这一局（mates 的格式不变）
            "mate_stats": [{f: m[f] for f in MATE_FIELDS} for m in mates],
            **{f: row[f] for f in MATCH_FIELDS},
            "tier": row["rank_tier"], "rp_source": row["rp_source"], "review": bool(row["needs_review"]),
            "edited": edited,
            # 武器（2026-10-28 用户决定）：老的统计服务器会把这一项丢掉，Evo 却算发过了，所以服务器要先更新
            "weapons": weapon_payload(conn, row["match_id"])}


def usage_payload(install, row):
    """一局对局中 Evo 自己的占用（evo_usage.MatchMeter 记的那一行）：只有 Evo 的数字。CPU 发占一个核的 %，
    看不出电脑有几个核；整台电脑的 CPU 不发。编号由匿名编号和结束的时刻算出来，只用来认出"又发了同一局"。"""
    key = hashlib.sha256(f"{install}|usage|{row['at']}".encode("utf-8")).hexdigest()[:20]
    return {"k": key, "day": str(row["at"])[:10], "version": row.get("version"), "minutes": row["minutes"],
            "cpu_core": row["cpu_core"], "memory": row["memory"], "memory_peak": row["memory_peak"]}


def usage_pending(install, sent, db_path=DB_PATH):
    """要发的对局中占用：同意以后的、没发过的。返回 [(摘要, 内容)]。"""
    since = app_settings.get(SINCE_KEY)
    if not isinstance(since, str):
        return []
    out = []
    for row in evo_usage.recent(evo_usage.usage_path(db_path)):
        if str(row["at"]) < since:
            continue
        payload = usage_payload(install, row)
        digest = _digest(payload)
        if sent.get(payload["k"]) != digest:
            out.append((digest, payload))
    return out


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _load_sent():
    try:
        data = json.loads(SENT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_sent(sent):
    SENT_PATH.parent.mkdir(parents=True, exist_ok=True)
    SENT_PATH.write_text(json.dumps(sent, separators=(",", ":")), encoding="utf-8")


def pending(conn, install, sent, now=None):
    """要发的局：同意以后结束、已经结束 SETTLE_MINUTES 分钟、没发过或发过以后又变了。返回 [(摘要, 内容)]。"""
    since = app_settings.get(SINCE_KEY)
    if not isinstance(since, str):
        return []
    cutoff = ((now or datetime.now()) - timedelta(minutes=SETTLE_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
    rows = conn.execute("SELECT * FROM matches WHERE ended_at >= ? AND ended_at <= ? ORDER BY ended_at, match_id",
                        (since, cutoff)).fetchall()
    out = []
    for row in rows:
        if not in_stats(row):
            continue  # 开局就退出、什么数据都没有的局不发（2026-12-02 用户定的：不算平均数，"全体玩家"也不该算它）
        payload = match_payload(conn, row, install)
        digest = _digest(payload)
        if sent.get(payload["k"]) != digest:
            out.append((digest, payload))
    return out


# ---------- 每天的使用情况（2026-11-30）----------

def page_name(endpoint):
    """Evo 窗口里的这一页发出去叫什么（PAGES）；不记的页面返回 None。"""
    return PAGES.get(endpoint)


def daily_start(today):
    """从哪天起记使用情况：同意时记下了（set_consent）；更新前就同意了的，从更新以后第一次用到的这天算起
    （更早的日子不补，开局时段也不补）。"""
    if not (isinstance(app_settings.get(DAILY_FROM_KEY), str) and DAY.fullmatch(app_settings.get(DAILY_FROM_KEY))):
        app_settings.set_value(DAILY_FROM_KEY, today)


def _load_daily():
    try:
        data = json.loads(DAILY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {day: entry for day, entry in data.items() if DAY.fullmatch(day) and isinstance(entry, dict)} \
        if isinstance(data, dict) else {}


def _save_daily(data):
    DAILY_PATH.parent.mkdir(parents=True, exist_ok=True)
    DAILY_PATH.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def clear_daily():
    with _daily_lock:
        DAILY_PATH.unlink(missing_ok=True)


def _count(value, high):
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= high else None


def add_activity(page=None, seconds=0, opened=False, live=None, jump=None, promo=None, now=None):
    """面板报上来的（每分钟一次、离开页面时一次）：这一页在前台的秒数、是不是刚打开，看直播各平台播了几秒、
    跳到浏览器去哪个平台看了几次、赞助位每一条的展示 / 点击 / 关掉次数（{编号: [5 个数]}）。按今天的日期累加进 DAILY_PATH。
    没同意匿名统计时什么都不记，返回 False。
    页面名要在 PAGES 里，平台名只查写法（哪几个平台由面板查）；数字不对的那一项不记。"""
    if consent() is not True:
        return False
    day = (now or datetime.now()).strftime("%Y-%m-%d")
    daily_start(day)
    seconds = _count(seconds, MAX_REPORT_SECONDS) or 0
    with _daily_lock:
        data = _load_daily()
        entry = data.setdefault(day, {})
        if page in PAGES.values() and (seconds or opened):
            pages = entry.setdefault("pages", {})
            s, n = pages.get(page, [0, 0])
            pages[page] = [min(s + seconds, DAY_SECONDS), n + (1 if opened else 0)]
        for field, values, high in (("live", live, DAY_SECONDS), ("jump", jump, MAX_JUMPS)):
            for key, value in (values or {}).items() if isinstance(values, dict) else ():
                value = _count(value, high)
                if isinstance(key, str) and KEY.fullmatch(key) and value:
                    counts = entry.setdefault(field, {})
                    counts[key] = min(counts.get(key, 0) + value, high)
        for key, values in (promo or {}).items() if isinstance(promo, dict) else ():
            if not (isinstance(key, str) and PROMO_KEY.fullmatch(key) and isinstance(values, list) and len(values) == PROMO_FIELDS):
                continue
            values = [_count(v, MAX_PROMO_COUNT) for v in values]
            known = entry.get("promo", {})
            if None in values or not any(values) or (key not in known and len(known) >= MAX_PROMO):
                continue
            old = known.get(key, [0] * PROMO_FIELDS)
            entry.setdefault("promo", {})[key] = [min(a + b, MAX_PROMO_COUNT) for a, b in zip(old, values)]
        if not entry:
            del data[day]
        oldest = ((now or datetime.now()) - timedelta(days=MAX_DAILY_DAYS)).strftime("%Y-%m-%d")
        _save_daily({d: e for d, e in sorted(data.items()) if d > oldest})
    return True


def match_hours(conn, since, start, end):
    """同意以后结束的局，按开局的日期分（start ≤ 日期 < end），每天各个小时开了几局：{日期: {"21": 3, ...}}。
    开局时间没记（started_at 一直是空的）：用结束时间减去存活时间，没有存活时间时就用结束时间。"""
    out = {}
    rows = conn.execute("SELECT ended_at, survival_time FROM matches WHERE ended_at >= ? AND ended_at >= ?",
                        (since, start)).fetchall()
    for ended_at, survival in rows:
        try:
            began = datetime.strptime(ended_at, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            continue
        if isinstance(survival, int) and 0 < survival < 3 * 3600:
            began -= timedelta(seconds=survival)
        day = began.strftime("%Y-%m-%d")
        if start <= day < end:
            hours = out.setdefault(day, {})
            hours[str(began.hour)] = hours.get(str(began.hour), 0) + 1
    return out


def daily_pending(conn, today):
    """要发的使用情况：过完了的日子（今天以前）、服务器还没收下的（telemetry_daily_done 以后）、从开始记的那天起、
    最近 MAX_DAILY_DAYS 天，那天有页面时长、看直播或者开过局的。返回 [{"day", "pages", "live", "jump", "hours"}]，
    那天有赞助位的数时多一项 "promo"（老的服务器不认识，丢掉也不影响别的）。"""
    since, start = app_settings.get(SINCE_KEY), app_settings.get(DAILY_FROM_KEY)
    if not isinstance(since, str) or not (isinstance(start, str) and DAY.fullmatch(start)):
        return []
    done = app_settings.get(DAILY_DONE_KEY)
    oldest = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=MAX_DAILY_DAYS)).strftime("%Y-%m-%d")
    lower = max(start, oldest, (datetime.strptime(done, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
                if isinstance(done, str) and DAY.fullmatch(done) else start)
    activity = _load_daily()
    hours = match_hours(conn, since, lower, today)
    out = []
    for day in sorted({d for d in activity if lower <= d < today} | set(hours)):
        entry = activity.get(day, {})
        item = {"day": day, "pages": entry.get("pages", {}), "live": entry.get("live", {}),
                "jump": entry.get("jump", {}), "hours": hours.get(day, {})}
        if entry.get("promo"):
            item["promo"] = entry["promo"]
        out.append(item)
    return out


def _daily_sent(days, today):
    """服务器收下了这几天的使用情况：记下收到哪天了，本机攒着的删掉。"""
    last = max(days)
    done = app_settings.get(DAILY_DONE_KEY)
    if not isinstance(done, str) or last > done:
        app_settings.set_value(DAILY_DONE_KEY, last)
    with _daily_lock:
        data = _load_daily()
        kept = {d: e for d, e in data.items() if d > last or d >= today}
        if kept != data:
            _save_daily(kept)


# ---------- 联网 ----------

def _post(path, body, timeout=TIMEOUT):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(STATS_URL + path, data=data, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": f"Evo/{storage.APP_VERSION}"})
    try:
        with net_route.urlopen(request, timeout=timeout) as response:
            reply = json.loads(response.read(MAX_REPLY).decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SendError(f"统计服务器拒绝了（{e.code}）") from e
    except OSError as e:
        raise SendError(f"连不上统计服务器（{net_route.describe(e)}）") from e
    except ValueError as e:
        raise SendError("统计服务器的回答格式不对") from e
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        raise SendError("统计服务器没有收下")
    return reply


def _ping_days(today):
    """要发日活的日期（从早到晚）：以前没发出去的，加上今天（今天还没发过时）。联网之前先记下，连不上也不丢。"""
    stored = app_settings.get(MISSED_KEY)
    days = [d for d in stored if isinstance(d, str) and DAY.fullmatch(d)] if isinstance(stored, list) else []
    if app_settings.get(PING_KEY) != today:
        days.append(today)
    days = sorted(set(days))[-MAX_PING_DAYS:]
    if days != stored and (days or stored is not None):
        app_settings.set_value(MISSED_KEY, days or None)
    return days


def _ping_sent(day):
    days = [d for d in app_settings.get(MISSED_KEY) or [] if d != day]
    app_settings.set_value(MISSED_KEY, days or None)
    last = app_settings.get(PING_KEY)
    if not isinstance(last, str) or day > last:
        app_settings.set_value(PING_KEY, day)


def send(db_path=DB_PATH, now=None):
    """发送一次：今天还没发过日活就带上，加上没发过、或发过以后又变了的局，和没发过的对局中占用（放在第一个请求里）。
    没同意时什么都不做，返回 None。没有要发的也不联网。
    带日活的请求还带上电脑和设置（profile），第一个请求带上过完了的日子的使用情况（daily，只跟日活一起发，不单独联网）。
    返回 {"ok", "matches"（发了几局）, "usage"（发了几局的占用）, "ping"（发了日活没有）, "daily"（服务器收下了几天的使用情况）,
    "error", "at"}，有联网时记进设置。"""
    if consent() is not True:
        return None
    with _lock:
        now = now or datetime.now()
        install, today = install_id(), now.strftime("%Y-%m-%d")
        daily_start(today)
        sent = _load_sent()
        days = _ping_days(today)
        conn = storage.connect(db_path)
        try:
            todo = pending(conn, install, sent, now)
            daily = daily_pending(conn, today) if days else []
        finally:
            conn.close()
        usage = usage_pending(install, sent, db_path)
        result = {"ok": True, "matches": 0, "usage": 0, "ping": False, "daily": 0, "error": None,
                  "at": now.strftime("%Y-%m-%d %H:%M")}
        if not days and not todo and not usage:
            return result
        batches = [todo[start:start + BATCH] for start in range(0, len(todo), BATCH)]
        batches += [[]] * (len(days) - len(batches))  # 每个请求带一天的日活，日活比局多时多出来的单独发
        batches = batches or [[]]  # 只有对局中的占用要发
        ping = ping_payload(today) if days else None
        profile = profile_payload() if days else None
        try:
            for i, batch in enumerate(batches):
                body = {"id": install, "version": storage.APP_VERSION, "matches": [p for _, p in batch]}
                if i < len(days):
                    body["ping"] = {**ping, "day": days[i]}
                    body["profile"] = profile  # 服务器记在这一天的那一行（补发的日子带的也是现在的）
                if i == 0 and usage:  # 最多 10 局，放在第一个请求里
                    body["usage"] = [p for _, p in usage]
                if i == 0 and daily:  # 最多 30 天，放在第一个请求里（有日活才有）
                    body["daily"] = daily
                reply = _post("/v1/report", body)
                for digest, payload in batch + (usage if i == 0 else []):
                    sent[payload["k"]] = digest
                _save_sent(sent)
                result["matches"] += len(batch)
                result["usage"] += len(body.get("usage", []))
                if "ping" in body:
                    _ping_sent(days[i])
                    result["ping"] = True
                # 老的服务器不认识 daily、回答里没有这一项：不算发过，留着下次跟日活一起再发
                if "daily" in body and isinstance(reply.get("daily"), int):
                    _daily_sent([d["day"] for d in daily], today)
                    result["daily"] = len(daily)
        except SendError as e:
            result.update(ok=False, error=str(e))
        app_settings.set_value(LAST_KEY, result)
        return result


# ---------- 开发时看 ----------

def preview(conn):
    """一次发送的原样（每局的那一份以最近一局为例），python code/telemetry.py 打印。不联网，也不生成匿名编号。"""
    install = app_settings.get(ID_KEY) if _valid_id(app_settings.get(ID_KEY)) else "（同意后随机生成）"
    row = conn.execute("SELECT * FROM matches ORDER BY ended_at DESC, match_id DESC LIMIT 1").fetchone()
    today = datetime.now().strftime("%Y-%m-%d")
    body = {"id": install, "version": storage.APP_VERSION, "ping": ping_payload(today), "profile": profile_payload(),
            "matches": [match_payload(conn, row, install)] if row else []}
    usage = evo_usage.recent()
    if usage:
        body["usage"] = [usage_payload(install, usage[-1])]
    # 使用情况：本机攒着的最近一天（今天的也算上，实际要等这一天过完才发）
    activity = _load_daily()
    day = max(activity) if activity else today
    entry = activity.get(day, {})
    since = app_settings.get(SINCE_KEY) if isinstance(app_settings.get(SINCE_KEY), str) else ""
    end = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    body["daily"] = [{"day": day, "pages": entry.get("pages", {}), "live": entry.get("live", {}),
                      "jump": entry.get("jump", {}), "hours": match_hours(conn, since, day, end).get(day, {})}]
    return json.dumps(body, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    print(f"同意了没有：{ {True: '同意', False: '不同意', None: '还没问过'}[consent()] }；发送地址：{STATS_URL}")
    connection = storage.connect()
    print(preview(connection))
    connection.close()
