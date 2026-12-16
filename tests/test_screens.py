"""判断画面（screens.py）：每个画面的检查区域在几种分辨率下都对得上；半分辨率开关（默认关）的开关和几何关系。

不看截图（截图只在开发者电脑上）：把一个画面自己的参照图按同样的比例贴到一张空白截图该去的位置上，
外观检查就一定能过，再用一个假的识别引擎假装读到了关键字，看 detect() 认不认得出这个画面。
半分辨率只是把比对的像素减半（见 screens.set_half_resolution），结论必须和全分辨率一样。

真录像逐帧比对两个模式的结论见 tools/halfres_check.py。

运行：python tests/test_screens.py
"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent  # 项目文件夹
sys.path.insert(0, str(ROOT / "code"))  # 直接 python tests/test_screens.py 跑时也能 import 程序代码

import layout
import screens
from ocr import load_config
from screens import ScreenDetector, gray_crop, halve, load_template


class FakeEngine:
    """假的识别引擎：不管给它哪一块，都说读到了全部关键字（外观检查已经把它挡在外面了）。"""

    def __init__(self, text):
        self.text = text

    def __call__(self, piece):
        return SimpleNamespace(txts=(self.text,), scores=(1.0,))


def keywords_text(cfg):
    """所有画面的关键字拼成一句：假引擎看到哪一块都说这些都读到了。"""
    return "".join(k.split("|")[0] for spec in cfg["screens"].values() for k in spec["keywords"])


def blank_frame(size=(2560, 1440)):
    return np.zeros((size[1], size[0], 3), dtype=np.uint8)


def frame_with(frame_size, base, box, gray):
    """在一张空白截图上，按基准坐标 box 把 gray 贴上去（灰度图贴进彩色的截图里）。"""
    frame = blank_frame(frame_size)
    x0, y0, x1, y1 = layout.Mapping(frame.shape, base).box(box)
    piece = cv2.cvtColor(cv2.resize(gray, (max(1, x1 - x0), max(1, y1 - y0)), interpolation=cv2.INTER_AREA),
                         cv2.COLOR_GRAY2BGR)
    frame[y0:y0 + piece.shape[0], x0:x0 + piece.shape[1]] = piece
    return frame


def check_sizes(out):
    """每个画面的检查区域：半分辨率正好是全分辨率的一半（宽高都是），参照图也跟着缩一半。"""
    cfg = load_config("screens.json")
    img = blank_frame()
    rows = []
    for name, spec in cfg["screens"].items():
        full = gray_crop(img, spec["roi"], cfg["base_resolution"], spec.get("anchor"), factor=1)
        half = gray_crop(img, spec["roi"], cfg["base_resolution"], spec.get("anchor"), factor=2)
        rows.append((name, full.shape, half.shape,
                     abs(half.shape[1] - round(full.shape[1] / 2)) <= 1
                     and abs(half.shape[0] - round(full.shape[0] / 2)) <= 1))
    bad = [r[0] for r in rows if not r[3]]
    out[f"每个画面的检查区域：半分辨率刚好是全分辨率的一半（{len(rows)} 个画面都不差）"] = not bad
    template = load_template("summary")
    out["参照图也缩一半：宽高各减半（INTER_AREA，取整不差 1 像素）"] = \
        halve(template).shape[:2] == (round(template.shape[0] / 2), round(template.shape[1] / 2))


def check_detect(out):
    """贴好参照图的截图，全分辨率和半分辨率都认得出这个画面。"""
    cfg = load_config("screens.json")
    engine = FakeEngine(keywords_text(cfg))
    full, half = ScreenDetector(engine, cfg), ScreenDetector(engine, cfg)
    half.factor = 2
    seen, expected = [], []
    for name, spec in cfg["screens"].items():
        template = load_template(name)
        if template is None:  # 这种画面没有参照图：外观检查一定过，这个测验对它没意义
            continue
        frame = frame_with((2560, 1440), cfg["base_resolution"], spec["template_box"], template)
        seen.append((full.detect(frame), half.detect(frame)))
        expected.append(screens.screen_of(cfg, name))
    wrong = [(want, got) for want, got in zip(expected, seen) if got != (want, want)]
    out[f"贴了参照图的截图：全分辨率和半分辨率都认得出是哪个画面（{len(expected)} 个画面，"
        f"对不上的：{wrong or '无'}）"] = not wrong


def check_switch(out):
    """开关：默认关；设成 True 才走半分辨率；环境变量 EVO_HALF_RES 只有在没手动设过时才算。"""
    key = screens.ENV_HALF_RES
    before = os.environ.get(key)
    try:
        os.environ.pop(key, None)
        screens._half = None
        out["默认是关的（不设环境变量、不调开关时不走半分辨率）"] = screens.half_resolution() is False
        os.environ[key] = "1"
        screens._half = None
        out["环境变量 EVO_HALF_RES=1 时打开"] = screens.half_resolution() is True
        for value in ("0", "false", "no", "", "随便什么"):
            os.environ[key] = value
            screens._half = None
            if screens.half_resolution():
                out[f"环境变量 EVO_HALF_RES={value!r} 不算打开"] = False
                break
        else:
            out["环境变量只认 1 / true / on / yes，别的都当作关"] = True
        os.environ[key] = "1"
        screens.set_half_resolution(False)
        out["手动设成 False 以后，环境变量就不算数了（设关就是逐字节和以前一样）"] = screens.half_resolution() is False
        screens.set_half_resolution(True)
        out["手动设成 True 以后走半分辨率"] = screens.half_resolution() is True
        detector = ScreenDetector(FakeEngine(""), load_config("screens.json"))
        out["检测器默认跟着模块开关（设了 True 就是 2、设了 False 就是 1）"] = \
            (screens.set_half_resolution(True), detector.factor)[1] == 2 and \
            (screens.set_half_resolution(False), detector.factor)[1] == 1
    finally:
        if before is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = before
        screens.set_half_resolution(False)
        screens._half = None


def check_halfres_tool(out):
    """半分辨率验证脚本的差异打分支持 GameScreens 且按全半两套倍率计算"""
    tools_dir = str(Path(__file__).resolve().parent.parent / "tools")
    added = tools_dir not in sys.path
    if added:
        sys.path.insert(0, tools_dir)
    try:
        import halfres_check
        engine = FakeEngine("")
        full, half = screens.GameScreens(engine, langs=["zh-CN"]), screens.GameScreens(engine, langs=["zh-CN"])
        screens.set_half_resolution(False)
        frame = np.full((1440, 2560, 3), 24, np.uint8)
        full_scores, half_scores = halfres_check.mismatch_scores(full, half, frame)
        out["halfres_check 差异打分：GameScreens 不报 AttributeError 且按全半倍率计算后恢复开关"] = (
            bool(full_scores) and set(full_scores) == set(half_scores)
            and bool(half.detectors[half.lang].small_templates)
            and not full.detectors[full.lang].small_templates
            and full.detectors[full.lang]._half is None and half.detectors[half.lang]._half is None)
    finally:
        if added and tools_dir in sys.path:
            sys.path.remove(tools_dir)
        screens.set_half_resolution(False)
        screens._half = None


def main():
    sys.stdout.reconfigure(encoding="utf-8")  # 直接 python tests/test_screens.py 跑时，控制台不是 UTF-8 也能打对勾
    print("判断画面（screens.py）：检查区域的缩放、半分辨率开关、两种模式的结论")
    layout.set_game_aspect(None)
    layout.set_bars(None)
    out = {}
    check_sizes(out)
    check_detect(out)
    check_switch(out)
    check_halfres_tool(out)
    for name, ok in out.items():
        print(f"  {'✅' if ok else '❌'} {name}")
    return all(out.values())


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
