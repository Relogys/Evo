"""总览页、数据页"我的"、战绩页共用的范围和模式（2026-12-11 从 panel_app.py 拆出来，代码没改）：
本赛季 / 上赛季 / 近 30 局 / 今天 / 全部、自选日期（range=起~止）、"今天"从早上 5 点算起，和全部 / 排位 / 匹配 / 外卡 / 其他的模式筛选。
"""

from datetime import date, datetime, timedelta

from flask import redirect, request, url_for

import modes
import seasons


MODES = modes.LABELS  # 模式的值 → 显示的名字（排位、匹配、外卡、其他；见 modes.py）


# ---- 总览页 ----
DAY_START_HOUR = 5  # "今日"从早上 5 点算起：打到凌晨的局仍算前一天
# 总览页、数据页的范围（2026-11-03 用户决定：新赛季从 0 开始算，默认本赛季，能切到上赛季；赛季见 seasons.py）。
# "今天"（2026-12-10 用户要的，看今天的发挥）和"今日"一样从早上 5 点算起，打到凌晨的局仍算前一天（DAY_START_HOUR）
RANGES = {"season": "本赛季", "last": "上赛季", "30": "近 30 局", "today": "今天", "all": "全部"}
DEFAULT_RANGE = "season"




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


def day_start(now):
    start = now.replace(hour=DAY_START_HOUR, minute=0, second=0, microsecond=0)
    return start if now >= start else start - timedelta(days=1)


def today_matches(rows):
    """今天（从早上 5 点算起）打的局。"""
    since = f"{day_start(datetime.now()):%Y-%m-%d %H:%M:%S}"
    return [r for r in rows if (r["ended_at"] or "") >= since]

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
