"""分别评估程序合成总结页和带人工标注的原始游戏截图。"""

import argparse
import json
import math
import sys
import tempfile
import unittest
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from unittest.mock import patch

from fake_game import CODE  # 设置项目代码路径。
sys.path.insert(0, str(CODE))

import cv2
import numpy as np

import ocr
from summary_page import KEY_FIELDS
from test_ui_calibration_anchors import _VALUES, draw_text, summary_image
from ui_calibration import (
    SUMMARY_FIELDS, CalibrationValidationError, ProfileStore, RoiResolver,
    normalized_to_image, roi_center_error, roi_edge_error, roi_iou,
)
from ui_calibration.auto_calibrate import auto_calibrate_summary

_KEY_VALUES = {name: _VALUES[name] for name in KEY_FIELDS}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
_LANGUAGES = ("zh-CN", "en", "zh-TW")


@dataclass
class Sample:
    name: str
    frame: np.ndarray
    language: str
    supported: bool
    rois: dict
    values: dict
    aspect: float | None = None
    synthetic_template: np.ndarray | None = None


@dataclass
class Measurements:
    name: str
    supported: bool
    mode: str
    accepted: bool
    ious: list[float]
    centers: list[float]
    edges: list[float]
    key_correct: int
    key_count: int


def synthetic_samples():
    """场景真值来自绘制前确定的像素框和数值。"""
    cases = (
        ("1920×1080 16:9 en", (1920, 1080), "en", {}),
        ("2560×1440 16:9 en", (2560, 1440), "en",
         {"center": (1.12, 1.12, 81, 46), "right": (1, 1, -43, 24)}),
        ("1920×1440 4:3 上下黑边", (1920, 1440), "en",
         {"aspect": 4 / 3, "content": (0, 120, 1920, 1200), "center": (1, 1, 45, -53)}),
        ("2560×1600 16:10", (2560, 1600), "en",
         {"center": (1, 1, -70, 54), "right": (1, 1, -35, 16)}),
        ("3440×1440 21:9", (3440, 1440), "en",
         {"center": (0.91, 0.91, 90, -57), "right": (1, 1, 65, -27)}),
        ("2560×1440 4:3 拉伸", (2560, 1440), "en",
         {"aspect": 4 / 3, "center": (1.16, 0.86, 65, -43), "right": (0.89, 1.17, 28, 31), "right_labels": True}),
        ("3440×1440 左右黑边", (3440, 1440), "en",
         {"content": (440, 0, 2560, 1440), "center": (1, 1, -43, 52), "right": (1, 1, -38, -26)}),
        ("1920×1440 非标准上下黑边", (1920, 1440), "en",
         {"content": (0, 180, 1920, 1080), "center": (1, 1, 53, 41), "right": (1, 1, -38, 22)}),
        ("1920×1080 zh-CN", (1920, 1080), "zh-CN", {}),
        ("2560×1440 zh-TW", (2560, 1440), "zh-TW", {}),
        ("冠军无右上角", (1920, 1080), "en", {"champion": True, "missing": ("placement", "squad_kills")}),
    )
    for label, size, language, options in cases:
        frame, template, truth, _, _ = summary_image(size, language=language, **options)
        truth = {name: roi for name, roi in truth.items() if name not in options.get("missing", ())}
        values = {**_KEY_VALUES, "placement": 1} if options.get("champion") else _KEY_VALUES
        yield Sample(label, frame, language, True, truth, values, options.get("aspect"), template)

    occluded, template, truth, _, _ = summary_image()
    x, y, w, h = truth["damage"]
    occluded[y:y + h, x:x + w] = 38
    yield Sample("遮挡伤害", occluded, "en", False, {}, {}, synthetic_template=template)
    for label, options in (
        ("动画未结束：名次未入场", {"missing": ("placement",)}),
        ("关键项交叉校验冲突", {"squad_value": 2}),
        ("锚点重复", {"duplicate": True}),
    ):
        frame, template, _, _, _ = summary_image(**options)
        yield Sample(label, frame, "en", False, {}, {}, synthetic_template=template)
    blank = np.zeros_like(occluded)
    noise = np.random.default_rng(42).integers(0, 256, blank.shape, dtype=np.uint8)
    wrong = np.full_like(blank, 46)
    for box, text in (((740, 370, 220, 45), "RANKED MATCH"), ((1420, 145, 190, 85), "BATTLE PASS 4"),
                      ((1710, 155, 170, 70), "8"), ((750, 470, 170, 42), "1250")):
        draw_text(wrong, box, text)
    for label, frame in (("错误页面：纯黑", blank), ("错误页面：噪声", noise), ("错误页面：干扰文本", wrong)):
        yield Sample(label, frame, "en", False, {}, {}, synthetic_template=template)


def _real_sample(path, annotation):
    label = json.loads(annotation.read_text(encoding="utf-8-sig"))
    if not isinstance(label, dict) or label.get("source") != "real":
        raise ValueError("标注必须声明 source 为 real")
    language, supported = label.get("language"), label.get("supported")
    if language not in _LANGUAGES or type(supported) is not bool:
        raise ValueError("标注必须包含支持的 language 和布尔值 supported")
    aspect = label.get("game_aspect")
    if aspect is not None and (type(aspect) not in (int, float) or not math.isfinite(aspect) or aspect <= 0):
        raise ValueError("game_aspect 必须是正数")
    frame = ocr.load_image(path)
    rois, values = label.get("rois", {}), label.get("values", {})
    if supported:
        if (not isinstance(rois, dict) or not rois or rois.keys() - set(SUMMARY_FIELDS)
                or not isinstance(values, dict) or values.keys() != set(KEY_FIELDS)):
            raise ValueError("支持样本须提供总结页人工标注框和全部关键字段")
        kda = values["kda"]
        if (not isinstance(kda, list) or len(kda) != 3 or any(type(n) is not int or n < 0 for n in kda)
                or type(values["placement"]) is not int or values["placement"] < 1
                or type(values["damage"]) is not int or values["damage"] < 0):
            raise ValueError("名次、伤害必须为整数，kda 必须是三个非负整数")
        values["kda"] = tuple(kda)
        required_rois = {"kda", "damage"} if values["placement"] == 1 else set(KEY_FIELDS)
        if not required_rois <= rois.keys():
            raise ValueError("缺少必需的关键字段标注框")
        width, height = frame.shape[1::-1]
        for name, box in rois.items():
            if not isinstance(box, list) or len(box) != 4 or any(type(n) is not int for n in box):
                raise ValueError(f"{name} 的 ROI 必须是四个整数像素坐标")
            x, y, w, h = box
            if min(x, y) < 0 or min(w, h) <= 0 or x + w > width or y + h > height:
                raise ValueError(f"{name} 的 ROI 超出截图")
    return Sample(path.name, frame, language, supported, rois if supported else {}, values if supported else {}, aspect)


def real_samples(directory):
    """按同名图片与 JSON 配对，只接收人工标记为真实原图的样本。"""
    if not directory.is_dir():
        raise ValueError(f"真实截图目录不存在：{directory}")
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in _IMAGE_SUFFIXES:
            continue
        annotation = path.with_suffix(".json")
        if annotation.is_file():
            try:
                yield _real_sample(path, annotation)
            except (OSError, ValueError, OverflowError, cv2.error) as exc:
                raise ValueError(f"{annotation}：{exc}") from exc


def measure(sample, engine):
    # 仅合成测试会提供配套绘制的模板，真实原图始终使用项目内置模板。
    template = (patch("screens.load_template", return_value=sample.synthetic_template)
                if sample.synthetic_template is not None else nullcontext())
    with template:
        result = auto_calibrate_summary(sample.frame, engine, sample.language, sample.aspect)
    accepted = bool(result.profile and result.profile.verified)
    rois = {} if result.profile is None else result.profile.fields
    ious, centers, edges = [], [], []
    for name, expected in sample.rois.items():
        if name not in rois:
            ious.append(0.0)
            continue
        actual = normalized_to_image(rois[name].normalized_roi, result.profile.resolution)
        ious.append(roi_iou(actual, expected))
        centers.append(roi_center_error(actual, expected))
        edges.append(roi_edge_error(actual, expected))
    reads = result.validation.get("fields", {})
    actual = {name: reading["value"] for name, reading in reads.items() if reading["status"] == "ok"}
    if "champion_placement" in result.validation:
        actual["placement"] = result.validation["champion_placement"]
    return Measurements(sample.name, sample.supported, result.mode, accepted, ious, centers, edges,
                        sum(actual.get(name) == value for name, value in sample.values.items()), len(sample.values))


def print_table(title, rows):
    def score(values, combine):
        return f"{combine(values):.3f}" if values else "—"

    def ratio(correct, count):
        return f"{correct}/{count} ({correct / count:.2%})" if count else "—"

    def table_row(label, group):
        supported = [row for row in group if row.supported]
        rejected = [row for row in group if not row.supported]
        ious = [iou for row in supported for iou in row.ious]
        centers = [err for row in supported for err in row.centers]
        edges = [err for row in supported for err in row.edges]
        print(f"| {label} | {len(group)} | {len(centers)}/{len(ious)} | {score(centers, mean)} | "
              f"{score(centers, max)} | {score(edges, max)} | {score(ious, mean)} | {score(ious, min)} | "
              f"{ratio(sum(row.key_correct for row in supported), sum(row.key_count for row in supported))} | "
              f"{ratio(sum(row.accepted for row in supported), len(supported))} | "
              f"{ratio(sum(row.accepted for row in rejected), len(rejected))} |")

    print(f"\n{title}", flush=True)
    print("| 场景 | 样本 | 定位框/标注框 | 中心误差均值 px | 中心误差最大 px | 最大边差 px | 平均 IoU | 最低 IoU | "
          "关键项准确率 | 自动校准成功率 | 错误接受率 |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for row in rows:
        table_row(f"{row.name.replace('|', '／')} ({row.mode})", [row])
    table_row("合计", rows)
    print("", flush=True)


class EvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cv2.setNumThreads(1)
        cls.engine = staticmethod(ocr.create_engine(ocr.SMALL_CROP_PARAMS))

    def test_synthetic_evaluation(self):
        rows = [measure(sample, self.engine) for sample in synthetic_samples()]
        print_table("程序合成模拟样本（synthetic）", rows)
        supported = [row for row in rows if row.supported]
        self.assertGreaterEqual(sum(r.key_correct for r in supported) / sum(r.key_count for r in supported), 0.98)
        for row in rows:
            with self.subTest(scene=row.name):
                self.assertEqual(row.accepted, row.supported)
                if row.supported:
                    self.assertGreaterEqual(min(row.ious), 0.85)

    def test_configuration_import_and_reset(self):
        frame, template, _, _, _ = summary_image()
        with patch("screens.load_template", return_value=template):
            result = auto_calibrate_summary(frame, self.engine, "en")
        self.assertTrue(result.profile.verified)
        store = ProfileStore(self.enterContext(tempfile.TemporaryDirectory(prefix="evo-eval-")))
        path = store.save(result.profile)
        raw, before = store.export_json(result.profile), path.read_bytes()
        for invalid in ("{", "[]", raw.replace('"schema_version": 1', '"schema_version": 999'),
                        raw.replace('"verified": true', '"verified": "true"')):
            with self.assertRaises(CalibrationValidationError):
                store.import_json(invalid)
        self.assertEqual(path.read_bytes(), before)
        resolver = RoiResolver(store)
        size = result.profile.resolution
        self.assertTrue(resolver.resolve_summary(size, "en").active)
        self.assertEqual(store.reset_page("summary", "en", size), 1)
        self.assertFalse(resolver.resolve_summary(size, "en").active)
        imported = store.import_json(raw, overwrite=False)
        self.assertFalse(imported.verified)
        self.assertFalse(any(field.verified for field in imported.fields.values()))
        self.assertNotEqual(path.read_bytes(), before)
        self.assertFalse(resolver.resolve_summary(size, "en").active)
        print("\n合成配置操作：4 类无效 JSON 均被拒绝，导入降级为未验证草稿并通过恢复默认", flush=True)

    def test_real_evaluation_rejects_synthetic_label(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="evo-real-label-")))
        (directory / "sample.png").touch()
        self.assertEqual(list(real_samples(directory)), [])
        (directory / "sample.json").write_text('{"source": "synthetic"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "source 为 real"):
            list(real_samples(directory))


def main(real_dir=None):
    passed = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(
        sys.modules[__name__])).wasSuccessful()
    try:
        rows = [] if real_dir is None else [measure(sample, EvaluationTests.engine) for sample in real_samples(real_dir)]
    except ValueError as exc:
        print(f"真实游戏截图评估失败：{exc}", file=sys.stderr)
        return False
    print_table("真实游戏截图样本（real）", rows)
    if rows:
        print(f"真实游戏截图样本数：{len(rows)}")
        supported = [row for row in rows if row.supported]
        keys = sum(row.key_count for row in supported)
        if (any(not row.supported and row.accepted for row in rows)
                or any(min(row.ious) < 0.85 for row in supported)
                or (keys and sum(row.key_correct for row in supported) / keys < 0.98)):
            print("真实游戏截图未达到验收目标（IoU ≥ 0.85、关键项准确率 ≥ 98%、错误接受率 = 0%）", file=sys.stderr)
            return False
    elif real_dir is None:
        print("真实游戏截图样本数：0（仓库不含 captures/，等待实拍截图验证）")
    else:
        print("真实游戏截图样本数：0（所给目录没有带同名人工标注的原图）")
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="评估总结页自动校准并分别统计合成与实拍样本")
    parser.add_argument("--real-dir", type=Path, help="含原始游戏截图及同名 JSON 人工标注的目录")
    raise SystemExit(0 if main(parser.parse_args().real_dir) else 1)
