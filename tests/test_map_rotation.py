"""总览页的地图轮换（map_rotation.py、panel/templates/_maps.html）。不用截图，不联网：统计服务器由本机的小服务器冒充。

- 先问（2026-10-28 用户决定：隐私说明承诺过、代码签名也要求）：还没问过时卡片上只问一句，不联网；点"显示"才下载，
  点"不用了"卡片就没了。打开以后，页面本身不等网络：还没下载过写"正在获取…"，由页面上的脚本马上下载（POST /maps/refresh）
- 下载的只有 GET /v1/maps（不带编号、战绩）；英文名换成简体（config/rotation.json），查不到的照写英文；
  轮换模式写玩法 + 地图；电脑时钟和服务器差多少，倒计时按服务器的时间算
- 现在这张过了点就当下一张在打，要重新下载；两张都过了点写"—"；服务器没给的模式不反复下载
- 服务器出错、格式不对：写原因，不覆盖存着的
- 设置页"常规"里能随时开关（没问过显示成关）
- 卡片在"最近对局"上面（左边一列），六维图那一列不动；没有对局时也显示
- 往后 48 小时的时间表（2026-12-04，反馈版 #41，用户选的 C 版日历）：服务器给了才有按钮和弹窗；今天 / 明天 / 后天三页，
  块一张接一张、位置按时间算；"明天这个时候"；Split、赛季更新的时刻截断；不写"以后的先不排"（用户要求）；老的回答、存着的老文件照样能用

运行：python tests/test_map_rotation.py
"""

import http.server
import json
import os
import re
import threading
import time

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import map_rotation
import panel_app
import storage
import telemetry

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连
NOW = 1_800_000_000  # 测试里"电脑现在的时间"（秒）
SKEW = 120  # 服务器比电脑快 2 分钟


def answer(now=NOW + SKEW, ltm=True):
    """统计服务器的回答（格式见 server/stats/worker.js 的 maps）。"""
    modes = {
        "pubs": {"current": {"map": "Storm Point", "code": "storm_point_rotation", "event": None, "start": now - 600,
                             "end": now + 3000},
                 "next": {"map": "World's Edge", "code": "worlds_edge_rotation", "event": None, "start": now + 3000,
                          "end": now + 8400}},
        "ranked": {"current": {"map": "Kings Canyon", "code": "kings_canyon_rotation", "event": None, "start": now - 600,
                               "end": now + 47142},
                   "next": {"map": "New Map 2027", "code": "new_map", "event": None, "start": now + 47142,
                            "end": now + 133542}},
    }
    if ltm:
        modes["mixtape"] = {"current": {"map": "Habitat 4", "code": "habitat_tdm", "event": "TDM", "start": now - 60,
                                        "end": now + 511},
                            "next": {"map": "Fragment East", "code": "fragment_control", "event": "Control",
                                     "start": now + 511, "end": now + 1411}}
    return {"v": 1, "now": now, "modes": modes}


def schedule(now, hours=50):
    """服务器给的往后时间表（格式见 server/stats/maps.js）：匹配三张图每张 90 分钟，排位三张每张 4.5 小时，从 now − 600 起。"""
    out = {}
    for key, cycle, minutes in (("pubs", ("Storm Point", "World's Edge", "Kings Canyon"), 90),
                                ("ranked", ("Kings Canyon", "Storm Point", "World's Edge"), 270)):
        t, i, slots = now - 600, 0, []
        while t < now + hours * 3600:
            slots.append({"map": cycle[i % 3], "start": t, "end": t + minutes * 60})
            t, i = t + minutes * 60, i + 1
        out[key] = slots
    return out


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # 收到的请求：(路径, 请求头)
    status = 200
    body = json.dumps(answer()).encode("utf-8")
    entered = None
    release = None

    def do_GET(self):  # noqa: N802
        self.requests.append((self.path, dict(self.headers)))
        entered, release = self.entered, self.release
        if entered is not None:
            entered.set()
        if release is not None:
            release.wait(10)
        data = self.body if self.status == 200 else b'{"ok": false, "error": "no key"}'
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def card(page):
    """总览页上的地图卡片（没有返回 ""）。"""
    found = re.search(r'<section class="card maps-card[^"]*".*?</section>', page, re.S)
    return found.group(0) if found else ""


def slots(html):
    """卡片里每一格的文字（去掉标签、多余空白）。"""
    return [" ".join(re.sub(r"<[^>]+>", " ", s).split())
            for s in re.findall(r'<div class="maps-slot".*?(?=<div class="maps-slot"|</div>\s*(?:<p|</section>))', html, re.S)]


def checks():
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]

    def overview():
        return client.get("/").get_data(as_text=True)

    def refresh(now=None):
        if now is None:
            return client.post("/maps/refresh", data={"token": token}).get_json()
        result = map_rotation.fetch(now=now)
        return {**result, "html": card(overview())}

    # ---- 还没问过：卡片上问一次，不联网 ----
    app_settings.set_value(map_rotation.SETTING_KEY, None)
    map_rotation.CACHE_PATH.unlink(missing_ok=True)
    Handler.requests.clear()
    asked = overview()
    not_yet = client.post("/maps/refresh", data={"token": token}).get_json()
    settings = client.get("/settings").get_data(as_text=True)
    out["还没问过：卡片上问一句（显示 / 不用了），没有下载的脚本，不联网"] = (
        not map_rotation.enabled() and "显示匹配、排位、轮换模式现在的地图和倒计时？" in card(asked)
        and re.search(r'name="on" value="1">\s*<input type="hidden" name="next" value="/">\s*<button[^>]*>显示', asked)
        and re.search(r'name="on" value="0">.*?>不用了</button>', asked, re.S)
        and "/maps/refresh" not in asked and not not_yet["ok"] and not Handler.requests)
    out["设置页\"常规\"里有开关，还没问过时是关的"] = (
        re.search(r'id="maps-name">总览页显示当前地图</div>.*?aria-checked="false"', settings, re.S) is not None
        and settings.index('id="h-general"') < settings.index('id="maps-name"') < settings.index('id="h-sounds"'))
    reply = client.post("/settings/maps", data={"token": token, "on": "1", "next": "/"})
    first = overview()
    out["点了\"显示\"：回到总览页；还没下载过写\"正在获取…\"，页面上的脚本马上下载（页面本身不等网络）"] = (
        reply.status_code == 302 and reply.headers["Location"].endswith("/") and map_rotation.enabled()
        and 'data-fetch="1"' in card(first) and "正在获取…" in card(first) and "/maps/refresh" in first
        and not Handler.requests)
    out["卡片在\"最近对局\"上面、左边那一列；六维图那一列不动"] = (
        re.search(r'<div class="ov-main">\s*<section class="card maps-card".*?aria-label="最近对局".*?</div>\s*'
                  r'(?:\{#.*?#\}\s*)?<div class="ov-side">', first, re.S) is not None)
    out["卡片上没有跳转到别的网站的链接（2026-10-29 用户要求去掉数据来源的链接）"] = (
        "apexlegendsstatus.com" not in card(first) and "<a " not in card(first))

    # ---- 下载 ----
    result = refresh(now=NOW)
    saved = map_rotation.cached()
    out["下载：只有 GET /v1/maps，不带编号；存进数据文件夹，记下服务器比电脑快多少"] = (
        result["ok"] and [r[0] for r in Handler.requests] == ["/v1/maps"]
        and Handler.requests[0][1].get("User-Agent") == f"Evo/{storage.APP_VERSION}"
        and saved is not None and saved["offset"] == SKEW)
    view = map_rotation.view(saved, now=NOW)
    pubs, ranked, mixtape = view["modes"]
    out["匹配：风暴点，还剩 50 分钟（按服务器的时间算），下一张世界尽头"] = (
        (pubs["name"], pubs["title"], pubs["left"], pubs["next"]) == ("匹配", "风暴点", "50:00", "世界尽头")
        and pubs["end"] == NOW + 3000)
    out["排位：诸王峡谷，还剩 13:05:42；下一张是不认识的新图，照写英文"] = (
        (ranked["title"], ranked["left"], ranked["next"]) == ("诸王峡谷", "13:05:42", "New Map 2027"))
    out["轮换模式：写玩法（团队死斗）、下面一行地图（栖息地4）；下一场写玩法 · 地图"] = (
        (mixtape["name"], mixtape["title"], mixtape["sub"], mixtape["left"], mixtape["next"])
        == ("轮换模式", "团队死斗", "栖息地4", "08:31", "控制 · 碎片东部"))
    out["都还没到点：不用重新下载"] = view["fetch"] is False

    # 页面上（用真实时间算：把测试数据挪到现在）
    real = time.time()
    Handler.body = json.dumps(answer(now=int(real))).encode("utf-8")
    result = refresh()
    shown = slots(result["html"])
    out["页面上：三格依次是匹配、排位、轮换模式，地图、还剩多久、下一张；不再自动下载"] = (
        result["ok"] and len(shown) == 3 and shown[0].startswith("匹配 风暴点 还剩") and "下一张： 世界尽头" in shown[0]
        and shown[2].startswith("轮换模式 团队死斗 栖息地4 还剩") and "下一场： 控制 · 碎片东部" in shown[2]
        and 'data-fetch="1"' not in card(overview()))
    out["倒计时用的换图时间（data-end）是电脑上的时间"] = (
        re.search(r'data-end="(\d+)"', result["html"]) is not None
        and abs(int(re.search(r'data-end="(\d+)"', result["html"]).group(1)) - (int(real) + 3000)) <= 1)

    # ---- 过了点 ----
    later = map_rotation.view(saved, now=NOW + 3000 + 5)  # 电脑时间 NOW + 3000 是匹配这张结束的时候，过了 5 秒
    out["现在这张过了点：当作下一张在打（再下一张不知道），要重新下载"] = (
        later["modes"][0]["title"] == "世界尽头" and later["modes"][0]["next"] is None and later["fetch"] is True)
    gone = map_rotation.view(saved, now=NOW + 10_000)
    out["两张都过了点：写\"—\""] = gone["modes"][0]["title"] is None and gone["modes"][2]["title"] is None
    no_ltm = {**saved, "modes": {k: v for k, v in saved["modes"].items() if k != "mixtape"}}
    view = map_rotation.view(no_ltm, now=NOW)
    out["服务器没给某个模式：那一格写\"—\"，不为它反复下载"] = view["modes"][2]["title"] is None and view["fetch"] is False
    out["还剩多久的写法：不到 1 小时不写小时"] = (
        map_rotation.left_text(3725) == "1:02:05" and map_rotation.left_text(59) == "00:59"
        and map_rotation.left_text(-3) == "00:00")
    # 换图的时刻（2026-11-13 用户要求，电脑上的时间）：今天写"20:00"，明天写"明天 01:00"，再往后写日期
    from datetime import datetime
    evening = datetime(2026, 11, 13, 19, 0).timestamp()

    def at(day, hour, minute=0):
        return map_rotation.at_text(datetime(2026, 11, day, hour, minute).timestamp(), now=evening)

    out[f"换图的时刻：今天 20:00、明天 01:00、后天带日期（{at(13, 20)}、{at(14, 1)}、{at(15, 20, 30)}）"] = (
        at(13, 20) == "20:00" and at(14, 1) == "明天 01:00" and at(15, 20, 30) == "11-15 20:30")
    mid = re.search(r'data-end="(\d+)".*?世界尽头</span><span class="maps-at">（<time data-at>([^<]+)</time>）', result["html"],
                    re.S)
    out[f"卡片上：\"下一张：世界尽头（{mid and mid.group(2)}）\"，是倒计时到点的那一刻、电脑上的时间"] = (
        mid is not None and mid.group(2) == map_rotation.at_text(int(mid.group(1)), real))

    # ---- 下载不成 ----
    before = map_rotation.CACHE_PATH.read_text(encoding="utf-8")
    Handler.status = 503
    failed = refresh()
    Handler.status = 200
    out["服务器出错：写明原因（过一会儿自动再试），不覆盖存着的，照样显示存着的"] = (
        not failed["ok"] and "503" in failed["error"] and "没取到最新的地图轮换" in failed["html"]
        and "风暴点" in failed["html"] and map_rotation.CACHE_PATH.read_text(encoding="utf-8") == before)
    good = Handler.body
    Handler.body = b"Error: API key doesn't exist !"
    not_json = map_rotation.fetch()
    Handler.body = json.dumps({"v": 2, "now": 1, "modes": {}}).encode("utf-8")
    new_format = map_rotation.fetch()
    Handler.body = good
    out["格式不对（不是 JSON、不认识的版本）：不存"] = (
        not not_json["ok"] and not new_format["ok"] and map_rotation.CACHE_PATH.read_text(encoding="utf-8") == before)
    url = telemetry.STATS_URL
    telemetry.STATS_URL = "http://127.0.0.1:9"  # 没有服务器的端口
    offline = map_rotation.fetch()
    telemetry.STATS_URL = url
    out["连不上：写明连不上"] = not offline["ok"] and "连不上" in offline["error"]

    # ---- 没有对局 ----
    db = panel_app.app.config["DB"]
    empty = storage.DB_PATH.parent / "maps-empty.db"
    empty.unlink(missing_ok=True)
    storage.connect(empty).close()
    panel_app.app.config["DB"] = empty
    no_games = overview()
    panel_app.app.config["DB"] = db
    out["没有对局时也显示地图"] = "还没有任何对局记录" in no_games and "风暴点" in card(no_games)

    schedule_checks(out, client, overview, refresh)
    fill_checks(out, client)

    # ---- 并发刷新不持锁且合并请求 ----
    entered, release = threading.Event(), threading.Event()
    Handler.requests.clear()
    Handler.entered, Handler.release = entered, release
    lock_free = False
    results = []
    threads = []
    try:
        leader = threading.Thread(target=lambda: results.append(map_rotation.fetch()))
        leader.start()
        threads.append(leader)
        if entered.wait(5):
            lock_free = map_rotation._lock.acquire(blocking=False)
            if lock_free:
                map_rotation._lock.release()
            for _ in range(3):
                t = threading.Thread(target=lambda: results.append(map_rotation.fetch()))
                t.start()
                threads.append(t)
            time.sleep(0.05)
    finally:
        release.set()
        for t in threads:
            t.join(5)
        Handler.entered = Handler.release = None
    tmps = list(map_rotation.CACHE_PATH.parent.glob(f"{map_rotation.CACHE_PATH.name}*.tmp"))
    out["网络阻塞期间不持锁"] = lock_free
    out["并发刷新合并为单次请求、返回独立副本且无临时文件残留"] = (
        len(Handler.requests) == 1 and len(results) == 4
        and all(r == {"ok": True, "error": None} for r in results)
        and len({id(r) for r in results}) == 4 and not tmps)

    saved_before = map_rotation.CACHE_PATH.read_text(encoding="utf-8")
    entered, release = threading.Event(), threading.Event()
    Handler.requests.clear()
    Handler.status = 503
    Handler.entered, Handler.release = entered, release
    err_results = []
    err_threads = []
    try:
        leader = threading.Thread(target=lambda: err_results.append(map_rotation.fetch()))
        leader.start()
        err_threads.append(leader)
        if entered.wait(5):
            for _ in range(3):
                t = threading.Thread(target=lambda: err_results.append(map_rotation.fetch()))
                t.start()
                err_threads.append(t)
            time.sleep(0.05)
    finally:
        release.set()
        for t in err_threads:
            t.join(5)
        Handler.entered = Handler.release = None
        Handler.status = 200
    recovered = map_rotation.fetch()
    out["并发异常不死锁、不覆盖有效缓存且后续刷新正常恢复"] = (
        all(not t.is_alive() for t in err_threads) and len(Handler.requests) == 2
        and len(err_results) == 4 and all(r["ok"] is False and "503" in r["error"] for r in err_results)
        and map_rotation.CACHE_PATH.read_text(encoding="utf-8") == saved_before and recovered == {"ok": True, "error": None})

    # ---- 不要了、设置页的开关 ----
    settings = client.get("/settings").get_data(as_text=True)
    out["打开以后设置页的开关是开的"] = re.search(r'id="maps-name">.*?aria-checked="true"', settings, re.S) is not None
    client.post("/settings/maps", data={"token": token, "on": "0", "next": "/"})
    Handler.requests.clear()
    off_page = overview()
    off_refresh = client.post("/maps/refresh", data={"token": token}).get_json()
    out["点了\"不用了\"（或在设置页关掉）：总览页没有卡片、没有下载的脚本，也不联网"] = (
        not map_rotation.enabled() and "maps-card" not in off_page and "/maps/refresh" not in off_page
        and not off_refresh["ok"] and not Handler.requests)
    back = client.post("/settings/maps", data={"token": token, "on": "1", "next": "/settings"})
    out["在设置页再打开：回到设置页，总览页又显示"] = (
        back.headers["Location"].endswith("/settings") and map_rotation.enabled() and "maps-card" in overview())
    out["没带口令：下载被拒绝"] = client.post("/maps/refresh").status_code == 403
    return out


def schedule_checks(out, client, overview, refresh):
    """往后 48 小时的时间表（2026-12-04，反馈版 #41）。"""
    from datetime import datetime

    old = card(overview())
    out["服务器没给时间表（老的服务器、还没摸清规律）：卡片上没有按钮、没有弹窗"] = (
        "风暴点" in old and "data-maps-sched-open" not in old and "maps-sched" not in old)

    server_now = NOW + SKEW
    sched = schedule(server_now)
    parsed = map_rotation._schedule(sched)
    gap = [dict(x) for x in sched["pubs"]]
    gap[3]["start"] += 60
    out["时间表：匹配、排位照收；轮换模式不收；一张没接上、没有开始时间、太多的那个模式不要"] = (
        len(parsed["pubs"]) == len(sched["pubs"]) and len(parsed["ranked"]) == len(sched["ranked"])
        and map_rotation._schedule({**sched, "mixtape": sched["pubs"]}).keys() == {"pubs", "ranked"}
        and "pubs" not in map_rotation._schedule({**sched, "pubs": gap})
        and "pubs" not in map_rotation._schedule({**sched, "pubs": [{**sched["pubs"][0], "start": None}]})
        and "pubs" not in map_rotation._schedule({**sched, "pubs": sched["pubs"] * 20})
        and map_rotation._schedule("坏的") == {} and map_rotation._schedule(None) == {})

    cache = {"offset": SKEW, "modes": {}, "schedule": parsed}
    view = map_rotation.schedule_view(cache, now=NOW, meta={})
    pages = view["pages"] if view else []
    first_day = datetime.fromtimestamp(NOW).replace(hour=0, minute=0, second=0).timestamp()
    out["弹窗分今天 / 明天 / 后天三页，日期是电脑上的"] = (
        [p["tab"] for p in pages] == ["今天", "明天", "后天"]
        and pages[0]["date"] == datetime.fromtimestamp(NOW).strftime("%m-%d"))
    out["今天从正在打的那张开始的整点起（不是半夜；那张是昨天开始的才从 0 点起）"] = (
        pages[0]["start"] == max(first_day, datetime.fromtimestamp(NOW - 600).replace(minute=0, second=0).timestamp()))
    blocks = [b for p in pages for c in p["cols"] if c["key"] == "pubs" for b in c["blocks"]]
    same_page = all(b["top"] + b["height"] == round(n["top"], 1) or n["top"] == 0
                    for p in pages for c in p["cols"] for b, n in zip(c["blocks"], c["blocks"][1:]))
    out["块一张接一张；位置按电脑上的时间算（一小时 22 像素）"] = (
        same_page and blocks[0]["start"] == server_now - 600 - SKEW and blocks[0]["now"]
        and pages[0]["cols"][0]["blocks"][0]["height"] > 0 and view["hour_px"] == 22)
    last_start = max(b["start"] for p in pages for c in p["cols"] for b in c["blocks"])
    out["排到开始时间在 48 小时以内的最后一张为止（那一张画完整）"] = (
        last_start < NOW + 48 * 3600 and last_start + 90 * 60 > NOW + 48 * 3600 - 270 * 60
        and pages[-1]["end"] >= max(b["end"] for c in pages[-1]["cols"] for b in c["blocks"]))
    colors = {}
    for p in pages:
        for c in p["cols"]:
            for b in c["blocks"]:
                colors.setdefault(b["map"], set()).add(b["color"])
    out["同一张图在排位、匹配、每一天都是同一个颜色，不同的图颜色不同"] = (
        all(len(v) == 1 for v in colors.values()) and len({min(v) for v in colors.values()}) == len(colors) == 3)
    target = NOW + 86400
    expect = [("排位", map_rotation.zh_map(next(x["map"] for x in sched["ranked"] if x["start"] <= target + SKEW < x["end"]))),
              ("匹配", map_rotation.zh_map(next(x["map"] for x in sched["pubs"] if x["start"] <= target + SKEW < x["end"])))]
    out[f"\"明天这个时候\"：{view and view['same_time']}"] = (
        view["same_time"]["maps"] == expect and view["same_time"]["hm"] == datetime.fromtimestamp(target).strftime("%H:%M")
        and pages[1]["same_top"] is not None and pages[0]["same_top"] is None and view["cut"] is None)

    split2 = server_now + 30 * 3600
    cut = map_rotation.schedule_view(cache, now=NOW, meta={31: {"start": 1, "split2_start": split2, "end": None}})
    ends = [b["end"] for p in cut["pages"] for c in p["cols"] for b in c["blocks"]]
    out[f"48 小时内 Split 2 开始：截在那一刻，写明（{cut['cut']}）"] = (
        cut["cut"]["why"] == "排位 Split 2 开始" and cut["cut"]["at"] == split2 - SKEW
        and max(ends) == split2 - SKEW and cut["same_time"] is not None)
    soon = map_rotation.schedule_view(cache, now=NOW, meta={31: {"start": 1, "split2_start": None, "end": server_now + 10 * 3600},
                                                             32: {"start": server_now + 20 * 3600}})
    out["10 小时后赛季结束：截在那里，\"明天这个时候\"不写（那时可能换图了）"] = (
        soon["cut"]["why"] == "第 31 赛季结束" and soon["same_time"] is None and len(soon["pages"]) <= 2)
    out["服务器没给、存着的是老文件（没有 schedule）：没有时间表"] = (
        map_rotation.schedule_view({"offset": 0, "modes": {}, "schedule": {}}, now=NOW) is None
        and map_rotation.schedule_view(None) is None)

    # 页面上（用真实时间：页面按电脑现在的时间画）。赛季表换成测试自己的：用 config/seasons.json 的话，
    # 离 Split 2、赛季结束不到 48 小时的那两天时间表会被截断（本来就该这样），测试过不过就看今天是几号
    import seasons

    def tab_list(html):
        tabs = re.findall(r'<button type="button" class="sched-tab" role="tab"[^>]*aria-selected="(true|false)"[^>]*>([^<]+)', html)
        return [(sel, text.strip()) for sel, text in tabs]

    real_meta = seasons.SEASON_META
    try:
        seasons.SEASON_META = {}  # 48 小时内没有换赛段
        real = int(time.time())
        Handler.body = json.dumps({**answer(now=real), "schedule": schedule(real)}).encode("utf-8")
        result = refresh()
        html = result["html"]
        out["页面上：卡片标题右边有\"48 小时时间表\"按钮，点开是弹窗（今天、明天、后天三个标签，第一个选中）"] = (
            result["ok"] and re.search(r'data-maps-sched-open aria-haspopup="dialog">.*?48 小时时间表', html, re.S) is not None
            and '<dialog class="dialog maps-sched-dialog" id="maps-sched"' in html and 'role="tablist"' in html
            and tab_list(html) == [("true", "今天"), ("false", "明天"), ("false", "后天")]
            and html.count('role="tabpanel"') == 3 and html.count(" hidden>") >= 2)
        out["弹窗里：明天这个时候、按现在的轮换规律推算；不写\"以后的先不排\"（用户要求）"] = (
            "明天这个时候" in html and "按现在的轮换规律推算" in html and "先不排" not in html and "48 小时以后" not in html)

        # 20 小时后 Split 2 开始（2026-12-14 发版前碰上的：12-15 18:00Z 开始，前一天测试就过不了）
        seasons.SEASON_META = {31: {"start": 1, "split2_start": real + SKEW + 20 * 3600, "end": None}}
        cut_html = refresh()["html"]
        cut_tabs = tab_list(cut_html)
        out["页面上：20 小时后 Split 2 开始：只排到那一刻（一两页），不写\"明天这个时候\"，底下写明之后可能换图"] = (
            1 <= len(cut_tabs) <= 2 and cut_tabs == [("true", "今天"), ("false", "明天")][:len(cut_tabs)]
            and cut_html.count('role="tabpanel"') == len(cut_tabs) and "明天这个时候" not in cut_html
            and re.search(r'按现在的轮换规律推算，不是官方时间表。<span class="num">[^<]+</span> 排位 Split 2 开始，之后可能换图',
                          cut_html) is not None)
    finally:
        seasons.SEASON_META = real_meta
    out["每一块写地图名和起止时间（读屏能读到），按地图上色"] = (
        re.search(r'<li class="sched-blk c\d[^"]*" style="top: [\d.]+px; height: [\d.]+px"[^>]*><b>风暴点</b> '
                  r'<span class="num">\d\d:\d\d–\d\d:\d\d</span></li>', html) is not None)
    page = overview()
    out["开着弹窗时卡片不重画；\"现在\"那条线、正在打的由页面上的脚本按电脑的时间更新"] = (
        '!document.querySelector("#maps-sched[open]")' in page and "function schedUpdate" in page)
    saved = map_rotation.cached()
    out["时间表存进数据文件夹（重开页面不用重下）"] = saved is not None and len(saved["schedule"].get("pubs", [])) > 30


def fill_checks(out, client):
    """开局画面没认出地图时按地图轮换补上（2026-12-05 用户定的：只补排位、匹配；存着的没覆盖到时记录程序下载一次；
    战绩页和认出来的一样显示，详情里写一句；以前的局不补）。"""
    from datetime import datetime

    import post_match

    # ---- map_between：只看"现在""下一张"，排队到开局这段时间里只有一张图才补 ----
    base = 1_900_000_000  # 服务器时间；电脑比服务器慢 60 秒
    current = {"map": "Storm Point", "event": None, "start": base, "end": base + 16200}
    cache = {"offset": 60, "modes": {
        "ranked": {"current": current, "next": {"map": "E-District", "event": None, "start": None, "end": base + 32400}},
        "pubs": {"current": {"map": "New Map 2027", "event": None, "start": base, "end": base + 5400}, "next": None}}}

    def between(mode, a, b, c=cache):
        return map_rotation.map_between(mode, a - 60, b - 60, c)  # 参数是服务器时间，换成电脑上的

    out["按轮换查地图：这段时间都在现在这张里 → 风暴点；都在下一张里 → 电力区域"] = (
        between("ranked", base + 1000, base + 1900) == ("风暴点", True)
        and between("ranked", base + 17000, base + 17900) == ("电力区域", True))
    out["这段时间里换过图（排队时可能还是上一张）：不补，再下载也一样"] = (
        between("ranked", base + 16200 - 600, base + 16200 + 60) == (None, True))
    out["电脑时钟和服务器差的那几秒也算上（按电脑时间看还在现在这张里，按服务器时间已经跨过换图）"] = (
        map_rotation.map_between("ranked", base + 16200 - 90, base + 16200 - 50, cache) == (None, True)
        and map_rotation.map_between("ranked", base + 16200 - 150, base + 16200 - 110, cache) == ("风暴点", True))
    out["存着的没覆盖到（比现在这张早、比下一张晚、没有存着的）：可以下载一次再查"] = (
        between("ranked", base - 600, base + 300) == (None, False)
        and between("ranked", base + 32000, base + 32500) == (None, False)
        and map_rotation.map_between("ranked", base, base + 60, {}) == (None, False))
    old = {**cache, "modes": {"ranked": {"current": {**current, "start": None}, "next": None}}}
    out["12-05 以前存的文件（不知道现在这张几点开始）：算没覆盖到"] = between("ranked", base + 10, base + 20, old) == (None, False)
    out["外卡、轮换模式不补；不在战绩地图名单里的图（新图、小地图）不补"] = (
        between("wildcard", base + 10, base + 20) == (None, True) and between("mixtape", base + 10, base + 20) == (None, True)
        and between("pubs", base + 10, base + 20) == (None, True))

    # ---- 存一局时（PostMatch 收尾） ----
    real = int(time.time())

    def body(ranked, pubs):
        return json.dumps({"v": 1, "now": real, "modes": {"ranked": ranked, "pubs": pubs}}).encode("utf-8")

    def slot(name, start, end):
        return {"map": name, "event": None, "start": real + start, "end": real + end}

    good = body({"current": slot("Storm Point", -7200, 9000), "next": slot("E-District", 9000, 25200)},
                {"current": slot("Broken Moon", -5400, -600), "next": slot("Storm Point", -600, 4800)})
    Handler.body = good
    map_rotation.fetch()
    path = panel_app.app.config["DB"]
    conn = storage.connect(path)
    logs = []

    def finish(mode, ended=-60, started=None, **extra):
        """存下一局再收尾：ended / started 是离现在多少秒（started：第一次看到自己界面的时间，None = 不知道）。"""
        match_id = storage.insert_match(conn, {"ended_at": f"{datetime.fromtimestamp(real + ended):%Y-%m-%d %H:%M:%S}",
                                               "player_name": "Me", "mode": mode, "placement": 5, **extra})
        post = post_match.PostMatch(conn, log=logs.append)
        post.match_id = match_id
        if started is not None:
            post.hud = {"started": datetime.fromtimestamp(real + started), "values": {}, "mates": [], "end": "summary",
                        "saw_start": False, "modes": None}
        post.finish()
        for t in [t for t in threading.enumerate() if t.name == "fill-map"]:
            t.join(30)
        return storage.get_match(conn, match_id)

    Handler.requests.clear()
    ranked = finish("ranked")
    post_match.settle(conn, ranked["match_id"])
    settled = storage.get_match(conn, ranked["match_id"])
    out["排位局开局画面没认出地图：收尾时按存着的轮换补上风暴点，记一行来源\"地图轮换\"，不联网"] = (
        ranked["map"] == "风暴点" and not Handler.requests
        and [(r["source"], r["value"]) for r in storage.readings_of(conn, ranked["match_id"], "map")] == [("地图轮换", "风暴点")]
        and any("按当时的排位轮换补上：风暴点" in line for line in logs))
    out["\"地图轮换\"不算这一局的来源：重新结算以后备注、待确认不变"] = (
        settled["review_note"] is None and settled["needs_review"] == 0 and settled["map"] == "风暴点")
    out["知道这局几点开的：往前算 15 分钟排队（匹配 10 分钟前换成风暴点，这局 3 分钟前开的，排队时可能还是残月 → 不补，不联网）"] = (
        finish("pubs", started=-180)["map"] is None and any("换过图" in line for line in logs) and not Handler.requests)
    Handler.body = body({"current": slot("Storm Point", -7200, 9000), "next": None},
                        {"current": slot("Storm Point", -3000, 2400), "next": None})
    map_rotation.fetch()
    out["匹配局开局前 15 分钟都在同一张里：补上风暴点"] = finish("pubs", ended=-30, started=-1000)["map"] == "风暴点"
    out["开局画面认出了地图、玩家在战绩页改过地图、外卡局：都不动"] = (
        finish("ranked", map="奥林匹斯")["map"] == "奥林匹斯" and finish("ranked", edited="map")["map"] is None
        and finish("wildcard")["map"] is None)

    # 存着的没覆盖到：开着"当前地图"时另开线程下载一次再补；关着时不联网
    old_slot = slot("World's Edge", -100000, -80000)
    stale_body = body({"current": old_slot, "next": slot("Olympus", -80000, -60000)}, {"current": old_slot, "next": None})
    Handler.body = stale_body
    map_rotation.fetch()
    Handler.body = good
    Handler.requests.clear()
    fetched = finish("ranked")
    out["存着的轮换旧了：记录程序下载一次（只有 GET /v1/maps）再补上风暴点"] = (
        fetched["map"] == "风暴点" and [r[0] for r in Handler.requests] == ["/v1/maps"])
    Handler.body = stale_body
    map_rotation.fetch()
    app_settings.set_value(map_rotation.SETTING_KEY, False)
    Handler.requests.clear()
    offline = finish("ranked")
    app_settings.set_value(map_rotation.SETTING_KEY, True)
    out["\"当前地图\"关着：不联网，地图空着"] = offline["map"] is None and not Handler.requests
    Handler.requests.clear()
    stale = finish("ranked")
    out["下载来的也没覆盖到：地图空着，日志写明"] = (
        stale["map"] is None and len(Handler.requests) == 1 and any("下载的轮换也没覆盖到" in line for line in logs))
    edited_id = storage.insert_match(conn, {"ended_at": "2026-12-05 20:00:00", "mode": "ranked", "edited": "placement,map"})
    post_match.save_rotation_map(conn, edited_id, "风暴点", "排位", logs.append)
    out["晚点下载完时玩家已经手动选过地图：不覆盖"] = storage.get_match(conn, edited_id)["map"] is None

    # ---- 战绩页：表里和认出来的一样；详情里写一句 ----
    page = client.get(f"/matches?open={ranked['match_id']}&detail=1").get_data(as_text=True)
    read = finish("ranked", map="奥林匹斯")
    other = client.get(f"/matches?open={read['match_id']}&detail=1").get_data(as_text=True)
    out["战绩页：补上的地图在表里照常显示；详情里写\"地图按当时的轮换补上\"（认出来的局没有这句）"] = (
        "<td>风暴点</td>" in page and "地图按当时的轮换补上" in page and "地图按当时的轮换补上" not in other)
    conn.close()
    Handler.body = good


def main():
    print("总览页的地图轮换（下载、中文名、倒计时、过了点、连不上、设置页的开关）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url, db = telemetry.STATS_URL, panel_app.app.config["DB"]
    telemetry.STATS_URL = f"http://127.0.0.1:{server.server_address[1]}"  # 绝不连到真正的统计服务器
    app_settings.set_value("update_auto", False)  # 免得页面顶部问要不要自动检查
    path = storage.DB_PATH.parent / "maps-test.db"
    path.unlink(missing_ok=True)
    conn = storage.connect(path)
    storage.insert_match(conn, {"ended_at": "2026-10-28 20:00:00", "player_name": "Me", "placement": 3, "legend": "恶灵"})
    conn.close()
    panel_app.app.config.update(DB=path, TESTING=True)
    try:
        result = checks()
    finally:
        telemetry.STATS_URL, panel_app.app.config["DB"] = url, db
        server.shutdown()
        for key in (map_rotation.SETTING_KEY, "update_auto"):
            app_settings.set_value(key, None)
        map_rotation.CACHE_PATH.unlink(missing_ok=True)
    return report(result)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
