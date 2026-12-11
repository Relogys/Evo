"""设置页的「收支公示」（finance_data.py、_finance.html、settings.html 的脚本、tools/finance.py，2026-12-02）。
不联网：finance.json 由本机的小服务器冒充。

- 只有打开设置页、脚本来取 /settings/finance 时才下载；请求只带"Evo/<版本号>"；10 分钟内不重下
- 和"自动检查新版本"共用开关：关着时不联网（有存着的显示存着的），点"读取"（?load=1）才读这一次
- 卡片：绿字收入、红字支出（写着"收入""支出"和 + / −）；点开弹窗明细四列：类型、名称、金额、备注，按文件里的顺序
- 合计按分加（不用浮点数加，0.1 + 0.2 不会变成 0.30000000000000004）；格式不对的行去掉，名称、备注只当纯文字
- 这次没读到：用存着的并说明；也没存着的：写原因和"重试"；线上没有这个文件（404）：删掉存着的、整张卡片藏起来
- tools/finance.py：表的检查（类型、金额、示例）、生成的文件 Evo 读得出来

运行：python tests/test_finance.py
"""

import html as html_lib
import http.server
import json
import os
import re
import threading
from pathlib import Path

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import finance_data
import panel_app
import storage

ROOT = Path(__file__).resolve().parent.parent
from _bootstrap import add_tools_path, panel_css

add_tools_path()
import finance as finance_tool  # noqa: E402  tools/finance.py
from release import Stop  # noqa: E402

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连

GOOD = {"v": 1, "updated": "2026-12-02", "items": [
    {"kind": "in", "name": "Mirror酱 分成", "amount": 0.1, "note": "11 月"},
    {"kind": "out", "name": "域名 evotracker.cn", "amount": 38},
    {"kind": "in", "name": "打赏 <b>粗</b>", "amount": 0.2, "note": "<script>alert(1)</script>"},
    {"kind": "out", "name": "Cloudflare", "amount": 1234.5, "note": "每月 5 美元"},
    {"kind": "out", "name": "负数", "amount": -1},           # 去掉：负数
    {"kind": "out", "name": "三位小数", "amount": 1.234},     # 去掉：超过两位小数
    {"kind": "gift", "name": "不认识的类型", "amount": 1},     # 去掉
    {"kind": "in", "name": "", "amount": 1},                  # 去掉：没有名称
    {"kind": "in", "name": "金额是文字", "amount": "100"},     # 去掉
    {"kind": "in", "name": "金额是真假", "amount": True},      # 去掉
]}


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # 收到的请求：(路径, 请求头)
    status = 200
    body = b"{}"

    def do_GET(self):  # noqa: N802
        self.requests.append((self.path, dict(self.headers)))
        data = self.body if self.status == 200 else b"not found"
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def text(html):
    """网页 → 看到的字（去掉标签，&lt; 这类换回原来的字）。"""
    return html_lib.unescape(" ".join(re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>", " ", html, flags=re.S)).split()))


def table_rows(html):
    body = re.search(r"<tbody>(.*?)</tbody>", html, re.S)
    return [[text(cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            for row in re.findall(r"<tr>(.*?)</tr>", body.group(1) if body else "", re.S)]


def tool_checks():
    out = {}
    folder = storage.DB_PATH.parent
    table = folder / "收支.csv"
    table.write_text("类型,名称,金额,备注\n收入,Mirror酱 分成,\"1,280.50\",11 月\n支出,域名,¥38,一年\n\n"
                     "支出,Cloudflare,36.2,\"每月 5 美元，按付款那天的汇率\"\n", encoding="utf-8-sig")
    data = finance_tool.build(finance_tool.check(finance_tool.read_table(table)))
    shown = finance_data.clean(data)
    out["工具：带 ¥ 和千位逗号的金额认得出，空行跳过，生成的文件 Evo 读得出来、合计对"] = (
        [i["name"] for i in shown["items"]] == ["Mirror酱 分成", "域名", "Cloudflare"]
        and shown["income"] == 128050 and shown["expense"] == 7420 and shown["items"][2]["note"].startswith("每月 5 美元"))

    table.write_bytes("类型,名称,金额,备注\n支出,域名,38,\n".encode("gb18030"))
    out["工具：Excel 默认存的 GBK 也认"] = len(finance_tool.check(finance_tool.read_table(table))) == 1

    def problems(csv_text):
        table.write_text(csv_text, encoding="utf-8")
        try:
            finance_tool.check(finance_tool.read_table(table))
        except Stop as e:
            return str(e)
        return ""

    bad = problems("类型,名称,金额,备注\n赚钱,,-3,\n支出,x,1.234,\n收入,示例：分成,1,\n")
    out["工具：类型不对、名称空、负数、三位小数、示例都一起列出来停下"] = all(
        word in bad for word in ("第 2 行：类型要写", "第 2 行：名称是空的", "第 2 行：金额", "第 3 行：金额", "第 4 行：还是示例"))
    out["工具：表头不对停下"] = "表头" in problems("类型,名称,金额\n收入,a,1\n")
    out["工具：多出一列（备注里的英文逗号没括起来）停下"] = "多了一列" in problems("类型,名称,金额,备注\n收入,a,1,b,c\n")
    table.unlink()
    return out


def checks():
    out = {}
    client = panel_app.app.test_client()

    def card(query=""):
        return client.get("/settings/finance" + query).get_data(as_text=True)

    shown = finance_data.clean(GOOD)
    out["格式不对的行去掉（负数、三位小数、不认识的类型、没名称、金额不是数字）"] = len(shown["items"]) == 4
    out["合计按分加：0.1 + 0.2 收入是 ¥0.30，支出 ¥1,272.50"] = (
        finance_data.money(shown["income"]) == "¥0.30" and finance_data.money(shown["expense"]) == "¥1,272.50")
    out["水位 = 结余占收入的比例：收入 1000、支出 250 是 0.75；支出比收入多、没有收入都是 0（空池子）"] = (
        finance_data.level({"income": 100000, "expense": 25000}) == 0.75
        and finance_data.level({"income": 100, "expense": 200}) == 0 and finance_data.level({"income": 0, "expense": 0}) == 0)
    out["整个格式不对（版本号、items 不是列表）返回 None"] = (
        finance_data.clean({"v": 2, "items": []}) is None and finance_data.clean({"v": 1, "items": {}}) is None)

    # ---- 开关关着：不联网 ----
    app_settings.set_value("update_auto", False)
    finance_data.forget()
    Handler.status, Handler.body = 200, json.dumps(GOOD).encode("utf-8")
    Handler.requests.clear()
    off = card()
    out["自动检查关着、没存着的：不联网，写\"点一下才联网读取\"和\"读取收支\"按钮"] = (
        not Handler.requests and "点一下才联网读取" in off and "data-finance-load" in off and "finance-dialog" in off
        and "<dialog" not in off)

    loaded = card("?load=1")
    path, headers = Handler.requests[0] if Handler.requests else ("", {})
    out["点了\"读取\"：下载一次，只带 Evo 的版本号"] = (
        len(Handler.requests) == 1 and path == "/finance.json" and headers.get("User-Agent") == f"Evo/{storage.APP_VERSION}")
    out["卡片：绿字收入 +¥0.30、红字支出 −¥1,272.50，写着\"收入\"\"支出\"、截至哪天"] = (
        re.search(r'finance-label">收入</span>\s*<span class="num finance-amount finance-in">\+¥0\.30<', loaded) is not None
        and re.search(r'finance-label">支出</span>\s*<span class="num finance-amount finance-out">−¥1,272\.50<', loaded) is not None
        and "截至" in text(loaded) and "2026-12-02" in loaded and 'aria-haspopup="dialog"' in loaded)
    out["水池：卡片里有画布（读屏软件跳过）；支出比收入多：水位 0、标 data-deficit（画红色波浪线），读屏念\"支出比收入多\""] = (
        re.search(r'<canvas class="finance-water" data-level="0" data-deficit="1" aria-hidden="true">', loaded) is not None
        and '<span class="sr-only">结余 −¥1,272.20，支出比收入多。</span>' in loaded)
    rows = table_rows(loaded)
    out["明细四列（类型、名称、金额、备注），按文件里的顺序，收入 +、支出 −"] = (
        re.findall(r'<th scope="col"[^>]*>([^<]+)</th>', loaded) == ["类型", "名称", "金额", "备注"]
        and [r[:3] for r in rows] == [["收入", "Mirror酱 分成", "+¥0.10"], ["支出", "域名 evotracker.cn", "−¥38.00"],
                                       ["收入", "打赏 <b>粗</b>", "+¥0.20"], ["支出", "Cloudflare", "−¥1,234.50"]]
        and rows[0][3] == "11 月" and rows[1][3] == "")
    out["名称、备注只当纯文字（HTML 被转义）"] = "<b>粗</b>" not in loaded and "<script>alert" not in loaded \
        and "&lt;script&gt;" in loaded

    Handler.requests.clear()
    cached_off = card()
    out["关着、有存着的：不联网，显示存着的，说明\"自动检查新版本关着\"，给\"读取最新\""] = (
        not Handler.requests and "+¥0.30" in cached_off and "自动检查新版本关着" in cached_off and "读取最新" in cached_off)

    # ---- 开关开着：打开设置页自动读 ----
    app_settings.set_value("update_auto", True)
    card()
    out["开着、10 分钟内读过：不重下"] = not Handler.requests
    saved = json.loads(finance_data.CACHE_PATH.read_text(encoding="utf-8"))
    saved["fetched"] -= finance_data.FRESH + 5
    finance_data.CACHE_PATH.write_text(json.dumps(saved), encoding="utf-8")
    Handler.body = json.dumps({**GOOD, "items": GOOD["items"][:2]}).encode("utf-8")
    fresh = card()
    out["开着、超过 10 分钟：重新下载，换上新的；没有\"关着\"的说明"] = (
        len(Handler.requests) == 1 and "+¥0.10" in fresh and "自动检查新版本关着" not in fresh)
    Handler.body = json.dumps({"v": 1, "updated": "2026-12-02", "items": [
        {"kind": "in", "name": "分成", "amount": 1000}, {"kind": "out", "name": "域名", "amount": 250}]}).encode("utf-8")
    half = card("?load=1")
    out["有结余时：水位 0.75、没有 data-deficit，读屏念\"结余 ¥750.00，占收入的 75%\""] = (
        'data-level="0.75" aria-hidden' in half and "data-deficit" not in half and "结余 ¥750.00，占收入的 75%。" in half)

    # ---- 没读到 ----
    saved = json.loads(finance_data.CACHE_PATH.read_text(encoding="utf-8"))
    saved["fetched"] -= finance_data.FRESH + 5
    finance_data.CACHE_PATH.write_text(json.dumps(saved), encoding="utf-8")
    Handler.status = 500
    failed = card()
    out["服务器出错、有存着的：显示存着的，说明这次没读到（原因、几点读到的），给\"重试\""] = (
        "+¥1,000.00" in failed and "这次没读到（服务器回了 HTTP 500）" in failed and "重试" in failed)
    Handler.status, Handler.body = 200, b"not json"
    out["格式不对：说\"文件的格式不对\""] = "文件的格式不对" in card("?load=1")
    finance_data.forget()
    Handler.status = 500
    nothing = card()
    out["没读到、也没存着的：写原因和\"重试\"按钮，没有弹窗"] = (
        "没有读到（服务器回了 HTTP 500）" in nothing and "data-finance-load" in nothing and "<dialog" not in nothing)

    # ---- 线上没有这个文件 ----
    Handler.status, Handler.body = 200, json.dumps(GOOD).encode("utf-8")
    card("?load=1")
    Handler.status = 404
    missing = card("?load=1")
    out["线上没有这个文件（404）：删掉存着的，卡片标成藏起来（data-finance-missing）"] = (
        "data-finance-missing" in missing and not finance_data.CACHE_PATH.exists() and "¥" not in missing)

    # ---- 设置页 ----
    page = client.get("/settings").get_data(as_text=True)
    section = re.search(r'<section class="card finance-card".*?</section>', page, re.S)
    out["设置页：右边一列有「收支公示」卡片，打开时先写\"正在读取…\"、不联网（脚本再来取）"] = (
        section is not None and "收支公示" in section.group(0) and "正在读取…" in section.group(0)
        and 'aria-busy="true"' in section.group(0) and "/settings/finance" in page)
    css = panel_css()
    out["样式：收入用 --good、支出用 --bad"] = (
        re.search(r"\.finance-in \{ color: var\(--good\); \}", css) is not None
        and re.search(r"\.finance-out \{ color: var\(--bad\); \}", css) is not None)
    script = client.get("/static/finance_water.js")
    water = script.get_data(as_text=True)
    script.close()
    out["水池的脚本：设置页引入了、能取到；水面平静了就停（不一直画）、关了动画效果不动；深浅两套主题都有水的颜色"] = (
        "finance_water.js" in page and script.status_code == 200 and "evoFinanceWater" in water
        and "prefers-reduced-motion" in water and "STILL" in water and "dataset.deficit" in water and "--bad" in water
        and len(re.findall(r"--water-rgb: [\d, ]+; --water-top: [\d.]+; --water-bottom: [\d.]+; --water-line: [\d.]+;", css)) == 2)
    return out


def main():
    print("收支公示（下载、开关、卡片、明细、没读到、撤下、发布工具）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old_url = finance_data.URL
    finance_data.URL = f"http://127.0.0.1:{server.server_address[1]}/finance.json"
    db = storage.DB_PATH.parent / "finance-test.db"
    storage.connect(db).close()
    panel_app.app.config["DB"] = str(db)
    try:
        return report({**checks(), **tool_checks()})
    finally:
        finance_data.URL = old_url
        server.shutdown()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
