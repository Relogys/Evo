"""数据文件夹搬迁底层文件与校验操作（无全局状态，由 data_move.py 显式传参调度）。

负责路径与磁盘空间检查、SQLite 备份与完整性核对、逐文件复制、指路文件写入、
搬家标记校验与旧目录安全清理。不导入 data_move.py。
"""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid
from pathlib import Path

import account_store
import paths

MARKER = "_moved_from.json"  # 搬完写在新位置：从哪里搬来的、搬了哪些（新的 Evo 打开后据此删旧的）
# 只搬 Evo 自己的这几样，数据文件夹里别的东西不碰（万一数据文件夹指到了放着别的东西的地方）。
# 窗口缓存 webview\ 正在用，不搬（新位置会重新生成），旧的在新的 Evo 打开后删掉
# sounds：设置页选的自己的提示音、调过音量的副本（sounds.py）；packs：开箱截图（pack_storage.py）。
# 往数据文件夹里放新东西时这里要加，卸载程序的名单（tools/evo.iss 的 RemoveData）也要加
ITEMS = ("data", "captures", "logs", "settings.json", "sounds", "packs")
SQLITE_TEMP = (".db-journal", ".db-wal", ".db-shm")  # 数据库的临时文件：数据库用备份功能复制，这些不要
CHUNK = 1024 * 1024
DELETE_RETRY = 10  # 秒：旧的刚退出时文件可能还被占着几秒，删不掉就重试


class MoveError(Exception):
    """没法搬，str(e) 是给用户看的原因。"""


def target_for(chosen):
    """用户选的文件夹 → 数据放在哪里：它下面的 Evo Tracker Data；选的就叫这个名字时直接用它。"""
    chosen = Path(str(chosen).strip().strip('"'))
    return chosen if chosen.name.lower() == paths.DATA_NAME.lower() else chosen / paths.DATA_NAME


def inside(a, b):
    """a 在 b 里面（或就是 b）。交给 paths.inside：先把 `\\\\?\\` / `\\\\.\\` 前缀去掉、normcase 再比，
    `\\\\?\\C:\\…` 和 `C:\\…` 是同一个位置时"不能在程序文件夹里"照样拦得住（2026-12-06）。"""
    return paths.inside(a, b)


def collect_files(src):
    """要搬的文件（相对路径），和一共多大。"""
    files, total = [], 0
    if not Path(src).is_dir():
        return files, total
    for item in (Path(src) / name for name in ITEMS):
        if not item.exists():
            continue
        for p in ([item] if item.is_file() else sorted(q for q in item.rglob("*") if q.is_file())):
            if p.name.endswith(SQLITE_TEMP):
                continue
            files.append(p.relative_to(src))
            total += p.stat().st_size
    return files, total


def recordings_in(folder):
    """数据文件夹的 recordings（录像的默认位置）里有几个录像：它们不跟着搬，要告诉玩家。数不出来算 0。"""
    import recorder  # 用到才导入：托盘程序启动时这个文件导入得很早
    try:
        return len(recorder.video_files(Path(folder) / "recordings"))
    except OSError:
        return 0


def existing_ancestor(path):
    path = Path(path)
    while not path.exists() and path.parent != path:
        path = path.parent
    return path


def describe_data(folder):
    """一个数据文件夹里有几局、最近一局什么时候（"那里已经有一份 Evo 的数据"时给用户看）。读不出来返回 None。"""
    db = Path(folder) / "data" / "evo.db"
    if not db.is_file():
        return None
    try:
        conn = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            games, last = conn.execute("SELECT COUNT(*), MAX(ended_at) FROM matches").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return {"games": None, "last": None}
    return {"games": games, "last": (last or "")[:16] or None}


def not_found(path):
    """盘不在（打错盘符、U 盘拔了）、NAS 连不上时给用户看的话。"""
    drive = Path(path).drive
    return f"找不到 {drive[0].upper() + ' 盘' if drive.endswith(':') else drive}，请换一个位置"


def writable(target):
    """试着在 target 里建一个文件再删掉；不行返回原因。试的时候建的文件夹不留下。"""
    created = []
    folder = Path(target)
    try:
        missing = []
        p = folder
        while not p.exists():
            if p.parent == p:  # 到最上面了还不在：没有这个盘，再往上找就停不下来了
                return not_found(p)
            missing.append(p)
            p = p.parent
        for p in reversed(missing):
            p.mkdir()
            created.append(p)
        probe = folder / ".evo-write-test"
        probe.write_bytes(b"ok")
        probe.unlink()
        return None
    except OSError as e:
        return f"这个位置不能写入（{e.strerror or e}）。可以换一个文件夹，比如 D 盘下面新建的文件夹"
    finally:
        for p in reversed(created):
            try:
                p.rmdir()
            except OSError:
                pass


def check_target(chosen, current, exe_dir, *, inside_fn=inside, writable_fn=writable):
    """检查能不能搬到 chosen（用户选的文件夹）。返回 {"target", "problem", "existing", "size_mb", "free_gb"}。"""
    current = Path(current)
    exe_dir = Path(exe_dir)
    out = {"chosen": str(chosen).strip(), "target": None, "problem": None, "existing": None, "size_mb": 0, "free_gb": None}
    if not out["chosen"]:
        out["problem"] = "请先选一个文件夹"
        return out
    target = target_for(chosen)
    out["target"] = str(target)
    if not target.is_absolute() or not target.drive:
        out["problem"] = "请写完整的路径，比如 D:\\Games"
        return out
    if not paths.local_absolute(target):
        out["problem"] = "请写成完整的路径，比如 D:\\Games（\\\\?\\、\\\\.\\ 开头的和相对路径不行）"
        return out
    files, size = collect_files(current)
    out["size_mb"] = round(size / 2**20)
    if target.resolve() == current.resolve():
        out["problem"] = "数据已经在这里了"
    elif inside_fn(target, current) or inside_fn(current, target):
        out["problem"] = "新位置不能在现在的数据文件夹里面，现在的数据文件夹也不能在新位置里面"
    elif inside_fn(target, exe_dir):
        out["problem"] = "这里在 Evo 的程序文件夹里，换新版本时会被一起删掉，请选程序文件夹外面的地方"
    if out["problem"]:
        return out
    existing = describe_data(target)
    if existing is not None:
        out["existing"] = existing  # 不合并、不覆盖：让用户选"改用那份"或者取消
        return out
    conflict = _first_conflict(target, files)
    if conflict is not None:
        out["problem"] = f"目标文件夹里已有同名文件（{conflict}），为避免覆盖请换一个位置"
        return out
    try:
        free = shutil.disk_usage(existing_ancestor(target)).free
    except OSError:
        out["problem"] = not_found(target)
        return out
    out["free_gb"] = round(free / 2**30, 1)
    need = size * 1.1 + 50 * 2**20
    if free < need:
        out["problem"] = f"空间不够：要约 {round(need / 2**20)} MB，那个盘只剩 {round(free / 2**20)} MB"
        return out
    problem = writable_fn(target)
    if problem:
        out["problem"] = problem
    return out


def topmost_missing(path):
    """path 和它上面还不存在的文件夹里，最上面的那一层；path 已经存在返回 None。"""
    path, top = Path(path), None
    while not path.exists() and path.parent != path:
        top, path = path, path.parent
    return top


def copy_file(src, dest, done, total, progress, *, on_create=None):
    with open(src, "rb") as fin:
        with open(dest, "xb") as fout:  # 独占新建 防止覆盖目标已有文件并在源文件打开失败时不触碰目标
            if on_create:
                on_create()
            while True:
                chunk = fin.read(CHUNK)
                if not chunk:
                    break
                fout.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    shutil.copystat(src, dest)
    return done


def _publish_exclusive(stage_db, dest, *, on_create=None):
    """把暂存库独占发布到目标路径 仅在确认由本次创建后触发 on_create"""
    try:
        os.link(stage_db, dest)
    except FileExistsError:
        raise
    except OSError:
        with open(stage_db, "rb") as fin:
            with open(dest, "xb") as fout:
                if on_create:
                    on_create()
                while True:
                    chunk = fin.read(CHUNK)
                    if not chunk:
                        break
                    fout.write(chunk)
    else:
        if on_create:
            on_create()


def backup_db(src, dest, *, exclusive=False, on_create=None):
    """数据库用 SQLite 自己的备份功能复制：就算面板这时正在读，复制出来的也是完整的一份。"""
    dest = Path(dest)
    source = sqlite3.connect(src)
    try:
        if exclusive:
            # 在独占暂存目录内执行热备 避免在目标路径旁生成难以归属的 SQLite 伴生文件
            stage_dir = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", dir=dest.parent))
            try:
                stage_db = stage_dir / dest.name
                copy = sqlite3.connect(stage_db)
                try:
                    source.backup(copy)
                    copy.execute("PRAGMA journal_mode=DELETE")
                finally:
                    copy.close()
                for suffix in SQLITE_TEMP:
                    if _path_exists(dest.with_name(dest.stem + suffix)):
                        raise FileExistsError(f"目标已存在 SQLite 伴生文件：{dest.stem + suffix}")
                _publish_exclusive(stage_db, dest, on_create=on_create)
            finally:
                shutil.rmtree(stage_dir, ignore_errors=True)
        else:
            copy = sqlite3.connect(dest)
            try:
                source.backup(copy)
            finally:
                copy.close()
    finally:
        source.close()
    storage_mod = sys.modules.get("storage")
    if storage_mod is not None and hasattr(storage_mod, "invalidate_schema_cache"):
        storage_mod.invalidate_schema_cache(dest)
    ga_mod = sys.modules.get("game_accounts")
    if ga_mod is not None and hasattr(ga_mod, "invalidate_cache"):
        ga_mod.invalidate_cache()


def games_count(db):
    conn = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    finally:
        conn.close()


def db_integrity(db):
    conn = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()


def _is_evo_db(rel):
    """判断相对路径是否为主库或账户隔离库 搬迁时统一走 SQLite 热备与完整性校验"""
    posix = rel.as_posix()
    if posix == "data/evo.db":
        return True
    return rel.parent.as_posix() == "data" and bool(account_store.ISOLATED_DB.fullmatch(rel.name))


def verify_moved(src, target, files, *, games_fn=games_count):
    """核对：每个文件都在、大小一样（数据库看局数和完整性）。对不上抛出 MoveError。"""
    for rel in files:
        a, b = Path(src) / rel, Path(target) / rel
        if not b.is_file():
            raise MoveError(f"核对时发现少了文件：{rel}")
        if _is_evo_db(rel):
            if games_fn(a) != games_fn(b) or db_integrity(b) != "ok":
                raise MoveError("核对时发现数据库对不上")
        elif a.stat().st_size != b.stat().st_size:
            raise MoveError(f"核对时发现文件大小对不上：{rel}")


def _path_exists(path):
    try:
        return path.exists() or path.is_symlink()
    except OSError:
        return False


def _first_conflict(target, files):
    """检查目标目录中是否已有与待搬文件同路径的条目 有则返回首个冲突相对路径"""
    target = Path(target)
    if not target.exists():
        return None
    for rel in files:
        dest = target / rel
        if _path_exists(dest):
            return rel
        if _is_evo_db(rel):
            for suffix in SQLITE_TEMP:
                companion = dest.with_name(dest.stem + suffix)
                if _path_exists(companion):
                    return companion.relative_to(target)
        cur = dest.parent
        while cur != target and cur.parent != cur:
            if _path_exists(cur) and not cur.is_dir():
                return cur.relative_to(target)
            cur = cur.parent
    return None


def _mkdir_tracked(folder, stop_at, created_dirs):
    """递归建目录并记录本次新建路径 失败清理时只删新建空目录"""
    missing = []
    cur = Path(folder)
    stop = Path(stop_at) if stop_at is not None else None
    while cur != stop and cur.parent != cur and not cur.exists():
        missing.append(cur)
        cur = cur.parent
    for d in reversed(missing):
        try:
            d.mkdir()
        except FileExistsError:
            if not d.is_dir():
                raise
        else:
            created_dirs.append(d)
    if not Path(folder).is_dir():
        raise NotADirectoryError(f"路径已存在且不是文件夹：{folder}")


def cleanup_target(target, *, copied=(), created_dirs=()):
    """清理本次搬迁确认在 target 中写入的副本与新建空目录。"""
    target = Path(target)
    for rel in copied:
        dest = target / rel
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
    for folder in reversed(created_dirs):
        try:
            Path(folder).rmdir()
        except OSError:
            pass


def move_files(src, target, progress=None, on_verify=None, *, verify_fn=verify_moved, cleanup=None):
    """把 src 里要搬的东西复制到 target 并核对，返回搬了的顶层项（名字列表，新的 Evo 打开后据此删旧的）。
    出错就删掉这次复制的、建的，抛出 MoveError。progress(已复制, 一共)：字节数。"""
    src, target = Path(src), Path(target)
    files, total = collect_files(src)
    conflict = _first_conflict(target, files)
    if conflict is not None:
        raise MoveError(f"目标文件夹里已有同名文件（{conflict}），为避免覆盖已取消搬迁")
    copied, created_dirs = [], []
    if cleanup is not None:
        cleanup.clear()
        cleanup.update(copied=copied, created_dirs=created_dirs)
    try:
        # 逐层记录本次新建目录 避免回滚整树删除并发写入的外部文件
        _mkdir_tracked(target, None, created_dirs)
        done = 0
        for rel in files:
            dest = target / rel
            if _path_exists(dest):
                raise MoveError(f"目标文件夹里已有同名文件（{rel}），为避免覆盖已取消搬迁")
            if _is_evo_db(rel):
                for suffix in SQLITE_TEMP:
                    companion = dest.with_name(dest.stem + suffix)
                    if _path_exists(companion):
                        raise MoveError(f"目标文件夹里已有同名文件（{companion.relative_to(target)}），为避免覆盖已取消搬迁")
            _mkdir_tracked(dest.parent, target, created_dirs)
            try:
                if _is_evo_db(rel):
                    backup_db(src / rel, dest, exclusive=True, on_create=lambda r=rel: copied.append(r))
                    done += (src / rel).stat().st_size
                else:
                    done = copy_file(src / rel, dest, done, total, progress, on_create=lambda r=rel: copied.append(r))
            except FileExistsError as e:
                raise MoveError(f"目标文件夹里已有同名文件（{rel}），为避免覆盖已取消搬迁") from e
            if progress:
                progress(done, total)
        if on_verify:
            on_verify()
        verify_fn(src, target, files)
    except Exception as e:
        cleanup_target(target, copied=copied, created_dirs=created_dirs)
        if isinstance(e, MoveError):
            raise
        raise MoveError(f"复制时出错：{e}") from e
    return sorted({rel.parts[0] for rel in files})


_UNREADABLE = object()


def _snapshot_file(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return _UNREADABLE


def snapshot_pointers(exe_dir, local_dir):
    """记录程序目录与本地目录指路文件改前状态，供失败回滚恢复。"""
    exe_pointer = Path(exe_dir) / paths.POINTER_NAME
    local_pointer = Path(local_dir) / paths.POINTER_NAME
    return {
        "exe": (exe_pointer, _snapshot_file(exe_pointer)),
        "local": (local_pointer, _snapshot_file(local_pointer)),
    }


def restore_pointers(snapshot):
    """按改前快照恢复指路文件，原先不存在则删除。"""
    if not snapshot:
        return
    for key in ("exe", "local"):
        entry = snapshot.get(key)
        if not entry:
            continue
        path, content = entry
        if content is _UNREADABLE:
            continue
        try:
            if content is None:
                Path(path).unlink(missing_ok=True)
            else:
                write_text_atomic(path, content)
        except OSError:
            pass


def write_pointers(target, exe_dir, local_dir):
    """改指路文件：Evo.exe 旁边的 data_location.txt（程序文件夹写不进去就算了），和 %LOCALAPPDATA%\\Evo 里的那份
    （数据搬回 C 盘默认位置时删掉它）。见 paths.py。"""
    exe_dir, local_dir = Path(exe_dir), Path(local_dir)
    exe_pointer = exe_dir / paths.POINTER_NAME
    local_pointer = local_dir / paths.POINTER_NAME
    snapshot = snapshot_pointers(exe_dir, local_dir)
    text = f"{Path(target)}\n"
    exe_written = False
    try:
        write_text_atomic(exe_pointer, text)
        exe_written = True
    except OSError:
        pass
    try:
        if Path(target).resolve() == local_dir.resolve():
            local_pointer.unlink(missing_ok=True)
        else:
            write_text_atomic(local_pointer, text)
    except BaseException:
        if exe_written:
            restore_pointers({"exe": snapshot["exe"]})
        raise


def on_network(source):
    """_moved_from.json 的 from 是不是网络路径（`\\\\NAS\\Evo`）：光看写法，不去连那台机器。"""
    return isinstance(source, str) and paths.local_absolute(source) and not paths.local_drive_absolute(source)


def marker_problem(info, old):
    """_moved_from.json 的结构对不对（2026-12-06）：不是 dict、from 不是本机盘符路径（`paths.local_drive_absolute`：
    网络盘上的旧数据留着不删，删除不跨网络）、文件夹不在、里面没有 data\\evo.db（老的数据文件夹的样子）、
    items 不是已知的那几个名字，都不算。对返回 None。"""
    if not isinstance(info, dict):
        return "不是 JSON 对象"
    if old is None or not isinstance(old, str) or not paths.local_drive_absolute(old):
        return f"from 不是本机盘符路径（{old!r}）"
    folder = Path(old)
    try:
        if not folder.is_dir():
            return f"from 指的文件夹不在了（{folder}）"
        if not (folder / "data" / "evo.db").is_file():
            return f"from 指的文件夹里没有 data\\evo.db（{folder}）"
    except OSError as e:
        return f"读不了 from 指的文件夹（{e}）"
    items = info.get("items", [])
    if not isinstance(items, list):
        return "items 不是列表"
    for item in items:
        if not isinstance(item, str) or item not in ITEMS:
            return f"items 里有不认得的名字（{item!r}）"
        if item in (".", "..") or Path(item).is_absolute() or os.sep in item or (os.altsep and os.altsep in item):
            return f"items 里有一项不是文件夹里的名字（{item!r}）"
    return None


def reject_marker(marker, log, reason):
    """标记文件不对：改名成 `.bad`（留着以后查），写一行日志，照常启动。"""
    try:
        bad = marker.with_name(marker.name + ".bad")
        marker.replace(bad)
        where = f"（改名为 {bad.name}）"
    except OSError as e:
        where = f"（改名没成功：{e}）"
    log(f"数据文件夹：{marker} 里记的搬家信息不对（{reason}），不删任何东西{where}")


def delete_old(old, items, retry=DELETE_RETRY, log=None):
    """删掉旧位置里搬走的顶层项和窗口缓存（别的不动）；文件夹空了也删掉。返回没删掉的项。
    每一项都要能对回 old 里的一项才删（2026-12-06：items 可能是别人写的 `..`、绝对路径，
    `(old / item).resolve().parent` 不等于 `old.resolve()` 就跳过、记一行日志）。"""
    old = Path(old)
    try:
        base = old.resolve()
    except OSError:
        return list(items)
    left, skip = [], []
    for name in [*items, "webview"]:
        if not isinstance(name, str) or not name or name in (".", "..") or Path(name).is_absolute() \
                or os.sep in name or (os.altsep and os.altsep in name):
            skip.append(str(name))
            continue
        path = old / name
        try:
            same_parent = path.resolve().parent == base
        except OSError:
            same_parent = False
        if not same_parent:
            skip.append(name)
            if path.exists():  # 玩家把它做成了联接（如截图挪到别的盘）：不跟过去删，顶部说一声没删掉
                left.append(name)
            continue
        if not path.exists():
            continue
        deadline = time.monotonic() + retry
        while True:
            try:
                shutil.rmtree(path) if path.is_dir() else path.unlink()
                break
            except OSError:
                if time.monotonic() > deadline:
                    left.append(name)
                    break
                time.sleep(0.5)
    if skip and log is not None:
        log(f"数据文件夹：旧位置 {old} 里记的 {skip} 不是它里面的一项，不删")
    try:
        old.rmdir()  # 空了才删得掉（C 盘默认位置里留着指路文件，就不会空）
    except OSError:
        pass
    return left


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_text_atomic(path, text):
    """先写同目录临时文件再原子替换，失败时清理临时文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_json(path, data):
    write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2))
