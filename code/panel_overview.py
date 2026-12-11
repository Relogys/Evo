"""总览页（/；2026-12-11 从 panel_app.py 拆出来，代码没改）：段位、RP 走势、今天、最近对局、"关注我"，
和页面上几块自己刷新的卡片：Apex 开在哪块屏上、今日 RP、地图轮换、猎杀线。
"""

from datetime import datetime

from flask import jsonify, render_template, request

import game_window
import map_rotation
import paths
import predator_line
import ranks
import seasons
import storage
from panel_charts import latest_rank, legend_bars, rank_card, rank_score, rp_chart, rp_sum, stat_cards
from panel_common import Routes, account_view, db, time_text
from panel_ranges import (RANGES, choose_range, custom_dates, day_start, picked_dates_redirect, range_ended, range_pick,
                          range_scope, range_season, range_titles, ranges_shown, today_matches)
from panel_rows import view
from panel_share import SHARE_RANGES, share_options, share_player
from panel_stats import radar_card
from post_match import in_stats

routes = Routes()  # panel_app 里 routes.register(app)


# 总览页"关注我"（2026-10-22 用户要求）：开发者的 B 站、小黑盒主页（不带分享追踪参数的正式地址）。
# 和"意见反馈"一样交给系统浏览器打开，Evo 自己不联网；图标在 panel/static/brands/（单色，颜色跟随文字）
FOLLOW_LINKS = (
    {"name": "哔哩哔哩", "url": "https://space.bilibili.com/26649278", "icon": "brands/bilibili.svg"},
    {"name": "小黑盒", "url": "https://www.xiaoheihe.cn/app/user/profile/765d6910c805", "icon": "brands/xiaoheihe.svg"},
    {"name": "Evo 官网", "url": "https://evotracker.cn/", "icon": "brands/evo.svg"},  # 2026-10-28 用户要求加
    {"name": "Oopz 频道", "url": "https://oopz.cn/i/iBXsvV", "icon": "brands/oopz.svg"},  # 2026-11-21 用户要求加：Evo 的 Oopz（开黑语音）频道邀请链接
)


# ---------- 总览页的统计 ----------


def today_summary(rows, account):
    """总览页和刷新接口共用的今日统计，含当前账号和分享提示需要的待确认局数。"""
    current = account["current"]
    return {"records": len(rows), "games": sum(1 for r in rows if in_stats(r)), "rp": rp_sum(rows),
            "review": sum(1 for r in rows if r["needs_review"]),
            "account": "all" if account["all"] else (current["id"] if current else None)}


# ---------- 页面 ----------


@routes.route("/")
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


@routes.get("/game/screen")
def game_screen():
    """Apex 的窗口在不在主显示器上、有没有铺满（game_window.py，只问 Windows 窗口在哪块显示器上、多大）：
    总览页看得见时每 10 秒问一次，开在副屏上、开成窗口模式时显示提示条，改好了就收起。"""
    return jsonify(game_window.panel_view())


@routes.get("/overview/today")
def overview_today():
    account = account_view()
    since = f"{day_start(datetime.now()):%Y-%m-%d %H:%M:%S}"
    rows, _ = storage.query_matches(db(), names=account["names"], between=(since, None), limit=-1)
    return jsonify(today_summary(rows, account)), {"Cache-Control": "no-store"}


@routes.post("/maps/refresh")
def refresh_maps():
    """总览页的地图轮换（map_rotation.py）：页面打开时没有、过了点，和倒计时到点时，下载一次。
    回 {"ok", "error", "html": 重新画好的地图卡片}（下载不成时也画：用存着的，过了点的那格写"正在更新"）。"""
    result = map_rotation.fetch()
    maps = map_rotation.view(map_rotation.cached())
    html = render_template("_maps.html", maps=maps, error=None if result["ok"] else result["error"])
    return jsonify({**result, "html": html})


@routes.post("/predator/refresh")
def refresh_predator():
    """总览页的猎杀线（predator_line.py）：页面打开时没下载过、离上次超过 30 分钟时下载一次。
    回 {"ok", "error", "html": 重新画好的猎杀线卡片}（下载不成时也画：用存着的，下面写原因）。"""
    result = predator_line.fetch()
    names = account_view()["names"]
    _tier, rank = predator_inputs(storage.all_matches(db(), names), storage.lobby_readings(db(), names))
    html = render_template("_predator.html", predator=predator_line.view(predator_line.cached(), rank),
                           error=None if result["ok"] else result["error"])
    return jsonify({**result, "html": html})
