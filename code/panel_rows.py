"""把数据库里的一局整理成网页上显示的文字（2026-12-11 从 panel_app.py 拆出来，代码没改）：战绩页、总览页"最近对局"共用；
还有修正表单里能改哪几项（EDITABLE）、待确认原因对应哪几个输入框。
"""

import screenshots
import storage
from panel_common import LEGEND_ICONS, signed, time_text
from panel_ranges import MODES
from post_match import NO_SUMMARY_NOTES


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
