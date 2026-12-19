"""数据文件夹搬家（2026-10-20 用户决定）：设置页"更改位置"，和老玩家从 C 盘自动搬到程序旁边（paths.py 第 4 条）。
另外每次打开都把数据文件夹记进 C 盘的指路文件（remember_location，2026-11-30）。

用户选一个文件夹（如 D:\\Games），数据放进它下面的 Evo Tracker Data（选的就叫这个名字时直接用它）。
和一键更新一样在托盘程序的后台线程里做，面板每半秒问一次进度（state）：
1. 检查（check）：Apex 开着不搬（免得丢掉正在记录的这一局）；不能是现在的位置、不能在现在的数据文件夹里面
   （或反过来）、不能在程序文件夹里（换版本时会被一起删掉）；要能写入、空间够（数据大小 × 1.1 + 50 MB）。
   那里已经有 Evo 的数据：不合并、不覆盖，问用户"改用那份"还是取消（2026-10-20 用户决定）
2. 搬（_run）：暂停记录 → 复制 Evo 自己的数据库、截图、运行记录、设置、自己选的提示音、开箱截图（数据库用 SQLite 的备份功能，其他文件逐个复制；
   窗口的缓存 webview\\ 正在用，不搬；数据文件夹里别的东西不碰）→
   核对（每个文件的大小、数据库的局数和完整性）→ 在新位置写 _moved_from.json → 改指路文件（Evo.exe 旁边和
   %LOCALAPPDATA%\\Evo 里的 data_location.txt，见 paths.py）→ 打开新的 Evo（--wait-pid 等这个退出）→ 托盘程序退出。
   任何一步出错：删掉复制了一半的东西，指路文件不改，接着用原来的位置
3. 新位置的 Evo 打开后（after_start）：数据库读得出来，就删掉旧位置里搬走的那些（只删搬走的和窗口缓存，别的不动；
   文件夹空了也删掉），顶部提示一次（2026-10-20 用户决定：新位置打开成功后自动删）。`_moved_from.json` 先校验结构
   （2026-12-06：`from` 只能是**有盘符**的本机路径（`paths.local_drive_absolute`：从 NAS 搬回本机时 NAS 上的旧数据
   留着不删，删除不跨网络，顶部照样提示一次旧的还在哪）、里面有 `data\\evo.db`，`items` 只能是 ITEMS 里的名字，每项删之前再确认它就在旧文件夹里
   ——数据文件夹可能整个来自别人的电脑，不能让它删数据文件夹以外的目录），不对就改名成 `.bad`、记一行日志、照常启动
改用那里已有的数据（use_existing）：不复制，只改指路文件、重新打开；现在的数据留在原处，不删。
录像（数据文件夹里的 recordings）不跟着搬、也不删，可能有几百 GB（2026-12-10 用户定的）：搬之前在设置页说一句，
搬完顶部说有几个、还在哪、怎么在录像页里看到。
只有打包好的 Evo 能搬（用源码运行时数据在安装版的数据文件夹，见 source_run.py）。

职责拆分（纯结构拆分，行为与公开接口不变）：
- data_move_fs.py：路径与磁盘空间检查、SQLite 备份核对、逐文件复制、指路文件写入与旧目录安全清理（无全局状态）
- 本模块（data_move.py）：托盘钩子、搬迁任务状态机、重启交接、启动后收尾与自动搬迁守护
"""

import os
import sqlite3
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

import app_settings
import data_move_fs
import paths
from data_move_fs import (
    CHUNK,
    DELETE_RETRY,
    ITEMS,
    MARKER,
    SQLITE_TEMP,
    MoveError,
    describe_data,
    existing_ancestor as _existing_ancestor,  # noqa: F401  # panel_recordings.py 使用
    games_count as _games,
    inside as _inside,
    marker_problem as _marker_problem,
    on_network as _on_network,
    read_json as _read_json,
    recordings_in,
    reject_marker as _reject_marker,
    target_for,
    writable as _writable,
    write_json as _write_json,
)

QUIT_DELAY = 1.5  # 秒：新的 Evo 打开后，旧的等一下再退出，让页面先显示"正在重新打开"
OLD_EXIT_WAIT = 120  # 秒：新的 Evo 最多等旧的退出这么久
RESULT_KEY = "data_move_result"  # app_settings：上次搬家的结果，窗口顶部显示一次
AUTO_FAILED_KEY = "data_move_auto_failed"  # app_settings：自动搬到程序旁边失败过（不再自动试，设置页可以手动改）
REMEMBER_SOURCES = ("program", "default", "pointer")  # paths.resolve_data_dir 的来源：这几种要记进 C 盘的指路文件

_hooks = None  # 托盘程序接上（connect）：{"game_running", "hold", "quit", "relaunch"}；单独运行面板时没有，不能搬
_lock = threading.Lock()
_job = {}  # 正在搬：phase（copying / verifying / restarting / failed）、target、done、total、error、auto

__all__ = [
    "AUTO_FAILED_KEY",
    "CHUNK",
    "DELETE_RETRY",
    "ITEMS",
    "MARKER",
    "OLD_EXIT_WAIT",
    "QUIT_DELAY",
    "REMEMBER_SOURCES",
    "RESULT_KEY",
    "SQLITE_TEMP",
    "MoveError",
    "after_start",
    "auto_target",
    "blocker",
    "busy",
    "check",
    "connect",
    "delete_old",
    "describe_data",
    "dismiss",
    "move_files",
    "recordings_in",
    "relaunch",
    "relaunch_args",
    "remember_location",
    "start",
    "state",
    "supported",
    "take_result",
    "target_for",
    "unsupported_reason",
    "verify",
    "watch_auto_move",
    "write_pointers",
]


def connect(game_running, hold, quit_app, relaunch):
    """托盘程序启动时接上：game_running() Apex 在不在运行；hold(True/False) 暂停 / 恢复记录；
    quit_app() 像点了"退出"一样退出；relaunch(auto) 打开新的 Evo（它会等这个退出；auto：自动搬的）。"""
    global _hooks
    _hooks = {"game_running": game_running, "hold": hold, "quit": quit_app, "relaunch": relaunch}


def supported():
    """能不能在 Evo 里搬：打包好的 Evo、托盘程序在运行、数据文件夹不是环境变量指定的（测试、源码运行）。"""
    return bool(paths.FROZEN and _hooks is not None and paths.DATA_SOURCE != "env")


def unsupported_reason():
    if not paths.FROZEN or paths.DATA_SOURCE == "env":
        return "用源码运行（或用环境变量指定了数据文件夹）时不能在这里改位置"
    if _hooks is None:
        return "单独运行面板时不能改位置，请从 Evo 打开"
    return None


def blocker():
    """现在不能搬的原因（显示在按钮旁边）；可以搬返回 None。"""
    reason = unsupported_reason()
    if reason:
        return reason
    if _hooks["game_running"]():
        return "Apex 正在运行：关掉游戏后再搬，免得丢掉正在记录的这一局"
    if busy():
        return "正在搬，请稍等"
    return None


def busy():
    with _lock:
        return _job.get("phase") in ("copying", "verifying", "restarting")


def state():
    """面板显示什么：没在搬（也没失败）返回 None；否则 {"phase", "target", "percent", "done_mb", "total_mb", "error"}。"""
    with _lock:
        job = dict(_job)
    if not job:
        return None
    if job.get("total"):
        job["percent"] = min(100, int(job["done"] * 100 / job["total"]))
        job["done_mb"], job["total_mb"] = round(job["done"] / 2**20), max(1, round(job["total"] / 2**20))
    else:
        job["percent"], job["done_mb"], job["total_mb"] = 0, 0, 0
    return job


def dismiss():
    """失败提示上点了"知道了"。"""
    with _lock:
        if _job.get("phase") == "failed":
            _job.clear()


def take_result():
    """上次搬家的结果（窗口顶部显示一次就不再显示）；没有返回 None。"""
    result = app_settings.get(RESULT_KEY)
    if result is not None:
        app_settings.set_value(RESULT_KEY, None)
    return result


# ---------- 检查与文件操作边界 ----------

def check(chosen, current=None, exe_dir=None):
    """检查能不能搬到 chosen（用户选的文件夹）。返回 {"target", "problem"（不能搬的原因或 None）,
    "existing"（那里已有的数据：局数、最近一局，或 None）, "size_mb", "free_gb"}。current、exe_dir 是测试时替换用的。"""
    return data_move_fs.check_target(
        chosen,
        current or paths.DATA_DIR,
        exe_dir or paths.EXE_DIR,
        inside_fn=_inside,
        writable_fn=_writable,
    )


def verify(src, target, files):
    """核对：每个文件都在、大小一样（数据库看局数和完整性）。对不上抛出 MoveError。"""
    data_move_fs.verify_moved(src, target, files, games_fn=_games)


def move_files(src, target, progress=None, on_verify=None, cleanup=None):
    """把 src 里要搬的东西复制到 target 并核对，返回搬了的顶层项（名字列表，新的 Evo 打开后据此删旧的）。
    出错就删掉这次复制的、建的，抛出 MoveError。progress(已复制, 一共)：字节数。"""
    return data_move_fs.move_files(src, target, progress=progress, on_verify=on_verify, verify_fn=verify, cleanup=cleanup)


def write_pointers(target, exe_dir=None, local_dir=None):
    """改指路文件：Evo.exe 旁边的 data_location.txt（程序文件夹写不进去就算了），和 %LOCALAPPDATA%\\Evo 里的那份
    （数据搬回 C 盘默认位置时删掉它）。见 paths.py。"""
    data_move_fs.write_pointers(target, exe_dir or paths.EXE_DIR, local_dir or paths.LOCAL_DIR)


def delete_old(old, items, retry=DELETE_RETRY, log=None):
    """删掉旧位置里搬走的顶层项和窗口缓存（别的不动）；文件夹空了也删掉。返回没删掉的项。
    每一项都要能对回 old 里的一项才删（2026-12-06：items 可能是别人写的 `..`、绝对路径，
    `(old / item).resolve().parent` 不等于 `old.resolve()` 就跳过、记一行日志）。"""
    return data_move_fs.delete_old(old, items, retry=retry, log=log or _log())


# ---------- 搬 ----------

def start(chosen, use_existing=False, auto=False):
    """开始搬（后台线程）。use_existing：那里已经有 Evo 的数据时改用那份（不复制）。auto：自动从 C 盘搬到程序旁边。
    不能搬时抛出 MoveError。"""
    reason = blocker()
    if reason:
        raise MoveError(reason)
    result = check(chosen)
    if result["problem"]:
        raise MoveError(result["problem"])
    if result["existing"] is not None and not use_existing:
        raise MoveError("那里已经有一份 Evo 的数据：请选\"改用那份数据\"，或者换一个文件夹")
    if use_existing and result["existing"] is None:
        raise MoveError("那里没有 Evo 的数据")
    target = Path(result["target"])
    with _lock:
        if _job.get("phase") in ("copying", "verifying", "restarting"):
            raise MoveError("正在搬，请稍等")
        _job.clear()
        _job.update(phase="copying", target=str(target), done=0, total=0, auto=auto, use_existing=use_existing)
    threading.Thread(target=_run, args=(paths.DATA_DIR, target, use_existing, auto), name="data-move",
                     daemon=True).start()


def _set(**fields):
    with _lock:
        _job.update(fields)


def _run(src, target, use_existing, auto):
    _hooks["hold"](True)
    log = _log()
    move_cleanup = {}
    move_completed = False
    marker_written = False
    pointers_touched = False
    pointer_snapshot = None
    try:
        if use_existing:
            items = []
            log(f"数据文件夹：改用 {target} 里已有的数据（原来的 {src} 留着不动）")
        else:
            log(f"数据文件夹：开始从 {src} 搬到 {target}")
            items = move_files(src, target, progress=lambda done, total: _set(done=done, total=total),
                               on_verify=lambda: _set(phase="verifying"), cleanup=move_cleanup)
            move_completed = True
        marker_written = True
        _write_json(target / MARKER, {"from": str(src), "items": items, "keep_old": use_existing, "auto": auto,
                                      "recordings": recordings_in(src),  # 现在就数：新的 Evo 不去连 NAS 上的旧位置
                                      "time": f"{datetime.now():%Y-%m-%d %H:%M:%S}"})
        pointer_snapshot = data_move_fs.snapshot_pointers(paths.EXE_DIR, paths.LOCAL_DIR)
        pointers_touched = True
        write_pointers(target)
        _set(phase="restarting")
        log(f"数据文件夹：已经{'搬' if not use_existing else '改'}到 {target}，重新打开 Evo")
        _hooks["relaunch"](auto)
        threading.Timer(QUIT_DELAY, _hooks["quit"]).start()
    except Exception as e:  # noqa: BLE001  出错：数据还在原来的位置，接着用
        if pointers_touched:
            data_move_fs.restore_pointers(pointer_snapshot)
        if marker_written:
            try:
                (target / MARKER).unlink(missing_ok=True)
            except OSError:
                pass
        if not use_existing and move_completed:
            data_move_fs.cleanup_target(target, **move_cleanup)
        error = str(e) if isinstance(e, MoveError) else f"出错了：{e}"
        log(f"数据文件夹：没搬成（{error}），接着用原来的位置 {src}\n{traceback.format_exc()}")
        if auto:
            app_settings.set_value(AUTO_FAILED_KEY, error)
        _hooks["hold"](False)
        _set(phase="failed", error=error)


def remember_location(log, data_dir=None, source=None, local_dir=None, frozen=None):
    """每次打开都把数据文件夹记进 C 盘的指路文件 %LOCALAPPDATA%\\Evo\\data_location.txt（2026-11-30 用户定的，
    为安装程序做准备）。以前只有搬过家才写，没搬过的玩家装了安装版（装到别的文件夹）、或者把新版本解压到别处，
    新的 Evo 找不到原来的数据（paths.py 第 3 条）。只改 C 盘这份，不写 Evo.exe 旁边的那份：
    写了那份，整个文件夹（程序和旁边的数据）挪到别处时，就会指到已经不在的旧位置。
    数据在 C 盘默认位置（legacy / local）、用环境变量或源码运行时不写；已经一样就不动。写了才记日志。"""
    data_dir = Path(data_dir or paths.DATA_DIR)
    source = source or paths.DATA_SOURCE
    local_dir = Path(local_dir or paths.LOCAL_DIR)
    frozen = paths.FROZEN if frozen is None else frozen
    if not frozen or source not in REMEMBER_SOURCES:
        return False
    local = local_dir / paths.POINTER_NAME
    old = paths.read_pointer(local)
    if old is not None and _same_path(old, data_dir):
        return False
    try:
        data_move_fs.write_text_atomic(local, f"{data_dir}\n")
    except OSError as e:
        log(f"没能把数据文件夹的位置记进 {local}（{e}）：换了程序文件夹时可能要在设置页手动选回这份数据")
        return False
    log(f"把数据文件夹的位置记进了 {local}" + (f"（原来记的是 {old}）" if old else "")
        + "：装了安装版、换了程序文件夹也找得到这份数据")
    return True


def _same_path(a, b):
    return paths.same_path(a, b)


def relaunch(auto=False):
    """打开新的 Evo（打包好的 Evo.exe），让它等这个退出后再启动（--wait-pid），用新的数据文件夹。
    带上这次启动时的参数（如测试用的 --no-window、--game）；用户在窗口里点的"开始搬"，去掉 --background，
    搬完要看得到窗口；开机时自动搬的，留着（不弹窗口）。"""
    import updater  # 用它的 spawn：去掉 PyInstaller 的环境变量，新开的 Evo 不是自己的子进程

    args = relaunch_args(sys.argv[1:], keep_background=auto)
    updater.spawn([sys.executable, *args, "--wait-pid", str(os.getpid())], paths.EXE_DIR)


def relaunch_args(argv, keep_background):
    """重新打开时带上的参数：去掉上次的 --wait-pid；keep_background=False 时也去掉 --background。"""
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
        elif a == "--wait-pid":
            skip = True
        elif not a.startswith("--wait-pid=") and (keep_background or a != "--background"):
            out.append(a)
    return out


# ---------- 新的 Evo 打开后 ----------

def after_start(log, data_dir=None):
    """新位置的 Evo 打开后调用（托盘程序启动时）：刚搬过家就删掉旧位置里搬走的东西，结果交给面板显示一次。
    标记文件不对（2026-12-06：数据文件夹可能整个来自别人的电脑，这个文件里写什么就不能照什么做；
    `from:null`、`items:[".."]`、绝对路径都不能让它删东西）就改名成 `.bad`、记一行日志、照常启动，不崩。
    `from` 是网络路径（从 NAS 搬回来）时不算写错：一样都不删，当作"旧的留着"，顶部说一句。"""
    data_dir = Path(data_dir or paths.DATA_DIR)
    marker = data_dir / MARKER
    if not marker.exists():
        return
    info = _read_json(marker)
    source = info.get("from") if isinstance(info, dict) else None
    if _on_network(source):  # 从网络盘（NAS）搬回来：那边的旧数据留着不删、也不去连它，顶部照样说一句旧的还在哪
        info["keep_old"] = True
    else:
        problem = "读不出来（不是 JSON）" if info is None else _marker_problem(info, source)
        if problem:
            _reject_marker(marker, log, problem)
            return
    old = Path(info["from"])
    message = {"ok": True, "to": str(data_dir), "from": str(old), "kept": bool(info.get("keep_old")), "left": []}
    videos = info.get("recordings")
    if type(videos) is int and videos > 0:  # 录像没有搬：顶部说有几个、还在哪
        message["videos"] = videos
        # 录像页看的是新位置的 recordings 时，才说"剪切到新位置"就能看到（设置里另选了录像保存位置的，剪过去也看不到）
        message["videos_movable"] = not app_settings.get("recording_dir")
    try:
        games = _games(data_dir / "data" / "evo.db") if (data_dir / "data" / "evo.db").is_file() else 0
    except sqlite3.Error as e:
        log(f"数据文件夹：新位置 {data_dir} 的数据库读不出来（{e}），旧位置 {old} 的数据先不删")
        message.update(ok=False, kept=True)
        app_settings.set_value(RESULT_KEY, message)
        marker.unlink(missing_ok=True)
        return
    if not info.get("keep_old") and not paths.same_path(old, data_dir):
        left = delete_old(old, info.get("items", []), log=log)
        message["left"] = left
        log(f"数据文件夹：已经搬到 {data_dir}（{games} 局），删掉了旧位置 {old} 里的数据"
            + (f"；这些没删掉：{'、'.join(left)}" if left else ""))
    else:
        log(f"数据文件夹：改用 {data_dir}（{games} 局）；原来位置 {old} 的数据留着")
    message["games"] = games
    app_settings.set_value(RESULT_KEY, message)
    app_settings.set_value(AUTO_FAILED_KEY, None)
    marker.unlink(missing_ok=True)


# ---------- 老玩家：自动从 C 盘搬到程序旁边 ----------

def auto_target():
    """要不要自动搬：数据还在 C 盘旧的默认位置（paths.py 的 "legacy"）、程序旁边能放、以前没自动搬失败过。
    要搬返回程序旁边的文件夹，不搬返回 None。"""
    if paths.DATA_SOURCE != "legacy" or not supported() or app_settings.get(AUTO_FAILED_KEY):
        return None
    folder = paths.default_data_dir(paths.EXE_DIR)
    if folder is None or paths.has_data(folder):  # 程序旁边已经有一份数据：不合并，不自动搬（设置页可以手动改）
        return None
    return folder


def watch_auto_move(log, stop, check_seconds=30):
    """托盘程序启动后在后台等着：要自动搬、Apex 没在运行时就开始搬（搬完 Evo 会重新打开一次）。"""
    def loop():
        target = auto_target()
        if target is None:
            return
        log(f"数据文件夹：数据还在 C 盘旧的默认位置 {paths.DATA_DIR}，等 Apex 没在运行时自动搬到 {target}")
        while not stop.is_set():
            if not _hooks["game_running"]() and not busy():
                try:
                    start(target, auto=True)
                except MoveError as e:
                    log(f"数据文件夹：自动搬到 {target} 没开始（{e}），接着用 {paths.DATA_DIR}；可以在设置页手动改")
                    app_settings.set_value(AUTO_FAILED_KEY, str(e))
                return
            stop.wait(check_seconds)

    threading.Thread(target=loop, name="data-auto-move", daemon=True).start()


def _log():
    """写进 Evo 的运行记录（托盘程序的 logger）。"""
    import logging

    return logging.getLogger("evo").info
