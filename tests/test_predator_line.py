"""总览页的猎杀线（predator_line.py、panel/templates/_predator.html，2026-12-01 用户决定，反馈版 #49）。
不用截图，不联网：统计服务器由本机的小服务器冒充。

- 谁能看到（用户定的）：钻石、大师、猎杀者的账号没问过时出现卡片、先问一句（不联网）；没到钻石的不出现，在设置页打开；
  点"显示"才下载，点"不用了"卡片就没了。打开以后所有账号都显示
- 下载的只有 GET /v1/predator（不带编号、战绩）；页面本身不等网络，还没下载过写"正在获取…"，由页面上的脚本下载
- 卡片：PC 猎杀线、比昨天（20–28 小时前的点）、离猎杀线还差多少（本机按段位算）、最近每天涨了多少（北京时间早上 5 点分天，
  只算这个排位赛段的）、大师和猎杀者的人数；不到 750 人时写"上了大师就是猎杀者"
- RP 走势图快到猎杀线时画一条"猎杀线"虚线
- 服务器出错、格式不对、连不上：写原因，不覆盖存着的
- "全部账号"时有一个账号到了钻石就出现，不算还差多少；没有对局时也显示

运行：python tests/test_predator_line.py
"""

import http.server
import json
import os
import re
import threading
import time
from datetime import datetime, timezone

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import panel_app
import panel_charts
import predator_line
import seasons
import storage
import telemetry

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连
NOW = int(datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc).timestamp())  # 测试里"现在"（秒）：在第 31 赛季上半赛段里
STEP = 9  # 服务器给的点：每小时涨 9 分（一天 216）


def answer(now=NOW, days=10, found=750, val=None):
    """统计服务器的回答（格式见 server/stats/predator.js 的 predator）：最近 days 天每小时一个点，一直在涨。"""
    start = int(now - days * 86400)
    points = [[t, 18000 + (t - start) // 3600 * STEP] for t in range(start, now + 1, 3600)]
    val = points[-1][1] if val is None else val
    return {"v": 1, "pc": {"val": val, "found": found, "masters": 3564, "updated": now - 60}, "points": points,
            "fetched": now - 30, "now": now}


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # 收到的请求：(路径, 请求头)
    status = 200
    body = json.dumps(answer(int(time.time()))).encode("utf-8")
    entered = None
    release = None

    def do_GET(self):  # noqa: N802
        self.requests.append((self.path, dict(self.headers)))
        entered, release = self.entered, self.release
        if entered is not None:
            entered.set()
        if release is not None:
            release.wait(10)
        data = self.body if self.status == 200 else b'{"ok": false, "error": "not ready"}'
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def card(page):
    """页面上的猎杀线卡片（没有返回 ""）。"""
    found = re.search(r'<section class="card predator-card[^"]*".*?</section>', page, re.S)
    return found.group(0) if found else ""


def text(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def make_db(name, lobby):
    """一个数据库：一局排位，加上大厅读数 lobby（[(玩家名, 段位, 段, 段内进度), …]）。"""
    path = storage.DB_PATH.parent / name
    path.unlink(missing_ok=True)
    conn = storage.connect(path)
    for i, (player, tier, division, progress) in enumerate(lobby):
        storage.insert_match(conn, {"ended_at": f"2026-11-2{i} 20:00:00", "player_name": player, "placement": 3,
                                    "legend": "恶灵", "mode": "ranked"})
        storage.save_lobby(conn, {"read_at": f"2026-11-2{i} 21:30:00", "player_name": player, "rank_tier": tier,
                                  "rank_division": division, "rank_progress": progress})
    conn.close()
    return path


def checks():
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    master_db = panel_app.app.config["DB"]

    def overview(db=None):
        if db is not None:
            panel_app.app.config["DB"] = db
        try:
            return client.get("/").get_data(as_text=True)
        finally:
            panel_app.app.config["DB"] = master_db

    # ---- 还没问过：钻石以上问一句，没到钻石的不出现；都不联网 ----
    app_settings.set_value(predator_line.SETTING_KEY, None)
    predator_line.CACHE_PATH.unlink(missing_ok=True)
    Handler.requests.clear()
    asked = overview()
    diamond = overview(make_db("predator-diamond.db", [("Me", "钻石", "II", 400)]))
    plat = overview(make_db("predator-plat.db", [("Me", "白金", "I", 300)]))
    not_yet = client.post("/predator/refresh", data={"token": token}).get_json()
    out["还没问过：大师的账号出现卡片，只问一句（显示 / 不用了），没有下载的脚本，不联网"] = (
        "显示 PC 猎杀线（排位第 750 名的分数）" in card(asked)
        and re.search(r'name="on" value="1">\s*<input type="hidden" name="next" value="/">\s*<button[^>]*>显示', card(asked))
        and re.search(r'name="on" value="0">.*?>不用了</button>', card(asked), re.S)
        and "/predator/refresh" not in asked and not not_yet["ok"] and not Handler.requests)
    out["还没问过：钻石的账号也问；白金的账号没有卡片（用户定的：钻石以上默认出现）"] = (
        "显示 PC 猎杀线" in card(diamond) and "predator-card" not in plat)
    settings = client.get("/settings").get_data(as_text=True)
    out["设置页\"常规\"里有开关\"总览页显示猎杀线\"，还没问过时是关的"] = (
        re.search(r'id="predator-name">总览页显示猎杀线</div>.*?aria-checked="false"', settings, re.S) is not None
        and settings.index('id="h-general"') < settings.index('id="predator-name"') < settings.index('id="h-sounds"'))

    reply = client.post("/settings/predator", data={"token": token, "on": "1", "next": "/"})
    first = overview()
    out["点了\"显示\"：回到总览页；还没下载过写\"正在获取…\"，页面上的脚本马上下载（页面本身不等网络）"] = (
        reply.status_code == 302 and reply.headers["Location"].endswith("/") and predator_line.enabled()
        and 'data-fetch="1"' in card(first) and "正在获取…" in card(first) and "/predator/refresh" in first
        and not Handler.requests)
    out["卡片在左边一列\"最近对局\"下面、放链接的\"关注我\"上面（用户 2026-12-01 定的）"] = (
        re.search(r'<div class="ov-main">.*?aria-label="最近对局".*?<section class="card predator-card".*?aria-label="关注我', first, re.S)
        is not None)
    out["卡片上没有跳到别的网站的链接"] = "apexlegendsstatus.com" not in card(first) and "<a " not in card(first)
    out["打开以后：白金的账号也显示（在设置页打开就是给没到钻石的人用的）"] = (
        "predator-card" in overview(make_db("predator-plat.db", [("Me", "白金", "I", 300)])))

    # ---- 下载 ----
    # 页面按电脑现在的时间画，测试的点是最近 10 天的。赛季表换成测试自己的：用 config/seasons.json 的话，
    # 换赛段、换赛季以后的十来天，赛段开始以前的点不画（本来就该这样），测试过不过就看今天是几号
    Handler.requests.clear()
    real_meta = seasons.SEASON_META
    try:
        seasons.SEASON_META = {}  # 这 10 天里没有换赛段
        result = client.post("/predator/refresh", data={"token": token}).get_json()
        # 10 分钟前刚换赛段（2026-12-15 18:00Z Split 2 开始时碰上的）
        seasons.SEASON_META = {31: {"start": 1, "split2_start": int(time.time()) - 600, "end": None, "end_estimated": True}}
        new_split = card(overview())
    finally:
        seasons.SEASON_META = real_meta
    saved = predator_line.cached()
    out["下载：只有 GET /v1/predator，不带编号；存进数据文件夹"] = (
        result["ok"] and [r[0] for r in Handler.requests] == ["/v1/predator"]
        and Handler.requests[0][1].get("User-Agent") == f"Evo/{storage.APP_VERSION}"
        and saved is not None and saved["pc"]["masters"] == 3564 and len(saved["points"]) > 200)
    shown = text(result["html"])
    val = answer(int(time.time()))["pc"]["val"]
    out[f"卡片上：PC 猎杀线 {val:,}、比昨天 +216、还差多少（按大厅的 17,234 分算）、每天涨了多少、人数"] = (
        f"PC 猎杀线 {val:,}" in shown and "比昨天 +216" in shown
        and f"离猎杀线还差 {val - 17234:,}" in shown and "17,234 分算" in shown
        and "每天涨了多少" in shown and "近 7 天平均每天 +216" in shown and "猎杀线是 PC 排位第 750 名的分数 · 大师和猎杀者共 3,564 人" in shown
        and 'data-fetch="1"' not in result["html"] and "data-fetched=" in result["html"])
    bars = re.findall(r'<span class="predator-bar([^"]*)"', result["html"])
    out[f"小柱状图：14 格，最右边是今天（淡一些），悬停写日期和涨了多少；读屏软件念得出（{len(bars)} 格）"] = (
        len(bars) == predator_line.DAYS_SHOWN and "is-today" in bars[-1]
        and re.search(r'title="今天：\+\d+（[\d,]+）"', result["html"]) is not None
        and 'role="img" aria-label="最近每天猎杀线的变化：' in result["html"])
    out["刚换赛段：猎杀线照样显示，上个赛段的每天涨了多少不画"] = (
        f"PC 猎杀线 {val:,}" in text(new_split) and "predator-bar" not in new_split and "近 7 天平均" not in new_split)
    out["下载以后总览页不再自动下载（30 分钟内）"] = 'data-fetch="1"' not in card(overview())

    # ---- 算出来的（固定的时间） ----
    cache = {"fetched": NOW - 60, "pc": answer()["pc"], "points": answer()["points"]}
    view = predator_line.view(cache, ("大师", None, 1234, "2026-12-10 12:30:00"), now=NOW)
    out["比昨天：和 24 小时前的点比（+216）"] = view["vs"] == "+216" and view["vs_class"] == "good"
    out["大师的分数写成超出 16000 的部分（1234）也算对：还差 = 猎杀线 − 17234"] = (
        view["gap"]["kind"] == "below" and view["gap"]["text"] == f"{answer()['pc']['val'] - 17234:,}")
    out["每天涨了多少：最近 14 天，每天 +216"] = (
        len(view["days"]) == 10 and all(d["delta"] == "+216" for d in view["days"][1:-1]) and view["days"][-1]["today"])
    above = predator_line.view(cache, ("Apex 猎杀者", None, 20500, "2026-12-10 12:30:00"), now=NOW)
    under = predator_line.view(cache, ("Apex 猎杀者", None, 19000, "2026-12-10 12:30:00"), now=NOW)
    out["猎杀者：高出多少；分数比猎杀线低（猎杀线涨上去了）写\"猎杀者\"，不写还差"] = (
        above["gap"]["kind"] == "above" and above["gap"]["text"] == f"+{20500 - answer()['pc']['val']:,}"
        and under["gap"]["kind"] == "above" and under["gap"]["text"] is None)
    out["没读到段位：还差写\"—\"；\"全部账号\"不算还差"] = (
        predator_line.view(cache, None, now=NOW)["gap"]["kind"] == "unknown"
        and predator_line.view(cache, {"all": True}, now=NOW)["gap"]["kind"] == "all")
    fresh = {**cache, "points": answer(days=0.5)["points"]}
    young = predator_line.view(fresh, None, now=NOW)
    out["服务器刚开始记（不到一天）：比昨天\"暂时没有\"，走势写从哪天开始记"] = (
        young["vs"] is None and young["days"] == [] and young["since"] == "12-10")
    few = predator_line.view({**cache, "pc": {**cache["pc"], "found": -1, "val": 16000, "masters": 600}}, None, now=NOW)
    out["大师和猎杀者不到 750 人：写\"上了大师就是猎杀者\"，走势图里不画猎杀线（和大师那条重合）"] = (
        few["few"] and predator_line.chart_line(few) is None and predator_line.chart_line(view) == (answer()["pc"]["val"], "猎杀线"))
    out["30 分钟内不再下载，过了就下载"] = (
        not predator_line.stale({"fetched": NOW - 1700}, NOW) and predator_line.stale({"fetched": NOW - 1800}, NOW)
        and not predator_line.stale({"fetched": NOW + 0.5}, NOW)  # 刚下载完（取整以后差零点几秒）
        and predator_line.stale(None, NOW))

    def utc(*args):
        return int(datetime(*args, tzinfo=timezone.utc).timestamp())

    out["一天从北京时间早上 5 点（UTC 21:00）算起，和服务器一样"] = (
        predator_line.day_key(utc(2026, 11, 30, 20, 59)) == "2026-11-30" and predator_line.day_key(utc(2026, 11, 30, 21)) == "2026-12-01")
    meta = {31: {"start": utc(2026, 11, 3, 18), "split2_start": utc(2026, 12, 15, 18), "end": None, "end_estimated": True}}
    split = predator_line.split_start(utc(2026, 12, 20), meta)
    reset = [[utc(2026, 12, 13, 12), 24000], [utc(2026, 12, 14, 12), 24300], [utc(2026, 12, 16, 12), 16100],
             [utc(2026, 12, 17, 12), 16400]]
    cut = predator_line.daily(reset, 16500, now=utc(2026, 12, 18, 12), since=split)
    out["换赛段（猎杀线重置）：走势只算新赛段的，不画那一下大跌"] = (
        split == utc(2026, 12, 15, 18) and predator_line.split_start(utc(2026, 12, 1), meta) == utc(2026, 11, 3, 18)
        and [d["delta"] for d in cut] == [300, 100])

    # ---- RP 走势图 ----
    def rows(*scores):
        return [{"rank_tier": "大师", "rank_division": None, "rank_progress": s, "ended_at": f"2026-12-0{i + 1} 20:00:00"}
                for i, s in enumerate(scores)]

    near = panel_charts.rp_chart(rows(20000, 20300, 20500), (), (20661, "猎杀线"))
    far = panel_charts.rp_chart(rows(17000, 17300, 17500), (), (20661, "猎杀线"))
    out["RP 走势图：快到猎杀线时画\"猎杀线\"虚线，离得远不画"] = (
        [l["name"] for l in near["lines"]] == ["猎杀线"] and far["lines"] == [])

    # ---- 下载不成 ----
    before = predator_line.CACHE_PATH.read_text(encoding="utf-8")
    Handler.status = 503
    failed = client.post("/predator/refresh", data={"token": token}).get_json()
    Handler.status = 200
    out["服务器出错：写明原因，不覆盖存着的，照样显示存着的"] = (
        not failed["ok"] and "503" in failed["error"] and "没取到最新的猎杀线" in failed["html"]
        and f"{val:,}" in failed["html"] and predator_line.CACHE_PATH.read_text(encoding="utf-8") == before)
    good = Handler.body
    Handler.body = b"Error: API key doesn't exist !"
    not_json = predator_line.fetch()
    Handler.body = json.dumps({**answer(), "v": 2}).encode("utf-8")
    new_format = predator_line.fetch()
    Handler.body = json.dumps({"v": 1, "pc": {"val": "很多"}}).encode("utf-8")
    bad_val = predator_line.fetch()
    Handler.body = good
    out["格式不对（不是 JSON、不认识的版本、分数不是数字）：不存"] = (
        not not_json["ok"] and not new_format["ok"] and not bad_val["ok"]
        and predator_line.CACHE_PATH.read_text(encoding="utf-8") == before)
    url = telemetry.STATS_URL
    telemetry.STATS_URL = "http://127.0.0.1:9"  # 没有服务器的端口
    offline = predator_line.fetch()
    telemetry.STATS_URL = url
    out["连不上：写明连不上"] = not offline["ok"] and "连不上" in offline["error"]

    # ---- 全部账号、没有对局 ----
    both = make_db("predator-both.db", [("Me", "大师", None, 1234), ("Alt", "黄金", "II", 100)])
    panel_app.app.config["DB"] = both
    try:
        with client.session_transaction() as s:
            s["account"] = "all"
        all_page = client.get("/").get_data(as_text=True)
        with client.session_transaction() as s:
            s.pop("account", None)
    finally:
        panel_app.app.config["DB"] = master_db
    app_settings.set_value(predator_line.SETTING_KEY, None)
    all_ask = card(overview(both))  # 没问过：看的是最近玩过的账号（黄金）——没有卡片
    app_settings.set_value(predator_line.SETTING_KEY, True)
    out["\"全部账号\"：卡片照样显示，还差多少写\"段位按账号分开\""] = (
        "猎杀线" in card(all_page) and "段位按账号分开" in card(all_page))
    out["没问过、看的是黄金的小号：没有卡片"] = all_ask == ""
    empty = storage.DB_PATH.parent / "predator-empty.db"
    empty.unlink(missing_ok=True)
    storage.connect(empty).close()
    no_games = overview(empty)
    out["没有对局时也显示（打开了的话），还差写\"还没读到这个账号的段位分数\""] = (
        "还没有任何对局记录" in no_games and "还没读到这个账号的段位分数" in card(no_games))

    # ---- 并发刷新不持锁且合并请求 ----
    entered, release = threading.Event(), threading.Event()
    Handler.requests.clear()
    Handler.entered, Handler.release = entered, release
    lock_free = False
    results = []
    threads = []
    try:
        leader = threading.Thread(target=lambda: results.append(predator_line.fetch()))
        leader.start()
        threads.append(leader)
        if entered.wait(5):
            lock_free = predator_line._lock.acquire(blocking=False)
            if lock_free:
                predator_line._lock.release()
            for _ in range(3):
                t = threading.Thread(target=lambda: results.append(predator_line.fetch()))
                t.start()
                threads.append(t)
            time.sleep(0.05)
    finally:
        release.set()
        for t in threads:
            t.join(5)
        Handler.entered = Handler.release = None
    tmps = list(predator_line.CACHE_PATH.parent.glob(f"{predator_line.CACHE_PATH.name}*.tmp"))
    out["网络阻塞期间不持锁"] = lock_free
    out["并发刷新合并为单次请求、返回独立副本且无临时文件残留"] = (
        len(Handler.requests) == 1 and len(results) == 4
        and all(r == {"ok": True, "error": None} for r in results)
        and len({id(r) for r in results}) == 4 and not tmps)

    saved_before = predator_line.CACHE_PATH.read_text(encoding="utf-8")
    entered, release = threading.Event(), threading.Event()
    Handler.requests.clear()
    Handler.status = 503
    Handler.entered, Handler.release = entered, release
    err_results = []
    err_threads = []
    try:
        leader = threading.Thread(target=lambda: err_results.append(predator_line.fetch()))
        leader.start()
        err_threads.append(leader)
        if entered.wait(5):
            for _ in range(3):
                t = threading.Thread(target=lambda: err_results.append(predator_line.fetch()))
                t.start()
                err_threads.append(t)
            time.sleep(0.05)
    finally:
        release.set()
        for t in err_threads:
            t.join(5)
        Handler.entered = Handler.release = None
        Handler.status = 200
    recovered = predator_line.fetch()
    out["并发异常不死锁、不覆盖有效缓存且后续刷新正常恢复"] = (
        all(not t.is_alive() for t in err_threads) and len(Handler.requests) == 2
        and len(err_results) == 4 and all(r["ok"] is False and "503" in r["error"] for r in err_results)
        and predator_line.CACHE_PATH.read_text(encoding="utf-8") == saved_before and recovered == {"ok": True, "error": None})

    # ---- 不要了、设置页的开关 ----
    settings = client.get("/settings").get_data(as_text=True)
    out["打开以后设置页的开关是开的"] = re.search(r'id="predator-name">.*?aria-checked="true"', settings, re.S) is not None
    client.post("/settings/predator", data={"token": token, "on": "0", "next": "/"})
    Handler.requests.clear()
    off_page = overview()
    off_refresh = client.post("/predator/refresh", data={"token": token}).get_json()
    out["点了\"不用了\"（或在设置页关掉）：大师的账号也没有卡片、没有下载的脚本，不联网"] = (
        not predator_line.enabled() and "predator-card" not in off_page and "/predator/refresh" not in off_page
        and not off_refresh["ok"] and not Handler.requests)
    back = client.post("/settings/predator", data={"token": token, "on": "1", "next": "/settings"})
    out["在设置页再打开：回到设置页，总览页又显示"] = (
        back.headers["Location"].endswith("/settings") and predator_line.enabled() and "predator-card" in overview())
    out["没带口令：下载被拒绝"] = client.post("/predator/refresh").status_code == 403
    return out


def main():
    print("总览页的猎杀线（谁能看到、先问再联网、下载、比昨天、还差多少、每天的走势、连不上、设置页的开关）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url, db = telemetry.STATS_URL, panel_app.app.config["DB"]
    telemetry.STATS_URL = f"http://127.0.0.1:{server.server_address[1]}"  # 绝不连到真正的统计服务器
    app_settings.set_value("update_auto", False)  # 免得页面顶部问要不要自动检查
    panel_app.app.config.update(DB=make_db("predator-test.db", [("Me", "大师", None, 1234)]), TESTING=True)
    try:
        result = checks()
    finally:
        telemetry.STATS_URL, panel_app.app.config["DB"] = url, db
        server.shutdown()
        for key in (predator_line.SETTING_KEY, "update_auto"):
            app_settings.set_value(key, None)
        predator_line.CACHE_PATH.unlink(missing_ok=True)
    return report(result)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
