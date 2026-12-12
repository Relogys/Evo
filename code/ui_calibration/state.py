"""保存当前截图尺寸和首次校准引导的状态。"""

import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from threading import RLock

import paths

from .health import FAILURE_THRESHOLD, CalibrationHealth
from .geometry import bars_to_content_rect, content_rect_to_bars, roi_edge_error
from .models import PAGE_FIELDS, CalibrationValidationError, packs_rule_fingerprint
from .pack_calibrate import PACK_FIELD_LABELS
from .profile_store import ProfileStore, _atomic_write
from .resolver import (PAGE_FINGERPRINTS, count_inapplicable_profiles, detect_target_aspect, is_official_aspect,
                       is_user_calibration, matches_profile_aspect, official_regions_fail)

_LOCK = RLock()
_PAGES = {"summary": "战绩总结页", "pack": "开箱页", "lobby": "大厅", "xp": "经验值页", "hud": "对局界面",
          "pack_reward": "组合包奖励页"}
PACK_REQUIRED_FIELDS = ("pack_button",)
PACK_REWARD_REQUIRED_FIELDS = ("pack_reward_title", "pack_reward_grid", "pack_reward_currency", "pack_reward_item",
                               "pack_heirloom_label")
PACK_ANY_REWARD_FIELDS = {"pack_single_anchor", "pack_reward_grid", "pack_reward_title"}
_PAGE_EVIDENCE = {
    "summary": {"placement", "kda", "damage"},
    "lobby": {"lobby_panel"},
    "xp": {"rp_shown", "combat_total", "bonus_total", "placement_total"},
    "hud": {"hud_own_legend"},
}


def page_ready(page, fields):
    """部分区域仍能辅助读数，但仅有标题或头像不能结束本页校准。"""
    return (_PAGE_EVIDENCE[page].issubset(fields) and
            (page != "hud" or any(key in fields for key in (
                "hud_kp_row", "hud_damage", "hud_rp_delta", "hud_squads_left"))))


_WIZARD_STEPS = (
    ("lobby", "第 1 步 · 进入排位大厅", "进入排位大厅，等待本机校准大厅。"),
    ("summary", "第 2 步 · 打 1 把排位赛", "结算时在总结页停留 1–2 秒，等待校准总结页与左右队友。"),
    ("xp_hud", "第 3 步 · 经验值页与对局 HUD", "在经验值页等数字稳定。回大厅后，Evo 会用本局留帧校准 HUD 并补录读数。"),
    ("pack", "第 4 步 · 前往组合包页开 1 个箱子", "在组合包选择页和奖励页各停留片刻，等待开箱区域校准。"),
)


def pack_is_ready(pack) -> bool:
    """开箱区域启用后，仍须有已验证的选择页按钮才算就绪。"""
    return pack.active and all(name in pack.field_rois for name in PACK_REQUIRED_FIELDS)


def missing_pack_reward_labels(fields, *, has_batch_label):
    """列出未验证的批量奖励字段，单包神话文字框不能代用。"""
    return [PACK_FIELD_LABELS[name] for name in PACK_REWARD_REQUIRED_FIELDS
            if name not in fields or (name == "pack_heirloom_label" and not has_batch_label)]


def _path(state_path):
    return paths.DATA_DIR / "ui_calibration" / "state.json" if state_path is None else Path(state_path)


@contextmanager
def _state_write_lock(state_path):
    """面板和采集进程共用文件锁，避免读、改、写时覆盖对方的更新。"""
    path = _path(state_path)
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_name(f"{path.name}.lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield path
            finally:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_UN)


def _size(value):
    if (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(part) is int and part > 0 for part in value)):
        return list(value)
    return None


def _clean(value):
    value = value if isinstance(value, dict) else {}
    state = {name: value.get(name) is True for name in (
        "onboarding_dismissed", "resolution_changed", "guided_calibration_active")}
    state.update({name: _size(value.get(name)) for name in ("last_screen_size", "previous_screen_size")})
    language = value.get("screen_language")
    state["screen_language"] = language if language in ("zh-CN", "zh-TW", "en") else None
    rect = value.get("screen_rect")
    state["screen_rect"] = None
    if state["last_screen_size"] and isinstance(rect, list) and len(rect) == 4:
        try:
            content_rect_to_bars(state["last_screen_size"], rect)
        except CalibrationValidationError:
            pass
        else:
            state["screen_rect"] = rect
    for name in ("last_event", "updated_at", "detected_aspect_label"):
        item = value.get(name)
        state[name] = item if isinstance(item, str) and not any(0xD800 <= ord(ch) <= 0xDFFF for ch in item) else None
    ratio = value.get("detected_aspect")
    try:
        state["detected_aspect"] = float(ratio) if type(ratio) in (int, float) and isfinite(ratio) and ratio > 0 else None
    except OverflowError:
        state["detected_aspect"] = None
    supported = value.get("official_aspect_supported")
    state["official_aspect_supported"] = supported if type(supported) is bool else None
    ignored = value.get("ignored_profile_count")
    state["ignored_profile_count"] = ignored if type(ignored) is int and ignored >= 0 else 0
    return state


def load_state(state_path=None) -> dict:
    """读取状态，文件缺失、损坏或字段类型不符时使用默认值。"""
    try:
        return _clean(json.loads(_path(state_path).read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return _clean(None)


def _save_state(state, path) -> dict:
    value = _clean(state)
    value["updated_at"] = datetime.now(timezone.utc).isoformat()
    _atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return value


def save_state(state, state_path=None) -> dict:
    """原子保存 UTF-8 状态并返回写入的内容。"""
    with _state_write_lock(state_path) as path:
        return _save_state(state, path)


def set_onboarding_dismissed(dismissed: bool, state_path=None) -> dict:
    with _state_write_lock(state_path) as path:
        state = load_state(path)
        state["onboarding_dismissed"] = dismissed
        return _save_state(state, path)


def set_guided_calibration(active: bool, state_path=None) -> dict:
    """保存向导开关，采集进程在对局外同步。"""
    with _state_write_lock(state_path) as path:
        value = load_state(path)
        if value["guided_calibration_active"] == active:
            return value
        value["guided_calibration_active"] = active
        if active:
            value["last_event"] = "已开启自动校准向导，请按步骤依次完成"
        return _save_state(value, path)


def _set_resolution(state, screen_size, has_summary, has_pack):
    size = _size(screen_size)
    if size is None:
        raise CalibrationValidationError("截图尺寸必须是两个正整数")
    old = state["last_screen_size"]
    changed = old is not None and size != old
    if changed:
        state["previous_screen_size"] = old
        state["screen_language"] = state["screen_rect"] = None
    state["last_screen_size"] = size
    both = has_summary and has_pack
    pending = state["resolution_changed"]
    state["resolution_changed"] = (changed or pending) and not both
    label = f"{size[0]}×{size[1]}"
    if changed:
        detail = "已切换到保存的校准区域" if both else "待重新校准"
        state["last_event"] = f"检测到分辨率变更为 {label}，{detail}"
    elif pending and both:
        state["last_event"] = f"{label} 的战绩总结页和开箱页校准已就绪"
    return label


def record_resolution_seen(screen_size, *, has_summary: bool, has_pack: bool, state_path=None,
                           aspect_detection=None, screen_context=None) -> dict:
    with _state_write_lock(state_path) as path:
        state = load_state(path)
        previous = state.copy()
        _set_resolution(state, screen_size, has_summary, has_pack)
        if screen_context is not None:
            language, bars = screen_context
            state.update(screen_language=language, screen_rect=list(bars_to_content_rect(screen_size, bars)))
        if aspect_detection is not None:
            ratio, label, supported, ignored = aspect_detection
            state.update(detected_aspect=ratio, detected_aspect_label=label, official_aspect_supported=supported,
                         ignored_profile_count=ignored)
        return _save_state(state, path) if state != previous else state


def record_calibrated(page_type: str, screen_size, profile_id: str, *, has_summary: bool, has_pack: bool,
                      state_path=None, detail="") -> dict:
    with _state_write_lock(state_path) as path:
        state = load_state(path)
        label = _set_resolution(state, screen_size, has_summary, has_pack)
        state["last_event"] = f"已保存 {label} {_PAGES[page_type]}校准（{profile_id}）{detail}"
        return _save_state(state, path)


def calibration_needed(store, size, aspect, *, health=None) -> bool:
    """总结页官方区域读不出当前画面时提示玩家校准。"""
    if not size:
        return False
    return official_regions_fail(health or CalibrationHealth(store.root), "summary", tuple(size), aspect)


def _ratio_source(label, unadapted, has_local, core_ready):
    if label is None:
        return "等待检测游戏比例", "idle"
    if unadapted:
        if core_ready:
            return f"非官方比例 · {label}（本机重新适配）", "adapted"
        return f"非官方比例 · {label}（待重新适配）", "pending"
    if has_local:
        return f"官方比例 · {label}（本机重新适配）", "adapted"
    return f"官方比例 · {label}（官方适配）", "official"


def build_calibration_status(store=None, state_path=None, *, screen_size=None, aspect=None) -> dict:
    """汇总可以启用的已验证区域，以及当前尺寸的引导状态。"""
    state = load_state(state_path)
    store = ProfileStore() if store is None else store
    current = tuple(screen_size or state["last_screen_size"] or ())
    effective_aspect = aspect if aspect is not None else state["detected_aspect"]
    guided = state["guided_calibration_active"]
    unadapted = not is_official_aspect(effective_aspect)
    if effective_aspect is not None:
        _, label, supported = detect_target_aspect(current, runtime_aspect=effective_aspect)
        state.update(detected_aspect=effective_aspect, detected_aspect_label=label, official_aspect_supported=supported)
        if unadapted and (aspect is not None or current != tuple(state["last_screen_size"] or ())):
            state["ignored_profile_count"] = count_inapplicable_profiles(store, current, effective_aspect)
        elif not unadapted:
            state["ignored_profile_count"] = 0
    health = CalibrationHealth(store.root)
    if current == tuple(state["last_screen_size"] or ()) and state["screen_rect"]:
        health.context = state["screen_language"], content_rect_to_bars(current, state["screen_rect"])
    official_failed = {page for page in (*_PAGE_EVIDENCE, "pack") if current and
                       official_regions_fail(health, page, current, effective_aspect)}
    sizes = {name: set() for name in _PAGES}
    local_pages = set()
    local_core = set()
    wizard_core = set()
    wizard_pack_ready = wizard_reward_ready = False
    pack_any_reward_sizes = set()
    pack_single_ready = False
    pack_reward_missing = missing_pack_reward_labels((), has_batch_label=False)
    fingerprints = {}
    verified_pages = {}
    for profile in store.list_profiles():
        page = profile.page_type
        if not profile.verified or profile.source == "official" or page not in sizes:
            continue
        if page != "pack" and not matches_profile_aspect(profile, effective_aspect):
            continue
        verified = {name for name, item in profile.fields.items() if item.verified}
        key = (page, None if page == "pack" else profile.language)
        try:
            if key not in fingerprints:
                fingerprints[key] = (packs_rule_fingerprint() if page == "pack"
                                     else PAGE_FINGERPRINTS[page](profile.language))
        except (OSError, ValueError):
            continue
        if profile.official_fingerprint.lower() == fingerprints[key] or (page == "summary"
                                                                        and not profile.official_fingerprint):
            if health.profile_failures(profile) >= FAILURE_THRESHOLD:
                continue
            matches_current = profile.resolution == current and matches_profile_aspect(profile, effective_aspect)
            if page in _PAGE_EVIDENCE and matches_current and current == tuple(state["last_screen_size"] or ()):
                language, rect = state["screen_language"], state["screen_rect"]
                if ((language and language != profile.language)
                        or (rect and roi_edge_error(profile.content_rect, rect) > 2)):
                    continue
            enabled = guided or page in official_failed or is_user_calibration(profile)
            if matches_current and enabled and not verified.isdisjoint(PAGE_FIELDS[page]):
                local_pages.add(page)
            if page in _PAGE_EVIDENCE:
                # 同一环境下手动框和自动框可以互补。不同语言的字段不拼在一起。
                group = (page, profile.resolution, profile.language, profile.content_rect)
                saved, active = verified_pages.setdefault(group, (set(), set()))
                saved.update(verified)
                if enabled:
                    active.update(verified)
                if page_ready(page, saved):
                    sizes[page].add(profile.resolution)
                    if matches_current:
                        wizard_core.add(page)
                if matches_current and page_ready(page, active):
                    local_core.add(page)
                continue
            if page != "pack" or verified.issuperset(PACK_REQUIRED_FIELDS):
                sizes[page].add(profile.resolution)
            if page == "pack" and verified.intersection(PACK_ANY_REWARD_FIELDS):
                pack_any_reward_sizes.add(profile.resolution)
            if page == "pack":
                variants = profile.metadata.get("heirloom_labels")
                has_batch_label = not isinstance(variants, dict) or "batch" in variants
                missing = missing_pack_reward_labels(verified, has_batch_label=has_batch_label)
                if matches_current:
                    wizard_pack_ready |= verified.issuperset(PACK_REQUIRED_FIELDS)
                    wizard_reward_ready |= not missing or "pack_single_anchor" in verified
                if not missing:
                    sizes["pack_reward"].add(profile.resolution)
                if profile.resolution == current:
                    pack_single_ready |= "pack_single_anchor" in verified
                    if len(missing) < len(pack_reward_missing):
                        pack_reward_missing = missing
    ready = {f"{page}_ready": current in values for page, values in sizes.items()}
    # 官方区域读得出来（官方支持的比例平时都是）就不用校准，也不提示玩家
    needed = calibration_needed(store, current, effective_aspect, health=health)
    pending = [page for page in ("summary", "pack") if not ready[f"{page}_ready"]]
    core_ready = all(ready[f"{page}_ready"] for page in _PAGE_EVIDENCE)
    prompt_pack_after_match = needed and not ready["pack_ready"] and (ready["summary_ready"] or ready["hud_ready"] or core_ready)
    pending_core_types = [page for page in _PAGE_EVIDENCE if not ready[f"{page}_ready"]]
    needs_ranked_calibration = needed and unadapted and not core_ready
    pack_any_reward_ready = ready["pack_ready"] and current in pack_any_reward_sizes
    wizard_done = ("lobby" in wizard_core, "summary" in wizard_core, {"xp", "hud"} <= wizard_core,
                   wizard_pack_ready and wizard_reward_ready)
    current_step = next((index for index, done in enumerate(wizard_done) if not done), None)
    wizard_steps = [{"key": key, "title": title, "detail": detail, "done": wizard_done[index],
                     "current": index == current_step}
                    for index, (key, title, detail) in enumerate(_WIZARD_STEPS)]
    source_label, source_tone = _ratio_source(state["detected_aspect_label"] if effective_aspect is not None else None,
                                             unadapted, bool(local_pages), _PAGE_EVIDENCE.keys() <= local_core)
    if guided:
        prompt_pack_after_match = all(wizard_done[:3]) and not wizard_done[3]
    return {**state, **ready, "current_screen_size": list(current) or None,
            "ratio_source_label": source_label, "ratio_source_tone": source_tone,
            "wizard_steps": wizard_steps, "wizard_completed": current_step is None,
            "both_ready": not pending, "all_ready": all(ready.values()), "pending_types": pending,
            "core_ready": core_ready, "pack_any_reward_ready": pack_any_reward_ready,
            "pack_single_ready": pack_single_ready, "pack_reward_missing": pack_reward_missing,
            "prompt_pack_after_match": prompt_pack_after_match,
            "needs_ranked_calibration": needs_ranked_calibration, "pending_core_types": pending_core_types,
            "full_ready": current_step is None if guided else core_ready and pack_any_reward_ready,
            **{f"{page}_sizes": [list(size) for size in sorted(sizes[page])]
               for page in sizes},
            "calibration_needed": needed,
            "should_show_onboarding": needs_ranked_calibration or (
                needed and bool(pending) and not state["onboarding_dismissed"]),
            "resolution_changed": needed and state["resolution_changed"] and bool(pending)}
