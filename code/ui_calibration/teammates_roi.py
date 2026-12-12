"""从本人卡片的像素框推算左右队友区域。"""

import math

import game_lang

TEAMMATE_SLOTS = ("left", "right")
CARD_FIELDS = {"name": "player_name", "kda": "kda", "damage": "damage", "survival_time": "survival_time",
               "revives": "revives", "respawns": "respawns"}
_SLOT_FIELDS = (*CARD_FIELDS, "id")
TEAMMATE_FIELD_NAMES = tuple(f"teammate_{slot}_{field}" for slot in TEAMMATE_SLOTS for field in _SLOT_FIELDS)


def teammate_field_label(name, cfg):
    _, slot, field = name.split("_", 2)
    label = {"name": "名字", "id": "ID"}.get(field) or cfg["fields"][field]["label"]
    return f"{'左' if slot == 'left' else '右'}队友 · {label}"


def _valid_box(roi):
    return (isinstance(roi, (tuple, list)) and len(roi) == 4
            and all(isinstance(value, (int, float)) and math.isfinite(value) for value in roi)
            and min(roi[2:]) > 0)


def _clip(roi, bounds):
    x, y, w, h = roi
    left, top, cw, ch = bounds
    x0, y0 = max(left, round(x)), max(top, round(y))
    x1, y1 = min(left + cw, round(x + w)), min(top + ch, round(y + h))
    if x1 > x0 and y1 > y0:
        return x0, y0, x1 - x0, y1 - y0


def derive_teammate_rois(field_rois: dict, image_size, cfg: dict | None = None,
                         content_rect=None) -> dict[str, tuple[int, int, int, int]]:
    """平移已校准的本人框，按卡片尺度定位 ID，优先使用队友的显式框。"""
    cfg = game_lang.load("summary.json") if cfg is None else cfg
    width, height = image_size
    bounds = content_rect or (0, 0, width, height)
    _, _, cw, ch = bounds
    fields = {name: roi for name, roi in field_rois.items() if _valid_box(roi)}
    official = cfg["fields"]
    base_w, base_h = cfg["base_resolution"]
    pid_x, pid_y, pid_w, pid_h = cfg["teammates"]["player_id"]["roi"]
    kda, respawns = fields.get("kda"), fields.get("respawns")
    sx = kda[2] / official["kda"]["roi"][2] if kda else cw / base_w
    resp_y = official["respawns"]["roi"][1]
    sy = ch / base_h
    if kda and respawns and respawns[1] > kda[1]:
        sy = (respawns[1] - kda[1]) / (resp_y - official["kda"]["roi"][1])
    # 部分校准配置只有几行数字，仍可用同列的任一行估算 ID 的位置。
    row = next((name for name in ("respawns", "kda", "damage", "survival_time", "revives") if name in fields), None)
    id_dx = pid_x - official["kda"]["roi"][0]
    id_w, id_h = max(pid_w, 340), max(pid_h, 54)
    result = {}
    for slot in TEAMMATE_SLOTS:
        dx = round(cfg["teammates"]["offsets"][slot] * sx)
        prefix = f"teammate_{slot}_"
        candidates = {}
        for name, own in CARD_FIELDS.items():
            if own in fields:
                x, y, w, h = fields[own]
                candidates[name] = (x + dx, y, w, h)
        if row:
            x = (kda or fields[row])[0] + dx + round(id_dx * sx)
            y = fields[row][1] + round((pid_y - official[row]["roi"][1]) * sy)
            candidates["id"] = (x, y, round(id_w * sx), round(id_h * sy))
        for name in _SLOT_FIELDS:
            key = prefix + name
            roi = _clip(fields[key], bounds) if key in fields else None
            if roi is None and name in candidates:
                roi = _clip(candidates[name], bounds)
            if roi is not None:
                result[key] = roi
    return result
