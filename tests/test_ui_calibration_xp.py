"""用合成截图验证经验值页上下锚点、旧赛季布局和动画校验。"""

import unittest
from unittest.mock import patch

from test_ui_calibration_lobby import MarkerOCR, NO_BARS

import cv2
import numpy as np

import game_lang
from ui_calibration import official_xp_boxes
from ui_calibration.geometry import normalized_to_image
from ui_calibration.xp_calibrate import auto_calibrate_xp
from xp_page import numbers_snapshot, read_rp, read_xp

SIZE = (2560, 1440)
RATIO = 4 / 3
NUMBERS = {"xp_screen": "COMBAT RP TOTAL", "rp_shown": "+10", "combat_total": "15 RP", "bonus_total": "0 RP",
           "placement_total": "-5 RP", "kills": "1 15 RP", "assists": "0 0 RP", "placement": "#11 5 RP",
           "entry_fee": "-10 RP"}


class XpCalibrationTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)
        self.enterContext(patch("screens.load_template", return_value=None))

    def build(self, numbers, old=False):
        frame = np.full((*SIZE[::-1], 3), 32, np.uint8)
        engine = MarkerOCR()
        boxes = official_xp_boxes(SIZE, "en", RATIO, NO_BARS)
        for name, text in numbers.items():
            if text is not None:
                entry = boxes[name]["alternates"][0] if name == "progress" and old else boxes[name]
                engine.mark(frame, entry, text, top=0.23)
        return frame, engine, boxes

    def test_stretched_master_xp_saves_only_verified_fields(self):
        frame, engine, boxes = self.build(NUMBERS)
        result = auto_calibrate_xp(frame, language="en", engine=engine, aspect=16 / 9, bars=NO_BARS)
        self.assertEqual(result.mode, "auto", result.to_dict())
        self.assertEqual(result.diagnostics["拟合宽高比"], RATIO)
        self.assertCountEqual(result.uncertain_fields, ["progress", "next_rank"])
        rois = {name: boxes[name]["pixel_roi"] for name, item in result.profile.fields.items() if item.verified}
        cfg = game_lang.load("xp.json", "en")
        rp, known = read_rp(engine, frame, cfg, rois)
        reading, problems = read_xp(engine, frame, cfg, known=known, field_rois=rois)
        self.assertEqual((rp, reading["kills"], reading["assists"], reading["placement"]), (10, 1, 0, 11))
        self.assertEqual(problems, [])
        self.assertEqual(len(numbers_snapshot(frame, cfg, rois)), 10)

    def test_mid_animation_and_inconsistent_totals_need_assistance(self):
        for changed in ({"bonus_total": None}, {"placement_total": None}, {"rp_shown": "+11"}):
            with self.subTest(changed=changed):
                frame, engine, _ = self.build({**NUMBERS, **changed})
                result = auto_calibrate_xp(frame, language="en", engine=engine)
                self.assertEqual(result.mode, "assisted")
                self.assertFalse(result.profile.verified)
                self.assertIn("动画", result.warnings[0])

    def test_old_progress_box_is_saved_and_reused(self):
        frame, engine, boxes = self.build({**NUMBERS, "progress": "250 RP", "next_rank": "NEXT RANK: PLATINUM I"},
                                          old=True)
        result = auto_calibrate_xp(frame, language="en", engine=engine)
        self.assertEqual(result.mode, "auto", result.to_dict())
        rois = {name: tuple(map(round, normalized_to_image(item.normalized_roi, SIZE)))
                for name, item in result.profile.fields.items()}
        self.assertEqual(rois["progress"], boxes["progress"]["alternates"][0]["pixel_roi"])
        reading, problems = read_xp(engine, frame, game_lang.load("xp.json", "en"), field_rois=rois)
        self.assertEqual((reading["rank_tier"], reading["rank_division"], reading["rank_progress"]), ("白金", "II", 250))
        self.assertEqual(problems, [])


def main():
    return unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(XpCalibrationTests)).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
