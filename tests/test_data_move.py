"""数据文件夹放在哪里、搬家（paths.py、data_move.py，2026-10-20 用户决定）：

- 找数据文件夹的顺序：环境变量 → 程序旁边的 data_location.txt → 程序旁边已有数据库的 Evo Tracker Data（2026-11-30）
  → C 盘的指路文件 → C 盘旧的默认位置（有数据时，等着搬）→ 程序旁边的 Evo Tracker Data（在临时文件夹里、写不进去时用 C 盘）
- 每次打开把数据文件夹记进 C 盘的指路文件（2026-11-30，装了安装版也找得到）；C 盘默认位置、源码运行时不写
- 检查新位置：现在的位置、互相包含、程序文件夹里、相对路径都不行；那里已有 Evo 的数据时写出几局、不合并
- 盘不在（打错盘符、U 盘拔了、NAS 连不上）：马上说找不到、请换一个位置（2026-12-10）；录像保存位置用的是同一个检查
- 搬：复制、核对（文件大小、数据库局数），窗口缓存不搬；核对不过就删掉复制的、原来的不动
- 指路文件：程序旁边和 C 盘各一份；搬回 C 盘默认位置时删掉 C 盘那份
- 新位置的 Evo 打开后：只删旧位置里搬走的和窗口缓存，用户自己的文件不动；结果在窗口顶部说一次
- 录像不跟着搬、也不删（2026-12-10）：旧位置有录像时，搬之前设置页说一句，搬完顶部说有几个、还在哪、怎么看到；没录像不说
- 整个流程（假装是打包好的 Evo，托盘程序的几个动作换成记录）：Apex 开着不搬；搬的时候按住记录；搬完打开新的 Evo、退出
- 老玩家：数据还在 C 盘旧的默认位置时自动搬到程序旁边；自动搬失败过、程序旁边已有数据时不自动搬
- 用源码运行：安装版搬过家后，跟着 C 盘的指路文件找到新位置
- 新位置要完整路径（2026-12-06）：网络盘（NAS）**可以**；`\\\\?\\C:\\…` 不能当新位置；`\\\\?\\C:\\…\\Evo` 也算得出在程序文件夹里。
  要删的旧目录（`_moved_from.json` 的 `from`）再严一档，只认有盘符的本机路径（`paths.local_drive_absolute`）：
  从 NAS 搬回本机时 NAS 上的旧数据留着不删，也就不去连记录里写的网络地址
- `_moved_from.json` 先校验结构再删（2026-12-06）：`from` 要是有盘符的本机路径、里面有 data\\evo.db，
  `items` 只能是 ITEMS 里那几个名字；不对就改名成 `.bad`、记日志、照常启动（不能每次打开都崩）；
  每一项删之前再确认它就在旧文件夹里（`items:[".."]`、绝对路径都删不到外面去）
- 设置页：用源码运行时不能改（写出原因）；"下一步"检查后显示结果；搬的时候不让改别的
- 程序文件夹写不进去（如解压到 Program Files，2026-12-01）：真的去掉一个临时文件夹的写入权限试；总览页最上面醒目地提示、
  写出那个文件夹，没有"知道了"；能写、用源码运行时不提示
全部用临时文件夹，不碰正式数据。

运行：python tests/test_data_move.py
"""

import _winapi
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path
from unittest import mock

from fake_game import _TEMP, report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import data_move
import panel_app
import panel_overview
import panel_packs
import panel_recordings
import paths
import source_run
import storage

ROOT = Path(tempfile.mkdtemp(prefix="evo-move-", dir=_TEMP))


def fresh(name):
    folder = ROOT / name
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    return folder


def make_data(folder, games=3):
    """一个假的数据文件夹：数据库（games 局）、截图、日志、设置、自己选的提示音、开箱截图、窗口缓存。"""
    folder = Path(folder)
    conn = storage.connect(folder / "data" / "evo.db")
    for i in range(games):
        storage.insert_match(conn, {"placement": i + 1, "ended_at": f"2026-10-2{i} 21:00:00"})
    conn.close()
    (folder / "captures" / "live" / "run1").mkdir(parents=True)
    (folder / "captures" / "live" / "run1" / "01.png").write_bytes(b"x" * 300_000)
    (folder / "logs").mkdir()
    (folder / "logs" / "evo.log").write_text("记录\n", encoding="utf-8")
    (folder / "settings.json").write_text("{}", encoding="utf-8")
    (folder / "sounds" / "custom").mkdir(parents=True)
    (folder / "sounds" / "custom" / "xp.wav").write_bytes(b"w" * 2000)
    (folder / "packs").mkdir()
    (folder / "packs" / "a1b2.webp").write_bytes(b"p" * 3000)
    (folder / "webview").mkdir()
    (folder / "webview" / "cache.bin").write_bytes(b"c" * 1000)
    return folder


def add_videos(folder):
    """往数据文件夹的 recordings 里放 3 个（假）录像：一个月份文件夹、一个高光文件夹；_ 开头的临时文件夹里的不算。"""
    for rel in ("2026-12/a.mp4", "2026-12/b.mp4", "highlights/c.mp4", "_temp/d.mp4"):
        video = Path(folder) / "recordings" / rel
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"v" * 10)
    return 3


def games_in(folder):
    conn = sqlite3.connect(Path(folder) / "data" / "evo.db")
    try:
        return conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    finally:
        conn.close()


def resolve_checks():
    out = {}
    exe, local = fresh("r/apps/Evo"), fresh("r/local/Evo")
    out["设了 EVO_DATA_DIR：用它"] = paths.resolve_data_dir({"EVO_DATA_DIR": str(ROOT)}, True, exe, local)[1] == "env"
    out["用源码运行：项目文件夹"] = paths.resolve_data_dir({}, False, exe, local, app_dir=ROOT) == (ROOT, "project")
    with mock.patch.object(paths, "_in_temp", lambda p: False):
        found = paths.resolve_data_dir({}, True, exe, local)
        out[f"打包版、什么都没有：程序旁边的 Evo Tracker Data，并建好文件夹（{found[1]}）"] = (
            found == (exe.parent / "Evo Tracker Data", "default") and found[0].is_dir())
        make_data(local)
        out["C 盘旧的默认位置有数据库：先接着用（等着搬）"] = paths.resolve_data_dir({}, True, exe, local) == (local, "legacy")
        moved = fresh("r/moved/Evo Tracker Data")
        (local / "data_location.txt").write_text(str(moved), encoding="utf-8")
        out["C 盘有指路文件、指的文件夹在：用它"] = paths.resolve_data_dir({}, True, exe, local) == (moved, "pointer")
        shutil.rmtree(moved)
        out["指路文件指的文件夹不在了：不用它"] = paths.resolve_data_dir({}, True, exe, local)[1] == "legacy"
        (exe / "data_location.txt").write_text(str(ROOT / "r" / "E盘"), encoding="utf-8")
        out["程序旁边有 data_location.txt：最优先"] = paths.resolve_data_dir({}, True, exe, local) == (ROOT / "r" / "E盘", "program")
        nowhere = ROOT / "r" / "没有这个盘" / "x" / "Evo"
        shutil.rmtree(local)
        out["程序旁边建不了文件夹：用 C 盘"] = paths.resolve_data_dir({}, True, nowhere, local) == (local, "local")
    out["程序在临时文件夹里（在压缩包里直接双击）：用 C 盘，不在临时文件夹旁边放数据"] = \
        paths.resolve_data_dir({}, True, fresh("r/tmpexe/Evo"), local)[1] == "local"
    return out


def pointer_checks():
    """2026-11-30（为安装程序做准备）：程序旁边已有数据库时排在 C 盘指路文件前面；每次打开把数据文件夹记进 C 盘的指路文件。"""
    out = {}
    exe, local = fresh("p/apps/Evo"), fresh("p/local/Evo")
    sibling = exe.parent / "Evo Tracker Data"
    other = make_data(fresh("p/other/Evo Tracker Data"))
    (local / "data_location.txt").write_text(str(other), encoding="utf-8")
    empty = fresh("p/empty/Evo")
    with mock.patch.object(paths, "_in_temp", lambda p: False):
        out["程序旁边没有数据：照旧跟着 C 盘的指路文件"] = paths.resolve_data_dir({}, True, exe, local) == (other, "pointer")
        shutil.rmtree(sibling, ignore_errors=True)
        make_data(sibling)
        out["程序旁边已有数据库：用它，不被指路文件拉到别的那份上（一台电脑上几份 Evo）"] = (
            paths.resolve_data_dir({}, True, exe, local) == (sibling, "default"))
        probe = fresh("p/probe/Evo")
        found = paths.resolve_data_dir({}, True, probe, empty, create=False)
        out["只看不建（看别的 Evo 用哪份数据时）：说是程序旁边，但不建文件夹"] = (
            found == (probe.parent / "Evo Tracker Data", "default") and not found[0].exists())
    logs = []
    remember = lambda d, src, where, frozen=True: data_move.remember_location(logs.append, d, src, where, frozen)  # noqa: E731
    out["打包版、数据在程序旁边：记进 C 盘的指路文件"] = (
        remember(sibling, "default", empty) and paths.read_pointer(empty / "data_location.txt") == sibling
        and "装了安装版" in logs[-1])
    out["已经一样：不再写、不记日志"] = not remember(sibling, "default", empty) and len(logs) == 1
    out["换了一份数据：改过来，日志写原来记的"] = remember(other, "program", empty) and "原来记的是" in logs[-1]
    blank = fresh("p/blank/Evo")
    out["数据在 C 盘默认位置、源码运行、环境变量：不写"] = (
        not remember(blank, "legacy", blank) and not remember(blank, "local", blank)
        and not remember(sibling, "default", blank, frozen=False) and not remember(sibling, "env", blank)
        and not (blank / "data_location.txt").exists())
    with mock.patch.object(paths, "_in_temp", lambda p: False):
        out["装了安装版（装到别的文件夹）：靠 C 盘的指路文件找到原来的数据"] = (
            paths.resolve_data_dir({}, True, fresh("p/installed/Evo Tracker"), empty) == (other, "pointer"))
    return out


def check_checks():
    out = {}
    current, exe = make_data(fresh("c/E/Evo Tracker Data")), fresh("c/E/Evo Tracker")
    out['选 D:\\Games → 放在 D:\\Games\\Evo Tracker Data；选的就叫这个名字时直接用'] = (
        data_move.target_for("D:\\Games") == Path("D:\\Games\\Evo Tracker Data")
        and data_move.target_for('"D:\\Evo Tracker Data"') == Path("D:\\Evo Tracker Data"))
    problem = lambda chosen: data_move.check(chosen, current, exe)["problem"]  # noqa: E731
    out["就是现在的位置：不搬"] = "已经在这里" in problem(current.parent)
    out["在现在的数据文件夹里面：不搬"] = "里面" in problem(current / "data")
    nested = make_data(fresh("c2/Evo Tracker Data/old"))  # 选 c2 → 放在 c2\Evo Tracker Data，现在的数据在它里面
    out["现在的数据文件夹在新位置里面：不搬"] = "里面" in (data_move.check(ROOT / "c2", nested, exe)["problem"] or "")
    out["放在程序文件夹里：不搬（换版本时会被一起删掉）"] = "程序文件夹" in problem(exe)
    out["相对路径：请写完整的路径"] = "完整的路径" in problem("Games")
    out["没写：请先选一个文件夹"] = "请先选" in problem("  ")
    other = make_data(fresh("c/F/Evo Tracker Data"), games=5)
    result = data_move.check(other.parent, current, exe)
    out[f"那里已经有 Evo 的数据：写出几局、最近一局，不算问题（{result['existing']}）"] = (
        result["problem"] is None and result["existing"] == {"games": 5, "last": "2026-10-24 21:00"})
    result = data_move.check(ROOT / "c" / "G", current, exe)
    out[f"能搬：写出要搬多大、那个盘还剩多少，试写时建的文件夹不留下（{result['size_mb']} MB）"] = (
        result["problem"] is None and result["existing"] is None and result["free_gb"] is not None
        and not (ROOT / "c" / "G").exists())
    return out


def missing_drive_checks():
    """盘不在（打错盘符、U 盘拔了、NAS 连不上）：马上说找不到。2026-12-10 以前 `_writable` 会一直往上一级找，停不下来。
    数着问了几次"在不在"，太多就叫停，测试自己不会卡住。"""
    out = {}
    real = Path.exists

    def limited(answer):
        asked = []

        def exists(self, **kwargs):
            asked.append(self)
            if len(asked) > 50:
                raise RuntimeError("一直往上一级找，停不下来")
            return answer(self, **kwargs)
        return mock.patch.object(Path, "exists", exists)

    def said(fn, *args, answer=real):
        with limited(answer):
            try:
                return fn(*args)
            except RuntimeError as e:
                return str(e)

    letter = next((c for c in "QRSTUVWXYZPONMLKJIHGFED" if not os.path.exists(f"{c}:\\")), None)
    if letter:  # 这台电脑上没有的盘（26 个盘符都占满了就不测这一项）
        want = f"找不到 {letter} 盘，请换一个位置"
        answers = [said(panel_recordings.folder_problem, f"{letter}:\\录像\\Evo"),
                   said(panel_recordings.folder_problem, f"{letter}:\\"),
                   said(lambda p: data_move.check(p, ROOT / "没有的", ROOT / "也没有的")["problem"], f"{letter}:\\Games")]
        out[f"录像保存位置、数据位置填了不存在的盘：马上说找不到，请换一个（{answers}）"] = answers == [want] * 3
    # 网络位置不真的去连：一律当作不在
    nas = said(data_move._writable, "\\\\NAS\\share\\Evo", answer=lambda p, **kwargs: False)
    out[f"录像保存位置填了连不上的 NAS：也是马上说找不到（{nas}）"] = nas == "找不到 \\\\NAS\\share，请换一个位置"
    deep = ROOT / "n" / "没有" / "的" / "文件夹"
    out["盘在、文件夹还没建：照旧能用，试写时建的不留下"] = (
        said(panel_recordings.folder_problem, str(deep)) is None and not (ROOT / "n").exists())
    return out


def move_checks():
    out = {}
    src = make_data(fresh("m/old"))
    target = ROOT / "m" / "new" / "Evo Tracker Data"
    seen = []
    items = data_move.move_files(src, target, progress=lambda done, total: seen.append((done, total)))
    out[f"复制：数据库、截图、日志、设置、自己选的提示音、开箱截图都在，窗口缓存不搬（{items}）"] = (
        items == ["captures", "data", "logs", "packs", "settings.json", "sounds"] and games_in(target) == 3
        and (target / "captures" / "live" / "run1" / "01.png").stat().st_size == 300_000
        and (target / "sounds" / "custom" / "xp.wav").stat().st_size == 2000
        and not (target / "webview").exists())
    with mock.patch.object(paths, "DATA_DIR", target):
        shot = panel_packs._shot_path("packs/a1b2.webp")
    out[f"搬完以后，开箱记录的截图在新位置找得到（{shot}）"] = shot is not None and shot.stat().st_size == 3000
    # 以后往数据文件夹里放新东西，忘了加进 ITEMS（搬家时落下）、evo.iss（卸载时删不干净）就会红
    code = Path(data_move.__file__).parent
    made = {name for py in code.glob("*.py")
            for name in re.findall(r'\bDATA_DIR\s*/\s*"([^"]+)"', py.read_text(encoding="utf-8"))}
    left = made - set(data_move.ITEMS) - {"webview", "recordings"}  # 窗口缓存会重新生成；录像现在不跟着搬
    out[f"代码里往数据文件夹放的东西都在要搬的名单里（{sorted(made)}，漏了 {sorted(left)}）"] = "packs" in made and not left
    iss = (code.parent / "tools" / "evo.iss").read_text(encoding="utf-8-sig")
    left = [name for name in [*data_move.ITEMS, *made] if f"DataDir + '\\{name}'" not in iss]
    out[f"卸载时选了删数据：这几样都删（漏了 {left}）"] = not left
    out["进度：最后一次等于总大小"] = bool(seen) and seen[-1][0] == seen[-1][1] > 0
    out["复制完原来的还在（新位置的 Evo 打开后才删）"] = games_in(src) == 3
    bad = ROOT / "m" / "bad" / "Evo Tracker Data"
    with mock.patch.object(data_move, "_games", side_effect=[3, 2]):
        try:
            data_move.move_files(src, bad)
            failed = False
        except data_move.MoveError as e:
            failed = "数据库对不上" in str(e)
    out["核对不过：报错，复制了一半的删掉，原来的不动"] = failed and not bad.exists() and games_in(src) == 3

    exe, local = fresh("m/exe"), fresh("m/local")
    data_move.write_pointers(target, exe, local)
    out["指路文件：程序旁边和 C 盘各写一份"] = (
        paths.read_pointer(exe / "data_location.txt") == target == paths.read_pointer(local / "data_location.txt"))
    data_move.write_pointers(local, exe, local)
    out["搬回 C 盘默认位置：删掉 C 盘的指路文件"] = not (local / "data_location.txt").exists()
    return out


def after_start_checks():
    out = {}
    old = make_data(fresh("a/old"))
    (old / "我的笔记.txt").write_text("用户自己的文件", encoding="utf-8")
    new = ROOT / "a" / "new" / "Evo Tracker Data"
    items = data_move.move_files(old, new)
    data_move._write_json(new / data_move.MARKER, {"from": str(old), "items": items, "keep_old": False})
    log = []
    data_move.after_start(log.append, new)
    result = data_move.take_result()
    out[f"新位置打开后：删掉旧位置搬走的和窗口缓存，用户自己的文件不动（剩下 {sorted(p.name for p in old.iterdir())}）"] = (
        sorted(p.name for p in old.iterdir()) == ["我的笔记.txt"] and not (new / data_move.MARKER).exists())
    out[f"窗口顶部说一次：搬到了哪里、几局（{result}）"] = (
        result is not None and result["ok"] and result["games"] == 3 and not result["kept"]
        and data_move.take_result() is None and any("删掉了旧位置" in line for line in log))
    shutil.rmtree(old)
    old = make_data(fresh("a/old2"))
    data_move._write_json(new / data_move.MARKER, {"from": str(old), "items": [], "keep_old": True})
    data_move.after_start(lambda _: None, new)
    result = data_move.take_result()
    out["改用那里已有的数据：原来的一样都不删"] = games_in(old) == 3 and result["kept"]
    out[f"旧位置没有录像：不提录像（{result}）"] = "videos" not in result

    old = make_data(fresh("a/old3"))
    count = add_videos(old)
    out[f"数得出旧位置有几个录像（{data_move.recordings_in(old)}），没有 recordings 文件夹算 0"] = (
        data_move.recordings_in(old) == count and data_move.recordings_in(ROOT / "a" / "没有") == 0)
    marker = {"from": str(old), "items": ["captures", "logs"], "keep_old": False, "recordings": count}
    data_move._write_json(new / data_move.MARKER, marker)
    data_move.after_start(lambda _: None, new)
    result = data_move.take_result()
    out[f"搬完：录像还在旧位置、一个没少，结果里写着有几个（{result}）"] = (
        data_move.recordings_in(old) == count and result["videos"] == count and result["videos_movable"])
    data_move._write_json(new / data_move.MARKER, marker)
    app_settings.set_value("recording_dir", str(ROOT / "a" / "录像"))
    try:
        data_move.after_start(lambda _: None, new)
    finally:
        app_settings.set_value("recording_dir", None)
    result = data_move.take_result()
    out["另选了录像保存位置：照样说有几个，但不叫人剪切（剪过去录像页也看不到）"] = result["videos"] == count and not result["videos_movable"]
    wrong = []
    for value in ("3", -1, True, None, [3], 1.5):  # 标记可能是别人写的：不是正整数就当没有
        data_move._write_json(new / data_move.MARKER, dict(marker, recordings=value))
        data_move.after_start(lambda _: None, new)
        if "videos" in (data_move.take_result() or {"videos": "没有结果"}):
            wrong.append(value)
    out[f"标记里录像个数写得不对：当没有，照常打开（{wrong}）"] = not wrong
    return out


def path_checks():
    """2026-12-06：新位置写成完整路径就行（网络盘也认）；`\\\\?\\C:\\…` 算得出在不在程序文件夹里。"""
    out = {}
    current, exe = make_data(fresh("x/E/Evo Tracker Data")), fresh("x/E/Evo Tracker")
    problem = lambda chosen: data_move.check(chosen, current, exe)["problem"]  # noqa: E731
    # 2026-12-06 维护者 #75 意见 4：数据放 NAS 的玩家现在就有，新位置允许网络路径。
    # 不拿真 UNC 跑 check：resolve / exists / is_dir 都会去问那台机器（Windows 上要等好几秒才超时），
    # 这里把那几处换成假的，只看路径判断过不过得去。
    with (mock.patch.multiple(Path, resolve=lambda self, strict=False: self, exists=lambda self: False,
                              is_dir=lambda self: False, is_file=lambda self: False),
          mock.patch.object(data_move, "_inside", lambda a, b: False),
          mock.patch.object(data_move, "_writable", lambda p: None),
          mock.patch.object(shutil, "disk_usage", lambda p: mock.Mock(free=1 << 40))):
        nas = problem("\\\\NAS\\Evo Tracker Data")
    out[f"网络路径（NAS）：允许当作新的数据位置，不拦（{nas}）"] = nas is None
    out["`\\\\?\\C:\\…` 开头的：不搬（完整路径那道关口就拦下）"] = "完整的路径" in problem(f"\\\\?\\{exe}")
    out["`\\\\.\\C:\\…` 开头的：也不搬"] = "完整的路径" in problem(f"\\\\.\\{exe}")
    other = Path(Path(__file__).resolve().drive + "\\")
    if other.exists() and other.drive.upper() != Path(tempfile.gettempdir()).drive.upper():
        folder = Path(tempfile.mkdtemp(prefix="evo-other-drive-", dir=other))
        try:
            out[f"放在别的盘（{other}）上的文件夹照旧能搬（合法用法）"] = data_move.check(folder, current, exe)["problem"] is None
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    else:
        print("  （测试所在的盘就是系统临时文件夹的盘：跳过\"放在别的盘\"那一条）")
    return out


def bad_marker_checks():
    """2026-12-06：_moved_from.json 可能跟着别人的数据文件夹一起进来（如直接放到 Evo.exe 旁边），
    不能让它删数据文件夹以外的目录，也不能让它一抛异常就崩（标记又不会被删，下次打开还崩）。"""
    out = {}
    new = make_data(fresh("b/new/Evo Tracker Data"))
    victim = make_data(fresh("b/victim"))
    (victim / "我的笔记.txt").write_text("别删", encoding="utf-8")
    marker, bad = new / data_move.MARKER, new / (data_move.MARKER + ".bad")
    logs = []
    cases = (
        ("from 写成 null", {"from": None, "items": []}),
        ("from 是相对路径", {"from": "..\\..\\victim", "items": []}),
        ("from 是 \\\\?\\ 开头", {"from": f"\\\\?\\{victim}", "items": []}),
        ("from 指的文件夹不在了", {"from": str(ROOT / "b" / "不在"), "items": []}),
        ("from 里没有 data\\evo.db", {"from": str(ROOT / "b"), "items": []}),
        ("items 不是列表", {"from": str(victim), "items": "data"}),
        ("items 里有 ..", {"from": str(victim), "items": [".."]}),
        ("items 里有绝对路径", {"from": str(victim), "items": [str(victim / "data")]}),
        ("items 里有不认得的名字", {"from": str(victim), "items": ["我的笔记.txt"]}),
        ("不是 JSON 对象", ["from"]),
    )
    for name, info in cases:
        data_move._write_json(marker, info)
        logs.clear()
        try:
            data_move.after_start(logs.append, new)
            survived = True
        except Exception:  # noqa: BLE001  标记不对时不能抛（Evo 每次启动都会崩）
            survived = False
        out[f"标记不对（{name}）：不删任何东西、改名成 .bad、记一行日志、照常启动"] = (
            survived and games_in(victim) == 3 and (victim / "我的笔记.txt").exists() and bad.is_file()
            and not marker.exists() and data_move.take_result() is None
            and any("记的搬家信息不对" in line for line in logs))

    def _no_fs(*_a, **_k):
        raise AssertionError("不该去问文件系统：网络路径一问就连那台机器，Windows 上要等好几秒才超时")

    with mock.patch.object(Path, "is_dir", _no_fs), mock.patch.object(Path, "is_file", _no_fs):
        said = data_move._marker_problem({"from": "\\\\NAS\\Evo Tracker Data", "items": []},
                                         "\\\\NAS\\Evo Tracker Data")
    out[f"from 是网络路径：光看字符串就拒了，不碰文件系统、不连 NAS（{said}）"] = (
        said is not None and "本机盘符路径" in said)

    nas = "\\\\NAS\\share\\Evo Tracker Data"
    data_move._write_json(marker, {"from": nas, "items": ["captures", "data"], "keep_old": False})
    bad.unlink(missing_ok=True)
    logs.clear()
    with (mock.patch.object(data_move, "delete_old", _no_fs), mock.patch.object(paths, "same_path", _no_fs)):
        data_move.after_start(logs.append, new)
    result = data_move.take_result()
    out[f"从网络盘搬回来：不删 NAS 上的旧数据、不去连它，顶部说旧的还在哪（{result}）"] = (
        result is not None and result["ok"] and result["kept"] and result["from"] == nas and result["games"] == 3
        and not marker.exists() and not bad.exists())

    old = make_data(fresh("b/old"))
    outside = make_data(fresh("b/outside"))
    logs.clear()
    data_move.delete_old(old, ["data", "..\\outside"], log=logs.append)
    out["删旧位置：每一项都要是旧文件夹里的一项（带 .. 的跳过、记日志），正常的那几项照删"] = (
        not (old / "data").exists() and not (old / "webview").exists() and outside.exists()
        and (outside / "data").exists() and any("不是它里面的一项" in line for line in logs))

    old, elsewhere = make_data(fresh("b/old3")), fresh("b/挪到别的盘的截图")
    shutil.rmtree(old / "captures", ignore_errors=True)
    elsewhere.mkdir(parents=True, exist_ok=True)
    (elsewhere / "01.png").write_bytes(b"x")
    _winapi.CreateJunction(str(elsewhere), str(old / "captures"))
    left = data_move.delete_old(old, ["captures", "data"], log=logs.append)
    out[f"旧位置里的截图文件夹是联接：不跟过去删，说没删掉（{left}）；别的照删"] = (
        left == ["captures"] and (elsewhere / "01.png").is_file() and not (old / "data").exists())
    os.rmdir(old / "captures")
    return out


class Hooks:
    def __init__(self, game=False):
        self.game, self.calls = game, []

    def connect(self):
        data_move.connect(game_running=lambda: self.game, hold=lambda on: self.calls.append(("hold", on)),
                          quit_app=lambda: self.calls.append(("quit",)), relaunch=lambda auto: self.calls.append(("relaunch",)))


def wait_phase(want, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = data_move.state()
        if job and job["phase"] in want:
            return job
        time.sleep(0.05)
    return data_move.state()


def as_installed(src, exe, local, source="default"):
    """假装是打包好的 Evo、数据在 src。"""
    return [mock.patch.object(paths, "FROZEN", True), mock.patch.object(paths, "DATA_DIR", src),
            mock.patch.object(paths, "DATA_SOURCE", source), mock.patch.object(paths, "EXE_DIR", exe),
            mock.patch.object(paths, "LOCAL_DIR", local), mock.patch.object(data_move, "QUIT_DELAY", 0)]


def flow_checks():
    out = {}
    src, exe, local = make_data(fresh("f/E/Evo Tracker Data")), fresh("f/E/Evo Tracker"), fresh("f/local")
    count = add_videos(src)
    patches = as_installed(src, exe, local)
    for p in patches:
        p.start()
    try:
        hooks = Hooks(game=True)
        hooks.connect()
        try:
            data_move.start(ROOT / "f" / "D")
            refused = False
        except data_move.MoveError as e:
            refused = "Apex 正在运行" in str(e)
        out["Apex 开着：不搬"] = refused and data_move.state() is None
        hooks.game = False
        data_move.start(ROOT / "f" / "D")
        job = wait_phase(("restarting", "failed"))
        time.sleep(0.2)
        target = ROOT / "f" / "D" / "Evo Tracker Data"
        out[f"搬：按住记录、复制、核对，改指路文件，打开新的 Evo，然后退出（{hooks.calls}）"] = (
            job["phase"] == "restarting" and hooks.calls == [("hold", True), ("relaunch",), ("quit",)]
            and games_in(target) == 3 and (target / data_move.MARKER).is_file()
            and paths.read_pointer(exe / "data_location.txt") == target
            and paths.read_pointer(local / "data_location.txt") == target)
        marker = data_move._read_json(target / data_move.MARKER)
        out[f"录像不搬：新位置没有，旧位置的还在，个数记给新的 Evo（{marker['recordings']}）"] = (
            not (target / "recordings").exists() and data_move.recordings_in(src) == marker["recordings"] == count)
        out["搬的时候：面板问到的是\"正在重新打开\"，不让改别的（busy）"] = data_move.busy()
        with data_move._lock:
            data_move._job.clear()

        hooks2 = Hooks()
        hooks2.connect()
        with mock.patch.object(data_move, "verify", side_effect=data_move.MoveError("核对时发现数据库对不上")):
            data_move.start(ROOT / "f" / "H")
            job = wait_phase(("failed", "restarting"))
        out[f"出错：写出原因，恢复记录，不重新打开，指路文件不改（{job.get('error')}）"] = (
            job["phase"] == "failed" and hooks2.calls == [("hold", True), ("hold", False)]
            and paths.read_pointer(exe / "data_location.txt") == target and not (ROOT / "f" / "H").exists())
        data_move.dismiss()
        out["点\"知道了\"：失败提示消失"] = data_move.state() is None

        other = make_data(fresh("f/K/Evo Tracker Data"), games=7)
        hooks3 = Hooks()
        hooks3.connect()
        try:
            data_move.start(other.parent)
            refused = False
        except data_move.MoveError as e:
            refused = "已经有一份" in str(e)
        data_move.start(other.parent, use_existing=True)
        job = wait_phase(("restarting", "failed"))
        out["那里已有数据：不选\"改用\"就不搬；选了只改指路文件、不复制"] = (
            refused and job["phase"] == "restarting" and games_in(other) == 7
            and paths.read_pointer(exe / "data_location.txt") == other)
        with data_move._lock:
            data_move._job.clear()
    finally:
        for p in patches:
            p.stop()
    return out


def auto_checks():
    out = {}
    exe, local = fresh("u/D/Evo"), make_data(fresh("u/local"))
    patches = as_installed(local, exe, local, source="legacy")
    for p in patches:
        p.start()
    try:
        Hooks().connect()
        with mock.patch.object(paths, "_in_temp", lambda p: False):
            out["数据还在 C 盘旧的默认位置：自动搬到程序旁边的 Evo Tracker Data"] = \
                data_move.auto_target() == exe.parent / "Evo Tracker Data"
            app_settings.set_value(data_move.AUTO_FAILED_KEY, "空间不够")
            out["自动搬失败过：不再自动试"] = data_move.auto_target() is None
            app_settings.set_value(data_move.AUTO_FAILED_KEY, None)
            make_data(exe.parent / "Evo Tracker Data")
            out["程序旁边已经有一份数据：不自动搬（不合并）"] = data_move.auto_target() is None
    finally:
        for p in patches:
            p.stop()
    out["用源码运行（不是打包版）：不自动搬"] = data_move.auto_target() is None
    return out


def relaunch_checks():
    args = ["--game", "notepad.exe", "--background", "--wait-pid", "123", "--no-window"]
    return {"重新打开时带上原来的参数、去掉上次的 --wait-pid；手动搬去掉 --background，自动搬留着": (
        data_move.relaunch_args(args, keep_background=False) == ["--game", "notepad.exe", "--no-window"]
        and data_move.relaunch_args(args, keep_background=True) == ["--game", "notepad.exe", "--background", "--no-window"])}


def source_run_checks():
    out = {}
    folder = fresh("s")
    pointer, local_pointer = folder / "installed_data_location.txt", folder / "local_pointer.txt"
    moved = fresh("s/新位置/Evo Tracker Data")
    pointer.write_text(str(folder / "旧位置"), encoding="utf-8")
    local_pointer.write_text(str(moved), encoding="utf-8")
    out["用源码运行：安装版搬过家（记下的文件夹不在了），跟着 C 盘的指路文件找到新位置"] = \
        source_run.installed_data_dir(pointer, local_pointer) == moved
    (folder / "旧位置").mkdir()
    out["记下的文件夹还在：照旧用它"] = source_run.installed_data_dir(pointer, local_pointer) == folder / "旧位置"
    return out


def panel_checks():
    out = {}
    panel_app.app.config["DB"] = str(_TEMP / "panel-move.db")
    storage.connect(panel_app.app.config["DB"]).close()
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    page = client.get("/settings").get_data(as_text=True)
    out["设置页有\"更改数据位置\"；用源码运行时写出不能改的原因、按钮变灰"] = (
        "更改数据位置" in page and "用源码运行" in page and 'id="move-folder" name="folder"' in page
        and 'aria-describedby="move-blocked"' in page)
    src, exe, local = make_data(fresh("p/E/Evo Tracker Data")), fresh("p/E/Evo Tracker"), fresh("p/local")
    patches = as_installed(src, exe, local)
    for p in patches:
        p.start()
    try:
        Hooks().connect()
        client.post("/data/check", data={"token": token, "folder": str(ROOT / "p" / "D")})
        page = client.get("/settings").get_data(as_text=True)
        out["没有录像：设置页不提录像不搬"] = "录像不搬" not in page
        add_videos(src)
        client.post("/data/check", data={"token": token, "folder": str(ROOT / "p" / "D")})
        page = client.get("/settings").get_data(as_text=True)
        out["有录像：上面的说明、\"开始搬\"上面各说一句录像不搬也不删"] = page.count("搬好后删掉旧位置的数据（录像不搬，也不删）。") == 2
        out["\"下一步\"以后：展开、写出要搬到哪里、有\"开始搬\"按钮"] = (
            '<details class="move-data" id="data-move" open>' in page and "开始搬" in page
            and str(ROOT / "p" / "D" / "Evo Tracker Data") in page)
        client.post("/data/check", data={"token": token, "folder": str(exe)})
        page = client.get("/settings").get_data(as_text=True)
        out["选了程序文件夹：写出不能搬的原因"] = "不能搬到这里" in page and "程序文件夹" in page
        with data_move._lock:
            data_move._job.update(phase="copying", target="D:\\x", done=5 * 2**20, total=10 * 2**20, auto=False,
                                  use_existing=False)
        page = client.get("/settings").get_data(as_text=True)
        progress = client.get("/data/progress").get_json()
        blocked = client.post("/settings/game-aspect", data={"token": token, "aspect": "4:3"}, follow_redirects=True)
        out["正在搬：顶部显示进度，进度接口给出百分比，改别的设置被拦下"] = (
            "data-move-poll=\"copying\"" in page and progress["percent"] == 50
            and "正在搬数据文件夹" in blocked.get_data(as_text=True) and app_settings.get("game_aspect") != "4:3")
        quick = client.post("/settings/game-aspect", data={"token": token, "aspect": "4:3"}, headers={"X-Evo-Fetch": "1"})
        out["正在搬：设置页改了就存（X-Evo-Fetch）也被拦下，原因写在那一行下面"] = (
            quick.status_code == 409 and quick.get_json()["ok"] is False and "正在搬数据文件夹" in quick.get_json()["text"]
            and app_settings.get("game_aspect") != "4:3")
        with data_move._lock:
            data_move._job.clear()
    finally:
        for p in patches:
            p.stop()

    def banner(**fields):
        """搬完以后顶部那一条的文字（去掉标签）。"""
        app_settings.set_value(data_move.RESULT_KEY, dict({"ok": True, "to": "D:\\新", "from": "E:\\旧", "games": 3,
                                                           "kept": False, "left": []}, **fields))
        page = client.get("/").get_data(as_text=True)
        found = re.search(r'<div class="flash flash-ok" role="status">(数据文件夹已经.*?)</div>', page)
        return re.sub(r"<[^>]+>", "", found[1]) if found else None

    look = "想在录像页里看，把 recordings 文件夹剪切到新位置。"
    cases = (
        ("搬完", {}, "数据文件夹已经搬到 D:\\新（3 局）。旧位置的数据已经删掉。", "12 个录像没有搬，还在 E:\\旧\\recordings。" + look),
        ("有几样没删掉", {"left": ["captures", "logs"]}, "数据文件夹已经搬到 D:\\新（3 局）。旧位置有几样没删掉（captures、logs），可以自己删：E:\\旧",
         "。12 个录像也在那里，别一起删了。" + look),
        ("改用那里已有的数据", {"kept": True}, "数据文件夹已经改到 D:\\新（3 局）。原来位置的数据还在 E:\\旧，不用了可以自己删掉。",
         "12 个录像也在那里，别一起删了。" + look),
    )
    for name, fields, plain, extra in cases:
        said = [banner(**fields), banner(videos=12, videos_movable=True, **fields), banner(videos=12, videos_movable=False, **fields)]
        out[f"顶部提示（{name}）：没录像和原来一样；有录像说还在哪；另选了录像保存位置不叫人剪切（{said[1]}）"] = (
            said == [plain, plain + extra, plain + extra.removesuffix(look)])
    return out


def program_dir_checks():
    out = {}
    writable = fresh("w/D/Evo")
    out["程序文件夹能写：不提示"] = paths.program_dir_unwritable(writable, frozen=True) is None
    locked = fresh("w/Program Files/Evo")
    everyone = "*S-1-1-0"  # 所有人（包括自己）：不许在这个文件夹里建文件，试完再去掉（自己是这个临时文件夹的主人，改得回来）
    denied = subprocess.run(["icacls", str(locked), "/deny", f"{everyone}:(WD)"], capture_output=True).returncode == 0
    started = time.perf_counter()
    try:
        found = paths.program_dir_unwritable(locked, frozen=True)
        source = paths.program_dir_unwritable(locked, frozen=False)
    finally:
        subprocess.run(["icacls", str(locked), "/remove:d", everyone], capture_output=True)
    elapsed = time.perf_counter() - started
    out[f"程序文件夹写不进去（真的去掉了写入权限：{denied}）：返回那个文件夹；用源码运行时不提示"] = (
        denied and found == locked and source is None)
    # 2026-12-05：以前这条路要卡好几分钟（tempfile 在 Windows 上建不了文件时换个名字试 1 万次），
    # 试一次就够，这里给个上限：慢过 10 秒就是又退回去了
    out[f"写不进去时马上返回，不卡住（{elapsed:.2f} 秒）"] = elapsed < 10

    # 杀毒软件刚扫完新文件时占用一会儿：删不掉是暂时的，不能当成"写不进去"（玩家会白收到"换个位置"的提示）
    flaky = fresh("w/flaky/Evo")
    real_unlink, tries = Path.unlink, []

    def unlink_locked_once(self, *args, **kwargs):
        if self.parent == flaky and not tries:
            tries.append(self)
            raise PermissionError(13, "文件正被别的程序占用")
        return real_unlink(self, *args, **kwargs)

    with mock.patch.object(Path, "unlink", unlink_locked_once):
        readable = paths.program_dir_unwritable(flaky, frozen=True)
    out["删不掉一次（杀毒软件占用）：隔一会儿再试，不算写不进去"] = readable is None and len(tries) == 1

    panel_app.app.config["DB"] = str(_TEMP / "panel-program-dir.db")
    storage.connect(panel_app.app.config["DB"]).close()
    client = panel_app.app.test_client()
    try:
        panel_overview._program_dir_check[:] = [Path(r"C:\Program Files\Evo")]
        page = client.get("/").get_data(as_text=True)
        start = page.find("data-program-dir")
        bar = page[start:page.find("</div>\n</div>", start)]
        panel_overview._program_dir_check[:] = [None]
        fine = client.get("/").get_data(as_text=True)
    finally:
        panel_overview._program_dir_check.clear()
    out["写不进去：总览页最上面醒目地提示（用户写的话、写出文件夹），没有对局时也显示，没有\"知道了\""] = (
        'role="alert" data-program-dir>' in page
        and "Evo 放在了需要管理员权限的文件夹里，因此录像和一键更新等功能无法正常使用。" in bar
        and r"C:\Program Files\Evo</span> 需要管理员权限才能写入" in bar and "例如你电脑的D盘或E盘" in bar
        and start < page.find("data-game-screen") and start < page.find("还没有任何对局")
        and "知道了" not in bar and "<button" not in bar)
    out["能写：总览页没有这一条；用源码运行时真的去试也是能写"] = (
        "data-program-dir" not in fine and panel_overview.unwritable_program_dir() is None)
    panel_overview._program_dir_check.clear()
    return out


def rollback_and_atomic_checks():
    """原子写入、指路文件回滚、重启失败回滚与已有目录半成品清理契约。"""
    import data_move_fs

    out = {}

    # 1. relaunch 失败回滚（普通搬迁 + use_existing）
    src = make_data(fresh("rb/src/Evo Tracker Data"), games=3)
    exe, local = fresh("rb/exe"), fresh("rb/local")
    pre_pointer = f"{src}\n"
    (exe / "data_location.txt").write_text(pre_pointer, encoding="utf-8")
    (local / "data_location.txt").write_text(pre_pointer, encoding="utf-8")
    target = ROOT / "rb" / "dst" / "Evo Tracker Data"
    patches = as_installed(src, exe, local)
    for p in patches:
        p.start()
    try:
        calls = []

        def fail_relaunch(_auto):
            calls.append(("relaunch",))
            raise OSError("relaunch failed")

        data_move.connect(
            game_running=lambda: False,
            hold=lambda on: calls.append(("hold", on)),
            quit_app=lambda: calls.append(("quit",)),
            relaunch=fail_relaunch,
        )
        data_move.start(target.parent)
        job = wait_phase(("failed", "restarting"))
        conn = storage.connect(src / "data" / "evo.db")
        storage.insert_match(conn, {"placement": 1, "ended_at": "2026-10-29 22:00:00"})
        conn.close()
        data_move.after_start(lambda _: None, src)
        out["relaunch 失败回滚：清标记、复原两份指路文件、清理副本且后续对局不被删"] = (
            job["phase"] == "failed"
            and calls == [("hold", True), ("relaunch",), ("hold", False)]
            and not (target / data_move.MARKER).exists()
            and not target.parent.exists()
            and (exe / "data_location.txt").read_text(encoding="utf-8") == pre_pointer
            and (local / "data_location.txt").read_text(encoding="utf-8") == pre_pointer
            and games_in(src) == 4
        )
        with data_move._lock:
            data_move._job.clear()

        existing_target = make_data(fresh("rb/existing/Evo Tracker Data"), games=7)
        calls.clear()
        data_move.start(existing_target.parent, use_existing=True)
        job = wait_phase(("failed", "restarting"))
        out["use_existing=True 且 relaunch 失败：清标记、复原指路文件但不删目标已有数据"] = (
            job["phase"] == "failed"
            and calls == [("hold", True), ("relaunch",), ("hold", False)]
            and not (existing_target / data_move.MARKER).exists()
            and games_in(existing_target) == 7
            and (exe / "data_location.txt").read_text(encoding="utf-8") == pre_pointer
            and (local / "data_location.txt").read_text(encoding="utf-8") == pre_pointer
        )
        with data_move._lock:
            data_move._job.clear()
    finally:
        for p in patches:
            p.stop()

    # 2. write_pointers 第二份指路文件失败时复原第一份（有旧内容 / 原先不存在）
    real_write_text = Path.write_text
    exe1, local1 = fresh("rb/p1/exe"), fresh("rb/p1/local")
    old_ptr = f"{ROOT / 'rb' / 'old_ptr'}\n"
    new_ptr = ROOT / "rb" / "new_ptr" / "Evo Tracker Data"
    (exe1 / "data_location.txt").write_text(old_ptr, encoding="utf-8")
    (local1 / "data_location.txt").write_text(old_ptr, encoding="utf-8")

    def fail_on_dir(fail_dir):
        def _wrapped(self, *args, **kwargs):
            if self.parent == fail_dir:
                raise OSError("local pointer write failed")
            return real_write_text(self, *args, **kwargs)
        return _wrapped

    with mock.patch.object(Path, "write_text", fail_on_dir(local1)):
        try:
            data_move.write_pointers(new_ptr, exe1, local1)
            p1_failed = False
        except OSError:
            p1_failed = True
    out["write_pointers 第二份失败（第一份原有内容）：第一份指路文件恢复原内容且无临时文件残留"] = (
        p1_failed
        and (exe1 / "data_location.txt").read_text(encoding="utf-8") == old_ptr
        and (local1 / "data_location.txt").read_text(encoding="utf-8") == old_ptr
        and not any(p.name.endswith(".tmp") for p in [*exe1.iterdir(), *local1.iterdir()])
    )

    exe2, local2 = fresh("rb/p2/exe"), fresh("rb/p2/local")
    with mock.patch.object(Path, "write_text", fail_on_dir(local2)):
        try:
            data_move.write_pointers(new_ptr, exe2, local2)
            p2_failed = False
        except OSError:
            p2_failed = True
    out["write_pointers 第二份失败（第一份原不存在）：第一份指路文件恢复为不存在且无临时文件残留"] = (
        p2_failed
        and not (exe2 / "data_location.txt").exists()
        and not (local2 / "data_location.txt").exists()
        and not any(p.name.endswith(".tmp") for p in [*exe2.iterdir(), *local2.iterdir()])
    )

    # 3. 已有空目录中 backup_db 中途失败：清掉暂存库、伴生文件与新建空目录，check 允许重试
    src3 = make_data(fresh("rb/copy/src/Evo Tracker Data"), games=3)
    exe3 = fresh("rb/copy/exe")
    existing_dir = fresh("rb/copy/dst/Evo Tracker Data")
    (existing_dir / "keep.txt").write_text("user", encoding="utf-8")
    real_connect = sqlite3.connect

    class _FailingBackupConn(sqlite3.Connection):
        def backup(self, target, *args, **kwargs):
            super().backup(target, pages=1)
            stage_path = Path(target.execute("PRAGMA database_list").fetchone()[2])
            stage_path.with_name(stage_path.stem + ".db-wal").write_bytes(b"wal")
            raise sqlite3.OperationalError("disk I/O error")

    def fail_backup_connect(database, *args, **kwargs):
        if Path(str(database)) == src3 / "data" / "evo.db":
            kwargs.setdefault("factory", _FailingBackupConn)
        return real_connect(database, *args, **kwargs)

    with mock.patch.object(sqlite3, "connect", fail_backup_connect):
        try:
            data_move.move_files(src3, existing_dir)
            backup_failed = False
        except data_move.MoveError:
            backup_failed = True
    cleaned_after_fail = (
        not (existing_dir / "data" / "evo.db").exists()
        and not (existing_dir / "data" / "evo.db-wal").exists()
        and not (existing_dir / "data").exists()
    )
    checked = data_move.check(existing_dir.parent, src3, exe3)
    retry_items = data_move.move_files(src3, existing_dir) if checked["existing"] is None else []
    out["已有目录中 backup_db 中途失败：清掉半成品 evo.db 与伴生文件，check 允许重试并成功"] = (
        backup_failed
        and cleaned_after_fail
        and checked["problem"] is None
        and checked["existing"] is None
        and (existing_dir / "keep.txt").read_text(encoding="utf-8") == "user"
        and "data" in retry_items
        and games_in(existing_dir) == 3
    )

    # 4. write_json 与 write_pointers 使用同目录临时文件 + Path.replace，失败清理临时文件
    adir = fresh("rb/atomic")
    marker = adir / data_move.MARKER
    marker.write_text('{"old": 1}', encoding="utf-8")
    replace_calls = []

    def fail_replace(self, dst):
        replace_calls.append((self, Path(dst)))
        raise OSError("replace failed")

    with mock.patch.object(Path, "replace", fail_replace):
        try:
            data_move._write_json(marker, {"new": 2})
            json_failed = False
        except OSError:
            json_failed = True
    out["write_json 原子替换：经同目录临时文件 Path.replace，失败不破坏原文件且清理临时文件"] = (
        json_failed
        and len(replace_calls) == 1
        and replace_calls[0][0].parent == adir
        and replace_calls[0][0] != marker
        and replace_calls[0][1] == marker
        and marker.read_text(encoding="utf-8") == '{"old": 1}'
        and [p.name for p in adir.iterdir()] == [data_move.MARKER]
    )

    pexe, plocal = fresh("rb/atomic_ptr/exe"), fresh("rb/atomic_ptr/local")
    (plocal / "data_location.txt").write_text(old_ptr, encoding="utf-8")
    ptr_replaces = []
    real_replace = Path.replace

    def fail_local_replace(self, dst):
        dst = Path(dst)
        ptr_replaces.append((self, dst))
        if dst.parent == plocal:
            raise OSError("local replace failed")
        return real_replace(self, dst)

    with mock.patch.object(Path, "replace", fail_local_replace):
        try:
            data_move.write_pointers(new_ptr, pexe, plocal)
            ptr_failed = False
        except OSError:
            ptr_failed = True
    out["write_pointers 原子替换：经同目录临时文件 Path.replace，失败不破坏原文件且清理临时文件"] = (
        ptr_failed
        and any(src_p.parent == plocal and src_p != dst_p and dst_p == plocal / "data_location.txt"
                for src_p, dst_p in ptr_replaces)
        and (plocal / "data_location.txt").read_text(encoding="utf-8") == old_ptr
        and not (pexe / "data_location.txt").exists()
        and not any(p.name.endswith(".tmp") for p in [*pexe.iterdir(), *plocal.iterdir()])
    )

    # 5. 目标目录已有同路径文件且源文件打开失败：写入前拒绝且回滚不删原有文件
    import builtins

    src4 = make_data(fresh("rb/conflict/src/Evo Tracker Data"), games=3)
    exe4 = fresh("rb/conflict/exe")
    conflict_dir = fresh("rb/conflict/dst/Evo Tracker Data")
    conflict_file = conflict_dir / "settings.json"
    conflict_file.write_text('{"keep": true}', encoding="utf-8")
    real_open = builtins.open

    def fail_src_open(file, *args, **kwargs):
        if Path(file) == src4 / "settings.json":
            raise PermissionError("source locked")
        return real_open(file, *args, **kwargs)

    conflict_check = data_move.check(conflict_dir.parent, src4, exe4)
    with mock.patch.object(builtins, "open", fail_src_open):
        try:
            data_move.move_files(src4, conflict_dir)
            conflict_failed = False
        except data_move.MoveError:
            conflict_failed = True
    out["已有目录含同路径文件且打开源文件失败：写入前拒绝并保留目标原文件"] = (
        conflict_check["existing"] is None
        and conflict_check["problem"] is not None
        and "同名文件" in conflict_check["problem"]
        and conflict_failed
        and conflict_file.is_file()
        and conflict_file.read_text(encoding="utf-8") == '{"keep": true}'
        and not (conflict_dir / "data").exists()
    )

    # 6. 复制途中出现同路径文件且打开源文件失败：回滚仅删本次新建文件，保留目标原文件
    src5 = make_data(fresh("rb/mid_conflict/src/Evo Tracker Data"), games=3)
    mid_dir = fresh("rb/mid_conflict/dst/Evo Tracker Data")
    mid_file = mid_dir / "settings.json"
    injected = []

    def inject_conflict(_done, _total):
        if not injected:
            injected.append(True)
            mid_file.write_text('{"pre": 1}', encoding="utf-8")

    def fail_src5_open(file, *args, **kwargs):
        if Path(file) == src5 / "settings.json":
            raise PermissionError("source locked")
        return real_open(file, *args, **kwargs)

    with mock.patch.object(builtins, "open", fail_src5_open):
        try:
            data_move.move_files(src5, mid_dir, progress=inject_conflict)
            mid_failed = False
        except data_move.MoveError:
            mid_failed = True

    created_marks = []
    try:
        data_move_fs.copy_file(
            src5 / "missing_source.json",
            mid_file,
            0,
            10,
            None,
            on_create=lambda: created_marks.append(True),
        )
        copy_open_failed = False
    except OSError:
        copy_open_failed = True

    out["复制途中目标出现同路径文件且源文件打开失败：回滚仅清本次新建文件并保留原有同路径文件"] = (
        mid_failed
        and bool(injected)
        and mid_file.is_file()
        and mid_file.read_text(encoding="utf-8") == '{"pre": 1}'
        and not (mid_dir / "data").exists()
        and not (mid_dir / "captures").exists()
        and copy_open_failed
        and not created_marks
        and mid_file.read_text(encoding="utf-8") == '{"pre": 1}'
    )

    # 7. SQLite 目标在存在性检查后、备份打开前出现：独占创建拒绝，不覆盖也不删除原库与伴生文件
    src6 = make_data(fresh("rb/db_race/src/Evo Tracker Data"), games=3)
    race_dir = fresh("rb/db_race/dst/Evo Tracker Data")
    race_db = race_dir / "data" / "evo.db"
    race_injected = []

    def connect_with_db_race(database, *args, **kwargs):
        if Path(str(database)) == src6 / "data" / "evo.db" and not race_injected:
            race_injected.append(True)
            conn = real_connect(race_db)
            try:
                conn.execute("CREATE TABLE matches (id INTEGER PRIMARY KEY, ended_at TEXT)")
                for i in range(5):
                    conn.execute("INSERT INTO matches (ended_at) VALUES (?)", (f"2026-12-01 10:0{i}:00",))
                conn.commit()
            finally:
                conn.close()
        return real_connect(database, *args, **kwargs)

    with mock.patch.object(sqlite3, "connect", connect_with_db_race):
        try:
            data_move.move_files(src6, race_dir)
            race_db_failed = False
        except data_move.MoveError:
            race_db_failed = True

    race_dir2 = fresh("rb/db_race2/dst/Evo Tracker Data")
    race_db2 = race_dir2 / "data" / "evo.db"
    race_wal2 = race_dir2 / "data" / "evo.db-wal"
    race_injected2 = []

    def connect_with_non_db_race(database, *args, **kwargs):
        if Path(str(database)) == src6 / "data" / "evo.db" and not race_injected2:
            race_injected2.append(True)
            race_db2.write_bytes(b"external-owner-file")
            race_wal2.write_bytes(b"external-owner-wal")
        return real_connect(database, *args, **kwargs)

    with mock.patch.object(sqlite3, "connect", connect_with_non_db_race):
        try:
            data_move.move_files(src6, race_dir2)
            race_non_db_failed = False
        except data_move.MoveError:
            race_non_db_failed = True

    out["SQLite 目标在存在性检查后备份打开前出现：不覆盖已有库且失败回滚不删除原文件及伴生文件"] = (
        race_db_failed
        and bool(race_injected)
        and race_db.is_file()
        and games_in(race_dir) == 5
        and race_non_db_failed
        and bool(race_injected2)
        and race_db2.is_file()
        and race_db2.read_bytes() == b"external-owner-file"
        and race_wal2.is_file()
        and race_wal2.read_bytes() == b"external-owner-wal"
    )

    # 8. SQLite 伴生文件在预检后出现且迁移随后失败：回滚只删本次新建库，不删外部伴生文件及其内容
    sidecar_dir1 = fresh("rb/sidecar_race1/dst/Evo Tracker Data")
    sidecar_wal1 = sidecar_dir1 / "data" / "evo.db-wal"
    sidecar_journal1 = sidecar_dir1 / "data" / "evo.db-journal"
    sidecar_shm1 = sidecar_dir1 / "data" / "evo.db-shm"
    sidecar_injected1 = []

    def connect_with_sidecar_race(database, *args, **kwargs):
        if Path(str(database)) == src6 / "data" / "evo.db" and not sidecar_injected1:
            sidecar_injected1.append(True)
            sidecar_wal1.write_bytes(b"foreign-wal-v1")
            sidecar_journal1.write_bytes(b"foreign-journal-v1")
            sidecar_shm1.write_bytes(b"foreign-shm-v1")
        return real_connect(database, *args, **kwargs)

    with mock.patch.object(sqlite3, "connect", connect_with_sidecar_race):
        try:
            data_move.move_files(src6, sidecar_dir1)
            sidecar_failed1 = False
        except data_move.MoveError:
            sidecar_failed1 = True

    sidecar_dir2 = fresh("rb/sidecar_race2/dst/Evo Tracker Data")
    sidecar_wal2 = sidecar_dir2 / "data" / "evo.db-wal"
    sidecar_injected2 = []

    def fail_verify_with_foreign_sidecar(_src, _target, _files):
        sidecar_injected2.append(True)
        sidecar_wal2.write_bytes(b"foreign-wal-after-publish")
        raise data_move.MoveError("verify failed after publish")

    with mock.patch.object(data_move, "verify", fail_verify_with_foreign_sidecar):
        try:
            data_move.move_files(src6, sidecar_dir2)
            sidecar_failed2 = False
        except data_move.MoveError:
            sidecar_failed2 = True

    out["SQLite 伴生文件在预检后出现且迁移失败：回滚不误删外部 sidecar 及其内容"] = (
        sidecar_failed1
        and bool(sidecar_injected1)
        and not (sidecar_dir1 / "data" / "evo.db").exists()
        and sidecar_wal1.is_file()
        and sidecar_wal1.read_bytes() == b"foreign-wal-v1"
        and sidecar_journal1.is_file()
        and sidecar_journal1.read_bytes() == b"foreign-journal-v1"
        and sidecar_shm1.is_file()
        and sidecar_shm1.read_bytes() == b"foreign-shm-v1"
        and sidecar_failed2
        and bool(sidecar_injected2)
        and not (sidecar_dir2 / "data" / "evo.db").exists()
        and sidecar_wal2.is_file()
        and sidecar_wal2.read_bytes() == b"foreign-wal-after-publish"
    )

    # 9. 目标路径初始不存在且复制期间外部写入其他文件后失败：回滚仅删本次新建文件与空目录，保留并发写入数据
    conc_base = fresh("rb/concurrent_new")
    conc_target = conc_base / "nested" / "Evo Tracker Data"
    ext_parent = conc_target.parent / "external_parent.txt"
    ext_root = conc_target / "external_root.txt"
    ext_sub = conc_target / "data" / "external_sub.txt"
    conc_injected = []

    def inject_external_files(_done, _total):
        if not conc_injected and (conc_target / "data").is_dir():
            conc_injected.append(True)
            ext_parent.write_text("keep-parent", encoding="utf-8")
            ext_root.write_text("keep-root", encoding="utf-8")
            ext_sub.write_text("keep-sub", encoding="utf-8")

    with mock.patch.object(data_move, "verify", side_effect=data_move.MoveError("verify failed")):
        try:
            data_move.move_files(src6, conc_target, progress=inject_external_files)
            conc_failed = False
        except data_move.MoveError:
            conc_failed = True

    conc_target2 = conc_base / "nested2" / "Evo Tracker Data"
    post_cleanup = {}
    data_move.move_files(src6, conc_target2, cleanup=post_cleanup)
    ext_after = conc_target2 / "external_after_copy.txt"
    ext_after.write_text("keep-after-copy", encoding="utf-8")
    data_move_fs.cleanup_target(conc_target2, **post_cleanup)

    out["目标路径初始不存在且复制期间外部写入文件后失败：回滚仅删本次新建文件与空目录并保留外部数据"] = (
        conc_failed
        and bool(conc_injected)
        and not (conc_target / "data" / "evo.db").exists()
        and not (conc_target / "settings.json").exists()
        and not (conc_target / "captures").exists()
        and not (conc_target / "logs").exists()
        and not (conc_target / "sounds").exists()
        and not (conc_target / "packs").exists()
        and ext_parent.is_file()
        and ext_parent.read_text(encoding="utf-8") == "keep-parent"
        and ext_root.is_file()
        and ext_root.read_text(encoding="utf-8") == "keep-root"
        and ext_sub.is_file()
        and ext_sub.read_text(encoding="utf-8") == "keep-sub"
        and not (conc_target2 / "data").exists()
        and not (conc_target2 / "settings.json").exists()
        and ext_after.is_file()
        and ext_after.read_text(encoding="utf-8") == "keep-after-copy"
    )
    return out


def module_split_checks():
    """纯拆分边界契约：data_move_fs 不回导 data_move，共享异常与核心常量一致。"""
    import ast
    import data_move_fs

    tree = ast.parse((Path(data_move_fs.__file__)).read_text(encoding="utf-8"), filename="data_move_fs.py")
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    return {
        "拆分边界：data_move_fs 不回导 data_move 且共享 MoveError/ITEMS/MARKER": (
            "data_move" not in mods
            and data_move.MoveError is data_move_fs.MoveError
            and data_move.ITEMS is data_move_fs.ITEMS
            and data_move.MARKER == data_move_fs.MARKER
        ),
    }


def main():
    print("数据文件夹（放在哪里、搬家）")
    checks = {}
    for part in (module_split_checks, resolve_checks, pointer_checks, check_checks, path_checks, missing_drive_checks, move_checks, after_start_checks,
                 bad_marker_checks, flow_checks, rollback_and_atomic_checks, auto_checks, relaunch_checks, source_run_checks, panel_checks,
                 program_dir_checks):
        checks.update(part())
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
