"""无第三方依赖的最小 RFC 6455 WebSocket（wss://）客户端：供抖音和 Twitch 后台弹幕模块共用。

仅使用 Python 标准库实现 TLS 建连、HTTP 101 升级握手、客户端掩码帧编码、单帧限流解码、
ping 自动回 pong、关闭帧处理与分片重组，供上层按平台映射错误文案与消息语义。
"""

import base64
import os
import socket
import ssl
import struct
import urllib.parse

DEFAULT_MAX_FRAME = 4 * 1024 * 1024


class WebSocketError(Exception):
    """WebSocket 地址无效、握手失败、对端关闭或单帧/消息超限。"""

    def __init__(self, message, *, kind="", status=""):
        super().__init__(message)
        self.kind = kind
        self.status = status


def encode_frame(payload, opcode=2, mask=None):
    """客户端发的一帧（必须带掩码）。"""
    mask = os.urandom(4) if mask is None else mask
    size = len(payload)
    if size < 126:
        head = bytes([0x80 | opcode, 0x80 | size])
    elif size < 65536:
        head = bytes([0x80 | opcode, 0x80 | 126]) + struct.pack(">H", size)
    else:
        head = bytes([0x80 | opcode, 0x80 | 127]) + struct.pack(">Q", size)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def take_frame(buffer, max_frame=DEFAULT_MAX_FRAME):
    """缓冲区开头够一帧就取出来：返回 (是不是最后一片, 操作码, 内容, 剩下的)；不够返回 None。太大抛 WebSocketError。"""
    if len(buffer) < 2:
        return None
    size, at = buffer[1] & 0x7F, 2
    if size == 126:
        if len(buffer) < 4:
            return None
        size, at = struct.unpack(">H", buffer[2:4])[0], 4
    elif size == 127:
        if len(buffer) < 10:
            return None
        size, at = struct.unpack(">Q", buffer[2:10])[0], 10
    if size > max_frame:
        raise WebSocketError("弹幕服务器发来的一帧太大", kind="frame_too_large")
    masked = bool(buffer[1] & 0x80)
    end = at + (4 if masked else 0) + size
    if len(buffer) < end:
        return None
    data = buffer[at + (4 if masked else 0):end]
    if masked:
        mask = buffer[at:at + 4]
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return bool(buffer[0] & 0x80), buffer[0] & 0x0F, bytes(data), buffer[end:]


class WebSocketClient:
    """只够用的 wss:// 客户端：建连、握手、发帧、poll() 收齐指定 opcode 的消息并自动回 pong。"""

    def __init__(
        self,
        url,
        headers=None,
        *,
        timeout=10,
        connect=None,
        raw_connect=None,
        include_port_in_host=True,
        expected_opcode=2,
        max_frame=DEFAULT_MAX_FRAME,
    ):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "wss" or not parts.hostname:
            raise WebSocketError("WebSocket 地址不对", kind="url")
        port = parts.port or 443
        headers = headers or {}
        self.expected_opcode = expected_opcode
        self.max_frame = max_frame
        self.sock = None
        if connect is not None:
            self.sock = connect(parts.hostname, port)
        else:
            opener = raw_connect or (lambda host, target_port, to: socket.create_connection((host, target_port), timeout=to))
            raw = opener(parts.hostname, port, timeout)
            try:
                self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname)
            except OSError:
                raw.close()
                raise
        try:
            self.sock.settimeout(timeout)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            host_header = f"{parts.hostname}:{port}" if include_port_in_host and port != 443 else parts.hostname
            lines = [
                f"GET {path} HTTP/1.1",
                f"Host: {host_header}",
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {key}",
                "Sec-WebSocket-Version: 13",
                *[f"{name}: {value}" for name, value in headers.items()],
                "",
                "",
            ]
            self.sock.sendall("\r\n".join(lines).encode("utf-8"))
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = self.sock.recv(4096)
                if not chunk or len(head) > 65536:
                    break
                head += chunk
        except OSError:
            self.close()
            raise
        status = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        if " 101 " not in status + " ":
            self.close()
            raise WebSocketError(f"WebSocket 握手失败（{status[:60] or '没有回话'}）", kind="handshake", status=status)
        self.buffer = head.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in head else b""
        self._pieces, self._opcode = b"", None

    def send(self, payload, opcode=2):
        self.sock.sendall(encode_frame(payload, opcode))

    def poll(self, wait=1.0):
        """最多等 wait 秒，返回收齐的原始消息 [字节, ...]。对面关了或超限抛 WebSocketError，网络错误抛 OSError。"""
        try:
            self.sock.settimeout(wait)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WebSocketError("WebSocket 连接已关闭", kind="closed")
            self.buffer += chunk
        except (socket.timeout, ssl.SSLWantReadError):
            pass
        out = []
        while True:
            found = take_frame(self.buffer, max_frame=self.max_frame)
            if found is None:
                return out
            final, opcode, data, self.buffer = found
            if opcode == 9:  # ping 回 pong
                self.send(data, 10)
            elif opcode == 8:
                raise WebSocketError("WebSocket 连接已关闭", kind="closed")
            elif opcode in (0, 1, 2):
                self._opcode = opcode or self._opcode
                self._pieces += data
                if len(self._pieces) > self.max_frame:
                    raise WebSocketError("弹幕服务器发来的一条消息太大", kind="message_too_large")
                if final:
                    if self._opcode == self.expected_opcode:
                        out.append(self._pieces)
                    self._pieces, self._opcode = b"", None

    def close(self):
        if self.sock is None:
            return
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001, S110
            pass
