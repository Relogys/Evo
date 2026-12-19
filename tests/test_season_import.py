"""录入历史赛季数据：新表 season_stats（storage.py）、录入模式的开关（season_import.py）、记录程序里读数据页
（live_collect.SeasonWatcher）。

- 新表（不用截图）：读到的存成待核对，同一项再读到就换掉；保存时换掉原来保存的那一行、记下改过哪几项；删除；
  旧数据库（版本 8）打开时自动加上这张表；Evo 认识的名字 = 对局里出现过的
- 录入模式：按一次开 10 分钟，还剩几秒，到时间、点"结束"就关
- 记录程序（用假游戏喂用户 2026-11-01 截的数据页，游戏是 16:10 拉伸，和实际打游戏一样按 16:10 换算，见 test_season_stats.py）：
  - 录入模式开着：S30 全部、S30 排位、S29 全部、生涯合计存成待核对，数字和答案一样；下拉菜单开着的不读；
    被鼠标弹出的说明框挡住的（S27）不存、日志里提醒；0 局的（S13）不存；同一项再点回来、数字没变不再存；
    存一个赛季响一声（生涯合计不响）；停在数据页时每 0.3 秒一张
  - 录入模式关着：一张都不读，数据页上一次识别都不跑
  - 设置页选了繁体（测试员 2026-11-13 的繁体截图，游戏 16:10 拉伸）：按繁体的规则认、读，排位的赛季名存"排位"
  - 页面上的名字不是 Evo 认识的：不读，日志说一次；Evo 认识的名字带战队标签（"[DOGE]ImperialHzd"）、数据页上不带：照样读
  找不到截图时这部分跳过

运行：python tests/test_season_import.py
"""

import csv
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import fake_game
from fake_game import SOUNDS_PLAYED, SHOTS, load, report, run_collect  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import game_aspect
import game_lang
import layout
import live_collect
import ocr
import season_import
import season_stats
import storage

FOLDER = SHOTS / "frames" / "20261101_161135"
ANSWERS = Path(__file__).with_name("season_stats_20261101.csv")
TW_FOLDER = SHOTS / "testers" / "20261113_seasons_zhTW_16x10" / "pages"  # 繁体，游戏 16:10 拉伸（见 test_season_stats.py）
TEMP = Path(tempfile.mkdtemp(prefix="evo-seasons-", dir=storage.DB_PATH.parent.parent))  # 在测试的临时数据文件夹里


def row(season, kind, games, name="ImperialHzd", **more):
    return {"player_name": name, "season": season, "kind": kind, "season_name": "排位" if kind == "ranked" else "X",
            "games": games, "read_at": "2026-11-01 16:12:32", **more}


def table_checks():
    out = {}
    conn = storage.connect(TEMP / "seasons.db")
    first = storage.save_season_pending(conn, row(30, "ranked", 800))
    again = storage.save_season_pending(conn, row(30, "ranked", 821, name="Imperial Hzd"))  # 同一项：名字空格不同也算
    other = storage.save_season_pending(conn, row(30, "all", 821))
    career = storage.save_season_pending(conn, row(None, "career", 10146, approx=["top5"]))
    pending = storage.season_rows(conn, "pending")
    out["同一项再读到：换掉原来待核对的那一行（不管名字里的空格）"] = (
        [r["stat_id"] for r in pending] == [other, again, career] and first not in [r["stat_id"] for r in pending])
    out["排序：赛季从新到旧，全部在排位前面，生涯合计在最后；约数的项记下来"] = (
        [(r["season"], r["kind"]) for r in pending] == [(30, "all"), (30, "ranked"), (None, "career")]
        and pending[2]["approx"] == "top5")
    storage.save_season(conn, again)
    newer = storage.save_season_pending(conn, row(30, "ranked", 830))
    storage.save_season(conn, newer, {"games": 831, "wins": None, "season_name": "不能改"})
    saved = storage.season_rows(conn, "saved")
    out["保存：换掉原来保存的那一行，记下改过哪几项（只记 15 个数）"] = (
        [(r["stat_id"], r["games"], r["edited"], r["season_name"]) for r in saved] == [(newer, 831, "games", "排位")]
        and not storage.save_season(conn, 9999))
    storage.delete_season(conn, other)
    out["删除一行"] = [r["stat_id"] for r in storage.season_rows(conn)] == [newer, career]
    storage.insert_match(conn, {"player_name": "Imperial Hzd", "ended_at": "2026-11-01 16:00:00"})
    out["Evo 认识的名字：对局里出现过的（去掉空格）"] = storage.known_names(conn) == {"ImperialHzd"}
    full_fields = {
        "games": 100, "wins": 0, "top5": 20, "damage": 50000, "damage_max": 2500, "damage_avg": 500.0,
        "kills": 120, "deaths": 100, "kd": 1.2, "kills_max": 10, "knockdowns": 140, "assists": 60,
        "win_streak": 0, "revives": 15, "respawns": 5,
    }
    full_id = storage.save_season_pending(conn, row(31, "ranked", **full_fields))
    partial_id = storage.save_season_pending(conn, row(31, "ranked", 10, kills=5))
    note_id = storage.save_season_pending(
        conn, row(31, "ranked", **{**full_fields, "games": 101, "review_note": "伤害 ÷ 比赛 ≠ 平均伤害"}))
    kept = [r for r in storage.season_rows(conn, "pending") if (r["season"], r["kind"]) == (31, "ranked")]
    same_id = storage.save_season_pending(conn, row(31, "ranked", **{**full_fields, "games": 102}))
    replaced = [r for r in storage.season_rows(conn, "pending") if (r["season"], r["kind"]) == (31, "ranked")]
    out["待核对完整度守卫：残缺或校验更差读数不覆盖已有完整行，同等完整度正常替换"] = (
        partial_id is None and note_id is None
        and len(kept) == 1 and kept[0]["stat_id"] == full_id
        and all(kept[0][k] == full_fields[k] for k in storage.SEASON_FIELDS)
        and same_id is not None and same_id != full_id
        and len(replaced) == 1 and replaced[0]["stat_id"] == same_id and replaced[0]["games"] == 102
    )
    conn.close()
    tags = {"[ABCD]小明同学": "小明同学", "[ABCD] 小明同学": "小明同学", "【DOGE】Dogga": "Dogga",
            "(AB)Cd": "Cd", "小明同学": "小明同学", "[ABCD]": "[ABCD]", "Ab[CD]": "Ab[CD]"}
    got = {name: storage.untagged_key(name) for name in tags}
    out[f"比数据页上的名字时去掉开头的战队标签（数据页不带标签；只有标签、标签不在开头的不动）：{got}"] = got == tags

    old = TEMP / "old.db"
    raw = sqlite3.connect(old)
    raw.execute("CREATE TABLE matches (match_id INTEGER PRIMARY KEY)")
    raw.execute("PRAGMA user_version = 8")
    raw.commit()
    raw.close()
    conn = storage.connect(old)
    out["旧数据库（版本 8）打开时加上历史赛季表"] = (
        conn.execute("PRAGMA user_version").fetchone()[0] == storage.SCHEMA_VERSION
        and storage.season_rows(conn) == [])
    conn.close()
    return out


def mode_checks():
    now = datetime(2026, 11, 1, 16, 0, 0)
    until = season_import.start(now)
    out = {
        "按一次：开 10 分钟": until == now + timedelta(minutes=10) and season_import.until() == until,
        "还剩几秒；到时间就关": season_import.remaining(now + timedelta(minutes=3)) == 420
        and season_import.remaining(until - timedelta(milliseconds=1)) == 1
        and not season_import.active(until),
    }
    season_import.stop()
    out["点\"结束\"：马上关"] = not season_import.active(now) and season_import.until() is None

    # 设置里写成带时区的时间（手改、别的程序写的；Evo 自己写的不带时区）：以前 remaining() 拿不带时区的 now 去减，
    # 抛 TypeError，设置页、"赛季"页 500，记录程序主循环里 check_mode 也抛出去、记录程序退出（PR #69）
    def watcher_until(value):
        """设置写成 value 时，记录程序的 check_mode 不抛错，看到的"录到什么时候"。"""
        app_settings.set_value(season_import.UNTIL_KEY, value)
        watcher = live_collect.SeasonWatcher(None, None, lambda *a, **k: None, lambda text: None)
        watcher.check_mode(now, True)
        return watcher.until

    try:
        later = (now + timedelta(minutes=5)).astimezone().astimezone(timezone.utc).isoformat(timespec="seconds")
        out[f"带时区的写法（{later}）：换成本地时间，照样算还剩几秒，记录程序照常"] = (
            watcher_until(later) == now + timedelta(minutes=5) and season_import.until().tzinfo is None
            and season_import.remaining(now) == 300)
        out["带时区、已经过去的（2020-01-01T00:00:00+08:00）：当成已经结束"] = (
            watcher_until("2020-01-01T00:00:00+08:00") is None and season_import.until() is not None
            and season_import.remaining(now) == 0)
        extreme = ["0001-01-01T00:00:00+14:00", "1900-01-01T00:00:00+00:00", "9999-12-31T23:59:59-14:00"]
        out["年份太早、太晚的带时区写法（换算出界、Windows 上 1970 年以前抛 OSError）：当成设置坏了，不抛错"] = all(
            watcher_until(value) is None and season_import.until() is None and season_import.remaining(now) == 0
            for value in extreme)
        plain = (now + timedelta(minutes=5)).isoformat(timespec="seconds")
        out["不带时区的写法（Evo 自己写的）结果不变"] = (
            watcher_until(plain) == now + timedelta(minutes=5) and season_import.remaining(now) == 300)
    finally:
        season_import.stop()
    return out


def capture_checks():
    """不需要私有截图：假摄像头模拟丢帧，数据页识别边界返回繁体或空读数。"""
    started = datetime(2026, 11, 1, 16, 0)
    now = started

    def replay(frame_names, language):
        nonlocal now
        now = started
        app_settings.set_value(game_lang.SETTING_KEY, language)
        app_settings.set_value(game_aspect.SETTING_KEY, "16:10")
        SOUNDS_PLAYED.clear()
        season_import.start(started)
        try:
            with mock.patch.object(live_collect, "datetime", wraps=datetime) as clock:
                clock.now.side_effect = lambda: now
                _, _, log = run_collect(frame_names, picture)
            with closing(storage.connect(fake_game.last_db)) as conn:
                rows = [(r["season"], r["kind"], r["games"]) for r in storage.season_rows(conn)]
            return rows, list(SOUNDS_PLAYED), log
        finally:
            season_import.stop()
            app_settings.set_value(game_lang.SETTING_KEY, game_lang.AUTO)
            app_settings.set_value(game_aspect.SETTING_KEY, game_aspect.AUTO)

    def picture(name):
        nonlocal now
        if name == "到期丢帧":
            now = started + timedelta(minutes=10)
            return None
        if name == "丢帧":
            return None
        return fake_game.BLACK

    full_reading = {
        "games": 100, "wins": 10, "top5": 25, "damage": 50000, "damage_max": 2500, "damage_avg": 500.0,
        "kills": 150, "deaths": 100, "kd": 1.5, "kills_max": 12, "knockdowns": 180, "assists": 60,
        "win_streak": 3, "revives": 18, "respawns": 6,
    }
    partial_reading = {"games": 10, "kills": 5}

    def read(page, frame, panel, memo):
        showing = fake_game.FakeCamera.showing
        if showing == "没有数字":
            values = {}
        elif showing == "完整":
            values = dict(full_reading)
        elif showing == "残缺":
            values = dict(partial_reading)
        else:
            values = {"games": 54}
        return {"values": values, "approx": {}, "obscured": False}

    def label(page, frame, memo):
        if page.detector.lang == "zh-TW":
            return 31, "ranked", "排位", "賽季31：積分賽"
        return None, None, None, "賽季31：積分賽"

    def on_page(page, frame):
        # 右上角的「赛季 / 前5名」两种规则都可能认出，赛季标题才分得出。
        return layout.game_aspect() == game_aspect.ASPECTS["16:10"]

    with (mock.patch.object(season_stats.SeasonPage, "on_page", on_page),
          mock.patch.object(season_stats.SeasonPage, "name", return_value="TestPlayer"),
          mock.patch.object(season_stats.SeasonPage, "label", label),
          mock.patch.object(season_stats.SeasonPage, "read", read)):
        auto_rows, auto_sounds, _ = replay(["繁体", "繁体"], game_lang.AUTO)
        manual_rows, manual_sounds, _ = replay(["繁体", "繁体"], game_lang.DEFAULT)
        blank_rows, blank_sounds, blank_log = replay(["没有数字", "没有数字"], "zh-TW")
        gap_rows, gap_sounds, _ = replay(["繁体", "丢帧", "繁体"], "zh-TW")
        retry_rows, retry_sounds, _ = replay(["没有数字", "丢帧", "繁体", "繁体"], "zh-TW")
        expired_rows, expired_sounds, expired_log = replay(["繁体", "到期丢帧", "繁体", "繁体"], "zh-TW")
        _, degrade_sounds, _ = replay(["完整", "完整", "残缺", "残缺"], "zh-TW")
        with closing(storage.connect(fake_game.last_db)) as conn:
            degrade_ranked = [r for r in storage.season_rows(conn) if (r["season"], r["kind"]) == (31, "ranked")]

    want = [(31, "ranked", 54), (None, "career", 54)]
    return {
        f"自动语言、16:10：数据页是首个画面，按繁体录入排位和生涯（{auto_rows}）":
            auto_rows == want and auto_sounds == ["summary"],
        "手动指定简体：不会切去繁体规则":
            manual_rows == [(None, "career", 54)] and not manual_sounds,
        f"两帧数字全空：不入库、不响成功音（{blank_rows} / {blank_sounds}）":
            not blank_rows and not blank_sounds and any("没读到数字" in line for line in blank_log),
        f"两张相同读数之间丢帧：不当作连续两帧（{gap_rows} / {gap_sounds}）":
            not gap_rows and not gap_sounds,
        "丢帧后重新拿到两个有效画面：入库后提示一次":
            retry_rows == want and retry_sounds == ["summary"],
        "倒计时结束时即使丢帧也停止，之后恢复画面也不录入":
            not expired_rows and not expired_sounds
            and any("[16:10:00] 录入历史赛季数据：结束" in line for line in expired_log),
        f"完整读数后遇到残缺帧：保留完整读数且不重复响提示音（{degrade_sounds}）":
            len(degrade_ranked) == 1
            and all(degrade_ranked[0][k] == full_reading[k] for k in storage.SEASON_FIELDS)
            and degrade_sounds == ["summary"],
    }


def collect_checks():
    """返回检查结果；没有截图返回 None。"""
    if not FOLDER.is_dir():
        return None
    names = {f.name[:4]: f for f in FOLDER.glob("*.jpg")}
    images = {}

    def picture(key):
        if key not in images:
            images[key] = load(names[key])
        return images[key]

    with ANSWERS.open(encoding="utf-8-sig") as f:
        answers = {r["frame"][:4]: r for r in csv.DictReader(f)}
    # S30 全部 → 下拉菜单开着 → S30 排位 → S27 全部（被说明框挡住）→ S13（0 局）→ S29 全部 → 又点回 S30 全部
    frames = ["0036", "0036", "0037", "0038", "0038", "0049", "0049", "0103", "0103", "0040", "0040", "0039",
              "0036", "0036"]
    ran_on = []
    real_create = ocr.create_engine

    def counting_engine(params=None):
        engine = real_create(params)

        def run(img, **kwargs):
            ran_on.append(fake_game.FakeCamera.showing)
            return engine(img, **kwargs)
        return run

    def rows_of(db):
        conn = storage.connect(db)
        out = storage.season_rows(conn)
        conn.close()
        return out

    out = {}
    season_import.start()
    SOUNDS_PLAYED.clear()
    with mock.patch.object(ocr, "create_engine", counting_engine):
        _, sleeps, log = run_collect(frames, picture, game_aspect="16:10")
    got = rows_of(fake_game.last_db)
    sounds = list(SOUNDS_PLAYED)
    want = {(30, "all"): "0036", (30, "ranked"): "0038", (29, "all"): "0040"}
    wrong = []
    for r in got:
        if r["kind"] == "career":
            if (r["games"], r["damage"], r["approx"]) != (10146, 4678720, "top5"):
                wrong.append(f"生涯合计 {r['games']} 局")
            continue
        answer = answers[want.pop((r["season"], r["kind"]), "????")] if (r["season"], r["kind"]) in want else None
        if answer is None:
            wrong.append(f"多存了第 {r['season']} 赛季 {r['kind']}")
            continue
        bad = [k for k in storage.SEASON_FIELDS if str(r[k]) != answer[k]]
        if bad or r["status"] != "pending" or r["player_name"] != "ImperialHzd" or r["review_note"]:
            wrong.append(f"第 {r['season']} 赛季 {r['kind']}：{bad or r['review_note']}")
    out[f"录入模式开着：S30 全部、S30 排位、S29 全部、生涯合计存成待核对，数字都对（{len(got)} 行；错的：{wrong or want or '无'}）"] = (
        len(got) == 4 and not wrong and not want)
    out["  被说明框挡住的 S27 不存，日志里提醒移开鼠标；0 局的 S13 不存，日志里说一句"] = (
        any("被鼠标弹出的说明框挡住" in line and "第 27 赛季" in line for line in log)
        and any("第 13 赛季 全部 0 局，不记" in line for line in log))
    out[f"  存一个赛季响一声，生涯合计不响，点回 S30 不再响（{sounds}）"] = sounds == ["summary"] * 3
    out["  日志写了开始、存了几项"] = (any("录入历史赛季数据：开始" in line for line in log)
                                and any("这次存了 4 项待核对" in line for line in log))
    stats_sleeps = [s for frame, s in sleeps if frame in ("0036", "0038", "0040")]
    out[f"  停在数据页时每 0.3 秒一张（{sorted(set(stats_sleeps))}）"] = stats_sleeps and max(stats_sleeps) <= 0.3

    season_import.stop()
    ran_on.clear()
    with mock.patch.object(ocr, "create_engine", counting_engine):
        run_collect(frames, picture, game_aspect="16:10")
    out[f"录入模式关着：一项都不存，数据页上一次识别都不跑（{len(ran_on)} 次）"] = (
        rows_of(fake_game.last_db) == [] and not ran_on)

    season_import.start()
    with mock.patch.object(live_collect.storage, "known_names", lambda conn: {"SomeoneElse"}):
        _, _, log = run_collect(frames[:5], picture, game_aspect="16:10")
    season_import.stop()
    told = [line for line in log if "不是 Evo 认识的你的名字" in line]
    out[f"页面上的名字不是 Evo 认识的（好友资料页）：不读，日志只说一次（{len(told)} 次）"] = (
        rows_of(fake_game.last_db) == [] and len(told) == 1)

    # 2026-11-13 测试员：对局里记的名字带战队标签，数据页上不带，以前当成别人的、一项不存
    season_import.start()
    with mock.patch.object(live_collect.storage, "known_names", lambda conn: {"[DOGE]ImperialHzd"}):
        _, _, log = run_collect(frames[:5], picture, game_aspect="16:10")
    season_import.stop()
    got = rows_of(fake_game.last_db)
    out[f"Evo 认识的名字带战队标签、数据页上不带：照样读（{len(got)} 行）"] = (
        len(got) == 3 and not any("不是 Evo 认识的你的名字" in line for line in log))
    return out


def traditional_checks():
    """繁体 16:10 实图分别走手动和自动语言，数据页前只有一张加载画面。"""
    if not TW_FOLDER.is_dir():
        return {}
    files = {f.name[:4]: f for f in TW_FOLDER.glob("*.jpg")}
    # 加载画面 → S31 全部 → S31 排位 → S30 全部
    frames = ["0001", "0003", "0003", "0004", "0004", "0005", "0005"]
    want = [(31, "all", "破譯天機", 54, 76, 9), (31, "ranked", "排位", 54, 76, 9), (30, "all", "諸神烙印", 280, 317, 26),
            (None, "career", "大逃杀", 1671, 3437, 74)]
    checks = {}
    for choice in ("zh-TW", game_lang.AUTO):
        app_settings.set_value(game_lang.SETTING_KEY, choice)
        season_import.start()
        try:
            run_collect(frames, lambda key: load(files[key]), game_aspect="16:10")
            with closing(storage.connect(fake_game.last_db)) as conn:
                got = [(r["season"], r["kind"], r["season_name"], r["games"], r["assists"], r["respawns"])
                       for r in storage.season_rows(conn)]
            checks[f"语言 {choice}：S31 全部、S31 排位、S30 全部、生涯合计存成待核对（{got}）"] = got == want
        finally:
            season_import.stop()
            app_settings.set_value(game_lang.SETTING_KEY, game_lang.AUTO)
    return checks


def main():
    print("录入历史赛季数据（新表、录入模式、记录程序读数据页）")
    checks = {**table_checks(), **mode_checks(), **capture_checks()}
    shots = collect_checks()
    if shots is None:
        print(f"  ⏭ 截图部分跳过：找不到 {FOLDER}（截图只在开发者电脑上，不在仓库里）")
    else:
        checks.update(shots)
    traditional = traditional_checks()
    if not traditional:
        print(f"  ⏭ 繁体截图部分跳过：找不到 {TW_FOLDER}")
    checks.update(traditional)
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() is not False else 1)
