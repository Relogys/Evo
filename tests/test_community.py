"""启动项的玩家方案（抄作业，2026-12-02 用户定的；community.py、panel_tools.py 的接口、tools_launch.html 的「抄作业」一栏）。
不联网：方案分享的服务器由本机的小服务器冒充（服务器那边的测试是 node server/community/test.mjs）。

- 服务器按白名单检查用的 server/community/options.js 和 Evo 的清单（launch_options）对得上（改了清单忘了重新生成会挡住）
- 列表：GET /v1/presets?sort=，不带钥匙；30 秒内不重下，?force=1 重下
- 登录了：问 /v1/my 拿我分享的、投过的（带 Bearer 钥匙）；没登录不问、不带钥匙
- 分享：只传清单里的项和数字（「自己加」的、清单外的在本机就挡住）、带 Evo 版本；服务器挡回来的（方案名过不了词表、
  昵称不能公开、每人最多 5 份）说成给玩家看的话；分享以后列表作废
- 赞 / 踩 / 取消、删自己的：发对的请求；没登录说要登录
- 连不上：说连不上哪个地址，页面给"再试一次"
- 页面：两栏（自己配 / 抄作业）、分享的弹窗（方案名最多 12 字、先审后发的说明、署名 / 匿名）、"自己加"下面"到「非官方」投稿"的提示
- 「非官方」网友启动项（2026-12-04）：列表 GET /v1/tips（不带钥匙、30 秒内不重下、force 要口令）；登录了"我的"里有我投稿的、投过的；
  投稿只传整理过的启动项和效果说明（空的本机挡住），服务器挡回来的说成给玩家看的话、对得上是哪一栏；投稿以后列表作废；
  赞踩删发对的请求；连不上说清楚；页面上的卡片（用户写的那句免责说明）、投稿弹窗、打开页面就读、分享时不带

- 模板拆成了这些片段（只改其中某个片段时，run_all --quick 靠这一行认出来要跑这组）：`_tools_launch_mine.html`、`_tools_launch_copy.html`、`_tools_launch_dialogs.html`、`_tools_launch_pick_script.html`、`_tools_launch_copy_script.html`、`_tools_launch_tips_script.html`

运行：python tests/test_community.py
"""

import http.server
import json
import re
import threading
from pathlib import Path

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）
from _bootstrap import panel_template

import account
import community
import launch_options
import panel_app
import storage

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "T" * 43
PRESETS = [
    {"id": 3, "title": "4:3 拉伸党", "author": "KIKF", "up": 5, "down": 0, "created": 1,
     "items": [{"id": "res", "values": {"w": 1440, "h": 1080}, "args": "-w 1440 -h 1080"}], "command": "-w 1440 -h 1080"},
    {"id": 1, "title": "方案 #1", "author": None, "up": 0, "down": 1, "created": 2,
     "items": [{"id": "novid", "values": {}, "args": "-novid"}], "command": "-novid"},
]
MY = {"ok": True, "account": {"nickname": "黄指导", "name_block": "", "banned": False},
      "presets": [], "votes": {"3": 1}, "tips": [{"id": 7, "args": "-new 1", "effect": "审核中的", "review": "pending", "up": 0,
                                                 "down": 0, "created": 3, "state": ""}],
      "tip_votes": {"2": -1}, "limits": {"per_account": 5, "name_max": 12, "tips_per_account": 20}}
TIPS = [
    {"id": 2, "args": "-threads 12", "effect": "多线程优化", "up": 2, "down": 4, "created": 1, "review": "approved"},
    {"id": 5, "args": "+cl_old 1", "effect": "转正了的", "up": 9, "down": 0, "created": 2, "review": "promoted"},
]


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # (方法, 路径, 头, JSON)
    replies = {}   # (方法, 路径) → (状态码, 回答)

    def _reply(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length)) if length else None
        self.requests.append((method, self.path, dict(self.headers), body))
        default = {
            ("GET", "/v1/my"): {**MY},
            ("POST", "/v1/presets"): {"ok": True, "preset": {"id": 9, "title": "黄指导 的方案", "name_state": "pending"}},
            ("GET", "/v1/tips"): {"ok": True, "tips": TIPS},
            ("POST", "/v1/tips"): {"ok": True, "tip": {"id": 8, "args": "-x 1", "effect": "试试", "review": "pending", "state": ""}},
        }.get((method, self.path.split("?")[0]))
        if default is None and self.path.startswith("/v1/presets?"):
            default = {"ok": True, "presets": PRESETS}
        if default is None and self.path.endswith("/vote"):
            default = {"ok": True, "up": 6, "down": 0, "value": body.get("value")}
        self._reply(*self.replies.get((method, self.path), (200, default or {"ok": True})))

    def do_GET(self):  # noqa: N802
        self._handle("GET")

    def do_POST(self):  # noqa: N802
        self._handle("POST")

    def do_DELETE(self):  # noqa: N802
        self._handle("DELETE")

    def log_message(self, *_args):
        pass


def signed_in(on):
    account.state = (lambda: {"id": "a" * 32, "email": "me@example.com", "nickname": "黄指导"}) if on else (lambda: None)
    account.token = (lambda: TOKEN) if on else (lambda: None)


def checks(base):
    out = {}
    tools_dir = ROOT / "tools"
    import sys
    sys.path.insert(0, str(tools_dir))
    import community_options  # noqa: E402  （tools/ 里的脚本）
    saved = (ROOT / "server" / "community" / "options.js").read_text(encoding="utf-8")
    out["服务器的白名单 options.js 和 Evo 的清单对得上（改了清单要运行 tools/community_options.py）"] = (
        saved.replace("\r\n", "\n") == community_options.render())

    client = panel_app.app.test_client()
    token = panel_app.app.config["TOKEN"]

    # ---- 列表 ----
    signed_in(False)
    Handler.requests.clear()
    community._cache.clear()
    res = client.get("/tools/launch-options/presets?sort=hot").get_json()
    paths = [(m, p) for m, p, _, _ in Handler.requests]
    out["没登录：只问公开的列表、不问\"我的\"、不带钥匙"] = (
        res["ok"] and res["me"] is None and not res["signed_in"] and paths == [("GET", "/v1/presets?sort=hot")]
        and "Authorization" not in Handler.requests[0][2] and len(res["presets"]) == 2)
    client.get("/tools/launch-options/presets?sort=hot")
    out["30 秒内再打开：不重下"] = len(Handler.requests) == 1
    refused = client.get("/tools/launch-options/presets?sort=hot&force=1").status_code
    out["?force=1 要带面板的口令（别的网页不能让 Evo 一直去联网）"] = refused == 403 and len(Handler.requests) == 1
    client.get(f"/tools/launch-options/presets?sort=hot&force=1&t={token}")
    client.get("/tools/launch-options/presets?sort=new")
    out["?force=1 重下；换成最新另外问"] = [p for _, p, _, _ in Handler.requests][1:] == ["/v1/presets?sort=hot", "/v1/presets?sort=new"]
    out["带上 Evo 的版本号"] = Handler.requests[0][2].get("User-Agent") == f"Evo/{storage.APP_VERSION}"

    signed_in(True)
    Handler.requests.clear()
    res = client.get("/tools/launch-options/presets?sort=hot").get_json()
    my_req = [r for r in Handler.requests if r[1] == "/v1/my"]
    out["登录了：还问\"我的\"（带 Bearer 钥匙），回我投过的"] = (
        res["signed_in"] and res["me"]["votes"] == {"3": 1} and len(my_req) == 1
        and my_req[0][2].get("Authorization") == f"Bearer {TOKEN}")

    # ---- 分享 ----
    def share(items, name="", signed="0", with_token=True):
        form = {"items": json.dumps(items), "name": name, "signed": signed}
        if with_token:
            form["token"] = token
        return client.post("/tools/launch-options/presets", data=form)

    out["分享要带面板的口令"] = share([{"id": "novid"}], with_token=False).status_code == 403
    Handler.requests.clear()
    bad = share([{"id": "novid"}, {"id": "custom", "args": "+exec ad.cfg"}]).get_json()
    out["清单外的（比如自己加的）：本机就挡住，不发请求"] = not bad["ok"] and "选好" in bad["error"] and not Handler.requests
    out["什么都没选：本机就挡住"] = not share([]).get_json()["ok"] and not Handler.requests
    community._cache["hot"] = (9e18, PRESETS)
    ok = share([{"id": "fps_cap", "values": {"fps": "240"}}, {"id": "novid"}], name="2K拉伸开黑", signed="1").get_json()
    sent = [r for r in Handler.requests if r[0] == "POST"][-1]
    out["分享：只传清单里的项、数字转成整数、名字、署名，带钥匙和版本"] = (
        ok["ok"] and sent[1] == "/v1/presets"
        and sent[3] == {"name": "2K拉伸开黑", "signed": True, "items": [{"id": "fps_cap", "values": {"fps": 240}}, {"id": "novid", "values": {}}]}
        and sent[2].get("Authorization") == f"Bearer {TOKEN}" and sent[2].get("X-Evo-Version") == storage.APP_VERSION)
    out["分享以后列表作废（下次重下）"] = community._cache == {}

    for reply, words in (({"ok": False, "error": "blocked", "reason": "contact"}, "联系方式"),
                         ({"ok": False, "error": "name_not_allowed", "reason": "email_prefix"}, "邮箱 @ 前面"),
                         ({"ok": False, "error": "too_many", "max": 5}, "最多分享 5 份")):
        Handler.replies[("POST", "/v1/presets")] = (422 if reply["error"] != "too_many" else 409, reply)
        res = share([{"id": "novid"}]).get_json()
        out[f"服务器挡回来（{reply['error']}）：说成给玩家看的话"] = not res["ok"] and words in res["error"]
    Handler.replies.clear()

    # ---- 赞、踩、删 ----
    Handler.requests.clear()
    v = client.post("/tools/launch-options/presets/3/vote", data={"token": token, "value": "-1"}).get_json()
    out["踩：发 POST /v1/presets/3/vote {value: -1}，回新的人数"] = (
        v["ok"] and v["up"] == 6 and Handler.requests[-1][1] == "/v1/presets/3/vote" and Handler.requests[-1][3] == {"value": -1})
    out["投票的值只能是 1、-1、0"] = client.post("/tools/launch-options/presets/3/vote", data={"token": token, "value": "5"}).status_code == 400
    d = client.post("/tools/launch-options/presets/9/delete", data={"token": token}).get_json()
    out["删自己的：发 DELETE /v1/presets/9"] = d["ok"] and Handler.requests[-1][:2] == ("DELETE", "/v1/presets/9")
    signed_in(False)
    Handler.requests.clear()
    nope = client.post("/tools/launch-options/presets/3/vote", data={"token": token, "value": "1"}).get_json()
    out["没登录点赞：说要登录，不发请求"] = not nope["ok"] and "登录" in nope["error"] and not Handler.requests

    # ---- 连不上 ----
    community.URL = "http://127.0.0.1:9"
    community.HOST = "127.0.0.1:9"
    community._cache.clear()
    off = client.get("/tools/launch-options/presets?sort=hot").get_json()
    out["连不上：说连不上哪个地址（offline）"] = not off["ok"] and off["offline"] and "连不上 127.0.0.1:9" in off["error"]
    community.URL = base

    # ---- 页面 ----
    signed_in(True)
    html = client.get("/tools/launch-options").get_data(as_text=True)
    out["页面：两栏（自己配 / 抄作业），抄作业的列表等打开那一栏才问"] = (
        'id="lo-tab-mine"' in html and 'id="lo-tab-copy"' in html and 'id="lo-panel-copy"' in html
        and 'role="tablist"' in html and "if (which === \"copy\" && !loaded) load(false);" in html)
    out["页面：分享的弹窗（方案名最多 12 字、先审后发、署名 / 匿名、自己加的不分享）"] = (
        'id="lo-share-dialog"' in html and 'maxlength="12"' in html and "审核过才公开" in html
        and 'name="lo-signed" value="0" checked' in html and "不会分享出去，只分享正式清单里的启动项" in html)
    out["页面：署名那一项写着自己的昵称"] = "显示你的 Evo 账户昵称「黄指导」" in html
    out["页面：\"自己加\"下面提示没有的启动项到「非官方」投稿（点了打开投稿弹窗）"] = re.search(
        r'有这里没有展示的启动项？欢迎在「非官方」里<button type="button" class="lo-link-btn" data-tip-open', html) is not None
    own = panel_template("tools_launch.html")
    out["页面：玩家写的字用 textContent 放，不用 innerHTML（只有图标用：两处拇指、一处勾）"] = (
        own.count(".innerHTML") == 3 and own.count("b.innerHTML = THUMB;") == 2 and "tick.innerHTML = TICK;" in own)
    out["页面：「非官方」卡片，写着用户定的那句免责说明，有投稿按钮"] = (
        'id="lo-tips"' in html and "以下启动项为网友提供，不保证其有效性，获赞多的启动项将并入正式启动项。" in html
        and 'class="btn lo-tip-open" data-tip-open' in html and 'id="lo-tips-promoted"' in html)
    out["页面：投稿弹窗（启动项最多 60 字、效果说明最多 40 字、先审后发、不署名）"] = (
        'id="lo-tip-dialog"' in html and 'id="lo-tip-args"' in html and 'maxlength="60"' in html and 'maxlength="40"' in html
        and "开发者审核过才会出现在「非官方」里" in html and "投稿不署名" in html)
    out["页面：「非官方」打开页面就读；选上的连启动项一起记下（读不到时照样拼进框）；抄作业时不动"] = (
        "load(false);\n  })();\n</script>\n{% endblock %}" in own and "tips: tipsOn.map(" in own and "tips: before.tips" in own)
    out["页面：方案里的数字按清单的顺序显示（分辨率先宽后高）"] = '"keys": ["w", "h"]' in html or '"keys":["w","h"]' in html
    out["页面：抄作业能撤销"] = 'id="lo-msg-undo"' in html and "undoState" in html
    out["工具页的卡片说明里提到抄作业"] = "抄别的玩家分享的方案" in client.get("/tools").get_data(as_text=True)
    out.update(tip_checks(client, token, base))
    out["清单导出给服务器的：顺序、选一个的组、数字范围"] = launch_options.export()[0] == {
        "id": "fps_cap", "set": "fps", "label": "锁帧", "args": "+fps_max {fps}", "fields": [{"key": "fps", "min": 30, "max": 1000}]}
    return out


def tip_checks(client, token, base):
    """「非官方」网友启动项那几个接口。"""
    out = {}
    signed_in(False)
    Handler.requests.clear()
    community._cache.clear()
    res = client.get("/tools/launch-options/tips").get_json()
    out["非官方·没登录：只问 /v1/tips、不带钥匙、不问\"我的\""] = (
        res["ok"] and res["me"] is None and [r[1] for r in Handler.requests] == ["/v1/tips"]
        and "Authorization" not in Handler.requests[0][2] and len(res["tips"]) == 2)
    client.get("/tools/launch-options/tips")
    out["非官方·30 秒内再打开：不重下"] = len(Handler.requests) == 1
    out["非官方·?force=1 要带面板的口令"] = client.get("/tools/launch-options/tips?force=1").status_code == 403
    client.get(f"/tools/launch-options/tips?force=1&t={token}")
    out["非官方·?force=1 重下"] = len(Handler.requests) == 2
    signed_in(True)
    res = client.get("/tools/launch-options/tips").get_json()
    out["非官方·登录了：\"我的\"里有我投稿的、给哪几条投过"] = (
        res["signed_in"] and res["me"]["tips"][0]["review"] == "pending" and res["me"]["tip_votes"] == {"2": -1})

    def submit(args, effect, with_token=True):
        form = {"args": args, "effect": effect}
        if with_token:
            form["token"] = token
        return client.post("/tools/launch-options/tips", data=form)

    out["非官方·投稿要带面板的口令"] = submit("-x 1", "试试", with_token=False).status_code == 403
    Handler.requests.clear()
    empty = submit("  ", "试试").get_json()
    out["非官方·启动项或效果说明空着：本机就挡住，不发请求"] = not empty["ok"] and "都要写" in empty["error"] and not Handler.requests
    community._cache["tips"] = (9e18, TIPS)
    ok = submit("  -x   1 ", " 试试  看 ").get_json()
    sent = [r for r in Handler.requests if r[0] == "POST"][-1]
    out["非官方·投稿：多余的空格合并，带钥匙和版本，回审核中的那一条"] = (
        ok["ok"] and ok["tip"]["review"] == "pending" and sent[1] == "/v1/tips" and sent[3] == {"args": "-x 1", "effect": "试试 看"}
        and sent[2].get("Authorization") == f"Bearer {TOKEN}" and sent[2].get("X-Evo-Version") == storage.APP_VERSION)
    out["非官方·投稿以后列表作废"] = "tips" not in community._cache
    for status, reply, words, code in ((400, {"ok": False, "error": "args_bad"}, "以 + 或 - 开头", "args_bad"),
                                       (409, {"ok": False, "error": "official"}, "正式清单里已经有了", "official"),
                                       (409, {"ok": False, "error": "duplicate"}, "已经有人投过", "duplicate"),
                                       (422, {"ok": False, "error": "blocked", "reason": "link"}, "不能带网址", "blocked"),
                                       (409, {"ok": False, "error": "too_many", "max": 20}, "最多投稿 20 条", "too_many"),
                                       (409, {"ok": False, "error": "too_many", "max": 30}, "最多投稿 30 条", "too_many")):
        Handler.replies[("POST", "/v1/tips")] = (status, reply)
        res = submit("-x 1", "试试").get_json()
        out[f"非官方·服务器挡回来（{reply['error']}）：说成「{words}」，带代号（页面按它放到对应那一栏下面）"] = (
            not res["ok"] and words in res["error"] and res["code"] == code)
    Handler.replies.clear()
    Handler.requests.clear()
    v = client.post("/tools/launch-options/tips/2/vote", data={"token": token, "value": "1"}).get_json()
    out["非官方·赞：发 POST /v1/tips/2/vote {value: 1}"] = (
        v["ok"] and Handler.requests[-1][1] == "/v1/tips/2/vote" and Handler.requests[-1][3] == {"value": 1})
    out["非官方·投票的值只能是 1、-1、0"] = client.post("/tools/launch-options/tips/2/vote", data={"token": token, "value": "2"}).status_code == 400
    Handler.replies[("POST", "/v1/tips/5/vote")] = (409, {"ok": False, "error": "promoted"})
    pr = client.post("/tools/launch-options/tips/5/vote", data={"token": token, "value": "1"}).get_json()
    out["非官方·转正了的不能投：说清楚"] = not pr["ok"] and "转正" in pr["error"]
    Handler.replies.clear()
    d = client.post("/tools/launch-options/tips/8/delete", data={"token": token}).get_json()
    out["非官方·删自己投的：发 DELETE /v1/tips/8"] = d["ok"] and Handler.requests[-1][:2] == ("DELETE", "/v1/tips/8")
    signed_in(False)
    Handler.requests.clear()
    nope = submit("-x 1", "试试").get_json()
    out["非官方·没登录投稿：说要登录，不发请求"] = not nope["ok"] and "登录" in nope["error"] and "投稿" in nope["error"] and not Handler.requests
    community.URL, community.HOST = "http://127.0.0.1:9", "127.0.0.1:9"
    community._cache.clear()
    off = client.get("/tools/launch-options/tips").get_json()
    out["非官方·连不上：说连不上哪个地址（offline）"] = not off["ok"] and off["offline"] and "连不上 127.0.0.1:9" in off["error"]
    community.URL, community.HOST = base, base
    signed_in(True)
    return out


def main():
    print("启动项的玩家方案（白名单对得上、列表、我的、分享、赞踩删、连不上、页面）和「非官方」网友启动项")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    old = (community.URL, community.HOST, account.state, account.token)
    community.URL, community.HOST = base, base
    db = storage.DB_PATH.parent / "community-test.db"
    storage.connect(db).close()
    panel_app.app.config["DB"] = str(db)
    try:
        return report(checks(base))
    finally:
        community.URL, community.HOST, account.state, account.token = old
        server.shutdown()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
