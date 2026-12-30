"""0.3.0 的新流程（docs/对局全流程图.md）：对局中、一局结束时取"结算前最后一次"的数据、冠军、大厅读数和校准、各来源的优先级。

- 读截图（hud.py、lobby.py、summary_page.is_champion）：2026-10-18 用户给的 1080p 录像截图（captures/samples/），
  标准答案逐张看过；对局中.png 的三个传奇用户确认过，另外两张按字幕里的台词核对
- 接进记录程序（用假游戏跑几段，见 fake_game.py）：
  - 自己最后倒地时全队被淘汰：右上角最后一次读数就是最终数据（含 RP），名次用淘汰画面的
  - 自己先成盒、队友后被淘汰：击杀、助攻、老板分、伤害用成盒前的；RP 不记（等经验值页或大厅校准）
  - 成盒后被复活：继续记录，RP 照常记
  - 拿冠军：冠军横幅 → 总结页；名次记第 1；总结页的名次还在滑进来也不用确认；队友按名字对上、补上传奇
  - 停在总结页时只读总结页：右上角回到大厅才读；从经验值页切到总结页时，总结页存下了才读经验值页
  - 存总结页时只读自己的数据（2026-11-01）：总结页上的队友、自己的名字回到大厅才读，在交对局中的数据之前；
    经验值页每 0.3 秒一张；没读全就直接回大厅，队友照样是总结页的两个（不会先记成对局中的、再被盖掉）
  - 靶场（没有开局画面、也没有结算画面）：不记；中途停止记录：记下，但标待确认
  - 打完没认出大厅、开局画面，直接看到下一局自己的界面：那一刻就存下上一局（2026-12-05，不用截图）
  - 对局中截图每 0.3 秒一张，结算后回到每秒一张；交火时不用识别引擎
  - 大厅：连续两次读到一样的段位和分数才记
- 规则（直接测 post_match.settle、calibration.calibrate，不用截图）
截图不在仓库里，见 fake_game.py。

运行：python tests/test_in_match.py
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import fake_game
from fake_game import MissingShots, load, report, run_collect, shot  # 要在项目代码之前导入

import cv2
import numpy as np

import calibration
import live_collect
import ocr
import storage
from hud import Hud
from in_match import InMatchWatcher, STATE_ALIVE, STATE_DEAD
from lobby import LobbyReader
from ocr import SMALL_CROP_PARAMS, create_engine, load_config
from paths import CONFIG_DIR
from post_match import HUD_ONLY_NOTE, NO_END_NOTE, REQUEUE_NOTE, SOURCE_HUD, SOURCE_SUMMARY, XP_ONLY_NOTE, PostMatch, settle
from screens import ScreenDetector
from summary_page import is_champion

S = "samples/"
PLAYING, KNOCKED, MATES_DOWN = S + "对局中.png", S + "玩家倒地队友依然存活.png", S + "玩家存活队友倒地.png"
SPECTATING, CHAMP_MOMENT, CHAMP_SUMMARY = S + "玩家成盒（观战队友视角）.png", S + "捍卫者瞬间界面.png", S + "捍卫者结算界面.png"
ELIMINATED, SUMMARY = S + "死亡瞬间.png", S + "vlcsnap-2026-10-16-18h26m12s173.png"
SPECT_ENEMY = S + "vlcsnap-2026-10-16-18h27m31s652.png"  # 观战对手（侵蚀）：全队被淘汰以后
START = "live/20261016_211452/match_start_213625_enter.png"  # 开局画面：排位、世界尽头
LOBBY = "live/20261016_211452/lobby_211506_enter.png"  # 大厅：ImperialHzd，钻石 II 944
XP5, SUMMARY5 = "live/20261016_211452/xp_222758_leave.png", "live/20261016_211452/05_222749.png"  # 同一局：第 8 名，3 杀，688 伤害
RANGE = "legends/20261017_154752/full_27.jpg"  # 靶场
FIELDS = ("squads_left", "kills", "assists", "participation", "damage", "rp_delta")

# 每张样本的标准答案：(自己的传奇, 倒地, 观战, [两名队友的传奇], 右上角)
ANSWERS = {
    PLAYING: ("罗芭", False, False, ["地平线", "疯玛吉"],
              {"squads_left": 18, "kills": None, "assists": None, "participation": None, "damage": None, "rp_delta": -65}),
    MATES_DOWN: ("希尔", False, False, ["罗芭", "动力小子"],
                 {"squads_left": 16, "kills": 0, "assists": 1, "participation": 0, "damage": 48, "rp_delta": -59}),
    KNOCKED: ("罗芭", True, False, ["地平线", "疯玛吉"],
              {"squads_left": 12, "kills": None, "assists": None, "participation": None, "damage": 557, "rp_delta": -60}),
}
# 队友的名字是别的玩家的名字，和截图一样只留在本机（.gitignore）：{样本: [上面那行, 下面那行]}，"冠军总结页右边": 名字。
# 找不到时只检查读到了名字
NAMES_FILE = Path(__file__).with_name("in_match_teammates.json")
NAMES = json.loads(NAMES_FILE.read_text(encoding="utf-8")) if NAMES_FILE.is_file() else {}


def name_ok(got, want):
    """名字读到了；有本机的答案时还要很像（名字里游戏显示不了的字，如"□"，可能读成 o 或干脆没有）。"""
    return bool(got) and (want is None or storage.name_similarity(got, want) >= 0.85)


def screenshot_checks(images):
    engine = create_engine(SMALL_CROP_PARAMS)
    hud = Hud(engine)
    left = hud.cfg["teammates"]["name_left"]
    out, wrong = {}, []
    for path, (legend, knocked, spectating, mates, top) in ANSWERS.items():
        img = images[path]
        own = hud.own_legend(img)
        legends = [k and hud.legends.name(k) for k in hud.mate_legends(img)]
        names = [hud.read_name(hud.mate_name_snip(img, i), left) for i in range(2)]
        values, _, _ = hud.read_top(hud.top_snip(img))
        got = (own and hud.legends.name(own), hud.knocked(img), hud.spectating(img), legends, values)
        want = (legend, knocked, spectating, mates, top)
        want_names = NAMES.get(path, [None, None])
        if got != want or not all(name_ok(n, w) for n, w in zip(names, want_names)):
            wrong.append(f"{path}：应为 {want}，读到 {got}，队友名字 {names}")
    out["hud_wrong"] = wrong
    # 0/0/0 时击杀那一行不显示：背后画面上的一个"7"不能当成老板分（2026-10-18 实战）
    fake = images[PLAYING].copy()
    cv2.putText(fake, "7", (1636, 119), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
    top = hud.cfg["top_right"]
    snip = hud.top_snip(fake)
    lone = [1631, 95, 32, 28]  # 老板分数字平时在的地方（"7"画在这里，先确认单独读这一块确实读得出 7）
    raw = hud._number(snip.crop(lone, top["upscale"], pad=top["pad"]), r"^(\d{1,3})$", [0, 60], top)[0]
    values, _, shown = hud.read_top(snip)
    out["lone_kp"] = (raw, values["participation"], "participation" in shown)
    out["spectating"] = hud.own_legend(images[SPECTATING]) is None and hud.spectating(images[SPECTATING])
    out["not_spectating"] = [p for p in (PLAYING, KNOCKED, MATES_DOWN, CHAMP_MOMENT, LOBBY, START) if hud.spectating(images[p])]
    detector = ScreenDetector(engine)
    out["champion_screens"] = (detector.detect(images[CHAMP_MOMENT]), detector.detect(images[CHAMP_SUMMARY]))
    cfg = load_config("summary.json")
    out["champion_banner"] = (is_champion(engine, images[CHAMP_SUMMARY], cfg), is_champion(engine, images[SUMMARY], cfg))
    lobby = LobbyReader(engine).read(images[LOBBY])
    out["lobby"] = (lobby["name"], lobby["tier"], lobby["division"], lobby["progress"], lobby["score"])
    return out


def same_mates(got, want):
    """队友一样：位置、传奇一样，名字读到了（有本机的答案时还要很像）。got、want：[(位置, 名字, 传奇)]。"""
    return len(got) == len(want) and all(g[0] == w[0] and g[2] == w[2] and name_ok(g[1], w[1]) for g, w in zip(got, want))


def mates_of(match_id):
    conn = storage.connect(fake_game.last_db)
    rows = [(r["slot"], r["name"], r["legend"]) for r in storage.teammates_of(conn, match_id)]
    conn.close()
    return rows


def storage_mates(match_id):
    conn = storage.connect(fake_game.last_db)
    rows = storage.teammates_of(conn, match_id)
    conn.close()
    return rows


def readings_of(match_id, field):
    conn = storage.connect(fake_game.last_db)
    got = {r["source"]: r["value"] for r in storage.readings_of(conn, match_id, field)}
    conn.close()
    return got


def lobby_rows():
    conn = storage.connect(fake_game.last_db)
    rows = [(r["player_name"], r["rank_tier"], r["rank_division"], r["rank_progress"], r["score"])
            for r in storage.lobby_readings(conn)]
    conn.close()
    return rows


def pick(row, *keys):
    return tuple(row[k] for k in keys)


def collect_checks(images):
    out = {}
    blank = images[MATES_DOWN].copy()
    blank[95:123, 1510:1538] = 0  # 1080p 截图：右上角击杀那个数字涂黑（助攻、老板分照样显示）
    row = blank.copy()
    row[95:123, 1573:1600] = 0
    row[95:123, 1631:1663] = 0  # 三个数字都涂黑，只剩骷髅等图标
    images = {**images, "击杀涂黑": blank, "整行数字涂黑": row}
    ran_on = []  # 每次用识别引擎时屏幕上是哪一帧
    real_create = ocr.create_engine

    def counting_engine(params=None):
        engine = real_create(params)

        def run(img, **kwargs):
            ran_on.append(fake_game.FakeCamera.showing)
            return engine(img, **kwargs)
        return run

    def run(name, frames, **options):
        ran_on.clear()
        with mock.patch.object(ocr, "create_engine", counting_engine):
            rows, sleeps, log = run_collect(frames, images.get, **options)
        out[name] = {"rows": rows, "sleeps": sleeps, "log": log, "ran_on": list(ran_on),
                     "mates": [mates_of(r["match_id"]) for r in rows]}
        return out[name]

    keys = ("placement", "kills", "assists", "participation", "damage", "rp_delta", "rp_source", "needs_review",
            "review_note", "mode", "legend")
    # 自己最后倒地时全队被淘汰，直接回大厅（没进总结页、经验值页）
    r = run("last_down", [START, PLAYING, PLAYING, KNOCKED, KNOCKED, KNOCKED, ELIMINATED, SPECTATING, LOBBY, LOBBY])
    r["got"] = [pick(row, *keys) for row in r["rows"]]
    r["placement_sources"] = readings_of(r["rows"][0]["match_id"], "placement") if r["rows"] else {}
    # 自己先成盒、队友后被淘汰
    r = run("died_first", [START, MATES_DOWN, MATES_DOWN, MATES_DOWN, SPECTATING, SPECTATING, ELIMINATED, SPECTATING])
    r["got"] = [pick(row, *keys) for row in r["rows"]]
    r["rp_at_death"] = readings_of(r["rows"][0]["match_id"], "rp_at_death") if r["rows"] else {}
    # 成盒后被复活，最后倒地时全队被淘汰
    r = run("revived", [START, MATES_DOWN, MATES_DOWN, SPECTATING, SPECTATING, KNOCKED, KNOCKED, ELIMINATED],
            keep_all=True)
    r["got"] = [pick(row, "rp_delta", "rp_source", "damage") for row in r["rows"]]
    # 自己是小队最后一个：成盒后观战的不是队友（这里观战的动力小子不在这局的队友里），然后直接进了下一局（2026-10-18 实战 #45）
    r = run("last_one", [START, PLAYING, PLAYING, PLAYING, SPECTATING, SPECTATING, START, START])
    r["got"] = [pick(row, *keys) for row in r["rows"]]
    # 全队被淘汰后观战对手：右下角有"返回大厅"（2026-10-19 用户决定用它判断小队结束了），淘汰画面没认出来也能收尾
    r = run("squad_out", [START, PLAYING, PLAYING, PLAYING, SPECT_ENEMY, SPECT_ENEMY, START])
    r["got"] = [pick(row, *keys) for row in r["rows"]]
    r["said"] = [line for line in r["log"] if "返回大厅按钮" in line]
    # 停在总结页时只读总结页（2026-10-27 用户决定）：小队打完了 → 经验值页 → 总结页 → 大厅。右上角回到大厅才读；
    # 从经验值页切到总结页时（数字还没停就切过去了：只看到一张经验值页），经验值页离开时那一帧等总结页存下了再读。
    # 2026-11-04 起数字停下来时在经验值页上就读（那时总结页不在屏幕上），见 test_season31 的经验值页那几项
    read_on = []  # (读的是什么, 当时屏幕上是哪一帧)
    real_top, real_xp, real_summary = Hud.read_top, live_collect.read_xp, live_collect.read_summary
    real_mates, real_name = live_collect.read_teammates, live_collect.PlayerNameReader.read

    def spy(kind, real):
        def wrapped(*args, **kwargs):
            read_on.append((kind, fake_game.FakeCamera.showing))
            return real(*args, **kwargs)
        return wrapped

    with mock.patch.object(Hud, "read_top", spy("右上角", real_top)), \
            mock.patch.object(live_collect, "read_xp", spy("经验值页", real_xp)), \
            mock.patch.object(live_collect, "read_summary", spy("总结页", real_summary)), \
            mock.patch.object(live_collect, "read_teammates", spy("队友", real_mates)), \
            mock.patch.object(live_collect.PlayerNameReader, "read", spy("名字", real_name)):
        r = run("pages_first", [START, PLAYING, PLAYING, PLAYING, SPECT_ENEMY, XP5, SUMMARY5, SUMMARY5,
                                SUMMARY5, LOBBY, LOBBY])
        r["read_on"] = list(read_on)
        r["got"] = [pick(row, "placement", "kills", "damage", "rp_source", "legend") for row in r["rows"]]
        r["end_screen"] = readings_of(r["rows"][0]["match_id"], "end_screen") if r["rows"] else {}
        # 总结页只停了一帧（还没存下）就直接回大厅：回大厅那一帧存下总结页、读队友，然后才交对局中的数据
        read_on.clear()
        r = run("left_early", [START, PLAYING, PLAYING, PLAYING, SPECT_ENEMY, SUMMARY5, LOBBY, LOBBY])
    r["read_on"] = read_on
    r["slots"] = [sorted(row["slot"] for row in storage_mates(m["match_id"])) for m in r["rows"]]
    # 拿冠军
    r = run("champion", [START, PLAYING, PLAYING, PLAYING, CHAMP_MOMENT, CHAMP_MOMENT, CHAMP_SUMMARY, CHAMP_SUMMARY,
                         CHAMP_SUMMARY])
    r["got"] = [pick(row, "placement", "kills", "damage", "rp_delta", "rp_source", "needs_review", "review_note")
                for row in r["rows"]]
    r["placement_sources"] = readings_of(r["rows"][0]["match_id"], "placement") if r["rows"] else {}
    # 右上角那一行显示着、击杀那个数字没读出来（2026-10-18 第一局实战就遇到了）：留空，不当作 0
    r = run("kills_unread", [START, "击杀涂黑", "击杀涂黑", ELIMINATED])
    r["got"] = [pick(row, "kills", "assists", "participation", "damage") for row in r["rows"]]
    r = run("row_unread", [START, "整行数字涂黑", "整行数字涂黑", ELIMINATED])
    r["got"] = [pick(row, "kills", "assists", "participation", "damage") for row in r["rows"]]
    # 靶场：不记；中途停止记录：记下但标待确认
    run("range", [RANGE, RANGE, RANGE, LOBBY])
    r = run("stopped", [START, PLAYING, PLAYING, PLAYING])
    r["got"] = [pick(row, "needs_review", "review_note", "rp_delta") for row in r["rows"]]
    # 大厅只看到一帧：不记；两帧一样：记一次
    run("lobby_once", [LOBBY])
    out["lobby_once"]["lobby"] = lobby_rows()
    run("lobby_twice", [LOBBY, LOBBY, LOBBY])
    out["lobby_twice"]["lobby"] = lobby_rows()
    return out


def rule_checks():
    """直接测规则（不用截图）。"""
    out = {}
    conn = storage.connect(":memory:")
    log = []
    t = datetime(2026, 10, 18, 21, 0)

    def stamp(minutes):
        return f"{t + timedelta(minutes=minutes):%Y-%m-%d %H:%M:%S}"

    def game(minutes, rp=None, mode="ranked", name="Me"):
        return storage.insert_match(conn, {"ended_at": stamp(minutes), "rp_delta": rp, "mode": mode, "player_name": name})

    def lobby(minutes, progress, tier="钻石", division="II", name="Me"):
        from ranks import score
        reading = {"read_at": stamp(minutes), "player_name": name, "rank_tier": tier, "rank_division": division,
                   "rank_progress": progress, "score": score(tier, division, progress)}
        storage.save_lobby(conn, reading)
        calibration.calibrate(conn, reading, log.append)

    # 只缺一局的 RP：用差值补上
    lobby(0, 900)
    a, b, c = game(10, -20), game(30), game(50, 35)
    lobby(60, 870)
    out["fill"] = pick(storage.get_match(conn, b), "rp_delta", "rp_source")
    # 回大厅时顺便补中间各局的段位：c 是大厅前最后一局（补大厅读到的），a 往后加、b 往前减（b 的 RP 是刚补的，不当作读到的）
    out["fill_chain"] = [pick(storage.get_match(conn, m), "rank_division", "rank_progress") for m in (a, b, c)]
    out["fill_chain_log"] = [line.strip() for line in log if "没有段位" in line]
    # 都有 RP 但对不上：不标待确认（2026-11-11 起），战绩页显示校准行
    d = game(70, 10)
    lobby(80, 900)
    out["mismatch"] = pick(storage.get_match(conn, d), "needs_review", "review_note")
    out["mismatch_log"] = log[-1]
    # 对上了：不标
    e = game(90, 5)
    lobby(100, 905)
    out["agree"] = pick(storage.get_match(conn, e), "needs_review")
    # 跨大段：不标（升段奖励、降段保护显示成校准行）
    f = game(110, 40)
    lobby(120, 10, "大师", None)
    out["cross_tier"] = pick(storage.get_match(conn, f), "needs_review")
    # 别的账号的局不算进来
    g = game(130, 99, name="Alt")
    lobby(140, 30, "大师", None)
    out["other_account"] = pick(storage.get_match(conn, g), "needs_review")
    # 大厅之前最近的那一局没有段位：补上这次读到的；那一局结束一小时以后才回大厅的不补（中间可能换了赛季、段位重置）
    h = game(150, 10)
    lobby(160, 40, "大师", None)
    out["fill_rank"] = pick(storage.get_match(conn, h), "rank_tier", "rank_progress")
    i = game(170, 5)
    lobby(170 + 7 * 24 * 60, 688, "白银", "I")
    out["fill_rank_late"] = pick(storage.get_match(conn, i), "rank_tier", "rank_progress")
    # 战绩页的校准行：对得上的（包括补上了的）没有；对不上 +20；跨大段钻石 II 905 → 大师 10 是 1105 − 40；
    # 中间只有别的账号的局 +20；最后一次（白银 I 688 = 5438）比大师 40（16040）少 10602，再减中间那局的 5
    out["adjust"] = [(c["read_at"], c["delta"], c["games"]) for c in
                     calibration.adjustments(storage.lobby_readings(conn), storage.all_matches(conn))]
    out["adjust_want"] = [(stamp(80), 20, 1), (stamp(120), 1065, 1), (stamp(140), 20, 0),
                          (stamp(170 + 7 * 24 * 60), -10607, 1)]
    # 以前对不上标的待确认：没确认过的去掉这条备注，没别的问题就不再待确认；确认过的不动
    old = "大厅校准：前后两次大厅总分相差 -90，中间 11 局（编号 1、2）RP 加起来 -128，对不上，请核对"
    only = storage.insert_match(conn, {"ended_at": stamp(300), "needs_review": 1, "review_note": f"{old}；{XP_ONLY_NOTE}"})
    other = storage.insert_match(conn, {"ended_at": stamp(301), "needs_review": 1,
                                        "review_note": f"{old}；名次对不上：总结页第 3、经验值页第 4，请核对"})
    done = storage.insert_match(conn, {"ended_at": stamp(302), "needs_review": 0, "review_note": old})
    out["cleared"] = calibration.clear_old_flags(conn)
    out["cleared_rows"] = [pick(storage.get_match(conn, m), "needs_review", "review_note") for m in (only, other, done)]
    out["cleared_want"] = [(0, XP_ONLY_NOTE), (1, "名次对不上：总结页第 3、经验值页第 4，请核对"), (0, old)]

    # 各来源的优先级
    def match_with(readings, note=None):
        match_id = storage.insert_match(conn, {"ended_at": stamp(200), "review_note": note, "needs_review": int(bool(note))})
        for source, values in readings.items():
            storage.save_readings(conn, match_id, source, values, stamp(200))
        settle(conn, match_id, log.append)
        return storage.get_match(conn, match_id)

    row = match_with({SOURCE_SUMMARY: {"placement": 5, "kills": 3, "assists": 1, "damage": 900},
                      SOURCE_HUD: {"kills": 2, "assists": 1, "participation": 2, "damage": 850, "rp_delta": 30}})
    out["hud_less"] = pick(row, "kills", "damage", "participation", "rp_delta", "rp_source", "needs_review")
    row = match_with({SOURCE_SUMMARY: {"placement": 5, "kills": 3, "assists": 1, "damage": 900},
                      SOURCE_HUD: {"kills": 4, "assists": 1, "damage": 900}})
    out["hud_more"] = (row["kills"], row["needs_review"], row["review_note"])
    row = match_with({SOURCE_SUMMARY: {"placement": None, "kills": None, "assists": None, "damage": None},
                      SOURCE_HUD: {"placement": 7, "kills": 2, "assists": 0, "participation": 1, "damage": 640}},
                     "名次：没读到（OCR 原文：无）；击杀/助攻/击倒：没读到（OCR 原文：无）；伤害：没读到（OCR 原文：无）；"
                     "总结页停留太短，名次等数据可能没读全，请核对")
    out["hud_fills"] = pick(row, "placement", "kills", "damage", "needs_review", "review_note")
    return out


def panel_checks():
    """战绩页：点开一局显示队友的传奇；详情里有老板分、RP 从哪来；修改表单能改老板分。"""
    import panel_app
    path = fake_game._TEMP / "panel_0_3.db"
    conn = storage.connect(path)
    match_id = storage.insert_match(conn, {"ended_at": "2026-10-18 21:00:00", "placement": 3, "kills": 2, "assists": 1,
                                           "participation": 4, "damage": 800, "rp_delta": 25, "rp_source": "对局中",
                                           "review_note": HUD_ONLY_NOTE})
    storage.save_teammates(conn, match_id, [{"slot": "hud1", "name": "MateA", "player_id": "111", "legend": "地平线"},
                                            {"slot": "hud2", "name": "MateB", "player_id": "222", "legend": None}])
    conn.close()
    panel_app.app.config.update(DB=path, TESTING=True)
    client = panel_app.app.test_client()
    opened = client.get(f"/matches?open={match_id}").get_data(as_text=True)
    detail = client.get(f"/matches?open={match_id}&detail=1").get_data(as_text=True)
    token = panel_app.app.config["TOKEN"]
    form = {"token": token, "placement": "3", "kills": "2", "assists": "1", "knockdowns": "", "participation": "6",
            "damage": "800", "rp_delta": "25", "player_name": "MyMain",
            "mate_name_hud1": "MateA-fixed", "mate_id_hud1": "0111",
            "mate_name_hud2": "MateB-fixed", "mate_id_hud2": "0222"}
    client.post(f"/matches/{match_id}/update", data=form)
    conn = storage.connect(path)
    saved = storage.get_match(conn, match_id)["participation"]
    saved_name = storage.get_match(conn, match_id)["player_name"]
    saved_mates = [(m["slot"], m["name"], m["player_id"]) for m in storage.teammates_of(conn, match_id)]
    conn.close()
    # 全角数字的 ID（中文输入法全角时打的）不收：整张不保存，提示写"队友 1"（和页面上一样），不写内部的 hud1
    bad = {**form, "kills": "5", "mate_id_hud1": "０１１１"}
    refused = client.post(f"/matches/{match_id}/update", data=bad, follow_redirects=True).get_data(as_text=True)
    conn = storage.connect(path)
    kept_kills = storage.get_match(conn, match_id)["kills"]
    kept_id = storage.teammates_of(conn, match_id)[0]["player_id"]
    conn.close()
    return {
        "战绩页：点开一局，队友那一行显示对局中认出的传奇": ">地平线<" in opened and "MateB" in opened,
        "详情：有老板分、RP 从哪来（对局中右上角）": "老板分 4" in detail and "RP 来自对局中右上角" in detail,
        "修改表单：能改老板分": 'name="participation"' in detail and saved == 6,
        "详情：能修改本人游戏名和队友名字、ID": saved_name == "MyMain" and saved_mates == [("hud1", "MateA-fixed", "0111"), ("hud2", "MateB-fixed", "0222")],
        "详情：队友 ID 填了全角数字，整张不保存，提示写队友 1": (kept_kills == 2 and kept_id == "0111" and "队友 1 的 ID" in refused
                                               and "队友 hud1" not in refused),
    }


def rank_fill_checks():
    """补段位（calibration.fill_ranks，2026-11-11 用户定的规则）：用前后的大厅、经验值页的段位和各局 RP 补中间各局。
    数字照 2026-11-04 到 11-10 用户本机的几段编的（黄金 II 从 7000 起、黄金 I 从 7750 起、白金 IV 从 8500 起）。"""
    from ranks import score
    conn = storage.connect(":memory:")
    t = datetime(2026, 11, 5, 20, 0)

    def stamp(minutes):
        return f"{t + timedelta(minutes=minutes):%Y-%m-%d %H:%M:%S}"

    def game(minutes, rp=None, rank=None, source="经验值页", mode="ranked", name="Me", when=None):
        fields = {"ended_at": when or stamp(minutes), "rp_delta": rp, "rp_source": source if rp is not None else None,
                  "mode": mode, "player_name": name}
        fields.update(zip(("rank_tier", "rank_division", "rank_progress"), rank or ()))
        return storage.insert_match(conn, fields)

    def lobby(minutes, tier, division, progress, name="Me", when=None):
        storage.save_lobby(conn, {"read_at": when or stamp(minutes), "player_name": name, "rank_tier": tier,
                                  "rank_division": division, "rank_progress": progress,
                                  "score": score(tier, division, progress)})

    lobby(0, "黄金", "II", 40)  # 7040
    alt = game(3, -20, name="Alt")  # 别的账号：不算进来，也不补（它没有参照点）
    m1 = game(5, -18)  # 7022 = 黄金 II 22
    pubs = game(7, mode="pubs")  # 匹配局：不算、不补
    m2 = game(10, -33, ("黄金", "III", None))  # 经验值页只读到段：6989，补上分数 739
    game(15, 2, ("黄金", "III", 741))  # 经验值页读到的（参照点）
    m4 = game(20, -62, source="大厅校准")  # 补出来的 RP 不当作读到的：按前后之差是 -23
    m5 = game(25, -38, source="对局中")
    m6 = game(30, 20, ("黄金", "III", 700))  # 参照点 6950 → m5 6930、m4 6968
    m7 = game(35, -33, source="对局中")  # 缺两局 RP：从前面推 6917
    m8, m9 = game(40), game(45)  # m8 两头都推不到：只补大段；m9 从后面推 6810
    m10 = game(50, 127, source="对局中")
    lobby(55, "黄金", "III", 687)  # 6937
    m11 = game(60, 24, source="对局中")  # 6937 + 24 + 212 ≠ 7100：RP 对不上，只补大段
    m12 = game(65, 212, ("黄金", "II", 100))
    unknown = game(80, mode=None)  # 模式没读出、没有 RP：不补，RP 当作不知道
    m16 = game(85, -20)
    lobby(90, "黄金", "II", 60)  # 7060：m16 = 7060，unknown 那局按前后之差是 -20
    # 跨大段：对得上才补（黄金 I 575 → +18 → +440 = 白金 IV 283）；缺 RP 的不补
    lobby(0, "黄金", "I", 498, name="Up")  # 8248
    u1 = game(5, 93, source="对局中", name="Up")
    game(10, -16, ("黄金", "I", 575), name="Up")  # 8325
    u3 = game(15, 18, source="对局中", name="Up")
    game(20, 440, ("白金", "IV", 283), name="Up")  # 8783
    u5, u6 = game(25, name="Up"), game(30, -48, name="Up")
    lobby(35, "黄金", "I", 740, name="Up")  # 掉回黄金（可能有降段保护）：缺一局 RP，没法核对
    # 中间换了赛季不补：测试里只有一个赛季（见 fake_game.py），在 test_season_ranges.py 测

    filled = calibration.fill_ranks(conn)
    skipped = (u5, u6, alt, pubs, unknown)
    got = {m: pick(storage.get_match(conn, m), "rank_tier", "rank_division", "rank_progress")
           for m in (m1, m2, m4, m5, m7, m8, m9, m10, m11, m16, u1, u3, *skipped)}
    want = {m1: ("黄金", "II", 22), m2: ("黄金", "III", 739), m4: ("黄金", "III", 718), m5: ("黄金", "III", 680),
            m7: ("黄金", "III", 667), m8: ("黄金", None, None), m9: ("黄金", "III", 560), m10: ("黄金", "III", 687),
            m11: ("黄金", None, None), m16: ("黄金", "II", 60), u1: ("黄金", "I", 591), u3: ("黄金", "I", 593)}
    wrong = {m: (got[m], want[m]) for m in want if got[m] != want[m]}
    sources = {r["source"] for m in (m1, m2) for r in storage.readings_of(conn, m) if r["field"].startswith("rank_")}
    anchors = [pick(storage.get_match(conn, m), "rank_progress") for m in (m6, m12)]
    # 多账号下 player_name 为空的局会被每个账号的区间看到：后一个账号写入前重查最新行，不覆写已补好的段位
    multi_conn = storage.connect(":memory:")
    t2 = datetime(2026, 11, 6, 20, 0)
    for mins, who, tier, div, prog in (
        (0, "AccA", "黄金", "II", 100), (10, "AccA", "黄金", "II", 150),
        (0, "AccB", "钻石", "II", 100), (10, "AccB", "钻石", "II", 150),
    ):
        storage.save_lobby(multi_conn, {"read_at": f"{t2 + timedelta(minutes=mins):%Y-%m-%d %H:%M:%S}",
                                        "player_name": who, "rank_tier": tier, "rank_division": div,
                                        "rank_progress": prog, "score": score(tier, div, prog)})
    unnamed = storage.insert_match(multi_conn, {"ended_at": f"{t2 + timedelta(minutes=5):%Y-%m-%d %H:%M:%S}",
                                                "mode": "ranked", "rp_delta": 50})
    calibration.fill_ranks(multi_conn)
    unnamed_rank = pick(storage.get_match(multi_conn, unnamed), "rank_tier", "rank_division", "rank_progress")
    multi_conn.close()

    return {
        f"补段位：同一大段对得上、缺一局、缺两局（中间只补大段）、RP 对不上（只补大段）、跨大段对得上的都补对了（不对的：{wrong or '无'}）":
            not wrong,
        f"补段位：跨大段缺 RP、别的账号、匹配局、模式没读出的局：不补（{[got[m] for m in skipped]}）":
            all(got[m] == (None, None, None) for m in skipped),
        f"补段位：经验值页读到的段位不改，补上的在 readings 表记来源\"大厅校准\"（{anchors}、{sources}）":
            anchors == [(700,), (100,)] and sources == {"大厅校准"},
        f"补段位：日志写补了什么、为什么（{filled[0][2] if filled else '没补'}）":
            bool(filled) and filled[0][2] == "编号 2 没有段位：补上 黄金 II 22（前后的段位和各局 RP 对得上）",
        "补段位：再跑一次什么都不改": calibration.fill_ranks(conn) == [],
        f"补段位：多账号下无名局不被后一个账号用旧快照覆写（{unnamed_rank}）": unnamed_rank == ("黄金", "II", 150),
    }


def rp_fix_checks():
    """按最近的参照点补 RP（calibration.fix_rps，2026-11-13 用户同意）：两次大厅之间读到了经验值页的段位，
    缺 RP 的那局只按它所在那一小段算，别的局读错的 RP 不算到它头上（照用户本机 11-04 那一段编的：
    缺的那局按两次大厅之差是 -62，按前后经验值页的段位是 -38，差的 24 是另一局对局中读的 +24）。"""
    from ranks import score
    t = datetime(2026, 11, 4, 21, 0)

    def stamp(minutes):
        return f"{t + timedelta(minutes=minutes):%Y-%m-%d %H:%M:%S}"

    def setup(conn, x2_rp=None, log=None):
        def game(minutes, rp=None, rank=None, source="经验值页", mode="ranked", edited=None):
            fields = {"ended_at": stamp(minutes), "rp_delta": rp, "rp_source": source if rp is not None else None,
                      "mode": mode, "player_name": "Me", "edited": edited}
            fields.update(zip(("rank_tier", "rank_division", "rank_progress"), rank or ()))
            return storage.insert_match(conn, fields)

        def lobby(minutes, progress):
            reading = {"read_at": stamp(minutes), "player_name": "Me", "rank_tier": "黄金", "rank_division": "III",
                       "rank_progress": progress, "score": score("黄金", "III", progress)}
            storage.save_lobby(conn, reading)
            if log is not None:
                calibration.calibrate(conn, reading, log.append)

        lobby(0, 500)  # 6750
        ids = {"x1": game(5, -32, ("黄金", "III", 468)),  # 6718
               "x2": game(10, x2_rp, source="大厅校准"),  # 应该是 -38
               "x3": game(15, -38, ("黄金", "III", 392)),  # 6642
               "x4": game(20, 24, source="对局中"),  # 按前后的段位是 0
               "x5": game(25, 212, ("黄金", "III", 604))}  # 6854
        lobby(30, 604)  # 两次大厅之差 +104，读到的 RP 加起来 +166
        if log is None:  # 补以前的局：用户改过 RP 的不动；模式没读出的局不给它补 RP
            ids["y1"] = game(35, -50, source="大厅校准", edited="rp_delta")  # 按前后算是 -46
            ids["y2"] = game(40, -38, ("黄金", "III", 520))  # 6770
            ids["z1"] = game(45, mode=None)  # 按前后算是 0，可能是匹配
            ids["z2"] = game(50, -20, ("黄金", "III", 500))
        return ids

    live, log = storage.connect(":memory:"), []
    ids = setup(live, log=log)
    x2 = pick(storage.get_match(live, ids["x2"]), "rp_delta", "rp_source")
    rows = [(c["read_at"], c["delta"]) for c in
            calibration.adjustments(storage.lobby_readings(live), storage.all_matches(live))]
    old = storage.connect(":memory:")
    ids = setup(old, x2_rp=-62)
    fixed = calibration.fix_rps(old)
    after = {k: pick(storage.get_match(old, ids[k]), "rp_delta") for k in ("x2", "y1", "z1")}
    return {
        f"回大厅时只缺一局 RP：按它前后经验值页的段位算 -38，不是两次大厅之差的 -62（{x2}）": x2 == (-38, "大厅校准"),
        f"  日志写按前后的段位补的（{[l.strip() for l in log if '没有 RP' in l]}）":
            any("编号 2 没有 RP：按前后的段位和各局 RP 补上 -38" in l for l in log),
        f"  另一局读错的 +24 显示成那次回大厅的校准分数 -24（{rows}）": rows == [(stamp(30), -24)],
        f"以前按两次大厅之差补的 -62：改成 -38；用户改过的 -50、模式没读出的局不动（{after}；{fixed}）":
            after == {"x2": (-38,), "y1": (-50,), "z1": (None,)} and len(fixed) == 1
            and "以前按两次大厅之差补的是 -62" in fixed[0],
        "按前后的段位补 RP：再跑一次什么都不改": calibration.fix_rps(old) == [],
    }


def quit_squad_checks():
    """队友退出、自己中途退出、掉线重连的局（2026-12-02 用户定的，排查见 docs/识别经验.md"队友退出的局"）。
    数字照反馈版 #88（日志 MG7WGU）、#31（日志 GDC6BJ）里的几局编的：游戏对这种局免扣 RP（实际 0），右上角显示的是门票分。"""
    import panel_charts
    from post_match import LEFT_EARLY_NOTE, QUIT_EARLY_NOTE, SHORT_SQUAD_NOTE, SOURCE_XP, in_stats
    from ranks import score

    t = datetime(2026, 12, 2, 20, 0)

    def at(minutes):
        return t + timedelta(minutes=minutes)

    def stamp(minutes):
        return f"{at(minutes):%Y-%m-%d %H:%M:%S}"

    def lobby(conn, minutes, tier, division, progress, log):
        reading = {"read_at": stamp(minutes), "player_name": "Me", "rank_tier": tier, "rank_division": division,
                   "rank_progress": progress, "score": score(tier, division, progress)}
        storage.save_lobby(conn, reading)
        calibration.calibrate(conn, reading, log.append)

    def hud(start, end_min, end, rp, mates, squads=16, kills=0, damage=0, own_dead=False, weapons=None):
        return {"started": at(start), "ended": at(end_min), "end": end, "saw_start": True, "own_dead": own_dead,
                "values": {"squads_left": squads, "kills": kills, "assists": 0, "participation": 0, "damage": damage,
                           "rp_delta": rp},
                "mates": [{"slot": f"hud{i + 1}", "name": n, "legend": "探路者"} for i, n in enumerate(mates)],
                "modes": set(), "legend": "班加罗尔", "weapons": weapons or []}

    def play(conn, log, h, lobby_after=False, elim=None):
        post = PostMatch(conn, log=log.append)
        post.player_name = "Me"
        post.on_match_start({"mode": "ranked", "map": "风暴点", "raw_map": "风暴点"}, h["started"] - timedelta(minutes=2))
        if elim is not None:
            post.on_eliminated(elim, 0.99, h["ended"])
        post.on_hud_final(h)
        post.finish(returned_to_lobby=lobby_after)
        return conn.execute("SELECT MAX(match_id) FROM matches").fetchone()[0]

    def game(conn, minutes, rp, source, mates=2, **extra):
        m = storage.insert_match(conn, {"ended_at": stamp(minutes), "rp_delta": rp, "rp_source": source,
                                        "mode": "ranked", "player_name": "Me", **extra})
        storage.save_teammates(conn, m, [{"slot": f"hud{i + 1}", "name": f"M{i}"} for i in range(mates)])
        return m

    out = {}
    # #88 编号 42：开局十几秒就退出（对局中只认出 1 名队友），右上角 -65、剩余 16 队；一秒后回大厅，总分没变
    conn, log = storage.connect(":memory:"), []
    lobby(conn, 0, "钻石", "IV", 228, log)
    q = play(conn, log, hud(3, 3.2, "lobby", -65, ["A"]), lobby_after=True)
    lobby(conn, 3.3, "钻石", "IV", 228, log)
    row = storage.get_match(conn, q)
    rows = [(c["delta"]) for c in calibration.adjustments(storage.lobby_readings(conn), storage.all_matches(conn))]
    out[f"自己开局就退出：右上角的 -65 不用，下一秒的大厅补成 0；名次不记退出时的剩余小队数；没有校准行"
        f"（{pick(row, 'rp_delta', 'rp_source', 'placement')}，校准行 {rows}）"] = \
        pick(row, "rp_delta", "rp_source", "placement") == (0, "大厅校准", None) and rows == []
    out[f"  这局记下了，但标\"开局就退出\"、不算进场次和平均数（{row['review_note']}）"] = \
        QUIT_EARLY_NOTE in (row["review_note"] or "") and not in_stats(row) and not row["needs_review"]
    numbers = panel_charts.group_numbers(storage.all_matches(conn))
    out[f"  总览页的统计局数不算它（{numbers['games']}）"] = numbers["games"] == 0
    out["  日志写为什么不用右上角的 RP"] = any("自己中途回了大厅：右上角的 RP -65 不是最终的" in line for line in log)

    # #88 编号 45：退出前后的大厅之间还有两局经验值页读到的（+162、-17），总分 +145
    conn, log = storage.connect(":memory:"), []
    lobby(conn, 0, "钻石", "IV", 228, log)
    game(conn, 10, 162, SOURCE_XP)
    game(conn, 20, -17, SOURCE_XP)
    q = play(conn, log, hud(22, 22.3, "lobby", -65, ["A"], squads=20), lobby_after=True)
    lobby(conn, 22.4, "钻石", "IV", 373, log)
    out[f"  前后大厅之间还有两局：照样补成 0（{pick(storage.get_match(conn, q), 'rp_delta', 'rp_source')}）"] = \
        pick(storage.get_match(conn, q), "rp_delta", "rp_source") == (0, "大厅校准")

    # 中途退出、打出过数据（有击杀、伤害）：RP 照样等大厅，但算一局
    conn, log = storage.connect(":memory:"), []
    q = play(conn, log, hud(0, 6, "lobby", -20, ["A", "B"], kills=2, damage=300), lobby_after=True)
    row = storage.get_match(conn, q)
    out[f"中途退出、打出过数据：RP 不用右上角的，照样算一局（{pick(row, 'rp_delta', 'kills', 'damage')}）"] = \
        pick(row, "rp_delta", "kills", "damage") == (None, 2, 300) and LEFT_EARLY_NOTE in row["review_note"] and in_stats(row)

    # #31 编号 1–3：缺一人打完、小队被淘汰（右上角 -43），下一局先成盒（成盒时 +63）、经验值页没读全，再下一局 -14；
    # 大厅 +49。以前把 -43 当真、把下一局补成 +106；现在两局都空着，校准行 +63
    conn, log = storage.connect(":memory:"), []
    lobby(conn, 0, "白金", "IV", 294, log)
    m1 = play(conn, log, hud(3, 5, "squad_out", -43, ["A"], squads=14, damage=135), elim=14)
    m2 = play(conn, log, hud(10, 30, "squad_out", 63, ["B", "C"], squads=4, own_dead=True))
    m3 = play(conn, log, hud(35, 45, "squad_out", -14, ["D", "E"], squads=7))
    lobby(conn, 46, "白金", "IV", 343, log)
    got = [pick(storage.get_match(conn, m), "rp_delta", "rp_source") for m in (m1, m2, m3)]
    rows = [c["delta"] for c in calibration.adjustments(storage.lobby_readings(conn), storage.all_matches(conn))]
    note1 = storage.get_match(conn, m1)["review_note"] or ""
    out[f"队伍不满、小队被淘汰、右上角负分：不用右上角的；旁边那局不再被补成 +106，两局都空着、校准行 +63"
        f"（{got}，校准行 {rows}）"] = got == [(None, None), (None, None), (-14, "对局中")] and rows == [63]
    out["  这局写明\"队伍不满\"，名次照样用淘汰画面的，算一局"] = \
        SHORT_SQUAD_NOTE in note1 and storage.get_match(conn, m1)["placement"] == 14 \
        and in_stats(storage.get_match(conn, m1))

    # 规则：经验值页 +0 照用；队伍不满但右上角是正分照用；满编的负分照用
    def settled(readings, mates):
        m = storage.insert_match(conn, {"ended_at": stamp(100), "mode": "ranked", "player_name": "Me"})
        storage.save_teammates(conn, m, [{"slot": f"hud{i + 1}", "name": f"M{i}"} for i in range(mates)])
        for source, values in readings.items():
            storage.save_readings(conn, m, source, values, stamp(100))
        settle(conn, m, log.append)
        return storage.get_match(conn, m)

    hud_short = {"rp_delta": -32, "end_screen": "squad_out", "kills": 0, "assists": 0, "damage": 40}
    row = settled({SOURCE_XP: {"rp_delta": 0, "placement": 16}, SOURCE_HUD: hud_short}, 1)
    out[f"队伍不满、经验值页 +0：用经验值页的，不写\"队伍不满\"（{pick(row, 'rp_delta', 'rp_source')}）"] = \
        pick(row, "rp_delta", "rp_source") == (0, "经验值页") and SHORT_SQUAD_NOTE not in (row["review_note"] or "")
    row = settled({SOURCE_HUD: {**hud_short, "rp_delta": 7}}, 1)
    out[f"队伍不满、右上角正分：照用（游戏只免扣、不收走赚的分）（{pick(row, 'rp_delta', 'rp_source')}）"] = \
        pick(row, "rp_delta", "rp_source") == (7, "对局中")
    row = settled({SOURCE_HUD: {**hud_short, "rp_delta": -43}}, 2)
    out[f"满编、右上角负分：照用（{pick(row, 'rp_delta', 'rp_source')}）"] = pick(row, "rp_delta", "rp_source") == (-43, "对局中")

    # 以前记错的局：开 Evo 时照新规矩重算（#88 编号 26：+121 经验值页 + 退出 -48，大厅 +121；
    # #31 编号 1、2：-43 和按它补的 +106）。用户改过 RP 的不动，改过别的项的只清掉 RP
    conn = storage.connect(":memory:")

    def old_lobby(minutes, tier, division, progress):
        storage.save_lobby(conn, {"read_at": stamp(minutes), "player_name": "Me", "rank_tier": tier,
                                  "rank_division": division, "rank_progress": progress,
                                  "score": score(tier, division, progress)})

    def old_hud(m, **values):
        storage.save_readings(conn, m, SOURCE_HUD, values, storage.get_match(conn, m)["ended_at"])

    old_lobby(0, "白金", "II", 375)
    game(conn, 10, 121, SOURCE_XP)
    o26 = game(conn, 12, -48, "对局中", mates=1, placement=16)
    old_hud(o26, rp_delta=-48, placement=16, end_screen="lobby", kills=0, assists=0, damage=0)
    old_lobby(12.1, "白金", "II", 496)
    o1 = game(conn, 20, -43, "对局中", mates=1, placement=14)
    old_hud(o1, rp_delta=-43, placement=14, end_screen="squad_out", kills=0, assists=0, damage=135)
    o2 = game(conn, 30, 106, "大厅校准")
    storage.save_readings(conn, o2, "大厅校准", {"rp_delta": 106}, stamp(46))
    o3 = game(conn, 45, -14, "对局中")
    old_lobby(46, "白金", "II", 545)
    o4 = game(conn, 50, -65, "对局中", mates=1, edited="rp_delta")
    old_hud(o4, rp_delta=-65, end_screen="lobby", kills=0, assists=0, damage=0)
    o5 = game(conn, 55, -65, "对局中", mates=1, edited="map")
    old_hud(o5, rp_delta=-65, end_screen="lobby", kills=0, assists=0, damage=0)
    fixed = calibration.fix_rps(conn)
    got = {k: pick(storage.get_match(conn, m), "rp_delta", "rp_source")
           for k, m in (("26", o26), ("1", o1), ("2", o2), ("3", o3), ("改过RP", o4), ("改过地图", o5))}
    want = {"26": (0, "大厅校准"), "1": (None, None), "2": (None, None), "3": (-14, "对局中"),
            "改过RP": (-65, "对局中"), "改过地图": (None, None)}
    out[f"以前记错的局：开 Evo 时照新规矩重算；按它凑出来的 +106 也清掉；用户改过 RP 的不动（{got}）"] = got == want
    out[f"  退出的那局名次清掉、标\"开局就退出\"（{pick(storage.get_match(conn, o26), 'placement')}）"] = \
        storage.get_match(conn, o26)["placement"] is None and not in_stats(storage.get_match(conn, o26))
    out[f"  日志每改一局一行（{len(fixed)} 行）"] = len(fixed) >= 4 and any("清掉重补" in line for line in fixed)
    out["  再跑一次什么都不改"] = calibration.fix_rps(conn) == []

    # 掉线重连（#88 12-01 19:55）：游戏关了时还活着（停止记录），2 分钟后重连回同一局，队友还是那两个 → 合成一局
    def reconnect(between_lobby=False, mates2=("A", "B")):
        conn, log = storage.connect(":memory:"), []
        first = play(conn, log, hud(0, 4.5, "stop", -43, ["A", "B"], squads=14, weapons=[("r301", 0.0, 30.0)]))
        if between_lobby:
            storage.save_lobby(conn, {"read_at": stamp(5.5), "player_name": "Me", "rank_tier": "白金", "rank_division": "I",
                                      "rank_progress": 298, "score": score("白金", "I", 298)})
        second = play(conn, log, hud(6.5, 10, "eliminated", -38, list(mates2), squads=10,
                                     weapons=[("car_smg", 0.0, 20.0)]), elim=10)
        return conn, log, first, second

    conn, log, first, second = reconnect()
    left = [r["match_id"] for r in storage.all_matches(conn)]
    holds = [(w["weapon"], w["start_s"]) for w in storage.weapon_holds_of(conn, second)]
    out[f"掉线重连：前半局合进重连后的这一局（剩下 {left}），武器时长并进来、排在前面（{holds}）"] = \
        left == [second] and holds[0] == ("r301", 0.0) and holds[1][0] == "car_smg" and holds[1][1] > 30
    out["  日志写合并了"] = any("掉线（游戏关了）以前的半局" in line for line in log)
    conn, log, first, second = reconnect(between_lobby=True)
    out["  中间回过大厅：是新的一局，不合"] = len(storage.all_matches(conn)) == 2
    conn, log, first, second = reconnect(mates2=("X", "Y"))
    out["  队友不一样：不合"] = len(storage.all_matches(conn)) == 2
    return out


def misread_rank_checks():
    """经验值页读错段数、在大厅里打开上一局的经验值页（2026-12-02 用户同意，反馈版 #37 日志 SYWKJG）。
    数字照 SYWKJG 那一晚编的：白银 IV 从 3000 起、III 从 3500 起，"▶ 白银 Ⅱ"读成"ⅡI"，白银 III 的局全记成了白银 IV。"""
    from post_match import SOURCE_RANK_CHECK
    from ranks import score
    t = datetime(2026, 12, 1, 19, 0)

    def at(minutes):
        return t + timedelta(minutes=minutes)

    def lobby(conn, minutes, tier, division, progress, log=None):
        reading = {"read_at": f"{at(minutes):%Y-%m-%d %H:%M:%S}", "player_name": "Me", "rank_tier": tier,
                   "rank_division": division, "rank_progress": progress, "score": score(tier, division, progress)}
        storage.save_lobby(conn, reading)
        if log is not None:
            calibration.calibrate(conn, reading, log.append)

    def xp(rp, placement, division, progress, kills=0, assists=0, misread=False):
        """经验值页的读数。division：Evo 由"下一段位"推出来的当前段；misread：下一段位的"Ⅱ"读成了"ⅡI"（推成了 IV）。"""
        shown = "ⅡI" if misread else {"IV": "Ⅲ", "III": "Ⅱ", "II": "I", None: ""}[division]
        return {"rp_delta": rp, "rp_shown": rp, "placement": placement, "kills": kills, "assists": assists,
                "rank_tier": "白银" if division else None, "rank_division": division, "rank_progress": progress,
                "raw": {"next_rank": f"43 RP ▶ 白银{shown}", "progress": f"{progress}RP"}}

    def play(pm, minutes, placement, reading, problems=(), kda=(0, 0, 0)):
        """打一局：总结页存下（记录程序里 SummaryWatcher 做的），再读到经验值页，下一局开局时收尾。"""
        mid = storage.insert_match(pm.conn, {"ended_at": f"{at(minutes):%Y-%m-%d %H:%M:%S}", "mode": "ranked",
                                             "player_name": "Me", "placement": placement, "kills": kda[0],
                                             "assists": kda[1], "knockdowns": kda[2]})
        pm.on_summary_saved(mid, {"placement": placement, "kda": kda}, at(minutes))
        if reading is not None:
            pm.on_xp(reading, list(problems), "xp.png", at(minutes) + timedelta(seconds=5))
        pm.finish()
        return mid

    def rank(conn, mid):
        return pick(storage.get_match(conn, mid), "rank_division", "rank_progress")

    out = {}
    # A. 一晚上：先回过大厅（白银 IV 280），之后白银 III 的局经验值页都读成 IV
    conn, logs = storage.connect(":memory:"), []
    pm = PostMatch(conn, log=logs.append)
    pm.player_name = "Me"
    lobby(conn, 0, "白银", "IV", 280)  # 3280
    ids = [play(pm, 10, 4, xp(45, 4, "IV", 325)), play(pm, 25, 7, xp(28, 7, "IV", 353)),
           play(pm, 40, 8, xp(35, 8, "IV", 388)), play(pm, 55, 5, xp(73, 5, "IV", 461))]
    m5 = play(pm, 70, 6, xp(83, 6, "IV", 44, misread=True))  # 3544 = 白银 III 44，读成了 IV 44
    m6 = play(pm, 85, 4, xp(131, 4, "IV", 175, misread=True))  # 3675
    m7 = play(pm, 95, 17, xp(None, 17, None, None), problems=["RP：明细没读全（可能动画还没播完）"])  # 实际 -20
    m8 = play(pm, 115, 1, xp(250, 1, "IV", 405, misread=True))  # 3905，中间缺一局 RP：记录程序推不了，等回大厅
    live = [rank(conn, m) for m in (*ids, m5, m6, m8)]
    lobby(conn, 117, "白银", "III", 405, logs)  # 大厅读到的是对的
    m9 = play(pm, 130, 18, xp(-11, 18, "IV", 394, misread=True))  # 3894：前一个参照点是大厅
    m10 = play(pm, 150, 1, xp(287, 1, "II", 181))  # 4181 = 白银 II 181：读对了的，核对过
    fixed_live = [l for l in logs if "段数读错了" in l and "经验值页的段位读成了" in l]
    out[f"A. 记录程序：段数读错的（白银 IV 44 → III 44），按前一个参照点（大厅、核对过的上一局）加这局 RP 改过来，"
        f"日志写出下一段位读成了什么（{fixed_live[0].strip() if fixed_live else '没改'}）"] = (
        live[:6] == [("IV", 325), ("IV", 353), ("IV", 388), ("IV", 461), ("III", 44), ("III", 175)]
        and rank(conn, m9) == ("III", 394) and rank(conn, m10) == ("II", 181) and len(fixed_live) == 3
        and "下一段位读成'43 RP ▶ 白银ⅡI'" in fixed_live[0])
    out[f"A. 中间缺一局 RP 的那一局记录程序不改（{live[6]}）；回大厅时按前后推：照读到的缺的那局要 -520，"
        f"差一段是 -20，改成 III 405，缺的那局补上 RP -20、段位 III 155（{rank(conn, m8)}、"
        f"{pick(storage.get_match(conn, m7), 'rp_delta', 'rank_division', 'rank_progress')}）"] = (
        live[6] == ("IV", 405) and rank(conn, m8) == ("III", 405)
        and pick(storage.get_match(conn, m7), "rp_delta", "rank_division", "rank_progress") == (-20, "III", 155))
    checked = {r[0] for r in conn.execute("SELECT match_id FROM readings WHERE source = ?", (SOURCE_RANK_CHECK,))}
    out[f"A. 核对过的局都记了\"段位核对\"（{sorted(checked)}）"] = checked == {*ids, m5, m6, m8, m9, m10}
    again = calibration.fix_misread_ranks(conn)
    out[f"A. 再核对一遍什么都不改（{again}）"] = again == []

    # B. 上一局没核对过（这次记录还没回过大厅）：读对了的下一局不能照它改错
    conn, logs = storage.connect(":memory:"), []
    pm = PostMatch(conn, log=logs.append)
    pm.player_name = "Me"
    a = play(pm, 10, 9, xp(20, 9, "IV", 461, misread=True))  # 实际白银 III 461（3961），读成了 IV 461，没有参照点
    b = play(pm, 30, 8, xp(83, 8, "II", 44))  # 4044 = 白银 II 44，读对了
    out[f"B. 上一局没核对过：不拿它当参照点，读对了的照读到的记（{rank(conn, a)}、{rank(conn, b)}）"] = (
        rank(conn, a) == ("IV", 461) and rank(conn, b) == ("II", 44) and not any("段数读错了" in l for l in logs))

    # C. 这次记录先打了两局才回大厅：回大厅时往前推，两局都改
    conn, logs = storage.connect(":memory:"), []
    pm = PostMatch(conn, log=logs.append)
    pm.player_name = "Me"
    c1 = play(pm, 10, 9, xp(10, 9, "IV", 100, misread=True))  # 3600 读成 IV 100
    c2 = play(pm, 30, 8, xp(50, 8, "IV", 150, misread=True))  # 3650 读成 IV 150
    lobby(conn, 32, "白银", "III", 150, logs)
    lines = [l.strip() for l in logs if "段数读错了" in l]
    out[f"C. 回大厅时往前推（大厅 → 一路减各局 RP），读错的两局都改成 III（{rank(conn, c1)}、{rank(conn, c2)}；{lines}）"] = (
        rank(conn, c1) == ("III", 100) and rank(conn, c2) == ("III", 150) and len(lines) == 2)

    # D. 中间缺一局 RP、照读到的和差一段都说得通：分不清，不改
    conn, logs = storage.connect(":memory:"), []
    pm = PostMatch(conn, log=logs.append)
    pm.player_name = "Me"
    lobby(conn, 0, "白银", "III", 100)  # 3600
    play(pm, 10, 12, xp(None, 12, None, None), problems=["RP：明细没读全（可能动画还没播完）"])
    d2 = play(pm, 30, 8, xp(50, 8, "III", 490))  # 读到 III 490（3990）：缺的那局 +340；换成 IV 490 是 -160，也说得通
    found = calibration.fix_misread_ranks(conn)
    out[f"D. 缺一局 RP、两种都说得通：分不清，不改（{rank(conn, d2)}，{found}）"] = rank(conn, d2) == ("III", 490) and not found

    # E. 关了游戏再开，在大厅里打开上一局的经验值页（反馈版 #37：同一局记成了两条）
    conn, logs = storage.connect(":memory:"), []
    pm = PostMatch(conn, log=logs.append)
    pm.player_name = "Me"
    lobby(conn, 0, "白银", "II", 202)  # 4202
    last = play(pm, 20, 3, None, kda=(3, 8, 5))  # 没进经验值页就回了大厅：没有 RP
    reopen = xp(231, 3, "II", 433, kills=3, assists=8)

    def new_process(reading):
        p = PostMatch(conn, log=logs.append)  # 新的记录程序：不记得上一次用过的经验值页，玩家名也还没认出
        p.on_xp(reading, [], "xp.png", at(25))
        p.finish(returned_to_lobby=True)
        return p

    new_process(reopen)
    count = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    row = pick(storage.get_match(conn, last), "rp_delta", "rp_source", "rank_division", "rank_progress")
    attach = [l for l in logs if "在大厅里打开了上一局" in l]
    out[f"E. 重开游戏后在大厅里打开上一局的经验值页：补进那一局（RP、段位），不另记（{count} 局，{row}；"
        f"{attach[0].strip() if attach else '没补'}）"] = count == 1 and row == (231, "经验值页", "II", 433)
    new_process(reopen)
    count = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    out[f"E. 再开一次：认出是上一局的，不重复记（{count} 局）"] = (
        count == 1 and any(f"回到了上一局（编号 {last}）的经验值页" in l for l in logs))

    conn, logs = storage.connect(":memory:"), []
    pm = PostMatch(conn, log=logs.append)
    pm.player_name = "Me"
    edited = play(pm, 20, 3, None, kda=(3, 8, 5))
    storage.update_match(conn, edited, {"rp_delta": 230, "edited": "rp_delta"})  # 玩家在战绩页手动补的
    new_process(reopen)
    out[f"E. 玩家手动补过 RP：补进那一局，但 RP 不动（{pick(storage.get_match(conn, edited), 'rp_delta')}）"] = (
        conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 1
        and pick(storage.get_match(conn, edited), "rp_delta") == (230,))

    conn, logs = storage.connect(":memory:"), []
    pm = PostMatch(conn, log=logs.append)
    pm.player_name = "Me"
    play(pm, 20, 5, None, kda=(1, 0, 1))
    new_process(reopen)  # 名次对不上（第 5 和第 3）：不是那一局，照旧单独记一局
    out["E. 名次对不上：不是那一局，照旧单独记一局"] = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 2
    return out


def lobby_misread_checks():
    """大厅读错的段位（2026-10-22 用户本机连着两张把钻石 I 412 读成了大师 412，截图删了）：
    A. 段位那一栏有两行段位不一样时用徽章下面的罗马数字分（lobby.pick_tier）；B. 前后一样、夹在中间不一样的删掉
    （calibration.drop_misreads）。"""
    import numpy as np
    import lobby as lobby_module
    from lobby import pick_tier
    from ranks import score

    class Fake(LobbyReader):
        """段位那一栏、徽章读到什么由测试给（不用截图和识别引擎）。"""
        def __init__(self, panel, emblem):
            super().__init__(engine=None)
            self.panel, self.emblem = panel, emblem

        def _lines(self, frame, spec):
            if spec is self.cfg["panel"]:
                return [(text, 0.95) for text in self.panel]
            return [(self.emblem, 0.95)] if self.emblem else []

    def read(panel, emblem):
        with mock.patch.object(lobby_module, "read_name", lambda *a, **k: "Me"):
            r = Fake(panel, emblem).read(np.zeros((1080, 1920, 3), np.uint8))
        return r["tier"], r["division"], r["progress"], r["score"]

    out = {
        "A. 只有一行段位：照旧（钻石 I）": pick_tier([("钻石", "I")], "I") == ("钻石", "I")
        and pick_tier([("大师", None)], None) == ("大师", None) and pick_tier([], "I") is None,
        "A. 两行不一样、徽章有罗马数字：取分段的那一行（大师 / 钻石 I → 钻石 I）":
            pick_tier([("大师", None), ("钻石", "I")], "I") == ("钻石", "I"),
        "A. 两行都分段：取文字里的段和徽章对得上的（黄金 / 白银 I，徽章 I → 白银 I）；对不上的分不出，不记":
            pick_tier([("黄金", None), ("白银", "I")], "I") == ("白银", "I")
            and pick_tier([("黄金", None), ("白银", None)], "I") is None,
        "A. 两行不一样、徽章没读到：分不出，不记": pick_tier([("大师", None), ("钻石", "I")], None) is None,
        f"A. 读大厅：多了一行'大师…'，徽章是 I → 钻石 I 412（{read(['大师挑战', '钻石I', '412/1000排位点数'], 'I')}）":
            read(["大师挑战", "钻石I", "412/1000排位点数"], "I") == ("钻石", "I", 412, 15412),
        "A. 读大厅：多了一行'大师…'，徽章没读到 → 不记（没有总分）":
            read(["大师挑战", "钻石I", "412/1000排位点数"], None)[3] is None,
        "A. 读大厅：平常只有一行，照旧": read(["钻石I", "412/1000排位点数"], "I") == ("钻石", "I", 412, 15412),
    }

    # B：前后两次一样、中间没打排位，夹在中间不一样的删掉（回大厅时）
    conn, log = storage.connect(":memory:"), []

    def lobby(when, tier, division, progress=412):
        reading = {"read_at": when, "player_name": "Me", "rank_tier": tier, "rank_division": division,
                   "rank_progress": progress, "score": score(tier, division, progress)}
        storage.save_lobby(conn, reading)
        calibration.calibrate(conn, reading, log.append)

    lobby("2026-10-22 19:11:23", "钻石", "I")
    storage.insert_match(conn, {"ended_at": "2026-10-22 19:11:50", "mode": "pubs", "player_name": "Me"})  # 匹配局不算
    lobby("2026-10-22 19:12:12", "大师", None)
    lobby("2026-10-22 19:12:21", "钻石", "I")
    left = [r["score"] for r in storage.lobby_readings(conn)]
    rows = calibration.adjustments(storage.lobby_readings(conn), storage.all_matches(conn))
    out[f"B. 钻石 I 412 → 大师 412 → 钻石 I 412、中间只有匹配：删掉大师那次，没有校准行（{left}、{len(rows)} 行）"] = (
        left == [15412, 15412] and not rows and any("读错了，删掉" in line for line in log))
    # 中间打过排位：分数可能真的变过（比如 +50 又 -50），不删；三次都不一样的也不删
    other = storage.connect(":memory:")
    for when, progress in (("2026-11-05 20:00:00", 100), ("2026-11-05 20:30:00", 150), ("2026-11-05 21:00:00", 100),
                           ("2026-11-05 22:00:00", 200), ("2026-11-05 22:10:00", 300)):
        storage.save_lobby(other, {"read_at": when, "player_name": "Me", "rank_tier": "黄金", "rank_division": "II",
                                   "rank_progress": progress, "score": 7000 + progress})
    storage.insert_match(other, {"ended_at": "2026-11-05 20:20:00", "mode": "ranked", "rp_delta": 50, "player_name": "Me"})
    storage.insert_match(other, {"ended_at": "2026-11-05 20:40:00", "mode": "ranked", "rp_delta": -50, "player_name": "Me"})
    out["B. 中间打过排位的、三次都不一样的：不删"] = (calibration.drop_misreads(other) == []
                                              and len(storage.lobby_readings(other)) == 5)
    # 交替误读 已删记录不再充当下一组 before 锚点 防止把合法读数级联删掉
    alt = storage.connect(":memory:")
    for when, val in (("2026-11-06 20:00:00", 1000), ("2026-11-06 20:01:00", 999),
                      ("2026-11-06 20:02:00", 1000), ("2026-11-06 20:03:00", 999)):
        storage.save_lobby(alt, {"read_at": when, "player_name": "Me", "rank_tier": "黄金", "rank_division": "II",
                                 "rank_progress": val, "score": val})
    alt_dropped = calibration.drop_misreads(alt)
    alt_left = [r["score"] for r in storage.lobby_readings(alt)]
    out[f"B. 交替误读 1000 → 999 → 1000 → 999：只删第 2 条 999，保留合法第 3 条 1000（{alt_left}）"] = (
        len(alt_dropped) == 1 and alt_left == [1000, 1000, 999])
    # 常规单次夹心与连续交替误读全部清理 相邻两条不同误读维持不删
    single = storage.connect(":memory:")
    for when, val in (("2026-11-07 19:00:00", 1000), ("2026-11-07 19:01:00", 999), ("2026-11-07 19:02:00", 1000)):
        storage.save_lobby(single, {"read_at": when, "player_name": "Me", "rank_tier": "黄金", "rank_division": "II",
                                    "rank_progress": val, "score": val})
    single_dropped = calibration.drop_misreads(single)
    single_left = [r["score"] for r in storage.lobby_readings(single)]
    wave = storage.connect(":memory:")
    for when, val in (("2026-11-07 20:00:00", 1000), ("2026-11-07 20:01:00", 999),
                      ("2026-11-07 20:02:00", 1000), ("2026-11-07 20:03:00", 999),
                      ("2026-11-07 20:04:00", 1000)):
        storage.save_lobby(wave, {"read_at": when, "player_name": "Me", "rank_tier": "黄金", "rank_division": "II",
                                  "rank_progress": val, "score": val})
    wave_dropped = calibration.drop_misreads(wave)
    wave_left = [r["score"] for r in storage.lobby_readings(wave)]
    pair = storage.connect(":memory:")
    for when, val in (("2026-11-08 20:00:00", 1000), ("2026-11-08 20:01:00", 999),
                      ("2026-11-08 20:02:00", 998), ("2026-11-08 20:03:00", 1000)):
        storage.save_lobby(pair, {"read_at": when, "player_name": "Me", "rank_tier": "黄金", "rank_division": "II",
                                  "rank_progress": val, "score": val})
    out[f"B. 常规夹心与连续交替误读全部删掉，相邻不同误读不删（{single_left} / {wave_left}）"] = (
        len(single_dropped) == 1 and single_left == [1000, 1000]
        and len(wave_dropped) == 2 and wave_left == [1000, 1000, 1000]
        and calibration.drop_misreads(pair) == []
        and [r["score"] for r in storage.lobby_readings(pair)] == [1000, 999, 998, 1000])
    return out


def calibration_panel_checks():
    """战绩页的校准行（2026-11-11）：放在那次回大厅之前结束的那一局上面；只看匹配、只看待确认时不显示；
    打开面板时取消以前大厅校准标的待确认；翻页时每行只出现在一页上。"""
    import panel_app
    import panel_matches
    path = fake_game._TEMP / "panel_calibration.db"
    path.unlink(missing_ok=True)
    conn = storage.connect(path)
    from ranks import score

    def lobby(when, progress):
        storage.save_lobby(conn, {"read_at": when, "player_name": "Me", "rank_tier": "黄金", "rank_division": "III",
                                  "rank_progress": progress, "score": score("黄金", "III", progress)})

    def game(when, rp, **extra):
        return storage.insert_match(conn, {"ended_at": when, "rp_delta": rp, "mode": "ranked", "player_name": "Me",
                                           "placement": 10, **extra})

    lobby("2026-11-10 21:00:00", 296)
    m1 = game("2026-11-10 21:10:00", -38)
    m2 = game("2026-11-10 21:20:00", 10, needs_review=1,
              review_note="大厅校准：前后两次大厅总分相差 -10，中间 2 局（编号 1、2）RP 加起来 -28，对不上，请核对")
    lobby("2026-11-10 21:30:00", 286)  # 黄金 III 296 → 286（-10），两局合计 -28：校准 +18
    m3 = game("2026-11-10 21:40:00", 5)
    conn.close()
    panel_app.app.config.update(DB=path, TESTING=True)
    client = panel_app.app.test_client()
    page = client.get("/matches?range=all").get_data(as_text=True)
    pubs = client.get("/matches?range=all&mode=pubs").get_data(as_text=True)
    review = client.get("/matches?range=all&review=1").get_data(as_text=True)
    conn = storage.connect(path)
    cleared = pick(storage.get_match(conn, m2), "needs_review", "review_note")
    conn.close()
    at = page.find("校准分数")
    # 翻页：两页各 1 局，校准行（21:30）在 21:20 那局上面，第 1 页最后一局是 21:40（比它晚）：只在第 2 页
    rows = [{"id": 3}, {"id": 2}, {"id": 1}]
    raw = [{"ended_at": "2026-11-10 21:40:00"}, {"ended_at": "2026-11-10 21:20:00"}, {"ended_at": "2026-11-10 21:10:00"}]
    cal = [{"read_at": "2026-11-10 21:30:00", "kind": "calibration"}, {"read_at": "2026-11-10 20:00:00", "kind": "calibration"}]
    merge = panel_matches.merge_calibration
    pages = [[r.get("id") or r["read_at"][-8:-3] for r in merge(rows[i:i + 1], raw[i:i + 1], cal, above, i == 2)]
             for i, above in ((0, None), (1, "2026-11-10 21:40:00"), (2, "2026-11-10 21:20:00"))]
    return {
        "校准行：写校准分数和差多少（+18），放在 21:20 那局和 21:40 那局中间":
            page.find(f'id="m{m3}"') < at < page.find(f'id="m{m2}"') < page.find(f'id="m{m1}"') and ">+18<" in page,
        "校准行：只看匹配、只看待确认时不显示": "校准分数" not in pubs and "校准分数" not in review,
        f"打开面板：以前大厅校准标的待确认取消了（{cleared}）": cleared == (0, None),
        f"校准行翻页：每行只在一页上，比所有局都早的在最后一页最后（{pages}）": pages == [[3], ["21:30", 2], [1, "20:00"]],
    }


def hud_mode_checks():
    """检验圆标和显式 RP 证据，原有 RP 读数仍允许裸数字。"""
    reader = Hud(None)
    frame = fake_game.BLACK[:1080, :1920].copy()
    snip = reader.top_snip(frame)
    checks = {"空白 HUD 没有模式圆标": reader.mode_badge(frame) is None}
    for mode, spec in reader.cfg["mode_badges"].items():
        x, y, w, h = spec["template_box"]
        template = CONFIG_DIR / "templates" / "hud" / f"{mode}_badge.png"
        frame[y:y + h, x:x + w] = load(template)
        checks[f"HUD 圆标只认成 {mode}"] = reader.mode_badge(frame) == mode
        frame.fill(0)
    rp_cases = [("-38 RP", .99, -38, True), ("+21排位点数", .99, 21, True), ("+21排位點數", .99, 21, True),
                ("38", .99, 38, False), ("-38 RP", .5, None, False)]
    for text, confidence, want, ranked in rp_cases:
        with mock.patch.object(reader, "_texts", side_effect=[[], [(text, confidence)]]):
            values, scores, _ = reader.read_top(snip)
        checks[f"HUD RP 原文 {text!r}（置信度 {confidence}）的读数和模式证据"] = (
            values["rp_delta"] == want and (scores.get("ranked_rp") is not None) == ranked
        )

    conn = storage.connect(":memory:")
    try:
        now = datetime(2026, 11, 26, 12, 0)
        log = []
        post = PostMatch(conn, log=log.append)
        cases = [
            ("pubs", {"pubs"}, {}, "pubs", "匹配圆标与本局模式一致"),
            ("ranked", {"ranked"}, {}, "ranked", "排位 RP与本局模式一致"),
            (None, {"pubs"}, {}, None, "开局和结算未确认模式"),
            ("wildcard", {"pubs"}, {}, "wildcard", "本局记录为外卡"),
            ("ranked", {"pubs", "ranked"}, {}, "ranked", "同时出现匹配、排位证据"),
            (None, {"ranked"}, {"rp_delta": -38}, "ranked", "战绩排位由 HUD RP 推断"),
        ]
        for mode, evidence, values, saved_mode, expected in cases:
            post.match_id = storage.insert_match(conn, {"mode": mode, "ended_at": str(now)})
            match_id = post.match_id
            log.clear()
            post.on_hud_final({"started": now, "ended": now, "end": "summary", "own_dead": False,
                               "values": values, "mates": [], "modes": evidence})
            post.finish()
            mode_logs = [line for line in log if "模式核对" in line]
            checks[f"赛后模式核对记录「{expected}」，入库模式为 {saved_mode}"] = (
                len(mode_logs) == 1 and expected in mode_logs[0]
                and storage.get_match(conn, match_id)["mode"] == saved_mode
            )
        log.clear()
        post.on_hud_final({"started": now, "ended": now, "end": "eliminated", "own_dead": False,
                           "saw_start": False, "values": {"kills": 3, "rp_delta": -38}, "mates": [],
                           "modes": {"ranked"}})
        post.finish()
        checks["只有 HUD 数据时先保存排位战绩，再提示 RP 是同一来源"] = (
            conn.execute("SELECT mode FROM matches ORDER BY match_id DESC LIMIT 1").fetchone()["mode"] == "ranked"
            and any("战绩排位由 HUD RP 推断" in line for line in log)
        )
        log.clear()
        post.on_xp({"rp_delta": -38, "placement": 10, "kills": 1, "assists": 0,
                    "rank_tier": "黄金", "rank_division": "I", "rank_progress": 100}, [], Path("xp.png"), now)
        post.on_hud_final({"started": now, "ended": now, "end": "xp", "own_dead": False,
                           "saw_start": False, "values": {}, "mates": [], "modes": {"pubs"}})
        post.finish()
        checks["只有经验值页时先保存排位战绩，再与 HUD 匹配圆标核对"] = (
            any("匹配圆标，本局记录为排位" in line for line in log)
        )
    finally:
        conn.close()
    return checks


def spectator_ownership_checks():
    """头像误匹配时也排除观战；用真实观战参照图检查整段缓存和交接，不依赖私有截图。"""
    engine, legends, post = mock.Mock(), mock.Mock(), mock.Mock(player_name="self")
    legends.identify.return_value = "bloodhound"  # 强制被观战的头像也匹配，复现原来的错误路径
    legends.name.side_effect = lambda key: key
    hud = Hud(engine, legends=legends)
    playing = np.zeros((1080, 1920, 3), dtype=np.uint8)
    spectating = playing.copy()
    x, y, _, _ = hud.cfg["spectate"]["template_box"]
    h, w = hud.spectate_template.shape
    spectating[y:y + h, x:x + w] = cv2.cvtColor(hud.spectate_template, cv2.COLOR_GRAY2BGR)
    checks = {"真实观战标签模板在测试帧中命中": hud.spectating(spectating)}
    legends.identify.reset_mock()
    checks["观战标签优先于头像匹配（同传奇也不算自己的 HUD）"] = (
        hud.own_legend(spectating) is None and not legends.identify.called
    )
    checks["没有观战标签时照常认自己的传奇"] = hud.own_legend(playing) == "bloodhound"
    names = {"places": {"hud": {"roi": [0, 0, 1, 1]}}, "max_hud_reads": 1}
    weapons = mock.Mock(cfg={"gap_seconds": 1})
    now = datetime(2026, 12, 2, 12)

    for respawn in (False, True):
        post.reset_mock()
        watcher = InMatchWatcher(hud, post, lambda line: None, names, weapons=weapons)
        watcher.weapons = mock.Mock()
        watcher.weapons.result.return_value = []
        watcher.mate_votes = [{"bloodhound": 2}, {}]  # 队友与自己同传奇也不能绕过观战检查
        values = lambda snip: ({"squads_left": 10, "kills": {"before": 1, "after": 2, "spectator": 9}[snip],
                                "assists": 0, "participation": 0, "damage": 100, "rp_delta": -25},
                               {}, {"kills", "assists", "participation", "damage"})
        own_snips = iter(("before", "after"))
        with mock.patch.object(hud, "knocked", return_value=False), \
                mock.patch.object(hud, "mate_legend", return_value=None), \
                mock.patch.object(hud, "mode_badge", return_value=None), \
                mock.patch.object(hud, "top_snip", side_effect=lambda frame:
                                  "spectator" if frame is spectating else next(own_snips)) as snip, \
                mock.patch.object(hud, "changed", return_value=True), \
                mock.patch.object(hud, "read_top", side_effect=values):
            watcher.update("match_start", playing, now)
            watcher.update(None, playing, now + timedelta(seconds=1))
            # 多次观战不能冲掉最近 keep 块自己的数据，也不能被误判成复活。
            for seconds in range(2, 7):
                watcher.update(None, spectating, now + timedelta(seconds=seconds))
            checks[f"观战期间冻结自己的缓存和成盒时间（复活场景={respawn}）"] = (
                list(watcher.tops) == ["before"] and snip.call_count == 1
                and watcher.state == STATE_DEAD and watcher.dead_at == now + timedelta(seconds=2)
                and watcher.spectated == {"bloodhound": 5} and watcher.weapons.update.call_count == 1
            )
            if respawn:
                watcher.update(None, playing, now + timedelta(seconds=7))
                checks["观战结束且自己的 HUD 恢复后继续记录"] = (
                    watcher.state == STATE_ALIVE and watcher.dead_at is None
                    and not watcher.spectated and list(watcher.tops) == ["before", "after"]
                )
            watcher.update("lobby", playing, now + timedelta(seconds=8))
            final = post.on_hud_final.call_args.args[0]
            checks[f"交接时只采用自己的击杀和成盒状态（复活场景={respawn}）"] = (
                final["values"]["kills"] == (2 if respawn else 1) and final["own_dead"] is (not respawn)
            )

    # 观战中启动：不能凭被观战者的头像创建自己的对局。
    watcher = InMatchWatcher(hud, post, lambda line: None, names, weapons=weapons)
    watcher.weapons = mock.Mock()
    watcher.update(None, spectating, now)
    checks["观战中启动不创建自己的 HUD 记录"] = watcher.started is None and not watcher.tops
    checks["观战排除不用 OCR 引擎"] = not engine.called
    return checks


def next_match_checks():
    """打完一局没认出大厅和开局画面、直接看到下一局自己的界面：马上把上一局存下（2026-12-05 群友日志：第 6 名那局打完
    直接进了下一局，Evo 要等下一局也打完才存，中间电脑重启就丢了）。对局中的识别用假的，不用截图。"""
    engine, legends = mock.Mock(), mock.Mock()
    legends.identify.return_value = "wraith"
    legends.name.side_effect = lambda key: {"wraith": "恶灵"}.get(key, key)
    hud = Hud(engine, legends=legends)
    names = {"places": {"hud": {"roi": [0, 0, 1, 1]}}, "max_hud_reads": 1}
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    top = ({"squads_left": 6, "kills": 1, "assists": 0, "participation": 0, "damage": None, "rp_delta": 79}, {},
           {"kills", "assists", "participation"})
    t = datetime(2026, 12, 5, 13, 10)
    ended = t + timedelta(minutes=9)

    def play(gap_seconds):
        """开局 → 对局中 → 淘汰画面（第 6 名）→ 过 gap_seconds 秒又看到自己的界面。返回 (那时之前几局, 之后几局, conn, watcher, 日志)。"""
        conn, log = storage.connect(":memory:"), []
        post = PostMatch(conn, log=log.append)
        post.player_name = "Me"
        watcher = InMatchWatcher(hud, post, log.append, names, weapons=mock.Mock(cfg={"gap_seconds": 1}))
        watcher.weapons = mock.Mock()
        watcher.weapons.result.return_value = []

        def count():
            return conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]

        with mock.patch.object(hud, "knocked", return_value=False), \
                mock.patch.object(hud, "mate_legend", return_value=None), \
                mock.patch.object(hud, "mode_badge", return_value=None), \
                mock.patch.object(hud, "top_snip", return_value="top"), \
                mock.patch.object(hud, "changed", return_value=True), \
                mock.patch.object(hud, "read_top", return_value=top):
            post.on_match_start({"mode": "ranked", "map": "残月", "raw_map": "残月"}, t)  # 记录程序里是 ScreenWatcher 交的
            watcher.update("match_start", frame, t)
            for second in range(60, 66):
                watcher.update(None, frame, t + timedelta(seconds=second))
            post.on_eliminated(6, 0.99, ended)
            watcher.update("eliminated", frame, ended)
            before = count()
            watcher.update(None, frame, ended + timedelta(seconds=gap_seconds))
            after = count()
            if gap_seconds > 60:  # 下一局也打完（也没看到开局画面），再回大厅
                for second in range(1, 6):
                    watcher.update(None, frame, ended + timedelta(seconds=gap_seconds + second))
                post.on_eliminated(3, 0.99, ended + timedelta(minutes=20))
                watcher.update("eliminated", frame, ended + timedelta(minutes=20))
                watcher.update("lobby", frame, ended + timedelta(minutes=21))
                post.finish(returned_to_lobby=True)  # 记录程序里是 ScreenWatcher 进大厅时调的
        return before, after, conn, watcher, log

    out = {}
    before, after, conn, watcher, log = play(72)  # 日志里是 13:19:27 结束、13:20:41 看到下一局自己的界面
    def fields(match_id, *keys):
        row = storage.get_match(conn, match_id)
        return pick(row, *keys) if row else None

    saved = [line for line in log if "记下一局" in line]
    out[f"打完 72 秒后直接看到下一局自己的界面（没认出大厅、开局画面）：那一刻就存下上一局（之前 {before} 局，之后 {after} 局；"
        f"{saved[:1]}）"] = before == 0 and after == 1 and bool(saved)
    first = fields(1, "placement", "mode", "map", "legend")
    out[f"  存下的是上一局：第 6 名、排位、残月、恶灵（{first}）"] = first == (6, "ranked", "残月", "恶灵")
    rows = [fields(m, "placement", "map") for m in (1, 2)]
    out[f"  下一局照常记，打完回大厅一共两局，上一局没有重复记（{rows}，共 "
        f"{conn.execute('SELECT COUNT(*) FROM matches').fetchone()[0]} 局）"] = (
        rows == [(6, "残月"), (3, None)] and conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 2)

    before, after, conn, watcher, log = play(30)
    out[f"结算后 60 秒以内又看到自己的界面（拿冠军后还能跑几秒）：还是同一局，不存（之后 {after} 局）"] = (
        after == 0 and watcher.done)
    return out


def own_legend_checks():
    """真实 Hud.own_legend 全量 min_margin 防误判与 InMatchWatcher 同帧结果复用契约。"""
    out = {}
    import numpy as np

    import hud as hud_mod
    import legends as legends_mod

    detector = legends_mod.LegendDetector()
    if detector.missing or not detector.templates:
        out["⏭ 没有传奇参照图，跳过"] = True
        return out
    keys = sorted(detector.templates)
    key, other = keys[0], keys[1]
    cfg = detector.cfg
    base = cfg["base_resolution"]
    box = cfg["face_box"]

    def make_frame(gray):
        frame = np.full((base[1], base[0], 3), 40, np.uint8)
        x0, y0 = box[0], box[1]
        frame[y0:y0 + gray.shape[0], x0:x0 + gray.shape[1]] = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        return frame

    face_a = legends_mod.load_template(f"legends/{key}")
    face_b = legends_mod.load_template(f"legends/{other}")
    frame_a = make_frame(face_a)
    frame_b = make_frame(face_b)
    # 构造被 min_margin 拒判的歧义混叠图 校验锁传奇后仍走全量比对不误判假复活
    blended_gray = None
    for a in keys:
        ga = legends_mod.load_template(f"legends/{a}")
        for b in keys:
            if b <= a:
                continue
            gb = legends_mod.load_template(f"legends/{b}")
            if ga.shape != gb.shape:
                continue
            cand = np.clip(0.55 * ga + 0.45 * gb, 0, 255).astype(np.uint8)
            fr = make_frame(cand)
            ranked = detector.scores(fr)
            if (ranked and ranked[0][0] == a and ranked[0][1] >= cfg["min_similarity"]
                    and detector.decide(ranked) is None):
                key, other = a, b
                frame_a, frame_b, blended_gray = make_frame(ga), make_frame(gb), fr
                break
        if blended_gray is not None:
            break

    real_hud = hud_mod.Hud.__new__(hud_mod.Hud)
    real_hud.legends = detector
    real_hud.cfg = load_config("hud.json")
    real_hud.base = real_hud.cfg["base_resolution"]
    real_hud.field_rois = {}
    real_hud.spectating = lambda img, field_rois=None: False
    out[f"Hud.own_legend 位置参数与关键字 field_rois 兼容且能认出 {key}"] = (
        real_hud.own_legend(frame_a) == key
        and real_hud.own_legend(frame_a, {}) == key
        and real_hud.own_legend(frame_a, field_rois={}) == key)

    conn = storage.connect(":memory:")
    post = PostMatch(conn, log=lambda *_: None)
    post.player_name = "Me"
    watcher = InMatchWatcher(real_hud, post, lambda *_: None, load_config("player_name.json"),
                             weapons=mock.Mock(cfg={"gap_seconds": 1}))
    watcher.weapons = mock.Mock()
    watcher.weapons.result.return_value = []
    t0 = datetime(2026, 12, 8, 20, 0, 0)
    with mock.patch.object(real_hud, "knocked", return_value=False), \
            mock.patch.object(real_hud, "mate_legend", return_value=None), \
            mock.patch.object(real_hud, "mode_badge", return_value=None), \
            mock.patch.object(real_hud, "top_snip", return_value="top"), \
            mock.patch.object(real_hud, "changed", return_value=False), \
            mock.patch.object(real_hud, "read_top", return_value=({}, {}, set())):
        watcher.update("match_start", frame_a, t0)
        watcher.update(None, frame_a, t0 + timedelta(seconds=1))
        watcher.update(None, frame_a, t0 + timedelta(seconds=2))
        locked_ok = watcher.legend == key
        # 锁传奇且成盒后 歧义图块不得绕过 min_margin 触发假复活
        watcher.dead_at = t0 + timedelta(seconds=5)
        if blended_gray is not None:
            watcher.update(None, blended_gray, t0 + timedelta(seconds=6))
        ambiguous_state = (watcher.dead_at is not None, watcher.saw_game)
        # 局内直接换传奇首帧即可认出 无 60 帧盲区
        watcher.dead_at = None
        watcher.update(None, frame_b, t0 + timedelta(seconds=7))
        switch_instant = watcher.saw_game
        # (None, False) 代表同帧已查，省略才自行识别
        with mock.patch.object(real_hud, "player_view", wraps=real_hud.player_view) as spy_own, \
                mock.patch.object(real_hud, "spectating", wraps=real_hud.spectating) as spy_spec:
            watcher.update(None, frame_a, t0 + timedelta(seconds=8), player_view=(None, False))
            dedup_calls = spy_own.call_count
            watcher.update(None, frame_a, t0 + timedelta(seconds=9))
            direct_calls = spy_own.call_count
    conn.close()
    out[f"锁传奇后全量 min_margin 防假复活且局内换传奇即时生效（{ambiguous_state}, switch={switch_instant}）"] = (
        blended_gray is not None and locked_ok and ambiguous_state == (True, False) and switch_instant)
    out[f"同帧没认出头像不重复查 HUD 和观战，省略时各查一次（calls={(dedup_calls, direct_calls)}）"] = (
        (dedup_calls, direct_calls, spy_spec.call_count) == (0, 1, 1))
    return out


def fill_last_rank_mode_checks():
    """未知模式且无 RP 的局回大厅时不补排位段位 正常排位或有 RP 的未知模式局照常回填"""
    from ranks import score
    t = datetime(2026, 10, 18, 21, 0)

    def run_case(mode, rp_delta):
        conn = storage.connect(":memory:")
        log = []
        mid = storage.insert_match(conn, {
            "ended_at": f"{t:%Y-%m-%d %H:%M:%S}",
            "mode": mode,
            "rp_delta": rp_delta,
            "player_name": "Me",
        })
        reading = {
            "read_at": f"{t + timedelta(minutes=10):%Y-%m-%d %H:%M:%S}",
            "player_name": "Me",
            "rank_tier": "黄金",
            "rank_division": "IV",
            "rank_progress": 250,
            "score": score("黄金", "IV", 250),
        }
        storage.save_lobby(conn, reading)
        calibration.calibrate(conn, reading, log.append)
        rank = pick(storage.get_match(conn, mid), "rank_tier", "rank_division", "rank_progress")
        conn.close()
        return rank, any("没有段位：补上" in line for line in log)

    unknown_no_rp = run_case(None, None)
    ranked_no_rp = run_case("ranked", None)
    unknown_with_rp = run_case(None, 25)
    want = ("黄金", "IV", 250)
    return {
        f"大厅最近一局模式未知且无 RP 不补排位段位（{unknown_no_rp}）":
            unknown_no_rp == ((None, None, None), False),
        f"大厅最近一局明确排位或未知模式但有 RP 照常回填段位（{ranked_no_rp}, {unknown_with_rp}）":
            ranked_no_rp == (want, True) and unknown_with_rp == (want, True),
    }


def hud_outline_cache_checks():
    """热路径预计算静态模板轮廓与击杀行单次轮廓复用契约 不替身内部逻辑"""
    import hud as hud_mod

    hud = Hud(None)
    base_w, base_h = hud.base
    checks = {}

    def paste(frame, tpl, x, y):
        h, w = tpl.shape
        frame[y:y + h, x:x + w] = cv2.cvtColor(tpl, cv2.COLOR_GRAY2BGR)

    spectate_frame = np.zeros((base_h, base_w, 3), dtype=np.uint8)
    sx, sy, _, _ = hud.cfg["spectate"]["template_box"]
    paste(spectate_frame, hud.spectate_template, sx, sy)

    knock_frame = np.zeros((base_h, base_w, 3), dtype=np.uint8)
    bx, by, _, _ = hud.cfg["knock"]["band"]
    knock_dx = 120
    paste(knock_frame, hud.knock_template, bx + knock_dx, by + 10)
    assist_w = hud.knock_assist_template.shape[1]
    paste(knock_frame, hud.knock_assist_template, bx + knock_dx - assist_w - 8, by + 10)

    top_frame = np.zeros((base_h, base_w, 3), dtype=np.uint8)
    top = hud.cfg["top_right"]
    row = top["kp_row"]
    want_icons = {}
    for name in hud_mod.KP_ROW:
        ix, iy, _, _ = row["icons"][name]["template_box"]
        tpl = hud.kp_templates[name]
        paste(top_frame, tpl, ix, iy)
        want_icons[name] = (ix, ix + tpl.shape[1])
    dx, dy, _, _ = top["damage"]["template_box"]
    paste(top_frame, hud.icon_template, dx, dy)
    snip = hud.top_snip(top_frame)

    with mock.patch("hud.outline", wraps=hud_mod.outline) as spy:
        spec_hit = hud.spectating(spectate_frame)
        spec_calls = spy.call_count

        spy.reset_mock()
        knock_x = hud.knock(knock_frame)
        knock_calls = spy.call_count

        spy.reset_mock()
        assist_hit = hud.knock_assist(knock_frame, knock_x)
        assist_calls = spy.call_count

        spy.reset_mock()
        zero_hit = hud.knock_assist(knock_frame, 0)
        zero_calls = spy.call_count

        spy.reset_mock()
        cells = hud.kp_cells(snip)
        kp_calls = spy.call_count

        spy.reset_mock()
        icons = hud._kp_icons(snip, row)
        icons_calls = spy.call_count

        spy.reset_mock()
        hud.engine = lambda piece: mock.Mock(txts=("557",), scores=(0.99,))
        dmg_res = hud._damage(snip, top)
        dmg_calls = spy.call_count

    checks[f"HUD 热路径各方法单次调用仅触发 1 次 outline 且命中一致（calls={(spec_calls, knock_calls, assist_calls, kp_calls, icons_calls, dmg_calls)}）"] = (
        spec_hit is True and spec_calls == 1
        and knock_x == knock_dx and knock_calls == 1
        and assist_hit is True and assist_calls == 1
        and cells["kills"] is not None and cells["assists"] is not None and kp_calls == 1
        and icons == want_icons and icons_calls == 1
        and dmg_res == (557, 0.99, True) and dmg_calls == 1
    )
    checks[f"knock_assist 零宽切片返回 False 且不触发 outline（hit={zero_hit}, calls={zero_calls}）"] = (
        zero_hit is False and zero_calls == 0
    )
    return checks


def hud_language_outline_compat_checks():
    """语言切换刷新预计算轮廓且完整保留原始 uint8 灰度模板与 best_match 外部接口"""
    import hud as hud_mod

    hud = Hud(None)
    base_w, base_h = hud.base

    def is_uint8_or_none(tpl):
        return tpl is None or (isinstance(tpl, np.ndarray) and tpl.dtype == np.uint8 and tpl.ndim == 2)

    lang_ok = True
    for lang in ("en", "zh-CN"):
        hud.use_language(lang)
        gray_ok = all(is_uint8_or_none(t) for t in (
            hud.spectate_template, hud.knock_template, hud.knock_assist_template, hud.icon_template,
            *hud.kp_templates.values(),
        ))
        frame = np.zeros((base_h, base_w, 3), dtype=np.uint8)
        sx, sy, _, _ = hud.cfg["spectate"]["template_box"]
        h, w = hud.spectate_template.shape
        frame[sy:sy + h, sx:sx + w] = cv2.cvtColor(hud.spectate_template, cv2.COLOR_GRAY2BGR)
        with mock.patch("hud.outline", wraps=hud_mod.outline) as spy:
            hit = hud.spectating(frame)
            calls = spy.call_count
        if not (gray_ok and hit is True and calls == 1):
            lang_ok = False

    top = hud.cfg["top_right"]
    cell = top["damage"]["cell"]
    dx, dy, _, _ = top["damage"]["template_box"]
    frame = np.zeros((base_h, base_w, 3), dtype=np.uint8)
    h, w = hud.icon_template.shape
    frame[dy:dy + h, dx:dx + w] = cv2.cvtColor(hud.icon_template, cv2.COLOR_GRAY2BGR)
    damage_gray = hud.top_snip(frame).region(cell).gray(cell)
    score, mx, my = hud_mod.best_match(damage_gray, hud.icon_template)
    ext_ok = score >= top["damage"]["min_similarity"] and (mx, my) == (dx - cell[0], dy - cell[1])

    return {
        "语言切换刷新轮廓并保持 uint8 灰度模板与 spectating 单次 outline 命中": lang_ok,
        f"外部调用 best_match(region, hud.icon_template) 兼容正常返回（score={score:.3f}, pos={(mx, my)}）": ext_ok,
    }


def deleted_match_guard_checks():
    """删局空值保护契约 存局删除后交接 HUD 及调用 settle 不抛异常 不复活且不写孤儿表"""
    conn, log = storage.connect(":memory:"), []
    post = PostMatch(conn, log=log.append)
    t0 = datetime(2026, 12, 10, 20, 0, 0)
    mid = storage.insert_match(conn, {
        "ended_at": f"{t0:%Y-%m-%d %H:%M:%S}", "mode": "ranked",
        "placement": 5, "kills": 2, "assists": 1, "damage": 450,
    })
    storage.save_readings(conn, mid, SOURCE_SUMMARY,
                          {"placement": 5, "kills": 2, "assists": 1, "damage": 450},
                          f"{t0:%Y-%m-%d %H:%M:%S}")
    post.on_eliminated(5, 0.99, t0 - timedelta(seconds=10))
    post.on_xp({"rp_delta": 20, "placement": 5, "kills": 2, "assists": 1,
                "rank_tier": "黄金", "rank_division": "II", "rank_progress": 200},
               ["数字未停"], Path("xp_incomplete.png"), t0 - timedelta(seconds=3))
    post.on_summary_saved(mid, {"placement": 5, "kda": (2, 1, 0), "damage": 450}, t0)
    storage.delete_match(conn, mid)

    hud = {
        "started": t0 - timedelta(minutes=10),
        "ended": t0 - timedelta(seconds=5),
        "end": "eliminated",
        "saw_start": True,
        "own_dead": False,
        "values": {"squads_left": 5, "kills": 2, "assists": 1, "participation": 1, "damage": 450, "rp_delta": 20},
        "mates": [{"slot": "hud1", "name": "MateAlpha", "legend": "恶灵"}],
        "modes": {"ranked"},
        "legend": "罗芭",
        "weapons": [("r301", 0.0, 45.0)],
    }
    hud_err = settle_err = later_err = None
    try:
        post.on_hud_final(hud)
        post.finish()
    except Exception as e:
        hud_err = repr(e)
    try:
        post.on_summary_later(mid, t0 + timedelta(seconds=2),
                              [{"slot": "left", "name": "MateSummary", "legend": None}], None, True)
    except Exception as e:
        later_err = repr(e)
    try:
        settle(conn, mid, log=log.append)
    except Exception as e:
        settle_err = repr(e)

    matches_cnt = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    orphan_readings = conn.execute("SELECT COUNT(*) FROM readings WHERE match_id = ?", (mid,)).fetchone()[0]
    orphan_mates = conn.execute("SELECT COUNT(*) FROM teammates WHERE match_id = ?", (mid,)).fetchone()[0]
    orphan_weapons = conn.execute("SELECT COUNT(*) FROM weapon_holds WHERE match_id = ?", (mid,)).fetchone()[0]
    conn.close()
    state = (hud_err, later_err, settle_err, matches_cnt, orphan_readings, orphan_mates, orphan_weapons,
             post.match_id is None, post.hud is None)
    return {
        f"删局保护：删局后 on_hud_final、finish、on_summary_later、settle 零异常且无复活/孤儿记录（{state}）":
            state == (None, None, None, 0, 0, 0, 0, True, True),
    }


def stale_hud_handover_checks():
    """双向过期 HUD 窗口校验与 InMatchWatcher 及时交接契约"""
    out = {}

    # 场景 a1 存新局后 25 分钟前旧局 HUD 被拒并 新局零污染且 post.hud 为 None
    conn_a, log_a = storage.connect(":memory:"), []
    post_a = PostMatch(conn_a, log=log_a.append)
    t_new = datetime(2026, 12, 10, 21, 0, 0)
    new_mid = storage.insert_match(conn_a, {
        "ended_at": f"{t_new:%Y-%m-%d %H:%M:%S}", "mode": "ranked",
        "placement": 4, "kills": 3, "assists": 2, "damage": 800, "legend": "班加罗尔",
    })
    storage.save_readings(conn_a, new_mid, SOURCE_SUMMARY,
                          {"placement": 4, "kills": 3, "assists": 2, "damage": 800},
                          f"{t_new:%Y-%m-%d %H:%M:%S}")
    storage.save_teammates(conn_a, new_mid, [{"slot": "left", "name": "NewMate", "legend": None}])
    post_a.on_summary_saved(new_mid, {"placement": 4, "kda": (3, 2, 0), "damage": 800}, t_new)
    t_old_end = t_new - timedelta(minutes=25)
    stale_hud = {
        "started": t_old_end - timedelta(minutes=10),
        "ended": t_old_end,
        "end": "squad_out",
        "saw_start": True,
        "own_dead": False,
        "values": {"squads_left": 12, "kills": 0, "assists": 0, "participation": 0, "damage": 50, "rp_delta": -40},
        "mates": [{"slot": "hud1", "name": "OldMate", "legend": "寻血猎犬"}],
        "modes": {"ranked"},
        "legend": "罗芭",
        "weapons": [("wingman", 0.0, 20.0)],
    }
    post_a.on_hud_final(stale_hud)
    row_a = storage.get_match(conn_a, new_mid)
    hud_r_a = [r for r in storage.readings_of(conn_a, new_mid) if r["source"] == SOURCE_HUD]
    mates_a = [(r["slot"], r["name"], r["legend"]) for r in storage.teammates_of(conn_a, new_mid)]
    weapons_a = storage.weapon_holds_of(conn_a, new_mid)
    state_a1 = (row_a["kills"], row_a["damage"], row_a["rp_delta"], row_a["legend"],
                len(hud_r_a), mates_a, len(weapons_a), post_a.hud is None)
    conn_a.close()
    out[f"场景a1：新局存后迟到 25 分钟旧 HUD 被拒并且新局零污染（{state_a1}）"] = (
        state_a1 == (3, 800, None, "班加罗尔", 0, [("left", "NewMate", None)], 0, True)
    )

    # 场景 a2 同局总结页 2s 后出现 经验值页 180s 后出现时 仍正常并入 HUD
    conn_a2 = storage.connect(":memory:")
    post_a2 = PostMatch(conn_a2, log=lambda *_: None)
    t_end2 = datetime(2026, 12, 10, 22, 0, 0)
    t_sum2 = t_end2 + timedelta(seconds=2)
    t_xp2 = t_end2 + timedelta(seconds=180)
    m2 = storage.insert_match(conn_a2, {
        "ended_at": f"{t_sum2:%Y-%m-%d %H:%M:%S}", "mode": "ranked",
        "placement": 6, "kills": 2, "assists": 1, "damage": 500,
    })
    storage.save_readings(conn_a2, m2, SOURCE_SUMMARY,
                          {"placement": 6, "kills": 2, "assists": 1, "damage": 500},
                          f"{t_sum2:%Y-%m-%d %H:%M:%S}")
    post_a2.on_summary_saved(m2, {"placement": 6, "kda": (2, 1, 0), "damage": 500}, t_sum2)
    post_a2.on_xp({"rp_delta": 35, "placement": 6, "kills": 2, "assists": 1,
                    "rank_tier": "黄金", "rank_division": "II", "rank_progress": 200},
                   [], Path("xp.png"), t_xp2)
    same_hud = {
        "started": t_end2 - timedelta(minutes=8),
        "ended": t_end2,
        "end": "summary",
        "saw_start": True,
        "own_dead": False,
        "values": {"squads_left": 6, "kills": 2, "assists": 1, "participation": 1, "damage": 500, "rp_delta": 35},
        "mates": [],
        "modes": {"ranked"},
        "legend": "恶灵",
        "weapons": [("r301", 0.0, 30.0)],
    }
    post_a2.on_hud_final(same_hud)
    row_a2 = storage.get_match(conn_a2, m2)
    weapons_a2 = len(storage.weapon_holds_of(conn_a2, m2))
    state_a2 = (post_a2.hud is not None, row_a2["participation"], row_a2["legend"], weapons_a2)
    conn_a2.close()
    out[f"场景a2：同局总结页 2s 后且经验值页 180s 后出现时正常并入 HUD（{state_a2}）"] = (
        state_a2 == (True, 1, "恶灵", 1)
    )

    # 场景 a3 同局淘汰后停留 150s 再进总结页 仍正常并入 HUD 不误丢
    conn_a3 = storage.connect(":memory:")
    post_a3 = PostMatch(conn_a3, log=lambda *_: None)
    t_end3 = datetime(2026, 12, 10, 22, 30, 0)
    t_sum3 = t_end3 + timedelta(seconds=150)
    m3 = storage.insert_match(conn_a3, {
        "ended_at": f"{t_sum3:%Y-%m-%d %H:%M:%S}", "mode": "ranked",
        "placement": 7, "kills": 1, "assists": 1, "damage": 320,
    })
    storage.save_readings(conn_a3, m3, SOURCE_SUMMARY,
                          {"placement": 7, "kills": 1, "assists": 1, "damage": 320},
                          f"{t_sum3:%Y-%m-%d %H:%M:%S}")
    post_a3.on_summary_saved(m3, {"placement": 7, "kda": (1, 1, 0), "damage": 320}, t_sum3)
    post_a3.on_hud_final({
        "started": t_end3 - timedelta(minutes=6),
        "ended": t_end3,
        "end": "eliminated",
        "saw_start": True,
        "own_dead": False,
        "values": {"squads_left": 7, "kills": 1, "assists": 1, "participation": 2, "damage": 320, "rp_delta": 10},
        "mates": [],
        "modes": {"ranked"},
        "legend": "寻血猎犬",
        "weapons": [("r301", 0.0, 20.0)],
    })
    row_a3 = storage.get_match(conn_a3, m3)
    state_a3 = (post_a3.hud is not None, row_a3["participation"], row_a3["legend"],
                len(storage.weapon_holds_of(conn_a3, m3)))
    conn_a3.close()
    out[f"场景a3：同局淘汰后停留 150s 再出总结页仍正常并入 HUD（{state_a3}）"] = (
        state_a3 == (True, 2, "寻血猎犬", 1)
    )

    # 场景 b 旧局无总结页先 on_hud_final 25 分钟后新局 on_summary_saved 先收尾旧局不污染新局
    conn_b = storage.connect(":memory:")
    post_b = PostMatch(conn_b, log=lambda *_: None)
    t_old_b = datetime(2026, 12, 10, 23, 0, 0)
    old_hud_b = {
        "started": t_old_b - timedelta(minutes=8),
        "ended": t_old_b,
        "end": "squad_out",
        "saw_start": True,
        "own_dead": False,
        "values": {"squads_left": 9, "kills": 1, "assists": 0, "participation": 2, "damage": 220, "rp_delta": -15},
        "mates": [
            {"slot": "hud1", "name": "OldMateB1", "legend": "命脉"},
            {"slot": "hud2", "name": "OldMateB2", "legend": "寻血猎犬"},
        ],
        "modes": {"ranked"},
        "legend": "瓦尔基里",
        "weapons": [("flatline", 0.0, 25.0)],
    }
    post_b.on_hud_final(old_hud_b)
    t_new_b = t_old_b + timedelta(minutes=25)
    new_mid_b = storage.insert_match(conn_b, {
        "ended_at": f"{t_new_b:%Y-%m-%d %H:%M:%S}", "mode": "pubs",
        "placement": 3, "kills": 5, "assists": 2, "damage": 1200,
    })
    storage.save_readings(conn_b, new_mid_b, SOURCE_SUMMARY,
                          {"placement": 3, "kills": 5, "assists": 2, "damage": 1200},
                          f"{t_new_b:%Y-%m-%d %H:%M:%S}")
    post_b.on_summary_saved(new_mid_b, {"placement": 3, "kda": (5, 2, 0), "damage": 1200}, t_new_b)
    post_b.finish()
    total_b = conn_b.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    new_row_b = storage.get_match(conn_b, new_mid_b)
    new_hud_r_b = [r for r in storage.readings_of(conn_b, new_mid_b) if r["source"] == SOURCE_HUD]
    new_mates_b = storage.teammates_of(conn_b, new_mid_b)
    new_weapons_b = storage.weapon_holds_of(conn_b, new_mid_b)
    old_row_b = conn_b.execute("SELECT placement, kills, participation, rp_delta, legend FROM matches "
                               "WHERE match_id != ?", (new_mid_b,)).fetchone()
    old_tuple_b = tuple(old_row_b) if old_row_b else None
    state_b = (total_b, new_row_b["participation"], new_row_b["rp_delta"], new_row_b["legend"],
               len(new_hud_r_b), len(new_mates_b), len(new_weapons_b), old_tuple_b)
    conn_b.close()
    out[f"场景b：无总结页旧 HUD 滞留 25 分钟后新总结页触发旧局收尾且不并入新局（{state_b}）"] = (
        state_b == (2, None, None, None, 0, 0, 0, (9, 1, 2, -15, "瓦尔基里"))
    )

    # 场景 c InMatchWatcher 在 squad_out 超过 HUD_STALE_SECONDS 后遇新局 summary 立刻交接且 60 分钟后回大厅不重复交接
    engine, legends = mock.Mock(), mock.Mock()
    legends.identify.return_value = "wraith"
    legends.name.side_effect = lambda key: {"wraith": "恶灵"}.get(key, key)
    hud = Hud(engine, legends=legends)
    names = {"places": {"hud": {"roi": [0, 0, 1, 1]}}, "max_hud_reads": 1}
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    top = ({"squads_left": 10, "kills": 1, "assists": 0, "participation": 0, "damage": 150, "rp_delta": -20}, {},
           {"kills", "assists", "participation"})
    conn_c = storage.connect(":memory:")
    post_c = PostMatch(conn_c, log=lambda *_: None)
    post_c.player_name = "Me"
    watcher = InMatchWatcher(hud, post_c, lambda *_: None, names, weapons=mock.Mock(cfg={"gap_seconds": 1}))
    watcher.weapons = mock.Mock()
    watcher.weapons.result.return_value = []
    t0_c = datetime(2026, 12, 11, 10, 0, 0)
    t_end_c = t0_c + timedelta(minutes=5)
    t_same_sum_c = t_end_c + timedelta(seconds=10)
    t_sum_c = t_end_c + timedelta(minutes=25)
    t_lobby_c = t_sum_c + timedelta(minutes=60)
    with mock.patch.object(hud, "knocked", return_value=False), \
            mock.patch.object(hud, "mate_legend", return_value=None), \
            mock.patch.object(hud, "mode_badge", return_value=None), \
            mock.patch.object(hud, "top_snip", return_value="top"), \
            mock.patch.object(hud, "changed", return_value=True), \
            mock.patch.object(hud, "read_top", return_value=top), \
            mock.patch.object(post_c, "on_hud_final", wraps=post_c.on_hud_final) as spy_handover, \
            mock.patch.object(post_c, "finish", wraps=post_c.finish) as spy_finish:
        watcher.update("match_start", frame, t0_c)
        watcher.update(None, frame, t0_c + timedelta(seconds=10))
        watcher.update(None, frame, t0_c + timedelta(seconds=11))
        watcher.update("squad_out", frame, t_end_c)
        watcher.update("summary", frame, t_same_sum_c)
        calls_at_same_summary = spy_handover.call_count
        done_at_same_summary = watcher.done_at
        watcher.update("summary", frame, t_sum_c)
        calls_at_summary = spy_handover.call_count
        handed_ended_at = spy_handover.call_args.args[0]["ended"] if spy_handover.call_args else None
        ending_at_summary = watcher.ending
        done_at_summary = watcher.done_at
        # 此处有意为之 模拟新局结算页期间偶发误认 HUD 验证 done_at 已推进不误触发 finish
        watcher.update(None, frame, t_sum_c + timedelta(seconds=2))
        finish_after_stray = spy_finish.call_count
        watcher.update("lobby", frame, t_lobby_c)
        calls_at_lobby = spy_handover.call_count
    conn_c.close()
    state_c = (calls_at_same_summary, done_at_same_summary == t_end_c,
               calls_at_summary, handed_ended_at == t_end_c, ending_at_summary,
               done_at_summary == t_sum_c, finish_after_stray, calls_at_lobby)
    out[f"场景c：squad_out 同局 summary 不误交且不改 done_at 超窗遇新局 summary 立刻交接且 60 分钟后回 lobby 不重交（{state_c}）"] = (
        state_c == (0, True, 1, True, None, True, 0, 1)
    )
    return out


def mate_slot_skip_and_backoff_checks():
    """队友按槽位完成态跳过 空槽指数退避 中途重连恢复与单槽接口兼容契约"""
    out = {}
    cfg = load_config("hud.json")
    slot_faces = [tuple(s["face"]) for s in cfg["teammates"]["slots"]]
    slot_map = {face: idx for idx, face in enumerate(slot_faces)}
    slot_state = {0: "horizon", 1: None}
    slot_calls = [0, 0]

    def fake_identify(frame, face_box=None, templates=None, min_sim=None, min_margin=None, pixel_roi=None):
        if face_box is None:
            return "wraith"
        idx = slot_map[tuple(face_box)]
        slot_calls[idx] += 1
        return slot_state[idx]

    legends = mock.Mock()
    legends.scaled.return_value = {}
    legends.identify.side_effect = fake_identify
    legends.name.side_effect = lambda key: {"wraith": "恶灵", "horizon": "地平线", "pathfinder": "探路者"}.get(key, key)
    hud = Hud(None, legends=legends, cfg=cfg)
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    # 校验单槽接口存在且 mate_legends 与 mate_legend 返回一致
    slot_api_ok = (
        callable(getattr(hud, "mate_legend", None))
        and hud.mate_legend(frame, 0) == "horizon"
        and hud.mate_legend(frame, 1) is None
        and hud.mate_legends(frame) == ["horizon", None]
    )
    out["Hud.mate_legend 单槽识别接口可用且与 mate_legends 返回一致"] = slot_api_ok

    slot_calls[:] = [0, 0]
    post = mock.Mock(player_name="Me")
    names = {"places": {"hud": {"roi": [0, 0, 1, 1]}}, "max_hud_reads": 0}
    watcher = InMatchWatcher(hud, post, lambda *_: None, names, weapons=mock.Mock(cfg={"gap_seconds": 1}))
    watcher.weapons = mock.Mock()
    watcher.weapons.result.return_value = []
    t0 = datetime(2026, 12, 18, 20, 0, 0)
    with mock.patch.object(hud, "spectating", return_value=False), \
            mock.patch.object(hud, "knocked", return_value=False), \
            mock.patch.object(hud, "mode_badge", return_value=None), \
            mock.patch.object(hud, "mate_name_snip", side_effect=lambda _f, s: f"name_{s}"), \
            mock.patch.object(hud, "top_snip", return_value="top"), \
            mock.patch.object(hud, "changed", return_value=False):
        watcher.update("match_start", frame, t0)
        # 模拟 15 分钟双排对局 每 0.3 秒一帧共 3000 帧
        for step in range(3000):
            watcher.update(None, frame, t0 + timedelta(seconds=step * 0.3))
        duo_calls = tuple(slot_calls)
        duo_done = (watcher.mates[0], len(watcher.mate_names[0]), watcher.mates[1], len(watcher.mate_names[1]))
    out[f"15 分钟双排：slot 0 集齐传奇与 3 块名字后跳过识别，slot 1 退避收敛（calls={duo_calls}, state={duo_done}）"] = (
        duo_done == ("horizon", 3, None, 0) and duo_calls[0] <= 15 and duo_calls[1] <= 60
    )

    # 模拟中局第 10 分钟队友重连：slot 1 命中后立即清零退避并在 3 秒内完成 2 票确认与 3 块名字采集
    slot_calls[:] = [0, 0]
    slot_state[1] = None
    watcher2 = InMatchWatcher(hud, post, lambda *_: None, names, weapons=mock.Mock(cfg={"gap_seconds": 1}))
    watcher2.weapons = mock.Mock()
    watcher2.weapons.result.return_value = []
    with mock.patch.object(hud, "spectating", return_value=False), \
            mock.patch.object(hud, "knocked", return_value=False), \
            mock.patch.object(hud, "mode_badge", return_value=None), \
            mock.patch.object(hud, "mate_name_snip", side_effect=lambda _f, s: f"name_{s}"), \
            mock.patch.object(hud, "top_snip", return_value="top"), \
            mock.patch.object(hud, "changed", return_value=False):
        watcher2.update("match_start", frame, t0)
        for step in range(3000):
            elapsed = step * 0.3
            if elapsed >= 600.0:
                slot_state[1] = "pathfinder"
            watcher2.update(None, frame, t0 + timedelta(seconds=elapsed))
        reconn_calls = tuple(slot_calls)
        reconn_done = (watcher2.mates[0], len(watcher2.mate_names[0]), watcher2.mates[1], len(watcher2.mate_names[1]))
    out[f"中局队友重连：slot 1 命中后立即退出退避补齐传奇与 3 块名字并停止扫描（calls={reconn_calls}, state={reconn_done}）"] = (
        reconn_done == ("horizon", 3, "pathfinder", 3) and reconn_calls[0] <= 15 and reconn_calls[1] <= 60
    )
    return out


def mate_name_sampling_and_fallback_checks():
    """队友延迟名字分散采样抗短暂遮挡与局末主切片读空回退早期切片契约"""
    out = {}
    legends = mock.Mock()
    legends.scaled.return_value = {}
    legends.identify.return_value = "wraith"
    legends.name.side_effect = lambda key: {"wraith": "恶灵", "horizon": "地平线", "pathfinder": "探路者"}.get(key, key)
    hud = Hud(None, legends=legends)
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    names_cfg = {"places": {"hud": {"roi": [0, 0, 1, 1]}}, "max_hud_reads": 0}
    t0 = datetime(2026, 12, 25, 10, 0, 0)

    def make_watcher():
        handed = []
        post = mock.Mock(player_name="Me")
        post.on_hud_final.side_effect = lambda payload: handed.append(payload)
        w = InMatchWatcher(hud, post, lambda *_: None, names_cfg, weapons=mock.Mock(cfg={"gap_seconds": 1}))
        w.weapons = mock.Mock()
        w.weapons.result.return_value = []
        return w, handed

    # 场景 1 15 秒对局在 MATE_NAME_DELAY 后 t=2.0..2.9s 短暂遮挡 0.9 秒 后续恢复清晰仍可采到有效队友名
    w1, handed1 = make_watcher()
    cur_sec = [0.0]

    def snip_occluded_window(_f, slot):
        if 2.0 <= cur_sec[0] <= 2.9:
            return f"occluded_{slot}"
        return f"clear_{slot}"

    def read_marker(snip, _left=None):
        if isinstance(snip, str) and snip.startswith("clear_"):
            return "MateAlpha" if snip.endswith("_0") else "MateBeta"
        return None

    with mock.patch.object(hud, "spectating", return_value=False), \
            mock.patch.object(hud, "knocked", return_value=False), \
            mock.patch.object(hud, "mode_badge", return_value=None), \
            mock.patch.object(hud, "mate_legend", side_effect=lambda _f, s: "horizon" if s == 0 else "pathfinder"), \
            mock.patch.object(hud, "mate_name_snip", side_effect=snip_occluded_window), \
            mock.patch.object(hud, "read_name", side_effect=read_marker), \
            mock.patch.object(hud, "read_top", return_value=({"squads_left": 10, "kills": 0, "assists": 0, "participation": 0, "damage": 0, "rp_delta": None}, {}, {"squads_left"})), \
            mock.patch.object(hud, "top_snip", return_value="top"), \
            mock.patch.object(hud, "changed", return_value=False):
        w1.update("match_start", frame, t0)
        for step in range(51):
            cur_sec[0] = round(step * 0.3, 1)
            w1.update(None, frame, t0 + timedelta(seconds=cur_sec[0]))
        clear_delayed = [sum(1 for s in w1.mate_names[slot] if s.startswith("clear_")) for slot in range(2)]
        w1.update("eliminated", frame, t0 + timedelta(seconds=15.3))
        w1.update("lobby", frame, t0 + timedelta(seconds=16.0))
    got_names_1 = [m["name"] for m in handed1[0]["mates"]] if handed1 else []
    out[f"MATE_NAME_DELAY 后 0.9 秒短时遮挡恢复清晰仍采到有效队友名（clear_delayed={clear_delayed}, names={got_names_1}）"] = (
        clear_delayed == [2, 2] and got_names_1 == ["MateAlpha", "MateBeta"]
    )

    # 场景 2 延迟切片全部 OCR 返回 None 时回退 mate_early 读出队友名 并在 _hand_over 末尾清空两份缓存
    w2, handed2 = make_watcher()
    cur_sec[0] = 0.0

    def snip_early_only(_f, slot):
        return f"early_{slot}" if cur_sec[0] < 2.0 else f"occluded_{slot}"

    def read_early_only(snip, _left=None):
        if isinstance(snip, str) and snip.startswith("early_"):
            return "EarlyA" if snip.endswith("_0") else "EarlyB"
        return None

    with mock.patch.object(hud, "spectating", return_value=False), \
            mock.patch.object(hud, "knocked", return_value=False), \
            mock.patch.object(hud, "mode_badge", return_value=None), \
            mock.patch.object(hud, "mate_legend", side_effect=lambda _f, s: "horizon" if s == 0 else "pathfinder"), \
            mock.patch.object(hud, "mate_name_snip", side_effect=snip_early_only), \
            mock.patch.object(hud, "read_name", side_effect=read_early_only), \
            mock.patch.object(hud, "read_top", return_value=({"squads_left": 10, "kills": 0, "assists": 0, "participation": 0, "damage": 0, "rp_delta": None}, {}, {"squads_left"})), \
            mock.patch.object(hud, "top_snip", return_value="top"), \
            mock.patch.object(hud, "changed", return_value=False):
        w2.update("match_start", frame, t0)
        for step in range(9):  # 0.0..2.4s 采到早期切片与 1 块被遮挡的延迟切片后立即结束
            cur_sec[0] = round(step * 0.3, 1)
            w2.update(None, frame, t0 + timedelta(seconds=cur_sec[0]))
        had_delayed = [len(w2.mate_names[slot]) for slot in range(2)]
        had_early = [len(w2.mate_early[slot]) for slot in range(2)]
        w2.update("eliminated", frame, t0 + timedelta(seconds=2.7))
        w2.update("lobby", frame, t0 + timedelta(seconds=3.0))
    got_names_2 = [m["name"] for m in handed2[0]["mates"]] if handed2 else []
    cleared_ok = w2.mate_names == [[], []] and w2.mate_early == [[], []]
    out[f"mate_names 全空时回退 mate_early 并释放缓存（delayed={had_delayed}, early={had_early}, names={got_names_2}, cleared={cleared_ok}）"] = (
        all(c >= 1 for c in had_delayed) and all(c >= 1 for c in had_early)
        and got_names_2 == ["EarlyA", "EarlyB"] and cleared_ok
    )
    return out


def mode_badge_backoff_and_converge_checks():
    """排位无圆标退避收敛 正常外卡/遮挡恢复双票确认及新局重置契约"""
    out = {}
    legends = mock.Mock()
    legends.scaled.return_value = {}
    legends.identify.return_value = "wraith"
    legends.name.side_effect = lambda key: key
    hud = Hud(None, legends=legends)
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    post = mock.Mock(player_name="Me")
    names = {"places": {"hud": {"roi": [0, 0, 1, 1]}}, "max_hud_reads": 0}
    t0 = datetime(2026, 12, 18, 21, 0, 0)

    def make_watcher():
        w = InMatchWatcher(hud, post, lambda *_: None, names, weapons=mock.Mock(cfg={"gap_seconds": 1}))
        w.weapons = mock.Mock()
        w.weapons.result.return_value = []
        return w

    # 场景 1：15 分钟排位赛全程无圆标 调用次数退避至 <= 30 次且收敛后保持 60 秒低频巡检
    w_ranked = make_watcher()
    ranked_times = []
    with mock.patch.object(hud, "spectating", return_value=False), \
            mock.patch.object(hud, "knocked", return_value=False), \
            mock.patch.object(hud, "mate_legend", return_value=None), \
            mock.patch.object(hud, "mode_badge", side_effect=lambda _f: ranked_times.append(cur_sec[0]) or None), \
            mock.patch.object(hud, "top_snip", return_value="top"), \
            mock.patch.object(hud, "changed", return_value=False):
        cur_sec = [0.0]
        w_ranked.update("match_start", frame, t0)
        for step in range(3000):
            cur_sec[0] = step * 0.3
            w_ranked.update(None, frame, t0 + timedelta(seconds=cur_sec[0]))
    steady_gap = ranked_times[-1] - ranked_times[-2] if len(ranked_times) >= 2 else 0.0
    out[f"15 分钟排位无圆标：mode_badge 退避收敛并保持 60 秒低频巡检（count={len(ranked_times)}, gap={steady_gap:.1f}s, last={ranked_times[-1]:.1f}s）"] = (
        len(ranked_times) <= 30 and steady_gap >= 60.0 and ranked_times[-1] >= 840.0 and w_ranked.badge_votes == 0
    )

    # 场景 2：正常外卡对局 2 秒内双票锁定 随后停止轮询
    w_wild = make_watcher()
    wild_times = []
    with mock.patch.object(hud, "spectating", return_value=False), \
            mock.patch.object(hud, "knocked", return_value=False), \
            mock.patch.object(hud, "mate_legend", return_value=None), \
            mock.patch.object(hud, "mode_badge", side_effect=lambda _f: wild_times.append(cur_sec[0]) or "wildcard"), \
            mock.patch.object(hud, "top_snip", return_value="top"), \
            mock.patch.object(hud, "changed", return_value=False):
        cur_sec = [0.0]
        w_wild.update("match_start", frame, t0)
        for step in range(100):
            cur_sec[0] = step * 0.3
            w_wild.update(None, frame, t0 + timedelta(seconds=cur_sec[0]))
    out[f"正常外卡对局：2 秒内完成 2 票锁定并停止轮询（times={wild_times}, mode={w_wild.badge_mode}, votes={w_wild.badge_votes}）"] = (
        len(wild_times) == 2 and wild_times[-1] <= 2.0 and w_wild.badge_mode == "wildcard" and w_wild.badge_votes == 2
    )

    # 场景 3 开局遮挡超过 65 秒并在 120 秒后露出外卡圆标 仍由 60 秒低频巡检恢复双票锁定 新局重置恢复 1 秒探测
    w_occluded = make_watcher()
    occ_times = []
    next_times = []
    with mock.patch.object(hud, "spectating", return_value=False), \
            mock.patch.object(hud, "knocked", return_value=False), \
            mock.patch.object(hud, "mate_legend", return_value=None), \
            mock.patch.object(hud, "top_snip", return_value="top"), \
            mock.patch.object(hud, "changed", return_value=False):
        cur_sec = [0.0]
        with mock.patch.object(
            hud, "mode_badge",
            side_effect=lambda _f: (occ_times.append(cur_sec[0]), "wildcard" if cur_sec[0] >= 120.0 else None)[1],
        ):
            w_occluded.update("match_start", frame, t0)
            for step in range(800):
                cur_sec[0] = step * 0.3
                w_occluded.update(None, frame, t0 + timedelta(seconds=cur_sec[0]))
        occ_ok = (
            w_occluded.badge_mode == "wildcard" and w_occluded.badge_votes == 2
            and len(occ_times) >= 2 and occ_times[-2] >= 120.0 and (occ_times[-1] - occ_times[-2]) <= 1.5
        )
        # 结束本局并开启新局 验证退避与状态全部清零
        t_next = t0 + timedelta(minutes=5)
        w_occluded.update("eliminated", frame, t_next)
        w_occluded.update("match_start", frame, t_next + timedelta(seconds=5))
        with mock.patch.object(
            hud, "mode_badge",
            side_effect=lambda _f: (next_times.append(cur_sec[0]), "pubs")[1],
        ):
            for step in range(20):
                cur_sec[0] = step * 0.3
                w_occluded.update(None, frame, t_next + timedelta(seconds=10 + cur_sec[0]))
        reset_ok = (
            len(next_times) == 2 and next_times[-1] <= 2.0
            and w_occluded.badge_mode == "pubs" and w_occluded.badge_votes == 2
        )
    out[f"开局遮挡 120 秒后低频巡检恢复确认与新局重置恢复 1 秒探测（occ={occ_times[-2:]}, next={next_times}, ok={(occ_ok, reset_ok)}）"] = (
        occ_ok and reset_ok
    )
    return out


def hud_kp_right_edge_and_crop_bounds_checks():
    """右上角击杀行右边缘图标拒绝与裁剪边界保护契约"""
    from types import SimpleNamespace

    class _RecordingEngine:
        def __init__(self):
            self.shapes = []

        def __call__(self, piece):
            self.shapes.append(piece.shape)
            return SimpleNamespace(txts=(), scores=())

    engine = _RecordingEngine()
    hud = Hud(engine)
    top = hud.cfg["top_right"]
    row = top["kp_row"]
    ax, _, aw, _ = row["area"]
    area_right = ax + aw
    dy, dh = row["digits"]
    tpl = hud.kp_templates["kills"]
    tpl_h, tpl_w = tpl.shape
    tpl_bgr = cv2.cvtColor(tpl, cv2.COLOR_GRAY2BGR)
    tpl_y = row["icons"]["kills"]["template_box"][1]
    base_w, base_h = hud.base
    out = {}

    frame_edge = np.zeros((base_h, base_w, 3), dtype=np.uint8)
    x_edge = area_right - tpl_w
    frame_edge[tpl_y:tpl_y + tpl_h, x_edge:x_edge + tpl_w] = tpl_bgr
    edge_err = None
    cells_edge = kp_edge = top_edge = None
    engine.shapes.clear()
    try:
        cells_edge = hud.kp_cells(hud.kp_snip(frame_edge))
        kp_edge = hud.read_kp(hud.kp_snip(frame_edge))
        top_edge = hud.read_top(hud.top_snip(frame_edge))
    except Exception as exc:
        edge_err = repr(exc)
    top_shown = top_edge[2] if top_edge is not None else None
    edge_state = (edge_err, cells_edge, kp_edge, "kills" in top_shown if top_shown is not None else None)
    out[f"击杀图标贴齐 kp_row 右界 {area_right}：不抛异常且拒绝贴边命中（{edge_state}）"] = (
        edge_err is None
        and cells_edge == {"kills": None, "assists": None}
        and kp_edge == {"kills": 0, "assists": 0}
        and top_shown is not None and "kills" not in top_shown
    )

    frame_near = np.zeros((base_h, base_w, 3), dtype=np.uint8)
    x_near = area_right - tpl_w - 8
    frame_near[tpl_y:tpl_y + tpl_h, x_near:x_near + tpl_w] = tpl_bgr
    frame_near[dy:dy + dh, area_right + 2:area_right + 20] = 255
    want_w = 7
    want_ocr_w = want_w * top["upscale"] + 2 * top["pad"]
    unclamped_ocr_w = row["digit_width"] * top["upscale"] + 2 * top["pad"]
    cells_near = hud.kp_cells(hud.kp_snip(frame_near))
    kills_shape = None if cells_near["kills"] is None else cells_near["kills"].shape
    engine.shapes.clear()
    hud.read_kp(hud.kp_snip(frame_near))
    kp_ocr_widths = [s[1] for s in engine.shapes]
    engine.shapes.clear()
    top_values, _, top_near_shown = hud.read_top(hud.top_snip(frame_near))
    top_ocr_widths = [s[1] for s in engine.shapes]
    near_state = (kills_shape, kp_ocr_widths, top_ocr_widths, "kills" in top_near_shown, want_ocr_w)
    out[f"击杀图标距 kp_row 右界 7px：裁片与 OCR 宽度严格钳制不越界（{near_state}）"] = (
        kills_shape == (dh, want_w)
        and kp_ocr_widths == [want_ocr_w]
        and want_ocr_w in top_ocr_widths
        and all(w != unclamped_ocr_w for w in top_ocr_widths)
        and "kills" in top_near_shown
        and top_values["kills"] is None
    )

    snip = hud.kp_snip(frame_near)
    oob_rois = ([area_right, dy, 26, dh], [ax - 70, dy, 26, dh], [ax + 30, dy, 0, dh])
    oob_res = []
    oob_err = None
    try:
        for roi in oob_rois:
            c = snip.crop(roi)
            g = snip.gray(roi)
            oob_res.append((c.size, g.size))
    except Exception as exc:
        oob_err = repr(exc)
    oob_state = (oob_err, oob_res)
    out[f"kp_snip 越界与零宽裁剪：返回空数组且不抛异常（{oob_state}）"] = (
        oob_err is None and oob_res == [(0, 0), (0, 0), (0, 0)]
    )
    return out


def aborted_match_start_saw_start_reset_checks():
    """未进局即离开开局阶段重置 saw_start 拦截后续靶场并保护正常对局交接契约"""
    out = {}
    legends = mock.Mock()
    legends.scaled.return_value = {}
    legends.identify.return_value = "wraith"
    legends.name.side_effect = lambda key: {"wraith": "恶灵"}.get(key, key)
    hud = Hud(None, legends=legends)
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    names_cfg = {"places": {"hud": {"roi": [0, 0, 1, 1]}}, "max_hud_reads": 0}
    top_values = {"squads_left": 18, "kills": 1, "assists": 0, "participation": 0, "damage": 420, "rp_delta": None}
    t0 = datetime(2026, 12, 29, 12, 0, 0)

    def make_pair():
        conn = storage.connect(":memory:")
        logs = []
        post = PostMatch(conn, log=logs.append)
        post.player_name = "Me"
        w = InMatchWatcher(hud, post, logs.append, names_cfg, weapons=mock.Mock(cfg={"gap_seconds": 1}))
        w.weapons = mock.Mock()
        w.weapons.result.return_value = []
        return conn, post, w, logs

    def run_hud_frames(w, start_t, count=3):
        for i in range(count):
            w.update(None, frame, start_t + timedelta(seconds=i * 0.3), player_view=("wraith", False))

    with mock.patch.object(hud, "knocked", return_value=False), \
            mock.patch.object(hud, "mate_legend", return_value=None), \
            mock.patch.object(hud, "mode_badge", return_value=None), \
            mock.patch.object(hud, "top_snip", side_effect=lambda _f: f"top_{id(_f)}"), \
            mock.patch.object(hud, "changed", return_value=True), \
            mock.patch.object(hud, "read_top", return_value=(top_values, {}, {"squads_left", "kills", "damage"})):
        # 契约测试 1a：match_start 未见 HUD 直接回 lobby 后再进靶场退 lobby，必须清零 saw_start 且 0 条入库
        conn1, post1, w1, logs1 = make_pair()
        w1.update("match_start", frame, t0)
        w1.update("lobby", frame, t0 + timedelta(seconds=5))
        post1.finish(returned_to_lobby=True)
        saw_after_lobby = w1.saw_start
        run_hud_frames(w1, t0 + timedelta(minutes=5))
        w1.update("lobby", frame, t0 + timedelta(minutes=6))
        post1.finish(returned_to_lobby=True)
        rows1 = len(storage.all_matches(conn1))
        dropped1 = any("可能是靶场" in line for line in logs1)
        conn1.close()

        # 契约测试 1b：match_start 未见 HUD 进入 END_SCREENS 与 stop() 分支同样清零 saw_start
        conn2, post2, w2, logs2 = make_pair()
        w2.update("match_start", frame, t0)
        w2.update("summary", frame, t0 + timedelta(seconds=5))
        saw_after_end = w2.saw_start
        run_hud_frames(w2, t0 + timedelta(minutes=5))
        w2.update("lobby", frame, t0 + timedelta(minutes=6))
        post2.finish(returned_to_lobby=True)
        rows2 = len(storage.all_matches(conn2))
        dropped2 = any("可能是靶场" in line for line in logs2)
        w2.update("match_start", frame, t0 + timedelta(minutes=10))
        w2.stop(t0 + timedelta(minutes=10, seconds=5))
        saw_after_stop = w2.saw_start
        conn2.close()

        # 契约测试 1c：上一局正常交接完毕后新开局未见 HUD 回 lobby，同样清零 saw_start 并拦截后续靶场
        conn3, post3, w3, _ = make_pair()
        w3.update("match_start", frame, t0)
        run_hud_frames(w3, t0 + timedelta(seconds=10))
        w3.update("summary", frame, t0 + timedelta(minutes=3))
        w3.update("lobby", frame, t0 + timedelta(minutes=3, seconds=5))
        post3.finish(returned_to_lobby=True)
        w3.update("match_start", frame, t0 + timedelta(minutes=5))
        w3.update("lobby", frame, t0 + timedelta(minutes=5, seconds=5))
        post3.finish(returned_to_lobby=True)
        saw_after_reabort = w3.saw_start
        run_hud_frames(w3, t0 + timedelta(minutes=8))
        w3.update("lobby", frame, t0 + timedelta(minutes=9))
        post3.finish(returned_to_lobby=True)
        rows3 = len(storage.all_matches(conn3))
        conn3.close()

        state_abort = (saw_after_lobby, rows1, dropped1, saw_after_end, rows2, dropped2, saw_after_stop, saw_after_reabort, rows3)
        out[f"开局未见 HUD 返回大厅/结算页/停止记录立即清零 saw_start 并拦截后续靶场（{state_abort}）"] = (
            state_abort == (False, 0, True, False, 0, True, False, False, 1)
        )

        # 契约测试 2：正常对局经 END_SCREENS 延迟交接至 lobby 及中途直接退 lobby 均保留 saw_start 并正常入库
        conn4, post4, w4, _ = make_pair()
        w4.update("match_start", frame, t0)
        run_hud_frames(w4, t0 + timedelta(seconds=10))
        w4.update("summary", frame, t0 + timedelta(minutes=3))
        saw_before_delay_handover = w4.saw_start
        w4.update("lobby", frame, t0 + timedelta(minutes=3, seconds=10))
        post4.finish(returned_to_lobby=True)
        rows4 = len(storage.all_matches(conn4))
        conn4.close()

        conn5, post5, w5, _ = make_pair()
        seen_saw_on_handover = []
        orig_on_hud_final = post5.on_hud_final

        def capture_final(payload):
            seen_saw_on_handover.append(payload.get("saw_start"))
            return orig_on_hud_final(payload)

        post5.on_hud_final = capture_final
        w5.update("match_start", frame, t0)
        run_hud_frames(w5, t0 + timedelta(seconds=10))
        w5.update("lobby", frame, t0 + timedelta(minutes=1))
        post5.finish(returned_to_lobby=True)
        rows5 = len(storage.all_matches(conn5))
        conn5.close()

        state_normal = (saw_before_delay_handover, rows4, seen_saw_on_handover, rows5)
        out[f"正常对局延迟交接与中途退大厅保留 saw_start 并正常写入 PostMatch（{state_normal}）"] = (
            state_normal == (True, 1, [True], 1)
        )
    return out


def main():
    print("0.3.0 新流程：对局中、一局结束、冠军、大厅校准、各来源的优先级")
    try:
        paths = [PLAYING, KNOCKED, MATES_DOWN, SPECTATING, CHAMP_MOMENT, CHAMP_SUMMARY, ELIMINATED, SUMMARY, START,
                 LOBBY, RANGE, SPECT_ENEMY, XP5, SUMMARY5]
        images = {p: load(shot(p)) for p in paths}
    except MissingShots as e:
        print(f"  ⏭ 截图部分跳过：找不到截图 {e}（截图只在开发者电脑上，不在仓库里）")
        images = None
    r = rule_checks()
    checks = {
        **own_legend_checks(),
        **hud_outline_cache_checks(),
        **hud_language_outline_compat_checks(),
        **hud_kp_right_edge_and_crop_bounds_checks(),
        **aborted_match_start_saw_start_reset_checks(),
        **spectator_ownership_checks(),
        **next_match_checks(),
        **deleted_match_guard_checks(),
        **stale_hud_handover_checks(),
        **mate_slot_skip_and_backoff_checks(),
        **mate_name_sampling_and_fallback_checks(),
        **mode_badge_backoff_and_converge_checks(),
        **panel_checks(),
        **hud_mode_checks(),
        f"大厅校准：只缺一局的 RP，用差值补上（{r['fill']}）": r["fill"] == (-45, "大厅校准"),
        f"大厅校准：都有 RP 但对不上，不标待确认，日志写校准分数（{r['mismatch_log'].strip()}）":
            r["mismatch"] == (0, None) and "校准分数 +20，不标待确认" in r["mismatch_log"],
        "大厅校准：对上了，不标": r["agree"] == (0,),
        "大厅校准：跨了大段（升段奖励、降段保护），不标": r["cross_tier"] == (0,),
        "大厅校准：别的账号的局不算进来": r["other_account"] == (0,),
        f"校准行：对得上的没有，对不上、跨大段、中间没记下排位局的各一行（{r['adjust']}）": r["adjust"] == r["adjust_want"],
        f"以前大厅校准标的待确认：没确认的取消、有别的问题的留着、确认过的不动（改了 {r['cleared']} 局）":
            r["cleared"] == 2 and r["cleared_rows"] == r["cleared_want"],
        **calibration_panel_checks(),
        f"大厅之前那一局没有段位：补上大厅读到的（{r['fill_rank']}）": r["fill_rank"] == ("大师", 40),
        f"回大厅时补中间各局的段位：前一局往后加 RP、刚用差值补上 RP 的那局往前减（{r['fill_chain']}）":
            r["fill_chain"] == [("II", 880), ("II", 835), ("II", 870)],
        f"  日志：{r['fill_chain_log']}": len(r["fill_chain_log"]) == 3,
        **rank_fill_checks(),
        **fill_last_rank_mode_checks(),
        **rp_fix_checks(),
        **quit_squad_checks(),
        **misread_rank_checks(),
        **lobby_misread_checks(),
        f"那一局结束一周后才回大厅（中间换了赛季）：不补（{r['fill_rank_late']}）": r["fill_rank_late"] == (None, None),
        f"对局中比总结页少（最后一秒没截到）：用总结页的，不标；老板分、RP 用对局中的（{r['hud_less']}）":
            r["hud_less"] == (3, 900, 2, 30, "对局中", 0),
        f"对局中比总结页多：用总结页的，标待确认（{r['hud_more']}）":
            r["hud_more"][:2] == (3, 1) and "对局中读到的击杀 4 多于总结页的 3" in r["hud_more"][2],
        f"总结页没读全（停留太短）：缺的项用对局中的补上，不用确认（{r['hud_fills']}）":
            r["hud_fills"] == (7, 2, 640, 0, None),
    }
    if images is None:
        return report(checks)
    s, c = screenshot_checks(images), collect_checks(images)
    last, first, revived, champ = c["last_down"], c["died_first"], c["revived"], c["champion"]
    pages, early = c["pages_first"], c["left_early"]
    later = [(kind, frame) for kind, frame in pages["read_on"] if kind in ("队友", "名字")]
    xp_sleeps = [sec for frame, sec in pages["sleeps"] if frame == XP5]
    tops = [frame for kind, frame in pages["read_on"] if kind == "右上角"]
    order = [kind for kind, _ in pages["read_on"] if kind != "右上角"]
    match_sleeps = [sec for frame, sec in last["sleeps"] if frame in (START, PLAYING, KNOCKED)]
    checks.update({
        f"对局中的 3 张样本：自己的传奇、倒地、队友的名字和传奇、右上角各项都读对（错的：{s['hud_wrong'] or '无'}）":
            not s["hud_wrong"],
        "成盒观战：认不出自己的界面，认得出在观战": s["spectating"],
        f"其他画面都不算观战（算成观战的：{s['not_spectating'] or '无'}）": not s["not_spectating"],
        f"冠军横幅、冠军的总结页都认得出（{s['champion_screens']}）": s["champion_screens"] == ("champion", "summary"),
        f"总结页顶部：冠军是\"捍卫者\"，被淘汰的不是（{s['champion_banner']}）": s["champion_banner"] == (True, False),
        f"大厅：读出 ImperialHzd、钻石 II 944，总分 14944（{s['lobby']}）":
            s["lobby"] == ("ImperialHzd", "钻石", "II", 944, 14944),
        f"自己最后倒地时全队被淘汰：右上角最后一次读数就是最终数据，名次用淘汰画面的（{last['got']}）":
            last["got"] == [(17, 0, 0, 0, 557, -60, "对局中", 0, HUD_ONLY_NOTE, "ranked", "罗芭")],
        f"  名次各来源都记下：淘汰画面 17，对局中的剩余小队 12（{last['placement_sources']}）":
            last["placement_sources"] == {"淘汰画面": 17, "对局中": 12},
        f"  队友：对局中认出的名字和传奇（{last['mates']}）":
            len(last["mates"]) == 1 and same_mates(last["mates"][0], [("hud1", NAMES.get(PLAYING, [None, None])[0], "地平线"),
                                                                  ("hud2", NAMES.get(PLAYING, [None, None])[1], "疯玛吉")]),
        "  对局中每 0.3 秒一张，之后回到每秒一张": match_sleeps and max(match_sleeps) <= 0.3
                                       and last["sleeps"][-1][1] == 1.0,
        "  交火时不用识别引擎（识别只发生在开局画面、淘汰画面和大厅上）":
            last["ran_on"] and set(last["ran_on"]) <= {START, ELIMINATED, LOBBY},
        f"自己先成盒、队友后被淘汰：击杀、助攻、老板分、伤害用成盒前的，RP 不记（{first['got']}；成盒时的 RP {first['rp_at_death']}）":
            first["got"] == [(17, 0, 1, 0, 48, None, None, 0, HUD_ONLY_NOTE, "ranked", "希尔")]
            and first["rp_at_death"] == {"对局中": -59},
        f"自己是最后一个（成盒后观战的是对手），然后直接进了下一局：名次、RP 用右上角最后的，传奇没丢，不用确认（{c['last_one']['got']}）":
            c["last_one"]["got"] == [(18, 0, 0, 0, 0, -65, "对局中", 0, f"{HUD_ONLY_NOTE}；{REQUEUE_NOTE}", "ranked", "罗芭")],
        f"全队被淘汰后观战对手（右下角\"返回大厅\"）：这一局结束了，自己一直活到最后，名次、RP 用右上角最后的，不用确认（{c['squad_out']['got']}）":
            c["squad_out"]["got"] == [(18, 0, 0, 0, 0, -65, "对局中", 0, HUD_ONLY_NOTE, "ranked", "罗芭")]
            and bool(c["squad_out"]["said"]),
        f"停在总结页时只读总结页：右上角回到大厅才读（{tops}）": tops and set(tops) == {LOBBY},
        f"  从经验值页切到总结页（数字还没停就切过去）：总结页读完、存下以后才读经验值页（{order}）":
            "经验值页" in order and order[:order.index("经验值页")].count("总结页") >= 2,
        f"  对局中的数据照样补进这一局：传奇、怎么结束的；RP 用经验值页的（{pages['got']}；{pages['end_screen']}）":
            pages["got"] == [(8, 3, 688, "经验值页", "罗芭")] and pages["end_screen"] == {"对局中": "squad_out"},
        f"  总结页上的队友、自己的名字回到大厅才读，在交对局中的数据（读右上角）之前（{later}）":
            later == [("队友", LOBBY), ("名字", LOBBY)]
            and pages["read_on"].index(("队友", LOBBY)) < pages["read_on"].index(("右上角", LOBBY)),
        f"  经验值页上每 0.3 秒一张（{xp_sleeps}）": xp_sleeps and max(xp_sleeps) <= 0.3,
        f"  总结页还没存下就直接回大厅：照样存下、读队友，队友是总结页的两个，没有先记成对局中的（{early['slots']}）":
            len(early["rows"]) == 1 and early["slots"] == [["left", "right"]]
            and [k for k, _ in early["read_on"] if k in ("队友", "右上角")][:2] == ["队友", "右上角"],
        f"0/0/0 时那一行不显示：背后画面上读出的单独一个数不算老板分（读到 {s['lone_kp'][0]}，记下 {s['lone_kp'][1]}）":
            s["lone_kp"] == (7, None, False),
        f"成盒后被复活：继续记录，RP 照常记（{revived['got']}）":
            revived["got"] == [(-60, "对局中", 557)] and any("被复活了" in line for line in revived["log"]),
        "保留全部截图时：一局结束存下最后一张自己的界面（用来校准对局中的区域）；平时不存":
            any("存下最后一张自己的界面" in line for line in revived["log"])
            and not any("存下最后一张自己的界面" in line for line in last["log"]),
        f"拿冠军：记第 1 名；总结页名次没读到也不用确认；RP 不用对局中的（冠军的名次分结束后才加）（{champ['got']}）":
            champ["got"] == [(1, 6, 1733, None, None, 0, None)],
        f"  名次来源：冠军横幅（{champ['placement_sources']}）": champ["placement_sources"].get("冠军横幅") == 1,
        f"  队友：总结页和对局中按名字对上，补上传奇（{champ['mates']}）":
            len(champ["mates"]) == 1 and any(same_mates([m], [("right", NAMES.get("冠军总结页右边"), "地平线")]) for m in champ["mates"][0]),
        f"右上角那一行显示着、击杀没读出来：击杀留空，不当作 0；助攻、老板分、伤害照常（{c['kills_unread']['got']}）":
            c["kills_unread"]["got"] == [(None, 1, 0, 48)],
        f"那一行显示着（骷髅图标在）、三个数字一个都没读出来：三项都留空（{c['row_unread']['got']}）":
            c["row_unread"]["got"] == [(None, None, None, 48)],
        "靶场（没有开局画面、也没有结算画面）：不记": c["range"]["rows"] == [],
        f"中途停止记录：记下，标待确认（{c['stopped']['got']}）":
            c["stopped"]["got"] == [(1, f"{NO_END_NOTE}；{HUD_ONLY_NOTE}", -65)],
        f"大厅只看到一帧：不记（{c['lobby_once']['lobby']}）": c["lobby_once"]["lobby"] == [],
        f"大厅连续两帧一样：记一次（{c['lobby_twice']['lobby']}）":
            c["lobby_twice"]["lobby"] == [("ImperialHzd", "钻石", "II", 944, 14944)],
    })
    ok = report(checks)
    if not ok:
        for name in ("last_down", "died_first", "champion"):
            print(f"\n  记录程序的日志（{name}）：")
            print("\n".join("    " + line for line in c[name]["log"]))
    return ok


if __name__ == "__main__":
    raise SystemExit(0 if main() is not False else 1)
