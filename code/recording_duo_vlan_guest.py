"""虚拟局域网直连访客端 Keep-Alive TLS 指纹固定会话 双向分段流与单槽位管理器"""

from __future__ import annotations

import atexit
import hashlib
import json
import secrets
import socket
import ssl
import threading
import time
from pathlib import Path

import recording_duo_ext
import recording_duo_vlan_stream as stream_mod
import recording_room_media as media
import recording_share_pack
from recording_duo_vlan_net import (
    DIAGNOSTIC_MESSAGES,
    HEARTBEAT_INTERVAL,
    MAX_JSON_BYTES,
    MAX_PART_BYTES,
    VALID_SYNC_ACTIONS,
    VlanError,
    _default_sync,
    _is_finite_number,
    _read_http_response_head,
    _safe_name,
    _safe_shutdown_close,
    parse_invite,
    sanitize_vlan_meta,
    validate_sync_fields,
)

_POOL_MAX = 3
_POOL_IDLE_TTL = 12.0


class GuestSession:
    """访客端 Keep-Alive TLS 指纹固定直连会话 双向分段边传边播零落盘"""

    role = "guest"

    def __init__(
        self,
        invite_code: str,
        *,
        name: str = "队友",
        allow_loopback: bool = False,
        connect_timeout: float = 6.0,
        heartbeat_interval: float = HEARTBEAT_INTERVAL,
        scope=None,
    ):
        parsed = parse_invite(invite_code, allow_loopback=allow_loopback)
        self.ip = parsed["ip"]
        self.port = int(parsed["port"])
        self.fingerprint = parsed["fingerprint"]
        self._token = parsed["token"]
        self._guest_name = _safe_name(name, "队友")
        self._connect_timeout = max(0.5, float(connect_timeout))
        self._heartbeat_interval = max(0.2, float(heartbeat_interval))
        self.scope = scope

        self._ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self._ssl_ctx.check_hostname = False
        self._ssl_ctx.verify_mode = ssl.CERT_NONE

        self._lock = threading.Lock()
        self._closed_event = threading.Event()
        self._active_sockets: set = set()
        self._pool: list[tuple[ssl.SSLSocket, float]] = []
        self._connect_count = 0
        self._reused_count = 0
        self._heartbeat_thread: threading.Thread | None = None
        self._want_thread: threading.Thread | None = None
        self._stream = stream_mod.StreamController(cancel_event=self._closed_event)

        self._state = "init"
        self._close_reason: str | None = None
        self._guest_id: str | None = None
        self._expires_at: float | None = None
        self._host_ready = self._guest_ready = False
        self._host_meta: dict | None = None
        self._host_duration: float | None = None
        self._host_audio = False
        self._host_audio_note = ""
        self._guest_meta: dict | None = None
        self._guest_duration: float | None = None
        self._guest_audio = False
        self._guest_audio_note = ""
        self._host_gen = 0
        self._guest_gen = 0
        self._sync = _default_sync()

    def _track_socket(self, sock) -> None:
        with self._lock:
            closed = self._closed_event.is_set()
            if not closed:
                self._active_sockets.add(sock)
        if closed:
            _safe_shutdown_close(sock)
            raise VlanError(DIAGNOSTIC_MESSAGES["closed"], code="closed")

    def _untrack_socket(self, sock) -> None:
        with self._lock:
            self._active_sockets.discard(sock)

    def _open_pinned_socket(self, *, timeout: float | None = None):
        eff_timeout = self._connect_timeout if timeout is None else float(timeout)
        raw_sock = tls_sock = None
        try:
            raw_sock = socket.create_connection((self.ip, self.port), timeout=eff_timeout)
            raw_sock.settimeout(eff_timeout)
            tls_sock = self._ssl_ctx.wrap_socket(raw_sock, server_hostname=self.ip)
            raw_sock = None
            # 发送任何 HTTP 字节或口令前先严格比对 SHA-256 证书指纹
            peer_der = tls_sock.getpeercert(binary_form=True) or b""
            actual_fp = hashlib.sha256(peer_der).hexdigest()
            if not secrets.compare_digest(actual_fp, self.fingerprint):
                _safe_shutdown_close(tls_sock)
                raise VlanError(DIAGNOSTIC_MESSAGES["fingerprint_mismatch"], code="fingerprint_mismatch")
            with self._lock:
                self._connect_count += 1
            return tls_sock
        except VlanError:
            raise
        except (socket.timeout, TimeoutError):
            for s in (tls_sock, raw_sock):
                if s is not None:
                    _safe_shutdown_close(s)
            raise VlanError(DIAGNOSTIC_MESSAGES["timeout"], code="timeout") from None
        except OSError:
            for s in (tls_sock, raw_sock):
                if s is not None:
                    _safe_shutdown_close(s)
            raise VlanError(DIAGNOSTIC_MESSAGES["refused"], code="refused") from None

    def _acquire_socket(self, *, timeout: float | None = None) -> tuple[ssl.SSLSocket, bool]:
        now = time.monotonic()
        stale: list = []
        chosen = None
        with self._lock:
            while self._pool:
                sock, ts = self._pool.pop()
                if now - ts <= _POOL_IDLE_TTL and not self._closed_event.is_set():
                    chosen = sock
                    self._reused_count += 1
                    break
                stale.append(sock)
        for sock in stale:
            self._untrack_socket(sock)
            _safe_shutdown_close(sock)
        if chosen is not None:
            try:
                chosen.settimeout(self._connect_timeout if timeout is None else float(timeout))
                return chosen, True
            except OSError:
                self._untrack_socket(chosen)
                _safe_shutdown_close(chosen)
        sock = self._open_pinned_socket(timeout=timeout)
        self._track_socket(sock)
        return sock, False

    def _release_socket(self, sock, *, reusable: bool) -> None:
        if reusable:
            with self._lock:
                if not self._closed_event.is_set() and len(self._pool) < _POOL_MAX:
                    self._pool.append((sock, time.monotonic()))
                    return
        self._untrack_socket(sock)
        _safe_shutdown_close(sock)

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        paced: bool = False,
        timeout: float | None = None,
        max_bytes: int | None = MAX_JSON_BYTES,
    ) -> tuple[int, dict[str, str], bytes]:
        with self._lock:
            token, closed = self._token, self._closed_event.is_set()
        if closed or not token:
            raise VlanError(DIAGNOSTIC_MESSAGES["closed"], code="closed")
        for attempt in range(2):
            sock, reused = self._acquire_socket(timeout=timeout)
            keep_sock = False
            body_too_large = False
            try:
                req_headers = {
                    "Host": f"{self.ip}:{self.port}",
                    "Authorization": f"Bearer {token}",
                    "Connection": "keep-alive",
                }
                if headers:
                    req_headers.update(headers)
                if body is not None:
                    req_headers["Content-Length"] = str(len(body))
                head = f"{method} {path} HTTP/1.1\r\n" + "".join(
                    f"{k}: {v}\r\n" for k, v in req_headers.items()
                ) + "\r\n"
                sock.sendall(head.encode("latin-1"))
                if body:
                    if paced:
                        self._stream.pacer.write_paced(sock.sendall, body, self._closed_event)
                    else:
                        sock.sendall(body)
                status, resp_headers, leftover = _read_http_response_head(sock)
                cl_raw = resp_headers.get("content-length")
                chunks, total = ([leftover] if leftover else []), len(leftover)
                if method == "HEAD":
                    data = b""
                elif cl_raw is not None and cl_raw.isdigit():
                    target = int(cl_raw)
                    if max_bytes is not None and (target > max_bytes or total > max_bytes):
                        body_too_large = True
                        raise VlanError("对方响应体过大，已断开连接。", code="refused")
                    while total < target:
                        chunk = sock.recv(min(32768, target - total))
                        if not chunk:
                            break
                        total += len(chunk)
                        if max_bytes is not None and total > max_bytes:
                            body_too_large = True
                            raise VlanError("对方响应体过大，已断开连接。", code="refused")
                        chunks.append(chunk)
                    if total < target:
                        raise OSError("Incomplete response body")
                    data = b"".join(chunks)
                else:
                    if max_bytes is not None and total > max_bytes:
                        body_too_large = True
                        raise VlanError("对方响应体过大，已断开连接。", code="refused")
                    while True:
                        chunk = sock.recv(32768)
                        if not chunk:
                            break
                        total += len(chunk)
                        if max_bytes is not None and total > max_bytes:
                            body_too_large = True
                            raise VlanError("对方响应体过大，已断开连接。", code="refused")
                        chunks.append(chunk)
                    data = b"".join(chunks)
                conn_hdr = resp_headers.get("connection", "").lower()
                keep_sock = cl_raw is not None and cl_raw.isdigit() and "close" not in conn_hdr
                return status, resp_headers, data
            except VlanError:
                # 明确触发响应体超限保护时直接断连抛出 不对复用连接重复发起二次请求
                if reused and attempt == 0 and not body_too_large and not self._closed_event.is_set():
                    continue
                raise
            except (socket.timeout, TimeoutError):
                raise VlanError(DIAGNOSTIC_MESSAGES["timeout"], code="timeout") from None
            except OSError:
                if reused and attempt == 0 and not self._closed_event.is_set():
                    continue
                raise VlanError(DIAGNOSTIC_MESSAGES["refused"], code="refused") from None
            finally:
                self._release_socket(sock, reusable=keep_sock)
        raise VlanError(DIAGNOSTIC_MESSAGES["refused"], code="refused")

    def _request_json(self, method: str, path: str, payload: dict | None = None, *, timeout: float | None = None) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json; charset=utf-8"} if body is not None else None
        status, _resp_headers, data = self._request_raw(
            method, path, body=body, headers=headers, timeout=timeout, max_bytes=MAX_JSON_BYTES,
        )
        parsed = {}
        if data:
            try:
                parsed = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                parsed = {}
        if 200 <= status < 300:
            return parsed if isinstance(parsed, dict) else {"ok": True}
        code = str(parsed.get("code") or "") if isinstance(parsed, dict) else ""
        message = str(parsed.get("error") or "") if isinstance(parsed, dict) else ""
        if not code:
            code = "unauthorized" if status == 401 else ("denied" if status == 403 else ("busy" if status == 503 else "not_ready"))
        raise VlanError(message or DIAGNOSTIC_MESSAGES.get(code), code=code)

    def _apply_state_snapshot(self, snap: dict) -> None:
        new_host_gen = None
        pause_flag = None
        pause_by = ""
        cap_val = None
        with self._lock:
            if self._state == "closed":
                return
            if isinstance(snap.get("state"), str):
                self._state = snap["state"]
            if "host_ready" in snap:
                self._host_ready = bool(snap["host_ready"])
            if "guest_ready" in snap:
                self._guest_ready = bool(snap["guest_ready"])
            if snap.get("host_meta") is not None:
                try:
                    self._host_meta = sanitize_vlan_meta(snap["host_meta"])
                except VlanError:
                    self._host_meta = None
            if snap.get("host_duration") is not None and _is_finite_number(snap["host_duration"]):
                self._host_duration = round(float(snap["host_duration"]), 3)
            if "host_audio" in snap:
                self._host_audio = bool(snap["host_audio"])
            if "host_audio_note" in snap:
                self._host_audio_note = str(snap["host_audio_note"] or "")
            if isinstance(snap.get("host_gen"), int) and snap["host_gen"] != self._host_gen:
                self._host_gen = snap["host_gen"]
                new_host_gen = self._host_gen
            if isinstance(snap.get("guest_gen"), int):
                self._guest_gen = snap["guest_gen"]
            if "pause_transfer" in snap:
                pause_flag = bool(snap["pause_transfer"])
                pause_by = str(snap.get("pause_by") or "")
            if snap.get("cap_mbps") is not None and _is_finite_number(snap["cap_mbps"]):
                cap_val = float(snap["cap_mbps"])
            if isinstance(snap.get("sync"), dict):
                self._sync = dict(snap["sync"])
            if snap.get("expires_at") is not None and _is_finite_number(snap["expires_at"]):
                self._expires_at = float(snap["expires_at"])
            if snap.get("close_reason"):
                self._close_reason = str(snap["close_reason"])
        if new_host_gen is not None:
            self._stream.set_peer_gen(new_host_gen)
        if cap_val is not None and cap_val != self._stream.pacer.cap_mbps:
            self._stream.set_cap(cap_val)
        if pause_flag is not None and pause_flag != self._stream.is_paused():
            self._stream.set_pause(pause_flag, by=pause_by)

    def _heartbeat_loop(self) -> None:
        failures = 0
        while not self._closed_event.wait(self._heartbeat_interval):
            try:
                snap = self._request_json("GET", "/vlan/state", timeout=min(self._connect_timeout, 5.0))
                failures = 0
                self._apply_state_snapshot(snap)
                if snap.get("state") == "closed":
                    self.close(reason=str(snap.get("close_reason") or "closed"), notify_host=False)
                    break
            except VlanError as exc:
                if exc.code in ("unauthorized", "locked", "denied", "fingerprint_mismatch", "closed"):
                    self.close(reason=exc.code, notify_host=False)
                    break
                failures += 1
                if failures >= 3:
                    self.close(reason=exc.code or "timeout", notify_host=False)
                    break

    def _want_worker_loop(self) -> None:
        """出站长轮询领取房主点单 按单在内存编完 1 段后经令牌桶推回房主内存缓存"""
        last_seq = 0
        while not self._closed_event.is_set():
            with self._lock:
                ready = self._state == "ready" and self._guest_ready
            if not ready:
                self._closed_event.wait(0.25)
                continue
            try:
                res = self._request_json("GET", f"/vlan/want?after={last_seq}&wait=4", timeout=10.0)
            except VlanError as exc:
                if exc.code in ("unauthorized", "locked", "denied", "closed"):
                    break
                self._closed_event.wait(0.3)
                continue
            if res.get("cap_mbps") is not None and _is_finite_number(res["cap_mbps"]):
                if float(res["cap_mbps"]) != self._stream.pacer.cap_mbps:
                    self._stream.set_cap(float(res["cap_mbps"]))
            if "pause_transfer" in res and bool(res["pause_transfer"]) != self._stream.is_paused():
                self._stream.set_pause(bool(res["pause_transfer"]), by="host")
            seq = int(res.get("seq") or 0)
            want = res.get("want")
            if not isinstance(want, dict) or res.get("pause_transfer"):
                if seq > last_seq:
                    last_seq = seq
                continue
            last_seq = max(last_seq, int(want.get("seq") or seq))
            gen = int(want.get("gen") or 0)
            index = int(want.get("index") or 0)
            rate = int(want.get("rate") or 1500)
            serial = int(want.get("serial") or 0)
            try:
                part = self._stream.get_local_part(gen, index, rate=rate, serial=serial or None)
                status, _hdrs, _body = self._request_raw(
                    "PUT",
                    f"/vlan/part/guest?gen={gen}&index={index}&rate={rate}&serial={serial}",
                    body=part["bytes"],
                    headers={"Content-Type": "video/mp4", "X-Part-Hash": part["hash"]},
                    paced=True,
                    timeout=30.0,
                    max_bytes=MAX_JSON_BYTES,
                )
                if status >= 400 and status not in (409,):
                    raise VlanError("推送分段给房主失败。", code="refused")
            except VlanError as exc:
                if exc.code in ("closed", "paused", "not_ready"):
                    continue
                try:
                    self._request_json("POST", "/vlan/part/guest-error", {"error": exc.message}, timeout=4.0)
                except VlanError:
                    pass

    def connect(self) -> dict:
        """完成证书指纹校验并向房主提交加入请求 随后启动后台心跳与出站接单线程"""
        res = self._request_json("POST", "/vlan/join", {"name": self._guest_name})
        with self._lock:
            self._state = str(res.get("state") or "pending_approval")
            self._guest_id = str(res.get("guest_id") or "")
            if res.get("expires_at") is not None and _is_finite_number(res["expires_at"]):
                self._expires_at = float(res["expires_at"])
        self._heartbeat_thread = threading.Thread(target=self._heartbeat_loop, name="evo-duo-vlan-hb", daemon=True)
        self._want_thread = threading.Thread(target=self._want_worker_loop, name="evo-duo-vlan-want", daemon=True)
        self._heartbeat_thread.start()
        self._want_thread.start()
        return self.status()

    def confirm_clip(
        self,
        path,
        duo_meta: dict,
        duration: float,
        *,
        clip_start: float = 0.0,
        ffmpeg: str | None = None,
        game_track: int | None = None,
        has_audio: bool | None = None,
        audio_note: str = "",
        encoder: media.SegmentEncoder | None = None,
    ) -> dict:
        """确认或切换访客本端片段 零整片上传 立即进入边传边播"""
        clean_meta = sanitize_vlan_meta(duo_meta)
        if not _is_finite_number(duration) or not (
            recording_share_pack.MIN_CLIP_SECONDS <= float(duration) <= recording_share_pack.MAX_CLIP_SECONDS
        ):
            raise VlanError(DIAGNOSTIC_MESSAGES["invalid_clip"], code="invalid_clip")
        enc = encoder
        if enc is None:
            clip_path = Path(path)
            if not clip_path.is_file():
                raise VlanError(DIAGNOSTIC_MESSAGES["invalid_clip"], code="invalid_clip")
            try:
                enc = media.SegmentEncoder(
                    ffmpeg, clip_path, clip_start=clip_start, clip_duration=float(duration),
                    game_track=game_track, cancel=self._closed_event,
                )
            except media.SegmentError as exc:
                raise VlanError(str(exc), code="invalid_clip") from None
        audio_flag = bool(has_audio) if has_audio is not None else (getattr(enc, "game_track", None) is not None)
        note = str(audio_note or ("仅传纯净游戏声" if audio_flag else "无独立游戏轨，已默认静音防泄语音/音乐"))[:64]
        with self._lock:
            state = self._state
        if state == "pending_approval":
            self._apply_state_snapshot(self._request_json("GET", "/vlan/state"))
            with self._lock:
                state = self._state
        if state not in ("approved", "ready"):
            raise VlanError("房主尚未同意连接或会话已关闭。", code="not_ready")
        res = self._request_json(
            "POST",
            "/vlan/guest-meta",
            {"meta": clean_meta, "duration": round(float(duration), 3), "has_audio": audio_flag, "audio_note": note},
        )
        guest_gen = int(res.get("guest_gen") or 1)
        self._stream.set_local_encoder(guest_gen, enc)
        with self._lock:
            if self._state == "closed":
                raise VlanError(DIAGNOSTIC_MESSAGES["closed"], code="closed")
            self._guest_gen = guest_gen
            self._guest_meta = clean_meta
            self._guest_duration = round(float(duration), 3)
            self._guest_audio = audio_flag
            self._guest_audio_note = note
            self._guest_ready = True
        self._apply_state_snapshot(self._request_json("GET", "/vlan/state"))
        return self.status()

    def get_guest_part(self, gen: int, index: int, *, rate: int = 1500, serial: int | None = None) -> dict:
        with self._lock:
            if self._state != "ready":
                raise VlanError(DIAGNOSTIC_MESSAGES["not_ready"], code="not_ready")
        return self._stream.get_local_part(gen, index, rate=rate, serial=serial)

    def get_host_part(self, gen: int, index: int, *, rate: int = 1500, serial: int = 0) -> dict:
        """从房主单端口拉取 1 个 fMP4 分段 存入访客内存缓存零落盘"""
        with self._lock:
            if self._state != "ready":
                raise VlanError(DIAGNOSTIC_MESSAGES["not_ready"], code="not_ready")
        cached = self._stream.peer_cache.get(gen, index)
        if cached is not None:
            return cached
        if self._stream.is_paused():
            raise VlanError(DIAGNOSTIC_MESSAGES["paused"], code="paused")
        status, resp_headers, data = self._request_raw(
            "GET",
            f"/vlan/part/host?gen={int(gen)}&index={int(index)}&rate={int(rate)}&serial={int(serial)}",
            timeout=30.0,
            max_bytes=MAX_PART_BYTES,
        )
        if not (200 <= status < 300):
            parsed = {}
            if data:
                try:
                    parsed = json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    parsed = {}
            code = str(parsed.get("code") or ("paused" if status == 409 else "not_ready"))
            raise VlanError(str(parsed.get("error") or DIAGNOSTIC_MESSAGES.get(code)), code=code)
        expected_hash = (resp_headers.get("x-part-hash") or "").strip()
        if not media.validate_fmp4(data):
            raise VlanError("收到无效的房主分段数据。", code="invalid_clip")
        digest = hashlib.sha256(data).hexdigest()
        if expected_hash and digest != expected_hash.lower():
            raise VlanError("房主分段校验和不匹配。", code="invalid_clip")
        part = {
            "gen": int(gen),
            "index": int(index),
            "rate": int(resp_headers.get("x-part-rate") or rate),
            "serial": int(serial),
            "size": len(data),
            "hash": digest,
            "audio": resp_headers.get("x-part-audio") == "1",
            "bytes": data,
        }
        self._stream.peer_cache.put(gen, index, part)
        return part

    def update_control(self, *, pause_transfer: bool | None = None, cap_mbps: float | None = None) -> dict:
        payload: dict = {}
        if pause_transfer is not None:
            payload["pause_transfer"] = bool(pause_transfer)
        if cap_mbps is not None:
            payload["cap_mbps"] = float(cap_mbps)
        res = self._request_json("POST", "/vlan/control", payload)
        if cap_mbps is not None:
            self._stream.set_cap(float(cap_mbps))
        if pause_transfer is not None:
            self._stream.set_pause(bool(pause_transfer), by="guest")
        return res

    def send_sync(self, action: str, *, pos=None, rate=None, offset=None, start=None, length=None) -> dict:
        """向房主发送同步控制指令"""
        act = str(action or "").strip()
        if act not in VALID_SYNC_ACTIONS:
            raise VlanError("不支持的同步操作。", code="invalid_clip")
        if act == "leave":
            self.close(reason="guest_left", notify_host=True)
            return self.status()["sync"]
        validate_sync_fields(pos=pos, rate=rate, offset=offset, start=start, length=length)
        payload: dict = {"action": act}
        for key, val in (("pos", pos), ("rate", rate), ("offset", offset), ("start", start), ("length", length)):
            if val is not None:
                payload[key] = float(val)
        res = self._request_json("POST", "/vlan/sync", payload)
        if isinstance(res.get("sync"), dict):
            with self._lock:
                self._sync = dict(res["sync"])
            return dict(res["sync"])
        return self.status()["sync"]

    def status(self) -> dict:
        with self._lock:
            stream_snap = self._stream.snapshot()
            return {
                "active": self._state != "closed",
                "role": "guest",
                "state": self._state,
                "ip": self.ip,
                "port": self.port,
                "label": "",
                "expires_at": self._expires_at,
                "host_ready": self._host_ready,
                "guest_ready": self._guest_ready,
                "host_meta": dict(self._host_meta) if self._host_meta is not None else None,
                "guest_meta": dict(self._guest_meta) if self._guest_meta is not None else None,
                "host_duration": self._host_duration,
                "guest_duration": self._guest_duration,
                "host_audio": self._host_audio,
                "host_audio_note": self._host_audio_note,
                "guest_audio": self._guest_audio,
                "guest_audio_note": self._guest_audio_note,
                "host_gen": self._host_gen,
                "guest_gen": self._guest_gen,
                "clip_gen": self._host_gen + self._guest_gen,
                "has_host_meta": bool(self._host_meta and recording_duo_ext.has_valid_started(self._host_meta)),
                "has_guest_meta": bool(self._guest_meta and recording_duo_ext.has_valid_started(self._guest_meta)),
                "pause_transfer": stream_snap["pause_transfer"],
                "pause_by": stream_snap["pause_by"],
                "cap_mbps": stream_snap["cap_mbps"],
                "cache": {"local": stream_snap["local_cache"], "peer": stream_snap["peer_cache"]},
                "connect_count": self._connect_count,
                "reused_count": self._reused_count,
                "sync": dict(self._sync),
                "close_reason": self._close_reason,
                "error_code": self._close_reason if self._state == "closed" else None,
            }

    def close(self, reason: str = "closed", *, notify_host: bool = True) -> None:
        with self._lock:
            already_closed = self._state == "closed"
            should_notify = bool(
                notify_host and not already_closed and self._token
                and self._state in ("pending_approval", "approved", "ready")
            )
            token_snapshot = self._token
        if should_notify and token_snapshot:
            try:
                self._request_json("POST", "/vlan/sync", {"action": "leave"}, timeout=1.5)
            except VlanError:
                pass
        with self._lock:
            if not already_closed:
                self._state, self._close_reason = "closed", str(reason or "closed")
                self._closed_event.set()
            pooled = [sock for sock, _ in self._pool]
            self._pool.clear()
            sockets = list(self._active_sockets | set(pooled))
            self._active_sockets.clear()
            self._host_meta = self._guest_meta = None
            self._host_ready = self._guest_ready = False
            self._token = ""
            threads = [t for t in (self._heartbeat_thread, self._want_thread) if t is not None]
            self._heartbeat_thread = self._want_thread = None
        # 锁外停止转码 关闭所有池化与活跃套接字并等待后台线程退出
        self._stream.close()
        for sock in sockets:
            _safe_shutdown_close(sock)
        for t in threads:
            if threading.current_thread() is not t:
                t.join(timeout=1.5)


class VlanManager:
    """进程级单槽位直连会话管理器 绑定账号作用域并在退出时自动回收"""

    def __init__(self):
        self._lock = threading.Lock()
        self._session = None
        self._scope = None
        atexit.register(self.close, "shutdown")

    def set(self, session, scope) -> None:
        with self._lock:
            old, self._session, self._scope = self._session, session, scope
        if old is not None and old is not session:
            old.close(reason="replaced")

    def get(self, scope=None):
        stale = None
        with self._lock:
            sess, saved_scope = self._session, self._scope
            if sess is None:
                return None
            if scope is not None and saved_scope != scope:
                stale, self._session, self._scope = sess, None, None
        if stale is not None:
            stale.close(reason="account_changed")
            return None
        return sess

    def close(self, reason: str = "closed") -> None:
        with self._lock:
            sess, self._session, self._scope = self._session, None, None
        if sess is not None:
            sess.close(reason=reason)
