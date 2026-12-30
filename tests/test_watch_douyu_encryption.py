"""斗鱼签名材料（code/watch_douyu.py）：锁外执行签名网络请求、并发调用不阻塞、不回退更新缓存与异常契约。不用截图、不联网。"""

import threading
import time

from _bootstrap import CODE, ensure_path

ensure_path(CODE)
import watch_douyu  # noqa: E402


def report(checks):
    """打印每一项检查的结果（✅ / ❌），全部通过返回 True。"""
    for text, ok in checks.items():
        print(f"  {'✅' if ok else '❌'} {text}")
    return all(checks.values())


def _reply(key, expire_at, rand_str="rnd", enc_time=3, enc_data="ENC", is_special=0):
    return {
        "error": 0,
        "data": {
            "key": key,
            "rand_str": rand_str,
            "enc_time": enc_time,
            "enc_data": enc_data,
            "is_special": is_special,
            "expire_at": expire_at,
        },
    }


def checks():
    out = {}
    watch_douyu._encryption.clear()
    try:
        # 1. 慢请求执行期间不持有 _lock，并发缓存读取与另一 did 刷新均不被阻塞
        seed_now = 1000.0
        watch_douyu.encryption(get=lambda url: _reply("seed-key", int(seed_now) + 600), now=seed_now, did="did-a")

        entered = threading.Event()
        release = threading.Event()
        lock_held_in_get = []
        slow_out = []

        def slow_get(url):
            lock_held_in_get.append(watch_douyu._lock.locked())
            entered.set()
            release.wait(5)
            return _reply("refreshed-a", int(seed_now) + 900)

        t_slow = threading.Thread(
            target=lambda: slow_out.append(
                watch_douyu.encryption(get=slow_get, force=True, now=seed_now + 1, did="did-a")
            )
        )
        t_slow.start()
        entered_ok = entered.wait(5)

        cached_done = threading.Event()
        cached_out = []
        unexpected_calls = []

        def run_cached():
            res = watch_douyu.encryption(
                get=lambda url: unexpected_calls.append(url) or _reply("bad", int(seed_now) + 600),
                now=seed_now + 1,
                did="did-a",
            )
            cached_out.append(res)
            cached_done.set()

        other_done = threading.Event()
        other_out = []

        def run_other_did():
            res = watch_douyu.encryption(
                get=lambda url: _reply("other-b", int(seed_now) + 900),
                now=seed_now + 1,
                did="did-b",
            )
            other_out.append(res)
            other_done.set()

        t_cached = threading.Thread(target=run_cached)
        t_cached.start()
        t0 = time.monotonic()
        cached_fast = cached_done.wait(0.3)

        t_other = threading.Thread(target=run_other_did)
        t_other.start()
        other_fast = other_done.wait(0.3)
        elapsed_ms = (time.monotonic() - t0) * 1000

        release.set()
        t_slow.join(5)
        t_cached.join(5)
        t_other.join(5)

        out["get() 期间不持有 _lock 并发缓存命中与不同 did 刷新不被慢请求阻塞"] = (
            entered_ok
            and lock_held_in_get == [False]
            and cached_fast
            and other_fast
            and elapsed_ms < 250
            and unexpected_calls == []
            and len(cached_out) == 1 and cached_out[0]["key"] == "seed-key"
            and len(other_out) == 1 and other_out[0]["key"] == "other-b"
            and len(slow_out) == 1 and slow_out[0]["key"] == "refreshed-a"
            and not watch_douyu._lock.locked()
        )

        # 2. 旧请求晚返回不覆盖同 did 更新缓存 同 now 强制刷新仍正常覆盖 异常不污染缓存与锁
        watch_douyu._encryption.clear()
        old_entered = threading.Event()
        old_release = threading.Event()
        old_out = []

        def old_get(url):
            old_entered.set()
            old_release.wait(5)
            return _reply("older-key", 2600)

        t_old = threading.Thread(
            target=lambda: old_out.append(watch_douyu.encryption(get=old_get, force=True, now=2000.0, did="did-race"))
        )
        t_old.start()
        old_entered_ok = old_entered.wait(5)

        newer_done = threading.Event()
        newer_out = []

        def run_newer():
            newer_out.append(
                watch_douyu.encryption(
                    get=lambda url: _reply("newer-key", 2700),
                    force=True,
                    now=2010.0,
                    did="did-race",
                )
            )
            newer_done.set()

        t_newer = threading.Thread(target=run_newer)
        t_newer.start()
        newer_fast = newer_done.wait(0.3)

        old_release.set()
        t_old.join(5)
        t_newer.join(5)

        after_race = watch_douyu.encryption(
            get=lambda url: _reply("should-not-call", 2800),
            now=2015.0,
            did="did-race",
        )
        same_now_retry = watch_douyu.encryption(
            get=lambda url: _reply("retry-key", 2750),
            force=True,
            now=2010.0,
            did="did-race",
        )
        after_retry = watch_douyu.encryption(
            get=lambda url: _reply("should-not-call-2", 2800),
            now=2015.0,
            did="did-race",
        )

        err_msgs = []
        for bad_reply in (
            {"error": 7, "data": {}},
            {"error": 0, "data": {"key": "k", "rand_str": "r", "enc_data": "e", "enc_time": "bad", "expire_at": 3000}},
            {"error": 0, "data": {"key": "k", "rand_str": "r", "enc_data": "e", "enc_time": 0, "expire_at": 3000}},
        ):
            try:
                watch_douyu.encryption(get=lambda url, r=bad_reply: r, force=True, now=2020.0, did="did-race")
            except watch_douyu.DouyuError as exc:
                err_msgs.append(str(exc))

        after_err = watch_douyu.encryption(
            get=lambda url: _reply("should-not-call-3", 2800),
            now=2020.0,
            did="did-race",
        )

        out["同 did 旧请求晚到不覆盖新缓存 同 now 强制重试可更新 错误响应保持原报错且不破坏缓存"] = (
            old_entered_ok
            and newer_fast
            and len(newer_out) == 1 and newer_out[0]["key"] == "newer-key"
            and len(old_out) == 1 and old_out[0]["key"] == "older-key"
            and after_race["key"] == "newer-key"
            and same_now_retry["key"] == "retry-key"
            and after_retry["key"] == "retry-key"
            and err_msgs == [
                "斗鱼的签名接口回了 error=7",
                "斗鱼的签名接口回的东西不认识",
                "斗鱼的签名接口回的东西不认识",
            ]
            and after_err["key"] == "retry-key"
            and not watch_douyu._lock.locked()
        )
    finally:
        watch_douyu._encryption.clear()
    return out


def main():
    print("斗鱼签名材料（锁外网络请求、并发不阻塞、缓存防回退与异常契约）")
    return report(checks())


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
