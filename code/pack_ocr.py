"""开箱识别用的配置、画面处理和单行 OCR。"""

import json
import math
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cache

import cv2
import numpy as np

import ocr
from ocr import _hdr_lut as _hdr_lut, normalize_hdr_frame as normalize_hdr_frame
from paths import CONFIG_DIR

_RAPIDOCR_MAX_SIDE = 2000


@cache
def load_packs_config():
    """读取开箱的画面规则和参照模板。"""
    return json.loads((CONFIG_DIR / "packs.json").read_text(encoding="utf-8"))


UNKNOWN = load_packs_config()["unknown_type"]


@dataclass(frozen=True)
class Screen:
    page: str
    quantity: int | None = None
    pack_type: str = UNKNOWN
    holding: bool = False
    selection_changed: bool = False
    heirloom: bool = False
    remaining: int | None = None
    single_label: str | None = None
    icon_pack_type: str | None = None
    icon_pity: bool | None = None
    icon_ambiguous: bool = False


@dataclass(frozen=True)
class Button:
    left: int
    top: int
    right: int
    bottom: int
    orange: bool


def compact_text(text):
    # 去掉左上角 cl_showpos 等叠加点导致的拉丁字母变音附标（如 Ä -> A），不改动中文与全角标点。
    clean = "".join(ch for ch in unicodedata.normalize("NFD", text) if not unicodedata.combining(ch))
    return "".join(clean.split()).upper()


def matches_hold_label(label):
    cfg = load_packs_config()
    *chinese_labels, english_label = cfg["hold_labels"]
    rules = cfg["hold_fuzzy"]
    if label in cfg["hold_labels"]:
        return True
    if (any(word in label for word in rules["english_words"])
            and SequenceMatcher(None, label, english_label).ratio() >= rules["english_min"]):
        return True
    return any(
        label.endswith(target[-1])
        and (label.startswith(tuple(rules["chinese_prefixes"])) or label.endswith(target[1:]))
        and SequenceMatcher(None, label, target).ratio() >= rules["chinese_min"]
        for target in chinese_labels
    )


def crop_pixels(frame, left, top, right, bottom):
    """把坐标裁到画面内，避免负坐标从画面末尾开始取。"""
    height, width = frame.shape[:2]
    return frame[max(0, min(height, top)):max(0, min(height, bottom)),
                 max(0, min(width, left)):max(0, min(width, right))]


def _scaled_crop(frame, bounds, x, y, scale_x, scale_y):
    left, top, right, bottom = bounds
    return crop_pixels(frame, x + round(left * scale_x), y + round(top * scale_y),
                       x + round(right * scale_x), y + round(bottom * scale_y))


def _within(value, bounds, scale=1):
    return bounds[0] * scale <= value <= bounds[1] * scale


def fingerprint(frame, bounds):
    cfg = load_packs_config()
    height, width = frame.shape[:2]
    ref_width, ref_height = cfg["reference"]
    patch = _scaled_crop(frame, bounds, 0, 0, width / ref_width, height / ref_height)
    rules = cfg["fingerprint"]
    if not patch.size:
        return np.zeros(tuple(reversed(rules["size"])), dtype=np.uint8)
    patch = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    patch = cv2.resize(patch, tuple(rules["size"]), interpolation=cv2.INTER_AREA)
    edges = cv2.subtract(patch, cv2.GaussianBlur(patch, (0, 0), rules["blur_sigma"]))
    return np.minimum(edges.astype(np.int16) * rules["edge_gain"], 255).astype(np.uint8)


def white_pixels(image, level=None):
    if not image.size:
        return np.empty(image.shape[:2], dtype=np.uint8)
    if level is None:
        level = load_packs_config()["colors"]["white"]
    return cv2.inRange(image, (level, level, level), (255, 255, 255))


def _color_mask(image, bounds):
    if not image.size:
        return np.empty(image.shape[:2], dtype=np.uint8)
    return cv2.inRange(image, tuple(bounds[0]), tuple(bounds[1]))


def trim_line(image, mask):
    if not image.size:
        return image
    points = cv2.findNonZero(mask)
    if points is None:
        return image[:0]
    x, y, width, height = cv2.boundingRect(points)
    return image[y:y + height, x:x + width]


def _boxes(mask):
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return map(cv2.boundingRect, contours)


class LineReader:
    """复用 Evo 的 OCR，只识别已经裁好的一行文字。"""

    def __init__(self, engine=None, min_ocr=None):
        cfg = load_packs_config()
        self.engine = engine
        self.min_ocr = cfg["min_ocr"] if min_ocr is None else min_ocr
        self.rules = cfg["line_reader"]
        self.cache = {}

    def warm_up(self):
        self.read("warmup", np.zeros((32, 160, 3), dtype=np.uint8))
        self.cache.pop("warmup", None)

    def release_if_idle(self):
        if isinstance(self.engine, ocr.LazyEngine):
            self.engine.release_if_idle()

    def _recognize(self, name, image):
        if not image.size:
            return []
        height, width = image.shape[:2]
        if height < 2:
            return []
        target = self.rules["height"]
        scale = target / height
        vertical, horizontal = self.rules["vertical_padding"], self.rules["horizontal_padding"]
        scaled_width = max(1, round(width * scale))
        padded_width = scaled_width + 2 * horizontal
        padded_height = target + 2 * vertical
        # RapidOCR 缩小长边后将短边取整到最近的 32 的倍数，16 像素及以下会变成 0。
        if (padded_width > _RAPIDOCR_MAX_SIDE
                and int(padded_height * (_RAPIDOCR_MAX_SIDE / padded_width)) <= 16):
            return []
        resized = cv2.resize(image, (scaled_width, target),
                             interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        previous = self.cache.get(name)
        if (previous is not None and gray.shape == previous[0].shape
                and float(np.mean(cv2.absdiff(gray, previous[0]) > self.rules["cache_level"]))
                <= self.rules["cache_share"]):
            return previous[1]
        prepared = cv2.copyMakeBorder(resized, vertical, vertical, horizontal, horizontal, cv2.BORDER_CONSTANT)
        if self.engine is None:
            self.engine = ocr.LazyEngine(ocr.SMALL_CROP_PARAMS)
        try:
            recognized = self.engine(prepared)
        except Exception as exc:
            # 按异常名兼容 RapidOCR 版本差异，避免在加载开箱模块时引入 OCR。
            if type(exc).__name__ != "ResizeImgError":
                raise
            return []
        parts = self._parts(recognized)
        self.cache[name] = (gray, parts)
        return parts

    def read(self, name, image, *, minimum=None, keep_spaces=False):
        parts = self._recognize(name, image)
        if not parts:
            return ""
        minimum = self.min_ocr if minimum is None else minimum
        scores = [score for _, score in parts if score is not None]
        if min(scores, default=0.0) >= minimum:
            label = " ".join(text for text, _ in parts)
            return label if keep_spaces else "".join(label.split())
        return ""

    def read_suffixes(self, name, image, *, minimum=None):
        """返回整行及去掉左侧低置信杂字（如 cl_showpos）后达到置信度门槛的紧凑文本。"""
        parts = self._recognize(name, image)
        if not parts:
            return []
        minimum = self.min_ocr if minimum is None else minimum
        found = []
        for start in range(len(parts)):
            tail = parts[start:]
            scores = [score for _, score in tail if score is not None]
            if min(scores, default=0.0) >= minimum:
                found.append("".join("".join(text.split()) for text, _ in tail))
        return found

    @staticmethod
    def _parts(recognized):
        """提取按横坐标排序的 Det 框文本和有效置信度。"""
        if recognized is None or recognized.txts is None:
            return []
        texts, scores = recognized.txts, recognized.scores
        boxes = getattr(recognized, "boxes", None)
        order = range(len(texts))
        if boxes is not None and len(boxes) == len(texts):
            order = sorted(order, key=lambda i: float(np.min(np.asarray(boxes[i])[:, 0])))
        parts = []
        for i in order:
            label = (texts[i] or "").strip()
            if not label:
                continue
            score = scores[i] if scores is not None and i < len(scores) else None
            valid = float(score) if score is not None and math.isfinite(score) and 0 <= score <= 1 else None
            parts.append((label, valid))
        return parts
