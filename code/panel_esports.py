"""Evo 窗口的"电竞"页面（赛事列表；0.6.0、0.6.1 里导航上叫"赛事"，2026-11-19 用户改的名）和看直播页（2026-11-17 用户定的：导航在"赛季"和"设置"之间）：赛事列表，点进去看选手的第一视角直播。

赛事页 /esports（esports.html）
- 打开这一页时下载一次 esports.json（esports_data.get，60 秒内不重下）；没读到时用上次存下的，并在顶部说明
- 三块：正在进行（每场一张卡片：进行中、类型、开始时间、名称、阶段和队伍数、几位选手在播、"看直播"按钮）、
  即将开始（一行一场，右边"看名单和直播"按钮：2026-11-17 用户要求没开始也能点进去，选手赛前练习、打排位也值得看）、
  最近结束（最近 7 天，灰色，右边"已结束"，不能点）。
  进行中 / 即将开始 / 已结束按电脑上的时间算，日期和钟点也按电脑的时区显示
- 几位选手在播：页面先画出来，再问 GET /esports/live（查这几场赛事名单里的直播间，live_status.query），
  60 秒内再问不重查。只在这一页开着时查，不在后台查

看直播页 /esports/<赛事>/watch（esports_watch.html，占满整个窗口，没有顶部导航）
- 左边：返回、赛事名、播放器、选手和三个去平台的按钮、同队视角；右边：队伍和选手，在播的可以点。
  赛程里这场赛事写了主舞台（播导播视角的直播间）时，右边最上面多一栏"主舞台"，和队伍并列（2026-11-18 用户要的）
- 页面上先把名单画好，谁在播由脚本问 GET /esports/<赛事>/status：页面开着、看得见时每 60 秒问一次
  （这里 50 秒内不重查，开播、下播后 2 分钟内页面跟着变）。顺便带上平台开关（esports.json 5 分钟内下载过就不重下）
- 能在窗口里播的平台：配置里有 embed_url 的用平台官方的嵌入播放器（现在是 B站）；配置里 player 是 flv（斗鱼，经过
  本机中转）、direct（抖音、登录了的 B站，页面直接连平台的视频服务器）、hls（Twitch，经本机中转接成一条 TS 流）的
  用 Evo 自己的播放器（mpegts.js）。别的平台（虎牙：用户 2026-11-18 定了不做）、平台开关关了的显示退路"去 X 看"
- 抖音：不登录，取地址在 watch_douyin.py（只要 H.264 的档；没选过清晰度时要码率不超过配置里那个数的最好一档）
- Twitch（2026-11-25，照 PureLive）：不登录，走 Evo 自己的播放器（和登录以后的 B站一样，不用 player.twitch.tv 的嵌入
  播放器）。取地址在 watch_twitch.py：先要播放令牌，再要各档的目录（只要 H.264，清晰度 id 用 GROUP-ID：chunked 是原画，
  还有 720p60、480p30…），视频经本机中转（hls_relay.py）。广告照放、不过滤。**Twitch 在中国大陆上不去**：连不上时
  开播状态带着 unreachable（页面写"连不上"、名单上方一行说明），/esports/play 回 reason "unreachable"
- B站：没登录的用官方嵌入播放器（最高 720p）；玩家扫码登录了 B站（bili_login.py，登录信息加密存在本机）以后改用
  Evo 自己的播放器播原画，视频经过本机中转（watch_bilibili.py：优先 HLS，hls_relay.py；2026-11-19 改的，原来是页面直接连，
  国内的玩家播不成）。
  登录：POST /esports/login/bilibili/start 要二维码（回画好的 SVG）、…/poll 问扫了没有、…/logout 退出；都要带面板的口令
- Evo 自己的播放器：页面先问 GET /esports/play/<选手>?q=清晰度（有哪些清晰度、实际给的是哪一档、播放地址），
  再让播放器连 GET /esports/stream/<选手>（本机中转，flv_relay.py：只听 127.0.0.1、要带面板的口令、一次只播一路，
  开新的一路就停掉上一路；播放器断开就停，不在后台留着）。取地址、连视频服务器都在玩家自己的电脑上
- Apex 在运行：GET /esports/game（game_detect，只看进程名），页面每 10 秒问一次，正在播时显示黄色提示条
- 关注（2026-11-20 用户要的；follows.py，名单存在 settings.json）：POST /esports/follow/<选手> 关注 / 取消，
  POST /esports/follow-notify 开 / 关开播通知（托盘里的 Evo 在后台查，follow_alerts.py）；电竞页最上面"我关注的"一块、
  两页上的星星按钮都用它们（_esports_follow.html）
- 推荐主播（2026-12-08，反馈版 #136）：电竞页「正在进行」标题那行（"赛事管理员"左边）的"推荐主播"、主播的看直播页名单最下面一行，点了是同一个弹窗
  （_esports_recommend.html），POST /esports/recommend 交给 recommend.py 发到统计服务器；赛管在后台审，玩家看不到结果
这个文件不加载识别用的库。规则见 docs/面板.md"赛事页""看直播页"。
"""

import json
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timedelta

from flask import Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template, request, url_for

import bili_login
import danmaku
import douyu_login
import douyin_chat
import esports_data
import flv_relay
import follow_alerts
import follows
import game_detect
import live_status
import map_rotation
import qr
import recommend
import scrims_data
import twitch_chat
import watch_bilibili
import watch_douyin
import watch_douyu
import watch_proxy
import watch_twitch
from paths import CONFIG_DIR, PANEL_DIR

bp = Blueprint("esports", __name__)
WEEKDAYS = "一二三四五六日"
STATUS_SECONDS = 60        # 赛事页：这么久以内查过开播状态就不重查
WATCH_STATUS_SECONDS = 50  # 看直播页：页面每 60 秒问一次，每次都查新的（留 10 秒给同时开着的另一页）
WATCH_DATA_SECONDS = 300   # 看直播页开着时，这么久重新下载一次 esports.json（赛程改了、平台开关关了以后最慢这么久生效；
                           # 原来是 10 分钟，2026-11-18 用户要改成 5 分钟）
EMBED = {key: platform["embed_url"] for key, platform in live_status.PLATFORMS.items() if platform.get("embed_url")}
# 用 Evo 自己的播放器播的平台 → 取地址的模块。模块里 DIRECT 是 True 的（抖音）：页面直接连平台的视频服务器；
# 别的（斗鱼、B站、Twitch）：经过本机中转（/esports/stream）。模块里有 open_relay 的（B站、Twitch）自己决定怎么接
PLAYERS = {"douyu": watch_douyu, "bilibili": watch_bilibili, "douyin": watch_douyin, "twitch": watch_twitch}
PLAYERS = {key: module for key, module in PLAYERS.items() if live_status.PLATFORMS[key].get("player") in ("flv", "direct", "hls")}
# 要玩家登录了才用 Evo 自己的播放器的平台 → 管登录的模块（没登录的用平台官方的嵌入播放器）
LOGINS = {"bilibili": bili_login}
# 登录是可选的平台 → 管登录的模块（斗鱼，2026-11-21）：不登录也用 Evo 自己的播放器播，登录了才有原画。
# 登录不是扫码，是在 Evo 窗口另开的小窗口里打开平台官方的登录页（login_window.py）
WINDOW_LOGINS = {"douyu": douyu_login}
RATE_RE = re.compile(r"-?\d{1,5}|[a-z0-9_]{1,16}")  # 清晰度：斗鱼、B站是编号，抖音是档名（origin、uhd、hd……），
# Twitch 是 GROUP-ID（chunked、720p60、480p30……）
SLOTS = ("0", "1", "2", "3")  # 多屏同看：页面上最多 4 格，每格一路中转
_playing = {}  # 格子 → 正在中转的那一路（每格一次只播一路：这一格开新的一路就停掉它上一路）
_chats = {}    # 格子 → 正在转的那一路抖音弹幕（同上，每格一次只转一路）
_playing_lock = threading.Lock()
# 训练赛积分（/esports/scrims，2026-12-01，和 APEX DATA TOOLBOX · 薄荷佬合作）
SCRIMS_LIVE = 75 * 60  # 秒：赛事通知里没有这一场时，最新的一场最后一局开始以后这么久以内算"进行中"（按时间猜）
SCRIMS_STALE = 3600  # 秒：统计服务器这么久没从他网站上问成功，写"更新异常"（赛事通知这么久没更新就不用它的状态）
SCRIMS_NEXT_GRACE = 2 * 3600  # 秒："下一场"：赛程上的开始时间过了这么久、还没有比分的也还算（他写"等待比赛比分"）
SCRIMS_POWERED_URL = "https://www.bohedata.site/"  # 页面最底下的署名点了打开的（他要求至少一个能点到官网的入口；12-05 换成带 www 的，不带的已经解析不到）
EVENT_CODE_RE = re.compile(r"\s+[0-9a-f]{6}$")  # "INTL LAN cb8203" 末尾的编号（好读的名字等他给）
log = logging.getLogger("evo")
_status = {"at": 0.0, "found": {}}  # 上次查到的：{选手 id: live_status 的结果}
_status_lock = threading.Lock()  # 同时打开两次页面时只查一次


def day_text(moment, now):
    """"今天" / "明天" / "昨天"，别的写 "11-19"（按电脑的时区）。"""
    days = (moment.date() - now.date()).days
    return {0: "今天", 1: "明天", -1: "昨天"}.get(days, f"{moment:%m-%d}")


def view(event, now):
    """一场赛事在页面上要显示的。"""
    start = esports_data.parse_time(event["start"]).astimezone()
    teams = len(event["teams"])
    state = esports_data.status(event, now)
    return {"id": event["id"], "name": event["name"], "type": event["type"], "stage": event["stage"],
            "teams": teams, "sub": f"{event['stage']}，{teams} 支队伍" if event["stage"] else f"{teams} 支队伍",
            "day": day_text(start, now), "weekday": f"周{WEEKDAYS[start.weekday()]}", "time": f"{start:%H:%M}",
            "start": event["start"], "state": state,
            # 看直播页右上角的标记：没开始的写什么时候开始，不写"进行中"
            "mark": {esports_data.LIVE: "进行中", esports_data.ENDED: "已结束"}.get(
                state, f"{day_text(start, now)} {start:%H:%M} 开始")}


def players_status(players, max_age=STATUS_SECONDS):
    """这些选手现在在不在播：{选手 id: 结果}。max_age 秒内查过、而且这些人都在里面，就用上次的。"""
    with _status_lock:
        fresh = 0 <= time.time() - _status["at"] < max_age
        if not fresh or any(p["id"] not in _status["found"] for p in players):
            found = live_status.query(players)
            _status["found"] = {**(_status["found"] if fresh else {}), **found}
            _status["at"] = time.time()
        return {p["id"]: _status["found"][p["id"]] for p in players}


def safe_image(url):
    """平台给的头像地址：只要 https 的（http 的换成 https），别的不要。"""
    url = str(url or "")
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url if url.startswith("https://") and not any(c in url for c in '"<> \\') else ""


def member(player, team, main=False):
    """看直播页上的一位（选手、主舞台的一路、主播）：id、名字、队名、平台、房间号、直播间地址、main、off（不开直播的选手）；
    embed 是平台官方嵌入播放器的地址，play 是用 Evo 自己的播放器时问清晰度和播放地址的接口（都没有就是不能在窗口里播）。"""
    embed = EMBED.get(player["platform"])
    off = player["platform"] == esports_data.NO_STREAM  # 不开直播的选手：照样列在队里，标"不直播"，点不开
    return {"id": player["id"], "name": player["name"], "initial": player["name"][:1].upper(),
            "team": team, "main": main, "off": off, "platform": player["platform"],
            "platform_name": esports_data.NO_STREAM_NAME if off else live_status.NAMES[player["platform"]],
            "room": player["room"],
            "url": live_status.room_url(player["platform"], player["room"]),
            "embed": embed.format(room=player["room"]) if embed else None,
            "play": url_for("esports.play", player_id=player["id"]) if player["platform"] in PLAYERS else None,
            # 弹幕（只有用 Evo 自己的播放器时才有；平台官方的嵌入播放器里本来就有它自己的弹幕）
            "danmaku": url_for("esports.danmaku_info", player_id=player["id"])
            if player["platform"] in PLAYERS and danmaku.supported(player["platform"]) else None}


def roster(data, event):
    """看直播页要的名单：[{"name": 队名, "initial": 第一个字, "logo": 队徽地址或 None, "main": 是不是主舞台,
    "players": [选手, ...]}, ...]。这场赛事有主舞台（播导播视角的直播间）时它排在最前面，"选手"是那几路直播间。
    选手是 member() 那样的。"""
    teams = []
    main = esports_data.event_main(data, event)
    if main:
        teams.append({"key": "main", "name": esports_data.MAIN_TEAM, "initial": esports_data.MAIN_TEAM[:1], "logo": None,
                      "main": True, "players": [member(stream, esports_data.MAIN_TEAM, True) for stream in main]})
    for index, (team, players) in enumerate(esports_data.event_teams(data, event)):
        teams.append({"key": f"t{index}", "name": team, "initial": team[:1].upper(), "main": False,
                      "players": [member(player, team) for player in players],
                      "logo": esports_data.logo_url(data, team)})  # 队徽的地址，没有是 None（页面用队名第一个字）
    return teams


def follow_view(data, now=None):
    """关注的事页面要的（电竞页"我关注的"一块、两页上的星星）：
    {"ids": 关注的 id, "notify": 开播通知开没开（None 还没问过）,
     "events": 正在进行、即将开始的赛事里有关注的人的那几场（view() 的几项 + names 关注的是谁 + watch 看直播页的地址）,
     "idle": 关注了、但不开直播的选手（"主播"一块里没有他们的卡片）}。"""
    now = now or datetime.now().astimezone()
    events = []
    for event, mine in follows.events(data, now):
        shown = view(event, now)
        first = next((p["id"] for p in mine if p["platform"] != esports_data.NO_STREAM), None)  # 点进去先看关注的那一位
        events.append({**{key: shown[key] for key in ("id", "name", "type", "stage", "day", "weekday", "time", "start", "state")},
                       "names": [p["name"] for p in mine],
                       "watch": url_for("esports.watch", event_id=event["id"], **({"p": first} if first else {}))})
    return {"ids": follows.ids(), "notify": follows.notify(), "events": events,
            "idle": [{"id": p["id"], "name": p["name"], "team": p.get("team", "")}
                     for p in follows.players(data) if p["platform"] == esports_data.NO_STREAM]}


def follow_config(data):
    """给页面里的脚本（window.evoFollow）的：follow_view() 加上两个接口的地址、面板的口令、最多关注几位。"""
    return {**follow_view(data), "url": url_for("esports.follow", player_id="_").rsplit("/", 1)[0] + "/",
            "notify_url": url_for("esports.follow_notify"), "token": current_app.config["TOKEN"], "max": follows.MAX}


def recommend_config():
    """推荐主播的弹窗要的（_esports_recommend.html）：提交的地址、面板的口令、平台和认哪些网站（和服务器一样）、理由最多几个字。"""
    return {"url": url_for("esports.recommend_post"), "token": current_app.config["TOKEN"], "hosts": recommend.HOSTS,
            "platforms": [[key, recommend.platform_name(key)] for key in recommend.HOSTS],
            "kinds": [["player", "职业选手", "在职业战队打比赛"], ["streamer", "主播", "不在职业战队"]],
            "reason_max": recommend.REASON_MAX, "url_max": recommend.URL_MAX}


@bp.post("/esports/recommend")
def recommend_post():
    """推荐主播：表单里 url、kind、platform、reason，回 recommend.create 的结果（{"ok"} 或 {"ok": False, "error", "field"}）。"""
    form = request.form
    return jsonify(recommend.create(form.get("url", ""), form.get("kind", ""), form.get("platform", ""), form.get("reason", "")))


@bp.app_context_processor
def _follow_context():
    """设置页的"开播通知"和"直播独立代理"要的（每个页面都能用）。"""
    return {
        "esports_follow": {"notify": follows.notify() is True, "count": len(follows.ids())},
        "esports_proxy": watch_proxy.view(),
    }


@bp.post("/esports/proxy")
def proxy_setting():
    """设置页"直播独立代理"（Issue #17）：保存开关与 HTTP 代理地址，只影响 Evo 的境外直播平台请求，不改系统代理。
    开关照旧提交、跳回这一栏；代理地址改了就存（页面脚本带 X-Evo-Fetch: 1，回 {ok, text}，结果写在那一行下面，
    同 panel_common.setting_saved；docs/面板.md"改了就存"）。话越短越好（2026-12-05"文字说明越少越好"）。"""
    on = (request.form.get("on") == "1") if "on" in request.form else None
    address = request.form.get("url") if "url" in request.form else None
    is_fetch = request.headers.get("X-Evo-Fetch") == "1"
    try:
        state = watch_proxy.save(enabled_flag=on, address=address)
    except watch_proxy.ProxyConfigError as e:
        if is_fetch:
            return jsonify(ok=False, text=f"没保存：{e}"), 400
        flash(str(e), "error")
        return redirect(url_for("settings.page") + "#h-follow")
    live_status.retry_twitch()
    with _status_lock:
        _status["at"] = 0.0
    follow_alerts.wake.set()
    if on is True:
        msg = "已开启直播独立代理" if state["valid"] else "已开启直播独立代理，还要填代理地址"
        log.info("直播代理：已开启（%s），仅境外直播平台走代理", state["display"] or "还没填地址")
    elif on is False:
        msg = "已关闭直播独立代理"
        log.info("直播代理：已关闭")
    else:
        if not state["valid"]:
            msg = "已清空"
        else:
            msg = "已保存" if state["enabled"] else "已保存，打开上面的开关才生效"
        log.info("直播代理：更新地址为 %s", state["display"] or "（空）")
    if is_fetch:
        return jsonify(ok=True, text=msg, proxy={k: state[k] for k in ("enabled", "valid", "display")})
    flash(msg, "ok")
    return redirect(url_for("settings.page") + "#h-follow")


@bp.post("/esports/proxy/test")
def proxy_test():
    """测试直播独立代理能否经 CONNECT 隧道连上 Twitch（只测试代理连通性，不修改设置或系统代理）。"""
    address = request.form.get("url") if "url" in request.form else None
    result = watch_proxy.test_proxy(address)
    return jsonify(**result)


@bp.post("/esports/follow/<player_id>")
def follow(player_id):
    """关注 / 取消关注一位（表单里 on=1 / 0）。只能关注名单里有的选手、主播；取消随时可以。
    回 follow_view() 那几项，加 ok、full（满了，没加上）。"""
    saved = esports_data.cached()
    data = saved["data"] if saved else None
    on = request.form.get("on") == "1"
    known = {item["id"] for item in [*(data.get("players") or []), *(data.get("streamers") or [])]} if data else set()
    if on and player_id not in known:
        return jsonify(ok=False, full=False, **follow_view(data))
    before = follows.ids()
    now = follows.set_following(player_id, on)
    if now != before:
        log.info("关注：%s %s（现在关注 %d 位）", "关注了" if on else "取消了", player_id, len(now))
        follow_alerts.wake.set()
    full = on and player_id not in now
    return jsonify(ok=not full, full=full, **follow_view(data))


@bp.post("/esports/follow-notify")
def follow_notify():
    """开 / 关"关注的主播开播时通知"（表单里 on=1 / 0）。设置页的开关带着 next：改完回设置页；页面里的脚本不带，回 JSON。"""
    on = follows.set_notify(request.form.get("on") == "1")
    log.info("关注：开播通知%s", "打开了（托盘里的 Evo 每 5 分钟查一次关注的主播，Apex 开着时不查）" if on else "关掉了（不在后台查了）")
    follow_alerts.wake.set()
    if request.form.get("next"):
        flash("已开启：关注的主播开播时用 Windows 通知提醒你。Evo 开着时每 5 分钟问一次直播平台，只问你关注的主播；Apex 开着时不问。"
              if on else "已关闭开播通知，Evo 不再在后台查关注的主播。", "ok")
        return redirect(url_for("settings.page"))
    saved = esports_data.cached()
    return jsonify(ok=True, **follow_view(saved["data"] if saved else None))


@bp.route("/esports")
def page():
    got = esports_data.get()
    now = datetime.now().astimezone()
    data = got["data"]
    found = esports_data.groups(data, now) if data else {"live": [], "upcoming": [], "recent": []}
    read_at = datetime.fromtimestamp(got["fetched_at"]).astimezone() if got["fetched_at"] else None
    return render_template(
        "esports.html", loaded=data is not None, stale=data is not None and not got["ok"],
        read_at=f"{day_text(read_at, now)} {read_at:%H:%M}" if read_at else None,
        live=[view(e, now) for e in found["live"]], upcoming=[view(e, now) for e in found["upcoming"]],
        recent=[view(e, now) for e in found["recent"]],
        # 主播名单（赛程文件里有才有这一块）：先照名单的顺序画出来，谁在播由页面里的脚本问 /esports/live
        streamers=[{**member(s, s.get("team", "")), "watch": url_for("esports.streamers", p=s["id"])}
                   for s in esports_data.streamers(data)],
        follow=follow_config(data), rec=recommend_config())


# ---------- 训练赛积分（电竞页的子页，2026-12-01，和 APEX DATA TOOLBOX · 薄荷佬合作）----------

def team_key(name):
    """队名对队徽用：只留字母和数字、不分大小写（"Team Liquid" 和 "TEAM LIQUID" 算一支）。"""
    return re.sub(r"[^0-9a-z]", "", (name or "").casefold())


def place_class(place):
    """一局的名次怎么上色：冠军 p1（红）、第 2–3 p2（紫），和战绩页的名次一样；第 4–10 mid（正常的字）；其余 low（淡一级）。"""
    return "p1" if place == 1 else "p2" if place <= 3 else "mid" if place <= 10 else "low"


def span_text(seconds):
    """多久："45 分钟" / "9 小时" / "3 天"。"""
    minutes = max(1, int(seconds // 60))
    if minutes < 60:
        return f"{minutes} 分钟"
    hours = minutes // 60
    return f"{hours} 小时" if hours < 48 else f"{hours // 24} 天"


def load_legends():
    """他文件里的英雄编号 → {"zh": 中文名, "icon": static 里的图标（没有是 None）}，按 config/legends.json。
    键只留字母和数字（他写 "madmaggie"，我们的编号是 "mad_maggie"）。"""
    try:
        legends = json.loads((CONFIG_DIR / "legends.json").read_text(encoding="utf-8"))["legends"]
    except (OSError, ValueError, KeyError):
        return {}
    folder = PANEL_DIR / "static" / "legends"
    return {re.sub(r"[^0-9a-z]", "", key): {"zh": info.get("zh") or key,
                                            "icon": f"legends/{key}.svg" if (folder / f"{key}.svg").is_file() else None}
            for key, info in legends.items()}


LEGENDS = load_legends()


def legend(key):
    """英雄编号（"wraith"）→ {"zh", "icon"}；认不出的照原样写编号、没有图标；没有编号返回 None。"""
    if not key:
        return None
    return LEGENDS.get(re.sub(r"[^0-9a-z]", "", key.casefold())) or {"zh": key, "icon": None}


def survival_text(seconds):
    """存活时间："18 分 03 秒"。"""
    return f"{seconds // 60} 分 {seconds % 60:02d} 秒"


def _player_tip(n, map_name, player):
    """选手一局的格子上写的（鼠标停上去、读屏念的）："第 1 局 · 世界尽头：艾许，7 杀，1130 伤害，2 助攻，7 击倒，存活 18 分 03 秒"。"""
    found = legend(player["legend"])
    parts = [found["zh"]] if found else []
    for key, unit in (("kills", "杀"), ("damage", "伤害"), ("assists", "助攻"), ("knocks", "击倒")):
        if player[key] is not None:
            parts.append(f"{player[key]} {unit}")
    if player["survival"] is not None:
        parts.append("存活 " + survival_text(player["survival"]))
    return f"第 {n} 局" + (f" · {map_name}" if map_name else "") + "：" + "，".join(parts)


def team_players(cols, games):
    """一支队这一场的选手（12-05 起他的文件里有）：按第一次出场的顺序，每人 {"name", "legend": 用得最多的英雄（legend()）,
    "line": 合计（"伤害 7230 · 助攻 12 · 击倒 20"）, "kills": 合计击杀, "cells": 每一局一格 {"kills", "damage", "icon", "tip"}
    或 None（这局没上）}。games：{第几局: (地图, 这队这局的成绩)}。没有选手数据返回 []。"""
    roster = {}
    for col in cols:
        got = games.get(col["n"])
        for player in (got[1].get("players") or []) if got else []:
            mine = roster.setdefault(player["id"] or player["name"], {"name": player["name"], "games": {}})
            mine["name"] = player["name"]
            mine["games"][col["n"]] = (got[0], player)
    out = []
    for mine in roster.values():
        played = [player for _, player in mine["games"].values()]
        total = {key: sum(p[key] for p in played if p[key] is not None) if any(p[key] is not None for p in played) else None
                 for key in ("kills", "damage", "assists", "knocks")}
        picks = [p["legend"] for p in played if p["legend"]]
        line = " · ".join(f"{label} {total[key]}" for key, label in (("damage", "伤害"), ("assists", "助攻"), ("knocks", "击倒"))
                          if total[key] is not None)
        cells = []
        for col in cols:
            got = mine["games"].get(col["n"])
            if not got:
                cells.append(None)
                continue
            found = legend(got[1]["legend"])
            cells.append({"kills": got[1]["kills"], "damage": got[1]["damage"], "icon": found["icon"] if found else None,
                          "tip": _player_tip(col["n"], got[0], got[1])})
        out.append({"name": mine["name"], "legend": legend(max(set(picks), key=picks.count)) if picks else None,
                    "line": line, "kills": total["kills"], "cells": cells})
    return out


def notice_states(got):
    """赛事通知里每一场训练赛的状态：{积分里那一场的 id: "live" / "ended" / ...}。他通知里的 id 是 "eternal-lobby-" + 那一场的 id。
    通知太久没更新（SCRIMS_STALE）就不用（回 {}，照旧按时间猜）。"""
    notices = got.get("notices")
    if not notices or got.get("notices_lag") is not None and got["notices_lag"] > SCRIMS_STALE:
        return {}
    return {n["id"].rsplit("-", 1)[-1]: n["status"] for n in notices["events"] if n["type"] == "scrim" and "-lobby-" in n["id"]}


def next_scrim(got, now):
    """赛事通知里接下来的第一场训练赛：{"day": "明天", "weekday": "周一", "time": "23:00", "name": 他写的名字（"AvB (+CvD)"）}；
    没有返回 None。开始时间过了还没比分的，SCRIMS_NEXT_GRACE 以内也算（他还写着"即将开始"）。"""
    notices = got.get("notices")
    soon = [n for n in (notices or {}).get("events") or []
            if n["type"] == "scrim" and n["status"] == "upcoming" and n["start"] >= now.timestamp() - SCRIMS_NEXT_GRACE]
    if not soon:
        return None
    first = min(soon, key=lambda n: n["start"])
    start = datetime.fromtimestamp(first["start"]).astimezone()
    return {"day": day_text(start, now), "weekday": f"周{WEEKDAYS[start.weekday()]}", "time": f"{start:%H:%M}", "name": first["name"]}


def _place_tip(n, map_name, result):
    """鼠标停在一局的名次上写的（读屏软件也念它）："第 2 局 · 世界尽头：第 1 名，13 杀，25 分"。"""
    parts = [f"第 {result['placement']} 名"]
    if result["kills"] is not None:
        parts.append(f"{result['kills']} 杀")
    if result["points"] is not None:
        parts.append(f"{result['points']} 分")
    return f"第 {n} 局" + (f" · {map_name}" if map_name else "") + "：" + "，".join(parts)


def scrims_view(got, logos, selected, now):
    """训练赛积分页要显示的。got：scrims_data.get() 的；logos：{team_key(队名): 队徽地址}（电竞页赛程文件里的队徽）；
    selected：选的是哪一场（网址里的 e，没有、找不到就看最新的一场）；now：电脑现在的时间（带时区）。
    返回 {"off", "error", "fresh": 是不是这次下载的, "fetched_text": 下载的时间, "stale_for": 服务器多久没更新（不到一小时是 None）,
    "events": 上面一排卡片, "board": 选的那一场, "cols": 每一局（第几局、地图、开始时间）, "rows": 积分榜每一行, "updated": 他更新的时间}。
    进行中 / 已结束：照赛事通知（他的规则是两小时没有新比分算结束）；通知里没有这一场、通知太久没更新时，最新的一场最后一局
    开始后 SCRIMS_LIVE 以内算进行中。服务器太久没更新积分时最新的那一场写"更新异常"。
    "next"：赛程上的下一场训练赛（next_scrim）；积分榜每一行的 "players"：team_players()，点队名展开看。"""
    out = {"off": got["off"], "error": got["error"], "fresh": got["ok"], "fetched_text": None, "stale_for": None,
           "events": [], "board": None, "cols": [], "rows": [], "updated": None, "next": None, "powered_url": SCRIMS_POWERED_URL}
    feed = got["feed"]
    if got["off"] or not feed:
        return out
    if got["fetched"]:
        fetched = datetime.fromtimestamp(got["fetched"]).astimezone()
        out["fetched_text"] = f"{day_text(fetched, now)} {fetched:%H:%M}"
    stale = got["lag"] is not None and got["lag"] > SCRIMS_STALE
    if stale:
        out["stale_for"] = span_text(got["lag"])
    newest = feed["events"][0]
    chosen = next((e for e in feed["events"] if e["id"] == selected), newest)
    states = notice_states(got)
    out["next"] = next_scrim(got, now)
    for e in feed["events"]:
        last = datetime.fromtimestamp(e["last"]).astimezone() if e["last"] else None
        if states.get(e["id"]) in ("live", "ended"):
            live = states[e["id"]] == "live" and not (stale and e is newest)
        else:
            live = e is newest and not stale and last is not None and 0 <= now.timestamp() - e["last"] < SCRIMS_LIVE
        out["events"].append({
            "id": e["id"], "name": EVENT_CODE_RE.sub("", e["name"]) or e["name"],
            "day": day_text(last, now) if last else "", "weekday": f"周{WEEKDAYS[last.weekday()]}" if last else "",
            "games": len(e["games"]) or e["games_count"], "on": e is chosen, "live": live,
            "state": "stale" if stale and e is newest else ("live" if live else "ended")})
    out["board"] = next(card for card in out["events"] if card["on"])
    by_team = {}  # 队 → {第几局: 那一局的成绩}（有编号按编号对，没有按队名）
    for g in chosen["games"]:
        map_name = map_rotation.zh_map(g["map"]) if g["map"] else ""
        start = datetime.fromtimestamp(g["start"]).astimezone() if g["start"] else None
        out["cols"].append({"n": g["number"], "map": map_name, "time": f"{start:%H:%M}" if start else None})
        for r in g["results"]:
            by_team.setdefault(r["id"] or team_key(r["name"]), {})[g["number"]] = (map_name, r)
    for s in chosen["standings"]:
        games = by_team.get(s["id"] or team_key(s["name"]), {})
        cells = []
        for col in out["cols"]:
            got_game = games.get(col["n"])
            cells.append({"p": got_game[1]["placement"], "cls": place_class(got_game[1]["placement"]),
                          "tip": _place_tip(col["n"], got_game[0], got_game[1])} if got_game else None)
        out["rows"].append({"rank": s["rank"], "name": s["name"], "initial": next((ch for ch in s["name"] if ch.isalnum()), "?").upper(),
                            "logo": logos.get(team_key(s["name"])), "points": s["total_points"], "kills": s["total_kills"],
                            "cells": cells, "players": team_players(out["cols"], games)})
    if feed["generated"]:
        made = datetime.fromtimestamp(feed["generated"]).astimezone()
        out["updated"] = f"{made:%H:%M}" if made.date() == now.date() else f"{day_text(made, now)} {made:%H:%M}"
    return out


@bp.route("/esports/scrims")
def scrims():
    """电竞页的子页「训练赛积分」（esports_scrims.html）：打开时下载一次（scrims_data.get，60 秒内不重下），
    不在后台定时下载。网址里的 e 选看哪一场。队徽用电竞页赛程文件里存着的（不为它另外下载）。"""
    now = datetime.now().astimezone()
    got = scrims_data.get()
    if got["error"]:
        log.info("训练赛积分：没下载到（%s）%s", got["error"], "，先用上次存下的" if got["feed"] else "")
    return render_template("esports_scrims.html", **scrims_view(got, team_logos(), request.args.get("e", ""), now))


def team_logos():
    """{team_key(队名): 队徽地址}：电竞页赛程文件里存着的队徽（不为它另外下载）。训练赛积分、每周总结用。"""
    saved = esports_data.cached()
    data = saved["data"] if saved else None
    logos = {}
    for name in (data or {}).get("teams") or {}:
        url = esports_data.logo_url(data, name)
        if url:
            logos[team_key(name)] = url
    return logos


# ---------- 每周总结（电竞页的子页，2026-12-05，和 APEX DATA TOOLBOX · 薄荷佬合作）----------
# 三张榜各自的列：(键, 列头, 格式, 越小越好)。格式：rate 百分数、avg1 / avg2 一位 / 两位小数、int 整数
WEEKLY_BOARDS = {
    "teams": {"label": "队伍", "sort": "avg_points", "cols": [
        ("games", "局数", "int", False), ("avg_points", "场均积分", "avg1", False), ("avg_kills", "场均击杀", "avg1", False),
        ("avg_placement", "平均名次", "avg1", True), ("top10_rate", "前十率", "rate", False), ("top5_rate", "前五率", "rate", False),
        ("top3_rate", "前三率", "rate", False), ("wins_count", "吃鸡", "int", False), ("total_points", "总积分", "int", False)]},
    "players": {"label": "选手", "sort": "avg_damage", "cols": [
        ("games", "局数", "int", False), ("avg_damage", "场均伤害", "int", False), ("avg_kills", "场均击杀", "avg2", False),
        ("avg_assists", "场均助攻", "avg2", False), ("avg_knocks", "场均击倒", "avg2", False),
        ("total_damage", "总伤害", "int", False), ("total_kills", "总击杀", "int", False)]},
    "legends": {"label": "英雄", "sort": "pick_rate", "cols": [
        ("pick_rate", "出场率", "rate", False), ("picks", "使用次数", "int", False), ("player_count", "选手数", "int", False),
        ("team_count", "队伍数", "int", False)]},
}


def number_text(value, kind):
    """榜上的数：0.6136 → "61.4%"（rate）、9.86 → "9.9"（avg1）、1282.29 → "1282"（int）；没有写 "—"。"""
    if value is None:
        return "—"
    if kind == "rate":
        return f"{value * 100:.1f}%"
    if kind in ("avg1", "avg2"):
        return f"{value:.{kind[-1]}f}"
    return f"{round(value)}"


def weekly_view(got, logos, args, now):
    """每周总结页要显示的。got：scrims_data.get(kind="weekly") 的；args：网址里的 w（哪一周，周一的日期）、r（赛区）、
    m（地图，all 是全部）、b（榜：teams / players / legends）、s（按哪一列排）、o（asc / desc）；选的不在就用第一个、默认的。
    队伍和选手榜只列够局数的（他定的：全部地图至少 minimum.all 局、单张图至少 minimum.map 局）。"""
    out = {"off": got["off"], "error": got["error"], "fresh": got["ok"], "fetched_text": None, "stale_for": None,
           "weeks": [], "week": None, "regions": [], "maps": [], "boards": [], "board": None, "cols": [], "rows": [],
           "hidden": 0, "minimum": 0, "scope_games": None, "updated": None, "powered_url": SCRIMS_POWERED_URL}
    feed = got["feed"]
    if got["off"] or not feed:
        return out
    if got["fetched"]:
        fetched = datetime.fromtimestamp(got["fetched"]).astimezone()
        out["fetched_text"] = f"{day_text(fetched, now)} {fetched:%H:%M}"
    if got["lag"] is not None and got["lag"] > SCRIMS_STALE:
        out["stale_for"] = span_text(got["lag"])
    if feed["generated"]:
        made = datetime.fromtimestamp(feed["generated"]).astimezone()
        out["updated"] = f"{made:%H:%M}" if made.date() == now.date() else f"{day_text(made, now)} {made:%H:%M}"

    week = next((w for w in feed["weeks"] if w["start"] == args.get("w")), feed["weeks"][0])
    region = next((r for r in week["regions"] if r["name"] == args.get("r")), week["regions"][0])
    scope = next((s for s in region["scopes"] if s["map"] == args.get("m")), region["scopes"][0])
    board_key = args.get("b") if args.get("b") in WEEKLY_BOARDS else "teams"
    board = WEEKLY_BOARDS[board_key]
    cols = {key: (label, kind, low) for key, label, kind, low in board["cols"]}
    sort = args.get("s") if args.get("s") in cols else board["sort"]
    order = args.get("o") if args.get("o") in ("asc", "desc") else ("asc" if cols[sort][2] else "desc")
    here = {"w": week["start"], "r": region["name"], "m": scope["map"], "b": board_key}

    def link(anchor=True, **change):
        return url_for("esports.weekly", **{**here, **change}, **({"_anchor": "wk-board"} if anchor else {}))

    for w in feed["weeks"]:
        start = datetime.strptime(w["start"], "%Y-%m-%d")
        end = start + timedelta(days=6)
        first = w["regions"][0]["scopes"][0]
        out["weeks"].append({"start": w["start"], "label": f"{start:%m-%d} – {end:%m-%d}", "live": w["live"],
                             "games": first["games"] if first["map"] == "all" else None, "on": w is week,
                             "url": url_for("esports.weekly", w=w["start"], b=board_key)})
    if len(week["regions"]) > 1:
        out["regions"] = [{"name": r["name"], "on": r is region, "url": link(r=r["name"], m="all")} for r in week["regions"]]
    out["maps"] = [{"name": "全部地图" if s["map"] == "all" else map_rotation.zh_map(s["map"]), "games": s["games"],
                    "on": s is scope, "url": link(m=s["map"])} for s in region["scopes"]]
    out["boards"] = [{"key": key, "label": b["label"], "on": key == board_key, "url": link(b=key)} for key, b in WEEKLY_BOARDS.items()]
    out["board"] = {"key": board_key, "label": board["label"], "week": out["weeks"][feed["weeks"].index(week)]["label"],
                    "map": next(m["name"] for m in out["maps"] if m["on"]), "live": week["live"]}
    out["scope_games"] = scope["games"]

    rows = list(scope[board_key])
    if board_key != "legends":
        out["minimum"] = feed["minimum"]["all" if scope["map"] == "all" else "map"]
        kept = [r for r in rows if (r.get("games") or 0) >= out["minimum"]]
        out["hidden"] = len(rows) - len(kept)
        rows = kept
    present = [r for r in rows if r.get(sort) is not None]
    present.sort(key=lambda r: (r[sort], -(r.get("games") or r.get("picks") or 0)), reverse=(order == "desc"))
    rows = present + [r for r in rows if r.get(sort) is None]
    top = max((r[sort] for r in present), default=0) or 0
    for key, label, kind, low in board["cols"]:
        on = key == sort
        flip = "asc" if order == "desc" else "desc"
        out["cols"].append({"key": key, "label": label, "on": on, "aria": ("ascending" if order == "asc" else "descending") if on else None,
                            "arrow": order if on else None, "url": link(s=key, o=flip if on else ("asc" if low else "desc"))})
    for i, r in enumerate(rows, 1):
        cells = []
        for key, label, kind, low in board["cols"]:
            value = r.get(key)
            bar = round(value / top * 100) if key == sort and not low and top and value is not None else None
            cells.append({"text": number_text(value, kind), "on": key == sort, "bar": bar})
        row = {"rank": i, "name": r["name"], "cells": cells}
        if board_key == "teams":
            row.update(logo=logos.get(team_key(r["name"])), initial=next((ch for ch in r["name"] if ch.isalnum()), "?").upper())
        elif board_key == "players":
            row["team"] = r.get("team_name") or ""
        else:
            found = legend(r["name"])
            row.update(name=found["zh"], icon=found["icon"])
        out["rows"].append(row)
    return out


@bp.route("/esports/weekly")
def weekly():
    """电竞页的子页「每周总结」（esports_weekly.html）：Eternal 职业训练赛每周的队伍、选手、英雄榜。打开时下载一次
    （scrims_data.get(kind="weekly")，60 秒内不重下），不在后台下载。选周、地图、榜和排序都写在网址里（weekly_view）。"""
    now = datetime.now().astimezone()
    got = scrims_data.get(kind="weekly")
    if got["error"]:
        log.info("每周总结：没下载到（%s）%s", got["error"], "，先用上次存下的" if got["feed"] else "")
    return render_template("esports_weekly.html", **weekly_view(got, team_logos(), request.args, now))


@bp.get("/esports/live")
def live():
    """正在进行的每场赛事有几位选手在播，和主播名单里每一位在不在播：
    {"events": {赛事 id: {"live": 在播, "total": 名单里几位, "unknown": 没查到的}},
     "streamers": {主播 id: {"state", "loop", "title", "avatar", "since"}}, "checked": 查的时间}。"""
    data = esports_data.cached()
    data = data["data"] if data else None
    events = esports_data.groups(data)["live"] if data else []
    rosters = {event["id"]: esports_data.streaming(esports_data.event_players(data, event)) for event in events}  # 不开直播的不数
    streamers = esports_data.streamers(data)
    everyone = list({p["id"]: p for players in [*rosters.values(), streamers] for p in players}.values())
    found = players_status(everyone) if everyone else {}
    out = {}
    for event_id, players in rosters.items():
        states = [found[p["id"]]["state"] for p in players]
        out[event_id] = {"live": states.count(live_status.LIVE), "total": len(players),
                         "unknown": states.count(live_status.ERROR)}
    # checked：这些状态是什么时候查的（60 秒内再问用的是上次的，时间也是上次的）
    return jsonify(events=out, checked=_status["at"] if everyone else time.time(), streamers={s["id"]: status_view(found[s["id"]]) for s in streamers})


def status_view(got):
    """一个直播间的开播状态里给页面的那几项（头像只要 https 的）。unreachable：连不上这个平台（现在只有 Twitch），
    页面据此写"连不上"、名单上方说一句"在国内要能访问国外网站"。"""
    return {"state": got["state"], "loop": got["loop"], "title": got["title"], "since": got["since"],
            "avatar": safe_image(got["avatar"]), "unreachable": bool(got.get("unreachable"))}


def watch_page_data(data, members, selected, status_url):
    """看直播页里的脚本要的东西（赛事的和主播的一样）。"""
    proxy = watch_proxy.view()
    return {"players": members, "platforms": data["platforms"], "selected": selected,
            "status_url": status_url, "game_url": url_for("esports.game"),
            "mpegts_url": url_for("static", filename="vendor/mpegts.js"), "token": current_app.config["TOKEN"],
            "failed_url": url_for("esports.play_failed", player_id="_").rsplit("/", 1)[0] + "/",  # 后面接选手 id
            "follow": follow_config(data),  # 关注（星星按钮、名单最上面"我关注的"一组）
            "proxy": {"enabled": proxy["enabled"], "valid": proxy["valid"], "display": proxy["display"],
                      "settings_url": url_for("settings.page") + "#h-follow"},
            # 要登录才能看高画质的平台：现在登录着没有（打开页面时隔 6 小时向平台核对一次）、登录用的三个接口
            "accounts": {key: module.account(check=True) for key, module in {**LOGINS, **WINDOW_LOGINS}.items()},
            # window：登录是可选的、在另开的小窗口里登录（斗鱼）；没有这一项的是扫码登录、登录了才用 Evo 自己的播放器（B站）
            "login": {**{key: {step: url_for(f"esports.login_{step}", platform=key) for step in ("start", "poll", "logout")}
                         for key in LOGINS},
                      **{key: {"window": True, "state": url_for("esports.login_state", platform=key),
                               "logout": url_for("esports.login_logout", platform=key)} for key in WINDOW_LOGINS}}}


@bp.route("/esports/streamers")
def streamers():
    """主播的看直播页：和赛事的看直播页是同一个页面，右边不分队伍，只有一列主播（在播的排前面）。"""
    data = esports_data.get()["data"]
    members = [member(s, s.get("team", "")) for s in esports_data.streamers(data)]  # 选手带着队名，另外加的主播没有队
    if not members:
        flash("现在没有主播名单。", "error")
        return redirect(url_for("esports.page"))
    ids = {m["id"] for m in members}
    wanted = request.args.get("p")
    selected = wanted if wanted in ids else None
    return render_template(
        "esports_watch.html", solo=True, noun="主播", teams=[], team_count=len(members), total=len(members), selected=selected,
        event={"name": "主播", "stage": "", "state": None, "mark": None}, members=members, rec=recommend_config(),
        page_data={**watch_page_data(data, members, selected, url_for("esports.streamers_status")), "solo": True, "noun": "主播"})


@bp.get("/esports/streamers/status")
def streamers_status():
    """主播名单里每一位现在在不在播（和 /esports/<赛事>/status 一样的格式）。名单没有了回 404。"""
    data = esports_data.get(fresh=WATCH_DATA_SECONDS)["data"]
    streamers = esports_data.streamers(data)
    if not streamers:
        return jsonify(error="gone"), 404
    found = players_status(streamers, _status_age())
    return jsonify(checked=time.time(), platforms=data["platforms"],
                   players={pid: status_view(got) for pid, got in found.items()})


def _status_age():
    """看直播页问开播状态时，多久以内查过的可以直接用。网址带 retry=1（Twitch 连不上时玩家点了"重试"，2026-11-25）：
    忘掉刚才的"连不上"、不用上次的，马上重查。"""
    if request.args.get("retry") == "1":
        live_status.retry_twitch()
        return 0
    return WATCH_STATUS_SECONDS


@bp.route("/esports/<event_id>/watch")
def watch(event_id):
    data = esports_data.get()["data"]
    event = esports_data.find_event(data, event_id) if data else None
    if event is None:
        flash("没有找到这场赛事，可能已经从赛程里拿掉了。", "error")
        return redirect(url_for("esports.page"))
    teams = roster(data, event)
    ids = {player["id"] for team in teams for player in team["players"] if not player["off"]}  # 能选来看的人
    wanted = request.args.get("p")
    selected = wanted if wanted in ids else None
    return render_template(
        "esports_watch.html", solo=False, noun="选手", event=view(event, datetime.now().astimezone()), teams=teams,
        team_count=sum(not team["main"] for team in teams),  # "全部 N 支"只数队伍，不数主舞台
        total=len(ids), selected=selected,
        page_data={**watch_page_data(data, [player for team in teams for player in team["players"]], selected,
                                     url_for("esports.status", event_id=event["id"])), "solo": False, "noun": "选手"})


@bp.get("/esports/<event_id>/status")
def status(event_id):
    """这场赛事名单里的选手现在在不在播：{"players": {选手 id: {"state", "loop", "title", "avatar", "since"}},
    "platforms": 平台开关, "checked": 查的时间}。没有这场赛事回 404。"""
    data = esports_data.get(fresh=WATCH_DATA_SECONDS)["data"]
    event = esports_data.find_event(data, event_id) if data else None
    if event is None:
        return jsonify(error="gone"), 404
    # 主舞台的直播间也查；不开直播的选手不查
    players = esports_data.event_main(data, event) + esports_data.streaming(esports_data.event_players(data, event))
    found = players_status(players, _status_age()) if players else {}
    return jsonify(checked=time.time(), platforms=data["platforms"],
                   players={pid: status_view(got) for pid, got in found.items()})


@bp.get("/esports/game")
def game():
    """Apex 有没有在运行（只看进程名，game_detect.py）：看直播页据此显示"可能让游戏掉帧"的提示条。"""
    return jsonify(running=game_detect.game_running())


def _player(player_id):
    """名单里的这位选手和现在的赛事数据；不能用 Evo 自己的播放器播（不在名单里、平台不支持、平台开关关了）返回 None。"""
    saved = esports_data.cached()
    data = saved["data"] if saved else None
    player = esports_data.find_stream(data, player_id) if data else None  # 名单里的选手，或者主舞台的一路
    if player is None or player["platform"] not in PLAYERS or data["platforms"].get(player["platform"]) is False:
        return None
    login = LOGINS.get(player["platform"])
    if login is not None and not login.account()["logged_in"]:
        return None  # 没登录：Evo 不碰这个平台的视频地址，页面用官方嵌入播放器
    return player


def _slot():
    """网址里的 s（多屏同看的第几格，"0"–"3"）；没写、写得不对当作第一格。"""
    wanted = request.args.get("s", "0")
    return wanted if wanted in SLOTS else SLOTS[0]


def _valid_token():
    return secrets.compare_digest(str(request.args.get("t") or "").encode(), current_app.config["TOKEN"].encode())


def _rate():
    """网址里的 q（清晰度的编号或档名）；没写、写得不对是 None（没选过：由取地址的模块定要哪一档）。"""
    wanted = request.args.get("q", "")
    return wanted if RATE_RE.fullmatch(wanted) else None


@bp.get("/esports/play/<player_id>")
def play(player_id):
    """看直播页开播前问的：{"ok": True, "qualities": [{"id", "name"}], "applied": 实际给的那一档, "stream": 播放地址,
    "kind": 播放器按哪种放（"flv" / "mpegts"）, "logged": 这次是不是带着玩家在这个平台的登录要到的（斗鱼）}；
    取不到是 {"ok": False, "reason": "upstream", "detail": 原因}；Twitch 连不上（在国内要能访问国外网站）是
    {"ok": False, "reason": "unreachable", "detail": 原因}。不能在窗口里播的选手回 404。"""
    if not _valid_token():
        abort(403)
    player = _player(player_id)
    if player is None:
        return jsonify(ok=False, reason="unsupported"), 404
    module = PLAYERS[player["platform"]]
    try:
        found = module.resolve(player["room"], _rate())
    except Exception as e:  # noqa: BLE001  平台那边的各种错：页面显示退路
        log.info("看直播：%s 房间 %s 没取到地址：%s", player["platform"], player["room"], e)
        reason = "unreachable" if getattr(e, "unreachable", False) else "upstream"
        return jsonify(ok=False, reason=reason, detail=str(e))
    if getattr(module, "DIRECT", False):  # 页面直接连平台的视频服务器
        return jsonify(ok=True, qualities=found["qualities"], applied=found["rate"], stream=found["url"], kind="flv")
    module.remember(player["room"], found["rate"], found)  # 紧接着播放器来连时直接用，不再问一遍
    return jsonify(ok=True, qualities=found["qualities"], applied=found["rate"], kind=found.get("kind", "flv"),
                   logged=bool(found.get("logged")),
                   stream=url_for("esports.stream", player_id=player_id, q=found["rate"], s=_slot(), t=current_app.config["TOKEN"]))


@bp.get("/esports/danmaku/<player_id>")
def danmaku_info(player_id):
    """页面连弹幕要的东西（danmaku.py；连接是页面自己直接连平台，只看不发）：{"ok": True, "platform", "url", "room"}。
    这个平台的弹幕没做、不能在窗口里播的选手回 404；平台那边没问到是 {"ok": False, "detail": 原因}。"""
    player = _player(player_id)
    if player is None or not danmaku.supported(player["platform"]):
        return jsonify(ok=False, reason="unsupported"), 404
    try:
        found = danmaku.info(player["platform"], player["room"])
    except Exception as e:  # noqa: BLE001  平台那边的各种错：页面就不显示弹幕
        log.info("看直播：%s 房间 %s 的弹幕没问到：%s", player["platform"], player["room"], e)
        return jsonify(ok=False, reason="upstream", detail=str(e))
    if found is None:
        return jsonify(ok=False, reason="unsupported"), 404
    if found["platform"] == "douyin" or (found["platform"] == "twitch" and watch_proxy.uses_proxy("twitch")):
        # 抖音（页面带不了 Cookie/来源页）或开启独立代理时的 Twitch（不改系统代理）：由 Evo 后台连弹幕再转给页面
        found = {**found, "feed": url_for("esports.danmaku_feed", player_id=player_id, s=_slot(), t=current_app.config["TOKEN"])}
    return jsonify(ok=True, **found)


@bp.get("/esports/danmaku-feed/<player_id>")
def danmaku_feed(player_id):
    """后台转发弹幕（抖音 douyin_chat.py，或开启直播独立代理时的 Twitch twitch_chat.py）：
    把弹幕一条条转给页面（text/event-stream，每条是 {"text": 内容}，可选带 "color"）。
    要带面板的口令（别的网页不能让 Evo 去连平台）；每一格一次只转一路。页面断开就跟着断开平台。连不上回 502 和原因。"""
    if not _valid_token():
        abort(403)
    player = _player(player_id)
    if player is None:
        abort(404)
    platform = player["platform"]
    if platform == "douyin" and danmaku.supported("douyin"):
        opener_cls = douyin_chat.Feed
    elif platform == "twitch" and watch_proxy.uses_proxy("twitch") and danmaku.supported("twitch"):
        opener_cls = twitch_chat.Feed
    else:
        abort(404)
    try:
        feed = opener_cls(player["room"])
    except Exception as e:  # noqa: BLE001  没开播、代理不可用、连不上、被拒绝：页面就不显示弹幕
        log.info("看直播：%s 房间 %s 的弹幕没连上：%s", platform, player["room"], e)
        reason = "unreachable" if platform == "twitch" and watch_proxy.uses_proxy("twitch") else "upstream"
        return jsonify(ok=False, reason=reason, detail=str(e)), 502
    slot = _slot()
    with _playing_lock:
        old, _chats[slot] = _chats.get(slot), feed
    if old is not None:
        old.close()
    room = player["room"]

    def events():
        yield ": ok\n\n"
        quiet = time.monotonic()
        try:
            for batch in feed.texts():
                for item in batch[:20]:  # 一次最多转 20 条：再多页面也显示不下
                    payload = item if isinstance(item, dict) else {"text": item}
                    yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                if batch:
                    quiet = time.monotonic()
                elif time.monotonic() - quiet > 15:  # 没有弹幕时隔一会儿发一行空的：页面走了这里才发现得了
                    quiet = time.monotonic()
                    yield ": keep\n\n"
        except (douyin_chat.ChatError, twitch_chat.ChatError) as e:
            log.info("看直播：%s 房间 %s 的弹幕断了：%s", platform, room, e)

    log.info("看直播：开始转 %s 房间 %s 的弹幕", platform, room)
    return Response(events(), mimetype="text/event-stream", headers={"Cache-Control": "no-store"})


@bp.post("/esports/play-failed/<player_id>")
def play_failed(player_id):
    """页面里的播放器没播成时告诉后台一声，只为了写进运行记录（玩家反馈"播不了"时好查；不联网）。"""
    player = _player(player_id)
    if player is not None:
        reason = " ".join(str(request.form.get("reason") or "").split())[:200]
        log.info("看直播：页面里没播成 %s 房间 %s：%s", player["platform"], player["room"], reason)
    return jsonify(ok=True)


@bp.get("/esports/stream/<player_id>")
def stream(player_id):
    """本机中转：把平台的视频转给页面里的播放器（斗鱼的 FLV：flv_relay.py；B站：HLS 接成一条 TS 流，hls_relay.py，
    没有 HLS 才是 FLV）。要带面板的口令（别的网页不能让 Evo 去连平台）。
    每一格（网址里的 s，多屏同看最多 4 格）一次只播一路：这一格开新的一路就停掉它上一路，别的格子不动。
    取不到地址、连不上、不是 H.264 回 502 和原因，页面显示退路。"""
    if not _valid_token():
        abort(403)
    player = _player(player_id)
    if player is None or getattr(PLAYERS[player["platform"]], "DIRECT", False):
        abort(404)
    module, rate, first = PLAYERS[player["platform"]], _rate(), [True]

    def open_segment():
        body, found = module.open_segment(player["room"], rate, reuse=first[0])
        first[0] = False
        return body, found["ttl"]

    def on_event(text):
        log.info("看直播：%s 房间 %s %s", player["platform"], player["room"], text)

    if hasattr(module, "open_relay"):  # 这个平台自己决定怎么接（B站：有 HLS 接 HLS；Twitch：接 HLS）
        try:
            relay = module.open_relay(player["room"], rate, on_event=on_event)
        except Exception as e:  # noqa: BLE001  取地址出的各种错
            log.info("看直播：%s 房间 %s 没取到地址：%s", player["platform"], player["room"], e)
            reason = "unreachable" if getattr(e, "unreachable", False) else "upstream"
            return jsonify(ok=False, reason=reason, detail=str(e)), 502
    else:
        relay = flv_relay.Relay(open_segment, lead=live_status.PLATFORMS[player["platform"]].get("renew_lead", 5), on_event=on_event)
    slot = _slot()
    with _playing_lock:
        old, _playing[slot] = _playing.get(slot), relay
    if old is not None:
        old.close()
    try:
        relay.start()
    except flv_relay.RelayError as e:
        log.info("看直播：%s 房间 %s 播不了：%s", player["platform"], player["room"], e)
        reason = "unreachable" if (player["platform"] == "twitch" and watch_proxy.uses_proxy("twitch") and "代理" in str(e)) else e.code
        return jsonify(ok=False, reason=reason, detail=str(e)), 502
    mimetype = getattr(relay, "mimetype", "video/x-flv")
    mimetype = getattr(relay, "mimetype", mimetype)  # B站：接上以后才知道是 FLV 还是 TS
    log.info("看直播：开始中转 %s 房间 %s（清晰度 %s，%s%s）", player["platform"], player["room"], rate, mimetype,
             "" if slot == SLOTS[0] else f"，第 {int(slot) + 1} 格")
    return Response(relay.stream(), mimetype=mimetype, headers={"Cache-Control": "no-store"})


@bp.post("/esports/login/<platform>/start")
def login_start(platform):
    """要一个登录二维码：{"ok": True, "key": 问状态用的, "svg": 画好的二维码}；没要到是 {"ok": False, "detail": 原因}。"""
    module = LOGINS.get(platform)
    if module is None:
        abort(404)
    try:
        found = module.start()
        return jsonify(ok=True, key=found["key"], svg=qr.svg(found["url"]))
    except Exception as e:  # noqa: BLE001  平台那边的各种错、二维码的内容太长画不下：页面说没要到
        log.info("看直播：%s 没要到登录二维码：%s", platform, e)
        return jsonify(ok=False, detail=str(e))


@bp.post("/esports/login/<platform>/poll")
def login_poll(platform):
    """扫了没有：{"state": "waiting" / "scanned" / "expired" / "ok" / "error", "name": 登录好了时的昵称}。
    登录好了由管登录的模块存下来（加密）；登录信息不回给页面，也不写进日志。"""
    module = LOGINS.get(platform)
    if module is None:
        abort(404)
    try:
        found = module.poll(request.form.get("key", ""))
    except Exception as e:  # noqa: BLE001
        return jsonify(state="error", name="", detail=str(e))
    if found["state"] == "ok":
        log.info("看直播：%s 登录好了", platform)
    return jsonify(state=found["state"], name=found["name"])


@bp.post("/esports/login/<platform>/save")
def login_save(platform):
    """登录窗口（login_window.py，在 Evo 窗口的进程里）登录好了，把平台给的 Cookie 交到这里存起来（表单里的 cookie）。
    要带面板的口令。回 {"ok": 存下了没有}；登录凭证不写进日志、不回给请求的人。"""
    module = WINDOW_LOGINS.get(platform)
    if module is None:
        abort(404)
    found = module.save(request.form.get("cookie", "")[:200_000])
    log.info("看直播：%s %s", platform, "登录好了，登录凭证存在这台电脑上（加密）" if found["ok"] else "登录窗口交来的东西里没有登录凭证，没存")
    return jsonify(ok=found["ok"])


@bp.get("/esports/login/<platform>/state")
def login_state(platform):
    """这个平台现在登录着没有：{"logged_in", "name"}（页面等登录窗口时隔两秒问一次）。"""
    module = WINDOW_LOGINS.get(platform) or LOGINS.get(platform)
    if module is None:
        abort(404)
    return jsonify(module.account())


@bp.post("/esports/login/<platform>/logout")
def login_logout(platform):
    """退出登录：删掉本机存的；B站还会告诉平台让这次登录失效（斗鱼只删本机的）。"""
    module = LOGINS.get(platform) or WINDOW_LOGINS.get(platform)
    if module is None:
        abort(404)
    told = module.logout()
    log.info("看直播：%s 退出登录（平台那边%s）", platform, "也退出了" if told else "没告诉成，本机的已经删掉")
    return jsonify(ok=True)

