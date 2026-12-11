"""反馈版（feedback.py、panel_feedback.py、feedback.html、侧边栏和设置页的入口）。不用截图，不联网：统计服务器由本机的小服务器冒充。

- 反馈编号：第一次用到时随机生成、之后不变，不是匿名统计的编号；不会跟着「发送日志」发出去
- 页面：侧边栏最下面"设置"的正上方有「反馈」；打开页面不联网（列表由脚本再要）；有发反馈的弹窗、附日志的说明、"大家都能看到"；
  设置页原来的"意见反馈"换成去反馈页的按钮，QQ 群号和加群链接还在
- 列表：GET /v1/feedback，格式不对的条目去掉；30 秒内不重下，?force=1 重下；带上本机记的顶过、发过、举报过的
- 发帖：要口令；发的是反馈编号、类型、标题、内容、版本号（不带匿名统计的编号）；日志短码对才带；标题太短在本机就挡住、不发请求；
  服务器挡回来的（敏感词、联系方式、一天太多）说成给玩家看的话；发出去记进"我发的""我顶过的"，列表作废
- 顶 / 取消、举报、删自己的：发对的请求，本机的单子跟着变
- 连不上：说"连不上 evotracker.cn"，页面给"再试一次"；不走国内备用线路（net_route.get 一次都不调）
- 统计服务器那边（server/stats/feedback.js）的测试是 node server/stats/test_feedback.mjs；后台（team.evotracker.cn）的是 node server/team/test.mjs

运行：python tests/test_feedback.py
"""

import http.server
import json
import os
import threading

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import feedback
import net_route
import panel_app
import panel_settings
import send_logs
import storage
import telemetry

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连

POSTS = [
    {"n": 3, "kind": "bug", "title": "录像没有声音", "body": "打完一局\n录像是哑的", "version": "0.7.6", "at": "2026-11-30T10:00:00Z",
     "status": "doing", "dup": None, "votes": 7, "reply": "在查了", "reply_by": "黄指导", "replied_at": "2026-11-30T11:00:00Z"},
    {"n": 2, "kind": "idea", "title": "想要导出到表格", "body": "", "version": "0.7.5", "at": "2026-11-29T10:00:00Z",
     "status": "weird", "dup": None, "votes": 3, "reply": None, "reply_by": None, "replied_at": None},
    {"n": 1, "kind": "idea"},  # 没有标题：去掉
    "not a post",
]


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # (方法, 路径, JSON)
    replies = {}  # 路径 → (状态码, 回答)；没写的用默认

    def _reply(self, status, body):
        data = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        self.requests.append(("GET", self.path, None))
        self._reply(*self.replies.get(self.path, (200, {"v": 1, "posts": POSTS})))

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"null")
        self.requests.append(("POST", self.path, body))
        default = {"/v1/feedback": {"ok": True, "post": 9, "log": bool(body.get("log"))},
                   "/v1/feedback/vote": {"ok": True, "votes": 8, "on": body.get("on")}}.get(self.path, {"ok": True})
        self._reply(*self.replies.get(self.path, (200, default)))

    def log_message(self, *_args):
        pass


def start_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def id_checks():
    out = {}
    telemetry_id = telemetry.install_id()
    fid = feedback.feedback_id()
    out["反馈编号：32 位十六进制，再要还是同一个"] = len(fid) == 32 and all(c in "0123456789abcdef" for c in fid) \
        and feedback.feedback_id() == fid
    out["反馈编号不是匿名统计的编号"] = fid != telemetry_id
    out["「发送日志」不带反馈编号和本机记的单子"] = not any(k.startswith("feedback") for k in send_logs.settings_subset())
    return out


def page_checks():
    out = {}
    client = panel_app.app.test_client()
    Handler.requests.clear()
    page = client.get("/feedback").get_data(as_text=True)
    out["打开反馈页不联网（列表由脚本再要）"] = not Handler.requests
    out["页面：发反馈的按钮、弹窗、三种类型、附日志（只有开发者能看到）、大家都能看到"] = all(s in page for s in (
        'id="fb-new"', 'id="fb-dialog"', 'value="bug"', 'value="idea"', 'value="other"', "附上日志", "只有开发者能看到",
        "所有 Evo 玩家都能看到", "不要在内容区填写 QQ 号、手机号这类个人信息"))
    out["弹窗：内容写\"越详细越好\"（不写\"可以不写\"），有选填的 QQ 号栏（只有开发者能看到）"] = (
        "越详细越好" in page and "可以不写" not in page and 'id="fb-contact"' in page and "只有开发者能看到，要问细节时加你" in page)
    out["页面：最热 / 最新、类型、状态、搜索"] = all(s in page for s in ('data-sort="hot"', 'data-sort="new"', 'data-kind="bug"',
                                                               'id="fb-filter"', 'id="fb-q"'))
    out["页面：连不上时写 QQ 群号"] = panel_app.FEEDBACK_GROUP in page
    side = page[page.index('class="nav"'):page.index("</nav>")]
    out["侧边栏：「反馈」在「设置」正上方，靠下（nav-end）"] = (
        side.index(">反馈<") < side.index(">设置<") and side.index(">电竞<") < side.index(">反馈<")
        and 'href="/feedback" class="active nav-end"' in side)
    settings = client.get("/settings").get_data(as_text=True)
    out["设置页：意见反馈换成去反馈页的按钮，QQ 群号和加群链接还在"] = (
        'href="/feedback"' in settings and "反馈版" in settings and "意见反馈 ↗" not in settings
        and panel_app.FEEDBACK_GROUP in settings and panel_settings.FEEDBACK_URL in settings)
    other = client.get("/").get_data(as_text=True)
    out["别的页面：「反馈」没选中，还是 nav-end"] = 'href="/feedback" class=" nav-end"' in other
    return out


def list_checks():
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    feedback.forget_cache()
    Handler.requests.clear()
    res = client.get("/feedback/list").get_json()
    out["列表：去掉格式不对的，认不出的状态当待处理"] = (
        res["ok"] is True and [p["n"] for p in res["posts"]] == [3, 2] and res["posts"][1]["status"] == "open"
        and res["posts"][0]["reply_by"] == "黄指导" and res["posts"][0]["body"] == "打完一局\n录像是哑的")
    out["列表：带上本机记的顶过、发过、举报过（一开始都是空的）"] = res["voted"] == [] and res["mine"] == [] and res["reported"] == []
    client.get("/feedback/list")
    out["30 秒内再要不重下"] = [r[1] for r in Handler.requests] == ["/v1/feedback"]
    refused = [client.get(url).status_code for url in ("/feedback/list?force=1", "/feedback/list?force=1&t=口令")]
    out["?force=1 要带面板的口令（别的网页不能让 Evo 一直去联网）；口令写成中文也是 403，不报错"] = (
        refused == [403, 403] and len(Handler.requests) == 1)
    client.get(f"/feedback/list?force=1&t={token}")
    out["?force=1 重下"] = len(Handler.requests) == 2
    out["请求不带反馈编号、匿名统计的编号"] = all(r[2] is None for r in Handler.requests)
    return out


def post_checks():
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    out["发帖没带口令：拒绝"] = client.post("/feedback/post", data={"kind": "bug", "title": "录像没有声音"}).status_code == 403

    Handler.requests.clear()
    res = client.post("/feedback/post", data={"token": token, "kind": "bug", "title": "  开局 \n 提示音不响  ", "body": "第二局没响\r\n",
                                              "log": "K7Q2F9", "contact": " 12345 678 "}).get_json()
    sent = Handler.requests[-1] if Handler.requests else (None, None, {})
    out["发帖：反馈编号、类型、标题（并成一行）、内容、版本号、QQ 号（去掉空格）、日志短码"] = (
        res == {"ok": True, "post": 9, "log": True} and sent[1] == "/v1/feedback"
        and sent[2] == {"id": feedback.feedback_id(), "kind": "bug", "title": "开局 提示音不响", "body": "第二局没响",
                        "version": storage.APP_VERSION, "contact": "12345678", "log": "K7Q2F9"})
    out["发帖不带匿名统计的编号"] = telemetry.install_id() not in json.dumps(sent[2])
    out["发出去：记进我发的、我顶过的"] = 9 in feedback.local_state()["mine"] and 9 in feedback.local_state()["voted"]
    Handler.requests.clear()
    client.get("/feedback/list")
    out["发出去以后列表作废，马上重下"] = [r[1] for r in Handler.requests] == ["/v1/feedback"]

    Handler.requests.clear()
    client.post("/feedback/post", data={"token": token, "kind": "idea", "title": "想要导出", "log": "not-a-code"})
    out["日志短码格式不对：不带"] = Handler.requests and "log" not in Handler.requests[-1][2]

    Handler.requests.clear()
    res = client.post("/feedback/post", data={"token": token, "kind": "bug", "title": "卡"}).get_json()
    out["标题太短：本机就挡住，不发请求"] = res["ok"] is False and "至少 4 个字" in res["error"] and not Handler.requests
    res = client.post("/feedback/post", data={"token": token, "kind": "idea", "title": "随便写写看看", "contact": "0123456"}).get_json()
    out["QQ 号格式不对（0 开头、字母、太长）：本机就挡住"] = res["ok"] is False and "5–12 位数字" in res["error"] and not Handler.requests
    Handler.requests.clear()
    client.post("/feedback/post", data={"token": token, "kind": "idea", "title": "没留 QQ 的"})
    out["没留 QQ 号：请求里没有 contact"] = Handler.requests and "contact" not in Handler.requests[-1][2]
    Handler.requests.clear()
    res = client.post("/feedback/post", data={"token": token, "kind": "spam", "title": "随便写写看看"}).get_json()
    out["类型不认识：本机就挡住"] = res["ok"] is False and not Handler.requests

    cases = [((422, {"ok": False, "error": "blocked", "reason": "contact"}), "不要写 QQ 号"),
             ((422, {"ok": False, "error": "blocked", "reason": "words"}), "不允许发的词"),
             ((429, {"ok": False, "error": "daily"}), "一天最多发 5 条"),
             ((429, {"ok": False, "error": "too_many"}), "过一分钟再试"),
             ((500, "oops"), "HTTP 500")]
    good = True
    for reply, words in cases:
        Handler.replies["/v1/feedback"] = reply
        res = client.post("/feedback/post", data={"token": token, "kind": "idea", "title": "这条会被挡"}).get_json()
        good = good and res["ok"] is False and words in res["error"]
    Handler.replies.pop("/v1/feedback", None)
    out["服务器挡回来的：敏感词、联系方式、一天太多、太快、出错都说成一句话"] = good
    return out


def action_checks():
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    Handler.requests.clear()
    res = client.post("/feedback/vote", data={"token": token, "post": "3"}).get_json()
    out["顶：发编号和 on: true，回现在几票，记进我顶过的"] = (
        res == {"ok": True, "votes": 8, "on": True} and Handler.requests[-1][2] == {"id": feedback.feedback_id(), "post": 3, "on": True}
        and 3 in feedback.local_state()["voted"])
    client.post("/feedback/vote", data={"token": token, "post": "3", "on": "0"})
    out["取消：on: false，从我顶过的里去掉"] = Handler.requests[-1][2]["on"] is False and 3 not in feedback.local_state()["voted"]
    client.post("/feedback/report", data={"token": token, "post": "2"})
    out["举报：记进举报过的"] = Handler.requests[-1][1] == "/v1/feedback/report" and 2 in feedback.local_state()["reported"]
    client.post("/feedback/delete", data={"token": token, "post": "9"})
    out["删自己的：从我发的里去掉"] = Handler.requests[-1][1] == "/v1/feedback/delete" and 9 not in feedback.local_state()["mine"]
    Handler.replies["/v1/feedback/vote"] = (404, {"ok": False, "error": "gone"})
    res = client.post("/feedback/vote", data={"token": token, "post": "5"}).get_json()
    Handler.replies.pop("/v1/feedback/vote")
    out["顶的那条已经删了：说清楚，不记进我顶过的"] = res["ok"] is False and "已经没有了" in res["error"] and 5 not in feedback.local_state()["voted"]
    out["编号不对、动作不认识：400"] = (client.post("/feedback/vote", data={"token": token, "post": "x"}).status_code == 400
                                 and client.post("/feedback/hack", data={"token": token, "post": "1"}).status_code == 400)
    out["没带口令：拒绝"] = client.post("/feedback/vote", data={"post": "3"}).status_code == 403
    return out


def offline_checks(base):
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    called = []
    real_get = net_route.get
    net_route.get = lambda *a, **k: called.append(a) or real_get(*a, **k)
    telemetry.STATS_URL = "http://127.0.0.1:9"  # 没人听的端口
    try:
        res = client.get(f"/feedback/list?force=1&t={token}").get_json()
        out["连不上：说连不上 evotracker.cn，标上 offline"] = res["ok"] is False and res["offline"] is True \
            and res["error"].startswith("连不上 evotracker.cn")
        res = client.post("/feedback/post", data={"token": token, "kind": "idea", "title": "连不上时发的"}).get_json()
        out["连不上时发帖：说原因"] = res["ok"] is False and "连不上" in res["error"]
        out["不走国内备用线路（net_route.get 一次都没调）"] = not called
    finally:
        net_route.get = real_get
        telemetry.STATS_URL = base
    Handler.replies["/v1/feedback"] = (200, "not json")
    feedback.forget_cache()
    res = client.get("/feedback/list").get_json()
    Handler.replies.pop("/v1/feedback")
    out["回答格式不对：说清楚"] = res["ok"] is False and "格式不对" in res["error"]
    return out


def main():
    print("反馈版（反馈编号、页面和入口、列表和缓存、发帖、顶 / 举报 / 删、连不上）")
    server, base = start_server()
    url = telemetry.STATS_URL
    telemetry.STATS_URL = base  # 绝不连到真正的统计服务器
    panel_app.app.config["DB"] = storage.DB_PATH
    app_settings.set_value("update_auto", False)  # 页面顶部别问"要不要自动检查新版本"（不影响这里查的东西）
    try:
        checks = id_checks()
        checks.update(page_checks())
        checks.update(list_checks())
        checks.update(post_checks())
        checks.update(action_checks())
        checks.update(offline_checks(base))
    finally:
        telemetry.STATS_URL = url
        server.shutdown()
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
