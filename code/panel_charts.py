"""总览页、数据页"我的"上的统计：段位卡片、RP 走势、统计数字、传奇和名次分布、队友 / 传奇组合 / 武器 / 传奇表格。
2026-12-10 从 panel_app.py 拆出来。都是纯函数：传进对局行，回页面要的字典，不碰网页请求和数据库（分享卡片也用）。
"""

import json
import math

import game_lang
import ranks
import storage
from panel_common import LEGEND_ICONS, signed, time_text
from paths import PANEL_DIR
from post_match import COUNTED_KILLS_NOTES, in_stats


# ---------- 总览页的统计 ----------

TIER_BADGE = {"菜鸟": ("R", "rookie"), "青铜": ("B", "bronze"), "白银": ("S", "silver"), "黄金": ("G", "gold"),
              "白金": ("P", "platinum"), "钻石": ("D", "diamond"), "大师": ("M", "master"), "Apex 猎杀者": ("A", "predator")}
try:  # 段位图标的铭牌位置（python code/icons.py 生成）；没有图标的段位（菜鸟）用上面的字母方块
    RANK_PLATES = json.loads((PANEL_DIR / "static" / "ranks" / "ranks.json").read_text(encoding="utf-8"))
except (OSError, ValueError):
    RANK_PLATES = {}


CHART_W, CHART_H = 600, 200  # 走势图的坐标范围（网页上会按卡片宽度拉伸）


def rank_score(row):
    """把段位换算成一条连续的分数线（每段的起点见 config/ranks.json），用来画走势图。没有段位数据返回 None。"""
    return ranks.score(row["rank_tier"], row["rank_division"], row["rank_progress"])


def latest_rank(rows, lobby):
    """最近一次读到的段位：经验值页（每局结束后）和大厅读数里更新的那个。时间一样时以大厅为准
    （2026-10-18 用户决定：总分以大厅为准）。返回 (段位, 段, 段内进度, 时间, 来源)，都没有返回 None。"""
    row = next((r for r in reversed(rows) if rank_score(r) is not None), None)
    last = lobby[-1] if lobby else None
    if last is not None and (row is None or (last["read_at"] or "") >= (row["ended_at"] or "")):
        return last["rank_tier"], last["rank_division"], last["rank_progress"], last["read_at"], "大厅"
    if row is not None:
        return row["rank_tier"], row["rank_division"], row["rank_progress"], row["ended_at"], None
    return None


def rank_card(rows, lobby=()):
    """最近一次读到的段位（见 latest_rank）：段位名和段内的排位点数。不显示分母、进度条和"距下一段还差"
    （2026-10-17 用户决定：游戏里每段要多少分不一样，有的还没核实）。"""
    found = latest_rank(rows, lobby)
    if found is None:
        return None
    tier, division, progress, when, source = found
    letter, css = TIER_BADGE.get(tier, ("?", "unknown"))
    whole = not ranks.has_divisions(tier)  # 大师、猎杀者：只写段位名
    return {
        "badge": letter if whole else f"{letter}{len(ranks.DIVISIONS) - ranks.DIVISIONS.index(division)}",
        "icon": f"ranks/{css}.webp" if css in RANK_PLATES else None,
        "plate": RANK_PLATES.get(css),  # 段数写在徽章底部的铭牌上，和游戏里一样
        "division": None if whole else division,
        "tier_class": css,
        "name": ranks.rank_name(tier, division),
        "progress": progress,
        "as_of": time_text(when) + (f" · {source}" if source else ""),
    }


def rp_chart(rows, lobby=(), extra=None):
    """RP 走势图：每局结束后的段位换算成分数，连成折线；范围内的段位分界线画成虚线。
    最后一次大厅读数比最后一局晚、分数又不一样时，接在最后（总分以大厅为准）。有段位的局少于 2 局时返回 None。
    extra：再画一条线 (分数, 名字)，如总览页的猎杀线（predator_line.chart_line）：和段位分界线一样，快到了才画"""
    scored = [r for r in rows if rank_score(r) is not None]
    points = [rank_score(r) for r in scored]
    if len(points) < 2:
        return None
    count = len(points)
    if lobby and lobby[-1]["score"] is not None and (lobby[-1]["read_at"] or "") > (scored[-1]["ended_at"] or "") \
            and lobby[-1]["score"] != points[-1]:
        points.append(lobby[-1]["score"])
    low, high = min(points), max(points)
    bounds = sorted(ranks.boundaries() + ([extra] if extra else []))
    target = next((b for b, _ in bounds if b > points[-1]), None)  # 下一段的起点（已经是最高段时没有）
    if target is not None and target - high <= max(200, high - low):  # 快升段了：把下一段的分数线也画进来；离得远就不画，免得折线被压扁
        high = max(high, target)
    pad = max(20, (high - low) * 0.1)
    low, high = low - pad, high + pad

    def y(score):
        return CHART_H - (score - low) / (high - low) * CHART_H

    lines = [{"y": round(y(b), 1), "top": round(y(b) / CHART_H * 100, 1), "name": name}
             for b, name in bounds if low <= b <= high]
    xs = [i / (len(points) - 1) * CHART_W for i in range(len(points))]
    line = " ".join(f"{x:.1f},{y(s):.1f}" for x, s in zip(xs, points))
    return {
        "w": CHART_W,
        "h": CHART_H,
        "line": line,
        "area": f"0,{CHART_H} {line} {CHART_W},{CHART_H}",
        "lines": lines,
        "end_top": round(y(points[-1]) / CHART_H * 100, 1),
        "count": count,  # 有段位的局数（"N 局前"按局数算；接在最后的大厅读数在最后一局之后，不多算一局）
    }


def group_numbers(rows):
    """一组对局的场均数字（总览页的统计数字、数据页的表格共用）。读不到的项不算进去；一局都没有时写"—"。
    开局就退出、什么数据都没有的局不算（post_match.in_stats，2026-12-02 用户定的）。"""
    rows = [r for r in rows if in_stats(r)]
    placements = [r["placement"] for r in rows if r["placement"] is not None]
    # 击杀来自经验值页的局（没有总结页，也没读到对局中右上角），击杀是"计分次数"（可能比实际少），不算进场均击杀
    kills = [r["kills"] for r in rows if r["kills"] is not None
             and not any(n in (r["review_note"] or "") for n in COUNTED_KILLS_NOTES)]
    damages = [r["damage"] for r in rows if r["damage"] is not None]
    rps = [r["rp_delta"] for r in rows if r["rp_delta"] is not None]  # 只有排位局有

    def avg(values, fmt):
        return fmt.format(sum(values) / len(values)) if values else "—"

    def rate(hit):
        return f"{sum(1 for p in placements if hit(p)) / len(placements):.0%}" if placements else "—"

    avg_rp = round(sum(rps) / len(rps)) if rps else None
    return {
        "games": len(rows),
        "wins": sum(1 for p in placements if p == 1),
        "avg_place": avg(placements, "{:.1f}"),
        "avg_kills": avg(kills, "{:.1f}"),
        "avg_damage": avg(damages, "{:,.0f}"),
        "top5": rate(lambda p: p <= 5),
        "win_rate": rate(lambda p: p == 1),
        "avg_rp": "—" if avg_rp is None else signed(avg_rp),
        "rp_class": "none" if avg_rp is None else ("good" if avg_rp >= 0 else "bad"),
    }


def stat_cards(rows):
    n = group_numbers(rows)
    return [
        {"label": "场均名次", "value": n["avg_place"]},
        {"label": "场均击杀", "value": n["avg_kills"]},
        {"label": "场均伤害", "value": n["avg_damage"]},
        {"label": "前五率", "value": n["top5"]},
        {"label": "胜率", "value": n["win_rate"]},  # 原来用红色标出来，2026-11-19 用户要求不再标红，和别的几格一样
        {"label": "统计局数", "value": str(n["games"])},
    ]


def rp_sum(rows):
    values = [r["rp_delta"] for r in rows if r["rp_delta"] is not None]
    return {"text": signed(sum(values)), "good": sum(values) >= 0} if values else {"text": "—", "good": None}


def legend_bars(rows, top=3):
    """传奇表现：用得最多的几个传奇，每个一条横条，按名次分段上色。没有传奇数据返回 None。开局就退出的局不算（in_stats）。"""
    groups = {}
    for r in rows:
        if r["legend"] and in_stats(r):
            groups.setdefault(r["legend"], []).append(r)
    if not groups:
        return None
    ordered = sorted(groups.items(), key=lambda kv: -len(kv[1]))
    items = ordered[:top]
    rest = [r for _, rs in ordered[top:] for r in rs]
    if rest:
        items.append(("其他", rest))
    widest = max(len(rs) for _, rs in items)

    bars = []
    for name, rs in items:
        damages = [r["damage"] for r in rs if r["damage"] is not None]
        bars.append({
            "name": name,
            "icon": LEGEND_ICONS.get(name),
            "games": len(rs),
            "avg_damage": f"{sum(damages) / len(damages):,.0f}" if damages else None,
            "segments": [(css, n / widest * 100) for css, n, _ in placement_buckets(rs) if n],
            "other": name == "其他",
        })
    return bars


# 名次分段：横条的颜色、图例上写的、读出来的（"冠军 2 局，第 2–3 名 5 局……"）
PLACE_BUCKETS = (("p1", "冠军", "冠军"), ("p2", "第 2–3", "第 2–3 名"), ("p3", "第 4–10", "第 4–10 名"), ("p4", "其余", "其余"))


def placement_buckets(rows):
    """按名次分段数局数：[(颜色, 局数, 读出来的说明)]，顺序同 PLACE_BUCKETS。没读到名次的算"其余"。"""
    places = [r["placement"] for r in rows]
    counts = (sum(1 for p in places if p == 1),
              sum(1 for p in places if p is not None and 2 <= p <= 3),
              sum(1 for p in places if p is not None and 4 <= p <= 10),
              sum(1 for p in places if p is None or p > 10))
    return [(css, n, spoken) for (css, _, spoken), n in zip(PLACE_BUCKETS, counts)]


# ---------- 数据页的统计 ----------

MIN_MATE_GAMES = 2  # 常一起玩的队友：一起打过这么多局才列出（排位单排时只遇到一次的路人不列）
MATE_NAME_GAMES = 5  # 队友显示的名字：看最近这么多局里用得最多的


def teammate_table(rows, mates):
    """常一起玩的队友：每人一行，按一起打的局数从多到少。名次、RP 是自己这几局的。
    rows：要统计的局；mates：队友表的行，按对局时间从早到晚（多了不要紧，不在 rows 里的局不算）。
    认人：有 ID 按 ID（改了名也认得出）；没有 ID 的行（没有总结页的局）按名字找用过这个名字的 ID，找不到就按名字算一个人。
    显示的名字：最近 MATE_NAME_GAMES 局里用得最多的（一样多时用最近的）——改名几局后就换成新名字，识别偶尔读错一个字也不影响。"""
    games = {r["match_id"]: r for r in rows}
    id_of_name = {storage.name_key(m["name"]): m["player_id"] for m in mates if m["player_id"] and m["name"]}
    people = {}
    for m in mates:
        if m["match_id"] not in games:
            continue
        key = m["player_id"] or (m["name"] and (id_of_name.get(storage.name_key(m["name"])) or "名字 " + storage.name_key(m["name"])))
        if not key:
            continue
        person = people.setdefault(key, {"games": {}, "names": [], "player_id": None})
        person["games"][m["match_id"]] = games[m["match_id"]]  # 同一局读出两次（两张卡片读成同一个人）只算一次
        if m["name"]:
            person["names"].append(m["name"])
        person["player_id"] = m["player_id"] or person["player_id"]

    listed = []
    for key, person in people.items():
        if len(person["games"]) < MIN_MATE_GAMES:
            continue
        together = sorted(person["games"].values(), key=lambda r: (r["ended_at"] or "", r["match_id"]))
        names = {}  # 名字 → (次数, 最后一次的先后)
        for order, name in enumerate(person["names"][-MATE_NAME_GAMES:]):
            names[name] = (names.get(name, (0, 0))[0] + 1, order)
        steps, total = [], 0  # RP 走势：一局局加起来。只算读到了 RP 的排位局，读不到的跳过（不当 0）
        for r in together:
            if r["rp_delta"] is not None:
                total += r["rp_delta"]
                steps.append({"total": total, "delta": r["rp_delta"], "when": time_text(r["ended_at"])})
        listed.append({
            "key": key,
            "name": max(names, key=names.get) if names else "（没读到名字）",
            "player_id": person["player_id"],
            "last": time_text(together[-1]["ended_at"]),
            "order": together[-1]["ended_at"] or "",
            "rp_steps": steps,
            "rp_total": signed(total) if steps else "—",
            "rp_total_class": "none" if not steps else ("good" if total >= 0 else "bad"),
            **group_numbers(together),
        })
    listed.sort(key=lambda p: (p["games"], p["order"]), reverse=True)
    add_sparks(listed)
    return listed


MIN_CURVE_GAMES = 5  # 和队友的 RP 走势：一起打满这么多局排位（读到了 RP 的）才画线（2026-11-01 用户定的）
CURVE_LINES = 5  # 完整表格页的大图最多画几个人（一人一种颜色，只有 5 种：style.css 的 --series-0…4）
SPARK_W, SPARK_H = 88, 28  # 每行后面的小曲线（像素，不拉伸）
CURVE_W, CURVE_H = 600, 240  # 大图的坐标范围（网页上按卡片宽度拉伸）


def add_sparks(listed):
    """常一起玩的队友每行后面的小曲线（2026-11-01 用户要的"和每个队友的上分趋势"）：累计 RP，从 0 开始，
    一起打满 MIN_CURVE_GAMES 局排位才画（不够的只写累计，没有线）。每条线上下左右都各自占满，只看起伏
    （所有行用同一个比例时差不多都是平的）；画出 0 那条线，涨了多少写在旁边，几个人之间比高低看大图。
    slot：大图里的颜色（curve_chart 填上；不在大图里的是 None）。"""
    pad = 4  # 上下、左右留出线和终点圆点的位置
    for m in listed:
        m["spark"], m["slot"] = None, None
        if len(m["rp_steps"]) < MIN_CURVE_GAMES:
            continue
        totals = [0] + [s["total"] for s in m["rp_steps"]]
        high, span = max(totals), (max(totals) - min(totals)) or 1

        def y(v):
            return round(pad + (high - v) / span * (SPARK_H - 2 * pad), 1)

        xs = [round(pad + i / (len(totals) - 1) * (SPARK_W - 2 * pad), 1) for i in range(len(totals))]
        m["spark"] = {"w": SPARK_W, "h": SPARK_H, "zero": y(0), "end": (xs[-1], y(totals[-1])),
                      "line": " ".join(f"{x},{y(v)}" for x, v in zip(xs, totals))}


def nice_step(span, most):
    """坐标轴刻度的间隔：1、2、5、10、20、50、100……里刻度不超过 most 个的最小的那个。"""
    step = 1
    while span / step > most:
        step = step * 5 // 2 if str(step)[0] == "2" else step * 2  # 1 → 2 → 5 → 10 → 20 → 50…
    return step


def curve_slots(keys, stable):
    """大图里每个人的颜色（第几种）：跟着人走，不跟着排第几——换了范围，同一个人还是同一种颜色。
    stable：所有对局里有走势的队友（按一起打的局数排）；排在前 CURVE_LINES 的人固定用自己那一种，其余的人用剩下的。"""
    fixed = {k: i for i, k in enumerate(stable[:CURVE_LINES])}
    slots = {k: fixed[k] for k in keys if k in fixed}
    free = [i for i in range(CURVE_LINES) if i not in slots.values()]
    return [slots[k] if k in slots else free.pop(0) for k in keys]


def curve_chart(listed, rows, stable):
    """完整表格页上的大图：前 CURVE_LINES 个有走势的队友，横轴是一起打的第几局，纵轴是累计 RP（都从 0 开始）。
    灰色虚线是参照：这个范围里所有排位局的场均 RP 一直打下去的样子（线在它上面 = 和这个人一起比平时上分快）。
    rows：这个范围里的所有对局；stable：见 curve_slots。没有可画的队友返回 None。
    表里这几个人那一行的小曲线也换成同一种颜色（m["slot"]）。"""
    shown = [m for m in listed if m["spark"]][:CURVE_LINES]
    if not shown:
        return None
    n = max(len(m["rp_steps"]) for m in shown)
    values = [0] + [s["total"] for m in shown for s in m["rp_steps"]]
    low, high = min(values), max(values)
    pad = max(20, (high - low) * 0.08)
    low, high = low - pad, high + pad

    def x(i):
        return i / n * CURVE_W

    def y(v):
        return CURVE_H - (v - low) / (high - low) * CURVE_H

    def top(v):  # 网页上的位置（百分比）：刻度、圆点是 HTML，不跟着图拉伸变形
        return round(y(v) / CURVE_H * 100, 2)

    step = nice_step(high - low, 4)
    ticks = range(math.ceil(low / step) * step, math.floor(high / step) * step + 1, step)
    x_step = nice_step(n, 6)
    rps = [r["rp_delta"] for r in rows if r["rp_delta"] is not None]
    avg = sum(rps) / len(rps) if rps else None
    series = []
    for m, slot in zip(shown, curve_slots([m["key"] for m in shown], stable)):
        m["slot"] = slot
        totals = [0] + [s["total"] for s in m["rp_steps"]]
        series.append({
            "name": m["name"], "slot": slot, "games": len(m["rp_steps"]), "total": m["rp_total"],
            "total_class": m["rp_total_class"],
            "line": " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(totals)),
            "end": {"left": round(x(len(totals) - 1) / CURVE_W * 100, 2), "top": top(totals[-1])},
            # 页面上的脚本用：鼠标停在第 i 局时每个人的 [位置, 累计, 这局, 时间]
            "points": [[top(s["total"]), signed(s["total"]), signed(s["delta"]), s["when"]] for s in m["rp_steps"]],
        })
    return {
        "w": CURVE_W,
        "h": CURVE_H,
        "n": n,
        "series": series,
        "y_ticks": [{"y": round(y(v), 1), "top": top(v), "label": "0" if v == 0 else signed(v), "zero": v == 0} for v in ticks],
        "x_ticks": [{"left": round(i / n * 100, 2), "label": i} for i in range(x_step, n + 1, x_step)],
        "ref": None if avg is None else {"y1": round(y(0), 1), "y2": round(y(avg * n), 1), "avg": signed(round(avg))},
    }


MIN_COMBO_GAMES = 2  # 传奇组合：出现过这么多局才列出


def combo_table(rows, mates):
    """传奇组合（2026-10-22 用户要求）：全队用的传奇（自己 + 队友，不管谁用的哪个）每种一行，按局数从多到少，
    出现过 MIN_COMBO_GAMES 局以上才列。只算全队传奇都认出的局（队友的传奇 0.3.0 起才在对局中认）；
    同一局里有两个一样的传奇（认错了，游戏里不会这样）也不算。选取率 = 这个组合的局数 ÷ 全队传奇都认出的局数。
    返回 (列表, 全队传奇都认出的局)。"""
    mate_legends = {}
    for m in mates:
        mate_legends.setdefault(m["match_id"], []).append(m["legend"])
    known, groups = [], {}
    for r in rows:
        squad = [r["legend"], *mate_legends.get(r["match_id"], [])]
        if len(squad) < 2 or not all(squad) or len(set(squad)) < len(squad):
            continue
        known.append(r)
        groups.setdefault(tuple(sorted(squad)), []).append(r)
    table = []
    for combo, rs in groups.items():
        if len(rs) < MIN_COMBO_GAMES:
            continue
        places = [r["placement"] for r in rs if r["placement"] is not None]
        table.append({
            "legends": [{"name": name, "icon": LEGEND_ICONS.get(name)} for name in combo],
            "pick_rate": f"{len(rs) / len(known):.0%}",
            "order": (-len(rs), sum(places) / len(places) if places else math.inf),  # 局数多的在前，一样多时场均名次好的在前
            **group_numbers(rs),
        })
    table.sort(key=lambda c: c["order"])
    return table, known


WEAPONS = game_lang.load("weapons.json")  # 武器名单、"只算第一次拿到武器多少秒以后"（见 weapons.py）


def duration_text(seconds):
    """拿在手上的时间：如"2 小时 5 分"、"12 分 30 秒"、"40 秒"。"""
    s = int(round(seconds))
    if s >= 3600:
        return f"{s // 3600} 小时 {s % 3600 // 60} 分"
    if s >= 60:
        return f"{s // 60} 分 {s % 60} 秒"
    return f"{s} 秒"


def weapon_table(rows, holds):
    """最常用武器（2026-10-24 用户决定）：每把武器拿在手上多久，按时间从多到少；局数 = 拿过它的局。
    只算每一局第一次拿到武器 count_after_seconds 秒以后的（不算落地后随手捡的；页面上不写这条规则，用户决定）。
    rows：要统计的局；holds：weapon_holds 表的行（多了不要紧）。返回 (列表, 合计)；这个范围里没记下武器返回 ([], None)。"""
    seconds, played = storage.weapon_totals(holds, WEAPONS["count_after_seconds"], {r["match_id"] for r in rows})
    total = sum(seconds.values())
    if not total:
        return [], None
    top = max(seconds.values())
    table = [{
        "name": WEAPONS["weapons"].get(key, {}).get("zh", key),
        "time": duration_text(s),
        "share": "<1%" if s / total < 0.005 else f"{s / total:.0%}",
        "bar": round(s / top * 100, 1),  # 横条长短：和拿得最久的那把比
        "games": len(played[key]),
    } for key, s in sorted(seconds.items(), key=lambda kv: -kv[1])]
    return table, {"time": duration_text(total), "games": len(set().union(*played.values()))}


def legend_table(rows):
    """传奇表现（详细版）：用过的每个传奇一行，按局数从多到少；名次分布的横条按这个传奇自己的局数算比例。
    返回 (列表, 没认出传奇的局数)。"""
    groups = {}
    for r in rows:
        if r["legend"]:
            groups.setdefault(r["legend"], []).append(r)
    table = []
    for name, rs in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        buckets = placement_buckets(rs)
        table.append({
            "name": name,
            "icon": LEGEND_ICONS.get(name),
            "segments": [(css, n / len(rs) * 100) for css, n, _ in buckets if n],
            "spread": "，".join(f"{label} {n} 局" for _, n, label in buckets if n),  # 横条的文字说明（读屏软件、悬停）
            **group_numbers(rs),
        })
    return table, sum(1 for r in rows if not r["legend"])
