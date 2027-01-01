"""文字识别（OCR）的公用部分：创建识别引擎、读配置和截图、裁出小块、读一块里的文字。

总结页（summary_page.py）、经验值页（xp_page.py）、开局画面（match_start.py）的识别都用这里。
只裁出配置文件里指定的小块去识别，不识别整张图，所以更快、更省内存。
全程不联网：直接指定安装包里自带的模型文件，RapidOCR 的下载代码不会被执行。
"""

import gc
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import rapidocr
from rapidocr import RapidOCR

import game_lang
from evo_log import EVO_LOGI, EVO_LOGW, EVO_LOGW_60s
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
@dataclass(frozen=True)
class _EmptyResult:
    txts: tuple = ()
    scores: tuple = ()
    boxes: object = None


_EMPTY_RESULT = _EmptyResult()


class LazyEngine:
    """用到时才创建识别引擎，闲置一段时间后释放（release_if_idle），把模型占的内存还给系统。
    打游戏的大部分时间用不到识别（screens.py 的外观检查就排除了），不必一直占着约 40 MB。
    用法和 create_engine() 返回的引擎一样：engine(图片)。
    clock：取当前时间的函数（秒），测试时可以换成假时钟；warn_if：返回真值时对意外加载打告警。"""

    def __init__(self, params=None, idle_seconds=120, clock=time.monotonic, warn_if=None):
        self.params, self.idle_seconds, self.clock = params, idle_seconds, clock
        self.warn_if = warn_if
        self._engine, self._last_used = None, 0.0
        self.first_load_ms = None  # 首次加载耗时毫秒数 供后续热降频退化比对
        self.loads = self.releases = self.calls = 0  # 加载释放识别次数统计
        self.busy = 0.0  # 识别一共用了几秒（真实时间，统计用，笔记本上可能比台式机慢 10 倍以上）

    @property
    def loaded(self):
        return self._engine is not None

    def __call__(self, img, **kwargs):
        if self._engine is None:
            start = time.perf_counter()
            try:
                self._engine = create_engine(self.params)
            except Exception as e:  # noqa: BLE001 加载失败不让采集主循环退出，返回空结果并节流记日志
                self._engine = None
                EVO_LOGW_60s("ocr", f"⚠ 加载识别模型出错（{type(e).__name__}: {e}），跳过本次识别")
                return _EMPTY_RESULT
            self.loads += 1
            ms = (time.perf_counter() - start) * 1000
            if self.first_load_ms is None:
                self.first_load_ms = ms
            unexpected = bool(self.warn_if and self.warn_if())
            degraded = (self.loads > 1 and self.first_load_ms > 0
                        and ms >= DEGRADED_LOAD_MIN_MS and ms >= self.first_load_ms * DEGRADED_LOAD_RATIO)
            # 此处有意为之 常规重加载由 5 分钟占用增量随车带出 仅首载与慢载和退化及对局中误载单独记日志
            if unexpected:
                EVO_LOGW("ocr", f"⚠ 对局中意外加载识别模型（用时 {ms:.0f} 毫秒）")
            elif self.loads == 1 or ms >= SLOW_LOAD_MS or degraded:
                extra = f"，较首次 {self.first_load_ms:.0f} 毫秒变慢" if degraded else ""
                EVO_LOGI("ocr", f"加载识别模型（用时 {ms:.0f} 毫秒{extra}）")
        self.calls += 1
        self._last_used = self.clock()
        start = time.perf_counter()
        try:
            return self._engine(img, **kwargs)
        except Exception as e:  # noqa: BLE001 退化小块直接返回空结果，其他异常重建引擎重试一次
            if type(e).__name__ == "ResizeImgError":
                return _EMPTY_RESULT
            self._engine = None
            EVO_LOGW_60s("ocr", f"⚠ 识别引擎出错（{type(e).__name__}: {e}），重建模型重试一次")
            try:
                self._engine = create_engine(self.params)
                self.loads += 1
                return self._engine(img, **kwargs)
            except Exception as e2:  # noqa: BLE001
                if type(e2).__name__ == "ResizeImgError":
                    return _EMPTY_RESULT
                self._engine = None
                EVO_LOGW_60s("ocr", f"⚠ 识别引擎重建重试仍失败（{type(e2).__name__}: {e2}），跳过本次识别")
                return _EMPTY_RESULT
        finally:
            self.busy += time.perf_counter() - start

    def release_if_idle(self):
        """闲置超过 idle_seconds 秒就释放模型。"""
        if self._engine is not None and self.clock() - self._last_used > self.idle_seconds:
            self._engine = None
            gc.collect()
            self.releases += 1
            if self.releases == 1:
                EVO_LOGI("ocr", f"识别模型闲置了 {self.idle_seconds} 秒，已释放")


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


_HDR_BLACK_MIN = 40  # 未映射 HDR 抬升暗底在 45 到 60 间 避开常规 32 暗底 SDR 帧误拉伸
_HDR_WHITE_MAX = 200
_HDR_HIGH_MIN = 110  # 仅对含中灰或高亮文字的未映射 HDR 帧触发 过滤低对比度暗灰帧
_HDR_HIGH_MAX = 210
_HDR_MIN_SPAN = 20
_HDR_MAX_SPAN = 165
_HDR_DEFAULT_WHITE = 179
_HDR_S_BLEND = 0.55
_HDR_GAMMA = 0.82


@lru_cache(maxsize=64)
def _hdr_lut(black, white):
    x = np.arange(256, dtype=np.float32)
    t = np.clip((x - black) / max(1.0, float(white - black)), 0.0, 1.0)
    # 此处有意为之 用温和 S 曲线压住 85 到 115 中灰背景和橙边低通道 同时抬升蓝金红字与纯白
    smooth = 3.0 * t * t - 2.0 * t * t * t
    curved = ((1.0 - _HDR_S_BLEND) * t + _HDR_S_BLEND * smooth) ** _HDR_GAMMA
    return np.clip(np.round(curved * 255.0), 0, 255).astype(np.uint8)


def normalize_hdr_frame(frame):
    """按需检测未色调映射的 HDR 发灰帧并执行非线性 LUT 归一化，正常 SDR 帧零拷贝原样返回。"""
    if not isinstance(frame, np.ndarray) or not frame.size or frame.ndim != 3 or frame.dtype != np.uint8:
        return frame
    height, width = frame.shape[:2]
    step = max(1, min(height, width) // 48)
    sample = np.ascontiguousarray(frame[::step, ::step])
    # 此处有意为之 先裁掉超宽屏或异形比例的纯黑黑边 避免黑边把 p5 拉到 0 导致跳过 HDR 归一化
    active = (sample[:, :, 0] | sample[:, :, 1] | sample[:, :, 2]) != 0
    rows = np.flatnonzero(active.sum(axis=1) > active.shape[1] // 4)
    cols = np.flatnonzero(active.sum(axis=0) > active.shape[0] // 4)
    if not rows.size or not cols.size:
        return frame
    sample = sample[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
    counts = np.bincount(sample.ravel(), minlength=256)
    total = int(counts.sum())
    if not total:
        return frame
    cdf = np.cumsum(counts)
    # 此处有意为之 用 p5 判抬升暗底避开左侧暗角极暗像素 用 p99_9 替代绝对最大值避免光标亮点一票否决
    p5 = int(np.searchsorted(cdf, total * 0.05))
    p99_5 = int(np.searchsorted(cdf, total * 0.995))
    p99_9 = int(np.searchsorted(cdf, total * 0.999))
    if (p5 < _HDR_BLACK_MIN or p99_5 > _HDR_WHITE_MAX
            or p99_9 < _HDR_HIGH_MIN or p99_9 > _HDR_HIGH_MAX
            or p99_9 - p5 < _HDR_MIN_SPAN or p99_5 - p5 > _HDR_MAX_SPAN):
        return frame
    # 此处有意为之 稀疏界面帧 p99_5 偏低时按高位分位与实测白点下限兜底 避免过度拉伸中灰
    white = p99_5 if p99_5 >= 160 else max(p99_9, _HDR_DEFAULT_WHITE)
    return cv2.LUT(frame, _hdr_lut(p5, white))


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
