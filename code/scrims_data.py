"""电竞页「训练赛积分」「每周总结」两个子页的数据（2026-12-01 用户决定，和 B站数据区博主薄荷佬的 APEX DATA TOOLBOX 合作）：
Eternal 职业训练赛每一局结算后的积分（12-05 起带每局的选手数据和他的赛事通知），和每周总结（12-05 加的）。

- 从统计服务器下载：GET {telemetry.STATS_URL}/v1/scrims（server/stats/scrims.js：服务器每 3 分钟去他网站问一次、转存一份，
  Evo 不直接连他的网站；回答里顺带他的赛事通知）、/v1/scrims/weekly（每周总结，server/stats/scrims_extra.js）。
  请求里只带 Evo 的版本号，不带任何编号和战绩
- 只在打开那一页时下载（面板进程），FRESH 秒内不重下；存在数据文件夹的 scrims.json / scrims_weekly.json，这次连不上时
  先用它，但超过 MAX_AGE 的不用（合作结束以后不该一直留着他的数据）
- 服务器回 off（合作暂停、终止、他要求下线）：两份存着的都删掉，页面上不再显示
- 国内备用线路没有这个文件（派圈助手的云函数没加），连不上 evotracker.cn 时就是没读到
- 他文件里的时间是 UTC 的 ISO 文字，这里换成秒；只留认识的几项（服务器整理过一遍，这里再查一遍类型）

测试时把 telemetry.STATS_URL 换成本机的测试地址（或者设环境变量 EVO_STATS_URL）。规则见 docs/面板.md"训练赛积分"。
"""

import gzip
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import net_route
import storage
import telemetry
from paths import DB_PATH

CACHE_PATH = DB_PATH.parent / "scrims.json"  # {"fetched": 下载的时间（秒）, "answer": 服务器的回答}
WEEKLY_CACHE_PATH = DB_PATH.parent / "scrims_weekly.json"  # 每周总结，格式一样
TIMEOUT = 10
MAX_SIZE = 4 * 1024 * 1024  # 下载的上限：12-05 带上选手后积分约 70 KB（压缩后；不压缩约 930 KB），每周总结约 50 KB
FORMAT = 1  # 服务器回答的格式版本
FRESH = 60  # 秒：这么久以内下载过就不重下
MAX_AGE = 7 * 86400  # 秒：连不上时，存着的最多用这么旧的
_locks = {"scrims": threading.Lock(), "weekly": threading.Lock()}


def _seconds(text):
    """"2026-11-30T16:42:44+00:00" → 秒；不像样返回 None。"""
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo else None


def _text(value, limit=120):
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def _whole(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value):
    """整数或小数（场均、比率）；不是数返回 None。"""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value else None


def _player(raw):
    """一名选手这一局的数据（12-05 起有）：{"id", "name", "legend": 英雄的英文编号（"wraith"）, "kills", "damage",
    "assists", "knocks", "survival": 存活的秒数}；没有名字返回 None。"""
    if not isinstance(raw, dict) or not _text(raw.get("player_name")):
        return None
    return {"id": _text(raw.get("player_id"), 40), "name": _text(raw.get("player_name"), 80), "legend": _text(raw.get("legend"), 40),
            **{k: _whole(raw.get(k)) for k in ("kills", "damage", "assists", "knocks")},
            "survival": _whole(raw.get("survival_time_seconds"))}


def _team(raw, keys):
    if not isinstance(raw, dict) or not _text(raw.get("team_name")):
        return None
    return {"id": _text(raw.get("team_id"), 40), "name": _text(raw.get("team_name"), 80), **{k: _whole(raw.get(k)) for k in keys}}


def clean(feed):
    """服务器回答里的 feed → {"generated": 他生成文件的时间（秒）, "events": [赛事]}（赛事按最后一局的时间从新到旧）；
    不像样返回 None。赛事：{"id", "name", "last": 最后一局开始的时间（秒）, "games_count",
    "standings": [{"id", "name", "rank", "total_points", "total_kills", "games"}],
    "games": [{"number", "start", "map", "results": [{"id", "name", "placement", "points", "kills", "players": [_player()]}]}]
    （按第几局排；没有选手数据的队 players 是空的）}。"""
    if not isinstance(feed, dict) or not isinstance(feed.get("events"), list):
        return None
    events = []
    for raw in feed["events"]:
        if not isinstance(raw, dict) or not _text(raw.get("event_id")) or not _text(raw.get("event_name")):
            continue
        standings = [t for t in (_team(s, ("rank", "total_points", "total_kills", "games")) for s in raw.get("standings") or [])
                     if t and t["rank"] is not None]
        games = []
        for g in raw.get("games") or []:
            if not isinstance(g, dict) or _whole(g.get("game_number")) is None:
                continue
            results = []
            for r in g.get("results") or []:
                team = _team(r, ("placement", "points", "kills"))
                if team and team["placement"] is not None:
                    players = r.get("players") if isinstance(r.get("players"), list) else []
                    team["players"] = [p for p in map(_player, players[:4]) if p]
                    results.append(team)
            games.append({"number": g["game_number"], "start": _seconds(g.get("started_at_utc")),
                          "map": _text(g.get("map"), 40), "results": results})
        if not standings:
            continue
        games.sort(key=lambda g: g["number"])
        last = _seconds(raw.get("last_game_started_at_utc")) or max((g["start"] or 0 for g in games), default=0) or None
        events.append({"id": _text(raw["event_id"], 80), "name": _text(raw["event_name"]), "last": last,
                       "games_count": _whole(raw.get("game_count")) or len(games),
                       "standings": sorted(standings, key=lambda t: t["rank"]), "games": games})
    if not events:
        return None
    events.sort(key=lambda e: e["last"] or 0, reverse=True)
    return {"generated": _seconds(feed.get("generated_at_utc")), "events": events}


NOTICE_STATUSES = ("upcoming", "live", "ended", "unverified")


def clean_notices(feed):
    """回答里顺带的赛事通知（他的 event_notices.json，服务器整理过）→ {"generated", "events": [{"id", "name",
    "type": "scrim" 训练赛 / "official" 正赛, "region", "source", "start": 开始的时间（秒）, "status": 即将开始 upcoming /
    进行中 live / 已结束 ended / 待确认 unverified, "games": 已经打了几局, "note": 他写的状态说明}]}（按开始时间排）；不像样返回 None。
    训练赛的 id 是 "eternal-lobby-" + 积分里那一场的 id（已经打了的）或 "eternal-calendar-" + 赛历的编号（还没打的）。"""
    if not isinstance(feed, dict) or not isinstance(feed.get("events"), list):
        return None
    events = []
    for raw in feed["events"]:
        if not isinstance(raw, dict) or not _text(raw.get("id")) or not _text(raw.get("name")):
            continue
        start = _seconds(raw.get("scheduled_at_utc"))
        if start is None or raw.get("status") not in NOTICE_STATUSES:
            continue
        events.append({"id": _text(raw["id"], 100), "name": _text(raw["name"]), "type": _text(raw.get("type"), 20),
                       "region": _text(raw.get("region"), 40), "source": _text(raw.get("source"), 40), "start": start,
                       "status": raw["status"], "games": _whole(raw.get("game_count")), "note": _text(raw.get("status_note"), 160)})
    events.sort(key=lambda e: e["start"])
    return {"generated": _seconds(feed.get("generated_at_utc")), "events": events}


def _rows(raw_rows, name_key, keys, extra=()):
    rows = []
    for raw in raw_rows if isinstance(raw_rows, list) else []:
        if isinstance(raw, dict) and _text(raw.get(name_key)):
            rows.append({"name": _text(raw[name_key], 80), **{k: _number(raw.get(k)) for k in keys},
                         **{k: _text(raw.get(k), 80) for k in extra}})
    return rows


TEAM_KEYS = ("games", "total_points", "avg_points", "total_kills", "avg_kills", "avg_placement",
             "top10_rate", "top5_rate", "top3_rate", "wins_count", "wins_rate")
PLAYER_KEYS = ("games", "avg_damage", "avg_kills", "avg_assists", "avg_knocks", "total_damage", "total_kills")
LEGEND_KEYS = ("picks", "pick_rate", "player_count", "team_count")


def clean_weekly(feed):
    """每周总结（他的 weekly_summary_eternal.json，服务器整理过）→ {"generated", "minimum": {"all": 全部地图至少几局才上榜,
    "map": 单张图至少几局}, "weeks": [{"start": "2026-11-30"（北京时间周一）, "live": 这周还没过完, "regions": [{"name",
    "scopes": [{"map": "all" 或地图英文名, "games": 统计了几局, "teams": [{"name", TEAM_KEYS…}],
    "players": [{"name", "team_name", PLAYER_KEYS…}], "legends": [{"name": 英雄英文编号, LEGEND_KEYS…}]}]}]}]}（新的一周在前）；
    不像样返回 None。"""
    if not isinstance(feed, dict) or not isinstance(feed.get("weeks"), list):
        return None
    weeks = []
    for raw in feed["weeks"]:
        if not isinstance(raw, dict) or not _text(raw.get("week_start"), 10):
            continue
        regions = []
        for region in raw.get("regions") or []:
            if not isinstance(region, dict) or not _text(region.get("region")):
                continue
            scopes = [{"map": _text(s["map"], 40), "games": _whole(s.get("game_count")),
                       "teams": _rows(s.get("teams"), "name", TEAM_KEYS),
                       "players": _rows(s.get("players"), "name", PLAYER_KEYS, ("team_name",)),
                       "legends": _rows(s.get("legends"), "legend", LEGEND_KEYS)}
                      for s in region.get("scopes") or [] if isinstance(s, dict) and _text(s.get("map"))]
            if scopes:
                regions.append({"name": _text(region["region"], 40), "scopes": scopes})
        if regions:
            weeks.append({"start": _text(raw["week_start"], 10), "live": raw.get("status") == "in_progress", "regions": regions})
    if not weeks:
        return None
    weeks.sort(key=lambda w: w["start"], reverse=True)
    minimum = feed.get("minimum_games") if isinstance(feed.get("minimum_games"), dict) else {}
    return {"generated": _seconds(feed.get("generated_at_utc")), "weeks": weeks,
            "minimum": {"all": _whole(minimum.get("all")) or 0, "map": _whole(minimum.get("map")) or 0}}


def _lag(answer, ok_at):
    now = answer.get("now")
    return now - ok_at if isinstance(ok_at, (int, float)) and isinstance(now, (int, float)) else None


def _read(answer, kind="scrims"):
    """服务器的回答 → {"off": True} / {"off": False, "feed", "lag": 服务器多久没从他那里问成功了（秒）}；积分的还有
    "notices": clean_notices() 的（没有是 None）、"notices_lag"。不像样返回 None。"""
    if not isinstance(answer, dict) or answer.get("v") != FORMAT:
        return None
    if answer.get("off") is True:
        return {"off": True}
    feed = (clean if kind == "scrims" else clean_weekly)(answer.get("feed"))
    if not feed:
        return None
    out = {"off": False, "feed": feed, "lag": _lag(answer, answer.get("ok_at"))}
    if kind == "scrims":
        raw = answer.get("notices") if isinstance(answer.get("notices"), dict) else {}
        out["notices"] = clean_notices(raw.get("feed"))
        out["notices_lag"] = _lag(answer, raw.get("ok_at")) if out["notices"] else None
    return out


def _cache_path(kind):
    return CACHE_PATH if kind == "scrims" else WEEKLY_CACHE_PATH


_MEM_CACHE = {}  # kind -> ((path_str, mtime_ns, size), fetched, parsed)：只留解析好的，服务器的原始回答不留在内存里


def cached(now=None, kind="scrims"):
    """存着的 {"fetched", "parsed"}；没有、坏了、超过 MAX_AGE 返回 None。按文件 mtime+size 复用解析结果。"""
    now = time.time() if now is None else now
    path = _cache_path(kind)
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        hit = _MEM_CACHE.get(kind)
        if hit is not None and hit[0] == key:
            _, fetched, parsed = hit
        else:
            saved = json.loads(path.read_text(encoding="utf-8"))
            fetched = float(saved["fetched"])
            parsed = _read(saved.get("answer"), kind)
            if parsed is None:
                return None
            _MEM_CACHE[kind] = (key, fetched, parsed)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not -300 <= now - fetched <= MAX_AGE:
        return None
    return {"fetched": fetched, "parsed": parsed}


def forget():
    """服务器说不展示了：两份存着的都删掉（积分和每周总结是同一个开关）。"""
    for path in (CACHE_PATH, WEEKLY_CACHE_PATH):
        try:
            path.unlink()
        except OSError:
            pass


def _download(kind="scrims"):
    url = f"{telemetry.STATS_URL}/v1/scrims" + ("" if kind == "scrims" else "/weekly")
    request = urllib.request.Request(url, headers={"User-Agent": f"Evo/{storage.APP_VERSION}", "Accept-Encoding": "gzip"})
    try:
        with net_route.urlopen(request, timeout=TIMEOUT) as response:
            raw = response.read(MAX_SIZE + 1)
            gzipped = response.headers.get("Content-Encoding") == "gzip"
    except urllib.error.HTTPError as e:
        if e.code == 503:  # 服务器开着、还没从他那里取到过（刚部署）：照原样抛，get() 写"服务器还没有训练赛积分"
            raise
        problem = net_route.unreachable(url, e)
        if problem is None:  # 服务器回了 4xx
            raise
        raise problem from e
    except OSError as e:
        raise net_route.unreachable(url, e) from e
    if len(raw) > MAX_SIZE:
        raise ValueError("太大")
    return json.loads((gzip.decompress(raw) if gzipped else raw).decode("utf-8"))


def get(force=False, now=None, kind="scrims"):
    """打开训练赛积分页（kind="scrims"）、每周总结页（kind="weekly"）时调用。返回 {"off": 服务器说不展示了,
    "feed": clean() / clean_weekly() 的（没有是 None）, "ok": 是不是这次下载的, "error": 没下载到的原因,
    "fetched": feed 是什么时候下载的（秒）, "lag": 服务器多久没从他那里问成功了（秒，不知道是 None）}；积分的还有
    "notices"、"notices_lag"（见 _read）。"""
    now = time.time() if now is None else now
    with _locks[kind]:
        saved = cached(now, kind)
        if saved and not force and 0 <= now - saved["fetched"] < FRESH:
            return {**saved["parsed"], "ok": True, "error": None, "fetched": saved["fetched"]}
        try:
            answer = _download(kind)
            got = _read(answer, kind)
            if got is None:
                raise ValueError("格式不对")
        except urllib.error.HTTPError as e:
            missing = "服务器还没有训练赛积分" if kind == "scrims" else "服务器还没有每周总结"
            error = missing if e.code == 503 else f"服务器暂时取不到（{e.code}）"
        except (ValueError, EOFError, gzip.BadGzipFile):
            error = "服务器的回答格式不对"
        except OSError as e:
            error = f"连不上服务器（{net_route.describe(e)}）"
        else:
            if got["off"]:
                forget()
                return {"off": True, "feed": None, "ok": True, "error": None, "fetched": now, "lag": None,
                        "notices": None, "notices_lag": None}
            path = _cache_path(kind)
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + ".tmp")
            temp.write_text(json.dumps({"fetched": now, "answer": answer}, ensure_ascii=False, separators=(",", ":")),
                            encoding="utf-8")
            os.replace(temp, path)
            return {**got, "ok": True, "error": None, "fetched": now}
        if saved:
            return {**saved["parsed"], "ok": False, "error": error, "fetched": saved["fetched"]}
        return {"off": False, "feed": None, "ok": False, "error": error, "fetched": None, "lag": None,
                "notices": None, "notices_lag": None}
