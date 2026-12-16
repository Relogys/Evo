"""试读多页校准的像素框，沿用采集时的识别和交叉核对规则。"""

import re
from time import perf_counter

import game_lang

from . import validator
from .resolver import OFFICIAL_PAGE_BOXES


def field_result(name, label, roi, value=None, *, applicable=True, derived=False, ms=0):
    output = validator._output(name, label, roi, [], ms)
    output.update(applicable=applicable, derived=derived)
    result = validator._with_status(output, value, "匹配" if value is True else "—" if value is None else value,
                                    "ok" if value is not None else "not_found")
    if derived:
        result["status_text"] = "按位置推导"
    return result


def _lobby(engine, frame, language, rois, requested):
    from hud import Snip, read_name
    from lobby import LobbyReader
    from ranks import division_size, has_divisions, rank_name
    from screens import ScreenDetector, screen_of

    from .lobby_calibrate import _emblem

    cfg = game_lang.load("lobby.json", language)
    reader = LobbyReader(engine, cfg)
    values, optional = {}, set()
    if "lobby_screen" in requested:
        detector = ScreenDetector(engine, lang=language, roi_overrides=rois)
        if any(detector.looks_like(frame, name) and detector.has_keywords(frame, name)
               for name in detector.cfg["screens"] if screen_of(detector.cfg, name) == "lobby"):
            values["lobby_screen"] = True
    if requested.intersection(("lobby_panel", "lobby_emblem")):
        reading = reader.read(frame, rois)
        tier, division, progress = (reading[key] for key in ("tier", "division", "progress"))
        divided = tier is not None and has_divisions(tier)
        limit = division_size(tier, division) if divided else None
        if reading["score"] is not None and (not divided or (limit is not None and 0 <= progress <= limit)):
            values["lobby_panel"] = f"{rank_name(tier, division)} · {progress} RP"
            optional.add("lobby_name")
            if reading["text_division"] is not None and reading["text_division"] == division:
                optional.add("lobby_emblem")
        values["lobby_emblem"] = _emblem(reader, frame, cfg["emblem"], rois["lobby_emblem"])
        if not divided:
            optional.add("lobby_emblem")
    if "lobby_name" in requested:
        for spec in reader._spots(cfg["name"]):
            snip = Snip(frame, spec["roi"], cfg["base_resolution"], spec.get("anchor"), pixel_roi=rois["lobby_name"])
            if value := read_name(engine, snip, spec["left"], spec["min_score"]):
                values["lobby_name"] = value
                break
    return values, optional, []


def _xp(engine, frame, language, rois, requested):
    from screens import ScreenDetector
    from xp_page import read_rp, read_xp

    cfg = game_lang.load("xp.json", language)
    values, optional, problems = {}, set(), []
    if "xp_screen" in requested:
        detector = ScreenDetector(engine, lang=language, roi_overrides=rois)
        if detector.looks_like(frame, "xp") and detector.has_keywords(frame, "xp"):
            values["xp_screen"] = True
    if requested - {"xp_screen"}:
        rp, known = read_rp(engine, frame, cfg, field_rois=rois)
        reading, issues = read_xp(engine, frame, cfg, known=known, field_rois=rois)
        for name in ("rp_shown", "kills", "assists", "placement"):
            values[name] = reading[name]
        for name in ("combat_total", "bonus_total", "placement_total", "entry_fee"):
            match = re.match(cfg["patterns"]["points"], reading["raw"][name])
            values[name] = int(match[1]) if match else None
        if reading["rank_tier"] is not None:
            values["next_rank"] = reading["raw"]["next_rank"]
            values["progress"] = reading["rank_progress"]
        if not (reading["raw"]["next_rank"] or reading["raw"]["progress"]):
            optional.update(("progress", "next_rank"))
        if len(requested) > 1:
            if rp is None:
                problems.append("顶部排位分与三个合计未读全或不一致")
            if issues and rp is not None:
                problems.append("经验值页的名次或定级分未通过核对")
    return values, optional, problems


def _hud(engine, frame, language, rois, requested):
    from hud import KP_ROW, Hud

    hud = Hud(engine, lang=language)
    values, optional = {}, {"hud_knocked_border", "hud_knocked_name", "hud_spectate"}
    spectate, knocked = hud.spectating(frame, rois), hud.knocked(frame, rois)
    if spectate:
        values["hud_spectate"] = True
    if knocked:
        values.update(hud_knocked_border=True, hud_knocked_name=True)
    if spectate or knocked:
        return values, optional, ["请用存活时的截图核对对局识别框"]

    values["hud_own_legend"] = True if hud.own_legend(frame, field_rois=rois) is not None else None
    if "hud_own_name" in requested:
        name = game_lang.load("player_name.json", language)["places"]["hud"]
        values["hud_own_name"] = hud.read_name(hud.own_name_snip(frame, name["roi"], name.get("anchor"), rois))
    mate_fields = {name for name in requested if name.startswith("hud_mate")}
    if mate_fields:
        for i, legend in enumerate(hud.mate_legends(frame, rois)):
            face, name = f"hud_mate{i + 1}_face", f"hud_mate{i + 1}_name"
            if legend is None:
                optional.update((face, name))
                continue
            values[face] = True
            if name in requested:
                values[name] = hud.read_name(hud.mate_name_snip(frame, i, rois), hud.cfg["teammates"]["name_left"])
    top_names = {"hud_top_right", "hud_kp_row", "hud_squads_left", "hud_damage", "hud_rp_delta"}
    if requested & top_names:
        snip = hud.top_snip(frame, {key: roi for key, roi in rois.items()
                                   if key in requested or key == "hud_top_right"})
        numbers, _, visible = hud.read_top(snip)
        for name in ("squads_left", "damage", "rp_delta"):
            field = f"hud_{name}"
            values[field] = numbers.get(name)
            if name not in visible:
                optional.add(field)
        if any(numbers.get(name) is not None and name in visible for name in KP_ROW):
            values["hud_kp_row"] = " / ".join(str(numbers[name]) if numbers.get(name) is not None else "—"
                                              for name in KP_ROW)
        elif not set(KP_ROW).intersection(visible):
            optional.add("hud_kp_row")
        if "hud_top_right" in requested:
            # 单独核对整块区域，避免子字段读数掩盖整块被移错的位置。
            if requested.intersection(top_names - {"hud_top_right"}):
                root = hud.top_snip(frame, {"hud_top_right": rois["hud_top_right"]})
                numbers, _, _ = hud.read_top(root)
            if any(value is not None for value in numbers.values()):
                values["hud_top_right"] = True
    return values, optional, []


def read_page_fields(page, engine, frame, language, aspect, bars, field_rois):
    """在指定区域回读，可选区域只在截图包含对应内容时要求通过。"""
    begin = perf_counter()
    size = frame.shape[1::-1]
    boxes = OFFICIAL_PAGE_BOXES[page](size, language, aspect or size[0] / size[1], bars or (0, 0, 0, 0))
    rois = {name: entry["pixel_roi"] for name, entry in boxes.items()}
    rois.update({name: tuple(map(round, roi)) for name, roi in field_rois.items()})
    values, optional, problems = {"lobby": _lobby, "xp": _xp, "hud": _hud}[page](
        engine, frame, language, rois, set(field_rois))
    elapsed = (perf_counter() - begin) * 1000
    fields = {name: field_result(name, boxes[name]["label"], rois[name], values.get(name),
                                 applicable=name not in optional, ms=elapsed / len(field_rois))
              for name in field_rois}
    missing = [name for name in fields if name in optional and values.get(name) is None]
    passed = sum(field["status"] == "ok" for field in fields.values())
    return {"fields": fields, "problems": problems, "allowed_missing": missing, "total_count": len(fields),
            "ok": passed > 0 and passed + len(missing) == len(fields) and not problems}
