"""用合成读数核对大厅的比例、徽章和新版名字区域。"""

import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from _bootstrap import CODE, ensure_path

ensure_path(CODE)

import cv2
import numpy as np

import game_lang
from lobby import LobbyReader
from screens import ScreenDetector
from ui_calibration import ProfileStore, RoiResolver, official_lobby_boxes
from ui_calibration.lobby_calibrate import auto_calibrate_lobby

NO_BARS = (0, 0, 0, 0)


class MarkerOCR:
    """为合成截图里放入的灰度标记返回 OCR 文字和局部字框。"""

    def __init__(self):
        self.texts = {}

    def mark(self, frame, entry, text, left=0.15, top=0.15):
        x, y, w, h = entry["pixel_roi"]
        value = 65 + 12 * len(self.texts)
        x += round(w * left)
        y += round(h * top)
        frame[y:y + max(6, round(h * 0.24)), x:x + max(7, round(w * 0.08))] = value
        self.texts[value] = text

    def __call__(self, image):
        boxes, texts = [], []
        gray = image[..., 0]
        for value, words in self.texts.items():
            stable = cv2.erode((gray == value).astype(np.uint8), np.ones((3, 3), np.uint8))
            ys, xs = np.where(stable)
            if len(xs) < 12:
                continue
            words = (words,) if isinstance(words, str) else words
            for i, word in enumerate(words):
                x, y = xs.min(), ys.min() + i * 8
                boxes.append(np.array(((x, y), (x + 15, y), (x + 15, y + 7), (x, y + 7))))
                texts.append(word)
        return SimpleNamespace(txts=texts, boxes=boxes, scores=[0.99] * len(texts))


class LobbyCalibrationTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)
        self.enterContext(patch("screens.load_template", return_value=None))

    def test_ranked_uses_verified_s31_name_and_applies_with_another_aspect(self):
        size, ratio, lang = (2560, 1440), 4 / 3, "zh-CN"
        entries = official_lobby_boxes(size, lang, ratio, NO_BARS)
        frame = np.full((*size[::-1], 3), 32, np.uint8)
        engine = MarkerOCR()
        engine.mark(frame, entries["lobby_screen"], "模式选择")
        engine.mark(frame, entries["lobby_panel"], ("白金Ⅱ", "200/750 RP"))
        engine.mark(frame, entries["lobby_emblem"], "Ⅱ")
        chosen = entries["lobby_name"]["alternates"][0]
        engine.mark(frame, chosen, "SyntheticPilot", left=0.04)
        result = auto_calibrate_lobby(frame, engine=engine, aspect=16 / 9, bars=NO_BARS)
        self.assertEqual(result.mode, "auto", result.to_dict())
        self.assertEqual(result.diagnostics["拟合宽高比"], ratio)
        self.assertIsNone(result.profile.game_aspect)
        self.assertNotIn("SyntheticPilot", str(result.profile.to_dict()))
        with tempfile.TemporaryDirectory() as root:
            resolver = RoiResolver(ProfileStore(root))
            resolver.store.save(result.profile)
            resolved = resolver.resolve_lobby(size, lang, 16 / 9)
            self.assertEqual(resolved.field_rois["lobby_name"], chosen["pixel_roi"])
            detector = ScreenDetector(engine, lang=lang, roi_overrides=resolved.field_rois)
            self.assertEqual(detector.detect(frame), "lobby")
            reading = LobbyReader(engine, game_lang.load("lobby.json", lang)).read(frame, resolved.field_rois)
            self.assertEqual((reading["name"], reading["tier"], reading["division"], reading["progress"]),
                             ("SyntheticPilot", "白金", "II", 200))

    def test_master_and_pubs_do_not_require_emblem(self):
        size, ratio = (1920, 1080), 16 / 9
        for variant, caption in (("lobby", "模式选择"), ("lobby_pubs", "未上榜")):
            with self.subTest(variant=variant):
                frame = np.full((*size[::-1], 3), 32, np.uint8)
                engine = MarkerOCR()
                entries = official_lobby_boxes(size, aspect=ratio, bars=NO_BARS, screen=variant)
                engine.mark(frame, entries["lobby_screen"], caption)
                engine.mark(frame, entries["lobby_name"], "SyntheticPilot", left=0.06)
                if variant == "lobby":
                    engine.mark(frame, entries["lobby_panel"], ("大师", "16300 RP"))
                result = auto_calibrate_lobby(frame, engine=engine, bars=NO_BARS)
                self.assertEqual(result.mode, "auto")
                self.assertFalse(result.profile.fields["lobby_emblem"].verified)
                self.assertEqual(result.profile.fields["lobby_panel"].verified, variant == "lobby")

    def test_season_banner_shifts_emblem_inside_rank_panel(self):
        size = 1920, 1080
        boxes = official_lobby_boxes(size, aspect=16 / 9, bars=NO_BARS)
        frame = np.full((*size[::-1], 3), 32, np.uint8)
        engine = MarkerOCR()
        engine.mark(frame, boxes["lobby_screen"], "模式选择")
        engine.mark(frame, boxes["lobby_panel"], ("白金I", "200/750 RP"))
        x, y, w, h = boxes["lobby_emblem"]["pixel_roi"]
        shifted = {"pixel_roi": (x, y - 41, w, h)}
        engine.mark(frame, shifted, "Ⅰ")
        result = auto_calibrate_lobby(frame, engine=engine, bars=NO_BARS)
        self.assertEqual(result.mode, "auto")
        self.assertTrue(result.validation["fields"]["lobby_emblem"]["verified"])
        self.assertEqual(result.profile.metadata["derived_fields"], ["lobby_name"])
        self.assertLess(result.profile.fields["lobby_emblem"].normalized_roi[1], y / size[1])

    def test_rank_panel_can_supply_geometry_when_name_or_emblem_is_hidden(self):
        size = 1920, 1080
        boxes = official_lobby_boxes(size, aspect=16 / 9, bars=NO_BARS)
        for tier, progress, expected, derived in (
            ("大师", "1127 RP", "auto", ["lobby_name"]),
            ("白金Ⅰ", "200/750 RP", "auto", ["lobby_emblem", "lobby_name"]),
            ("白金", "200/750 RP", "assisted", []),
        ):
            with self.subTest(tier=tier):
                frame = np.full((*size[::-1], 3), 32, np.uint8)
                engine = MarkerOCR()
                engine.mark(frame, boxes["lobby_screen"], "模式选择")
                engine.mark(frame, boxes["lobby_panel"], (tier, progress))
                result = auto_calibrate_lobby(frame, engine=engine, bars=NO_BARS)
                self.assertEqual(result.mode, expected)
                self.assertEqual(result.profile.metadata["derived_fields"], derived)
                for name in derived:
                    self.assertTrue(result.profile.fields[name].verified)
                    self.assertFalse(result.validation["fields"][name]["verified"])


def main():
    return unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(LobbyCalibrationTests)).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
