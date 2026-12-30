"""验证 HUD 的赛后拟合、存活筛选与对局中零识别采样。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_ui_calibration_lobby import MarkerOCR, NO_BARS

import cv2
import numpy as np

import game_lang
import layout
from hud import Hud, load_hud_template
from legends import LegendDetector
from match_recording import snip_from, snip_state
from ui_calibration import HUD_FIELDS, ProfileStore, RoiResolver, official_hud_boxes
from ui_calibration.geometry import base_to_image
from ui_calibration.hud_calibrate import auto_calibrate_hud
from ui_calibration.live_auto import LiveCalibrationManager
from ui_calibration.page_validator import read_page_fields


def paste_template(frame, piece, roi, base, anchor, ratio):
    x, y, w, h = map(round, base_to_image(roi, frame.shape[1::-1], base, anchor, ratio, NO_BARS))
    frame[y:y + h, x:x + w] = cv2.resize(piece, (w, h))[..., None]


class HudCalibrationTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)
        self.size, self.ratio = (1920, 1080), 4 / 3
        self.frame = np.full((*self.size[::-1], 3), 32, np.uint8)
        self.boxes = official_hud_boxes(self.size, aspect=self.ratio, bars=NO_BARS)
        self.legend_cfg = game_lang.load("legends.json")
        self.hud_cfg = game_lang.load("hud.json")
        self.engine = MarkerOCR()
        self.piece = next(iter(LegendDetector(self.legend_cfg).raw.values()))
        paste_template(self.frame, self.piece, self.legend_cfg["face_box"], self.legend_cfg["base_resolution"],
                       self.legend_cfg["anchor"], self.ratio)
        self.engine.mark(self.frame, self.boxes["hud_squads_left"], "13")
        self.spectate = np.full_like(self.frame, 32)
        spec = self.hud_cfg["spectate"]
        paste_template(self.spectate, load_hud_template("spectate"), spec["template_box"],
                       self.hud_cfg["base_resolution"], spec["anchor"], self.ratio)
        x, y, w, h = self.legend_cfg["face_box"]
        paste_template(self.spectate, self.piece, (x, y - 65, w, h), self.legend_cfg["base_resolution"],
                       self.legend_cfg["anchor"], self.ratio)
        self.knocked = self.frame.copy()
        for name in ("hud_knocked_border", "hud_knocked_name"):
            x, y, w, h = self.boxes[name]["pixel_roi"]
            self.knocked[y:y + h, x:x + w] = (0, 0, 220)

    def test_stretched_hud_with_solo_derived_fields(self):
        result = auto_calibrate_hud(self.frame, engine=self.engine, aspect=16 / 9)
        self.assertEqual(result.mode, "auto", result.to_dict())
        self.assertEqual(result.diagnostics["拟合宽高比"], self.ratio)
        self.assertCountEqual(result.profile.fields, HUD_FIELDS)
        validation = result.validation["fields"]
        self.assertTrue(validation["hud_squads_left"]["verified"])
        self.assertTrue(validation["hud_mate1_face"]["derived"])
        self.assertTrue(validation["hud_kp_row"]["derived"])
        self.assertTrue(validation["hud_own_name"]["derived"])
        with tempfile.TemporaryDirectory() as folder:
            resolver = RoiResolver(ProfileStore(folder))
            resolver.store.save(result.profile)
            rois = resolver.resolve_hud(self.size, aspect=16 / 9).field_rois
            hud = Hud(self.engine, field_rois=rois)
            self.assertIsNotNone(hud.own_legend(self.frame))
            self.assertEqual(hud.read_top(hud.top_snip(self.frame))[0]["squads_left"], 13)
            snip = hud.kp_snip(self.frame)
            restored = snip_from(snip_state(snip), snip.img)
            np.testing.assert_array_equal(restored.crop(snip.box), snip.crop(snip.box))
            self.assertIs(restored.region(snip.box), restored)

    def test_spectating_and_knocked_are_rejected(self):
        engine = Mock(wraps=self.engine)
        for frame, warning in (
            (self.spectate, "检测到观战画面（左下角上移约 65 像素、右上角下移），无法用于校准存活 HUD，请换一张自己存活时的对局截图"),
            (self.knocked, "检测到倒地画面（左下角已变红），请换一张自己存活未倒地时的对局截图"),
        ):
            with self.subTest(warning=warning):
                previous = layout.game_aspect(), layout.bars()
                result = auto_calibrate_hud(frame, engine=engine, aspect=16 / 9, bars=NO_BARS)
                self.assertEqual((layout.game_aspect(), layout.bars()), previous)
                self.assertEqual(result.mode, "assisted")
                self.assertFalse(result.validation["ok"])
                self.assertFalse(result.profile.verified)
                self.assertEqual(result.warnings, [warning])
                self.assertEqual(result.profile.metadata["fitted_aspect"], self.ratio)
                if frame is self.spectate:
                    self.assertTrue(result.validation["fields"]["hud_spectate"]["verified"])
                    self.assertTrue(result.profile.fields["hud_spectate"].verified)
        engine.assert_not_called()
        self.assertEqual(auto_calibrate_hud((self.spectate, self.knocked, self.frame), engine=self.engine).mode, "auto")

    def test_buffer_is_bounded_and_runs_ocr_only_after_match(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = ProfileStore(root)
            engine = Mock(wraps=self.engine)
            hud = Hud(engine)
            manager = LiveCalibrationManager(store, engine=engine, state_path=root / "state.json")
            with (patch.object(store, "revision_token", side_effect=AssertionError("对局中读取配置仓库")),
                  patch.object(store, "save", side_effect=AssertionError("对局中保存配置")),
                  patch("ui_calibration.hud_calibrate.auto_calibrate_hud",
                        side_effect=AssertionError("对局中拟合 HUD"))):
                def buffer(frame, tick, **opts):
                    return manager.buffer_hud_frame(frame, hud=hud, now_ts=tick, aspect=16 / 9, **opts)

                self.assertFalse(buffer(self.frame, 0, in_match=False))
                self.assertFalse(buffer(self.spectate, 0, in_match=True))
                self.assertFalse(buffer(self.knocked, 10, in_match=True))
                self.assertIsNone(hud.own_legend(self.frame))
                for tick in (20, 30, 40):
                    self.assertTrue(buffer(self.frame, tick, in_match=True))
                self.assertFalse(buffer(self.frame, 42, in_match=True, confirmed_alive=True))
                self.assertTrue(buffer(self.frame, 49, in_match=True, confirmed_alive=True))
                self.assertFalse(buffer(self.frame, 50, in_match=True, confirmed_alive=True))
                self.assertTrue(buffer(self.frame, 52, in_match=True, confirmed_alive=True))
                self.assertEqual(len(manager._hud_frames), 3)
                self.assertEqual([confirmed for confirmed, _ in manager._hud_frames], [True, False, False])
                self.assertFalse(any(np.shares_memory(piece, self.frame) for _, _, piece in manager._hud_frames[0][1].parts))
                latest = self.frame.copy()
                self.engine.mark(latest, self.boxes["hud_squads_left"], "8")
                self.assertTrue(buffer(latest, 55, in_match=True))
                self.assertFalse(buffer(self.spectate, 58, in_match=True))
                self.assertFalse(buffer(self.knocked, 61, in_match=True))
                kept = manager._hud_last_frame
                for x, y, piece in kept.parts:  # 只留 HUD 那几块，原样留着
                    np.testing.assert_array_equal(piece, latest[y:y + piece.shape[0], x:x + piece.shape[1]])
                    self.assertFalse(np.shares_memory(piece, latest))
                self.assertLess(kept.nbytes, latest.nbytes / 5)
                restored = kept.restore()
                self.assertEqual(restored.shape, latest.shape)
                x, y, w, h = self.boxes["hud_squads_left"]["pixel_roi"]
                np.testing.assert_array_equal(restored[y:y + h, x:x + w], latest[y:y + h, x:x + w])
                engine.assert_not_called()

            def replay(frame, *, field_rois):
                np.testing.assert_array_equal(frame, manager._hud_last_frame.restore())
                self.assertTrue(store.list_profiles("hud")[0].verified)
                self.assertEqual(field_rois, manager.resolver.resolve_hud(self.size, aspect=16 / 9).field_rois)
                self.assertIsNotNone(hud.own_legend(frame, field_rois=field_rois))
                self.assertEqual(hud.read_top(hud.top_snip(frame, field_rois))[0]["squads_left"], 8)

            def calibrate(frames, **opts):
                self.assertEqual(len(frames), 4)
                np.testing.assert_array_equal(frames[-1], manager._hud_last_frame.restore())
                return auto_calibrate_hud(frames, **opts)

            callback = Mock(wraps=replay)
            with patch("ui_calibration.hud_calibrate.auto_calibrate_hud", side_effect=calibrate):
                self.assertTrue(manager.maybe_calibrate_buffered_hud(replay=callback).active)
            callback.assert_called_once()
            self.assertGreater(engine.call_count, 0)
            self.assertEqual(manager._hud_frames, [])
            self.assertIsNone(manager._hud_last_frame)
            with patch.object(store, "revision_token", side_effect=AssertionError("对局中读取配置仓库")):
                buffer(self.frame, 100, in_match=True)
            self.assertEqual(manager._hud_frames, [])
            self.assertIsNone(manager.maybe_calibrate_buffered_hud())

    def test_buffer_clears_on_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = LiveCalibrationManager(ProfileStore(folder), state_path=Path(folder) / "state.json")
            hud = Hud(self.engine)
            manager.buffer_hud_frame(self.frame, hud=hud, in_match=True, now_ts=0)
            with (patch("ui_calibration.hud_calibrate.auto_calibrate_hud", side_effect=OSError("校准失败")),
                  patch.object(manager, "log") as log):
                self.assertIsNone(manager.maybe_calibrate_buffered_hud())
                log.assert_called_once()
            self.assertEqual(manager._hud_frames, [])
            self.assertIsNone(manager._hud_last_frame)
            manager.buffer_hud_frame(self.frame, hud=hud, in_match=True, now_ts=10)
            manager.discard_hud_frames_if_size_changed((1280, 720))
            self.assertEqual(manager._hud_frames, [])
            self.assertIsNone(manager._hud_last_frame)

    def test_calibrated_mate_name_pixel_roi_skips_default_left_range(self):
        mates = self.hud_cfg["teammates"]
        name_left = mates["name_left"]
        mate_face = cv2.resize(self.piece, (0, 0), fx=mates["scale"], fy=mates["scale"])
        th, tw = mate_face.shape[:2]
        cases = (
            ("tight", (62, 772, 66, 70), (130, 784, 188, 28), 132),
            ("shifted", (122, 772, 66, 70), (190, 784, 188, 28), 192),
        )
        for label, face_roi, name_roi, text_x in cases:
            with self.subTest(case=label):
                frame = np.full((1080, 1920, 3), 32, np.uint8)
                fx, fy, _, _ = face_roi
                frame[fy + 2:fy + 2 + th, fx + 2:fx + 2 + tw] = mate_face[..., None]
                engine = MarkerOCR()
                engine.mark(frame, {"pixel_roi": (text_x, name_roi[1], name_roi[2], name_roi[3])},
                            "AlphaMate", left=0.0)
                hud = Hud(engine)
                snip = hud.mate_name_snip(frame, 0, {"hud_mate1_name": name_roi})
                self.assertEqual(hud.read_name(snip, name_left), "AlphaMate")
                validated = read_page_fields("hud", engine, frame, "zh-CN", 16 / 9, NO_BARS,
                                             {"hud_mate1_face": face_roi, "hud_mate1_name": name_roi})
                self.assertEqual(validated["fields"]["hud_mate1_name"]["value"], "AlphaMate")
                self.assertEqual(validated["fields"]["hud_mate1_name"]["status"], "ok")

    def test_default_uncalibrated_mate_name_still_enforces_left_range(self):
        name_left = self.hud_cfg["teammates"]["name_left"]
        clipped = np.full((1080, 1920, 3), 32, np.uint8)
        clipped_engine = MarkerOCR()
        clipped_engine.mark(clipped, {"pixel_roi": (116, 784, 202, 28)}, "HalfCut", left=0.0)
        clipped_hud = Hud(clipped_engine)
        self.assertIsNone(clipped_hud.read_name(clipped_hud.mate_name_snip(clipped, 0), name_left))

        normal = np.full((1080, 1920, 3), 32, np.uint8)
        normal_engine = MarkerOCR()
        normal_engine.mark(normal, {"pixel_roi": (132, 784, 186, 28)}, "AlphaMate", left=0.0)
        normal_hud = Hud(normal_engine)
        self.assertEqual(normal_hud.read_name(normal_hud.mate_name_snip(normal, 0), name_left), "AlphaMate")


def main():
    return unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(HudCalibrationTests)).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
