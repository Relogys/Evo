"""验证总结页迁移、真实 OCR 重验证和运行期保护，截图来自程序合成。"""

import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from fake_game import CODE

import cv2
import numpy as np

import game_lang
import live_collect
import ocr
import storage
from test_ui_calibration_anchors import summary_image
from ui_calibration import (CalibrationValidationError, ProfileStore, RoiResolver, content_rect_to_bars,
                            normalized_to_image)
from ui_calibration.auto_calibrate import auto_calibrate_summary
from ui_calibration.migration import check_profile_validity, migrate_profile, revalidate_migrated_profile
from ui_calibration.resolver import FAILURE_THRESHOLD

SIZE = (1920, 1080)


class MigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cv2.setNumThreads(1)
        cls.engine = staticmethod(ocr.create_engine(ocr.SMALL_CROP_PARAMS))
        frame, template, _, _, _ = summary_image(language="zh-CN")
        with patch("screens.load_template", return_value=template):
            result = auto_calibrate_summary(frame, cls.engine, "zh-CN", profile_id="original")
        if result.mode != "auto":
            raise AssertionError("合成总结页未能生成已验证的原始校准")
        cls.baseline = replace(result.profile, source="manual")

    def setUp(self):
        self.store = ProfileStore(self.enterContext(tempfile.TemporaryDirectory(prefix="evo-migration-")))
        self.baseline_path = self.store.save(self.baseline)
        self.original_bytes = self.baseline_path.read_bytes()

    def test_six_validity_triggers(self):
        profile = self.baseline
        original = {"resolution": SIZE, "language": "zh-CN", "game_aspect": 16 / 9,
                    "official_fingerprint": profile.official_fingerprint}
        self.assertTrue(check_profile_validity(profile, **original).valid)
        cases = (
            ({"resolution": (2560, 1440)}, "resolution_changed"),
            ({"game_aspect": 16 / 10}, "aspect_changed"),
            ({"bars": (0, 0.006, 0, 0)}, "bars_changed"),
            ({"language": "en"}, "language_changed"),
            ({"official_fingerprint": "f" * 64}, "official_config_updated"),
            ({"consecutive_failures": FAILURE_THRESHOLD}, "consecutive_failures"),
        )
        for overrides, reason in cases:
            with self.subTest(reason=reason):
                check = check_profile_validity(profile, **{**original, **overrides})
                self.assertEqual((check.valid, check.can_migrate, check.reasons), (False, True, [reason]))
                self.assertTrue(check.messages[0])
        combined = dict(original, **{key: value for overrides, _ in cases for key, value in overrides.items()})
        self.assertEqual(check_profile_validity(profile, **combined).reasons, [reason for _, reason in cases])
        self.assertTrue(check_profile_validity(profile, SIZE, "zh-CN", 16 / 9 + 0.009,
                                               (0.005, 0, 0, 0), consecutive_failures=2).valid)
        self.assertEqual(check_profile_validity(replace(profile, game_aspect=None), SIZE, "zh-CN", 4 / 3).reasons,
                         ["aspect_changed"])
        self.assertFalse(check_profile_validity(replace(profile, page_type="xp"), SIZE, "en").can_migrate)
        self.assertFalse(check_profile_validity(profile, SIZE, "zh-CN", consecutive_failures=1,
                                                failure_threshold=1).valid)

    def test_cross_environment_migration_and_save(self):
        cases = (
            ((2560, 1440), "en", None),
            ((2560, 1600), "zh-TW", None),
            ((3440, 1440), "zh-CN", None),
            ((1920, 1440), "en", (0, 120, 1920, 1200)),
            ((3440, 1440), "zh-TW", (440, 0, 2560, 1440)),
        )
        original = self.baseline
        for i, (size, language, content) in enumerate(cases):
            with self.subTest(size=size, language=language, content=content):
                # 将原始锚点的平移按目标环境基准比例缩放。
                bars = content_rect_to_bars(size, content) if content else None
                candidate = migrate_profile(original, size, language, new_bars=bars, new_profile_id=f"moved-{i}")
                self.assertEqual((candidate.source, candidate.verified), ("assisted", False))
                self.assertTrue(all(not f.verified and not f.user_confirmed for f in candidate.fields.values()))
                scale = min((content or (0, 0, *size))[2] / 1920, (content or (0, 0, *size))[3] / 1080)
                frame, template, _, _, bounds = summary_image(
                    size, language=language, content=content, center=(1, 1, 61 * scale, 43 * scale),
                    right=(1, 1, -35 * scale, -19 * scale), banner=(22 * scale, 28 * scale))
                with patch("screens.load_template", return_value=template):
                    outcome = revalidate_migrated_profile(candidate, frame, self.engine, store=self.store,
                                                         refine=False)
                self.assertTrue(outcome.ok and outcome.saved, (outcome.reasons, outcome.warnings, outcome.validation))
                self.assertEqual(outcome.preserved_profile_id, original.profile_id)
                self.assertEqual(self.store.load(candidate.profile_id), outcome.profile)
                self.assertTrue(outcome.profile.verified)
                self.assertFalse(candidate.verified)
                for field in candidate.fields.values():
                    x, y, w, h = normalized_to_image(field.normalized_roi, size)
                    left, top, cw, ch = bounds
                    self.assertGreaterEqual(x + 1e-6, left)
                    self.assertGreaterEqual(y + 1e-6, top)
                    self.assertLessEqual(x + w, left + cw + 1e-6)
                    self.assertLessEqual(y + h, top + ch + 1e-6)
                original = outcome.profile
        self.assertEqual(len(self.store.list_profiles()), len(cases) + 1)
        self.assertEqual(self.baseline_path.read_bytes(), self.original_bytes)

    def test_lost_fields_and_failed_migration_preserve_bytes(self):
        candidate = migrate_profile(self.baseline, SIZE, "en")
        frame, template, truth, _, _ = summary_image()
        occluded = frame.copy()
        x, y, w, h = truth["damage"]
        occluded[y:y + h, x:x + w] = 38
        unrelated = np.full_like(frame, 52)
        mismatched = summary_image(center=(1, 1, 380, 110))[0]
        for label, img, uncertain in (("错误页面", unrelated, "screen_summary"), ("遮挡", occluded, "damage"),
                                       ("布局不匹配", mismatched, "kda")):
            with self.subTest(label=label), patch("screens.load_template", return_value=template):
                outcome = revalidate_migrated_profile(candidate, img, self.engine, store=self.store)
                self.assertEqual((outcome.ok, outcome.saved, outcome.profile), (False, False, None))
                self.assertIn(uncertain, outcome.validation["uncertain_fields"])
                self.assertTrue(outcome.reasons and outcome.warnings)
                self.assertEqual(self.store.list_profiles(), [self.baseline])
                self.assertEqual(self.baseline_path.read_bytes(), self.original_bytes)
                self.assertFalse(self.store.list_backups())

    def test_rejects_invented_side_bars_on_full_frame(self):
        frame, _, _, _, bounds = summary_image(language="zh-CN")
        self.assertEqual(bounds, (0, 0, *SIZE))
        for width in (3, 4, 6):
            with self.subTest(width=width):
                bars = content_rect_to_bars(SIZE, (width, 0, SIZE[0] - 2 * width, SIZE[1]))
                candidate = migrate_profile(self.baseline, SIZE, "zh-CN", new_bars=bars)
                outcome = revalidate_migrated_profile(candidate, frame, self.engine, store=self.store)
                self.assertEqual((outcome.ok, outcome.saved, outcome.reasons), (False, False, ["bars_changed"]))
                self.assertIsNone(outcome.profile)
                self.assertEqual(self.store.list_profiles(), [self.baseline])
                self.assertEqual(self.baseline_path.read_bytes(), self.original_bytes)
                self.assertFalse(self.store.list_backups())

    def test_refinement_champion_and_save_collision(self):
        candidate = migrate_profile(self.baseline, SIZE, "en")
        frame, template, _, _, _ = summary_image(center=(1, 1, 89, 88), champion=True,
                                                 missing=("placement", "squad_kills"))
        with patch("screens.load_template", return_value=template):
            direct = revalidate_migrated_profile(candidate, frame, self.engine, refine=False)
            self.assertFalse(direct.ok)
            refined = revalidate_migrated_profile(candidate, frame, self.engine, store=self.store, save_if_valid=False)
            self.assertTrue(refined.ok, (refined.warnings, refined.validation))
            self.assertFalse(refined.saved)
            self.assertEqual(refined.validation["champion_placement"], 1)
            self.assertFalse(refined.profile.fields["placement"].verified)
            self.assertNotEqual(refined.profile.fields["damage"].base_roi, candidate.fields["damage"].base_roi)
            occupied = self.store.save(replace(self.baseline, profile_id=candidate.profile_id))
            before = occupied.read_bytes()
            collision = revalidate_migrated_profile(candidate, frame, self.engine, store=self.store)
            self.assertEqual((collision.ok, collision.saved, collision.reasons), (False, False, ["profile_id_conflict"]))
            self.assertEqual(occupied.read_bytes(), before)
        with self.assertRaises(CalibrationValidationError):
            migrate_profile(self.baseline, SIZE, "en", new_profile_id=self.baseline.profile_id.upper())
        self.assertEqual(self.baseline_path.read_bytes(), self.original_bytes)

    def test_runtime_watcher_falls_back_and_hot_reloads(self):
        now = datetime.fromisoformat("2026-12-06T12:00:00")
        cfg = game_lang.load("summary.json", "zh-CN")
        resolver = RoiResolver(self.store)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        post, log, refresh = Mock(info={}, match_id=None), Mock(), Mock()
        conn = storage.connect(self.store.root / "test.db")
        self.addCleanup(conn.close)
        watcher = live_collect.SummaryWatcher(self.engine, cfg, conn, post, self.store.root, log, 10,
                                             roi_resolver=resolver, on_roi_fallback=refresh)

        def readings(_engine, _frame, _cfg, *, memo, roi_overrides):
            values = {name: {"value": 1, "status": "ok", "score": 1, "label": name, "raw": "1"}
                      for name in cfg["fields"]}
            values.update(placement={**values["placement"], "value": placement}, kda={**values["kda"], "value": (1, 0, 0)},
                          survival_time={**values["survival_time"], "value": "1:01"})
            values["damage"].update(value=None if roi_overrides and bad else 120,
                                    status="not_found" if roi_overrides and bad else "ok")
            return values, live_collect.summary_problems(values)

        with (patch("live_collect.read_summary", side_effect=readings) as read,
              patch("live_collect.detect_mode", return_value=None), patch("live_collect.save_png"),
              patch("layout.game_aspect", return_value=16 / 9), patch("layout.bars", return_value=None)):
            for placement, bad in enumerate((True, True, False, True, True, True), start=2):
                watcher.update(True, frame, now)
                watcher.update(True, frame, now)
                watcher.update(False, frame, now)
                self.assertIsNotNone(read.call_args.kwargs["roi_overrides"])
                self.assertEqual(resolver.suspended_profiles, {"original"} if placement == 7 else set())
                now += timedelta(minutes=3)
            refresh.assert_called_once()
            self.assertTrue(any("连续 3 局" in args[0] for args, _ in log.call_args_list))
            self.assertEqual(self.baseline_path.read_bytes(), self.original_bytes)
            self.assertFalse(resolver.resolve_page("summary", SIZE).active)
            watcher.update(True, frame, now)
            self.assertIsNone(read.call_args.kwargs["roi_overrides"])
            watcher.update(False, frame, now)
            self.store.save(replace(self.baseline, metadata={"repaired": True}))
            watcher.update(True, frame, now)
            self.assertIsNotNone(read.call_args.kwargs["roi_overrides"])
            self.assertFalse(resolver.suspended_profiles)
            self.assertEqual(len(self.store.list_backups()), 1)

    def test_priority_fallback_and_stale_read(self):
        lower = replace(self.baseline, profile_id="lower", source="auto")
        self.store.save(lower)
        resolver = RoiResolver(self.store)
        resolved = resolver.resolve_summary(SIZE)
        for i in range(FAILURE_THRESHOLD):
            self.assertEqual(resolver.record_result(resolved.profile_ids, False), i == FAILURE_THRESHOLD - 1)
        self.assertEqual(resolver.resolve_summary(SIZE).profile_ids, ("lower",))
        current = resolver.resolve_summary(SIZE)
        revision = resolver.revision
        self.store.save(replace(self.baseline, metadata={"repaired": True}))
        self.assertFalse(resolver.record_result(current.profile_ids, False, revision=revision))
        self.assertEqual(resolver.resolve_summary(SIZE).profile_ids, ("original",))
        self.assertFalse(resolver.suspended_profiles)

    def test_light_import(self):
        script = ("import sys, evo_app, panel_app, ui_calibration.migration; "
                  "assert not {'cv2','numpy','rapidocr','onnxruntime','ocr','ui_calibration.validator',"
                  "'ui_calibration.auto_calibrate'} & sys.modules.keys()")
        subprocess.run([sys.executable, "-c", script], cwd=CODE, check=True)


def main():
    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(
        sys.modules[__name__])).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
