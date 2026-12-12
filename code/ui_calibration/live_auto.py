"""协调采集时的首次校准、分辨率切换和区域复用。"""

import time
from dataclasses import replace
from math import isfinite

import game_aspect
import game_lang
import layout

from . import state
from .anchors import detect_content_rect
from .geometry import content_rect_to_bars, roi_edge_error
from .hud_calibrate import HudFrame, hud_kept_boxes, hud_probe_rois
from .models import PAGE_FIELDS, SUMMARY_FIELDS, CalibrationValidationError
from .page_calibrate import candidate_aspects, tag_auto_profile, template_screen_candidates
from .profile_store import ProfileStore
from .resolver import (PAGE_FINGERPRINTS, ResolvedCalibration, RoiResolver, count_inapplicable_profiles,
                       detect_target_aspect, fullscreen_video_size, is_official_aspect, is_user_calibration,
                       matches_environment, matches_profile_aspect)

HUD_FRAME_LIMIT = 3
HUD_FRAME_SPACING = 10.0
HUD_LAST_FRAME_SPACING = 3.0
PROBE_LONGEST = 30.0  # 一直校不出来：隔 2、4、8……秒再试，最长隔这么久；打完一局从头来
STATE_CHECK_SECONDS = 2.0
_GEOMETRY_PAGES = ("lobby", "summary", "xp")
_MILESTONES = ("core_ready", "full_ready")
CORE_READY_MESSAGE = "战绩核心 4 页校准已完成（大厅 / 对局 HUD / 总结页 / 经验值页）"


def _brightness(frame):
    import cv2

    blue, green, red, _ = cv2.mean(frame[::16, ::16])
    return 0.114 * blue + 0.587 * green + 0.299 * red


class LiveCalibrationManager:
    """在采集进程里保存新区域，并为当前画面追踪校准进度。"""

    def __init__(self, store=None, resolver=None, engine=None, *, log=None, state_path=None, probe_interval=2.0,
                 on_milestone=None, clock=time.monotonic):
        self.store = (resolver.store if resolver is not None else ProfileStore()) if store is None else store
        self.resolver = RoiResolver(self.store) if resolver is None else resolver
        self.engine, self.log, self.state_path = engine, log or (lambda message: None), state_path
        self.probe_interval = probe_interval
        self.clock = clock
        self.on_milestone = on_milestone
        self._milestone_status = {}
        self._milestones_announced = set()
        self._match_calibrated = set()
        self._state = state.load_state(state_path)
        self.resolver.guided_calibration_active = self._state["guided_calibration_active"]
        self._next_state_check = float("-inf")
        self._last_size = None
        self._last_aspect = None
        self._screen_context = None
        self._next_video_check = float("-inf")
        self._video_size = None
        self._automatic_aspect = False
        self._learned_aspect = None
        self.target_aspect = None
        self._language = game_lang.DEFAULT
        self._summary_key = self._summary = None
        self._refresh_summary = False
        self._last_mean = None
        self._summary_detectors = {}
        self._last_assisted_log = float("-inf")
        self._page_probes = {}
        self._last_pack_reward_gap = None
        self._page_probe_sample = None
        self._hud_frames = []
        self._hud_last_frame = None
        self._hud_environment = None
        self._hud_kept = None  # 缓存 HUD 时只留哪几块、这时的黑边
        self._last_hud_frame = float("-inf")
        self._hud_last_frame_at = float("-inf")
        self._last_hud_probe = float("-inf")
        self._hud_revision = None
        self._hud_profiles = ()
        self._geometry_profiles = {}
        self.refresh_hud_profiles()

    def refresh_hud_profiles(self):
        """在对局外更新 HUD 和画面比例索引。"""
        profiles = self.resolver._current_profiles()
        if self._hud_revision == self.resolver.revision:
            return
        fingerprints = {}
        matched, geometries = [], {}
        for profile in profiles:
            page, language = profile.page_type, profile.language
            if page not in (*_GEOMETRY_PAGES, "hud") or not any(
                    name in PAGE_FIELDS[page] and item.verified for name, item in profile.fields.items()):
                continue
            ratio = profile.game_aspect or profile.metadata.get("fitted_aspect")
            if type(ratio) not in (int, float) or not isfinite(ratio) or ratio <= 0:
                ratio = None
            if profile.game_aspect is None and not is_official_aspect(ratio):
                ratio = None
            bars = content_rect_to_bars(profile.resolution, profile.content_rect)
            if page != "hud" and ratio is None and bars is None:
                continue
            key = page, language
            if key not in fingerprints:
                fingerprints[key] = PAGE_FINGERPRINTS[page](language)
            if profile.official_fingerprint.lower() != fingerprints[key] and not (
                    page == "summary" and not profile.official_fingerprint):
                continue
            if page == "hud":
                if state.page_ready("hud", {k for k, v in profile.fields.items() if v.verified}):
                    matched.append(profile)
            else:
                geometries.setdefault((profile.resolution, language), []).append((profile, ratio, bars))
        self._hud_profiles = tuple(matched)
        self._geometry_profiles = geometries
        self._hud_revision = self.resolver.revision

    def fitted_geometry(self, size, *, language=None, aspect=None):
        """返回当前尺寸和语言的已验证比例、黑边。查询只读内存。"""
        aspect = self._aspect_for(size, aspect)
        for profile, ratio, bars in self._geometry_profiles.get((tuple(size), language or self._language), ()):
            if (profile.profile_id not in self.resolver.suspended_profiles and matches_profile_aspect(profile, aspect)
                    and (is_user_calibration(profile)
                         or self.resolver.auto_profiles_enabled(profile.page_type, size, aspect))):
                return ratio, bars
        return None

    def refresh(self):
        """下次在非对局帧检查玩家在面板保存或移除的配置。"""
        self._refresh_summary = True

    def _sync_guided_calibration(self, *, force=False):
        """只在对局外读取面板开关，限频检查。"""
        now = self.clock()
        if not force and now < self._next_state_check:
            return
        self._next_state_check = now + STATE_CHECK_SECONDS
        self._state = state.load_state(self.state_path)
        guided = self._state["guided_calibration_active"]
        if guided != self.resolver.guided_calibration_active:
            self.resolver.guided_calibration_active = guided
            self.refresh()
            self.restart_probes()
            self.reset_probe_baseline()
            self.reset_page_probe_baseline()

    def reset_probe_baseline(self):
        self._last_mean = None

    def restart_probes(self):
        """正在打一局：打完以后从头试（前面在桌面、大厅上试不出来的不算）。"""
        self._page_probes.clear()

    def reset_page_probe_baseline(self):
        self._page_probe_sample = None

    def _resolve_summary(self, size, language, aspect, bars):
        key = size, language, aspect, tuple(bars) if bars is not None else None
        changed = key != self._summary_key
        if changed or self._refresh_summary:
            self._summary = self.resolver.resolve_summary(size, language, aspect, bars)
            self._summary_key = key
            self._refresh_summary = False
            if (state.page_ready("summary", self._summary.field_rois) and self._state["resolution_changed"]
                    and self._state["last_screen_size"] == list(size)):
                pack = self.resolver.resolve_pack(size, bars=bars, aspect=aspect)
                if state.pack_is_ready(pack):
                    self._record_resolution(size, has_summary=True, has_pack=True)
        if changed:
            self.reset_probe_baseline()
        return self._summary

    def _aspect_for(self, size, aspect):
        return self.target_aspect if size == self._last_size and self.target_aspect is not None else aspect

    def _inspect_aspect(self, size, aspect, inspect_video_config):
        now = self.clock()
        if size != self._last_size:
            self._learned_aspect = None
            self._next_video_check = float("-inf")
        if not inspect_video_config:
            self._automatic_aspect = False
            self._video_size = self._learned_aspect = None
            self._next_video_check = float("-inf")
        elif now >= self._next_video_check:
            self._next_video_check = now + game_aspect.CHECK_SECONDS
            self._automatic_aspect = game_aspect.choice() == game_aspect.AUTO
            video_size = fullscreen_video_size() if self._automatic_aspect else None
            if video_size != self._video_size or not self._automatic_aspect:
                self._learned_aspect = None
            self._video_size = video_size
        video_ratio = self._video_size[0] / self._video_size[1] if self._video_size else None
        if not is_official_aspect(video_ratio):
            return video_ratio
        return self._learned_aspect or aspect or size[0] / size[1]

    def on_frame(self, frame, *, language=None, bars=None, aspect=None, inspect_video_config=True) -> dict:
        """在对局外检查尺寸及比例，定期只读视频设置。"""
        self._sync_guided_calibration()
        size = frame.shape[1], frame.shape[0]
        self._language = language or self._language
        ratio = self._inspect_aspect(size, aspect, inspect_video_config)
        self.target_aspect = None if is_official_aspect(ratio) else ratio
        if self.target_aspect is not None:
            if aspect != self.target_aspect:
                bars = None  # 让黑边检测按新比例重新确认。
                layout.set_bars(None)
            aspect = self.target_aspect
            layout.set_game_aspect(aspect)
        context = language, tuple(bars) if bars is not None else None
        if (size, ratio, context) == (self._last_size, self._last_aspect, self._screen_context):
            return self._state
        self._screen_context = context
        self.resolver.health.context = context
        self._last_size, self._last_aspect = size, ratio
        self.discard_hud_frames_if_size_changed(size)
        if self._hud_environment is not None and self.target_aspect is not None:
            buffered_aspect = self._hud_environment[3]
            if buffered_aspect is None or abs(buffered_aspect - ratio) >= layout.SAME_ASPECT:
                self.discard_hud_frames()
        self._page_probes.clear()
        self.reset_probe_baseline()
        self.reset_page_probe_baseline()
        self.refresh_hud_profiles()
        has_summary = state.page_ready("summary", self._resolve_summary(size, self._language, aspect, bars).field_rois)
        if language is None and not has_summary:
            # 自动识别语言还未锁定时，画面检测会分别应用各语言的已验证区域。
            has_summary = any(state.page_ready("summary", self.resolver.resolve_summary(
                              size, candidate, aspect, bars).field_rois)
                              for candidate in game_lang.languages() if candidate != self._language)
        pack = self.resolver.resolve_pack(size, bars=bars, aspect=aspect)
        ratio, label, supported = detect_target_aspect(size, runtime_aspect=ratio)
        ignored = count_inapplicable_profiles(self.store, size, ratio)
        self._record_resolution(size, has_summary=has_summary, has_pack=state.pack_is_ready(pack),
                                aspect_detection=(ratio, label, supported, ignored))
        status = self._check_milestones(size, announce=False)
        if not supported:
            status = status or state.build_calibration_status(self.store, self.state_path, screen_size=size)
            prefix = f"检测到非官方适配画面比例 {label}"
            if status["core_ready"]:
                self.log(prefix + "，已切换至该比例的已存校准区域")
            else:
                if ignored:
                    width, height = self._video_size or size
                    if abs(width / height - ratio) < layout.SAME_ASPECT:
                        prefix += f"（{width}×{height}）"
                    prefix += f"，已将 {ignored} 份不匹配的本机校准配置置为不适用"
                self.log(prefix + "，请打 1 把排位赛自动完成全页面适配")
        return self._state

    def _milestone_environment(self, size):
        return size, game_aspect.name(self._last_aspect or size[0] / size[1])

    def finish_match_calibration(self):
        """有本局新配置时，在结算画面离开后提示下一步。"""
        if not self._match_calibrated:
            return
        size = self._last_size
        calibrated = size is not None and self._milestone_environment(size) in self._match_calibrated
        self._match_calibrated.clear()
        if calibrated:
            self._check_milestones(size, after_match=True)

    def _check_milestones(self, size, *, announce=True, after_match=False):
        if self.on_milestone is None:
            return
        status = state.build_calibration_status(self.store, self.state_path, screen_size=size)
        environment = self._milestone_environment(size)
        previous = self._milestone_status.get(environment, {})
        current = self._milestone_status[environment] = {name: status[name] for name in _MILESTONES}
        prompt_key = environment, "prompt_pack"
        if status["prompt_pack_after_match"] and prompt_key not in self._milestones_announced:
            if after_match:
                current["prompt_pack"] = True
            elif announce and (environment in self._match_calibrated
                               or (current["core_ready"] and not previous.get("core_ready"))):
                self._match_calibrated.add(environment)
                current["core_ready"] = previous.get("core_ready", False)  # 与赛后开箱提示合并。
        if announce:
            reached = [name for name in (*_MILESTONES, "prompt_pack") if current.get(name) and not previous.get(name)
                       and (environment, name) not in self._milestones_announced]
            self._milestones_announced.update((environment, name) for name in reached)
            if "core_ready" in reached and prompt_key in self._milestones_announced and not current["full_ready"]:
                self.log(CORE_READY_MESSAGE)
                reached.remove("core_ready")
            if reached:
                self.on_milestone(reached[-1], size)
        return status

    def _record_resolution(self, size, *, has_summary, has_pack, aspect_detection=None):
        try:
            previous = self._state["last_event"]
            self._state = state.record_resolution_seen(size, has_summary=has_summary, has_pack=has_pack,
                                                       state_path=self.state_path, aspect_detection=aspect_detection,
                                                       screen_context=self._screen_context)
            event = self._state["last_event"]
            if event and event != previous:
                suffix = "，将在下一局总结页或下次开箱时校准" if self._state["resolution_changed"] else ""
                self.log(event + suffix)
        except OSError as exc:
            self.log(f"无法保存分辨率校准状态：{exc}")

    def _record_calibrated(self, page_type, profile, summary, pack, *, detail=""):
        try:
            self._state = state.record_calibrated(page_type, profile.resolution, profile.profile_id,
                                                  has_summary=state.page_ready("summary", summary.field_rois),
                                                  has_pack=state.pack_is_ready(pack),
                                                  state_path=self.state_path, detail=detail)
            self.log(self._state["last_event"])
        except OSError as exc:
            self.log(f"校准配置已保存，无法更新状态：{exc}")
        if page_type in _GEOMETRY_PAGES or page_type == "hud":
            self.refresh_hud_profiles()
        if self._last_size in (None, profile.resolution):
            if page_type in ("summary", "xp", "hud"):
                self._match_calibrated.add(self._milestone_environment(profile.resolution))
            self._check_milestones(profile.resolution)

    def _summary_candidate(self, frame, size, language, bars, now, aspect):
        from . import auto_calibrate, migration

        profiles = [profile for profile in self.store.list_profiles("summary")
                    if profile.verified and profile.resolution != size
                    and matches_profile_aspect(profile, aspect)
                    and any(name in SUMMARY_FIELDS and item.verified for name, item in profile.fields.items())]
        if profiles:
            seed = max(profiles, key=lambda profile: (profile.language == language, profile.updated_at))
            try:
                candidate = migration.migrate_profile(seed, size, language, new_aspect=aspect, new_bars=bars)
                result = migration.revalidate_migrated_profile(candidate, frame, self.engine, save_if_valid=False,
                                                                refine=False)
            except CalibrationValidationError:
                pass  # 旧区域无法投影时用当前截图重新定位。
            else:
                if (result.ok and result.profile.verified
                        and matches_environment(result.profile, "summary", size, language, aspect=aspect, bars=bars)):
                    metadata = {name: value for name, value in result.profile.metadata.items() if name != "fitted_aspect"}
                    return self._summary_geometry(frame, replace(result.profile, metadata=metadata), aspect)
        result = auto_calibrate.auto_calibrate_summary(frame, language=language, aspect=aspect, engine=self.engine)
        if result.mode == "auto":
            return self._summary_geometry(frame, result.profile, aspect)
        if result.mode == "assisted" and now - self._last_assisted_log >= 15:
            self._last_assisted_log = now
            readings = result.validation.get("fields", {})
            labels = "、".join(readings[name]["label"] for name in result.uncertain_fields if name in readings)
            detail = f"需补齐：{labels}" if labels else "战绩读数待核对"
            self.log(f"总结页自动校准暂未通过（{detail}），稍后重试")
        return None

    def _summary_geometry(self, frame, profile, aspect):
        from screens import ScreenDetector

        size, language = profile.resolution, profile.language
        bars = content_rect_to_bars(size, profile.content_rect)
        detector = ScreenDetector(None, lang=language)
        candidates = template_screen_candidates(
            frame, detector, (size, profile.content_rect, bars), aspect, ("summary",), require_template=True)
        metadata = dict(profile.metadata)
        if candidates and (len(candidates) == 1 or candidates[0][0] > candidates[1][0]):
            metadata["fitted_aspect"] = candidates[0][1]
        return tag_auto_profile(replace(profile, metadata=metadata), aspect)

    def _save_page_profile(self, profile):
        existing = self.store.load(profile.profile_id)
        if existing is not None and (existing.language != profile.language
                                     or roi_edge_error(existing.content_rect, profile.content_rect) > 2
                                     or existing.profile_id in self.resolver.suspended_profiles):
            # 同尺寸也可能切换黑边或拉伸方式，原配置和停用记录都保留。
            from uuid import uuid4

            profile.profile_id = f"auto-{profile.page_type}-{uuid4().hex}"
            existing = None
        if existing is not None and (existing.source != "auto" or is_user_calibration(existing)
                                     or existing.page_type != profile.page_type
                                     or not matches_profile_aspect(existing, profile.game_aspect)):
            return False
        if is_user_calibration(profile):  # 拿玩家保存过的配置换算来的：这一份是自动存的，不带那个记号
            profile = replace(profile, metadata={name: value for name, value in profile.metadata.items()
                                                 if name != "saved_in_calibration_center"})
        self.store.save(profile, overwrite=existing is not None)
        return True

    def _use_learned_aspect(self, frame, profile, aspect, bars):
        if profile.game_aspect is None or not is_official_aspect(aspect):
            return aspect
        if self._automatic_aspect and self._last_size == profile.resolution:
            self._learned_aspect = profile.game_aspect
            self.on_frame(frame, language=profile.language, bars=bars, aspect=profile.game_aspect)
        return self._aspect_for(profile.resolution, aspect)

    def maybe_calibrate_summary(self, frame, *, screen, in_match, language, bars=None, aspect=None,
                                now_ts=None) -> ResolvedCalibration | None:
        if in_match:
            self.reset_probe_baseline()
            return None
        if screen not in (None, "summary", "squad_out") or frame is None:
            self.reset_probe_baseline()
            return None
        size = frame.shape[1], frame.shape[0]
        aspect = self._aspect_for(size, aspect)
        self._language = language or game_lang.DEFAULT
        if not self._may_calibrate("summary", size, aspect, recognized=screen == "summary",
                                   language=self._language, bars=bars):
            self.reset_probe_baseline()
            return None
        resolved = self._resolve_summary(size, self._language, aspect, bars)
        if self._page_already_calibrated("summary", resolved):
            return None
        now = time.monotonic() if now_ts is None else now_ts
        environment = size, self._language, tuple(bars) if bars is not None else None, aspect
        if screen != "summary":
            # 每隔 16 像素采一个亮度样本，避免为稳定性检查转换整张截图。
            mean = _brightness(frame)
            before, self._last_mean = self._last_mean, mean
            if before is None or abs(mean - before) >= 3 or not self._probe_due("summary", environment, now):
                return None
            if not self._looks_like_summary(frame, size, bars, aspect):
                return None  # 桌面、菜单：外观不像总结页，不用识别引擎
        else:
            self.reset_probe_baseline()
            if not self._probe_due("summary_page", environment, now):
                return None
        try:
            # 临近触发时再看一次仓库，避免覆盖刚在面板启用的配置。
            self.refresh()
            if self._page_already_calibrated("summary", self._resolve_summary(size, self._language, aspect, bars)):
                return None
            target = None if is_official_aspect(aspect) else aspect
            profile = self._summary_candidate(frame, size, self._language, bars, now, target)
            if profile is None or not profile.verified or not matches_environment(
                    profile, "summary", size, self._language, aspect=target, bars=bars):
                return None
            if not self._save_page_profile(profile):
                return None
            self.refresh()
            aspect = self._use_learned_aspect(frame, profile, aspect, bars)
            resolved = self._resolve_summary(size, self._language, aspect, bars)
            pack = self.resolver.resolve_pack(size, bars=bars, aspect=aspect)
            self._record_calibrated("summary", profile, resolved, pack)
            return resolved if resolved.active else None
        except (OSError, CalibrationValidationError) as exc:
            self.log(f"无法保存战绩总结页自动校准：{exc}")
            return None

    def _may_calibrate(self, page, size, aspect, *, recognized=False, language=None, bars=None):
        """向导关闭时，已认出的画面先等官方区域读一次。"""
        if not self.resolver.official_first:
            return True
        if (recognized and not self.resolver.guided_calibration_active
                and self.resolver.health.official_failures(page, size, aspect) is None):
            return False
        return self.resolver.may_calibrate(page, size, aspect, language=language, bars=bars)

    def _page_already_calibrated(self, page, resolved):
        return state.page_ready(page, resolved.field_rois)

    def pack_calibrating(self, size, aspect):
        return self._may_calibrate("pack", size, self._aspect_for(size, aspect))

    def _looks_like_summary(self, frame, size, bars, aspect):
        from screens import ScreenDetector

        if self._language not in self._summary_detectors:
            self._summary_detectors[self._language] = ScreenDetector(None, lang=self._language)
        return bool(template_screen_candidates(frame, self._summary_detectors[self._language], (size, None, bars),
                                               aspect, ("summary",), require_template=True))

    def maybe_calibrate_pack(self, frame, detector, detected, *, bars=None, aspect=None) -> ResolvedCalibration | None:
        from .pack_calibrate import PACK_FIELD_LABELS, calibrate_pack_frame

        size = frame.shape[1], frame.shape[0]
        try:
            resolved = self.resolver.resolve_pack(size, bars=bars, aspect=aspect)
            new_fields = detector.last_discovered_rois.keys() - resolved.field_rois.keys()
            reward_probe = detected.page == "batch" or (detected.page == "single" and detected.heirloom)
            if not new_fields and not reward_probe:
                return None
            if reward_probe and not new_fields and not self._probe_due(detected.page, size, None):
                return None
            # 只更新此分辨率的自动配置，让来自其他配置的覆盖保留各自的优先级。
            profile_id = f"auto-pack-{size[0]}x{size[1]}"
            existing = self.store.load(profile_id)
            if existing is not None and (existing.page_type != "pack" or existing.source != "auto"
                                         or is_user_calibration(existing)):
                self.log(f"开箱自动校准的配置名称已被占用：{profile_id}")
                return None
            # 同画幅的旧配置可能记录了推测的比例，新发现的框通过回读后一起更新。
            refresh_fields = existing is not None and existing.game_aspect is not None
            profile = calibrate_pack_frame(frame, detector, detected=detected, bars=bars, aspect=aspect,
                                           existing_profile=existing, refresh_fields=refresh_fields)
            if profile is not None:
                self.store.save(profile, overwrite=existing is not None)
                resolved = self.resolver.resolve_pack(size, bars=bars, aspect=aspect)
            reward_detail = ""
            if detected.page == "batch":
                missing = state.missing_pack_reward_labels(resolved.field_rois,
                                                           has_batch_label="batch" in resolved.pack_heirloom_rois)
                if missing:
                    reward_detail = f"，批量奖励页仍缺：{'、'.join(missing)}"
                gap = (size, tuple(missing)) if missing else None
                if profile is None and gap is not None and gap != self._last_pack_reward_gap:
                    self.log(f"检测到批量奖励页，仍缺：{'、'.join(missing)}")
                self._last_pack_reward_gap = gap
            if profile is None:
                return None
            old_fields = existing.fields if existing else {}
            old_variants = existing.metadata.get("heirloom_labels") if existing else None
            changed = {name for name, field in profile.fields.items() if field != old_fields.get(name)}
            if profile.metadata.get("heirloom_labels") != old_variants:
                changed.add("pack_heirloom_label")
            labels = "、".join(label for name, label in PACK_FIELD_LABELS.items() if name in changed)
            detail = (f"，新增或更新：{labels}" if labels else "") + reward_detail
            self.refresh()
            summary = self._resolve_summary(size, self._language, aspect, bars)
            self._record_calibrated("pack", profile, summary, resolved, detail=detail)
            return resolved if resolved.active else None
        except (OSError, CalibrationValidationError) as exc:
            self.log(f"无法保存开箱页自动校准：{exc}")
            return None

    def _probe_due(self, page, environment, now_ts):
        """隔一会儿试一次，越试不出来隔得越久。"""
        now = time.monotonic() if now_ts is None else now_ts
        key = page, environment
        due, wait = self._page_probes.get(key, (float("-inf"), self.probe_interval))
        if now < due:
            return False
        self._page_probes[key] = now + wait, min(wait * 2, max(PROBE_LONGEST, self.probe_interval))
        return True

    def _stable_unknown_page(self, frame, now_ts):
        now = time.monotonic() if now_ts is None else now_ts
        previous = self._page_probe_sample
        size = frame.shape[:2]
        if previous is not None and previous[:2] == (now, size):
            return previous[3]
        mean = _brightness(frame)
        stable = previous is not None and previous[1] == size and abs(mean - previous[2]) < 3
        self._page_probe_sample = now, size, mean, stable
        return stable

    def _calibrate_page(self, page, frame, calibrate, *, language, bars, aspect, now_ts=None, force=False,
                        unknown_screen=False):
        if frame is None:
            return None
        size = frame.shape[1], frame.shape[0]
        aspect = self._aspect_for(size, aspect)
        if not self._may_calibrate(page, size, aspect, language=language, bars=bars):
            return None
        now_ts = time.monotonic() if now_ts is None else now_ts
        if unknown_screen and not self._stable_unknown_page(frame, now_ts):
            return None
        resolve = getattr(self.resolver, f"resolve_{page}")
        try:
            if self._page_already_calibrated(page, resolve(size, language, aspect, bars)):
                return None
            environment = size, language, tuple(bars) if bars is not None else None, aspect
            if not force and not self._probe_due(page, environment, now_ts):
                return None
            candidate = calibrate(language=language, aspect=aspect, bars=bars, engine=self.engine)
            profile = candidate.profile
            if candidate.mode != "auto" or profile is None or not profile.verified:
                return None
            detected_bars = content_rect_to_bars(size, profile.content_rect)
            if self._page_already_calibrated(page, resolve(size, language, aspect, detected_bars)):
                return None
            profile = tag_auto_profile(profile, aspect)
            if not self._save_page_profile(profile):
                return None
            self.refresh()
            aspect = self._use_learned_aspect(frame, profile, aspect, detected_bars)
            summary = self._resolve_summary(size, language, aspect, detected_bars)
            pack = self.resolver.resolve_pack(size, bars=detected_bars, aspect=aspect)
            self._record_calibrated(page, profile, summary, pack)
            resolved = resolve(size, language, aspect, detected_bars)
            return resolved if resolved.active else None
        except (OSError, CalibrationValidationError) as exc:
            self.log(f"无法保存{state._PAGES[page]}自动校准：{exc}")
            return None

    def maybe_calibrate_lobby(self, frame, *, screen, language, bars=None, aspect=None, now_ts=None):
        if screen not in (None, "lobby", "lobby_pubs", "lobby_s30"):
            return None
        from .lobby_calibrate import auto_calibrate_lobby

        unknown = screen is None
        if not unknown and frame is not None and not self._may_calibrate(
                "lobby", frame.shape[1::-1], self._aspect_for(frame.shape[1::-1], aspect), recognized=True,
                language=language or self._language, bars=bars):
            return None
        return self._calibrate_page("lobby", frame,
                                    lambda **opts: auto_calibrate_lobby(frame, require_template=unknown, **opts),
                                    language=language or self._language, aspect=aspect, bars=bars, now_ts=now_ts,
                                    unknown_screen=unknown)

    def maybe_calibrate_xp(self, frame, *, screen, language, bars=None, aspect=None, now_ts=None, exiting=False):
        if screen not in (None, "xp"):
            return None
        from .xp_calibrate import auto_calibrate_xp

        unknown = screen is None
        if not unknown and frame is not None and not self._may_calibrate(
                "xp", frame.shape[1::-1], self._aspect_for(frame.shape[1::-1], aspect), recognized=True,
                language=language or self._language, bars=bars):
            return None
        return self._calibrate_page("xp", frame,
                                    lambda **opts: auto_calibrate_xp(frame, require_template=unknown, **opts),
                                    language=language or self._language, aspect=aspect, bars=bars, now_ts=now_ts,
                                    force=exiting, unknown_screen=unknown)

    def discard_hud_frames(self):
        self._hud_frames.clear()
        self._hud_last_frame = self._hud_environment = self._hud_kept = None
        self._last_hud_frame = self._last_hud_probe = self._hud_last_frame_at = float("-inf")

    def discard_hud_frames_if_size_changed(self, size):
        if self._hud_environment is not None and self._hud_environment[0] != size:
            self.discard_hud_frames()

    def buffer_hud_frame(self, frame, *, hud, in_match, confirmed_alive=False, spectating=False, knocked=False,
                         language=None, bars=None, aspect=None, now_ts=None):
        """只用内存内的模板，留三张间隔采样和一张最近的存活截图。"""
        if frame is None:
            return False
        size = frame.shape[1], frame.shape[0]
        self.discard_hud_frames_if_size_changed(size)
        if not in_match or spectating or knocked:
            return False
        language = language or self._language
        aspect = self._aspect_for(size, aspect)
        if not self._may_calibrate("hud", size, aspect, language=language, bars=bars):
            return False
        environment = size, language, tuple(bars) if bars is not None else None, aspect
        if self._hud_environment is not None and self._hud_environment != environment:
            self.discard_hud_frames()
        if any(matches_environment(profile, "hud", size, language, aspect, bars) for profile in self._hud_profiles):
            self.discard_hud_frames()
            return False
        now = time.monotonic() if now_ts is None else now_ts
        if now - self._hud_last_frame_at < HUD_LAST_FRAME_SPACING:
            return False
        replace_index = None
        if confirmed_alive and len(self._hud_frames) >= HUD_FRAME_LIMIT:
            replace_index = next((i for i, (confirmed, _) in enumerate(self._hud_frames) if not confirmed), None)
        if confirmed_alive:
            if hud.spectating(frame) or hud.knocked(frame):
                return False
        else:
            if now - self._last_hud_probe < HUD_LAST_FRAME_SPACING:
                return False
            self._last_hud_probe = now
            rois = [hud_probe_rois(size, hud, ratio, bars or (0, 0, 0, 0))
                    for ratio in candidate_aspects(size, aspect)]
            if any(hud.spectating(frame, boxes) for boxes in rois):
                return False
            if not any(not hud.knocked(frame, boxes) and hud.legends.decide(
                    hud.legends.scores(frame, pixel_roi=boxes["hud_own_legend"])) is not None for boxes in rois):
                return False
        self._hud_environment = environment
        if self._hud_kept is None:
            # 黑边要看整张截图，缓存里没有整张的，现在就认好
            found = (detect_content_rect(frame, aspect)[1] if bars is None else bars) or (0, 0, 0, 0)
            self._hud_kept = hud_kept_boxes(size, hud, language, aspect, found), found
        self._hud_last_frame = HudFrame(frame, self._hud_kept[0])
        self._hud_last_frame_at = now
        if now - self._last_hud_frame >= HUD_FRAME_SPACING:
            sample = confirmed_alive, self._hud_last_frame
            if replace_index is not None:
                self._hud_frames[replace_index] = sample
                self._last_hud_frame = now
            elif len(self._hud_frames) < HUD_FRAME_LIMIT:
                self._hud_frames.append(sample)
                self._last_hud_frame = now
        return True

    def maybe_calibrate_buffered_hud(self, *, language=None, bars=None, aspect=None, now_ts=None, replay=None):
        """赛后保存校准并回读末帧，无论结果如何都释放截图。"""
        replay_frame = self._hud_last_frame
        if replay_frame is None:
            return None
        self._sync_guided_calibration(force=True)
        kept = [frame for _, frame in self._hud_frames]
        if all(frame is not replay_frame for frame in kept):
            kept.append(replay_frame)
        frames = [frame.restore() for frame in kept]
        _, buffered_language, _, buffered_aspect = self._hud_environment
        buffered_bars = self._hud_kept[1]
        try:
            from .hud_calibrate import auto_calibrate_hud

            resolved = self._calibrate_page("hud", frames[0], lambda **opts: auto_calibrate_hud(frames, **opts),
                                            language=language or buffered_language,
                                            bars=buffered_bars if bars is None else bars,
                                            aspect=buffered_aspect if aspect is None else aspect, now_ts=now_ts,
                                            force=True)
            if resolved is not None and replay is not None:
                replay(frames[kept.index(replay_frame)], field_rois=resolved.field_rois)
            return resolved
        finally:
            frames.clear()
            self.discard_hud_frames()
