"""联网下载共用的单飞（code/single_flight.py）：并发合并、出错时大家拿同一份结果、等待有上限、写盘失败不留临时文件。不用截图、不联网。"""

import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from _bootstrap import CODE, ensure_path

ensure_path(CODE)
import single_flight  # noqa: E402


def report(checks):
    """打印每一项检查的结果（✅ / ❌），全部通过返回 True。"""
    for text, ok in checks.items():
        print(f"  {'✅' if ok else '❌'} {text}")
    return all(checks.values())


def fail(error):
    return {"ok": False, "error": error}


def crowd(flight, work, followers=3, wait=single_flight.WAIT):
    """leader 进了 work 以后再起 followers 个线程。返回 (每个线程的结果或异常, 线程是否都结束了)。"""
    entered, release = threading.Event(), threading.Event()
    results = []

    def blocking():
        entered.set()
        release.wait(5)
        return work()

    def call(fn):
        try:
            results.append(flight.run(fn, fail, wait=wait))
        except BaseException as e:  # noqa: BLE001
            results.append(e)

    threads = [threading.Thread(target=call, args=(blocking,))]
    threads[0].start()
    entered.wait(5)
    for _ in range(followers):
        t = threading.Thread(target=call, args=(lambda: {"ok": True, "error": "不该跑到"},))
        t.start()
        threads.append(t)
    time.sleep(0.05)
    release.set()
    for t in threads:
        t.join(5)
    return results, all(not t.is_alive() for t in threads)


def checks():
    out = {}
    lock = threading.Lock()
    flight = single_flight.SingleFlight(lock)

    calls = []
    results, done = crowd(flight, lambda: calls.append(1) or {"ok": True, "error": None})
    out["并发调用只跑一次 每个调用方拿一份独立副本"] = (
        done and calls == [1] and len(results) == 4 and all(r == {"ok": True, "error": None} for r in results)
        and len({id(r) for r in results}) == 4)

    out["跑完以后锁是空的 下一次照常跑"] = (
        not lock.locked() and flight.run(lambda: {"ok": True, "error": "第二次"}, fail)["error"] == "第二次")

    def broken():
        raise RuntimeError("没料到")

    with mock.patch.object(single_flight.log, "exception") as logged:
        results, done = crowd(flight, broken)
    out["leader 出了没料到的异常 不往外抛 大家拿同一份失败结果 写进日志"] = (
        done and len(results) == 4 and all(r == {"ok": False, "error": "获取数据失败"} for r in results)
        and logged.call_count == 1)

    def interrupted():
        raise KeyboardInterrupt

    results, done = crowd(flight, interrupted)
    out["leader 被 KeyboardInterrupt 打断 等着的线程照样醒 拿到失败结果"] = (
        done and sum(isinstance(r, KeyboardInterrupt) for r in results) == 1
        and sum(r == {"ok": False, "error": "获取数据失败"} for r in results if isinstance(r, dict)) == 3)

    slow_release = threading.Event()
    slow_entered = threading.Event()

    def slow():
        slow_entered.set()
        slow_release.wait(5)
        return {"ok": True, "error": None}

    leader_result = []
    leader = threading.Thread(target=lambda: leader_result.append(flight.run(slow, fail)))
    leader.start()
    slow_entered.wait(5)
    started = time.monotonic()
    waited = flight.run(lambda: {"ok": True, "error": "不该跑到"}, fail, wait=0.2)
    took = time.monotonic() - started
    slow_release.set()
    leader.join(5)
    out["等着的线程最多等 wait 秒 超时拿失败结果 不影响 leader"] = (
        waited == {"ok": False, "error": "等了太久还没下载完"} and 0.15 <= took < 2
        and leader_result == [{"ok": True, "error": None}])
    out["超时以后槽位照常放开"] = flight.run(lambda: {"ok": True, "error": "放开了"}, fail)["error"] == "放开了"

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sub" / "cache.json"
        single_flight.save_json(path, {"名字": "猎杀"})
        out["save_json 建文件夹 写 UTF-8 紧凑 JSON"] = path.read_text(encoding="utf-8") == '{"名字":"猎杀"}'

        real_replace = os.replace
        tries = []

        def busy_twice(src, dst):
            tries.append(1)
            if len(tries) <= 2:
                raise PermissionError(13, "另一个程序正在使用此文件")
            real_replace(src, dst)

        with mock.patch.object(single_flight.os, "replace", busy_twice), \
                mock.patch.object(single_flight, "REPLACE_WAIT", 0):
            single_flight.save_json(path, {"v": 2})
        out["目标被占着 PermissionError 重试几次后写进去"] = (
            len(tries) == 3 and path.read_text(encoding="utf-8") == '{"v":2}')

        def always_busy(src, dst):
            raise PermissionError(13, "另一个程序正在使用此文件")

        def save_work():
            try:
                single_flight.save_json(path, {"v": 3})
            except OSError as e:
                return fail(single_flight.save_error(e))
            return {"ok": True, "error": None}

        with mock.patch.object(single_flight.os, "replace", always_busy), \
                mock.patch.object(single_flight, "REPLACE_WAIT", 0):
            results, done = crowd(flight, save_work)
        leftovers = list(path.parent.glob("*.tmp"))
        out["一直替换不了 leader 和等着的线程拿同一份 存不下数据文件 不留临时文件 不动原文件"] = (
            done and len(results) == 4
            and all(r == {"ok": False, "error": "存不下数据文件（另一个程序正在使用此文件）"} for r in results)
            and not leftovers and path.read_text(encoding="utf-8") == '{"v":2}')

        bin_path = Path(tmp) / "bin" / "asset.png"
        payload1 = b"\x89PNG\r\n\x1a\n\x00\x01"
        payload2 = b"\x89PNG\r\n\x1a\n\x00\x02"
        single_flight.save_bytes(str(bin_path), payload1)
        retry_hits = []

        def busy_bytes(src, dst):
            retry_hits.append(Path(src).name)
            if len(retry_hits) <= 2:
                raise PermissionError(13, "另一个程序正在使用此文件")
            real_replace(src, dst)

        with mock.patch.object(single_flight.os, "replace", busy_bytes), \
                mock.patch.object(single_flight, "REPLACE_WAIT", 0):
            single_flight.save_bytes(str(bin_path), payload2)
        failed_persist = False
        with mock.patch.object(single_flight.os, "replace", always_busy), \
                mock.patch.object(single_flight, "REPLACE_WAIT", 0):
            try:
                single_flight.save_bytes(bin_path, b"broken")
            except PermissionError:
                failed_persist = True
        out["save_bytes 支持字符串路径写二进制 短暂 PermissionError 重试成功 持续失败清理临时文件且不动原文件"] = (
            len(retry_hits) == 3 and failed_persist
            and bin_path.read_bytes() == payload2 and not list(bin_path.parent.glob("*.tmp")))

        race_path = Path(tmp) / "race" / "shared.bin"
        workers = 6
        barrier = threading.Barrier(workers, timeout=5)
        seen_names, errors = [], []
        seen_lock = threading.Lock()

        def tracking_replace(src, dst):
            with seen_lock:
                seen_names.append(Path(src).name)
            barrier.wait()
            real_replace(src, dst)

        def worker(idx):
            try:
                single_flight.save_bytes(race_path, f"worker-{idx}".encode("utf-8"))
            except BaseException as e:  # noqa: BLE001
                with seen_lock:
                    errors.append(e)

        with mock.patch.object(single_flight.os, "replace", tracking_replace):
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
        valid_payloads = {f"worker-{i}".encode("utf-8") for i in range(workers)}
        out["多线程并发写入同一目标路径 临时文件名互不冲突且无残留"] = (
            not errors and len(seen_names) == workers and len(set(seen_names)) == workers
            and race_path.read_bytes() in valid_payloads and not list(race_path.parent.glob("*.tmp")))
    return out


def main():
    print("联网下载共用的单飞（并发合并、出错大家拿同一份、等待上限、写盘失败）")
    logging.getLogger("evo").addHandler(logging.NullHandler())
    return report(checks())


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
