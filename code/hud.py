"""对局中的界面（HUD）：左下角自己和两名队友、右上角的数据（规则在 config/hud.json）。

这里只管"看一张截图能看出什么"，不记状态；一局里怎么用（什么时候存、什么时候读）见 in_match.py。
- 自己的界面：先排除顶部有"观战"标签的截图，再认左下角的传奇（legends.py）。
  观战时左下角是被观战的人、整块往上移，本来就认不出；先看观战标签是一道保险，免得万一认错、把别人右上角的数据当成自己的
- 倒地：左下角自己那一行变红（knocked）；成盒观战：顶部出现"观战"标签（spectating）。都只看颜色、外观，不用识别引擎
- 队友：自己上方两行的小头像，用缩小的传奇参照图认（mate_legends）；名字先裁下来（snip），一局结束时再读
- 右上角：先整块存下来（snip），一局结束时再读（read_top）：剩余小队数、击杀、助攻、老板分（参与分）、伤害、本局 RP
  击杀 / 助攻 / 老板分那一行从左往右排，数字宽度一变（"1"比别的窄、两位数更宽）后面的位置就跟着变，
  所以先找到每一项前面的图标（骷髅、握手、老板分），再读图标右边的数字（_kp_icons）

检查截图：python code/hud.py 截图1.png [截图2.png ...]   （每张都读一遍，打印结果；会加载识别引擎）
生成参照图：python code/hud.py --save-template 名字 截图.png   （名字见 template_specs；按配置里的 template_box 截一块）
"""

import argparse
import re
import sys
from pathlib import Path

import cv2
import numpy as np

import game_lang
import modes
from layout import Mapping, cut
from legends import LegendDetector
from ocr import load_config, load_image
from player_name import pick_name
from screens import gray_crop, match, outline, shrunk, template_outlines
from storage import name_key

CONFIG_NAME = "hud.json"
TOP_FIELDS = ("squads_left", "kills", "assists", "participation", "damage", "rp_delta")
KP_ROW = ("kills", "assists", "participation")  # 右上角同一行（从左往右）：全是 0 时整行不显示
COUNTED = ("kills", "assists")  # 录像上标出来的两项（击杀、助攻）：只会变多，变了就是一次
TOP_LABELS = {"squads_left": "剩余小队", "kills": "击杀", "assists": "助攻", "participation": "老板分",
              "damage": "伤害", "rp_delta": "RP"}
MIN_DIGIT_WIDTH = 6


class Snip:
    """截图上的一小块，按原分辨率存着（不放大，省内存），以后再按基准坐标裁其中的更小块去识别。
    Stata 类比：先 preserve 一份子样本，用到时再 keep if 一部分。"""

    def __init__(self, frame, box, base, anchor=None, *, pixel_roi=None, offset_x=0):
        """anchor：这块界面贴哪条边（见 layout.py）。换算方式在这里定下来（包括当时游戏的宽高比），以后再裁也一样。"""
        self.map = Mapping(frame.shape, base, anchor)
        self.map.dx += offset_x
        self.custom = False
        self.custom_roi = pixel_roi is not None
        if pixel_roi is not None:
            x, y, w, h = pixel_roi
            bx, by, bw, bh = box
            self.map.sx, self.map.sy = w / bw, h / bh
            self.map.dx = self.map.dy = 0.0
            self.map.x0, self.map.y0 = x - bx * self.map.sx, y - by * self.map.sy
        self.sx = self.map.sx
        self.box, self.base = box, base
        frame_h, frame_w = frame.shape[:2]
        x0, y0, x1, y1 = self.map.box(box)
        self.x0 = max(0, min(frame_w, x0))
        self.y0 = max(0, min(frame_h, y0))
        x1 = max(self.x0, min(frame_w, x1))
        y1 = max(self.y0, min(frame_h, y1))
        self.img = frame[self.y0:y1, self.x0:x1].copy()
        self.regions = {}
        self._thumb = None  # 缩略图算一次就留着（img 建好以后不会再改）

    def crop(self, roi, upscale=1, gray=True, pad=0):
        """按基准坐标裁出 roi（要在 box 里面），放大到"基准尺寸 × upscale"，转灰度（识别引擎要三通道），四周加 pad 像素的边。"""
        _, _, w, h = roi
        tw, th = round(w * upscale), round(h * upscale)
        if tw <= 0 or th <= 0 or not self.img.size:
            return np.empty((0, 0, 3), dtype=np.uint8)
        x0, y0, x1, y1 = self.map.box(roi)
        img_h, img_w = self.img.shape[:2]
        rx0 = max(0, min(img_w, x0 - self.x0))
        ry0 = max(0, min(img_h, y0 - self.y0))
        rx1 = max(rx0, min(img_w, x1 - self.x0))
        ry1 = max(ry0, min(img_h, y1 - self.y0))
        if rx1 <= rx0 or ry1 <= ry0:
            return np.empty((0, 0, 3), dtype=np.uint8)
        piece = self.img[ry0:ry1, rx0:rx1]
        piece = cv2.resize(piece, (tw, th),
                           interpolation=cv2.INTER_CUBIC if upscale * self.sx > 1 else cv2.INTER_AREA)
        if gray:
            piece = cv2.cvtColor(cv2.cvtColor(piece, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
        if pad:
            piece = cv2.copyMakeBorder(piece, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
        return piece

    def region(self, roi):
        """取这项单独保存的像素裁片，或继续用整块数据。"""
        return getattr(self, "regions", {}).get(tuple(roi), self)

    def gray(self, roi):
        """roi 这一块缩放成基准尺寸的灰度图（比外观用）。"""
        piece = self.crop(roi, 1, gray=False)
        if not piece.size:
            return np.empty((0, 0), dtype=np.uint8)
        return cv2.cvtColor(piece, cv2.COLOR_BGR2GRAY)

    def thumb(self):
        """缩小的灰度图，用来判断"和上一次存的比，内容变了没有"。
        算一次就留着：对局中每一帧都要拿上一次存的那一块来比（Hud.changed），img 建好以后不会再改。"""
        if self._thumb is None:
            if not self.img.size:
                self._thumb = np.empty((0, 0), dtype=np.uint8)
            else:
                g = cv2.cvtColor(self.img, cv2.COLOR_BGR2GRAY)
                self._thumb = cv2.resize(g, (max(1, g.shape[1] // 4), max(1, g.shape[0] // 4)),
                                         interpolation=cv2.INTER_AREA)
        return self._thumb


def load_hud_template(name, lang=None):
    """对局中的一张参照图（灰度），没有返回 None。lang：游戏语言，带文字的（"观战"标签）每种语言一张，见 game_lang.py。"""
    path = game_lang.template_path(f"hud/{name}.png", lang)
    if not path.is_file():
        return None
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)


def _best_match_outline(region_outline, template_outline):
    """在已计算轮廓的 region_outline 中匹配预计算模板轮廓：(相似度, x, y)。"""
    if (region_outline is None or template_outline is None
            or not region_outline.size or not template_outline.size
            or template_outline.shape[0] > region_outline.shape[0]
            or template_outline.shape[1] > region_outline.shape[1]):
        return -1.0, 0, 0
    result = match(region_outline, template_outline)  # 纯色的位置当作不像（见 screens.match）
    _, score, _, (x, y) = cv2.minMaxLoc(result)
    return float(score), x, y


def _best_match_region(region, template_outline):
    """对灰度 region 校验尺寸后计算轮廓并与预计算模板轮廓匹配：(相似度, x, y)。"""
    if (region is None or template_outline is None
            or not region.size or not template_outline.size
            or template_outline.shape[0] > region.shape[0]
            or template_outline.shape[1] > region.shape[1]):
        return -1.0, 0, 0
    return _best_match_outline(outline(region), template_outline)


def best_match(region, template):
    """参照图在 region 里最像的位置：(相似度, x, y)。纯色区域算不出相似度，当作不像。"""
    if (region is None or template is None
            or not region.size or not template.size
            or template.shape[0] > region.shape[0]
            or template.shape[1] > region.shape[1]):
        return -1.0, 0, 0
    return _best_match_outline(outline(region), outline(template))


def red_ratio(frame, box, base, anchor=None, pixel_roi=None):
    """box 里"红色"像素的占比（倒地时左下角自己那一行变红）。"""
    if pixel_roi is None:
        piece = cut(frame, box, base, anchor)
    else:
        x, y, w, h = pixel_roi
        piece = frame[y:y + h, x:x + w]
    px = piece.reshape(-1, 3).astype(np.int32)
    if not len(px):
        return 0.0
    b, g, r = px[:, 0], px[:, 1], px[:, 2]
    return float(np.mean((r > 150) & (r > g * 1.8) & (r > b * 1.8)))


def white_ratio(frame, box, base, anchor=None, pixel_roi=None):
    """box 里中性纯白像素占比 用于倒地白血条存活否决"""
    if pixel_roi is None:
        piece = cut(frame, box, base, anchor)
    else:
        img_h, img_w = frame.shape[:2]
        x, y, w, h = pixel_roi
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(img_w, x + w), min(img_h, y + h)
        if x1 <= x0 or y1 <= y0:
            return 0.0
        piece = frame[y0:y1, x0:x1]
    if piece.size == 0:
        return 0.0
    lo = piece.min(axis=2).astype(np.int32)
    hi = piece.max(axis=2).astype(np.int32)
    return float(np.mean((lo > 185) & (hi - lo < 40)))


def _knocked_health_roi(frame_shape, k, border_roi, name_roi):
    """按边框与名字自定义框线性推算血条像素框 无法可靠推算返回 False 跳过否决"""
    if border_roi is None and name_roi is None:
        return None
    if border_roi is None or name_roi is None:
        return False
    dx_base = k["name"][0] - k["border"][0]
    bh_base = k["border"][3]
    if name_roi[0] <= border_roi[0] or border_roi[3] <= 0 or dx_base <= 0 or bh_base <= 0:
        return False
    hb = k["health_bar"]
    sx = (name_roi[0] - border_roi[0]) / dx_base
    sy = border_roi[3] / bh_base
    x = round(border_roi[0] + (hb[0] - k["border"][0]) * sx)
    y = round(border_roi[1] + (hb[1] - k["border"][1]) * sy)
    w = max(1, round(hb[2] * sx))
    h = max(1, round(hb[3] * sy))
    img_h, img_w = frame_shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(img_w, x + w), min(img_h, y + h)
    if x1 <= x0 or y1 <= y0:
        return False
    return (x0, y0, x1 - x0, y1 - y0)


def clean_number(text, replace):
    for wrong, right in replace.items():
        text = text.replace(wrong, right)
    return text.replace(" ", "").replace(",", "")


class Hud:
    """engine：识别引擎（ocr.LazyEngine，读数时才用到）；legends：LegendDetector（不给就新建一个）；
    lang：游戏语言（见 game_lang.py；记录程序认出游戏语言后用 use_language 换）。"""

    def __init__(self, engine, legends=None, cfg=None, lang=None, field_rois=None):
        self.engine = engine
        self.legends = legends or LegendDetector()
        self.use_language(lang, cfg)
        self.field_rois = field_rois or {}
        self.match_mode = None

    def _roi(self, name, field_rois):
        return (self.field_rois if field_rois is None else field_rois).get(f"hud_{name}")

    def use_language(self, lang, cfg=None):
        """换成这种游戏语言的规则和参照图（cfg 不给就读 config/hud.json 叠上这种语言的不同之处）。"""
        self.lang = lang
        self.cfg = cfg or load_config(CONFIG_NAME, lang)
        self.base = self.cfg["base_resolution"]
        mates = self.cfg["teammates"]
        self.mate_templates = self.legends.scaled(mates["scale"])
        self.spectate_template = load_hud_template("spectate", lang)
        self._spectate_outline = None if self.spectate_template is None else outline(self.spectate_template)
        self.mode_badge_templates = {}
        for mode, spec in self.cfg.get("mode_badges", {}).items():
            template = load_hud_template(f"{mode}_badge", lang)
            if template is not None:
                self.mode_badge_templates[mode] = template_outlines(template, spec)
        self.knock_template = load_hud_template("knock", lang)  # 中间那一行的"击倒"（录像标事件用）；别的语言还没有
        self._knock_outline = None if self.knock_template is None else outline(self.knock_template)
        self.knock_assist_template = load_hud_template("knock_assist", lang)  # 它左边的"助攻"（助攻击倒）
        self._knock_assist_outline = None if self.knock_assist_template is None else outline(self.knock_assist_template)
        self.icon_template = load_hud_template("damage_icon", lang)
        self._icon_outline = None if self.icon_template is None else outline(self.icon_template)
        icons = self.cfg["top_right"]["kp_row"]["icons"]
        self.kp_templates = {name: load_hud_template(icons[name]["template"], lang) for name in KP_ROW}  # 每一项前面的图标
        self._kp_outlines = {name: None if tpl is None else outline(tpl) for name, tpl in self.kp_templates.items()}
        self.missing = [n for n, t in (("spectate", self.spectate_template), ("damage_icon", self.icon_template),
                                       *((icons[k]["template"], self.kp_templates[k]) for k in KP_ROW))
                        if t is None]  # 没有参照图的（认不出观战、读不出伤害等）

    # ---------- 只看外观、不用识别引擎 ----------

    def own_legend(self, frame, field_rois=None):
        """先排除观战，再认左下角自己的传奇（编号）；观战或认不出时返回 None。"""
        return self.player_view(frame, field_rois)[0]

    def player_view(self, frame, field_rois=None):
        """同一帧返回（自己的传奇编号，是否看到观战标签），分清观战和没认出头像。"""
        if self.spectating(frame, field_rois):
            return None, True
        return self.legends.identify(frame, pixel_roi=self._roi("own_legend", field_rois)), False

    def knocked(self, frame, field_rois=None):
        """自己倒地了没有（左下角自己那一行的边框和名字变红，且白血条纯白占比低于门槛）。只在认得出自己传奇的截图上问。"""
        k = self.cfg["knocked"]
        border_roi = self._roi("knocked_border", field_rois)
        name_roi = self._roi("knocked_name", field_rois)
        if not (red_ratio(frame, k["border"], self.base, k.get("anchor"), border_roi) >= k["border_red"]
                and red_ratio(frame, k["name"], self.base, k.get("anchor"), name_roi) >= k["name_red"]):
            return False
        if k.get("health_bar") is None or k.get("health_white") is None:
            return True
        hp_roi = _knocked_health_roi(frame.shape, k, border_roi, name_roi)
        if hp_roi is False:
            return True
        return white_ratio(frame, k["health_bar"], self.base, k.get("anchor"), hp_roi) < k["health_white"]

    def spectating(self, frame, field_rois=None):
        """是不是在观战（成盒以后）：顶部有"观战"标签。"""
        if self._spectate_outline is None:
            return False
        s = self.cfg["spectate"]
        gray = gray_crop(frame, s["roi"], self.base, s.get("anchor"), self._roi("spectate", field_rois))
        score, _, _ = _best_match_region(gray, self._spectate_outline)
        return score >= s["min_similarity"]

    def mode_badge(self, frame):
        """读取自己 HUD 右上角的模式徽章，多个模板类别都命中时留空。"""
        found = []
        for mode, templates in self.mode_badge_templates.items():
            spec = self.cfg["mode_badges"][mode]
            gray = gray_crop(frame, spec["roi"], self.base, spec["anchor"])
            region = outline(shrunk(gray, spec["shrink"]))
            if any(match(region, template).max() >= spec["min_similarity"] for template in templates):
                found.append(mode)
        return found[0] if len(found) == 1 else None

    def knock(self, frame):
        """画面中间那一行"击倒 名字 +150"（自己击倒了对手）："击倒"两个字在横带里的位置（基准 x），没有返回 None。
        这一行跟着名字长短左右挪，所以在一条横带里找（config/hud.json 的 knock）。只给录像标事件用，不进战绩。"""
        k = self.cfg.get("knock")
        if not k or self._knock_outline is None:
            return None
        score, x, _ = _best_match_region(gray_crop(frame, k["band"], self.base, k.get("anchor")), self._knock_outline)
        return x if score >= k["min_similarity"] else None

    def knock_assist(self, frame, x):
        """"击倒"（knock 给的位置 x）左边有没有"助攻，"：有 = 助攻击倒（队友击倒、自己有伤害："助攻，击倒 名字 +100"），
        没有 = 自己击倒的（"击倒 名字 +150"）。在"击倒"左边 assist.left 宽里找"助攻"两个字（config/hud.json 的 knock.assist）。
        没有参照图时当作不是。"""
        k = self.cfg.get("knock") or {}
        a = k.get("assist")
        if not a or self._knock_assist_outline is None:
            return False
        band = gray_crop(frame, k["band"], self.base, k.get("anchor"))
        score, _, _ = _best_match_region(band[:, max(0, x - a["left"]):x], self._knock_assist_outline)
        return score >= a["min_similarity"]

    def spectated_legend(self, frame):
        """观战时被观战的人用的传奇（编号），认不出返回 None。只在 spectating() 为真时问。"""
        return self.legends.identify(frame, self.cfg["spectate"]["player_box"])

    def mate_legend(self, frame, slot, field_rois=None):
        """单个队友槽位（0 或 1）的传奇（编号），认不出（或没有这个队友）为 None。"""
        m = self.cfg["teammates"]
        return self.legends.identify(frame, m["slots"][slot]["face"], self.mate_templates, m["min_similarity"],
                                     m["min_margin"], pixel_roi=self._roi(f"mate{slot + 1}_face", field_rois))

    def mate_legends(self, frame, field_rois=None):
        """两名队友的传奇（编号），每个位置一个，认不出（或没有这个队友）为 None。"""
        return [self.mate_legend(frame, slot, field_rois) for slot in range(len(self.cfg["teammates"]["slots"]))]

    def top_snip(self, frame, field_rois=None):
        top = self.cfg["top_right"]
        # 自定义局没有排位徽章。把平移量留在裁片里，延后读数时不依赖下一局的模式和校准框。
        if self.match_mode == modes.CUSTOM and "custom" in top:
            custom = top["custom"]
            snip = Snip(frame, custom["box"], self.base, top.get("anchor"), offset_x=custom["offset_x"])
            snip.custom = True
            return snip
        snip = Snip(frame, top["box"], self.base, top.get("anchor"), pixel_roi=self._roi("top_right", field_rois))
        for name, box in (("kp_row", top["kp_row"]["area"]), ("damage", top["damage"]["cell"]),
                          *((name, spec["roi"]) for name, spec in top["fields"].items())):
            roi = self._roi(name, field_rois)
            if roi is not None:
                left, y, w, h = roi
                if snip.map.box(box) != (left, y, left + w, y + h):
                    snip.regions[tuple(box)] = Snip(frame, box, self.base, top.get("anchor"), pixel_roi=roi)
        return snip

    def kp_snip(self, frame, field_rois=None):
        """右上角击杀 / 助攻 / 老板分那一行（kp_row 的 area）：录像找击杀用，这一行变了才存（比整块右上角小得多），
        一局结束后用 read_kills 读。"""
        top = self.cfg["top_right"]
        custom = top.get("custom") if self.match_mode == modes.CUSTOM else None
        return Snip(frame, top["kp_row"]["area"], self.base, top.get("anchor"),
                    pixel_roi=None if custom else self._roi("kp_row", field_rois),
                    offset_x=custom["offset_x"] if custom else 0)

    def kp_cells(self, snip):
        """击杀、助攻那两格：骷髅、握手图标右边的数字（基准大小的灰度图），{"kills": 图, "assists": 图}，图标不在的是 None。
        只比外观。这一行靠右排、跟着前面数字的宽度左右挪（2026-11-20 那局录像：骷髅图标在基准 x 1575 左右），所以先找图标。
        录像找击杀、助攻用：某一格变了才存这一行（match_recording._watch_kp）。"""
        top = self.cfg["top_right"]
        row = top["kp_row"]
        snip = snip.region(row["area"])
        icons = self._kp_icons(snip, row)
        y, h = row["digits"]
        area_right = row["area"][0] + row["area"][2]
        cells = {}
        for name in COUNTED:
            cell = None
            if name in icons:
                left = icons[name][1] + 1
                # 此处有意为之 仅按区域右界钳制 避免相邻图标抖动触发形状变化
                right = min(left + row["digit_width"], area_right)
                if right - left >= MIN_DIGIT_WIDTH:
                    piece = snip.gray([left, y, right - left, h])
                    if piece.size:
                        cell = piece
            cells[name] = cell
        return cells

    def kill_cell(self, snip):
        """击杀数那一格（kp_cells 的 kills）。"""
        return self.kp_cells(snip)["kills"]

    def read_kp(self, snip):
        """读一块（kp_snip 或 top_snip）里的击杀数、助攻数：{"kills": 数, "assists": 数}。这一行没显示（都是 0）时都是 0；
        显示着但读不出（或那一项的图标没找到）是 None。规则和 read_top 一样（先找每一项前面的图标）。
        要用识别引擎：一局结束后才调用。"""
        top = self.cfg["top_right"]
        icons = self._kp_icons(snip, top["kp_row"])
        if "kills" not in icons and "assists" not in icons:
            return {name: 0 for name in COUNTED}
        return {name: self._kp_number(snip, top, icons, name)[0] for name in COUNTED}

    def read_kills(self, snip):
        """击杀数（read_kp 的 kills）。"""
        return self.read_kp(snip)["kills"]

    def mate_name_snip(self, frame, slot, field_rois=None):
        mates = self.cfg["teammates"]
        return Snip(frame, mates["slots"][slot]["name"], self.base, mates.get("anchor"),
                    pixel_roi=self._roi(f"mate{slot + 1}_name", field_rois))

    def own_name_snip(self, frame, roi, anchor=None, field_rois=None):
        return Snip(frame, roi, self.base, anchor, pixel_roi=self._roi("own_name", field_rois))

    def changed(self, a, b):
        """两块右上角的内容是不是不一样（只存变了的，读的时候少读几张）。"""
        if a is None or b is None:
            return True
        if a.regions.keys() != b.regions.keys():
            return True
        limit = self.cfg["top_right"]["change"]
        pairs = [(a, b), *((piece, b.regions[key]) for key, piece in a.regions.items())]
        for before, after in pairs:
            ta, tb = before.thumb(), after.thumb()
            if ta.shape != tb.shape:
                return True
            if ta.size and float(np.mean(cv2.absdiff(ta, tb))) >= limit:
                return True
        return False

    # ---------- 用识别引擎读（一局结束时才调用） ----------

    def _texts(self, piece):
        if piece is None or not piece.size:
            return []
        result = self.engine(piece)
        return list(zip(result.txts or (), result.scores or ()))

    def _number(self, piece, pattern, bounds, top):
        """读一小块里的一个整数（格式和范围都对、置信度够高才算），读不到返回 (None, 置信度或 None)。"""
        return self._number_from_texts(self._texts(piece), pattern, bounds, top)

    @staticmethod
    def _number_from_texts(texts, pattern, bounds, top):
        best = (None, None)
        for text, score in texts:
            m = re.search(pattern, clean_number(text, top["replace"]))
            if not m:
                continue
            value = int(m[1])
            if score >= top["min_score"] and bounds[0] <= value <= bounds[1]:
                if best[1] is None or score > best[1]:
                    best = (value, score)
        return best

    def read_top(self, snip):
        """读一块右上角。返回 {项: 值}（没显示或读不出为 None）、{项: 置信度}，和"显示着"的项（集合）。
        置信度里的 ranked_rp 表示读到了带 RP 或排位点数标签的分数，可用来核对模式。
        显示着但读不出 ≠ 没显示：击杀、助攻、老板分那一行看骷髅或握手图标在不在；伤害看图标在不在。
        （2026-10-18 实战：那一行显示着，数字有时只读出一部分、有时一个都没读出来——都不能当成 0）
        老板分的图标不在、但这一行显示着：老板分留空（用户说过老板分不是每次都有，不知道没显示是不是 0）"""
        top = self.cfg["top_right"]
        values, scores = {}, {}
        for name, spec in top["fields"].items():  # 剩余小队数、RP（击杀那一行见下面）
            if name == "rp_delta" and snip.custom:
                values[name] = scores[name] = None
                continue
            piece = snip.region(spec["roi"]).crop(spec["roi"], top["upscale"], pad=top["pad"])
            texts = self._texts(piece)
            values[name], scores[name] = self._number_from_texts(texts, spec["pattern"], spec["range"], top)
            if spec.get("mode_pattern"):
                _, scores["ranked_rp"] = self._number_from_texts(texts, spec["mode_pattern"], spec["range"], top)
        values["damage"], scores["damage"], icon = self._damage(snip, top)
        icons = self._kp_icons(snip, top["kp_row"])
        row_shown = "kills" in icons or "assists" in icons
        for name in KP_ROW:
            values[name], scores[name] = self._kp_number(snip, top, icons, name) if row_shown else (None, None)
        shown = {k for k in values if values[k] is not None}
        if row_shown:
            shown |= set(KP_ROW)
        if icon:
            shown.add("damage")
        return values, scores, shown

    def _kp_icons(self, snip, row):
        """击杀 / 助攻 / 老板分那一行每个图标的左右边（基准坐标），{项: (左, 右)}，没找到的不在里面。
        三个图标从左到右排：后一个找到的位置不在前一个右边，算认错了。"""
        gray = snip.region(row["area"]).gray(row["area"])
        search_w = gray.shape[1] - MIN_DIGIT_WIDTH - 1
        if not gray.size or search_w <= 0 or not any(
            tpl is not None and tpl.shape[0] <= gray.shape[0] and tpl.shape[1] <= search_w
            for tpl in self._kp_outlines.values()
        ):
            return {}
        # 此处有意为之 仅在可容纳最小数字宽度的前缀区域匹配 避免贴右界假命中
        region_outline = outline(gray)[:, :search_w]
        found, last_right = {}, None
        for name in KP_ROW:
            tpl_outline = self._kp_outlines[name]
            score, x, _ = _best_match_outline(region_outline, tpl_outline)
            left = row["area"][0] + x
            if score < row["min_similarity"] or (last_right is not None and left < last_right):
                continue
            found[name] = (left, left + tpl_outline.shape[1])
            last_right = found[name][1]
        return found

    def _kp_number(self, snip, top, icons, name):
        """读图标右边的数字：最宽读 digit_width（两位数），也不越过下一个图标（前面还有斜线、底色的斜边，留 gap_before_next）。
        这一项的图标没找到：(None, None)。"""
        row = top["kp_row"]
        if name not in icons:
            return None, None
        left = icons[name][1] + 1
        right = min(left + row["digit_width"], row["area"][0] + row["area"][2])
        later = [icons[k][0] for k in KP_ROW[KP_ROW.index(name) + 1:] if k in icons]
        if later:
            right = min(right, later[0] - row["gap_before_next"])
        y, h = row["digits"]
        if right - left < MIN_DIGIT_WIDTH:
            return None, None
        piece = snip.region(row["area"]).crop([left, y, right - left, h], top["upscale"], pad=top["pad"])
        return self._number(piece, r"^(\d{1,3})$", row["range"], top)

    def _damage(self, snip, top):
        """伤害：先找到前面的图标，只读图标右边的数字。返回 (值, 置信度, 图标在不在)。
        找不到图标 = 这一格没显示（还没造成伤害）。"""
        if self._icon_outline is None:
            return None, None, False
        d = top["damage"]
        cell = d["cell"]
        snip = snip.region(cell)
        score, x, _ = _best_match_region(snip.gray(cell), self._icon_outline)
        if score < d["min_similarity"]:
            return None, None, False
        left = cell[0] + x + d["template_box"][2] + 1
        right = cell[0] + cell[2]
        if right - left < MIN_DIGIT_WIDTH:
            return None, None, True
        piece = snip.crop([left, cell[1], right - left, cell[3]], top["upscale"], pad=top["pad"])
        return (*self._number(piece, r"^(\d{1,5})$", d["range"], top), True)

    def read_name(self, snip, left_range=None):
        return read_name(self.engine, snip, left_range)


def read_name(engine, snip, left_range=None, min_score=0.9, length=(2, 32)):
    """读一块里的玩家名（左对齐：从最左边那段文字读起，见 player_name.pick_name）。
    left_range：最左边那段文字的左边（基准坐标）要落在这个范围里，否则不算（比如被裁掉一半的别的文字）。读不到返回 None。"""
    piece = snip.crop(snip.box, 2)
    if not piece.size:
        return None
    result = engine(piece)
    if not result.txts:
        return None
    found = pick_name(result.boxes, result.txts, result.scores, min_score)
    if found is None or not length[0] <= len(name_key(found[0])) <= length[1]:
        return None
    # 此处有意为之 自定义 pixel_roi 已限定文字边界 不再套用默认基准框 left_range 过滤
    if left_range is not None and not getattr(snip, "custom_roi", False):
        left = min(float(b[:, 0].min()) for b in result.boxes) / 2 + snip.box[0]
        if not left_range[0] <= left <= left_range[1]:
            return None
    return found[0]


def template_specs(cfg):
    """每张参照图的名字 → (配置里带 template_box 的那一节, anchor)。"""
    top = cfg["top_right"]
    specs = {"spectate": (cfg["spectate"], cfg["spectate"].get("anchor")),
             "damage_icon": (top["damage"], top.get("anchor"))}
    for mode, badge in cfg.get("mode_badges", {}).items():
        specs[f"{mode}_badge"] = (badge, badge.get("anchor"))
    for icon in top["kp_row"]["icons"].values():
        specs[icon["template"]] = (icon, top.get("anchor"))
    return specs


def save_template(name, image_path, cfg):
    """按配置里的 template_box 从截图上截出参照图，存到 config/templates/hud/<name>.png
    （别的游戏语言存 config/templates/<语言>/hud/，见 game_lang.py）。"""
    spec, anchor = template_specs(cfg)[name]
    gray = gray_crop(load_image(image_path), spec["template_box"], cfg["base_resolution"], anchor)
    path = game_lang.own_template_path(f"hud/{name}.png", cfg.get("language"))
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imencode(".png", gray)[1].tofile(path)
    return path


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="读对局中截图的左下角和右上角；或者生成参照图")
    parser.add_argument("images", type=Path, nargs="+", help="截图")
    parser.add_argument("--lang", choices=game_lang.languages(), default=game_lang.DEFAULT,
                        help="游戏语言（默认简体中文 zh-CN）")
    parser.add_argument("--save-template", choices=tuple(template_specs(load_config(CONFIG_NAME))),
                        help="从这张截图生成参照图")
    args = parser.parse_args()
    cfg = load_config(CONFIG_NAME, args.lang)

    if args.save_template:
        print(f"已生成参照图：{save_template(args.save_template, args.images[0], cfg)}")
        return

    from ocr import SMALL_CROP_PARAMS, create_engine
    hud = Hud(create_engine(SMALL_CROP_PARAMS), cfg=cfg, lang=args.lang)
    names = load_config("player_name.json", args.lang)
    for path in args.images:
        img = load_image(path)
        own = hud.own_legend(img)
        if own is None:
            print(f"{path.name}：认不出自己的传奇（不是自己的界面）{'，正在观战' if hud.spectating(img) else ''}")
            continue
        values, _, _ = hud.read_top(hud.top_snip(img))
        mates = hud.mate_legends(img)
        mate_text = []
        for i, key in enumerate(mates):
            name = hud.read_name(hud.mate_name_snip(img, i), cfg["teammates"]["name_left"])
            mate_text.append(f"{name or '名字没读到'}（{hud.legends.name(key) if key else '传奇认不出'}）")
        place = names["places"]["hud"]
        own_name = hud.read_name(hud.own_name_snip(img, place["roi"], place.get("anchor")))
        top = "，".join(f"{TOP_LABELS[k]} {'-' if values[k] is None else values[k]}" for k in TOP_FIELDS)
        print(f"{path.name}：自己 {own_name or '名字没读到'}（{hud.legends.name(own)}）"
              f"{'，倒地' if hud.knocked(img) else ''}；队友 {'、'.join(mate_text)}；右上角 {top}")


if __name__ == "__main__":
    main()
