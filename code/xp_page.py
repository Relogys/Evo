"""识别经验值页（RP 明细）：本局 RP 变化、名次、计分的击杀/助攻次数、本局结束后的段位和段内进度。

RP 的算法：战斗合计 + 奖励合计 + 定级合计（定级合计已减去参赛花费）。
核对：三个合计之和应等于顶部的大数字；定级合计应等于定级分 + 参赛花费。对不上就标记"待确认"
（多半是动画还没播完：合计、参赛花费那几行会晚一点出现，顶部数字也在跳）。

注意：这里的击杀/助攻是"计入排位点数"的次数。同一名玩家被击杀两次只算一次，所以可能比总结页少，
不能拿来覆盖总结页的数据，只在没有总结页的局（第 2 名、冠军）里使用。

用法：python code/xp_page.py 截图1.png [截图2.png ...]
"""

import argparse
import re
from pathlib import Path

import cv2
import numpy as np

import game_lang
import ranks
from layout import cut
from ocr import SMALL_CROP_PARAMS, create_engine, crop, load_config, load_image, normalize_hdr_frame, read_lines

CONFIG_NAME = "xp.json"
_ENTRY_FEE_MIN = -150  # 合法排位入场费下限 覆盖高段位与动态浮动对局
ROMAN = {
    "Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III", "Ⅳ": "IV", "Ⅴ": "V",
    "1": "I", "l": "I", "|": "I", "!": "I", "！": "I", "i": "I", "v": "V",
}


def normalize(text):
    return text.replace("−", "-").replace("：", ":").strip()


def read_text(engine, img, spec, cfg, pixel_roi=None):
    """识别一个小块，返回 (文字, 置信度)。小块里有几段时取置信度最高的一段；
    配置里 join_lines 为真时（英文：次数和分数、"#9"和"10 RP"隔得远，会读成几段）从左到右拼起来，置信度取最低的。"""
    if cfg.get("join_lines"):
        result = engine(crop(img, spec["roi"], cfg, spec.get("anchor"), pixel_roi=pixel_roi))
        if not result.txts:
            return "", None
        parts = sorted(zip(result.boxes, result.txts, result.scores), key=lambda p: float(p[0][:, 0].min()))
        return normalize(" ".join(t for _, t, _ in parts)), min(s for _, _, s in parts)
    lines = read_lines(engine, img, spec["roi"], cfg, spec.get("anchor"), pixel_roi=pixel_roi)
    if not lines:
        return "", None
    text, score = max(lines, key=lambda x: x[1])
    return normalize(text), score


def numbers_snapshot(img, cfg, field_rois=None):
    """经验值页上读的那几格（cfg 的 fields，只看主区域）缩小成灰度：用来看数字停下来没有（不用识别引擎，约 1 毫秒）。"""
    parts = []
    for name, spec in cfg["fields"].items():
        anchor = spec.get("anchor")
        roi = (field_rois or {}).get(name)
        if roi is None:
            piece = cut(img, spec["roi"], cfg["base_resolution"], cfg.get("anchor") if anchor is None else anchor)
        else:
            x, y, w, h = roi
            piece = img[y:y + h, x:x + w]
        _, _, w, h = spec["roi"]
        gray = cv2.cvtColor(piece, cv2.COLOR_BGR2GRAY)
        parts.append(cv2.resize(gray, (max(1, w // 4), max(1, h // 4)), interpolation=cv2.INTER_AREA))
    return parts


def numbers_moved(a, b, cfg):
    """两张的那几格差得多不多：有一格平均差超过 still.max_diff（0–255 的灰度）就算还在动。"""
    limit = cfg["still"]["max_diff"]
    return any(float(np.mean(cv2.absdiff(x, y))) > limit for x, y in zip(a, b))


def split_count_points(digits):
    """次数和分数连在一起时（如 "18" = 1 次 8 分），找出唯一合理的拆法：分数 = 次数 × 每次的分值（1–40）。"""
    options = []
    for i in range(1, len(digits)):
        count, points = int(digits[:i]), int(digits[i:])
        if (count == 0 and points == 0) or (count > 0 and points % count == 0 and 1 <= points // count <= 40):
            options.append((count, points))
    return options[0] if len(options) == 1 else None


def current_rank(next_text, names=None):
    """由"下一段位：钻石 I"推出当前段位（钻石, II）；"下一段位：大师" → (钻石, I)；
    "下一段位：Apex 猎杀者" → (大师, None)（大师不分段）。段位名和顺序见 config/ranks.json。读不懂返回 None。
    段位名在这一行里哪儿都行，后面跟着段：第 31 赛季起写成"43 RP ▶ 黄金 IV"（还差多少分 ▶ 下一段位）。
    names：画面上的段位名 → 简体段位名（ranks.tier_names，别的语言如 "Diamond"）；不给就是简体。"""
    raw_tail = next_text.replace("：", ":").split(":")[-1]
    if remaining_rp(raw_tail) == 0:
        # 复用 remaining_rp 统一拦截升段动画 0 分中途帧 覆盖多语言单位与多零分隔符误读
        return None
    text = raw_tail.replace(" ", "")
    name = text.lower()
    tiers, divisions = ranks.TIERS, ranks.DIVISIONS
    names = names or ranks.tier_names()
    keys = {shown: shown.replace(" ", "").lower() for shown in names}  # 比较时不管空格和大小写（"Apex猎杀者"）
    found = [(name.find(keys[s]), -len(keys[s]), s) for s in names if keys[s] in name]
    if not found:
        return None
    start, _, shown = min(found)  # 最靠前的段位名；同一位置取最长的
    tier = names[shown]
    roman = "".join(ROMAN.get(c, c) for c in text[start + len(keys[shown]):])
    t = tiers.index(tier)

    def top_of_previous():  # 当前是上一个段位的最高段（不分段的段位没有段）
        if t == 0:
            return None
        prev = tiers[t - 1]
        return prev, (divisions[-1] if ranks.has_divisions(prev) else None)

    if roman == "":
        if ranks.has_divisions(tier):  # 分段的段位却没读到段数（"I"很细，常被漏掉）：不猜，留空（回大厅时用大厅的段位补）
            return None
        return top_of_previous()  # 下一段位不分段（如大师）
    if roman == "V" and ranks.has_divisions(tier):
        # 有小段位的大段不存在 V 孤立 V 由漏读细竖线 I 产生 纠偏为 IV
        roman = "IV"
    if roman not in divisions:
        return None
    d = divisions.index(roman)
    return (tier, divisions[d - 1]) if d > 0 else top_of_previous()


def remaining_rp(next_text):
    """从下一段位行左侧提取距下一段位还差的非负 RP（如 '32 RP ▶ 黄金 III' → 32）；旧写法或读不出返回 None。"""
    if not next_text:
        return None
    m = re.match(r"^\s*([0-9Oo,，]+)\s*(?:RP|排位[点點])", next_text, re.IGNORECASE)
    if not m:
        return None
    digits = m.group(1).replace("O", "0").replace("o", "0").replace(",", "").replace("，", "")
    return int(digits) if digits.isdigit() else None


def _is_dropped_digits(short_val, full_val):
    """判断 short_val 是否是 full_val 漏读至少一位数字后的严格子序列（如 78 之于 718）。"""
    if short_val < 0 or full_val < 0:
        return False
    short_s, full_s = str(short_val), str(full_val)
    if len(short_s) >= len(full_s):
        return False
    it = iter(full_s)
    return all(ch in it for ch in short_s)


def _resolve_progress(progress, rank, next_text):
    """结合当前小段跨度与下一段位剩余 RP 反推缺失进度并互校丢位误读。"""
    if rank is None:
        return None
    span = ranks.division_size(rank[0], rank[1])
    if span is not None and progress is not None and not 0 <= progress <= span:
        return None  # 旧版没有剩余 RP 可互校，仍不能把越界进度算进总分
    remaining = remaining_rp(next_text)
    if span is None or remaining is None or not (0 < remaining <= span):
        return progress
    inferred = span - remaining
    if progress is None:
        return inferred
    if progress + remaining == span:
        return progress
    # 仅在 progress 单向匹配 inferred 丢位子序列时修正 其余冲突置空避免误落库
    if _is_dropped_digits(progress, inferred) and not _is_dropped_digits(remaining, span - progress):
        return inferred
    return None


def read_field(engine, img, name, spec, cfg, pixel_roi=None):
    """读一项，返回文字（置信度不够为 ""）。这一项写了 pattern（格式）时，读到的不合格式就依次再读 also 里的
    几处（每处只写和主区域不一样的项，如第 30 赛季的位置和写法，见 xp.json），都不合格式返回 ""。"""
    for spot in [spec, *({**spec, **other} for other in spec.get("also", []))]:
        if pixel_roi is None:
            text, score = read_text(engine, img, spot, cfg)
        else:
            text, score = read_text(engine, img, spot, cfg, pixel_roi)
        if name != "next_rank":  # 数字那几行修正常见误读（英文把"0 RP"读成"O RP"）；段位名不改（"BRONZE"里有 O）
            for wrong, right in cfg.get("replace", {}).items():
                text = text.replace(wrong, right)
        text = text if score is not None and score >= spot.get("min_score", cfg["min_score"]) else ""  # 有的行单独定门槛
        if "pattern" not in spot or re.match(spot["pattern"], text):
            return text
    return ""


def _read_progress_by_layout(engine, img, spec, cfg, next_text, pixel_roi=None):
    """繁体、英文新旧界面都写 RP：先看下一段位行确定布局（旧界面写"下個排名：""NEXT RANK:"，规则里的 old_layout；
    新界面是"719 RP ▶ 白金 I"），分不出时不把旧界面的起点 0 当作进度。"""
    text = next_text.replace(" ", "")
    if re.search(spec["old_layout"], text):
        spot = {**spec, **spec["also"][0]}
    elif re.match(r"[0-9Oo,，]+RP", text, re.IGNORECASE):
        spot = spec
    else:
        return ""
    # 布局已经确定，不能在另一种布局的位置回退。
    return read_field(engine, img, "progress", {**spot, "also": []}, cfg, pixel_roi)


RP_FIELDS = ("rp_shown", "combat_total", "bonus_total", "placement_total")  # 顶部的数字和三个合计


def _tolerate_entry_fee_misread(rp_closed, placement, placement_points, placement_total, fee):
    """四格 RP 闭环且名次与定级分有效时，容忍入场费单格误读（如 -65 误读为 -85）。"""
    if not rp_closed or placement is None or placement_points is None or placement_points < 0:
        return False
    if fee is None or fee >= 0:
        return False
    inferred_fee = placement_total - placement_points
    return _ENTRY_FEE_MIN <= inferred_fee <= 0


def read_rp(engine, img, cfg, field_rois=None):
    """只读 RP 那四格（顶部的数字和三个合计，约整页的四成时间）：三个合计加起来等于顶部的数字才算读到。
    返回 (RP 或 None, 这四格读到的原文：交给 read_xp 的 known，不用再读一遍)。
    "排位分数已记录"那一声先看它：读整页、存截图要将近一秒，玩家看到数字停了常常马上就走（2026-11-04）。"""
    img = normalize_hdr_frame(img)
    raw = {name: read_field(engine, img, name, cfg["fields"][name], cfg, (field_rois or {}).get(name))
           for name in RP_FIELDS}
    parts = [re.match(cfg["patterns"]["points"], raw[name]) for name in RP_FIELDS[1:]]
    shown = re.fullmatch(r"[+-]?\d+", raw["rp_shown"])
    if shown is None or None in parts:
        return None, raw
    total = sum(int(m[1]) for m in parts)
    return (total if total == int(shown[0]) else None), raw


def read_xp(engine, img, cfg, known=None, field_rois=None):
    """识别一张经验值页。返回 (结果, 问题列表)。结果里读不出的项为 None。
    known：已经读过的几格的原文（read_rp 读的那四格），不再读一遍。"""
    img = normalize_hdr_frame(img)
    known = known or {}
    rois = field_rois or {}
    fields = cfg["fields"]
    raw = {name: known[name] if name in known else read_field(engine, img, name, spec, cfg, rois.get(name))
           for name, spec in fields.items() if name != "progress" or not spec.get("layout_from_next_rank")}
    if fields["progress"].get("layout_from_next_rank"):
        raw["progress"] = (known["progress"] if "progress" in known else
                           _read_progress_by_layout(engine, img, fields["progress"], cfg, raw["next_rank"],
                                                    rois.get("progress")))
    patterns = cfg["patterns"]
    glued = cfg.get("split_glued", True)  # 次数和分数连在一起时（"00排位点数"）去拆；英文中间隔得远，不会连在一起，不拆

    def points(name):
        m = re.match(patterns["points"], raw[name])
        return int(m[1]) if m else None

    def count_points(name):
        m = re.match(patterns["count_points"], raw[name])
        if not m:
            return None
        if m[2]:
            return int(m[1]), int(m[2])
        return split_count_points(m[1]) if glued else None

    combat, bonus, placement_total = points("combat_total"), points("bonus_total"), points("placement_total")
    fee = points("entry_fee")
    m = re.fullmatch(r"[+-]?\d+", raw["rp_shown"])
    rp_shown = int(m[0]) if m else None
    progress = points("progress")

    # 定级（名次）：通常是"第13 5排位点数"；连在一起时（如"第820"）用 定级合计 − 参赛花费 拆出定级分
    placement = placement_points = None
    m = re.match(patterns["placement_points"], raw["placement"])
    if m and m[2]:
        placement, placement_points = int(m[1]), int(m[2])
    elif m and glued and placement_total is not None and fee is not None:
        expected = str(placement_total - fee)
        if m[1].endswith(expected) and len(m[1]) > len(expected):
            placement, placement_points = int(m[1][:-len(expected)]), int(expected)
    if placement is not None and not 1 <= placement <= 20:
        placement = placement_points = None

    rp_closed = (
        rp_shown is not None
        and None not in (combat, bonus, placement_total)
        and rp_shown == combat + bonus + placement_total
    )

    problems = []
    if placement_total is None and placement_points is not None and fee is not None:
        placement_total = placement_points + fee  # 定级合计那一栏还没出现，用明细算
    elif None not in (placement_total, placement_points, fee) and placement_total != placement_points + fee:
        # 此处有意为之 四格 RP 严格闭环且反推入场费合法时 容忍入场费单格误读避免整页被拒
        if not _tolerate_entry_fee_misread(rp_closed, placement, placement_points, placement_total, fee):
            problems.append(f"定级合计 {placement_total} ≠ 定级分 {placement_points} + 参赛花费 {fee}")

    rp = None
    if None in (combat, bonus, placement_total):
        problems.append("RP：明细没读全（可能动画还没播完）")
    else:
        rp = combat + bonus + placement_total
        if rp_shown is None:
            problems.append(f"RP：顶部数字没读到，无法核对明细合计 {rp:+d}")
        elif rp_shown != rp:
            problems.append(f"RP：顶部数字 {rp_shown:+d} 与明细合计 {rp:+d} 不一致（可能动画还没播完）")
    if placement is None:
        problems.append(f"名次：没读到（OCR 原文：{raw['placement'] or '无'}）")

    rank = current_rank(raw["next_rank"], ranks.tier_names(cfg.get("language"))) if raw["next_rank"] else None
    rank_progress = _resolve_progress(progress, rank, raw["next_rank"])
    kills, assists = count_points("kills"), count_points("assists")
    result = {
        "rp_delta": rp,
        "rp_shown": rp_shown,
        "placement": placement,
        "kills": kills[0] if kills else None,
        "assists": assists[0] if assists else None,
        "rank_tier": rank[0] if rank else None,
        "rank_division": rank[1] if rank else None,
        "rank_progress": rank_progress,
        "raw": raw,
    }
    return result, problems


def show(value):
    return "-" if value is None else str(value)


def main():
    parser = argparse.ArgumentParser(description="识别经验值页截图")
    parser.add_argument("images", type=Path, nargs="+", help="经验值页截图")
    parser.add_argument("--raw", action="store_true", help="同时打印每个小块读到的原文")
    parser.add_argument("--lang", choices=game_lang.languages(), default=game_lang.DEFAULT,
                        help="游戏语言（默认简体中文 zh-CN）")
    args = parser.parse_args()

    cfg = load_config(CONFIG_NAME, args.lang)
    engine = create_engine(SMALL_CROP_PARAMS)
    for path in args.images:
        r, problems = read_xp(engine, load_image(path), cfg)
        rp = "-" if r["rp_delta"] is None else f"{r['rp_delta']:+d}"
        rank = f"{ranks.rank_name(r['rank_tier'], r['rank_division'])} {r['rank_progress']}" if r["rank_tier"] else "-"
        print(f"{path.name:36s} RP {rp:>5s}  第 {show(r['placement']):>2s} 名  "
              f"计分击杀 {show(r['kills'])}  计分助攻 {show(r['assists'])}  段位 {rank}")
        for p in problems:
            print(f"{'':36s} ⚠ {p}")
        if args.raw:
            print(f"{'':36s} {r['raw']}")


if __name__ == "__main__":
    main()
