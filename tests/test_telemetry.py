"""匿名统计（telemetry.py、面板上的提问和设置页）。不用截图，不联网：统计服务器由本机的小服务器冒充。

- 没回答、点了"不了"、关掉以后：一个请求都不发
- 只发同意以后结束、已经结束 1 小时的局；只发说好的那几项（游戏名、ID、队友名字、备注、截图位置都不发）；
  武器只发每把拿在手上几秒（第一次拿到武器 60 秒以后的）
- 日活一天只发一次，没发出去的日子下次连上时补发（最多 30 天）；发过的局不重发，改过（战绩页修正）的局再发一次，
  带上改了哪几项
- 一次最多 100 局，多的分几次；连不上、服务器拒绝时不算发过，下次再发
- 对局中 Evo 自己的占用（2026-11-15）：只发同意以后的、没发过的，只有说好的几项（没有整台电脑的 CPU、核数），
  放在第一个请求里；没有局和日活要发时也单独发；连不上不算发过
- 面板：前两个提问回答了才问这一个，两个按钮一样的样式；设置页只有开关和一句说明（2026-10-24 起不显示发送状态、
  发送内容的原样，没有"关闭并删除已发送的数据"）

运行：python tests/test_telemetry.py
"""

import http.server
import json
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import evo_usage
import game_aspect
import panel_app
import panel_rows
import pc_info
import storage
import telemetry

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连
KEYS = (telemetry.CONSENT_KEY, telemetry.SINCE_KEY, telemetry.ID_KEY, telemetry.PING_KEY, telemetry.LAST_KEY,
        telemetry.MISSED_KEY, telemetry.DAILY_FROM_KEY, telemetry.DAILY_DONE_KEY, telemetry.SOURCE_KEY)
BODY_KEYS = {"id", "version", "matches", "ping", "profile"}
PING_KEYS = {"day", "screen", "game_res", "game_mode", "aspect"}
PROFILE_KEYS = {"gpu", "cpu", "ram_gb", "refresh", "laptop", "lang", "tz", "recording", "rec_strategy", "paiquan",
                "autostart", "source"}
DAILY_KEYS = {"day", "pages", "live", "jump", "hours"}
MATCH_KEYS = {"k", "day", "version", "mode", "map", "legend", "mates", "mate_stats", "placement", "kills", "assists",
              "knockdowns", "damage", "rp_delta", "tier", "rp_source", "review", "edited", "weapons"}
USAGE_KEYS = {"k", "day", "version", "minutes", "cpu_core", "memory", "memory_peak"}
SECRETS = ("测试玩家甲", "队友名字乙", "0123456789", "秘密备注", "captures/live")  # 这些一个字都不能发出去
SINCE = "2026-10-20 12:00:00"
NOW = datetime(2026, 10, 21, 10, 0)


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # 收到的请求：(路径, 内容)
    status = 200
    new_server = True  # False：老的服务器（不认识 daily，回答里没有 "daily"）

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        data = json.loads(body.decode("utf-8"))
        self.requests.append((self.path, data, self.headers.get("User-Agent")))
        answer = {"ok": self.status == 200}
        if self.new_server:
            answer["daily"] = len(data.get("daily", []))
        reply = json.dumps(answer).encode("utf-8")
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_args):
        pass


def start_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def add_match(conn, ended_at, **extra):
    match = {"ended_at": ended_at, "player_name": "测试玩家甲", "mode": "ranked", "map": "世界边缘", "legend": "恶灵",
             "placement": 3, "kills": 4, "assists": 1, "knockdowns": 5, "participation": 2, "damage": 1234,
             "rp_delta": 56, "rp_source": "经验值页", "rank_tier": "钻石", "rank_division": "II", "rank_progress": 868,
             "needs_review": 1, "review_note": "名次对不上：秘密备注", "evidence_path": "captures/live/x/01.png", **extra}
    match_id = storage.insert_match(conn, match)
    storage.save_teammates(conn, match_id, [
        {"slot": "hud1", "name": "队友名字乙", "player_id": "0123456789", "legend": "命脉", "kills": 2, "assists": 1,
         "knockdowns": 3, "damage": 640, "revives": 1},
        {"slot": "hud2", "name": "另一个队友", "player_id": "987", "legend": None}])
    return match_id


def sent_matches():
    return [m for path, body, _ in Handler.requests if path == "/v1/report" for m in body.get("matches", [])]


def send_checks(conn):
    out = {}
    Handler.requests.clear()
    for value in (None, False):
        app_settings.set_value(telemetry.CONSENT_KEY, value)
        out[f"{'没回答' if value is None else '点了不了'}：不发送，一个请求都没有"] = (
            telemetry.send(now=NOW) is None and not Handler.requests)
    Handler.requests.clear()  # 上面万一发了（测试没通过），下面照常检查
    app_settings.set_value(telemetry.PING_KEY, None)

    telemetry.set_consent(True)
    out["同意：生成匿名编号（32 位随机数），记下从什么时候算起"] = (
        telemetry._valid_id(app_settings.get(telemetry.ID_KEY)) and app_settings.get(telemetry.SINCE_KEY) is not None)
    app_settings.set_value(telemetry.SINCE_KEY, SINCE)
    before = add_match(conn, "2026-10-19 20:00:00")
    first = add_match(conn, "2026-10-20 20:00:00")
    second = add_match(conn, "2026-10-20 20:30:00", legend=None, damage=None)
    recent = add_match(conn, "2026-10-21 09:30:00")
    # 武器：第一次拿到武器以后 60 秒内的不算（R-301 0–100 秒只算 40 秒），不到半秒的取整后是 0、不列
    storage.save_weapon_holds(conn, first, [("r301", 0.0, 100.0), ("car", 100.0, 220.4), ("p2020", 220.4, 220.8)])
    storage.save_weapon_holds(conn, second, [("r99", 0.0, 50.0)])  # 60 秒以内就没再拿武器

    video = Path(storage.DB_PATH.parent / "videoconfig-telemetry.txt")
    video.write_text('"VideoConfig"\n{\n\t"setting.defaultres"\t\t"2560"\n\t"setting.defaultresheight"\t\t"1600"\n'
                     '\t"setting.fullscreen"\t\t"1"\n\t"setting.nowindowborder"\t\t"1"\n}\n', encoding="utf-8")
    with mock.patch.object(game_aspect, "VIDEO_CONFIG", video):
        result = telemetry.send(now=NOW)
    out["发送一次：一个请求，2 局 + 今天的日活"] = (
        result["ok"] and result["matches"] == 2 and result["ping"] and len(Handler.requests) == 1)
    path, body, agent = Handler.requests[0]
    keys = {m["k"] for m in sent_matches()}
    out["同意以前结束的局不发，结束不到 1 小时的也先不发"] = keys == {
        telemetry.match_key(body["id"], storage.get_match(conn, i)) for i in (first, second)}
    out["只发说好的那几项（日活带上电脑和设置 profile；还没有过完的日子，不带使用情况）"] = (
        set(body) == BODY_KEYS and set(body["ping"]) == PING_KEYS and set(body["profile"]) == PROFILE_KEYS
        and all(set(m) == MATCH_KEYS for m in body["matches"]))
    text = json.dumps(body, ensure_ascii=False)
    out["游戏名、队友名字和 ID、备注、截图位置都不在里面"] = not any(s in text for s in SECRETS)
    one = next(m for m in body["matches"] if m["legend"] == "恶灵")
    out["每局：传奇、队友的传奇、名次、击杀、伤害、RP、大段、待确认"] = (
        one["mates"] == ["命脉", None] and one["placement"] == 3 and one["kills"] == 4 and one["damage"] == 1234
        and one["rp_delta"] == 56 and one["tier"] == "钻石" and one["review"] is True and one["day"] == "2026-10-20"
        and one["edited"] == [])
    out["队友：传奇和这一局的击杀/助攻/击倒、伤害一一对应，别的项（救人、名字、ID）不发"] = (
        one["mate_stats"] == [{"kills": 2, "assists": 1, "knockdowns": 3, "damage": 640},
                              {"kills": None, "assists": None, "knockdowns": None, "damage": None}])
    out["武器：每把拿在手上几秒（只算第一次拿到武器 60 秒以后的，取整；取整后是 0 的不列）"] = (
        one["weapons"] == {"car": 120, "r301": 40})
    other = next(m for m in body["matches"] if m["legend"] is None)
    out["武器：60 秒以后一把都没拿发 {}，没记下武器发 null"] = (
        other["weapons"] == {} and telemetry.weapon_payload(conn, recent) is None)
    out["没读出来的项发 null（不当作 0）"] = any(m["legend"] is None and m["damage"] is None for m in body["matches"])
    out["日活：日期、Apex 视频设置里的分辨率和显示模式、画面比例设置"] = (
        body["ping"]["day"] == "2026-10-21" and body["ping"]["game_res"] == "2560x1600"
        and body["ping"]["game_mode"] == "fullscreen" and body["ping"]["aspect"] == "auto")
    out["请求只带 Evo 的版本号（User-Agent）"] = path == "/v1/report" and agent == f"Evo/{storage.APP_VERSION}"
    out["对局编号是一串乱码（看不出本机的局号和时间）"] = all(re.fullmatch(r"[0-9a-f]{20}", m["k"]) for m in body["matches"])

    Handler.requests.clear()
    out["再发一次：没有新的局、今天发过日活，不联网"] = (
        telemetry.send(now=NOW)["matches"] == 0 and not Handler.requests)
    later = NOW + timedelta(hours=1)
    telemetry.send(now=later)
    out["1 小时后：刚才太新的那局发了，别的不重发"] = [m["k"] for m in sent_matches()] == [
        telemetry.match_key(body["id"], storage.get_match(conn, recent))]

    # 战绩页改了伤害：再发这一局，带上改了哪一项（不发原来的值）
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    row = storage.get_match(conn, first)
    form = {k: "" if row[k] is None else str(row[k]) for k in panel_rows.EDITABLE}
    client.post(f"/matches/{first}/update", data={"token": token, **form, "damage": "1300", "next": "/matches"})
    out["战绩页改了伤害：数据库记下改了 damage"] = storage.get_match(conn, first)["edited"] == "damage"
    client.post(f"/matches/{first}/update", data={"token": token, **form, "damage": "1300", "kills": "5",
                                                  "next": "/matches"})
    out["再改击杀：两项都记着"] = storage.get_match(conn, first)["edited"] == "damage,kills"
    client.post(f"/matches/{first}/update", data={"token": token, **form, "damage": "1300", "kills": "5",
                                                  "mode": "pubs", "map": "奥林匹斯", "next": "/matches"})
    manual = telemetry.match_payload(conn, storage.get_match(conn, first), telemetry.install_id())
    out["手动改的模式和地图正常随战绩上传，修改项名称兼容现有统计服务"] = (
        manual["mode"] == "pubs" and manual["map"] == "奥林匹斯" and manual["edited"] == ["damage", "kills"])
    Handler.requests.clear()
    telemetry.send(now=later)
    again = sent_matches()
    out["改过的局再发一次（服务器上覆盖），带上 edited 和新的值"] = (
        len(again) == 1 and again[0]["edited"] == ["damage", "kills"] and again[0]["damage"] == 1300
        and again[0]["review"] is False)

    Handler.requests.clear()
    telemetry.send(now=later + timedelta(days=1))
    out["第二天：只发日活"] = (len(Handler.requests) == 1 and Handler.requests[0][1].get("ping", {}).get("day")
                         == "2026-10-22" and not sent_matches())

    # 连不上、服务器拒绝：不算发过，下次再发
    many = [add_match(conn, f"2026-10-22 0{i // 60}:{i % 60:02d}:00") for i in range(250)]
    url, Handler.status = telemetry.STATS_URL, 500
    Handler.requests.clear()
    result = telemetry.send(now=later + timedelta(days=1))
    out["服务器拒绝：记下没发出去和原因，不算发过"] = (
        not result["ok"] and "拒绝" in result["error"] and app_settings.get(telemetry.LAST_KEY)["ok"] is False)
    Handler.status = 200
    telemetry.STATS_URL = "http://127.0.0.1:9"  # 没有服务器的端口
    result = telemetry.send(now=later + timedelta(days=1))
    out["连不上：不报错，写明连不上"] = not result["ok"] and "连不上" in result["error"]
    telemetry.STATS_URL = url
    Handler.requests.clear()
    result = telemetry.send(now=later + timedelta(days=1))
    sizes = [len(body["matches"]) for _, body, _ in Handler.requests]
    out["又连上了：250 局分 3 次发（100、100、50）"] = result["ok"] and result["matches"] == 250 and sizes == [100, 100, 50]

    # 日活没发出去：记着这一天，下次连上时补发（2026-10-24 用户决定）
    day3, day4 = later + timedelta(days=2), later + timedelta(days=3)
    telemetry.STATS_URL = "http://127.0.0.1:9"
    telemetry.send(now=day3)
    telemetry.STATS_URL = url
    out["日活没发出去：记下这一天"] = app_settings.get(telemetry.MISSED_KEY) == ["2026-10-23"]
    Handler.requests.clear()
    last = add_match(conn, "2026-10-23 20:00:00")
    result = telemetry.send(now=day4)
    days = [(body.get("ping", {}).get("day"), len(body["matches"])) for _, body, _ in Handler.requests]
    out["第二天连上了：先补发前一天的日活（和没发的局一起），再发今天的，一个请求一天"] = (
        result["ok"] and result["matches"] == 1 and days == [("2026-10-23", 1), ("2026-10-24", 0)]
        and app_settings.get(telemetry.MISSED_KEY) is None and app_settings.get(telemetry.PING_KEY) == "2026-10-24")
    Handler.requests.clear()
    out["补发完：再发一次不联网"] = not telemetry.send(now=day4)["ping"] and not Handler.requests
    app_settings.set_value(telemetry.MISSED_KEY, [f"2026-09-{d:02d}" for d in range(1, 31)] + ["2026-08-31", "坏的", 5])
    out["最多补 30 天（更早的不补），格式不对的去掉"] = (
        telemetry._ping_days("2026-10-24") == [f"2026-09-{d:02d}" for d in range(1, 31)])
    telemetry.set_consent(True)
    out["重新打开匿名统计：以前没发出去的日活不补"] = app_settings.get(telemetry.MISSED_KEY) is None
    for match_id in [before, first, second, recent, last, *many]:
        storage.delete_match(conn, match_id)
    return out


def usage_checks():
    """对局中 Evo 自己的占用（evo_usage.py 记的最近 10 局）。"""
    out = {}
    telemetry.set_consent(True)
    app_settings.set_value(telemetry.SINCE_KEY, SINCE)
    app_settings.set_value(telemetry.PING_KEY, "2026-11-15")  # 今天的日活发过了，只剩占用要发
    app_settings.set_value(telemetry.MISSED_KEY, None)
    now = datetime(2026, 11, 15, 22, 0)
    rows = [{"at": at, "version": "0.5.8", "minutes": 18.5, "cpu": 0.9, "cpu_core": 14.4, "memory": 212,
             "memory_peak": 236, "system_cpu": 58} for at in ("2026-10-19 20:00:00", "2026-11-15 20:00:00",
                                                                "2026-11-15 20:30:00")]
    path = evo_usage.usage_path(storage.DB_PATH)
    path.write_text(json.dumps({"matches": rows}), encoding="utf-8")
    try:
        url = telemetry.STATS_URL
        telemetry.STATS_URL = "http://127.0.0.1:9"  # 连不上
        result = telemetry.send(now=now)
        telemetry.STATS_URL = url
        out["占用：连不上，不算发过"] = not result["ok"] and result["usage"] == 0
        Handler.requests.clear()
        result = telemetry.send(now=now)
        body = Handler.requests[0][1] if Handler.requests else {}
        usage = body.get("usage", [])
        out["占用：没有局、日活要发时也单独发一次，同意以前的不发"] = (
            result["ok"] and result["usage"] == 2 and len(Handler.requests) == 1 and body.get("matches") == []
            and "ping" not in body)
        out["占用：只发说好的几项（没有整台电脑的 CPU、核数、按整台电脑算的 CPU）"] = (
            len(usage) == 2 and all(set(u) == USAGE_KEYS for u in usage)
            and usage[0]["cpu_core"] == 14.4 and usage[0]["memory"] == 212 and usage[0]["memory_peak"] == 236
            and usage[0]["minutes"] == 18.5 and usage[0]["day"] == "2026-11-15" and usage[0]["version"] == "0.5.8")
        out["占用：编号是一串乱码，每局不一样"] = (
            all(re.fullmatch(r"[0-9a-f]{20}", u["k"]) for u in usage) and len({u["k"] for u in usage}) == 2)
        Handler.requests.clear()
        out["占用：发过的不再发，不联网"] = telemetry.send(now=now)["usage"] == 0 and not Handler.requests
        rows.append({**rows[-1], "at": "2026-11-15 21:00:00"})
        path.write_text(json.dumps({"matches": rows}), encoding="utf-8")
        Handler.requests.clear()
        telemetry.send(now=now)
        out["占用：新的一局只发它"] = [len(b.get("usage", [])) for _, b, _ in Handler.requests] == [1]
    finally:
        path.unlink(missing_ok=True)
    return out


def daily_checks(conn):
    """每天的使用情况、电脑和设置（2026-11-30）：本机按天累加，过完的日子跟下一份日活一起发，服务器说收下了才删。"""
    out = {}
    telemetry.set_consent(False)
    out["没开匿名统计：页面报的时长不记"] = (
        telemetry.add_activity("overview", 30, True) is False and not telemetry.DAILY_PATH.exists())
    telemetry.set_consent(True)
    out["打开匿名统计：从今天起记使用情况"] = app_settings.get(telemetry.DAILY_FROM_KEY) == datetime.now().strftime("%Y-%m-%d")
    for key, value in ((telemetry.SINCE_KEY, "2026-11-01 00:00:00"), (telemetry.DAILY_FROM_KEY, "2026-11-10"),
                       (telemetry.PING_KEY, None), (telemetry.MISSED_KEY, None)):
        app_settings.set_value(key, value)
    d11, d12 = datetime(2026, 11, 11, 21), datetime(2026, 11, 12, 20)
    telemetry.add_activity("overview", 300, True, now=d11)
    telemetry.add_activity("overview", 60, False, now=d11)
    telemetry.add_activity("esports_watch", 600, True, live={"douyu": 540, "bilibili": 60}, jump={"huya": 1}, now=d11)
    telemetry.add_activity("hack", 999, True, live={"Bad Key": 5, "douyu": -3, "twitch": True}, jump="huya", now=d11)
    telemetry.add_activity("settings", 100000, True, now=d12)  # 一次报太多秒：不算秒数，打开次数照记
    stored = json.loads(telemetry.DAILY_PATH.read_text(encoding="utf-8"))
    out["本机按天累加：页面 [秒数, 打开次数]、看直播各平台的秒数、跳到浏览器的次数"] = stored.get("2026-11-11") == {
        "pages": {"overview": [360, 1], "esports_watch": [600, 1]}, "live": {"douyu": 540, "bilibili": 60}, "jump": {"huya": 1}}
    out["不认识的页面、写法不对的平台、负数和不是数字的不记；一次报太多秒的不算秒数"] = (
        stored.get("2026-11-12") == {"pages": {"settings": [0, 1]}})
    ids = [add_match(conn, "2026-11-11 21:30:00", survival_time=1200),  # 开局 21:10
           add_match(conn, "2026-11-12 00:10:00", survival_time=1500),  # 开局是前一天 23:45
           add_match(conn, "2026-11-12 20:00:00"),  # 没有存活时间：按结束时间
           add_match(conn, "2026-11-09 20:00:00", survival_time=600),  # 开始记以前的日子：不发开局时段
           add_match(conn, "2026-11-13 10:00:00", survival_time=600)]  # 今天：还没过完，不发

    Handler.new_server, Handler.requests[:] = False, []
    result = telemetry.send(now=datetime(2026, 11, 13, 12))
    body = Handler.requests[0][1]
    daily = {d["day"]: d for d in body.get("daily", [])}
    out["跟今天的日活一起发过完的日子（第一个请求里），一天一份，只有说好的几项"] = (
        set(daily) == {"2026-11-11", "2026-11-12"} and all(set(d) == DAILY_KEYS for d in daily.values())
        and "ping" in body and all("daily" not in b for _, b, _ in Handler.requests[1:]))
    out["开局时段：结束时间减去存活时间，按开局的日期和小时算"] = (
        daily["2026-11-11"]["hours"] == {"21": 1, "23": 1} and daily["2026-11-12"]["hours"] == {"20": 1})
    out["使用情况原样发出去（页面名和秒数，看直播只有平台）"] = (
        daily["2026-11-11"]["live"] == {"douyu": 540, "bilibili": 60} and daily["2026-11-11"]["pages"]["overview"] == [360, 1])
    text = json.dumps(body, ensure_ascii=False)
    out["电脑和设置里没有游戏名、ID、路径"] = not any(s in text for s in SECRETS) and "\\\\" not in json.dumps(body["profile"])
    out["老的服务器（回答里没有 daily）：不算发过，本机的留着"] = (
        result["ok"] and result["daily"] == 0 and app_settings.get(telemetry.DAILY_DONE_KEY) is None
        and "2026-11-11" in json.loads(telemetry.DAILY_PATH.read_text(encoding="utf-8")))
    Handler.requests.clear()
    telemetry.send(now=datetime(2026, 11, 13, 13))
    out["今天的日活发过了：使用情况不单独联网"] = not Handler.requests

    Handler.new_server = True
    result = telemetry.send(now=datetime(2026, 11, 14, 12))
    days = [d["day"] for _, b, _ in Handler.requests for d in b.get("daily", [])]
    left = json.loads(telemetry.DAILY_PATH.read_text(encoding="utf-8")) if telemetry.DAILY_PATH.exists() else {}
    out["第二天、新的服务器：上次没收下的和昨天的一起发，收下了就记下、本机删掉"] = (
        days == ["2026-11-11", "2026-11-12", "2026-11-13"] and result["daily"] == 3
        and app_settings.get(telemetry.DAILY_DONE_KEY) == "2026-11-13" and not any(d <= "2026-11-13" for d in left))
    Handler.requests.clear()
    telemetry.send(now=datetime(2026, 11, 15, 12))
    out["收下过的日子不再发"] = all("daily" not in b for _, b, _ in Handler.requests)

    telemetry.set_consent(False)
    out["关掉匿名统计：本机攒着的使用情况删掉"] = not telemetry.DAILY_PATH.exists()
    for match_id in ids:
        storage.delete_match(conn, match_id)
    return out


def profile_checks():
    """电脑和设置：pc_info 读的配置、游戏语言、时区、几个功能开关、问卷的答案。"""
    out = {}
    profile = telemetry.profile_payload()
    out["电脑和设置：只有说好的几项，内存是档位、刷新率是整数"] = (
        set(profile) == PROFILE_KEYS and (profile["ram_gb"] is None or profile["ram_gb"] in pc_info.RAM_STEPS)
        and (profile["refresh"] is None or isinstance(profile["refresh"], int)) and isinstance(profile["tz"], int))
    out["型号名字整理过（去掉 (R)、(TM)、频率、几核）"] = (
        pc_info.clean_name("Intel(R) Core(TM) i7-8700 CPU @ 3.20GHz") == "Intel Core i7-8700"
        and pc_info.clean_name("AMD Ryzen 7 5800X 8-Core Processor   ") == "AMD Ryzen 7 5800X"
        and pc_info.clean_name("  ") is None)
    out["内存档位：不超过实际大小的最大一档"] = [pc_info.ram_step(x) for x in (3, 7.8, 16, 20, 31.8, 200)] == [4, 8, 16, 16, 32, 128]
    out["显卡：专用显存最多的那块（双显卡笔记本选独显）"] = pc_info.main_gpu(
        [("AMD Radeon(TM) Graphics", 512 << 20), ("NVIDIA GeForce RTX 4060 Laptop GPU", 8 << 30)]) \
        == "NVIDIA GeForce RTX 4060 Laptop GPU" and pc_info.main_gpu([]) is None
    logs = storage.DB_PATH.parent / "lang-logs"
    logs.mkdir(exist_ok=True)
    (logs / "evo.log").write_text("2026-11-30 20:00:00 游戏语言：简体中文（从大厅认出）\n"
                                  "2026-11-30 21:00:00 [21:00:00] 游戏语言：繁體中文（从总结页认出）\n", encoding="utf-8")
    out["自动识别时：游戏语言取日志里最近一次认出的"] = telemetry.detected_language(logs) == "zh-TW"
    (logs / "evo.log").write_text("没有游戏语言\n", encoding="utf-8")
    out["日志里没有：返回 None（发 auto）"] = telemetry.detected_language(logs) is None
    app_settings.set_value("recording_enabled", True)
    app_settings.set_value("recording_strategy", "乱写的")
    profile = telemetry.profile_payload()
    out["录像开着、录制策略（乱写的算 evo）"] = profile["recording"] is True and profile["rec_strategy"] == "evo"
    app_settings.set_value("recording_enabled", None)
    app_settings.set_value("recording_strategy", None)
    for value, want in (("douyin", "douyin"), (telemetry.SKIPPED, None), ("微博", None)):
        app_settings.set_value(telemetry.SOURCE_KEY, value)
        out[f"问卷答案 {value}：发 {want}"] = telemetry.profile_payload()["source"] == want
    out["问卷：只记认识的选项"] = telemetry.set_source("微博") is False and telemetry.set_source("qq") is True
    app_settings.set_value(telemetry.SOURCE_KEY, None)
    return out


def source_panel_checks():
    """总览页顶部的问卷、页面报时长的接口和脚本（2026-11-30）。"""
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    in_app = {"User-Agent": "Mozilla/5.0 EvoApp/1.0"}

    def page(url="/", headers=None):
        return " ".join(client.get(url, headers=headers).get_data(as_text=True).split())

    ask = "你是从哪儿知道 Evo 的？"
    app_settings.set_value("update_auto", False)
    app_settings.set_value(telemetry.SOURCE_KEY, None)
    telemetry.set_consent(False)
    out["问卷：没开匿名统计的不问（2026-11-30 用户定的）"] = ask not in page()
    telemetry.set_consent(True)
    first = page()
    out["问卷：开了匿名统计、没答过，总览页顶部问；别的页面不问"] = ask in first and ask not in page("/matches")
    out["问卷：六个选项一样的普通按钮，加一个跳过"] = all(
        f'<button type="submit" class="btn" name="source" value="{v}">{label}</button>' in first
        for v, label in panel_app.SOURCE_LABELS) and 'value="skip">跳过</button>' in first and "btn-primary" not in \
        first.split('id="h-ask-source"')[1].split("</section>")[0]
    app_settings.set_value(telemetry.CONSENT_KEY, None)
    out["问卷：前面的提问（匿名统计）还没答时先不问"] = ask not in page() and "愿意发送匿名的对局数据" in page()
    telemetry.set_consent(True)
    got = " ".join(client.post("/settings/telemetry/source", data={"token": token, "source": "xiaoheihe", "next": "/"},
                               follow_redirects=True).get_data(as_text=True).split())
    out["点了一个选项：记下答案、说谢谢、不再问"] = (
        app_settings.get(telemetry.SOURCE_KEY) == "xiaoheihe" and "谢谢" in got and ask not in got)
    app_settings.set_value(telemetry.SOURCE_KEY, None)
    client.post("/settings/telemetry/source", data={"token": token, "source": "skip", "next": "/"})
    out["跳过：不再问"] = app_settings.get(telemetry.SOURCE_KEY) == telemetry.SKIPPED and ask not in page()
    app_settings.set_value(telemetry.SOURCE_KEY, None)
    client.post("/settings/telemetry/source", data={"token": token, "source": "微博", "next": "/"})
    out["不认识的答案不记"] = app_settings.get(telemetry.SOURCE_KEY) is None
    out["问卷没带口令：拒绝"] = client.post("/settings/telemetry/source", data={"source": "qq"}).status_code == 403

    script = "evo-act-page"
    out["页面时长的脚本：只在 Evo 窗口里、开了匿名统计时有"] = (
        script in page("/", in_app) and script not in page("/") and '"stats_all"' in page("/stats?view=all", in_app))
    telemetry.set_consent(False)
    out["没开匿名统计：Evo 窗口里也没有这段脚本"] = script not in page("/", in_app)
    telemetry.set_consent(True)
    telemetry.clear_daily()
    r = client.post("/telemetry/activity", data={"token": token, "page": "matches", "seconds": "42", "open": "1",
                                                 "live": json.dumps({"douyu": 30, "youtube": 99}), "jump": "坏的"})
    stored = json.loads(telemetry.DAILY_PATH.read_text(encoding="utf-8"))
    today = stored.get(datetime.now().strftime("%Y-%m-%d"), {})
    out["报时长的接口：记下秒数和打开次数，看直播只认 watch.json 里的平台"] = (
        r.status_code == 204 and today.get("pages") == {"matches": [42, 1]} and today.get("live") == {"douyu": 30})
    out["报时长没带口令：拒绝"] = client.post("/telemetry/activity", data={"page": "matches"}).status_code == 403
    telemetry.set_consent(False)
    return out


def panel_checks(conn):
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]

    def page(url="/"):
        return " ".join(client.get(url).get_data(as_text=True).split())

    def post(url, **form):
        return " ".join(client.post(url, data={"token": token, **form}, follow_redirects=True)
                        .get_data(as_text=True).split())

    ask = "愿意发送匿名的对局数据，帮助改进 Evo 吗？"
    for key in KEYS:
        app_settings.set_value(key, None)
    app_settings.set_value("update_auto", None)
    out["第一次打开：先只问自动检查新版本"] = ask not in page()
    app_settings.set_value("update_auto", False)
    first = page()
    out["回答了以后：顶部问要不要发送匿名统计"] = ask in first and ask in page("/matches")
    out["两个按钮一样的样式（不引导点同意）"] = (
        '<button type="submit" class="btn">同意</button>' in first
        and '<button type="submit" class="btn">不了</button>' in first)
    out["提问里能点进设置页（关闭在那里），不再说能看原样、能删除"] = (
        'class="text-link" href="/settings#stats"' in first and "原样" not in first and "删除已发送" not in first)

    with mock.patch.object(telemetry, "send") as sending:
        got = post("/settings/telemetry", on="0", next="/")
        out["点\"不了\"：不发送，不再问，提示以后可以在设置里打开"] = (
            telemetry.consent() is False and ask not in got and "以后可以在" in got and not sending.called)
        settings = page("/settings")
        out["设置页：匿名统计一栏，开关关着，写着不发送"] = (
            '<h2 id="h-stats">匿名统计</h2>' in settings
            and 'aria-checked="false" aria-labelledby="stats-name"' in settings and "已关闭：不发送任何数据" in settings)
        out["设置页的说明：Evo 会将数据用于改进识别（不写\"打开后，Evo ……\"）"] = (
            "Evo 会将数据用于改进识别" in settings and "打开后，Evo" not in settings)
        got = post("/settings/telemetry", on="1", next="/settings")
        out["设置页打开：同意、马上在后台发一次、开关开着"] = (
            telemetry.consent() is True and sending.called
            and 'aria-checked="true" aria-labelledby="stats-name"' in got and "已开启匿名统计" in got)
        got = post("/settings/telemetry", on="0", next="/settings")
        out["设置页关掉：提示不再发送，不再提删除"] = (
            telemetry.consent() is False and "已关闭匿名统计" in got and "删除" not in got.split("已关闭匿名统计")[1][:40])
        telemetry.set_consent(True)

    app_settings.set_value(telemetry.LAST_KEY, {"ok": True, "matches": 3, "ping": True, "error": None,
                                                "at": "2026-10-21 21:00"})
    settings = page("/settings")
    stats = settings.split('<h2 id="h-stats">')[1].split("</section>")[0]
    out["开着时：只有开关和说明，不显示从什么时候起、已发送几局、上次发送"] = (
        'aria-checked="true" aria-labelledby="stats-name"' in stats and "已发送" not in stats
        and "上次" not in stats and "起的对局" not in stats and "已关闭：不发送任何数据" not in stats)
    out["没有\"查看会发送的内容\"、随机编号、\"关闭并删除已发送的数据\""] = (
        "查看会发送的内容" not in settings and "随机编号" not in settings
        and app_settings.get(telemetry.ID_KEY) not in settings and "关闭并删除已发送的数据" not in settings)
    out["删除的地址已经去掉"] = client.post("/settings/telemetry/delete", data={"token": token}).status_code == 404
    out["关于 Evo：不再写'全本地'（2026-10-24 用户决定：不强调不联网）"] = (
        "关于 Evo" in settings and "全本地" not in settings and "会联网" not in settings)

    out["没带口令：拒绝"] = client.post("/settings/telemetry", data={"on": "1"}).status_code == 403
    return out


def main():
    print("匿名统计（同意了才发、只发说好的几项、日活、重发改过的局、Evo 的占用、连不上、面板的提问和设置页）")
    server, base = start_server()
    url = telemetry.STATS_URL
    telemetry.STATS_URL = base  # 绝不连到真正的统计服务器
    panel_app.app.config["DB"] = storage.DB_PATH
    conn = storage.connect()
    try:
        checks = {**send_checks(conn), **usage_checks(), **daily_checks(conn), **profile_checks(),
                  **source_panel_checks(), **panel_checks(conn)}
    finally:
        conn.close()
        telemetry.STATS_URL = url
        server.shutdown()
        for key in KEYS:
            app_settings.set_value(key, None)
        app_settings.set_value("update_auto", None)
        telemetry.SENT_PATH.unlink(missing_ok=True)
        telemetry.DAILY_PATH.unlink(missing_ok=True)
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
