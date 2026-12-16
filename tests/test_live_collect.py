"""记录程序（live_collect）存总结页：截图存不下时这一局照样记着、不连累记录进程；补全过的局读队友用哪一帧。

- 第一次存一局时截图存不下（磁盘满，OSError 28，用 mock.patch("live_collect.save_png") 模拟）：
  这一局照样入库、各项读数照样存，evidence_path 换成空（不然战绩页按它去找一个不存在的文件，显示坏图标）
- 同一页又读到、补全数字时（只有没读全的局才会走到这里，见 SummaryWatcher._upgrade_if_same_page）
  补的那张截图也存不下：补上的名次照样写进库、编号不变、不多存一局，异常不再冲出主循环
- 截图没存下时把写了一半的文件删掉，磁盘上不留一个坏图标
- 补全过的局读队友、名字（catch_up）：先读补全时那一帧，先前存下的那一帧当 fallback 补没读准的项（2026-12-06）；
  没补全过的局只读存下的那一帧；补全前已经读过队友的局不再重读。用真截图读的那一半在 test_teammates.py

直接调 SummaryWatcher 存一局（假的引擎、假的 PostMatch），不读真截图：维护者电脑上没有 captures/ 也能跑。

运行：python tests/test_live_collect.py
"""

from datetime import datetime, timedelta
from unittest import mock

import numpy as np

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import live_collect
import storage
from paths import DATA_DIR, data_absolute

WHEN = datetime(2026, 12, 6, 21, 30, 0)
FRAME = np.zeros((40, 40, 3), np.uint8)
NO_SPACE = OSError(28, "No space left on device")


class FakePost:
    """假的 PostMatch：只记下存了哪一局（_same_round_recent 要看 post.match_id）。"""

    def __init__(self):
        self.info, self.match_id = {}, None
        self.saved, self.upgraded = [], []

    def on_summary_saved(self, match_id, values, when):
        self.saved.append(match_id)
        self.match_id = match_id

    def on_summary_upgraded(self, match_id, values, when):
        self.upgraded.append(match_id)

    def on_champion(self, *args, **kwargs):
        pass

    def on_summary_mode(self, *args, **kwargs):
        pass

    def on_summary_later(self, match_id, when, mates, name, champion):
        self.later = (match_id, mates, name)


def read(name, label, value):
    """一项读数（形状和 summary_page.read_field 返回的一样，识别引擎那一步跳过）。"""
    return {"name": name, "label": label, "value": value, "raw": "", "score": 0.9, "ms": 1.0,
            "status": "ok" if value is not None else "not_found"}


def results(placement=8, squad=3, kills=3, damage=688, survival="16:03", revives=0, respawns=0):
    """一张总结页上读到的各项：默认是读全了的一局（第 8 名、3 杀、688 伤害）。"""
    return {
        "placement": read("placement", "名次", placement),
        "squad_kills": read("squad_kills", "小队总击杀", squad),
        "kda": read("kda", "击杀/助攻/击倒", (kills, 1, 2) if kills is not None else None),
        "damage": read("damage", "伤害", damage),
        "survival_time": read("survival_time", "生存时间", survival),
        "revives": read("revives", "急救", revives),
        "respawns": read("respawns", "重生", respawns),
    }


def watcher(name, names=None):
    """一个往临时文件夹里记的 SummaryWatcher → (watcher, 数据库连接, 假 PostMatch, 日志列表)。"""
    folder = DATA_DIR / "live-collect-test" / name
    folder.mkdir(parents=True, exist_ok=True)
    conn = storage.connect(folder / "test.db")
    log = []
    post = FakePost()
    return live_collect.SummaryWatcher(None, {}, conn, post, folder, log.append, 10.0, names), conn, post, log


OLD, NEW = np.full((40, 40, 3), 1, np.uint8), np.full((40, 40, 3), 2, np.uint8)  # 先存下的那一帧、补全时那一帧


class FakeNames:
    """假的读名字（PlayerNameReader）：只在 known 那一帧上读得到（按像素认帧：存下时会复制一份）；记下在哪几帧上读过。"""

    def __init__(self, known):
        self.known, self.read_on = int(known[0, 0, 0]), []

    def read(self, frame, kind, *, pixel_roi=None):
        self.read_on.append(int(frame[0, 0, 0]))
        return ("自己", 1.0) if self.read_on[-1] == self.known else None


def mates_spy():
    """替换 live_collect.read_teammates：记下每次读的是哪一帧、fallback 是哪一帧（没有记 None）。"""
    calls = []

    def fake(engine, frame, cfg, mode=None, fallback=None, *, roi_overrides=None):
        calls.append((int(frame[0, 0, 0]), None if fallback is None else int(fallback[0, 0, 0])))
        return []
    return calls, fake


def newer_frame_checks():
    """补全过的局：读队友、名字时先读补全时那一帧，先前那一帧补没读准的。"""
    out = {}
    # 补全过：第一次名次没滑进来就切走，4 秒后切回来补全；补全时那一帧上自己的名字没读到（只在先前那一帧上读得到）
    names = FakeNames(known=OLD)
    shot, conn, post, log = watcher("newer-frame", names)
    calls, fake = mates_spy()
    with mock.patch("live_collect.read_teammates", fake):
        shot._record(results(placement=None), ["名次：没读到（OCR 原文：无）"], OLD, WHEN)
        shot._record(results(), [], NEW, WHEN + timedelta(seconds=4))
        shot.catch_up()
    out["补全过的局：读队友用补全时那一帧，先前那一帧当 fallback 补没读准的项"] = calls == [(2, 1)]
    out[f"补全过的局：名字先读补全时那一帧，没读到再读先前那一帧（读过 {names.read_on}）"] = (
        names.read_on == [2, 1] and post.later[2] == "自己" and shot.name_reads == 2)
    conn.close()

    # 没补全过：只读存下的那一帧，名字读到了就不再读别的
    names = FakeNames(known=OLD)
    shot, conn, post, log = watcher("no-upgrade", names)
    calls, fake = mates_spy()
    with mock.patch("live_collect.read_teammates", fake):
        shot._record(results(), [], OLD, WHEN)
        shot.catch_up()
    out["没补全过的局：只读存下的那一帧，没有 fallback"] = calls == [(1, None)]
    out["没补全过的局：名字只读一次"] = names.read_on == [1] and shot.name_reads == 1
    conn.close()

    # 补全前已经读过队友（比如回过大厅又在大厅里打开这一局）：补全不会让它再读一次
    shot, conn, post, log = watcher("already-read")
    calls, fake = mates_spy()
    with mock.patch("live_collect.read_teammates", fake):
        shot._record(results(placement=None), ["名次：没读到（OCR 原文：无）"], OLD, WHEN)
        shot.catch_up()
        shot._record(results(), [], NEW, WHEN + timedelta(seconds=4))
        shot.catch_up()
    out["补全前已经读过队友的局：补全以后不再重读"] = calls == [(1, None)] and post.upgraded == post.saved
    conn.close()
    return out


def disk_full_checks():
    """第一次存一局时截图存不下：这一局照样入库。"""
    shot, conn, post, log = watcher("disk-full")
    crashed = None
    with mock.patch("live_collect.save_png", side_effect=NO_SPACE):
        try:
            shot._record(results(), [], FRAME, WHEN)
        except OSError as e:  # 改坏了的话这里会接住，报 ❌ 而不是让整组测试崩掉
            crashed = e
    row = storage.get_match(conn, post.saved[0]) if post.saved else None
    readings = conn.execute("SELECT COUNT(*) FROM readings WHERE match_id = ?",
                            (post.saved[0],)).fetchone()[0] if post.saved else 0
    out = {
        f"截图存不下（磁盘满）：这一局照样入库，数字都在（{crashed or '没抛异常'}）":
            crashed is None and row is not None and (row["placement"], row["damage"]) == (8, 688),
        "截图存不下：各项读数照样存进 readings": readings > 0,
        "截图存不下：evidence_path 为空（战绩页不显示坏图标）": row is not None and row["evidence_path"] is None,
        "截图存不下：日志写清这次没存下，不再承诺同一页再读到时还会试一次":
            any("截图没存下" in line for line in log) and not any("还会再试一次" in line for line in log),
    }
    conn.close()
    return out


def catch_up_checks():
    """同一页又读到、补全数字时截图存不下：补上的项照样写进库。"""
    shot, conn, post, log = watcher("retry-disk-full")
    shot._record(results(placement=None), ["名次：没读到（OCR 原文：无）"], FRAME, WHEN)  # 第一次：名次没滑进来，待确认
    match_id = post.saved[0]
    first = storage.get_match(conn, match_id)
    image = data_absolute(first["evidence_path"]) if first["evidence_path"] else None
    crashed = None
    with mock.patch("live_collect.save_png", side_effect=NO_SPACE):  # 名次滑进来了，补全时磁盘满
        try:
            shot._record(results(), [], FRAME, WHEN + timedelta(seconds=3))
        except OSError as e:
            crashed = e
    row = storage.get_match(conn, match_id)
    out = {
        f"补全时截图存不下：补上的名次照样写进库，编号不变、不多存一局（{crashed or '没抛异常'}）":
            crashed is None and len(post.saved) == 1 and post.upgraded == [match_id]
            and (row["placement"], row["needs_review"]) == (8, 0),
        "补全时截图存不下：没存下的截图位置清空（第一次存下的位置不为空）":
            first["evidence_path"] is not None and row["evidence_path"] is None,
        "补全时截图存不下：写了一半的文件删掉，磁盘上不留坏图标": image is not None and not image.is_file(),
        "补全时截图存不下：日志记了一行": any("补全时" in line and "截图没存下" in line for line in log),
    }
    conn.close()
    return out


def classify_checks():
    """画面没变（截屏沿用上一张）时不重新认画面（2026-12-07：2560×1440 上一张 7.7 ms）。"""
    out = {}

    class Feed:
        def __init__(self, fresh):
            self.fresh = fresh

    calls = []

    def detect(frame):
        calls.append(frame)
        return "lobby"

    first, have = live_collect.classify(Feed(False), False, None, detect, "第一帧")
    out[f"还没有结论时：即使不是新画面也认一次（{first}）"] = first == "lobby" and have and len(calls) == 1
    again, _ = live_collect.classify(Feed(False), True, "lobby", detect, "同一帧")
    out["画面没变：复用上一次的结论、不重新认"] = again == "lobby" and len(calls) == 1
    fresh, _ = live_collect.classify(Feed(True), True, "lobby", detect, "新帧")
    out["有新画面：重新认"] = fresh == "lobby" and len(calls) == 2

    # 静态帧跳过范围收窄或识别上下文变化时 必须重跑不能复用过期缓存
    skip_calls = []

    def detect_with_skip(frame, skip=()):
        skip_calls.append((frame, skip))
        return None if "champion" in skip else "champion"

    s1, h1 = live_collect.classify(
        Feed(True), False, None, lambda f: detect_with_skip(f, ("champion",)), "横幅帧",
        skip=("champion",), last_skip=(), context=("zh", 0), last_context=None)
    s2, h2 = live_collect.classify(
        Feed(False), h1, s1, lambda f: detect_with_skip(f, ()), "横幅帧",
        skip=(), last_skip=("champion",), context=("zh", 0), last_context=("zh", 0))
    s3, _ = live_collect.classify(
        Feed(False), h2, None, lambda f: detect_with_skip(f, ("champion",)), "空帧",
        skip=("champion",), last_skip=(), context=("zh", 0), last_context=("zh", 0))
    s4, _ = live_collect.classify(
        Feed(False), True, None, lambda f: detect_with_skip(f, ()), "校准后帧",
        skip=(), last_skip=(), context=("zh", 1), last_context=("zh", 0))
    out["静态帧缓存失效：跳过收窄不漏吃鸡 跳过变宽可复用 上下文变更重跑"] = (
        s1 is None and s2 == "champion" and s3 is None and s4 == "champion" and len(skip_calls) == 3)
    return out


def champion_skip_checks():
    """冠军横幅降频的规则（2026-12-08 收紧）：只在弹（对局中）跳过；刚认出冠军、刚看到淘汰画面、
    自己成盒、刚看到 squad_out / eliminated 的 15 秒内都不跳。"""
    from datetime import datetime, timedelta

    out = {}
    t0 = datetime(2026, 12, 8, 20, 0, 0)
    skip = live_collect.champion_skip
    out["对局中、不是每第 2 张：跳过冠军横幅"] = skip(True, None, 1) == ("champion",)
    out["对局中、正好第 2 张：不跳（整张查一遍）"] = skip(True, None, 2) == ()
    out[f"每 {live_collect.CHAMPION_EVERY} 张里跳 1 张、查 1 张（没收紧过头）"] = (
        live_collect.CHAMPION_EVERY == 2
        and [skip(True, None, n) == () for n in range(1, 9)] == [False, True] * 4)
    out["不在对局中（大厅、菜单）：永远不跳"] = all(
        skip(False, last, n) == ()
        for last in (None, "lobby", "champion") for n in (1, 2, 3))
    out["上一张刚认出冠军：不跳（别把横幅漏掉）"] = skip(True, "champion", 1) == ()
    out["刚看到淘汰画面：不跳"] = skip(True, "eliminated", 2) == ()
    # 路径一：自己成盒（dead_at 不是 None）以后，横幅随时会来，一张都不跳
    out["自己成盒（dead=True）：一张都不跳"] = all(
        skip(True, last, n, dead=True) == ()
        for last in (None, "lobby", "champion") for n in range(1, 7))
    out["没成盒（dead=False）：照常按每 2 张跳"] = skip(True, None, 1, dead=False) == ("champion",)
    # 路径二：刚看到 squad_out / eliminated 的 15 秒内不跳
    out["刚看到 squad_out：15 秒内不跳"] = skip(
        True, None, 1, last_end_at=t0, now=t0 + timedelta(seconds=1)) == ()
    out["刚看到 eliminated：15 秒内不跳"] = skip(
        True, None, 1, last_end_at=t0, now=t0 + timedelta(seconds=14.9)) == ()
    out[f"过了 {live_collect.CHAMPION_AFTER_END:g} 秒：恢复按每 2 张跳"] = skip(
        True, None, 1, last_end_at=t0, now=t0 + timedelta(seconds=live_collect.CHAMPION_AFTER_END)) == ("champion",)
    out["没看到过结束画面（last_end_at=None）：照常跳"] = skip(True, None, 1) == ("champion",)
    out["有 last_end_at 但没给 now：不误判成刚结束"] = skip(
        True, None, 1, last_end_at=t0) == ("champion",)
    return out


def detect_skip_checks():
    """detect(skip=...) 真的跳过那个画面（2026-12-08，对局中给冠军横幅降频用）。"""
    out = {}
    import json
    from pathlib import Path as _Path

    import screens

    cfg = json.loads((_Path(__file__).resolve().parent.parent / "config" / "screens.json")
                     .read_text(encoding="utf-8"))
    det = screens.ScreenDetector.__new__(screens.ScreenDetector)
    det.cfg = cfg
    called = []

    def check(frame, name):
        called.append(name)
        return name == "summary"  # 只有 summary 命中

    det.check = check
    got = det.detect(None)
    out[f"不跳过时能认出 summary（{got}）"] = got == screens.screen_of(cfg, "summary")
    called.clear()
    got = det.detect(None, ("champion",))
    out[f"跳过 champion 时照样认出 summary（{got}）"] = got == screens.screen_of(cfg, "summary")
    out[f"跳过 champion 时没查它（查到：{called[:3]}）"] = "champion" not in called
    # 什么都不命中时会把所有画面扫一遍：这时才看得出"跳过 champion"有没有真的生效
    def nothing(frame, name):
        called.append(name)
        return False

    det.check = nothing
    called.clear()
    det.detect(None)
    out[f"不跳过时整轮扫一遍、会查 champion（{called[:4]}…）"] = "champion" in called
    called.clear()
    det.detect(None, ("champion",))
    out[f"跳过时整轮扫一遍、没查 champion（{called[:4]}…）"] = "champion" not in called and called

    class Fake:
        def __init__(self):
            self.seen = []

        def detect(self, frame, skip=()):
            self.seen.append(skip)
            return None

    fake = Fake()
    games = screens.GameScreens.__new__(screens.GameScreens)
    games.locked, games.lang, games.detectors, games.log = True, "zh", {"zh": fake}, lambda *a: None
    games.detect(None, ("champion",))
    out[f"锁定语言时 skip 也传得下去（{fake.seen}）"] = fake.seen == [("champion",)]
    return out


def main():
    print("记录程序存截图存不下（总结页先入库）；补全过的局读队友用哪一帧")
    return report({**disk_full_checks(), **catch_up_checks(), **newer_frame_checks(),
                   **classify_checks(), **champion_skip_checks(), **detect_skip_checks()})


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
