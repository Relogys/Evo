"""验证实战首局、首箱和分辨率切换，用合成画面覆盖采集与区域复用。"""

import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import fake_game
from fake_game import CODE, FakeCamera, run_collect
from test_ui_calibration_anchors import summary_image
from test_ui_calibration_hud import paste_template
from test_ui_calibration_lobby import MarkerOCR, NO_BARS
from test_ui_calibration_xp import NUMBERS

import cv2
import numpy as np

import game_aspect
import game_lang
import layout
import live_collect
import screens
import storage
from legends import LegendDetector
from pack_ocr import Screen
from pack_vision import PackScreenDetector
from pack_watcher import PackWatcher
from ui_calibration import (CalibrationProfile, FieldCalibration, ProfileStore, RoiResolver,
                            build_calibration_status, image_to_normalized, official_lobby_boxes,
                            official_summary_fingerprint, official_xp_boxes, set_onboarding_dismissed)
from ui_calibration import CalibrationValidationError, auto_calibrate, migration, state
from ui_calibration.live_auto import LiveCalibrationManager
from ui_calibration.resolver import PAGE_FINGERPRINTS

HD = (1920, 1080)
QHD = (2560, 1440)
UNADAPTED = 16 / 11


def pack_image(size, page):
    frame = np.full((1440, 2560, 3), 38, dtype=np.uint8)
    if page in ("chooser", "batch"):
        for x in range(100, 400, 32):
            frame[85:125, x:x + 14] = 240
    if page == "chooser":
        frame[1200:1204, 1290:1740] = 225
        frame[1316:1320, 1310:1718] = (138, 136, 152)
        frame[1247:1267, 1430:1550] = 240
        for x in range(1450, 1560, 20):
            frame[1090:1112, x:x + 12] = (230, 90, 60)
    elif page == "single":
        for y, count, color in ((1240, 9, (240, 240, 240)), (1265, 7, (40, 100, 220))):
            for x in range(1270, 1270 + count * 18, 18):
                frame[y:y + 15, x:x + 11] = color
    return frame if size == QHD else cv2.resize(frame, size)


def mock_summary(frame, *, language, **kwargs):
    size = frame.shape[1], frame.shape[0]
    roi = (100, 120, 220, 35)
    field = FieldCalibration("screen_summary", image_to_normalized(roi, size), roi, source="auto", verified=True)
    now = "2026-12-09T00:00:00+00:00"
    profile = CalibrationProfile(f"summary-{size[0]}x{size[1]}", size, (0, 0, *size), {field.field: field}, now, now,
                                 language=language, source="auto", verified=True,
                                 official_fingerprint=official_summary_fingerprint(language))
    return SimpleNamespace(mode="auto", profile=profile)


class LiveAutoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cv2.setNumThreads(1)

    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="evo-live-auto-")))
        self.state_path = folder / "state.json"
        self.store = ProfileStore(folder / "profiles-root")
        self.resolver = RoiResolver(self.store)
        self.logs = []
        self.manager = LiveCalibrationManager(self.store, self.resolver, log=self.logs.append, state_path=self.state_path)
        self.enterContext(patch.object(layout, "bars", return_value=None))
        self.enterContext(patch.object(layout, "game_aspect", return_value=None))

    def pack_detector(self):
        detector = PackScreenDetector(roi_resolver=self.resolver, auto_calibrator=self.manager)
        labels = {"title": "OPEN APEX PACKS", "open-button": "OPEN 1 PACK", "type": "RARE",
                  "remaining": "REMAINING", "apex": "APEX PACK"}
        self.enterContext(patch.object(detector.reader, "read",
                                       side_effect=lambda key, image, **_: labels.get(key, "") if image.size else ""))
        self.enterContext(patch.object(detector.reader, "read_suffixes",
                                       side_effect=lambda key, image, **_: [labels["title"]] if image.size else []))
        return detector, labels

    def observe(self, frame, *, aspect=UNADAPTED, language="en"):
        return self.manager.on_frame(frame, language=language, aspect=aspect, inspect_video_config=False)

    def test_official_native_lobby_disables_all_live_calibration(self):
        blank = np.full((*HD[::-1], 3), 38, np.uint8)
        old = mock_summary(blank, language="en").profile
        old_path = self.store.save(old)
        old_contents = old_path.read_bytes()
        callback = self.manager.on_milestone = Mock()
        with (patch.object(live_collect, "RoiResolver", return_value=self.resolver),
              patch.object(live_collect, "LiveCalibrationManager", return_value=self.manager),
              patch.object(game_lang, "choice", return_value="en"),
              patch.object(screens.GameScreens, "detect", side_effect=["lobby", None, None, "summary", "xp"]),
              patch.object(self.manager, "_calibrate_page", wraps=self.manager._calibrate_page) as calibrate,
              patch.object(self.manager, "_summary_candidate") as summary,
              patch.object(self.manager, "maybe_calibrate_xp", wraps=self.manager.maybe_calibrate_xp) as xp,
              patch.object(self.store, "save", wraps=self.store.save) as save):
            run_collect(["大厅", "未知1", "未知2", "总结", "经验值"], lambda _: blank, game_aspect="16:9")
            hud, replay = Mock(), Mock()
            self.assertFalse(self.manager.buffer_hud_frame(blank, hud=hud, in_match=True, confirmed_alive=True))
            self.assertIsNone(self.manager.maybe_calibrate_buffered_hud(replay=replay))
            self.assertIsNone(self.manager.maybe_calibrate_pack(blank, None, None))
            self.manager.finish_match_calibration()
        self.assertTrue(state.load_state(self.state_path)["official_lobby_verified"])
        self.assertFalse(self.manager.auto_calibration_active)
        self.assertFalse(self.resolver.resolve_summary(HD, "en", 16 / 9).active)
        self.assertEqual(old_path.read_bytes(), old_contents)
        self.assertEqual(self.manager._hud_frames, [])
        self.assertIsNone(self.manager._hud_last_frame)
        hud.spectating.assert_not_called()
        calibrate.assert_not_called()
        summary.assert_not_called()
        self.assertFalse(any(item.kwargs["screen"] is None for item in xp.call_args_list))
        save.assert_not_called()
        replay.assert_not_called()
        callback.assert_not_called()
        same_shape = self.observe(blank, aspect=4 / 3)
        self.assertFalse(same_shape["official_lobby_verified"])
        self.assertFalse(same_shape["resolution_changed"])
        self.manager.note_official_lobby(blank)
        new_size = self.observe(pack_image(QHD, "other"), aspect=4 / 3)
        self.assertFalse(new_size["official_lobby_verified"])
        self.assertFalse(new_size["resolution_changed"])

    def test_official_pack_keeps_manual_regions_and_general_fixes(self):
        class ResizeImgError(Exception):
            pass

        size = (3840, 2160)
        frame = np.zeros((*size[::-1], 3), np.uint8)
        self.observe(frame, aspect=16 / 9)
        self.manager.note_official_lobby(frame)
        seed = mock_summary(frame, language="en").profile
        title = (130, 130, 1000, 96)
        field = FieldCalibration("pack_title", image_to_normalized(title, size), title, verified=True)
        self.store.save(replace(seed, page_type="pack", source="manual", fields={"pack_title": field},
                                official_fingerprint=state.packs_rule_fingerprint()))
        self.assertEqual(self.resolver.resolve_pack(size).field_rois, {"pack_title": title})
        frame[160:162, 150:591] = 255
        engine = Mock(side_effect=ResizeImgError)
        detector = PackScreenDetector(engine, roi_resolver=self.resolver, auto_calibrator=self.manager)
        self.assertEqual(detector.read(frame).page, "other")
        engine.assert_not_called()

        batch = np.zeros((*HD[::-1], 3), np.uint8)
        for y in (160, 275):
            for x in range(60, 60 + 5 * 115, 115):
                cv2.rectangle(batch, (x, y), (x + 98, y + 97), (255, 255, 255), 2)
        title_ink, number_ink = (145, 145, 145), (245, 245, 245)
        batch[387:399, 78:150] = title_ink
        batch[419:434, 104:124] = number_ink
        batch[419:431, 84:99] = (240, 235, 145)
        self.observe(batch, aspect=16 / 9)

        def read(_key, image, **_kwargs):
            if (image == title_ink).all(axis=2).any():
                return "奖励货币"
            if (image == number_ink).all(axis=2).any():
                return "15"
            return ""

        moment = datetime(2026, 12, 12, 12)
        log_path = self.state_path.with_name("packs.log")
        with closing(storage.connect(":memory:")) as conn:
            watcher = PackWatcher(engine, conn, Mock(), log_path=log_path, roi_resolver=self.resolver,
                                  auto_calibrator=self.manager)
            with (patch.object(watcher.detector, "scores", return_value={"batch": 0}),
                  patch.object(watcher.detector.reader, "read", side_effect=read),
                  patch.object(self.manager, "maybe_calibrate_pack") as auto):
                watcher.update(batch, moment)
                currency = watcher.detector.last_discovered_rois["pack_reward_currency"]
                self.assertEqual(watcher.detector.read_calibration_roi(batch, "pack_reward_currency", currency), 15)
                auto.assert_not_called()
        log = log_path.read_text(encoding="utf-8")
        self.assertIn("尚未进入选择页", log)
        self.assertIn("识别到多包奖励页", log)
        self.assertEqual(len(self.store.list_profiles()), 1)

    def test_collect_uses_first_summary_rois_immediately(self):
        self.check_collect_first_summary("summary", "16:9")

    def test_collect_reclassifies_squad_out_and_records_first_summary(self):
        self.check_collect_first_summary("squad_out", "4:3")

    def test_first_match_replays_last_alive_hud_and_plays_one_pack_prompt(self):
        from ui_calibration.xp_calibrate import auto_calibrate_xp
        from xp_page import read_rp, read_xp

        size, ratio, language = (1920, 1320), 16 / 11, "en"
        blank = np.full((*size[::-1], 3), 32, np.uint8)
        seed = mock_summary(blank, language=language).profile
        anchor = seed.fields["screen_summary"]

        def profile(page, *fields):
            fingerprint = state.packs_rule_fingerprint() if page == "pack" else PAGE_FINGERPRINTS[page](language)
            return replace(seed, profile_id=f"first-{page}", page_type=page, official_fingerprint=fingerprint,
                           game_aspect=ratio if page != "pack" else None,
                           fields={name: replace(anchor, field=name) for name in fields})

        for page, name in (("lobby", "lobby_screen"), ("summary", "screen_summary")):
            self.store.save(profile(page, name))
        hud_profile = profile("hud", "hud_own_legend", "hud_top_right")
        self.assertFalse(self.resolver.resolve_hud(size, language, ratio).active)
        legends = LegendDetector()
        key, portrait = next(iter(legends.raw.items()))
        cfg = legends.cfg
        alive = blank.copy()
        paste_template(alive, portrait, cfg["face_box"], cfg["base_resolution"], cfg["anchor"], ratio)
        latest = alive.copy()
        latest[0, 0] = 93
        xp_frame = blank.copy()
        xp_engine = MarkerOCR()
        xp_boxes = official_xp_boxes(size, language, ratio, NO_BARS)
        for name, value in {**NUMBERS, "progress": "250 RP", "next_rank": "NEXT RANK: PLATINUM I"}.items():
            box = xp_boxes[name]
            xp_engine.mark(xp_frame, box["alternates"][0] if name == "progress" else box, value, top=0.23)
        frames = {"存活": alive, "末帧": latest, "经验值页": xp_frame}

        def manager(*, engine, on_milestone, log, **kwargs):
            self.manager.engine = engine
            self.manager.on_milestone = on_milestone
            self.manager.log = log
            return self.manager

        def fit_hud(samples, **kwargs):
            self.assertEqual(FakeCamera.showing, "大厅")
            np.testing.assert_array_equal(samples[-1], latest)
            self.assertFalse(self.store.list_profiles("hud"))
            return SimpleNamespace(mode="auto", profile=hud_profile)

        def top_snip(hud, frame):
            self.assertEqual(FakeCamera.showing, "大厅")
            expected = self.resolver.resolve_hud(size, language, ratio)
            self.assertTrue(expected.active)
            self.assertEqual(hud.field_rois, expected.field_rois)
            self.assertEqual(frame[0, 0, 0], 93)
            return "末帧右上角"

        def fit_xp(frame, *, language, aspect, bars, **kwargs):
            if FakeCamera.showing != "经验值页":
                return SimpleNamespace(mode="assisted", profile=None)
            calibrated = auto_calibrate_xp(frame, language=language, aspect=aspect, bars=bars, engine=xp_engine)
            self.assertEqual(calibrated.mode, "auto", calibrated.to_dict())
            return calibrated

        def read_first_rp(engine, frame, cfg, *, field_rois):
            self.assertIs(frame, xp_frame)
            resolved = self.resolver.resolve_xp(size, language, ratio)
            self.assertTrue(resolved.active)
            self.assertEqual(field_rois, resolved.field_rois)
            self.assertEqual(FakeCamera.showing, "经验值页")
            return read_rp(xp_engine, frame, cfg, field_rois)

        values = dict(squads_left=4, kills=6, assists=3, participation=2, damage=1275, rp_delta=89)

        def update_packs(*args, **kwargs):
            if FakeCamera.showing != "奖励":
                return
            self.assertTrue(build_calibration_status(self.store, self.state_path)["prompt_pack_after_match"])
            pack = profile("pack", "pack_button", "pack_single_anchor")
            self.store.save(pack)
            self.manager._record_calibrated("pack", pack, self.resolver.resolve_summary(size, language, ratio),
                                            self.resolver.resolve_pack(size, aspect=ratio))

        with ExitStack() as stack:
            for context in (
                patch.object(live_collect, "RoiResolver", return_value=self.resolver),
                patch.object(live_collect, "LiveCalibrationManager", side_effect=manager),
                patch.object(game_lang, "choice", return_value=language),
                patch.object(screens, "load_template", return_value=None),
                patch("ui_calibration.live_auto.fullscreen_video_size", return_value=size),
                patch.object(screens.GameScreens, "detect", lambda *args: {
                    "开局": "match_start", "出局": "squad_out", "大厅": "lobby"}.get(FakeCamera.showing)),
                patch.object(live_collect, "read_match_start", return_value={"mode": "ranked", "map": None, "raw_map": ""}),
                patch.object(live_collect.Hud, "own_legend", lambda hud, frame: key if hud.field_rois else None),
                patch.object(live_collect.Hud, "mate_legends", return_value=[key, None]),
                patch.object(live_collect.Hud, "own_name_snip", return_value="Player"),
                patch.object(live_collect.Hud, "mate_name_snip", return_value="Teammate"),
                patch.object(live_collect.Hud, "read_name", lambda hud, snip, *args: snip),
                patch.object(live_collect.Hud, "top_snip", top_snip),
                patch.object(live_collect.Hud, "read_top", return_value=(values, {"ranked_rp": 0.99}, set(values))),
                patch.object(live_collect.PackWatcher, "update", side_effect=update_packs),
                patch.object(live_collect.SoundCues, "_cue"),
                patch.object(live_collect.sounds, "enabled", return_value=True),
                patch.object(live_collect.sounds, "play", return_value=True),
                patch.object(live_collect, "read_rp", side_effect=read_first_rp),
                patch.object(live_collect, "read_xp", side_effect=lambda _, *a, **kw: read_xp(xp_engine, *a, **kw)),
                patch("ui_calibration.xp_calibrate.auto_calibrate_xp", side_effect=fit_xp),
                patch("ui_calibration.hud_calibrate.auto_calibrate_hud", side_effect=fit_hud),
            ):
                stack.enter_context(context)
            read, play, read_first_xp = live_collect.Hud.read_top, live_collect.sounds.play, live_collect.read_rp
            sequence = ["开局", *(["存活"] * 10), "末帧", "出局", "经验值页", "经验值页", "大厅", "大厅", "奖励"]
            rows, _, logs = run_collect(sequence, lambda label: frames.get(label, blank), match_interval=0.31)

        read.assert_called_once_with("末帧右上角")
        self.assertEqual(read_first_xp.call_count, 1, "\n".join(logs))
        play.assert_has_calls([call("summary"), call("xp")])
        self.assertEqual(play.call_count, 2)
        self.assertEqual(sum("战绩核心 4 页校准已完成" in line for line in logs), 1)
        self.assertEqual(sum("请前往游戏内「组合包」页面" in line for line in logs), 1)
        self.assertEqual(sum("全套页面（战绩 + 开箱）自动适配已完成" in line for line in logs), 1)
        self.assertEqual(sum("重读首局末帧数据并补录本局战绩" in line for line in logs), 1)
        self.assertFalse(build_calibration_status(self.store, self.state_path)["prompt_pack_after_match"])
        self.assertEqual(self.manager._hud_frames, [])
        self.assertIsNone(self.manager._hud_last_frame)
        row, = rows
        self.assertEqual(tuple(row[name] for name in ("kills", "assists", "participation", "damage", "rp_delta")),
                         (6, 3, 2, 1275, 10))
        self.assertEqual(tuple(row[name] for name in ("rank_tier", "rank_division", "rank_progress")), ("白金", "II", 250))
        self.assertEqual((row["legend"], row["player_name"]), (legends.name(key), "Player"))
        with closing(storage.connect(fake_game.last_db)) as conn:
            self.assertCountEqual([reading["value"] for reading in storage.readings_of(conn, row["match_id"], "rp_delta")],
                                  [89, 10])
            mate, = storage.teammates_of(conn, row["match_id"])
            self.assertEqual((mate["name"], mate["legend"]), ("Teammate", legends.name(key)))

    def check_collect_first_summary(self, initial_screen, aspect):
        frame, template, _, _, _ = summary_image(language="en")
        blank = np.zeros_like(frame)
        images = {"开局": blank, "对局": blank, "总结候选": frame, "总结": frame, "大厅": blank}
        loaded_template = screens.load_template
        first_summary_box = []
        record_summary = live_collect.read_summary
        ratio = game_aspect.CHOICES[aspect]
        self.observe(blank, aspect=ratio)
        seed = mock_summary(blank, language="en").profile
        lobby = replace(seed, profile_id="auto-lobby-1920x1080-en", page_type="lobby",
                        fields={"lobby_screen": replace(seed.fields["screen_summary"], field="lobby_screen")},
                        official_fingerprint=PAGE_FINGERPRINTS["lobby"]("en"))
        with patch("ui_calibration.lobby_calibrate.auto_calibrate_lobby",
                   return_value=SimpleNamespace(mode="auto", profile=lobby)):
            self.manager.maybe_calibrate_lobby(blank, screen=None, language="en", now_ts=0)
            self.assertTrue(self.manager.maybe_calibrate_lobby(blank, screen=None, language="en", now_ts=1).active)

        def detect(detector, image):
            return {"开局": "match_start", "总结候选": initial_screen, "总结": "summary",
                    "大厅": "lobby"}.get(FakeCamera.showing)

        def read_summary(*args, **kwargs):
            first_summary_box.append(kwargs.get("roi_overrides"))
            return record_summary(*args, **kwargs)

        def manager(*, engine, **kwargs):
            self.manager.engine = engine
            return self.manager

        with (patch.object(live_collect, "RoiResolver", return_value=self.resolver),
              patch.object(live_collect, "LiveCalibrationManager", side_effect=manager),
              patch.object(game_lang, "choice", return_value="en"),
              patch.object(layout, "game_aspect", return_value=ratio),
              patch.object(screens.GameScreens, "detect", detect),
              patch.object(screens, "load_template", side_effect=lambda name, lang: template
                           if (name, lang) == ("summary", "en") else loaded_template(name, lang)),
              patch.object(live_collect, "read_summary", side_effect=read_summary),
              patch.object(self.manager, "maybe_calibrate_summary", wraps=self.manager.maybe_calibrate_summary) as probe,
              patch.object(auto_calibrate, "auto_calibrate_summary", wraps=auto_calibrate.auto_calibrate_summary) as auto):
            candidates = ["总结候选"] * (2 if initial_screen == "squad_out" else 1)
            sequence = ["开局", "对局", "对局", *candidates, "大厅", "总结"]
            rows, _, _ = run_collect(sequence, images.get, game_aspect=aspect)
        self.assertEqual(auto.call_count, 1)
        self.assertIsNone(auto.call_args.kwargs["aspect"])
        if initial_screen == "squad_out":
            self.assertEqual(sum(call.kwargs["screen"] == "squad_out" for call in probe.call_args_list), 2)
        saved, = self.store.list_profiles("summary")
        self.assertTrue(saved.verified)
        self.assertIsNone(saved.game_aspect)
        self.assertFalse(self.resolver.resolve_summary(HD, "en", 16 / 11).active)
        for runtime_aspect in (4 / 3, 16 / 9, 21 / 9):
            resolved = self.resolver.resolve_summary(HD, "en", runtime_aspect)
            self.assertTrue(resolved.active)
        self.assertEqual(first_summary_box, [resolved.field_rois, resolved.field_rois])
        self.assertEqual([(row["placement"], row["kills"], row["damage"]) for row in rows], [(4, 3, 1250)])

    def test_unknown_summary_probe_stability_cooldown_and_match_gate(self):
        frame = np.full((1320, 1920, 3), 45, dtype=np.uint8)
        self.enterContext(patch.multiple(layout, _game_aspect=None, _bars=None))
        self.manager.on_frame(frame, language="en")
        self.assertEqual(self.logs.pop(), "检测到非官方适配画面比例 16:11，请打 1 把排位赛自动完成全页面适配")

        def probe(at, image=frame, in_match=False):
            return self.manager.maybe_calibrate_summary(image, screen=None, in_match=in_match, language="en", now_ts=at)

        assisted = auto_calibrate.AutoCalibrationResult("assisted", None, (0, 0, 1920, 1320))
        assisted.uncertain_fields = ["placement", "damage"]
        assisted.validation["fields"] = {"placement": {"label": "名次", "raw": "玩家名"}, "damage": {"label": "伤害"}}
        with patch.object(auto_calibrate, "auto_calibrate_summary", side_effect=[
                assisted, assisted, assisted, mock_summary(frame, language="en")]) as auto:
            self.assertIsNone(probe(0, in_match=True))
            self.assertIsNone(probe(1))
            self.assertIsNone(probe(2, frame + 3))
            auto.assert_not_called()
            self.assertIsNone(probe(3, frame + 3))
            self.assertIsNone(probe(4, frame + 3))
            self.assertEqual(auto.call_count, 1)
            self.assertIsNone(probe(5, frame + 3))
            message = "总结页自动校准暂未通过（需补齐：名次、伤害），稍后重试"
            self.assertEqual(self.logs, [message])
            self.assertIsNone(probe(18, frame + 3))
            self.assertEqual(self.logs, [message, message])
            self.assertTrue(probe(20, frame + 3).active)
            self.assertIsNone(probe(22, frame + 3))
            self.assertEqual(auto.call_count, 4)

    def test_unadapted_fullscreen_isolates_and_calibrates_all_core_pages(self):
        ratio = 16 / 11
        frame = np.full((1440, 2560, 3), 38, dtype=np.uint8)
        seed = mock_summary(frame, language="en").profile
        anchor = seed.fields["screen_summary"]
        pages = (("summary", "screen_summary"), ("lobby", "lobby_screen"),
                 ("xp", "xp_screen"), ("hud", "hud_own_legend"))
        candidates = {}
        old_files = {}
        for page, name in pages:
            candidate = replace(seed, page_type=page, profile_id=f"auto-{page}-2560x1440-en",
                                official_fingerprint=PAGE_FINGERPRINTS[page]("en"),
                                fields={name: replace(anchor, field=name)}, metadata={"fitted_aspect": 4 / 3})
            path = self.store.save(candidate)
            old_files[path] = path.read_bytes()
            candidates[page] = SimpleNamespace(mode="auto", profile=candidate)

        video = self.state_path.with_name("videoconfig.txt")
        config = '"setting.fullscreen" "1"\n"setting.defaultres" "1920"\n"setting.defaultresheight" "1320"\n'
        video.write_text(config, encoding="utf-8")
        clock = [0.0]
        self.manager.clock = lambda: clock[0]
        set_onboarding_dismissed(True, self.state_path)
        self.enterContext(patch.object(game_aspect, "VIDEO_CONFIG", video))
        self.enterContext(patch.object(game_aspect, "choice", return_value=game_aspect.AUTO))
        self.enterContext(patch.multiple(layout, _game_aspect=None, _bars=None))
        with patch.object(game_aspect, "read_video_config", wraps=game_aspect.read_video_config) as read:
            for _ in range(2):
                seen = self.manager.on_frame(frame, language="en", aspect=4 / 3)
            read.assert_called_once()
        self.assertEqual(layout._game_aspect, ratio)
        self.assertEqual(seen["detected_aspect"], ratio)
        self.assertEqual(seen["detected_aspect_label"], "16:11")
        self.assertIs(seen["official_aspect_supported"], False)
        self.assertTrue(seen["auto_calibration_needed"])
        self.assertEqual(seen["ignored_profile_count"], 4)
        self.assertEqual(self.logs, ["检测到非官方适配画面比例 16:11（1920×1320），已将 4 份不匹配的"
                                     "本机校准配置置为不适用，请打 1 把排位赛自动完成全页面适配"])
        self.assertIsNone(self.manager.fitted_geometry(QHD, language="en"))
        pending = build_calibration_status(self.store, self.state_path)
        self.assertTrue(pending["needs_ranked_calibration"] and pending["should_show_onboarding"])
        self.assertCountEqual(pending["pending_core_types"], [page for page, _ in pages])

        with (patch.object(auto_calibrate, "auto_calibrate_summary", return_value=candidates["summary"]) as summary,
              patch("ui_calibration.lobby_calibrate.auto_calibrate_lobby", return_value=candidates["lobby"]),
              patch("ui_calibration.xp_calibrate.auto_calibrate_xp", return_value=candidates["xp"]),
              patch("ui_calibration.hud_calibrate.auto_calibrate_hud", return_value=candidates["hud"]) as hud_auto):
            self.assertTrue(self.manager.maybe_calibrate_summary(frame, screen="summary", in_match=False,
                                                                 language="en").active)
            self.assertEqual(summary.call_args.kwargs["aspect"], ratio)
            self.assertTrue(self.manager.maybe_calibrate_lobby(frame, screen="lobby", language="en").active)
            self.assertTrue(self.manager.maybe_calibrate_xp(frame, screen="xp", language="en").active)
            hud = Mock(spectating=Mock(return_value=False), knocked=Mock(return_value=False))
            self.assertTrue(self.manager.buffer_hud_frame(frame, hud=hud, in_match=True, confirmed_alive=True))
            hud_auto.assert_not_called()
            self.assertTrue(self.manager.maybe_calibrate_buffered_hud().active)

        for page, _ in pages:
            saved = self.store.load(f"auto-{page}-2560x1440-16x11-en")
            self.assertAlmostEqual(saved.game_aspect, ratio, places=6)
        self.assertEqual({path: path.read_bytes() for path in old_files}, old_files)
        self.assertEqual(video.read_text(encoding="utf-8"), config)
        ready = build_calibration_status(self.store, self.state_path)
        self.assertTrue(ready["core_ready"])
        self.assertFalse(ready["needs_ranked_calibration"])
        restarted = LiveCalibrationManager(self.store, state_path=self.state_path, log=self.logs.append)
        restarted.on_frame(frame, language="en", aspect=4 / 3)
        self.assertEqual(self.logs[-1], "检测到非官方适配画面比例 16:11，已切换至该比例的已存校准区域")

        video.write_text(config.replace('"1920"', '"1760"'), encoding="utf-8")
        clock[0] += game_aspect.CHECK_SECONDS
        switched = self.manager.on_frame(frame, language="en", aspect=4 / 3)
        self.assertIs(switched["official_aspect_supported"], True)
        self.assertEqual(switched["detected_aspect_label"], "4:3")
        self.assertEqual(switched["ignored_profile_count"], 0)
        self.assertFalse(self.resolver.resolve_summary(QHD, "en", 4 / 3).active)
        self.assertFalse(switched["auto_calibration_needed"])
        self.assertFalse(switched["resolution_changed"])
        self.assertFalse(switched["official_lobby_verified"])

    def test_collect_applies_fullscreen_aspect_before_screen_detection(self):
        frame = np.full((1440, 2560, 3), 38, dtype=np.uint8)
        stale = mock_summary(frame, language="en").profile
        stale = replace(stale, metadata={"fitted_aspect": 4 / 3})
        self.store.save(stale)
        video = self.state_path.with_name("videoconfig.txt")
        video.write_text('"setting.fullscreen" "1"\n"setting.defaultres" "1920"\n'
                         '"setting.defaultresheight" "1320"\n', encoding="utf-8")
        _, description = game_aspect.from_video_config(video)
        remembered = {f"自动检测（{description}）|2560×1440": {"aspect": 4 / 3, "seen": "大厅", "at": "2026-12-09"}}

        def check(detector, _frame):
            self.assertEqual(layout.game_aspect(), 16 / 11)
            self.assertNotIn("summary", detector.detectors["en"].roi_overrides)
            return "squad_out"

        with (patch.object(game_aspect, "VIDEO_CONFIG", video),
              patch.object(game_aspect, "load_memory", return_value=remembered),
              patch.object(game_aspect, "choice", return_value=game_aspect.AUTO),
              patch.object(game_lang, "choice", return_value="en"),
              patch.object(layout, "game_aspect", side_effect=lambda: layout._game_aspect),
              patch.object(live_collect, "RoiResolver", return_value=self.resolver),
              patch.object(screens.GameScreens, "detect", autospec=True, side_effect=check) as detect,
              patch.object(live_collect.CalibrationAspectWatcher, "verify") as verify):
            _, _, logs = run_collect(["淘汰"], lambda _: frame)
        detect.assert_called_once()
        verify.assert_not_called()
        self.assertTrue(any(message.startswith("检测到非官方适配画面比例 16:11（1920×1320）") for message in logs))
        self.assertFalse(any("之前看游戏画面认出的" in message for message in logs))

    def test_unknown_lobby_and_xp_probe_templates_before_ocr(self):
        ratio = 4 / 3
        margins = (0, 0.05, 0, 0.05)
        blank = np.full((*HD[::-1], 3), 32, np.uint8)
        lobby, xp = blank.copy(), blank.copy()
        engine = MarkerOCR()
        lobby_boxes = official_lobby_boxes(HD, "zh-CN", ratio, margins)
        for field, text in {"lobby_screen": "模式选择", "lobby_panel": ("大师", "16300 RP")}.items():
            engine.mark(lobby, lobby_boxes[field], text)
        xp_boxes = official_xp_boxes(HD, "en", ratio, margins)
        for field, text in NUMBERS.items():
            engine.mark(xp, xp_boxes[field], text, top=0.23)
        self.manager.engine = ocr = Mock(wraps=engine)

        def similarity(detector, frame, name):
            entry = {("zh-CN", "lobby"): lobby_boxes["lobby_screen"], ("en", "xp"): xp_boxes["xp_screen"]}
            expected = {"lobby": lobby, "xp": xp}
            box = entry.get((detector.lang, name))
            if box is None:
                return None
            return float(np.shares_memory(frame, expected[name]) and detector.roi_overrides[name] == box["pixel_roi"])

        self.manager.on_frame(blank, language="zh-CN", aspect=16 / 9, bars=margins, inspect_video_config=False)
        self.assertFalse(self.manager.auto_calibration_active)
        with patch.object(screens.ScreenDetector, "similarity", autospec=True, side_effect=similarity) as template:
            self.assertIsNone(self.manager.maybe_calibrate_xp(xp, screen=None, language="en"))
            template.assert_not_called()
            for page, probe, frame, language in (
                ("lobby", self.manager.maybe_calibrate_lobby, lobby, "zh-CN"),
                ("xp", self.manager.maybe_calibrate_xp, xp, "en"),
            ):
                with self.subTest(page=page):
                    self.manager.reset_page_probe_baseline()
                    ocr.reset_mock()
                    options = dict(screen=None, language=language, bars=margins, aspect=16 / 9)
                    self.assertIsNone(probe(blank, now_ts=0, **options))
                    self.assertIsNone(probe(blank + 10, now_ts=1, **options))
                    self.assertIsNone(probe(blank + 10, now_ts=2, **options))
                    ocr.assert_not_called()
                    checks = template.call_count
                    self.assertIsNone(probe(blank + 10, now_ts=3, **options))
                    self.assertEqual(template.call_count, checks)
                    self.assertIsNone(probe(frame, now_ts=4, **options))
                    resolved = probe(frame, now_ts=5, **options)
                    self.assertTrue(resolved.active)
                    self.assertTrue(self.manager.auto_calibration_active)
                    saved_state = state.load_state(self.state_path)
                    self.assertTrue(saved_state["auto_calibration_needed"])
                    self.assertFalse(saved_state["official_lobby_verified"])
                    self.assertGreater(ocr.call_count, 0)
                    self.assertEqual(self.manager.fitted_geometry(HD, language=language), (ratio, margins))
        seed = mock_summary(blank, language="en")
        field = replace(seed.profile.fields["screen_summary"], field="hud_own_legend")
        hud = replace(seed.profile, profile_id="auto-hud-1920x1080-en", page_type="hud",
                      official_fingerprint=PAGE_FINGERPRINTS["hud"]("en"), fields={field.field: field})
        with (patch.object(auto_calibrate, "auto_calibrate_summary", return_value=seed),
              patch("ui_calibration.hud_calibrate.auto_calibrate_hud",
                    return_value=SimpleNamespace(mode="auto", profile=hud))):
            self.assertTrue(self.manager.maybe_calibrate_summary(
                blank, screen="summary", in_match=False, language="en").active)
            self.assertTrue(self.manager.buffer_hud_frame(blank, hud=Mock(spectating=lambda _: False,
                                                                         knocked=lambda _: False),
                                                          in_match=True, confirmed_alive=True))
            self.assertTrue(self.manager.maybe_calibrate_buffered_hud().active)
        detector, _ = self.pack_detector()
        self.assertEqual(detector.read(pack_image(HD, "chooser")).page, "chooser")
        self.assertTrue(self.resolver.resolve_pack(HD).active)
        restarted = LiveCalibrationManager(self.store, state_path=self.state_path)
        restarted.on_frame(blank, language="en", aspect=16 / 9, inspect_video_config=False)
        self.assertTrue(restarted.auto_calibration_active)
        self.assertEqual(restarted.fitted_geometry(HD, language="en"), (ratio, margins))
        self.assertIsNone(restarted.fitted_geometry(HD, language="zh-TW"))
        self.assertIsNone(restarted.fitted_geometry(QHD, language="en"))

    def test_collect_routes_new_pages_on_the_same_frame_and_reuses_lobby_geometry(self):
        from ui_calibration.page_calibrate import page_result

        ratio, language = 4 / 3, "en"
        geometry = HD, (0, 0, *HD), None
        frame = np.full((*HD[::-1], 3), 32, np.uint8)
        lobby = page_result("lobby", language, geometry, ratio,
                            official_lobby_boxes(HD, language, ratio, NO_BARS), {"lobby_screen"}, ok=True)
        xp = page_result("xp", language, geometry, ratio,
                         official_xp_boxes(HD, language, ratio, NO_BARS), {"xp_screen"}, ok=True)

        def calibrate(result, label):
            return lambda *args, **kwargs: result if FakeCamera.showing == label else SimpleNamespace(
                mode="assisted", profile=None)

        def detect(detector, image):
            if FakeCamera.showing == "开局" and layout.game_aspect() == ratio:
                return "match_start"
            return None

        def manager(*, engine, on_milestone, **kwargs):
            self.manager.engine = engine
            self.manager.on_milestone = on_milestone
            return self.manager

        with (patch.object(live_collect, "RoiResolver", return_value=self.resolver),
              patch.object(live_collect, "LiveCalibrationManager", side_effect=manager),
              patch.object(game_lang, "choice", return_value=language),
              patch.object(layout, "game_aspect", side_effect=lambda: layout._game_aspect),
              patch("game_aspect.choice", return_value="auto"),
              patch("game_aspect.current", return_value=(16 / 9, "测试")),
              patch.object(screens.GameScreens, "detect", detect),
              patch.object(self.manager, "maybe_calibrate_summary", return_value=None),
              patch("ui_calibration.lobby_calibrate.auto_calibrate_lobby", side_effect=calibrate(lobby, "大厅2")),
              patch("ui_calibration.xp_calibrate.auto_calibrate_xp", side_effect=calibrate(xp, "经验2")),
              patch.object(live_collect.LobbyWatcher, "update", autospec=True) as lobby_update,
              patch.object(live_collect.ScreenWatcher, "update", autospec=True) as screen_update,
              patch.object(screens.GameScreens, "set_roi_overrides", autospec=True) as screen_roi):
            sequence = ["大厅1", "大厅2", "经验1", "经验2", "开局"]
            _, _, logs = run_collect(sequence, lambda _: frame)
        current_lobby = lobby_update.call_args_list[1]
        self.assertEqual(current_lobby.args[1], "lobby")
        self.assertIn("lobby_screen", current_lobby.kwargs["field_rois"])
        self.assertEqual([result.args[1] for result in screen_update.call_args_list],
                         [None, "lobby", None, "xp", "match_start"])
        self.assertTrue(any("xp_screen" in (result.args[1] or {}) for result in screen_roi.call_args_list))
        self.assertEqual(sum("已沿用已校准的画面比例" in message for message in logs), 1)

    def test_milestones_fire_once_and_full_takes_priority(self):
        callback = self.manager.on_milestone = Mock()
        for size, reward_first in ((HD, False), (QHD, True)):
            frame = np.full((*size[::-1], 3), 38, np.uint8)
            self.observe(frame)
            seed = mock_summary(frame, language="en").profile
            anchor = seed.fields["screen_summary"]

            def save(page, *names):
                fingerprint = (state.packs_rule_fingerprint() if page == "pack" else PAGE_FINGERPRINTS[page]("en"))
                profile = replace(seed, page_type=page, profile_id=f"milestone-{page}-{size[0]}",
                                  official_fingerprint=fingerprint, game_aspect=UNADAPTED if page != "pack" else None,
                                  fields={name: replace(anchor, field=name) for name in names})
                self.store.save(profile, overwrite=True)
                self.manager._record_calibrated(page, profile, self.resolver.resolve_summary(size, "en"),
                                                self.resolver.resolve_pack(size))

            for page, field in (("summary", "screen_summary"), ("lobby", "lobby_screen"), ("xp", "xp_screen")):
                save(page, field)
            save("pack", "pack_button")
            if reward_first:
                save("pack", "pack_button", "pack_reward_grid")
            save("hud", "hud_own_legend")
            self.assertTrue(build_calibration_status(self.store, self.state_path)["core_ready"])
            if not reward_first:
                status = build_calibration_status(self.store, self.state_path)
                self.assertFalse(status["full_ready"])
                save("pack", "pack_button", "pack_single_anchor")
            save("hud", "hud_own_legend")
            status = build_calibration_status(self.store, self.state_path)
            self.assertTrue(status["pack_any_reward_ready"])
            self.assertTrue(status["full_ready"])
            self.assertFalse(status["pack_reward_ready"])
        self.assertEqual(callback.call_args_list, [call("core_ready", HD), call("full_ready", HD), call("full_ready", QHD)])
        restarted_callback = Mock()
        restarted = LiveCalibrationManager(self.store, state_path=self.state_path, on_milestone=restarted_callback)
        restarted.on_frame(frame, language="en", aspect=UNADAPTED, inspect_video_config=False)
        restarted_callback.assert_not_called()

    def test_stretched_chooser_with_overlay_learns_title_and_button(self):
        detector, _ = self.pack_detector()
        frame = pack_image(QHD, "chooser")
        frame[:170, :500] = 38
        for x in range(100, 400, 32):
            frame[124:164, x:x + 14] = 240
        frame[54:62, 100:185] = 240
        frame[58:121, 103:110] = 240
        frame[1200:1204, 1234:1804] = 225
        frame[1316:1320, 1258:1780] = (138, 136, 152)
        self.observe(frame, language="zh-CN")
        with (patch.object(detector, "scores", return_value={"chooser": 0}),
              patch.object(detector.reader, "read_suffixes", side_effect=lambda key, image, **_: (
                  ["开启组合包"] if image.shape[0] == 40 else ["监控开启组合包"]))):
            result = detector.read(frame, aspect=4 / 3)
            self.assertEqual((result.page, result.quantity, result.pack_type), ("chooser", 1, "稀有"))
            title = detector.last_discovered_rois["pack_title"]
            self.assertGreaterEqual(title[1], 120)
            button = detector.last_discovered_rois["pack_button"]
            self.assertGreater(button[2], detector.cfg["button"]["top_width"][1] * QHD[1])
            profile = self.store.load("auto-pack-2560x1440")
            self.assertTrue(profile.fields["pack_title"].verified)
            self.assertTrue(profile.fields["pack_button"].verified)
            self.assertEqual(detector.read(frame, aspect=4 / 3), result)
            self.assertEqual((detector.fast_path_hits, detector.fallback_hits), (1, 1))

    def test_single_anchor_stays_pending_until_button_is_verified(self):
        detector, labels = self.pack_detector()
        self.observe(pack_image(HD, "other"))
        frame, single = (pack_image(QHD, page) for page in ("chooser", "single"))
        self.observe(single)
        self.assertEqual(detector.read(single).page, "single")
        profile = self.store.load("auto-pack-2560x1440")
        self.assertEqual(set(profile.fields), {"pack_single_anchor"})
        self.assertTrue(self.resolver.resolve_pack(QHD).active)
        status = build_calibration_status(self.store, self.state_path)
        self.assertFalse(status["pack_ready"])
        self.assertTrue(status["pack_single_ready"])
        self.assertFalse(status["pack_reward_ready"])
        self.assertIn("奖励货币", status["pack_reward_missing"])
        self.assertFalse(build_calibration_status(self.store, self.state_path, screen_size=HD)["pack_single_ready"])
        self.assertIn("新增或更新：单包标题与剩余数", status["last_event"])
        self.assertTrue(self.observe(single)["resolution_changed"])
        with patch.object(auto_calibrate, "auto_calibrate_summary", side_effect=mock_summary):
            self.assertTrue(self.manager.maybe_calibrate_summary(
                frame, screen="summary", in_match=False, language="en").active)
        self.assertTrue(state.load_state(self.state_path)["resolution_changed"])

        labels["title"], labels["open-button"] = "监控遮住标题", "RESET"
        with patch.object(detector, "scores", return_value={"chooser": 0}):
            self.assertEqual(detector.read(frame).page, "other")
            self.assertEqual(detector.last_discovered_rois, {})
            labels["open-button"] = "开启1个"
            result = detector.read(frame)
        self.assertEqual((result.page, result.quantity, result.pack_type), ("chooser", 1, "稀有"))
        profile = self.store.load(profile.profile_id)
        self.assertEqual(set(profile.fields), {"pack_single_anchor", "pack_button", "pack_type"})
        status = build_calibration_status(self.store, self.state_path)
        self.assertTrue(status["pack_ready"])
        self.assertFalse(status["resolution_changed"])
        with patch.object(detector, "_read_standard", side_effect=AssertionError("无标题时仍须复用已校准按钮")):
            self.assertEqual(detector.read(frame), result)
            labels["open-button"] = "按住打开"
            self.assertTrue(detector.read(frame).holding)
        self.assertEqual(detector.fast_path_hits, 2)

    def test_first_pack_and_incremental_single_then_fast_path(self):
        detector, labels = self.pack_detector()
        chooser, single = (pack_image(HD, page) for page in ("chooser", "single"))
        self.observe(chooser)
        selected = detector.read(chooser)
        self.assertEqual((selected.page, selected.quantity, selected.pack_type), ("chooser", 1, "稀有"))
        first = self.store.load("auto-pack-1920x1080")
        self.assertIsNone(first.game_aspect)
        for aspect in (4 / 3, 16 / 11, 16 / 9):
            self.assertTrue(self.resolver.resolve_pack(HD, aspect=aspect).active)
        self.assertEqual(set(first.fields), {"pack_title", "pack_button", "pack_type"})
        self.assertEqual(detector.read(single).page, "single")
        merged = self.store.load(first.profile_id)
        self.assertEqual(merged.created_at, first.created_at)
        self.assertEqual({name: merged.fields[name] for name in first.fields}, first.fields)
        self.assertTrue(merged.fields["pack_single_anchor"].verified)
        self.assertEqual(detector.fallback_hits, 2)

        reloaded = PackScreenDetector(roi_resolver=RoiResolver(self.store))
        reloaded.reader = detector.reader
        with patch.object(reloaded, "_read_standard", side_effect=AssertionError("已校准区域应直接裁片")):
            self.assertEqual(reloaded.read(chooser), selected)
            self.assertEqual(reloaded.read(single).page, "single")
            labels["open-button"], labels["type"] = "开启1个", "稀有"
            self.assertEqual(reloaded.read(chooser), selected)
            labels["title"] = "PACK REWARDS"
            self.assertEqual(reloaded.read(pack_image(HD, "batch")).page, "batch")
        self.assertEqual((reloaded.fast_path_hits, reloaded.fallback_hits), (4, 0))
        self.assertEqual(detector.read(pack_image(HD, "other")).page, "other")
        self.assertEqual(detector.fallback_hits, 3)

    def test_batch_reward_fields_merge_with_chooser_and_record_readiness(self):
        detector, labels = self.pack_detector()
        chooser, reward = (pack_image(QHD, page) for page in ("chooser", "batch"))
        self.observe(chooser)
        self.assertEqual(detector.read(chooser).page, "chooser")
        first = self.store.load("auto-pack-2560x1440")
        for n, count in enumerate((5, 3)):
            for i in range(count):
                x, y = 76 + i * 146, 220 + n * 128
                cv2.rectangle(reward, (x, y), (x + 128, y + 112), (240, 240, 240), 3)
        reward[482:500, 100:325] = 240
        reward[1260:1284, 2030:2260] = 240
        reward[1320:1344, 2150:2460] = 240
        labels["title"] = "PACK REWARDS"

        amount = ""

        def read(key, image, **_):
            return {"reward-item": "道具文字", "reward-currency": amount}.get(key[0], "") if image.size else ""

        with (patch.object(detector.reader, "read", side_effect=read),
              patch.object(self.manager, "_probe_due", return_value=True)):
            self.assertEqual(detector.read(reward).page, "batch")
            status = build_calibration_status(self.store, self.state_path)
            self.assertFalse(status["pack_reward_ready"])
            self.assertEqual(status["pack_reward_missing"], ["奖励货币"])
            self.assertIn("新增或更新：组合包奖励标题、奖励格子、选中物品、神话奖励文字", status["last_event"])
            self.assertIn("批量奖励页仍缺：奖励货币", status["last_event"])
            self.assertEqual(self.logs[-1], status["last_event"])
            log_count = len(self.logs)
            self.assertEqual(detector.read(reward).page, "batch")
            self.assertEqual(len(self.logs), log_count)
            amount = "REWARD CURRENCY 0"
            self.assertEqual(detector.read(reward).page, "batch")
        merged = self.store.load(first.profile_id)
        self.assertEqual({name: merged.fields[name] for name in first.fields}, first.fields)
        self.assertTrue(set(state.PACK_REWARD_REQUIRED_FIELDS) <= merged.fields.keys(), set(merged.fields))
        status = build_calibration_status(self.store, self.state_path)
        self.assertTrue(status["pack_reward_ready"])
        self.assertEqual(status["pack_reward_missing"], [])
        self.assertTrue(status["last_event"].endswith("新增或更新：奖励货币"))
        with patch.object(detector, "_read_standard", side_effect=AssertionError("奖励标题应走已校准区域")):
            self.assertEqual(detector.read(reward).page, "batch")
        single = np.full_like(reward, 38)
        single[760:1030, 1010:1550] = (35, 35, 190)
        single[860:883, 1100:1400] = 245
        detector.last_discovered_rois.clear()
        with patch.object(detector.reader, "read", return_value="HEIRLOOM SHARDS"):
            added = self.manager.maybe_calibrate_pack(single, detector, Screen("single", heirloom=True))
        self.assertEqual(set(added.pack_heirloom_rois), {"batch", "single"})
        self.assertNotEqual(added.pack_heirloom_rois["batch"], added.pack_heirloom_rois["single"])
        self.assertEqual(self.store.load(merged.profile_id).fields, merged.fields)
        self.assertTrue(state.load_state(self.state_path)["last_event"].endswith("新增或更新：神话奖励文字"))

    def test_new_readiness_keeps_summary_and_chooser_onboarding_contract(self):
        frame = np.full((*HD[::-1], 3), 38, np.uint8)
        self.observe(frame)
        self.store.save(replace(mock_summary(frame, language="en").profile, game_aspect=UNADAPTED))
        detector, _ = self.pack_detector()
        detector.read(pack_image(HD, "chooser"))
        status = build_calibration_status(self.store, self.state_path)
        self.assertTrue(status["both_ready"])
        self.assertFalse(status["all_ready"])
        self.assertEqual(status["pending_types"], [])
        for page, name in (("lobby", "lobby_screen"), ("xp", "xp_screen"), ("hud", "hud_own_legend")):
            profile = mock_summary(frame, language="en").profile
            field = replace(profile.fields["screen_summary"], field=name)
            self.store.save(replace(profile, profile_id=f"status-{page}", page_type=page, fields={name: field},
                                    official_fingerprint=PAGE_FINGERPRINTS[page]("en"), game_aspect=UNADAPTED))
        pack = self.store.load("auto-pack-1920x1080")
        seed = pack.fields["pack_title"]
        self.store.save(replace(pack, fields={**pack.fields, **{
            name: replace(seed, field=name) for name in state.PACK_REWARD_REQUIRED_FIELDS}}))
        status = build_calibration_status(self.store, self.state_path)
        self.assertTrue(status["all_ready"])
        for page in ("lobby", "xp", "hud"):
            self.assertTrue(status[f"{page}_ready"])
            self.assertEqual(status[f"{page}_sizes"], [list(HD)])

    def test_pack_resolver_matches_exact_environment_and_rule_version(self):
        detector, _ = self.pack_detector()
        frame = pack_image(HD, "chooser")
        self.observe(frame)
        detector.read(frame)
        self.assertTrue(self.resolver.resolve_pack(HD, bars=(0, 2 / HD[1], 0, 0), language="zh-TW").active)
        self.assertFalse(self.resolver.resolve_pack(HD, bars=(0, 3 / HD[1], 0, 0)).active)
        self.assertFalse(self.resolver.resolve_pack(QHD).active)
        with patch("ui_calibration.resolver.packs_rule_fingerprint", return_value="0" * 64):
            self.assertFalse(self.resolver.resolve_pack(HD).active)

    def test_resolution_switch_preserves_old_profile_bytes(self):
        detector, _ = self.pack_detector()

        def summary(frame):
            return self.manager.maybe_calibrate_summary(frame, screen="summary", in_match=False, language="en")

        first, second = (pack_image(size, "chooser") for size in (HD, QHD))
        with (patch.object(auto_calibrate, "auto_calibrate_summary", side_effect=mock_summary) as auto,
              patch.object(migration, "revalidate_migrated_profile", return_value=SimpleNamespace(ok=False)) as migrate):
            self.assertFalse(self.observe(first)["resolution_changed"])
            self.assertTrue(summary(first).active)
            self.assertEqual(detector.read(first).page, "chooser")
            old_files = {path: path.read_bytes() for path in (self.store.root / "profiles").glob("*.json")}
            self.assertEqual(len(old_files), 2)
            changed = self.observe(second)
            self.assertTrue(changed["resolution_changed"])
            self.assertEqual(changed["previous_screen_size"], list(HD))
            self.assertIn("待重新校准", changed["last_event"])
            self.assertTrue(summary(second).active)
            self.assertTrue(state.load_state(self.state_path)["resolution_changed"])
            migrate.assert_called_once()
            self.assertEqual(migrate.call_args.args[0].resolution, QHD)
            self.assertEqual(detector.read(second).page, "chooser")
            status = build_calibration_status(self.store, self.state_path)
            self.assertTrue(status["both_ready"])
            self.assertFalse(status["resolution_changed"])
            self.assertEqual(status["summary_sizes"], [list(HD), list(QHD)])
            self.assertEqual(status["pack_sizes"], [list(HD), list(QHD)])
            self.assertEqual(state.load_state(self.state_path)["last_screen_size"], list(QHD))
            self.assertFalse(self.observe(first)["resolution_changed"])
            self.assertIsNone(summary(first))
            self.assertEqual(detector.read(first).quantity, 1)
            self.assertEqual(detector.fast_path_hits, 1)
            self.assertEqual(auto.call_count, 2)
            self.assertEqual({path: path.read_bytes() for path in old_files}, old_files)
            restarted = LiveCalibrationManager(self.store, state_path=self.state_path)
            self.assertFalse(restarted.on_frame(second, aspect=UNADAPTED, inspect_video_config=False)["resolution_changed"])
            self.assertIn("已切换", state.load_state(self.state_path)["last_event"])

    def test_state_defaults_dynamic_path_and_light_import(self):
        status = build_calibration_status(self.store, self.state_path)
        for key in ("auto_calibration_needed", "official_lobby_verified", "official_native_active",
                    "should_show_onboarding", "needs_ranked_calibration", "prompt_pack_after_match"):
            self.assertFalse(status[key], key)
        self.assertEqual(status["pending_types"], ["summary", "pack"])
        with patch("paths.DATA_DIR", self.state_path.parent):
            set_onboarding_dismissed(True)
            dynamic = self.state_path.parent / "ui_calibration" / "state.json"
            self.assertTrue(state.load_state(dynamic)["onboarding_dismissed"])
            self.assertFalse(build_calibration_status(self.store)["should_show_onboarding"])
            dynamic.write_text("{损坏", encoding="utf-8")
            self.assertEqual(state.load_state(), state.load_state(self.state_path))
            dynamic.write_text('{"last_screen_size":[1920,1080],"detected_aspect":1.7777777778,'
                               '"official_aspect_supported":true,"resolution_changed":true}', encoding="utf-8")
            old = build_calibration_status(self.store)
            self.assertTrue(old["official_native_active"])
            self.assertFalse(old["should_show_onboarding"])
            self.assertFalse(old["resolution_changed"])
            self.assertFalse(old["official_lobby_verified"])
        script = ("import sys, ui_calibration, ui_calibration.state; "
                  "assert not set(sys.modules) & {'cv2', 'numpy', 'rapidocr', 'onnxruntime', 'dxcam'}")
        subprocess.run([sys.executable, "-c", script], cwd=CODE, check=True)


    def test_migration_projection_error_falls_back_to_auto(self):
        first, second = (np.full((h, w, 3), 38, dtype=np.uint8) for w, h in (HD, QHD))
        self.store.save(replace(mock_summary(first, language="en").profile, game_aspect=UNADAPTED))
        self.observe(second)
        with (patch.object(migration, "migrate_profile", side_effect=CalibrationValidationError("区域越界")),
              patch.object(auto_calibrate, "auto_calibrate_summary", side_effect=mock_summary) as auto):
            result = self.manager.maybe_calibrate_summary(second, screen="summary", in_match=False,
                                                          language="en")
        self.assertTrue(result.active)
        self.assertEqual(auto.call_args.kwargs["aspect"], UNADAPTED)

    def test_verified_migration_short_circuits_full_summary_calibration(self):
        first, second = (np.full((h, w, 3), 38, dtype=np.uint8) for w, h in (HD, QHD))
        self.store.save(replace(mock_summary(first, language="en").profile, game_aspect=UNADAPTED))

        def validate(candidate, *_args, **kwargs):
            self.assertFalse(kwargs["save_if_valid"])
            fields = {name: replace(item, verified=True) for name, item in candidate.fields.items()}
            return SimpleNamespace(ok=True, profile=replace(candidate, fields=fields, verified=True))

        with (patch.object(migration, "revalidate_migrated_profile", side_effect=validate) as migrate,
              patch.object(auto_calibrate, "auto_calibrate_summary") as auto):
            self.observe(second)
            resolved = self.manager.maybe_calibrate_summary(second, screen="summary", in_match=False, language="en",
                                                            aspect=UNADAPTED)
            self.assertTrue(resolved.active)
            migrate.assert_called_once()
            auto.assert_not_called()
        profiles = self.store.list_profiles("summary")
        self.assertEqual({p.resolution for p in profiles}, {HD, QHD})
        saved = self.store.load(resolved.profile_ids[0])
        self.assertEqual(saved.metadata["migrated_from"], "summary-1920x1080")
        self.assertAlmostEqual(saved.game_aspect, UNADAPTED, places=6)


def main():
    tests = unittest.defaultTestLoader.loadTestsFromTestCase(LiveAutoTests)
    return unittest.TextTestRunner(verbosity=2).run(tests).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
