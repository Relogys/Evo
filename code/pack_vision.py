"""用锚点、菜单、标题和按钮判定开箱画面。"""

import base64
import re

import cv2
import numpy as np

import layout
from pack_heirloom import has_heirloom
from pack_ocr import (
    UNKNOWN as UNKNOWN,
    Button as Button,
    LineReader as LineReader,
    Screen as Screen,
    _boxes,
    _color_mask,
    _scaled_crop,
    _within,
    compact_text as compact_text,
    crop_pixels,
    fingerprint,
    load_packs_config as load_packs_config,
    matches_hold_label,
    trim_line,
    white_pixels,
)
from pack_storage import save_receipt_webp as save_receipt_webp
from pack_rewards import GRID_SEARCH, ITEM_SEARCH, read_reward_currency, reward_grid, reward_lines


_BUTTON_STRETCH_LIMIT = 1.35  # 覆盖 16:11 和 4:3 横向拉伸到 16:9。
_OVERLAPPED_TITLE_MAX_HEIGHT = 0.15  # 带上方性能叠字的标题连通块高度上限。
_TITLE_TELEMETRY = re.compile(r"(?:VEL|POS|ANG|NAME)?[0-9.:,=+_-]*", re.ASCII)
_REWARD_FIELDS = {"pack_reward_title", "pack_reward_grid", "pack_reward_currency", "pack_reward_item",
                  "pack_heirloom_label"}


def find_button(frame):
    """用白色或悬停时的橙色边框定位开启按钮。"""
    if not frame.size:
        return None
    cfg = load_packs_config()
    rules, colors = cfg["button"], cfg["colors"]
    height, width = frame.shape[:2]
    ref_width, ref_height = cfg["reference"]
    ui_scale = min(1, (width / height) / (ref_width / ref_height))
    left = max(0, width // 2 + round(rules["area"][0] * height))
    x0, y0, x1, y1 = rules["area"]
    y0 -= rules["top_max_height"]
    top = round(y0 * height)
    area = _scaled_crop(frame, (x0, y0, x1, y1), width // 2, 0, height, height)
    if not area.size:
        return None
    scale = min(1, cfg["frame"]["probe_height"] / height)
    reduced = cv2.resize(area, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    unit = height * scale
    white = white_pixels(reduced, rules["white"])
    orange = _color_mask(reduced, colors["button_orange"])
    # 暗底边的颜色范围很宽，按钮下面是一整片浅色底（比如设了心愿单时那一栏）也会落进去，和底边连成一块。
    # 比能接受的最粗的边还厚的一片不是边，去掉；白色的线不受影响。
    band = int(rules["top_max_height"] * unit) // 2 * 2 + 3  # 奇数：开运算上下对称，不会漏下一片的第一行
    orange &= ~cv2.morphologyEx(orange, cv2.MORPH_OPEN, np.ones((band, 1), np.uint8))
    border = cv2.morphologyEx(white | orange, cv2.MORPH_CLOSE, np.ones((1, rules["close_width"]), np.uint8))
    kernel_width = max(1, round(rules["line_width"] * unit * ui_scale))
    lines = cv2.morphologyEx(border, cv2.MORPH_OPEN, np.ones((1, kernel_width), np.uint8))
    edges = sorted(_boxes(lines), key=lambda box: box[1])
    min_width, max_width = rules["top_width"]
    for x, y, w, h in edges:
        if (not min_width * unit * ui_scale <= w <= max_width * unit * _BUTTON_STRETCH_LIMIT
                or h > rules["top_max_height"] * unit):
            continue
        for bx, by, bw, bh in edges:
            if not _within(by - y, rules["edge_gap"], unit) or bh > rules["bottom_max_height"] * unit:
                continue
            if (not _within(bw, rules["bottom_width_ratio"], w)
                    or abs(bx + bw / 2 - x - w / 2) > rules["center_tolerance"] * unit):
                continue
            x0, x1 = left + round(x / scale), left + round((x + w) / scale)
            y0, y1 = top + round(y / scale), top + round(by / scale)
            strip = crop_pixels(frame, x0, y0 - rules["orange_strip_top_px"],
                                x1, y0 + max(1, round(rules["orange_strip_bottom"] * height)))
            orange_border = cv2.countNonZero(_color_mask(strip, colors["orange"])) >= rules["orange_coverage"] * (x1 - x0)
            return Button(x0, y0, x1, y1, orange_border)
    return None


def _crop_box(frame, roi):
    x, y, w, h = roi
    return crop_pixels(frame, x, y, x + w, y + h)


def _scaled_box(frame, bounds, x, y, sx, sy):
    height, width = frame.shape[:2]
    left, top, right, bottom = bounds
    x0, x1 = (max(0, min(width, x + round(value * sx))) for value in (left, right))
    y0, y1 = (max(0, min(height, y + round(value * sy))) for value in (top, bottom))
    return x0, y0, x1 - x0, y1 - y0


def is_pack_calibration_frame(detected, rois):
    """检查页面及校准所需的开箱证据是否齐备。"""
    return (detected.page in ("batch", "single") or
            (detected.page == "chooser" and "pack_button" in rois
             and (detected.quantity is not None or detected.holding or detected.pack_type != UNKNOWN)))


class PackScreenDetector:
    """先比画面锚点，再用 OCR 核对标题、按钮和包名。"""

    def __init__(self, engine=None, *, roi_resolver=None, auto_calibrator=None):
        self.cfg = load_packs_config()
        width, height = self.cfg["fingerprint"]["size"]
        self.templates = {
            name: tuple(np.frombuffer(base64.b64decode(pattern), dtype=np.uint8).reshape(height, width)
                        for pattern in alternatives)
            for name, alternatives in self.cfg["templates"].items()
        }
        self.patterns = {
            name: re.compile(pattern, 0 if name.endswith("_char") else re.I)
            for name, pattern in self.cfg["patterns"].items()
        }
        self.reader = LineReader(engine, self.cfg["min_ocr"])
        self.roi_resolver, self.auto_calibrator = roi_resolver, auto_calibrator
        self.fast_path_hits, self.fallback_hits = 0, 0
        self.last_discovered_rois = {}

    def scores(self, frame):
        scores = {}
        for name, region in self.cfg["anchors"].items():
            value = fingerprint(frame, region)
            scores[name] = max(float(np.minimum(value, standard).sum()) / max(1, np.maximum(value, standard).sum())
                               for standard in self.templates[name])
        return scores

    def warm_up(self):
        self.reader.warm_up()

    def _menu(self, frame):
        height, width = frame.shape[:2]
        rules = self.cfg["menu"]
        if width < rules["min_aspect"] * height:
            return False
        labels = []
        for name, label in self.cfg["menu_labels"].items():
            x = width // 2 + round(label["offset"] * height)
            area = _scaled_crop(frame, rules["area"], x, 0, height, height)
            if not area.size:
                return False
            ink = white_pixels(area, rules["white"])
            left, top, w, h = cv2.boundingRect(ink)
            if not (_within(w, rules["text_width"], height) and _within(h, rules["text_height"], height)):
                return False
            line = cv2.cvtColor(crop_pixels(ink, left, top, left + w, top + h), cv2.COLOR_GRAY2BGR)
            labels.append((name, label["captions"], line))
        return all(compact_text(self.reader.read(("menu", name), line)) in captions
                   for name, captions, line in labels)

    def _title(self, frame, offset):
        height, width = frame.shape[:2]
        rules = self.cfg["title"]
        ref_width, ref_height = self.cfg["reference"]
        ui_scale = min(1, (width / height) / (ref_width / ref_height))
        left, top, _, _ = box = _scaled_box(frame, rules["area"], offset, 0, height, height)
        area = _crop_box(frame, box)
        if not area.size:
            return "other"
        scale = min(1, self.cfg["frame"]["probe_height"] / height)
        small = cv2.resize(area, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        white = white_pixels(small, rules["white"])
        unit = height * scale
        min_height, max_height = (part * unit for part in rules["height"])
        checked = set()
        # 先用较窄的间距拼字，避免 cl_showpos 的数字黏到标题上。
        for spacing in rules["spacings"]:
            kernel_width = max(rules["min_dilate_width"], round(spacing * unit))
            joined = cv2.dilate(white, np.ones((rules["dilate_height"], kernel_width), np.uint8))
            for x, y, w, h in _boxes(joined):
                if x > rules["max_left"] * unit or not min_height <= h <= _OVERLAPPED_TITLE_MAX_HEIGHT * unit:
                    continue
                if h > max_height:
                    # 优先沿标题上方的空行分开叠字，字行仍相连时只保留下方标题高度的条带。
                    first = h - int(max_height)
                    last = h - round(min_height)
                    gaps = np.flatnonzero(~white[y + first:y + last + 1, x:x + w].any(axis=1))
                    cut = first + int(gaps[-1]) if gaps.size else first
                    y, h = y + cut, h - cut
                mask = crop_pixels(white, x, y, x + w, y + h)
                wx, wy, ink_width, ink_height = cv2.boundingRect(mask)
                min_width, max_width = rules["ink_width"]
                min_ratio, max_ratio = rules["ink_width_ratio"]
                if not (min_width * unit * ui_scale <= ink_width <= max_width * unit
                        and min_ratio * h * ui_scale <= ink_width <= max_ratio * h):
                    continue
                bounds = (x + wx, y + wy, ink_width, ink_height)
                if bounds in checked or not _within(cv2.countNonZero(mask) / (w * h), rules["density"]):
                    continue
                checked.add(bounds)
                # 去掉文字背后的动画，保持同一标题的缓存有效。
                bx, by, bw, bh = _scaled_box(area, (x, y, x + w, y + h), 0, 0, 1 / scale, 1 / scale)
                roi = left + bx, top + by, bw, bh
                page = self._read_title(_crop_box(frame, roi), ("title", offset, spacing))
                if page != "other":
                    name = "pack_reward_title" if page == "batch" else "pack_title"
                    self.last_discovered_rois[name] = roi
                    return page
        return "other"

    def _read_title(self, line, key="saved-title"):
        if not line.size:
            return "other"
        rules = self.cfg["title"]
        mask = white_pixels(line, rules["ocr_white"])
        ink = trim_line(mask, mask)
        height, width = ink.shape
        if height < 4 or width > 45 * height:
            return "other"
        for raw in self.reader.read_suffixes(key, cv2.cvtColor(ink, cv2.COLOR_GRAY2BGR), minimum=rules["min_ocr"]):
            label = compact_text(raw).lstrip(rules["leading_noise"])
            for page, captions in self.cfg["titles"].items():
                if any(label == caption or (len(caption) >= 4 and label.endswith(caption)
                                            and _TITLE_TELEMETRY.fullmatch(label[:-len(caption)]))
                       for caption in captions):
                    return page
        return "other"

    def _single(self, frame):
        height, width = frame.shape[:2]
        rules = self.cfg["single"]
        left, top, _, _ = box = _scaled_box(frame, rules["area"], width // 2, 0, height, height)
        area = _crop_box(frame, box)
        if not area.size:
            return False
        # 橙色的库存提示就在白色组合包标题下方。
        orange = _color_mask(area, self.cfg["colors"]["orange"])
        kernel_width = max(1, round(rules["spacing"] * height))
        joined = cv2.dilate(orange, np.ones((rules["dilate_height"], kernel_width), np.uint8))
        min_y, max_y = rules["y"]
        for x, y, w, h in _boxes(joined):
            if not (_within(w, rules["width"], height) and _within(h, rules["height"], height)
                    and _within(w, rules["width_ratio"], h)
                    and max(rules["min_y_in_area"] * height, min_y * height - top) <= y <= max_y * height - top):
                continue
            lower = crop_pixels(area, x, y, x + w, y + h)
            mask = crop_pixels(orange, x, y, x + w, y + h)
            if not _within(cv2.countNonZero(mask) / (w * h), rules["density"]):
                continue
            upper_right = min(area.shape[1], x + max(rules["upper_width_factor"] * w,
                                                      round(rules["upper_min_width"] * height)))
            upper_top = max(0, y - round(rules["upper_height"] * height))
            upper = crop_pixels(area, x, upper_top, upper_right, y)
            if not upper.size:
                continue
            white = white_pixels(upper)
            wx, _, ww, wh = cv2.boundingRect(white)
            if not (wx <= rules["upper_max_left"] * height and _within(ww, rules["upper_width_ratio"], w)
                    and _within(wh, rules["upper_height_range"], height)):
                continue
            if self._single_labels(lower, mask, upper, white):
                self.last_discovered_rois["pack_single_anchor"] = left + x, top + upper_top, upper_right - x, y + h - upper_top
                return True
        return False

    def _single_labels(self, lower, orange, upper, white):
        rules = self.cfg["single"]
        if not cv2.countNonZero(orange) or not cv2.countNonZero(white):
            return False
        remaining = compact_text(self.reader.read("remaining", trim_line(lower, orange), minimum=rules["min_ocr"]))
        # 库存首字偶尔读错，仍须核对上方的完整包名。
        if not (any(word in remaining for word in self.cfg["remaining_words"])
                or remaining.endswith(tuple(self.cfg["remaining_suffixes"]))):
            return False
        caption = compact_text(self.reader.read("apex", trim_line(upper, white), minimum=rules["min_ocr"]))
        return caption.startswith(rules["caption_prefix"]) and any(word in caption for word in self.cfg["pack_words"])

    def _saved_single(self, frame, roi):
        area = _crop_box(frame, roi)
        if not area.size:
            return False
        rules = self.cfg["single"]
        split = min(area.shape[0], round(rules["upper_height"] * frame.shape[0]))
        upper, lower = area[:split], area[split:]
        if not upper.size or not lower.size:
            return False
        return self._single_labels(lower, _color_mask(lower, self.cfg["colors"]["orange"]), upper, white_pixels(upper))

    def _pack_type(self, frame, button):
        height = frame.shape[0]
        rules, colors = self.cfg["pack_type"], self.cfg["colors"]
        center = (button.left + button.right) // 2
        left, top, _, _ = box = _scaled_box(frame, rules["area"], center, button.top, height, height)
        area = _crop_box(frame, box)
        if not area.size:
            return UNKNOWN
        hsv = cv2.cvtColor(area, cv2.COLOR_BGR2HSV)
        colored = _color_mask(hsv, colors["blue_purple"])
        shift = min(0, center + round(rules["area"][0] * height))
        x0, x1 = (round(value * height) + shift for value in rules["center_band"])
        warm_left, warm_right = (round(value * height) + shift for value in rules["warm_band"])
        # 金色和红色只在按钮上方的中央文字带里找。
        warm = crop_pixels(hsv, warm_left, 0, warm_right, hsv.shape[0])
        if warm.size:
            warm_mask = crop_pixels(colored, warm_left, 0, warm_right, hsv.shape[0])
            warm_mask |= _color_mask(warm, colors["gold"]) | _color_mask(warm, colors["red"])
            warm_mask |= _color_mask(warm, colors["crimson"])
        kernel_width = max(1, round(rules["spacing"] * height))
        joined = cv2.dilate(colored, np.ones((rules["dilate_height"], kernel_width), np.uint8))
        event, event_roi = UNKNOWN, None
        for x, y, w, h in sorted(_boxes(joined), key=lambda box: -box[2]):
            if not (_within(w, rules["width"], height) and _within(h, rules["height"], height)
                    and x < x1 and x + w > x0):
                continue
            roi = left + x, top + y, w, h
            value, explicit = self._read_type(_crop_box(area, (x, y, w, h)), _crop_box(colored, (x, y, w, h)))
            if explicit:
                self.last_discovered_rois["pack_type"] = roi
                return value
            if value != UNKNOWN and event == UNKNOWN:
                event, event_roi = value, roi
        if event_roi is not None:
            self.last_discovered_rois["pack_type"] = event_roi
        return event

    def _read_type(self, area, mask):
        rules = self.cfg["pack_type"]
        noise = self.cfg["type_edge_noise"]
        label = self.reader.read("type", trim_line(area, mask), minimum=rules["min_ocr"], keep_spaces=True).strip(noise)
        compact = compact_text(label)
        if compact in self.cfg["type_aliases"]:
            return self.cfg["type_aliases"][compact], True
        activity = self.patterns["activity_text"].fullmatch(label)
        name = activity["name"].strip(noise) if activity else label
        enough_letters = (len(self.patterns["chinese_char"].findall(name)) >= rules["min_chinese_chars"]
                          or len(self.patterns["english_char"].findall(name)) >= rules["min_english_chars"])
        if (not enough_letters or any(word in compact for word in self.cfg["type_exclusions"])
                or self.patterns["english_controls"].search(label) or self.patterns["price_text"].search(compact)):
            return UNKNOWN, False
        if activity:
            return name, True
        return label, False

    def _saved_type(self, frame, roi):
        if roi is None:
            return UNKNOWN
        area = _crop_box(frame, roi)
        if not area.size:
            return UNKNOWN
        hsv = cv2.cvtColor(area, cv2.COLOR_BGR2HSV)
        mask = np.zeros(area.shape[:2], dtype=np.uint8)
        for color in ("blue_purple", "red", "gold", "crimson"):
            mask |= _color_mask(hsv, self.cfg["colors"][color])
        # 箱名超出存下的区域时交回原有搜索，避免把截断的活动箱名当成新箱型。
        if not cv2.countNonZero(mask) or mask[:, 0].any() or mask[:, -1].any():
            return UNKNOWN
        return self._read_type(area, mask)[0]

    def _saved_button(self, frame, roi):
        left, top, w, h = roi
        right, bottom = left + w, top + h
        rules, colors = self.cfg["button"], self.cfg["colors"]
        height = frame.shape[0]
        # 搜索时的缩小取整及黑边容差都可能带来几个像素的偏移。
        pad = 2 + round(height / self.cfg["frame"]["probe_height"])
        orange = False
        for y, min_width, max_height in ((top, rules["orange_coverage"], rules["top_max_height"]),
                                         (bottom, rules["bottom_width_ratio"][0], rules["bottom_max_height"])):
            stripe = crop_pixels(frame, left, y - pad, right, y + pad + round(max_height * height))
            if not stripe.size:
                return None
            color = _color_mask(stripe, colors["button_orange"])
            border = white_pixels(stripe, rules["white"]) | color
            if np.count_nonzero(border, axis=1).max() < min_width * stripe.shape[1]:
                return None
            if y == top:
                orange = cv2.countNonZero(_color_mask(stripe, colors["orange"])) >= rules["orange_coverage"] * w
        return Button(left, top, right, bottom, orange)

    def _chooser(self, frame, button, *, rois=None, require_button_text=False):
        if button is None:
            return Screen("chooser")
        rules = self.cfg["button"]
        height = frame.shape[0]
        left, top, right, bottom = button.left, button.top, button.right, button.bottom
        width, depth = right - left, bottom - top
        y0, y1 = rules["text_y"]
        x0, x1 = rules["open_text_x"]
        area = _scaled_crop(frame, (x0, y0, x1, y1), left, top, width, depth)
        label = compact_text(self.reader.read("open-button", trim_line(area, white_pixels(area))))
        amount = self.patterns["open_text"].fullmatch(label)
        held = label in self.cfg["hold_labels"]
        if button.orange and not amount:
            # 长按时文字右移，让出鼠标和进度环的位置。
            x0, x1 = rules["hold_text_x"]
            area = _scaled_crop(frame, (x0, y0, x1, y1), left, top, width, depth)
            label = compact_text(self.reader.read("hold-button", trim_line(area, white_pixels(area)),
                                                  minimum=rules["hold_min_ocr"]))
            held = held or (label in self.cfg["hold_labels"] if require_button_text else matches_hold_label(label))
            if held or not require_button_text:
                row = _scaled_crop(frame, rules["upgrade_area"], (left + right) // 2, top, height, depth)
                # 长按时只从带有「升级」字样的一行取数量。
                upgrade_label = compact_text(self.reader.read(
                    "upgrade", trim_line(row, white_pixels(row, rules["upgrade_white"])), minimum=rules["upgrade_min_ocr"]
                ))
                upgrade = self.patterns["hold_text"].fullmatch(upgrade_label)
                if upgrade:
                    amount, held = upgrade, True
        if require_button_text and amount is None and not held:
            return Screen("other")
        quantity = int(next(group for group in amount.groups() if group)) if amount else None
        # 白边仍在但一帧没有读到文字时，沿用尚未过期的数量。
        selection_changed = not button.orange and bool(label) and amount is None and not held
        pack_type = UNKNOWN if rois is None else self._saved_type(frame, rois.get("pack_type"))
        if pack_type == UNKNOWN and (rois is None or amount is not None or held):
            self.last_discovered_rois["pack_button"] = left, top, width, depth
            pack_type = self._pack_type(frame, button)
        return Screen("chooser", quantity, pack_type, held,
                      selection_changed=selection_changed)

    def _read_standard(self, frame, missing_title=False, missing_single=False):
        height, width = frame.shape[:2]
        ref_width, ref_height = self.cfg["reference"]
        ref_aspect = ref_width / ref_height
        if abs(width / height - ref_aspect) < self.cfg["frame"]["aspect_tolerance"]:
            scores = self.scores(frame)
            nearest = max(scores, key=scores.get)
            if scores[nearest] >= self.cfg["min_anchor"]:
                if nearest == "chooser":
                    detected = self._chooser(frame, find_button(frame))
                    if missing_title and is_pack_calibration_frame(detected, self.last_discovered_rois):
                        self._title(frame, 0)
                    return detected
                if nearest == "batch" and missing_title:
                    self._title(frame, 0)
                if nearest == "single" and missing_single:
                    self._single(frame)
                return Screen(nearest, heirloom=has_heirloom(frame, nearest, self.reader, self.cfg))
        if self._menu(frame):
            return Screen("outside")
        safe_left = max(0, (width - round(height * ref_aspect)) // 2)
        left_page = self._title(frame, 0)
        if left_page == "chooser":
            return self._chooser(frame, find_button(frame))
        safe_page = self._title(frame, safe_left) if safe_left else left_page
        if "batch" in (safe_page, left_page):
            return Screen("batch", heirloom=has_heirloom(frame, "batch", self.reader, self.cfg))
        if safe_page == "chooser":
            return self._chooser(frame, find_button(frame))
        rewards = self._batch_layout(frame, (0, 0, width, height))
        if "pack_reward_currency" in rewards:
            self.last_discovered_rois.update(rewards)
            return Screen("batch", heirloom=has_heirloom(frame, "batch", self.reader, self.cfg))
        if self._single(frame):
            return Screen("single", heirloom=has_heirloom(frame, "single", self.reader, self.cfg))
        button = find_button(frame)
        if button is not None:
            return self._chooser(frame, button, require_button_text=True)
        return Screen("other")

    def _read_saved(self, frame, rois, heirloom_rois=None):
        heirloom_rois = heirloom_rois or {}
        page = "other"
        for name in ("pack_reward_title", "pack_title"):
            title = rois.get(name)
            if title is None:
                continue
            found = self._read_title(_crop_box(frame, title))
            if found == "batch":
                if name == "pack_title":
                    self.last_discovered_rois["pack_reward_title"] = title
                return Screen(found, heirloom=has_heirloom(frame, found, self.reader, self.cfg,
                                                          roi=heirloom_rois.get(found, rois.get("pack_heirloom_label"))))
            if found == "chooser":
                page = found
                if "pack_title" not in rois:
                    self.last_discovered_rois["pack_title"] = title
        if page == "other" and all(name in rois and self.read_calibration_roi(frame, name, rois[name]) is not None
                                   for name in ("pack_reward_grid", "pack_reward_currency")):
            return Screen("batch", heirloom=has_heirloom(frame, "batch", self.reader, self.cfg,
                                                        roi=heirloom_rois.get("batch", rois.get("pack_heirloom_label"))))
        button_roi = rois.get("pack_button")
        if button_roi is not None:
            button = self._saved_button(frame, button_roi)
            if button is not None:
                chooser = self._chooser(frame, button, rois=rois, require_button_text=page != "chooser")
                if (chooser.quantity is not None or chooser.holding
                        or (page == "chooser" and chooser.pack_type != UNKNOWN and not chooser.selection_changed)):
                    return chooser
        single = rois.get("pack_single_anchor")
        if page == "other" and single is not None and self._saved_single(frame, single):
            return Screen("single", heirloom=has_heirloom(frame, "single", self.reader, self.cfg,
                                                         roi=heirloom_rois.get("single",
                                                                              rois.get("pack_heirloom_label"))))
        return Screen("other")

    def _batch_layout(self, frame, bounds, title=None):
        """定位左侧格子和货币。回读货币用来核实格子确实属于奖励页。"""
        x, y, w, h = bounds
        rois = {}
        gx, gy, gw, gh = _scaled_box(frame, GRID_SEARCH, x, y, w, h)
        if title is not None:
            top = max(gy, title[1] + title[3])
            gh -= top - gy
            gy = top
        result = reward_grid(_crop_box(frame, (gx, gy, gw, gh)))
        if result is not None:
            tx, ty, tw, th = result
            left, top = max(x, gx + tx - 4), max(y, gy + ty - 4)
            end = min(x + w // 2, gx + tx + tw + 4)
            bottom = min(y + h, gy + ty + th + 4)
            rois["pack_reward_grid"] = left, top, end - left, bottom - top
            # 货币在格子下方的左端，裁掉横条右侧的动画和装饰。
            currency = left, bottom, min(end - left, round(w * 0.14)), min(y + h - bottom, round(h * 0.085))
            if self.read_calibration_roi(frame, "pack_reward_currency", currency) is not None:
                rois["pack_reward_currency"] = currency
        return rois

    def discover_reward_rois(self, frame, detected, bounds, rois):
        """只在已认出的奖励页补齐缺少的像素框。"""
        x, y, w, h = bounds
        rules = self.cfg["heirloom"]
        if detected.page == "single":
            if detected.heirloom and "pack_heirloom_label" not in rois:
                safe_width = min(w, round(h * self.cfg["reference"][0] / self.cfg["reference"][1]))
                rois["pack_heirloom_label"] = _scaled_box(frame, rules["single_banner_roi"],
                                                         x + (w - safe_width) // 2, y, safe_width, h)
            return
        if detected.page != "batch":
            return
        if "pack_reward_title" not in rois:
            content = _crop_box(frame, bounds)
            if self._title(content, 0) == "batch":
                tx, ty, tw, th = self.last_discovered_rois["pack_reward_title"]
                rois["pack_reward_title"] = self.last_discovered_rois["pack_reward_title"] = x + tx, y + ty, tw, th
        if not {"pack_reward_grid", "pack_reward_currency"} <= rois.keys():
            for name, roi in self._batch_layout(frame, bounds, rois.get("pack_reward_title")).items():
                rois.setdefault(name, roi)
        if {"pack_reward_item", "pack_heirloom_label"} <= rois.keys():
            return
        item = _scaled_box(frame, ITEM_SEARCH, x, y, w, h)
        lines = reward_lines(_crop_box(frame, item), self.reader, "reward-item", rules["white"])
        if lines:
            from ui_calibration.anchors import enclosing_box

            _, by, _, bh = enclosing_box([roi for _, roi in lines])
            ix, iy, iw, ih = item
            # 给不同长度的物品名称保留横向空间，避免下一次开箱裁掉文字。
            top = max(iy, iy + by - round(h * 0.012))
            bottom = min(iy + ih, iy + by + bh + round(h * 0.012))
            rois.setdefault("pack_reward_item", (ix, top, iw, bottom - top))
            rois.setdefault("pack_heirloom_label", _scaled_box(frame, rules["batch_label_roi"], x, y, w, h))

    def read_calibration_roi(self, frame, name, roi):
        """用采集时的规则试读指定像素框，未识别时留空。"""
        if name in ("pack_title", "pack_reward_title"):
            page = self._read_title(_crop_box(frame, roi))
            return page if page == "batch" or (name == "pack_title" and page == "chooser") else None
        if name == "pack_button":
            return True if self._saved_button(frame, roi) is not None else None
        if name == "pack_type":
            pack_type = self._saved_type(frame, roi)
            return pack_type if pack_type != UNKNOWN else None
        if name == "pack_single_anchor":
            return True if self._saved_single(frame, roi) else None
        if name == "pack_reward_grid":
            return True if reward_grid(_crop_box(frame, roi)) is not None else None
        if name in ("pack_reward_currency", "pack_reward_item", "pack_heirloom_label"):
            area = _crop_box(frame, roi)
            if name == "pack_reward_currency":
                return read_reward_currency(area, self.reader)
            lines = reward_lines(area, self.reader, "reward-item", self.cfg["heirloom"]["white"])
            return " ".join(text for text, _ in lines) or None

    def verify_calibration_roi(self, frame, name, roi, detected):
        """用实际落盘的裁片重新核对一项开箱区域。"""
        if name == "pack_title" and detected.page in ("chooser", "batch"):
            return self.read_calibration_roi(frame, name, roi) == detected.page
        if name == "pack_button" and detected.page == "chooser":
            return self.read_calibration_roi(frame, name, roi) is True
        if name == "pack_type" and detected.page == "chooser" and detected.pack_type != UNKNOWN:
            return self.read_calibration_roi(frame, name, roi) == detected.pack_type
        if name == "pack_single_anchor" and detected.page == "single":
            return self.read_calibration_roi(frame, name, roi) is True
        if name == "pack_heirloom_label" and detected.page == "single":
            return detected.heirloom and has_heirloom(frame, "single", self.reader, self.cfg, roi=roi,
                                                     fallback=False)
        if name in _REWARD_FIELDS and detected.page == "batch":
            return self.read_calibration_roi(frame, name, roi) is not None
        return False

    def read(self, frame, *, bars=None, aspect=None):
        self.last_discovered_rois.clear()
        self.reader.release_if_idle()
        if frame is None or min(frame.shape[:2]) < self.cfg["frame"]["min_side"]:
            return Screen("other")
        rois = {}
        heirloom_rois = {}
        detected = Screen("other")
        if self.roi_resolver is not None:
            bars = layout.bars() if bars is None else bars
            aspect = layout.game_aspect() if aspect is None else aspect
            height, width = frame.shape[:2]
            resolved = self.roi_resolver.resolve_pack((width, height), bars=bars, aspect=aspect)
            rois, heirloom_rois = resolved.field_rois, resolved.pack_heirloom_rois
            if rois:
                detected = self._read_saved(frame, rois, heirloom_rois)
                if detected.page != "other":
                    self.fast_path_hits += 1
        calibrator = self.auto_calibrator
        # 官方区域读得出来的画面不用校准，读法和没有校准时一样（多试的那几步会慢，还会漏记）
        size = frame.shape[1], frame.shape[0]
        if calibrator is not None and not calibrator.pack_calibrating(size, aspect):
            calibrator = None
        if detected.page == "other":
            self.fallback_hits += 1
            detected = self._read_standard(frame, missing_title=calibrator is not None and not
                                           {"pack_title", "pack_reward_title"} <= rois.keys(),
                                           missing_single=calibrator is not None and "pack_single_anchor" not in rois)
        reward_missing = (detected.page == "batch"
                          and (not _REWARD_FIELDS <= rois.keys() or "batch" not in heirloom_rois)
                          or detected.page == "single" and detected.heirloom and "single" not in heirloom_rois)
        if (calibrator is not None and (reward_missing or self.last_discovered_rois.keys() - rois.keys())
                and is_pack_calibration_frame(detected, self.last_discovered_rois)):
            calibrator.maybe_calibrate_pack(frame, self, detected, bars=bars, aspect=aspect)
        return detected
