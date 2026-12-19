"""看直播的独立代理与按平台分流：默认关闭；开启后仅 Twitch 等境外平台走指定 HTTP 代理，国内平台直连，不改系统代理。

对应 GitHub Issue #17：
- 默认关闭（esports_proxy_enabled = False），保持现有行为（所有直播请求照旧跟着系统网络 / 系统代理走）
- 开启后支持填写 HTTP 代理地址（例如 http://127.0.0.1:7890），按 config/watch.json 里平台的 proxy 标记分流：
  - 标了 "proxy": true 的境外平台（目前为 Twitch）：开播状态查询、播放地址获取、HLS 视频中转、弹幕转发全部走该代理
  - 未标记的国内平台（斗鱼、B站、抖音、虎牙）：Evo 后台请求（查开播、取地址、斗鱼/B站视频中转、斗鱼弹幕取信息、登录接口）显式直连（ProxyHandler({})），绕过独立代理和系统代理；抖音弹幕使用原生 socket 直连；B站/斗鱼网页端弹幕 WebSocket、抖音直播流（DIRECT）及未登录 B站官方嵌入播放器由窗口直接连接，仍跟着系统网络走
- 只影响 Evo 的直播相关请求，不修改环境变量、不改 Windows 系统代理，不影响其他软件，也不影响更新/统计/备份等非直播请求
- 代理地址、账号密码绝不原样写进日志或返回给报错文案（一律用 mask() 隐藏认证信息）；设置页表单回显也用 form_url() 把密码替换成 ********
"""

import base64
import contextlib
import json
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import app_settings
from paths import CONFIG_DIR

ENABLED_KEY = "esports_proxy_enabled"
URL_KEY = "esports_proxy_url"
CONFIG = json.loads((CONFIG_DIR / "watch.json").read_text(encoding="utf-8"))
PLATFORMS = CONFIG["platforms"]
DEFAULT_TIMEOUT = CONFIG.get("timeout", 10)
BARE_HOST_PORT_RE = re.compile(r"^(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+):\d{1,5}$")
SOCKS_SCHEMES = {"socks", "socks4", "socks4a", "socks5", "socks5h"}
PASSWORD_MASK = "********"
_local = threading.local()


class ProxyError(OSError):
    """直播独立代理不可用或转发失败（继承 OSError，兼容各平台联网层的异常捕获）。"""

    is_proxy = True


class ProxyConfigError(ProxyError):
    """开启了直播独立代理，但代理地址为空或格式不正确。"""


class RecentCache:
    """多屏同看复用的有界一次性短期缓存：线程安全、按 TTL 过期、超上限淘汰最旧条目。"""

    def __init__(self, ttl=20.0, limit=8):
        self.ttl = ttl
        self.limit = limit
        self._items = {}
        self._lock = threading.Lock()

    def remember(self, key, value, now=None):
        moment = time.time() if now is None else now
        with self._lock:
            for old_key, (ts, _) in list(self._items.items()):
                if not (0 <= moment - ts < self.ttl):
                    self._items.pop(old_key, None)
            self._items[key] = (moment, value)
            while len(self._items) > self.limit:
                oldest = min(self._items, key=lambda k: self._items[k][0])
                self._items.pop(oldest, None)

    def pop(self, key, now=None):
        moment = time.time() if now is None else now
        with self._lock:
            saved = self._items.pop(key, None)
        if saved is not None and 0 <= moment - saved[0] < self.ttl:
            return saved[1]
        return None

    def clear(self):
        with self._lock:
            self._items.clear()


def is_proxied_platform(platform):
    """该平台在 config/watch.json 里是否标记为需要走境外直播代理。"""
    return bool(platform and PLATFORMS.get(platform, {}).get("proxy") is True)


def normalize(raw):
    """校验并规范化代理地址，返回 (规范化后的地址, 错误说明或 None)。空串合法（表示清空）。"""
    text = str(raw or "").strip()
    if not text:
        return "", None
    if len(text) > 256 or re.search(r"[\s\x00-\x1f\x7f]", text):
        return None, "代理地址不能包含空格或控制字符，例如 http://127.0.0.1:7890"
    if "://" not in text and BARE_HOST_PORT_RE.fullmatch(text):
        text = "http://" + text
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None, "代理地址格式不对，例如 http://127.0.0.1:7890"
    scheme = (parts.scheme or "").lower()
    if scheme in SOCKS_SCHEMES:
        return None, "暂不支持 SOCKS 代理，请填写 HTTP 代理地址（如 Clash / v2rayN 的混合端口：http://127.0.0.1:7890）"
    if scheme not in ("http", "https"):
        return None, "代理地址需要以 http:// 或 https:// 开头，例如 http://127.0.0.1:7890"
    host = parts.hostname
    if not host:
        return None, "代理地址缺少主机名，例如 http://127.0.0.1:7890"
    try:
        port = parts.port
    except ValueError:
        return None, "代理端口号无效（应在 1–65535 之间），例如 http://127.0.0.1:7890"
    if port is None or not (1 <= port <= 65535):
        return None, "请填写代理端口号（1–65535），例如 http://127.0.0.1:7890"
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None, "代理地址只需要写到端口，不要带路径或参数，例如 http://127.0.0.1:7890"
    host_text = f"[{host}]" if ":" in host else host
    auth = ""
    if parts.username is not None:
        auth = parts.username
        if parts.password is not None:
            auth += f":{parts.password}"
        auth += "@"
    return f"{scheme}://{auth}{host_text}:{port}", None


def mask(proxy_url):
    """给界面、日志、报错显示用的代理地址：隐藏用户名和密码。"""
    text = str(proxy_url or "").strip()
    if not text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return ""
    if not parts.scheme or not host or port is None:
        return ""
    host_text = f"[{host}]" if ":" in host else host
    prefix = "***@" if parts.username is not None or parts.password is not None else ""
    return f"{parts.scheme.lower()}://{prefix}{host_text}:{port}"


def enabled():
    """直播独立代理是否开启（默认 False）。"""
    return app_settings.get(ENABLED_KEY) is True


def raw_url():
    """设置里保存的代理地址原样（仅供内部使用；界面回显请用 form_url()）。"""
    value = app_settings.get(URL_KEY)
    return value if isinstance(value, str) else ""


def form_url():
    """给设置页表单回显用的代理地址：有密码时把密码打码成 PASSWORD_MASK。"""
    text = raw_url().strip()
    if not text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return ""
    if parts.password is None:
        return text
    if not parts.scheme or not host or port is None:
        return ""
    host_text = f"[{host}]" if ":" in host else host
    user = parts.username or ""
    return f"{parts.scheme.lower()}://{user}:{PASSWORD_MASK}@{host_text}:{port}"


def _restore_password(address):
    """表单提交时密码还是 PASSWORD_MASK，且已保存的地址里有密码：保留原密码。"""
    text = str(address or "").strip()
    if not text:
        return address
    if "://" not in text and BARE_HOST_PORT_RE.fullmatch(text):
        text = "http://" + text
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return address
    if parts.password != PASSWORD_MASK:
        return address
    saved_raw = raw_url()
    if not saved_raw:
        return address
    try:
        saved = urllib.parse.urlsplit(saved_raw)
    except ValueError:
        return address
    if saved.password is None:
        return address
    host_part = parts.netloc.rsplit("@", 1)[-1]
    user = parts.username or ""
    new_netloc = f"{user}:{saved.password}@{host_part}"
    return urllib.parse.urlunsplit((parts.scheme, new_netloc, parts.path, parts.query, parts.fragment))


def url():
    """设置里保存的合法代理地址；未填或损坏时返回空串。"""
    normalized, err = normalize(raw_url())
    return normalized if err is None else ""


def uses_proxy(platform):
    """该平台当前是否应走 Evo 直播独立代理。"""
    return enabled() and is_proxied_platform(platform)


def view():
    """设置页、看直播页用的当前代理状态摘要（url 为表单打码回显，display 为全脱敏摘要，绝不含真实密码）。"""
    cleaned = url()
    proxied = [p["name"] for p in PLATFORMS.values() if p.get("proxy") is True]
    direct = [p["name"] for p in PLATFORMS.values() if p.get("proxy") is not True]
    return {
        "enabled": enabled(),
        "url": form_url(),
        "valid": bool(cleaned),
        "display": mask(cleaned) if cleaned else "",
        "proxied_platforms": proxied,
        "direct_platforms": direct,
    }


def save(enabled_flag=None, address=None):
    """保存直播独立代理开关和地址。地址格式不对抛 ProxyConfigError，不改动已有设置。"""
    cleaned = None
    if address is not None:
        address = _restore_password(address)
        cleaned, err = normalize(address)
        if err is not None:
            raise ProxyConfigError(err)
    if cleaned is not None:
        app_settings.set_value(URL_KEY, cleaned)
    if enabled_flag is not None:
        app_settings.set_value(ENABLED_KEY, bool(enabled_flag))
    return view()


@contextlib.contextmanager
def scope(platform):
    """在当前线程内标记正在访问的直播平台，供 live_status.fetch 自动按平台分流（兼容测试替换的 get）。"""
    previous = getattr(_local, "platform", None)
    _local.platform = platform
    try:
        yield
    finally:
        _local.platform = previous


def current_platform():
    return getattr(_local, "platform", None)


def route(platform=None):
    """决定当前请求的走法：
    - ("default", None)：独立代理关闭或未指定平台，保持默认网络行为
    - ("proxy", proxy_url)：独立代理开启且属于境外直播平台，走该 HTTP 代理
    - ("direct", "")：独立代理开启且属于国内直播平台，显式直连（绕过代理）
    """
    plat = platform or current_platform()
    if not enabled() or not plat:
        return "default", None
    if is_proxied_platform(plat):
        target = url()
        if not target:
            raise ProxyConfigError("直播独立代理已开启，但还没有填写有效的代理地址（例如 http://127.0.0.1:7890）")
        return "proxy", target
    return "direct", ""


class _ForcedProxyHandler(urllib.request.ProxyHandler):
    """显式独立代理优先于环境 NO_PROXY 去掉标准库 proxy_bypass 绕过检查"""

    def proxy_open(self, req, proxy, type):
        orig_type = req.type
        parts = urllib.parse.urlsplit(proxy)
        proxy_type = parts.scheme or orig_type
        if parts.username is not None:
            user = urllib.parse.unquote(parts.username)
            password = urllib.parse.unquote(parts.password or "")
            creds = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
            req.add_header("Proxy-authorization", "Basic " + creds)
        hostport = urllib.parse.unquote(parts.netloc.rsplit("@", 1)[-1])
        req.set_proxy(hostport, proxy_type)
        if orig_type == proxy_type or orig_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)


def opener(platform=None, cookies=None):
    """按平台分流构造 urllib opener。"""
    mode, target = route(platform)
    handlers = []
    if mode == "proxy":
        handlers.append(_ForcedProxyHandler({"http": target, "https": target}))
    elif mode == "direct":
        handlers.append(urllib.request.ProxyHandler({}))
    if cookies is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(cookies))
    return urllib.request.build_opener(*handlers)


def format_proxy_error(error, proxy_url):
    """把连代理 / 隧道转发的底层报错翻成明确、不含密码的中文说明。"""
    if isinstance(error, ProxyError):
        return str(error)
    shown = mask(proxy_url) or "所填代理"
    reason = getattr(error, "reason", error)
    text = str(reason or error)
    low = text.lower()
    if isinstance(reason, ConnectionRefusedError) or "connection refused" in low or "10061" in low:
        return f"无法连接直播代理 {shown}（连接被拒绝，请确认代理软件已启动且端口正确）"
    if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in low or "timeout" in low:
        return f"连接直播代理 {shown} 超时（请确认代理软件运行正常且节点可用）"
    tunnel = re.search(r"tunnel connection failed:\s*(\d{3})", low)
    if tunnel:
        code = int(tunnel.group(1))
        if code == 407:
            return f"直播代理 {shown} 需要认证（HTTP 407），请检查代理配置"
        return f"直播代理 {shown} 无法建立隧道（HTTP {code}，请检查代理节点是否可用）"
    if isinstance(reason, ssl.SSLError):
        return f"通过直播代理 {shown} 建立安全连接失败（{reason}）"
    return f"直播代理 {shown} 不可用（{text}）"


def urlopen(platform, request, timeout=DEFAULT_TIMEOUT, cookies=None):
    """按平台规则发起 HTTP/HTTPS 请求：
    - 独立代理关闭且不带 cookies 时直接调 urllib.request.urlopen（零行为变化）
    - 独立代理开启时，境外平台走指定代理，国内平台显式直连
    - 代理连接或隧道失败抛 ProxyError（OSError 子类），普通上游 HTTP 错误（非 407）照原样抛 HTTPError。
    """
    mode, target = route(platform)
    if mode == "default" and cookies is None:
        return urllib.request.urlopen(request, timeout=timeout)
    op = opener(platform, cookies=cookies)
    try:
        return op.open(request, timeout=timeout)
    except urllib.error.HTTPError as e:
        if mode == "proxy" and e.code == 407:
            raise ProxyError(f"直播代理 {mask(target)} 需要认证（HTTP 407），请检查代理配置") from e
        raise
    except (urllib.error.URLError, OSError) as e:
        if mode == "proxy":
            raise ProxyError(format_proxy_error(e, target)) from e
        raise


def connect_tunnel(host, port, proxy_url=None, timeout=DEFAULT_TIMEOUT):
    """经 HTTP 代理建立到 host:port 的 CONNECT 隧道，返回已连上的底层 socket（供 TLS / WebSocket 用）。"""
    target = url() if proxy_url is None else proxy_url
    if not target:
        raise ProxyConfigError("直播独立代理已开启，但还没有填写有效的代理地址（例如 http://127.0.0.1:7890）")
    parts = urllib.parse.urlsplit(target)
    proxy_host, proxy_port = parts.hostname, parts.port
    if not proxy_host or not proxy_port:
        raise ProxyConfigError("直播独立代理地址无效，例如 http://127.0.0.1:7890")
    shown = mask(target)
    raw = None
    try:
        raw = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
        if parts.scheme.lower() == "https":
            raw = ssl.create_default_context().wrap_socket(raw, server_hostname=proxy_host)
        raw.settimeout(timeout)
        dest = f"[{host}]:{port}" if ":" in str(host) else f"{host}:{port}"
        lines = [f"CONNECT {dest} HTTP/1.1", f"Host: {dest}", "Proxy-Connection: Keep-Alive"]
        if parts.username is not None:
            user = urllib.parse.unquote(parts.username)
            pwd = urllib.parse.unquote(parts.password or "")
            token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
            lines.append(f"Proxy-Authorization: Basic {token}")
        lines.extend(["", ""])
        raw.sendall("\r\n".join(lines).encode("utf-8"))
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = raw.recv(4096)
            if not chunk or len(head) > 16384:
                break
            head += chunk
    except OSError as e:
        if raw is not None:
            try:
                raw.close()
            except OSError:
                pass
        raise ProxyError(format_proxy_error(e, target)) from e
    status = head.split(b"\r\n", 1)[0].decode("latin-1", "replace").strip()
    if " 200 " in f"{status} ":
        return raw
    try:
        raw.close()
    except OSError:
        pass
    if " 407 " in f"{status} ":
        raise ProxyError(f"直播代理 {shown} 需要认证（HTTP 407），请检查代理配置")
    raise ProxyError(f"直播代理 {shown} 无法转发到 {host}:{port}（{status[:60] or '没有回话'}）")


def describe_error(error, platform="twitch"):
    """把境外平台连接失败的原因写成给玩家看的中文：开启代理时明确指出是代理不可用。"""
    if isinstance(error, ProxyError):
        return str(error)
    if uses_proxy(platform):
        target = url()
        if not target:
            return "直播独立代理已开启，但还没有填写有效的代理地址（例如 http://127.0.0.1:7890）"
        return format_proxy_error(error, target)
    return "连不上 Twitch（在国内要能访问国外网站）"


def test_proxy(address=None, timeout=5, target_host=None, target_port=None):
    """测试代理是否可用：向 Twitch 主机发 CONNECT 并完成 TLS 握手，返回 {"ok", "ms", "display", "message" / "error"}。"""
    if address is None:
        cleaned, err = url(), None
    else:
        cleaned, err = normalize(_restore_password(address))
    if err is not None:
        return {"ok": False, "display": "", "error": err}
    if not cleaned:
        return {"ok": False, "display": "", "error": "请先填写代理地址，例如 http://127.0.0.1:7890"}
    shown = mask(cleaned)
    if not target_host:
        twitch_parts = urllib.parse.urlsplit(PLATFORMS["twitch"]["gql_url"])
        target_host = twitch_parts.hostname or "gql.twitch.tv"
        target_port = target_port or twitch_parts.port or 443
    else:
        target_port = target_port or 443
    started = time.monotonic()
    sock = None
    tls = None
    try:
        sock = connect_tunnel(target_host, target_port, proxy_url=cleaned, timeout=timeout)
        tls = ssl.create_default_context().wrap_socket(sock, server_hostname=target_host)
        elapsed = max(1, int(round((time.monotonic() - started) * 1000)))
        return {"ok": True, "ms": elapsed, "display": shown,
                "message": f"代理可用：经 {shown} 连接 Twitch 成功（{elapsed} ms）"}
    except (ProxyError, OSError) as e:
        return {"ok": False, "display": shown, "error": format_proxy_error(e, cleaned)}
    finally:
        for handle in (tls, sock):
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
