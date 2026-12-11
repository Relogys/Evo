"""验证校准配置的严格校验、备份恢复、导入导出和轻量导入。"""

import json
import os
import shutil
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

CODE = Path(__file__).resolve().parents[1] / "code"
sys.path.insert(0, str(CODE))

import paths
from ui_calibration import (
    SCHEMA_VERSION, CalibrationProfile, CalibrationValidationError, FieldCalibration, ProfileStore, RoiResolver,
    compute_config_fingerprint,
)

STAMP = "2026-12-06T09:10:11Z"


def example_profile(**changes):
    value = FieldCalibration("damage", (0.25, 0.5, 0.125, 0.0625), (480, 540, 240, 67.5),
                             anchor="center", anchor_offset=(-12.5, 3), source="assisted", confidence=0.95,
                             verified=True, user_confirmed=True)
    profile = CalibrationProfile("summary_16-9.zh-CN", (1920, 1080), (0, 0, 1920, 1080), {"damage": value},
                                 STAMP, STAMP, layout_type="16:9", game_aspect=16 / 9, verified=True,
                                 official_fingerprint=compute_config_fingerprint({"fields": {"damage": True}}),
                                 metadata={"备注": ["实测", {"确认": True, "版本": 1}, None]})
    return replace(profile, **changes)


class ModelTests(unittest.TestCase):
    def test_round_trip(self):
        """保留来源、锚点、人工确认标志和元信息。"""
        profile = example_profile()
        payload = profile.to_dict()
        self.assertEqual(payload["schema_version"], SCHEMA_VERSION)
        self.assertEqual(payload["resolution"], [1920, 1080])
        self.assertEqual(payload["fields"]["damage"]["anchor_offset"], [-12.5, 3])
        self.assertEqual(CalibrationProfile.from_dict(json.loads(json.dumps(payload))), profile)
        self.assertEqual(FieldCalibration.from_dict(payload["fields"]["damage"]), profile.fields["damage"])
        payload["metadata"]["备注"][1]["确认"] = False
        self.assertTrue(profile.metadata["备注"][1]["确认"])
        field = FieldCalibration("rp_delta", (0.5, 0.25, 0.5, 0.75 + 5e-7), (-5, 7, 50, 20),
                                 anchor_offset=(-2, 4, 3, 5))
        reserved = example_profile(page_type="xp", fields={field.field: field})
        self.assertEqual(CalibrationProfile.from_dict(reserved.to_dict()), reserved)

    def test_fingerprint(self):
        """配置对象的键顺序不影响指纹，内容变化会改变指纹。"""
        a = {"版本": 1, "区域": {"x": 10, "y": [20, 30]}}
        b = {"区域": {"y": [20, 30], "x": 10}, "版本": 1}
        value = compute_config_fingerprint(a)
        self.assertRegex(value, r"^[0-9a-f]{64}$")
        self.assertEqual(value, compute_config_fingerprint(b))
        self.assertNotEqual(value, compute_config_fingerprint({**a, "版本": 2}))
        with self.assertRaises(CalibrationValidationError):
            compute_config_fingerprint({"x": float("nan")})

    def test_invalid_profile_values(self):
        """拒绝错误版本、非法名称、越界矩形及类型不合规的数据。"""
        sample = example_profile().to_dict()
        cases = {
            "schema_version": (2, True, 1.0, "1"),
            "profile_id": ("../evil", "a/b", "a\\b", "", ".", "..", "AUX.fake", "含中文", "trailing\n", True),
            "page_type": ("other", []),
            "layout_type": ("", False),
            "language": ("  ", None),
            "resolution": ([True, 1080], [1920, 1080.0], [1920, 0], [-1920, 1080]),
            "content_rect": ([0, 0, 0, 1], [0, 0, 1, -1], [-1, 0, 5, 5], [1, 0, 1920, 1080], [0, False, 5, 5]),
            "game_aspect": (0, -1, True, float("inf")),
            "official_fingerprint": ("ab12", 123),
            "source": ("other", False),
            "verified": (0, "true"),
            "fields": ([], {"kda": sample["fields"]["damage"]}, {"rp_delta": {**sample["fields"]["damage"], "field": "rp_delta"}}),
            "created_at": ("2026-12-06", "2026-02-30T00:00:00Z", "2026-12-06X09:10:11", 2026),
            "updated_at": ("明天", None),
            "unexpected": (True,),
        }
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(CalibrationValidationError):
                    CalibrationProfile.from_dict({**sample, key: value})
        del sample["resolution"]
        with self.assertRaises(CalibrationValidationError):
            CalibrationProfile.from_dict(sample)

    def test_invalid_field_values(self):
        """严格检查归一化边界、数值、标志和字段名。"""
        field = example_profile().fields["damage"].to_dict()
        cases = {
            "field": ("", "a/b", 1),
            "normalized_roi": ([0.9, 0, 0.2, 1], [0, 0.9, 0.2, 0.2], [0, 0, 0, 0.2], [0, 0, 0.2, -1],
                               [-0.1, 0, 0.2, 0.2], [1, 0, 0.2, 0.2], [False, 0, 0.3, 0.2], [0, 0, float("nan"), 1]),
            "base_roi": ([0, 0, -1, 1], [0, 0, 1, 0], [0, float("inf"), 1, 1], [0, 0, True, 1], "1234"),
            "anchor": (False, ""),
            "anchor_offset": ([1], [1, 2, 3], [True, 2], [1, float("-inf")]),
            "confidence": (True, -0.1, 1.01, float("nan"), float("inf")),
            "source": ("other",),
            "verified": (1,),
            "user_confirmed": (0,),
            "extra": (None,),
        }
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(CalibrationValidationError):
                    FieldCalibration.from_dict({**field, key: value})

    def test_metadata_limits(self):
        """扩展数据仅接受有限体积和深度的 JSON 值。"""
        sample = example_profile().to_dict()
        nested = None
        for _ in range(12):
            nested = [nested]
        cyclic = {}
        cyclic["self"] = cyclic
        for value in ({"value": nested}, {"value": "测" * 6000}, {1: "test"}, {"value": (1, 2)},
                      {"nonfinite": float("inf")}, {"invalid_utf8": "\ud800"}, cyclic, []):
            with self.assertRaises(CalibrationValidationError):
                CalibrationProfile.from_dict({**sample, "metadata": value})

    def test_lightweight_import(self):
        """在全新进程中导入校准包时不会加载重型依赖。"""
        heavy = ("cv2", "numpy", "rapidocr", "onnxruntime", "dxcam")
        command = f"import sys, ui_calibration; print(','.join(name for name in {heavy!r} if name in sys.modules))"
        result = subprocess.run([sys.executable, "-c", command], cwd=CODE, capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), "")


class StoreTests(unittest.TestCase):
    def setUp(self):
        parent = CODE.parent / "build" / f"test-ui-calibration-{uuid4().hex}"
        parent.mkdir(parents=True)  # 继承工作区权限，使 Windows 受限测试进程也能写入。
        self.addCleanup(shutil.rmtree, parent)
        self.store = ProfileStore(parent / "calibration")
        self.profile = example_profile()
        self.official = paths.CONFIG_DIR / "summary.json"
        self.official_bytes = self.official.read_bytes()
        self.addCleanup(lambda: self.assertEqual(self.official.read_bytes(), self.official_bytes))

    def test_save_load_and_revision(self):
        """新增、原子替换和删除配置后，扫描结果会变化。"""
        profile_id = self.profile.profile_id
        empty = self.store.revision_token()
        self.assertEqual(empty, ())
        self.assertIsNone(self.store.load(profile_id))
        self.assertFalse(self.store.delete(profile_id))
        path = self.store.save(self.profile)
        first = self.store.revision_token()
        self.assertEqual(path, self.store.root / "profiles" / f"{profile_id}.json")
        self.assertEqual(self.store.load(profile_id), self.profile)
        self.assertNotEqual(first, empty)
        self.assertEqual(first, ((path.name, path.stat().st_mtime_ns, path.stat().st_size),))
        updated = replace(self.profile, verified=False)
        self.store.save(updated, backup=False)
        self.assertEqual(self.store.list_backups(), [])
        self.assertEqual(self.store.load(profile_id), updated)
        self.assertNotEqual(self.store.revision_token(), first)
        self.assertTrue(self.store.delete(profile_id, backup=False))
        self.assertEqual(self.store.revision_token(), empty)

    def test_invalid_files_and_unsafe_ids(self):
        """坏配置单独报告，合法配置仍能列出。"""
        path = self.store.save(self.profile)
        broken = path.with_name("broken.json")
        broken.write_text("{无效内容", encoding="utf-8")
        wrong_id = path.with_name("wrong-id.json")
        wrong_id.write_bytes(path.read_bytes())
        self.assertEqual(self.store.list_profiles(), [self.profile])
        self.assertEqual(set(self.store.list_invalid()), {broken, wrong_id})
        with self.assertRaises(CalibrationValidationError):
            self.store.load("broken")
        for method in (self.store.load, self.store.delete, self.store.list_backups):
            with self.assertRaises(CalibrationValidationError):
                method("../evil")
        with self.assertRaises(CalibrationValidationError):
            self.store.save(replace(self.profile, schema_version=True))
        self.assertEqual(self.store.load(self.profile.profile_id), self.profile)

    def test_case_conflict(self):
        """大小写不敏感的文件系统不会把不同标识符存到同一份配置里。"""
        path = self.store.save(self.profile)
        alternate = self.profile.profile_id.upper()
        if path.with_name(f"{alternate}.json").exists():
            with self.assertRaises(CalibrationValidationError):
                self.store.save(replace(self.profile, profile_id=alternate))
            with self.assertRaises(CalibrationValidationError):
                self.store.delete(alternate)
            self.assertEqual(self.store.list_backups(), [])
        else:
            self.store.save(replace(self.profile, profile_id=alternate))
            self.assertEqual(self.store.load(alternate).profile_id, alternate)
        self.assertEqual(self.store.load(self.profile.profile_id), self.profile)

    def test_backups_and_restore(self):
        """备份按时间排序，保留整个仓库中最新的二十份。"""
        first_id = self.profile.profile_id
        second = replace(self.profile, profile_id=f"{first_id}_extra")
        self.store.save(self.profile)
        self.store.save(second)
        with patch("ui_calibration.profile_store.time.time_ns", return_value=100):
            for sequence in range(1, 23):
                profile = self.profile if sequence % 2 else second
                self.store.save(replace(profile, metadata={"sequence": sequence}))
        backups = self.store.list_backups()
        self.assertEqual(len(backups), 20)
        self.assertEqual(len(self.store.list_backups(first_id)), 10)
        self.assertEqual(json.loads(backups[-1].read_text(encoding="utf-8"))["metadata"], {"sequence": 1})
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8"))["metadata"], {"sequence": 20})
        outside = self.store.root / backups[0].name
        outside.write_bytes(backups[0].read_bytes())
        with self.assertRaises(CalibrationValidationError):
            self.store.restore_backup(outside)
        restored = self.store.restore_backup(backups[0])
        self.assertEqual(restored.metadata, {"sequence": 20})
        self.assertEqual(self.store.load(second.profile_id), restored)
        self.assertEqual(len(self.store.list_backups()), 20)
        self.assertTrue(self.store.delete(second.profile_id))
        self.assertEqual(self.store.restore_backup(self.store.list_backups(second.profile_id)[0]), restored)

    def test_reset_filters_and_default_root(self):
        """按页面、语言和分辨率恢复默认，默认仓库位置取当前数据目录。"""
        with patch.object(paths, "DB_DIR", self.store.root / "new-data"):
            self.assertEqual(ProfileStore().root, paths.DB_DIR / "ui_calibration")
        with self.assertRaises(CalibrationValidationError):
            ProfileStore(paths.CONFIG_DIR / "ui_calibration")
        other_lang = replace(self.profile, profile_id="english", language="en")
        other_size = replace(self.profile, profile_id="wide", resolution=(2560, 1440))
        other_page = replace(self.profile, profile_id="xp", page_type="xp", fields={})
        for profile in (self.profile, other_lang, other_size, other_page):
            self.store.save(profile)
        with self.assertRaises(CalibrationValidationError):
            self.store.reset_page(None)
        self.assertEqual(self.store.list_profiles("xp"), [other_page])
        self.assertEqual(self.store.reset_page("summary", language="zh-CN", resolution=[1920, 1080]), 1)
        self.assertEqual(self.store.reset_page("summary", language="zh-CN", resolution=(1920, 1080)), 0)
        self.assertEqual(self.store.list_profiles(), [other_lang, other_size, other_page])
        self.assertEqual(len(self.store.list_backups(self.profile.profile_id)), 1)
        self.assertEqual(self.store.reset_page("summary", backup=False), 2)
        self.assertEqual(self.store.list_profiles(), [other_page])
        self.assertEqual(len(self.store.list_backups()), 1)

    def test_import_export(self):
        """按 UTF-8 字节限长，拒绝坏 JSON、重复键和意外覆盖。"""
        raw = self.store.export_json(self.profile)
        self.assertIn('\n  "metadata"', raw)
        self.assertIn("实测", raw)
        with self.assertRaises(CalibrationValidationError):
            self.store.import_json(raw, max_bytes=len(raw))
        for invalid in ("x" * (256 * 1024 + 1), "{", "[" * 1500 + "]" * 1500, "null", "\ud800",
                        raw.replace('"schema_version": 1', '"schema_version": 2, "schema_version": 1'),
                        raw.replace('"confidence": 0.95', '"confidence": NaN')):
            with self.assertRaises(CalibrationValidationError):
                self.store.import_json(invalid)
        self.assertEqual(self.store.revision_token(), ())
        imported = self.store.import_json(raw, max_bytes=len(raw.encode("utf-8")))
        unverified = replace(self.profile, verified=False,
                             fields={name: replace(field, verified=False)
                                     for name, field in self.profile.fields.items()})
        self.assertEqual(imported, unverified)
        self.assertFalse(imported.fields["damage"].verified)
        self.assertFalse(RoiResolver(self.store).resolve_summary(self.profile.resolution, self.profile.language).active)
        self.assertEqual(self.store.export_json(self.profile.profile_id), self.store.export_json(unverified))
        with self.assertRaises(FileExistsError):
            self.store.import_json(raw, overwrite=False)
        self.assertEqual(self.store.import_json(self.store.export_json(self.profile)), unverified)
        self.assertEqual(len(self.store.list_backups()), 1)

    def test_atomic_write_failure(self):
        """原子替换失败时，旧配置仍然可读，临时文件会被清理。"""
        path = self.store.save(self.profile)
        original_replace = os.replace

        def fail_replace(source, dest):
            if dest == path:
                raise PermissionError("模拟配置文件暂时无法替换")
            original_replace(source, dest)

        with patch("ui_calibration.profile_store.os.replace", side_effect=fail_replace):
            with self.assertRaises(PermissionError):
                self.store.save(replace(self.profile, verified=False))
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual(self.store.load(self.profile.profile_id), self.profile)
        self.assertEqual(self.store.list_backups()[0].read_bytes(), path.read_bytes())


def main():
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in (ModelTests, StoreTests))
    return unittest.TextTestRunner(verbosity=2, stream=sys.stdout).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
