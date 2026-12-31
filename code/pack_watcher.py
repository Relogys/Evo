"""把实战采集的开箱帧接到状态机、流水、凭证和独立日志。"""

import sqlite3
import time
from datetime import datetime
from pathlib import Path
from threading import Lock

import game_window
import pack_storage
from evo_log import format_prefix
from pack_counter import PackCounter
from pack_storage import save_receipt_webp
from pack_vision import PackScreenDetector
from paths import LOG_DIR
from storage import APP_VERSION

PACK_LOG_MAX_BYTES = 1_000_000
PACK_LOG_BACKUPS = 3
HDR_CACHE_SECONDS = 2.0
HDR_PENDING_NOTE = "（Windows HDR 已开启，截屏易过曝；Win+Alt+B 关闭）"
_PACK_LOG_LOCK = Lock()
_PACK_MODULE = Path(__file__).stem


def _append_pack_log(path, now, message, level="INFO", *, mono=None):
    """把开箱日志单独追加写入 logs/packs.log，按 1 MB 轮转且不长期占着文件句柄。"""
    path = Path(path)
    with _PACK_LOG_LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if path.is_file() and path.stat().st_size >= PACK_LOG_MAX_BYTES:
                    # 先移走活动日志：若它正被跟读占用则直接跳过，绝不误删旧归档。
                    staging = path.with_name(f"{path.name}.rotating")
                    path.replace(staging)
                    try:
                        for i in range(PACK_LOG_BACKUPS - 1, 0, -1):
                            src = path.with_name(f"{path.name}.{i}")
                            dst = path.with_name(f"{path.name}.{i + 1}")
                            if src.is_file():
                                src.replace(dst)
                        staging.replace(path.with_name(f"{path.name}.1"))
                    except OSError:
                        if staging.is_file() and not path.exists():
                            staging.replace(path)
            except OSError:
                # Windows 上跟读日志的程序可能拦住改名，继续追加到当前文件。
                pass
            mono_value = time.monotonic() if mono is None else mono
            wall = f"{now:%Y-%m-%d %H:%M:%S}.{now.microsecond // 1000:03d}"
            prefix = format_prefix(mono_value, level=level, module=_PACK_MODULE, wall=wall)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(f"{prefix} {message}\n")
        except OSError:
            pass


class PackWatcher:
    """实战采集的开箱观察器，和对局记录共用引擎与数据库。"""

    def __init__(self, engine, conn, *, folder=None, log_path=None, roi_resolver=None, auto_calibrator=None,
                 hdr_provider=None, clock=time.monotonic):
        self.detector = PackScreenDetector(engine, roi_resolver=roi_resolver, auto_calibrator=auto_calibrator)
        self.counter = PackCounter(self.detector.cfg, self._save)
        self.conn = conn
        self.folder = pack_storage.packs_dir() if folder is None else folder
        self.log_path = LOG_DIR / "packs.log" if log_path is None else Path(log_path)
        self.saved = 0
        self.receipt_info = None
        self._last_trace = None
        self._seen_chooser = False
        self._logged_cold_reward = False
        self._frame_size = None
        self._hdr_provider = hdr_provider or (lambda: game_window.game_hdr_status(look=game_window.game_screen))
        self._clock = clock
        self._hdr_cached = None
        self._hdr_checked_at = None
        self._last_hdr = None
        cal_mode = ("官方优先" if getattr(roi_resolver, "official_first", True) else "自定义优先") if roi_resolver is not None else "默认区域"
        started_at = datetime.now()
        hdr = self._read_hdr(force=True)
        self._last_hdr = hdr
        self._pack_log(started_at, f"开箱计数器已启动，等待进入开箱页面（{cal_mode}）｜HDR {game_window.hdr_label(hdr)}")
        if hdr == game_window.HDR_ON:
            self._pack_log(started_at, "Windows HDR 已开启｜截屏易过曝，可能影响数量/箱型识别（Win+Alt+B 关闭）", level="WARN")

    def _read_hdr(self, *, force=False):
        now_tick = self._clock()
        if not force and self._hdr_cached is not None and self._hdr_checked_at is not None:
            if now_tick - self._hdr_checked_at < HDR_CACHE_SECONDS:
                return self._hdr_cached
        try:
            status = self._hdr_provider()
        except Exception:  # noqa: BLE001 HDR 诊断读取异常绝不中断开箱主流程
            status = game_window.HDR_UNKNOWN
        if status not in game_window.HDR_STATUSES:
            status = game_window.HDR_UNKNOWN
        self._hdr_cached = status
        self._hdr_checked_at = now_tick
        return status

    def _note_hdr_change(self, now):
        status = self._read_hdr()
        if status == self._last_hdr:
            return status
        prev = self._last_hdr
        self._last_hdr = status
        if status == game_window.HDR_ON:
            self._pack_log(now, "Windows HDR 已开启｜截屏易过曝，可能影响数量/箱型识别（Win+Alt+B 关闭）", level="WARN")
        elif prev == game_window.HDR_ON and status == game_window.HDR_OFF:
            self._pack_log(now, "Windows HDR 已关闭")
        elif prev == game_window.HDR_ON and status == game_window.HDR_UNKNOWN:
            self._pack_log(now, "Windows HDR 状态未知")
        return status

    @property
    def active(self):
        return self.wait != self.counter.cfg["probe_interval"]

    @property
    def wait(self):
        return self.counter.interval

    def _pack_log(self, now, message, level="INFO"):
        _append_pack_log(self.log_path, now, message, level=level)

    def _trace(self, now, screen, was_chooser, had_transition):
        """只在开箱关键状态变化时写入独立的 logs/packs.log，避免刷屏也不混进 evo.log。"""
        if screen.page == "chooser":
            self._seen_chooser = True
            selected = self.counter.locked if screen.holding else self.counter.selected
            qty = selected.quantity if selected is not None else screen.quantity
            pack_type = selected.pack_type if selected is not None else screen.pack_type
            key = ("chooser", bool(screen.holding), qty, pack_type)
            if key == self._last_trace:
                return
            self._last_trace = key
            if screen.holding:
                desc = f"{qty} × {pack_type}" if qty is not None else f"暂未读到数量（{pack_type}）"
                self._pack_log(now, f"长按开启 {desc}", level="WARN" if qty is None else "INFO")
            elif qty is not None:
                self._pack_log(now, f"选择页 {qty} × {pack_type}")
            elif not was_chooser:
                hint = [f"箱型 {pack_type}"] if pack_type else []
                if self._frame_size:
                    hint.append(f"画面 {self._frame_size[0]}×{self._frame_size[1]}")
                extra = f"，{'，'.join(hint)}" if hint else ""
                hdr = self._note_hdr_change(now)
                self._pack_log(now, f"进入选择页（暂未读到数量{extra}）｜HDR {game_window.hdr_label(hdr)}", level="WARN")
            return
        if was_chooser:
            if screen.page == "outside":
                self._last_trace = ("outside",)
                self._pack_log(now, "离开选择页，已取消本次选择")
                return
            if self.counter.transition is not None:
                sel = self.counter.transition.selection
                desc = f"已锁定 {sel.quantity} × {sel.pack_type}" if sel is not None else "未锁定数量"
                self._last_trace = ("transition", desc)
                self._pack_log(now, f"离开选择页进入动画（{desc}）", level="WARN" if sel is None else "INFO")
                return
        if screen.page in ("batch", "single"):
            if not self._seen_chooser and not self._logged_cold_reward:
                self._logged_cold_reward = True
                self._pack_log(now, "本次采集尚未进入选择页")
            remaining = screen.remaining if screen.page == "single" else None
            label = screen.single_label if screen.page == "single" else None
            key = ("reward", screen.page, label, remaining)
            if remaining is None and label is None and self._last_trace and self._last_trace[:2] == key[:2]:
                return
            if key != self._last_trace:
                self._last_trace = key
                kind = "多包" if screen.page == "batch" else "单包"
                parts = []
                if label is not None:
                    parts.append(label)
                if remaining is not None:
                    parts.append(f"剩余 {remaining}")
                suffix = f"（{'，'.join(parts)}）" if parts else ""
                self._pack_log(now, f"识别到{kind}奖励页{suffix}")
        elif screen.page == "other" and not had_transition and self._last_trace not in (None, ("other",)):
            self._last_trace = ("other",)

    def update(self, frame, now, player_name=None, *, account_id=None, resolve_account=None, tick=None, in_match=False,
               screen=None, season_importing=False):
        if in_match or screen not in (None, "lobby") or season_importing:
            if (self.active or self.counter.pending is not None or self.counter.pending_extra
                    or (in_match and self.counter.latched is not None)):
                self.counter.interrupt(defer_save=True, clear_latch=in_match)
                self._last_trace = None
            return
        if screen == "lobby":
            # 大厅由实战采集认定，直接结束开箱选择。
            if (self.active or self.counter.pending is not None or self.counter.pending_extra
                    or self.counter.latched is not None):
                self.finish(now)
            return
        try:
            if frame is not None and hasattr(frame, "shape") and len(frame.shape) >= 2:
                self._frame_size = (int(frame.shape[1]), int(frame.shape[0]))
            self._note_hdr_change(now)
            was_chooser = self.counter.chooser
            had_transition = self.counter.transition is not None
            detected = self.detector.read(frame, single_hint=self.counter.chaining_single)
            batch = self.counter.observe(detected, now.timestamp() if tick is None else tick, frame,
                                         mark_heirloom=lambda batch_id: self._mark_heirloom(batch_id, frame, now))
            if batch is not None:
                if account_id is None and callable(resolve_account):
                    try:
                        account_id = resolve_account()
                    except (OSError, sqlite3.Error) as err:
                        # 解析账号失败留空 不阻断当前批次元数据写入
                        account_id = None
                        self._pack_log(now, f"解析开箱账号失败：{err}", level="WARN")
                # 奖励稳定后再写 沿用确认这次开箱时认到的账号
                self.receipt_info = now, player_name, account_id
            self._trace(now, detected, was_chooser, had_transition)
        except (OSError, sqlite3.Error) as err:
            self._pack_log(now, f"保存开箱记录失败：{err}", level="ERROR")

    def finish(self, now):
        try:
            self.counter.finish()
            self._last_trace = None
        except (OSError, sqlite3.Error) as err:
            self._pack_log(now, f"保存开箱记录失败：{err}", level="ERROR")

    def _save(self, batch, reward_frame, quantity_frame):
        if self.receipt_info is not None:
            recorded_at, player_name, account_id = self.receipt_info
        else:
            # 异常空值兜底 不换算单调时钟 tick 避免错乱壁钟时间
            recorded_at, player_name, account_id = datetime.now(), None, None
        # 凭证编码与落盘留在写事务外 避免持 SQLite 写锁做图像压缩与磁盘 IO
        qty_shot = save_receipt_webp(quantity_frame, self.folder)
        reward_shot = save_receipt_webp(reward_frame, self.folder)
        reason = batch.reason
        if batch.status == "pending" and self._read_hdr() == game_window.HDR_ON:
            if reason and "Windows HDR" not in reason:
                reason = f"{reason}{HDR_PENDING_NOTE}"
            elif not reason:
                reason = HDR_PENDING_NOTE.strip("（）")
        batch_id = pack_storage.insert_pack_batch(
            self.conn, batch.quantity, batch.pack_type, status=batch.status, reason=reason,
            qty_shot=qty_shot, reward_shot=reward_shot, recorded_at=recorded_at, player_name=player_name,
            account_id=account_id, heirloom=batch.heirloom, app_version=APP_VERSION,
        )
        # 事务提交后再清空 保证锁冲突重试时沿用原批次元数据
        # 补记先于当前包入库，两者共用确认时的账号和时间，当前包提交成功后再清空。
        extra = bool(self.counter.pending_extra and self.counter.pending_extra[0].batch is batch)
        if not extra:
            self.receipt_info = None
        self.saved += 1
        kind = "多包" if batch.kind == "batch" else "单包"
        shots = "+".join(name for name, ok in (("数量图", bool(qty_shot)), ("奖励图", bool(reward_shot))) if ok) or "无截图"
        acct = f"｜账号 #{account_id}" if account_id is not None else ""
        if extra:
            self._pack_log(recorded_at, f"库存核账：{reason}{acct}",
                           level="INFO" if batch.status == "confirmed" else "WARN")
        if batch.status == "confirmed":
            self._pack_log(recorded_at, f"已记账：+{batch.quantity} {batch.pack_type}（{kind}，已确认，凭证：{shots}）{acct}")
        else:
            quantity = f"+{batch.quantity} " if batch.quantity is not None else ""
            self._pack_log(recorded_at, f"待核对：{quantity}{batch.pack_type}（{kind}）— {reason}（凭证：{shots}）{acct}",
                           level="WARN")
        if batch.heirloom:
            self._log_heirloom(recorded_at, batch.status, batch.pack_type)
        return batch_id

    def _mark_heirloom(self, batch_id, frame, now):
        # 凭证编码与落盘留在写事务外 避免持 SQLite 写锁做图像压缩与磁盘 IO
        reward_shot = save_receipt_webp(frame, self.folder)
        with pack_storage.pack_transaction(self.conn):
            if not pack_storage.mark_pack_heirloom(self.conn, batch_id, reward_shot):
                return
            row = pack_storage.get_pack_batch(self.conn, batch_id)
        self._log_heirloom(now, row["status"], row["pack_type"])

    def _log_heirloom(self, now, status, pack_type):
        if status != "confirmed":
            message = "待核对，暂不重置保底进度"
        elif pack_storage.is_spark_pack(pack_type):
            message = "保底进度已重置"
        else:
            message = "该箱型不计入保底，进度未重置"
        self._pack_log(now, f"开出传家宝碎片，{message}", level="WARN" if status != "confirmed" else "INFO")
