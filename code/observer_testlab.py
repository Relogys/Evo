"""赛事 OB 专版独立测试台引擎：离线 MP4 回放测试与指定桌面窗口实机联测。

本模块保持轻量顶层导入 严禁在模块顶层静态导入 cv2 numpy rapidocr onnxruntime dxcam
普通版在 WITH_OBSERVER=False 构建时可整文件 0 字节剔除
"""

from __future__ import annotations

import atexit
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable, Iterable

import game_detect
import observer_mode
import paths
import recorder

TEST_TARGET_FILENAME = "observer_test_target.json"
DEFAULT_STEP_SECONDS = 1.0
ALLOWED_STEP_SECONDS = (1.0, 0.3)
MIN_WINDOW_WIDTH = 200
MIN_WINDOW_HEIGHT = 150
_SAFE_STEM_RE = re.compile(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+")
_OWNED_TARGET_DIRS: set[Path] = set()
_OWNED_TARGET_LOCK = threading.Lock()


def validate_mp4_path(raw_path: str | Path | None) -> Path:
    """严格校验离线回放 MP4 路径 拒绝空值 NUL 字节 路径穿越 非 mp4 后缀与非常规文件"""
    if raw_path is None:
        raise ValueError("请输入本地 MP4 文件路径")
    text = str(raw_path).strip().strip('"').strip("'")
    if not text:
        raise ValueError("请输入本地 MP4 文件路径")
    if "\x00" in text:
        raise ValueError("文件路径包含非法空字节")
    candidate = Path(text)
    if ".." in candidate.parts:
        raise ValueError("文件路径不允许包含上级目录穿越片段")
    if candidate.suffix.lower() != ".mp4":
        raise ValueError("仅支持 .mp4 格式的录屏文件")
    if not candidate.exists():
        raise ValueError("指定的 MP4 文件不存在")
    if not candidate.is_file():
        raise ValueError("指定路径不是常规文件")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as err:
        raise ValueError(f"无法解析 MP4 文件路径（{err}）") from err
    if resolved.suffix.lower() != ".mp4" or not resolved.is_file():
        raise ValueError("指定路径不是有效的常规 .mp4 文件")
    return resolved


def validate_step_seconds(raw_step: float | str | None) -> float:
    """校验抽帧步长 仅允许 1.0s 或 0.3s"""
    if raw_step is None or str(raw_step).strip() == "":
        return DEFAULT_STEP_SECONDS
    try:
        value = float(raw_step)
    except (TypeError, ValueError) as err:
        raise ValueError("步长参数无效，仅支持 1.0s 或 0.3s") from err
    for allowed in ALLOWED_STEP_SECONDS:
        if abs(value - allowed) < 1e-6:
            return allowed
    raise ValueError("步长参数仅支持 1.0s 或 0.3s")


def _extract_frames_ffmpeg(
    mp4_path: Path,
    out_dir: Path,
    step_seconds: float,
    cancel_event: threading.Event,
    *,
    ffmpeg_path: str,
) -> list[Path]:
    """调用 ffmpeg 按固定步长顺序抽帧到临时目录 支持随时取消 严禁在锁内调用"""
    fps_expr = f"fps=1/{step_seconds:g}"
    pattern = str(out_dir / "frame_%06d.jpg")
    cmd = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(mp4_path),
        "-vf",
        fps_expr,
        "-start_number",
        "0",
        pattern,
    ]
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if sys.platform == "win32":
        import process_info

        kwargs["creationflags"] = recorder.CREATE_NO_WINDOW | process_info.BELOW_NORMAL_PRIORITY_CLASS
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        while proc.poll() is None:
            if cancel_event.is_set():
                proc.kill()
                proc.communicate()
                return []
            time.sleep(0.05)
        _, stderr = proc.communicate()
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        proc.communicate()
        raise
    if cancel_event.is_set():
        return []
    if proc.returncode != 0:
        err_text = (stderr or b"").decode("utf-8", errors="replace").strip()
        tail = err_text.splitlines()[-1] if err_text else f"退出码 {proc.returncode}"
        raise RuntimeError(f"ffmpeg 抽帧失败：{tail}")
    return sorted(out_dir.glob("frame_*.jpg"))


def _default_frame_loader(frame_path: Path):
    """延迟导入 cv2 与 numpy 读取单帧图像 兼容 Windows Unicode 路径"""
    import cv2
    import numpy as np

    raw = frame_path.read_bytes()
    buf = np.frombuffer(raw, dtype=np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def _default_ocr_fn():
    """延迟加载项目共享 RapidOCR 引擎 保持模块顶层零重依赖"""
    import ocr

    return ocr.create_engine(ocr.SMALL_CROP_PARAMS)


def write_test_sidecar(recordings_dir: str | Path, mp4_path: Path, report: dict) -> Path:
    """在录像目录原子写入测试用 OB sidecar JSON 绝不写入 SQLite matches 表"""
    target_dir = Path(recordings_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = _SAFE_STEM_RE.sub("_", mp4_path.stem).strip("_")[:48] or "sample"
    target = target_dir / f"ob_testlab_{safe_stem}.json"
    sidecar = observer_mode.build_observer_sidecar(
        {
            "testlab": True,
            "source_file": mp4_path.name,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "duration": report.get("ended_at_sec") or 0.0,
        },
        camera_views=report.get("camera_views") or [],
        events=report.get("events") or [],
        end_reason=report.get("end_reason"),
    )
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    body = json.dumps(sidecar, ensure_ascii=False, indent=2)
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


def replay_mp4_frames(
    frames: Iterable[tuple[float, object]],
    *,
    ocr_fn: Callable,
    cfg: dict | None = None,
    step_seconds: float = DEFAULT_STEP_SECONDS,
    mp4_name: str = "",
    total_frames: int | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    hud=None,
    preprocess_fn: Callable | None = None,
) -> dict:
    """将顺序抽取的帧送入真实 OB 状态机与名称识别器 输出结构化回放报告"""
    cfg = observer_mode.load_observer_config() if cfg is None else cfg
    det_cfg = cfg.get("detection", {})
    min_kw = int(det_cfg.get("min_debug_keywords", 2))
    keywords = det_cfg.get("debug_keywords", observer_mode.DEFAULT_DEBUG_KEYWORDS)
    name_interval = float((cfg.get("name_ocr") or {}).get("interval_seconds", 1.0))

    sm = observer_mode.ObserverStateMachine(cfg)
    timeline = observer_mode.CameraViewTimeline()

    started_at_sec: float | None = None
    ended_at_sec: float | None = None
    end_reason: str | None = None
    debounce_hits = 0
    debounce_total_sec = 0.0
    debounce_started_at: float | None = None
    last_name_at: float | None = None
    last_knock_at: float | None = None
    raw_events: list[dict] = []

    processed = 0
    last_t = 0.0
    total = int(total_frames) if total_frames is not None else 0

    for t_sec, frame in frames:
        if cancel_event is not None and cancel_event.is_set():
            break
        t = round(max(0.0, float(t_sec)), 3)
        last_t = t
        processed += 1
        if on_progress is not None:
            on_progress(processed, max(total, processed))

        if frame is None:
            act = sm.tick_without_frame(t)
            if act.reason in ("debounce_start", "foreground_lost") and debounce_started_at is None:
                debounce_hits += 1
                debounce_started_at = t
            if act.action == "finish":
                if debounce_started_at is not None:
                    debounce_total_sec += max(0.0, t - debounce_started_at)
                    debounce_started_at = None
                ended_at_sec = t
                end_reason = act.reason
                if started_at_sec is not None:
                    timeline.close(max(0.0, t - started_at_sec))
                break
            continue

        spectating = bool(hud.spectating(frame)) if (hud is not None and hasattr(hud, "spectating")) else False
        debug_texts = observer_mode.read_debug_block(
            frame, ocr_fn, cfg, preprocess_fn=preprocess_fn
        )
        is_ob = observer_mode.is_observer_frame(
            debug_texts,
            spectating=spectating,
            squad_out=False,
            min_keywords=min_kw,
            keywords=keywords,
        )

        frame_end_reason = None
        if sm.is_recording and not is_ob:
            frame_end_reason = observer_mode.detect_end_screen(
                frame,
                cfg=cfg,
                ocr_fn=ocr_fn,
                preprocess_fn=preprocess_fn,
            )

        act = sm.update(t, is_ob=is_ob, end_reason=frame_end_reason, spectating=spectating)
        if act.action == "start":
            started_at_sec = t
            last_name_at = None
        elif act.reason == "debounce_start" and debounce_started_at is None:
            debounce_hits += 1
            debounce_started_at = t
        elif act.reason == "debounce_recovered" and debounce_started_at is not None:
            debounce_total_sec += max(0.0, t - debounce_started_at)
            debounce_started_at = None
        elif act.action == "finish":
            if debounce_started_at is not None:
                debounce_total_sec += max(0.0, t - debounce_started_at)
                debounce_started_at = None
            ended_at_sec = t
            end_reason = act.reason
            if act.reason == "champion" and started_at_sec is not None:
                raw_events.append({"kind": "champion", "t": round(max(0.0, t - started_at_sec), 3)})
            if started_at_sec is not None:
                timeline.close(max(0.0, t - started_at_sec))
            break

        if sm.is_recording and is_ob and started_at_sec is not None:
            rel_t = round(max(0.0, t - started_at_sec), 3)
            if last_name_at is None or (t - last_name_at) >= name_interval - 1e-6:
                last_name_at = t
                name, score = observer_mode.read_observer_name(
                    frame, ocr_fn, cfg, preprocess_fn=preprocess_fn
                )
                timeline.record(rel_t, name, score)
            if hud is not None and hasattr(hud, "knock"):
                kx = hud.knock(frame)
                if kx is not None and (last_knock_at is None or (t - last_knock_at) >= 3.0):
                    last_knock_at = t
                    assist = bool(hud.knock_assist(frame, kx)) if hasattr(hud, "knock_assist") else False
                    raw_events.append({"kind": "assist_knock" if assist else "knock", "t": rel_t})

    if sm.is_recording and not (cancel_event is not None and cancel_event.is_set()):
        if debounce_started_at is not None:
            debounce_total_sec += max(0.0, last_t - debounce_started_at)
            debounce_started_at = None
        act = sm.force_finish(last_t, reason="eof")
        ended_at_sec = last_t
        end_reason = act.reason or "eof"
        if started_at_sec is not None:
            timeline.close(max(0.0, last_t - started_at_sec))

    filtered_events = observer_mode.filter_observer_events(raw_events)
    return {
        "mp4_name": mp4_name,
        "step_seconds": float(step_seconds),
        "total_frames": max(total, processed),
        "processed_frames": processed,
        "started_at_sec": started_at_sec,
        "debounce_hits": debounce_hits,
        "debounce_total_sec": round(debounce_total_sec, 2),
        "end_reason": end_reason,
        "ended_at_sec": ended_at_sec,
        "camera_views": timeline.snapshot(),
        "events": filtered_events,
        "event_count": len(filtered_events),
        "sidecar_path": None,
    }


class Mp4ReplayRunner:
    """后台离线 MP4 回放控制器 严格保证锁内只读写内存状态 绝不在锁内做抽帧 OCR 或落盘"""

    def __init__(
        self,
        *,
        data_dir: str | Path | None = None,
        ffmpeg_finder: Callable | None = None,
        frame_extractor: Callable | None = None,
        frame_loader: Callable | None = None,
        ocr_factory: Callable | None = None,
        hud_factory: Callable | None = None,
        preprocess_fn: Callable | None = None,
        cfg: dict | None = None,
    ):
        self._data_dir = data_dir
        self._ffmpeg_finder = ffmpeg_finder or recorder.find_ffmpeg
        self._frame_extractor = frame_extractor or _extract_frames_ffmpeg
        self._frame_loader = frame_loader or _default_frame_loader
        self._ocr_factory = ocr_factory or _default_ocr_fn
        self._hud_factory = hud_factory
        self._preprocess_fn = preprocess_fn
        self._cfg = cfg
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict = {
            "status": "idle",
            "mp4_path": None,
            "step_seconds": DEFAULT_STEP_SECONDS,
            "done_frames": 0,
            "total_frames": 0,
            "error": None,
            "result": None,
            "started_at": None,
            "finished_at": None,
        }

    def status(self) -> dict:
        with self._lock:
            snap = dict(self._state)
            if isinstance(snap.get("result"), dict):
                snap["result"] = dict(snap["result"])
            return snap

    def is_running(self) -> bool:
        with self._lock:
            return self._state["status"] == "running"

    def start(
        self,
        raw_path: str | Path,
        *,
        step_seconds: float | str | None = DEFAULT_STEP_SECONDS,
        write_sidecar: bool = False,
        recordings_dir: str | Path | None = None,
    ) -> dict:
        mp4_path = validate_mp4_path(raw_path)
        step = validate_step_seconds(step_seconds)
        with self._lock:
            if self._state["status"] == "running":
                raise RuntimeError("已有离线 MP4 回放任务正在运行，请先取消或等待完成")
            self._cancel_event = threading.Event()
            cancel_ev = self._cancel_event
            self._state = {
                "status": "running",
                "mp4_path": str(mp4_path),
                "step_seconds": step,
                "done_frames": 0,
                "total_frames": 0,
                "error": None,
                "result": None,
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "finished_at": None,
            }
            thread = threading.Thread(
                target=self._run,
                args=(mp4_path, step, bool(write_sidecar), recordings_dir, cancel_ev),
                name="evo-ob-mp4-replay",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return dict(self._state)

    def cancel(self) -> dict:
        with self._lock:
            self._cancel_event.set()
            return dict(self._state)

    def wait(self, timeout: float = 10.0) -> bool:
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        return thread is None or not thread.is_alive()

    def _update_progress(self, done: int, total: int) -> None:
        with self._lock:
            self._state["done_frames"] = int(done)
            self._state["total_frames"] = int(total)

    def _run(
        self,
        mp4_path: Path,
        step_seconds: float,
        write_sidecar: bool,
        recordings_dir: str | Path | None,
        cancel_event: threading.Event,
    ) -> None:
        # 此处有意为之 抽帧 OCR 与磁盘落盘全部在锁外执行 仅更新内存进度时短暂持锁
        try:
            data_dir = self._data_dir if self._data_dir is not None else paths.DATA_DIR
            ffmpeg_path = self._ffmpeg_finder(data_dir)
            if not ffmpeg_path:
                raise RuntimeError("未找到可用的 ffmpeg，无法对 MP4 进行抽帧回放")

            with tempfile.TemporaryDirectory(prefix="evo-ob-testlab-") as tmp_dir:
                frame_paths = self._frame_extractor(
                    mp4_path,
                    Path(tmp_dir),
                    step_seconds,
                    cancel_event,
                    ffmpeg_path=ffmpeg_path,
                )
                if cancel_event.is_set():
                    with self._lock:
                        self._state["status"] = "cancelled"
                        self._state["finished_at"] = datetime.now().isoformat(timespec="seconds")
                    return
                total = len(frame_paths)
                self._update_progress(0, total)
                ocr_fn = self._ocr_factory()
                hud = self._hud_factory() if self._hud_factory is not None else None

                def _iter_frames():
                    for idx, frame_path in enumerate(frame_paths):
                        if cancel_event.is_set():
                            break
                        yield round(idx * step_seconds, 3), self._frame_loader(frame_path)

                report = replay_mp4_frames(
                    _iter_frames(),
                    ocr_fn=ocr_fn,
                    cfg=self._cfg,
                    step_seconds=step_seconds,
                    mp4_name=mp4_path.name,
                    total_frames=total,
                    cancel_event=cancel_event,
                    on_progress=self._update_progress,
                    hud=hud,
                    preprocess_fn=self._preprocess_fn,
                )

            if cancel_event.is_set():
                with self._lock:
                    self._state["status"] = "cancelled"
                    self._state["result"] = report
                    self._state["finished_at"] = datetime.now().isoformat(timespec="seconds")
                return

            if write_sidecar and recordings_dir is not None:
                sidecar_path = write_test_sidecar(recordings_dir, mp4_path, report)
                report["sidecar_path"] = str(sidecar_path)

            with self._lock:
                self._state["status"] = "done"
                self._state["done_frames"] = report["processed_frames"]
                self._state["total_frames"] = report["total_frames"]
                self._state["result"] = report
                self._state["finished_at"] = datetime.now().isoformat(timespec="seconds")
        except Exception as err:  # noqa: BLE001 后台测试台任务异常收敛到任务状态 不崩面板线程
            with self._lock:
                self._state["status"] = "error"
                self._state["error"] = str(err)
                self._state["finished_at"] = datetime.now().isoformat(timespec="seconds")


def _filter_window_candidates(
    candidates: Iterable[dict],
    *,
    exclude_pid: int | None,
    min_width: int = MIN_WINDOW_WIDTH,
    min_height: int = MIN_WINDOW_HEIGHT,
    proc_map: dict[int, str] | None = None,
) -> list[dict]:
    """过滤可见顶层窗口候选 排除自身 PID 最小化 无标题与极小浮窗"""
    out: list[dict] = []
    procs = proc_map or {}
    for item in candidates:
        hwnd = int(item.get("hwnd") or 0)
        pid = int(item.get("pid") or 0)
        title = str(item.get("title") or "").strip()
        width = int(item.get("width") or 0)
        height = int(item.get("height") or 0)
        if hwnd <= 0 or pid <= 0 or not title:
            continue
        if exclude_pid is not None and pid == int(exclude_pid):
            continue
        if not item.get("visible", True) or item.get("minimized", False):
            continue
        if width < int(min_width) or height < int(min_height):
            continue
        pname = str(item.get("process_name") or procs.get(pid) or "").strip()
        out.append(
            {
                "hwnd": hwnd,
                "title": title,
                "pid": pid,
                "process_name": pname,
                "width": width,
                "height": height,
            }
        )
    out.sort(key=lambda w: (-(w["width"] * w["height"]), w["title"].lower()))
    return out


def list_visible_windows(
    *,
    exclude_pid: int | None = None,
    min_width: int = MIN_WINDOW_WIDTH,
    min_height: int = MIN_WINDOW_HEIGHT,
    candidates: Iterable[dict] | None = None,
    processes_fn: Callable[[], Iterable[tuple[int, str]]] | None = None,
) -> list[dict]:
    """延迟导入 Win32 EnumWindows 枚举桌面可见顶层窗口 非 Windows 平台优雅返回空列表"""
    self_pid = os.getpid() if exclude_pid is None else exclude_pid
    proc_fn = game_detect.processes if processes_fn is None else processes_fn
    try:
        proc_map = {int(pid): str(name) for pid, name in proc_fn()}
    except Exception:  # noqa: BLE001 进程快照不可用时降级为空映射
        proc_map = {}

    if candidates is not None:
        return _filter_window_candidates(
            candidates,
            exclude_pid=self_pid,
            min_width=min_width,
            min_height=min_height,
            proc_map=proc_map,
        )

    if sys.platform != "win32":
        return []

    import ctypes
    from ctypes import wintypes

    if not hasattr(ctypes, "WinDLL"):
        return []

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    raw_items: list[dict] = []

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd, _lparam):
        visible = bool(user32.IsWindowVisible(hwnd))
        minimized = bool(user32.IsIconic(hwnd))
        if not visible or minimized:
            return True
        length = int(user32.GetWindowTextLengthW(hwnd))
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        width = max(0, int(rect.right) - int(rect.left))
        height = max(0, int(rect.bottom) - int(rect.top))
        pid_val = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        raw_items.append(
            {
                "hwnd": int(hwnd),
                "title": title,
                "pid": int(pid_val.value),
                "width": width,
                "height": height,
                "visible": visible,
                "minimized": minimized,
            }
        )
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    return _filter_window_candidates(
        raw_items,
        exclude_pid=self_pid,
        min_width=min_width,
        min_height=min_height,
        proc_map=proc_map,
    )


def test_target_path(data_dir: str | Path) -> Path:
    """返回瞬态 OB 窗口测试目标文件路径"""
    return Path(data_dir) / TEST_TARGET_FILENAME


def is_pid_alive(pid: int) -> bool:
    """检查绑定者进程是否仍存活 不打开外部游戏进程"""
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    if pid_int == os.getpid():
        return True
    if sys.platform == "win32":
        try:
            return any(int(p) == pid_int for p, _ in game_detect.processes())
        except Exception:  # noqa: BLE001 快照读取异常时保守视为失效
            return False
    try:
        os.kill(pid_int, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def is_hwnd_valid(hwnd: int) -> bool:
    """检查目标窗口句柄是否仍有效 非 Windows 环境仅校验正整数句柄"""
    try:
        hwnd_int = int(hwnd)
    except (TypeError, ValueError):
        return False
    if hwnd_int <= 0:
        return False
    if sys.platform != "win32":
        return True
    import ctypes

    if not hasattr(ctypes, "WinDLL"):
        return True
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        return bool(user32.IsWindow(hwnd_int))
    except (AttributeError, OSError):
        return False


def write_test_target(
    data_dir: str | Path,
    *,
    hwnd: int,
    pid: int,
    title: str,
    process_name: str = "",
    owner_pid: int | None = None,
) -> dict:
    """原子写入会话级瞬态窗口绑定 JSON 显式 UTF-8 编码"""
    hwnd_int = int(hwnd)
    pid_int = int(pid)
    if hwnd_int <= 0 or pid_int <= 0:
        raise ValueError("无效的窗口句柄或进程号")
    owner = os.getpid() if owner_pid is None else int(owner_pid)
    payload = {
        "owner_pid": owner,
        "hwnd": hwnd_int,
        "pid": pid_int,
        "title": str(title or "").strip(),
        "process_name": str(process_name or "").strip(),
        "bound_at": datetime.now().isoformat(timespec="seconds"),
    }
    target = test_target_path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    body = json.dumps(payload, ensure_ascii=False)
    try:
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if owner == os.getpid():
        with _OWNED_TARGET_LOCK:
            _OWNED_TARGET_DIRS.add(Path(data_dir))
    return payload


def clear_test_target(data_dir: str | Path) -> None:
    """立即清空瞬态窗口绑定文件"""
    target = test_target_path(data_dir)
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
    with _OWNED_TARGET_LOCK:
        _OWNED_TARGET_DIRS.discard(Path(data_dir))


def read_test_target(
    data_dir: str | Path,
    *,
    pid_alive_fn: Callable[[int], bool] | None = None,
    hwnd_valid_fn: Callable[[int], bool] | None = None,
) -> dict | None:
    """读取会话级瞬态窗口绑定 若绑定者 PID 已失效或 hwnd 已销毁则自动忽略并清理"""
    target = test_target_path(data_dir)
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        clear_test_target(data_dir)
        return None
    try:
        owner_pid = int(data.get("owner_pid") or 0)
        hwnd = int(data.get("hwnd") or 0)
        pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        clear_test_target(data_dir)
        return None
    check_pid = is_pid_alive if pid_alive_fn is None else pid_alive_fn
    check_hwnd = is_hwnd_valid if hwnd_valid_fn is None else hwnd_valid_fn
    if owner_pid <= 0 or hwnd <= 0 or pid <= 0 or not check_pid(owner_pid) or not check_hwnd(hwnd):
        clear_test_target(data_dir)
        return None
    return {
        "owner_pid": owner_pid,
        "hwnd": hwnd,
        "pid": pid,
        "title": str(data.get("title") or ""),
        "process_name": str(data.get("process_name") or ""),
        "bound_at": data.get("bound_at"),
    }


def get_active_test_target(
    data_dir: str | Path | None = None,
    settings: dict | None = None,
    *,
    environ: dict | None = None,
    frozen: bool | None = None,
    pid_alive_fn: Callable[[int], bool] | None = None,
    hwnd_valid_fn: Callable[[int], bool] | None = None,
) -> dict | None:
    """单点收口：仅在 OB 专版开启且存在有效瞬态窗口目标时返回目标 否则返回 None"""
    base_dir = paths.DATA_DIR if data_dir is None else data_dir
    if not test_target_path(base_dir).exists():
        return None
    effective_settings = settings
    if effective_settings is None:
        try:
            import app_settings

            effective_settings = app_settings.load()
        except Exception:  # noqa: BLE001 设置不可读时回退环境变量与冻结态判定
            effective_settings = None
    if not observer_mode.is_ob_edition_enabled(effective_settings, environ=environ, frozen=frozen):
        return None
    return read_test_target(base_dir, pid_alive_fn=pid_alive_fn, hwnd_valid_fn=hwnd_valid_fn)


def _cleanup_owned_targets() -> None:
    with _OWNED_TARGET_LOCK:
        dirs = list(_OWNED_TARGET_DIRS)
        _OWNED_TARGET_DIRS.clear()
    my_pid = os.getpid()
    for base_dir in dirs:
        target = test_target_path(base_dir)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("owner_pid") == my_pid:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass


atexit.register(_cleanup_owned_targets)

_DEFAULT_RUNNER: Mp4ReplayRunner | None = None
_DEFAULT_RUNNER_LOCK = threading.Lock()


def default_runner() -> Mp4ReplayRunner:
    global _DEFAULT_RUNNER
    with _DEFAULT_RUNNER_LOCK:
        if _DEFAULT_RUNNER is None:
            _DEFAULT_RUNNER = Mp4ReplayRunner()
        return _DEFAULT_RUNNER
