"""大厅玩家名独立上报、来源权威度与历史已知玩家名仲裁契约测试。

运行：python tests/test_lobby_player_name.py
"""

import sys
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from _bootstrap import CODE, ensure_path

ensure_path(CODE)

import lobby  # noqa: E402
import storage  # noqa: E402
from post_match import PostMatch  # noqa: E402


def _insert_match(conn, when, player_name=None, edited=None):
    return storage.insert_match(
        conn,
        {
            "ended_at": f"{when:%Y-%m-%d %H:%M:%S}",
            "mode": "ranked",
            "placement": 5,
            "kills": 2,
            "assists": 1,
            "damage": 600,
            "player_name": player_name,
            "edited": edited,
            "needs_review": 0,
        },
    )


class LobbyPlayerNameAuthorityTests(unittest.TestCase):
    def test_summary_misread_corrected_by_lobby_and_backfills_session_match(self):
        conn = storage.connect(":memory:")
        try:
            logs = []
            post = PostMatch(conn, log=logs.append)
            t0 = datetime(2026, 12, 20, 21, 0, 0)
            m1 = _insert_match(conn, t0)
            post.on_summary_saved(m1, {"placement": 5}, t0, player_name="Komaeda301")
            self.assertEqual(post.player_name, "Komaeda301")
            self.assertEqual(storage.get_match(conn, m1)["player_name"], "Komaeda301")

            # 手改过玩家名的局不应被会话回修覆盖
            m_edited = _insert_match(conn, t0 + timedelta(minutes=1), player_name="Komaeda301", edited="player_name")
            post.saved.append(m_edited)

            post.on_player_name("Komaeda307", t0 + timedelta(minutes=2), "大厅")
            self.assertEqual(post.player_name, "Komaeda307")
            self.assertEqual(storage.get_match(conn, m1)["player_name"], "Komaeda307")
            self.assertEqual(storage.get_match(conn, m_edited)["player_name"], "Komaeda301")
        finally:
            conn.close()

    def test_lobby_locked_name_not_regressed_by_summary_misread(self):
        conn = storage.connect(":memory:")
        try:
            post = PostMatch(conn, log=lambda _: None)
            t0 = datetime(2026, 12, 20, 21, 10, 0)
            post.on_player_name("Komaeda307", t0, "大厅")
            m1 = _insert_match(conn, t0 + timedelta(minutes=5))
            post.on_summary_saved(m1, {"placement": 3}, t0 + timedelta(minutes=5), player_name="Komaeda301")
            self.assertEqual(post.player_name, "Komaeda307")
            self.assertEqual(storage.get_match(conn, m1)["player_name"], "Komaeda307")
        finally:
            conn.close()

    def test_same_name_lobby_confirmation_upgrades_in_match_authority(self):
        conn = storage.connect(":memory:")
        try:
            post = PostMatch(conn, log=lambda _: None)
            t0 = datetime(2026, 12, 20, 21, 20, 0)
            post.on_player_name("Komaeda307", t0, "对局中")
            post.on_player_name("Komaeda307", t0 + timedelta(seconds=30), "大厅")
            post.on_player_name("Komaeda301", t0 + timedelta(minutes=5), "总结页")
            self.assertEqual(post.player_name, "Komaeda307")
        finally:
            conn.close()

    def test_known_db_name_arbitrates_same_or_lower_source_conflict_without_hot_query(self):
        conn = storage.connect(":memory:")
        try:
            t_hist = datetime(2026, 12, 19, 20, 0, 0)
            _insert_match(conn, t_hist, player_name="Komaeda307")

            post = PostMatch(conn, log=lambda _: None)
            t0 = datetime(2026, 12, 20, 22, 0, 0)
            m1 = _insert_match(conn, t0)
            post.on_summary_saved(m1, {"placement": 4}, t0, player_name="Komaeda301")
            self.assertEqual(post.player_name, "Komaeda301")

            # 初始化已缓存历史规范名 冲突仲裁期间不应重新全表扫描
            queries = []
            conn.set_trace_callback(queries.append)
            try:
                post.on_player_name("Komaeda307", t0 + timedelta(minutes=5), "总结页")
            finally:
                conn.set_trace_callback(None)

            self.assertEqual(post.player_name, "Komaeda307")
            self.assertEqual(storage.get_match(conn, m1)["player_name"], "Komaeda307")
            self.assertFalse(any("lobby_readings" in q or "player_names" in q for q in queries), queries)
        finally:
            conn.close()

    def test_lobby_watcher_reports_stable_name_without_rank(self):
        conn = storage.connect(":memory:")
        try:
            post = PostMatch(conn, log=lambda _: None)
            t0 = datetime(2026, 12, 20, 22, 30, 0)
            m1 = _insert_match(conn, t0)
            post.on_summary_saved(m1, {"placement": 6}, t0, player_name="Komaeda301")

            blank_with_name = {
                "name": "Komaeda307",
                "tier": None,
                "division": None,
                "progress": None,
                "score": None,
                "text_division": None,
                "emblem": None,
            }
            reader = SimpleNamespace(
                cfg={"give_up_blank_reads": 2, "max_reads": 6, "language": "zh-CN"},
                read=lambda _frame, **_kw: dict(blank_with_name),
            )
            watcher = lobby.LobbyWatcher(reader, post, conn, lambda _: None)
            watcher.update("lobby", "frame1", t0 + timedelta(seconds=10))
            # 单帧尚未防抖确认
            self.assertEqual(post.player_name, "Komaeda301")
            watcher.update("lobby", "frame2", t0 + timedelta(seconds=11))
            # 连续两帧一致后独立上报大厅玩家名 即使段位为 None 且触发 give_up_blank_reads
            self.assertEqual(post.player_name, "Komaeda307")
            self.assertEqual(storage.get_match(conn, m1)["player_name"], "Komaeda307")
            self.assertTrue(watcher.done)
        finally:
            conn.close()

    def test_lobby_watcher_single_glitch_frame_not_reported(self):
        conn = storage.connect(":memory:")
        try:
            post = PostMatch(conn, log=lambda _: None)
            t0 = datetime(2026, 12, 20, 22, 40, 0)
            frames = iter(["Komaeda301", "Komaeda307", "Komaeda307"])
            reader = SimpleNamespace(
                cfg={"give_up_blank_reads": 5, "max_reads": 6, "language": "zh-CN"},
                read=lambda _frame, **_kw: {
                    "name": next(frames),
                    "tier": None,
                    "division": None,
                    "progress": None,
                    "score": None,
                    "text_division": None,
                    "emblem": None,
                },
            )
            watcher = lobby.LobbyWatcher(reader, post, conn, lambda _: None)
            watcher.update("lobby", "f1", t0)
            self.assertIsNone(post.player_name)
            watcher.update("lobby", "f2", t0 + timedelta(seconds=1))
            self.assertIsNone(post.player_name)
            watcher.update("lobby", "f3", t0 + timedelta(seconds=2))
            self.assertEqual(post.player_name, "Komaeda307")
        finally:
            conn.close()

    def test_real_account_switch_and_truncation_upgrade_preserved(self):
        conn = storage.connect(":memory:")
        try:
            post = PostMatch(conn, log=lambda _: None)
            t0 = datetime(2026, 12, 20, 23, 0, 0)
            m1 = _insert_match(conn, t0)
            post.on_summary_saved(m1, {"placement": 8}, t0, player_name="Abcdef[ghijkl")
            post.on_player_name("Abcdef[ghijklm]", t0 + timedelta(seconds=10), "大厅")
            self.assertEqual(post.player_name, "Abcdef[ghijklm]")
            self.assertEqual(storage.get_match(conn, m1)["player_name"], "Abcdef[ghijklm]")

            # 低相似度真实换号仍切到新账号 且未锁平台账号时不回改旧局
            post.on_player_name("AnotherPlayer", t0 + timedelta(minutes=2), "大厅")
            self.assertEqual(post.player_name, "AnotherPlayer")
            self.assertEqual(storage.get_match(conn, m1)["player_name"], "Abcdef[ghijklm]")
        finally:
            conn.close()


class PlayerNameAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.conn = storage.connect(":memory:")
        self.logs = []
        self.post = PostMatch(self.conn, log=self.logs.append)
        self.t0 = datetime(2026, 12, 20, 20, 0, 0)

    def tearDown(self):
        self.conn.close()

    def _save_summary_match(self, player_name, offset_seconds=0):
        when = self.t0 + timedelta(seconds=offset_seconds)
        match_id = storage.insert_match(self.conn, {"ended_at": f"{when:%Y-%m-%d %H:%M:%S}"})
        self.post.on_summary_saved(match_id, {"placement": 5}, when, player_name)
        return match_id

    def test_lobby_overrides_similar_summary_misread_and_updates_saved_match(self):
        match_id = self._save_summary_match("Komaeda301")
        self.assertEqual(self.post.player_name, "Komaeda301")
        self.assertEqual(storage.get_match(self.conn, match_id)["player_name"], "Komaeda301")

        self.post.on_player_name("Komaeda307", self.t0 + timedelta(seconds=30), "大厅")

        self.assertEqual(self.post.player_name, "Komaeda307")
        self.assertEqual(storage.get_match(self.conn, match_id)["player_name"], "Komaeda307")

    def test_lobby_name_blocks_similar_summary_and_hud_misreads(self):
        self.post.on_player_name("Komaeda307", self.t0, "大厅")
        match_id = self._save_summary_match("Komaeda301", offset_seconds=60)
        self.post.on_player_name("Komaeda301", self.t0 + timedelta(seconds=90), "对局中")

        self.assertEqual(self.post.player_name, "Komaeda307")
        self.assertEqual(storage.get_match(self.conn, match_id)["player_name"], "Komaeda307")

    def test_summary_overrides_similar_hud_misread_and_lobby_confirms_authority(self):
        self.post.on_player_name("Komaeda301", self.t0, "对局中")
        self.post.on_player_name("Komaeda307", self.t0 + timedelta(seconds=10), "总结页")
        self.assertEqual(self.post.player_name, "Komaeda307")

        # 大厅同名确认后权威度升至大厅 后续总结页相似误读应被拦截
        self.post.on_player_name("Komaeda307", self.t0 + timedelta(seconds=20), "大厅")
        self.post.on_player_name("Komaeda301", self.t0 + timedelta(seconds=30), "总结页")
        self.assertEqual(self.post.player_name, "Komaeda307")

    def test_lobby_override_respects_manually_edited_match(self):
        match_id = self._save_summary_match("Komaeda301")
        storage.update_match(self.conn, match_id, {"player_name": "Komaeda301", "edited": "player_name"})

        self.post.on_player_name("Komaeda307", self.t0 + timedelta(seconds=30), "大厅")

        self.assertEqual(self.post.player_name, "Komaeda307")
        self.assertEqual(storage.get_match(self.conn, match_id)["player_name"], "Komaeda301")


class LobbyNameDecoupleTests(unittest.TestCase):
    def setUp(self):
        self.conn = storage.connect(":memory:")
        self.logs = []
        self.post = PostMatch(self.conn, log=self.logs.append)
        self.t0 = datetime(2026, 12, 20, 21, 0, 0)

    def tearDown(self):
        self.conn.close()

    def test_non_ranked_lobby_reports_stable_name_after_two_frames(self):
        blank_with_name = {
            "tier": None, "division": None, "progress": None, "score": None,
            "name": "Komaeda307", "text_division": None, "emblem": None,
        }
        reader = SimpleNamespace(
            cfg={"give_up_blank_reads": 2, "max_reads": 6, "language": "zh-CN"},
            read=lambda _frame, **_kw: dict(blank_with_name),
        )
        watcher = lobby.LobbyWatcher(reader, self.post, self.conn, self.logs.append)

        # 第 1 帧仅缓存 未达到 2 帧防抖不上报
        watcher.update("lobby", "frame", self.t0)
        self.assertIsNone(self.post.player_name)

        # 第 2 帧同名防抖通过 即使无段位触发 give_up 也能上报大厅玩家名
        watcher.update("lobby", "frame", self.t0 + timedelta(seconds=1))
        self.assertEqual(self.post.player_name, "Komaeda307")
        self.assertTrue(watcher.done)
        self.assertEqual(watcher.saved, 0)

    def test_non_ranked_lobby_single_frame_glitch_does_not_report(self):
        readings = iter([
            {"tier": None, "division": None, "progress": None, "score": None, "name": "Komaeda301"},
            {"tier": None, "division": None, "progress": None, "score": None, "name": "Komaeda307"},
        ])
        reader = SimpleNamespace(
            cfg={"give_up_blank_reads": 2, "max_reads": 6, "language": "zh-CN"},
            read=lambda _frame, **_kw: next(readings),
        )
        watcher = lobby.LobbyWatcher(reader, self.post, self.conn, self.logs.append)

        watcher.update("lobby", "frame", self.t0)
        watcher.update("lobby", "frame", self.t0 + timedelta(seconds=1))
        self.assertIsNone(self.post.player_name)

    def test_rank_failure_lobby_reports_stable_name_once_and_overrides_summary(self):
        self.post.on_player_name("Komaeda301", self.t0, "总结页")
        partial = {
            "tier": "钻石", "division": None, "progress": None, "score": None,
            "name": "Komaeda307", "text_division": None, "emblem": None,
        }
        calls = []
        orig_on_name = self.post.on_player_name

        def spy(name, when, where):
            calls.append((name, where))
            return orig_on_name(name, when, where)

        self.post.on_player_name = spy
        reader = SimpleNamespace(
            cfg={"give_up_blank_reads": 2, "max_reads": 4, "language": "zh-CN"},
            read=lambda _frame, **_kw: dict(partial),
        )
        watcher = lobby.LobbyWatcher(reader, self.post, self.conn, self.logs.append)

        for i in range(4):
            watcher.update("lobby", "frame", self.t0 + timedelta(seconds=10 + i))

        self.assertEqual(self.post.player_name, "Komaeda307")
        self.assertEqual(calls, [("Komaeda307", "大厅")])
        self.assertEqual(watcher.saved, 0)

    def test_ranked_lobby_save_does_not_duplicate_on_player_name(self):
        good = {
            "tier": "白金", "division": "IV", "progress": 142, "score": 9142,
            "name": "Komaeda307", "text_division": "IV", "emblem": "IV",
        }
        calls = []
        orig_on_name = self.post.on_player_name

        def spy(name, when, where):
            calls.append((name, where))
            return orig_on_name(name, when, where)

        self.post.on_player_name = spy
        reader = SimpleNamespace(
            cfg={"give_up_blank_reads": 2, "max_reads": 6, "language": "zh-CN"},
            read=lambda _frame, **_kw: dict(good),
        )
        watcher = lobby.LobbyWatcher(reader, self.post, self.conn, self.logs.append)

        with patch("lobby.storage.save_lobby") as save_lobby, patch("calibration.calibrate"):
            watcher.update("lobby", "frame", self.t0)
            watcher.update("lobby", "frame", self.t0 + timedelta(seconds=1))

        self.assertEqual(calls, [("Komaeda307", "大厅")])
        self.assertEqual(watcher.saved, 1)
        self.assertEqual(save_lobby.call_args[0][1]["player_name"], "Komaeda307")


def main():
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite(
        loader.loadTestsFromTestCase(case)
        for case in (LobbyPlayerNameAuthorityTests, PlayerNameAuthorityTests, LobbyNameDecoupleTests)
    )
    return unittest.TextTestRunner(verbosity=2, stream=sys.stdout).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
