"""数据页"我的"和"全体玩家"（/stats、/stats/<part>；2026-12-11 从 panel_app.py 拆出来，代码没改），
和总览页、数据页共用的六维图卡片（/radar）。统计和表格本身在 panel_charts.py。
"""

from flask import abort, jsonify, redirect, render_template, request, url_for

import global_stats
import modes
import radar
import seasons
import storage
from panel_charts import (MIN_COMBO_GAMES, MIN_CURVE_GAMES, MIN_MATE_GAMES, PLACE_BUCKETS, combo_table, curve_chart,
                          group_numbers, latest_rank, legend_table, teammate_table, weapon_table)
from panel_common import LEGEND_ICONS, Routes, account_view, db
from panel_ranges import (MODES, MODE_TITLES, choose_mode, choose_range, mode_scope, picked_dates_redirect, range_label,
                          range_pick, range_scope, range_season, range_titles, ranges_shown)
from post_match import in_stats

routes = Routes()  # panel_app 里 routes.register(app)


# ---------- 六维图（radar.py，2026-10-28 用户决定；总览页、数据页"我的"）----------

def radar_card(rows, in_range, lobby):
    """六维图卡片：和同分段的玩家比，分段按最近一次读到的段位。"全部账号"时不画（几个账号的段位混在一起）。"""
    if account_view()["all"]:
        return {"state": "accounts"}
    rank = latest_rank(rows, lobby)
    return radar.card(in_range, rank[0] if rank else None)


@routes.route("/radar")
def radar_fragment():
    """只有六维图那张卡片：页面在后台下载好全体玩家的数据后，用它换掉旧的卡片。size：small（总览页）/ big（数据页）。"""
    size = "small" if request.args.get("size") == "small" else "big"
    range_key = choose_range(request.args)
    names = account_view()["names"]
    in_range, rank_rows, rank_lobby = range_scope(storage.all_matches(db(), names), storage.lobby_readings(db(), names),
                                                  range_key)
    return render_template("radar_fragment.html", size=size, range_label=range_label(range_key),
                           radar=radar_card(rank_rows, in_range, rank_lobby))


PEEK_ROWS = 5  # 数据页（我的、全体玩家）每张卡片先列这么多行，完整的表格点卡片打开
STATS_PARTS = ("weapons", "mates", "legends", "combos")  # "我的"每张卡片的完整表格：/stats/<part>


@routes.route("/stats")
@routes.route("/stats/<part>")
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


@routes.post("/stats/everyone/refresh")
def refresh_everyone():
    """"全体玩家"右上角的刷新按钮（和页面打开时的自动下载）：现在下载一次汇总。回 {"ok", "error"}。"""
    return jsonify(global_stats.fetch())
