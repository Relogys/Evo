"""Windows HDR 显示状态检测与 8-bit 发灰画面非线性色调映射。

当显示器开启 Windows HDR 时，dxcam / mss / WGC(B8G8R8A8) 采集到的未映射 8-bit 画面可能整体发灰
（黑位约 45~60、纯白封顶约 179、蓝字 V≈84）。本模块在非 Windows 或 API 失败时安全降级为 False，
并结合帧级黑位抬升与白点封顶直方图门控按需执行预计算 256 级非线性 LUT，避免对已映射画面二次过曝。
"""

import ctypes
import sys
import time
from ctypes import Structure, byref, c_int32, c_ubyte, c_uint32

import numpy as np

QDC_ONLY_ACTIVE_PATHS = 0x00000002
DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9
ADVANCED_COLOR_ENABLED_MASK = 0x00000002

DEFAULT_BLACK_POINT = 48.0
DEFAULT_WHITE_POINT = 179.0
DEFAULT_GAMMA = 0.42
DEFAULT_CHECK_SECONDS = 5.0

# 帧级发灰门控阈值 黑位落入 35~75 且白点封顶在 145~205 才判定为未映射 HDR
_BLACK_FLOOR_MIN = 35
_BLACK_FLOOR_MAX = 75
_WHITE_CAP_MIN = 145
_WHITE_CAP_MAX = 205
_WHITE_P999_MAX = 200
_MIN_DYNAMIC_RANGE = 80


class _LUID(Structure):
    _fields_ = [("LowPart", c_uint32), ("HighPart", c_int32)]


class _RATIONAL(Structure):
    _fields_ = [("Numerator", c_uint32), ("Denominator", c_uint32)]


class _PATH_SOURCE_INFO(Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", c_uint32),
        ("modeInfoIdx", c_uint32),
        ("statusFlags", c_uint32),
    ]


class _PATH_TARGET_INFO(Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", c_uint32),
        ("modeInfoIdx", c_uint32),
        ("outputTechnology", c_uint32),
        ("rotation", c_uint32),
        ("scaling", c_uint32),
        ("refreshRate", _RATIONAL),
        ("scanLineOrdering", c_uint32),
        ("targetAvailable", c_int32),
        ("statusFlags", c_uint32),
    ]


class _DISPLAYCONFIG_PATH_INFO(Structure):
    _fields_ = [
        ("sourceInfo", _PATH_SOURCE_INFO),
        ("targetInfo", _PATH_TARGET_INFO),
        ("flags", c_uint32),
    ]


class _DISPLAYCONFIG_MODE_INFO(Structure):
    # DISPLAYCONFIG_MODE_INFO 在 Win32 ABI 中固定 64 字节 仅用于 QueryDisplayConfig 输出缓冲
    _fields_ = [("raw", c_ubyte * 64)]


class _DISPLAYCONFIG_DEVICE_INFO_HEADER(Structure):
    _fields_ = [
        ("type", c_uint32),
        ("size", c_uint32),
        ("adapterId", _LUID),
        ("id", c_uint32),
    ]


class _DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO(Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("value", c_uint32),
        ("colorEncoding", c_uint32),
        ("bitsPerColorChannel", c_uint32),
    ]


def build_hdr_lut(black_point=DEFAULT_BLACK_POINT, white_point=DEFAULT_WHITE_POINT, gamma=DEFAULT_GAMMA):
    """预计算 256 级非线性 HDR->SDR 查找表：扣除黑位抬升、拉伸白点并用 gamma<1 提亮中灰与彩色字。"""
    span = max(1.0, float(white_point) - float(black_point))
    values = np.arange(256, dtype=np.float32)
    norm = np.clip((values - float(black_point)) / span, 0.0, 1.0)
    return np.rint(np.power(norm, float(gamma)) * 255.0).clip(0, 255).astype(np.uint8)


DEFAULT_HDR_LUT = build_hdr_lut()


def is_windows_hdr_enabled():
    """查询 Windows 当前是否有活动显示器开启 HDR（高级色彩）。非 Windows 或查询失败返回 False。"""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.WinDLL("user32")
        num_paths = c_uint32(0)
        num_modes = c_uint32(0)
        if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, byref(num_paths), byref(num_modes)) != 0:
            return False
        if num_paths.value == 0:
            return False
        paths = (_DISPLAYCONFIG_PATH_INFO * num_paths.value)()
        modes = (_DISPLAYCONFIG_MODE_INFO * max(1, num_modes.value))()
        if user32.QueryDisplayConfig(
            QDC_ONLY_ACTIVE_PATHS,
            byref(num_paths),
            paths,
            byref(num_modes),
            modes,
            None,
        ) != 0:
            return False
        for idx in range(num_paths.value):
            target = paths[idx].targetInfo
            info = _DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO()
            info.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO
            info.header.size = ctypes.sizeof(info)
            info.header.adapterId = target.adapterId
            info.header.id = target.id
            if user32.DisplayConfigGetDeviceInfo(byref(info)) == 0:
                if info.value & ADVANCED_COLOR_ENABLED_MASK:
                    return True
        return False
    except (OSError, AttributeError, ValueError):
        return False


def _frame_luma_stats(frame):
    """抽样统计 BGR 帧的 5% 黑位、99.9% 高光与最大值。无效帧返回 None。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3 or frame.size == 0:
        return None
    h, w = frame.shape[:2]
    step = 8 if min(h, w) >= 256 else 1
    sample = frame[::step, ::step, :3]
    hist = np.bincount(sample.ravel(), minlength=256)
    total = int(hist.sum())
    if total == 0:
        return None
    cdf = np.cumsum(hist)
    p05 = int(np.searchsorted(cdf, total * 0.05))
    p999 = int(np.searchsorted(cdf, total * 0.999))
    max_val = int(np.flatnonzero(hist)[-1])
    return p05, p999, max_val


def is_washed_out_hdr_frame(frame):
    """判断 8-bit BGR 帧是否呈未映射 HDR 发灰特征（黑位抬升且白点封顶），排除正常 SDR 与全黑/纯灰帧。"""
    stats = _frame_luma_stats(frame)
    if stats is None:
        return False
    p05, p999, max_val = stats
    return (
        _BLACK_FLOOR_MIN <= p05 <= _BLACK_FLOOR_MAX
        and _WHITE_CAP_MIN <= max_val <= _WHITE_CAP_MAX
        and p999 <= _WHITE_P999_MAX
        and (max_val - p05) >= _MIN_DYNAMIC_RANGE
    )


def apply_hdr_lut(frame, lut=None):
    """对 8-bit BGR 帧应用 256 级查找表；优先使用 cv2.LUT，缺少 cv2 时自动回退 numpy 查表。"""
    table = DEFAULT_HDR_LUT if lut is None else lut
    try:
        import cv2
    except ImportError:
        return table[frame]
    return cv2.LUT(frame, table)


class HdrTonemapper:
    """结合周期性 Windows HDR 状态复检与帧级发灰门控的色调映射器。"""

    def __init__(self, *, hdr_probe=None, clock=time.monotonic, log=None, check_seconds=DEFAULT_CHECK_SECONDS, lut=None):
        self._hdr_probe = is_windows_hdr_enabled if hdr_probe is None else hdr_probe
        self._clock = clock
        self._log = log
        self._check_seconds = float(check_seconds)
        self._lut = DEFAULT_HDR_LUT if lut is None else lut
        self._hdr_enabled = False
        self._next_check = None
        self.active = False

    def _emit(self, message):
        if callable(self._log):
            self._log(message)

    def _is_hdr_enabled(self):
        now = self._clock()
        if self._next_check is None or now >= self._next_check:
            self._next_check = now + self._check_seconds
            try:
                self._hdr_enabled = bool(self._hdr_probe())
            except Exception:  # noqa: BLE001 显示器状态查询异常时安全降级为不映射
                self._hdr_enabled = False
        return self._hdr_enabled

    def process(self, frame):
        """按需映射新帧：SDR 显示器零开销直接返回原帧，HDR 显示器仅对发灰帧执行 LUT。"""
        if frame is None:
            return None
        if not self._is_hdr_enabled():
            if self.active:
                self.active = False
                self._emit("截屏：Windows HDR 已关闭，已停用 HDR 色调映射")
            return frame
        stats = _frame_luma_stats(frame)
        if stats is None:
            return frame
        p05, p999, max_val = stats
        if (
            _BLACK_FLOOR_MIN <= p05 <= _BLACK_FLOOR_MAX
            and _WHITE_CAP_MIN <= max_val <= _WHITE_CAP_MAX
            and p999 <= _WHITE_P999_MAX
            and (max_val - p05) >= _MIN_DYNAMIC_RANGE
        ):
            if not self.active:
                self.active = True
                self._emit("截屏：检测到未映射 HDR 发灰画面，已启用色调映射")
            return apply_hdr_lut(frame, self._lut)
        # 全黑或加载暗帧不切换启停状态 避免过场黑屏刷屏日志
        if max_val >= _WHITE_CAP_MIN and self.active:
            self.active = False
            self._emit("截屏：画面已恢复标准 SDR 色彩，已停用 HDR 色调映射")
        return frame
