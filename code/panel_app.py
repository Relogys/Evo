"""本地面板：用浏览器查看和修正战绩。只在本机（127.0.0.1）运行；会联网的只有"检查更新"和公告（update_check.py、
notice_check.py，共用一个开关，可以关掉）、你点了才下载的一键更新（updater.py）、你同意了才发送的匿名统计（telemetry.py），
和你打开"电竞"页（0.6.0、0.6.1 里叫"赛事"）时下载的赛程、查名单里的直播间在不在播（esports_data.py、live_status.py，不发送任何战绩），
以及你在设置页点了才发送的日志（send_logs.py）。

运行：python code/panel_app.py                    读正式数据库 data/evo.db
演示：python code/panel_app.py --db data/demo.db   读伪数据（先运行 python tools/demo_data.py 生成）
启动前先看端口：不带 --port 时从 5000 起在 5000–5019 里挑一个空闲的（被占用就往后，全占满时打印一句人话退出）；
用 --port 指定的端口被占用时直接报错退出，不硬绑（Windows 上 SO_REUSEADDR 会让绑定"成功"却收不到请求，浏览器白屏）。
启动后会自动打开浏览器，打开的是真正用上的那个端口；在终端按 Ctrl+C 关闭面板。

这个文件只留应用本身（安全检查、每页都有的东西）和总览、战绩、数据三页；设置页、提示音、数据文件夹、检查更新、游戏账号等
各在一个 panel_*.py 里（在下面注册），几页共用的小函数在 panel_common.py、统计和表格在 panel_charts.py（见 docs/面板.md 开头）。
"""

import argparse
import base64
import functools
import io
import json
import math
import mimetypes
import secrets
import socket
import threading
import webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, send_file, session,
                   url_for)

import app_settings
import autostart
import calibration
import data_move
import evo_usage
import game_window
import global_stats
import installed
import map_rotation
import messages
import modes
import notice_center
import old_data
import panel_account
import panel_common
import panel_data
import panel_esports
import panel_feedback
import panel_game_accounts
import panel_packs
import panel_promo
import panel_recordings
import panel_seasons
import panel_messages
import panel_settings
import panel_sounds
import panel_tools
import panel_update
import predator_line
import radar
import ranks
import screenshots
import seasons
import storage
import telemetry
import update_check
import updater
import paths
try:  # 账户页"微信小程序"一块（2026-12-01 以前在设置页）。打包时可以去掉它（tools/evo.spec 的 WITH_CLOUD，小程序上线前的 0.4.x 就是这样）
    import panel_cloud  # ：没有就不显示这一块
except ImportError:
    panel_cloud = None
from panel_charts import (MIN_COMBO_GAMES, MIN_CURVE_GAMES, MIN_MATE_GAMES, PLACE_BUCKETS, combo_table, curve_chart,
                          group_numbers, latest_rank, legend_bars, legend_table, rank_card, rank_score, rp_chart, rp_sum,
                          stat_cards, teammate_table, weapon_table)
from panel_common import (NAV, LEGEND_ICONS, account_view, autosave, back_to_page, db, db_path, display_accounts,
                          display_player_name, signed, time_text)
from panel_settings import FEEDBACK_GROUP, season_countdown, sidebar_auto_seconds
from panel_update import notice_center_view
from paths import CONFIG_DIR, PANEL_DIR, data_absolute, in_captures
from post_match import NO_SUMMARY_NOTES, SOURCE_ROTATION, in_stats

# 面板文件的类型写死：Flask 按 Windows 注册表判断文件类型，有的软件会把 .css 改成 text/plain，
# WebView2 和浏览器就不用这个样式表，面板只剩一堆没排好的文字
for _type, _ext in (("text/css", ".css"), ("text/javascript", ".js"), ("font/woff2", ".woff2"),
                    ("image/webp", ".webp"), ("image/png", ".png"), ("image/jpeg", ".jpg")):
    mimetypes.add_type(_type, _ext)

PER_PAGE = 20
MODES = modes.LABELS  # 模式的值 → 显示的名字（排位、匹配、外卡、其他；见 modes.py）
# "你是从哪儿知道 Evo 的"的选项（2026-11-30 用户定的；值见 telemetry.SOURCES，顺序就是页面上的顺序）
SOURCE_LABELS = (("bilibili", "B站"), ("douyin", "抖音"), ("xiaoheihe", "小黑盒"), ("qq", "QQ群"), ("friend", "朋友"),
                 ("other", "其他"))
# 修正表单里可以改的字段：(显示名, 最小值, 最大值)
EDITABLE = {
    "placement": ("名次", 1, 20),
    "kills": ("击杀", 0, 99),
    "assists": ("助攻", 0, 99),
    "knockdowns": ("击倒", 0, 99),
    "participation": ("老板分", 0, 99),
    "damage": ("伤害", 0, 99999),
    "rp_delta": ("RP 变化", -999, 999),
}

# 待确认原因里提到的数据项 → 修正表单里要高亮的输入框
REVIEW_FIELDS = {
    "名次": ["placement"],
    "击杀/助攻/击倒": ["kills", "assists", "knockdowns"],
    "伤害": ["damage"],
    "击杀数": ["kills"],  # "击杀数 X 大于小队总击杀 Y"
    "RP": ["rp_delta"],
    "对局中读到的击杀": ["kills"],  # 对局中右上角比总结页多（见 post_match.settle）
    "对局中读到的助攻": ["assists"],
    "对局中读到的伤害": ["damage"],
    "大厅校准": ["rp_delta"],  # 前后两次大厅的总分和各局 RP 对不上（见 calibration.py）
}
RP_SOURCES = {"经验值页": "经验值页", "对局中": "对局中右上角", "大厅校准": "大厅校准"}  # 每局 RP 从哪来

# ---- 总览页 ----
DAY_START_HOUR = 5  # "今日"从早上 5 点算起：打到凌晨的局仍算前一天
# 总览页、数据页的范围（2026-11-03 用户决定：新赛季从 0 开始算，默认本赛季，能切到上赛季；赛季见 seasons.py）。
# "今天"（2026-12-10 用户要的，看今天的发挥）和"今日"一样从早上 5 点算起，打到凌晨的局仍算前一天（DAY_START_HOUR）
RANGES = {"season": "本赛季", "last": "上赛季", "30": "近 30 局", "today": "今天", "all": "全部"}
DEFAULT_RANGE = "season"
SHARE_RANGES = ("30", "all")  # 分享的概况卡片照旧只有近 30 局 / 全部（用户没要求按赛季）


def choose_range(args):
    """网址里的范围 → 范围的键；没写、不认识、配置里没有上赛季时用默认（本赛季）。
    自选日期写成 range=2026-11-01~2026-12-03（见 custom_dates）；日期框提交上来的 from / to 也认。"""
    key = args.get("range")
    if key in ranges_now():
        return key
    picked = custom_dates(key) or custom_dates(f"{args.get('from', '')}{CUSTOM_SEP}{args.get('to', '')}")
    return custom_key(*picked) if picked else DEFAULT_RANGE


def range_season(range_key):
    """范围是"本赛季 / 上赛季"时是第几赛季，别的范围返回 None。"""
    return {"season": seasons.current, "last": seasons.previous}.get(range_key, lambda: None)()


def ranges_now():
    """这时候能选的范围（配置里没有上一个赛季时没有"上赛季"）。"""
    return {k: v for k, v in RANGES.items() if k != "last" or seasons.previous() is not None}


def range_titles(range_key=None):
    """范围按钮悬停时的说明：本赛季、上赛季是第几赛季、从哪天起；选了自选日期时也写上是哪几天。"""
    out = {}
    for key in ("season", "last"):
        number = range_season(key)
        if number is not None:
            start, end = seasons.bounds(number)
            out[key] = f"{seasons.label(number)}：{start[5:10].replace('-', '/')} 起" + (
                f"，到 {end[5:10].replace('-', '/')}" if end else "")
    out["today"] = f"{day_start(datetime.now()):%m/%d} 早上 5 点起，打到凌晨的局仍算这一天"
    picked = custom_dates(range_key)
    if picked:
        first, last = (f"{d:%Y/%m/%d}" for d in picked)
        out[range_key] = f"自选日期：{first}" + (f" 到 {last}" if last != first else "")
    return out


# ---- 自选日期（任选一段时间看 RP 走势和统计；总览页、数据页"我的"）----
# 范围键写成 起始日期~结束日期（都含），放进网址的 range 里，和别的范围一样一路带着走（翻到完整表格、六维图……）。
# 每天和"今日"一样从早上 5 点算起（DAY_START_HOUR）：打到凌晨的局仍算前一天。
CUSTOM_SEP = "~"
# 认的年份：超出的当作日期写错了（手改网址写成 9999-12-31 时，结束那天再加一天会超出 Python 能表示的日期，页面报错）
CUSTOM_YEARS = (2000, 2099)


def custom_dates(range_key):
    """自选日期的范围键 → (起始日期, 结束日期)；不是自选日期、日期写错了（含年份不在 CUSTOM_YEARS 里）返回 None。
    前后写反了照样认。"""
    if not range_key or range_key.count(CUSTOM_SEP) != 1:
        return None
    try:
        first, last = (date.fromisoformat(part.strip()) for part in range_key.split(CUSTOM_SEP))
    except ValueError:
        return None
    if not all(CUSTOM_YEARS[0] <= d.year <= CUSTOM_YEARS[1] for d in (first, last)):
        return None
    return (first, last) if first <= last else (last, first)


def custom_key(first, last):
    return f"{first:%Y-%m-%d}{CUSTOM_SEP}{last:%Y-%m-%d}"


def custom_bounds(first, last):
    """自选日期 → 时间段 [起, 止)，和数据库里 ended_at、read_at 一样的写法（起始那天早上 5 点到结束第二天早上 5 点）。"""
    start = datetime(first.year, first.month, first.day, DAY_START_HOUR)
    end = datetime(last.year, last.month, last.day, DAY_START_HOUR) + timedelta(days=1)
    return f"{start:%Y-%m-%d %H:%M:%S}", f"{end:%Y-%m-%d %H:%M:%S}"


def game_day(stamp):
    """一局（一次大厅读数）算哪一天：早上 5 点以前的算前一天。没有时间返回 None。"""
    if not stamp:
        return None
    return (datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S") - timedelta(hours=DAY_START_HOUR)).date()


def range_label(range_key):
    """范围在页面上的名字（卡片标题"传奇表现 · 本赛季"、"本赛季 RP"……）。自选日期写成 11/01–12/03，
    不是今年的带上年份，只选了一天的写一天。"""
    picked = custom_dates(range_key)
    if not picked:
        return RANGES.get(range_key, RANGES[DEFAULT_RANGE])
    first, last = picked
    fmt = "%m/%d" if first.year == last.year == date.today().year else "%Y/%m/%d"
    return f"{first:{fmt}}" if first == last else f"{first:{fmt}}–{last:{fmt}}"


def ranges_shown(range_key):
    """模板里的 ranges：能选的范围，选了自选日期时再加上它（模板用 ranges[range_key] 写标题；按钮那一排跳过它）。"""
    out = ranges_now()
    if custom_dates(range_key):
        out[range_key] = range_label(range_key)
    return out


def range_pick(range_key, rows):
    """范围按钮旁边"自选日期"的两个日期框：现在填的（没选时是最近 7 天）、能选的最早一天（第一局那天）和最晚一天（今天）。"""
    today = day_start(datetime.now()).date()
    first_day = next((d for d in (game_day(r["ended_at"]) for r in rows) if d), None)
    picked = custom_dates(range_key)
    first, last = picked if picked else (max(today - timedelta(days=6), first_day or today), today)
    return {"on": picked is not None, "from": f"{first:%Y-%m-%d}", "to": f"{last:%Y-%m-%d}",
            "min": f"{min(first_day or today, first):%Y-%m-%d}", "max": f"{max(today, last):%Y-%m-%d}"}


def range_ended(range_key):
    """自选日期整段都已经过去了（结束那天早于今天）：走势图上不画现在的猎杀线，和上赛季一样。"""
    picked = custom_dates(range_key)
    return picked is not None and picked[1] < day_start(datetime.now()).date()


def range_scope(rows, lobby, range_key):
    """一个范围里的局，和段位卡片、走势图、六维图分段用的局和大厅读数：
    赛季（本赛季 / 上赛季）只用这个赛季的（上赛季的段位卡片就是上赛季结束时的段位）；近 30 局、今天、全部用全部的
    （今天还没打或今天没读到段位时，段位卡片照样是现在的段位）；
    自选日期只用这几天的（段位卡片是这段时间最后读到的段位）。
    返回 (范围里的局, 段位用的局, 段位用的大厅读数)。"""
    if range_key == "30":
        return rows[-30:], rows, lobby
    if range_key == "all":
        return rows, rows, lobby
    if range_key == "today":
        return today_matches(rows), rows, lobby
    picked = custom_dates(range_key)
    if picked:
        start, end = custom_bounds(*picked)
        in_range = [r for r in rows if r["ended_at"] and start <= r["ended_at"] < end]
        return in_range, in_range, [r for r in lobby if r["read_at"] and start <= r["read_at"] < end]
    number = range_season(range_key)
    in_season = seasons.pick(rows, number)
    return in_season, in_season, seasons.pick(lobby, number, key="read_at")


# 战绩页和数据页"我的"共用模式筛选：全部（网址里不写 mode）、排位、匹配、外卡、其他（见 modes.py）
def choose_mode(args):
    """网址里的模式筛选 → 模式；没写、不认识的返回 None（全部）。"""
    key = args.get("mode")
    return key if key in MODES else None


def mode_rows(rows, mode_key):
    """按模式筛选（和战绩页的 SQL 筛选 storage._where 同一套口径，见 modes.group）；None = 全部。"""
    if mode_key is None:
        return rows
    return [r for r in rows if modes.group(r["mode"]) == mode_key]


def mode_scope(rows, range_key, mode_key):
    """数据页"我的"：先筛模式，再从这个模式的局里取所选范围。
    返回 (范围里的局, 段位用的局)：段位、RP 只在排位下用，选了别的模式返回空，那几块就不画。"""
    in_range, rank_rows, _ = range_scope(mode_rows(rows, mode_key), [], range_key)
    return in_range, rank_rows if mode_key in (None, modes.RANKED) else []


# 模式按钮悬停时的说明
MODE_TITLES = {"other": "没认出模式的局，和别的玩法"}

# ---- 传奇头像（战绩页、总览页）----


try:
    MATCH_MAPS = tuple(json.loads((CONFIG_DIR / "match_start.json").read_text(encoding="utf-8"))["maps"])
except (OSError, ValueError, KeyError):
    MATCH_MAPS = ()

# ---- 设置页 ----


# 总览页"关注我"（2026-10-22 用户要求）：开发者的 B 站、小黑盒主页（不带分享追踪参数的正式地址）。
# 和"意见反馈"一样交给系统浏览器打开，Evo 自己不联网；图标在 panel/static/brands/（单色，颜色跟随文字）
FOLLOW_LINKS = (
    {"name": "哔哩哔哩", "url": "https://space.bilibili.com/26649278", "icon": "brands/bilibili.svg"},
    {"name": "小黑盒", "url": "https://www.xiaoheihe.cn/app/user/profile/765d6910c805", "icon": "brands/xiaoheihe.svg"},
    {"name": "Evo 官网", "url": "https://evotracker.cn/", "icon": "brands/evo.svg"},  # 2026-10-28 用户要求加
    {"name": "Oopz 频道", "url": "https://oopz.cn/i/iBXsvV", "icon": "brands/oopz.svg"},  # 2026-11-21 用户要求加：Evo 的 Oopz（开黑语音）频道邀请链接
)
# 右上角"Evo 官方合作小程序：派圈助手"（2026-10-28 用户要求，0.4.3 起；先只放总览页，用户觉得突兀，改成每一页都有）：
# 点了弹出派圈助手的小程序码，用手机微信扫
# （电脑上没有能直接打开小程序的链接）。图片是从微信公众平台"小程序码及线下物料下载"下载的；没有这张图时不显示按钮
PARTNER_QR = "partner/paiquan.png"
PARTNER_ICON = "partner/paiquan-icon.png"  # 按钮前面的派圈助手图标（用户给的 2048 像素原图裁掉空边、缩成 64 像素）


def partner_qr():
    """派圈助手的小程序码（panel/static 里的路径）；没有这张图返回 None。"""
    return PARTNER_QR if (PANEL_DIR / "static" / PARTNER_QR).is_file() else None

# ---- 多账号 ----
SIMILAR_NAME = 0.6  # 新名字和某个账号的名字这么像，弹窗里提示"名字很像"（可能是识别误差，也可能是改名）

app = Flask(__name__, template_folder=str(PANEL_DIR / "templates"), static_folder=str(PANEL_DIR / "static"))
app.secret_key = secrets.token_hex(16)  # 每次启动随机生成，用于页面上的提示消息
app.config["TOKEN"] = secrets.token_urlsafe(16)  # 修改、删除时要带上的口令
app.config["DB"] = storage.DB_PATH
panel_common.app = app
if panel_cloud is not None:
    app.register_blueprint(panel_cloud.bp)  # 账户页"微信小程序"：绑定、解绑、立即同步（panel_cloud.py）
app.register_blueprint(panel_seasons.bp)  # 数据页的「赛季」标签：录入历史赛季数据（panel_seasons.py）
app.register_blueprint(panel_packs.bp)  # 开箱流水、凭证和火花保底进度
app.register_blueprint(panel_account.bp)  # 账户页：Evo 账户、云备份、游戏账号、换头像（panel_account.py；从侧边栏的账户块进）
app.register_blueprint(panel_promo.bp)  # 赞助位：侧边栏小卡、总览页卡片（panel_promo.py；清单空着时不显示，promo_data.py）
app.register_blueprint(panel_esports.bp)  # "电竞"页面：赛事列表，从这里进看直播页（panel_esports.py）
app.register_blueprint(panel_feedback.bp)  # "反馈"页面：反馈版，玩家发反馈、顶、举报（panel_feedback.py）
app.register_blueprint(panel_recordings.bp)  # "录像"页面：整局录像的列表和播放（panel_recordings.py；内测中）
app.register_blueprint(panel_tools.bp)  # "工具"页面：一页卡片，点进各个小工具（第一个是启动项；panel_tools.py）
app.register_blueprint(panel_messages.bp)  # "消息"页面：消息中心（公告、开播、新版本、电脑；panel_messages.py，记录在 messages.py）
app.register_blueprint(panel_settings.bp)  # "设置"页面和页面上的大部分开关（panel_settings.py）
app.register_blueprint(panel_sounds.bp)  # 设置页"提示音"一栏（panel_sounds.py）
app.register_blueprint(panel_data.bp)  # 设置页"数据"一节：搬数据文件夹、截图、清空、导出、传到手机（panel_data.py）
app.register_blueprint(panel_update.bp)  # 检查更新、一键更新、公告卡片（panel_update.py）
app.register_blueprint(panel_game_accounts.bp)  # 多账号：新玩家名弹窗、切换账号、游戏账号的改名合并删除（panel_game_accounts.py）


# ---------- 数据库连接：每次网页请求打开一次，请求结束时关闭 ----------


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@app.after_request
def cache_fonts(response):
    """字体文件不会变（要换字体就换文件名）：让窗口直接用缓存，不用每打开一页都先问一遍"变了没有"。
    不然问的这一会儿数字和英文先用系统字体画、回来再换成 Chakra Petch，宽窄不同，文字会跳一下（2026-11-02）。"""
    if request.path.startswith("/static/fonts/") and response.status_code in (200, 304):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


# ---------- 安全检查 ----------

@app.before_request
def security_checks():
    # 只接受用本机地址访问（防止恶意网页通过"DNS 重绑定"冒充本机来读数据）
    if request.host.split(":")[0] not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        abort(403)
    # 修改、删除必须带上口令（防止别的网页偷偷替你提交）
    if request.method == "POST" and not secrets.compare_digest(
        str(request.form.get("token") or "").encode(), app.config["TOKEN"].encode()
    ):
        abort(403)
    # 正在搬数据文件夹（data_move.py）：这时改的东西会留在旧位置、被删掉，所以先不让改。
    # 页面在后台报的使用时长（匿名统计）、读赞助位清单不提示，悄悄丢掉
    if request.method == "POST" and data_move.busy() and request.endpoint in ("settings.telemetry_activity", "promo.refresh"):
        return "", 204
    if request.method == "POST" and data_move.busy():
        text = "正在搬数据文件夹，搬完 Evo 会重新打开，到时候再改。"
        if autosave():  # 设置页改了就存：写在那一行下面
            return jsonify({"ok": False, "text": "没保存：" + text, "error": "没保存：" + text}), 409
        flash(text, "error")
        return back_to_page()


def nav_items():
    """侧边栏的导航。录像页常驻（2026-12-01 用户要的；以前只在设置里打开了录像、或者已经有录像时才显示）：
    没开过录像的玩家点进去看到试验阶段的提示（recordings.html）。"""
    return NAV


@app.context_processor
def template_globals():
    offer = update_check.available()
    # 找到了以前的战绩（old_data.py）：比别的提问都先问，别的等它回答了再问（改用以后 Evo 重新打开，读的是那份里的设置）
    ask_old = old_data.offer()
    ask_update = not ask_old and app_settings.get("update_auto") is None
    ask_start = not ask_old and not ask_update and ask_autostart()
    ask_desk = not ask_old and not ask_update and not ask_start and installed.ask_desktop()
    return {
        # 在 Evo 自己的窗口里打开（app_window.py 会在 User-Agent 里带上 EvoApp）：显示自定义标题栏
        "in_app": "EvoApp/" in request.headers.get("User-Agent", ""),
        "token": app.config["TOKEN"],
        "sidebar_auto_seconds": sidebar_auto_seconds(),
        "is_demo": Path(app.config["DB"]).name != storage.DB_PATH.name,
        "db_name": Path(app.config["DB"]).name,
        "nav": nav_items(),
        "switch": page_switch(),
        "default_range": DEFAULT_RANGE,  # 范围按钮：默认的那个不写进网址（_range.html）
        # 新的 Evo 用的是还没有战绩的数据文件夹、这台电脑上找到了以前的战绩：顶部问要不要接着用（2026-12-02 反馈版 #63）
        "ask_old_data": ask_old,
        # 检查更新：还没问过要不要自动检查 → 页面顶部问一次；已知有新版本 → 顶部提示条（一键更新的各个阶段见 updater.state）
        "ask_update": ask_update,
        # 开机自启：没开着时在首页（总览）问（2026-12-02 用户定的）；回答了上面那个以后才问，后面几个提问等它回答了再问
        "ask_autostart": ask_start if request.endpoint == "overview" else None,
        # 压缩包版一键更新以后原地变成了安装版：问一次要不要桌面快捷方式（2026-11-30 用户定的；见 installed.py）
        "ask_desktop": ask_desk,
        # 匿名统计：前面的都回答了以后再问（默认不发；见 telemetry.py）
        "ask_telemetry": (not ask_old and not ask_update and not ask_start and not ask_desk
                          and telemetry.consent() is None),
        # "你是从哪儿知道 Evo 的"（2026-11-30）：开了匿名统计、还没答过的，在总览页顶部问一次（前面的提问都答完了才问）
        "ask_source": (request.endpoint == "overview" and not ask_old and not ask_update and not ask_start
                       and not ask_desk and telemetry.ask_source()),
        "source_options": SOURCE_LABELS,
        # 匿名统计开着、在 Evo 窗口里：页面在后台报这一页在前台的秒数（base.html 的脚本；telemetry.add_activity）
        "activity_page": activity_page(),
        "update_offer": offer,
        "update_job": updater.state(offer),
        "update_result": updater.take_result(),  # 刚一键更新过：顶部说一次"已更新到 x.y.z"或"没装上"
        # 公告卡片（notice_center.py，2026-12-07 取代顶部的公告提示条）：base.html 里调一次；托盘新开窗口以后的第一页才可能弹
        "notice_center": notice_center_view,
        # 搬数据文件夹（data_move.py）：正在搬时顶部显示进度；刚搬好时顶部说一次搬到了哪里
        "move_job": data_move.state(),
        "move_result": data_move.take_result(),
        "version": storage.APP_VERSION,
        # 多账号：认出了新的玩家名 → 弹窗问"是不是同一个人"；有 2 个以上账号时，右上角切换账号
        "name_question": name_question(),
        "account_view": account_view(),
        # 侧边栏的账户块和菜单（_side.html）：登录了的 Evo 账户和头像（panel_account.me_view；不联网）
        "me": panel_account.me_view(),
        # 侧边栏的铃铛（消息中心，2026-12-05）：没读的消息有几条（只读本机文件，还没有消息时是 0）
        "unread_messages": messages.unread(),
        # 侧边栏下面的「Evo 占用」（_usage.html，每一页都有）、总览页的「赛季倒计时」（_season_countdown.html）：用到时才算
        "usage_card": usage_card,
        "season_countdown": season_countdown,
        # "Evo 官方合作小程序：派圈助手"（总览页"关注我"那一栏、设置页鸣谢卡片）：没有小程序码图片时是 None，不显示
        "partner": partner_qr(),
        "partner_icon": PARTNER_ICON,
        # QQ 群号：设置页"关于 Evo"、反馈页连不上时写
        "feedback_group": FEEDBACK_GROUP,
    }


def activity_page():
    """这一页在匿名统计里叫什么（telemetry.PAGES）：只在 Evo 窗口里、开了匿名统计时有，别的时候是 None（页面不报时长）。"""
    if "EvoApp/" not in request.headers.get("User-Agent", "") or telemetry.consent() is not True:
        return None
    name = telemetry.page_name(request.endpoint)
    return "stats_all" if name == "stats" and request.args.get("view") == "all" else name


def ask_autostart():
    """首页要不要问"开机自动启动"（2026-12-02 用户定的）：没开着、没推迟、没点过"永远不再提醒我"（见 autostart.remind_state）。
    不问返回 None；要问返回 {"snoozed": 推迟过没有}。"""
    return autostart.remind_state()


panel_seasons.account_names = lambda: account_view()["names"]  # "赛季"页面也只看选中的账号
panel_packs.account_view = account_view
panel_packs.db = db


def game_account_rows():
    """账户页"游戏账号"一块：每个游戏账号加上"最近一局"的说法（原来设置页"账号"一栏用的，2026-12-01 挪到账户页）。"""
    return [{**a, "last_text": time_text(a["last"]),
             "name_stats": [{**one, "last_text": time_text(one["last"])} for one in a["name_stats"]]}
            for a in account_view()["accounts"]]


panel_account.game_accounts = game_account_rows
panel_account.db_name = lambda: db_path().name
panel_account.match_total = lambda: storage.query_matches(db(), limit=1)[1]


def name_question():
    """弹窗要问的新玩家名（最早出现的那个）和可以合并到的账号。没有要问的，或者这个窗口里点过"稍后再问"，返回 None。
    新名字的局在回答之前先单独算一个账号，不会丢。"""
    if session.get("names_later"):
        return None
    everyone = display_accounts(storage.accounts(db()))
    pending = [a for a in everyone if not a["confirmed"]]
    known = [a for a in everyone if a["confirmed"]]
    if not pending:
        return None
    new = pending[0]
    if not known:  # 原来的账号的局都删光了：没有可合并的，直接当作一个账号（几种写法一起）
        storage.answer_account(db(), new["id"])
        return None
    choices = [{
        "id": a["id"],
        "name": a["display_name"],
        "games": a["games"],
        "last": time_text(a["last"]),
        "similar": max(storage.name_similarity(n, new["name"]) for n in a["names"]) >= SIMILAR_NAME,
        "order": a["last"],
    } for a in known]
    choices.sort(key=lambda c: (c["similar"], c["order"]), reverse=True)  # 名字很像的排在前面，其余按最近玩过的排
    return {
        "name": new["name"],
        "games": new["games"],
        "last": time_text(new["last"]),
        "more": len(pending) - 1,  # 后面还有几个新名字要问
        "accounts": choices,
    }


def page_switch():
    """这次是不是从另一个页面切过来的（看浏览器带来的"上一页"地址）。是的话播放切换动效：
    内容从下往上淡入（enter），侧边栏里选中那一项的底色从上一页的那一项滑过来（shift = 从下面第几项过来，负数是上面；
    滑多远由 _side.html 里的脚本按实际位置量）。
    同一页里的操作（展开某一局、筛选、保存……）不播放。"""
    came_from = urlparse(request.referrer or "").path
    if came_from == request.path:
        return {"enter": False, "shift": 0}
    paths = [url_for(endpoint) for endpoint, _ in nav_items()]  # 按显示出来的算（"录像"可能藏着）
    shift = paths.index(came_from) - paths.index(request.path) if came_from in paths and request.path in paths else 0
    return {"enter": True, "shift": shift}


@app.template_global()
def url_with(**changes):
    """在当前网址的筛选条件基础上，改动其中几项（值为 None 表示去掉这一项）。
    改了展开哪一局（open）时，"详情与修改"（detail）也收起，除非同时指定了 detail。
    网址里没写赛季或页码、是推断出来的（点开上赛季或后面页的一局、只看待确认，见 match_range / match_page）：
    写上，翻页、展开收起或换筛选时不跳回本赛季或第一页。"""
    args = request.args.to_dict()
    if "range" not in args and g.get("match_range") not in (None, DEFAULT_RANGE):
        args["range"] = g.match_range
    if "page" not in args and g.get("match_page", 1) > 1:
        args["page"] = g.match_page
    if "open" in changes and "detail" not in changes:
        args.pop("detail", None)
    for key, value in changes.items():
        if value is None:
            args.pop(key, None)
        else:
            args[key] = value
    return url_for("matches") + ("?" + urlencode(args) if args else "")


# ---------- 把数据库里的一行，整理成网页上显示的文字 ----------


def badge_class(placement):
    if placement is None:
        return "p-none"
    if placement == 1:
        return "p1"
    if placement <= 3:
        return "p2"
    return "p3" if placement <= 10 else "p4"


def dash(value, fmt="{}"):
    return "—" if value is None else fmt.format(value)


def warn_fields(review_note):
    """从待确认原因（如"名次：没读到（OCR 原文：无）；伤害：……"）里找出有问题的输入框。"""
    fields = set()
    for problem in (review_note or "").split("；"):
        for label, names in REVIEW_FIELDS.items():
            if problem.startswith(label):
                fields.update(names)
    return fields


def view(row):
    rp = row["rp_delta"]
    return {
        "id": row["match_id"],
        "player_name": row["player_name"] or "—",
        "placement": dash(row["placement"], "#{}"),
        "badge": badge_class(row["placement"]),
        "time": time_text(row["ended_at"]),
        "mode": MODES.get(row["mode"], "—"),
        "map": row["map"] or "—",
        "legend": row["legend"] or "—",
        "legend_icon": LEGEND_ICONS.get(row["legend"]),
        # 总览页"最近对局"的标题和副标题：有什么显示什么
        "title": " · ".join(x for x in (row["legend"], row["map"]) if x) or "传奇、地图未识别",
        "subtitle": " · ".join(x for x in (MODES.get(row["mode"]), time_text(row["ended_at"])) if x),
        "kda": " / ".join(dash(row[k]) for k in ("kills", "assists", "knockdowns")),
        "participation": dash(row["participation"]),
        "damage": dash(row["damage"], "{:,}"),
        "survival": storage.mmss(row["survival_time"]).replace("-", "—"),
        "revives": dash(row["revives"]),
        "respawns": dash(row["respawns"]),
        "squad_kills": dash(row["squad_kills"]),
        "rp": "—" if rp is None else signed(rp),
        "rp_class": "none" if rp is None else ("good" if rp >= 0 else "bad"),
        "rp_source": RP_SOURCES.get(row["rp_source"], row["rp_source"]) if rp is not None else None,
        "needs_review": bool(row["needs_review"]),
        "review_note": row["review_note"],
        "no_summary": any(n in (row["review_note"] or "") for n in NO_SUMMARY_NOTES),  # 没有总结页的局：队友只能靠对局中认
        "has_evidence": bool(row["evidence_path"]),
        "evidence_recorded": screenshots.recorded(row["evidence_path"]),  # 记录程序存的截图：确认、删除这一局时会删掉
        "evidence_summary": screenshots.is_summary(row["evidence_path"]),  # 总结页截图：确认时留着，删除这一局时才删
        "form": {name: "" if row[name] is None else row[name] for name in EDITABLE} | {
            name: "" if row[name] is None else row[name] for name in ("mode", "map")},
        "warn_fields": warn_fields(row["review_note"]) if row["needs_review"] else set(),
    }


def mate_view(mate):
    """队友表的一行（见 storage.MATE_COLUMNS），整理成战绩页展开后显示的文字。"""
    return {
        "slot": mate["slot"],
        "name": mate["name"],
        "player_id": mate["player_id"],
        "legend": mate["legend"] or "—",  # 对局中左下角认的（0.3.0 以前的局没有）
        "legend_icon": LEGEND_ICONS.get(mate["legend"]),
        "kda": " / ".join(dash(mate[k]) for k in ("kills", "assists", "knockdowns")),
        "damage": dash(mate["damage"], "{:,}"),
        "survival": storage.mmss(mate["survival_time"]).replace("-", "—"),
        "revives": dash(mate["revives"]),
        "respawns": dash(mate["respawns"]),
    }


# ---------- 总览页的统计 ----------


def day_start(now):
    start = now.replace(hour=DAY_START_HOUR, minute=0, second=0, microsecond=0)
    return start if now >= start else start - timedelta(days=1)


def today_matches(rows):
    """今天（从早上 5 点算起）打的局。"""
    since = f"{day_start(datetime.now()):%Y-%m-%d %H:%M:%S}"
    return [r for r in rows if (r["ended_at"] or "") >= since]


def today_summary(rows, account):
    """总览页和刷新接口共用的今日统计，含当前账号和分享提示需要的待确认局数。"""
    current = account["current"]
    return {"records": len(rows), "games": sum(1 for r in rows if in_stats(r)), "rp": rp_sum(rows),
            "review": sum(1 for r in rows if r["needs_review"]),
            "account": "all" if account["all"] else (current["id"] if current else None)}


# ---------- 数据页的统计 ----------


# ---------- 分享战绩（图片卡片）----------
# 卡片是一张 SVG 图（模板在 panel/templates/share/），字体、传奇头像、段位图标都嵌在里面，不引用别的文件；
# 页面上把它画成 2 倍大小的 PNG，复制或保存（panel/templates/_share.html）。图片只在本机生成，不上传。
# 队友只显示传奇和这一局的数据，不写名字和 ID；自己的游戏名默认显示，分享前可以勾掉（网址里 name=0）
# （2026-10-21 用户决定）

SHARE_SIZE = {"match": (720, 405), "today": (720, 405), "overview": (720, 540)}  # 卡片大小（CSS 像素，PNG 是 2 倍）
SHARE_TODAY_GAMES = 16  # 今日战绩卡片上最多列出几局的名次（更多的只写"前面还有 N 局"）
WEEKDAYS = "一二三四五六日"


@app.template_global()
def embed(filename):
    """static 里的文件 → data: 网址，嵌进分享卡片（SVG 当图片显示时不能引用别的文件）。只用于代码里写定的文件。"""
    return _embedded(filename)


@functools.lru_cache(maxsize=64)
def _embedded(filename):
    path = Path(app.static_folder) / filename
    kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"data:{kind};base64,{base64.b64encode(path.read_bytes()).decode()}"


@app.template_global()
def embed_icon():
    return "data:image/png;base64," + base64.b64encode(icon_png()).decode()


def share_time(ended_at):
    """分享卡片上的时间：写日期，不写"今天""昨天"（图片发出去以后过几天再看就不对了）。不是今年的局加上年份。"""
    if not ended_at:
        return None
    dt = datetime.strptime(ended_at, "%Y-%m-%d %H:%M:%S")
    year = f"{dt.year}年" if dt.year != date.today().year else ""
    return f"{year}{dt.month}月{dt.day}日 {dt:%H:%M}"


def share_player(rows):
    """今日、概况卡片上写的名字：优先用账号展示名；看全部账号时用最近一局的识别名。"""
    view = account_view()
    current = view["current"]
    if current:
        return current["display_name"]
    if len(view["accounts"]) == 1:
        return view["accounts"][0]["display_name"]
    return next((r["player_name"] for r in reversed(rows) if r["player_name"]), None)


def share_match_card(row, mates, player):
    """单局战绩卡片。player：要写在卡片上的游戏名（None = 不写）。"""
    p, rp = row["placement"], row["rp_delta"]
    return {
        "player": player,
        "place": dash(p, "#{}"),
        "place_class": badge_class(p),
        "place_text": "名次没读到" if p is None else ("冠军" if p == 1 else "名次"),
        "legend": row["legend"] or "传奇未识别",
        "legend_icon": LEGEND_ICONS.get(row["legend"]),
        "meta": " · ".join(x for x in (MODES.get(row["mode"]), row["map"], share_time(row["ended_at"])) if x),
        "stats": [("击杀", dash(row["kills"])), ("助攻", dash(row["assists"])), ("击倒", dash(row["knockdowns"])),
                  ("伤害", dash(row["damage"], "{:,}")), ("生存", storage.mmss(row["survival_time"]).replace("-", "—"))],
        "ranked": row["mode"] == "ranked",
        "rp": None if rp is None else {"text": signed(rp), "good": rp >= 0},
        "rank": rank_card([row]) if row["mode"] == "ranked" else None,  # 打完这一局的段位（经验值页读的）
        # 队友：只有传奇和这一局的数据，不写名字和 ID
        "mates": [{
            "legend": m["legend"] or "传奇未识别",
            "icon": LEGEND_ICONS.get(m["legend"]),
            "kda": " / ".join(dash(m[k]) for k in ("kills", "assists", "knockdowns")),
            "damage": dash(m["damage"], "{:,}"),
        } for m in mates],
    }


def share_today_card(rows, lobby, player):
    """今日战绩卡片：今天打了几局、每局的名次、加起来的击杀和伤害、RP 一共涨了多少、现在的段位。开局就退出的局不算（in_stats）。"""
    today = [r for r in today_matches(rows) if in_stats(r)]
    start = day_start(datetime.now())
    places = [r["placement"] for r in today if r["placement"] is not None]
    kills = [r["kills"] for r in today if r["kills"] is not None]
    damages = [r["damage"] for r in today if r["damage"] is not None]
    shown = today[-SHARE_TODAY_GAMES:]
    return {
        "player": player,
        "date": f"{start.month}月{start.day}日 · 周{WEEKDAYS[start.weekday()]}",
        "rp": rp_sum(today),
        "rank": rank_card(rows, lobby),
        "stats": [("局数", str(len(today))), ("最好名次", f"#{min(places)}" if places else "—"),
                  ("总击杀", f"{sum(kills):,}" if kills else "—"), ("总伤害", f"{sum(damages):,}" if damages else "—"),
                  ("场均伤害", f"{sum(damages) / len(damages):,.0f}" if damages else "—")],
        "games": [{"text": dash(r["placement"], "#{}"), "css": badge_class(r["placement"])} for r in shown],
        "earlier": len(today) - len(shown),
    }


def share_overview_card(rows, lobby, range_key, player):
    """概况卡片：段位、RP 走势、统计数字、传奇表现，近 30 局 / 全部（总览页选的是赛季时用近 30 局；
    2026-11-03 用户没要求分享按赛季）。"""
    in_range = rows[-30:] if range_key == "30" else rows
    days = [f"{int(r['ended_at'][5:7])}月{int(r['ended_at'][8:10])}日" for r in in_range if r["ended_at"]]
    period = None  # 第一局到最后一局的日期，如"10月19日 – 10月21日"（同一天只写一个）
    if days:
        period = days[0] if days[0] == days[-1] else f"{days[0]} – {days[-1]}"
    return {
        "player": player,
        "title": f"最近 {len(in_range)} 局" if len(in_range) < len(rows) else f"全部 {len(in_range)} 局",
        "period": period,
        "rank": rank_card(rows, lobby),
        "chart": rp_chart(in_range, lobby),
        "range_rp": rp_sum(in_range),
        "stats": stat_cards(in_range),
        "legends": legend_bars(in_range),
    }


def share_svg(kind, card):
    w, h = SHARE_SIZE[kind]
    svg = render_template(f"share/{kind}.svg", card=card, w=w, h=h)
    return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})


def share_options(kind, **args):
    """分享对话框里的一种卡片（_share.html）：网址、大小、保存时默认的文件名。"""
    w, h = SHARE_SIZE[kind]
    stamp = f"{datetime.now():%Y%m%d_%H%M}"
    name = {"match": "Evo单局战绩", "today": "Evo今日战绩", "overview": "Evo战绩概况"}[kind]
    return {"kind": kind, "url": url_for(f"share_{kind}", **args), "w": w, "h": h, "file": f"{name}_{stamp}.png"}


# ---------- 六维图（radar.py，2026-10-28 用户决定；总览页、数据页"我的"）----------

def radar_card(rows, in_range, lobby):
    """六维图卡片：和同分段的玩家比，分段按最近一次读到的段位。"全部账号"时不画（几个账号的段位混在一起）。"""
    if account_view()["all"]:
        return {"state": "accounts"}
    rank = latest_rank(rows, lobby)
    return radar.card(in_range, rank[0] if rank else None)


@app.route("/radar")
def radar_fragment():
    """只有六维图那张卡片：页面在后台下载好全体玩家的数据后，用它换掉旧的卡片。size：small（总览页）/ big（数据页）。"""
    size = "small" if request.args.get("size") == "small" else "big"
    range_key = choose_range(request.args)
    names = account_view()["names"]
    in_range, rank_rows, rank_lobby = range_scope(storage.all_matches(db(), names), storage.lobby_readings(db(), names),
                                                  range_key)
    return render_template("radar_fragment.html", size=size, range_label=range_label(range_key),
                           radar=radar_card(rank_rows, in_range, rank_lobby))


# ---------- 页面 ----------

def picked_dates_redirect(endpoint, **path_args):
    """"自选日期"的日期框提交上来的是 ?from=…&to=…：换成 ?range=起~止 再打开一次（见 custom_dates），
    网址和别的范围一样，六维图、换模式、打开完整表格的链接都只认 range。不是日期框提交的返回 None。"""
    if "from" not in request.args and "to" not in request.args:
        return None
    args = {k: v for k, v in request.args.items() if k not in ("from", "to", "range")}
    key = choose_range(request.args)
    if key != DEFAULT_RANGE:
        args["range"] = key
    return redirect(url_for(endpoint, **path_args, **args))


@app.route("/")
def overview():
    moved = picked_dates_redirect("overview")
    if moved:
        return moved
    range_key = choose_range(request.args)
    account = account_view()
    names = account["names"]
    rows = storage.all_matches(db(), names)
    lobby = storage.lobby_readings(db(), names)  # 每次回大厅读到的段位（总分以它为准）
    # 赛季：段位卡片、走势图、最近对局也只看这个赛季（上赛季的段位卡片 = 上赛季结束时的段位）
    in_range, rank_rows, rank_lobby = range_scope(rows, lobby, range_key)
    today = today_summary(today_matches(rows), account)
    predator = predator_line.card(*predator_inputs(rows, lobby))  # 猎杀线：钻石以上的账号默认出现（先问一句再联网）
    # 分享：今日战绩、概况（近 30 局 / 全部，页面是赛季时用近 30 局）。"全部账号"时不能分享（几个账号的段位混在一起）
    # review：其中有几局待确认（对话框里提醒：确认后图上的数字更准）
    share = None
    if rows and not account["all"]:
        share_range = range_key if range_key in SHARE_RANGES else "30"
        shared = rows if share_range == "all" else rows[-30:]
        share = {"player": share_player(rows), "options": [
            {**share_options("today"), "label": "今日战绩", "disabled": None if today["records"] else "今天还没有对局",
             "review": today["review"]},
            {**share_options("overview", range=share_range), "label": f"{RANGES[share_range]}概况",
             "review": sum(1 for r in shared if r["needs_review"])},
        ]}
    custom = custom_dates(range_key) is not None
    dated = custom or range_key == "today"  # 走势图两头写时间，不写"N 局前"
    # 上赛季（自选日期整段都过去了）的走势图不画现在的猎杀线
    chart = rp_chart(in_range, rank_lobby,
                     None if range_key == "last" or range_ended(range_key) else predator_line.chart_line(predator))
    if chart and dated:  # 自选日期、今天：图下面两头写第一局、最后一局是什么时候打的（不写"N 局前"）
        scored = [r for r in in_range if rank_score(r) is not None]
        chart.update(first_at=time_text(scored[0]["ended_at"]), last_at=time_text(scored[-1]["ended_at"]))

    return render_template(
        "overview.html",
        range_key=range_key,
        ranges=ranges_shown(range_key),
        range_titles=range_titles(range_key),
        range_pick=range_pick(range_key, rows),  # 范围按钮旁边的"自选日期"
        custom=custom,
        dated=dated,
        season_label=seasons.label(range_season(range_key)) if range_season(range_key) else None,
        rank=rank_card(rank_rows, rank_lobby),
        chart=chart,
        range_rp=rp_sum(in_range),
        today=today,
        stats=stat_cards(in_range),
        recent=[view(r) for r in reversed(in_range[-5:])],
        legends=legend_bars(in_range),
        radar=radar_card(rank_rows, in_range, rank_lobby),
        in_range_count=len(in_range),
        review_count=storage.count_review(db(), names),
        total=len(rows),
        share=share,
        follow=FOLLOW_LINKS,
        maps=map_rotation.card(),
        predator=predator,
        game_screen=game_window.panel_view(),  # Apex 开在副屏上、开成窗口模式：页面顶部醒目地提示（这时记不到）
        program_dir=unwritable_program_dir(),  # 程序文件夹写不进去：页面顶部醒目地提示（录像、一键更新用不了）
    )


def predator_inputs(rows, lobby):
    """猎杀线卡片（predator_line.card）要的：(这个账号最近读到的段位, 算"还差多少"用的 (段位, 段, 段内进度, 时间))。
    看的是现在的段位，不跟着范围按钮变。"全部账号"时看几个账号里最高的段位（有一个到了钻石就出现），不算还差多少"""
    view = account_view()
    if view["all"]:
        tiers = []
        for a in view["accounts"]:
            found = latest_rank(storage.all_matches(db(), a["raw"]), storage.lobby_readings(db(), a["raw"]))
            if found and found[0] in ranks.TIERS:
                tiers.append(found[0])
        return max(tiers, key=ranks.TIERS.index, default=None), {"all": True}
    found = latest_rank(rows, lobby)
    return (found[0], found[:4]) if found else (None, None)


_program_dir_check = []  # 第一次打开总览页时试一次：Evo 开着时程序文件夹搬不动，结果不会变（测试时直接换掉里面的值）


def unwritable_program_dir():
    """程序文件夹写不进去时是那个文件夹，能写是 None（paths.program_dir_unwritable）。"""
    if not _program_dir_check:
        _program_dir_check.append(paths.program_dir_unwritable())
    return _program_dir_check[0]


@app.get("/game/screen")
def game_screen():
    """Apex 的窗口在不在主显示器上、有没有铺满（game_window.py，只问 Windows 窗口在哪块显示器上、多大）：
    总览页看得见时每 10 秒问一次，开在副屏上、开成窗口模式时显示提示条，改好了就收起。"""
    return jsonify(game_window.panel_view())


@app.get("/overview/today")
def overview_today():
    account = account_view()
    since = f"{day_start(datetime.now()):%Y-%m-%d %H:%M:%S}"
    rows, _ = storage.query_matches(db(), names=account["names"], between=(since, None), limit=-1)
    return jsonify(today_summary(rows, account)), {"Cache-Control": "no-store"}


# ---------- 战绩页的校准行（2026-11-11 用户决定，见 calibration.py 开头） ----------

def calibration_rows(names=None, between=None):
    """战绩页要显示的校准行，最新的在前。names：只要这个账号的（None = 不分账号）；between：只要这段时间的（赛季筛选）。
    用所有账号的大厅读数和对局算（规则和记录时的 calibration.calibrate 一样），再按账号、时间挑出来。"""
    found = calibration.adjustments(storage.lobby_readings(db()), storage.all_matches(db()))
    if names is not None:
        keys = {storage.name_key(n) for n in names}
        found = [c for c in found if c["player_name"] and storage.name_key(c["player_name"]) in keys]
    if between is not None:
        found = [c for c in found if c["read_at"] >= between[0] and (between[1] is None or c["read_at"] < between[1])]
    return [calibration_view(c) for c in reversed(found)]


def calibration_view(c):
    """校准行只写"校准分数"和差值（2026-11-11 用户要简约：不写前后两次大厅的段位和中间几局的合计）。"""
    return {"kind": "calibration", "id": None, "read_at": c["read_at"], "time": time_text(c["read_at"]),
            "rp": signed(c["delta"]), "rp_class": "good" if c["delta"] >= 0 else "bad"}


def merge_calibration(rows, raw, cals, above, last_page):
    """把校准行插进战绩页的这一页（rows：这一页各局的显示内容，raw：对应的数据库行，都是最新的在前；cals：最新的在前）。
    校准行放在那次回大厅之前结束的第一局上面。比上一页最后一局（above）还晚的在上一页；
    比这一页所有局都早的在后面的页上，最后一页时放在最后。"""
    cals = [c for c in cals if above is None or c["read_at"] < above]
    out, i = [], 0
    for shown, r in zip(rows, raw):
        while i < len(cals) and cals[i]["read_at"] >= (r["ended_at"] or ""):
            out.append(cals[i])
            i += 1
        out.append(shown)
    return out + (cals[i:] if last_page else [])


@app.route("/matches")
def matches():
    mode = choose_mode(request.args)  # 和数据页同一套（排位 / 匹配 / 外卡 / 其他），storage 的 SQL 也认这些键
    only_review = request.args.get("review") == "1"
    legend = request.args.get("legend") or None
    explicit_page = "page" in request.args
    page = max(1, request.args.get("page", 1, type=int))
    open_id = request.args.get("open", type=int)
    names = account_view()["names"]
    range_key = g.match_range = match_range(request.args, open_id, only_review)
    number = range_season(range_key)
    between = seasons.bounds(number) if number is not None else None
    if open_id is not None and not explicit_page:
        idx = storage.match_index(db(), open_id, mode, only_review, legend, names, between)
        if idx is not None:
            page = idx // PER_PAGE + 1
    g.match_page = page

    raw, total = storage.query_matches(db(), mode, only_review, legend, PER_PAGE, (page - 1) * PER_PAGE, names,
                                       between)
    rows = [view(r) for r in raw]
    if only_review and open_id is None and rows:
        open_id = rows[0]["id"]  # "只看待确认"时，自动展开第一局
    # 点开一局：先只展开两名队友；识别截图和修改表单要再点"详情与修改"（detail=1）。待确认的局直接全部展开
    # 分享这一局：待确认的局不能分享（数据还没确认）
    share = None
    for r in rows:
        if r["id"] == open_id:
            r["mates"] = [mate_view(m) for m in storage.teammates_of(db(), open_id)]
            r["show_detail"] = r["needs_review"] or request.args.get("detail") == "1"
            if r["show_detail"] and r["has_evidence"]:  # 截图的宽高：事先留好位置，下载完不把修改表单推下去
                r["shot_size"] = screenshots.image_size(storage.get_match(db(), open_id)["evidence_path"])
            if r["show_detail"]:  # 地图是按当时的轮换补上的（开局画面没认出来，2026-12-05）、玩家后来没改过
                edited = (storage.get_match(db(), open_id)["edited"] or "").split(",")
                r["map_from_rotation"] = "map" not in edited and any(
                    x["value"] == r["form"]["map"] for x in storage.readings_of(db(), open_id, "map")
                    if x["source"] == SOURCE_ROTATION)
            if not r["needs_review"]:
                share = {"player": None if r["player_name"] == "—" else display_player_name(r["player_name"]),
                         "options": [{**share_options("match", match_id=r["id"]), "label": "单局战绩"}]}
    pages = max(1, math.ceil(total / PER_PAGE))
    if mode in (None, "ranked") and not only_review and not legend:  # 校准行只在看全部、排位的时候显示
        above = None  # 上一页最后一局的结束时间：比它晚的校准行在上一页
        if page > 1:
            prev, _ = storage.query_matches(db(), mode, False, None, 1, (page - 1) * PER_PAGE - 1, names, between)
            above = prev[0]["ended_at"] if prev else None
        rows = merge_calibration(rows, raw, calibration_rows(names, between), above, page >= pages)

    return render_template(
        "matches.html",
        rows=rows,
        recordings=panel_recordings.match_links(raw),  # 有录像的局：{编号: 录像}，行里多一个"看录像"的小按钮
        keep_shots=screenshots.keep_all(),  # 保留全部截图时，确认、删除一局不删截图，也不用提示
        total=total,
        page=page,
        pages=pages,
        first=(page - 1) * PER_PAGE + 1 if total else 0,
        last=min(page * PER_PAGE, total),
        mode=mode,
        modes=MODES,
        mode_titles=MODE_TITLES,
        only_review=only_review,
        legend=legend,
        legends=storage.distinct_values(db(), "legend", names),
        open_id=open_id,
        review_count=storage.count_review(db(), names),
        editable=EDITABLE,
        maps=MATCH_MAPS,
        share=share,
        range_key=range_key,
        ranges=match_ranges(),
        range_titles=range_titles(),
    )


def match_ranges():
    """战绩页的赛季筛选：本赛季 / 上赛季 / 全部（没有"近 30 局"、"今天"：列表本来就是从新到旧分页的）。"""
    return {k: v for k, v in ranges_now().items() if k not in ("30", "today")}


def match_range(args, open_id=None, only_review=False):
    """战绩页的赛季筛选（2026-11-03 用户决定，默认本赛季）。网址里没写时：
    "只看待确认"看全部赛季（待确认的局可能是上赛季的，顶部的提醒按全部算）；点开某一局（open）看那一局所在的赛季，
    不在任何一个赛季里（配置里没有那么早的赛季）时看全部。"""
    key = args.get("range")
    if key in match_ranges():
        return key
    if only_review:
        return "all"
    if open_id is not None:
        row = storage.get_match(db(), open_id)
        stamp = row["ended_at"] if row else None
        for key in ("season", "last"):
            number = range_season(key)
            if number is not None and seasons.contains(number, stamp):
                return key
        return "all"
    return DEFAULT_RANGE


PEEK_ROWS = 5  # 数据页（我的、全体玩家）每张卡片先列这么多行，完整的表格点卡片打开
STATS_PARTS = ("weapons", "mates", "legends", "combos")  # "我的"每张卡片的完整表格：/stats/<part>


@app.route("/stats")
@app.route("/stats/<part>")
def stats(part=None):
    """数据页：两列卡片（2026-10-28 用户决定）：最常用武器、常一起玩的队友、传奇表现（详细版）、传奇组合，
    每张先列 PEEK_ROWS 行，点卡片打开那张的完整表格（/stats/<part>，左上角"← 数据"回来）。
    范围按钮和总览页一样（本赛季 / 上赛季 / 近 30 局 / 全部）。顶部切换"我的 / 全体玩家"：view=all 是全体玩家（stats_everyone）。"""
    if request.args.get("view") == "all":
        return stats_everyone(part)
    if part is not None and part not in STATS_PARTS:
        abort(404)
    moved = picked_dates_redirect("stats", part=part)
    if moved:
        return moved
    range_key = choose_range(request.args)
    mode_key = choose_mode(request.args)
    names = account_view()["names"]
    rows = [r for r in storage.all_matches(db(), names) if in_stats(r)]  # 开局就退出的局不算（2026-12-02）
    in_range, rank_rows = mode_scope(rows, range_key, mode_key)
    rank_lobby = range_scope(rows, storage.lobby_readings(db(), names), range_key)[2] \
        if mode_key in (None, "ranked") else []
    all_mates = storage.all_teammates(db(), names)
    mates = teammate_table(in_range, all_mates)
    curves = None
    if part == "mates":  # 和队友一起的 RP 走势（大图）只在完整的表格页；颜色按所有对局里的顺序，换范围不变色
        stable = mates if in_range is rows else teammate_table(rows, all_mates)
        curves = curve_chart(mates, in_range, [m["key"] for m in stable if m["spark"]])
    legends, no_legend = legend_table(in_range)
    combos, combo_known = combo_table(in_range, all_mates)
    weapons, weapon_all = weapon_table(in_range, storage.all_weapon_holds(db(), names))
    return render_template(
        "stats.html",
        part=part,
        peek=PEEK_ROWS,
        range_key=range_key,
        ranges=ranges_shown(range_key),
        range_titles=range_titles(range_key),
        range_pick=range_pick(range_key, rows),  # 范围按钮旁边的"自选日期"
        mode_key=mode_key,
        modes=MODES,
        mode_titles=MODE_TITLES,
        season_label=seasons.label(range_season(range_key)) if range_season(range_key) else None,
        total=len(rows),
        in_range_count=len(in_range),
        everyone=group_numbers(in_range),  # 参照：这个范围里的所有对局
        mates=mates,
        min_mate_games=MIN_MATE_GAMES,
        curves=curves,
        min_curve_games=MIN_CURVE_GAMES,
        legends=legends,
        no_legend=no_legend,
        combos=combos,
        combo_all=group_numbers(combo_known) if combo_known else None,  # 参照：全队传奇都认出的局
        min_combo_games=MIN_COMBO_GAMES,
        weapons=weapons,
        weapon_all=weapon_all,
        buckets=PLACE_BUCKETS,
        # 六维图只在卡片那页（完整的表格页没有）；只算排位局，选了匹配、外卡、其他时不画
        radar=None if part or mode_key not in (None, modes.RANKED) else radar_card(rank_rows, in_range, rank_lobby),
        review_count=storage.count_review(db(), names),
    )


def stats_everyone(part=None):
    """数据页"全体玩家"（global_stats.py，2026-10-24 用户决定）：开了匿名统计的所有 Evo 玩家的汇总，和自己的比。
    没开匿名统计：锁住的样子（蒙版 + 锁 + 开启按钮），不下载。开了：用存着的汇总；没有或超过 24 小时，
    页面打开后脚本马上下载（POST /stats/everyone/refresh），下载好重新打开页面。
    和"我的"一样是两列卡片，part 是某张卡片的完整表格（global_stats.PARTS）；锁着或还没下载过时回到卡片那页。"""
    if part is not None and part not in global_stats.PARTS:
        abort(404)
    range_key, mode, tier = global_stats.choose(request.args)
    allowed = global_stats.allowed()
    cache = global_stats.cached() if allowed else None
    if part and cache is None:
        return redirect(url_for("stats", view="all", range=range_key, mode=mode, tier=tier))
    view = None
    if cache is not None:
        names = account_view()["names"]
        rows = storage.all_matches(db(), names)
        rank = latest_rank(rows, storage.lobby_readings(db(), names))
        view = global_stats.page(cache["summary"], rows, storage.all_teammates(db(), names), range_key, mode, tier,
                                 your_tier=rank[0] if rank else None, icons=LEGEND_ICONS,
                                 holds=storage.all_weapon_holds(db(), names))
    return render_template(
        "stats_all.html",
        part=part,
        peek=PEEK_ROWS,
        allowed=allowed,
        view=view,
        fetch_now=allowed and global_stats.stale(cache),
        range_key=range_key, mode=mode, tier=tier,
        ranges=global_stats.RANGES, modes=global_stats.MODES, tiers=global_stats.TIERS,
        review_count=storage.count_review(db(), account_view()["names"]),
    )


@app.post("/stats/everyone/refresh")
def refresh_everyone():
    """"全体玩家"右上角的刷新按钮（和页面打开时的自动下载）：现在下载一次汇总。回 {"ok", "error"}。"""
    return jsonify(global_stats.fetch())


def usage_card():
    """右上角「Evo 占用」要的东西（evo_usage.card）：现在的，和最近几局对局中的平均。"""
    return evo_usage.card(app.config["DB"])


@app.get("/usage")
def usage_now():
    """右上角「Evo 占用」（evo_usage.py）：页面开着时每 2 秒问一次，回格式化好的文字 {"cpu", "memory", "parts"}。"""
    return jsonify(evo_usage.now_view(evo_usage.live().read()))


@app.post("/maps/refresh")
def refresh_maps():
    """总览页的地图轮换（map_rotation.py）：页面打开时没有、过了点，和倒计时到点时，下载一次。
    回 {"ok", "error", "html": 重新画好的地图卡片}（下载不成时也画：用存着的，过了点的那格写"正在更新"）。"""
    result = map_rotation.fetch()
    maps = map_rotation.view(map_rotation.cached())
    html = render_template("_maps.html", maps=maps, error=None if result["ok"] else result["error"])
    return jsonify({**result, "html": html})


@app.post("/predator/refresh")
def refresh_predator():
    """总览页的猎杀线（predator_line.py）：页面打开时没下载过、离上次超过 30 分钟时下载一次。
    回 {"ok", "error", "html": 重新画好的猎杀线卡片}（下载不成时也画：用存着的，下面写原因）。"""
    result = predator_line.fetch()
    names = account_view()["names"]
    _tier, rank = predator_inputs(storage.all_matches(db(), names), storage.lobby_readings(db(), names))
    html = render_template("_predator.html", predator=predator_line.view(predator_line.cached(), rank),
                           error=None if result["ok"] else result["error"])
    return jsonify({**result, "html": html})


def back_to_list(**changes):
    """修改或删除后回到原来的列表页（保留筛选条件）。只允许跳回本面板的战绩页。"""
    target = request.form.get("next", "")
    if not target.startswith("/matches"):
        target = url_for("matches")
    if changes:
        base, _, query = target.partition("?")
        args = dict(parse_qsl(query))
        args.update({k: str(v) for k, v in changes.items()})
        target = base + "?" + urlencode(args)
    return redirect(target)


@app.post("/matches/<int:match_id>/update")
def update(match_id):
    fields, errors = {}, []
    row = storage.get_match(db(), match_id)
    # 模式、地图从下拉框选：只收名单里的；原来的值不在名单里（比如以后地图从名单里去掉了）时，没改也照样收
    for name, label, allowed in (("mode", "模式", MODES), ("map", "地图", MATCH_MAPS)):
        if name not in request.form:
            continue
        value = request.form.get(name, "").strip()
        if value and value not in allowed and (row is None or value != row[name]):
            errors.append(f"{label}选项无效")
        else:
            fields[name] = value or None
    for name, (label, low, high) in EDITABLE.items():
        raw = request.form.get(name, "").strip().replace(",", "").replace("−", "-")
        if raw == "":
            fields[name] = None
            continue
        try:
            value = int(raw)
        except ValueError:
            errors.append(f"{label}必须是整数")
            continue
        if not low <= value <= high:
            errors.append(f"{label}应在 {low} 到 {high} 之间")
            continue
        fields[name] = value

    # 身份字段只改当前这一局，避免一次修正误改历史账号或队友统计。
    if "player_name" in request.form:
        player_name = " ".join(request.form.get("player_name", "").split()) or None
        if player_name and len(storage.name_key(player_name)) > 64:
            errors.append("本人游戏名最多 64 个字符")
        else:
            fields["player_name"] = player_name

    mate_updates = []
    for number, mate in enumerate(storage.teammates_of(db(), match_id), 1):  # number：表单上写的"队友 1 / 2"，顺序和页面一样
        slot = mate["slot"]
        name_key, id_key = f"mate_name_{slot}", f"mate_id_{slot}"
        if name_key not in request.form and id_key not in request.form:
            continue
        name = " ".join(request.form.get(name_key, "").split()) or None
        player_id = request.form.get(id_key, "").strip() or None
        if name and len(storage.name_key(name)) > 64:
            errors.append(f"队友 {number} 的游戏名最多 64 个字符")
        # 只认半角 0–9：isdigit() 也认全角数字（中文输入法全角时打的"０１６"），存进去和识别读到的"016"对不上，同一个人会被拆成两个
        if player_id and not (player_id.isascii() and player_id.isdigit() and len(player_id) <= 32):
            errors.append(f"队友 {number} 的 ID 只能填 0–9 的数字（半角，最多 32 位）")
        mate_updates.append((slot, {"name": name, "player_id": player_id}))

    if errors:
        flash("没有保存：" + "；".join(errors), "error")
        return back_to_list(open=match_id)

    if row is not None:  # 记下改过哪几项（只记改了哪项，不记原来的值；匿名统计的"识别情况"用，见 telemetry.py）
        edited = {f for f in (row["edited"] or "").split(",") if f} | {
            k for k in EDITABLE if fields[k] != row[k]
        } | {k for k in ("mode", "map", "player_name") if k in fields and fields[k] != row[k]}
        if edited:
            fields["edited"] = ",".join(sorted(edited))
    fields["needs_review"] = 0  # 人工确认过了，不再标记待确认（review_note 保留，记录当初为什么待确认）
    deleted = screenshots.discard(db(), row)  # 确认过了，截图不再需要（原则 2）；总结页截图留着
    for slot, mate_fields in mate_updates:
        storage.update_teammate(db(), match_id, slot, mate_fields)
    if deleted:
        fields["evidence_path"] = None
    storage.update_match(db(), match_id, fields)
    flash(f"已保存第 {match_id} 号对局" + ("，截图已删除" if deleted else ""), "ok")
    return back_to_list()


@app.post("/matches/<int:match_id>/delete")
def delete(match_id):
    deleted = screenshots.discard(db(), storage.get_match(db(), match_id), removing=True)
    storage.delete_match(db(), match_id)
    flash(f"已删除第 {match_id} 号对局" + ("和它的截图" if deleted else ""), "ok")
    return back_to_list()


@app.route("/evidence/<int:match_id>")
def evidence(match_id):
    """显示某一局的识别依据截图。只能看数据库里登记过的截图，不能随意读电脑上的文件。"""
    row = storage.get_match(db(), match_id)
    if row is None or not row["evidence_path"]:
        abort(404)
    path = data_absolute(row["evidence_path"])  # 相对路径按数据文件夹找
    if not in_captures(path) or not path.is_file():  # 只发截图文件夹里的文件
        abort(404)
    return send_file(path.resolve())


# ---------- 分享战绩：卡片图片（SVG）。网址里 name=0 时不写游戏名 ----------

def share_name_on():
    return request.args.get("name") != "0"


@app.route("/share/match/<int:match_id>.svg")
def share_match(match_id):
    row = storage.get_match(db(), match_id)
    if row is None:
        abort(404)
    player = display_player_name(row["player_name"]) if share_name_on() else None
    return share_svg("match", share_match_card(row, storage.teammates_of(db(), match_id), player))


@app.route("/share/today.svg")
def share_today():
    if account_view()["all"]:
        abort(404)  # "全部账号"：几个账号的段位混在一起没有意义
    names = account_view()["names"]
    rows = storage.all_matches(db(), names)
    player = share_player(rows) if share_name_on() else None
    return share_svg("today", share_today_card(rows, storage.lobby_readings(db(), names), player))


@app.route("/share/overview.svg")
def share_overview():
    if account_view()["all"]:
        abort(404)
    range_key = request.args.get("range") if request.args.get("range") in SHARE_RANGES else "30"
    names = account_view()["names"]
    rows = storage.all_matches(db(), names)
    player = share_player(rows) if share_name_on() else None
    return share_svg("overview", share_overview_card(rows, storage.lobby_readings(db(), names), range_key, player))


# ---------- 设置页 ----------


# ---------- 检查更新（update_check.py） ----------


# ---------- 多账号：新玩家名的弹窗（base.html） ----------


_icon_png = None


def icon_png():
    """Evo 的图标（64×64 PNG）。和托盘、exe 用的是同一个（见 icons.py）。"""
    global _icon_png
    if _icon_png is None:
        from icons import base_icon

        buf = io.BytesIO()
        base_icon(64)[0].save(buf, "PNG")
        _icon_png = buf.getvalue()
    return _icon_png


@app.route("/app-icon.png")
def app_icon():
    """Evo 的图标（窗口标题栏、浏览器标签页用）。"""
    return Response(icon_png(), mimetype="image/png")


# ---------- 启动 ----------

# 不带 --port 时按 5000 起往后挑：和 evo_app.py 里托盘程序挑端口用的一样（同一台电脑上，源码版和托盘版不抢同一个端口）
PANEL_PORTS = range(5000, 5020)


def port_free(port):
    """本机 127.0.0.1:port 上有没有程序在听着（true = 空闲）。判据和 evo_app.port_free 一样：连一下，连不上算空闲。
    Windows 上 SO_REUSEADDR 会让 bind 在别人后面"成功"、却一个请求都收不到（浏览器白屏），所以起服务之前先探，
    不能只看 app.run 没报错。"""
    with socket.socket() as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def pick_port(start=PANEL_PORTS.start, tries=len(PANEL_PORTS)):
    """从 start 开始往后试 tries 个端口，返回第一个空闲的；都有人听着时返回 None。
    探测和真正绑定之间还有极小的空档，只有别的程序恰好在这一瞬抢到端口才会白屏，重开一次面板就好。"""
    for port in range(start, start + tries):
        if port_free(port):
            return port
    return None


def main():
    parser = argparse.ArgumentParser(description="打开本地战绩面板")
    parser.add_argument("--db", type=Path, default=storage.DB_PATH, help="数据库文件（默认 data/evo.db）")
    parser.add_argument("--port", type=int, default=None,
                        help=f"端口（默认 {PANEL_PORTS.start}；被占用时从 {PANEL_PORTS.start} 往后挑一个空闲的）")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    port = PANEL_PORTS.start if args.port is None else args.port
    if args.port is None:
        picked = pick_port(port)
        if picked is None:
            print(f"面板端口 {PANEL_PORTS.start}–{PANEL_PORTS.stop - 1} 都被占着："
                  f"先关掉别的 Evo 或别的程序，再启动面板。")
            return 1
        if picked != port:
            print(f"端口 {port} 被占用，改用 {picked}。")
        port = picked
    elif not port_free(port):
        # 玩家/脚本指明了端口：不硬绑，也不偷偷换（换了等于"终端说成功、实际访问不到"，就是这次要修的那个毛病）
        print(f"端口 {port} 被占用：127.0.0.1:{port} 上已经有程序在监听，面板没有启动。\n"
              f"先关掉占着它的程序；或者不带 --port 启动，面板会在 "
              f"{PANEL_PORTS.start}–{PANEL_PORTS.stop - 1} 里挑一个空闲的。")
        return 1

    app.config["DB"] = args.db
    notice_center.request_open()  # 单独打开面板也算新开窗口：第一页弹公告卡片（同从托盘打开）
    url = f"http://127.0.0.1:{port}/"
    print(f"面板地址: {url}   数据库: {args.db.resolve()}")
    print("在终端按 Ctrl+C 关闭面板。\n")
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, [url]).start()
    try:
        app.run(host="127.0.0.1", port=port, debug=False)
    except SystemExit as exc:  # 探测完到真正绑定之间端口刚被抢走：Werkzeug 把 OSError 转成了 SystemExit(1)
        if exc.code != 1 or not isinstance(exc.__context__, OSError):
            raise
        print(f"端口 {port} 绑定失败：{exc.__context__}\n可能是刚被别的程序抢走了，重新运行面板会再挑一个空闲端口。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
