"""文字识别（OCR）的公用部分：创建识别引擎、读配置和截图、裁出小块、读一块里的文字。

总结页（summary_page.py）、经验值页（xp_page.py）、开局画面（match_start.py）的识别都用这里。
只裁出配置文件里指定的小块去识别，不识别整张图，所以更快、更省内存。
全程不联网：直接指定安装包里自带的模型文件，RapidOCR 的下载代码不会被执行。
"""

import gc
import time
from pathlib import Path

import cv2
import numpy as np
import rapidocr
from rapidocr import RapidOCR

import game_lang
from layout import cut

MODEL_DIR = Path(rapidocr.__file__).parent / "models"

# 小块只有一两百像素宽：长边超过 960 才缩小，否则保持原样
# （默认规则是"短边小于 736 就放大到 736"，会把小块放大十几倍，又慢又占内存）
SMALL_CROP_PARAMS = {
    "Det.limit_type": "max",
    "Det.limit_side_len": 960,
    # 小块里没有字时，RapidOCR 会打印一条警告；实战采集时每秒都会刷屏，所以只显示错误
    "Global.log_level": "error",
}


def create_engine(extra_params=None):
    """创建 OCR 引擎。extra_params 可以追加或覆盖设置，例如识别小块时用 SMALL_CROP_PARAMS。"""
    params = {
        # 直接指定自带模型，不走"找不到就下载"的逻辑
        "Det.model_path": str(MODEL_DIR / "PP-OCRv6_det_small.onnx"),
        "Rec.model_path": str(MODEL_DIR / "PP-OCRv6_rec_small.onnx"),
        "Cls.model_path": str(MODEL_DIR / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
        # 游戏里的字不会倒过来，关掉方向判断，省时间和内存
        "Global.use_cls": False,
        "Global.log_level": "warning",
        # 只用 1 个 CPU 线程，尽量不和游戏抢资源
        "EngineConfig.onnxruntime.intra_op_num_threads": 1,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    }
    params.update(extra_params or {})
    return RapidOCR(params=params)


SLOW_LOAD_MS = 1000  # 毫秒 首次以外加载超过此阈值必记日志
DEGRADED_LOAD_RATIO = 2.5  # 相对首载耗时的明显退化倍率
DEGRADED_LOAD_MIN_MS = 600  # 毫秒 触发退化提示的最低耗时下限


class LazyEngine:
    """用到时才创建识别引擎，闲置一段时间后释放（release_if_idle），把模型占的内存还给系统。
    打游戏的大部分时间用不到识别（screens.py 的外观检查就排除了），不必一直占着约 40 MB。
    用法和 create_engine() 返回的引擎一样：engine(图片)。
    clock：取当前时间的函数（秒），测试时可以换成假时钟；warn_if：返回真值时对意外加载打告警。"""

    def __init__(self, params=None, idle_seconds=120, clock=time.monotonic, log=None, warn_if=None):
        self.params, self.idle_seconds, self.clock = params, idle_seconds, clock
        self.log = log or (lambda message: None)
        self.warn_if = warn_if
        self._engine, self._last_used = None, 0.0
        self.first_load_ms = None  # 首次加载耗时毫秒数 供后续热降频退化比对
        self.loads = self.releases = self.calls = 0  # 加载释放识别次数统计
        self.busy = 0.0  # 识别一共用了几秒（真实时间，统计用：笔记本上可能比台式机慢 10 倍以上）

    @property
    def loaded(self):
        return self._engine is not None

    def __call__(self, img, **kwargs):
        if self._engine is None:
            start = time.perf_counter()
            self._engine = create_engine(self.params)
            self.loads += 1
            ms = (time.perf_counter() - start) * 1000
            if self.first_load_ms is None:
                self.first_load_ms = ms
            unexpected = bool(self.warn_if and self.warn_if())
            degraded = (self.loads > 1 and self.first_load_ms > 0
                        and ms >= DEGRADED_LOAD_MIN_MS and ms >= self.first_load_ms * DEGRADED_LOAD_RATIO)
            # 此处有意为之 常规重加载由 5 分钟占用增量随车带出 仅首载与慢载和退化及对局中误载单独记日志
            if unexpected:
                self.log(f"⚠ 对局中意外加载识别模型（用时 {ms:.0f} 毫秒）")
            elif self.loads == 1 or ms >= SLOW_LOAD_MS or degraded:
                extra = f"，较首次 {self.first_load_ms:.0f} 毫秒变慢" if degraded else ""
                self.log(f"加载识别模型（用时 {ms:.0f} 毫秒{extra}）")
        self.calls += 1
        self._last_used = self.clock()
        start = time.perf_counter()
        try:
            return self._engine(img, **kwargs)
        finally:
            self.busy += time.perf_counter() - start

    def release_if_idle(self):
        """闲置超过 idle_seconds 秒就释放模型。"""
        if self._engine is not None and self.clock() - self._last_used > self.idle_seconds:
            self._engine = None
            gc.collect()
            self.releases += 1
            if self.releases == 1:
                self.log(f"识别模型闲置了 {self.idle_seconds} 秒，已释放")


def load_config(name, lang=None):
    """读 config/ 里的一个识别规则文件，如 load_config("summary.json")。
    lang：游戏语言（如 "en"），叠上这种语言和简体不一样的地方（见 game_lang.py）；None 是简体。"""
    return game_lang.load(name, lang)


def load_image(path):
    """读图片，返回 BGR 格式。用 imdecode 而不是 imread，这样路径里有中文也能读。"""
    img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"读不了这张图片: {path}")
    return img


def crop(img, roi, cfg, anchor=None, pixel_roi=None):
    """按基准分辨率下的坐标裁出一块并放大。截图分辨率、宽高比不同时怎么换算坐标见 layout.py；
    anchor：这块界面贴哪条边（没给就用 cfg 里的 "anchor"）。pixel_roi：直接使用校准后的截图像素区域。"""
    base, upscale = cfg["base_resolution"], cfg["upscale"]
    if pixel_roi is not None:
        from ui_calibration.validator import crop_pixel_roi

        _, _, rw, rh = roi
        return crop_pixel_roi(img, pixel_roi, (rw * upscale, rh * upscale), grayscale=cfg.get("grayscale"))
    piece = cut(img, roi, base, cfg.get("anchor") if anchor is None else anchor)
    _, _, rw, rh = roi
    # 统一放大到"基准尺寸 × upscale"，不同分辨率的截图得到同样大小的小块
    target = (rw * upscale, rh * upscale)
    if piece.shape[:2] != (target[1], target[0]):
        piece = cv2.resize(piece, target, interpolation=cv2.INTER_CUBIC)
    if cfg.get("grayscale"):
        # 转灰度：实验发现彩色（橙色）数字容易把斜杠读成 1，灰度下读得更准
        piece = cv2.cvtColor(cv2.cvtColor(piece, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    return piece


def read_lines(engine, img, roi, cfg, anchor=None, pixel_roi=None):
    """识别截图里的一小块，返回读到的每一行 [(文字, 置信度), ...]；没读到返回空列表。"""
    result = engine(crop(img, roi, cfg, anchor, pixel_roi=pixel_roi))
    return list(zip(result.txts or (), result.scores or ()))
