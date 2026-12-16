"""总览页的地图轮换（2026-10-28 用户决定）：匹配、排位、轮换模式现在是哪张图、还剩多久换、下一张是什么。

- 数据：统计服务器 GET {telemetry.STATS_URL}/v1/maps（server/stats/worker.js 的 maps）。服务器用用户自己申请的
  Apex Legends Status API Key 去取，存到最早换图为止；Evo 里不放 Key。回答几百字节，请求里不带任何编号和战绩
- 先问再联网（2026-10-28 用户决定）：隐私说明承诺过新的联网功能先问、默认不开，代码签名（SignPath）也要求
  不经用户要求不联网。所以还没问过时，总览页的地图卡片里只问一句"显示各模式现在的地图？"，点了"显示"才下载；
  点"不用了"就不再显示。设置页"常规"里随时能开关（settings.json 的 show_maps：没问过是 None）
- 面板进程下载（Evo 窗口开着、打开总览页时），托盘不下载。存在数据文件夹的 map_rotation.json：
  现在这张到点了就当作下一张在打；有一个模式的"现在这张"到点了就重新下载（页面上的倒计时到点时也会叫一次）
- 补战绩里没认出的地图（2026-12-05 用户定的，map_between）：开局画面没认出地图的排位、匹配局，按这局开始时的轮换补上。
  只用上游给的"现在""下一张"（时间表是推出来的，不用）；存着的没覆盖到这局的时间、"当前地图"又开着时，
  记录程序打完这局下载一次（post_match.fill_map_later，每局最多一次，不在面板里）
- 时间：服务器回答里带着它现在的时间，下载时和电脑的时间比，记下差多少，电脑时钟不准时倒计时也对
- 统计服务器连不上时（有的国内网络按域名拦了 evotracker.cn）经国内备用线路取同一份回答（net_route，2026-11-19 用户决定；
  cloud_relay.py 只在开发者电脑上）。备用线路给的可能是几分钟前存的，回答里的"现在"要加上它旧了的那几秒
- 英文名 → 简体：config/rotation.json，查不到的显示英文（不编译名）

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
from datetime import datetime

import app_settings
import net_route
import storage
import telemetry
from paths import CONFIG_DIR, DB_PATH

CACHE_PATH = DB_PATH.parent / "map_rotation.json"  # {"fetched_at", "offset": 服务器时间 − 电脑时间（秒）, "modes"}
SETTING_KEY = "show_maps"  # True 显示（联网）/ False 不显示 / 没有 = 还没问过（不联网）
TIMEOUT = 15  # 秒：和匿名统计一样，国内有的网络到 Cloudflare 绕得远
MAX_SIZE = 64 * 1024
FORMAT = 1  # 服务器回答的格式版本
SCHEDULE_MODES = ("ranked", "pubs")  # 有往后时间表的模式（服务器 maps.js 的 SCHEDULE_MODES），按这个顺序显示
SCHEDULE_HOURS = 48  # 时间表显示到多少小时以后（服务器排到 50 小时）
MAX_SCHEDULE = 400  # 一个模式的时间表最多收这么多张（服务器最多给 200）
RULES = json.loads((CONFIG_DIR / "rotation.json").read_text(encoding="utf-8"))
_MAPS = {k.lower(): v for k, v in RULES["maps"].items()}
_EVENTS = {k.lower(): v for k, v in RULES["events"].items()}
FILL = RULES["fill"]  # 补战绩里没认出的地图：哪些模式、往前算多久（见 config/rotation.json 的 _说明_fill）
# 能补进战绩的地图名：和开局画面读出来的是同一份（config/match_start.json），轮换里的小地图、查不到译名的不补
MATCH_MAPS = frozenset(json.loads((CONFIG_DIR / "match_start.json").read_text(encoding="utf-8"))["maps"])
_lock = threading.Lock()  # 页面打开时的自动下载和倒计时到点时的下载可能同时来，一次只下载一个
_inflight = None


def enabled():
    """总览页显示不显示地图轮换（显示才联网）。还没问过算不显示。"""
    return app_settings.get(SETTING_KEY) is True


def card():
    """总览页的地图卡片要什么：点过"不用了"、在设置页关了是 None（没有卡片）；还没问过是 {"ask": True}
    （卡片上问一次，不联网）；开着是 view()。"""
    choice = app_settings.get(SETTING_KEY)
    if choice is None:
        return {"ask": True}
    return view(cached()) if choice is True else None


def zh_map(name):
    """英文地图名 → 简体；查不到返回原来的英文。"""
    return _MAPS.get(name.lower()) or _MAPS.get(name.lower().removeprefix("the ")) or name


def zh_event(name):
    """轮换模式的玩法（如 "TDM"）→ 简体；查不到返回原来的英文。"""
    return _EVENTS.get(name.lower(), name) if name else None


# ---------- 下载和存放 ----------

def _slot(o):
    """一场：{map, event, start, end}（服务器时间，秒；start 不知道是 None：12-05 以前存的文件没有）；不像样返回 None。"""
    if not isinstance(o, dict) or not isinstance(o.get("map"), str) or not o["map"].strip():
        return None
    end = o.get("end")
    if not isinstance(end, (int, float)) or isinstance(end, bool) or end <= 0:
        return None
    start = o.get("start")
    start = int(start) if isinstance(start, (int, float)) and not isinstance(start, bool) and 0 < start < end else None
    event = o.get("event")
    return {"map": o["map"].strip(), "event": event.strip() if isinstance(event, str) and event.strip() else None,
            "start": start, "end": int(end)}


def _modes(raw):
    """服务器回答里的 modes → {模式: {"current", "next"}}，只留认识、像样的；一个都没有返回 None。"""
    if not isinstance(raw, dict):
        return None
    out = {}
    for mode in RULES["modes"]:
        part = raw.get(mode["key"])
        current = _slot(part.get("current")) if isinstance(part, dict) else None
        if current:
            out[mode["key"]] = {"current": current, "next": _slot(part.get("next"))}
    return out or None


def _schedule(raw):
    """服务器回答里的 schedule → {模式: [{map, start, end}, …]}（只有 SCHEDULE_MODES；按时间排、一张接一张）。
    某个模式格式不对、不连着就不要这个模式；一个都没有返回 {}。"""
    out = {}
    if not isinstance(raw, dict):
        return out
    for key in SCHEDULE_MODES:
        items = raw.get(key)
        if not isinstance(items, list) or not items or len(items) > MAX_SCHEDULE:
            continue
        slots = []
        for o in items:
            slot = _slot(o)
            start = o.get("start") if isinstance(o, dict) else None
            if not slot or not isinstance(start, (int, float)) or isinstance(start, bool) or not 0 < start < slot["end"]:
                break
            if slots and int(start) != slots[-1]["end"]:
                break
            slots.append({"map": slot["map"], "start": int(start), "end": slot["end"]})
        else:
            out[key] = slots
    return out


def cached():
    """存着的轮换 {"fetched_at", "offset", "modes", "schedule"}；没有、格式不对返回 None。"""
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("offset"), (int, float)):
        return None
    modes = _modes(data.get("modes"))
    return {**data, "modes": modes, "schedule": _schedule(data.get("schedule"))} if modes else None


def fetch(now=None):
    """下载一次轮换，存进数据文件夹。关着时不联网。返回 {"ok", "error"}。now：电脑现在的时间（秒，测试用）。"""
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
        url = f"{telemetry.STATS_URL}/v1/maps"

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
            # 正式地址连不上时经国内备用线路取同一份（net_route，2026-11-19 用户决定），age 是那份旧了多少秒
            body, _via, age = net_route.get("maps", primary, official=telemetry.STATS_URL == telemetry.DEFAULT_STATS_URL)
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
        modes = _modes(answer.get("modes")) if isinstance(answer, dict) and answer.get("v") == FORMAT else None
        server_now = answer.get("now") if isinstance(answer, dict) else None
        if not modes or not isinstance(server_now, (int, float)):
            result = {"ok": False, "error": "服务器的回答格式不对"}
            return dict(result)
        server_now += age  # 备用线路存着的回答里的"现在"是取到那时的
        local_now = time.time() if now is None else now
        data = {"fetched_at": datetime.fromtimestamp(local_now).strftime("%Y-%m-%d %H:%M:%S"),
                "offset": round(server_now - local_now), "modes": modes, "schedule": _schedule(answer.get("schedule"))}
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


# ---------- 页面上显示的 ----------

def left_text(seconds):
    """还剩多久：如 "13:05:42"、"08:31"（不到 1 小时不写小时）。"""
    s = max(0, int(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def at_text(stamp, now=None):
    """换图的时刻（电脑上的时间，2026-11-13 用户要求）："20:00"；不是今天的写"明天 03:00"，再往后写"11-15 20:00"。
    页面上每秒按同样的规则重算一遍（overview.html 的 atText：到点换图、过了半夜都会变）。"""
    when = datetime.fromtimestamp(stamp)
    days = (when.date() - datetime.fromtimestamp(time.time() if now is None else now).date()).days
    return f"{when:%H:%M}" if days <= 0 else f"明天 {when:%H:%M}" if days == 1 else f"{when:%m-%d %H:%M}"


def _title(slot):
    """一场写成什么：大逃杀写地图；轮换模式写玩法（地图另写一行）。"""
    return zh_event(slot["event"]) if slot["event"] else zh_map(slot["map"])


def view(cache=None, now=None):
    """总览页的地图卡片：{"modes": [每个模式一格], "fetch": 要不要马上下载, "schedule": 往后 48 小时的时间表（schedule_view）}。
    每格：key、name（匹配 / 排位 / 轮换模式）、title（地图，轮换模式是玩法）、sub（轮换模式的地图）、
    end（换图的时间，电脑时间的秒，页面上的倒计时用）、left（还剩多久）、at（换图的时刻，如 "20:00"，见 at_text）、
    next（下一张 / 下一场，不知道是 None）、next_end（下一张结束的时间）。
    还没下载过、这个模式没有数据、两张都过了点：title 是 None。"""
    now = time.time() if now is None else now
    server_now = now + (cache["offset"] if cache else 0)
    slots = []
    for mode in RULES["modes"]:
        part = (cache or {}).get("modes", {}).get(mode["key"]) if cache else None
        current, nxt = (part["current"], part["next"]) if part else (None, None)
        if current and current["end"] <= server_now:  # 到点了：当作下一张在打（再下一张不知道）
            current, nxt = (nxt, None) if nxt and nxt["end"] > server_now else (None, None)
        slot = {"key": mode["key"], "name": mode["name"], "title": None, "sub": None, "end": None, "left": None,
                "at": None, "next": None, "next_end": None}
        if current:
            offset = cache["offset"]
            slot.update(title=_title(current), sub=zh_map(current["map"]) if current["event"] else None,
                        end=current["end"] - offset, left=left_text(current["end"] - server_now),
                        at=at_text(current["end"] - offset, now))
            if nxt:
                slot.update(next=_title(nxt) + (f" · {zh_map(nxt['map'])}" if nxt["event"] else ""),
                            next_end=nxt["end"] - offset)
        slots.append(slot)
    ended = cache is None or any(p["current"]["end"] <= server_now for p in cache["modes"].values())
    return {"modes": slots, "fetch": ended, "schedule": schedule_view(cache, now) if cache else None}


# ---------- 补战绩里没认出的地图（2026-12-05） ----------

def map_between(mode, start, end, cache=None):
    """开局画面没认出地图的一局：start 到 end（电脑上的时间，秒；排队到开局的那段）这个模式的轮换是哪张图。
    返回 (简体地图名或 None, 存着的轮换覆盖没覆盖到这段时间)：
    - ("风暴点", True)：这段时间里只有这一张图，补上
    - (None, True)：这段时间里换过图（不知道排的是哪张），或者那张图不在战绩的地图名单里：不补，再下载也一样
    - (None, False)：存着的轮换没覆盖到（没有、旧了、12-05 以前存的不知道现在这张从几点开始）：开着"当前地图"时可以下载一次再查
    只用上游给的"现在"（有开始时间的）和"下一张"（接在现在这张后面）；48 小时时间表是推出来的，不用（项目原则 4）。"""
    if mode not in FILL["modes"]:
        return None, True
    cache = cached() if cache is None else cache
    part = (cache or {}).get("modes", {}).get(mode) if cache else None
    if not part or part["current"].get("start") is None:
        return None, False
    current, nxt = part["current"], part["next"]
    spans = [(current["start"], current["end"], current["map"])]
    if nxt:
        spans.append((current["end"], nxt["end"], nxt["map"]))
    a, b = start + cache["offset"], end + cache["offset"]
    if a < spans[0][0] or b >= spans[-1][1]:
        return None, False
    maps = {m for s, e, m in spans if s <= b and a < e}
    name = zh_map(maps.pop()) if len(maps) == 1 else None
    return (name if name in MATCH_MAPS else None), True


# ---------- 48 小时时间表（2026-12-04，反馈版 #41） ----------

def _boundary(server_now, until, meta=None):
    """server_now 到 until 之间最早的一个"之后可能换图"的时刻（Split 2 开始、赛季结束、新赛季开始，config/seasons.json）：
    (时刻（秒，真实时间）, 为什么)；没有返回 None。"""
    if meta is None:
        import seasons  # 用的时候才 import（只有面板用到）

        meta = seasons.SEASON_META
    found = []
    for number, entry in meta.items():
        for key, why in (("start", f"第 {number} 赛季开始"), ("split2_start", "排位 Split 2 开始"),
                         ("end", f"第 {number} 赛季结束")):
            t = entry.get(key)
            if t and server_now < t < until:
                found.append((int(t), why))
    return min(found) if found else None


HOUR_PX = 22  # 时间表弹窗里一小时多高（像素）
DAY_TABS = ("今天", "明天", "后天")
MAP_COLORS = 5  # 地图的颜色用面板的 --series-0 … 4（色盲也分得开），按第一次出现的顺序给


def _day_start(stamp):
    """stamp（电脑上的时间，秒）那一天的 0 点。"""
    return datetime.fromtimestamp(stamp).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _hour_floor(stamp):
    """往前取整点（按电脑上的时间，半小时时区也对）。"""
    return datetime.fromtimestamp(stamp).replace(minute=0, second=0, microsecond=0).timestamp()


def _hour_ceil(stamp):
    """往后取整点。"""
    floor = _hour_floor(stamp)
    return floor if floor == stamp else _hour_floor(floor + 3600 + 60)


def schedule_view(cache=None, now=None, meta=None):
    """总览页「当前地图」卡片点开的往后 48 小时时间表（2026-12-04 用户选的 C 版：一天一页的竖排日历，今天 / 明天 / 后天切换）。
    服务器还没给（还没摸清规律、老的服务器）返回 None。时间都按服务器时间算，减掉 offset 换成电脑上的时间。
    {"same_time": 明天这个时候 {"at", "hm": "20:30", "maps": [(模式名, 中文地图名), …]} 或 None（那时候已经过了 cut）,
     "cut": {"at", "text", "why": "排位 Split 2 开始"} 或 None（config/seasons.json 里 48 小时内的时刻，之后可能换图，不往下排）,
     "pages": [每一天一页], "names": [(模式名) …]}
    每一页：tab（今天 / 明天 / 后天）、date（"12-05"）、start / end（这一页从几点到几点，电脑时间的秒；今天从正在打的那张开始的整点起，
    最后一页到最后一张结束的整点）、height（像素）、hours（[(标签 "08:00", 离顶上多少像素)]，每 2 小时一个）、
    same_top（"明天这个时候"那条线离顶上多少像素，不在这一页是 None）、cols（[{key, name, blocks}]）。
    每一块：map、color（0–4）、top / height（像素，被这一页的上下边截掉的部分不算）、text（"08:00–09:30"，真实的起止）、
    past（已经打完）、now（正在打）、start / end（电脑时间的秒，页面上的脚本用来更新"正在打"）。
    48 小时：排到开始时间在 48 小时以内的最后一张为止（那一张整张画完）；Split、赛季更新的时刻（cut）截断，不往下排。"""
    if not cache or not cache.get("schedule"):
        return None
    now = time.time() if now is None else now
    offset = cache["offset"]
    server_now = now + offset
    until = server_now + SCHEDULE_HOURS * 3600
    boundary = _boundary(server_now, until, meta)
    cut = boundary[0] if boundary else None
    colors = {}
    modes = []
    for key in SCHEDULE_MODES:
        slots = cache["schedule"].get(key) or []
        if not slots or slots[0]["start"] > server_now:
            continue
        rows = []
        for s in slots:
            if s["end"] <= server_now or s["start"] >= (cut or until):
                continue
            end = min(s["end"], cut) if cut else s["end"]
            color = colors.setdefault(s["map"], len(colors) % MAP_COLORS)
            rows.append({"map": zh_map(s["map"]), "color": color, "start": s["start"] - offset, "end": end - offset,
                         "now": s["start"] <= server_now < s["end"]})
        if rows:
            modes.append({"key": key, "name": next(m["name"] for m in RULES["modes"] if m["key"] == key), "rows": rows})
    if not modes:
        return None
    local_now = server_now - offset
    first = max(_day_start(local_now), _hour_floor(min(m["rows"][0]["start"] for m in modes)))
    last = max(m["rows"][-1]["end"] for m in modes)
    target = local_now + 86400
    same_time = None
    if target < last:
        maps = [(m["name"], r["map"]) for m in modes for r in m["rows"] if r["start"] <= target < r["end"]]
        if maps:
            same_time = {"at": target, "hm": f"{datetime.fromtimestamp(target):%H:%M}", "maps": maps}
    pages = []
    day = _day_start(local_now)
    for tab in DAY_TABS:
        next_day = datetime.fromtimestamp(day + 36 * 3600).replace(hour=0, minute=0, second=0).timestamp()  # 夏令时那天也对
        start = max(day, first)
        end = min(next_day, _hour_ceil(last))
        if end <= start:
            break
        px = lambda t, start=start: round((t - start) / 3600 * HOUR_PX, 1)  # noqa: E731
        cols = []
        for m in modes:
            blocks = []
            for r in m["rows"]:
                a, b = max(r["start"], start), min(r["end"], end)
                if b <= a:
                    continue
                blocks.append({"map": r["map"], "color": r["color"], "top": px(a), "height": px(b) - px(a),
                               "text": f"{datetime.fromtimestamp(r['start']):%H:%M}–{datetime.fromtimestamp(r['end']):%H:%M}",
                               "past": r["end"] <= local_now, "now": r["now"], "start": r["start"], "end": r["end"]})
            cols.append({"key": m["key"], "name": m["name"], "blocks": blocks})
        hours = []
        h = _hour_ceil(start + 3600) if datetime.fromtimestamp(start).hour % 2 else start  # 标签只写双数的整点
        while h <= end:
            hours.append((f"{datetime.fromtimestamp(h):%H}:00" if h < next_day else "24:00", px(h)))
            h = _hour_floor(h + 2 * 3600 + 60)
        pages.append({"tab": tab, "date": f"{datetime.fromtimestamp(day):%m-%d}", "start": start, "end": end,
                      "height": px(end), "hours": hours, "cols": cols,
                      "same_top": px(target) if same_time and start <= target < end else None})
        day = next_day
    cut_view = {"at": cut - offset, "text": at_text(cut - offset, now), "why": boundary[1]} if boundary else None
    return {"same_time": same_time, "cut": cut_view, "pages": pages, "names": [m["name"] for m in modes], "hour_px": HOUR_PX}
