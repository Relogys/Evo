"""用大厅标题、段位读数及玩家名核对可用的截图区域。"""

import game_lang
import ranks
from lobby import LobbyReader, roman
from hud import Snip, read_name
from screens import ScreenDetector, screen_of

from .anchors import window
from .auto_calibrate import _engine, _image
from .page_calibrate import frame_geometry, no_frame, page_result, screen_candidates
from .resolver import official_lobby_boxes, unmap_box


def _emblem(reader, frame, spec, roi, expected=None):
    return next((value for text, score in reader._lines(frame, spec, roi)
                 if score >= spec["min_score"] and (value := roman(text))
                 and (expected is None or value == expected)), None)


def _move(entry, roi):
    return {**entry, "pixel_roi": roi, "base_roi": unmap_box(roi, entry["base_transform"])}


def _shifted_emblem(reader, frame, entry, panel, expected):
    left, top, width, height = entry["pixel_roi"]
    _, y, _, panel_height = panel["pixel_roi"]
    step = max(1, height // 2)
    for row in sorted(range(y, y + panel_height - height + 1, step), key=lambda row: abs(row - top)):
        roi = window((left, row, width, height), frame.shape[1::-1], width * 0.1, 0)
        if _emblem(reader, frame, reader.cfg["emblem"], roi, expected):
            return _move(entry, roi)
    return None


def _name_candidate(reader, frame, entry):
    cfg = reader.cfg
    spots = tuple(zip(reader._spots(cfg["name"]), (entry, *entry["alternates"])))
    for offsets in ((0,), (-1, 1)):
        for spec, candidate in spots:
            x, y, w, h = candidate["pixel_roi"]
            for offset in offsets:
                roi = window((x + offset * round(w * 0.045), y, w, h), frame.shape[1::-1],
                             0, h * 0.15 if offset else 0)
                snip = Snip(frame, spec["roi"], cfg["base_resolution"], spec.get("anchor"), pixel_roi=roi)
                # 此处有意为之 自动拟合用官方候选框探测宽高比 仍需保留 left 边界校验
                snip.custom_roi = False
                if read_name(reader.engine, snip, spec["left"], spec["min_score"]):
                    return _move(candidate, roi)
    return None


def auto_calibrate_lobby(frame, *, language="zh-CN", aspect=None, engine=None, bars=None, require_template=False):
    """验证一张大厅截图并返回建议保存的区域。"""
    frame = _image(frame)
    if frame is None:
        return no_frame()
    language = language or game_lang.DEFAULT
    geometry = frame_geometry(frame, aspect, bars)
    size, _, detected_bars = geometry
    engine = _engine(engine)
    detector = ScreenDetector(engine, lang=language)
    cfg = game_lang.load("lobby.json", language)
    reader = LobbyReader(engine, cfg)
    names = [name for name in detector.cfg["screens"] if screen_of(detector.cfg, name) == "lobby"]
    best = None
    derived_result = None
    for ratio, variant, boxes in screen_candidates(
            frame, detector, geometry, aspect, names,
            lambda ratio, bars, name: official_lobby_boxes(size, language, ratio, bars, cfg, screen=name),
            require_template=require_template):
        verified = {"lobby_screen"}
        derived = set()
        entry = boxes["lobby_emblem"]
        for spec, candidate in zip(reader._spots(cfg["emblem"]), (entry, *entry["alternates"])):
            if _emblem(reader, frame, spec, candidate["pixel_roi"]):
                boxes["lobby_emblem"] = candidate
                verified.add("lobby_emblem")
                break
        rois = {name: entry["pixel_roi"] for name, entry in boxes.items()}
        reading = reader.read(frame, rois)
        divided = reading["tier"] is not None and ranks.has_divisions(reading["tier"])
        if divided and "lobby_emblem" not in verified:
            shifted = _shifted_emblem(reader, frame, entry, boxes["lobby_panel"], reading["text_division"])
            if shifted is not None:
                boxes["lobby_emblem"] = shifted
                rois["lobby_emblem"] = shifted["pixel_roi"]
                reading = reader.read(frame, rois)
                verified.add("lobby_emblem")
        capacity = ranks.division_size(reading["tier"], reading["division"]) if divided else None
        if (reading["score"] is not None
                and (not divided or (capacity is not None and 0 <= reading["progress"] <= capacity))):
            verified.add("lobby_panel")
        if not (divided and reading["emblem"]):
            verified.discard("lobby_emblem")
        ranked = "lobby_panel" in verified
        if ranked and divided and "lobby_emblem" not in verified:
            ranked = reading["text_division"] == reading["division"] and reading["text_division"] is not None
            if ranked:
                derived.add("lobby_emblem")
        pubs = variant == "lobby_pubs" and reading["tier"] is None
        if name := _name_candidate(reader, frame, boxes["lobby_name"]):
            boxes["lobby_name"] = name
            verified.add("lobby_name")
        elif ranked:
            derived.add("lobby_name")
        if ranked or (pubs and "lobby_name" in verified):
            if not derived:
                return page_result("lobby", language, geometry, ratio, boxes, verified, ok=True)
            if derived_result is None or len(verified) > len(derived_result[2]):
                derived_result = ratio, boxes, verified, derived
        if best is None or len(verified) > len(best[2]):
            best = ratio, boxes, verified
    if derived_result:
        ratio, boxes, verified, derived = derived_result
        return page_result("lobby", language, geometry, ratio, boxes, verified, ok=True, derived=derived)
    if best is None:
        ratio = aspect or size[0] / size[1]
        best = ratio, official_lobby_boxes(size, language, ratio, detected_bars or (0, 0, 0, 0), cfg), set()
    return page_result("lobby", language, geometry, *best, warnings=["未核实大厅标题、段位或玩家名"])
