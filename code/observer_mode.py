"""赛事 OB 专版独立模块：OB 判定、连续帧状态机、30 秒切屏防抖、1 秒低频后台 OCR 与 sidecar 契约。

本模块保持轻量顶层导入 严禁在模块顶层静态导入 cv2 numpy rapidocr onnxruntime dxcam
所有视觉预处理依赖按需延迟到运行期函数内加载 供第 2 阶段主循环弱挂载与第 3 阶段构建期裁剪复用
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Callable, Iterable

from layout import Mapping
import paths
from paths import CONFIG_DIR

CONFIG_NAME = "observer.json"
RUNTIME_STATUS_FILENAME = "observer_runtime.json"
RUNTIME_STATUS_THROTTLE_SECONDS = 2.0
DEFAULT_BASE_RESOLUTION = (1920, 1080)
DEFAULT_DEBUG_KEYWORDS = ("NAME", "POS", "ANG", "VEL")
DEFAULT_PREFIX_PATTERN = r"^NAME\s*[:：;.,|\s]*"
OBSERVER_ALLOWED_EVENTS = frozenset({"knock", "assist_knock", "champion"})

STATE_IDLE = "idle"
STATE_CONFIRMING = "confirming"
STATE_RECORDING = "recording"
STATE_DEBOUNCING = "debouncing"

_OTHER_DEBUG_KEY_RE = re.compile(r"^(?:POS|ANG|VEL)\s*[:：;.,|\s]", re.IGNORECASE)
_VALID_NAME_CHAR_RE = re.compile(r"[0-9A-Za-z\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_TRUE_STRINGS = frozenset({"1", "true", "yes", "on"})
_FALSE_STRINGS = frozenset({"0", "false", "no", "off"})


def is_ob_edition_enabled(
    settings: dict | None = None,
    *,
    environ: dict | None = None,
    frozen: bool | None = None,
) -> bool:
    """判断赛事 OB 专版开关是否启用 源码运行默认关闭 打包专版默认开启 并支持环境变量与设置项覆盖"""
    env = os.environ if environ is None else environ
    for env_key in ("EVO_OBSERVER_MODE", "EVO_OB_EDITION"):
        raw_env = env.get(env_key)
        if raw_env is not None:
            text = str(raw_env).strip().lower()
            if text in _TRUE_STRINGS:
                return True
            if text in _FALSE_STRINGS:
                return False
    if isinstance(settings, dict) and isinstance(settings.get("observer_mode_enabled"), bool):
        return settings["observer_mode_enabled"]
    # 此处有意为之 非打包源码运行默认关闭避免干扰既有录制回归测试 仅打包态默认启用
    return bool(paths.FROZEN) if frozen is None else bool(frozen)


def load_observer_config(path: str | Path | None = None) -> dict:
    """读取 config/observer.json 显式使用 UTF-8 编码"""
    target = Path(path) if path is not None else (CONFIG_DIR / CONFIG_NAME)
    return json.loads(target.read_text(encoding="utf-8"))


def scale_roi(
    frame_shape: tuple[int, ...],
    roi: Iterable[int | float],
    base_resolution: tuple[int, int] | list[int] = DEFAULT_BASE_RESOLUTION,
    *,
    anchor=None,
    aspect: float | None = None,
    bars=None,
) -> tuple[int, int, int, int]:
    """将 1920x1080 基准 ROI [x, y, w, h] 换算为当前帧像素边界 (x0, y0, x1, y1)"""
    h, w = int(frame_shape[0]), int(frame_shape[1])
    x0, y0, x1, y1 = Mapping((h, w), base_resolution, anchor=anchor, aspect=aspect, bars=bars).box(roi)
    x0 = max(0, min(w, x0))
    y0 = max(0, min(h, y0))
    x1 = max(x0, min(w, x1))
    y1 = max(y0, min(h, y1))
    return (x0, y0, x1, y1)


def count_debug_keywords(
    texts: Iterable[str] | None,
    keywords: Iterable[str] = DEFAULT_DEBUG_KEYWORDS,
) -> int:
    """统计左上角调试区命中的不同关键词数 命中 NAME POS ANG VEL 中的至少 2 项视为 OB 主信号"""
    if not texts:
        return 0
    lines = [str(item).strip().upper() for item in texts if item is not None and str(item).strip()]
    if not lines:
        return 0
    hits = 0
    for kw in keywords:
        token = str(kw).strip().upper()
        if not token:
            continue
        pat = re.compile(rf"(?:^|[\s|;.,]){re.escape(token)}(?:$|[:：;.,|\s\d-])")
        if any(line.startswith(token) or pat.search(line) for line in lines):
            hits += 1
    return hits


def is_observer_frame(
    debug_texts: Iterable[str] | None,
    *,
    spectating: bool = False,
    squad_out: bool = False,
    min_keywords: int = 2,
    keywords: Iterable[str] = DEFAULT_DEBUG_KEYWORDS,
) -> bool:
    """多信号判定当前帧是否为赛事 OB 画面 普通玩家成盒观战或小队淘汰一律拒判"""
    if spectating or squad_out:
        return False
    return count_debug_keywords(debug_texts, keywords=keywords) >= int(min_keywords)


def clean_observer_name(
    text: str | None,
    *,
    prefix_pattern: str = DEFAULT_PREFIX_PATTERN,
    min_len: int = 1,
    max_len: int = 64,
) -> str | None:
    """清洗左上角 NAME 行文本 剥离 NAME 前缀并兼容冒号丢失与粘连"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or _OTHER_DEBUG_KEY_RE.match(raw):
        return None
    cleaned = re.sub(prefix_pattern, "", raw, count=1, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned or not _VALID_NAME_CHAR_RE.search(cleaned):
        return None
    if len(cleaned) < int(min_len) or len(cleaned) > int(max_len):
        return None
    return cleaned


def preprocess_name_crop(crop_bgr, mode: str = "gray"):
    """按标定结论预处理 NAME 整行裁片 仅允许 raw_bgr gray inv_2x 严禁二值化 CLAHE 与 3x 放大"""
    if mode == "raw_bgr":
        return crop_bgr.copy() if hasattr(crop_bgr, "copy") else crop_bgr
    # 此处有意为之 延迟导入 cv2 保持模块顶层轻量不污染托盘与面板进程
    import cv2

    if mode == "gray":
        gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    if mode == "inv_2x":
        gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
        inv = cv2.bitwise_not(gray)
        h, w = inv.shape[:2]
        if h <= 0 or w <= 0:
            return cv2.cvtColor(inv, cv2.COLOR_GRAY2BGR)
        up = cv2.resize(inv, (w * 2, h * 2), interpolation=cv2.INTER_CUBIC)
        return cv2.cvtColor(up, cv2.COLOR_GRAY2BGR)
    raise ValueError(f"不支持的 OB 名称预处理模式: {mode}")


def _extract_ocr_pairs(result) -> list[tuple[str, float]]:
    """统一解析 RapidOCR 返回对象或 (text, score) 序列"""
    if result is None:
        return []
    if hasattr(result, "txts") and hasattr(result, "scores"):
        txts = result.txts or ()
        scores = result.scores or ()
        return [(str(t), float(s)) for t, s in zip(txts, scores)]
    pairs = []
    for item in result:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            pairs.append((str(item[0]), float(item[1])))
    return pairs


def _pick_best_name(
    pairs: list[tuple[str, float]],
    *,
    prefix_pattern: str,
    min_len: int,
    max_len: int,
) -> tuple[str | None, float]:
    best_name: str | None = None
    best_score = 0.0
    for raw_text, score in pairs:
        name = clean_observer_name(raw_text, prefix_pattern=prefix_pattern, min_len=min_len, max_len=max_len)
        if name is not None and score >= best_score:
            best_name = name
            best_score = float(score)
    return best_name, best_score


def read_observer_name(
    frame,
    ocr_fn: Callable,
    cfg: dict | None = None,
    *,
    aspect: float | None = None,
    bars=None,
    preprocess_fn: Callable | None = None,
) -> tuple[str | None, float]:
    """保留 NAME: 前缀整行裁剪读取当前观察选手名 主路径 gray 低置信或空读回退 inv_2x"""
    if frame is None or not hasattr(frame, "shape"):
        return None, 0.0
    cfg = load_observer_config() if cfg is None else cfg
    base = cfg.get("base_resolution", DEFAULT_BASE_RESOLUTION)
    ncfg = cfg.get("name_ocr", {})
    roi = ncfg.get("roi", [0, 28, 420, 20])
    anchor = ncfg.get("anchor", ["top", "left"])
    x0, y0, x1, y1 = scale_roi(frame.shape, roi, base, anchor=anchor, aspect=aspect, bars=bars)
    if x1 <= x0 or y1 <= y0:
        return None, 0.0
    piece = frame[y0:y1, x0:x1]
    prep = preprocess_name_crop if preprocess_fn is None else preprocess_fn

    prefix_pattern = ncfg.get("prefix_pattern", DEFAULT_PREFIX_PATTERN)
    min_len = int(ncfg.get("min_name_length", 1))
    max_len = int(ncfg.get("max_name_length", 64))
    primary_mode = ncfg.get("preprocess", "gray")
    fallback_mode = ncfg.get("fallback_preprocess", "inv_2x")
    fallback_min_score = float(ncfg.get("fallback_min_score", 0.85))
    min_score = float(ncfg.get("min_score", 0.55))

    primary_pairs = _extract_ocr_pairs(ocr_fn(prep(piece, primary_mode)))
    best_name, best_score = _pick_best_name(
        primary_pairs, prefix_pattern=prefix_pattern, min_len=min_len, max_len=max_len
    )

    if fallback_mode and fallback_mode != primary_mode and (best_name is None or best_score < fallback_min_score):
        fb_pairs = _extract_ocr_pairs(ocr_fn(prep(piece, fallback_mode)))
        fb_name, fb_score = _pick_best_name(
            fb_pairs, prefix_pattern=prefix_pattern, min_len=min_len, max_len=max_len
        )
        if fb_name is not None and (best_name is None or fb_score > best_score):
            best_name, best_score = fb_name, fb_score

    if best_name is None or best_score < min_score:
        return None, best_score
    return best_name, best_score


class CameraViewTimeline:
    """将按秒采样的观察选手名合并为相邻去重镜头区间列表 严禁低置信空读打断当前区间"""

    def __init__(self):
        self._views: list[dict] = []

    def record(self, t: float, name: str | None, score: float = 1.0) -> None:
        del score
        if not name:
            return
        ts = round(max(0.0, float(t)), 3)
        if self._views:
            last = self._views[-1]
            if last["name"] == name:
                if ts > last["to"]:
                    last["to"] = ts
                return
            if ts > last["to"]:
                last["to"] = ts
        self._views.append({"from": ts, "to": ts, "name": name, "source": "camera_view"})

    def close(self, end_t: float) -> None:
        if not self._views:
            return
        ts = round(max(0.0, float(end_t)), 3)
        if ts > self._views[-1]["to"]:
            self._views[-1]["to"] = ts

    def snapshot(self) -> list[dict]:
        return [dict(item) for item in self._views]


class ObserverNameWorker:
    """1 秒低频后台异步 OCR 工作器 严格保证 OCR 推理在锁外执行"""

    def __init__(
        self,
        reader_fn: Callable,
        *,
        interval_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] | None = None,
    ):
        self._reader = reader_fn
        self._interval = max(0.0, float(interval_seconds))
        self._clock = clock
        self._log = log or (lambda _msg: None)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._pending: tuple[object, float] | None = None
        self._busy = False
        self._closed = False
        self._last_submit_at: float | None = None
        self._timeline = CameraViewTimeline()
        self._thread: threading.Thread | None = None

    def submit(self, frame, t: float, now: float | None = None) -> bool:
        """提交一帧做后台 NAME OCR 节流窗口内或在途任务未完时直接返回 False 不阻塞主循环"""
        if frame is None:
            return False
        ts = self._clock() if now is None else float(now)
        with self._cond:
            if self._closed:
                return False
            if self._last_submit_at is not None and ts - self._last_submit_at < self._interval:
                return False
            if self._busy or self._pending is not None:
                return False
            self._last_submit_at = ts
            self._pending = (frame, float(t))
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="evo-observer-ocr", daemon=True)
                self._thread.start()
            self._cond.notify_all()
            return True

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._closed:
                    self._cond.wait()
                if self._pending is None and self._closed:
                    return
                frame, t = self._pending
                self._pending = None
                self._busy = True
            # 此处有意为之 释放锁后再执行 OCR 推理避免阻塞提交线程或产生锁竞争
            name: str | None = None
            score = 0.0
            try:
                result = self._reader(frame)
                if isinstance(result, tuple) and len(result) >= 2:
                    name, score = result[0], float(result[1])
                elif isinstance(result, str):
                    name, score = result, 1.0
            except Exception as e:  # noqa: BLE001 后台 OCR 异常不拖垮录制主链路
                self._log(f"OB 观察选手识别出错（{type(e).__name__}: {e}），跳过本帧")
            with self._cond:
                self._timeline.record(t, name, score)
                self._busy = False
                self._cond.notify_all()

    def wait_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while self._pending is not None or self._busy:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    return False
                self._cond.wait(remain)
            return True

    def camera_views(self) -> list[dict]:
        with self._lock:
            return self._timeline.snapshot()

    def current_player(self) -> str | None:
        with self._lock:
            views = self._timeline.snapshot()
            return views[-1]["name"] if views else None

    def close(self, end_t: float | None = None, timeout: float = 5.0) -> list[dict]:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        with self._lock:
            if end_t is not None:
                self._timeline.close(end_t)
            return self._timeline.snapshot()


@dataclass(frozen=True)
class ObserverAction:
    action: str
    state: str
    reason: str | None = None
    elapsed_debounce: float = 0.0


class ObserverStateMachine:
    """赛事 OB 录制状态机：连续帧确认开录 30 秒切屏防抖 无帧推进与正常收尾"""

    def __init__(self, cfg: dict | None = None):
        cfg = cfg or {}
        det = cfg.get("detection", {})
        sess = cfg.get("session", {})
        self.confirm_frames = max(1, int(det.get("confirm_frames", 3)))
        self.debounce_seconds = max(0.0, float(sess.get("alt_tab_debounce_seconds", 30.0)))
        self._state = STATE_IDLE
        self._confirm_count = 0
        self._debounce_started_at: float | None = None

    @property
    def state(self) -> str:
        return self._state

    @property
    def confirm_count(self) -> int:
        return self._confirm_count

    @property
    def debounce_started_at(self) -> float | None:
        return self._debounce_started_at

    @property
    def is_recording(self) -> bool:
        return self._state in (STATE_RECORDING, STATE_DEBOUNCING)

    def should_bypass_personal_match(self) -> bool:
        """供主循环在 OB 录制期间硬旁路 in_match 与 post_match 个人战绩链路"""
        return self.is_recording

    def reset(self) -> None:
        self._state = STATE_IDLE
        self._confirm_count = 0
        self._debounce_started_at = None

    def update(
        self,
        now: float,
        *,
        is_ob: bool,
        end_reason: str | None = None,
        spectating: bool = False,
        squad_out: bool = False,
    ) -> ObserverAction:
        ts = float(now)
        valid_ob = bool(is_ob) and not spectating and not squad_out

        if self._state in (STATE_IDLE, STATE_CONFIRMING):
            if valid_ob and not end_reason:
                self._confirm_count += 1
                if self._confirm_count >= self.confirm_frames:
                    self._state = STATE_RECORDING
                    self._confirm_count = 0
                    self._debounce_started_at = None
                    return ObserverAction("start", self._state, reason="confirmed")
                self._state = STATE_CONFIRMING
                return ObserverAction("none", self._state, reason="confirming")
            self._state = STATE_IDLE
            self._confirm_count = 0
            return ObserverAction("none", self._state)

        if end_reason:
            self.reset()
            return ObserverAction("finish", self._state, reason=str(end_reason))

        if self._state == STATE_RECORDING:
            if valid_ob:
                return ObserverAction("continue", self._state)
            self._state = STATE_DEBOUNCING
            self._debounce_started_at = ts
            return ObserverAction("continue", self._state, reason="debounce_start", elapsed_debounce=0.0)

        # STATE_DEBOUNCING
        if valid_ob:
            self._state = STATE_RECORDING
            self._debounce_started_at = None
            return ObserverAction("continue", self._state, reason="debounce_recovered", elapsed_debounce=0.0)
        return self.tick_without_frame(ts)

    def on_foreground_lost(self, now: float) -> ObserverAction:
        """切屏或游戏失去前台时推进防抖状态 供 live_collect fg_ok is False 分支调用"""
        return self.tick_without_frame(now)

    def tick_without_frame(self, now: float) -> ObserverAction:
        """无新画面时推进 30 秒切屏防抖倒计时 超时后触发正常收尾"""
        ts = float(now)
        if self._state == STATE_CONFIRMING:
            self.reset()
            return ObserverAction("none", self._state, reason="confirm_reset")
        if self._state == STATE_IDLE:
            return ObserverAction("none", self._state)
        if self._state == STATE_RECORDING:
            self._state = STATE_DEBOUNCING
            self._debounce_started_at = ts
            return ObserverAction("continue", self._state, reason="foreground_lost", elapsed_debounce=0.0)
        started = ts if self._debounce_started_at is None else self._debounce_started_at
        elapsed = max(0.0, ts - started)
        if elapsed >= self.debounce_seconds:
            self.reset()
            return ObserverAction("finish", self._state, reason="debounce_timeout", elapsed_debounce=elapsed)
        return ObserverAction("continue", self._state, reason="debouncing", elapsed_debounce=elapsed)

    def force_finish(self, now: float, reason: str = "stop") -> ObserverAction:
        del now
        if not self.is_recording:
            self.reset()
            return ObserverAction("none", self._state)
        self.reset()
        return ObserverAction("finish", self._state, reason=reason)


def is_observer_meta(meta: dict | None) -> bool:
    """判断录像 sidecar 元数据是否属于赛事 OB 录像 同时兼容顶层与 match 嵌套标记"""
    if not isinstance(meta, dict):
        return False
    if meta.get("observer"):
        return True
    match_meta = meta.get("match")
    return isinstance(match_meta, dict) and bool(match_meta.get("observer"))


def should_skip_personal_match_attach(meta: dict | None) -> bool:
    """供第 2 阶段 panel_recordings.attach_matches 与 recording_accounts 跳过 OB 录像归属关联"""
    return is_observer_meta(meta)


def filter_observer_events(
    events: Iterable[dict] | None,
    *,
    allowed_events: Iterable[str] = OBSERVER_ALLOWED_EVENTS,
) -> list[dict]:
    """仅保留兼容 panel_recordings.EVENTS 白名单的高光事件 严禁将镜头采样写入 events"""
    if not events:
        return []
    allowed = frozenset(allowed_events)
    out = []
    for ev in events:
        if isinstance(ev, dict) and ev.get("kind") in allowed:
            out.append(dict(ev))
    return out


def build_observer_sidecar(
    base_meta: dict | None = None,
    *,
    camera_views: Iterable[dict] | None = None,
    events: Iterable[dict] | None = None,
    end_reason: str | None = None,
    allowed_events: Iterable[str] = OBSERVER_ALLOWED_EVENTS,
) -> dict:
    """构造赛事 OB 录像 sidecar 顶层写入 observer=true 与 camera_views 清除顶层与嵌套个人 account 字段"""
    meta = dict(base_meta) if isinstance(base_meta, dict) else {}
    meta.pop("account", None)
    if isinstance(meta.get("match"), dict):
        match_meta = dict(meta["match"])
        match_meta.pop("account", None)
        meta["match"] = match_meta
    meta["observer"] = True
    meta["camera_views"] = [dict(v) for v in (camera_views or ())]
    raw_events = meta.get("events") if events is None else events
    meta["events"] = filter_observer_events(raw_events, allowed_events=allowed_events)
    if end_reason:
        meta["observer_end_reason"] = str(end_reason)
    return meta


def runtime_status_path(data_dir: str | Path) -> Path:
    """返回赛事 OB 轻量运行态文件路径"""
    return Path(data_dir) / RUNTIME_STATUS_FILENAME


def write_observer_runtime_status(data_dir: str | Path, payload: dict | None) -> Path:
    """原子写入或清理赛事 OB 运行态 JSON 严格在锁外执行并显式使用 UTF-8 编码"""
    target = runtime_status_path(data_dir)
    if payload is None:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    body = json.dumps(dict(payload), ensure_ascii=False)
    try:
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def read_observer_runtime_status(data_dir: str | Path) -> dict | None:
    """只读读取赛事 OB 运行态 JSON 文件缺失或损坏时返回 None"""
    target = runtime_status_path(data_dir)
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_debug_block(
    frame,
    ocr_fn: Callable,
    cfg: dict | None = None,
    *,
    aspect: float | None = None,
    bars=None,
    preprocess_fn: Callable | None = None,
) -> list[str]:
    """裁剪左上角 OB 调试区并读取文本行列表"""
    if frame is None or not hasattr(frame, "shape"):
        return []
    cfg = load_observer_config() if cfg is None else cfg
    base = cfg.get("base_resolution", DEFAULT_BASE_RESOLUTION)
    det = cfg.get("detection", {})
    roi = det.get("debug_block_roi", [0, 29, 288, 53])
    anchor = det.get("anchor", ["top", "left"])
    x0, y0, x1, y1 = scale_roi(frame.shape, roi, base, anchor=anchor, aspect=aspect, bars=bars)
    if x1 <= x0 or y1 <= y0:
        return []
    piece = frame[y0:y1, x0:x1]
    prep = preprocess_name_crop if preprocess_fn is None else preprocess_fn
    pairs = _extract_ocr_pairs(ocr_fn(prep(piece, "gray")))
    return [text for text, _ in pairs if text and text.strip()]


def detect_end_screen(
    frame,
    screen: str | None = None,
    cfg: dict | None = None,
    *,
    ocr_fn: Callable | None = None,
    aspect: float | None = None,
    bars=None,
    preprocess_fn: Callable | None = None,
) -> str | None:
    """判定 OB 收尾画面 优先匹配已知大厅或结算画面 必要时按配置 ROI 关键词兜底"""
    cfg = load_observer_config() if cfg is None else cfg
    end_screens = (cfg.get("session") or {}).get("end_screens") or {}
    lobby_cfg = end_screens.get("lobby") or {}
    if lobby_cfg.get("enabled", True) and screen in (lobby_cfg.get("screens") or ()):
        return "champion" if screen == "champion" else "lobby"
    if ocr_fn is None or frame is None or not hasattr(frame, "shape"):
        return None
    base = cfg.get("base_resolution", DEFAULT_BASE_RESOLUTION)
    prep = preprocess_name_crop if preprocess_fn is None else preprocess_fn
    for key in ("champion", "bottom_rank1", "custom_scoreboard"):
        rule = end_screens.get(key) or {}
        if not rule.get("enabled"):
            continue
        roi = rule.get("roi")
        keywords = [str(k).upper() for k in (rule.get("keywords") or ()) if k]
        if not roi or not keywords:
            continue
        x0, y0, x1, y1 = scale_roi(frame.shape, roi, base, anchor=rule.get("anchor"), aspect=aspect, bars=bars)
        if x1 <= x0 or y1 <= y0:
            continue
        piece = frame[y0:y1, x0:x1]
        pairs = _extract_ocr_pairs(ocr_fn(prep(piece, "gray")))
        joined = " ".join(text.upper() for text, _ in pairs if text)
        if joined and any(kw in joined for kw in keywords):
            return key
    return None


class ObserverSession:
    """live_collect 主循环极薄挂载控制器 统筹 OB 帧判定、30s 无帧防抖、后台 OCR 与运行态落盘"""

    def __init__(
        self,
        *,
        cfg: dict | None = None,
        data_dir: str | Path | None = None,
        log: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        preprocess_fn: Callable | None = None,
    ):
        self.cfg = load_observer_config() if cfg is None else cfg
        self.data_dir = Path(data_dir) if data_dir is not None else paths.DATA_DIR
        self.log = log or (lambda _msg: None)
        self.clock = clock
        self.preprocess_fn = preprocess_fn
        self.sm = ObserverStateMachine(self.cfg)
        self.worker: ObserverNameWorker | None = None
        self.started_at: float | None = None
        self.started_iso: str | None = None
        self._ocr_lock = threading.Lock()
        self._status_error_logged = False
        self._last_status_key: tuple[bool, str, str | None] | None = None
        self._last_status_write_at: float | None = None

    @property
    def is_active(self) -> bool:
        return self.sm.is_recording

    def debounce_remaining(self, tick: float) -> float:
        if self.sm.state != STATE_DEBOUNCING or self.sm.debounce_started_at is None:
            return 0.0
        elapsed = max(0.0, float(tick) - self.sm.debounce_started_at)
        return round(max(0.0, self.sm.debounce_seconds - elapsed), 2)

    def _safe_ocr(self, ocr_fn: Callable):
        def _locked(img):
            # 此处有意为之 串行化共享 RapidOCR 引擎推理调用 与 worker 自身状态锁解耦
            with self._ocr_lock:
                return ocr_fn(img)

        return _locked

    def _sync_runtime_status(self, tick: float, *, active: bool | None = None, force: bool = False) -> bool:
        is_act = self.sm.is_recording if active is None else bool(active)
        state = self.sm.state
        current_player = self.worker.current_player() if (is_act and self.worker is not None) else None
        status_key = (is_act, state, current_player)
        ts = float(tick)
        if (
            not force
            and self._last_status_key == status_key
            and self._last_status_write_at is not None
            and (ts - self._last_status_write_at) < RUNTIME_STATUS_THROTTLE_SECONDS
        ):
            return False
        payload = {
            "active": is_act,
            "state": state,
            "started_at": self.started_iso if is_act else None,
            "current_player": current_player,
            "debounce_remaining": self.debounce_remaining(ts) if is_act else 0.0,
        }
        self._last_status_key = status_key
        self._last_status_write_at = ts
        try:
            write_observer_runtime_status(self.data_dir, payload)
        except OSError as err:
            if not self._status_error_logged:
                self._status_error_logged = True
                self.log(f"赛事 OB：写入运行态状态文件失败（{err}），不影响录制")
        return True

    def _finish_session(self, recording, tick: float, end_reason: str | None) -> None:
        worker, self.worker = self.worker, None
        elapsed = max(0.0, float(tick) - self.started_at) if self.started_at is not None else None
        camera_views = worker.close(end_t=elapsed, timeout=5.0) if worker is not None else []
        self.started_at = None
        self.started_iso = None
        if recording is not None and getattr(recording, "observer_active", False):
            recording.finish_observer(camera_views=camera_views, end_reason=end_reason)
        self._sync_runtime_status(tick, active=False, force=True)

    def on_foreground_lost(self, tick: float, recording) -> ObserverAction:
        """切屏失焦无帧推进防抖 ≤30s 维持不断录并刷新防抖剩余秒数 >30s 收尾"""
        act = self.sm.on_foreground_lost(tick)
        if act.action == "finish":
            self._finish_session(recording, tick, act.reason)
        elif self.sm.is_recording:
            if recording is not None and hasattr(recording, "poll_observer"):
                recording.poll_observer(tick)
            self._sync_runtime_status(tick, active=True)
        return act

    def process_frame(
        self,
        frame,
        tick: float,
        *,
        hud,
        ocr_fn: Callable,
        recording,
        detector=None,
        aspect: float | None = None,
        bars=None,
    ) -> bool:
        """在 live_collect 主循环顶部早返回分流 返回 True 表示本帧由 OB 链路接管并硬旁路个人战绩"""
        if frame is None:
            return False
        det_cfg = self.cfg.get("detection", {})
        require_not_spec = det_cfg.get("require_not_spectating", True)
        require_not_sq = det_cfg.get("require_not_squad_out", True)
        min_kw = int(det_cfg.get("min_debug_keywords", 2))
        keywords = det_cfg.get("debug_keywords", DEFAULT_DEBUG_KEYWORDS)

        spectating = bool(hud.spectating(frame)) if (require_not_spec and hud is not None) else False
        locked_ocr = self._safe_ocr(ocr_fn)
        debug_texts = read_debug_block(
            frame, locked_ocr, self.cfg, aspect=aspect, bars=bars, preprocess_fn=self.preprocess_fn
        )
        raw_ob = is_observer_frame(
            debug_texts,
            spectating=spectating,
            squad_out=False,
            min_keywords=min_kw,
            keywords=keywords,
        )

        # 非 OB 帧且状态机处于空闲时立即放行回主链路 不做额外画面检测
        if not raw_ob and self.sm.state == STATE_IDLE:
            return False

        screen = None
        squad_out = False
        if detector is not None and (not raw_ob or require_not_sq):
            try:
                screen = detector.detect(frame)
            except Exception:  # noqa: BLE001 画面辅助检测异常不拖垮 OB 分流
                screen = None
            squad_out = bool(require_not_sq and screen == "squad_out")

        is_ob = raw_ob and not squad_out
        end_reason = None
        if self.sm.is_recording and not is_ob:
            end_reason = detect_end_screen(
                frame,
                screen=screen,
                cfg=self.cfg,
                ocr_fn=locked_ocr,
                aspect=aspect,
                bars=bars,
                preprocess_fn=self.preprocess_fn,
            )

        act = self.sm.update(
            tick,
            is_ob=is_ob,
            end_reason=end_reason,
            spectating=spectating,
            squad_out=squad_out,
        )
        if act.action == "start":
            self.started_at = float(tick)
            self.started_iso = datetime.now().isoformat(timespec="seconds")
            if recording is not None and hasattr(recording, "start_observer"):
                recording.start_observer()
            interval = float((self.cfg.get("name_ocr") or {}).get("interval_seconds", 1.0))
            self.worker = ObserverNameWorker(
                lambda f: read_observer_name(
                    f, locked_ocr, self.cfg, aspect=aspect, bars=bars, preprocess_fn=self.preprocess_fn
                ),
                interval_seconds=interval,
                clock=self.clock,
                log=self.log,
            )
            self.log("赛事 OB：已确认 OB 画面，开始独立录制（跳过个人战绩记录）")
        elif act.action == "finish":
            if act.reason == "champion" and recording is not None and hasattr(recording, "mark_observer_event"):
                recording.mark_observer_event("champion")
            self._finish_session(recording, tick, act.reason)
            self.log(f"赛事 OB：录制结束（{act.reason}）")
            return True

        if self.sm.is_recording:
            if is_ob and self.worker is not None:
                elapsed = max(0.0, float(tick) - (self.started_at if self.started_at is not None else float(tick)))
                sample = frame.copy() if hasattr(frame, "copy") else frame
                self.worker.submit(sample, t=elapsed, now=tick)
            if recording is not None:
                if hasattr(recording, "watch_observer_knock"):
                    recording.watch_observer_knock(hud, frame, tick)
                if hasattr(recording, "poll_observer"):
                    recording.poll_observer(tick)
            self._sync_runtime_status(tick, active=True)
            return True

        # 确认阶段（STATE_CONFIRMING）同样早返回 避免 hud.own_legend 在 OB 帧误触发污染个人对局
        return self.sm.state == STATE_CONFIRMING

    def force_finish(self, tick: float, recording, reason: str = "stop") -> ObserverAction:
        """记录循环退出收尾 强制结束在途 OB 录制、回收后台 OCR 线程并清理运行态文件"""
        act = self.sm.force_finish(tick, reason=reason)
        worker, self.worker = self.worker, None
        elapsed = max(0.0, float(tick) - self.started_at) if self.started_at is not None else None
        camera_views = worker.close(end_t=elapsed, timeout=5.0) if worker is not None else []
        self.started_at = None
        self.started_iso = None
        self._last_status_key = None
        self._last_status_write_at = None
        if recording is not None and getattr(recording, "observer_active", False):
            recording.finish_observer(camera_views=camera_views, end_reason=act.reason or reason)
        write_observer_runtime_status(self.data_dir, None)
        return act
