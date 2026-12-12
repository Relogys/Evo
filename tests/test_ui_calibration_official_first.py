"""官方区域优先：官方区域读得出来就不用自动存下的校准；读不出来、坏了的配置怎么办，重启以后还记得。"""

import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fake_game  # noqa: F401  把 code/ 加进 import 路径

import numpy as np

import game_lang
import live_collect
import storage
from lobby import LobbyWatcher
from ui_calibration import CalibrationProfile, FieldCalibration, ProfileStore, RoiResolver, image_to_normalized
from ui_calibration.health import FAILURE_THRESHOLD, CalibrationHealth
from ui_calibration.resolver import official_summary_fingerprint

HD = (1920, 1080)
ODD = (1920, 1320)  # 16:11：官方没适配的比例
WIDE = 16 / 9


def profile(profile_id, size=HD, *, source="auto", aspect=None, page="summary", language="en", **metadata):
    roi = (100, 120, 220, 35)
    field = FieldCalibration("screen_summary", image_to_normalized(roi, size), roi, source=source, verified=True)
    now = "2026-12-11T00:00:00+00:00"
    return CalibrationProfile(profile_id, size, (0, 0, *size), {field.field: field}, now, now, page_type=page,
                              language=language, source=source, verified=True, game_aspect=aspect,
                              official_fingerprint=official_summary_fingerprint(language), metadata=metadata)


class OfficialFirstTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="evo-official-first-")))
        self.store = ProfileStore(self.root / "ui_calibration")

    def resolver(self, **options):
        return RoiResolver(self.store, official_first=True, **options)

    def test_suspended_page_only_blocks_matching_environment(self):
        self.store.save(profile("old", aspect=WIDE))
        resolver = self.resolver()
        resolver.guided_calibration_active = True
        for _ in range(FAILURE_THRESHOLD):
            resolver.record_result(("old",), False)
        self.assertFalse(resolver.may_calibrate("summary", HD, WIDE, language="en"))
        self.assertTrue(resolver.may_calibrate("summary", HD, 4 / 3, language="en"))
        self.assertTrue(resolver.may_calibrate("summary", HD, WIDE, language="zh-CN"))
        self.assertTrue(resolver.may_calibrate("summary", HD, WIDE, language="en", bars=(.02, 0, .02, 0)))

    def test_xp_failure_history_isolated_after_restart(self):
        health = self.resolver().health
        health.context = "zh-CN", None
        health.note_official("xp", HD, WIDE, False)
        new = self.resolver().health
        for context in (("en", None), ("zh-CN", (.02, 0, .02, 0))):
            new.context = context
            self.assertIsNone(new.official_failures("xp", HD, WIDE))
        new.context = "zh-CN", (0, 0, 0, 0)
        self.assertEqual(new.official_failures("xp", HD, WIDE), 1)
        self.assertIsNone(new.official_failures("xp", HD, 4 / 3))

    def test_progress_requires_matching_verified_fields(self):
        from ui_calibration import state

        path = self.root / "state.json"
        item = profile("partial", aspect=WIDE)
        self.store.save(item)

        def ready(language="en", bars=None):
            state.record_resolution_seen(HD, has_summary=False, has_pack=False, state_path=path,
                                         screen_context=(language, bars))
            result = state.build_calibration_status(self.store, path, aspect=WIDE)
            self.assertEqual(result["summary_ready"], result["wizard_steps"][1]["done"])
            return result["summary_ready"]

        self.assertFalse(ready())
        anchor = item.fields["screen_summary"]
        self.store.save(replace(item, fields={k: replace(anchor, field=k) for k in ("placement", "damage", "kda")}))
        self.assertTrue(ready())
        self.assertFalse(ready("zh-CN"))
        self.assertFalse(ready(bars=(.02, 0, .02, 0)))

    def test_auto_profiles_wait_until_official_regions_fail(self):
        self.store.save(profile("auto-hd"))
        resolver = self.resolver()
        self.assertFalse(resolver.resolve_summary(HD, "en", WIDE).active)  # 官方比例：官方区域先读
        self.assertFalse(resolver.may_calibrate("summary", HD, WIDE))
        for i in range(FAILURE_THRESHOLD):
            self.assertFalse(resolver.resolve_summary(HD, "en", WIDE).active, i)
            resolver.note_official("summary", HD, WIDE, False)
        resolved = resolver.resolve_summary(HD, "en", WIDE)
        self.assertTrue(resolved.active and not resolved.user_saved)
        self.assertTrue(resolver.may_calibrate("summary", HD, WIDE))
        self.assertTrue(self.resolver().resolve_summary(HD, "en", WIDE).active, "重启以后还记得官方区域读不出来")
        self.assertFalse(resolver.resolve_lobby(HD, "en", WIDE).active)
        resolver.note_official("summary", HD, WIDE, True)  # 官方区域又读出来了（比如 Evo 更新了规则）
        self.assertFalse(resolver.resolve_summary(HD, "en", WIDE).active)
        self.assertFalse(self.resolver().resolve_summary(HD, "en", WIDE).active)

    def test_user_saved_profiles_always_apply(self):
        for item in (profile("manual-hd", source="manual"),
                     profile("center-hd", saved_in_calibration_center=True)):
            self.store.save(item)
            resolved = self.resolver().resolve_summary(HD, "en", WIDE)
            self.assertTrue(resolved.active and resolved.user_saved, item.profile_id)
            self.store.delete(item.profile_id)

    def test_unadapted_ratio_tries_official_regions_too(self):
        self.store.save(profile("auto-odd", ODD, aspect=16 / 11))
        resolver = self.resolver()
        self.assertTrue(resolver.resolve_summary(ODD, "en", 16 / 11).active, "没试过：先当作读不出来")
        resolver.note_official("summary", ODD, 16 / 11, True)
        self.assertFalse(resolver.resolve_summary(ODD, "en", 16 / 11).active, "官方区域读得出来就不用")
        resolver.note_official("summary", ODD, 16 / 11, False)
        self.assertTrue(resolver.resolve_summary(ODD, "en", 16 / 11).active, "别的比例读不出来一次就用")

    def test_bad_profile_suspension_survives_restart(self):
        bad = profile("auto-hd")
        self.store.save(bad)
        resolver = self.resolver()
        for _ in range(FAILURE_THRESHOLD):
            resolver.note_official("summary", HD, WIDE, False)
        ids = resolver.resolve_summary(HD, "en", WIDE).profile_ids
        self.assertEqual(ids, ("auto-hd",))
        for i in range(FAILURE_THRESHOLD):
            self.assertEqual(resolver.record_result(ids, False), i == FAILURE_THRESHOLD - 1)
        self.assertFalse(resolver.resolve_summary(HD, "en", WIDE).active)
        self.assertFalse(resolver.may_calibrate("summary", HD, WIDE), "停用的配置再校准多半一样，不再校准")
        restarted = self.resolver()
        self.assertFalse(restarted.resolve_summary(HD, "en", WIDE).active, "重开游戏、重启 Evo 以后照样停用")
        self.assertEqual(restarted.suspended_profiles, {"auto-hd"})
        self.store.save(replace(bad, metadata={"repaired": True}))  # 玩家重新校准、保存
        self.assertTrue(restarted.resolve_summary(HD, "en", WIDE).active)
        self.assertFalse(restarted.suspended_profiles)

    def test_forget_page_starts_over_from_official_regions(self):
        health = CalibrationHealth(self.store.root)
        for _ in range(FAILURE_THRESHOLD):
            health.note_official("summary", HD, WIDE, False)
        health.forget_page("summary")
        self.assertEqual(CalibrationHealth(self.store.root).official_failures("summary", HD, WIDE), 0)
        (self.store.root / "health.json").write_text("{坏了", encoding="utf-8")
        self.assertIsNone(CalibrationHealth(self.store.root).official_failures("summary", HD, WIDE))

    def test_profile_folder_checked_every_few_seconds(self):
        clock = [0.0]
        resolver = self.resolver(check_seconds=2, clock=lambda: clock[0])
        self.store.save(profile("manual-hd", source="manual"))  # 同一个仓库对象存的：马上就看到
        self.assertTrue(resolver.resolve_summary(HD, "en", WIDE).active)
        other = ProfileStore(self.store.root)  # 面板进程存的
        other.delete("manual-hd")
        with patch.object(self.store, "revision_token", wraps=self.store.revision_token) as token:
            for _ in range(20):  # 结算页上每一帧都来查：2 秒内不再看文件夹
                self.assertTrue(resolver.resolve_summary(HD, "en", WIDE).active)
            token.assert_not_called()
            clock[0] += 2
            self.assertFalse(resolver.resolve_summary(HD, "en", WIDE).active)
            token.assert_called_once()


class XpVisitTests(unittest.TestCase):
    def setUp(self):
        self.tick = 0
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="evo-xp-")))
        self.enterContext(patch.object(live_collect, "time", SimpleNamespace(monotonic=lambda: self.tick)))
        self.enterContext(patch("live_collect._shot", return_value=False))
        self.rp = self.enterContext(patch("live_collect.read_rp", return_value=(None, {})))
        self.final = self.enterContext(patch("live_collect.read_xp", return_value=({"rp_delta": None}, ["missing"])))
        self.watcher = live_collect.ScreenWatcher(Mock(), {"screens": {"xp": {"label": "xp"}}},
            game_lang.load("xp.json", "zh-CN"), {}, {}, Mock(), self.folder, Mock(), keep_all=False)
        self.report = self.watcher.on_xp_official = Mock()

    def visit(self, frames):
        for _ in range(frames):
            self.watcher.update("xp", self.frame, datetime.now())
            self.tick += 1
        self.watcher.update(None, self.frame, datetime.now())

    def test_retries_count_once_and_skipped_animation_does_not_count(self):
        self.visit(1)
        self.report.assert_not_called()
        self.visit(8)
        self.assertGreater(self.rp.call_count, 1)
        self.assertEqual([c.args[1] for c in self.report.call_args_list], [False])

    def test_final_frame_recovery_and_valid_zero(self):
        self.final.return_value = ({"rp_delta": -48, "rp_shown": -48}, [])
        self.visit(6)
        self.rp.return_value = (0, {})
        self.final.return_value = ({"rp_delta": 0, "rp_shown": 0}, [])
        self.visit(6)
        self.assertEqual([c.args[1] for c in self.report.call_args_list], [True, True])

    def test_delayed_read_uses_previous_report_and_rejects_unmatched_rp(self):
        self.watcher.busy = lambda: self.tick >= 4
        self.visit(5)
        self.report.assert_not_called()
        self.watcher.on_xp_official = Mock()
        self.watcher.busy = lambda: False
        self.final.return_value = ({"rp_delta": 5, "rp_shown": 12}, ["mismatch"])
        self.watcher.update(None, self.frame, datetime.now())
        self.assertEqual([c.args[1] for c in self.report.call_args_list], [False])
        self.watcher.on_xp_official.assert_not_called()


class SummaryOrderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="evo-official-first-")))
        self.store = ProfileStore(self.root / "ui_calibration")
        self.store.save(profile("auto-hd", language="zh-CN"))
        self.resolver = RoiResolver(self.store, official_first=True)
        self.cfg = game_lang.load("summary.json", "zh-CN")
        self.clock = [0.0]
        self.conn = storage.connect(self.root / "test.db")
        self.addCleanup(self.conn.close)
        self.enterContext(patch.object(live_collect, "time", SimpleNamespace(monotonic=lambda: self.clock[0])))
        self.enterContext(patch("live_collect.detect_mode", return_value=None))
        self.enterContext(patch("live_collect.save_png"))
        self.enterContext(patch("layout.game_aspect", return_value=WIDE))
        self.enterContext(patch("layout.bars", return_value=None))
        self.enterContext(patch("live_collect.is_champion", return_value=False))

    def watcher(self):
        return live_collect.SummaryWatcher(Mock(), self.cfg, self.conn, Mock(info={}, match_id=None), self.root, Mock(),
                                           10, roi_resolver=self.resolver)

    def readings(self, official_ok):
        def read(_engine, _frame, _cfg, *, memo, roi_overrides):
            ok = official_ok or roi_overrides is not None
            values = {name: {"value": 1, "status": "ok", "score": 1, "label": name, "raw": "1"}
                      for name in self.cfg["fields"]}
            values.update(placement={**values["placement"], "value": 3}, kda={**values["kda"], "value": (1, 0, 0)},
                          survival_time={**values["survival_time"], "value": "1:01"})
            values["damage"].update(value=120 if ok else None, status="ok" if ok else "not_found")
            return values, live_collect.summary_problems(values)
        return read

    def visit(self, watcher, frames):
        now = datetime(2026, 12, 11, 20)
        for _ in range(frames):
            watcher.update(True, np.zeros((*HD[::-1], 3), np.uint8), now)
            self.clock[0] += 1
            if watcher.done:
                break
        watcher.update(False, None, now)

    def test_official_regions_read_first(self):
        watcher = self.watcher()
        with patch("live_collect.read_summary", side_effect=self.readings(True)) as read:
            self.visit(watcher, 12)
        self.assertTrue(all(call.kwargs["roi_overrides"] is None for call in read.call_args_list))
        self.assertEqual(watcher.saved, 1)
        self.assertEqual(self.resolver.health.official_failures("summary", HD, WIDE), 0)

    def test_switches_to_calibrated_regions_when_official_ones_fail(self):
        for _ in range(FAILURE_THRESHOLD - 1):  # 前两局官方区域已经没读出来
            self.resolver.note_official("summary", HD, WIDE, False)
        watcher = self.watcher()
        with patch("live_collect.read_summary", side_effect=self.readings(False)) as read:
            self.visit(watcher, 12)
        used = [call.kwargs["roi_overrides"] is not None for call in read.call_args_list]
        # 每秒一帧，满 2 秒时只读过 3 次，仍须等到第 4 次读完。
        self.assertEqual(used, [False] * 4 + [True, True])
        row, = storage.all_matches(self.conn)
        self.assertEqual(row["damage"], 120)
        self.assertFalse(row["needs_review"])
        self.assertEqual(self.resolver.health.official_failures("summary", HD, WIDE), FAILURE_THRESHOLD)

    def test_summary_fallback_waits_two_seconds(self):
        for _ in range(FAILURE_THRESHOLD):
            self.resolver.note_official("summary", HD, WIDE, False)
        watcher = self.watcher()
        frame = np.zeros((*HD[::-1], 3), np.uint8)
        now = datetime(2026, 12, 11, 20)
        with patch("live_collect.read_summary", side_effect=self.readings(False)) as read:
            for tick in (0, 0.3, 0.6, 0.9, 1.2, 1.5, 1.8, 1.99, 2.0):
                self.clock[0] = tick
                watcher.update(True, frame, now)
                self.assertEqual(watcher.visit["stuck"], tick >= 2.0)
                self.assertIsNone(read.call_args.kwargs["roi_overrides"])
            self.clock[0] = 2.3
            watcher.update(True, frame, now)
            self.assertIsNotNone(read.call_args.kwargs["roi_overrides"])

    def test_keeps_official_reading_when_calibrated_regions_are_worse(self):
        for _ in range(FAILURE_THRESHOLD):
            self.resolver.note_official("summary", HD, WIDE, False)
        watcher = self.watcher()

        def read(_engine, _frame, _cfg, *, memo, roi_overrides):
            values, _ = self.readings(True)(_engine, _frame, _cfg, memo=memo, roi_overrides=roi_overrides)
            if roi_overrides is not None:  # 校准过的区域读得更少
                values["kda"].update(value=None, status="not_found")
            values["placement"].update(value=None, status="not_found")  # 官方区域也缺名次：一直读不全
            return values, live_collect.summary_problems(values)

        with patch("live_collect.read_summary", side_effect=read):
            self.visit(watcher, 12)
        row, = storage.all_matches(self.conn)
        self.assertEqual((row["kills"], row["damage"]), (1, 120))
        profile_id, = self.resolver.resolve_summary(HD, "zh-CN", WIDE).profile_ids
        self.assertEqual(self.resolver.health.profile_failures(self.store.load(profile_id)), 1)


class LobbyOrderTests(unittest.TestCase):
    def test_lobby_reads_official_regions_first(self):
        reader = Mock(cfg={"max_reads": 4})
        good = {"tier": "白金", "division": "IV", "progress": 142, "score": 9142, "name": "Evo", "emblem": "IV",
                "text_division": "IV"}
        bad = dict.fromkeys(good)
        rois = {"lobby_panel": (1, 2, 3, 4)}
        official = Mock()
        watcher = LobbyWatcher(reader, Mock(player_name=None), None, Mock(), on_official=official)
        reader.read.side_effect = lambda frame, field_rois=None: good if field_rois is None else bad
        with patch("lobby.storage.save_lobby"), patch("calibration.calibrate"):
            for _ in range(2):
                watcher.update("lobby", "frame", datetime(2026, 12, 11, 20), field_rois=rois)
        self.assertTrue(all(call.kwargs.get("field_rois") is None for call in reader.read.call_args_list))
        official.assert_called_once_with("frame", True)
        watcher = LobbyWatcher(reader, Mock(player_name=None), None, Mock(), on_official=official)
        reader.read.reset_mock()
        reader.read.side_effect = lambda frame, field_rois=None: bad if field_rois is None else good
        with patch("lobby.storage.save_lobby"), patch("calibration.calibrate"):
            for _ in range(2):
                watcher.update("lobby", "frame", datetime(2026, 12, 11, 20), field_rois=rois)
        self.assertEqual([call.kwargs.get("field_rois") for call in reader.read.call_args_list], [None, rois] * 2)
        official.assert_called_once()  # 用校准过的区域读出来的，不算官方区域读出来


def main():
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(case)
                               for case in (OfficialFirstTests, SummaryOrderTests, LobbyOrderTests, XpVisitTests))
    return unittest.TextTestRunner(verbosity=2, stream=sys.stdout).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
