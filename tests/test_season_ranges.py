"""按赛季看（2026-11-03 用户决定：新赛季从 0 开始算，能切到上赛季）：config/seasons.json、code/seasons.py，
总览页、数据页"我的"的范围按钮（本赛季 / 上赛季 / 近 30 局 / 今天 / 全部，默认本赛季），战绩页的赛季筛选。
"全体玩家"的本赛季见 tests/test_global_stats.py；统计服务器那边（server/stats/worker.js）没有自动测试，见 docs/底座.md。

用的是临时数据库（第 30 赛季打了 3 局、读过一次大厅；第 31 赛季读过一次大厅、打了 2 局），不用截图。
别的测试里只有一个从 2000 年开始的赛季（tests/fake_game.py），这里换成第 30、31 赛季，测完换回去。

运行：python tests/test_season_ranges.py
"""

import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from fake_game import TEST_SEASONS, report  # 要在项目代码之前导入（设置临时数据文件夹）

import calibration  # noqa: E402
import panel_app  # noqa: E402
import panel_overview
import panel_ranges
import panel_share
import seasons  # noqa: E402
import storage  # noqa: E402

# 测试用的赛季（电脑上的时间，和配置换算以后一样的写法）：第 31 赛季从 11-03 19:00 起
SEASONS = [(30, "2026-08-04 19:00:00"), (31, "2026-11-03 19:00:00")]
S30_GAMES = [("2026-10-20 21:00:00", "钻石", "II", 400, -20, 12), ("2026-10-24 22:00:00", "钻石", "II", 460, 60, 3),
             ("2026-10-27 00:20:00", None, None, None, -60, 18)]  # 最后一局没进经验值页、没有段位
S31_GAMES = [("2026-11-03 20:10:00", "白银", "I", 707, 19, 11), ("2026-11-04 21:00:00", "黄金", "IV", 30, 73, 2)]


def module_checks():
    out = {}
    s = SEASONS
    expected = datetime(2026, 11, 3, 18, tzinfo=timezone.utc).astimezone().strftime(seasons.STAMP)
    real = seasons.load()
    out[f"配置：第 30、31 赛季，开赛时刻（UTC）换成电脑上的时间（第 31 赛季 {dict(real)[31]}）"] = (
        [n for n, _ in real][:2] == [30, 31] and dict(real)[31] == expected)
    out["现在是第几赛季：开赛那一刻起算新赛季；第一个赛季以前没有"] = (
        seasons.current(datetime(2026, 11, 3, 18, 59, 59), s) == 30 and seasons.current(datetime(2026, 11, 3, 19), s) == 31
        and seasons.current(datetime(2026, 1, 1), s) is None)
    out["上赛季：本赛季前面那个；第一个赛季没有上赛季"] = (
        seasons.previous(datetime(2026, 11, 5), s) == 30 and seasons.previous(datetime(2026, 10, 5), s) is None)
    out["一个赛季到下一个赛季开始为止；最后一个没有结束"] = (
        seasons.bounds(30, s) == ("2026-08-04 19:00:00", "2026-11-03 19:00:00")
        and seasons.bounds(31, s) == ("2026-11-03 19:00:00", None))
    out["每局按结束的时间归到赛季，没有时间的不算"] = (
        seasons.contains(30, "2026-11-03 18:59:59", s) and not seasons.contains(30, "2026-11-03 19:00:00", s)
        and seasons.contains(31, "2026-11-03 19:00:00", s) and not seasons.contains(31, None, s)
        and len(seasons.pick([{"ended_at": t} for t, *_ in S30_GAMES + S31_GAMES], 31, seasons=s)) == 2)
    return out


def calibration_checks():
    """大厅校准（calibration.py）：两次大厅中间换了赛季（段位重置）不核对；上个赛季没有段位的局不补新赛季的段位。"""
    out = {}
    conn = storage.connect(":memory:")
    log = []

    def lobby(when, tier, division, progress):
        from ranks import score
        reading = {"read_at": when, "player_name": "Me", "rank_tier": tier, "rank_division": division,
                   "rank_progress": progress, "score": score(tier, division, progress)}
        storage.save_lobby(conn, reading)
        calibration.calibrate(conn, reading, log.append)

    lobby("2026-11-02 20:00:00", "钻石", "II", 900)
    a = storage.insert_match(conn, {"ended_at": "2026-11-02 20:30:00", "player_name": "Me", "mode": "ranked", "rp_delta": 10,
                                    "rank_tier": "钻石", "rank_division": "II", "rank_progress": 910})
    lobby("2026-11-04 20:00:00", "钻石", "II", 100)  # 假设重置后还在钻石 II
    out[f"两次大厅中间换了赛季（重置后还在同一个大段）：不核对、不标待确认（{log[-1].strip()}）"] = (
        storage.get_match(conn, a)["needs_review"] == 0 and "换了赛季" in log[-1])
    b = storage.insert_match(conn, {"ended_at": "2026-11-03 18:30:00", "player_name": "Me", "mode": "ranked", "rp_delta": -20})
    conn.execute("DELETE FROM lobby_readings")
    lobby("2026-11-03 19:20:00", "白银", "I", 688)  # 开赛后 20 分钟回到大厅（一小时以内）
    row = storage.get_match(conn, b)
    out["开赛前半小时打完、没有段位的那局：不补新赛季重置后的段位"] = row["rank_tier"] is None and any("上个赛季" in l for l in log)
    # 补中间各局的段位（calibration.fill_ranks）：两次大厅中间换了赛季不补（故意让 RP 对得上、重置后还在同一个大段）
    conn = storage.connect(":memory:")
    for when, progress in (("2026-11-02 20:00:00", 600), ("2026-11-04 20:00:00", 580)):
        storage.save_lobby(conn, {"read_at": when, "player_name": "Me", "rank_tier": "钻石", "rank_division": "I",
                                  "rank_progress": progress, "score": 15000 + progress})
    c = storage.insert_match(conn, {"ended_at": "2026-11-03 13:00:00", "player_name": "Me", "mode": "ranked", "rp_delta": -20})
    out["补中间各局的段位：两次大厅中间换了赛季不补（RP 对得上、还在同一个大段也不补）"] = (
        calibration.fill_ranks(conn) == [] and storage.get_match(conn, c)["rank_tier"] is None)
    return out


def make_db(with_s31_games=True, extra_games=()):
    path = Path(tempfile.mkdtemp(prefix="evo-seasons-")) / "evo.db"
    conn = storage.connect(path)
    games = S30_GAMES + (S31_GAMES if with_s31_games else []) + list(extra_games)
    for i, (when, tier, division, progress, rp, place) in enumerate(games):
        storage.insert_match(conn, {"ended_at": when, "player_name": "Me", "mode": "ranked", "map": "风暴点",
                                    "legend": "亡灵", "placement": place, "kills": i, "assists": 1, "knockdowns": 2,
                                    "damage": 500 + i, "rp_delta": rp, "rp_source": "经验值页", "rank_tier": tier,
                                    "rank_division": division, "rank_progress": progress, "needs_review": 0})
    for when, tier, division, progress, score in (("2026-10-26 23:58:30", "钻石", "I", 600, 15600),
                                                  ("2026-11-03 19:52:30", "白银", "I", 688, 5438)):
        storage.save_lobby(conn, {"read_at": when, "player_name": "Me", "rank_tier": tier, "rank_division": division,
                                  "rank_progress": progress, "score": score})
    conn.close()
    panel_app.app.config.update(DB=path, TESTING=True)
    return panel_app.app.test_client()


def stat(page, label):
    m = re.search(rf'<div class="label">{label}</div>\s*<div class="stat-value[^"]*"[^>]*>([^<]*)<', page)
    return m[1] if m else None


def recent_count(page):
    return len(re.findall(r'class="recent-row"', page))


def on(page):
    """选中的范围按钮。"""
    return re.findall(r'aria-current="true"[^>]*>([^<]+)</a>', page)


def panel_checks():
    out = {}
    client = make_db()
    get = lambda url: client.get(url).get_data(as_text=True)  # noqa: E731
    home, last, every, recent = get("/"), get("/?range=last"), get("/?range=all"), get("/?range=30")
    out["总览页：范围按钮本赛季 / 上赛季 / 近 30 局 / 全部，默认本赛季，悬停写着第几赛季、从哪天起"] = (
        re.findall(r'aria-label="统计范围">(.*?)</div>', home, re.S) and
        re.findall(r'>(本赛季|上赛季|近 30 局|全部)</a>', home)[:4] == ["本赛季", "上赛季", "近 30 局", "全部"]
        and on(home) == ["本赛季"] and 'title="第 31 赛季：11/03 起"' in home
        and 'title="第 30 赛季：08/04 起，到 11/03"' in home and 'href="/?range=season"' not in home)
    out[f"本赛季：只算第 31 赛季的 2 局（统计 {stat(home, '统计局数')}、最近对局 {recent_count(home)} 局），段位是本赛季最后读到的"] = (
        stat(home, "统计局数") == "2" and recent_count(home) == 2 and "本赛季 RP" in home and "+92" in home
        and "黄金 IV" in home and "当前段位" in home)
    out[f"上赛季：只算第 30 赛季的 3 局（{stat(last, '统计局数')}），段位卡片是上赛季结束时的（大厅读到的钻石 I）"] = (
        stat(last, "统计局数") == "3" and recent_count(last) == 3 and "上赛季结束时的段位" in last and "钻石 I" in last
        and "上赛季 RP" in last and on(last) == ["上赛季"])
    out[f"全部 5 局、近 30 局 5 局，段位卡片都是现在的（{stat(every, '统计局数')}、{stat(recent, '统计局数')}）"] = (
        stat(every, "统计局数") == "5" and stat(recent, "统计局数") == "5" and "黄金 IV" in every and "黄金 IV" in recent)
    out["分享（用户没要求按赛季）：本赛季时还是\"近 30 局概况\""] = "近 30 局概况" in home and "本赛季概况" not in home
    out["最近对局的\"查看全部\"：本赛季去战绩页的本赛季，上赛季去上赛季，近 30 局、全部去全部"] = (
        'href="/matches">查看全部' in home and 'href="/matches?range=last">查看全部' in last
        and 'href="/matches?range=all">查看全部' in every and 'href="/matches?range=all">查看全部' in recent)

    stats, stats_last = get("/stats"), get("/stats?range=last")
    out["数据页\"我的\"：同样四个按钮，默认本赛季（2 局），上赛季 3 局"] = (
        on(stats)[-1:] == ["本赛季"] and "range-empty" not in stats and 'class="stats-grid"' in stats
        and on(stats_last)[-1:] == ["上赛季"] and "亡灵" in stats_last)

    matches, matches_last, matches_all = get("/matches"), get("/matches?range=last"), get("/matches?range=all")
    total = lambda page: re.search(r"共 (\d+) 局", page)[1] if re.search(r"共 (\d+) 局", page) else None  # noqa: E731
    out[f"战绩页：赛季筛选本赛季 / 上赛季 / 全部（没有近 30 局），默认本赛季（{total(matches)} / {total(matches_last)} / {total(matches_all)} 局）"] = (
        total(matches) == "2" and total(matches_last) == "3" and total(matches_all) == "5"
        and re.findall(r'aria-label="赛季">(.*?)</div>', matches, re.S) and "近 30 局" not in matches
        and on(matches) == ["本赛季"])
    conn = storage.connect(panel_app.app.config["DB"])
    old_id = conn.execute("SELECT match_id FROM matches WHERE ended_at < '2026-11-01' ORDER BY ended_at LIMIT 1").fetchone()[0]
    conn.execute("UPDATE matches SET needs_review = 1, review_note = '请核对' WHERE match_id = ?", (old_id,))
    conn.commit()
    conn.close()
    opened, review = get(f"/matches?open={old_id}"), get("/matches?review=1")
    out["点开上赛季的一局（网址里没写赛季）：自动看上赛季，那一局在列表里，翻页、筛选的链接带着上赛季"] = (
        on(opened) == ["上赛季"] and f'id="m{old_id}"' in opened and "range=last" in opened
        and total(opened) == "3")
    out["只看待确认（顶部提醒按全部赛季算）：看全部赛季，上赛季那一局在里面"] = (
        on(review) == ["全部"] and total(review) == "1" and f'id="m{old_id}"' in review)

    empty_client = make_db(with_s31_games=False)
    get = lambda url: empty_client.get(url).get_data(as_text=True)  # noqa: E731
    fresh, fresh_stats, fresh_matches = get("/"), get("/stats"), get("/matches")
    text = "本赛季（第 31 赛季：11/03 起）还没有对局，打完一局就会算进来"
    out["新赛季刚开始（只读过一次大厅）：总览页段位是大厅读到的白银 I 688，统计都是\"—\""] = (
        "白银 I" in fresh and ">688<" in fresh and stat(fresh, "统计局数") == "0" and stat(fresh, "胜率") == "—")
    out["胜率不再标红（2026-11-19 用户要求）：统计数字六格都是一样的颜色"] = (
        all(page.count('class="stat-value num" data-count') == 6 and "stat-value num accent" not in page for page in (home, fresh)))
    out["新赛季刚开始：最近对局、数据页、战绩页都写明本赛季还没有对局，给出去上赛季、全部的链接"] = (
        all(text in page for page in (fresh, fresh_stats, fresh_matches))
        and '看看<a class="text-link" href="/?range=last" title="第 30 赛季：08/04 起，到 11/03">上赛季</a>或' in fresh
        and 'href="/stats?range=all"' in fresh_stats and 'class="stats-grid"' not in fresh_stats
        and 'href="/matches?range=last"' in fresh_matches)

    seasons.SEASONS[:] = [SEASONS[1]]
    only = get("/")
    out["配置里只有一个赛季：没有\"上赛季\"按钮，网址里写了也当作本赛季"] = (
        "上赛季</a>" not in only and on(get("/?range=last")) == ["本赛季"])
    seasons.SEASONS[:] = SEASONS
    return out


def custom_range_checks():
    """自选日期（任选一段日期看 RP 走势和统计）：panel_ranges.custom_dates，总览页、数据页"我的"范围按钮后面的"自选日期"。
    网址里写成 range=起~止（都含），每天从早上 5 点算起；日期框提交的 from / to 换成 range 再打开。"""
    out = {}
    d = lambda text: datetime.strptime(text, "%Y-%m-%d").date()  # noqa: E731
    out["范围键：起~止，前后写反了照样认，日期写错了、不是自选日期的不认"] = (
        panel_ranges.custom_dates("2026-10-20~2026-10-24") == (d("2026-10-20"), d("2026-10-24"))
        and panel_ranges.custom_dates("2026-10-24~2026-10-20") == (d("2026-10-20"), d("2026-10-24"))
        and panel_ranges.custom_dates("2026-13-01~2026-10-20") is None and panel_ranges.custom_dates("season") is None
        and panel_ranges.custom_dates("2026-10-20") is None and panel_ranges.custom_dates(None) is None)
    out["每天从早上 5 点算起：10-20~10-24 是 10-20 05:00 到 10-25 05:00"] = (
        panel_ranges.custom_bounds(d("2026-10-20"), d("2026-10-24")) == ("2026-10-20 05:00:00", "2026-10-25 05:00:00"))
    label = panel_ranges.range_label("2026-10-20~2026-10-24")
    out[f"名字写成哪几天（{label}），只选一天的写一天（{panel_ranges.range_label('2026-10-26~2026-10-26')}）"] = (
        "10/20" in label and "10/24" in label and "–" in label
        and panel_ranges.range_label("2026-10-26~2026-10-26").endswith("10/26")
        and "–" not in panel_ranges.range_label("2026-10-26~2026-10-26"))

    client = make_db()
    get = lambda url: client.get(url).get_data(as_text=True)  # noqa: E731
    home = get("/")
    out["总览页：范围按钮后面有\"自选日期\"，日期框最早能选第一局那天、最晚到今天"] = (
        "<span>自选日期</span>" in home and 'name="from"' in home and 'name="to"' in home
        and 'min="2026-10-20"' in home and on(home) == ["本赛季"])
    week = get("/?range=2026-10-20~2026-10-24")
    out[f"10-20~10-24：只算这几天的 2 局（{stat(week, '统计局数')}），RP 合计 +40，段位是这段时间最后读到的钻石 II"] = (
        stat(week, "统计局数") == "2" and recent_count(week) == 2 and f"{label} RP" in week and "+40" in week
        and "这段时间最后的段位" in week and "钻石 II" in week and "<polyline" in week)
    out["选中时\"自选日期\"标成选中、写着是哪几天，别的范围按钮都不选中；日期框里填着选的日期"] = (
        on(week) == [] and 'class="on" aria-current="true"' in week and f"<span>{label}</span>" in week
        and 'value="2026-10-20"' in week and 'value="2026-10-24"' in week)
    out["走势图下面写第一局、最后一局的时间（不写\"N 局前\"）；\"查看全部\"去战绩页的全部赛季"] = (
        "10-20 21:00" in week and "10-24 22:00" in week and "局前" not in week
        and 'href="/matches?range=all">查看全部' in week)
    night = get("/?range=2026-10-26~2026-10-26")
    out[f"打到凌晨的局算前一天：10-26 这一天有 10-27 00:20 那局（{stat(night, '统计局数')}），段位是那天晚上大厅读到的钻石 I"] = (
        stat(night, "统计局数") == "1" and ">钻石 I<" in night and "-60" in night.replace("−", "-"))
    empty = get("/?range=2026-09-01~2026-09-02")
    out["这段时间没有对局：写明没有对局、没有读到段位，给出去别的范围的链接"] = (
        "还没有对局" in empty and "没有读到段位" in empty and stat(empty, "统计局数") == "0")
    out["日期写错了：当作默认的本赛季"] = on(get("/?range=2026-13-01~2026-10-01")) == ["本赛季"]
    # 手改网址写成很远的年份：以前结束那天再加一天超出 Python 的日期范围，总览页、数据页、六维图都报 500
    far = [client.get(url) for url in ("/?range=2026-01-01~9999-12-31", "/stats?range=0001-01-01~2026-10-24",
                                       "/radar?range=2026-01-01~9999-12-31")]
    out[f"年份太早、太晚（9999-12-31、0001-01-01）：当作写错了、回到本赛季，不报错（{[r.status_code for r in far]}）"] = (
        all(r.status_code == 200 for r in far) and panel_ranges.custom_dates("2026-01-01~9999-12-31") is None
        and panel_ranges.custom_dates("0001-01-01~2026-10-24") is None and on(far[0].get_data(as_text=True)) == ["本赛季"])

    moved = client.get("/?from=2026-11-04&to=2026-11-03")
    moved_stats = client.get("/stats/legends?from=2026-11-03&to=2026-11-04&mode=ranked")
    out[f"日期框提交的 from / to：换成 range=起~止 再打开（{moved.status_code} {moved.headers.get('Location')}）"] = (
        moved.status_code == 302 and moved.headers["Location"].endswith("/?range=2026-11-03~2026-11-04")
        and moved_stats.status_code == 302
        and moved_stats.headers["Location"].endswith("/stats/legends?mode=ranked&range=2026-11-03~2026-11-04"))
    stats = get("/stats?range=2026-11-03~2026-11-04")
    s31 = panel_ranges.range_label("2026-11-03~2026-11-04")
    out["数据页\"我的\"：也有自选日期，卡片标题写着哪几天，打开完整表格、换模式的链接带着这段日期"] = (
        f"传奇表现 · {s31}" in stats and "<span>自选日期</span>" not in stats and f"<span>{s31}</span>" in stats
        and 'href="/stats/legends?range=2026-11-03~2026-11-04"' in stats
        and 'href="/stats?range=2026-11-03~2026-11-04&amp;mode=ranked"' in stats)
    radar = client.get("/radar?size=big&range=2026-11-03~2026-11-04")
    out["六维图（后台换卡片）：认得自选日期，标题写着哪几天"] = radar.status_code == 200 and s31 in radar.get_data(as_text=True)
    out["战绩页没有\"自选日期\"（它有自己的赛季筛选）"] = "range-pick" not in get("/matches")
    return out


class FakeNow(datetime):
    """把"现在"定在 NOW（"今天"范围按 datetime.now() 算）。"""
    NOW = datetime(2026, 11, 5, 3, 30)

    @classmethod
    def now(cls, tz=None):
        return cls.NOW


def today_range_checks():
    """"今天"（2026-12-10 用户要的，看今天的发挥）：总览页、数据页"我的"的范围按钮，和"今日"一样从早上 5 点算起。
    "现在"定在 11-05 03:30：今天是 11-04 这一天（11-04 05:00 到 11-05 05:00），有 11-04 21:00 和凌晨 01:00 两局。"""
    out = {}
    clocks = (panel_ranges, panel_overview, panel_share)  # 原来都在 panel_app 里，用的同一个 datetime
    real = [m.datetime for m in clocks]
    for m in clocks:
        m.datetime = FakeNow
    try:
        client = make_db(extra_games=[("2026-11-05 01:00:00", "黄金", "IV", 120, 90, 5)])
        get = lambda url: client.get(url).get_data(as_text=True)  # noqa: E731
        home, today = get("/"), get("/?range=today")
        out["总览页：范围按钮本赛季 / 上赛季 / 近 30 局 / 今天 / 全部，悬停写着从早上 5 点算起"] = (
            re.findall(r'>(本赛季|上赛季|近 30 局|今天|全部)</a>', home)[:5] == ["本赛季", "上赛季", "近 30 局", "今天", "全部"]
            and 'href="/?range=today"' in home and "11/04 早上 5 点起" in home)
        out[f"今天：只算 11-04 晚上和凌晨 01:00 那 2 局（{stat(today, '统计局数')}），打到凌晨的局仍算这一天；段位卡片只写\"今日 RP\"，不重复写\"今天 RP\""] = (
            stat(today, "统计局数") == "2" and recent_count(today) == 2 and on(today) == ["今天"]
            and "今天 RP" not in today and "今日 RP" in today and "+163" in today)
        out["今天：段位卡片是现在的段位；走势图两头写时间（不写\"N 局前\"）；\"查看全部\"去战绩页的本赛季"] = (
            "当前段位" in today and "黄金 IV" in today and "<polyline" in today and "21:00" in today and "01:00" in today
            and "局前" not in today and 'href="/matches">查看全部' in today)
        stats = get("/stats?range=today")
        out["数据页\"我的\"：也有\"今天\"，卡片标题写\"今天\"，链接带着 range=today"] = (
            on(stats)[-1:] == ["今天"] and "传奇表现 · 今天" in stats and "range=today" in stats)
        out["战绩页没有\"今天\"（列表本来就是从新到旧分页的）"] = ">今天</a>" not in get("/matches")
        FakeNow.NOW = datetime(2026, 11, 6, 12, 0)
        empty = get("/?range=today")
        out["今天还没打：写明今天还没有对局、打完一局就会算进来，给本赛季、上赛季、全部的链接；段位卡片照样是现在的段位"] = (
            "还没有对局，打完一局就会算进来" in empty and stat(empty, "统计局数") == "0" and "黄金 IV" in empty
            and re.search(r'range-empty-links">看看<a[^>]*href="/"[^>]*>本赛季</a>、<a[^>]*href="/\?range=last"[^>]*>上赛季</a>'
                          r'或<a[^>]*href="/\?range=all"', empty) is not None)
    finally:
        for m, was in zip(clocks, real):
            m.datetime = was
        FakeNow.NOW = datetime(2026, 11, 5, 3, 30)
    return out


def countdown_checks():
    """总览页"赛季倒计时"（seasons.countdown_card、panel/templates/_season_countdown.html）：
    Split 1 / Split 2 切换、最后 24 小时精确到秒、已结束不出现负数、缺省配置隐藏、总览页左列「当前地图」下面（2026-12-03 从侧边栏挪回来）、
    设置页"常规"里的开关（默认开，关了不画）。"""
    out = {}
    meta = seasons.load_meta()
    out["配置：第 31 赛季带有 split2_start、end、end_estimated，第 30 赛季没有"] = (
        31 in meta and meta[31]["split2_start"] is not None and meta[31]["end"] is not None
        and meta[31]["end_estimated"] is True and meta[30]["end"] is None)

    # Split 1 进行中（2026-11-26 20:45 UTC = 柏林 21:45）：距 Split 1 约 18 天 21 小时，距赛季结束约 74 天 21 小时
    t_s1 = datetime(2026, 11, 26, 20, 45, tzinfo=timezone.utc)
    c1 = seasons.countdown_card(t_s1, seasons=SEASONS, meta=meta)
    out["Split 1 进行中：同时显示排位 Split 1 和第 31 赛季结束（带预计标记），进度在 0–100 之间"] = (
        c1 is not None and len(c1["slots"]) == 2
        and c1["slots"][0]["name"] == "排位 · Split 1" and c1["slots"][0]["left"] == "18 天 21 小时"
        and not c1["slots"][0]["estimated"] and c1["slots"][0]["next_end"] == int(meta[31]["end"])
        and c1["slots"][1]["name"] == "第 31 赛季结束" and c1["slots"][1]["left"] == "74 天 21 小时"
        and c1["slots"][1]["estimated"] is True and c1["slots"][1]["badge"] == "预计"
        and 0 < c1["slots"][0]["pct"] < 100 and 0 < c1["slots"][1]["pct"] < 100)

    # Split 1 最后 24 小时以内：精确到 HH:MM:SS 且标 urgent
    t_last_day = datetime(2026, 12, 15, 9, 28, 55, tzinfo=timezone.utc)
    c_urg = seasons.countdown_card(t_last_day, seasons=SEASONS, meta=meta)
    out["最后 24 小时内：显示 HH:MM:SS 且标记 urgent"] = (
        c_urg["slots"][0]["left"] == "08:31:05" and c_urg["slots"][0]["urgent"] is True
        and c_urg["slots"][1]["urgent"] is False)

    # Split 2 进行中（2026-12-20 18:00 UTC）：排位格自动切到 Split 2，进度从 Split 2 开赛算起（不同于赛季全程进度）
    t_s2 = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)
    c2 = seasons.countdown_card(t_s2, seasons=SEASONS, meta=meta)
    out["过了 Split 1 切换时刻：排位自动切为 Split 2，进度与赛季全程进度分开算"] = (
        c2["slots"][0]["name"] == "排位 · Split 2" and not c2["slots"][0]["ended"]
        and c2["slots"][0]["pct"] < c2["slots"][1]["pct"])

    # 赛季已结束（2027-02-10 00:00 UTC）：两格都写"已结束"，进度 100%，不出现负数
    t_after = datetime(2027, 2, 10, 0, 0, tzinfo=timezone.utc)
    c_end = seasons.countdown_card(t_after, seasons=SEASONS, meta=meta)
    out["赛季结束后：两格均显示已结束、进度 100%，不出现负数"] = (
        all(s["ended"] and s["left"] == "已结束" and s["pct"] == 100 and "-" not in s["left"] for s in c_end["slots"]))

    # 没配结束时间的赛季（如第 30 赛季）：返回 None，页面不显示卡片
    t_s30 = datetime(2026, 10, 20, 18, 0, tzinfo=timezone.utc)
    out["未配置结束时间的赛季不显示倒计时卡片"] = seasons.countdown_card(t_s30, seasons=SEASONS, meta=meta) is None

    # 2026-12-03 从侧边栏挪到总览页左列（给侧边栏的赞助位腾地方），当天用户要求放到「当前地图」下面：别的页面、侧边栏里都没有了
    client = make_db()
    home = client.get("/").get_data(as_text=True)
    matches = client.get("/matches").get_data(as_text=True)
    card = seasons.countdown_card()
    main = home[home.index('class="ov-main"'):] if 'class="ov-main"' in home else ""
    maps_at = main.find('id="maps-card"')
    out["总览页左列：赛季倒计时卡片（两格并排）在「当前地图」下面、最近对局上面；侧边栏和别的页面没有"] = (
        card is not None and main.count('id="season-cd"') == 1 and maps_at != -1
        and all(slot["name"] in main for slot in card["slots"]) and main.count('class="season-cd-slot') == len(card["slots"])
        and maps_at < main.index('id="season-cd"') < main.index('aria-label="最近对局"')
        and "season-cd" not in matches and 'id="season-cd-open"' not in home)
    token = panel_app.app.config["TOKEN"]
    settings = client.get("/settings").get_data(as_text=True)
    out["设置页\"常规\"里有\"总览页显示赛季倒计时\"，默认开，在猎杀线那一行下面"] = (
        re.search(r'id="season-cd-name">总览页显示赛季倒计时</div>.*?aria-checked="true"', settings, re.S) is not None
        and settings.index('id="h-general"') < settings.index('id="predator-name"') < settings.index('id="season-cd-name"')
        < settings.index('id="h-sounds"'))
    off = client.post("/settings/season-countdown", data={"token": token, "on": "0", "next": "/settings"})
    home_off = client.get("/").get_data(as_text=True)
    settings_off = client.get("/settings").get_data(as_text=True)
    out["关掉：总览页不画赛季倒计时（也没有每秒走的脚本），设置页的开关是关的"] = (
        off.status_code == 302 and 'id="season-cd"' not in home_off and "season-cd-slot" not in home_off
        and re.search(r'id="season-cd-name">.*?aria-checked="false"', settings_off, re.S) is not None)
    on = client.post("/settings/season-countdown", data={"token": token, "on": "1", "next": "/settings"})
    out["再打开：总览页又有了；开关要口令"] = (
        on.status_code == 302 and 'id="season-cd"' in client.get("/").get_data(as_text=True)
        and client.post("/settings/season-countdown", data={"on": "0"}).status_code == 403)
    return out


def main():
    print("按赛季看（本赛季 / 上赛季，总览页、数据页、战绩页）")
    seasons.SEASONS[:] = SEASONS
    try:
        checks = {**module_checks(), **calibration_checks(), **panel_checks(), **custom_range_checks(),
                  **today_range_checks(), **countdown_checks()}
    finally:
        seasons.SEASONS[:] = TEST_SEASONS
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
