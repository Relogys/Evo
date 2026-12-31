"""WebView2 检查（webview2.py）：电脑上没有 WebView2 时问用户要不要装，不装、没装上就用浏览器，不再悄悄用 IE 内核。

- 判断有没有：注册表里的版本号和 .NET Framework（用假的注册表），和 pywebview 在这台电脑上的判断一致
- 安装：找不到安装程序、装好了、装完还是没有、超时（假的安装程序，不真的装）
- 窗口子进程（evo_app.window_process）：有就开窗口；没有就问，不装 / 没装上告诉托盘程序，装好了再开窗口
- 托盘程序（evo_app.PanelServer）：没装上改用浏览器，这次运行里不再问；装好了记进日志；打不开窗口也用浏览器
- app_window.run：pywebview 要用的不是 WebView2 就报错（托盘程序改用浏览器），不打开 IE 内核的窗口
- 面板的 .css 一定是 text/css：哪怕注册表被别的软件改成了 text/plain
- 下载标记（webview2.unblock）：去掉窗口要用的 DLL 上"从网上下载的"标记；真的 Python.Runtime.dll 带着标记加载不了、去掉后能加载
全部用假的对话框、安装程序、浏览器，不弹窗、不装东西、不打开浏览器。

运行：python tests/test_webview2.py
"""

from _bootstrap import evo_log_list
import os
import queue
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.request import ProxyHandler, build_opener

import pythonnet

from fake_game import CODE, report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_window  # noqa: E402
import evo_app  # noqa: E402
import webview2  # noqa: E402

NET_KEY = r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full"
RUNTIME = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
MACHINE = rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{RUNTIME}"
USER = rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{RUNTIME}"


def fake_registry(values):
    """values：{注册表路径: 值 或 {值名: 值}}（不分 HKLM / HKCU，路径本身已经不一样）。"""
    def read(_root, path, name):
        entry = values.get(path)
        if isinstance(entry, dict):
            return entry.get(name)
        return entry if name in ("Release", "pv") else None

    return mock.patch.object(webview2, "_registry_value", read)


def detect_checks():
    net = {NET_KEY: 528372}  # .NET Framework 4.8

    root = Path(tempfile.mkdtemp(prefix="evo-wv2-detect-"))
    try:
        machine_dir = root / "machine"
        user_dir = root / "user"
        empty_dir = root / "empty"
        portable_dir = root / "portable"
        nested_portable = root / "nested_portable"
        (machine_dir / "155.0.4283.62").mkdir(parents=True)
        (machine_dir / "155.0.4283.62" / "msedgewebview2.exe").write_bytes(b"mz")
        (user_dir / "130.0.2849.80").mkdir(parents=True)
        (user_dir / "130.0.2849.80" / "msedgewebview2.exe").write_bytes(b"mz")
        empty_dir.mkdir(parents=True)
        portable_dir.mkdir(parents=True)
        (portable_dir / "msedgewebview2.exe").write_bytes(b"mz")
        (nested_portable / "135.0.0.1").mkdir(parents=True)
        (nested_portable / "135.0.0.1" / "msedgewebview2.exe").write_bytes(b"mz")

        def found(values, *, env=None):
            clean_env = {"ProgramFiles(x86)": str(empty_dir), "ProgramFiles": str(empty_dir), "LOCALAPPDATA": str(empty_dir)}
            if env:
                clean_env.update(env)
            with fake_registry(values), mock.patch.dict(os.environ, clean_env, clear=False):
                return webview2.installed_version()

        def diag(values, *, env=None):
            clean_env = {"ProgramFiles(x86)": str(empty_dir), "ProgramFiles": str(empty_dir), "LOCALAPPDATA": str(empty_dir)}
            if env:
                clean_env.update(env)
            with fake_registry(values), mock.patch.dict(os.environ, clean_env, clear=False):
                return webview2.diagnose()

        stale_reg = {**net, MACHINE: {"pv": "155.0.4283.62", "location": str(empty_dir)}}
        stale_ver = found(stale_reg)
        stale_diag = diag(stale_reg)
        with fake_registry(net), mock.patch.dict(os.environ, {"EVO_WEBVIEW2_PATH": str(portable_dir)}, clear=False):
            portable_hit = webview2.portable_runtime_dir()
            portable_ok = webview2.available()
        with fake_registry(net), mock.patch.dict(os.environ, {"EVO_WEBVIEW2_PATH": str(nested_portable)}, clear=False):
            nested_hit = webview2.portable_runtime_dir()
        with fake_registry(net), mock.patch.dict(os.environ, {"EVO_WEBVIEW2_PATH": str(empty_dir)}, clear=False):
            missing_portable = webview2.portable_runtime_dir()

        from webview.platforms import winforms

        return {
            "装给本机所有用户的 WebView2：认得出版本号":
                found({**net, MACHINE: {"pv": "155.0.4283.62", "location": str(machine_dir)}}) == "155.0.4283.62",
            "只装给当前用户的：也认得出":
                found({**net, USER: {"pv": "130.0.2849.80", "location": str(user_dir)}}) == "130.0.2849.80",
            "有注册表 pv 但磁盘缺失 msedgewebview2.exe：算没有并报残留诊断":
                stale_ver is None and "155.0.4283.62" in stale_diag and "msedgewebview2.exe" in stale_diag,
            "无系统注册表但存在绿色 Fixed Version 目录：直接识别可用":
                portable_hit == portable_dir.resolve() and portable_ok and nested_hit == (nested_portable / "135.0.0.1").resolve() and missing_portable is None,
            "卸载后留下的 0.0.0.0：算没有": found({**net, MACHINE: {"pv": "0.0.0.0", "location": str(machine_dir)}}) is None,
            "版本太旧（低于 86.0.622.0）：算没有": found({**net, MACHINE: {"pv": "85.0.564.40", "location": str(machine_dir)}}) is None,
            "注册表里什么都没有：算没有": found(net) is None,
            ".NET Framework 低于 4.6.2：算没有（pywebview 这时也用不了 WebView2）":
                found({NET_KEY: 394000, MACHINE: {"pv": "155.0.4283.62", "location": str(machine_dir)}}) is None,
            "这台电脑上的真实判断和 pywebview 一致": webview2.available() == winforms._is_chromium(),
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)


class FakeSetup:
    def __init__(self, exists=True):
        self._exists = exists

    def exists(self):
        return self._exists

    def __str__(self):
        return "setup.exe"


def install_checks():
    fake_setup = FakeSetup()

    def install(run=None, after=None, setup=fake_setup):
        with mock.patch.object(webview2, "SETUP", setup), \
             mock.patch.object(webview2.subprocess, "run", run or (lambda *a, **k: SimpleNamespace(returncode=0))), \
             mock.patch.object(webview2, "installed_version", lambda: after):
            return webview2.install()

    def timeout(*_a, **_k):
        raise subprocess.TimeoutExpired("setup.exe", 1)

    missing = FakeSetup(exists=False)
    calls = []
    install(run=lambda args, **k: calls.append(args) or SimpleNamespace(returncode=0), after="155.0")
    return {
        "找不到安装程序：没装上，说明里写着找不到": install(setup=missing)[0] is False and "找不到" in install(setup=missing)[1],
        "运行微软的安装程序时只带 /install（显示它自己的进度窗口，不是悄悄装）": calls == [["setup.exe", "/install"]],
        "装完能找到 WebView2：装好了": install(after="155.0")[0] is True,
        "安装程序结束了但还是找不到（比如用户点了取消）：没装上": install(after=None)[0] is False,
        "超时：没装上": install(run=timeout)[0] is False,
    }


def window_process_checks():
    def run(has, answer=False, installed=(True, "装好了", Path("D:/Evo/webview2-runtime"))):
        q, events, run_kwargs = queue.Queue(), [], []
        with mock.patch.object(webview2, "available", lambda: has), \
             mock.patch.object(webview2, "ask", lambda: events.append("问") or answer), \
             mock.patch.object(webview2, "install_portable", lambda **_k: events.append("装") or installed), \
             mock.patch.object(webview2, "tell_failed", lambda detail="", **_k: events.append("说没装上")), \
             mock.patch.object(app_window, "run", lambda url, focus, **kw: events.append("开窗口") or run_kwargs.append(kw)):
            evo_app.window_process("http://127.0.0.1:5000/", None, q)
        messages = []
        while not q.empty():
            kind = q.get()[0]
            if kind != "log":
                messages.append(kind)
        return events, messages, run_kwargs

    stale_q, stale_events, stale_kw = queue.Queue(), [], []
    stale_root = Path(tempfile.mkdtemp(prefix="evo-wv2-stale-"))
    try:
        clean_env = {"ProgramFiles(x86)": str(stale_root), "ProgramFiles": str(stale_root), "LOCALAPPDATA": str(stale_root)}
        stale_values = {NET_KEY: 528372, MACHINE: {"pv": "155.0.4283.62", "location": str(stale_root)}}
        fake_runtime = stale_root / "webview2-runtime"
        with fake_registry(stale_values), \
             mock.patch.dict(os.environ, clean_env, clear=False), \
             mock.patch.object(webview2, "portable_runtime_dir", lambda: None), \
             mock.patch.object(webview2, "ask", lambda: stale_events.append("问") or True), \
             mock.patch.object(webview2, "install_portable", lambda **_k: stale_events.append("装") or (True, "已就绪", fake_runtime)), \
             mock.patch.object(app_window, "run", lambda url, focus, **kw: stale_events.append("开窗口") or stale_kw.append(kw)):
            evo_app.window_process("http://127.0.0.1:5000/", None, stale_q)

        netfx_q, netfx_events = queue.Queue(), []
        with fake_registry({NET_KEY: 394000}), \
             mock.patch.dict(os.environ, clean_env, clear=False), \
             mock.patch.object(webview2, "portable_runtime_dir", lambda: None), \
             mock.patch.object(webview2, "ask", lambda: netfx_events.append("问") or True), \
             mock.patch.object(webview2, "install_portable", lambda **_k: netfx_events.append("装") or (True, "ok", fake_runtime)):
            evo_app.window_process("http://127.0.0.1:5000/", None, netfx_q)
    finally:
        shutil.rmtree(stale_root, ignore_errors=True)
    stale_msgs = [item[0] for item in iter(lambda: stale_q.get() if not stale_q.empty() else None, None) if item[0] != "log"]
    netfx_msgs = [item[0] for item in iter(lambda: netfx_q.get() if not netfx_q.empty() else None, None) if item[0] != "log"]
    stale_portable_ok = stale_events == ["问", "装", "开窗口"] and stale_msgs == ["installed"] and stale_kw == [{"runtime_path": str(fake_runtime)}]
    netfx_skipped_ok = netfx_events == [] and netfx_msgs == ["no-webview2"]
    cancel_ev, cancel_msgs, _ = run(False, answer=True, installed=(False, "用户取消了组件下载", None))
    copy_clean_ok = not any(ch in (webview2.ASK_TEXT + webview2.FAILED_TEXT) for ch in "()（）")

    return {
        "有 WebView2：不问，直接开窗口": run(True)[:2] == (["开窗口"], []),
        "没有，用户点“否”：不装、不开窗口，告诉托盘程序": run(False, answer=False)[:2] == (["问"], ["no-webview2"]),
        "没有，用户点“是”、装好了：开窗口，告诉托盘程序装好了":
        run(False, answer=True)[:2] == (["问", "装", "开窗口"], ["installed"]),
        "没有，用户点“是”、没装上：告诉用户，不开窗口":
        run(False, answer=True, installed=(False, "x", None))[:2] == (["问", "装", "说没装上"], ["no-webview2"]),
        "没有，用户下载中点取消：不弹失败警告，直接通知托盘切独立窗口":
        cancel_ev == ["问", "装"] and cancel_msgs == ["no-webview2"],
        f"注册表残留无文件时点是下载免安装版并直接传 runtime_path 开原生窗（events={stale_events}, msgs={stale_msgs}）": stale_portable_ok,
        f".NET 低于 4.6.2 时不询问下载直接切独立窗口（events={netfx_events}, msgs={netfx_msgs}）": netfx_skipped_ok,
        "WebView2 提示弹窗文案不含括号": copy_clean_ok,
    }


class FakeProcess:
    def is_alive(self):
        return False


def tray_checks():
    import app_shell

    def watch(messages, has_later=False):
        logs, browser, closed = evo_log_list(), [], []
        panel = evo_app.PanelServer(on_window_closed=lambda: closed.append(True))
        q = queue.Queue()
        for m in messages:
            q.put(m)
        with mock.patch.object(app_shell, "launch_app_window", lambda *a, **k: None), \
             mock.patch.object(evo_app.webbrowser, "open", browser.append):
            panel._watch_window(FakeProcess(), q, "URL")
            # 再点一次打开 Evo 没装上的话这次运行里不再问直接走兜底
            with mock.patch.object(panel, "_start_server", lambda: "URL"), \
                 mock.patch.object(webview2, "available", lambda: has_later), \
                 mock.patch.object(evo_app.multiprocessing, "get_context", side_effect=RuntimeError("开窗口")):
                try:
                    panel.open()
                    again = "浏览器"
                except RuntimeError:
                    again = "窗口"
        return logs, browser, closed, again

    no_logs, no_browser, no_closed, no_again = watch([("no-webview2", "用户选了先不装")])
    later = watch([("no-webview2", "用户选了先不装")], has_later=True)[3]
    ok_logs, ok_browser, ok_closed, ok_again = watch([("installed", "WebView2 装好了（版本 155）")])
    err_logs, err_browser, _, _ = watch([("error", "Traceback ...")])
    panel = evo_app.PanelServer()
    panel._window = mock.Mock(pid=123)
    panel._window.is_alive.return_value = True
    panel._focus = mock.Mock()
    calls = mock.Mock()
    calls.attach_mock(panel._focus, "focus")
    with mock.patch.object(panel, "_start_server", return_value="URL"), \
         mock.patch.object(evo_app, "_user32", calls):
        restored = panel.open()
    changes = []
    rec = evo_app.Recorder(on_change=lambda: changes.append(rec.state))
    rec._set_state("waiting")
    rec._set_state("recording")
    rec._set_state("recording")
    rec._set_state("paused")
    rec._set_state("paused")
    return {
        "没装上：用浏览器打开面板，日志写着没有 WebView2": no_browser[:1] == ["URL"] and "没有 WebView2" in no_logs[0],
        "没装上：不算用户关了窗口（不弹“Evo 还在托盘里”的通知）": no_closed == [],
        "没装上以后再打开：直接用浏览器，不再开窗口子进程（不再问）": no_again == "浏览器" and no_browser == ["URL", "URL"],
        "用户后来自己装好了 WebView2：再打开就照常开窗口": later == "窗口",
        "装好了：记进日志；窗口关掉时照常算用户关了窗口，不打开浏览器":
        ok_logs == ["WebView2 装好了（版本 155）"] and ok_browser == [] and ok_closed == [True] and ok_again == "窗口",
        "窗口打不开（别的错误）：还是用浏览器": err_browser == ["URL"] and "打不开" in err_logs[0],
        "用户再次打开 Evo：先授权给现有面板进程，再发送还原信号":
        restored == "URL" and calls.mock_calls == [mock.call.AllowSetForegroundWindow(123), mock.call.focus.set()],
        f"托盘状态未变化时不重复重绘图标与菜单（changes={changes}）": changes == ["recording", "paused"],
    }


def panel_port_checks():
    from werkzeug.serving import BaseWSGIServer

    original_bind = BaseWSGIServer.server_bind

    def bind(server):
        if server.server_address[1] == 5000:
            raise PermissionError(13, "测试：端口被 Windows 保留", None, 10013)
        original_bind(server)

    logs = evo_log_list()
    panel = evo_app.PanelServer()
    try:
        with mock.patch.object(evo_app, "port_free", return_value=True), \
             mock.patch.object(BaseWSGIServer, "server_bind", bind):
            with mock.patch.object(evo_app, "PANEL_PORTS", (5000,)):
                unavailable = panel.open(window=False)
            # 端口 0 由系统挑空闲端口，避免测试依赖本机的端口分配。
            with mock.patch.object(evo_app, "PANEL_PORTS", (5000, 0)):
                url = panel.open(window=False)
                reopened = panel.open(window=False)
        opener = build_opener(ProxyHandler({}))
        with opener.open(url + "static/style.css", timeout=5) as response:
            status = response.status
    finally:
        panel.close()

    return {
        "端口都无法绑定时返回失败，并在日志里写出 WinError 10013":
        unavailable is None and any("10013" in line for line in logs),
        "跳过被 Windows 保留的端口，同次运行可以重开并访问面板": status == 200 and url == reopened,
    }


def renderer_checks():
    from webview.platforms import winforms

    created = []
    with mock.patch.object(winforms, "renderer", "mshtml"), \
         mock.patch.object(app_window.webview, "create_window", lambda *a, **k: created.append(True)):
        try:
            app_window.run("http://127.0.0.1:5000/")
            refused = False
        except RuntimeError:
            refused = True
    return {"pywebview 要用 IE 内核时：报错（托盘程序改用浏览器），不打开窗口": refused and created == []}


def mime_checks():
    """在另一个 Python 进程里：先把 .css 的类型改成 text/plain（像被别的软件改了注册表），再导入面板。"""
    code = ("import mimetypes; mimetypes.init(); mimetypes.add_type('text/plain', '.css'); "
            "before = mimetypes.guess_type('a.css')[0]; import panel_app; "
            "r = panel_app.app.test_client().get('/static/style.css'); print(before, r.status_code, r.mimetype)")
    out = subprocess.run([sys.executable, "-c", code], cwd=CODE, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout.split()
    return {"注册表里 .css 是 text/plain 时，面板的样式表照样是 text/css": out == ["text/plain", "200", "text/css"]}


ZONE = "[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=https://dl.evotracker.cn/\r\n"  # 浏览器下载、Windows 解压缩时写的标记


def mark(path):
    with open(f"{path}{webview2.MARK}", "w", encoding="ascii") as f:
        f.write(ZONE)


def marked(path):
    return os.path.exists(f"{path}{webview2.MARK}")


def load_runtime(dll):
    """在另一个 Python 进程里像 pywebview 的 import clr 那样（.NET Framework）加载 Python.Runtime.dll。"""
    code = ("import sys; from clr_loader import get_netfx\n"
            "try:\n    get_netfx().get_assembly(sys.argv[1]).get_function('Python.Runtime.Loader.Initialize')\n"
            "except RuntimeError as e:\n    print(e)\nelse:\n    print('OK')")
    return subprocess.run([sys.executable, "-c", code, str(dll)], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.strip()


def unblock_checks():
    """像 Windows 自带的解压缩那样给文件加上标记（%TEMP% 在 NTFS 的 C 盘上），看 unblock 去掉了哪些。"""
    root = Path(tempfile.mkdtemp(prefix="evo-unblock-"))
    try:
        files = [root / "pythonnet" / "runtime" / "Python.Runtime.dll",
                 root / "clr_loader" / "ffi" / "dlls" / "amd64" / "ClrLoader.dll",
                 root / "webview" / "lib" / "Microsoft.Web.WebView2.Core.dll",
                 root / "webview" / "lib" / "Microsoft.Web.WebView2.WinForms.dll"]
        clean = root / "webview" / "lib" / "WebBrowserInterop.x64.dll"  # 本来就没有标记
        other = root / "cv2" / "opencv_videoio_ffmpeg.dll"  # 不是 .NET 的，不用管
        runtime = Path(pythonnet.__file__).parent / "runtime" / "Python.Runtime.dll"  # 第一个用真的
        for path in files + [clean, other]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"dll")
        shutil.copyfile(runtime, files[0])
        for path in files + [other]:
            mark(path)
        before = load_runtime(files[0])
        logs = evo_log_list()
        removed = webview2.unblock(root)
        after = load_runtime(files[0])
        unchanged = files[0].read_bytes() == runtime.read_bytes() and files[1].read_bytes() == b"dll"
        left = marked(other) and not marked(clean)
        again = evo_log_list()
        removed_again = webview2.unblock(root)

        for path in files:
            mark(path)
        stuck = evo_log_list()
        with mock.patch.object(webview2.os, "remove", side_effect=PermissionError("拒绝访问")):
            webview2.unblock(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return {
        "带着标记：Python.Runtime.dll 加载不了（和玩家日志里一样的报错）": "Failed to resolve Python.Runtime.Loader.Initialize" in before,
        "去掉标记：pythonnet、clr_loader、webview 里的 4 个 DLL，记进日志": removed == 4 and len(logs) == 1 and "4 个" in logs[0],
        "去掉以后：Python.Runtime.dll 能加载，文件内容没变": after == "OK" and unchanged,
        "别的文件夹里的文件不动": left,
        "再启动一次：没有要去掉的，日志里不写": removed_again == 0 and again == [],
        "去不掉（程序文件夹不能写入）：日志里说窗口可能打不开": len(stuck) == 1 and "去不掉" in stuck[0] and "4 个" in stuck[0],
    }


def blackscreen_and_shell_checks():
    """防黑屏与兜底契约：CoreWebView2 初始化失败/超时主动逃生关窗 + 独立应用窗兜底单实例唤回 + 原生选目录路由。"""
    import app_shell
    import panel_app

    closed_ui = []
    removed_splash = []
    api = app_window.WindowApi("http://127.0.0.1:5000/")
    api._splash = SimpleNamespace(remove=lambda: removed_splash.append(True))
    api._window = SimpleNamespace(destroy=lambda: closed_ui.append("destroy"))
    api._on_ui = lambda fn: fn()
    api._on_core_ready(None, SimpleNamespace(IsSuccess=False, InitializationException=RuntimeError("missing runtime")))
    fail_escaped = bool(api._init_error) and "missing runtime" in api._init_error and closed_ui == ["destroy"] and removed_splash == [True]

    timed_closed = []
    api2 = app_window.WindowApi("http://127.0.0.1:5000/")
    api2._window = SimpleNamespace(destroy=lambda: timed_closed.append("destroy"))
    api2._on_ui = lambda fn: fn()
    api2._on_init_timeout()
    timeout_escaped = bool(api2._init_error) and api2._init_timeout and "超时" in api2._init_error and timed_closed == ["destroy"]

    q = queue.Queue()
    with mock.patch.object(webview2, "portable_runtime_dir", lambda: None), \
         mock.patch.object(webview2, "available", lambda: True), \
         mock.patch.object(app_window, "run", side_effect=app_window.WebView2InitError("WebView2 初始化失败")):
        evo_app.window_process("http://127.0.0.1:5000/", None, q)
    q_msgs = []
    while not q.empty():
        q_msgs.append(q.get())
    init_err_reported = any(kind == "webview2-failed" and "初始化失败" in str(detail) for kind, detail in q_msgs)

    q_to = queue.Queue()
    with mock.patch.object(webview2, "portable_runtime_dir", lambda: None), \
         mock.patch.object(webview2, "available", lambda: True), \
         mock.patch.object(app_window, "run", side_effect=app_window.WebView2InitError("WebView2 初始化超时", timeout=True)):
        evo_app.window_process("http://127.0.0.1:5000/", None, q_to)
    q_to_msgs = []
    while not q_to.empty():
        q_to_msgs.append(q_to.get())
    timeout_reported = any(kind == "webview2-timeout" and "超时" in str(detail) for kind, detail in q_to_msgs)

    root = Path(tempfile.mkdtemp(prefix="evo-shell-"))
    try:
        edge = root / "msedge.exe"
        chrome = root / "chrome.exe"
        chrome.write_bytes(b"mz")
        picked = app_shell.find_chromium_browser(
            registry_value=lambda _r, path, _n: str(edge) if "msedge.exe" in path else (str(chrome) if "chrome.exe" in path else None),
            exists=os.path.isfile,
            env={"ProgramFiles(x86)": str(root / "none"), "ProgramFiles": str(root / "none"), "LOCALAPPDATA": str(root / "none")},
        )
        browser_fallback_ok = picked == ("Chrome", chrome)

        launched = []
        focused = []

        class FakeShell:
            name = "Chrome"

            def is_alive(self):
                return True

            def focus(self):
                focused.append(True)
                return True

            def close(self):
                pass

        shell_inst = FakeShell()
        evo_log_list()
        browser_opens = []
        panel = evo_app.PanelServer()
        q2 = queue.Queue()
        q2.put(("no-webview2", "注册表残留"))
        with mock.patch.object(app_shell, "launch_app_window", lambda url, profile_dir, **kw: launched.append((url, profile_dir)) or shell_inst), \
             mock.patch.object(evo_app.webbrowser, "open", browser_opens.append), \
             mock.patch.object(panel, "_watch_shell", lambda _s: None):
            panel._watch_window(FakeProcess(), q2, "http://127.0.0.1:5000/")
            with mock.patch.object(panel, "_start_server", lambda: "http://127.0.0.1:5000/"), \
                 mock.patch.object(webview2, "available", lambda: False):
                panel.open()
        shell_dedupe_ok = len(launched) == 1 and focused == [True] and browser_opens == []

        evo_log_list()
        retry_spawns, retry_shells = [], []
        retry_panel = evo_app.PanelServer()
        cache_dir = root / "webview"
        cache_dir.mkdir(parents=True)
        (cache_dir / "EBWebView.tmp").write_bytes(b"corrupt")
        q_retry1, q_retry2 = queue.Queue(), queue.Queue()
        q_retry1.put(("webview2-failed", "CoreWebView2 崩溃"))
        q_retry2.put(("webview2-failed", "第二次仍崩溃"))
        with mock.patch.object(evo_app, "DATA_DIR", root), \
             mock.patch.object(webview2, "simulated", lambda: ""), \
             mock.patch.object(webview2, "portable_runtime_dir", lambda: None), \
             mock.patch.object(webview2, "installed_version", lambda: "155.0.4283.62"), \
             mock.patch.object(webview2, "available", lambda: True), \
             mock.patch.object(retry_panel, "_start_server", lambda: "http://127.0.0.1:5000/"), \
             mock.patch.object(retry_panel, "_spawn_window", retry_spawns.append), \
             mock.patch.object(retry_panel, "_watch_shell", lambda _s: None), \
             mock.patch.object(app_shell, "launch_app_window", lambda url, _p, **kw: retry_shells.append(url) or shell_inst):
            retry_panel._watch_window(FakeProcess(), q_retry1, "http://127.0.0.1:5000/")
            retry_panel._watch_window(FakeProcess(), q_retry2, "http://127.0.0.1:5000/")
            focused.clear()
            retry_panel.open()
        cache_retry_ok = (
            retry_spawns == ["http://127.0.0.1:5000/"]
            and retry_shells == ["http://127.0.0.1:5000/"]
            and focused == [True]
            and not (cache_dir / "EBWebView.tmp").exists()
            and any(p.name.startswith("broken-") and (p / "EBWebView.tmp").is_file() for p in cache_dir.iterdir())
        )

        # 超时不挪动现有缓存 直接切独立应用窗 且 broken 隔离目录最多保留 MAX_BROKEN_BACKUPS 份
        to_root = root / "timeout_case"
        to_cache = to_root / "webview"
        to_cache.mkdir(parents=True)
        (to_cache / "Cookies").write_bytes(b"login")
        evo_log_list()
        to_spawns, to_shells = [], []
        to_panel = evo_app.PanelServer()
        q_timeout = queue.Queue()
        q_timeout.put(("webview2-timeout", "超过 25 秒未就绪"))
        with mock.patch.object(evo_app, "DATA_DIR", to_root), \
             mock.patch.object(to_panel, "_spawn_window", to_spawns.append), \
             mock.patch.object(to_panel, "_watch_shell", lambda _s: None), \
             mock.patch.object(app_shell, "launch_app_window", lambda url, _p, **kw: to_shells.append(url) or shell_inst):
            to_panel._watch_window(FakeProcess(), q_timeout, "http://127.0.0.1:5000/")
        timeout_keeps_cache_ok = (
            to_spawns == []
            and to_shells == ["http://127.0.0.1:5000/"]
            and (to_cache / "Cookies").is_file()
            and not any(p.name.startswith("broken-") for p in to_cache.iterdir())
        )

        prune_dir = root / "prune_webview"
        prune_dir.mkdir(parents=True)
        for old_name in ("broken-20260101-000001", "broken-20260102-000001", "broken-20260103-000001"):
            (prune_dir / old_name).mkdir()
        (prune_dir / "EBWebView.dat").write_bytes(b"x")
        evo_app._quarantine_webview_cache(prune_dir)
        remaining_broken = sorted(p.name for p in prune_dir.iterdir() if p.is_dir() and p.name.startswith("broken-"))
        broken_capped_ok = len(remaining_broken) == evo_app.MAX_BROKEN_BACKUPS and "broken-20260101-000001" not in remaining_broken

        # 已出现过窗口后若窗口关闭 即使进程滞留 is_alive 和 focus 也必须返回 False
        ghost = app_shell.AppShell("Edge", SimpleNamespace(pid=999999, poll=lambda: None), root / "ghost")
        ghost._seen_window = True
        with mock.patch.object(ghost, "_locate", return_value=(None, None)):
            seen_closed_ok = (not ghost.is_alive()) and (not ghost.focus())

        # _on_core_ready 成功后滞后触发 _on_init_timeout 不能误关健康窗口
        race_closed = []
        race_api = app_window.WindowApi("http://127.0.0.1:5000/")
        race_api._window = SimpleNamespace(destroy=lambda: race_closed.append("destroy"))
        race_api._detach_unused_resource_hooks = lambda _c=None: None
        race_api._sync_memory_target = lambda _c=None: None
        race_api._on_core_ready(SimpleNamespace(CoreWebView2=None), SimpleNamespace(IsSuccess=True))
        race_api._on_init_timeout()
        ready_race_ok = race_api._init_error is None and race_closed == []

        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]
        r_no_tok = client.post("/data/pick-folder", headers={"Host": "127.0.0.1:5000"})
        with mock.patch.object(app_shell, "pick_folder", return_value=r"D:\EvoData"):
            r_ok = client.post("/data/pick-folder", data={"token": token, "start": r"D:\Games"},
                               headers={"Host": "127.0.0.1:5000"})
        r_settings = client.get("/settings", headers={"Host": "127.0.0.1:5000", "User-Agent": "Mozilla/5.0 Chrome/130"})
        pick_route_ok = (
            r_no_tok.status_code == 403
            and r_ok.status_code == 200
            and r_ok.get_json() == {"ok": True, "folder": r"D:\EvoData"}
            and b"data-pick-folder" in r_settings.data
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    return {
        "CoreWebView2 初始化失败时主动关闭窗口并记错（不留黑屏）": fail_escaped,
        "WebView2 初始化超时看门狗主动关闭窗口并记错（不留黑屏）": timeout_escaped,
        "窗口子进程遇到 WebView2InitError 时分别回报 webview2-failed 与 webview2-timeout": init_err_reported and timeout_reported,
        "Chromium 独立应用窗探测跳过不存在路径并回退到真实已装浏览器": browser_fallback_ok,
        "缺 WebView2 时优先开独立应用窗且二次唤回聚焦旧窗不重复开标签页": shell_dedupe_ok,
        "WebView2 首次初始化失败隔离缓存重试一次 二次仍失败切独立应用窗且再打开不再重拉坏窗": cache_retry_ok,
        "WebView2 初始化超时保留现有缓存不误挪登录态并直接切独立应用窗": timeout_keeps_cache_ok,
        f"WebView2 隔离目录超出上限时自动裁剪仅留最近 {evo_app.MAX_BROKEN_BACKUPS} 份（remaining={remaining_broken}）": broken_capped_ok,
        "独立应用窗关闭后即使后台进程滞留也不误判存活或吞掉重开请求": seen_closed_ok,
        "CoreWebView2 就绪后再触发超时看门狗不误关健康窗口": ready_race_ok,
        "非 WebView2 环境下设置页保留浏览按钮且原生选目录接口受口令保护": pick_route_ok,
    }


def portable_download_checks():
    """免安装 WebView2 双源下载器契约：4 路 Range 并发、自动切备源、SHA-256 拦截、不可写降级数据目录、取消与防路径穿越。"""
    import hashlib
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import zipfile
    import webview2_dl

    root = Path(tempfile.mkdtemp(prefix="evo-wv2-dl-"))
    try:
        good_zip = root / "good.zip"
        # 构造不可压缩确定性载荷 既覆盖真实 ZIP_LZMA 解压又保证压缩后仍触发 4 路 Range 分片
        lzma_payload = b"MZ" + b"".join(hashlib.sha256(f"wv2-{i}".encode()).digest() for i in range(1200))
        with zipfile.ZipFile(good_zip, "w", compression=zipfile.ZIP_LZMA) as zf:
            zf.writestr("159.0.4402.70/msedgewebview2.exe", lzma_payload)
            zf.writestr("159.0.4402.70/icudtl.dat", b"B" * 40_000)
        good_bytes = good_zip.read_bytes()
        good_sha = hashlib.sha256(good_bytes).hexdigest()

        evil_zip = root / "evil.zip"
        with zipfile.ZipFile(evil_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("../escape.txt", b"bad")
            zf.writestr("msedgewebview2.exe", b"MZ")
        evil_bytes = evil_zip.read_bytes()
        evil_sha = hashlib.sha256(evil_bytes).hexdigest()

        range_hits = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_HEAD(self):
                if self.path == "/good.zip":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(good_bytes)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    return
                if self.path == "/fail.zip":
                    self.send_response(500)
                    self.end_headers()
                    return
                if self.path == "/evil.zip":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(evil_bytes)))
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self):
                if self.path == "/fail.zip":
                    self.send_response(500)
                    self.end_headers()
                    return
                if self.path == "/redirect-bad":
                    self.send_response(302)
                    self.send_header("Location", "https://evil.example/a.zip")
                    self.end_headers()
                    return
                if self.path == "/manifest-old.json":
                    body = b'{"version": "150.0.0.1", "sources": [{"kind": "zip", "url": "' + f"{base_url}/good.zip".encode() + b'", "sha256": "' + good_sha.encode() + b'", "size": 100}]}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/manifest-new.json":
                    body = b'{"version": "160.0.0.1", "sources": [{"kind": "zip", "url": "' + f"{base_url}/good.zip".encode() + b'", "sha256": "' + good_sha.encode() + b'", "size": 100}]}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                payload = good_bytes if self.path == "/good.zip" else (evil_bytes if self.path == "/evil.zip" else None)
                if payload is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    range_hits.append(rng)
                    s_text, e_text = rng[6:].split("-", 1)
                    start = int(s_text)
                    end = int(e_text) if e_text else len(payload) - 1
                    chunk = payload[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(payload)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        try:
            exe1, data1 = root / "exe1", root / "data1"
            exe1.mkdir()
            data1.mkdir()
            manifest_ranged = {
                "version": "159.0.4402.70",
                "sources": [
                    {"kind": "zip", "url": f"{base_url}/fail.zip", "sha256": good_sha, "size": len(good_bytes)},
                    {"kind": "zip", "url": f"{base_url}/good.zip", "sha256": good_sha, "size": len(good_bytes)},
                ],
            }
            ok1, _d1, installed1 = webview2_dl.download_and_install(
                manifest=manifest_ranged, exe_dir=exe1, data_dir=data1,
                allowed_hosts=None, workers=12, range_min_bytes=16_384, progress=False,
                verify_signature=False,
            )
            found1 = webview2.portable_runtime_dir(app_dir=exe1 / "_internal", exe_dir=exe1, data_dir=data1, env={})
            no_leftovers1 = not any(p.name.startswith(".webview2-") for p in exe1.iterdir())
            ranged_failover_ok = (
                ok1
                and installed1 == (exe1 / "webview2-runtime").resolve()
                and (installed1 / "msedgewebview2.exe").read_bytes() == lzma_payload
                and found1 == installed1
                and len(range_hits) >= 12
                and no_leftovers1
            )

            exe2, data2 = root / "exe2", root / "data2"
            exe2.mkdir()
            data2.mkdir()
            bad_sha_manifest = {
                "version": "159.0.4402.70",
                "sources": [{"kind": "zip", "url": f"{base_url}/good.zip", "sha256": "0" * 64, "size": len(good_bytes)}],
            }
            ok_bad, detail_bad, dir_bad = webview2_dl.download_and_install(
                manifest=bad_sha_manifest, exe_dir=exe2, data_dir=data2,
                allowed_hosts=None, workers=2, range_min_bytes=16_384, progress=False,
                verify_signature=False,
            )
            tamper_blocked_ok = (
                not ok_bad
                and dir_bad is None
                and "校验码" in detail_bad
                and not (exe2 / "webview2-runtime").exists()
                and not any(p.name.startswith(".webview2-") for p in exe2.iterdir())
            )

            exe3, data3 = root / "exe3", root / "data3"
            exe3.mkdir()
            data3.mkdir()
            with mock.patch.object(webview2_dl, "_dir_writable", side_effect=lambda p: Path(p) != exe3):
                ok_fb, _d3, installed3 = webview2_dl.download_and_install(
                    manifest={"version": "159.0.4402.70", "sources": [{"kind": "zip", "url": f"{base_url}/good.zip", "sha256": good_sha, "size": len(good_bytes)}]},
                    exe_dir=exe3, data_dir=data3, allowed_hosts=None, workers=2, range_min_bytes=16_384, progress=False,
                    verify_signature=False,
                )
            found3 = webview2.portable_runtime_dir(app_dir=exe3 / "_internal", exe_dir=exe3, data_dir=data3, env={})
            fallback_data_ok = ok_fb and installed3 == (data3 / "webview" / "runtime").resolve() and found3 == installed3

            exe4, data4 = root / "exe4", root / "data4"
            exe4.mkdir()
            data4.mkdir()
            cancel_ev = threading.Event()
            cancel_ev.set()
            ok_cancel, detail_cancel, dir_cancel = webview2_dl.download_and_install(
                manifest={"version": "159.0.4402.70", "sources": [{"kind": "zip", "url": f"{base_url}/good.zip", "sha256": good_sha, "size": len(good_bytes)}]},
                exe_dir=exe4, data_dir=data4, allowed_hosts=None, cancel=cancel_ev, progress=False,
                verify_signature=False,
            )
            cancel_ok = not ok_cancel and detail_cancel == "用户取消了组件下载" and dir_cancel is None and not (exe4 / "webview2-runtime").exists()

            exe5, data5 = root / "exe5", root / "data5"
            exe5.mkdir()
            data5.mkdir()
            ok_evil, detail_evil, _ = webview2_dl.download_and_install(
                manifest={"version": "159.0.4402.70", "sources": [{"kind": "zip", "url": f"{base_url}/evil.zip", "sha256": evil_sha, "size": len(evil_bytes)}]},
                exe_dir=exe5, data_dir=data5, allowed_hosts=None, workers=1, progress=False,
                verify_signature=False,
            )
            zipslip_ok = not ok_evil and "越界" in detail_evil and not (exe5 / "escape.txt").exists()

            allowlist_ok = (
                webview2_dl.validate_url("https://dl.evotracker.cn/webview2/a.zip")
                and webview2_dl.validate_url("https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/a.cab")
                and not webview2_dl.validate_url("http://dl.evotracker.cn/webview2/a.zip")
                and not webview2_dl.validate_url("https://evil.example/a.zip")
                and not webview2_dl.validate_url("https://evil.com@dl.evotracker.cn/a.zip")
                and not webview2_dl.validate_url("https://u:p@dl.evotracker.cn/a.zip")
                and not webview2_dl.validate_url("https://dl.evotracker.cn:8443/a.zip")
                and not webview2_dl.validate_url("https://dl.evotracker.cn:abc/a.zip")
            )
            ok_redir, detail_redir, _ = webview2_dl.download_and_install(
                manifest={"version": "159.0.4402.70", "sources": [{"kind": "zip", "url": f"{base_url}/redirect-bad", "sha256": good_sha, "size": 10}]},
                exe_dir=exe5, data_dir=data5, allowed_hosts=None, workers=1, progress=False,
            )
            redirect_blocked_ok = not ok_redir and "未授权" in detail_redir

            # 降级落盘到 DATA_DIR/webview/runtime 后遭遇 webview2-failed 隔离缓存时不能误删 runtime
            q_cache = root / "q_webview"
            (q_cache / "runtime").mkdir(parents=True)
            (q_cache / "runtime" / "msedgewebview2.exe").write_bytes(b"mz")
            (q_cache / "EBWebView.tmp").write_bytes(b"corrupt")
            evo_app._quarantine_webview_cache(q_cache)
            runtime_preserved_ok = (
                (q_cache / "runtime" / "msedgewebview2.exe").is_file()
                and not (q_cache / "EBWebView.tmp").exists()
            )
            import net_route
            hk_route_ok = (
                net_route.hk_url("https://dl.evotracker.cn/webview2/manifest.json") == "https://dl.cnevo.cn/webview2/manifest.json"
                and net_route.hk_url("https://dl.evotracker.cn/webview2/webview2-159.0.4402.70-x64.zip") is None
            )

            # 默认开启微软 Authenticode 签名校验 拦截无签名伪造包且放行真实微软签名文件
            exe_sig, data_sig = root / "exe_sig", root / "data_sig"
            exe_sig.mkdir()
            data_sig.mkdir()
            ok_unsigned, detail_unsigned, dir_unsigned = webview2_dl.download_and_install(
                manifest={"version": "159.0.4402.70", "sources": [{"kind": "zip", "url": f"{base_url}/good.zip", "sha256": good_sha, "size": len(good_bytes)}]},
                exe_dir=exe_sig, data_dir=data_sig, allowed_hosts=None, workers=2, range_min_bytes=16_384, progress=False,
            )
            real_sys_exe = next(Path(r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application").rglob("msedgewebview2.exe"), None) if Path(r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application").is_dir() else None
            real_sig_ok = True
            if real_sys_exe is not None:
                webview2_dl.verify_runtime_signature(real_sys_exe)
            sig_guard_ok = (not ok_unsigned) and dir_unsigned is None and "签名" in detail_unsigned and not (exe_sig / "webview2-runtime").exists() and real_sig_ok

            # 在线 manifest 版本低于内置下限时拒绝降级并退回内置版本 高版本放行
            old_m = webview2_dl.fetch_manifest(manifest_url=f"{base_url}/manifest-old.json", allowed_hosts=None)
            new_m = webview2_dl.fetch_manifest(manifest_url=f"{base_url}/manifest-new.json", allowed_hosts=None)
            manifest_floor_ok = old_m["version"] == webview2_dl.DEFAULT_RUNTIME["version"] and new_m["version"] == "160.0.0.1"

            # 磁盘剩余空间预检 主目录空间不足切数据目录 两边都不足零联网立即报错
            exe_sp, data_sp = root / "exe_sp", root / "data_sp"
            exe_sp.mkdir()
            data_sp.mkdir()
            with mock.patch.object(webview2_dl, "_free_bytes", side_effect=lambda p: 100 * 1024 * 1024 if Path(p) == exe_sp else 5 * 1024 ** 3):
                picked_sp = webview2_dl.choose_install_dir(exe_dir=exe_sp, data_dir=data_sp)
            hits_before = len(range_hits)
            with mock.patch.object(webview2_dl, "_free_bytes", return_value=200 * 1024 * 1024):
                ok_sp, detail_sp, dir_sp = webview2_dl.download_and_install(
                    manifest={"version": "159.0.4402.70", "sources": [{"kind": "zip", "url": f"{base_url}/good.zip", "sha256": good_sha, "size": len(good_bytes)}]},
                    exe_dir=exe_sp, data_dir=data_sp, allowed_hosts=None, progress=False,
                )
            disk_guard_ok = picked_sp == data_sp / "webview" / "runtime" and (not ok_sp) and dir_sp is None and "空间不足" in detail_sp and len(range_hits) == hits_before

            # 进度窗禁用 WS_EX_TOPMOST 遵循不在游戏上放置顶窗口红线 且清扫临时目录跳过存活进程
            sweep_root = root / "sweep"
            sweep_root.mkdir()
            alive_stage = sweep_root / f".webview2-stage-{os.getpid()}-1-1-0"
            dead_stage = sweep_root / ".webview2-stage-99999999-1-1-0"
            alive_stage.mkdir()
            dead_stage.mkdir()
            old_ts = 1_600_000_000
            os.utime(alive_stage, (old_ts, old_ts))
            os.utime(dead_stage, (old_ts, old_ts))
            webview2_dl._sweep_stale_temp(sweep_root, max_age=60)
            topmost_and_sweep_ok = (webview2_dl.PROGRESS_EX_STYLE & 0x00000008) == 0 and alive_stage.is_dir() and not dead_stage.exists()

            # net_route.urlopen 在 backup is None 分支保持原 HTTPException 不改包装类型
            import http.client as _hc
            fake_opener = mock.Mock()
            fake_opener.open.side_effect = _hc.RemoteDisconnected("bye")
            raw_http_exc_ok = False
            with mock.patch.object(net_route, "_build_opener", return_value=fake_opener):
                try:
                    net_route.urlopen("http://127.0.0.1:9999/no-backup", timeout=3)
                except _hc.RemoteDisconnected:
                    raw_http_exc_ok = True

            # 多文件真实 CAB 解压输出远超 4KB 管道上限 验证临时文件承接输出绝不死锁
            cab_src = root / "cab_src"
            cab_src.mkdir()
            (cab_src / "msedgewebview2.exe").write_bytes(b"MZ")
            for idx in range(260):
                (cab_src / f"res_{idx:03d}.dat").write_bytes(b"x")
            ddf = root / "test.ddf"
            ddf_lines = [
                ".OPTION EXPLICIT",
                f'.Set DiskDirectory1="{root}"',
                '.Set CabinetNameTemplate="multi.cab"',
                ".Set Cabinet=on",
                ".Set Compress=off",
            ] + [f'"{p}"' for p in sorted(cab_src.iterdir())]
            ddf.write_text("\r\n".join(ddf_lines) + "\r\n", encoding="utf-8")
            mk = subprocess.run(
                ["makecab.exe", "/F", str(ddf)],
                cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=webview2_dl.CREATE_NO_WINDOW,
            )
            cab_out = root / "cab_out"
            cab_no_deadlock_ok = False
            if mk.returncode == 0 and (root / "multi.cab").is_file():
                extracted_cab = webview2_dl.extract_archive(root / "multi.cab", "cab", cab_out)
                cab_no_deadlock_ok = (extracted_cab / "msedgewebview2.exe").is_file() and (extracted_cab / "res_259.dat").is_file()
        finally:
            server.shutdown()
            server.server_close()
    finally:
        shutil.rmtree(root, ignore_errors=True)

    return {
        f"免安装下载支持主源失败切备源、12 路 Range 并发与 ZIP_LZMA 解压落盘且无临时残留（range_hits={len(range_hits)}）": ranged_failover_ok,
        "SHA-256 校验失败拦截篡改包并清理临时文件不污染目标目录": tamper_blocked_ok,
        "程序目录不可写时自动降级落盘 DATA_DIR/webview/runtime 且可被探测到": fallback_data_ok,
        "用户取消下载立即中止不留半截目录": cancel_ok,
        "压缩包路径越界（ZipSlip）被拦截且不落盘": zipslip_ok,
        "下载地址白名单仅放行授权 HTTPS 域且拦截 userinfo、非标端口与未授权跳转": allowlist_ok and redirect_blocked_ok,
        "隔离损坏窗口缓存时保留降级目录 DATA_DIR/webview/runtime 不误挪": runtime_preserved_ok,
        "manifest.json 走香港备用线路且大体积 zip 包不走香港中转": hk_route_ok,
        "落盘前校验微软 Authenticode 签名 拦截无签名伪造包并放行真实签名": sig_guard_ok,
        "在线 manifest 拒绝低于内置版本的降级清单并放行高版本": manifest_floor_ok,
        "磁盘空间不足时自动降级有空间目录或下载前零联网直接提示": disk_guard_ok,
        "进度窗禁用 WS_EX_TOPMOST 且清扫暂存目录跳过存活进程 PID": topmost_and_sweep_ok,
        "net_route.urlopen 无香港备源分支保持原 HTTPException 异常类型": raw_http_exc_ok,
        "多文件真实 CAB 解压不因标准输出写满管道而死锁": cab_no_deadlock_ok,
    }


def suspend_and_settings_checks():
    """验证非直播页最小化条件挂起、WebView2 内置设置瘦身与公开门面隔离。"""
    import threading
    import types

    win_state = SimpleNamespace(Normal=0, Minimized=1, Maximized=2)
    mem_level = SimpleNamespace(Normal="Normal", Low="Low")
    fake_modules = {
        "System": types.ModuleType("System"),
        "System.Windows": types.ModuleType("System.Windows"),
        "System.Windows.Forms": types.ModuleType("System.Windows.Forms"),
        "Microsoft": types.ModuleType("Microsoft"),
        "Microsoft.Web": types.ModuleType("Microsoft.Web"),
        "Microsoft.Web.WebView2": types.ModuleType("Microsoft.Web.WebView2"),
        "Microsoft.Web.WebView2.Core": types.ModuleType("Microsoft.Web.WebView2.Core"),
    }
    fake_modules["System"].Action = lambda fn: fn
    fake_modules["System.Windows.Forms"].FormWindowState = win_state
    fake_modules["Microsoft.Web.WebView2.Core"].CoreWebView2MemoryUsageTargetLevel = mem_level

    class FakeAwaiter:
        def __init__(self, result=True, error=None, deferred=False):
            self._result = result
            self._error = error
            self._deferred = deferred
            self._cb = None

        def OnCompleted(self, cb):  # noqa: N802
            if self._deferred:
                self._cb = cb
            else:
                cb()

        def complete(self):
            if self._cb is not None:
                cb, self._cb = self._cb, None
                cb()

        def GetResult(self):  # noqa: N802
            if self._error is not None:
                raise self._error
            return self._result

    class FakeTask:
        def __init__(self, result=True, error=None, deferred=False):
            self.awaiter = FakeAwaiter(result=result, error=error, deferred=deferred)

        def GetAwaiter(self):  # noqa: N802
            return self.awaiter

    class FakeSettings:
        def __init__(self, fail_attr=None):
            self.fail_attr = fail_attr
            self.values = {}

        def __setattr__(self, name, value):
            if name in ("fail_attr", "values"):
                super().__setattr__(name, value)
                return
            if name == self.fail_attr:
                raise AttributeError(name)
            self.values[name] = value

    class FakeCore:
        def __init__(self, source="http://127.0.0.1:5000/matches", playing=False, fail_suspend=False,
                     settings=None, suspend_result=True, task_error=None, deferred=False):
            self.Source = source
            self.IsDocumentPlayingAudio = playing
            self.IsSuspended = False
            self.MemoryUsageTargetLevel = None
            self.Settings = settings if settings is not None else FakeSettings()
            self.fail_suspend = fail_suspend
            self.suspend_result = suspend_result
            self.task_error = task_error
            self.deferred = deferred
            self.wv = None
            self.last_task = None
            self.visible_at_suspend = None
            self.suspend_calls = 0
            self.resume_calls = 0
            self.suspended_event = threading.Event()

        def TrySuspendAsync(self):  # noqa: N802
            if self.fail_suspend:
                raise NotImplementedError("unsupported")
            if self.wv is not None:
                self.visible_at_suspend = self.wv.Visible
                if self.wv.Visible:
                    raise RuntimeError("HRESULT 0x8007139F ERROR_INVALID_STATE")
            self.suspend_calls += 1
            self.last_task = FakeTask(result=self.suspend_result, error=self.task_error, deferred=self.deferred)
            if self.task_error is None and self.suspend_result:
                self.IsSuspended = True
                self.suspended_event.set()
            return self.last_task

        def Resume(self):  # noqa: N802
            self.resume_calls += 1
            self.IsSuspended = False

    def make_api(core, state=0):
        wv = SimpleNamespace(CoreWebView2=core, Visible=True, Reload=lambda: None)
        core.wv = wv
        form = SimpleNamespace(
            WindowState=state,
            IsDisposed=False,
            Disposing=False,
            Visible=True,
            Handle=SimpleNamespace(ToInt64=lambda: 1),
            browser=SimpleNamespace(webview=wv),
        )
        closed = threading.Event()
        api = app_window.WindowApi("http://127.0.0.1:5000/")
        api._window = SimpleNamespace(native=form, events=SimpleNamespace(closed=closed))
        api._on_ui = lambda fn: fn()
        return api, form, closed

    watch_urls = [
        "/esports/live1/watch",
        "http://127.0.0.1:5000/esports/live1/watch",
        "/esports/streamers",
        "/esports/streamers/",
        "/recordings/watch?v=1",
        "http://127.0.0.1:5000/ESPORTS/LIVE1/WATCH",
    ]
    non_watch_urls = [
        "/",
        "/matches",
        "/recordings",
        "/esports",
        "/settings",
        "",
        None,
        "/matches?next=/watch",
    ]
    url_ok = all(app_window._is_watch_url(u) for u in watch_urls) and not any(
        app_window._is_watch_url(u) for u in non_watch_urls
    )

    with mock.patch.dict(sys.modules, fake_modules):
        # 非直播页最小化先降水位 再经定时器延迟挂起 还原时恢复
        core_bg = FakeCore("http://127.0.0.1:5000/matches")
        api_bg, form_bg, _ = make_api(core_bg, state=win_state.Normal)
        with mock.patch.object(app_window, "SUSPEND_DELAY_SECONDS", 0.05):
            api_bg._sync_memory_target(core_bg)
            form_bg.WindowState = win_state.Minimized
            api_bg._sync_memory_target()
            before_delay_ok = core_bg.MemoryUsageTargetLevel == "Low" and core_bg.suspend_calls == 0
            waited = core_bg.suspended_event.wait(timeout=1.5)
            after_delay_ok = (
                waited and core_bg.suspend_calls == 1 and api_bg._suspended is True
                and core_bg.visible_at_suspend is False and form_bg.browser.webview.Visible is False
            )
            form_bg.WindowState = win_state.Normal
            api_bg._sync_memory_target()
            restored_ok = (
                core_bg.MemoryUsageTargetLevel == "Normal"
                and core_bg.resume_calls == 1
                and api_bg._suspended is False
                and form_bg.browser.webview.Visible is True
            )
            api_bg._cancel_suspend_timer()
        non_watch_cycle_ok = before_delay_ok and after_delay_ok and restored_ok

        # Task 返回 False 故障或挂起在途提前还原与旧代次回调均安全回退可见性
        core_false = FakeCore("http://127.0.0.1:5000/matches", suspend_result=False)
        api_false, form_false, _ = make_api(core_false, state=win_state.Minimized)
        api_false._try_suspend_on_ui(core_false)
        false_ok = (
            api_false._suspended is False and api_false._suspend_unsupported is False
            and form_false.browser.webview.Visible is True
        )
        core_fault = FakeCore("http://127.0.0.1:5000/matches", task_error=RuntimeError("transient COM"))
        api_fault, form_fault, _ = make_api(core_fault, state=win_state.Minimized)
        api_fault._try_suspend_on_ui(core_fault)
        fault_ok = (
            api_fault._suspended is False and api_fault._suspend_unsupported is False
            and form_fault.browser.webview.Visible is True
        )
        core_race = FakeCore("http://127.0.0.1:5000/matches", deferred=True)
        api_race, form_race, _ = make_api(core_race, state=win_state.Minimized)
        api_race._schedule_suspend(delay=10.0)
        old_gen = api_race._suspend_gen
        api_race._try_suspend_on_ui(core_race, gen=old_gen)
        form_race.WindowState = win_state.Normal
        api_race._resume_if_suspended(core_race)
        core_race.last_task.awaiter.complete()
        race_ok = (
            api_race._suspended is False and form_race.browser.webview.Visible is True
            and core_race.resume_calls >= 1
        )
        core_stale = FakeCore("http://127.0.0.1:5000/matches")
        api_stale, _, _ = make_api(core_stale, state=win_state.Minimized)
        api_stale._schedule_suspend(delay=10.0)
        stale_gen = api_stale._suspend_gen
        api_stale._cancel_suspend_timer()
        api_stale._try_suspend_on_ui(core_stale, gen=stale_gen)
        stale_ok = core_stale.suspend_calls == 0 and api_stale._suspended is False
        async_and_gen_ok = false_ok and fault_ok and race_ok and stale_ok

        # 内存水位切换不支持时 挂起与恢复仍可独立运行
        core_dec = FakeCore("http://127.0.0.1:5000/matches")
        api_dec, form_dec, _ = make_api(core_dec, state=win_state.Minimized)
        api_dec._memory_target_unsupported = True
        with mock.patch.object(app_window, "SUSPEND_DELAY_SECONDS", 0.05):
            api_dec._sync_memory_target()
            dec_sus = core_dec.suspended_event.wait(timeout=1.5) and core_dec.suspend_calls == 1
            form_dec.WindowState = win_state.Normal
            api_dec._sync_memory_target()
            dec_res = core_dec.resume_calls == 1 and api_dec._suspended is False
            api_dec._cancel_suspend_timer()
        decoupled_ok = dec_sus and dec_res

        # 直播页 录像播放页 与有声页最小化仅降水位 不调用 TrySuspendAsync
        guarded_ok = True
        for src, playing in (
            ("http://127.0.0.1:5000/esports/live1/watch", False),
            ("http://127.0.0.1:5000/esports/streamers", False),
            ("http://127.0.0.1:5000/recordings/watch?v=1", False),
            ("http://127.0.0.1:5000/matches", True),
        ):
            c = FakeCore(src, playing=playing)
            a, _, _ = make_api(c, state=win_state.Minimized)
            a._sync_memory_target(c)
            a._cancel_suspend_timer()
            a._try_suspend_on_ui(c)
            guarded_ok = guarded_ok and c.MemoryUsageTargetLevel == "Low" and c.suspend_calls == 0

        # 延迟到达前提前还原或开始导航 会取消待挂起定时器
        core_early = FakeCore("http://127.0.0.1:5000/matches")
        api_early, form_early, _ = make_api(core_early, state=win_state.Minimized)
        with mock.patch.object(app_window, "SUSPEND_DELAY_SECONDS", 0.15):
            api_early._sync_memory_target(core_early)
            form_early.WindowState = win_state.Normal
            api_early._sync_memory_target()
            cancelled_on_restore = api_early._suspend_timer is None
            form_early.WindowState = win_state.Minimized
            api_early._sync_memory_target()
            api_early._on_navigation_starting(None, None)
            cancelled_on_nav = api_early._suspend_timer is None
        early_not_suspended = not core_early.suspended_event.wait(timeout=0.25) and core_early.suspend_calls == 0
        early_cancel_ok = cancelled_on_restore and cancelled_on_nav and early_not_suspended

        # TrySuspendAsync 抛异常时自动熔断 不再抛异常也不重复尝试
        core_err = FakeCore("http://127.0.0.1:5000/matches", fail_suspend=True)
        api_err, _, _ = make_api(core_err, state=win_state.Minimized)
        api_err._try_suspend_on_ui(core_err)
        api_err._schedule_suspend(delay=0.01)
        fuse_ok = api_err._suspend_unsupported is True and api_err._suspended is False and api_err._suspend_timer is None

        # _bring_to_front 先恢复渲染进程再执行后续唤回动作
        events = []
        core_front = FakeCore("http://127.0.0.1:5000/matches")
        api_front, _, _ = make_api(core_front, state=win_state.Normal)
        api_front._suspended = True
        real_resume = core_front.Resume
        core_front.Resume = lambda: (events.append("resume"), real_resume())
        with mock.patch.object(app_window._user32, "IsIconic", lambda _h: (events.append("iconic"), False)[1]), \
             mock.patch.object(app_window._user32, "SetForegroundWindow", lambda _h: True):
            api_front._bring_to_front()
        front_resume_ok = events == ["resume", "iconic"] and api_front._suspended is False

        # _configure_settings 关闭 4 项开关 单属性失败不影响其余项且只执行一次
        expected_settings = {
            "IsStatusBarEnabled": False,
            "AreDefaultScriptDialogsEnabled": False,
            "IsSwipeNavigationEnabled": False,
            "IsPinchZoomEnabled": False,
        }
        s_all = FakeSettings()
        core_s1 = FakeCore(settings=s_all)
        api_s1, _, _ = make_api(core_s1)
        api_s1._configure_settings(core_s1)
        first_all_ok = all(s_all.values.get(k) is False for k in expected_settings)
        s_all.values["IsStatusBarEnabled"] = True
        api_s1._configure_settings(core_s1)
        once_ok = s_all.values["IsStatusBarEnabled"] is True
        s_partial = FakeSettings(fail_attr="IsSwipeNavigationEnabled")
        core_s2 = FakeCore(settings=s_partial)
        api_s2, _, _ = make_api(core_s2)
        api_s2._configure_settings(core_s2)
        settings_ok = (
            api_s1._settings_configured is True
            and first_all_ok
            and once_ok
            and api_s2._settings_configured is True
            and s_partial.values == {k: False for k in expected_settings if k != "IsSwipeNavigationEnabled"}
        )

    # 校验公开门面未泄露新增内部方法与状态
    facade = app_window._build_js_api_facade(app_window.WindowApi("http://127.0.0.1:5000/"))
    facade_names = {name for name in dir(facade) if not name.startswith("__")}
    internal_names = {
        "_configure_settings",
        "_cancel_suspend_timer",
        "_schedule_suspend",
        "_resume_if_suspended",
        "_run_delayed_suspend",
        "_try_suspend_on_ui",
        "_suspend_timer",
        "_suspended",
        "_suspend_unsupported",
        "_settings_configured",
    }
    facade_clean_ok = facade_names == set(app_window._PUBLIC_JS_API_METHODS) and facade_names.isdisjoint(internal_names)

    return {
        "_is_watch_url 准确识别直播与录像播放页并排除普通页面": url_ok,
        "非直播页最小化先降内存水位并延迟挂起 还原时取消挂起并恢复": non_watch_cycle_ok,
        "异步 Task 返回 False 故障 竞态还原与过期代次回调均恢复可见性": async_and_gen_ok,
        "低内存水位不支持时挂起与恢复闭环仍独立工作": decoupled_ok,
        "直播页 主播看直播 录像播放页 与有声页最小化仅降水位不挂起": guarded_ok,
        "延迟到达前还原或开始导航会取消待挂起定时器且不误挂起": early_cancel_ok,
        "TrySuspendAsync 抛出异常时自动熔断并保持窗体稳定": fuse_ok,
        "托盘唤回 _bring_to_front 先恢复渲染进程": front_resume_ok,
        "_configure_settings 关闭 4 项无用内置开关且容忍单属性缺失": settings_ok,
        "公开 JS API 门面未泄露新增内部挂起与设置方法": facade_clean_ok,
    }


def download_feedback_and_error_checks():
    """免安装下载失败原因透传、非置顶弹窗、一键打开下载页与切源/签名/滚动进度条契约。"""
    import ctypes
    import hashlib
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import zipfile
    import webview2_dl

    # 1. _message 禁用 MB_TOPMOST run_window 透传 detail 给 tell_failed 且点是打开微软下载页
    msg_calls = []

    def fake_msgbox(_hwnd, text, title, flags):
        msg_calls.append((text, title, flags))
        return webview2.IDYES

    fake_user32 = SimpleNamespace(MessageBoxW=fake_msgbox)
    with mock.patch.object(webview2, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=fake_user32))):
        webview2._message("测试提示", webview2.MB_OK | webview2.MB_ICONWARNING)
        opened_yes = []
        sample_reason = "磁盘可用空间不足（需要约 1.6 GB，当前可用 200 MB），请清理空间后再试"
        webview2.tell_failed(sample_reason, open_url=opened_yes.append)
        opened_default = []
        with mock.patch.object(webview2.webbrowser, "open", opened_default.append):
            webview2.tell_failed()
        long_reason = "网络错误\n" + ("超长细节" * 80)
        webview2.tell_failed(long_reason, open_url=lambda _u: None)

    no_calls = []

    def fake_msgbox_no(_hwnd, text, title, flags):
        no_calls.append((text, title, flags))
        return 7

    with mock.patch.object(webview2, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=SimpleNamespace(MessageBoxW=fake_msgbox_no)))):
        opened_no = []
        webview2.tell_failed("校验失败", open_url=opened_no.append)

    forwarded_details = []
    q_fail = queue.Queue()
    with mock.patch.object(webview2, "available", lambda: False), \
         mock.patch.object(webview2, "_inspect_details", lambda: ("missing", None, None, "未安装")), \
         mock.patch.object(webview2, "ask", lambda: True), \
         mock.patch.object(webview2, "install_portable", lambda **_k: (False, sample_reason, None)), \
         mock.patch.object(webview2, "tell_failed", lambda detail="", **_k: forwarded_details.append(detail)):
        webview2.run_window("http://127.0.0.1:5000/", None, q_fail)

    no_topmost_ok = (
        len(msg_calls) == 4
        and all((flags & webview2.MB_TOPMOST) == 0 and (flags & webview2.MB_SETFOREGROUND) != 0 for _, _, flags in msg_calls)
        and (msg_calls[1][2] & webview2.MB_YESNO) == webview2.MB_YESNO
        and (msg_calls[1][2] & webview2.MB_ICONWARNING) == webview2.MB_ICONWARNING
    )
    detail_and_open_ok = (
        sample_reason in msg_calls[1][0]
        and webview2.DOWNLOAD_PAGE in msg_calls[1][0]
        and opened_yes == [webview2.DOWNLOAD_PAGE]
        and opened_default == [webview2.DOWNLOAD_PAGE]
        and msg_calls[2][0] == webview2.FAILED_TEXT
        and "\n" not in msg_calls[3][0].split("失败原因：", 1)[1].split("\n", 1)[0]
        and "…" in msg_calls[3][0].split("失败原因：", 1)[1].split("\n", 1)[0]
        and opened_no == []
        and forwarded_details == [sample_reason]
        and not any(ch in (webview2.ASK_TEXT + webview2.FAILED_TEXT) for ch in "()（）")
    )

    # 2. 双源切源上报 switch 与签名阶段上报 signature 并验证进度窗 PBS_MARQUEE 状态机
    root = Path(tempfile.mkdtemp(prefix="evo-wv2-fb-"))
    try:
        good_zip = root / "good.zip"
        with zipfile.ZipFile(good_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("159.0.4402.70/msedgewebview2.exe", b"MZ" + b"A" * 1024)
        good_bytes = good_zip.read_bytes()
        good_sha = hashlib.sha256(good_bytes).hexdigest()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_HEAD(self):
                if self.path == "/good.zip":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(good_bytes)))
                    self.end_headers()
                    return
                self.send_response(500)
                self.end_headers()

            def do_GET(self):
                if self.path == "/good.zip":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(good_bytes)))
                    self.end_headers()
                    self.wfile.write(good_bytes)
                    return
                self.send_response(500)
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        try:
            exe_dir, data_dir = root / "exe", root / "data"
            exe_dir.mkdir()
            data_dir.mkdir()
            recorded_phases = []
            sig_targets = []
            manifest = {
                "version": "159.0.4402.70",
                "sources": [
                    {"kind": "zip", "url": f"{base_url}/fail.zip", "sha256": good_sha, "size": len(good_bytes)},
                    {"kind": "zip", "url": f"{base_url}/good.zip", "sha256": good_sha, "size": len(good_bytes)},
                ],
            }
            with mock.patch.object(webview2_dl, "verify_runtime_signature", lambda path: sig_targets.append(Path(path).name)):
                ok_dl, _, _ = webview2_dl.download_and_install(
                    manifest=manifest, exe_dir=exe_dir, data_dir=data_dir,
                    allowed_hosts=None, workers=1, progress=False,
                    on_progress=lambda phase, *_a: recorded_phases.append(phase),
                    verify_signature=True,
                )
        finally:
            server.shutdown()
            server.server_close()
    finally:
        shutil.rmtree(root, ignore_errors=True)

    phase_order_ok = (
        ok_dl
        and sig_targets == ["msedgewebview2.exe"]
        and "switch" in recorded_phases
        and "signature" in recorded_phases
        and recorded_phases.index("switch") < recorded_phases.index("verify") < recorded_phases.index("extract") < recorded_phases.index("signature")
        and webview2_dl._format_progress_text("switch", 0, 0, 0.0) == "当前线路不可用或较慢，正在切换备用下载源…"
        and webview2_dl._format_progress_text("signature", 1, 1, 0.0) == "正在校验组件数字签名，请稍候…"
    )

    # 模拟 Win32 控件与消息循环 验证 _run_with_progress_dialog 的 PBS_MARQUEE 与 PBM_SETMARQUEE 切换状态机
    class _FakeFn:
        def __init__(self, fn):
            self._fn = fn
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self._fn(*args)

    msg_q = queue.Queue()
    step_done = threading.Event()
    created_windows = []
    bar_msgs = []
    label_texts = []
    wnd_proc_holder = {}
    destroyed = {"value": False}
    hwnd_main, hwnd_label, hwnd_bar, hwnd_btn = 100, 101, 102, 103

    def fake_register(wc_ptr):
        wnd_proc_holder["fn"] = wc_ptr._obj.lpfnWndProc
        return 1

    def fake_create(ex_style, cls_name, text, style, *_rest):
        created_windows.append((cls_name, ex_style, style, text))
        if cls_name == "STATIC":
            return hwnd_label
        if cls_name == "msctls_progress32":
            return hwnd_bar
        if cls_name == "BUTTON":
            return hwnd_btn
        return hwnd_main

    def fake_send(hwnd, msg, wparam, lparam):
        if hwnd == hwnd_bar:
            bar_msgs.append((msg, int(wparam), int(lparam)))
        return 0

    def fake_post(hwnd, msg, wparam, lparam):
        msg_q.put((hwnd, msg, wparam, lparam))
        return 1

    def fake_get_msg(msg_ptr, _hwnd, _min, _max):
        item = msg_q.get(timeout=5)
        if item is None:
            return 0
        m = msg_ptr._obj
        m.hwnd, m.message, m.wParam, m.lParam = item
        return 1

    def fake_dispatch(msg_ptr):
        m = msg_ptr._obj
        wnd_proc_holder["fn"](m.hwnd, m.message, m.wParam, m.lParam)
        if m.message in (0x8001, 0x0111):
            step_done.set()
        return 0

    def fake_destroy(hwnd):
        if not destroyed["value"]:
            destroyed["value"] = True
            wnd_proc_holder["fn"](hwnd, 0x0002, 0, 0)
        return 1

    fake_user32_dl = SimpleNamespace(
        RegisterClassExW=_FakeFn(fake_register),
        UnregisterClassW=_FakeFn(lambda *_a: 1),
        CreateWindowExW=_FakeFn(fake_create),
        DefWindowProcW=_FakeFn(lambda *_a: 0),
        SendMessageW=_FakeFn(fake_send),
        PostMessageW=_FakeFn(fake_post),
        SetWindowTextW=_FakeFn(lambda _h, txt: label_texts.append(txt) or 1),
        EnableWindow=_FakeFn(lambda *_a: 1),
        ShowWindow=_FakeFn(lambda *_a: 1),
        UpdateWindow=_FakeFn(lambda *_a: 1),
        IsWindow=_FakeFn(lambda _h: 0 if destroyed["value"] else 1),
        DestroyWindow=_FakeFn(fake_destroy),
        PostQuitMessage=_FakeFn(lambda _c: msg_q.put(None)),
        GetMessageW=_FakeFn(fake_get_msg),
        TranslateMessage=_FakeFn(lambda *_a: 1),
        DispatchMessageW=_FakeFn(fake_dispatch),
        SystemParametersInfoW=_FakeFn(lambda *_a: 1),
        LoadCursorW=_FakeFn(lambda *_a: 1),
    )
    fake_gdi32 = SimpleNamespace(GetStockObject=_FakeFn(lambda *_a: 1))
    fake_kernel32 = SimpleNamespace(GetModuleHandleW=_FakeFn(lambda *_a: 1))
    fake_comctl32 = SimpleNamespace(InitCommonControlsEx=_FakeFn(lambda *_a: 1))
    dll_map = {"user32": fake_user32_dl, "gdi32": fake_gdi32, "kernel32": fake_kernel32, "comctl32": fake_comctl32}

    def dialog_worker(on_progress, cancel_ev):
        for args in (
            ("download", 50, 100, 1024 * 1024),
            ("switch", 0, 0, 0.0),
            ("download", 25, 100, 2 * 1024 * 1024),
            ("download", 10, 0, 1024 * 1024),
            ("download", 80, 100, 2 * 1024 * 1024),
            ("verify", 100, 100, 0.0),
            ("extract", 1, 1, 0.0),
            ("signature", 1, 1, 0.0),
        ):
            step_done.clear()
            on_progress(*args)
            step_done.wait(timeout=2)
        step_done.clear()
        fake_post(hwnd_main, 0x0111, 2, 0)
        step_done.wait(timeout=2)
        return True, f"cancelled={cancel_ev.is_set()}", None

    with mock.patch.object(webview2_dl.os, "name", "nt"), \
         mock.patch.object(ctypes, "WinDLL", side_effect=lambda name, **_k: dll_map[name]):
        dlg_ok, dlg_detail, _ = webview2_dl._run_with_progress_dialog(dialog_worker)

    bar_created = next((item for item in created_windows if item[0] == "msctls_progress32"), None)
    bar_style_ok = bar_created is not None and (bar_created[2] & 0x08) == 0x08
    pbm_setpos = 0x0402
    pbm_setmarquee = 0x040A
    relevant_msgs = [(m, wp) for m, wp, _lp in bar_msgs if m in (pbm_setpos, pbm_setmarquee)]
    marquee_seq_ok = (
        dlg_ok
        and dlg_detail == "cancelled=True"
        and bar_style_ok
        and relevant_msgs == [
            (pbm_setpos, 500),
            (pbm_setmarquee, 1),
            (pbm_setmarquee, 0),
            (pbm_setpos, 250),
            (pbm_setmarquee, 1),
            (pbm_setmarquee, 0),
            (pbm_setpos, 800),
            (pbm_setmarquee, 1),
            (pbm_setmarquee, 0),
        ]
        and "当前线路不可用或较慢，正在切换备用下载源…" in label_texts
        and "正在校验组件完整性…" in label_texts
        and "正在解压免安装 WebView2 组件，请稍候…" in label_texts
        and "正在校验组件数字签名，请稍候…" in label_texts
    )

    return {
        "免安装下载失败透传中文原因、禁用弹窗强置顶并支持点是打开微软下载页": no_topmost_ok and detail_and_open_ok,
        "双源切源与签名阶段上报中文文案并在不确定阶段启用原生滚动进度条": phase_order_ok and marquee_seq_ok,
    }


def nav_retry_and_fallback_checks():
    """本机面板导航失败契约：EVO_LOGW 告警、后台短超时探活、短退避自动重试、深色无边框兜底页与白名单门面安全。"""
    import logging
    import threading
    import splash
    from webview.event import Event
    from webview.platforms import winforms

    class _CaptureWarn(logging.Handler):
        def __init__(self):
            super().__init__(logging.INFO)
            self.records = []

        def emit(self, record):
            self.records.append((record.levelno, record.getMessage()))

    def make_panel_api(url="http://127.0.0.1:5000/"):
        reloads = []
        navigated = []
        fallback_htmls = []
        splash_removed = []
        reload_event = threading.Event()
        fallback_event = threading.Event()

        def do_reload():
            reloads.append(True)
            reload_event.set()

        def do_navigate(target):
            navigated.append(target)

        def do_nav_string(content):
            fallback_htmls.append(content)
            fallback_event.set()

        core = SimpleNamespace(Navigate=do_navigate)
        source = SimpleNamespace(Scheme="http", Authority="127.0.0.1:5000", AbsoluteUri=url)
        wv = SimpleNamespace(
            Source=source,
            CoreWebView2=core,
            Reload=do_reload,
            NavigateToString=do_nav_string,
        )
        form = SimpleNamespace(
            IsDisposed=False,
            Disposing=False,
            Visible=True,
            Handle=SimpleNamespace(ToInt64=lambda: 1),
            browser=SimpleNamespace(webview=wv),
        )
        closed = threading.Event()
        api = app_window.WindowApi(url)
        api._window = SimpleNamespace(native=form, events=SimpleNamespace(closed=closed))
        api._splash = SimpleNamespace(remove=lambda: splash_removed.append(True))
        api._on_ui = lambda fn: fn()
        return api, wv, reloads, navigated, fallback_htmls, splash_removed, reload_event, fallback_event

    evo_logger = logging.getLogger("evo")

    # 1. ConnectionAborted / Unknown / UnexpectedError 立即输出 EVO_LOGW、触发非阻塞探活并短退避自动 Reload
    errors_ok = True
    for status_name in ("ConnectionAborted", "Unknown", "UnexpectedError"):
        api, wv, reloads, _, fallback_htmls, _, reload_ev, _ = make_panel_api("http://127.0.0.1:5000/matches")
        probe_calls = []
        probe_done = threading.Event()

        class _FakeConn:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        def fake_connect(addr, timeout=None):
            probe_calls.append((addr, timeout, threading.current_thread().name))
            probe_done.set()
            if status_name == "Unknown":
                raise ConnectionRefusedError("refused")
            return _FakeConn()

        cap = _CaptureWarn()
        evo_logger.addHandler(cap)
        try:
            with mock.patch.object(app_window, "NAV_RETRY_DELAYS", (0.02, 0.04), create=True), \
                 mock.patch("socket.create_connection", side_effect=fake_connect):
                api._on_navigation_completed(wv, SimpleNamespace(IsSuccess=False, WebErrorStatus=status_name))
                got_probe = probe_done.wait(timeout=0.2)
                got_reload = reload_ev.wait(timeout=0.2)
            if hasattr(api, "_cancel_nav_retry"):
                api._cancel_nav_retry(reset_count=True)
        finally:
            evo_logger.removeHandler(cap)

        warn_msgs = [msg for lvl, msg in cap.records if lvl == logging.WARNING]
        logged_ok = any(status_name in m and "http://127.0.0.1:5000/matches" in m for m in warn_msgs)
        probed_ok = (
            got_probe
            and len(probe_calls) == 1
            and probe_calls[0][0] == ("127.0.0.1", 5000)
            and probe_calls[0][1] == getattr(app_window, "PANEL_PROBE_TIMEOUT", 0.5)
            and probe_calls[0][2] != threading.current_thread().name
        )
        errors_ok = errors_ok and logged_ok and probed_ok and got_reload and len(reloads) == 1 and fallback_htmls == []

    # 2. OperationCanceled 与非本机/异端口 URL 失败不打告警、不探活、不重试、不渲染兜底页
    ignored_ok = True
    for src, status_name in (
        (SimpleNamespace(Scheme="http", Authority="127.0.0.1:5000", AbsoluteUri="http://127.0.0.1:5000/"), "OperationCanceled"),
        (SimpleNamespace(Scheme="https", Authority="example.com", AbsoluteUri="https://example.com/"), "ConnectionAborted"),
        (SimpleNamespace(Scheme="http", Authority="127.0.0.1:5001", AbsoluteUri="http://127.0.0.1:5001/"), "Unknown"),
    ):
        api, wv, reloads, _, fallback_htmls, _, reload_ev, _ = make_panel_api("http://127.0.0.1:5000/")
        wv.Source = src
        probe_calls = []
        cap = _CaptureWarn()
        evo_logger.addHandler(cap)
        try:
            with mock.patch.object(app_window, "NAV_RETRY_DELAYS", (0.02, 0.04), create=True), \
                 mock.patch("socket.create_connection", side_effect=lambda *a, **k: probe_calls.append(a)):
                api._on_navigation_completed(wv, SimpleNamespace(IsSuccess=False, WebErrorStatus=status_name))
                fired = reload_ev.wait(timeout=0.08)
            if hasattr(api, "_cancel_nav_retry"):
                api._cancel_nav_retry(reset_count=True)
        finally:
            evo_logger.removeHandler(cap)
        warn_msgs = [msg for lvl, msg in cap.records if lvl == logging.WARNING]
        ignored_ok = ignored_ok and not fired and reloads == [] and fallback_htmls == [] and probe_calls == [] and warn_msgs == []

    # 3. 重试耗尽后渲染深色无边框兜底页 移除启动画面 并验证 about:blank 成功不清除兜底态 真实面板成功才重置
    api_fb, wv_fb, reloads_fb, navigated_fb, htmls_fb, splash_rm_fb, reload_ev_fb, _ = make_panel_api("http://127.0.0.1:5000/")
    with mock.patch.object(app_window, "NAV_RETRY_DELAYS", (0.02, 0.02), create=True), \
         mock.patch("socket.create_connection", side_effect=OSError("down")):
        # 第 1 次失败 -> 调度重试 1
        api_fb._on_navigation_completed(wv_fb, SimpleNamespace(IsSuccess=False, WebErrorStatus="ConnectionAborted"))
        r1 = reload_ev_fb.wait(timeout=0.2)
        reload_ev_fb.clear()
        api_fb._on_navigation_starting(wv_fb, None)
        # 第 2 次失败 -> 调度重试 2
        api_fb._on_navigation_completed(wv_fb, SimpleNamespace(IsSuccess=False, WebErrorStatus="Unknown"))
        r2 = reload_ev_fb.wait(timeout=0.2)
        reload_ev_fb.clear()
        api_fb._on_navigation_starting(wv_fb, None)
        # 第 3 次失败 -> 重试耗尽 渲染深色无边框兜底页
        api_fb._on_navigation_completed(wv_fb, SimpleNamespace(IsSuccess=False, WebErrorStatus="UnexpectedError"))
    # NavigateToString 触发 about:blank 成功 不应清除 _showing_fallback
    blank_wv = SimpleNamespace(Source=SimpleNamespace(Scheme="about", Authority="", AbsoluteUri="about:blank"))
    api_fb._on_navigation_completed(blank_wv, SimpleNamespace(IsSuccess=True, WebErrorStatus="Unknown"))
    kept_fallback = getattr(api_fb, "_showing_fallback", False) is True
    html_text = htmls_fb[0] if htmls_fb else ""
    dark_bg = splash.THEMES["dark"]["bg"]
    dark_tb = splash.THEMES["dark"]["titlebar"]
    fallback_ok = (
        r1 and r2
        and len(reloads_fb) == 2
        and len(htmls_fb) == 1
        and splash_rm_fb == [True]
        and kept_fallback
        and dark_bg in html_text
        and dark_tb in html_text
        and "begin_drag" in html_text
        and "minimize" in html_text
        and "close" in html_text
        and "reload_panel" in html_text
        and "open_panel_in_browser" in html_text
        and "UnexpectedError" in html_text
        and "127.0.0.1" in html_text
        and ("代理" in html_text or "加速器" in html_text)
    )
    # 真实面板页导航成功时重置重试计数与兜底标记
    api_fb._on_navigation_completed(wv_fb, SimpleNamespace(IsSuccess=True, WebErrorStatus="Unknown"))
    reset_on_success_ok = (
        getattr(api_fb, "_nav_retry_count", -1) == 0
        and api_fb._retry_panel is False
        and getattr(api_fb, "_showing_fallback", None) is False
    )

    # 4. 白名单门面暴露 reload_panel / open_panel_in_browser 仅操作构造期固化 URL 且拒绝网页传参
    facade = app_window._build_js_api_facade(api_fb)
    opened_urls = []
    facade_names = {name for name in dir(facade) if not name.startswith("__")}
    if {"reload_panel", "open_panel_in_browser"}.issubset(facade_names):
        with mock.patch("webbrowser.open", side_effect=lambda u: opened_urls.append(u) or True):
            reloaded_now = facade.reload_panel()
            opened_now = facade.open_panel_in_browser()
            try:
                facade.open_panel_in_browser("https://evil.example/")
                rejected_open_arg = False
            except TypeError:
                rejected_open_arg = True
            try:
                facade.reload_panel("https://evil.example/")
                rejected_reload_arg = False
            except TypeError:
                rejected_reload_arg = True
        facade_ok = (
            reloaded_now is True
            and opened_now is True
            and navigated_fb == ["http://127.0.0.1:5000/"]
            and opened_urls == ["http://127.0.0.1:5000/"]
            and rejected_open_arg
            and rejected_reload_arg
            and facade_names.isdisjoint({"_nav_retry_count", "_nav_retry_timer", "_nav_lock", "_showing_fallback", "_probe_panel_port"})
        )
    else:
        facade_ok = False

    # 5. _on_navigation_starting 与 run() 退出时取消未触发的重试定时器
    api_cancel, wv_cancel, reloads_cancel, _, _, _, reload_ev_cancel, _ = make_panel_api("http://127.0.0.1:5000/")
    with mock.patch.object(app_window, "NAV_RETRY_DELAYS", (0.12, 0.24), create=True), \
         mock.patch("socket.create_connection", side_effect=OSError("down")):
        api_cancel._on_navigation_completed(wv_cancel, SimpleNamespace(IsSuccess=False, WebErrorStatus="ConnectionAborted"))
        had_timer = getattr(api_cancel, "_nav_retry_timer", None) is not None
        api_cancel._on_navigation_starting(wv_cancel, None)
        cleared_on_start = getattr(api_cancel, "_nav_retry_timer", None) is None
    fired_after_start = reload_ev_cancel.wait(timeout=0.2)

    # 验证 run() finally 退出清理取消待触发重试定时器
    run_api_holder = {}
    real_window_api = app_window.WindowApi

    def capture_api(url=""):
        inst = real_window_api(url)
        run_api_holder["api"] = inst
        return inst

    fake_win = mock.Mock(native=None)
    fake_win.events.before_show = Event(fake_win, True)
    fake_win.events.shown = Event(fake_win, True)
    fake_win.events.loaded = Event(fake_win, True)
    fake_win.events.closed = threading.Event()

    def fake_start(*_a, **_k):
        inst = run_api_holder["api"]
        if hasattr(inst, "_schedule_nav_retry"):
            inst._schedule_nav_retry(1)

    with mock.patch.object(winforms, "renderer", "edgechromium"), \
         mock.patch.object(app_window, "_PriorityWatcher"), \
         mock.patch.object(app_window, "WindowApi", side_effect=capture_api), \
         mock.patch.object(app_window, "NAV_RETRY_DELAYS", (5.0,), create=True), \
         mock.patch.object(app_window.webview, "create_window", return_value=fake_win), \
         mock.patch.object(app_window.webview, "start", side_effect=fake_start):
        app_window.run("http://127.0.0.1:5000/")
    cleared_on_exit = getattr(run_api_holder["api"], "_nav_retry_timer", "missing") is None
    cancel_ok = had_timer and cleared_on_start and (not fired_after_start) and reloads_cancel == [] and cleared_on_exit

    return {
        "本机导航失败（ConnectionAborted/Unknown/UnexpectedError）立即打 EVO_LOGW、后台探活并短退避自动 Reload": errors_ok,
        "OperationCanceled 与非本机/异端口导航失败不触发告警、探活、重试或兜底页": ignored_ok,
        "自动重试耗尽后渲染深色无边框兜底页（含拖动/关闭/刷新/浏览器打开与代理提示）且真实面板加载成功后重置": fallback_ok and reset_on_success_ok,
        "JS API 白名单门面仅暴露固化本机 URL 的 reload_panel 与 open_panel_in_browser 且拒绝网页传参": facade_ok,
        "新导航开始与窗口 run() 退出时均取消待触发重试定时器": cancel_ok,
    }


def main():
    print("WebView2 检查：没有时问要不要装，不装就用浏览器，不用 IE 内核")
    checks = {}
    for part in (detect_checks, install_checks, window_process_checks, tray_checks, panel_port_checks,
                 renderer_checks, mime_checks, unblock_checks, blackscreen_and_shell_checks,
                 portable_download_checks, suspend_and_settings_checks, download_feedback_and_error_checks,
                 nav_retry_and_fallback_checks):
        checks.update(part())
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() is not False else 1)
