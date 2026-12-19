"""总结页伤害字段千位点号归一化的离线契约测试（不依赖本地截图）。"""

import ctypes
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from _bootstrap import CODE, ensure_path

ensure_path(CODE)

import numpy as np


def _import_modules():
    if sys.platform != "win32":
        # 非 Windows 环境仅在导入前补齐系统依赖桩 避免脱离 Windows 无法复核解析契约
        if not hasattr(ctypes, "WinDLL"):
            ctypes.WinDLL = mock.MagicMock(return_value=mock.MagicMock())
        sys.modules.setdefault("winreg", mock.MagicMock())
    import ocr
    import summary_page
    import teammates

    return ocr, summary_page, teammates


ocr, summary_page, teammates = _import_modules()


def _ocr_result(txts, scores=None, boxes=None):
    scores = [0.99] * len(txts) if scores is None else scores
    boxes = [np.array([[0, 0], [80, 0], [80, 20], [0, 20]])] * len(txts) if boxes is None else boxes
    return SimpleNamespace(txts=txts, scores=scores, boxes=boxes)


def _sequence_engine(responses):
    items = iter(responses)

    def engine(_piece):
        return next(items)

    return engine


class SummaryDamageParsingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = ocr.load_config(summary_page.CONFIG_NAME)
        cls.damage_spec = cls.cfg["fields"]["damage"]
        cls.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    def test_damage_thousands_dot_normalized_on_default_and_strict_paths(self):
        """默认 strict=False 与校准 strict=True 路径均将伤害字段千位点号归一化为整数。"""
        cases = [
            ("1.452", 1452),
            ("2.064", 2064),
            ("12.345", 12345),
            (" 1.452 ", 1452),
            ("2.O64", 2064),
            ("I.452", 1452),
        ]
        for raw, expected in cases:
            with self.subTest(entry="field_value", raw=raw):
                self.assertEqual(summary_page.field_value("damage", raw, self.damage_spec, self.cfg), expected)
                self.assertEqual(
                    summary_page.field_value("damage", raw, self.damage_spec, self.cfg, strict=True),
                    expected,
                )

            with self.subTest(entry="_read_piece", raw=raw):
                out = summary_page._read_piece(
                    _sequence_engine([_ocr_result([raw], [0.98])]),
                    self.frame[:20, :20],
                    "damage",
                    self.damage_spec,
                    self.cfg,
                )
                self.assertEqual(out["status"], "ok")
                self.assertEqual(out["value"], expected)

        for raw, expected in (("1.452", 1452), ("2.064", 2064), ("12.345", 12345)):
            with self.subTest(entry="read_summary", raw=raw):
                # 顺序与 config/summary.json["fields"] 一致
                responses = [
                    _ocr_result(["#3"]),
                    _ocr_result(["7"]),
                    _ocr_result(["4/2/5"]),
                    _ocr_result([raw]),
                    _ocr_result(["14:22"]),
                    _ocr_result(["1"]),
                    _ocr_result(["0"]),
                ]
                results, problems = summary_page.read_summary(_sequence_engine(responses), self.frame, self.cfg)
                self.assertEqual(problems, [])
                self.assertEqual(results["damage"]["status"], "ok")
                self.assertEqual(results["damage"]["value"], expected)

        # 未启用 roi_overrides 时 teammates.read_teammates 以 strict=False 调用 read_field
        teammate_responses = [
            # left: kda, damage, survival_time, revives, respawns, name, id
            _ocr_result(["3/1/4"]),
            _ocr_result(["1.452"]),
            _ocr_result(["14:22"]),
            _ocr_result(["0"]),
            _ocr_result(["0"]),
            _ocr_result(["MateLeft"]),
            _ocr_result(["ID:016045689912345678"]),
            # right: kda, damage, survival_time, revives, respawns, name, id
            _ocr_result(["5/2/6"]),
            _ocr_result(["12.345"]),
            _ocr_result(["14:22"]),
            _ocr_result(["1"]),
            _ocr_result(["0"]),
            _ocr_result(["MateRight"]),
            _ocr_result(["ID:016045689987654321"]),
        ]
        mates = teammates.read_teammates(_sequence_engine(teammate_responses), self.frame, self.cfg)
        self.assertEqual([m["damage"] for m in mates], [1452, 12345])
        self.assertEqual([m["problems"] for m in mates], [[], []])

    def test_non_thousands_dot_and_other_fields_keep_existing_behavior(self):
        """非千位小数不会被误拼接，常规伤害格式与非 damage 字段保持原有行为。"""
        non_thousands = [
            ("1.5", 15, 1),
            ("12.34", 1234, 12),
            ("1.452.00", 145200, 1),
            ("1.45", 145, 1),
        ]
        for raw, merged_wrong, expected_non_strict in non_thousands:
            with self.subTest(kind="non_thousands", raw=raw):
                val = summary_page.field_value("damage", raw, self.damage_spec, self.cfg)
                self.assertNotEqual(val, merged_wrong)
                self.assertEqual(val, expected_non_strict)
                self.assertIsNone(summary_page.field_value("damage", raw, self.damage_spec, self.cfg, strict=True))

        for raw, expected in (("1,452", 1452), ("850", 850), ("0", 0)):
            with self.subTest(kind="normal_damage", raw=raw):
                self.assertEqual(summary_page.field_value("damage", raw, self.damage_spec, self.cfg), expected)
                self.assertEqual(
                    summary_page.field_value("damage", raw, self.damage_spec, self.cfg, strict=True),
                    expected,
                )

        for field_name in ("placement", "squad_kills"):
            spec = self.cfg["fields"][field_name]
            with self.subTest(kind="non_damage_field", field=field_name):
                self.assertEqual(summary_page.field_value(field_name, "1.234", spec, self.cfg), 1)
                self.assertIsNone(summary_page.field_value(field_name, "1.234", spec, self.cfg, strict=True))


def main():
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
