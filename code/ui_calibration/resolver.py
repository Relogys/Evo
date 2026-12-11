"""按截图环境和优先级解析已验证的识别区域。"""

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

import game_aspect
import game_lang
import layout

from .geometry import bars_to_content_rect, clamp_pixel_roi, image_to_normalized, normalized_to_image, roi_edge_error
from .models import (PAGE_FIELDS, SUMMARY_FIELDS, CalibrationValidationError,
                     FieldCalibration, compute_config_fingerprint, packs_rule_fingerprint)
from .profile_store import ProfileStore
from .teammates_roi import derive_teammate_rois, teammate_field_label

_SOURCE_PRIORITY = {"manual": 3, "assisted": 2, "auto": 1}
FAILURE_THRESHOLD = 3


def is_official_aspect(aspect: float | None) -> bool:
    """沿用画面换算的容差和超宽屏范围。"""
    return (aspect is None or any(abs(aspect - ratio) < layout.SAME_ASPECT for ratio in game_aspect.ASPECTS.values())
            or game_aspect.WIDE[1] <= aspect <= game_aspect.WIDE[2])


def is_user_calibration(profile) -> bool:
    """区分实战自动保存与玩家主动保存的已验证区域。"""
    return (profile.source in ("manual", "assisted") or profile.metadata.get("saved_in_calibration_center") is True
            or profile.profile_id.startswith("manual-") or any(field.user_confirmed for field in profile.fields.values()))


def fullscreen_video_size():
    """只读游戏的视频设置，仅采用有效的全屏分辨率。"""
    try:
        cfg = game_aspect.read_video_config()
        if cfg and cfg.get("setting.fullscreen") == "1":
            width, height = int(cfg["setting.defaultres"]), int(cfg["setting.defaultresheight"])
            if width > 0 and height > 0:
                return width, height
    except (KeyError, ValueError):
        pass
    return None


def detect_target_aspect(resolution, *, runtime_aspect=None, video_config_size=None,
                         inspect_video_config=False) -> tuple[float, str, bool]:
    """依次采用全屏视频设置、运行期比例或截图比例。"""
    if video_config_size is None and inspect_video_config and game_aspect.choice() == game_aspect.AUTO:
        video_config_size = fullscreen_video_size()
    if video_config_size is not None:
        width, height = video_config_size
        ratio = width / height
    elif runtime_aspect is not None:
        ratio = runtime_aspect
    else:
        ratio = resolution[0] / resolution[1]
    return ratio, game_aspect.name(ratio), is_official_aspect(ratio)


def matches_profile_aspect(profile, aspect) -> bool:
    if aspect is None:
        return True
    if profile.game_aspect is None:
        return profile.page_type == "pack" or is_official_aspect(aspect)
    return abs(profile.game_aspect - aspect) < layout.SAME_ASPECT


def count_inapplicable_profiles(store, resolution, aspect) -> int:
    """统计因当前非官方比例而跳过的已验证本机配置。"""
    if is_official_aspect(aspect):
        return 0
    return sum(profile.verified and profile.source != "official" and profile.page_type != "pack"
               and profile.resolution == tuple(resolution) and not matches_profile_aspect(profile, aspect)
               for profile in store.list_profiles())


def official_summary_fingerprint(lang=None, cfg=None) -> str:
    """计算当前语言的官方总结页规则指纹。"""
    return compute_config_fingerprint(game_lang.load("summary.json", lang) if cfg is None else cfg)


def official_lobby_fingerprint(lang=None, cfg=None) -> str:
    return _fingerprint("lobby", lang, cfg, "screens", "ranks")


def official_xp_fingerprint(lang=None, cfg=None) -> str:
    return _fingerprint("xp", lang, cfg, "screens", "ranks")


def official_hud_fingerprint(lang=None, cfg=None) -> str:
    return _fingerprint("hud", lang, cfg, "legends", "player_name")


def _fingerprint(page, lang, cfg, *dependencies):
    lang = lang or (cfg or {}).get("language")
    rules = {name: game_lang.load(f"{name}.json", lang) for name in dependencies}
    rules[page] = game_lang.load(f"{page}.json", lang) if cfg is None else cfg
    return compute_config_fingerprint(rules)


PAGE_FINGERPRINTS = {"summary": official_summary_fingerprint, "lobby": official_lobby_fingerprint,
                     "xp": official_xp_fingerprint, "hud": official_hud_fingerprint}


def _pixel_box(edges, resolution):
    left, top, right, bottom = map(round, edges)
    return tuple(map(int, clamp_pixel_roi((left, top, right - left, bottom - top), resolution)))


def _official_box(resolution, rules, spec, aspect, bars, label):
    anchor = spec.get("anchor", rules.get("anchor"))
    width, height = resolution
    mapping = layout.Mapping((height, width), rules["base_resolution"], anchor, aspect, bars)
    return {"pixel_roi": _pixel_box(mapping.box(spec["roi"]), resolution), "base_roi": tuple(spec["roi"]),
            "anchor": anchor, "base_transform": base_transform(mapping), "label": spec.get("label", label)}


def _with_alternates(resolution, rules, spec, aspect, bars, label):
    box = _official_box(resolution, rules, spec, aspect, bars, label)
    box["alternates"] = [_official_box(resolution, rules, {**spec, **other}, aspect, bars, label)
                         for other in spec.get("also", ())]
    return box


def official_lobby_boxes(resolution, lang=None, aspect=None, bars=None, cfg=None, *, screen="lobby"):
    """计算大厅识别区域及赛季备选位置。"""
    cfg = game_lang.load("lobby.json", lang) if cfg is None else cfg
    screens = game_lang.load("screens.json", lang or cfg.get("language"))
    boxes = {"lobby_screen": _official_box(resolution, screens, screens["screens"][screen], aspect, bars, "大厅")}
    for key, label in (("panel", "段位和分数"), ("emblem", "段位徽章"), ("name", "玩家名")):
        boxes[f"lobby_{key}"] = _with_alternates(resolution, cfg, cfg[key], aspect, bars, label)
    return boxes


def official_xp_boxes(resolution, lang=None, aspect=None, bars=None, cfg=None):
    """保留经验值页上下两组锚点，以及不同赛季的进度条位置。"""
    cfg = game_lang.load("xp.json", lang) if cfg is None else cfg
    screens = game_lang.load("screens.json", lang or cfg.get("language"))
    return {"xp_screen": _official_box(resolution, screens, screens["screens"]["xp"], aspect, bars, "经验值页"),
            **{name: _with_alternates(resolution, cfg, spec, aspect, bars, name)
               for name, spec in cfg["fields"].items()}}


def official_hud_boxes(resolution, lang=None, aspect=None, bars=None, cfg=None):
    """按 HUD 各自贴边的配置计算头像、名字与数字区域。"""
    cfg = game_lang.load("hud.json", lang) if cfg is None else cfg
    lang = lang or cfg.get("language")
    legends = game_lang.load("legends.json", lang)
    names = game_lang.load("player_name.json", lang)
    top, mates, knock = (cfg[key] for key in ("top_right", "teammates", "knocked"))
    specs = {
        "own_legend": (legends, {"roi": legends["search_box"]}, "自己的头像"),
        "own_name": (names, names["places"]["hud"], "自己的名字"),
        "spectate": (cfg, cfg["spectate"], "观战标签"),
        "knocked_border": (cfg, {**knock, "roi": knock["border"]}, "倒地边框"),
        "knocked_name": (cfg, {**knock, "roi": knock["name"]}, "倒地名字"),
        "top_right": (cfg, {**top, "roi": top["box"]}, "右上角数据"),
        "squads_left": (cfg, {**top, **top["fields"]["squads_left"]}, "剩余小队"),
        "rp_delta": (cfg, {**top, **top["fields"]["rp_delta"]}, "排位分变化"),
        "damage": (cfg, {**top, "roi": top["damage"]["cell"]}, "伤害"),
        "kp_row": (cfg, {**top, "roi": top["kp_row"]["area"]}, "击杀与助攻"),
    }
    for index, slot in enumerate(mates["slots"], 1):
        for key, label in (("face", "头像"), ("name", "名字")):
            specs[f"mate{index}_{key}"] = (cfg, {**mates, "roi": slot[key]}, f"队友 {index} {label}")
    return {f"hud_{name}": _official_box(resolution, rules, spec, aspect, bars, label)
            for name, (rules, spec, label) in specs.items()}


OFFICIAL_PAGE_BOXES = {"lobby": official_lobby_boxes, "xp": official_xp_boxes, "hud": official_hud_boxes}


def official_pack_boxes(resolution, lang=None, aspect=None, bars=None, cfg=None):
    """返回开箱锚点和奖励发现窗口，实际边框由开箱检测器确认。"""
    from pack_ocr import load_packs_config
    from pack_rewards import GRID_SEARCH, ITEM_SEARCH

    from .pack_calibrate import PACK_FIELD_LABELS

    cfg = load_packs_config() if cfg is None else cfg
    width, height = cfg["reference"]
    button = cfg["button"]["area"]
    type_area = cfg["pack_type"]["area"]
    specs = {
        "pack_title": cfg["anchors"]["chooser"],
        "pack_reward_title": cfg["anchors"]["batch"],
        "pack_single_anchor": cfg["anchors"]["single"],
        "pack_button": (width / 2 + button[0] * height, button[1] * height,
                        width / 2 + button[2] * height, button[3] * height),
        "pack_type": (width / 2 + (button[2] / 2 + type_area[0]) * height, (button[1] + type_area[1]) * height,
                      width / 2 + (button[2] / 2 + type_area[2]) * height, (button[1] + type_area[3]) * height),
    }
    for name, (x, y, right, bottom) in {
            "pack_reward_grid": GRID_SEARCH, "pack_reward_currency": (0, 0.23, 0.5, GRID_SEARCH[3] + 0.085),
            "pack_reward_item": ITEM_SEARCH, "pack_heirloom_label": cfg["heirloom"]["batch_label_roi"]}.items():
        specs[name] = x * width, y * height, right * width, bottom * height
    boxes = {name: _official_box(resolution, {"base_resolution": cfg["reference"]},
                                 {"roi": (x, y, right - x, bottom - y)}, aspect, bars, PACK_FIELD_LABELS[name])
             for name, (x, y, right, bottom) in specs.items()}
    x, y, right, bottom = cfg["heirloom"]["single_banner_roi"]
    boxes["pack_heirloom_label"]["alternates"] = [
        _official_box(resolution, {"base_resolution": cfg["reference"]},
                      {"roi": (x * width, y * height, (right - x) * width, (bottom - y) * height)},
                      aspect, bars, "单包神话横幅")]
    return boxes


def official_summary_boxes(resolution, lang=None, aspect=None, bars=None, cfg=None, *, include_teammates=False):
    """用实际识别时的基准分辨率和锚点计算总结页的初始框。"""
    if cfg is None:
        cfg = game_lang.load("summary.json", lang)
    lang = lang or cfg.get("language")
    names = game_lang.load("player_name.json", lang)
    screens = game_lang.load("screens.json", lang)
    width, height = resolution
    boxes = {}
    for name in SUMMARY_FIELDS:
        if name == "player_name":
            rules, spec = names, names["places"]["summary"]
        elif name == "screen_summary":
            rules, spec = screens, screens["screens"]["summary"]
        else:
            rules, spec = cfg, cfg["banner"] if name == "banner" else cfg["fields"][name]
        anchor = spec.get("anchor")
        if anchor is None:
            anchor = rules.get("anchor")
        mapping = layout.Mapping((height, width), rules["base_resolution"], anchor, aspect, bars)
        boxes[name] = {"pixel_roi": _pixel_box(mapping.box(spec["roi"]), resolution),
                       "base_roi": tuple(spec["roi"]), "anchor": anchor,
                       "base_transform": base_transform(mapping),
                       "label": spec.get("label", "冠军横幅")}
    if include_teammates:
        center = boxes["kda"]
        transform = center["base_transform"]
        rois = derive_teammate_rois({name: entry["pixel_roi"] for name, entry in boxes.items()},
                                   resolution, cfg, bars_to_content_rect(resolution, bars))
        for name, roi in rois.items():
            boxes[name] = {"pixel_roi": roi, "base_roi": unmap_box(roi, transform), "anchor": center["anchor"],
                           "base_transform": transform, "label": teammate_field_label(name, cfg)}
    return boxes


def base_transform(mapping):
    """返回基准坐标映射到截图的原点和两轴比例，供面板反算。"""
    return mapping.x0 + mapping.dx * mapping.sx, mapping.y0 + mapping.dy * mapping.sy, mapping.sx, mapping.sy


def unmap_box(roi, transform):
    """按官方映射反算一个像素框的基准坐标。"""
    x, y, w, h = roi
    x0, y0, sx, sy = transform
    return (x - x0) / sx, (y - y0) / sy, w / sx, h / sy


def with_derived_teammates(profile, cfg, center_transform):
    """给总结页配置补齐缺少的队友框，保留已有显式框。"""
    rois = {name: normalized_to_image(item.normalized_roi, profile.resolution)
            for name, item in profile.fields.items()}
    derived = derive_teammate_rois(rois, profile.resolution, cfg, profile.content_rect)
    center = profile.fields.get("kda")
    origin = None
    if center and center.anchor and center.anchor_offset:
        origin = tuple(position - offset for position, offset in zip(rois["kda"][:2], center.anchor_offset))
    additions = {}
    for name, roi in derived.items():
        if name in profile.fields:
            continue
        offset = tuple(position - start for position, start in zip(roi[:2], origin)) if origin else None
        additions[name] = FieldCalibration(name, image_to_normalized(roi, profile.resolution),
                                           unmap_box(roi, center_transform), anchor=center.anchor if origin else None,
                                           anchor_offset=offset, source="auto", verified=True)
    return replace(profile, fields={**profile.fields, **additions})


def matches_environment(profile, page_type, resolution, language="zh-CN", aspect=None, bars=None,
                        official_fingerprint=None) -> bool:
    """检查页面、语言、截图尺寸、有效画面、比例和官方规则版本。"""
    if (profile.page_type != page_type or profile.resolution != tuple(resolution)
            or (page_type != "pack" and profile.language != language)):
        return False
    if not matches_profile_aspect(profile, aspect):
        return False
    if (profile.official_fingerprint and official_fingerprint
            and profile.official_fingerprint.lower() != official_fingerprint.lower()):
        return False
    if page_type == "pack" and official_fingerprint and not profile.official_fingerprint:
        return False
    return roi_edge_error(profile.content_rect, bars_to_content_rect(resolution, bars)) <= 2


def _priority(profile):
    updated = datetime.fromisoformat(profile.updated_at)
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return _SOURCE_PRIORITY[profile.source], updated


@dataclass
class ResolvedPage:
    """一张画面启用的像素覆盖和实际提供字段的配置。"""

    page_type: str
    profile_ids: tuple[str, ...] = ()
    field_rois: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    active: bool = False
    pack_heirloom_rois: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)


ResolvedCalibration = ResolvedPage


class RoiResolver:
    """按优先级逐字段补齐，配置文件变更时才重读 JSON。"""

    def __init__(self, store=None):
        self.store = ProfileStore() if store is None else store
        self.allow_auto_profiles = True
        self._revision = None
        self._profiles = []
        self.suspended_profiles: set[str] = set()
        self._summary_failures: dict[str, int] = {}

    @property
    def revision(self) -> tuple | None:
        """返回上次解析区域时读到的配置仓库版本。"""
        return self._revision

    def _current_profiles(self):
        try:
            revision = self.store.revision_token()
            if revision != self._revision:
                profiles = (p for p in self.store.list_profiles() if p.verified is True and p.source in _SOURCE_PRIORITY)
                self._profiles = sorted(profiles, key=_priority, reverse=True)
                self._revision = revision
                self.suspended_profiles.clear()
                self._summary_failures.clear()
        except (OSError, CalibrationValidationError):
            # 配置仓库暂时不可读时，按官方区域识别，下次查询再检查。
            self._revision, self._profiles = None, []
        return self._profiles

    def record_summary_result(self, profile_ids: tuple[str, ...], success: bool, *, revision=None) -> bool:
        """记录一局的读数，暂停连续失败的配置，直到仓库发生变化。"""
        if not profile_ids:
            return False
        self._current_profiles()
        if revision is not None and revision != self._revision:
            return False  # 读数来自玩家重存前的区域。
        triggered = False
        for profile_id in dict.fromkeys(profile_ids):
            if success:
                self._summary_failures.pop(profile_id, None)
            elif profile_id not in self.suspended_profiles:
                count = self._summary_failures.get(profile_id, 0) + 1
                self._summary_failures[profile_id] = count
                if count >= FAILURE_THRESHOLD:
                    self.suspended_profiles.add(profile_id)
                    triggered = True
        return triggered

    def _resolve(self, profiles, page_type, resolution, language, aspect, bars, fingerprint):
        result = ResolvedPage(page_type)
        profile_ids = []
        for profile in profiles:
            if profile.profile_id in self.suspended_profiles:
                continue
            if not matches_environment(profile, page_type, resolution, language, aspect, bars, fingerprint):
                continue
            if not self.allow_auto_profiles and not is_user_calibration(profile):
                continue
            contributed = False
            for name, field_cal in profile.fields.items():
                if field_cal.verified is not True or name in result.field_rois:
                    continue
                if page_type != "custom" and page_type in PAGE_FIELDS and name not in PAGE_FIELDS[page_type]:
                    continue
                x, y, w, h = normalized_to_image(field_cal.normalized_roi, resolution)
                result.field_rois[name] = _pixel_box((x, y, x + w, y + h), resolution)
                result.sources[name] = profile.source
                contributed = True
            if contributed:
                profile_ids.append(profile.profile_id)
            if page_type == "pack" and (label := profile.fields.get("pack_heirloom_label")) and label.verified:
                variants = profile.metadata.get("heirloom_labels")
                for name in ("batch", "single"):
                    roi = variants.get(name) if isinstance(variants, dict) else None
                    if roi is None and not variants and profile.source == "manual":
                        roi = label.normalized_roi
                    if name in result.pack_heirloom_rois or roi is None:
                        continue
                    if (isinstance(roi, (list, tuple)) and len(roi) == 4
                            and all(type(part) in (int, float) and 0 <= part <= 1 for part in roi)
                            and roi[2] > 0 and roi[3] > 0 and roi[0] + roi[2] <= 1 and roi[1] + roi[3] <= 1):
                        x, y, w, h = normalized_to_image(roi, resolution)
                        result.pack_heirloom_rois[name] = _pixel_box((x, y, x + w, y + h), resolution)
        result.profile_ids = tuple(profile_ids)
        result.active = bool(result.field_rois)
        return result

    def resolve_page(self, page_type, resolution, language="zh-CN", aspect=None, bars=None,
                     official_fingerprint=None) -> ResolvedPage:
        """查询指定页面的已验证覆盖，缺少的字段沿用官方区域。"""
        return self._resolve(self._current_profiles(), page_type, resolution, language, aspect, bars,
                             official_fingerprint)

    def resolve_summary(self, resolution, language="zh-CN", aspect=None, bars=None, cfg=None) -> ResolvedPage:
        """查询总结页覆盖并校验官方总结页规则的指纹。"""
        profiles = self._current_profiles()
        if not any(profile.page_type == "summary" for profile in profiles):
            return ResolvedPage("summary")
        return self._resolve(profiles, "summary", resolution, language, aspect, bars,
                             official_summary_fingerprint(language, cfg))

    def resolve_pack(self, screen_size, *, bars=None, aspect=None, language=None) -> ResolvedCalibration:
        """启用尺寸、黑边和规则匹配的开箱区域，开箱 OCR 自己核对多语言文字。"""
        profiles = self._current_profiles()
        if any(profile.page_type == "pack" for profile in profiles):
            try:
                fingerprint = packs_rule_fingerprint()
            except OSError:
                return ResolvedPage("pack")
            return self._resolve(profiles, "pack", screen_size, language, aspect, bars, fingerprint)
        return ResolvedPage("pack")

    def _resolve_official(self, page, resolution, language, aspect, bars):
        profiles = self._current_profiles()
        if not any(p.page_type == page and p.resolution == tuple(resolution) and p.language == language
                   for p in profiles):
            return ResolvedPage(page)
        return self._resolve(profiles, page, resolution, language, aspect, bars, PAGE_FINGERPRINTS[page](language))

    def resolve_lobby(self, resolution, language="zh-CN", aspect=None, bars=None) -> ResolvedPage:
        return self._resolve_official("lobby", resolution, language, aspect, bars)

    def resolve_xp(self, resolution, language="zh-CN", aspect=None, bars=None) -> ResolvedPage:
        return self._resolve_official("xp", resolution, language, aspect, bars)

    def resolve_hud(self, resolution, language="zh-CN", aspect=None, bars=None) -> ResolvedPage:
        return self._resolve_official("hud", resolution, language, aspect, bars)

    def resolve_field(self, page_type, field_name, resolution, language="zh-CN", aspect=None, bars=None,
                      official_fingerprint=None) -> tuple[int, int, int, int] | None:
        """查询单项的像素覆盖，沿用官方区域时返回 None。"""
        return self.resolve_page(page_type, resolution, language, aspect, bars, official_fingerprint).field_rois.get(
            field_name)
