"""大厅校准（code/calibration.py）空总分防护、单局 RP 推算护栏与手改保护契约测试。

运行：python tests/test_calibration.py
"""

import ctypes
import sys
import unittest
from unittest import mock

from _bootstrap import CODE, ensure_path

ensure_path(CODE)


def _import_calibration():
    if sys.platform != "win32":
        # 非 Windows 环境仅在导入前补齐系统依赖桩 避免脱离 Windows 无法复核校准契约
        if not hasattr(ctypes, "WinDLL"):
            ctypes.WinDLL = mock.MagicMock(return_value=mock.MagicMock())
        if not hasattr(ctypes, "WINFUNCTYPE"):
            ctypes.WINFUNCTYPE = ctypes.CFUNCTYPE
        sys.modules.setdefault("winreg", mock.MagicMock())
    import calibration
    import modes
    import post_match
    import storage
    return calibration, modes, post_match, storage


calibration, modes, post_match, storage = _import_calibration()


def _lobby(read_at, tier, division, progress, score, *, player_name="Tester"):
    return {
        "read_at": read_at,
        "player_name": player_name,
        "rank_tier": tier,
        "rank_division": division,
        "rank_progress": progress,
        "score": score,
    }


class CalibrationContractTest(unittest.TestCase):
    def test_calibrate_null_score_and_manual_edit_preservation(self):
        """空总分大厅读数不抛异常，且手改 RP 与击杀/伤害在校准补分时严格保留。"""
        conn = storage.connect(":memory:")
        self.addCleanup(conn.close)

        # 1. 历史存在 score=NULL 大厅读数时，应跳过空值并选取最近有效总分对账
        storage.save_lobby(conn, _lobby("2026-12-20 10:00:00", "白金", "IV", 0, 8500))
        storage.save_lobby(conn, _lobby("2026-12-20 10:05:00", "白金", "IV", None, None))
        mid_null = storage.insert_match(conn, {
            "ended_at": "2026-12-20 10:15:00",
            "mode": modes.RANKED,
            "player_name": "Tester",
        })
        reading_ok = _lobby("2026-12-20 10:20:00", "白金", "IV", 80, 8580)
        storage.save_lobby(conn, reading_ok)
        calibration.calibrate(conn, reading_ok, log=lambda *_: None)
        row_null = storage.get_match(conn, mid_null)
        self.assertEqual(row_null["rp_delta"], 80)
        self.assertEqual(row_null["rp_source"], post_match.SOURCE_LOBBY)

        # 当前大厅读数 score=NULL 时，calibrate 安全跳过差值计算与补分
        reading_null = _lobby("2026-12-20 10:25:00", None, None, None, None)
        storage.save_lobby(conn, reading_null)
        calibration.calibrate(conn, reading_null, log=lambda *_: None)

        # 2. 手改 rp_delta（包含明确清空）时，_check_rp 兜底与 fix_rps 均不得覆写
        mid_rp_edited = storage.insert_match(conn, {
            "ended_at": "2026-12-20 10:35:00",
            "mode": modes.RANKED,
            "player_name": "Tester",
            "rp_delta": None,
            "edited": "rp_delta",
        })
        reading_after_rp_edit = _lobby("2026-12-20 10:40:00", "白金", "IV", 140, 8640)
        # 先不入 lobby_readings 直接触发 _check_rp 兜底分支，再入库触发 fix_rps 路径
        calibration.calibrate(conn, reading_after_rp_edit, log=lambda *_: None)
        self.assertIsNone(storage.get_match(conn, mid_rp_edited)["rp_delta"])
        self.assertEqual(
            [r for r in storage.readings_of(conn, mid_rp_edited, "rp_delta") if r["source"] == post_match.SOURCE_LOBBY],
            [],
        )
        storage.save_lobby(conn, reading_after_rp_edit)
        calibration.fix_rps(conn, "Tester")
        self.assertIsNone(storage.get_match(conn, mid_rp_edited)["rp_delta"])

        # 3. 仅手改 kills/damage 而缺 RP 时，_check_rp 兜底补分必须保留手改项与原确认状态
        mid_stats_edited = storage.insert_match(conn, {
            "ended_at": "2026-12-20 10:50:00",
            "mode": modes.RANKED,
            "player_name": "Tester",
            "kills": 9,
            "damage": 2400,
            "participation": 0,
            "edited": "kills,damage",
            "needs_review": 0,
            "review_note": None,
        })
        storage.save_readings(
            conn,
            mid_stats_edited,
            post_match.SOURCE_SUMMARY,
            {"kills": 2, "damage": 500},
            "2026-12-20 10:50:00",
        )
        storage.save_readings(
            conn,
            mid_stats_edited,
            post_match.SOURCE_HUD,
            {"kills": 4, "participation": 3, "end_screen": "stop"},
            "2026-12-20 10:50:00",
        )
        reading_after_stats = _lobby("2026-12-20 10:55:00", "白金", "IV", 230, 8730)
        calibration.calibrate(conn, reading_after_stats, log=lambda *_: None)
        row_stats = storage.get_match(conn, mid_stats_edited)
        self.assertEqual(row_stats["rp_delta"], 90)
        self.assertEqual(row_stats["rp_source"], post_match.SOURCE_LOBBY)
        self.assertEqual(row_stats["kills"], 9)
        self.assertEqual(row_stats["damage"], 2400)
        self.assertEqual(row_stats["participation"], 0)
        self.assertEqual(row_stats["needs_review"], 0)
        self.assertIsNone(row_stats["review_note"])

    def test_calibrate_tier_roundtrip_master_and_edited_division(self):
        """跨大段往返与大师无小段窗口不补失真 RP，手改 rank_division 不被 fix_misread_ranks 覆写。"""
        conn = storage.connect(":memory:")
        self.addCleanup(conn.close)

        # 1. 白金 -> 黄金 -> 白金跨大段往返：不得用首尾差值补写含升段奖励的失真 RP
        storage.save_lobby(conn, _lobby("2026-12-20 11:00:00", "白金", "IV", 0, 8500))
        storage.insert_match(conn, {
            "ended_at": "2026-12-20 11:10:00",
            "mode": modes.RANKED,
            "player_name": "Tester",
            "rank_tier": "黄金",
            "rank_division": "I",
            "rank_progress": 650,
            "rp_delta": -100,
            "rp_source": post_match.SOURCE_XP,
        })
        mid_roundtrip = storage.insert_match(conn, {
            "ended_at": "2026-12-20 11:20:00",
            "mode": modes.RANKED,
            "player_name": "Tester",
        })
        reading_plat = _lobby("2026-12-20 11:25:00", "白金", "IV", 160, 8660)
        storage.save_lobby(conn, reading_plat)
        calibration.calibrate(conn, reading_plat, log=lambda *_: None)
        self.assertIsNone(storage.get_match(conn, mid_roundtrip)["rp_delta"])

        # 2. 大师（无小段大段）窗口：不得补写 RP
        storage.save_lobby(conn, _lobby("2026-12-20 12:00:00", "大师", None, 16100, 16100))
        mid_master = storage.insert_match(conn, {
            "ended_at": "2026-12-20 12:15:00",
            "mode": modes.RANKED,
            "player_name": "Tester",
        })
        reading_master = _lobby("2026-12-20 12:20:00", "大师", None, 16220, 16220)
        storage.save_lobby(conn, reading_master)
        calibration.calibrate(conn, reading_master, log=lambda *_: None)
        self.assertIsNone(storage.get_match(conn, mid_master)["rp_delta"])

        # 3. 手改 rank_division 时，fix_misread_ranks 跳过覆写且不写修正 readings
        conn_div = storage.connect(":memory:")
        self.addCleanup(conn_div.close)
        storage.save_lobby(conn_div, _lobby("2026-12-20 13:00:00", "白银", "IV", 400, 3400))
        mid_div = storage.insert_match(conn_div, {
            "ended_at": "2026-12-20 13:10:00",
            "mode": modes.RANKED,
            "player_name": "Tester",
            "rank_tier": "白银",
            "rank_division": "IV",
            "rank_progress": 50,
            "rp_delta": 150,
            "rp_source": post_match.SOURCE_XP,
            "edited": "rank_division",
        })
        logs = calibration.fix_misread_ranks(conn_div, "Tester")
        self.assertEqual(logs, [])
        self.assertEqual(storage.get_match(conn_div, mid_div)["rank_division"], "IV")
        self.assertEqual(storage.readings_of(conn_div, mid_div, "rank_division"), [])


def main() -> bool:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CalibrationContractTest)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
