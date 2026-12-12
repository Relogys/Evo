"""验证识别校准中心的面板入口、安全边界、独立 OCR 和配置读写。"""

import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fake_game import CODE
from test_ui_calibration_anchors import draw_text, summary_image
from test_ui_calibration_hud import paste_template
from test_ui_calibration_live_auto import pack_image
from test_ui_calibration_lobby import MarkerOCR, NO_BARS
from test_ui_calibration_xp import NUMBERS

import cv2
import numpy as np
from flask import render_template, template_rendered
from PIL import Image, PngImagePlugin

import game_lang
import panel_app
import panel_ui_calibration
import paths
import storage
from legends import LegendDetector
from ui_calibration import (HUD_FIELDS, LOBBY_FIELDS, SUMMARY_FIELDS, XP_FIELDS,
                            CalibrationProfile, FieldCalibration, ProfileStore, RoiResolver,
                            image_to_normalized, official_hud_boxes, official_lobby_boxes,
                            official_summary_boxes, official_xp_boxes,
                            packs_rule_fingerprint, roi_iou, state)
from ui_calibration.models import PACK_FIELDS, SUMMARY_EDITABLE_FIELDS
from ui_calibration.teammates_roi import TEAMMATE_FIELD_NAMES
from ui_calibration.worker import MAX_REQUEST_BYTES, execute_request

REAL_CALIBRATION_NEEDED = state.calibration_needed
URL = "/tools/ui-calibration"
ONBOARDING_STATUS = "/api/ui-calibration/onboarding-status"
ONBOARDING_DISMISS = "/api/ui-calibration/onboarding-dismiss"
WIZARD_START = "/api/ui-calibration/start-auto-calibration"
WIZARD_STOP = "/api/ui-calibration/stop-auto-calibration"
ROOT = CODE.parent
STATIC = ROOT / "panel" / "static"
SIZE = (1920, 1080)
CUSTOM_ROI = [120, 370, 180, 60]
SHOWN_FIELDS = {"placement": "4", "squad_kills": "2", "kda": "3/2/5", "damage": "1250",
                "survival_time": "12:34", "revives": "1", "respawns": "2", "banner": "CHAMPION",
                "player_name": "EvoTest", "screen_summary": "Kills Assists"}
CALIBRATION_SIZE = (1920, 1440)
CALIBRATION_CONTENT = (0, 180, 1920, 1080)
DAMAGE_ROI = (919, 709, 180, 46)


def make_summary(rois, texts=SHOWN_FIELDS):
    frame = np.zeros((SIZE[1], SIZE[0], 3), dtype=np.uint8)
    for name, text in {**texts, "custom": "4321"}.items():
        x, y, w, h = CUSTOM_ROI if name == "custom" else rois[name]
        scale = 0.5 if name == "screen_summary" else 0.85
        font = cv2.FONT_HERSHEY_SIMPLEX
        (tw, th), _ = cv2.getTextSize(text, font, scale, 2)
        cv2.putText(frame, text, (x + (w - tw) // 2, y + (h + th) // 2), font, scale,
                    (255, 255, 255), 2, cv2.LINE_AA)
    output = io.BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "试读截图的元数据应在暂存时清掉")
    Image.fromarray(frame).save(output, format="PNG", pnginfo=metadata)
    return output.getvalue()


def make_shifted_summary():
    frame, _, truth, _, _ = summary_image(
        CALIBRATION_SIZE, content=CALIBRATION_CONTENT, champion=True,
        missing=("placement", "damage", "survival_time", "revives", "respawns", "player_name"))
    draw_text(frame, truth["placement"], "#1", 0.98)
    # 合成卡片按自己的字距排版，伤害独立向右偏移。
    for roi, value in (((825, 497, 180, 43), "EvoTest"), ((825, 806, 146, 57), "12:34"),
                       ((825, 895, 146, 50), "1"), ((825, 983, 146, 51), "2"), (DAMAGE_ROI, "1250")):
        draw_text(frame, roi, value, 0.85)
    output = io.BytesIO()
    Image.fromarray(frame).save(output, format="PNG")
    return output.getvalue()


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.app = panel_app.app
        self.client = self.app.test_client()
        self.token = self.app.config["TOKEN"]
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="evo-ui-cal-panel-"))).resolve()
        self.db = self.root / "data" / "evo.db"
        self.captures = self.root / "captures"
        self.workspace = self.db.parent / "ui_calibration" / "workspace"
        self.captures.mkdir()
        self.enterContext(patch.dict(self.app.config, DB=self.db, TESTING=True))
        self.enterContext(patch.multiple(paths, DATA_DIR=self.root, DB_DIR=self.db.parent, CAPTURES_DIR=self.captures))
        # 下面多数项看的是需要校准时（官方区域读不出来）的提示；平时不提示见 test_official_regions_hide_prompts
        self.enterContext(patch.object(state, "calibration_needed", return_value=True))
        self.rois = {name: box["pixel_roi"] for name, box in official_summary_boxes(SIZE, "en").items()}

    def post(self, path, **data):
        response = self.client.post(URL + path, data={"token": self.token, **data})
        response.request.input_stream.close()
        self.assertTrue(response.is_json, response.status_code)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        return response

    def upload(self, raw, **fields):
        return self.post("/image/upload", file=(io.BytesIO(raw), "任意的文件名.png"), **fields)

    def add_match(self, path):
        with closing(storage.connect(self.db)) as conn:
            return storage.insert_match(conn, {"ended_at": "2026-12-06 20:05:00", "evidence_path": str(path)})

    def result(self, response):
        self.assertEqual(response.status_code, 200, response.json)
        self.assertIs(response.json["ok"], True, response.json)
        return response.json

    def onboarding_status(self):
        response = self.client.get(ONBOARDING_STATUS)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        return self.result(response)["status"]

    def save_auto_profile(self, page, size, *, aspect=None):
        from ui_calibration.resolver import PAGE_FINGERPRINTS

        name = {"summary": "screen_summary", "lobby": "lobby_screen", "xp": "xp_screen",
                "hud": "hud_own_legend", "pack": "pack_button"}[page]
        fingerprint = packs_rule_fingerprint() if page == "pack" else PAGE_FINGERPRINTS[page]("en")
        roi = (100, 120, 220, 35)
        field = FieldCalibration(name, image_to_normalized(roi, size), roi, source="auto", verified=True)
        profile_id = f"{page}-{size[0]}x{size[1]}" + (f"-{aspect:.6f}" if aspect else "")
        now = "2026-12-09T00:00:00+00:00"
        required = {"summary": ("placement", "damage", "kda"), "lobby": ("lobby_panel",),
                    "xp": ("rp_shown", "combat_total", "bonus_total", "placement_total"), "hud": ("hud_damage",)}
        fields = {key: replace(field, field=key) for key in (name, *required.get(page, ()))}
        ProfileStore().save(CalibrationProfile(profile_id, size, (0, 0, *size), fields, now, now,
                                               page_type=page, language="en", source="auto", verified=True, game_aspect=aspect,
                                               official_fingerprint=fingerprint))
        ready = self.onboarding_status()
        state.record_calibrated(page, size, profile_id, has_summary=ready["summary_ready"], has_pack=ready["pack_ready"])

    def test_official_regions_hide_prompts(self):
        from ui_calibration.health import CalibrationHealth

        with patch.object(state, "calibration_needed", REAL_CALIBRATION_NEEDED):
            status = self.onboarding_status()
            self.assertFalse(status["should_show_onboarding"] or status["calibration_needed"])
            state.record_resolution_seen(SIZE, has_summary=False, has_pack=False)
            self.save_auto_profile("summary", SIZE)
            status = self.onboarding_status()
            self.assertFalse(status["should_show_onboarding"] or status["resolution_changed"]
                             or status["prompt_pack_after_match"] or status["needs_ranked_calibration"])
            html = self.client.get("/").get_data(as_text=True)
            self.assertNotIn("data-cal-onboarding", html)
            self.assertNotIn('data-cal-pack-prompt role="status">', html)
            health = CalibrationHealth(ProfileStore().root)
            for _ in range(3):
                health.note_official("summary", SIZE, None, False)
            self.assertTrue(self.onboarding_status()["prompt_pack_after_match"])
            health.note_official("summary", SIZE, None, True)
            self.assertFalse(self.onboarding_status()["prompt_pack_after_match"])
            odd = (1920, 1320)
            state.record_resolution_seen(odd, has_summary=False, has_pack=False,
                                         aspect_detection=(16 / 11, "16:11", False, 0))
            self.assertTrue(self.onboarding_status()["needs_ranked_calibration"])

    def test_first_open_and_onboarding_status(self):
        status = self.onboarding_status()
        self.assertIsNone(status["current_screen_size"])
        self.assertTrue(status["should_show_onboarding"])
        self.assertFalse(status["both_ready"])
        for key in ("core_ready", "full_ready", "pack_any_reward_ready", "pack_single_ready", "prompt_pack_after_match"):
            self.assertIs(status[key], False)
        self.assertEqual(status["pending_types"], ["summary", "pack"])
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        main = html.split("<main ", 1)[1].split("</main>", 1)[0]
        card = re.search(r"<section[^>]+data-cal-onboarding.*?</section>", main, re.S)[0]
        for word in ("首次使用自适应校准：请先打 1 把游戏并开 1 个箱子", "停留 1–2 秒", "OpenCV", "OCR",
                     "待校准（打 1 把游戏后自动完成）", "待校准（开 1 个箱子后自动完成）", "我知道了"):
            self.assertIn(word, card)
        self.assertIn('data-cal-dismiss', card)
        self.assertIn(f'action="{ONBOARDING_DISMISS}"', card)
        self.assertIn(f'name="token" value="{self.token}"', card)
        self.assertIn(f'href="{URL}">识别校准中心</a>', card)
        self.assertNotIn("data-cal-res-alert", main)
        self.assertNotRegex(card, r"(?i)\b(?:apex|legends)\b")

        with self.app.test_request_context("/esports/test/watch"):
            watch = render_template("esports_watch.html", event={"name": "测试"}, page_data={"follow": {}},
                                    teams=[], members=[], rec={})
        self.assertNotIn("data-cal-onboarding", watch)
        self.assertNotIn("data-cal-res-alert", watch)
        self.assertNotIn("calibration_notices.js", watch)

    def test_guided_calibration_endpoints_and_progress(self):
        state.record_resolution_seen(SIZE, has_summary=False, has_pack=False,
                                     aspect_detection=(16 / 9, "16:9", True, 0))
        state.set_onboarding_dismissed(True)
        self.save_auto_profile("lobby", SIZE)
        store = ProfileStore()
        saved = store.list_profiles()
        for route in (WIZARD_START, WIZARD_STOP):
            for data in ({}, {"token": "错误"}):
                self.assertEqual(self.client.post(route, data=data).status_code, 403)
            self.assertEqual(self.client.get(route).status_code, 405)
        self.assertFalse(state.load_state()["guided_calibration_active"])
        page = self.client.get(URL).get_data(as_text=True)
        self.assertIn("本机自动校准状态", page)
        self.assertIn("当前比例来源", page)
        self.assertIn('data-cal-center-aspect>官方比例 · 16:9（官方适配）<', page)
        self.assertIn('data-cal-center-wizard hidden', page)
        for control in ("upload", "match", "page-type", "language", "aspect", "auto", "profiles",
                        "defaults", "import", "export", "delete-profile"):
            self.assertIn(f'id="ui-cal-{control}"', page)
        self.assertIn("按 Ctrl+V 粘贴剪贴板图片", page)
        self.assertIn('id="ui-cal-save-annotated" disabled>保存标注图', page)

        response = self.client.post(WIZARD_START, data={"token": self.token})
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        status = self.result(response)["status"]
        self.assertTrue(status["guided_calibration_active"])
        self.assertTrue(status["onboarding_dismissed"])
        self.assertEqual(store.list_profiles(), saved)
        self.assertEqual([item["key"] for item in status["wizard_steps"]], ["lobby", "summary", "xp_hud", "pack"])
        self.assertEqual([item["done"] for item in status["wizard_steps"]], [True, False, False, False])
        page = self.client.get(URL).get_data(as_text=True)
        self.assertIn('data-cal-center-wizard>', page)
        self.assertIn('data-cal-wizard-step="summary" aria-current="step"', page)
        self.assertIn('max="4" value="1"', page)
        self.assertIn(f'action="{WIZARD_STOP}"', page)
        for key, pending in (("summary", "xp_hud"), ("xp", "xp_hud"), ("hud", "pack"), ("pack", "pack")):
            self.save_auto_profile(key, SIZE)
            status = self.onboarding_status()
            self.assertEqual([item["key"] for item in status["wizard_steps"] if item["current"]], [pending])
            self.assertFalse(status["wizard_completed"])
        pack, = store.list_profiles("pack")
        partial = replace(pack.fields["pack_button"], field="pack_reward_title")
        store.save(replace(pack, fields={**pack.fields, partial.field: partial}))
        status = self.onboarding_status()
        self.assertTrue(status["pack_any_reward_ready"])
        self.assertFalse(status["full_ready"])
        self.assertTrue(status["prompt_pack_after_match"])
        single = replace(pack.fields["pack_button"], field="pack_single_anchor")
        store.save(replace(pack, fields={**pack.fields, partial.field: partial, single.field: single}))
        status = self.onboarding_status()
        self.assertTrue(status["wizard_completed"] and status["full_ready"])
        self.assertFalse(status["pack_reward_ready"] or status["prompt_pack_after_match"])
        self.assertTrue(all(item["done"] and not item["current"] for item in status["wizard_steps"]))
        self.assertEqual(status["ratio_source_label"], "官方比例 · 16:9（本机重新适配）")

        saved = store.list_profiles()
        response = self.client.post(WIZARD_STOP, data={"token": self.token})
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        stopped = self.result(response)["status"]
        self.assertFalse(stopped["guided_calibration_active"])
        self.assertTrue(stopped["wizard_completed"])
        self.assertEqual(stopped["ratio_source_label"], "官方比例 · 16:9（官方适配）")
        self.assertEqual(store.list_profiles(), saved)
        self.assertIn('data-cal-center-wizard hidden', self.client.get(URL).get_data(as_text=True))

    def test_ratio_source_uses_page_health_and_ignores_suspended_profiles(self):
        from ui_calibration.health import FAILURE_THRESHOLD, CalibrationHealth

        idle = self.onboarding_status()
        self.assertEqual((idle["ratio_source_tone"], idle["ratio_source_label"]), ("idle", "等待检测游戏比例"))
        store = ProfileStore()
        for size, ratio, label in ((SIZE, 16 / 9, "16:9"), ((1920, 1320), 16 / 11, "16:11")):
            supported = size == SIZE
            state.record_resolution_seen(size, has_summary=False, has_pack=False,
                                         aspect_detection=(ratio, label, supported, 0))
            for page in ("summary", "lobby", "xp", "hud"):
                self.save_auto_profile(page, size, aspect=None if supported else ratio)
            health = CalibrationHealth(store.root)
            if supported:
                self.assertEqual(self.onboarding_status()["ratio_source_tone"], "official")
                for _ in range(FAILURE_THRESHOLD):
                    health.note_official("lobby", size, ratio, False)
            adapted = self.onboarding_status()
            prefix = "官方比例" if supported else "非官方比例"
            self.assertEqual(adapted["ratio_source_label"], f"{prefix} · {label}（本机重新适配）")
            lobby = next(p for p in store.list_profiles("lobby") if p.resolution == size)
            for _ in range(FAILURE_THRESHOLD):
                health.note_profile(lobby, False)
            status = self.onboarding_status()
            self.assertEqual(status["ratio_source_tone"], "official" if supported else "pending")
            self.assertFalse(status["lobby_ready"])

    def test_dismiss_onboarding_requires_csrf_and_persists(self):
        for fields in ({}, {"token": "wrong"}):
            denied = self.client.post(ONBOARDING_DISMISS, data=fields)
            self.assertEqual(denied.status_code, 403)
            self.assertEqual(denied.headers.get("Cache-Control"), "no-store")
        self.assertTrue(self.onboarding_status()["should_show_onboarding"])

        invalid = self.client.post(ONBOARDING_DISMISS, data={"token": self.token, "dismissed": "null"})
        self.assertEqual((invalid.status_code, invalid.headers.get("Cache-Control")), (400, "no-store"))
        self.assertTrue(self.onboarding_status()["should_show_onboarding"])
        response = self.client.post(ONBOARDING_DISMISS, data={"token": self.token})
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        self.assertFalse(self.result(response)["status"]["should_show_onboarding"])
        self.assertTrue(state.load_state()["onboarding_dismissed"])
        self.assertNotIn("data-cal-onboarding", self.client.get("/").get_data(as_text=True))

        reopened = self.client.post(ONBOARDING_DISMISS, data={"token": self.token, "dismissed": "false"})
        self.assertTrue(self.result(reopened)["status"]["should_show_onboarding"])

    def test_both_profiles_complete_onboarding_and_center_lists_saved_sizes(self):
        state.record_resolution_seen(SIZE, has_summary=False, has_pack=False)
        self.save_auto_profile("summary", SIZE)
        status = self.onboarding_status()
        self.assertTrue(status["summary_ready"])
        self.assertFalse(status["pack_ready"])
        self.assertIs(status["prompt_pack_after_match"], True)
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('已校准 · 1920×1080', html)
        self.assertIn('待校准（开 1 个箱子后自动完成）', html)
        self.assertIn('data-cal-pack-prompt role="status">', html)
        self.assertIn('本局战绩区域已自动适配完成，请前往游戏内「组合包」页面开启 1 个组合包以自动完成开箱适配', html)
        self.save_auto_profile("pack", SIZE)
        status = self.onboarding_status()
        self.assertTrue(status["both_ready"])
        self.assertFalse(status["should_show_onboarding"])
        self.assertIs(status["prompt_pack_after_match"], False)
        self.assertFalse(status["onboarding_dismissed"])
        self.assertEqual(status["pending_types"], [])
        page = self.client.get(URL).get_data(as_text=True)
        self.assertNotIn("data-cal-onboarding", page)
        self.assertNotIn("data-cal-res-alert", page)
        card = re.search(r'<section class="card ui-cal-local".*?</section>', page, re.S)[0]
        self.assertEqual(card.count('1920×1080</dd>'), 3)
        self.assertIn('data-cal-center-status', card)
        self.assertIn('data-cal-center-aspect', card)
        self.assertIn('data-cal-center-resolution', card)
        self.assertIn('data-cal-center-event', card)
        self.assertEqual(card.count('data-cal-center-badge'), 6)
        for key in ('summary', 'pack', 'pack_reward', 'xp', 'lobby', 'hud'):
            self.assertIn(f'data-cal-center-page="{key}"', card)
            self.assertIn(f'data-cal-sizes="{key}"', card)
        self.assertIn('data-cal-pack-prompt role="status" hidden', page)
        self.assertIn(status["last_event"], card)

    def test_reward_card_distinguishes_single_from_batch_calibration(self):
        self.save_auto_profile("pack", SIZE)
        store = ProfileStore()
        profile = store.list_profiles("pack")[0]
        seed = profile.fields["pack_button"]
        fields = {**profile.fields, "pack_single_anchor": replace(seed, field="pack_single_anchor")}

        def reward_card():
            html = self.client.get(URL).get_data(as_text=True)
            return re.search(r'data-cal-center-page="pack_reward">(.*?)</div>', html, re.S)[1]

        store.save(replace(profile, fields=fields), overwrite=True)
        self.assertIn('data-cal-center-badge>单包已校准</dd>', reward_card())
        self.assertIn('>待批量校准</dd>', reward_card())

        fields.update({name: replace(seed, field=name) for name in state.PACK_REWARD_REQUIRED_FIELDS
                       if name != "pack_reward_currency"})
        store.save(replace(profile, fields=fields), overwrite=True)
        self.assertEqual(self.onboarding_status()["pack_reward_missing"], ["奖励货币"])
        card = reward_card()
        self.assertIn('data-cal-center-badge>单包已校准</dd>', card)
        self.assertIn('data-cal-center-reward-detail title="缺：奖励货币">缺：奖励货币</dd>', card)

        fields["pack_reward_currency"] = replace(seed, field="pack_reward_currency")
        store.save(replace(profile, fields=fields), overwrite=True)
        self.assertEqual(self.onboarding_status()["pack_reward_missing"], [])
        card = reward_card()
        self.assertIn('data-cal-center-badge>已校准</dd>', card)
        self.assertIn('data-cal-center-reward-detail title="" hidden>', card)

    def test_resolution_change_after_dismissal_shows_pending_items(self):
        self.result(self.client.post(ONBOARDING_DISMISS, data={"token": self.token, "dismissed": "true"}))
        state.record_resolution_seen(SIZE, has_summary=False, has_pack=False)
        self.save_auto_profile("summary", SIZE)
        self.save_auto_profile("pack", SIZE)
        new_size = (2560, 1440)
        state.record_resolution_seen(new_size, has_summary=False, has_pack=False)
        self.save_auto_profile("summary", new_size)
        status = self.onboarding_status()
        self.assertTrue(status["resolution_changed"])
        self.assertFalse(status["should_show_onboarding"])
        self.assertEqual(status["previous_screen_size"], list(SIZE))
        self.assertEqual(status["pending_types"], ["pack"])
        self.assertEqual(status["summary_sizes"], [list(SIZE), list(new_size)])
        self.assertEqual(status["pack_sizes"], [list(SIZE)])
        html = self.client.get(URL).get_data(as_text=True)
        self.assertNotIn("data-cal-onboarding", html)
        self.assertIn("data-cal-res-alert", html)
        self.assertIn('data-cal-resolution>2560×1440<', html)
        self.assertIn('data-cal-pending="summary" hidden', html)
        self.assertIn('data-cal-pending="pack">开箱计数器区域（下次开箱）', html)
        self.assertIn('1920×1080、2560×1440</dd>', html)
        self.save_auto_profile("pack", new_size)
        status = self.onboarding_status()
        self.assertTrue(status["both_ready"])
        self.assertFalse(status["resolution_changed"])
        self.assertNotIn("data-cal-res-alert", self.client.get(URL).get_data(as_text=True))

    def test_pack_prompt_remains_visible_after_dismissing_onboarding(self):
        state.set_onboarding_dismissed(True)
        state.record_resolution_seen(SIZE, has_summary=False, has_pack=False)
        self.save_auto_profile("hud", SIZE)
        status = self.onboarding_status()
        self.assertFalse(status["should_show_onboarding"])
        self.assertFalse(status["resolution_changed"])
        self.assertTrue(status["prompt_pack_after_match"])
        html = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("data-cal-onboarding", html)
        self.assertIn('data-cal-pack-prompt role="status">', html)
        self.save_auto_profile("pack", SIZE)
        self.assertNotIn("data-cal-pack-prompt", self.client.get("/").get_data(as_text=True))

    def test_unadapted_aspect_notice_after_dismissal(self):
        size, ratio = (2560, 1440), 16 / 11
        state.set_onboarding_dismissed(True)
        self.save_auto_profile("summary", size)
        state.record_resolution_seen(size, has_summary=False, has_pack=False,
                                     aspect_detection=(ratio, "16:11", False, 1))
        self.save_auto_profile("lobby", size, aspect=ratio)
        status = self.onboarding_status()
        self.assertIs(status["official_aspect_supported"], False)
        self.assertEqual(status["detected_aspect_label"], "16:11")
        self.assertEqual(status["ignored_profile_count"], 1)
        self.assertFalse(status["summary_ready"])
        self.assertTrue(status["lobby_ready"])
        self.assertFalse(status["prompt_pack_after_match"])
        html = self.client.get(URL).get_data(as_text=True)
        banner = re.search(r'<div[^>]+data-cal-aspect-alert.*?</div>', html, re.S)[0]
        self.assertIn('data-cal-aspect-label>16:11<', banner)
        self.assertIn('请打 1 把排位赛', banner)
        self.assertIn('data-cal-core-pending="lobby" hidden', banner)
        self.assertIn('data-cal-core-pending="summary">总结页', banner)
        self.assertNotIn('data-cal-onboarding', html)
        self.assertIn('data-cal-center-aspect>非官方比例 · 16:11（待重新适配）<', html)
        self.save_auto_profile("hud", size, aspect=ratio)
        self.assertTrue(self.onboarding_status()["prompt_pack_after_match"])
        for page in ("summary", "xp"):
            self.save_auto_profile(page, size, aspect=ratio)
        self.assertTrue(self.onboarding_status()["core_ready"])
        self.assertNotIn("data-cal-aspect-alert", self.client.get(URL).get_data(as_text=True))

    @unittest.skipUnless(shutil.which("node"), "没有 Node.js")
    def test_visible_notices_poll_progress_and_stop_after_completion(self):
        script = r"""
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { runInNewContext } = require('node:vm');
const script = readFileSync(process.argv[1], 'utf8');
const node = (props = {}) => ({
  hidden: false, inert: false, contains: () => false, getClientRects: () => [1],
  ...props,
});
function classList() {
  const list = new Set();
  list.toggle = (name, enabled) => enabled ? list.add(name) : list.delete(name);
  return list;
}

function openPage(isOnboarding, hasCenter = false, hasAspectAlert = false) {
  const makeStep = (calStep) => node({
    dataset: { calStep, pendingText: '待校准' }, textContent: '待校准', classList: classList(),
  });
  const steps = ['summary', 'pack'].map(makeStep);
  const packPrompt = node({ hidden: true });
  const resolution = { textContent: '' };
  const pending = ['summary', 'pack'].map((calPending) => node({ dataset: { calPending } }));
  const onboarding = isOnboarding ? node({ querySelector: () => null, querySelectorAll: () => steps }) : null;
  const alert = isOnboarding || hasAspectAlert ? null : node({
    isConnected: true, querySelector: () => resolution, querySelectorAll: () => pending,
  });
  const centerPages = ['lobby', 'xp', 'hud', 'pack_reward'].map((calCenterPage) => {
    const badge = { textContent: '' }, sizes = { textContent: '' }, detail = { textContent: '' };
    return node({ dataset: { calCenterPage }, classList: classList(), badge, sizes, detail,
      querySelector: (selector) => ({ '[data-cal-center-badge]': badge, '[data-cal-sizes]': sizes,
        '[data-cal-center-reward-detail]': detail }[selector]) });
  });
  const centerEvent = { textContent: '' };
  const centerAspect = node({ textContent: '', parentElement: { dataset: {} } });
  const wizardRows = ['lobby', 'summary', 'xp_hud', 'pack'].map((calWizardStep) => {
    const check = node(), attrs = new Map();
    return node({ dataset: { calWizardStep }, check, attrs, classList: classList(),
      querySelector: () => check, setAttribute: (key, value) => attrs.set(key, value),
      removeAttribute: (key) => attrs.delete(key) });
  });
  const complete = node(), bar = { value: 0 }, wizardError = node();
  const wizard = node({ hidden: true, querySelectorAll: () => wizardRows,
    querySelector: (selector) => ({ '[data-cal-wizard-progress]': bar, '[data-cal-wizard-complete]': complete }[selector]) });
  function wizardButton(action) {
    const button = node({ setAttribute: () => {}, focus: () => { document.activeElement = button; } });
    button.form = { action, addEventListener(event, callback) { assert.equal(event, 'submit'); this.submit = callback; } };
    return button;
  }
  const start = wizardButton('/start'), stop = wizardButton('/stop'), posts = [];
  const center = hasCenter ? node({
    querySelector: (selector) => ({ '[data-cal-center-event]': centerEvent, '[data-cal-center-resolution]': resolution,
      '[data-cal-center-aspect]': centerAspect, '[data-cal-center-wizard]': wizard, '[data-cal-wizard-error]': wizardError,
      '[data-cal-start-wizard]': start, '[data-cal-stop-wizard]': stop }[selector]),
    querySelectorAll: () => centerPages,
  }) : null;
  const aspectLabel = { textContent: '' };
  const pendingCore = ['lobby', 'hud', 'summary', 'xp'].map((calCorePending) => node({ dataset: { calCorePending } }));
  const aspectAlert = node({
    isConnected: hasAspectAlert, querySelector: () => aspectLabel, querySelectorAll: () => pendingCore,
    setAttribute: () => {},
  });
  const aspectTemplate = { content: { firstElementChild: { cloneNode: () => aspectAlert } } };
  const notices = {
    dataset: { calStatusUrl: '/status' },
    toggleAttribute: () => {},
    parentElement: { querySelector: () => center },
    querySelector: (selector) => ({ '[data-cal-onboarding]': onboarding, '[data-cal-res-alert]': alert,
      '[data-cal-pack-prompt]': packPrompt,
      '[data-cal-aspect-alert]': hasAspectAlert ? aspectAlert : null,
      '[data-cal-aspect-template]': aspectTemplate }[selector]),
    append: (item) => { item.isConnected = true; },
  };
  let timer, visibilityChanged, status;
  let requests = 0;
  const document = {
    visibilityState: 'hidden', querySelector: () => notices,
    addEventListener: (event, callback) => { assert.equal(event, 'visibilitychange'); visibilityChanged = callback; },
  };
  runInNewContext(script, {
    document, AbortController, URLSearchParams, FormData: class extends Map {
      constructor() { super([['token', 'test-token']]); }
    }, matchMedia: () => ({ matches: true }),
    setTimeout: (callback, delay) => { assert.equal(delay, 5000); timer = callback; return 1; },
    clearTimeout: () => { timer = undefined; },
    fetch: async (url, options) => {
      if (options.method === 'POST') {
        assert.equal(options.body.get('token'), 'test-token');
        posts.push(url);
        return { ok: Boolean(status), json: async () => ({ ok: true, status }) };
      }
      assert.equal(url, '/status');
      requests += 1;
      return { ok: true, json: async () => ({ ok: true, status }) };
    },
  });
  assert.equal(timer, undefined, '后台打开时不轮询');
  const setVisibility = (visibility) => { document.visibilityState = visibility; visibilityChanged(); };
  setVisibility('visible');
  async function poll(nextStatus) {
    status = nextStatus;
    assert.equal(typeof timer, 'function');
    await timer();
  }
  const submit = (button, nextStatus) => {
    status = nextStatus;
    return button.form.submit({ preventDefault() {} });
  };
  return { onboarding, alert, packPrompt, steps, resolution, pending, centerPages, centerAspect, centerEvent, poll, setVisibility,
    aspectAlert, aspectLabel, pendingCore, wizardRows, wizard, wizardError, complete, bar, start, stop, posts, submit,
    focused: () => document.activeElement,
    polling: () => Boolean(timer), requests: () => requests };
}

(async () => {
  const progress = {
    current_screen_size: [2560, 1440], summary_ready: true, pack_ready: false,
    both_ready: false, pending_types: ['pack'], resolution_changed: true, prompt_pack_after_match: true,
  };
  const finished = { ...progress, pack_ready: true, both_ready: true, pending_types: [], resolution_changed: false,
    prompt_pack_after_match: false };
  const first = openPage(true);
  first.setVisibility('hidden');
  assert.equal(first.polling(), false);
  assert.equal(first.requests(), 0);
  first.setVisibility('visible');
  await first.poll({ ...progress, should_show_onboarding: true });
  assert.equal(first.steps[0].textContent, '已校准 · 2560×1440');
  assert.equal(first.steps[1].textContent, '待校准');
  assert.equal(first.onboarding.hidden, false);
  assert.equal(first.packPrompt.hidden, false);
  await first.poll(finished);
  assert.equal(first.steps[1].textContent, '已校准 · 2560×1440');
  assert.equal(first.onboarding.hidden, true);
  assert.equal(first.packPrompt.hidden, true);
  assert.equal(first.polling(), false);
  first.setVisibility('visible');
  assert.equal(first.polling(), false);

  const switched = openPage(false);
  await switched.poll(progress);
  assert.equal(switched.resolution.textContent, '2560×1440');
  assert.deepEqual(switched.pending.map((item) => item.hidden), [true, false]);
  await switched.poll(finished);
  assert.equal(switched.alert.hidden, true);
  assert.equal(switched.polling(), false);

  const aspectProgress = { ...finished, needs_ranked_calibration: true,
    detected_aspect_label: '16:11', pending_core_types: ['hud', 'xp'] };
  const unadapted = openPage(false, false, true);
  await unadapted.poll(aspectProgress);
  assert.equal(unadapted.aspectLabel.textContent, '16:11');
  assert.deepEqual(unadapted.pendingCore.map((item) => item.hidden), [true, false, true, false]);
  await unadapted.poll(finished);
  assert.equal(unadapted.aspectAlert.hidden, true);
  assert.equal(unadapted.polling(), false);

  const switchedAspect = openPage(false);
  await switchedAspect.poll(aspectProgress);
  assert.equal(switchedAspect.alert.hidden, true);
  assert.equal(switchedAspect.aspectAlert.isConnected, true);

  const center = openPage(false, true);
  const wizardSteps = ['lobby', 'summary', 'xp_hud', 'pack'].map((key, index) => ({ key, current: index === 0, done: false }));
  const pendingSource = { ratio_source_label: '非官方比例 · 16:11（待重新适配）', ratio_source_tone: 'pending' };
  await center.poll({ ...finished, ...pendingSource, wizard_steps: wizardSteps,
    lobby_sizes: [[2560, 1440]], xp_sizes: [[1920, 1080]], lobby_ready: true,
    hud_sizes: [[1920, 1080], [2560, 1440]], pack_reward_sizes: [], last_event: '已保存大厅校准',
    pack_single_ready: true, pack_reward_ready: false, pack_reward_missing: ['奖励货币'],
    detected_aspect_label: '16:11', official_aspect_supported: false });
  assert.deepEqual(center.centerPages.map((page) => page.sizes.textContent),
    ['2560×1440', '1920×1080', '1920×1080、2560×1440', '—']);
  assert.equal(center.centerPages[0].classList.has('is-ready'), true);
  assert.equal(center.centerPages[0].badge.textContent, '已校准');
  assert.equal(center.centerPages[1].badge.textContent, '待校准');
  const reward = center.centerPages[3];
  assert.equal(reward.badge.textContent, '单包已校准');
  assert.equal(reward.classList.has('is-ready'), false);
  assert.equal(reward.detail.textContent, '缺：奖励货币');
  assert.equal(reward.detail.title, '缺：奖励货币');
  assert.equal(reward.detail.hidden, false);
  assert.equal(center.centerAspect.textContent, pendingSource.ratio_source_label);
  assert.equal(center.centerAspect.parentElement.dataset.ratioTone, 'pending');
  assert.equal(center.centerEvent.textContent, '已保存大厅校准');
  const official = { ...finished, ratio_source_label: '官方比例 · 16:9（官方适配）', ratio_source_tone: 'official',
    pack_single_ready: true, pack_reward_ready: true, pack_reward_missing: [], wizard_steps: wizardSteps };
  await center.poll(official);
  assert.equal(reward.badge.textContent, '已校准');
  assert.equal(reward.classList.has('is-ready'), true);
  assert.equal(reward.detail.hidden, true);
  assert.equal(reward.detail.title, '');
  assert.equal(center.centerAspect.textContent, official.ratio_source_label);
  assert.equal(center.centerAspect.parentElement.dataset.ratioTone, 'official');
  assert.equal(center.wizard.hidden, true);
  await center.submit(center.start, null);
  assert.match(center.wizardError.textContent, /没能开启/);
  const active = { ...official, guided_calibration_active: true,
    wizard_steps: wizardSteps.map((step, index) => ({ ...step, done: index === 0, current: index === 1 })) };
  await center.submit(center.start, active);
  assert.equal(center.wizardError.hidden, true);
  assert.equal(center.wizard.hidden, false);
  assert.equal(center.start.disabled, true);
  assert.equal(center.focused(), center.stop);
  assert.equal(center.bar.value, 1);
  assert.equal(center.wizardRows[0].check.hidden, false);
  assert.equal(center.wizardRows[1].attrs.get('aria-current'), 'step');
  await center.poll({ ...active, wizard_completed: true,
    wizard_steps: wizardSteps.map((step) => ({ ...step, done: true, current: false })) });
  assert.equal(center.complete.hidden, false);
  assert.equal(center.bar.value, 4);
  await center.submit(center.stop, official);
  assert.deepEqual(center.posts, ['/start', '/start', '/stop']);
  assert.equal(center.wizard.hidden, true);
  assert.equal(center.start.disabled, false);
  assert.equal(center.focused(), center.start);
  assert.equal(center.polling(), true);
  center.setVisibility('hidden');
  assert.equal(center.polling(), false);
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
        done = subprocess.run(["node", "-e", script, str(STATIC / "calibration_notices.js")], capture_output=True, timeout=10)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", errors="replace"))

    def test_links_and_page_context(self):
        """工具和设置均可进入，侧栏标记当前工具组并只列出可用战绩。"""
        picture = self.captures / "总结.png"
        Image.new("RGB", (32, 24)).save(picture)
        older = [self.add_match(picture.relative_to(self.root)) for _ in range(13)]
        self.add_match(self.captures / "不存在.png")
        invalid = self.captures / "坏图.png"
        invalid.write_bytes(b"not a png")
        self.add_match(invalid)
        self.add_match(self.root / "bad.png")
        rendered = []

        def capture(_app, template, context):
            rendered.append((template.name, context))

        with template_rendered.connected_to(capture, self.app):
            page = self.client.get(URL)
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('id="ui-cal-app"', html)
        self.assertIn("识别校准中心", html)
        bootstrap = json.loads(re.search(r'<script type="application/json" id="ui-cal-bootstrap">(.*?)</script>',
                                         html, re.S)[1])
        self.assertEqual(bootstrap["token"], self.token)
        self.assertEqual(bootstrap["urls"]["testAll"], URL + "/test-all")
        self.assertEqual(bootstrap["urls"]["autoCalibrate"], URL + "/auto-calibrate")
        self.assertEqual(bootstrap["urls"]["recalibrateField"], URL + "/recalibrate-field")
        self.assertEqual(bootstrap["urls"]["export"], URL + "/profile/export/__profile__")
        self.assertEqual({field["name"] for field in bootstrap["summaryFields"]}, set(SUMMARY_EDITABLE_FIELDS))
        self.assertEqual({field["name"] for field in bootstrap["packFields"]}, set(PACK_FIELDS))
        self.assertIn('<option value="pack">开箱页 / 奖励页</option>', html)
        for page_type, label, fields in (("xp", "经验值页", XP_FIELDS), ("lobby", "大厅", LOBBY_FIELDS),
                                         ("hud", "对局界面", HUD_FIELDS)):
            self.assertIn(f'<option value="{page_type}">{label}</option>', html)
            self.assertIn(f'data-cal-sizes="{page_type}"', html)
            self.assertCountEqual([field["name"] for field in bootstrap["extraPageFields"][page_type]], fields)
        self.assertIn('data-cal-sizes="pack_reward"', html)
        self.assertEqual([match["match_id"] for match in bootstrap["recentMatches"]], older[:0:-1])
        self.assertIn('<svg id="ui-cal-svg"', html)
        self.assertIn('<script type="module" src="/static/ui_calibration.js">', html)
        self.assertIn('<link rel="stylesheet" href="/static/ui_calibration.css">', html)
        for name in ("upload", "match", "page-type", "language", "aspect", "defaults", "viewport", "draw", "pan", "zoom-in",
                     "zoom-out", "fit", "actual-size", "binding", "x", "y", "w", "h", "test-field", "test-all", "problems",
                     "auto", "recalibrate-field", "confirmed", "diagnosis",
                     "save", "undo", "redo", "reset", "profiles", "delete-profile", "export", "import", "dialog"):
            self.assertIn(f'id="ui-cal-{name}"', html)
        nav = re.search(r'<nav class="nav".*?</nav>', html, re.S)[0]
        self.assertRegex(nav, r'<a (?=[^>]*href="/tools")(?=[^>]*class="active)(?=[^>]*aria-current="true")[^>]*>')
        self.assertEqual(len(panel_app.NAV), 9)
        self.assertIn('href="/packs"', nav)
        tools = self.client.get("/tools").get_data(as_text=True)
        self.assertIn(f'class="card tool-card" href="{URL}"', tools)
        self.assertIn("识别校准中心", tools)
        settings = self.client.get("/settings").get_data(as_text=True)
        self.assertIn(f'href="{URL}">打开校准中心</a>', settings)
        name, context = rendered[0]
        self.assertEqual(name, "tools_ui_calibration.html")
        self.assertEqual({key: ready for key, _, ready in context["page_types"]},
                         {"summary": True, "pack": True, "custom": True, "xp": True, "lobby": True, "hud": True})
        self.assertTrue(all(label for _, label in context["languages"]))
        self.assertEqual({field["name"] for field in context["summary_fields"]}, set(SUMMARY_EDITABLE_FIELDS))
        self.assertEqual([match["match_id"] for match in context["recent_matches"]], older[:0:-1])
        self.assertTrue(all("evidence_path" not in match for match in context["recent_matches"]))

    def test_static_assets(self):
        """静态资源可加载，脚本不把动态数据拼进 HTML。"""
        for name in ("ui_calibration.js", "ui_calibration_math.js", "ui_calibration.css"):
            with self.subTest(name=name), self.client.get(f"/static/{name}") as response:
                self.assertEqual(response.status_code, 200)
                if name.endswith(".js"):
                    self.assertNotRegex(response.get_data(as_text=True), r"\.innerHTML\s*(?:\+?=)(?!=)")

    @unittest.skipUnless(shutil.which("node"), "没有 Node.js")
    def test_clipboard_and_annotated_canvas(self):
        script = r"""
import assert from 'node:assert/strict';

function element() {
  const attrs = new Map(), events = new Map(), children = [];
  return {
    dataset: {}, style: {}, events, children, clientWidth: 600, clientHeight: 350,
    classList: { toggle() {}, add() {} },
    setAttribute: (key, value) => attrs.set(key, value), getAttribute: (key) => attrs.get(key),
    querySelectorAll: () => [], append: (...items) => children.push(...items),
    replaceChildren: (...items) => children.splice(0, children.length, ...items),
    addEventListener: (event, callback) => events.set(event, callback),
    get options() { return children; },
  };
}

const elements = new Map(), downloads = [], drawings = [], requests = [];
const ui = (key) => {
  if (!elements.has(key)) elements.set(key, element());
  return elements.get(key);
};
const base = 'http://localhost:5000';
globalThis.location = new URL(base);
globalThis.window = element();
globalThis.ResizeObserver = class { observe() {} };
globalThis.document = {
  ...element(),
  getElementById: (id) => ui(id.replace('ui-cal-', '')),
  createElementNS: () => element(),
  createElement: (tag) => {
    if (tag === 'canvas') return canvas;
    const item = element();
    if (tag === 'a') item.click = () => downloads.push([item.href, item.download]);
    return item;
  },
};
const context = {
  measureText: (text) => ({ width: [...text].length * 10 }),
};
for (const name of ['drawImage', 'strokeRect', 'fillRect', 'fillText']) {
  context[name] = (...args) => drawings.push([name, ...args]);
}
const canvas = {
  getContext: (type) => (assert.equal(type, '2d'), context),
  toBlob: (callback, type) => callback(new Blob(['annotated'], { type })),
};
const screenshot = new File(['screenshot'], 'clipboard.png', { type: 'image/png' });
const fileName = 'summary_1920x1080_20261212_102030.png';
const output = `ui_calibration/annotated/${fileName}`;
const routes = { upload: '/image/upload', testAll: '/test-all', saveAnnotated: '/annotated/save' };
ui('bootstrap').textContent = JSON.stringify({
  token: 'evo-token', urls: routes, pageTypes: [['summary', '战绩总结页', true]],
  languages: [['en', 'English']], summaryFields: [{ name: 'damage', label: '伤害' }],
  packFields: [], extraPageFields: {}, profiles: [], recentMatches: [],
});
ui('page-type').value = 'summary';
ui('language').value = 'en';
ui('aspect').value = 'auto';
globalThis.fetch = async (url, { method, body }) => {
  requests.push(url);
  assert.equal(method, 'POST');
  assert.equal(body.get('token'), 'evo-token');
  assert.equal(body.get('page_type'), 'summary');
  const data = { ok: true };
  if (url === routes.upload) {
    assert.equal(body.get('file').name, screenshot.name);
    Object.assign(data, { width: 1920, height: 1080, image_id: 'image', url: '/image/id', profiles: [],
      content_rect: [0, 0, 1920, 1080], official_boxes: {
        damage: { label: '伤害', pixel_roi: [21, 200, 80, 45] }, banner: { label: '横幅', pixel_roi: [40, 2, 120, 30] },
      } });
  } else if (url === routes.testAll) {
    data.result = { ok: true, fields: { damage: { status: 'ok', value: 1824, display_value: '1,824' } } };
  } else {
    assert.equal(url, routes.saveAnnotated);
    assert.equal(body.get('file').type, 'image/png');
    Object.assign(data, { filename: fileName, relative_path: output, download_url: `/${output}?t=evo-token` });
  }
  return { ok: true, json: async () => data };
};
await import('./panel/static/ui_calibration.js');
const paste = document.events.get('paste');
const settle = () => new Promise((resolve) => setImmediate(resolve));
let prevented = 0;
const preventDefault = () => prevented++;
paste({ clipboardData: { items: [{ type: 'text/plain' }] }, preventDefault });
assert.equal(prevented, 0);
assert.equal(requests.length, 0);
assert.equal(ui('save-annotated').disabled, true);
paste({ clipboardData: { items: [{ type: 'image/png', getAsFile: () => screenshot }] }, preventDefault });
await settle();
assert.equal(prevented, 1);
assert.deepEqual(requests, [routes.upload]);
assert.equal(ui('save-annotated').disabled, true);
Object.assign(ui('image'), { complete: true, naturalWidth: 1920, naturalHeight: 1080 });
ui('image').events.get('load')();
assert.equal(ui('save-annotated').disabled, false);
ui('test-all').events.get('click')();
await settle();
ui('save-annotated').events.get('click')();
await settle();
assert.deepEqual(requests, [routes.upload, routes.testAll, routes.saveAnnotated]);
assert.equal(canvas.width, 1920);
assert.equal(canvas.height, 1080);
assert.deepEqual(drawings[0], ['drawImage', ui('image'), 0, 0]);
assert.equal(drawings.filter(([action]) => action === 'strokeRect').length, 4);
const labels = drawings.filter(([action]) => action === 'fillText');
assert.equal(labels[0][1], '伤害: 1,824');
assert.ok(labels[0][3] < 200);
assert.equal(labels[1][1], '横幅: —');
assert.ok(labels[1][3] > 2 && labels[1][3] < 32);
assert.match(ui('status').textContent, /已保存到数据文件夹/);
assert.ok(ui('status').textContent.includes(output));
assert.deepEqual(downloads, [[`${base}/${output}?t=evo-token`, fileName]]);
"""
        done = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, timeout=10)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))

    @unittest.skipUnless(shutil.which("node"), "没有 Node.js")
    def test_javascript_math(self):
        """Node 检查 ES Module 语法、坐标精度、八个手柄和撤销历史。"""
        for path in [*sorted(STATIC.glob("ui_calibration*.js")), STATIC / "calibration_notices.js"]:
            done = subprocess.run(["node", "--check", str(path)], capture_output=True, timeout=10)
            self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        code = """
import assert from 'node:assert/strict';
import { applyHandleResize, applyMove, clampRect, clientToImagePoint, HistoryStack,
         rectToNormalized, normalizedToRect, calibrationConfirmation, calibrationSource, confirmationParams,
         editCalibrationBox, mergeCalibratedFields, replaceRecalibratedField } from './panel/static/ui_calibration_math.js';

for (const [sx, sy] of [[0.25, 0.25], [0.8, 1.2], [1, 1], [5, 5]]) {
  const svg = { left: -129.5, top: 81.25, width: 3840 * sx, height: 2160 * sy };
  const [x, y] = clientToImagePoint(svg.left + 1732.75 * sx, svg.top + 406.5 * sy, svg, 3840, 2160);
  assert.ok(Math.abs(x - 1732.75) < 1e-9 && Math.abs(y - 406.5) < 1e-9);
}
assert.deepEqual(clampRect([-8.2, 95.4, 26.5, 20], 100, 100), [0, 95, 18, 5]);
assert.deepEqual(clampRect([120, -10, 0, 0], 100, 100), [96, 0, 4, 4]);
assert.deepEqual(clampRect([90, 90, -15, -15], 100, 100), [75, 75, 15, 15]);
assert.deepEqual(applyMove([20, 20, 30, 25], -24, 220, 100, 100), [0, 75, 30, 25]);
const start = [20, 20, 30, 25];
const expected = { nw: [25, 27, 25, 18], n: [20, 27, 30, 18], ne: [20, 27, 35, 18],
  e: [20, 20, 35, 25], se: [20, 20, 35, 32], s: [20, 20, 30, 32],
  sw: [25, 20, 25, 32], w: [25, 20, 25, 25] };
for (const [handle, result] of Object.entries(expected)) {
  assert.deepEqual(applyHandleResize(start, handle, 5, 7, 100, 100), result, handle);
  for (const delta of [-200, -3.5, 0, 3.5, 200]) {
    const rect = applyHandleResize(start, handle, delta, delta, 100, 100);
    assert.deepEqual(rect, clampRect(rect, 100, 100), `${handle} ${delta}`);
  }
}
assert.deepEqual(applyHandleResize(start, 'nw', 50, 60, 100, 100), [50, 45, 20, 35]);
assert.deepEqual(applyHandleResize(start, 'se', 200, 200, 100, 100), [20, 20, 80, 80]);
assert.deepEqual(applyHandleResize([0, 0, 20, 10], 'e', -50, 0, 100, 100), [0, 0, 4, 10]);
for (const rect of [[17, 13, 253, 187], [1919, 1079, 1, 1]]) {
  assert.deepEqual(normalizedToRect(rectToNormalized(rect, 1920, 1080), 1920, 1080), rect);
}
const history = new HistoryStack();
assert.equal(history.undo(), undefined);
assert.equal(history.redo(), undefined);
const first = { roi: [1, 2, 3, 4] };
history.push(first);
first.roi[0] = 10;
history.push({ roi: [5, 6, 7, 8] });
assert.ok(history.canUndo());
const undone = history.undo();
assert.equal(undone.roi[0], 1);
undone.roi[0] = 99;
assert.ok(history.canRedo());
assert.equal(history.redo().roi[0], 5);
assert.equal(history.undo().roi[0], 1);
history.push({ roi: [9] });
assert.ok(!history.canRedo());
for (let step = 0; step < 60; step++) history.push(step);
for (let step = 58; step >= 9; step--) assert.equal(history.undo(), step);
assert.ok(!history.canUndo());

const damage = { name: 'damage', rect: [10, 10, 40, 20], source: 'assisted', uncertain: true, confirmed: false,
  saved: { anchor: 'center_card', anchor_offset: [7, 9], verified: false } };
const kda = { name: 'kda', rect: [10, 60, 40, 20], source: 'auto', confirmed: false };
const custom = { name: 'custom_1', rect: [0, 0, 5, 5], confirmed: true };
const isStandard = (name) => ['damage', 'kda'].includes(name);
const moved = editCalibrationBox(damage, [17, 12, 40, 20]);
assert.deepEqual([moved.source, moved.confirmed, moved.uncertain, moved.saved.anchor_offset],
  ['manual', true, false, [14, 11]]);
assert.deepEqual(JSON.parse(confirmationParams([custom, moved, kda], isStandard).confirmed_fields),
  { damage: moved.rect });
const unlocked = calibrationConfirmation(moved, false);
const generated = mergeCalibratedFields([custom, unlocked], [damage, kda], isStandard);
assert.equal(generated[2], custom);
assert.deepEqual(JSON.parse(confirmationParams(generated, isStandard).unconfirmed_fields), ['damage']);

const adjusted = replaceRecalibratedField(generated, { field_name: 'damage', pixel_roi: [21, 11, 40, 20],
  verified: true, reading: { score: 0.93 }, base_roi: [21, 11, 40, 20], anchor: 'center_card',
  anchor_offset: [13, 11] });
assert.deepEqual(adjusted[0].rect, [21, 11, 40, 20]);
assert.equal(adjusted[0].uncertain, false);
assert.deepEqual(adjusted[0].saved.anchor_offset, [13, 11]);
assert.equal(adjusted[1], kda);
assert.equal(adjusted[2], custom);
const entry = { source: 'auto', verified: true, user_confirmed: false };
const confirmed = { source: 'manual', verified: true, user_confirmed: true };
assert.equal(calibrationSource([entry, entry]), 'auto');
assert.equal(calibrationSource([entry, confirmed]), 'assisted');
assert.equal(calibrationSource([entry, { ...entry, verified: false }]), 'assisted');
assert.equal(calibrationSource([confirmed, { ...entry, user_confirmed: true }]), 'manual');

const calibrationHistory = new HistoryStack();
calibrationHistory.push({ fields: [moved, kda, custom], data: { bars: null }, readings: new Map() });
calibrationHistory.push({ fields: generated, data: { bars: [0, 0.125, 0, 0.125] }, readings: new Map() });
calibrationHistory.push({ fields: adjusted, data: { bars: [0, 0.125, 0, 0.125] },
  readings: new Map([['damage', 1250]]) });
assert.equal(calibrationHistory.undo().fields[0].uncertain, true);
const beforeAuto = calibrationHistory.undo();
assert.equal(beforeAuto.data.bars, null);
assert.equal(beforeAuto.fields[0].confirmed, true);
calibrationHistory.redo();
assert.equal(calibrationHistory.redo().readings.get('damage'), 1250);
"""
        done = subprocess.run(["node", "--input-type=module", "-e", code], cwd=ROOT, capture_output=True, timeout=10)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))

    def test_custom_profile_editor_roundtrip(self):
        """通用试读框可保存、恢复草稿、导入并删除，且不会进入总结页自动采集。"""
        resolution = (300, 200)
        roi = [10, 20, 30, 40]
        environment = {"language": "en", "page_type": "custom", "aspect": "4:3"}
        request = {**environment, "width": 300, "height": 200}
        data = self.result(self.post("/defaults", **request))
        ox, oy, sx, sy = data["base_transform"]
        x, y, w, h = roi
        field = {"field": "custom_1", "user_confirmed": True,
                 "base_roi": [(x - ox) / sx, (y - oy) / sy, w / sx, h / sy],
                 "normalized_roi": image_to_normalized(roi, resolution)}
        profile = {"profile_id": "draft", "resolution": resolution, "content_rect": data["content_rect"],
                   "language": "en", "page_type": "custom", "game_aspect": data["game_aspect"],
                   "fields": {"custom_1": field}}
        saved = self.result(self.post("/profile/save", profile=json.dumps(profile)))["profile"]
        reopened = self.result(self.post("/defaults", **request))
        self.assertIsNone(reopened["active_profile"])
        self.assertEqual(reopened["editor_profile"], saved)
        self.assertIsNone(self.result(self.post("/defaults", **{**request, "aspect": "16:9"}))["editor_profile"])
        response = self.client.get(URL + "/profile/export/draft", query_string={"t": self.token})
        self.assertEqual(response.json, saved)
        reset = self.result(self.post("/profile/reset", page_type="custom", profile_id="draft"))
        self.assertEqual(reset["deleted"], 1)
        imported = self.result(self.post("/profile/import", raw_json=response.get_data(as_text=True)))
        self.assertEqual(imported["profile"], saved)

        field["verified"] = True
        summary = {**profile, "profile_id": "summary-custom", "page_type": "summary", "verified": True}
        self.result(self.post("/profile/save", profile=json.dumps(summary)))
        defaults = self.result(self.post("/defaults", **{**request, "page_type": "summary"}))
        self.assertIsNone(defaults["active_profile"])
        self.assertEqual(defaults["editor_profile"]["profile_id"], "summary-custom")

    def test_import_requires_local_verification(self):
        """导入路由忽略 JSON 自报的验证状态，识别器只使用本机重新验证后的配置。"""
        self.save_auto_profile("summary", SIZE)
        self.assertTrue(RoiResolver().resolve_summary(SIZE, "en").active)
        raw = ProfileStore().export_json("summary-1920x1080")
        imported = self.result(self.post("/profile/import", raw_json=raw))["profile"]
        self.assertFalse(imported["verified"])
        self.assertFalse(imported["fields"]["screen_summary"]["verified"])
        self.assertFalse(RoiResolver().resolve_summary(SIZE, "en").active)

    def test_security_and_validation(self):
        """拒绝未授权请求、越界文件和无效截图或配置。"""
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint.startswith("ui_calibration.") and "POST" in rule.methods:
                with self.subTest(route=rule.rule):
                    self.assertEqual(self.client.post(rule.rule, data={}).status_code, 403)
        for query in (None, {"t": "不正确"}):
            response = self.client.get(URL + "/profile/export/local", query_string=query)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        for image_id in ("../secret", "%2e%2e%2fsecret", "A" * 24, "a" * 23):
            self.assertIn(self.client.get(URL + f"/image/{image_id}").status_code, (400, 404))
        self.assertEqual(self.upload(b"pretend PNG").status_code, 400)
        for size, format_name in (((15, 20), "PNG"), ((7681, 20), "PNG"), ((20, 4321), "PNG"), ((20, 20), "GIF")):
            with self.subTest(size=size, format=format_name):
                output = io.BytesIO()
                Image.new("RGB", size).save(output, format=format_name)
                self.assertEqual(self.upload(output.getvalue()).status_code, 400)
        self.assertEqual(self.upload(b"\0" * (panel_ui_calibration.MAX_IMAGE_BYTES + 1)).status_code, 400)
        self.assertEqual(self.upload(b"\0" * (panel_ui_calibration.MAX_IMAGE_BYTES + 1024 * 1024)).status_code, 413)
        external = self.root / "外部图片.png"
        Image.new("RGB", (32, 32)).save(external)
        self.assertEqual(self.post("/image/from-match", match_id=self.add_match(external)).status_code, 404)
        through_parent = Path("captures") / ".." / external.name
        self.assertEqual(self.post("/image/from-match", match_id=self.add_match(through_parent)).status_code, 404)
        self.assertEqual(self.post("/profile/import", raw_json="{broken").status_code, 400)
        self.assertEqual(self.post("/profile/import", file=(io.BytesIO(b"\xff"), "invalid.json")).status_code, 400)
        self.assertEqual(self.post("/defaults", width=1920, height=1080, language="../summary").status_code, 400)
        self.assertEqual(self.post("/defaults", width=1920, height=1080, bars="[0.5,0,0.5,0]").status_code, 400)
        self.assertEqual(self.post("/defaults", width=1920, height=1080, aspect="1e-320").status_code, 400)
        self.assertFalse(self.workspace.exists())

    def test_save_and_download_annotated_png(self):
        original = Image.new("RGBA", (1024, 384), (5, 40, 20, 127))
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("Comment", "导出时清除")
        upload = io.BytesIO()
        original.save(upload, format="PNG", pnginfo=metadata, compress_level=0)
        raw = upload.getvalue()
        self.assertGreater(len(raw), 1024 * 1024)
        with patch("panel_ui_calibration.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 12, 10, 20, 30)
            saved, second = [
                self.result(self.post("/annotated/save", page_type="summary", file=(io.BytesIO(raw), "ignored.png")))
                for _ in range(2)
            ]
        self.assertEqual(saved["filename"], "summary_1024x384_20261212_102030.png")
        self.assertEqual(second["filename"], "summary_1024x384_20261212_102031.png")
        self.assertEqual(saved["relative_path"], f'ui_calibration/annotated/{saved["filename"]}')
        actual = self.root / saved["relative_path"]
        self.assertEqual({p.name for p in actual.parent.iterdir()}, {saved["filename"], second["filename"]})
        with Image.open(actual) as image:
            self.assertEqual((image.format, image.size, image.mode), ("PNG", original.size, original.mode))
            self.assertEqual(image.tobytes(), original.tobytes())
            self.assertEqual(image.info, {})
        with self.client.get(saved["download_url"]) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "image/png")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertIn(f'attachment; filename={saved["filename"]}', response.headers["Content-Disposition"])
            self.assertEqual(response.data, actual.read_bytes())

    def test_rejects_invalid_annotated_posts_and_downloads(self):
        def save(raw, page_type="summary"):
            return self.post("/annotated/save", page_type=page_type, file=(io.BytesIO(raw), "anything.png"))

        output = io.BytesIO()
        Image.new("RGB", (32, 24)).save(output, format="PNG")
        png = output.getvalue()
        for token in (None, "错误"):
            data = {"page_type": "summary", "file": (io.BytesIO(png), "valid.png")}
            if token is not None:
                data["token"] = token
            with self.client.post(URL + "/annotated/save", data=data) as response:
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.post("/annotated/save", page_type="custom").status_code, 400)
        self.assertEqual(save(png, "../summary").status_code, 400)
        self.assertEqual(save(png[:40]).status_code, 400)
        for size, fmt in (((32, 24), "JPEG"), ((15, 16), "PNG"), ((7681, 16), "PNG"), ((16, 4321), "PNG")):
            with self.subTest(size=size, format=fmt):
                output = io.BytesIO()
                Image.new("RGB", size).save(output, format=fmt)
                self.assertEqual(save(output.getvalue()).status_code, 400)
        output = io.BytesIO()
        Image.new("RGB", (32, 24)).save(output, format="PNG", save_all=True,
                                       append_images=[Image.new("RGB", (32, 24), "red")])
        self.assertEqual(save(output.getvalue()).status_code, 400)
        self.assertEqual(save(b"\0" * (panel_ui_calibration.MAX_IMAGE_BYTES + 1)).status_code, 400)
        self.assertEqual(save(b"\0" * (panel_ui_calibration.MAX_IMAGE_BYTES + 1024 * 1024)).status_code, 413)
        folder = self.root / "ui_calibration" / "annotated"
        self.assertFalse(folder.exists())
        saved = self.result(save(png, "custom"))
        url = URL + "/annotated/"
        self.assertEqual(self.client.get(url + saved["filename"]).status_code, 403)
        self.assertEqual(self.client.get(url + saved["filename"], query_string={"t": "错误"}).status_code, 403)
        self.assertEqual(self.client.get(saved["download_url"], headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        for name in ("%2e%2e%2fsecret.png", "custom_32x24_20261212_000000.PNG", "else_32x24_20261212_000000.png",
                     "custom_32x24_20000101_000000.png"):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(url + name, query_string={"t": self.token}).status_code, 404)
        diverted = self.root / "external.png"
        diverted.write_bytes(png)
        real_resolve = Path.resolve
        target = folder / saved["filename"]

        def redirected(path, *args, **kwargs):
            return diverted if path in (target, folder) else real_resolve(path, *args, **kwargs)

        with patch.object(Path, "resolve", redirected):
            self.assertEqual(self.client.get(saved["download_url"]).status_code, 400)
            self.assertEqual(save(png, "custom").status_code, 400)
        with patch.object(Path, "resolve", lambda path, **kw: diverted if path == target else real_resolve(path, **kw)):
            self.assertEqual(self.client.get(saved["download_url"]).status_code, 404)
        self.assertEqual(diverted.read_bytes(), png)

    def test_match_workspace_limit_and_executor_injection(self):
        """合法战绩截图转成 PNG，暂存只留最近十张，执行器可以注入。"""
        picture = self.captures / "截图.jpg"
        Image.new("RGB", (32, 24), "white").save(picture)
        match_id = self.add_match(picture.relative_to(self.root))
        images = [self.result(self.post("/image/from-match", match_id=match_id, page_type="custom"))
                  for _ in range(11)]
        self.assertEqual(len(list(self.workspace.iterdir())), 10)
        self.assertEqual(self.client.get(images[0]["url"]).status_code, 404)
        latest = images[-1]
        self.assertEqual((latest["width"], latest["height"], latest["official_boxes"]), (32, 24, {}))
        reply = {"ok": True, "result": {"value": "42"}}
        data = {"image_id": latest["image_id"], "field_name": "custom", "pixel_roi": "[0, 0, 20, 20]"}
        executor = Mock(return_value=reply)
        with patch.dict(self.app.config, UI_CAL_WORKER=executor):
            self.assertEqual(self.post("/test-field", **data).json, reply)
            for roi in ("[0,0,33,24]", "[-1,0,10,10]", "[true,0,10,10]", "[0,0,NaN,20]", "[0,0,0,10]"):
                self.assertEqual(self.post("/test-field", **{**data, "pixel_roi": roi}).status_code, 400)
            self.assertEqual(self.post("/test-all", image_id=data["image_id"], field_rois='{"bad":[0,0,10,10]}')
                             .status_code, 400)
            executor.assert_called_once()
            self.assertTrue(Path(executor.call_args.args[0]["image_path"]).parent.samefile(self.workspace))
        with patch("panel_ui_calibration.run_worker", side_effect=subprocess.TimeoutExpired("worker", 60)):
            self.assertEqual(self.post("/test-field", **data).status_code, 504)

    def test_assisted_calibration_and_manual_save(self):
        """合成测试图经真实子进程检测黑边，仅伤害框待微调，修正后可试读并保存。"""
        uploaded = self.result(self.upload(make_shifted_summary(), language="en"))
        env = {"image_id": uploaded["image_id"], "page_type": "summary", "language": "en"}
        assisted = self.result(self.post("/auto-calibrate", **env))
        self.assertEqual((assisted["mode"], assisted["uncertain_fields"]), ("assisted", ["damage"]), assisted["warnings"])
        self.assertEqual(assisted["content_rect"], list(CALIBRATION_CONTENT))
        self.assertEqual(assisted["profile"]["content_rect"], assisted["content_rect"])
        self.assertEqual(assisted["bars"], [0, 0.125, 0, 0.125])
        defaults = self.result(self.post("/defaults", width=CALIBRATION_SIZE[0], height=CALIBRATION_SIZE[1],
                                        language="en", bars=json.dumps(assisted["bars"])))
        for key in ("official_boxes", "base_transform", "official_fingerprint"):
            self.assertEqual(assisted[key], defaults[key])
        self.assertNotEqual(assisted["official_boxes"], uploaded["official_boxes"])
        rois = {name: read["pixel_roi"] for name, read in assisted["validation"]["fields"].items()}
        checked = self.result(self.post("/test-all", **env, field_rois=json.dumps({**rois, "damage": DAMAGE_ROI})))["result"]
        self.assertTrue(checked["ok"], checked)
        self.assertEqual(checked["fields"]["damage"]["value"], 1250)

        profile = assisted["profile"]
        original_fields = dict(profile["fields"])
        ox, oy, sx, sy = assisted["official_boxes"]["damage"]["base_transform"]
        x, y, w, h = DAMAGE_ROI
        profile["fields"]["damage"] = {**original_fields["damage"], "source": "manual", "user_confirmed": True,
                                       "verified": True, "normalized_roi": image_to_normalized(DAMAGE_ROI, CALIBRATION_SIZE),
                                       "base_roi": [(x - ox) / sx, (y - oy) / sy, w / sx, h / sy]}
        profile["verified"] = True
        saved = self.result(self.post("/profile/save", profile=json.dumps(profile)))["profile"]
        self.assertEqual({name: field for name, field in saved["fields"].items() if name != "damage"},
                         {name: field for name, field in original_fields.items() if name != "damage"})

        # 更新的无黑边配置与截图尺寸相同，仍须选中画面范围匹配的配置。
        other = {**saved, "profile_id": "without-bars", "content_rect": [0, 0, *CALIBRATION_SIZE],
                 "updated_at": "2099-01-01T00:00:00+00:00"}
        self.result(self.post("/profile/save", profile=json.dumps(other)))
        rerun = self.result(self.post("/auto-calibrate", **env))
        self.assertEqual(rerun["preserved_fields"], ["damage"])
        self.assertEqual(rerun["profile"]["profile_id"], saved["profile_id"])
        self.assertEqual(rerun["profile"]["fields"]["damage"], saved["fields"]["damage"])
        forced = self.result(self.post("/auto-calibrate", **env, profile_id=saved["profile_id"], force_overwrite="1"))
        self.assertEqual(forced["preserved_fields"], [])
        self.assertFalse(forced["profile"]["fields"]["damage"]["user_confirmed"])
        editor_roi = (DAMAGE_ROI[0] + 3, *DAMAGE_ROI[1:])
        editor = self.result(self.post("/auto-calibrate", **env, profile_id=saved["profile_id"],
                                       confirmed_fields=json.dumps({"damage": editor_roi})))
        self.assertEqual(editor["preserved_fields"], ["damage"])
        self.assertEqual(editor["validation"]["fields"]["damage"]["pixel_roi"], list(editor_roi))
        self.assertEqual(ProfileStore().load(saved["profile_id"]).to_dict(), saved)

        raw = io.BytesIO()
        Image.new("RGB", CALIBRATION_SIZE).save(raw, format="PNG")
        black = self.result(self.upload(raw.getvalue(), language="en"))
        failed = self.result(self.post("/auto-calibrate", **{**env, "image_id": black["image_id"]}))
        self.assertEqual((failed["mode"], failed["profile"], failed["warnings"]), ("failed", None, ["截图全黑"]))

    def test_recalibrate_field_through_real_worker(self):
        """合成测试图经真实子进程只重校准伤害，拒绝非法字段、ROI、页面及缺失口令。"""
        uploaded = self.result(self.upload(make_shifted_summary(), language="en"))
        env = {"image_id": uploaded["image_id"], "page_type": "summary", "language": "en"}
        params = {**env, "field_name": "damage", "current_roi": "[922,704,130,46]", "bars": "[0,0.125,0,0.125]"}
        box = self.result(self.post("/recalibrate-field", **params))["result"]
        self.assertEqual((box["field_name"], box["verified"], box["reading"]["value"]), ("damage", True, 1250))
        self.assertGreater(roi_iou(box["pixel_roi"], DAMAGE_ROI), roi_iou(json.loads(params["current_roi"]), DAMAGE_ROI))
        self.assertEqual((box["anchor"], len(box["anchor_offset"])), ("center_card", 2))
        self.assertNotIn("fields", box)
        self.assertEqual(ProfileStore().list_profiles(), [])
        for invalid in ({"field_name": "custom"}, {"current_roi": "[0,0,0,20]"},
                        {"current_roi": "[0,0,true,20]"}, {"current_roi": "[]"},
                        {"page_type": "custom"}, {"page_type": "xp"}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.post("/recalibrate-field", **{**params, **invalid}).status_code, 400)
        self.assertEqual(self.client.post(URL + "/recalibrate-field", data=params).status_code, 403)
        for invalid in ('{"bad":[0,0,20,20]}', '{"damage":[0,0,9000,20]}', '[]'):
            self.assertEqual(self.post("/auto-calibrate", **env, confirmed_fields=invalid).status_code, 400)
        self.assertEqual(self.post("/auto-calibrate", **{**env, "page_type": "custom"}).status_code, 400)

        executor = Mock(return_value={"ok": True, "result": box})
        with patch.dict(self.app.config, UI_CAL_WORKER=executor):
            self.result(self.post("/recalibrate-field", **params))
            payload, = executor.call_args.args
            self.assertEqual(executor.call_args.kwargs, {"timeout": 60})
            self.assertEqual(payload["current_roi"], json.loads(params["current_roi"]))
            self.assertEqual(payload["field_name"], "damage")

    def test_auto_calibration_migrates_history_through_worker(self):
        """通过原有入口迁移合成截图的历史配置，玩家保存前仓库保持原样。"""
        store = ProfileStore()
        entries = official_summary_boxes(SIZE, "en")
        old = {"profile_id": "previous-size", "language": "en", "resolution": SIZE,
               "content_rect": [0, 0, *SIZE], "game_aspect": 16 / 9, "verified": True,
               "fields": {name: {"field": name, "base_roi": entry["base_roi"], "verified": True,
                                 "normalized_roi": image_to_normalized(entry["pixel_roi"], SIZE)}
                          for name, entry in entries.items()}}
        saved = self.result(self.post("/profile/save", profile=json.dumps(old)))["profile"]
        before = store.export_json(saved["profile_id"])
        frame, _, _, _, _ = summary_image((2560, 1440), center=(1, 1, 0, 0), right=(1, 1, 0, 0), banner=(0, 0))
        uploaded = self.result(self.upload(cv2.imencode(".png", frame)[1].tobytes(), language="en"))
        result = self.result(self.post("/auto-calibrate", image_id=uploaded["image_id"], language="en"))
        profile = result["profile"]
        self.assertEqual(result["mode"], "auto", (result["warnings"], result["validation"]))
        self.assertTrue(all(profile["fields"][name]["verified"] for name in TEAMMATE_FIELD_NAMES))
        self.assertEqual(profile["metadata"]["migrated_from"], saved["profile_id"])
        self.assertNotEqual(profile["profile_id"], saved["profile_id"])
        self.assertEqual([p.profile_id for p in store.list_profiles()], [saved["profile_id"]])
        self.result(self.post("/profile/save", profile=json.dumps(profile)))
        self.assertEqual(len(store.list_profiles()), 2)
        self.assertEqual(store.export_json(saved["profile_id"]), before)

    def test_pack_upload_calibrate_try_read_and_merge(self):
        from pack_ocr import LineReader

        labels = {"open-button": "OPEN 1 PACK", "type": "RARE", "remaining": "REMAINING", "apex": "APEX PACK"}
        self.enterContext(patch.object(LineReader, "read",
                                       side_effect=lambda key, image, **_: labels.get(key, "") if image.size else ""))
        self.enterContext(patch.object(LineReader, "read_suffixes",
                                       side_effect=lambda key, image, **_: ["OPEN APEX PACKS"] if image.size else []))
        self.enterContext(patch.dict(self.app.config, UI_CAL_WORKER=lambda payload, **_: execute_request(payload)))
        env = {"page_type": "pack", "aspect": "4:3"}
        for page in ("chooser", "single"):
            frame = pack_image(SIZE, page)
            uploaded = self.result(self.upload(cv2.imencode(".png", frame)[1].tobytes(), **env))
            env["image_id"] = uploaded["image_id"]
            data = self.result(self.post("/auto-calibrate", **env))
            self.assertEqual(data["mode"], "auto", data["warnings"])
            profile = data["profile"]
            expected = {"pack_title", "pack_button", "pack_type"}
            if page == "single":
                expected.add("pack_single_anchor")
            self.assertEqual(set(profile["fields"]), expected)
            rois = {name: [round(value * SIZE[i % 2]) for i, value in enumerate(item["normalized_roi"])]
                    for name, item in profile["fields"].items()}
            readings = self.result(self.post("/test-all", **env, field_rois=json.dumps(rois)))["result"]
            self.assertTrue(readings["ok"])
            name = "pack_type" if page == "chooser" else "pack_single_anchor"
            reading = self.result(self.post("/test-field", **env, field_name=name,
                                            pixel_roi=json.dumps(rois[name])))["result"]
            self.assertEqual(reading["status"], "ok")
            if page == "chooser":
                self.assertEqual(reading["value"], "稀有")
            profile["game_aspect"] = 4 / 3  # 手动保存也不绑定页面试读时的比例。
            saved = self.result(self.post("/profile/save", profile=json.dumps(profile)))["profile"]
            self.assertIsNone(saved["game_aspect"])
            env["profile_id"] = saved["profile_id"]
        for aspect in (4 / 3, 16 / 9, 16 / 11):
            self.assertEqual(set(RoiResolver().resolve_pack(SIZE, aspect=aspect).field_rois),
                             {"pack_title", "pack_button", "pack_type", "pack_single_anchor"})

    def test_multi_page_calibration_editing_and_profile_roundtrip(self):
        ratio = 4 / 3
        self.enterContext(patch("screens.load_template", return_value=None))
        for page, lang, getter, labels, checked_name, expected in (
            ("lobby", "zh-CN", official_lobby_boxes,
             {"lobby_screen": "模式选择", "lobby_panel": ("大师", "1127 RP")}, "lobby_panel", "大师 · 1127 RP"),
            ("xp", "en", official_xp_boxes, NUMBERS, "rp_shown", 10),
            ("hud", "zh-CN", official_hud_boxes, {"hud_squads_left": "13"}, "hud_squads_left", 13),
        ):
            with self.subTest(page=page):
                engine = MarkerOCR()
                boxes = getter(SIZE, lang, ratio, NO_BARS)
                frame = np.full((*SIZE[::-1], 3), 32, np.uint8)
                for name, label in labels.items():
                    engine.mark(frame, boxes[name], label, top=0.23)
                if page == "hud":
                    cfg = game_lang.load("legends.json")
                    template = next(iter(LegendDetector(cfg).raw.values()))
                    paste_template(frame, template, cfg["face_box"], cfg["base_resolution"], cfg["anchor"], ratio)
                worker = lambda payload, **_: execute_request(payload, engine=engine)
                with patch.dict(self.app.config, UI_CAL_WORKER=worker):
                    env = {"page_type": page, "language": lang, "aspect": "4:3"}
                    uploaded = self.result(self.upload(cv2.imencode(".png", frame)[1].tobytes(), **env))
                    self.assertCountEqual(uploaded["official_boxes"], boxes)
                    env["image_id"] = uploaded["image_id"]
                    auto = self.result(self.post("/auto-calibrate", **env))
                    self.assertEqual(auto["mode"], "auto", auto["warnings"])
                    profile = auto["profile"]
                    self.assertEqual(uploaded["official_fingerprint"], profile["official_fingerprint"])
                    rois = {name: reading["pixel_roi"] for name, reading in auto["validation"]["fields"].items()}
                    field = self.result(self.post("/test-field", **env, field_name=checked_name,
                                                  pixel_roi=json.dumps(rois[checked_name])))["result"]
                    self.assertEqual(field["value"], expected)
                    all_fields = self.result(self.post("/test-all", **env, field_rois=json.dumps(rois)))["result"]
                    self.assertCountEqual(all_fields["fields"], boxes)
                    self.assertEqual(all_fields["fields"][checked_name]["status"], "ok")
                    self.assertEqual(self.post("/test-field", **env, field_name="pack_button",
                                               pixel_roi=json.dumps(rois[checked_name])).status_code, 400)
                    confirmed = json.dumps({checked_name: rois[checked_name]})
                    auto = self.result(self.post("/auto-calibrate", **env, confirmed_fields=confirmed))
                    self.assertEqual(auto["mode"], "auto")
                    profile = auto["profile"]
                    self.assertTrue(profile["fields"][checked_name]["user_confirmed"])
                saved = self.result(self.post("/profile/save", profile=json.dumps(profile)))["profile"]
                selected = self.result(self.post("/defaults", **env, width=SIZE[0], height=SIZE[1]))
                self.assertEqual(selected["editor_profile"], saved)
                exported = self.client.get(f'{URL}/profile/export/{saved["profile_id"]}', query_string={"t": self.token})
                self.assertEqual(exported.json, saved)
                self.assertEqual(self.result(self.post("/profile/reset", **env, resolution=json.dumps(SIZE)))["deleted"], 1)
                imported = self.result(self.post("/profile/import", raw_json=exported.get_data(as_text=True)))
                imported_profile = imported["profile"]
                self.assertFalse(imported_profile["verified"])
                self.assertEqual(imported_profile["profile_id"], saved["profile_id"])
                self.assertFalse(any(field["verified"] for field in imported_profile["fields"].values()))

    def test_pack_reward_calibrate_try_read_and_save(self):
        from pack_vision import PackScreenDetector

        frame = np.zeros((*SIZE[::-1], 3), np.uint8)
        for y in (160, 275):
            for x in range(60, 60 + 5 * 115, 115):
                cv2.rectangle(frame, (x, y), (x + 98, y + 97), (255, 255, 255), 2)
        title = (70, 68, 340, 45)
        frame[68:113, 70:410] = 220

        def find_title(detector, _image, _offset):
            detector.last_discovered_rois["pack_reward_title"] = title
            return "batch"

        def lines(_area, _reader, key, _white):
            return ([("奖励货币", (25, 10, 75, 12)), ("60", (35, 29, 14, 15))] if key == "reward-currency"
                    else [("制造金属", (20, 60, 93, 22))])

        with (patch.dict(self.app.config, UI_CAL_WORKER=lambda payload, **_: execute_request(payload)),
              patch.object(PackScreenDetector, "scores", return_value={"batch": 0}),
              patch.object(PackScreenDetector, "_title", find_title),
              patch.object(PackScreenDetector, "_read_title", return_value="batch"),
              patch("pack_vision.reward_lines", side_effect=lines),
              patch("pack_rewards.reward_lines", side_effect=lines)):
            env = {"page_type": "pack"}
            uploaded = self.result(self.upload(cv2.imencode(".png", frame)[1].tobytes(), **env))
            self.assertCountEqual(uploaded["official_boxes"], PACK_FIELDS)
            env["image_id"] = uploaded["image_id"]
            data = self.result(self.post("/auto-calibrate", **env))
            self.assertEqual(data["mode"], "auto")
            profile = data["profile"]
            self.assertCountEqual(profile["fields"], state.PACK_REWARD_REQUIRED_FIELDS)
            rois = {name: reading["pixel_roi"] for name, reading in data["validation"]["fields"].items()}
            for name, roi in rois.items():
                reading = self.result(self.post("/test-field", **env, field_name=name, pixel_roi=json.dumps(roi)))
                self.assertEqual(reading["result"]["status"], "ok", name)
            reading = self.result(self.post("/test-all", **env, field_rois=json.dumps(rois)))["result"]
            self.assertTrue(reading["ok"])
            self.assertEqual(reading["fields"]["pack_reward_currency"]["value"], 60)
            self.result(self.post("/profile/save", profile=json.dumps(profile)))
            self.assertCountEqual(RoiResolver().resolve_pack(SIZE).field_rois, state.PACK_REWARD_REQUIRED_FIELDS)
            self.assertEqual(self.onboarding_status()["pack_reward_sizes"], [list(SIZE)])

    def test_summary_with_missing_teammate_is_still_valid(self):
        raw = make_summary(self.rois, {**SHOWN_FIELDS, "squad_kills": "8", "banner": "SQUAD ELIMINATED"})
        uploaded = self.result(self.upload(raw, language="en"))
        saved = self.result(self.post("/profile/save", profile=json.dumps({
            "profile_id": "old-summary", "language": "en", "resolution": SIZE, "content_rect": (0, 0, *SIZE),
            "verified": True, "fields": {
                name: {"field": name, "normalized_roi": image_to_normalized(roi, SIZE), "base_roi": roi,
                       "verified": True} for name, roi in self.rois.items()}})))["profile"]
        defaults = self.result(self.post("/defaults", width=SIZE[0], height=SIZE[1], language="en"))
        self.assertEqual(set(saved["fields"]), set(SUMMARY_FIELDS))
        self.assertEqual(set(defaults["editor_profile"]["fields"]), set(SUMMARY_EDITABLE_FIELDS))
        absent = "teammate_right_id"
        rois = {**self.rois, absent: defaults["official_boxes"][absent]["pixel_roi"]}
        result = self.result(self.post("/test-all", image_id=uploaded["image_id"], language="en",
                                       field_rois=json.dumps(rois)))["result"]
        self.assertTrue(result["ok"], {n: r["status"] for n, r in result["fields"].items()})
        self.assertIn(absent, result["allowed_missing"])
        self.assertEqual(result["conflicting_fields"], [])

    def test_real_worker_and_profile_roundtrip(self):
        """真实 OCR 读总结和自定义框，通过导出、重置、导入验证配置落盘。"""
        official = paths.CONFIG_DIR / "summary.json"
        initial = official.read_bytes()
        uploaded = self.result(self.upload(make_summary(self.rois), language="en"))
        image_id = uploaded["image_id"]
        self.assertRegex(image_id, r"^[0-9a-f]{24}$")
        self.assertEqual((uploaded["width"], uploaded["height"]), SIZE)
        self.assertEqual(set(uploaded["official_boxes"]), set(SUMMARY_EDITABLE_FIELDS))
        self.assertIsNone(uploaded["active_profile"])
        response = self.client.get(uploaded["url"])
        self.assertEqual((response.status_code, response.mimetype, response.headers["Cache-Control"]),
                         (200, "image/png", "no-store"))
        with Image.open(io.BytesIO(response.get_data())) as image:
            self.assertEqual((image.format, image.size, image.info), ("PNG", SIZE, {}))
        response.close()

        env = {"width": SIZE[0], "height": SIZE[1], "page_type": "summary", "language": "en"}
        defaults = self.result(self.post("/defaults", **env))
        self.assertEqual({name: tuple(defaults["official_boxes"][name]["pixel_roi"]) for name in SUMMARY_FIELDS},
                         self.rois)
        self.assertIsNone(defaults["active_profile"])
        fingerprint = defaults["official_fingerprint"]
        self.assertRegex(fingerprint, r"^[0-9a-f]{64}$")

        for field, roi, value in (("damage", self.rois["damage"], 1250), ("custom", CUSTOM_ROI, "4321")):
            with self.subTest(field=field):
                reading = self.result(self.post("/test-field", image_id=image_id, field_name=field,
                                                language="en", pixel_roi=json.dumps(roi)))["result"]
                self.assertEqual((reading["value"], reading["status"]), (value, "ok"))
                self.assertGreater(reading["score"], 0.8)
        rois = {**self.rois, "custom-open": CUSTOM_ROI}
        checked = self.result(self.post("/test-all", image_id=image_id, language="en",
                                        field_rois=json.dumps(rois)))["result"]
        self.assertEqual(set(checked["fields"]), set(rois))
        expected = {"placement": 4, "squad_kills": 2, "kda": [3, 2, 5], "damage": 1250, "survival_time": "12:34",
                    "revives": 1, "respawns": 2, "banner": True, "player_name": "EvoTest", "screen_summary": True,
                    "custom-open": "4321"}
        self.assertEqual({name: field["value"] for name, field in checked["fields"].items()}, expected)
        self.assertEqual(checked["key_ok_count"], 3)
        self.assertEqual(checked["total_count"], len(rois))
        self.assertFalse(checked["ok"])
        self.assertEqual(checked["problems"], ["击杀数 3 大于小队总击杀 2", "冠军横幅与右上角名次不一致"])

        roi = self.rois["damage"]
        data = {"profile_id": "local", "resolution": SIZE, "content_rect": (0, 0, *SIZE), "language": "en",
                "verified": True, "fields": {"damage": {"field": "damage", "verified": True, "base_roi": roi,
                                                         "normalized_roi": image_to_normalized(roi, SIZE)}}}
        saved = self.result(self.post("/profile/save", profile=json.dumps(data)))
        profile = saved["profile"]
        self.assertEqual(profile, ProfileStore().load("local").to_dict())
        self.assertEqual(profile["official_fingerprint"], fingerprint)
        self.assertEqual(profile["created_at"], profile["updated_at"])
        self.assertEqual(saved["backups_count"], 0)
        self.assertEqual(self.result(self.post("/profile/save", profile=json.dumps(data)))["backups_count"], 1)
        self.assertEqual(self.result(self.post("/defaults", **env))["active_profile"]["profile_id"], "local")

        exported = self.client.get(URL + "/profile/export/local", query_string={"t": self.token})
        self.assertEqual(exported.status_code, 200)
        self.assertEqual(exported.headers["Cache-Control"], "no-store")
        self.assertEqual(exported.headers["Content-Disposition"], 'attachment; filename="local.json"')
        self.assertEqual(exported.json, ProfileStore().load("local").to_dict())
        self.assertEqual(self.result(self.post("/profile/reset", language="zh-CN", profile_id="local"))["deleted"], 0)
        self.assertEqual(self.result(self.post("/profile/reset", language="en", resolution=json.dumps(SIZE),
                                               profile_id="local"))["deleted"], 1)
        self.assertIsNone(ProfileStore().load("local"))
        self.assertEqual(len(ProfileStore().list_backups("local")), 2)
        self.assertIsNone(self.result(self.post("/defaults", **env))["active_profile"])
        imported_profile = {**exported.json, "verified": False,
                            "fields": {name: {**field, "verified": False}
                                       for name, field in exported.json["fields"].items()}}
        for fields in ({"raw_json": exported.get_data(as_text=True)},
                       {"file": (io.BytesIO(exported.get_data()), "local.json")}):
            self.assertEqual(self.result(self.post("/profile/import", **fields))["profile"], imported_profile)
        self.assertEqual(official.read_bytes(), initial)

    def test_batch_worker_keeps_champion_default_with_custom_fields(self):
        texts = {name: text for name, text in SHOWN_FIELDS.items() if name not in ("placement", "squad_kills")}
        uploaded = self.result(self.upload(make_summary(self.rois, texts), language="en"))
        checked = self.result(self.post("/test-all", image_id=uploaded["image_id"], language="en",
                                       field_rois=json.dumps({**self.rois, "custom-open": CUSTOM_ROI})))["result"]
        self.assertEqual((checked["ok"], checked["problems"], checked["champion_placement"]), (True, [], 1))
        self.assertEqual(checked["fields"]["custom-open"]["value"], "4321")

    def test_worker_raw_and_input_limits(self):
        """Worker 支持直接试读、注入引擎，并限制传入的 UTF-8 JSON 大小。"""
        screenshot = self.root / "试读.png"
        Image.new("RGB", (20, 20)).save(screenshot)
        engine = Mock(return_value=SimpleNamespace(txts=["42"], scores=[0.99]))
        response = execute_request({"action": "test_raw", "image_path": str(screenshot), "pixel_roi": [1, 2, 8, 6],
                                    "upscale": 3, "grayscale": True}, engine)
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["result"]["value"], "42")
        self.assertEqual(engine.call_args.args[0].shape, (18, 24, 3))
        for raw in (b"\xff", b" " * (MAX_REQUEST_BYTES + 1)):
            done = subprocess.run([sys.executable, "-m", "ui_calibration.worker"], cwd=CODE, input=raw,
                                  capture_output=True, check=True, timeout=10)
            self.assertFalse(json.loads(done.stdout)["ok"])

    @unittest.skipUnless(sys.platform == "win32", "无控制台管道使用 Windows 句柄")
    def test_frozen_entrypoint_with_inherited_pipes(self):
        """模拟打包后没有 Python 标准流的入口，验证真实管道收发。"""
        script = ("import runpy, sys; from pathlib import Path; "
                  "sys.frozen = True; sys._MEIPASS = str(Path.cwd().parent); "
                  "sys.stdin = sys.stdout = sys.stderr = None; "
                  "runpy.run_path('evo_app.py', run_name='__main__')")
        done = subprocess.run([sys.executable, "-c", script, "--ui-cal-worker"], cwd=CODE,
                              input=b'{"action":"invalid"}', capture_output=True, check=True,
                              creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
        self.assertEqual(json.loads(done.stdout), {"ok": False, "error": "未知的试读操作"})


def main():
    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
