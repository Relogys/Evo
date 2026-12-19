"""云同步（cloud_sync.py、二维码 qr.py、账户页"微信小程序"一块 panel_cloud.py）。不联网：云开发的匿名登录和
云函数 pc 由本机的小服务器冒充，绝不连真正的云端。

- 二维码：版本 1–10 画出来的码，OpenCV 自带的识别器都读得回原文（中文也行）；绑定用的网址里有绑定码
- 没绑定：一个请求都不发
- 绑定：要绑定码、画二维码；云端说绑好了才算；记下绑定前最新的局号，没回答之前只传绑定以后的
- 上传：只传说好的项（队友传名字和 ID，用户决定；不传截图位置）；没读出来的项是空的；一次最多 20 局，多的分几次；
  没有变化不联网；改过的局、删掉的局、账号变了都再传；连不上、云端拒绝时不算传过，下次再传
- 在手机上解绑（云端回 not_bound）：这边也改成没绑定，不再传；重新绑定时全部重新传
- 令牌：登录一次用到过期；令牌失效（401）时重新登录再试一次
- 账户页（2026-12-01 从设置页挪过来，设置页不再有这一栏）：没绑定时"绑定微信"、绑定对话框（5 分钟内再打开用回同一个码；自己画的二维码提醒要在小程序里扫）；
  绑定了显示时间、上次同步、"立即同步""解绑…"；没回答时在这一块接着问；
  解绑时选要不要删云端的数据；看演示数据时不能绑定；没带口令被拒

运行：python tests/test_cloud_sync.py
"""

import http.server
import json
import os
import threading
import time

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import cv2
import numpy as np

import app_settings
import cloud_sync
import panel_app
import panel_cloud
import qr
import storage
import telemetry

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连
KEYS = (cloud_sync.DEVICE_KEY, cloud_sync.BOUND_KEY, cloud_sync.BOUND_AT_KEY, cloud_sync.FROM_KEY, cloud_sync.OLD_KEY,
        cloud_sync.LAST_KEY)
MATCH_KEYS = {"match_id", "started_at", "ended_at", "player_name", "player_key", "mode", "map", "legend", "placement",
              "squad_kills", "kills", "assists", "knockdowns", "participation", "damage", "survival_time", "revives",
              "respawns", "rp_delta", "rp_source", "rank_tier", "rank_division", "rank_progress", "rank_name",
              "rank_score", "needs_review", "review_note", "no_summary", "kills_counted", "edited", "app_version",
              "mates"}


class Cloud:
    """冒充的云端：匿名登录 + 云函数 pc（和派圈助手仓库的 cloudfunctions/evo_pc 一样回答）。"""
    bound = False
    codes = []
    matches, lobby, accounts, deleted = {}, {}, None, []
    calls = []  # (action, 内容)
    signins = 0
    status = 200
    expire_next = False  # 下一次调云函数时回 401（令牌失效）
    image = None  # 码池里有小程序码时，bind_code 一起回（PNG 的 base64）

    @classmethod
    def reset(cls):
        cls.bound, cls.codes, cls.matches, cls.lobby, cls.accounts, cls.deleted = False, [], {}, {}, None, []
        cls.calls, cls.signins, cls.status, cls.expire_next, cls.image = [], 0, 200, False, None


class Handler(http.server.BaseHTTPRequestHandler):
    def reply(self, code, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8"))
        if self.path == "/auth/v1/signin/anonymously":
            Cloud.signins += 1
            device = self.headers.get("x-device-id")
            return self.reply(200, {"token_type": "Bearer", "access_token": f"token-{device}-{Cloud.signins}",
                                    "expires_in": 7200, "sub": f"uid-{device}"})
        if self.path != f"/v1/functions/{cloud_sync.FUNCTION}":  # 电脑调的云函数（2026-10-27 起是派圈助手的 evo_pc）
            return self.reply(404, {})
        if not (self.headers.get("Authorization") or "").startswith("Bearer token-"):
            return self.reply(401, {"code": "MISSING_CREDENTIALS"})
        if Cloud.expire_next:
            Cloud.expire_next = False
            return self.reply(401, {"code": "INVALID_ACCESS_TOKEN"})
        Cloud.calls.append((body.get("action"), body))
        if Cloud.status != 200:
            return self.reply(Cloud.status, {"code": "SERVER"})
        action = body.get("action")
        if action == "hello":
            return self.reply(200, {"ok": True, "bound": Cloud.bound})
        if action == "bind_code":
            Cloud.codes.append(f"CODE{len(Cloud.codes) + 1:06d}")
            return self.reply(200, {"ok": True, "code": Cloud.codes[-1], "expires_in": 300, "image": Cloud.image})
        if action == "upload":
            if not Cloud.bound:
                return self.reply(200, {"ok": False, "error": "not_bound", "message": "这台电脑还没有绑定微信"})
            if len(body["matches"]) > 20 or len(body["lobby"]) > 100 or len(body["deleted"]) > 100:
                return self.reply(200, {"ok": False, "error": "bad_request", "message": "一次传得太多"})
            for m in body["matches"]:
                Cloud.matches[m["match_id"]] = m
            for r in body["lobby"]:
                Cloud.lobby[r["reading_id"]] = r
            for match_id in body["deleted"]:
                Cloud.matches.pop(match_id, None)
                Cloud.deleted.append(match_id)
            if "accounts" in body:
                Cloud.accounts = {"accounts": body["accounts"], "bounds": body["bounds"]}
            return self.reply(200, {"ok": True})
        if action == "unbind":  # 同云函数 evo_pc：2026-11-11 起解绑一律删数据
            Cloud.bound = False
            Cloud.matches, Cloud.lobby, Cloud.accounts = {}, {}, None
            return self.reply(200, {"ok": True, "deleted": True})
        return self.reply(200, {"ok": False, "error": "bad_request"})

    def log_message(self, *_args):
        pass


def start_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def add_match(conn, ended_at, **extra):
    match = {"ended_at": ended_at, "player_name": "测试 玩家甲", "mode": "ranked", "map": "世界边缘", "legend": "恶灵",
             "placement": 3, "kills": 4, "assists": 1, "knockdowns": 5, "participation": 2, "damage": 1234,
             "rp_delta": 56, "rp_source": "经验值页", "rank_tier": "钻石", "rank_division": "II", "rank_progress": 868,
             "needs_review": 0, "review_note": None, "evidence_path": "captures/live/x/01.png", **extra}
    match_id = storage.insert_match(conn, match)
    storage.save_teammates(conn, match_id, [
        {"slot": "left", "name": "队友名字乙", "player_id": "0123456789", "legend": "命脉", "kills": 2, "damage": 800},
        {"slot": "right", "name": "另一个队友", "player_id": "987", "legend": None}])
    return match_id


def uploads():
    return [body for action, body in Cloud.calls if action == "upload"]


def decode(m, scale=6, border=4):
    n = len(m)
    img = np.full(((n + 2 * border) * scale,) * 2, 255, np.uint8)
    for r, row in enumerate(m):
        for c, dark in enumerate(row):
            if dark:
                img[(r + border) * scale:(r + border + 1) * scale, (c + border) * scale:(c + border + 1) * scale] = 0
    return cv2.QRCodeDetector().detectAndDecode(img)[0]


def qr_checks():
    out = {}
    texts = ["A", cloud_sync.BIND_URL.format(code="UX3TKZ8V7K"), "绑定 Evo 测试 1234", "x" * 60, "y" * 100,
             "z" * 120, "q" * 150, "w" * 175, "e" * 213]
    sizes = {len(qr.matrix(t)) for t in texts}
    out["二维码：版本 1–10 画出来都读得回原文（中文也行）"] = (
        all(decode(qr.matrix(t)) == t for t in texts) and sizes >= {21, 29, 57})
    try:
        qr.matrix("e" * 214)
        out["太长时报错，不画一个读不出来的码"] = False
    except ValueError:
        out["太长时报错，不画一个读不出来的码"] = True
    svg = qr.svg("hi")
    out["SVG：白底、黑块、四周留白"] = svg.startswith("<svg") and 'fill="#fff"' in svg and 'viewBox="0 0 29 29"' in svg
    return out


def sync_checks(conn):
    out = {}
    Cloud.reset()
    for key in KEYS:
        app_settings.set_value(key, None)
    cloud_sync.SENT_PATH.unlink(missing_ok=True)
    before = [add_match(conn, f"2026-10-20 2{i}:00:00") for i in range(3)]
    storage.save_lobby(conn, {"read_at": "2026-10-20 23:30:00", "player_name": "测试 玩家甲", "rank_tier": "钻石",
                              "rank_division": "II", "rank_progress": 900, "score": 14900})

    out["没绑定：不上传，一个请求都没有"] = cloud_sync.sync() is None and not Cloud.calls and Cloud.signins == 0

    got = cloud_sync.start_bind()
    out["要绑定码：先登记（hello）再要码，画成二维码，二维码里是带绑定码的网址"] = (
        [a for a, _ in Cloud.calls] == ["hello", "bind_code"] and got["code"] == "CODE000001"
        and got["url"] == "https://evotracker.cn/bind?c=CODE000001" and got["svg"].startswith("<svg")
        and decode(qr.matrix(got["url"])) == got["url"])
    out["设备编号：随机生成、存在设置里；登录一次，令牌一直用"] = (
        len(app_settings.get(cloud_sync.DEVICE_KEY) or "") >= 30 and Cloud.signins == 1)
    out["云端还没绑好：不算绑定"] = cloud_sync.check_bind() == {"bound": False} and not cloud_sync.bound()

    Cloud.bound = True
    checked = cloud_sync.check_bind()
    out["云端绑好了：这边记下绑定，回绑定前记录的局数"] = (
        checked == {"bound": True, "old_count": 3} and cloud_sync.bound()
        and app_settings.get(cloud_sync.FROM_KEY) == {"match": before[-1], "reading": 1})
    status = cloud_sync.status()
    out["状态：绑定了、还没回答、3 局绑定前的"] = status["bound"] and status["old"] is None and status["old_count"] == 3

    first = add_match(conn, "2026-10-21 20:00:00", legend=None, damage=None, needs_review=1,
                      review_note="名次：没读到（OCR 原文：无）")
    storage.save_lobby(conn, {"read_at": "2026-10-21 20:30:00", "player_name": "测试玩家甲", "rank_tier": "钻石",
                              "rank_division": "II", "rank_progress": 950, "score": 14950})
    Cloud.calls.clear()
    result = cloud_sync.sync()
    out["还没回答：只传绑定以后的 1 局、1 次大厅读数，连同账号"] = (
        result["ok"] and result["matches"] == 1 and result["lobby"] == 1 and list(Cloud.matches) == [first]
        and list(Cloud.lobby) == [2] and Cloud.accounts is not None and len(uploads()) == 1)
    m = Cloud.matches[first]
    out["只传说好的项，没有截图位置"] = set(m) == MATCH_KEYS and "evidence_path" not in json.dumps(uploads())
    out["队友传名字、ID、传奇和数据（用户决定）"] = (
        m["mates"][0]["name"] == "队友名字乙" and m["mates"][0]["player_id"] == "0123456789"
        and m["mates"][0]["legend"] == "命脉" and m["mates"][0]["damage"] == 800 and len(m["mates"]) == 2)
    out["没读出来的项是空的（不当作 0）；待确认和原因照样传"] = (
        m["legend"] is None and m["damage"] is None and m["needs_review"] is True and "名次" in m["review_note"])
    out["算好的：段位名、换算的分数、比较用的名字（去掉空格）"] = (
        m["rank_name"] == "钻石 II" and isinstance(m["rank_score"], int) and m["player_key"] == "测试玩家甲")
    out["账号：名字归到账号，带上段位分数线（画走势图用）"] = (
        Cloud.accounts["accounts"] and "测试玩家甲" in Cloud.accounts["accounts"][0]["keys"]
        and any(name == "钻石 II" for _, name in Cloud.accounts["bounds"]))
    out["上次同步记进设置"] = app_settings.get(cloud_sync.LAST_KEY)["matches"] == 1

    Cloud.calls.clear()
    out["没有变化：不联网"] = cloud_sync.sync()["matches"] == 0 and not Cloud.calls

    # 武器（2026-11-15，小程序首页「最常用武器」）：和匿名统计一样只算第一次拿到武器 1 分钟以后的，取整秒
    after = telemetry.COUNT_AFTER
    armed = add_match(conn, "2026-10-21 21:00:00")
    storage.save_weapon_holds(conn, armed, [("r99", 0, after - 5), ("r301", after - 5, after + 100.4),
                                            ("wingman", after + 100.4, after + 160)])
    unarmed = add_match(conn, "2026-10-21 22:00:00")
    storage.save_weapon_holds(conn, unarmed, [("r99", 0, after - 1)])  # 记下了武器，但 1 分钟以后一秒都没有
    Cloud.calls.clear()
    cloud_sync.sync()
    out["武器：每把拿在手上几秒（1 分钟以前的不算），只多这一项"] = (
        Cloud.matches[armed]["weapons"] == {"r301": 100, "wingman": 60}
        and set(Cloud.matches[armed]) == MATCH_KEYS | {"weapons"})
    out["记下了武器但 1 分钟以后没拿：空的 {}；没记下武器的局不带这一项（老的局摘要不变，不重传）"] = (
        Cloud.matches[unarmed]["weapons"] == {} and "weapons" not in Cloud.matches[first]
        and [m["match_id"] for b in uploads() for m in b["matches"]] == [armed, unarmed])

    cloud_sync.choose_old(True)
    many = [add_match(conn, f"2026-10-22 1{i // 60}:{i % 60:02d}:00") for i in range(40)]
    Cloud.calls.clear()
    result = cloud_sync.sync()
    sizes = [len(b["matches"]) for b in uploads()]
    out["回答了要传：绑定前的 3 局也传，43 局分 3 次（20、20、3），大厅读数跟第一次走"] = (
        result["ok"] and result["matches"] == 43 and sizes == [20, 20, 3] and set(before) <= set(Cloud.matches)
        and result["lobby"] == 1 and 1 in Cloud.lobby)

    storage.update_match(conn, first, {"damage": 1500})
    Cloud.calls.clear()
    cloud_sync.sync()
    out["改过的局再传一次（云端覆盖），别的不重传"] = (
        [m["match_id"] for b in uploads() for m in b["matches"]] == [first] and Cloud.matches[first]["damage"] == 1500)

    storage.delete_match(conn, many[0])
    Cloud.calls.clear()
    result = cloud_sync.sync()
    out["电脑上删掉的局：云端也删"] = result["deleted"] == 1 and many[0] not in Cloud.matches and Cloud.deleted == [many[0]]

    # 连不上、云端拒绝：不算传过，下次再传
    new = add_match(conn, "2026-10-23 20:00:00")
    Cloud.status = 500
    result = cloud_sync.sync()
    out["云端拒绝：记下没传上和原因，不算传过"] = (
        not result["ok"] and "拒绝" in result["error"] and app_settings.get(cloud_sync.LAST_KEY)["ok"] is False)
    Cloud.status = 200
    url, cloud_sync.CLOUD_URL = cloud_sync.CLOUD_URL, "http://127.0.0.1:9"  # 没有服务器的端口
    cloud_sync._token["value"] = None
    result = cloud_sync.sync()
    out["连不上：不报错，写明连不上"] = not result["ok"] and "连不上" in result["error"]
    cloud_sync.CLOUD_URL = url
    result = cloud_sync.sync()
    out["又连上了：刚才没传上的那局传了"] = result["ok"] and new in Cloud.matches

    # 令牌失效：重新登录再试一次
    signins = Cloud.signins
    Cloud.expire_next = True
    storage.update_match(conn, new, {"kills": 9})
    result = cloud_sync.sync()
    out["令牌失效（401）：重新登录再试一次，照样传上"] = (
        result["ok"] and Cloud.signins == signins + 1 and Cloud.matches[new]["kills"] == 9)

    # 在手机上解绑了：云端回 not_bound
    Cloud.bound = False
    storage.update_match(conn, new, {"kills": 10})
    result = cloud_sync.sync()
    out["在手机上解绑：这边也改成没绑定，不再传"] = (
        not result["ok"] and "解绑" in result["error"] and not cloud_sync.bound()
        and not cloud_sync.SENT_PATH.exists())
    Cloud.calls.clear()
    out["解绑以后：一个请求都不发"] = cloud_sync.sync() is None and not Cloud.calls

    # 重新绑定：全部重新传（云端的可能已经删了）
    Cloud.bound, Cloud.matches = True, {}
    out["重新绑定：又问一次绑定前的局"] = cloud_sync.check_bind()["old_count"] == conn.execute(
        "SELECT COUNT(*) FROM matches").fetchone()[0]
    cloud_sync.choose_old(True)
    cloud_sync.sync()
    out["回答要传：所有局重新传"] = len(Cloud.matches) == conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]

    # 在手机上解绑、电脑上没有要传的：每 30 分钟问一次云端，也能发现
    Cloud.calls.clear()
    out["还绑着、没东西传、30 分钟内问过：不联网"] = cloud_sync.sync()["ok"] and not Cloud.calls
    Cloud.bound = False
    cloud_sync._hello["at"] = 0
    result = cloud_sync.sync()
    out["手机上解绑、电脑上没东西传：每 30 分钟问一次云端，也会发现"] = (
        not result["ok"] and "解绑" in result["error"] and not cloud_sync.bound()
        and [a for a, _ in Cloud.calls] == ["hello"])
    Cloud.bound = True
    cloud_sync.check_bind()
    cloud_sync.choose_old(True)
    cloud_sync.sync()

    cloud_sync.unbind()
    last = Cloud.calls[-1]
    out["电脑上解绑：告诉云端删数据，这边改成没绑定"] = (
        last[0] == "unbind" and last[1]["delete_data"] is True and not cloud_sync.bound() and not Cloud.matches)
    for match_id in [*before, first, armed, unarmed, *many[1:], new]:
        storage.delete_match(conn, match_id)
    conn.execute("DELETE FROM lobby_readings")
    conn.commit()
    return out


def panel_checks(conn):
    out = {}
    Cloud.reset()
    for key in KEYS:
        app_settings.set_value(key, None)
    cloud_sync.SENT_PATH.unlink(missing_ok=True)
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    fetch = {"X-Evo-Fetch": "1"}

    def card():
        html = " ".join(client.get("/account").get_data(as_text=True).split())
        return html.split('id="cloud"')[1].split("</section>")[0], html

    section, html = card()
    settings = " ".join(client.get("/settings").get_data(as_text=True).split())
    out["微信小程序在账户页左栏最下面（云备份那块后面、游戏账号那一列前面），设置页没有了（2026-12-01 用户要的）"] = (
        html.index('id="cloud"') < html.index('id="h-games"') and 'id="cloud"' not in settings
        and 'id="cloud-bind-btn"' not in settings and 'href="#h-cloud"' not in settings)
    out["账户页（没登录也有）：没绑定时有说明和\"绑定微信\"（用户定的说法：随时查看并且分享自己的战绩）"] = (
        "在手机上看战绩" in section and 'id="cloud-bind-btn"' in section
        and "绑定后，即可在微信小程序「派圈助手」上随时查看并且分享自己的战绩" in section and 'id="cloud-bind-dialog"' in html)
    out["只是打开账户页：不联网"] = not Cloud.calls and Cloud.signins == 0

    panel_cloud._last_bind.update(got=None, until=0.0)
    got = client.post("/cloud/bind", data={"token": token}, headers=fetch).get_json()
    out["点\"绑定微信\"：码池空了，回 Evo 自己画的二维码"] = (
        got["ok"] and got["svg"].startswith("<svg") and got["image"] is None and got["expires_in"] == 300)
    first = got["code"]
    Cloud.image = "iVBORw0KGgoAAAANSUhEUg=="
    got = client.post("/cloud/bind", data={"token": token}, headers=fetch).get_json()
    out["5 分钟内再打开对话框：用回同一个码，不再向云端要（反馈版 #32：每要一次就领走码池里的一张小程序码）"] = (
        got["ok"] and got["code"] == first and 0 < got["expires_in"] <= 300
        and [a for a, _ in Cloud.calls].count("bind_code") == 1)
    panel_cloud._last_bind["until"] = time.time() + panel_cloud.REUSE_LEFT - 1  # 上一个快过期了
    got = client.post("/cloud/bind", data={"token": token}, headers=fetch).get_json()
    out["上一个码快过期了：要新的；码池里有小程序码时回小程序码，不画二维码"] = (
        got["ok"] and got["code"] != first and got["image"] == Cloud.image and got["svg"] is None)
    Cloud.image = None
    out["绑定对话框：两种码各有一段怎么扫（用微信扫一扫 / 在小程序里扫码绑定）"] = (
        'data-howto="wxcode"' in html and "扫一扫" in html and 'data-howto="qr"' in html)
    out["绑定对话框：自己画的二维码提醒微信的扫一扫扫不了，标题跟着码换（反馈版 #32）"] = (
        'class="cloud-warn" data-howto="qr"' in html and "扫不了" in html and "里扫码绑定" in html
        and "用微信扫一扫绑定" in html and "用微信扫码绑定" not in html)
    out["没绑好时问：还没绑定"] = client.post("/cloud/check", data={"token": token}, headers=fetch).get_json() == {
        "ok": True, "bound": False}
    add_match(conn, "2026-10-20 20:00:00")
    Cloud.bound = True
    got = client.post("/cloud/check", data={"token": token}, headers=fetch).get_json()
    out["绑好了：回绑定前记录的局数（对话框接着问要不要传）"] = got == {"ok": True, "bound": True, "old_count": 1}

    section, _ = card()
    out["绑定了：显示绑定时间、\"立即同步\"\"解绑…\"，没回答的问题在这一栏接着问"] = (
        "已绑定微信" in section and "立即同步" in section and 'id="cloud-unbind-btn"' in section
        and "绑定前记录的 <span class=\"num\">1</span> 局要不要也传上去？" in section)

    client.post("/cloud/old", data={"token": token, "upload": "1"}, headers=fetch)
    for _ in range(50):  # 回答以后在后台马上传一次
        if Cloud.matches:
            break
        time.sleep(0.1)
    out["回答要传：设置记下，后台马上传了"] = app_settings.get(cloud_sync.OLD_KEY) is True and len(Cloud.matches) == 1
    for _ in range(50):
        if app_settings.get(cloud_sync.LAST_KEY):
            break
        time.sleep(0.1)
    section, _ = card()
    out["上次同步：写传了几局"] = "上次同步：" in section and "传了 1 局" in section and "要不要也传上去" not in section

    out["打开账户页时问一次：还绑着"] = client.post("/cloud/refresh", data={"token": token}, headers=fetch).get_json() == {
        "ok": True, "bound": True}
    Cloud.bound = False
    got = client.post("/cloud/refresh", data={"token": token}, headers=fetch).get_json()
    out["打开账户页时问一次：在手机上解绑了，这边改成没绑定（页面重新打开）"] = (
        got == {"ok": True, "bound": False} and not cloud_sync.bound() and "绑定微信" in card()[0])
    Cloud.bound = True
    client.post("/cloud/check", data={"token": token}, headers=fetch)
    out["账户页（绑定了）：打开时在后台问一次"] = "/cloud/refresh" in card()[1]

    Cloud.calls.clear()
    got = client.post("/cloud/sync", data={"token": token})
    page = client.post("/cloud/sync", data={"token": token}, follow_redirects=True).get_data(as_text=True)
    out["立即同步：回到账户页的这一块，提示正在同步"] = (
        got.headers["Location"].endswith("/account#cloud") and "正在同步" in page and 'id="h-acct"' in page)

    unbind_dialog = card()[1].split('id="cloud-unbind-dialog"')[1].split("</dialog>")[0]
    out["解绑对话框：没有\"只解绑、云端留着\"，写明云端的战绩一起删、电脑上的不受影响（2026-11-11 用户决定）"] = (
        "会一起删掉" in unbind_dialog and "电脑上的战绩不受影响" in unbind_dialog
        and "留着" not in unbind_dialog and 'type="radio"' not in unbind_dialog)
    page = client.post("/cloud/unbind", data={"token": token, "delete": "0"}, follow_redirects=True).get_data(as_text=True)
    out["解绑：老页面传 delete=0 也照样删云端的数据，这边改成没绑定"] = (
        "删掉了这台电脑传到云端的数据" in page and not cloud_sync.bound() and not Cloud.matches
        and Cloud.calls[-1][1]["delete_data"] is True)

    panel_app.app.config["DB"] = storage.DB_PATH.with_name("demo.db")
    section, _ = card()
    got = client.post("/cloud/bind", data={"token": token}, headers=fetch).get_json()
    out["看演示数据时：按钮不能点，也要不到绑定码"] = "演示数据" in section and "disabled" in section and not got["ok"]
    panel_app.app.config["DB"] = storage.DB_PATH

    out["没带口令：拒绝"] = (client.post("/cloud/bind").status_code == 403
                         and client.post("/cloud/unbind", data={"delete": "1"}).status_code == 403)
    conn.execute("DELETE FROM teammates")
    conn.execute("DELETE FROM matches")
    conn.commit()
    return out


def batch_query_checks(conn):
    """契约测试：cloud_sync.pending() 查询次数恒为 O(1) 且摘要与单局 match_payload 完全一致"""
    out = {}
    for key in KEYS:
        app_settings.set_value(key, None)
    app_settings.set_value(cloud_sync.OLD_KEY, True)
    after = telemetry.COUNT_AFTER

    def seed(count):
        ids = []
        for i in range(count):
            mid = storage.insert_match(conn, {
                "ended_at": f"2026-10-25 1{i // 60}:{i % 60:02d}:00", "player_name": "测试 玩家甲",
                "mode": "ranked", "map": "世界边缘", "legend": "恶灵", "placement": 3, "kills": 4,
                "assists": 1, "knockdowns": 5, "participation": 2, "damage": 1234, "rp_delta": 56,
                "rp_source": "经验值页", "rank_tier": "钻石", "rank_division": "II", "rank_progress": 868,
                "needs_review": 0, "review_note": None,
            })
            if i % 4 != 3:
                storage.save_teammates(conn, mid, [
                    {"slot": "left", "name": "队友甲", "player_id": "0123", "legend": "命脉", "kills": 2, "damage": 500},
                    {"slot": "right", "name": "队友乙", "player_id": "0456", "legend": None},
                ])
            if i % 3 == 0:
                storage.save_weapon_holds(conn, mid, [("r99", 0.0, after - 5.0), ("r301", after - 5.0, after + 40.0)])
            elif i % 3 == 1:
                storage.save_weapon_holds(conn, mid, [("r99", 0.0, after - 1.0)])
            ids.append(mid)
        return ids

    def measure(sent):
        sqls = []
        conn.set_trace_callback(sqls.append)
        try:
            res = cloud_sync.pending(conn, sent)
        finally:
            conn.set_trace_callback(None)
        return len(sqls), res

    def cleanup():
        conn.execute("DELETE FROM weapon_holds")
        conn.execute("DELETE FROM teammates")
        conn.execute("DELETE FROM matches")
        conn.execute("DELETE FROM lobby_readings")
        conn.commit()

    try:
        cleanup()
        empty_sent = {"m": {}, "l": {}, "a": None}
        ids_5 = seed(5)
        q5, (m5, _, del5, _) = measure(empty_sent)
        expected_5 = []
        for mid in ids_5:
            p = cloud_sync.match_payload(conn, storage.get_match(conn, mid))
            expected_5.append((str(mid), cloud_sync._digest(p), p))

        cleanup()
        ids_40 = seed(40)
        q40, (m40, _, del40, _) = measure(empty_sent)
        expected_40 = []
        for mid in ids_40:
            p = cloud_sync.match_payload(conn, storage.get_match(conn, mid))
            expected_40.append((str(mid), cloud_sync._digest(p), p))

        # 验证已删除局号检测及 first_match > 0 时历史局号边界
        old_keep, old_gone = ids_40[0], ids_40[1]
        storage.delete_match(conn, old_gone)
        app_settings.set_value(cloud_sync.OLD_KEY, False)
        app_settings.set_value(cloud_sync.FROM_KEY, {"match": ids_40[2], "reading": 0})
        sent_with_old = {"m": {str(mid): d for mid, d, _ in expected_40}, "l": {}, "a": None}
        _, (_, _, del_old, _) = measure(sent_with_old)

        by_id = {int(mid): payload for mid, _, payload in m5}
        tri_state_ok = (
            by_id[ids_5[0]].get("weapons") == {"r301": 40}
            and by_id[ids_5[1]].get("weapons") == {}
            and "weapons" not in by_id[ids_5[2]]
        )
        out["批量预加载：pending() SQL 查询次数恒为 O(1)（不超过 6 次且不随局数增长）且摘要与删除检测完全一致"] = (
            q5 <= 6 and q40 <= 6 and q5 == q40
            and m5 == expected_5 and m40 == expected_40
            and del5 == [] and del40 == [] and tri_state_ok
            and del_old == [old_gone] and old_keep not in del_old
        )
    finally:
        cleanup()
        for key in KEYS:
            app_settings.set_value(key, None)
    return out


def idle_fingerprint_guard_checks(conn):
    """契约测试：无变更空闲轮询跳过建连与扫描，写库、改历史开关与删已传记录即时失效快路径"""
    out = {}
    Cloud.reset()
    for key in KEYS:
        app_settings.set_value(key, None)
    cloud_sync.SENT_PATH.unlink(missing_ok=True)
    real_connect = storage.connect
    real_pending = cloud_sync.pending
    counts = {"connect": 0, "pending": 0}

    def counted_connect(*args, **kwargs):
        counts["connect"] += 1
        return real_connect(*args, **kwargs)

    def counted_pending(*args, **kwargs):
        counts["pending"] += 1
        return real_pending(*args, **kwargs)

    def cleanup():
        storage.connect = real_connect
        cloud_sync.pending = real_pending
        conn.execute("DELETE FROM weapon_holds")
        conn.execute("DELETE FROM teammates")
        conn.execute("DELETE FROM matches")
        conn.execute("DELETE FROM lobby_readings")
        conn.commit()
        for key in KEYS:
            app_settings.set_value(key, None)
        cloud_sync.SENT_PATH.unlink(missing_ok=True)

    try:
        cleanup()
        old_id = add_match(conn, "2026-10-26 10:00:00")
        Cloud.bound = True
        cloud_sync.check_bind()
        first_id = add_match(conn, "2026-10-26 11:00:00")
        Cloud.calls.clear()
        first_res = cloud_sync.sync()

        storage.connect = counted_connect
        cloud_sync.pending = counted_pending

        Cloud.calls.clear()
        counts["connect"] = counts["pending"] = 0
        idle_res = cloud_sync.sync()
        idle_ok = (
            first_res["ok"] and first_res["matches"] == 1
            and idle_res["ok"] and idle_res["matches"] == 0
            and counts["connect"] == 0 and counts["pending"] == 0 and not Cloud.calls
        )

        # 真实修改对局字段 快路径立即失效并完成增量上传
        storage.update_match(conn, first_id, {"damage": 2345})
        Cloud.calls.clear()
        counts["connect"] = counts["pending"] = 0
        upd_res = cloud_sync.sync()
        upd_ok = (
            upd_res["ok"] and upd_res["matches"] == 1
            and counts["connect"] >= 1 and counts["pending"] == 1
            and Cloud.matches[first_id]["damage"] == 2345
        )

        # 真实新增对局 快路径立即失效并上传新对局
        new_id = add_match(conn, "2026-10-26 12:00:00")
        Cloud.calls.clear()
        counts["connect"] = counts["pending"] = 0
        ins_res = cloud_sync.sync()
        ins_ok = (
            ins_res["ok"] and ins_res["matches"] == 1
            and counts["connect"] >= 1 and counts["pending"] == 1
            and new_id in Cloud.matches
        )

        # 修改历史上传开关 快路径立即失效并补传绑定前历史局
        cloud_sync.choose_old(True)
        Cloud.calls.clear()
        counts["connect"] = counts["pending"] = 0
        old_res = cloud_sync.sync()
        old_ok = (
            old_res["ok"] and old_res["matches"] == 1
            and counts["connect"] >= 1 and counts["pending"] == 1
            and old_id in Cloud.matches
        )

        # 删除 cloud_sent.json 快路径 fail-closed 失效并重建已传记录
        cloud_sync.SENT_PATH.unlink(missing_ok=True)
        Cloud.calls.clear()
        counts["connect"] = counts["pending"] = 0
        sent_res = cloud_sync.sync()
        sent_ok = (
            sent_res["ok"] and sent_res["matches"] == 3
            and counts["connect"] >= 1 and counts["pending"] == 1
            and cloud_sync.SENT_PATH.exists()
        )

        # 变更全部同步完后再次无变更轮询恢复零建连
        Cloud.calls.clear()
        counts["connect"] = counts["pending"] = 0
        idle_again = cloud_sync.sync()
        idle_again_ok = (
            idle_again["ok"] and counts["connect"] == 0 and counts["pending"] == 0 and not Cloud.calls
        )

        out["空闲指纹守卫：无变更跳过建连与扫描，改局/新局/切历史开关/删记录即时失效"] = (
            idle_ok and upd_ok and ins_ok and old_ok and sent_ok and idle_again_ok
        )
    finally:
        cleanup()
    return out


def idle_heartbeat_and_wal_fallback_checks(conn):
    """契约测试：空闲快路径保留 30 分钟解绑心跳，且检测到 -wal 时 fail-closed 回退全量扫描"""
    out = {}
    Cloud.reset()
    for key in KEYS:
        app_settings.set_value(key, None)
    cloud_sync.SENT_PATH.unlink(missing_ok=True)
    real_connect = storage.connect
    real_pending = cloud_sync.pending
    wal_path = storage.DB_PATH.parent / (storage.DB_PATH.name + "-wal")
    counts = {"connect": 0, "pending": 0}

    def counted_connect(*args, **kwargs):
        counts["connect"] += 1
        return real_connect(*args, **kwargs)

    def counted_pending(*args, **kwargs):
        counts["pending"] += 1
        return real_pending(*args, **kwargs)

    def cleanup():
        storage.connect = real_connect
        cloud_sync.pending = real_pending
        wal_path.unlink(missing_ok=True)
        conn.execute("DELETE FROM weapon_holds")
        conn.execute("DELETE FROM teammates")
        conn.execute("DELETE FROM matches")
        conn.execute("DELETE FROM lobby_readings")
        conn.commit()
        for key in KEYS:
            app_settings.set_value(key, None)
        cloud_sync.SENT_PATH.unlink(missing_ok=True)

    try:
        cleanup()
        Cloud.bound = True
        cloud_sync.check_bind()
        add_match(conn, "2026-10-27 10:00:00")
        cloud_sync.sync()

        storage.connect = counted_connect
        cloud_sync.pending = counted_pending

        # 命中空闲快路径且超过 HELLO_EVERY 零建连仍触发 hello 心跳并完成本地解绑
        Cloud.calls.clear()
        Cloud.bound = False
        cloud_sync._hello["at"] = 0
        counts["connect"] = counts["pending"] = 0
        hb_res = cloud_sync.sync()
        heartbeat_ok = (
            not hb_res["ok"] and "解绑" in hb_res["error"] and not cloud_sync.bound()
            and counts["connect"] == 0 and counts["pending"] == 0
            and [a for a, _ in Cloud.calls] == ["hello"]
        )

        # 重新绑定并同步完成后出现 -wal 文件 fail-closed 回退建连与 pending
        storage.connect = real_connect
        cloud_sync.pending = real_pending
        Cloud.bound = True
        cloud_sync.check_bind()
        cloud_sync.choose_old(True)
        cloud_sync.sync()

        storage.connect = counted_connect
        cloud_sync.pending = counted_pending
        wal_path.write_bytes(b"")
        Cloud.calls.clear()
        counts["connect"] = counts["pending"] = 0
        wal_res = cloud_sync.sync()
        wal_ok = (
            wal_res["ok"] and counts["connect"] >= 1 and counts["pending"] == 1 and not Cloud.calls
        )

        out["空闲快路径边界：零建连保留 30 分钟解绑心跳且存在 -wal 时 fail-closed 回退扫描"] = (
            heartbeat_ok and wal_ok
        )
    finally:
        cleanup()
    return out


def main():
    print("云同步（二维码、绑定、上传、重传、删除、连不上、手机上解绑、令牌失效、账户页）")
    server, base = start_server()
    url = cloud_sync.CLOUD_URL
    cloud_sync.CLOUD_URL = base  # 绝不连到真正的云端
    cloud_sync._token["value"] = None
    panel_app.app.config["DB"] = storage.DB_PATH
    conn = storage.connect()
    try:
        checks = {
            **qr_checks(),
            **sync_checks(conn),
            **panel_checks(conn),
            **batch_query_checks(conn),
            **idle_fingerprint_guard_checks(conn),
            **idle_heartbeat_and_wal_fallback_checks(conn),
        }
    finally:
        conn.close()
        cloud_sync.CLOUD_URL = url
        server.shutdown()
        for key in KEYS:
            app_settings.set_value(key, None)
        cloud_sync.SENT_PATH.unlink(missing_ok=True)
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
