"""赛后从少量存活截图拟合左右 HUD，核对模板和读数。"""

from itertools import islice
from statistics import mean

import numpy as np

import game_lang
from hud import KP_ROW, Hud, best_match

from .auto_calibrate import _engine, _image
from .page_calibrate import candidate_aspects, frame_geometry, no_frame, page_result
from .resolver import _official_box, official_hud_boxes

_TOP_FIELDS = {"squads_left": "hud_squads_left", "rp_delta": "hud_rp_delta", "damage": "hud_damage"}


def hud_probe_rois(size, hud, ratio, bars):
    """用已加载的规则计算采样需要的四块小区域。"""
    legends = hud.legends.cfg
    spectate, knock = hud.cfg["spectate"], hud.cfg["knocked"]
    return {name: _official_box(size, rules, spec, ratio, bars, name)["pixel_roi"]
            for name, rules, spec in (
                ("hud_own_legend", legends, {"roi": legends["search_box"]}),
                ("hud_spectate", hud.cfg, spectate),
                ("hud_knocked_border", hud.cfg, {**knock, "roi": knock["border"]}),
                ("hud_knocked_name", hud.cfg, {**knock, "roi": knock["name"]}),
            )}


def hud_kept_boxes(size, hud, language, aspect, bars, *, margin=8):
    """校准 HUD 要看的地方：各候选比例的 HUD 区域，挨得近的并成一块（左下角、右上角、顶部）。"""
    boxes = []
    for ratio in candidate_aspects(size, aspect):
        regions = [entry["pixel_roi"] for entry in official_hud_boxes(size, language, ratio, bars, hud.cfg).values()]
        regions.append(_official_box(size, hud.legends.cfg, {"roi": hud.cfg["spectate"]["player_box"]},
                                     ratio, bars, "")["pixel_roi"])
        for x, y, w, h in regions:
            boxes.append((max(0, x - margin), max(0, y - margin), min(size[0], x + w + margin),
                          min(size[1], y + h + margin)))
    merged = []
    for box in boxes:
        while True:
            near = next((other for other in merged if box[0] <= other[2] and other[0] <= box[2]
                         and box[1] <= other[3] and other[1] <= box[3]), None)
            if near is None:
                break
            merged.remove(near)
            box = min(box[0], near[0]), min(box[1], near[1]), max(box[2], near[2]), max(box[3], near[3])
        merged.append(box)
    return merged


class HudFrame:
    """对局中留着的一张截图：只留 HUD 那几块，占整张的一成左右；赛后用的时候拼回原来的大小，别处是黑的。"""

    def __init__(self, frame, boxes):
        self.shape = frame.shape
        self.parts = [(x0, y0, frame[y0:y1, x0:x1].copy()) for x0, y0, x1, y1 in boxes]

    @property
    def nbytes(self):
        return sum(piece.nbytes for _, _, piece in self.parts)

    def restore(self):
        frame = np.zeros(self.shape, dtype=np.uint8)
        for x, y, piece in self.parts:
            frame[y:y + piece.shape[0], x:x + piece.shape[1]] = piece
        return frame


def auto_calibrate_hud(frames, *, language="zh-CN", aspect=None, engine=None, bars=None):
    """只应在对局结束后调用。通过头像和右上角的独立证据才保存。"""
    if frames is None:
        return no_frame()
    frames = (frames,) if hasattr(frames, "ndim") else islice(frames, 4)  # 三张间隔采样和一张末帧
    frames = [image for frame in frames if (image := _image(frame)) is not None]
    if not frames:
        return no_frame()
    language = language or game_lang.DEFAULT
    geometry = frame_geometry(frames[0], aspect, bars)
    size, bounds, detected_bars = geometry
    frames = [frame for frame in frames if frame.shape[:2] == size[::-1]
              and frame_geometry(frame, aspect, bars)[1] == bounds]
    hud = Hud(_engine(engine), lang=language)
    names = game_lang.load("player_name.json", language)
    place, top = names["places"]["hud"], hud.cfg["top_right"]
    candidates, spectate_hits, knocked_hits = [], [], []
    spectate_frames = set()
    layouts = []
    bars = detected_bars or (0, 0, 0, 0)
    spec = hud.cfg["spectate"]
    legend_cfg = hud.legends.cfg
    for ratio in candidate_aspects(size, aspect):
        boxes = official_hud_boxes(size, language, ratio, bars, hud.cfg)
        rois = {name: entry["pixel_roi"] for name, entry in boxes.items()}
        player_roi = _official_box(size, legend_cfg, {"roi": spec["player_box"]}, ratio, bars, "")["pixel_roi"]
        layouts.append((ratio, boxes, rois))
        for i, frame in enumerate(frames):
            if hud.spectating(frame, rois):
                spectate_frames.add(i)
                scores = hud.legends.scores(frame, pixel_roi=player_roi)
                strength = scores[0][1] if hud.legends.decide(scores) is not None else -1.0
                spectate_hits.append((strength, ratio, boxes))
    seen = set()
    for ratio, boxes, rois in layouts:
        key = tuple(rois.values())
        if key in seen:
            continue
        seen.add(key)
        alive = []
        for i, frame in enumerate(frames):
            if i in spectate_frames:
                continue
            scores = hud.legends.scores(frame, pixel_roi=rois["hud_own_legend"])
            legend = hud.legends.decide(scores)
            if hud.knocked(frame, rois):
                knocked_hits.append((scores[0][1] if legend is not None else -1.0, ratio, boxes))
                continue
            if legend is None:
                continue
            snip = hud.top_snip(frame, rois)
            icons = hud._kp_icons(snip, top["kp_row"])
            cell = top["damage"]["cell"]
            damage, _, _ = best_match(snip.region(cell).gray(cell), hud.icon_template)
            icon_count = len(icons) + int(damage >= top["damage"]["min_similarity"])
            alive.append((frame, snip, scores[0][1], icon_count))
        if alive:
            strength = mean(score for _, _, score, _ in alive)
            candidates.append(((len(alive), strength, sum(row[3] for row in alive)), ratio, boxes, rois, alive))
    for _, ratio, boxes, rois, alive in sorted(candidates, key=lambda candidate: candidate[0], reverse=True):
        verified = {"hud_own_legend"}
        for frame, snip, _, _ in alive:
            values, _, _ = hud.read_top(snip)
            verified.update(field for name, field in _TOP_FIELDS.items() if values.get(name) is not None)
            if any(values.get(name) is not None for name in KP_ROW):
                verified.add("hud_kp_row")
            if "hud_own_name" not in verified:
                own = hud.own_name_snip(frame, place["roi"], place.get("anchor"), rois)
                if hud.read_name(own):
                    verified.add("hud_own_name")
            for i, legend in enumerate(hud.mate_legends(frame, rois)):
                if legend is None:
                    continue
                verified.add(f"hud_mate{i + 1}_face")
                name = hud.mate_name_snip(frame, i, rois)
                if hud.read_name(name, hud.cfg["teammates"]["name_left"]):
                    verified.add(f"hud_mate{i + 1}_name")
        if verified.intersection((*_TOP_FIELDS.values(), "hud_kp_row")):
            verified.add("hud_top_right")
            return page_result("hud", language, geometry, ratio, boxes, verified, ok=True, derived=boxes.keys())
    ratio = candidates[0][1] if candidates else (aspect or size[0] / size[1])
    if not candidates:
        if spectate_hits:
            _, ratio, boxes = max(spectate_hits, key=lambda hit: hit[0])
            return page_result("hud", language, geometry, ratio, boxes, {"hud_spectate"}, warnings=[
                "检测到观战画面（左下角上移约 65 像素、右上角下移），无法用于校准存活 HUD，请换一张自己存活时的对局截图"])
        if knocked_hits:
            _, ratio, boxes = max(knocked_hits, key=lambda hit: hit[0])
            return page_result("hud", language, geometry, ratio, boxes, set(), warnings=[
                "检测到倒地画面（左下角已变红），请换一张自己存活未倒地时的对局截图"])
    boxes = official_hud_boxes(size, language, ratio, bars, hud.cfg)
    verified = {"hud_own_legend"} if candidates else set()
    return page_result("hud", language, geometry, ratio, boxes, verified,
                       warnings=["未同时核实存活头像和右上角读数"])
