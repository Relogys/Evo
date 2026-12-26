"""用玩家自己的 OBS 录像：录制策略选"OBS"时（2026-11-29 用户要的，见 docs/录像.md"用 OBS 录"）。

只通过 OBS 28 起自带的控制接口（obs-websocket 5：本机的 WebSocket，只连 127.0.0.1）让它开始、停止录制。
OBS 怎么抓画面、什么画质、几条音轨都按玩家自己在 OBS 里的设置；Evo 不碰游戏进程（原则 1）。
- ObsClient：自己写的最小 WebSocket 客户端（RFC 6455，只用标准库，不加依赖）+ obs-websocket 5 的握手、密码、请求
- read_config / find_settings：读 OBS 自己存的控制接口设置（开没开、端口、密码），设置页"从 OBS 读取"用；
  便携版 OBS 的设置在它自己的文件夹里（12-01 玩家 U9FNQT 碰到的），几份设置挨个试，以实际连上为准
- find_exe / running / launch：找 OBS、看开没开、帮玩家打开（看到 Apex 启动时，match_recording）
- ObsRecording：录一局（start / poll / mark / hud_change / since_t0 / finish / abort，内置 OBS 的 obs_engine.EmbeddedRecording 也是它），
  停下以后把 OBS 录的文件原样转成 MP4（只换封装、不重新压缩，画质不变，加 +faststart：剪高光读文件开头的索引），
  存进 Evo 的保存位置（和 Evo 自己录的一样按月份放、旁边同名 .json），转好了删掉 OBS 那边的原文件（用户 11-29 定的）
密码只存在本机的 settings.json（recording_obs），不写进日志、不放回网页。
"""

import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path

import recorder

STRATEGY_KEY = "recording_strategy"  # 录制策略："evo"（默认，Evo 自己用 ffmpeg 录）/ "obs"
STRATEGIES = ("evo", "obs")
CONF_KEY = "recording_obs"  # {"port": 4455, "password": "…", "exe": "…"}：设置页"从 OBS 读取"存的（exe 只在知道时有）
DEFAULT_PORT = 4455
EXE_NAME = "obs64.exe"
EXE_NAMES = (EXE_NAME, "obs32.exe")  # 32 位 OBS 的可执行文件名（2026-12-06：设置里记下的 exe 只认这两个）
CONFIG_FILE = Path("obs-studio") / "plugin_config" / "obs-websocket" / "config.json"  # 在 OBS 的设置文件夹里的位置
EVENTS_OUTPUTS = 1 << 6  # obs-websocket 5 的事件分组：输出（录制开始、停下）
STARTED, STOPPED = "OBS_WEBSOCKET_OUTPUT_STARTED", "OBS_WEBSOCKET_OUTPUT_STOPPED"
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # WebSocket 握手（RFC 6455）
ENABLE_HINT = "在 OBS 里点 工具 → WebSocket 服务器设置，勾上\"开启 WebSocket 服务器\""  # OBS 简体中文界面的原话
FORMAT_NAMES = {"mkv": "MKV", "mp4": "MP4", "hybrid_mp4": "混合 MP4", "fragmented_mp4": "MP4（碎片）", "mov": "MOV",
                "hybrid_mov": "混合 MOV", "fragmented_mov": "MOV（碎片）", "flv": "FLV", "ts": "TS", "m3u8": "M3U8"}


def unlink_with_retry(path, attempts=5, delays=(0.2, 0.4, 0.8, 1.0)):
    """有界退避重试删除原文件，仅捕获 OSError，不在锁内执行磁盘 IO。返回 (removed, last_error)。"""
    target = path if isinstance(path, Path) else Path(path)
    total = max(1, int(attempts))
    last_error = None
    for i in range(total):
        try:
            target.unlink(missing_ok=True)
            return True, None
        except OSError as e:
            last_error = e
            if i + 1 < total and delays:
                delay = delays[min(i, len(delays) - 1)]
                if delay > 0:
                    time.sleep(delay)
    return False, last_error


def strategy(settings):
    """设置里选的录制策略（没选过、乱写的算 Evo）。"""
    value = (settings or {}).get(STRATEGY_KEY)
    return value if value in STRATEGIES else "evo"


def saved_conf(settings):
    """设置里存的 OBS 端口和密码：{"port", "password"}，没读过返回 None。"""
    conf = (settings or {}).get(CONF_KEY)
    if not isinstance(conf, dict):
        return None
    try:
        port = int(conf.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    return {"port": port, "password": str(conf.get("password") or "")}


def _log():
    """写进 Evo 的运行记录（托盘程序的 logger）。"""
    import logging

    return logging.getLogger("evo").info


def _looks_like_obs(exe):
    """记下的 exe 像不像 OBS（2026-12-06）：文件名是 obs64.exe / obs32.exe，而且 OBS 文件夹里找得到
    obs-plugins 或 data（安装版、便携版都有这两个）。

    这只是**抬门槛，不是堵住**：摆一个 obs64.exe 加一个空的 data 文件夹就能骗过它（维护者 #75 指出的）。
    真会中招的情形是别人的数据文件夹被直接放到 Evo.exe 旁边——settings.json 就在那儿，笔记里写什么就照什么跑。"""
    try:
        exe = Path(exe)
        if not exe.is_file() or exe.name.lower() not in EXE_NAMES:
            return False
        # obs64.exe 在 <OBS 文件夹>\\bin\\64bit\\ 里，obs-plugins、data 在 <OBS 文件夹> 下面
        for folder in (exe.parent, *exe.parents[1:4]):
            if (folder / "obs-plugins").is_dir() or (folder / "data").is_dir():
                return True
        return False
    except (OSError, ValueError):
        return False


def saved_exe(settings, log=None):
    """"从 OBS 读取"时记下的 OBS（obs64.exe）在哪：便携版不在注册表里，要靠它打开 OBS。
    没记过、文件没了、不像 OBS（见 _looks_like_obs）返回 None，并记一行日志。"""
    conf = (settings or {}).get(CONF_KEY)
    exe = conf.get("exe") if isinstance(conf, dict) else None
    if not exe:
        return None
    try:
        exe = Path(exe)
        if not exe.is_file():
            return None
    except (OSError, ValueError):
        return None
    if not _looks_like_obs(exe):
        (log or _log())(f"设置里记的 OBS（{exe}）不像 OBS，不打开它；按安装位置找")
        return None
    return exe


class ObsError(Exception):
    """连不上、密码不对、OBS 说请求失败……给玩家看的原因在 str(e) 里。"""


class ObsTimeout(ObsError):
    """等 OBS 的回答、事件等到时间了（OBS 开着、连着，只是没回）。"""


# ---------- OBS 在哪、开没开、设置 ----------

def config_path():
    """装好的 OBS 存控制接口设置的文件（OBS 28–33 都在这里）。便携版的在 OBS 自己的文件夹里，见 portable_root。"""
    return Path(os.environ.get("APPDATA", "")) / CONFIG_FILE


def portable_root(exe):
    """便携版 OBS（标题栏写着"便携模式"）的设置文件夹，不是便携版返回 None。
    obs64.exe 在 <OBS 文件夹>\\bin\\64bit 里，便携版的设置在 <OBS 文件夹>\\config（OBS 32 的源码：便携模式时
    GetAppConfigPath 用 "../../config"，相对 bin\\64bit），装好的 OBS 用 %APPDATA%。这个文件夹里有 obs-studio 就算便携版。"""
    try:
        root = Path(exe).parents[2] / "config"
    except (IndexError, TypeError):
        return None
    return root if (root / "obs-studio").is_dir() else None


def _exe_path(pid):
    """一个进程的程序文件在哪，查不到返回 None。只问 Windows 要路径（最低的查询权限，和任务管理器"打开文件位置"一样），
    不读那个进程的内存。只用来找 OBS（不用在游戏上）。"""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION：只能查名字这类信息
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        return Path(buf.value) if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else None
    finally:
        kernel32.CloseHandle(handle)


def running_exe(processes=None):
    """开着的 OBS 的 obs64.exe 在哪（便携版不在注册表里，只能这样找）；没开着、查不到返回 None。"""
    if processes is None:
        import game_detect
        processes = game_detect.processes()
    for pid, name in processes:
        if name == EXE_NAME:
            path = _exe_path(pid)
            if path:
                return path
    return None


def read_config(path=None):
    """读 OBS 的控制接口设置：{"enabled", "port", "password", "auth"}；没装 OBS、读不出返回 None。只读，不改 OBS 的设置。"""
    try:
        data = json.loads(Path(path or config_path()).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        port = int(data.get("server_port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    auth = bool(data.get("auth_required", True))
    return {"enabled": bool(data.get("server_enabled")), "port": port, "auth": auth,
            "password": str(data.get("server_password") or "") if auth else ""}


def find_exe(settings=None):
    """OBS 在哪（obs64.exe），找不到返回 None。先看"从 OBS 读取"时记下的（便携版只能靠它），
    再看安装程序（和 Steam 版）写在注册表里的位置，最后看默认的安装位置。"""
    saved = saved_exe(settings)
    if saved:
        return saved
    import winreg
    bases = []
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\OBS Studio"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\OBS Studio"),
                      (winreg.HKEY_CURRENT_USER, r"SOFTWARE\OBS Studio")):
        try:
            with winreg.OpenKey(root, key) as k:
                bases.append(winreg.QueryValueEx(k, "")[0])
        except OSError:
            continue
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(env):
            bases.append(Path(os.environ[env]) / "obs-studio")
    for base in bases:
        exe = Path(base) / "bin" / "64bit" / EXE_NAME
        if exe.is_file():
            return exe
    return None


def running(processes=None):
    """OBS 开着没有（看进程列表，和找 Apex 一样，不打开那个进程）。"""
    if processes is None:
        import game_detect
        processes = game_detect.processes()
    return any(name == EXE_NAME for _, name in processes)


def launch(exe):
    """帮玩家打开 OBS：缩到托盘里打开（不弹窗口、不抢游戏的焦点），工作目录要是 OBS 自己的文件夹（不然 OBS 找不到语言文件）。
    不跟 Evo 绑在一起（Evo 关了 OBS 照样开着，用户 11-29 定的：Evo 打开的 OBS 不替玩家关），优先级"正常"
    （记录程序自己是"低于正常"，子进程默认跟着低，OBS 会掉帧）。便携版加 --portable（玩家可能是用这个参数开的便携模式，
    不是靠 OBS 文件夹里的 portable_mode.txt；不加的话 OBS 会去用 %APPDATA% 里的设置）。打开了返回 True。"""
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.NORMAL_PRIORITY_CLASS
    if not _looks_like_obs(exe):  # 设置里记下的位置来自数据文件夹，不像 OBS 就不打开（2026-12-06）
        _log()(f"要打开的 OBS（{exe}）不像 OBS，不打开")
        return False
    args = [str(exe), "--minimize-to-tray"] + (["--portable"] if portable_root(exe) else [])
    try:
        subprocess.Popen(args, cwd=str(Path(exe).parent), creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    except OSError:
        return False
    return True


# ---------- 连 OBS（WebSocket + obs-websocket 5） ----------

class ObsClient:
    """连本机 OBS 的控制接口。用法：c = ObsClient(port, password); c.connect(); c.request("GetVersion"); c.close()。
    请求的回答之外收到的事件（录制开始、停下）先放进 events，wait_event 从里面找。"""

    CLOSE_REASONS = {4009: "OBS 的密码不对，点设置页的\"从 OBS 读取\"重新读一次",
                     4010: "OBS 的控制接口版本太旧，要 OBS 28 以上"}

    def __init__(self, port=DEFAULT_PORT, password="", host="127.0.0.1", timeout=3.0):
        self.host, self.port, self.password, self.timeout = host, int(port), password or "", timeout
        self.sock = None
        self.buf = b""
        self.events = []
        self.hello = {}

    # WebSocket 这一层
    def connect(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError:
            raise ObsError(f"连不上 OBS 的控制接口（OBS 没开着，或者控制接口没打开：{ENABLE_HINT}）") from None
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET / HTTP/1.1\r\nHost: {self.host}:{self.port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                           f"Sec-WebSocket-Protocol: obswebsocket.json\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self._recv_some()
            if len(head) > 65536:
                raise ObsError("OBS 的回答不对")
        head, _, self.buf = head.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        if " 101 " not in lines[0] + " " or headers.get("sec-websocket-accept") != accept:
            self.close()
            raise ObsError(f"这个端口（{self.port}）上不是 OBS 的控制接口")
        # obs-websocket 5：Hello（op 0）→ Identify（op 1，带密码算出来的鉴权串）→ Identified（op 2）
        hello = self._recv_json()
        if hello.get("op") != 0:
            raise ObsError("OBS 的回答不对")
        self.hello = hello.get("d") or {}
        identify = {"rpcVersion": 1, "eventSubscriptions": EVENTS_OUTPUTS}
        auth = self.hello.get("authentication")
        if auth:
            if not self.password:
                self.close()
                raise ObsError("OBS 的控制接口要密码：点设置页的\"从 OBS 读取\"")
            secret = base64.b64encode(hashlib.sha256((self.password + auth["salt"]).encode()).digest()).decode()
            identify["authentication"] = base64.b64encode(
                hashlib.sha256((secret + auth["challenge"]).encode()).digest()).decode()
        self._send_json({"op": 1, "d": identify})
        while True:
            msg = self._recv_json()
            if msg.get("op") == 2:
                return self
            if msg.get("op") == 5:
                self.events.append(msg.get("d") or {})

    def close(self):
        if self.sock is not None:
            try:
                self._send_frame(0x8, struct.pack(">H", 1000))
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def _recv_some(self):
        try:
            chunk = self.sock.recv(65536)
        except socket.timeout:
            raise ObsTimeout("OBS 没有回答（超时）") from None
        except OSError:
            raise ObsError("和 OBS 的连接断了") from None
        if not chunk:
            raise ObsError("OBS 断开了连接")
        return chunk

    def _read(self, n):
        while len(self.buf) < n:
            self.buf += self._recv_some()
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send_frame(self, opcode, payload):
        """发一帧（客户端发的都要加掩码，RFC 6455 第 5.3 节）。"""
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 1 << 16:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + body)

    def _recv_message(self):
        """收一条完整的消息（文字），中间的 ping 回 pong；对方关了连接抛 ObsError（带上关闭的原因）。"""
        parts = []
        while True:
            b1, b2 = self._read(2)
            opcode, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else None
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x9:  # ping
                self._send_frame(0xA, data)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x8:  # 关闭
                code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else None
                reason = data[2:].decode("utf-8", "replace")
                self.close()
                raise ObsError(self.CLOSE_REASONS.get(code) or f"OBS 关了连接（{code} {reason}）".strip())
            parts.append(data)
            if b1 & 0x80:
                return b"".join(parts).decode("utf-8")

    def _send_json(self, obj):
        self._send_frame(0x1, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _recv_json(self, timeout=None):
        if self.sock is None:
            raise ObsError("没有连上 OBS")
        self.sock.settimeout(timeout or self.timeout)
        try:
            return json.loads(self._recv_message())
        except ValueError:
            raise ObsError("OBS 的回答不对") from None

    # obs-websocket 这一层
    NOT_READY = 207  # OBS 刚启动、还没加载完：控制接口已经能连，请求回"还没准备好"（2026-11-29 用真的 OBS 33 试出来的）

    def request(self, kind, data=None, timeout=10):
        """发一个请求（如 "StartRecord"），等它的回答，返回 responseData（字典）。OBS 说失败时抛 ObsError。
        OBS 还没准备好（刚启动）时每 0.5 秒再问一次，到 timeout 为止。"""
        deadline = time.monotonic() + timeout
        while True:
            rid = uuid.uuid4().hex
            self._send_json({"op": 6, "d": {"requestType": kind, "requestId": rid, "requestData": data or {}}})
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise ObsTimeout(f"OBS 没有回答（{kind}）")
                try:
                    msg = self._recv_json(left)
                except ObsTimeout:
                    raise ObsTimeout(f"OBS 没有回答（{kind}）") from None
                d = msg.get("d") or {}
                if msg.get("op") == 5:
                    self.events.append(d)
                    self.events = self.events[-50:]
                elif msg.get("op") == 7 and d.get("requestId") == rid:
                    break
            status = d.get("requestStatus") or {}
            if status.get("result"):
                return d.get("responseData") or {}
            if status.get("code") == self.NOT_READY and deadline - time.monotonic() > 0.5:
                time.sleep(0.5)
                continue
            if status.get("code") == self.NOT_READY:
                raise ObsError("OBS 还没准备好（刚打开，还在加载），过一会儿再试")
            raise ObsError(f"OBS 说不行（{kind}：{status.get('comment') or status.get('code')}）")

    def wait_event(self, kind, check=lambda data: True, timeout=10):
        """等一个事件（如 "RecordStateChanged"），check(eventData) 为真才算；已经收到的先找。返回 eventData。"""
        deadline = time.monotonic() + timeout
        while True:
            for i, event in enumerate(self.events):
                if event.get("eventType") == kind and check(event.get("eventData") or {}):
                    del self.events[i]
                    return event.get("eventData") or {}
            left = deadline - time.monotonic()
            if left <= 0:
                raise ObsTimeout(f"等不到 OBS 的 {kind}")
            try:
                msg = self._recv_json(left)
            except ObsTimeout:
                raise ObsTimeout(f"等不到 OBS 的 {kind}") from None
            if msg.get("op") == 5:
                self.events.append(msg.get("d") or {})

    def find_event(self, kind, check=lambda data: True):
        """已经收到的事件里找一个（不等），找到返回 eventData，没有返回 None。连接断了以后也能找（断之前收到的还在）。"""
        for event in self.events:
            if event.get("eventType") == kind and check(event.get("eventData") or {}):
                return event.get("eventData") or {}
        return None

    def record_format(self):
        """OBS 现在的录像格式（"mkv"、"mp4"、"hybrid_mp4"……），问不出返回 None。"""
        try:
            mode = self.request("GetProfileParameter", {"parameterCategory": "Output", "parameterName": "Mode"})
            section = "AdvOut" if (mode.get("parameterValue") or "").lower() == "advanced" else "SimpleOutput"
            value = self.request("GetProfileParameter", {"parameterCategory": section, "parameterName": "RecFormat2"})
            return value.get("parameterValue") or value.get("defaultParameterValue")
        except ObsError:
            return None


def connect(conf, timeout=3.0):
    """按设置里存的端口、密码连上 OBS（conf：saved_conf 的结果），返回 ObsClient。"""
    conf = conf or {"port": DEFAULT_PORT, "password": ""}
    return ObsClient(conf["port"], conf["password"], timeout=timeout).connect()


def find_settings(settings=None, processes=None, timeout=2):
    """"从 OBS 读取"：找 OBS 现在用的控制接口设置。只读 OBS 的设置文件，不改它。
    可能的设置文件按先后：开着的 OBS、上次记下的 OBS、装好的 OBS 自己文件夹里的（便携版），最后是 %APPDATA% 里的
    （装好的 OBS 用的；以前不是用便携模式开过 OBS 的电脑上这里会留一份旧的：12-01 玩家 U9FNQT 的就写着"没开、要密码"，
    其实他的便携版 OBS 开着、不要密码）。
    OBS 开着时挨个试着连，以实际连上为准（一份都没有就试默认端口、不带密码）；连上了、OBS 不要密码时不存读到的密码。
    返回 {"conf": 要存进设置的 {"port", "password"(, "exe")}, "enabled": 那份设置里开没开, "version": 连上的 OBS 版本
    （没连上、没去连是 None）, "error": 连不上的原因（没去连是 None）}；一份设置也没找到、也连不上返回 None。"""
    if processes is None:
        import game_detect
        processes = game_detect.processes()
    is_running = running(processes)
    exe = running_exe(processes) if is_running else None
    keep = exe or saved_exe(settings)  # 记下 OBS 在哪：便携版找不到，Apex 启动时要靠它打开
    exes = []
    for one in (exe, keep, find_exe()):
        if one and one not in exes:
            exes.append(one)
    paths = [root / CONFIG_FILE for root in map(portable_root, exes) if root] + [config_path()]
    found = [conf for conf in map(read_config, dict.fromkeys(paths)) if conf]

    def result(conf, version=None, error=None, enabled=None):
        out = {"port": conf["port"], "password": conf["password"], **({"exe": str(keep)} if keep else {})}
        return {"conf": out, "enabled": conf["enabled"] if enabled is None else enabled, "version": version, "error": error}

    if not is_running:
        return result(found[0]) if found else None
    error, tried = None, set()
    for conf in found or [{"enabled": True, "port": DEFAULT_PORT, "password": "", "auth": False}]:
        if (conf["port"], conf["password"]) in tried:
            continue
        tried.add((conf["port"], conf["password"]))
        try:
            client = connect(conf, timeout)
        except ObsError as e:
            error = error or str(e)
            continue
        try:
            version = client.request("GetVersion").get("obsVersion") or ""
        except ObsError as e:
            error = error or str(e)
            continue
        finally:
            client.close()
        if not client.hello.get("authentication"):  # OBS 没开身份认证：读到的密码是旧的，不存
            conf = {**conf, "password": ""}
        return result(conf, version=version, enabled=True)
    return result(found[0], error=error) if found else None


def describe(conf, timeout=1.5, settings=None):
    """设置页上 OBS 的状态：{"ok": 连上了没有, "text": 给玩家看的一句话}。没开着时不去连（几毫秒就知道）。
    没装、没开着、连上了这三句 2026-11-29 用户改过。"""
    if find_exe(settings) is None and not running():
        return {"ok": False, "text": "没有找到本机的 OBS：请先安装 OBS（28 以上的版本），装好以后点\"从 OBS 读取\""}
    if conf is None:
        return {"ok": False, "text": "还没读取 OBS 的设置：点\"从 OBS 读取\""}
    if not running():
        return {"ok": False, "text": "OBS 现在没开着：Apex 启动时 Evo 会帮你打开"}
    try:
        client = connect(conf, timeout)
    except ObsError as e:
        return {"ok": False, "text": str(e)}
    try:
        version = client.request("GetVersion").get("obsVersion") or ""
        fmt = client.record_format()
    except ObsError as e:
        return {"ok": False, "text": str(e)}
    finally:
        client.close()
    text = f"已连上 OBS {version}".rstrip()
    if fmt:
        name = FORMAT_NAMES.get(fmt, fmt.upper())
        text += f"，录像格式 {name}" + ("" if fmt == "mp4" else "：录完 Evo 将会转成 MP4")
    return {"ok": True, "text": text}


# ---------- 录一局 ----------

class ObsRecording:
    """录一局，录的是玩家的 OBS（内置 OBS 的 obs_engine.EmbeddedRecording 在这上面改）。settings：settings.json 的内容（取端口、密码）；
    connector：连 OBS 的函数（测试换成连假的 OBS）；clock：time.time（事件的时刻和 OBS 开始录的时刻都用它）。"""

    STATUS_SECONDS = 5  # 对局中多久问一次 OBS 还在不在录
    START_SECONDS = 15  # 让 OBS 开始以后等它真的开始录多久
    FIND_WAIT_SECONDS = 1.0  # 停录后原路径找不到文件时（如插件按游戏名移走并重命名），最多等多久再找
    FIND_POLL_SECONDS = 0.1
    LABEL = "OBS"  # 日志里"存好了 …（OBS 录的…）"：内置 OBS（obs_engine.EmbeddedRecording）写"内置 OBS"
    # OBS 的设置窗口开着时，"开始录"它收下了（回答成功）、但不开始，也不说为什么（2026-11-29 用户打游戏时碰到：
    # Evo 等了 15 秒报"超时"，OBS 的日志里那时正好在改设置）
    NOT_STARTED = "OBS 没有开始录：OBS 的设置窗口开着时开始不了，关掉它就好"

    def __init__(self, ffmpeg, options, out_dir, log=print, rules=None, settings=None, connector=None, clock=time.time):
        self.ffmpeg, self.options, self.out_dir, self.log = ffmpeg, options, Path(out_dir).resolve(), log
        self.rules = rules
        self.conf = saved_conf(settings)
        self.connector = connector or connect
        self.clock = clock
        self.client = None
        self.events, self.hud_changes = [], []
        self.encoder = None
        self.size = None
        self.version = ""
        self.lost = False  # 对局中发现 OBS 不录了（玩家停了、OBS 关了）：只说一次
        self.lost_path = None  # 那时 OBS 交出的文件（停下的事件里带着）：一局结束时照常收进 Evo（用户 11-29 定的）
        self._next_status = 0.0
        self._recording_requested_ts = None

    def start(self, apex_pid=None):
        """让 OBS 开始录，记下 OBS 开始录的时刻（事件都从这一刻算）。录不了抛 recorder.RecordingUnavailable。"""
        if not self.ffmpeg:
            raise recorder.RecordingUnavailable("找不到录像要用的组件（ffmpeg，录完转 MP4 要用）")
        try:
            client = self.connector(self.conf)
        except ObsError as e:
            raise recorder.RecordingUnavailable(f"OBS：{e}") from None
        try:
            if client.request("GetRecordStatus").get("outputActive"):
                raise recorder.RecordingUnavailable("OBS 已经在录了（不是 Evo 开的），这一局不动它")
            self.version = client.request("GetVersion").get("obsVersion") or ""
            video = client.request("GetVideoSettings")
            self._recording_requested_ts = time.time()
            client.request("StartRecord")
            try:
                state = client.wait_event("RecordStateChanged", lambda d: d.get("outputState") in (STARTED, STOPPED),
                                          timeout=self.START_SECONDS)
            except ObsTimeout:
                raise recorder.RecordingUnavailable(self.NOT_STARTED) from None
            if state.get("outputState") != STARTED:  # 开始了马上又停了：编码器开不了之类，OBS 自己会弹提示
                raise recorder.RecordingUnavailable("OBS 开始录失败了：看 OBS 弹出的提示")
            done = client.request("GetRecordStatus").get("outputDuration") or 0  # 已经录了几毫秒
            self.t0 = self.clock() - done / 1000
        except ObsError as e:
            client.close()
            raise recorder.RecordingUnavailable(f"OBS：{e}") from None
        except recorder.RecordingUnavailable:
            client.close()
            raise
        self.client = client
        self.started = datetime.now()
        self.size = (video.get("outputWidth"), video.get("outputHeight"))
        fps = (video.get("fpsNumerator") or 0) / (video.get("fpsDenominator") or 1)
        self._next_status = time.monotonic() + self.STATUS_SECONDS
        self.log(self.start_text(fps))

    def start_text(self, fps):
        """开始录时日志里那一行（内置 OBS 换成写自己的画质）。"""
        return f"录像：开始（用 OBS {self.version} 录，{self.size[0]}×{self.size[1]} {fps:g} 帧，画质照 OBS 里的设置）"

    def meta_extra(self):
        """.json 里要换掉、补上的几项（内置 OBS 写上编码器、码率、音轨；obs 那一项合并进去）。"""
        return {}

    def remux_extra(self):
        """转 MP4 时多加的 ffmpeg 参数（内置 OBS 给每条音轨写上名字、只有第 1 条是默认；玩家自己的 OBS 照原样）。"""
        return []

    def since_t0(self):
        return self.clock() - self.t0

    def mark(self, kind, **info):
        """记一个事件（{"t": 从开始录算起的秒数, "kind": …, 其余照给的}），返回它；还没开始录返回 None。"""
        if hasattr(self, "t0"):
            self.events.append({"t": round(self.since_t0(), 3), "kind": kind, **info})
            return self.events[-1]
        return None

    def hud_change(self):
        if hasattr(self, "t0"):
            self.hud_changes.append(round(self.since_t0(), 2))

    def poll(self):
        """对局中每秒一次：每 STATUS_SECONDS 秒问一次 OBS 还在不在录（顺便回它的心跳）。不在录了只说一次。"""
        if self.client is None or self.lost or time.monotonic() < self._next_status:
            return
        self._next_status = time.monotonic() + self.STATUS_SECONDS
        try:
            active = self.client.request("GetRecordStatus", timeout=3).get("outputActive")
        except ObsError as e:
            active, why = False, str(e)
        else:
            why = "在 OBS 里被停了"
        if not active:
            self.lost = True
            self.lost_path = self._stopped_path()
            self.log(f"录像：OBS 不录了（{why}），这一局后面的录不到" + ("，录到的那段照常存" if self.lost_path else ""))

    def _stopped_path(self):
        """OBS 自己停下（玩家在 OBS 里停了、关了 OBS）时它录好的文件：停下的事件里带着。连着的话最多再等 2 秒。"""
        stopped = lambda d: d.get("outputState") == STOPPED
        found = self.client.find_event("RecordStateChanged", stopped)
        if found is None and self.client.sock is not None:
            try:
                found = self.client.wait_event("RecordStateChanged", stopped, timeout=2)
            except ObsError:
                found = None
        path = (found or {}).get("outputPath")
        return Path(path) if path else None

    def _stop(self):
        """让 OBS 停下，返回它录好的文件；停不下、没交出文件返回 None。
        对局中 OBS 已经自己停了（lost）：不再让它停（它会回"没在录"，玩家要是又自己开了，也不停他的），交出那时的文件。"""
        client, self.client = self.client, None
        if client is None:
            return None
        if self.lost:
            client.close()
            return self.lost_path
        path = None
        try:
            path = client.request("StopRecord", timeout=30).get("outputPath")
            stopped = client.wait_event("RecordStateChanged", lambda d: d.get("outputState") == STOPPED, timeout=30)
            path = path or stopped.get("outputPath")
        except ObsError as e:
            early = client.find_event("RecordStateChanged", lambda d: d.get("outputState") == STOPPED)
            if not path and early and early.get("outputPath"):  # 刚在 OBS 里被停了、还没轮到问：照常收那段
                self.lost, path = True, early["outputPath"]
            else:
                self.log(f"录像：让 OBS 停下时出错（{e}）")
        finally:
            client.close()
        return Path(path) if path else None

    @staticmethod
    def _is_reparse_stat(info):
        """判断 stat 结果是否指向符号链接、junction 或 Windows reparse point。"""
        return bool(getattr(info, "st_file_attributes", 0) & 0x400)

    @staticmethod
    def _stem_matches(candidate_stem, stem):
        """匹配原名或「前缀+非字母数字分隔符+原名 / 原名+非字母数字分隔符+后缀」。"""
        if candidate_stem == stem:
            return True
        if candidate_stem.startswith(stem) and not candidate_stem[len(stem)].isalnum():
            return True
        if candidate_stem.endswith(stem) and not candidate_stem[-len(stem) - 1].isalnum():
            return True
        return False

    def _find_moved(self, source, requested_ts=None, deadline=None):
        """在原目录及一级可读普通子目录找唯一、同后缀、边界匹配 stem 且开录后创建的候选。"""
        try:
            parent_info = os.stat(source.parent, follow_symlinks=False)
        except OSError:
            return None
        if not source.stem or self._is_reparse_stat(parent_info) or not source.parent.is_dir():
            return None
        stem, suffix = source.stem, source.suffix.lower()
        folders = [source.parent]
        try:
            with os.scandir(source.parent) as it:
                for entry in it:
                    if deadline is not None and time.monotonic() >= deadline:
                        return None
                    try:
                        if not entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                            continue
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if self._is_reparse_stat(info):
                        continue
                    folders.append(Path(entry.path))
        except OSError:
            return None
        found = []
        for folder in folders:
            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        if deadline is not None and time.monotonic() >= deadline:
                            return None
                        candidate_stem, candidate_suffix = os.path.splitext(entry.name)
                        if candidate_suffix.lower() != suffix:
                            continue
                        if not self._stem_matches(candidate_stem, stem):
                            continue
                        # 保留既有的 Replay 排除规则，但源文件本身就是 Replay 时除外
                        if "replay" not in stem.lower() and "replay" in candidate_stem.lower():
                            continue
                        try:
                            if entry.is_symlink():
                                continue
                            info = entry.stat(follow_symlinks=False)
                            if self._is_reparse_stat(info) or not entry.is_file(follow_symlinks=False):
                                continue
                        except OSError:
                            return None
                        # 创建时间和修改时间都必须不早于 StartRecord 请求时刻：复制旧片会得到新的创建时间，但保留旧的修改时间
                        birth = getattr(info, "st_birthtime", None)
                        if birth is None or requested_ts is None or birth < requested_ts or info.st_mtime < requested_ts:
                            continue
                        found.append(Path(entry.path))
                        if len(found) > 1:
                            return None
            except OSError:
                if folder == source.parent:
                    return None
                continue
        return found[0] if len(found) == 1 else None

    def _resolve_output(self, source):
        """先看 OBS 原路径；缺失时短暂等待唯一、开录后创建的相邻候选。"""
        if source is None:
            return None
        deadline = time.monotonic() + self.FIND_WAIT_SECONDS
        requested_ts = self._recording_requested_ts
        while True:
            if source.is_file():
                return source
            moved = self._find_moved(source, requested_ts=requested_ts, deadline=deadline)
            if moved is not None:
                return moved
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            time.sleep(min(self.FIND_POLL_SECONDS, left))

    def finish(self, info=None):
        """让 OBS 停下，把它录的文件原样转成 MP4 存进 Evo 的保存位置、写 .json，删掉 OBS 那边的原文件。
        返回 MP4 的路径；没录到、转不成返回 None（转不成时原文件留在 OBS 那边）。"""
        raw = self._stop()
        source = self._resolve_output(raw)
        if source is None or not source.is_file():
            self.log("录像：OBS 没有交出录好的文件" + (f"（{raw}）" if raw else ""))
            return None
        if source != raw:
            self.log(f"录像：原位置找不到文件，已从相邻位置找回 {source}")
        if source.stat().st_size == 0:  # 刚开始录 OBS 就没了（它每隔几秒才往文件里写一次）：什么都没录到，空文件删掉
            try:
                source.unlink(missing_ok=True)
            except OSError as e:
                self.log(f"录像：OBS 那边的空文件删不掉（{e.strerror or e}），还在 {source}")
            self.log("录像：OBS 什么都没录到（刚开始录就停了）")
            return None
        info = dict(info) if isinstance(info, dict) else {}
        is_observer = bool(info.pop("observer", False))
        camera_views = info.pop("camera_views", None)
        observer_end_reason = info.pop("observer_end_reason", None)
        if is_observer:
            info.pop("account", None)
        label = "_".join(recorder.safe_name(info[k]) for k in ("mode", "legend") if info.get(k))
        folder = self.out_dir / self.started.strftime("%Y-%m")
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / f"{self.started:%Y-%m-%d_%H%M%S}{'_' + label if label else ''}.mp4"
        if out.resolve() == source.resolve():  # OBS 本来就存在这里、名字也一样（几乎不会）：换个名字
            out = out.with_name(out.stem + "_evo.mp4")
        # 只换封装（-c copy）：画面、声音原样搬过去，不重新压缩；所有画面、声音轨都留（-map），字幕、数据轨 MP4 装不下，不要
        code, err = recorder.run_ffmpeg(self.ffmpeg, ["-y", "-loglevel", "error", "-i", str(source), "-map", "0:v",
                                                      "-map", "0:a?", "-c", "copy", *self.remux_extra(),
                                                      "-movflags", "+faststart", str(out)],
                                        timeout=1800)
        if code != 0 or not out.exists():
            out.unlink(missing_ok=True)
            last = (err or "").strip().splitlines()[-1:] or [code]
            self.log(f"录像：OBS 录的文件转不成 MP4（{last[0]}），原文件留在 {source}")
            return None
        size_mb = out.stat().st_size / 2 ** 20
        events = list(self.events)
        if is_observer:
            allowed = ("knock", "assist_knock", "champion")
            events = [dict(e) for e in events if isinstance(e, dict) and e.get("kind") in allowed]
        meta = {
            "version": 1, "video": out.name, "started": self.started.isoformat(timespec="seconds"),
            "ended": datetime.now().isoformat(timespec="seconds"), "match": info,
            "first_frame": 0.0,  # 事件的时刻从 OBS 开始录算起，就是 MP4 里的位置
            "events": events, "outages": [], "hud_changes": list(self.hud_changes),
            "options": {"source": "obs"}, "encoder": None, "b_frames": None,
            "size": list(self.size) if self.size and all(self.size) else None, "bitrate": None, "parts": 1, "audio": None,
            "obs": {"version": self.version, "file": source.name},
        }
        if is_observer:
            meta.pop("account", None)
            if isinstance(meta.get("match"), dict):
                meta["match"].pop("account", None)
            meta["observer"] = True
            meta["camera_views"] = [dict(v) for v in (camera_views or ())]
            if observer_end_reason:
                meta["observer_end_reason"] = str(observer_end_reason)
        extra = dict(self.meta_extra())
        meta["obs"].update(extra.pop("obs", {}))
        meta.update(extra)
        meta["duration"] = round(recorder.mp4_duration(out) or 0, 2)
        if self.lost and meta["duration"]:  # OBS 中途停了：文件只到那一刻，后面的事件、界面变化不要
            meta["events"] = [e for e in meta["events"] if e["t"] <= meta["duration"]]
            meta["hud_changes"] = [t for t in meta["hud_changes"] if t <= meta["duration"]]
            meta["obs"]["stopped_early"] = True
        try:  # 整段全黑（抓不到画面）：录像页标出来、日志说原因
            black = recorder.black_video(self.ffmpeg, out, meta["duration"])
        except Exception as e:  # 兜底：看不出来就不标，录像照常存
            black = None
            self.log(f"录像：看录像是不是全黑时出错（{type(e).__name__}: {e}），不影响录像")
        if black and black["black"]:
            meta["black"] = True
        recorder.make_thumbnail(self.ffmpeg, out, recorder.thumbnail_time(meta["events"], meta["duration"]))
        recorder.write_sidecar(out, meta)
        removed, err = unlink_with_retry(source)
        if not removed:
            self.log(f"录像：OBS 那边的原文件删不掉（{err.strerror or err}），还在 {source}")
            self._on_source_unlink_failed(source, err)
        early = f"，OBS 中途被停了，只有前 {meta['duration']:.0f} 秒" if self.lost else ""
        self.log(f"录像：存好了 {out}（{self.LABEL} 录的，原样转成 MP4，{size_mb:.0f} MB，{len(meta['events'])} 个事件{early}）")
        if meta.get("black"):
            self.log(f"录像：这一局录出来整段是黑的（抽了 {black['frames']} 帧都是黑的，声音不受影响）。{self.black_hint()}")
        return out

    def _on_source_unlink_failed(self, source, err):
        """原文件重试删除仍失败时的钩子；基类默认空实现，避免向外置 OBS 的用户目录写入额外文件。"""
        return None

    def black_hint(self):
        """录出来全黑时日志里接着说的（玩家自己的 OBS：多半是 OBS 里的源没画面）。"""
        return ("请在 OBS 里看看预览有没有画面；笔记本上录整个屏幕（显示器采集）黑屏，多半是 OBS 跑在了没接屏幕的显卡上："
                "在 Windows 设置 → 系统 → 屏幕 → 显示卡 里把 OBS 设成「节能」再试")

    def abort(self):
        """不要这一段了（靶场，见 match_recording）：让 OBS 停下，删掉它录的文件（含插件移走重命名的唯一候选）。"""
        source = self._resolve_output(self._stop())
        if source is not None:
            removed, err = unlink_with_retry(source)
            if not removed:
                self.log(f"录像：OBS 那边的文件删不掉（{err.strerror or err}），还在 {source}")
                self._on_source_unlink_failed(source, err)
