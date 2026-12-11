"""分享战绩（2026-12-11 从 panel_app.py 拆出来，代码没改）：单局、今日、概况三种卡片（SVG 图，/share/…），
和分享对话框里每种卡片的网址、大小、文件名。卡片模板在 panel/templates/share/。
"""

from datetime import date, datetime

from flask import Response, abort, render_template, request, url_for

import storage
from panel_charts import legend_bars, rank_card, rp_chart, rp_sum, stat_cards
from panel_common import LEGEND_ICONS, Routes, account_view, db, display_player_name, signed
from panel_ranges import MODES, day_start, today_matches
from panel_rows import badge_class, dash
from post_match import in_stats

routes = Routes()  # panel_app 里 routes.register(app)


SHARE_RANGES = ("30", "all")  # 分享的概况卡片照旧只有近 30 局 / 全部（用户没要求按赛季）


# ---------- 分享战绩（图片卡片）----------
# 卡片是一张 SVG 图（模板在 panel/templates/share/），字体、传奇头像、段位图标都嵌在里面，不引用别的文件；
# 页面上把它画成 2 倍大小的 PNG，复制或保存（panel/templates/_share.html）。图片只在本机生成，不上传。
# 队友只显示传奇和这一局的数据，不写名字和 ID；自己的游戏名默认显示，分享前可以勾掉（网址里 name=0）
# （2026-10-21 用户决定）

SHARE_SIZE = {"match": (720, 405), "today": (720, 405), "overview": (720, 540)}  # 卡片大小（CSS 像素，PNG 是 2 倍）
SHARE_TODAY_GAMES = 16  # 今日战绩卡片上最多列出几局的名次（更多的只写"前面还有 N 局"）
WEEKDAYS = "一二三四五六日"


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


# ---------- 分享战绩：卡片图片（SVG）。网址里 name=0 时不写游戏名 ----------

def share_name_on():
    return request.args.get("name") != "0"


@routes.route("/share/match/<int:match_id>.svg")
def share_match(match_id):
    row = storage.get_match(db(), match_id)
    if row is None:
        abort(404)
    player = display_player_name(row["player_name"]) if share_name_on() else None
    return share_svg("match", share_match_card(row, storage.teammates_of(db(), match_id), player))


@routes.route("/share/today.svg")
def share_today():
    if account_view()["all"]:
        abort(404)  # "全部账号"：几个账号的段位混在一起没有意义
    names = account_view()["names"]
    rows = storage.all_matches(db(), names)
    player = share_player(rows) if share_name_on() else None
    return share_svg("today", share_today_card(rows, storage.lobby_readings(db(), names), player))


@routes.route("/share/overview.svg")
def share_overview():
    if account_view()["all"]:
        abort(404)
    range_key = request.args.get("range") if request.args.get("range") in SHARE_RANGES else "30"
    names = account_view()["names"]
    rows = storage.all_matches(db(), names)
    player = share_player(rows) if share_name_on() else None
    return share_svg("overview", share_overview_card(rows, storage.lobby_readings(db(), names), range_key, player))
