"""赞助位（promo_data.py、panel_promo.py、_promo.html、base.html 的脚本、telemetry 的 promo，2026-12-03 用户定的两个位置）。
不联网：promo.json 和图片由本机的小服务器冒充。

- 清单格式：编号、图片名、SHA-256、https 链接、赞助商、标签、日期、版本、权重不对的那一条去掉；文字截短、只当纯文字
- 和"自动检查新版本"共用开关：关着时不联网，存着的也不显示；请求只带"Evo/<版本号>"；FRESH 秒内不重读
- 图片核对 SHA-256 才存（文件名就是 SHA-256）；对不上的不存、这一条不显示；清单里没有了的图删掉；清单 404 全部删掉
- 挑哪一条：位置、日期范围、版本、图片下好了才显示；几条时按权重随机。侧边栏小卡常驻、不能关；总览页卡片关掉 7 天（用户 12-03 定的）
- 页面：清单空着时侧边栏、总览页都没有赞助位（看不出埋了位置）；有了：侧边栏「Evo 占用」下面的小卡（每一页），
  总览页右列「六维图」上面的卡片；标签、×、前往哪个网站；链接在浏览器里打开；读清单的脚本只在开关开着时有
- 接口：图片只发存下来的（SHA-256 文件名）；关掉、读清单要口令
- 计数：匿名统计开着时按天累加 [侧边栏展示, 侧边栏点击, 总览页展示, 总览页点击, 关掉]，跟使用情况一起发；格式不对的不记
- tools/promo.py：表的检查（编号、位置、图片 2:1 和大小、链接、标签、日期、示例），生成的清单 Evo 读得出来，--out 写本机预览

运行：python tests/test_promo.py
"""

import hashlib
import http.server
import json
import os
import random
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import panel_app
import promo_data as promo
import single_flight
import storage
import telemetry

ROOT = Path(__file__).resolve().parent.parent
os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连

IMAGE = b"\x89PNG\r\n\x1a\n" + b"fake-image-for-tests" * 10
IMAGE2 = b"\x89PNG\r\n\x1a\n" + b"another-image" * 10
SHA, SHA2 = hashlib.sha256(IMAGE).hexdigest(), hashlib.sha256(IMAGE2).hexdigest()


def item(**changes):
    base = {"id": "acc_2612", "slots": ["side", "card"], "image": "acc.png", "sha256": SHA, "sponsor": "某某加速器",
            "title": "Apex 专线 <b>粗</b>", "text": "新用户免费试用 7 天", "link": "https://example.com/apex?from=evo",
            "tag": "广告"}
    base.update(changes)
    return {k: v for k, v in base.items() if v is not None}


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # 收到的请求：(路径, 请求头)
    files = {}  # 路径 → (状态码, 内容)

    def do_GET(self):  # noqa: N802
        self.requests.append((self.path, dict(self.headers)))
        status, body = self.files.get(self.path, (404, b"not found"))
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def serve(items, images=None, status=200):
    Handler.files = {"/promo/promo.json": (status, json.dumps({"v": 1, "items": items}).encode("utf-8"))}
    for name, body in (images or {"acc.png": IMAGE}).items():
        Handler.files[f"/promo/{name}"] = (200, body)
    Handler.requests.clear()


def format_checks():
    out = {}
    good = promo.clean_item(item())
    out["好的一条：整理好，文件名是 SHA-256 + 扩展名，标题截到 20 个字以内，要去的网站"] = (
        good is not None and good["file"] == f"{SHA}.png" and len(good["title"]) <= promo.TITLE_MAX
        and good["domain"] == "example.com" and good["weight"] == 1 and good["slots"] == ["side", "card"])
    bad = {
        "编号有大写": item(id="Acc"), "编号是空的": item(id=""), "图片名带路径": item(image="../x.png"),
        "图片不是 png/jpg/webp": item(image="x.gif"), "SHA-256 不对": item(sha256="abc"), "链接是 http": item(link="http://example.com"),
        "链接带用户名密码": item(link="https://a:b@example.com"), "链接是 javascript:": item(link="javascript:alert(1)"),
        "链接有空格": item(link="https://example.com/a b"), "没有赞助商": item(sponsor=None), "不认识的标签": item(tag="特价"),
        "权重是 0": item(weight=0), "权重是真假": item(weight=True), "日期写错": item(**{"until": "12-31"}),
        "版本写错": item(versions="新版"), "位置都不认识": item(slots=["top"]), "位置不是列表": item(slots="side"),
    }
    dropped = [name for name, raw in bad.items() if promo.clean_item(raw) is not None]
    out["格式不对的那一条去掉（" + "、".join(bad) + "）" + (f"：没去掉 {dropped}" if dropped else "")] = not dropped
    out["只认识一个位置时只放那一个；jpeg 存成 jpg；www. 去掉"] = (
        promo.clean_item(item(slots=["card", "top"]))["slots"] == ["card"]
        and promo.clean_item(item(image="a.jpeg"))["file"].endswith(".jpg")
        and promo.clean_item(item(link="https://www.example.com/"))["domain"] == "example.com")
    out["整个清单：版本不对、不是 dict 返回 None；编号重复只留第一条；最多 10 条"] = (
        promo.clean({"v": 2, "items": []}) is None and promo.clean([]) is None
        and [i["sponsor"] for i in promo.clean({"v": 1, "items": [item(), item(sponsor="第二个")]})] == ["某某加速器"]
        and len(promo.clean({"v": 1, "items": [item(id=f"a{i}") for i in range(15)]})) == promo.MAX_ITEMS)
    return out


def refresh_checks():
    out = {}
    app_settings.set_value("update_auto", False)
    serve([item()])
    off = promo.refresh(force=True)
    out["开关关着：不联网"] = off["off"] and not Handler.requests

    app_settings.set_value("update_auto", True)
    got = promo.refresh(force=True, now=1000)
    paths = [p for p, _ in Handler.requests]
    ua = Handler.requests[0][1].get("User-Agent") if Handler.requests else None
    out["开着：读清单、下图片，请求只带 Evo/<版本号>；图片存成 SHA-256 文件名"] = (
        got["ok"] and got["items"] == 1 and paths == ["/promo/promo.json", "/promo/acc.png"]
        and ua == f"Evo/{storage.APP_VERSION}" and (promo.CACHE_DIR / f"{SHA}.png").read_bytes() == IMAGE)
    Handler.requests.clear()
    promo.refresh(now=1000 + promo.FRESH - 1)
    out["FRESH 秒内不重读"] = not Handler.requests
    promo.refresh(now=1000 + promo.FRESH + 1)
    out["过了 FRESH 再读清单；图片已经有了不重下"] = [p for p, _ in Handler.requests] == ["/promo/promo.json"]

    serve([item(), item(id="bad_sha", image="b.png", sha256=SHA2)], images={"acc.png": IMAGE, "b.png": IMAGE})
    got = promo.refresh(force=True)
    out["图片和 SHA-256 对不上：不存，这一条不显示"] = (
        got["failed"] == 1 and not (promo.CACHE_DIR / f"{SHA2}.png").exists()
        and [i["id"] for i in promo.candidates("card")] == ["acc_2612"])

    serve([item(id="new_one", image="n.png", sha256=SHA2)], images={"n.png": IMAGE2})
    promo.refresh(force=True)
    out["换了图：新图存下，清单里没有了的旧图删掉"] = (
        (promo.CACHE_DIR / f"{SHA2}.png").exists() and not (promo.CACHE_DIR / f"{SHA}.png").exists())

    serve([], status=500)
    got = promo.refresh(force=True)
    out["服务器出错：说原因，存着的照旧显示"] = (
        "500" in (got["error"] or "") and [i["id"] for i in promo.candidates("side")] == ["new_one"])

    serve([], status=404)
    got = promo.refresh(force=True)
    out["清单撤下了（404）：存着的清单和图片全删，什么都不显示"] = (
        got["missing"] and not promo.LIST_PATH.exists() and not list(promo.CACHE_DIR.glob("*.png"))
        and promo.candidates("side") == [])

    real_replace = os.replace
    tries = []

    def busy_once(src, dst):
        tries.append(Path(src).name)
        if len(tries) == 1:
            raise PermissionError(13, "另一个程序正在使用此文件")
        real_replace(src, dst)

    serve([item()], images={"acc.png": IMAGE})
    with mock.patch.object(os, "replace", busy_once), mock.patch.object(single_flight, "REPLACE_WAIT", 0):
        got = promo.refresh(force=True, now=2000)
    retry_ok = (
        got["ok"] and len(tries) == 3 and (promo.CACHE_DIR / f"{SHA}.png").read_bytes() == IMAGE
        and json.loads(promo.LIST_PATH.read_text(encoding="utf-8"))["fetched"] == 2000
        and not list(promo.CACHE_DIR.glob("*.tmp")))

    def always_busy(src, dst):
        raise PermissionError(13, "另一个程序正在使用此文件")

    persist_failed = False
    with mock.patch.object(os, "replace", always_busy), mock.patch.object(single_flight, "REPLACE_WAIT", 0):
        try:
            promo.refresh(force=True, now=3000)
        except OSError:
            persist_failed = True
    out["赞助图片与清单写盘遇短暂 PermissionError 重试成功 持续失败清理临时文件且不动原清单"] = (
        retry_ok and persist_failed
        and json.loads(promo.LIST_PATH.read_text(encoding="utf-8"))["fetched"] == 2000
        and not list(promo.CACHE_DIR.glob("*.tmp")))
    return out


def pick_checks():
    out = {}
    app_settings.set_value("update_auto", True)
    today = datetime.now()
    later = (today + timedelta(days=3)).strftime("%Y-%m-%d")
    earlier = (today - timedelta(days=3)).strftime("%Y-%m-%d")
    serve([item(), item(id="only_card", slots=["card"]), item(id="future", **{"from": later}),
           item(id="past", until=earlier), item(id="old_ver", versions="<0.1.0"), item(id="heavy", weight=100)])
    promo.refresh(force=True)
    ids = lambda slot: sorted(i["id"] for i in promo.candidates(slot))  # noqa: E731
    out["位置、日期范围、版本：只显示对得上的"] = (
        ids("side") == ["acc_2612", "heavy"] and ids("card") == ["acc_2612", "heavy", "only_card"])
    out["几条时按权重随机（权重 100 的那条几乎每次都是它）"] = (
        sum(promo.pick("side", rng=random.Random(i))["id"] == "heavy" for i in range(50)) >= 45)
    now = time.time()
    promo.close("heavy", now=now)
    card_ids = lambda t: [i["id"] for i in promo.candidates("card", now=t)]  # noqa: E731
    out["关掉一条：总览页 7 天里不显示、过了 7 天又显示；侧边栏照常（常驻）"] = (
        "heavy" not in ids("card") and "heavy" in ids("side")
        and "heavy" not in card_ids(now + promo.CLOSE_DAYS * 86400 - 60)
        and "heavy" in card_ids(now + promo.CLOSE_DAYS * 86400 + 1))
    out["关掉时编号不像样：不记"] = promo.close("../x") is False and promo.close(None) is False
    app_settings.set_value("update_auto", False)
    out["开关关着：存着的也不显示"] = promo.candidates("side") == [] and promo.pick("card") is None
    app_settings.set_value("update_auto", True)
    (promo.CACHE_DIR / f"{SHA}.png").unlink()
    out["图片还没下好：不显示（不在页面打开以后再插进去）"] = promo.candidates("side") == []
    app_settings.set_value(promo.CLOSED_KEY, None)
    return out


def page_checks():
    out = {}
    client = panel_app.app.test_client()
    token = panel_app.app.config["TOKEN"]
    app_settings.set_value("update_auto", True)
    serve([], status=404)
    promo.refresh(force=True)
    home, matches = client.get("/").get_data(as_text=True), client.get("/matches").get_data(as_text=True)
    out["清单空着：侧边栏、总览页都没有赞助位（看不出埋了位置）"] = (
        "data-promo=" not in home and "promo-card" not in home and "data-promo=" not in matches)
    out["开关开着：页面画好以后脚本读一次清单（带口令）"] = "/promo/refresh" in home

    serve([item()])
    promo.refresh(force=True)
    home, matches = client.get("/").get_data(as_text=True), client.get("/matches").get_data(as_text=True)
    side = re.findall(r'<header class="side" id="side">.*?</header>', home, re.S)[0]
    out["侧边栏：「Evo 占用」下面一张小卡，每一页都有；标签、链接在浏览器里打开；常驻、没有 ×"] = (
        side.count('data-promo="acc_2612"') == 1 and side.index('id="usage-top"') < side.index('data-promo="acc_2612"')
        < side.index('id="side-toggle"') and 'data-promo="acc_2612" data-promo-slot="side"' in matches
        and '<span class="promo-tag" aria-hidden="true">广告</span>' in side
        and 'target="_blank" rel="noopener noreferrer sponsored"' in side and "data-promo-close" not in side
        and f'/promo/image/{SHA}.png' in side)
    side_part = home[home.index('class="ov-side"'):]
    out["总览页：右列「六维图」上面的卡片：合作推荐、标签、图、标题、一句话、前往哪个网站"] = (
        'data-promo-slot="card"' in side_part
        and side_part.index('data-promo-slot="card"') < side_part.index('id="radar-card"')
        and "合作推荐" in side_part and "新用户免费试用 7 天" in side_part and "前往 example.com ↗" in side_part)
    out["服务器给的文字只当纯文字（<b> 被转义）"] = "Apex 专线 &lt;b&gt;粗" in home and "Apex 专线 <b>" not in home
    out["别的页面没有总览页那张卡片"] = 'data-promo-slot="card"' not in matches

    with client.get(f"/promo/image/{SHA}.png") as image:  # 用完关掉：send_file 的响应开着图片，不关的话测试结束删不掉临时文件夹
        image_ok = image.status_code == 200 and image.data == IMAGE
    out["图片：只发存下来的（SHA-256 文件名），别的 404"] = (
        image_ok
        and client.get("/promo/image/promo.json").status_code == 404
        and client.get("/promo/image/..%2Fsettings.json").status_code == 404
        and client.get(f"/promo/image/{'0' * 64}.png").status_code == 404)
    out["关掉、读清单要口令"] = (
        client.post("/promo/close", data={"id": "acc_2612"}).status_code == 403
        and client.post("/promo/refresh").status_code == 403)
    card_x = re.search(r'data-promo-slot="card".*?</section>', home, re.S)
    out["总览页卡片有 ×，说的是 7 天内不再显示"] = card_x is not None and "data-promo-close" in card_x.group(0) \
        and "7 天内不再显示" in card_x.group(0)
    closed = client.post("/promo/close", data={"id": "acc_2612", "token": token})
    after = client.get("/").get_data(as_text=True)
    out["点了 ×：总览页这张卡片不显示了，侧边栏小卡还在"] = (
        closed.status_code == 204 and 'data-promo-slot="card"' not in after and 'data-promo-slot="side"' in after)
    out["关掉时编号不像样：400"] = client.post("/promo/close", data={"id": "A B", "token": token}).status_code == 400
    app_settings.set_value(promo.CLOSED_KEY, None)

    app_settings.set_value("update_auto", False)
    off = client.post("/promo/refresh", data={"token": token}).get_json()
    home = client.get("/").get_data(as_text=True)
    out["开关关着：不显示、不读清单（页面上没有读清单的脚本，接口回 off）"] = (
        off["off"] and "data-promo=" not in home and "/promo/refresh" not in home)
    app_settings.set_value("update_auto", True)
    return out


def telemetry_checks():
    out = {}
    telemetry.set_consent(False)
    out["没开匿名统计：不记"] = telemetry.add_activity(promo={"acc_2612": [1, 0, 0, 0, 0]}) is False
    telemetry.set_consent(True)
    day = datetime.now().strftime("%Y-%m-%d")
    telemetry.add_activity(promo={"acc_2612": [3, 1, 2, 0, 0]})
    telemetry.add_activity(promo={"acc_2612": [1, 0, 1, 1, 1], "Bad": [1, 0, 0, 0, 0], "short": [1, 2],
                                  "neg": [-1, 0, 0, 0, 0], "flag": [True, 0, 0, 0, 0], "zero": [0, 0, 0, 0, 0]})
    saved = json.loads(telemetry.DAILY_PATH.read_text(encoding="utf-8"))[day]
    out["按天累加 [侧边栏展示, 侧边栏点击, 总览页展示, 总览页点击, 关掉]；编号、个数、负数、真假、全 0 不对的不记"] = (
        saved.get("promo") == {"acc_2612": [4, 1, 3, 1, 1]})
    client = panel_app.app.test_client()
    client.post("/telemetry/activity", data={"token": panel_app.app.config["TOKEN"], "page": "overview", "seconds": "0",
                                             "open": "0", "promo": json.dumps({"acc_2612": [1, 0, 0, 0, 0]})})
    client.post("/telemetry/activity", data={"token": panel_app.app.config["TOKEN"], "page": "overview", "seconds": "0",
                                             "open": "0", "promo": "不是 JSON"})
    saved = json.loads(telemetry.DAILY_PATH.read_text(encoding="utf-8"))[day]
    out["页面报上来的（/telemetry/activity 的 promo）也记；不是 JSON 的不管"] = saved["promo"]["acc_2612"][0] == 5

    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    data = json.loads(telemetry.DAILY_PATH.read_text(encoding="utf-8"))
    data[yesterday] = {"pages": {"overview": [60, 1]}, "promo": {"acc_2612": [2, 1, 0, 0, 0]}}
    data["2026-01-01"] = {"pages": {"overview": [60, 1]}}
    telemetry.DAILY_PATH.write_text(json.dumps(data), encoding="utf-8")
    app_settings.set_value(telemetry.DAILY_FROM_KEY, "2020-01-01")
    conn = storage.connect(panel_app.app.config["DB"])
    try:
        pending = telemetry.daily_pending(conn, datetime.now().strftime("%Y-%m-%d"))
    finally:
        conn.close()
    days = {d["day"]: d for d in pending}
    out["跟使用情况一起发：有赞助位的那天多一项 promo，没有的那天不带"] = (
        days.get(yesterday, {}).get("promo") == {"acc_2612": [2, 1, 0, 0, 0]}
        and all("promo" not in d for k, d in days.items() if k != yesterday))
    base = (ROOT / "panel" / "templates" / "base.html").read_text(encoding="utf-8")
    out["页面脚本：展示看得见才算、点击、关掉都记，跟页面时长一起报"] = (
        "getClientRects().length" in base and "evoActivity.promo" in base and 'form.append("promo"' in base)
    telemetry.set_consent(False)
    return out


def tool_checks():
    import csv
    import sys
    import tempfile
    import cv2
    import numpy as np
    from _bootstrap import add_tools_path

    add_tools_path()
    import promo as promo_tool  # noqa: E402  tools/promo.py
    from release import Stop  # noqa: E402
    out = {}
    folder = Path(tempfile.mkdtemp(prefix="evo-promo-tool-", dir=storage.DB_PATH.parent))
    cv2.imwrite(str(folder / "acc.png"), np.full((368, 736, 3), 128, np.uint8))
    cv2.imwrite(str(folder / "square.png"), np.full((400, 400, 3), 128, np.uint8))

    def write(rows):
        with (folder / "赞助.csv").open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows([promo_tool.COLUMNS, *rows])
        return promo_tool.read_table(folder / "赞助.csv")

    good = ["acc_2612", "都放", "acc.png", "某某加速器", "Apex 专线", "新用户免费试用", "https://example.com/apex", "", "2026-12-10",
            "2026-12-31", ">=0.8.2", ""]
    items, images = promo_tool.check(write([good]), folder)
    data = promo_tool.build(items)
    shown = promo.clean(data)
    out["工具：好的一行 → Evo 读得出来（两个位置、标签默认广告、SHA-256 对得上、权重 1）"] = (
        len(shown) == 1 and shown[0]["slots"] == ["side", "card"] and shown[0]["tag"] == "广告" and shown[0]["weight"] == 1
        and shown[0]["sha256"] == hashlib.sha256(images["acc.png"]).hexdigest() and shown[0]["until"] == "2026-12-31")
    bad = [["Bad", "到处", "square.png", "", "标题" * 11, "", "http://x.com", "特价", "12-10", "", "新版", "0"],
           ["acc_2612", "侧边栏", "missing.png", "示例赞助商", "", "", "https://x.com", "", "", "", "", ""]]
    try:
        promo_tool.check(write([good, *bad]), folder)
        message = ""
    except Stop as e:
        message = str(e)
    wanted = ("编号要小写字母开头", "位置要写", "要 2:1", "赞助商是空的", "标题最多 20 个字", "链接要 https://", "标签要写",
              "开始要写成", "版本写法不对", "权重要是", "编号「acc_2612」重复了", "找不到图片 missing.png", "还是示例")
    missing = [w for w in wanted if w not in message]
    out["工具：不对的一起列出来停下（" + "、".join(wanted) + "）" + (f"：没说 {missing}" if missing else "")] = not missing
    preview = folder / "preview"
    code = None
    old_argv = sys.argv
    try:
        sys.argv = ["promo.py", "--file", str(folder / "赞助.csv"), "--out", str(preview)]
        write([good])
        code = promo_tool.main()
    finally:
        sys.argv = old_argv
    out["工具：--out 写本机预览（清单 + 图片），不上传"] = (
        code == 0 and promo.clean(json.loads((preview / "promo.json").read_text(encoding="utf-8")))[0]["id"] == "acc_2612"
        and (preview / "acc.png").exists())
    return out


def main():
    print("赞助位（清单、下载、挑哪一条、页面、接口、计数）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old_url = promo.URL
    promo.URL = f"http://127.0.0.1:{server.server_address[1]}/promo/promo.json"
    db = storage.DB_PATH.parent / "promo-test.db"
    conn = storage.connect(db)
    storage.insert_match(conn, {"player_name": "ImperialHzd", "ended_at": "2026-11-15 20:00:00", "mode": "ranked", "placement": 3})
    conn.close()
    panel_app.app.config["DB"] = str(db)
    try:
        return report({**format_checks(), **refresh_checks(), **pick_checks(), **page_checks(), **telemetry_checks(), **tool_checks()})
    finally:
        promo.URL = old_url
        server.shutdown()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
