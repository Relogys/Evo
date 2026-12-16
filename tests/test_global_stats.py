"""数据页"全体玩家"（global_stats.py、panel/templates/stats_all.html）。不用截图，不联网：统计服务器由本机的小服务器冒充。

- 没开匿名统计：锁住的样子（锁、开启按钮，后面的示意读屏软件跳过），一个请求都不发；在那里开启后回到"全体玩家"
- 开了：还没下载过就在页面打开时自动下载；下载的只有汇总（GET /v1/summary，不带匿名编号）；24 小时内不重复下载，
  刷新按钮马上下载；连不上、服务器出错、格式不对时不覆盖已存的
- 页面：两列卡片（2026-10-28），传奇热度、热门组合、大家常用的武器各先列 5 行，点卡片打开完整的表格
  （/stats/<part>?view=all，筛选跟着带过去，"← 全体玩家"回来；锁着、还没下载过时回到卡片那页）；
  "你"和全体比（不算待确认的局）；武器的"你"是自己的占比（只是对照，不分好坏）；
  你在 Evo 玩家中（超过多少玩家，一样的算一半）；段位分布标出你的段位；范围、模式、段位筛选（匹配包括没认出模式的局）
- 数据页"我的"上面有切换

运行：python tests/test_global_stats.py
- 模板拆成了这些片段（只改其中某个片段时，run_all --quick 靠这一行认出来要跑这组）：`_stats_banner.html`、`_stats_card.html`、`_stats_cells.html`、`_stats_combos.html`、`_stats_everyone.html`、`_stats_everyone_cards.html`、`_stats_everyone_locked.html`、`_stats_everyone_tables.html`、`_stats_legends.html`、`_stats_mates.html`、`_stats_tabs.html`、`_stats_weapons.html`
"""

import gzip
import http.server
import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import global_stats
import panel_app
import storage
import telemetry

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连
TODAY = date.today()
RECENT_FROM = (TODAY - timedelta(days=6)).isoformat()
LEGENDS = ["恶灵", "罗芭", "探路者", "疯玛吉", "艾克赛尔", "万蒂奇", "班加罗尔", "导线管", "希尔", "命脉"]


def legend(name, n, place):
    return {"name": name, "n": n, "pick": round(n / 550, 4), "win": 0.05, "top5": 0.25, "place": place, "kills": 1.2,
            "damage": 600}


def part(players, matches, legends, combos=()):
    return {"players": players, "matches": matches, "legends": legends,
            "combos": [{"legends": c, "n": 9 - i, "rate": 0.02, "place": 10.0} for i, c in enumerate(combos)],
            "people": {"place": [6.0, 8.0, 10.0, 12.0, 14.0], "win": [0.0, 0.0, 0.05, 0.1, 0.2],
                       "kills": [0.5, 1.0, 1.5, 2.0, 2.5], "damage": [400, 600, 800, 1000, 1200]}}


def weapons(*rows):
    return [{"key": key, "n": 10, "share": share, "rate": rate} for key, share, rate in rows]


# 大家常用的武器：卡片上列前 5 把，完整的表格 10 把；new_gun_s31 是 Evo 还不认识的新枪（显示编号）
WEAPON_ROWS = [("r301", 0.2, 0.5), ("nemesis", 0.15, 0.4), ("car", 0.12, 0.3), ("flatline", 0.1, 0.25),
               ("r99", 0.09, 0.2), ("havoc", 0.08, 0.2), ("spitfire", 0.07, 0.15), ("prowler", 0.06, 0.1),
               ("eva8", 0.05, 0.1), ("new_gun_s31", 0.02, 0.05)]
WEAPON_NAMES = ["R-301", "复仇女神", "C.A.R.", "平行步枪", "R-99冲锋枪", "哈沃克步枪", "喷火轻机枪", "猎兽冲锋枪", "EVA-8",
                "new_gun_s31"]
COMBOS = [sorted(["恶灵", "罗芭", "命脉"]), ["万蒂奇", "探路者", "罗芭"], ["导线管", "探路者", "班加罗尔"],
          ["希尔", "恶灵", "疯玛吉"], ["命脉", "恶灵", "艾克赛尔"], ["万蒂奇", "命脉", "罗芭"], ["探路者", "疯玛吉", "罗芭"]]
SUMMARY = {
    # 用本机时区的当天正午（带时区偏移），这样任何时区里 when_text 都算"今天"；
    # 写死 UTC 05:07Z 在 UTC-8 的电脑上会变成昨天 21:07，测试就挂了
    "v": 1, "made_at": datetime.combine(TODAY, datetime.min.time()).replace(hour=12).astimezone().isoformat(),
    "recent_from": RECENT_FROM,
    "slices": {
        "all.ranked.all": {**part(12, 340, [legend(n, 100 - i * 9, 9.5 + i / 10) for i, n in enumerate(LEGENDS)], COMBOS),
                           "weapon_games": 120, "weapons": weapons(*WEAPON_ROWS)},
        "7d.ranked.all": {**part(5, 80, [legend("罗芭", 30, 9.0), legend("恶灵", 20, 10.0)]),
                          "weapon_games": 30, "weapons": weapons(("r301", 0.6, 0.7))},
        "all.ranked.diamond": part(4, 90, [legend("探路者", 40, 9.0)]),
        "all.ranked.low": part(0, 0, []), "all.ranked.master": part(0, 0, []),
        "all.pubs.all": part(6, 70, [legend("动力小子", 25, 8.0)]),
        "all.wildcard.all": part(3, 12, [legend("寻血犬", 8, 6.0)]),
        "all.other.all": part(2, 9, [legend("恶灵", 4, 11.0)]),
    },
    "tiers": {"all": {"players": 10, "counts": {"钻石": 5, "白金": 3, "黄金": 2}},
              "7d": {"players": 4, "counts": {"钻石": 4}}},
}


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # 收到的请求：(方法, 路径, 请求头)
    status = 200
    body = json.dumps(SUMMARY, ensure_ascii=False).encode("utf-8")
    gzip = False
    entered = None
    release = None

    def _send(self, status, data, gzipped=False):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if gzipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        self.requests.append(("GET", self.path, dict(self.headers)))
        entered, release = self.entered, self.release
        if entered is not None:
            entered.set()
        if release is not None:
            release.wait(10)
        if self.status != 200:
            self._send(self.status, b'{"ok": false}')
        elif self.gzip:
            self._send(200, gzip.compress(self.body), gzipped=True)
        else:
            self._send(200, self.body)

    def do_POST(self):  # noqa: N802  开启匿名统计时 telemetry 会马上发一次：照收
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.requests.append(("POST", self.path, dict(self.headers)))
        self._send(200, b'{"ok": true}')

    def log_message(self, *_args):
        pass


def summary_gets():
    return [r for r in Handler.requests if r[0] == "GET"]


def new_db():
    """自己的局：恶灵排位 4 局（名次 5/7/9/11，伤害 500/700/900/1100，钻石，最近几天）+ 1 局待确认（名次 20，不算）；
    罗芭排位 1 局（10 天前，名次 3）；动力小子 1 局没认出模式（算匹配）。恶灵那几局的队友是罗芭、命脉。最后在大厅看到钻石。
    武器（只算第一次拿到武器 60 秒以后的）：恶灵前两局 R-301 40 + 90 秒、C.A.R. 120 秒（P2020 只在 60 秒以内拿过）；
    罗芭那局复仇女神 140 秒"""
    path = storage.DB_PATH.parent / "global-stats-test.db"
    path.unlink(missing_ok=True)
    conn = storage.connect(path)
    now = datetime.now()
    wraith = []
    for i, (place, damage) in enumerate(((5, 500), (7, 700), (9, 900), (11, 1100))):
        match_id = storage.insert_match(conn, {
            "ended_at": f"{now - timedelta(days=2, hours=i):%Y-%m-%d %H:%M:%S}", "player_name": "ImperialHzd",
            "mode": "ranked", "legend": "恶灵", "placement": place, "kills": 2, "damage": damage, "rank_tier": "钻石"})
        storage.save_teammates(conn, match_id, [{"slot": "left", "legend": "罗芭"}, {"slot": "right", "legend": "命脉"}])
        wraith.append(match_id)
    storage.save_weapon_holds(conn, wraith[0], [("r301", 0.0, 100.0), ("car", 100.0, 220.0)])
    storage.save_weapon_holds(conn, wraith[1], [("p2020", 0.0, 10.0), ("r301", 10.0, 150.0)])
    storage.insert_match(conn, {"ended_at": f"{now - timedelta(days=1):%Y-%m-%d %H:%M:%S}", "player_name": "ImperialHzd",
                                "mode": "ranked", "legend": "恶灵", "placement": 20, "kills": 0, "damage": 0,
                                "rank_tier": "钻石", "needs_review": 1, "review_note": "名次对不上"})
    old = storage.insert_match(conn, {"ended_at": f"{now - timedelta(days=10):%Y-%m-%d %H:%M:%S}",
                                      "player_name": "ImperialHzd", "mode": "ranked", "legend": "罗芭", "placement": 3,
                                      "kills": 1, "damage": 300, "rank_tier": "白金"})
    storage.save_weapon_holds(conn, old, [("nemesis", 0.0, 200.0)])
    storage.insert_match(conn, {"ended_at": f"{now - timedelta(days=1, hours=5):%Y-%m-%d %H:%M:%S}",
                                "player_name": "ImperialHzd", "mode": "pubs", "legend": "动力小子", "placement": 4,
                                "kills": 6, "damage": 1600})
    storage.insert_match(conn, {"ended_at": f"{now - timedelta(days=1, hours=7):%Y-%m-%d %H:%M:%S}",
                                "player_name": "ImperialHzd", "mode": None, "legend": "恶灵", "placement": 11,
                                "kills": 1, "damage": 400})
    storage.insert_match(conn, {"ended_at": f"{now - timedelta(days=1, hours=6):%Y-%m-%d %H:%M:%S}",
                                "player_name": "ImperialHzd", "mode": "wildcard", "legend": "寻血犬", "placement": 6,
                                "kills": 3, "damage": 900})
    storage.save_lobby(conn, {"read_at": f"{now:%Y-%m-%d %H:%M:%S}", "player_name": "ImperialHzd",
                                      "rank_tier": "钻石", "rank_division": 4, "rank_progress": 120, "score": 8120})
    conn.close()
    return path


def rows_of(page):
    """表格里每一行的第一格（传奇名或组合；卡片上的组合是读屏文字"恶灵、罗芭、命脉"）。"""
    return [re.sub(r"<[^>]+>|\s", "", r) for r in re.findall(r'<th scope="row">(.*?)</th>', page, re.S)]


def strip(html):
    return re.sub(r"<[^>]+>|\s", "", html)


def podium(section):
    """卡片上的前三名（颁奖台，2026-11-08；HTML 里按 1、2、3 的顺序）：[(名字或组合, "你"那一行的文字或 None, 颜色, 台子上的名次)]。"""
    out = []
    for slot in re.findall(r'<li class="podium-slot podium-\d">(.*?)</li>', section, re.S):
        who = re.search(r'<div class="podium-who">(.*?)</div>', slot, re.S)
        you = re.search(r'<div class="podium-meta podium-you">(.*?)</div>', slot, re.S)
        vs = re.search(r"you-(better|worse|same)", you.group(1)) if you else None
        step = re.search(r'<div class="podium-step" aria-hidden="true"><span class="num">(\d)</span>', slot)
        out.append((strip(who.group(1)) if who else None, strip(you.group(1)) if you else None,
                    vs.group(1) if vs else None, int(step.group(1)) if step else None))
    return out


def card_rows(section):
    """卡片上从第一名往下：颁奖台上的前三名，再接下面表格里的。"""
    return [p[0] for p in podium(section)] + rows_of(section)


def card_you(section, name):
    """卡片上某个传奇的"你"：在颁奖台上就读台上那一行（没用过时不写，当作"—"），否则读表格那一格。格式和 you_cell 一样。"""
    for who, you, vs, _ in podium(section):
        if who == name:
            return (you.removeprefix("你").replace("·", ""), vs) if you else ("—", None)
    return you_cell(section, name)


def you_cell(page, name):
    """传奇热度里某个传奇那一行"你"那一格的文字和颜色（better / worse / same），没有返回 None。"""
    row = re.search(rf'{name}</span></th>(.*?)</tr>', page, re.S)
    if not row:
        return None
    cell = re.search(r'<td class="right you-col">(.*?)</td>', row.group(1), re.S).group(1)
    vs = re.search(r"you-(better|worse|same)", cell)
    return re.sub(r"<[^>]+>|\s", "", cell), vs.group(1) if vs else None


def weapon_section(page):
    """大家常用的武器那张卡片。"""
    return page.split('id="h-weapons"')[1].split('id="h-you"')[0] if 'id="h-weapons"' in page else ""


def weapon_cell(page, name):
    """大家常用的武器里某把武器那一行：(占比, 拿过的局, "你"那一格的文字, 颜色)，没有返回 None。"""
    row = re.search(rf'<th scope="row">{re.escape(name)}</th>(.*?)</tr>', weapon_section(page), re.S)
    if not row:
        return None
    nums = re.findall(r'<span class="num">([^<]*)</span>|<td class="right num">([^<]*)</td>', row.group(1))
    cell = re.search(r'<td class="right you-col">(.*?)</td>', row.group(1), re.S).group(1)
    vs = re.search(r"you-(better|worse|same)", cell)
    return nums[0][0], nums[1][1], re.sub(r"<[^>]+>|\s", "", cell), vs.group(1) if vs else None


def tile(page, label):
    """你在 Evo 玩家中：某一格的数字和"超过多少"。"""
    found = re.search(rf'<div class="label">{label}</div>\s*<div class="beat-value num">(.*?)</div>(.*?)</div>\s*</div>',
                      page, re.S)
    if not found:
        return None
    beat = re.search(r"超过 <span class=\"num\">(\d+)%</span>", found.group(2))
    return found.group(1), int(beat.group(1)) if beat else None


def checks():
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]

    def page(url="/stats?view=all&range=all"):  # 默认看本赛季（2026-11-03），这里测的是"全部"
        return client.get(url).get_data(as_text=True)

    # ---- 没开匿名统计 ----
    for value in (None, False):
        app_settings.set_value(telemetry.CONSENT_KEY, value)
        Handler.requests.clear()
        locked = page()
        refresh = client.post("/stats/everyone/refresh", data={"token": token}).get_json()
        out[f"{'没回答' if value is None else '点了不了'}：锁住（锁、开启按钮、后面的示意读屏跳过、点不到），不下载"] = (
            "开启匿名统计后可以查看全体玩家的数据" in locked and 'class="locked-icon"' in locked
            and re.search(r'class="card stats-card locked-preview" aria-hidden="true" inert', locked) is not None
            and 'id="everyone-refresh"' not in locked and refresh["ok"] is False and not Handler.requests)
    locked_part = client.get("/stats/legends?view=all")
    out["锁住时打开完整的表格：回到卡片那页（锁在那里），不下载"] = (
        locked_part.status_code == 302
        and locked_part.headers["Location"].endswith("/stats?view=all&range=season&mode=ranked&tier=all") and not Handler.requests)
    out["锁住时：开启按钮发 on=1，开好回到全体玩家；能去设置页关闭"] = (
        re.search(r'name="on" value="1">\s*<input type="hidden" name="next" value="/stats\?view=all">', locked) is not None
        and "/settings#stats" in locked)

    mine = page("/stats")
    out["数据页\"我的\"：上面有切换（我的 / 全体玩家），选中的是我的"] = (
        'aria-current="page">我的</a>' in mine and 'href="/stats?view=all"' in mine)

    reply = client.post("/settings/telemetry", data={"token": token, "on": "1", "next": "/stats?view=all"})
    out["点\"开启匿名统计\"：开启了，回到全体玩家"] = (
        telemetry.consent() is True and reply.status_code == 302 and reply.headers["Location"].endswith("/stats?view=all"))

    # ---- 开了，还没下载过 ----
    global_stats.CACHE_PATH.unlink(missing_ok=True)
    Handler.requests.clear()
    first = page()
    out["开了、还没下载过：写\"正在下载\"，页面打开就自动下载（页面本身不等网络）"] = (
        "正在下载全体玩家的数据" in first and "refresh();" in first and not summary_gets())
    result = client.post("/stats/everyone/refresh", data={"token": token}).get_json()
    gets = summary_gets()
    out["刷新：下载一次汇总，存进数据文件夹"] = (
        result == {"ok": True, "error": None} and len(gets) == 1 and global_stats.cached() is not None)
    install = app_settings.get(telemetry.ID_KEY)
    out["下载时只要汇总：GET /v1/summary，不带匿名编号"] = (
        gets[0][1] == "/v1/summary" and install not in json.dumps(gets[0][2])
        and gets[0][2].get("User-Agent") == f"Evo/{storage.APP_VERSION}")

    full = page()
    out["下载好：人数、局数、更新时间（本机时间），有刷新按钮，不再自动下载"] = (
        "12</span> 名玩家" in full and "340</span> 局" in full and "更新于 今天" in full
        and 'id="everyone-refresh"' in full and "refresh();" not in full)
    hot, combos = page("/stats/legends?view=all&range=all"), page("/stats/combos?view=all&range=all")
    out["两列卡片：传奇热度、热门组合、大家常用的武器、你在 Evo 玩家中；段位分布在下面"] = (
        re.search(r'<div class="stats-grid">.*id="h-hot".*id="h-combos".*id="h-weapons".*id="h-you".*</div>\s*<details', full, re.S)
        is not None)
    hot_card = full.split('id="h-combos"')[0]
    combo_card = full.split('id="h-combos"')[1].split('id="h-weapons"')[0]
    out["传奇热度：卡片上列前 5 个（按出场次数，有\"你\"），\"查看全部 10 个传奇\"打开完整的表格（10 个）"] = (
        card_rows(hot_card) == LEGENDS[:5] and card_you(hot_card, "恶灵") not in (None, ("—", None))
        and '<a class="peek-more" href="/stats/legends?view=all&amp;range=all&amp;mode=ranked&amp;tier=all">' in full
        and "查看全部 <span class=\"num\">10</span> 个传奇" in full and rows_of(hot) == LEGENDS)
    out["前三名在颁奖台上（HTML 里按 1、2、3 的顺序，台子上写着名次），第四、第五在下面的表格"] = (
        [p[0] for p in podium(hot_card)] == LEGENDS[:3] and [p[3] for p in podium(hot_card)] == [1, 2, 3]
        and rows_of(hot_card) == LEGENDS[3:5] and '<ol class="podium podium-legend" aria-label="前三名">' in hot_card
        and '<span class="sr-only">第 1 名：</span>' in hot_card)
    out["第四、第五前面写着名次 4、5（接着台上的 1、2、3）"] = (
        re.findall(r'<td class="rest-rank num">(\d)</td>', hot_card) == ["4", "5"]
        and re.findall(r'<td class="rest-rank num">(\d)</td>', combo_card) == ["4", "5"])
    blank = 'class="podium-meta podium-you-blank" aria-hidden="true"'
    out["\"你\"那一行总是留着（没用过的是空行），两张卡片的颁奖台一样高"] = all(
        len(podium(card)) == 3 and card.count(blank) == 3 - sum(1 for p in podium(card) if p[1])
        for card in (hot_card, combo_card)) and any(p[1] for p in podium(hot_card))
    out["热门组合：卡片上列前 5 个（前三个在颁奖台上，只放头像，名字在悬停和读屏里），完整的表格 7 个"] = (
        len(card_rows(combo_card)) == 5 and len(podium(combo_card)) == 3 and len(rows_of(combo_card)) == 2
        and podium(combo_card)[0][0] == "、".join(COMBOS[0])
        and f'title="{"、".join(COMBOS[0])}"' in full and "查看全部 <span class=\"num\">7</span> 个组合" in full
        and len(rows_of(combos)) == 7)
    out["完整的表格没有颁奖台（全都是表格行）"] = 'class="podium' not in hot and 'class="podium' not in combos
    out["完整的表格：\"← 全体玩家\"回到卡片那页，没有\"我的 / 全体玩家\"切换"] = (
        '<a class="back-link" href="/stats?view=all&amp;range=all&amp;mode=ranked&amp;tier=all">' in hot
        and "stats-tabs" not in hot and 'class="peek-more"' not in hot)
    out["\"你\"：恶灵 5 局（待确认那局算局数、不算名次）场均 8.0，比全体 9.5 好，有箭头和读屏文字"] = (
        you_cell(hot, "恶灵") == ("8.0（比全体好）5局", "better"))
    out["\"你\"：罗芭 1 局（名次 3）；没用过的传奇写\"—\""] = (
        you_cell(hot, "罗芭") == ("3.0（比全体好）1局", "better") and you_cell(hot, "探路者") == ("—", None))
    combo_you = re.search(r"命脉.*?恶灵.*?罗芭.*?<td class=\"right you-col\">(.*?)</td>", combos.split('id="h-combos"')[1],
                          re.S)
    out["热门组合的\"你\"：恶灵 + 罗芭 + 命脉打了 4 局"] = (
        combo_you is not None and "4 局" in combo_you.group(1))
    out["你在 Evo 玩家中：场均名次 7.0（不算待确认的局），比 5 个人里的 4 个好"] = tile(full, "场均名次") == ("7.0", 80)
    out["你在 Evo 玩家中：场均伤害 700，超过 40% 的玩家；胜率 0.0%"] = (
        tile(full, "场均伤害") == ("700", 40) and tile(full, "胜率")[0] == "0.0%")
    tiers = re.search(r'<ul class="tier-list">(.*?)</ul>', full, re.S)
    out["段位分布（收起来）：按段位从低到高，你的段位标\"你\""] = (
        '<details class="card stats-card more-card">' in full and tiers is not None
        and re.findall(r'<span class="tier-name">([^<]+)', tiers.group(1)) == ["黄金", "白金", "钻石"]
        and re.search(r'<li class="you">\s*<span class="tier-name">钻石<span class="you-tag">你</span>', tiers.group(1)))

    guns_page = page("/stats/weapons?view=all&range=all")
    guns_card, guns = weapon_section(full), weapon_section(guns_page)
    out["大家常用的武器：卡片上列前 5 把（按占比，显示中文名），完整的表格 10 把；两边都写记下了几局"] = (
        rows_of(guns_card) == WEAPON_NAMES[:5] and "查看全部 <span class=\"num\">10</span> 把武器" in guns_card
        and rows_of(guns) == WEAPON_NAMES
        and all("记下了武器的 <span class=\"num\">120</span> 局" in g for g in (guns_card, guns)))
    out["大家常用的武器：占比、拿过的局；横条读屏跳过（数字在旁边）"] = (
        weapon_cell(guns_page, "R-301")[:2] == ("20.0%", "50%") and weapon_cell(guns_page, "new_gun_s31")[:2] == ("2.0%", "5%")
        and guns.count('class="bar pick-bar" aria-hidden="true"') == 10)
    out["武器的\"你\"：R-301 占你拿武器时间的 33.3%（130 ÷ 390 秒，60 秒以内的不算）、2 局；不分好坏；没拿过写\"—\""] = (
        weapon_cell(guns_page, "R-301")[2:] == ("33.3%2局", "same") and weapon_cell(guns_page, "C.A.R.")[2] == "30.8%1局"
        and weapon_cell(guns_page, "复仇女神")[2] == "35.9%1局" and weapon_cell(guns_page, "平行步枪")[2:] == ("—", None))

    week = page("/stats?view=all&range=7d")
    out["武器近 7 天：你的局只算 7 天以内（罗芭那局的复仇女神不算），R-301 占 52.0%"] = (
        rows_of(weapon_section(week)) == ["R-301"]
        and weapon_cell(page("/stats/weapons?view=all&range=7d"), "R-301")[2] == "52.0%2局")
    week_card = week.split('id="h-combos"')[0]
    out["近 7 天：用近 7 天的汇总，你的局只算 7 天以内（罗芭那局 10 天前，不算）"] = (
        card_rows(week_card) == ["罗芭", "恶灵"] and card_you(week_card, "罗芭") == ("—", None)
        and "5</span> 名玩家" in week)
    out["不到三个时：颁奖台上有几个放几个，下面没有表格"] = (
        len(podium(week_card)) == 2 and "podium-rest" not in week_card)
    diamond = page("/stats?view=all&range=all&tier=diamond")
    out["钻石：用钻石的汇总，筛选按钮选中钻石"] = (
        card_rows(diamond.split('id="h-combos"')[0]) == ["探路者"] and 'aria-current="true">钻石</a>' in diamond)
    pubs = page("/stats?view=all&range=all&mode=pubs&tier=diamond")
    pubs_card = pubs.split('id="h-combos"')[0]
    out["匹配：没有段位按钮；认出是匹配的局才算进来（没认出模式的不算）"] = (
        "段位</span>" not in pubs and card_rows(pubs_card) == ["动力小子"]
        and card_you(pubs_card, "动力小子") == ("4.0（比全体好）1局", "better"))
    other = page("/stats?view=all&range=all&mode=other")
    other_card = other.split('id="h-combos"')[0]
    out["其他：单独一份，能单独筛；没认出模式的那局算在这里，不在匹配"] = (
        "段位</span>" not in other and card_rows(other_card) == ["恶灵"]
        and '<a href="/stats?view=all&amp;range=all&amp;mode=other" class="on"' in other)
    out["汇总里没有武器（老的统计服务器、还没人发过）：写\"还没有记下武器的对局\"，不写局数"] = (
        "这个范围里还没有记下武器的对局" in weapon_section(pubs) and "记下了武器的" not in weapon_section(pubs))
    wild = page("/stats?view=all&range=all&mode=wildcard&tier=diamond")
    wild_card = wild.split('id="h-combos"')[0]
    out["外卡：单独一份汇总，能单独筛；没有段位按钮；自己的外卡局算进这一份"] = (
        "段位</span>" not in wild and card_rows(wild_card) == ["寻血犬"]
        and card_you(wild_card, "寻血犬") == ("6.01局", "same")
        and '<a href="/stats?view=all&amp;range=all&amp;mode=wildcard&amp;tier=all" class="on"' in wild)
    out["外卡不算进匹配：匹配那一份里没有自己的外卡局（只有认出是匹配的那局）"] = (
        card_rows(pubs_card) == ["动力小子"])
    buttons = re.findall(r'aria-label="模式">(.*?)</div>', other, re.S)[0]
    out["模式按钮只有排位、匹配、外卡、其他（没有全部模式、大逃杀、未知）"] = (
        re.findall(r">([^<>]+)</a>", buttons) == ["排位", "匹配", "外卡", "其他"])
    # 自己的局：四种模式加起来就是全部，没认出模式的那局算"其他"
    with panel_app.app.test_request_context("/"):
        own = storage.all_matches(panel_app.db())
        counts = {key: len(global_stats._mine(own, SUMMARY, "all", key, "all"))
                  for key in ("ranked", "pubs", "wildcard", "other")}
    out["自己的局：排位、匹配、外卡、其他加起来是全部，没认出模式的那局算其他"] = (
        sum(counts.values()) == len(own) and counts["other"] == 1 and counts["wildcard"] == 1)
    deep = page("/stats/legends?view=all&range=all&tier=diamond")
    out["完整的表格带着筛选：按钮留在这一页，\"← 全体玩家\"回到同样筛选的卡片"] = (
        rows_of(deep) == ["探路者"] and 'href="/stats/legends?view=all&amp;range=7d&amp;mode=ranked&amp;tier=diamond"' in deep
        and '<a class="back-link" href="/stats?view=all&amp;range=all&amp;mode=ranked&amp;tier=diamond">' in deep)
    out["不认识的完整表格（全体玩家没有队友表）：404"] = (
        client.get("/stats/mates?view=all").status_code == 404 and client.get("/stats/x?view=all").status_code == 404)
    out["网址里不认识的筛选：用默认（本赛季、排位、全部段位）"] = (
        global_stats.choose({"range": "x", "mode": "y", "tier": "z"}) == ("season", "ranked", "all"))

    # ---- 本赛季（2026-11-03 加的，默认）----
    plain = page("/stats?view=all")
    out["本赛季（默认）：存着的是服务器按赛季算以前的汇总，写明，给出去全部的链接，不摆空卡片"] = (
        "统计服务器还没有按赛季汇总" in plain and 'href="/stats?view=all&amp;range=all&amp;mode=ranked&amp;tier=all"' in plain
        and 'class="stats-grid"' not in plain and 'aria-current="true">本赛季</a>' in plain)
    with_season = {**SUMMARY, "season": 31, "season_from": RECENT_FROM,
                   "slices": {**SUMMARY["slices"], "season.ranked.all": part(3, 40, [legend("罗芭", 12, 8.5),
                                                                                    legend("恶灵", 9, 9.0)])},
                   "tiers": {**SUMMARY["tiers"], "season": {"players": 3, "counts": {"钻石": 3}}}}
    plain_body, Handler.body = Handler.body, json.dumps(with_season, ensure_ascii=False).encode("utf-8")
    client.post("/stats/everyone/refresh", data={"token": token})
    season = page("/stats?view=all")
    Handler.body = plain_body
    client.post("/stats/everyone/refresh", data={"token": token})
    out["本赛季：用本赛季的汇总，你的局只算开赛那天以后的（罗芭那局 10 天前，不算），按钮写着从哪天算起"] = (
        card_rows(season.split('id="h-combos"')[0]) == ["罗芭", "恶灵"]
        and card_you(season.split('id="h-combos"')[0], "罗芭") == ("—", None)
        and "3</span> 名玩家" in season and f'title="从 {RECENT_FROM[5:].replace("-", "/")} 算起' in season)

    # ---- 什么时候重新下载 ----
    Handler.requests.clear()
    cache = global_stats.cached()
    later = datetime.strptime(cache["fetched_at"], "%Y-%m-%d %H:%M:%S")
    out["24 小时内不重新下载，过了 24 小时（或电脑时间往回调了）自动下载"] = (
        not global_stats.stale(cache, later + timedelta(hours=23)) and global_stats.stale(cache, later + timedelta(hours=24))
        and global_stats.stale(cache, later - timedelta(minutes=5)) and "refresh();" not in page() and not summary_gets())

    # ---- 下载不成 ----
    before = global_stats.CACHE_PATH.read_text(encoding="utf-8")
    Handler.status = 500
    error = global_stats.fetch()
    Handler.status = 200
    out["服务器出错：写明原因，不覆盖已存的"] = (
        error["ok"] is False and "500" in error["error"] and global_stats.CACHE_PATH.read_text(encoding="utf-8") == before)
    url = telemetry.STATS_URL
    telemetry.STATS_URL = "http://127.0.0.1:9"  # 没有服务器的端口
    error = global_stats.fetch()
    telemetry.STATS_URL = url
    out["连不上：写明连不上"] = error["ok"] is False and "连不上" in error["error"]
    good = Handler.body
    Handler.body = json.dumps({**SUMMARY, "v": 2}).encode("utf-8")
    bad_format = global_stats.fetch()
    Handler.body = b"<html>not json"
    not_json = global_stats.fetch()
    Handler.body = good
    out["格式不对（不认识的版本、不是 JSON）：不存"] = (
        not bad_format["ok"] and not not_json["ok"] and global_stats.CACHE_PATH.read_text(encoding="utf-8") == before)
    Handler.gzip = True
    zipped = global_stats.fetch()
    Handler.gzip = False
    out["服务器压缩过的回答（gzip）也读得出"] = zipped["ok"] and global_stats.cached()["summary"] == SUMMARY
    out["算\"超过多少\"：一样的算一半；越小越好的反过来；没有可比的不写"] = (
        global_stats.beat([1, 2, 2, 3], 2, 0, False) == 0.5 and global_stats.beat([1, 2, 3, 4], 1, 0, True) == 0.875
        and global_stats.beat([], 5, 0, False) is None and global_stats.beat([1], None, 0, False) is None)

    # ---- 并发刷新不持锁且合并请求 ----
    entered, release = threading.Event(), threading.Event()
    Handler.requests.clear()
    Handler.entered, Handler.release = entered, release
    lock_free = False
    results = []
    threads = []
    try:
        leader = threading.Thread(target=lambda: results.append(global_stats.fetch()))
        leader.start()
        threads.append(leader)
        if entered.wait(5):
            lock_free = global_stats._lock.acquire(blocking=False)
            if lock_free:
                global_stats._lock.release()
            for _ in range(3):
                t = threading.Thread(target=lambda: results.append(global_stats.fetch()))
                t.start()
                threads.append(t)
            time.sleep(0.05)
    finally:
        release.set()
        for t in threads:
            t.join(5)
        Handler.entered = Handler.release = None
    tmps = list(global_stats.CACHE_PATH.parent.glob(f"{global_stats.CACHE_PATH.name}*.tmp"))
    out["网络阻塞期间不持锁"] = lock_free
    out["并发刷新合并为单次请求、返回独立副本且无临时文件残留"] = (
        len(summary_gets()) == 1 and len(results) == 4
        and all(r == {"ok": True, "error": None} for r in results)
        and len({id(r) for r in results}) == 4 and not tmps)

    saved_before = global_stats.CACHE_PATH.read_text(encoding="utf-8")
    entered, release = threading.Event(), threading.Event()
    Handler.requests.clear()
    Handler.status = 500
    Handler.entered, Handler.release = entered, release
    err_results = []
    err_threads = []
    try:
        leader = threading.Thread(target=lambda: err_results.append(global_stats.fetch()))
        leader.start()
        err_threads.append(leader)
        if entered.wait(5):
            for _ in range(3):
                t = threading.Thread(target=lambda: err_results.append(global_stats.fetch()))
                t.start()
                err_threads.append(t)
            time.sleep(0.05)
    finally:
        release.set()
        for t in err_threads:
            t.join(5)
        Handler.entered = Handler.release = None
        Handler.status = 200
    recovered = global_stats.fetch()
    out["并发异常不死锁、不覆盖有效缓存且后续刷新正常恢复"] = (
        all(not t.is_alive() for t in err_threads) and len(summary_gets()) == 2
        and len(err_results) == 4 and all(r["ok"] is False and "500" in r["error"] for r in err_results)
        and global_stats.CACHE_PATH.read_text(encoding="utf-8") == saved_before and recovered == {"ok": True, "error": None})

    # ---- 关掉匿名统计以后 ----
    Handler.requests.clear()
    client.post("/settings/telemetry", data={"token": token, "on": "0", "next": "/settings"})
    off = page()
    out["关掉匿名统计以后：又锁上，不显示存着的数据，不下载"] = (
        "开启匿名统计后可以查看全体玩家的数据" in off and "传奇热度</h2>" in off and "名玩家" not in off
        and 'id="h-hot"' not in off and not summary_gets())
    out["没带口令：刷新被拒绝"] = client.post("/stats/everyone/refresh").status_code == 403
    return out


def main():
    print("数据页\"全体玩家\"（开了匿名统计才能看、下载汇总、和自己比、筛选、连不上）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url, db = telemetry.STATS_URL, panel_app.app.config["DB"]
    telemetry.STATS_URL = f"http://127.0.0.1:{server.server_address[1]}"  # 绝不连到真正的统计服务器
    keys = (telemetry.CONSENT_KEY, telemetry.SINCE_KEY, telemetry.ID_KEY, telemetry.PING_KEY, telemetry.LAST_KEY,
            "update_auto")
    app_settings.set_value("update_auto", False)  # 免得页面顶部问要不要自动检查
    panel_app.app.config["DB"] = new_db()
    try:
        result = checks()
    finally:
        telemetry.STATS_URL, panel_app.app.config["DB"] = url, db
        server.shutdown()
        for key in keys:
            app_settings.set_value(key, None)
        global_stats.CACHE_PATH.unlink(missing_ok=True)
        telemetry.SENT_PATH.unlink(missing_ok=True)
    return report(result)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
