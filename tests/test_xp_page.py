"""经验值页孤立 V 到 IV 纠偏与剩余 RP 反推/互校的离线契约测试（不依赖本地截图）。"""

from contextlib import ExitStack
import ctypes
import sys
import unittest
from unittest import mock

from _bootstrap import CODE, ensure_path

ensure_path(CODE)


def _import_modules():
    with ExitStack() as stack:
        if sys.platform != "win32" and not hasattr(ctypes, "WinDLL"):
            # 非 Windows 环境仅在导入期间临时打桩 退出后恢复避免污染同进程其他测试
            stack.enter_context(
                mock.patch.object(ctypes, "WinDLL", mock.MagicMock(return_value=mock.MagicMock()), create=True)
            )
        import ocr
        import ranks
        import xp_page

    return ocr, ranks, xp_page


ocr, ranks, xp_page = _import_modules()


def _base_known(next_rank, progress="", lang="zh-CN"):
    if lang == "zh-CN":
        return {
            "rp_shown": "+30",
            "combat_total": "20 排位点数",
            "bonus_total": "10 排位点数",
            "placement_total": "0 排位点数",
            "kills": "1 20 排位点数",
            "assists": "0 0 排位点数",
            "placement": "第5 20 排位点数",
            "entry_fee": "-20 排位点数",
            "next_rank": next_rank,
            "progress": progress,
        }
    return {
        "rp_shown": "+30",
        "combat_total": "20 RP",
        "bonus_total": "10 RP",
        "placement_total": "0 RP",
        "kills": "1 20 RP",
        "assists": "0 0 RP",
        "placement": "#5 20 RP",
        "entry_fee": "-20 RP",
        "next_rank": next_rank,
        "progress": progress,
    }


class XpPageRankAndProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg_cn = ocr.load_config(xp_page.CONFIG_NAME, "zh-CN")
        cls.cfg_tw = ocr.load_config(xp_page.CONFIG_NAME, "zh-TW")
        cls.cfg_en = ocr.load_config(xp_page.CONFIG_NAME, "en")
        cls.names_tw = ranks.tier_names("zh-TW")
        cls.names_en = ranks.tier_names("en")

    def test_isolated_v_correction_and_progress_inference(self):
        """孤立 V 纠偏为 IV 以及剩余 RP 反推空进度与修正丢位误读。"""
        v_cases = [
            ("黄金 V", None, ("白银", "I")),
            ("黄金Ⅴ", None, ("白银", "I")),
            ("277 排位点数 ▶ 黄金 V", None, ("白银", "I")),
            ("50 RP ▶ 黃金Ⅴ", self.names_tw, ("白银", "I")),
            ("Gold V", self.names_en, ("白银", "I")),
            ("50 RP ▶ Gold v", self.names_en, ("白银", "I")),
        ]
        for next_text, names, expected in v_cases:
            with self.subTest(entry="current_rank_v_to_iv", next_text=next_text):
                self.assertEqual(xp_page.current_rank(next_text, names), expected)

        # 空进度时由下一段位剩余 RP 反推
        reading, problems = xp_page.read_xp(None, None, self.cfg_cn, known=_base_known("32 RP ▶ 黄金 III", ""))
        self.assertEqual(problems, [])
        self.assertEqual((reading["rank_tier"], reading["rank_division"], reading["rank_progress"]), ("黄金", "IV", 718))

        # 孤立 V 纠偏 + 排位点数写法组合反推（白银 I 跨度 750）
        reading, problems = xp_page.read_xp(
            None, None, self.cfg_cn, known=_base_known("277 排位点数 ▶ 黄金 V", "")
        )
        self.assertEqual(problems, [])
        self.assertEqual((reading["rank_tier"], reading["rank_division"], reading["rank_progress"]), ("白银", "I", 473))

        # 英文与繁体空进度反推（含 O 误读与千位逗号）
        reading_en, problems_en = xp_page.read_xp(
            None, None, self.cfg_en, known=_base_known("5O RP ▶ PLATINUM I", "", lang="en")
        )
        self.assertEqual(problems_en, [])
        self.assertEqual(
            (reading_en["rank_tier"], reading_en["rank_division"], reading_en["rank_progress"]),
            ("白金", "II", 950),
        )
        reading_tw, problems_tw = xp_page.read_xp(
            None, None, self.cfg_tw, known=_base_known("1，000 RP ▶ 鑽石 III", "", lang="zh-TW")
        )
        self.assertEqual(problems_tw, [])
        self.assertEqual(
            (reading_tw["rank_tier"], reading_tw["rank_division"], reading_tw["rank_progress"]),
            ("钻石", "IV", 0),
        )

        # 丢位误读：78 排位点数 + 32 RP != 750，且 78 为 718 丢位子序列，自动修正为 718 不静默落库 78
        reading_dropped, problems_dropped = xp_page.read_xp(
            None, None, self.cfg_cn, known=_base_known("32 RP ▶ 黄金 III", "78排位点数")
        )
        self.assertEqual(problems_dropped, [])
        self.assertEqual(reading_dropped["rank_progress"], 718)

    def test_boundaries_and_non_divisioned_tiers_preserved(self):
        """无小段位段位、非法后缀、冲突不可判与越界剩余值不误触发。"""
        for next_text, names in (
            ("大师 V", None),
            ("Apex 猎杀者 V", None),
            ("Master V", self.names_en),
            ("Apex Predator V", self.names_en),
            ("菜鸟 V", None),
            ("黄金 VI", None),
            ("0 RP ▶ 黄金 V", None),
        ):
            with self.subTest(entry="current_rank_rejected", next_text=next_text):
                self.assertIsNone(xp_page.current_rank(next_text, names))

        # 正常 progress + remaining == span 保持不变
        reading_ok, problems_ok = xp_page.read_xp(
            None, None, self.cfg_cn, known=_base_known("32 RP ▶ 黄金 III", "718 排位点数")
        )
        self.assertEqual(problems_ok, [])
        self.assertEqual(reading_ok["rank_progress"], 718)

        # 非丢位冲突与双向丢位歧义均置空不误落库，同时不阻塞 RP/名次入库
        for next_text, prog_text in (
            ("82 RP ▶ 黄金 III", "718 排位点数"),
            ("72 RP ▶ 黄金 III", "78 排位点数"),
        ):
            with self.subTest(entry="conflict_fail_closed", next_text=next_text, prog_text=prog_text):
                reading_bad, problems_bad = xp_page.read_xp(
                    None, None, self.cfg_cn, known=_base_known(next_text, prog_text)
                )
                self.assertEqual(problems_bad, [])
                self.assertIsNone(reading_bad["rank_progress"])
                self.assertEqual(reading_bad["rp_delta"], 30)

        # 大师（无小段位）不触发 division_size 反推或互校
        reading_master, problems_master = xp_page.read_xp(
            None, None, self.cfg_cn, known=_base_known("32 RP ▶ Apex 猎杀者", "203 排位点数")
        )
        self.assertEqual(problems_master, [])
        self.assertEqual((reading_master["rank_tier"], reading_master["rank_division"], reading_master["rank_progress"]),
                         ("大师", None, 203))

        # 异常大或非正剩余值忽略反推，不污染正常 progress 也不产生负数进度
        reading_huge, _ = xp_page.read_xp(
            None, None, self.cfg_cn, known=_base_known("9999 RP ▶ 黄金 III", "200 排位点数")
        )
        self.assertEqual(reading_huge["rank_progress"], 200)
        reading_huge_empty, _ = xp_page.read_xp(
            None, None, self.cfg_cn, known=_base_known("9999 RP ▶ 黄金 III", "")
        )
        self.assertIsNone(reading_huge_empty["rank_progress"])
        reading_neg, _ = xp_page.read_xp(
            None, None, self.cfg_cn, known=_base_known("-10 RP ▶ 黄金 III", "200 排位点数")
        )
        self.assertEqual(reading_neg["rank_progress"], 200)

    def test_progress_bounds_without_reliable_remaining_rp(self):
        """旧版没有剩余 RP、新版剩余 RP 不可信时，仍按当前小段的满分检查进度。"""
        for next_text, progress, expected in (
            ("下一段位：黄金 III", 0, ("黄金", "IV", 0)),
            ("下一段位：黄金 III", 750, ("黄金", "IV", 750)),
            ("下一段位：黄金 III", 751, ("黄金", "IV", None)),
            ("下一段位：黄金 III", -1, ("黄金", "IV", None)),
            ("下一段位：钻石 I", 1895, ("钻石", "II", None)),
            ("9999 RP ▶ 黄金 III", 751, ("黄金", "IV", None)),
            ("下一段位：Apex 猎杀者", 17000, ("大师", None, 17000)),
            ("下一段位：黄金", 200, (None, None, None)),
        ):
            with self.subTest(next_text=next_text, progress=progress):
                known = _base_known(next_text, f"{progress} 排位点数")
                reading, problems = xp_page.read_xp(None, None, self.cfg_cn, known=known)
                self.assertEqual(problems, [])
                self.assertEqual((reading["rp_delta"], reading["placement"]), (30, 5))
                self.assertEqual((reading["rank_tier"], reading["rank_division"], reading["rank_progress"]), expected)

    def test_zero_remaining_rp_transition_guard_unified(self):
        """升段动画 0 分中途帧统一复用 remaining_rp 拦截 且不误拦非零或旧写法。"""
        zero_cases = [
            ("0 排位点数 ▶ 黄金 I", None, self.cfg_cn, "zh-CN", "750 排位点数"),
            ("0 排位點數 ▶ 黃金 I", self.names_tw, self.cfg_tw, "zh-TW", "750 RP"),
            ("00 RP ▶ 黄金 I", None, self.cfg_cn, "zh-CN", "750 排位点数"),
            ("0,0 RP ▶ 黄金 I", None, self.cfg_cn, "zh-CN", "750 排位点数"),
            ("O 排位点数 ▶ 钻石 III", None, self.cfg_cn, "zh-CN", "1000 排位点数"),
            ("00 RP ▶ Gold I", self.names_en, self.cfg_en, "en", "750 RP"),
            ("下一段位：0 RP ▶ 黄金 I", None, self.cfg_cn, "zh-CN", "750 排位点数"),
        ]
        for next_text, names, cfg, lang, full_progress in zero_cases:
            with self.subTest(entry="zero_rp_transition_guard", next_text=next_text):
                self.assertIsNone(xp_page.current_rank(next_text, names))
                reading, problems = xp_page.read_xp(
                    None, None, cfg, known=_base_known(next_text, full_progress, lang=lang)
                )
                self.assertEqual(problems, [])
                self.assertEqual(
                    (reading["rank_tier"], reading["rank_division"], reading["rank_progress"]),
                    (None, None, None),
                )
                self.assertEqual(reading["rp_delta"], 30)

        # 非零含零剩余点数与旧写法前缀不被误拦
        preserved_cases = [
            ("10 排位点数 ▶ 黄金 I", None, self.cfg_cn, "zh-CN", "", ("黄金", "II", 740)),
            ("100 RP ▶ 白金 II", None, self.cfg_cn, "zh-CN", "", ("白金", "III", 650)),
            ("32 RP ▶ 黄金 III", None, self.cfg_cn, "zh-CN", "718 排位点数", ("黄金", "IV", 718)),
            ("下一段位：黄金 I", None, self.cfg_cn, "zh-CN", "500 排位点数", ("黄金", "II", 500)),
        ]
        for next_text, names, cfg, lang, prog_text, expected in preserved_cases:
            with self.subTest(entry="nonzero_and_legacy_preserved", next_text=next_text):
                self.assertEqual(xp_page.current_rank(next_text, names), expected[:2])
                reading, problems = xp_page.read_xp(
                    None, None, cfg, known=_base_known(next_text, prog_text, lang=lang)
                )
                self.assertEqual(problems, [])
                self.assertEqual(
                    (reading["rank_tier"], reading["rank_division"], reading["rank_progress"]),
                    expected,
                )

    def test_entry_fee_misread_tolerated_when_four_cell_rp_closed(self):
        """四格 RP 闭环且名次与定级分有效时容忍入场费单格误读 保留总分名次与段位进度。"""
        closed_cases = [
            (
                self.cfg_cn,
                {
                    "rp_shown": "+97",
                    "combat_total": "42 排位点数",
                    "bonus_total": "80 排位点数",
                    "placement_total": "-25 排位点数",
                    "kills": "2 42 排位点数",
                    "assists": "0 0 排位点数",
                    "placement": "第7 40 排位点数",
                    "entry_fee": "-85 排位点数",
                    "next_rank": "420 排位点数 ▶ 钻石 III",
                    "progress": "580 排位点数",
                },
            ),
            (
                self.cfg_en,
                {
                    "rp_shown": "+97",
                    "combat_total": "42 RP",
                    "bonus_total": "80 RP",
                    "placement_total": "-25 RP",
                    "kills": "2 42 RP",
                    "assists": "0 0 RP",
                    "placement": "#7 40 RP",
                    "entry_fee": "-85 RP",
                    "next_rank": "420 RP ▶ DIAMOND III",
                    "progress": "580 RP",
                },
            ),
        ]
        for cfg, known in closed_cases:
            with self.subTest(lang=cfg.get("language", "zh-CN")):
                reading, problems = xp_page.read_xp(None, None, cfg, known=known)
                self.assertEqual(problems, [])
                self.assertEqual(reading["rp_delta"], 97)
                self.assertEqual(reading["placement"], 7)
                self.assertEqual(
                    (reading["rank_tier"], reading["rank_division"], reading["rank_progress"]),
                    ("钻石", "IV", 580),
                )

    def test_entry_fee_tolerance_guards_reject_unclosed_or_invalid_cases(self):
        """四格未闭环 动画中途缺项 非负入场费或反推入场费越界时仍返回阻塞 problems。"""
        base = {
            "rp_shown": "+97",
            "combat_total": "42 排位点数",
            "bonus_total": "80 排位点数",
            "placement_total": "-25 排位点数",
            "kills": "2 42 排位点数",
            "assists": "0 0 排位点数",
            "placement": "第7 40 排位点数",
            "entry_fee": "-85 排位点数",
            "next_rank": "420 排位点数 ▶ 钻石 III",
            "progress": "580 排位点数",
        }
        guard_cases = [
            ("rp_not_closed", {**base, "rp_shown": "+90"}),
            ("animation_missing_fee_and_total", {**base, "placement_total": "", "entry_fee": ""}),
            ("zero_entry_fee", {**base, "entry_fee": "0 排位点数"}),
            ("positive_entry_fee", {**base, "entry_fee": "+65 排位点数"}),
            (
                "inferred_fee_positive",
                {**base, "rp_shown": "+172", "placement_total": "+50 排位点数", "placement": "第7 40 排位点数"},
            ),
            (
                "inferred_fee_below_min",
                {**base, "rp_shown": "+2", "placement_total": "-120 排位点数", "placement": "第7 40 排位点数"},
            ),
            ("invalid_placement", {**base, "placement": ""}),
        ]
        for case_name, known in guard_cases:
            with self.subTest(case=case_name):
                _, problems = xp_page.read_xp(None, None, self.cfg_cn, known=known)
                self.assertTrue(problems, f"{case_name} should still return blocking problems")


def main():
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
