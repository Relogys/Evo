"""总览页的猎杀线（2026-12-01 用户决定，反馈版 #49）：PC 排位第 750 名的分数（成为猎杀者的门槛）、比昨天变了多少、
最近每天涨了多少，以及这个账号离猎杀线还差多少分。

- 数据：统计服务器 GET {telemetry.STATS_URL}/v1/predator（server/stats/predator.js）。服务器用用户自己申请的
  Apex Legends Status API Key 每 30 分钟取一次，自己存每天的变化（上游没有历史）；Evo 里不放 Key。请求里不带任何编号和战绩，
  离猎杀线还差多少分在本机算
- 谁能看到（2026-12-01 用户定的）：当前段位到了钻石的账号（钻石、大师、猎杀者），总览页默认出现这张卡片；没到钻石的不出现，
  可以在设置页"常规"里打开。先问再联网（和当前地图一样：隐私说明承诺过新的联网功能先问，代码签名也要求不经玩家同意不联网）：
  卡片第一次出现时只问一句，点了"显示"才下载；点"不用了"就不再显示。settings.json 的 show_predator：
  True 显示（所有账号都显示、联网）/ False 不显示 / 没有 = 还没问过（钻石以上的账号问一句，不联网）
- 只有面板进程下载（Evo 窗口开着、打开总览页时），托盘和记录程序不下载。存在数据文件夹的 predator_line.json，
  离上次下载超过 30 分钟才再下载（服务器也是 30 分钟取一次）
- 统计服务器连不上时经国内备用线路取同一份（net_route，和地图轮换一样）
- "每天"按北京时间早上 5 点分（服务器存的每天一个点就是这样分的，和 Evo"今日从早上 5 点算起"对上）；
  走势只画这个排位赛段（上半 / 下半赛季，config/seasons.json）开始以后的：换赛段时猎杀线会重置，跌一大截
- 这次不做每日目标分数（2026-12-01 用户说暂时不加）

测试时把 telemetry.STATS_URL 换成本机的测试地址（或者设环境变量 EVO_STATS_URL）。
"""

import gzip
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

import app_settings
import net_route
import ranks
import seasons
import storage
import telemetry
from paths import DB_PATH

CACHE_PATH = DB_PATH.parent / "predator_line.json"  # {"fetched_at", "fetched": 下载的时间（秒）, "pc", "points"}
SETTING_KEY = "show_predator"  # True 显示（联网）/ False 不显示 / 没有 = 还没问过（钻石以上的账号问一句）
DEFAULT_TIERS = ("钻石", "大师", "Apex 猎杀者")  # 没问过时，到了这些段位的账号才出现卡片（2026-12-01 用户定的）
PREDATOR = "Apex 猎杀者"
TIMEOUT = 15  # 秒：和地图轮换一样
MAX_SIZE = 256 * 1024  # 一个赛季每天一个点，再加最近 3 天的，约 5 KB
FORMAT = 1  # 服务器回答的格式版本
REFRESH = 30 * 60  # 秒：离上次下载超过这么久才再下载
DAYS_SHOWN = 14  # 走势画最近几天
DAY_SHIFT = 3 * 3600  # 北京时间早上 5 点 = UTC 21:00：加 3 小时再取 UTC 日期（和 server/stats/predator.js 的 dayKey 一样）
_lock = threading.Lock()
_inflight = None


def enabled():
    """玩家点过"显示"（或在设置页打开了）：联网下载、所有账号都显示。"""
    return app_settings.get(SETTING_KEY) is True


def qualifies(tier):
    """这个段位没问过时出不出现卡片：钻石、大师、猎杀者。"""
    return tier in DEFAULT_TIERS


def card(tier, rank=None, now=None):
    """总览页的猎杀线卡片要什么。tier：这个账号最近读到的段位（"全部账号"时是几个账号里最高的，没有段位是 None）；
    rank：算"还差多少"用的 (段位, 段, 段内进度, 时间)，"全部账号"时是 {"all": True}。
    点过"不用了"、在设置页关了：None；还没问过：钻石以上 {"ask": True}（卡片上问一次，不联网），别的段位 None；开着：view()。"""
    choice = app_settings.get(SETTING_KEY)
    if choice is None:
        return {"ask": True} if qualifies(tier) else None
    return view(cached(), rank, now) if choice is True else None


# ---------- 下载和存放 ----------

def _pc(raw):
    """服务器回答里的 pc → {val, found, masters, updated}；不像样返回 None。"""
    if not isinstance(raw, dict):
        return None
    val = raw.get("val")
    if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
        return None

    def whole(key):
        v = raw.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    return {"val": val, "found": whole("found"), "masters": whole("masters"), "updated": whole("updated")}


def _points(raw):
    """服务器回答里的 points → [[时间, 分数], …]（从旧到新），去掉不像样的。"""
    if not isinstance(raw, list):
        return []
    out = [[int(p[0]), int(p[1])] for p in raw
           if isinstance(p, list) and len(p) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in p)]
    return sorted(out)


def cached():
    """存着的 {"fetched_at", "fetched", "pc", "points"}；没有、格式不对返回 None。"""
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pc = _pc(data.get("pc")) if isinstance(data, dict) else None
    if not pc or not isinstance(data.get("fetched"), (int, float)):
        return None
    return {**data, "pc": pc, "points": _points(data.get("points"))}


def stale(cache, now=None):
    """要不要下载：没下载过、或者离上次下载超过 REFRESH。"""
    now = time.time() if now is None else now
    return cache is None or not -60 <= now - cache["fetched"] < REFRESH  # 电脑时钟往回拨了一点也不算


def fetch(now=None):
    """下载一次猎杀线，存进数据文件夹。关着时不联网。返回 {"ok", "error"}。now：电脑现在的时间（秒，测试用）。"""
    global _inflight
    if not enabled():
        return {"ok": False, "error": "没有打开"}
    with _lock:
        flight = _inflight
        leader = flight is None
        if leader:
            # 此处有意为之 锁内仅登记在途槽位并立即放锁
            flight = {"event": threading.Event(), "result": None}
            _inflight = flight
    if not leader:
        flight["event"].wait()
        return dict(flight["result"])
    result = None
    temp = None
    try:
        url = f"{telemetry.STATS_URL}/v1/predator"

        def primary():
            request = urllib.request.Request(url, headers={
                "User-Agent": f"Evo/{storage.APP_VERSION}", "Accept-Encoding": "gzip"})
            try:
                with net_route.urlopen(request, timeout=TIMEOUT) as response:
                    raw = response.read(MAX_SIZE + 1)
                    gzipped = response.headers.get("Content-Encoding") == "gzip"
            except OSError as e:
                problem = net_route.unreachable(url, e)
                if problem is None:  # 服务器回了 4xx：换条线路也一样
                    raise
                raise problem from e
            if len(raw) > MAX_SIZE:
                raise ValueError("太大")
            return gzip.decompress(raw) if gzipped else raw

        try:
            body, _via, _age = net_route.get("predator", primary, official=telemetry.STATS_URL == telemetry.DEFAULT_STATS_URL)
            answer = json.loads(body.decode("utf-8"))
        except urllib.error.HTTPError as e:
            result = {"ok": False, "error": f"服务器暂时取不到（{e.code}）"}
            return dict(result)
        except (ValueError, EOFError, gzip.BadGzipFile):
            result = {"ok": False, "error": "服务器的回答格式不对"}
            return dict(result)
        except OSError as e:
            result = {"ok": False, "error": f"连不上服务器（{net_route.describe(e)}）"}
            return dict(result)
        pc = _pc(answer.get("pc")) if isinstance(answer, dict) and answer.get("v") == FORMAT else None
        if not pc:
            result = {"ok": False, "error": "服务器的回答格式不对"}
            return dict(result)
        local_now = time.time() if now is None else now
        data = {"fetched_at": datetime.fromtimestamp(local_now).strftime("%Y-%m-%d %H:%M:%S"), "fetched": int(local_now),
                "pc": pc, "points": _points(answer.get("points"))}
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        temp = CACHE_PATH.with_name(f"{CACHE_PATH.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(temp, CACHE_PATH)
        temp = None
        result = {"ok": True, "error": None}
        return dict(result)
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        if result is None:
            # 此处有意为之 异常兜底唤醒全部等待线程 防止死锁
            result = {"ok": False, "error": "获取数据失败"}
        flight["result"] = result
        with _lock:
            if _inflight is flight:
                _inflight = None
        flight["event"].set()


# ---------- 算出来的 ----------

def day_key(t):
    """"从北京时间早上 5 点算起"的日期，如 "2026-12-01"（t 是秒）。"""
    return (datetime.fromtimestamp(t + DAY_SHIFT, timezone.utc)).strftime("%Y-%m-%d")


def split_start(now=None, meta=None):
    """这个排位赛段（上半 / 下半赛季）从什么时候开始（秒）；配置里没有返回 None。"""
    now = time.time() if now is None else now
    starts = []
    for m in (meta or seasons.SEASON_META).values():
        starts += [s for s in (m["start"], m["split2_start"]) if s is not None and s <= now]
    return max(starts) if starts else None


def daily(points, val, now=None, since=None):
    """最近每天涨了多少：[{"day": "2026-12-01", "delta", "close": 那天最后的分数, "today": 是不是今天}, …]（从旧到新，
    最多 DAYS_SHOWN 天）。每天的 delta = 那天最后的分数 − 前一天最后的分数；今天的 = 现在的分数 − 昨天最后的分数。
    since：只看这个时间以后的点（换赛段时猎杀线重置）。少于两天的数据时返回 []。"""
    now = time.time() if now is None else now
    closes = {}
    for t, v in points:
        if (since is None or t >= since) and t <= now + 300:
            closes[day_key(t)] = v  # 从旧到新：留下的是那天最后一个
    today = day_key(now)
    closes[today] = val
    days = sorted(closes)
    out = [{"day": d, "delta": closes[d] - closes[prev], "close": closes[d], "today": d == today}
           for prev, d in zip(days, days[1:])]
    return out[-DAYS_SHOWN:]


def vs_yesterday(points, val, now=None):
    """比 24 小时前变了多少：找 20–28 小时前离"24 小时前"最近的那个点；没有返回 None（服务器刚开始记的头一天）。"""
    now = time.time() if now is None else now
    near = [(abs(now - 86400 - t), v) for t, v in points if 20 * 3600 <= now - t <= 28 * 3600]
    return val - min(near)[1] if near else None


def signed(n):
    """+215 / −12 / 0（和 RP 一样用真正的减号）。"""
    return f"+{n:,}" if n > 0 else (f"−{-n:,}" if n < 0 else "0")


def when_text(stamp, now=None):
    """电脑上的时间：今天 "21:30"，昨天 "昨天 21:30"，更早 "11-29 21:30"。"""
    when = datetime.fromtimestamp(stamp)
    days = (datetime.fromtimestamp(time.time() if now is None else now).date() - when.date()).days
    return f"{when:%H:%M}" if days <= 0 else f"昨天 {when:%H:%M}" if days == 1 else f"{when:%m-%d %H:%M}"


def gap(rank, val):
    """这个账号和猎杀线差多少：{"kind": "below" 还差 / "above" 已经在上面 / "unknown" 没读到段位 / "all" 全部账号, "text", "as_of"}。
    rank：(段位, 段, 段内进度, 时间)。分数用 ranks.score 换算（大师的分数是总分还是超出 16000 的部分还没核实，两种写法都对得上）。"""
    if isinstance(rank, dict) and rank.get("all"):
        return {"kind": "all", "text": None, "as_of": None}
    score = ranks.score(rank[0], rank[1], rank[2]) if rank else None
    if score is None:
        return {"kind": "unknown", "text": None, "as_of": None}
    as_of = rank[3]
    try:
        as_of = when_text(datetime.strptime(rank[3], "%Y-%m-%d %H:%M:%S").timestamp())
    except (TypeError, ValueError):
        pass
    if rank[0] == PREDATOR or score >= val:
        return {"kind": "above", "text": signed(score - val) if score >= val else None, "score": f"{score:,}", "as_of": as_of}
    return {"kind": "below", "text": f"{val - score:,}", "score": f"{score:,}", "as_of": as_of}


def view(cache, rank=None, now=None):
    """总览页的猎杀线卡片：
    {"fetch": 要不要马上下载, "val": "20,661"（没下载过是 None）, "updated": "更新于 21:30", "vs": "+215"（没有是 None）,
     "vs_class": good / bad / none, "few": 大师和猎杀者不到 750 人, "masters": "3,564", "gap": gap(), "days": 走势每天一格,
     "avg": "近 7 天平均每天 +210"（不到 3 天是 None）, "summary": 读屏软件念的走势, "since": 服务器从哪天开始记,
     "fetched": 上次下载的时间（秒，页面上的脚本用来判断要不要再下载）, "slots": 走势的 DAYS_SHOWN 格}。
    days 每格：label（"12-01" / "今天"）、delta（"+215"）、close（"20,661"）、height（柱子高度，百分比）、negative、today。
    slots 是 days 前面补上空格（None），凑满 DAYS_SHOWN 格：天数少时柱子不会变宽，最右边一直是今天。"""
    now = time.time() if now is None else now
    out = {"fetch": stale(cache, now), "val": None, "updated": None, "vs": None, "vs_class": "none", "few": False,
           "masters": None, "gap": None, "days": [], "avg": None, "summary": None, "since": None,
           "fetched": cache["fetched"] if cache else None, "slots": []}
    if not cache:
        return out
    pc, points = cache["pc"], cache["points"]
    val = pc["val"]
    vs = vs_yesterday(points, val, now)
    days = daily(points, val, now, split_start(now))
    full = [d["delta"] for d in days if not d["today"]][-7:]
    biggest = max([abs(d["delta"]) for d in days] + [1])
    out.update(
        val=f"{val:,}",
        updated=f"更新于 {when_text(pc['updated'] or cache['fetched'], now)}",
        vs=signed(vs) if vs is not None else None,
        vs_class="none" if not vs else ("good" if vs > 0 else "bad"),
        few=pc["found"] is not None and pc["found"] < 0,
        masters=f"{pc['masters']:,}" if pc["masters"] is not None else None,
        gap=gap(rank, val),
        days=[{"label": "今天" if d["today"] else d["day"][5:], "delta": signed(d["delta"]), "close": f"{d['close']:,}",
               "height": round(max(4, abs(d["delta"]) / biggest * 100)), "negative": d["delta"] < 0, "today": d["today"]}
              for d in days],
        avg=f"近 {len(full)} 天平均每天 {signed(round(sum(full) / len(full)))}" if len(full) >= 3 else None,
        since=day_key(points[0][0])[5:] if points else None,
    )
    out["slots"] = [None] * (DAYS_SHOWN - len(out["days"])) + out["days"]
    if out["days"]:
        out["summary"] = "最近每天猎杀线的变化：" + "，".join(f"{d['label']} {d['delta']}" for d in out["days"])
    return out


def chart_line(card_view):
    """RP 走势图里画的猎杀线虚线：(分数, "猎杀线")；卡片没显示、还没下载过、大师和猎杀者不到 750 人
    （猎杀线就是大师的起点，和"大师"那条线重合）时返回 None。"""
    if not card_view or card_view.get("ask") or not card_view.get("val") or card_view.get("few"):
        return None
    return int(card_view["val"].replace(",", "")), "猎杀线"
