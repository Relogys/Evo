"""Twitch 的弹幕转发（只看不发）：开启直播独立代理时，由 Evo 后台经 HTTP 代理连 Twitch 聊天服务器再转给看直播页。

未开启直播独立代理时，Twitch 弹幕照旧由页面直接连 WebSocket（danmaku.py + esports_watch.html）；
开启独立代理后，因为不改系统代理，WebView2 页面自身的 WebSocket 无法走 Evo 单独配的代理，
所以由这里经 watch_proxy.connect_tunnel() 建立 CONNECT 隧道 + TLS + WebSocket 连上 Twitch IRC，
把收到的聊天消息通过 /esports/danmaku-feed/<选手>（SSE）转给看直播页。匿名只读（justinfan），不登录。
"""

import random
import re
import time

import live_status
import watch_proxy
import ws_client

HEARTBEAT = 120    # 秒：隔这么久发一次 IRC PING 保活
SILENCE = 300      # 秒：这么久什么都没收到算断了
MAX_FRAME = 1024 * 1024
MAX_TEXT = 200     # 一条弹幕最多转这么多字
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
ACTION_RE = re.compile(r"^\x01ACTION ([\s\S]*?)\x01?$")


class ChatError(Exception):
    """连不上代理、连不上 Twitch 弹幕服务器或连接断开。"""


def parse_irc_line(line):
    """解析一行 Twitch IRC 消息：
    - PING → ("ping", payload)
    - PRIVMSG → ("msg", text, color)
    - 其他行 → None
    """
    text = str(line or "").strip("\r\n")
    if not text:
        return None
    if text.startswith("PING"):
        payload = text[4:].strip()
        return "ping", (payload or ":tmi.twitch.tv")
    color = ""
    rest = text
    if rest.startswith("@"):
        space = rest.find(" ")
        if space < 0:
            return None
        for tag in rest[1:space].split(";"):
            if tag.startswith("color="):
                candidate = tag[6:]
                if COLOR_RE.fullmatch(candidate):
                    color = candidate
                break
        rest = rest[space + 1:]
    marker = " PRIVMSG #"
    at = rest.find(marker)
    if at < 0:
        return None
    colon = rest.find(" :", at + len(marker))
    if colon < 0:
        return None
    content = rest[colon + 2:]
    action = ACTION_RE.fullmatch(content)
    if action:
        content = action.group(1)
    content = " ".join(content.split())[:MAX_TEXT]
    if not content:
        return None
    return "msg", content, color


class Socket(ws_client.WebSocketClient):
    """经 HTTP 代理 CONNECT 隧道 + TLS 连 Twitch IRC WebSocket；poll() 返回收齐的文本帧列表。"""

    def __init__(self, url, headers=None, proxy_url=None, timeout=10, connect=None):
        try:
            super().__init__(
                url,
                headers,
                timeout=timeout,
                connect=connect,
                raw_connect=lambda host, port, to: watch_proxy.connect_tunnel(host, port, proxy_url=proxy_url, timeout=to),
                include_port_in_host=True,
                expected_opcode=1,
                max_frame=MAX_FRAME,
            )
        except ws_client.WebSocketError as e:
            if e.kind == "url":
                raise ChatError("Twitch 弹幕服务器地址不对") from e
            if e.kind == "handshake":
                raise ChatError(f"Twitch 弹幕服务器没让连（{e.status[:60] or '没有回话'}）") from e
            raise ChatError(str(e)) from e
        except watch_proxy.ProxyError as e:
            raise ChatError(str(e)) from e
        except OSError as e:
            raise ChatError(watch_proxy.describe_error(e, "twitch")) from e

    def send_text(self, text):
        try:
            super().send(str(text).encode("utf-8"), opcode=1)
        except OSError as e:
            raise ChatError(f"和 Twitch 弹幕服务器断开了（{e}）") from e

    def send_pong(self, payload):
        try:
            super().send(payload, opcode=10)
        except OSError as e:
            raise ChatError(f"和 Twitch 弹幕服务器断开了（{e}）") from e

    def poll(self, wait=1.0):
        """最多等 wait 秒，返回收齐的文本消息 [str, ...]。对面关了、断了抛 ChatError。"""
        try:
            frames = super().poll(wait)
        except ws_client.WebSocketError as e:
            if e.kind == "closed":
                raise ChatError("Twitch 弹幕服务器把连接关了") from e
            raise ChatError(str(e)) from e
        except OSError as e:
            raise ChatError(f"和 Twitch 弹幕服务器断开了（{e}）") from e
        return [frame.decode("utf-8", "replace") for frame in frames]


class Feed:
    """一个 Twitch 直播间的代理弹幕流：texts() 一批批给出 {"text", "color"}；close() 断开。"""

    def __init__(self, room, proxy_url=None, open_socket=None, clock=time.monotonic):
        self.room = str(room).lower()
        self.clock = clock
        self.closed, self.socket = False, None
        cfg = live_status.PLATFORMS["twitch"]
        url = cfg.get("danmaku_url")
        if not isinstance(url, str) or not url.startswith("wss://"):
            raise ChatError("Twitch 的弹幕没有开")
        headers = {"User-Agent": cfg["user_agent"], "Origin": cfg.get("origin") or "https://www.twitch.tv"}
        timeout = cfg.get("timeout") or live_status.CONFIG["timeout"]
        if open_socket is not None:
            self.socket = open_socket(url, headers)
        else:
            self.socket = Socket(url, headers, proxy_url=proxy_url, timeout=timeout)

    def texts(self, wait=1.0):
        try:
            nick = f"justinfan{1000 + random.randrange(99000)}"
            self.socket.send_text("CAP REQ :twitch.tv/tags")
            self.socket.send_text("PASS SCHMOOPIIE")
            self.socket.send_text(f"NICK {nick}")
            self.socket.send_text(f"JOIN #{self.room}")
            beat = heard = self.clock()
            while not self.closed:
                frames = self.socket.poll(wait)
                now = self.clock()
                out = []
                for frame in frames:
                    heard = now
                    for line in frame.split("\r\n"):
                        parsed = parse_irc_line(line)
                        if parsed is None:
                            continue
                        if parsed[0] == "ping":
                            self.socket.send_text(f"PONG {parsed[1]}")
                        elif parsed[0] == "msg":
                            item = {"text": parsed[1]}
                            if parsed[2]:
                                item["color"] = parsed[2]
                            out.append(item)
                if now - beat >= HEARTBEAT:
                    self.socket.send_text("PING :evo")
                    beat = now
                if now - heard > SILENCE:
                    raise ChatError("Twitch 弹幕服务器很久没有动静")
                yield out
        finally:
            self.close()

    def close(self):
        self.closed = True
        if self.socket is not None:
            self.socket.close()
