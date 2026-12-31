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

    def test_entry_fee_misread_allowed_when_rp_four_cells_closed(self):
        """四格 RP 闭环且反推入场费合法时放行单格 entry_fee 误读 保留正确结果。"""
        # 典型 HDR 场景 钻石入场费 -65 误读为 -85 但顶部 RP 与三项合计四格闭环
        hdr_known = {
            **_base_known("282 RP ▶ 钻石 III", "718 RP"),
            "rp_shown": "+35",
            "combat_total": "60 RP",
            "bonus_total": "20 RP",
            "placement_total": "-45 RP",
            "placement": "第5 20 RP",
            "entry_fee": "-85 RP",
        }
        reading, problems = xp_page.read_xp(None, None, self.cfg_cn, known=hdr_known)
        self.assertEqual(problems, [])
        self.assertEqual(reading["rp_delta"], 35)
        self.assertEqual(reading["placement"], 5)
        self.assertEqual(
            (reading["rank_tier"], reading["rank_division"], reading["rank_progress"]),
            ("钻石", "IV", 718),
        )

        # 反推入场费边界值 0 与 -150 在四格闭环下同样放行
        boundary_cases = [
            (self.cfg_cn, "zh-CN", "+50", "20 RP", "10 RP", "20 RP", "第5 20 RP", "-20 RP", 50),
            (self.cfg_en, "en", "-100", "20 RP", "10 RP", "-130 RP", "#5 20 RP", "-85 RP", -100),
        ]
        for cfg, lang, rp_shown, combat, bonus, p_total, placement, fee, expected_rp in boundary_cases:
            with self.subTest(entry="inferred_fee_bounds_allowed", lang=lang, expected_rp=expected_rp):
                known = {
                    **_base_known("32 RP ▶ 黄金 III" if lang == "zh-CN" else "32 RP ▶ Gold III",
                                  "718 RP", lang=lang),
                    "rp_shown": rp_shown,
                    "combat_total": combat,
                    "bonus_total": bonus,
                    "placement_total": p_total,
                    "placement": placement,
                    "entry_fee": fee,
                }
                r, p = xp_page.read_xp(None, None, cfg, known=known)
                self.assertEqual(p, [])
                self.assertEqual(r["rp_delta"], expected_rp)
                self.assertEqual(r["placement"], 5)

    def test_entry_fee_mismatch_rejected_when_unclosed_empty_or_out_of_range(self):
        """四格未闭环 entry_fee 为空缺项 或反推入场费越界时保持严格拒收。"""
        base_hdr = {
            **_base_known("282 RP ▶ 钻石 III", "718 RP"),
            "rp_shown": "+35",
            "combat_total": "60 RP",
            "bonus_total": "20 RP",
            "placement_total": "-45 RP",
            "placement": "第5 20 RP",
            "entry_fee": "-85 RP",
        }
        rejected_cases = [
            ("rp_shown_mismatch", {**base_hdr, "rp_shown": "+30"}),
            ("rp_shown_missing", {**base_hdr, "rp_shown": ""}),
            ("combat_missing", {**base_hdr, "combat_total": ""}),
            ("entry_fee_empty_without_placement_total", {**base_hdr, "placement_total": "", "entry_fee": ""}),
            ("entry_fee_empty_with_glued_placement", {**base_hdr, "placement": "第520 RP", "entry_fee": ""}),
            # 反推入场费为正 +1 越界拒收
            ("inferred_fee_positive", {
                **base_hdr, "rp_shown": "+101", "placement_total": "21 RP", "placement": "第5 20 RP",
            }),
            # 反推入场费小于 -150 为 -151 越界拒收
            ("inferred_fee_below_min", {
                **base_hdr, "rp_shown": "-51", "placement_total": "-131 RP", "placement": "第5 20 RP",
            }),
        ]
        for label, known in rejected_cases:
            with self.subTest(case=label):
                _, problems = xp_page.read_xp(None, None, self.cfg_cn, known=known)
                self.assertTrue(problems, f"{label} 应返回非空 problems")


def main():
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
