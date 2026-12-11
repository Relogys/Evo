"""电竞页的子页「训练赛积分」「每周总结」（scrims_data.py、panel_esports.scrims / weekly、esports_scrims.html、esports_weekly.html，
2026-12-01 / 12-05，和 APEX DATA TOOLBOX · 薄荷佬合作）。
不联网：统计服务器由本机的小服务器冒充（服务器那边的测试是 node server/stats/test_scrims.mjs、test_scrims_extra.mjs）。

- 下载的只有 GET /v1/scrims（只带 Evo 的版本号，不带编号、战绩）；60 秒内再打开不重下
- 电竞页左边一栏子页（赛事和直播 / 训练赛积分），侧边栏的"电竞"在子页上也是选中的
- 一排卡片选一场（名字去掉末尾的编号；最新的一场最后一局开始后 75 分钟内算进行中，带红点）；积分榜：名次、队伍（对得上的
  用电竞页赛程里的队徽）、积分、击杀、每一局的名次（冠军红、第 2–3 紫，鼠标停上去写击杀和得分）；地图名换成简体
- 页面最底下 "Powered by APEX DATA TOOLBOX 薄荷佬"，点了用浏览器打开他的网站
- 服务器太久没从他那里问成功：顶上提示、最新的一场写"更新异常"；这次没连上：用存着的并说明（超过 7 天的不用）；
  服务器还没有：写没读到；服务器回 off：删掉存着的、写"暂时不展示"、没有署名
- 电竞页"我关注的"一块没关注人时整块藏起来（.es-section 的 display 以前盖过了 hidden）
- 队名只当纯文字显示
- 12-05 起：点队名展开选手（一人一行，击杀合计、每一局一格：英雄图标、击杀、伤害，鼠标停上去写英雄、助攻、击倒、存活时间）；
  进行中 / 已结束照赛事通知（通知太久没更新照旧按时间猜）；标题右边写赛程上的下一场训练赛
- 每周总结：下载 GET /v1/scrims/weekly；一排卡片选一周（进行中的带红点）；选榜（队伍 / 选手 / 英雄）、选地图；队伍和选手只列够局数的；
  点列头换排序（aria-sort，再点反过来；平均名次默认从小到大），排着的那一列有横条；英雄写中文名和图标；网址里乱写的照默认；
  服务器回 off 两份存着的都删；服务器还没有写没读到

运行：python tests/test_scrims.py
"""

import gzip
import http.server
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）
from _bootstrap import panel_css

import esports_data
import panel_app
import panel_esports
import scrims_data
import storage
import telemetry

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def feed(now, players=False):
    """统计服务器给的 feed（他文件整理过的样子，见 server/stats/scrims.js 的 clean）：两场，新的那场半小时前打完第 2 局。
    players：新的那场 White Grim Reaper 每局带三名选手（12-05 起他的文件里有）。"""
    def results(order):
        return [{"team_id": tid, "team_name": name, "placement": place, "points": pts, "kills": kills}
                for (tid, name), (place, pts, kills) in zip(TEAMS, order)]

    def grim(game):
        """White Grim Reaper 第 game 局的三名选手：第 2 局 Alpha7 用的是疯玛吉"""
        return [{"player_id": "p_a", "player_name": "Alpha7", "legend": "madmaggie" if game == 2 else "wraith", "kills": 5 + game,
                 "damage": 1000 + game, "assists": 2, "knocks": 6, "survival_time_seconds": 1083},
                {"player_id": "p_b", "player_name": "Bravo", "legend": "pathfinder", "kills": 1, "damage": 500, "assists": None,
                 "knocks": 1, "survival_time_seconds": None},
                {"player_id": "p_c", "player_name": "<i>坏选手</i>", "legend": "seer", "kills": 0, "damage": 300, "assists": 1,
                 "knocks": 0, "survival_time_seconds": 600}]
    return {
        "schema_version": "apex.weekly_pulse.eternal_live.v1", "generated_at_utc": iso(now - 600),
        "source_listing_url": "https://eternalesports.club/pro", "team_id_namespace": "eternalesports",
        "events": [
            {"event_id": "ETERNAL_303_old111", "event_name": "INTL LAN L3 db90cf", "region": "PLAYOFFS", "game_count": 1,
             "last_game_started_at_utc": iso(now - 2 * 86400),
             "standings": [{"team_id": tid, "team_name": name, "rank": i + 1, "total_points": 20 - i, "total_kills": 9 - i, "games": 1}
                           for i, (tid, name) in enumerate(TEAMS)],
             "games": [{"game_number": 1, "started_at_utc": iso(now - 2 * 86400), "map": "Storm Point", "team_count": 3,
                        "results": results([(1, 20, 9), (2, 19, 8), (3, 18, 7)])}]},
            {"event_id": "ETERNAL_301_cb8203", "event_name": "INTL LAN cb8203", "region": "PLAYOFFS", "game_count": 2,
             "last_game_started_at_utc": iso(now - 1800),
             "standings": [{"team_id": "1", "team_name": "White Grim Reaper", "rank": 1, "total_points": 30, "total_kills": 15, "games": 2},
                           {"team_id": "2", "team_name": "Team Liquid", "rank": 2, "total_points": 22, "total_kills": 11, "games": 2},
                           {"team_id": "3", "team_name": "<b>坏名字</b>", "rank": 3, "total_points": 5, "total_kills": 1, "games": 1}],
             "games": [{"game_number": 2, "started_at_utc": iso(now - 1800), "map": "E-District", "team_count": 3,
                        "results": [dict(r, players=grim(2)) if players and r["team_id"] == "1" else r
                                    for r in results([(9, 5, 2), (1, 13, 7), (2, 5, 1)])]},
                       {"game_number": 1, "started_at_utc": iso(now - 3600), "map": "World's Edge", "team_count": 3,
                        "results": [dict(r, players=grim(1)) if players and r["team_id"] == "1" else r
                                    for r in results([(1, 25, 13), (6, 9, 4)])]}]},
        ]}


def notices(now, newest="ended", oldest="live"):
    """回答里顺带的赛事通知（server/stats/scrims_extra.js 整理过的样子）：积分里两场的状态，赛程上还有两场训练赛、一场正赛。"""
    def row(nid, name, start, status, kind="scrim"):
        return {"id": nid, "name": name, "type": kind, "region": "Global", "source": "eternalesports",
                "source_url": "https://eternalesports.club/pro/calendar", "scheduled_at_utc": iso(start),
                "last_score_change_at_utc": None, "game_count": 0, "status": status, "status_note": "说明"}
    return {"generated_at_utc": iso(now - 300), "events": [
        row("eternal-lobby-ETERNAL_301_cb8203", "INTL LAN cb8203", now - 3600, newest),
        row("eternal-lobby-ETERNAL_303_old111", "INTL LAN L3 db90cf", now - 2 * 86400, oldest),
        row("eternal-calendar-2", "CvD (+AvB)", now + 2 * 86400, "upcoming"),
        row("eternal-calendar-1", "AvB (+CvD)", now + 86400, "upcoming"),
        row("algs-1", "ALGS 冠军赛", now + 3600, "upcoming", "official"),
    ]}


def weekly(now):
    """每周总结（server/stats/scrims_extra.js 整理过的样子）：两周，这周没过完；全部地图和电力区域两份。"""
    def scope(map_name, games):
        return {"map": map_name, "game_count": games, "eligible_legend_team_games": 100,
                "teams": [{"team_id": "1", "name": "White Grim Reaper", "games": 8, "avg_points": 9.5, "avg_kills": 5.0,
                           "avg_placement": 6.2, "top10_rate": 0.75, "top5_rate": 0.5, "top3_rate": 0.25, "wins_count": 1,
                           "wins_rate": 0.125, "total_points": 76},
                          {"team_id": "2", "name": "Team Liquid", "games": 7, "avg_points": 12.0, "avg_kills": 6.5,
                           "avg_placement": 4.1, "top10_rate": 0.857, "top5_rate": 0.571, "top3_rate": 0.43, "wins_count": 2,
                           "wins_rate": 0.286, "total_points": 84},
                          {"team_id": "3", "name": "Few Games", "games": 4, "avg_points": 20.0, "avg_kills": 9.0,
                           "avg_placement": 2.0, "top10_rate": 1, "top5_rate": 1, "top3_rate": 1, "wins_count": 2,
                           "wins_rate": 0.5, "total_points": 80}],
                "players": [{"player_id": "p_a", "name": "Alpha7", "team_name": "TSM", "games": 8, "avg_damage": 1282.29,
                             "avg_kills": 1.05, "avg_assists": 0.62, "avg_knocks": 1.78, "total_damage": 10258, "total_kills": 8}],
                "legends": [{"legend": "madmaggie", "picks": 20, "pick_rate": 0.2, "player_count": 10, "team_count": 8},
                            {"legend": "pathfinder", "picks": 53, "pick_rate": 0.5325, "player_count": 66, "team_count": 31}]}
    return {"generated_at_utc": iso(now - 600), "timezone": "Asia/Shanghai", "minimum_games": {"all": 6, "map": 3}, "weeks": [
        {"week_start": "2026-11-23", "week_end_exclusive": "2026-11-30", "status": "complete",
         "regions": [{"region": "Global", "scopes": [scope("all", 24)]}]},
        {"week_start": "2026-11-30", "week_end_exclusive": "2026-12-07", "status": "in_progress",
         "regions": [{"region": "Global", "scopes": [scope("all", 56), scope("E-District", 17)]}]},
    ]}


TEAMS = [("1", "White Grim Reaper"), ("2", "Team Liquid"), ("3", "<b>坏名字</b>")]


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # 收到的请求：(路径, 请求头)
    status = 200
    body = b"{}"
    weekly_body = b"{}"  # /v1/scrims/weekly 回的
    gzip = False  # 像 Cloudflare 那样：请求说收 gzip 就压缩了回

    def do_GET(self):  # noqa: N802
        self.requests.append((self.path, dict(self.headers)))
        body = self.weekly_body if self.path.startswith("/v1/scrims/weekly") else self.body
        data = body if self.status == 200 else b'{"ok": false, "error": "not ready"}'
        zipped = self.gzip and "gzip" in self.headers.get("Accept-Encoding", "")
        data = gzip.compress(data) if zipped else data
        self.send_response(self.status)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def answer(now, lag=60, players=False, **extra):
    return json.dumps({"v": 1, "feed": feed(now, players), "ok_at": now - lag, "checked": now - 30, "now": now, **extra}).encode("utf-8")


def weekly_answer(now):
    return json.dumps({"v": 1, "feed": weekly(now), "ok_at": now - 60, "checked": now - 30, "now": now}).encode("utf-8")


def text(html):
    return " ".join(re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>", " ", html, flags=re.S)).split())


def between(html, start, end):
    found = re.search(re.escape(start) + r".*?" + re.escape(end), html, re.S)
    return found.group(0) if found else ""


def checks():
    out = {}
    client = panel_app.app.test_client()

    def page(query=""):
        return client.get("/esports/scrims" + query).get_data(as_text=True)

    def age_cache(seconds):
        saved = json.loads(scrims_data.CACHE_PATH.read_text(encoding="utf-8"))
        saved["fetched"] -= seconds
        scrims_data.CACHE_PATH.write_text(json.dumps(saved), encoding="utf-8")

    # 电竞页的赛程里有 Team Liquid 的队徽：训练赛积分里对得上的用它
    esports_data.CACHE_PATH.write_text(json.dumps({"fetched_at": time.time(), "via": "direct", "data": {
        "version": 1, "updated": iso(time.time()), "events": [],
        "players": [{"id": "douyu-1", "name": "甲", "team": "TEAM LIQUID", "platform": "douyu", "room": "1"}],
        "teams": {"TEAM LIQUID": {"logo": "liquid0123.webp"}}}}), encoding="utf-8")

    now = int(time.time())
    Handler.status, Handler.body = 200, answer(now)
    Handler.requests.clear()
    scrims_data.CACHE_PATH.unlink(missing_ok=True)
    first = page()
    words = text(first)
    path, headers = Handler.requests[0] if Handler.requests else ("", {})
    out["打开时下载一次 GET /v1/scrims，只带 Evo 的版本号（不带编号、战绩）"] = (
        len(Handler.requests) == 1 and path == "/v1/scrims" and headers.get("User-Agent") == f"Evo/{storage.APP_VERSION}")
    page()
    out["60 秒内再打开：不重下"] = len(Handler.requests) == 1

    nav = between(first, '<nav class="settings-nav es-nav"', "</nav>")
    side = between(first, '<nav class="nav"', "</nav>")
    out["左边一栏两个子页，训练赛积分是选中的；侧边栏的\"电竞\"也是选中的（读屏念\"当前一组\"）"] = (
        "赛事和直播" in nav and re.search(r'href="/esports/scrims" aria-current="page">训练赛积分', nav) is not None
        and re.search(r'class="active"[^>]*aria-current="true">.*?电竞', side, re.S) is not None)

    chips = between(first, '<ul class="sc-events"', "</ul>")
    names = re.findall(r'<span class="sc-event-top">(?:<span class="es-live-dot"[^>]*></span>)?([^<]*)</span>', chips)
    out["一排卡片：最新的在前、名字去掉末尾的编号、写几局；最新的一场半小时前打完一局：带红点、写\"进行中\""] = (
        names == ["INTL LAN", "INTL LAN L3"] and chips.count("es-live-dot") == 1 and "2</span> 局" in chips
        and "进行中" in words and "已结束" not in words)

    board = between(first, '<table class="sc-table"', "</table>")
    rows = re.findall(r"<tr class=\"[^\"]*\">.*?</tr>", between(board, "<tbody>", "</tbody>"), re.S)
    head = between(board, "<thead>", "</thead>")
    out["积分榜：名次、队伍、积分、击杀，每一局一列（按第几局排，地图名换成简体）"] = (
        len(rows) == 3 and "White Grim Reaper" in rows[0] and ">30<" in rows[0] and ">15<" in rows[0]
        and head.index("第 1 局") < head.index("第 2 局") and "世界尽头" in head and "电力区域" in head
        and "已统计 2 局" in words)
    out["每一局的名次：冠军红、第 2–3 紫、其余照常；鼠标停上去写地图、名次、击杀、得分"] = (
        'sc-place p1 num" title="第 1 局 · 世界尽头：第 1 名，13 杀，25 分"' in rows[0]
        and 'sc-place mid num' in rows[0] and 'sc-place p2 num' in rows[2] and 'sc-place p1' in rows[1])
    out["这局没有成绩的队写\"—\""] = "这局没有成绩" in rows[2]
    out["队徽：对得上电竞页赛程里的队（不分大小写、空格）用它，对不上写队名的第一个字"] = (
        "liquid0123.webp" in rows[1] and "<img" not in rows[0] and "watch-team-logo\" aria-hidden=\"true\">W<" in rows[0])
    out["队名只当纯文字显示"] = "<b>坏名字</b>" not in first and "&lt;b&gt;坏名字&lt;/b&gt;" in first
    badge = between(first, '<footer class="pw">', "</footer>")
    out["页面最底下：Powered by APEX DATA TOOLBOX 薄荷佬，点了用浏览器打开他的网站，不是普通的超链接样式"] = (
        'href="https://www.bohedata.site/"' in badge and 'target="_blank"' in badge and "Powered by" in badge
        and "APEX DATA TOOLBOX" in badge and "薄荷佬" in badge and "text-link" not in badge
        and first.index('<footer class="pw">') > first.index("</table>"))
    out["写上游来源：Eternal 职业训练赛"] = "Eternal 职业训练赛" in words

    older = page("?e=ETERNAL_303_old111")
    out["网址里选另一场：积分榜换成那一场，写\"已结束\"；找不到的场看最新的一场"] = (
        "已结束" in text(older) and "风暴点" in older and "INTL LAN L3</h3>" in older
        and "INTL LAN</h3>" in page("?e=nope"))

    # ---- 服务器太久没从他那里问成功 ----
    scrims_data.CACHE_PATH.unlink()
    Handler.body = answer(now, lag=3 * 3600)
    stale = page()
    out["服务器 3 小时没从他那里问成功：顶上\"已经 3 小时没有更新了\"，最新的一场写\"更新异常\"、不带红点"] = (
        "已经 3 小时没有更新了" in text(stale) and "更新异常" in stale and "es-live-dot" not in between(stale, '<ul class="sc-events"', "</ul>"))

    # ---- 这次没连上 ----
    Handler.body = answer(now)
    scrims_data.CACHE_PATH.unlink()
    page()
    Handler.status = 500
    age_cache(3600)
    offline = text(page())
    out["存着的超过 60 秒、这次没连上：用存着的，顶上说明可能不是最新的"] = (
        "这次没连上" in offline and "White Grim Reaper" in offline)
    age_cache(8 * 86400)
    out["存着的超过 7 天：不用，写没读到"] = "训练赛积分没有读到" in text(page())

    Handler.status = 503
    scrims_data.CACHE_PATH.unlink(missing_ok=True)
    missing = text(page())
    out["服务器还没有：写\"训练赛积分没有读到\"和原因、\"再试一次\"，没有署名"] = (
        "训练赛积分没有读到" in missing and "服务器还没有训练赛积分" in missing and "再试一次" in missing and "Powered by" not in missing)

    # ---- 服务器说不展示了（合作暂停、终止、他要求下线）----
    Handler.status, Handler.body = 200, answer(now)
    page()
    Handler.body = json.dumps({"v": 1, "off": True}).encode("utf-8")
    age_cache(120)
    off = page()
    out["服务器回 off：删掉存着的，写\"暂时不展示\"，没有积分、没有署名"] = (
        not scrims_data.CACHE_PATH.exists() and "训练赛积分暂时不展示" in text(off) and "White Grim Reaper" not in off
        and "Powered by" not in off)

    # ---- 电竞页（赛事和直播）----
    esports_page = client.get("/esports").get_data(as_text=True)
    out["赛事和直播那一页也有左边一栏，赛事和直播是选中的"] = (
        re.search(r'href="/esports" aria-current="page">赛事和直播', esports_page) is not None
        and 'href="/esports/scrims">训练赛积分' in esports_page)
    css = panel_css()
    out["电竞页\"我关注的\"：没关注人（hidden）时整块藏起来"] = re.search(r"\.es-fav\[hidden\][^{]*\{\s*display:\s*none", css) is not None

    # ---- 12-05：选手、赛事通知、下一场 ----
    scrims_data.CACHE_PATH.unlink(missing_ok=True)
    Handler.status, Handler.body = 200, answer(now, players=True, notices={"feed": notices(now), "ok_at": now - 60})
    rich = page()
    rich_rows = between(rich, "<tbody>", "</tbody>")
    grim = between(rich_rows, '<tr class="top3 has-players">', "</tr>")
    players = re.findall(r'<tr class="sc-player[^"]*" id="sc-p-1-\d" data-of="sc-p-1" hidden>.*?</tr>', rich_rows, re.S)
    mag = panel_esports.legend("madmaggie")
    out["有选手数据的队：队名是按钮（aria-expanded、aria-controls），没有的队照旧"] = (
        'aria-expanded="false" aria-controls="sc-p-1-1" data-players="sc-p-1"' in grim and "White Grim Reaper" in grim
        and rich_rows.count("data-players=") == 1)
    out["选手一人一行、平时收着：名字（纯文字）、伤害助攻击倒合计、击杀合计"] = (
        len(players) == 3 and "Alpha7" in players[0] and "伤害 2003 · 助攻 4 · 击倒 12" in players[0] and ">13<" in players[0]
        and "&lt;i&gt;坏选手&lt;/i&gt;" in players[2] and "<i>坏选手</i>" not in rich and "伤害 1000" in players[1])
    out["选手每一局一格：英雄图标、击杀、伤害；鼠标停上去写英雄、助攻、击倒、存活时间（没有的项不写）"] = (
        f'title="第 2 局 · 电力区域：{mag["zh"]}，7 杀，1002 伤害，2 助攻，6 击倒，存活 18 分 03 秒"' in players[0]
        and "mad_maggie.svg" in players[0] and '>1002<' in players[0]
        and "助攻" not in between(players[1], 'class="sc-game"', "</td>"))
    out["他写的英雄编号对上 Evo 的传奇（madmaggie → mad_maggie）"] = mag["icon"] == "legends/mad_maggie.svg" and mag["zh"] != "madmaggie"
    rich_chips = between(rich, '<ul class="sc-events"', "</ul>")
    out["进行中 / 已结束照赛事通知：最新那场通知写已结束就不带红点（按时间猜会算进行中）"] = (
        "已结束" in between(rich, '<div class="sc-status">', "</div>") and rich_chips.count("es-live-dot") == 1
        and rich_chips.index("es-live-dot") > rich_chips.index("ETERNAL_303_old111"))
    out["标题右边：赛程上的下一场训练赛（不算正赛），本机时间"] = (
        "下一场训练赛" in rich and "AvB (+CvD)" in rich and "CvD (+AvB)" not in rich and "ALGS" not in rich
        and "明天" in between(rich, '<p class="sc-next">', "</p>"))
    scrims_data.CACHE_PATH.unlink()
    Handler.body = answer(now, notices={"feed": notices(now), "ok_at": now - 3 * 3600})
    old_notices = page()
    old_chips = between(old_notices, '<ul class="sc-events"', "</ul>")
    out["赛事通知 3 小时没更新：不用它的状态，照旧按时间猜（最新那场半小时前打完一局算进行中）"] = (
        old_chips.count("es-live-dot") == 1 and old_chips.index("es-live-dot") < old_chips.index("ETERNAL_303_old111"))
    return out


def weekly_checks():
    out = {}
    client = panel_app.app.test_client()

    def page(query=""):
        return client.get("/esports/weekly" + query).get_data(as_text=True)

    now = int(time.time())
    Handler.status, Handler.weekly_body, Handler.gzip = 200, weekly_answer(now), True
    Handler.requests.clear()
    scrims_data.WEEKLY_CACHE_PATH.unlink(missing_ok=True)
    first = page()
    words = text(first)
    out["打开时下载一次 GET /v1/scrims/weekly，只带 Evo 的版本号；60 秒内不重下"] = (
        [p for p, _ in Handler.requests] == ["/v1/scrims/weekly"]
        and Handler.requests[0][1].get("User-Agent") == f"Evo/{storage.APP_VERSION}" and (page() and len(Handler.requests) == 1))
    out["请求说收 gzip，服务器压缩了回也读得出来（12-05 带上选手后积分不压缩约 930 KB）"] = (
        Handler.requests[0][1].get("Accept-Encoding") == "gzip" and "Team Liquid" in first)
    nav = between(first, '<nav class="settings-nav es-nav"', "</nav>")
    side = between(first, '<nav class="nav"', "</nav>")
    out["左边一栏多了每周总结，是选中的；侧边栏的\"电竞\"也是选中的"] = (
        re.search(r'href="/esports/weekly" aria-current="page">每周总结', nav) is not None
        and re.search(r'class="active"[^>]*aria-current="true">.*?电竞', side, re.S) is not None)
    weeks = between(first, '<ul class="sc-events"', "</ul>")
    out["一排卡片选一周：新的一周在前，这周没过完带红点、写局数"] = (
        weeks.index("11-30 – 12-06") < weeks.index("11-23 – 11-29") and weeks.count("es-live-dot") == 1
        and "本周 · 进行中" in weeks and "56</span> 局" in weeks)
    body = between(first, "<tbody>", "</tbody>")
    out["默认是这周、全部地图的队伍榜，按场均积分从大到小；不够 6 局的队不上，写另有几支不够"] = (
        body.index("Team Liquid") < body.index("White Grim Reaper") and "Few Games" not in body
        and 'aria-sort="descending"' in between(first, "<thead>", "</thead>") and "另有 1 支队伍不够" in words
        and ">12.0<" in body and ">85.7%<" in body)
    out["排着的那一列有横条（最大的那个满格）"] = 'class="wk-bar" style="--w: 100"' in body and body.count("wk-bar") == 2
    out["选地图：全部地图、电力区域（写局数），选榜：队伍、选手、英雄"] = (
        "全部地图" in first and "电力区域" in first and all(f">{b}</a>" in first for b in ("队伍", "选手", "英雄")))
    by_place = page("?s=avg_placement")
    head = between(by_place, "<thead>", "</thead>")
    out["点平均名次：默认从小到大（越小越好），没有横条；列头链接再点反过来"] = (
        'aria-sort="ascending"' in head and "o=desc" in between(head, 'aria-sort="ascending"', "</th>")
        and "wk-bar" not in by_place and between(by_place, "<tbody>", "</tbody>").index("Team Liquid")
        < between(by_place, "<tbody>", "</tbody>").index("White Grim Reaper"))
    flipped = between(page("?s=avg_points&o=asc"), "<tbody>", "</tbody>")
    out["再点一次：反过来排"] = flipped.index("White Grim Reaper") < flipped.index("Team Liquid")
    one_map = page("?m=E-District")
    out["单张地图至少 3 局就上榜（Few Games 打了 4 局）"] = "Few Games" in one_map and "单张地图至少打" in text(one_map)
    players = page("?b=players")
    out["选手榜：队伍写在名字下面，场均伤害默认排序，整数显示"] = (
        "Alpha7" in players and '<span class="sc-player-line es-ell">TSM</span>' in players and ">1282<" in players
        and 'aria-sort="descending"' in between(between(players, "<thead>", "</thead>"), "场均伤害", "</th>") + between(players, "<thead>", "</thead>"))
    legends = page("?b=legends")
    mag = panel_esports.legend("madmaggie")
    lbody = between(legends, "<tbody>", "</tbody>")
    out["英雄榜：中文名和图标，出场率从大到小、写百分数，没有局数门槛"] = (
        mag["zh"] in lbody and "mad_maggie.svg" in lbody and lbody.index(panel_esports.legend("pathfinder")["zh"]) < lbody.index(mag["zh"])
        and ">53.2%<" in lbody and "不够" not in text(legends))
    old_week = page("?w=2026-11-23")
    out["选上一周：写已结束、换成那一周的局数"] = "11-23 – 11-29" in between(old_week, "<h3", "</div>") + old_week and "24</span> 局" in between(old_week, '<span class="sc-board-sub">', "</span>") + old_week
    out["网址里乱写的：照默认（这周、全部地图、队伍榜、场均积分）"] = (
        "队伍榜" in page("?w=1999-01-01&m=x&b=y&s=z&o=w") and 'aria-sort="descending"' in page("?s=z"))
    badge = between(first, '<footer class="pw">', "</footer>")
    out["页面最底下也有薄荷佬的署名"] = 'href="https://www.bohedata.site/"' in badge and "薄荷佬" in badge

    Handler.status = 503
    scrims_data.WEEKLY_CACHE_PATH.unlink(missing_ok=True)
    missing = text(page())
    out["服务器还没有：写\"每周总结没有读到\"和原因，没有署名"] = (
        "每周总结没有读到" in missing and "服务器还没有每周总结" in missing and "Powered by" not in missing)
    Handler.status, Handler.body = 200, answer(now)
    Handler.weekly_body = weekly_answer(now)
    client.get("/esports/scrims")
    page()
    saved = json.loads(scrims_data.WEEKLY_CACHE_PATH.read_text(encoding="utf-8"))
    saved["fetched"] -= 120
    scrims_data.WEEKLY_CACHE_PATH.write_text(json.dumps(saved), encoding="utf-8")
    Handler.weekly_body = json.dumps({"v": 1, "off": True}).encode("utf-8")
    off = page()
    out["服务器回 off：积分和每周总结存着的都删掉，写\"暂时不展示\""] = (
        "每周总结暂时不展示" in text(off) and not scrims_data.WEEKLY_CACHE_PATH.exists() and not scrims_data.CACHE_PATH.exists()
        and "Powered by" not in off)
    return out


def main():
    print("训练赛积分（下载、左边一栏、积分榜、选手、赛事通知、署名、没读到、服务器关掉）和每周总结")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old_url = telemetry.STATS_URL
    telemetry.STATS_URL = f"http://127.0.0.1:{server.server_address[1]}"
    db = storage.DB_PATH.parent / "scrims-test.db"
    storage.connect(db).close()
    panel_app.app.config["DB"] = str(db)
    try:
        return report({**checks(), **weekly_checks()})
    finally:
        telemetry.STATS_URL = old_url
        server.shutdown()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
