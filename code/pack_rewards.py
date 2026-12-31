"""定位批量开箱的格子、货币和选中物品文字。"""

import re
from statistics import median

import cv2
import numpy as np

from pack_ocr import compact_text, trim_line, white_pixels

# 奖励页探测范围以有效画面为基准，格子用边框和等距排列定位，覆盖十连开 6 行（30 格）。
GRID_SEARCH = (0.0, 0.125, 0.5, 0.82)
MAX_GRID_ROWS = 6
ITEM_SEARCH = (0.65, 0.82, 0.985, 0.977)
CURRENCY_LABELS = ("奖励货币", "獎勵貨幣", "REWARDCURRENCY")
_CURRENCY_AMOUNT = r"[：:+×X]*(\d{1,3}(?:,\d{3})+|\d+)"
_CURRENCY_NUMBER = re.compile(_CURRENCY_AMOUNT)
_CURRENCY_INLINE = re.compile(rf"(?:{'|'.join(CURRENCY_LABELS)}){_CURRENCY_AMOUNT}")


def reward_grid(area):
    """从左半块边缘图中找五列，末行可以只显示前几列。"""
    if not area.size:
        return None
    height, width = area.shape[:2]
    scale = min(1, 720 / (height / (GRID_SEARCH[3] - GRID_SEARCH[1])))
    gray = cv2.cvtColor(cv2.resize(area, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 35, 100)
    rects, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    tiles = {box for contour in rects if len(contour) >= 4 and
             (box := cv2.boundingRect(contour))[2] >= gray.shape[1] * 0.045
             and box[2] <= gray.shape[1] * 0.19
             and 0.73 <= box[2] / box[3] <= 1.55}
    rows = {}
    for seed in sorted(tiles):
        x, y, w, h = seed
        # 在同一行聚类重合内外边框，再检查等间距与相近尺寸。
        band = sorted(box for box in tiles if abs(box[1] - y) <= h * 0.1
                      and abs(box[2] - w) <= w * 0.15 and abs(box[3] - h) <= h * 0.15)
        columns = []
        for box in band:
            if not columns or box[0] - columns[-1][0] >= w * 0.5:
                columns.append(box)
        if not columns or columns[0][0] != x:
            continue
        if len(columns) >= 5:
            row = columns[:5]
            gaps = [b[0] - a[0] for a, b in zip(row, row[1:])]
            if all(w * 0.98 <= gap <= w * 1.35 for gap in gaps):
                rows[tuple(row)] = median(gaps)
    best = ()
    best_score = (0, 0)
    for row, pitch in rows.items():
        x, y, w, h = row[0]
        height_pitch = pitch * h / w
        aligned = {0: row}
        for offset in range(-(MAX_GRID_ROWS - 1), MAX_GRID_ROWS):
            if offset == 0:
                continue
            matches = [min((box for box in tiles if abs(box[0] - left) <= w * 0.13
                            and abs(box[1] - y - offset * height_pitch) <= h * 0.22
                            and abs(box[2] - w) <= w * 0.19 and abs(box[3] - h) <= h * 0.19),
                           key=lambda box: abs(box[1] - y - offset * height_pitch), default=None)
                       for left, *_ in row]
            found = tuple(box for box in matches if box is not None)
            if len(found) >= 3 or (offset > 0 and matches[0] is not None):
                aligned[offset] = found
        for start in range(-(MAX_GRID_ROWS - 1), 1):
            for end in range(0, min(MAX_GRID_ROWS, start + MAX_GRID_ROWS)):
                if not all(offset in aligned for offset in range(start, end + 1)):
                    continue
                candidate = tuple(box for offset in range(start, end + 1) for box in aligned[offset])
                score = (len(candidate), -min(box[1] for box in candidate))
                if score > best_score:
                    best, best_score = candidate, score
    if not best:
        return None
    x = max(0, round(min(box[0] for box in best) / scale))
    y = max(0, round(min(box[1] for box in best) / scale))
    right = min(width, round(max(bx + w for bx, _, w, _ in best) / scale))
    bottom = min(height, round(max(by + h for _, by, _, h in best) / scale))
    return x, y, right - x, bottom - y


def reward_lines(area, reader, key, white):
    """按横向亮字条带分行，保留能通过 OCR 的行及其局部矩形。"""
    if not area.size:
        return []
    mask = white_pixels(area, white)
    ink = np.count_nonzero(mask, axis=1) >= max(2, round(area.shape[1] * 0.005))
    edges = np.flatnonzero(np.diff(np.pad(ink, (1, 1))))
    lines = []
    for i, (top, bottom) in enumerate(zip(edges[::2], edges[1::2])):
        if bottom - top < 5:
            continue
        left, y, width, height = cv2.boundingRect(mask[top:bottom])
        piece = trim_line(area[top:bottom], mask[top:bottom])
        text = reader.read((key, i), piece)
        if text:
            lines.append((text, (left, int(top) + y, width, height)))
    return lines


def _paired_currency(titles, amounts):
    for value, (x, y, width, _) in amounts:
        center = x + width / 2
        if any(y >= top + height and left <= center <= left + span
               for left, top, span, height in titles):
            return value
    return None


def read_reward_currency(area, reader, *, thresholds=(160, 140, 175, 125)):
    """先核对同一阈值的货币读数，再尝试配对不同亮度的两行。"""
    all_titles, all_amounts = [], []
    for white in dict.fromkeys((*thresholds, 115)):
        titles, amounts = [], []
        for raw, box in reward_lines(area, reader, "reward-currency", white):
            text = compact_text(raw)
            if text.rstrip("：:") in CURRENCY_LABELS:
                titles.append(box)
            elif match := _CURRENCY_NUMBER.fullmatch(text):
                amounts.append((int(match[1].replace(",", "")), box))
            elif match := _CURRENCY_INLINE.fullmatch(text):
                return int(match[1].replace(",", ""))
        value = _paired_currency(titles, amounts)
        if value is not None:
            return value
        all_titles.extend(titles)
        all_amounts.extend(amounts)
    return _paired_currency(all_titles, all_amounts)
