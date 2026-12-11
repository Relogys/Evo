"""总览页"关注我"：开发者的 B 站、小黑盒主页、Evo 官网和 Oopz 频道（panel_overview.FOLLOW_LINKS、overview.html、panel/static/brands/）。
不用截图，不开浏览器（用 Flask 自带的测试客户端）。

- 总览页"关注我"那一栏有四个按钮（Oopz 频道是 2026-11-21 用户要求加的），地址是正式地址（不带分享追踪参数），交给系统浏览器打开（target="_blank"、rel="noopener noreferrer"）；
  没有"关注我"三个字（2026-11-15 用户要求去掉），读屏软件照样念得出这一块是什么
- 有对局时在左边一列"最近对局"下面（2026-10-28 用户要求）；没有对局时也显示
- 四个图标是写对了的 SVG、单色（颜色跟随文字）、不引用别的文件，面板能取到
- 设置页"关于 Evo"最下面的"支持我"（2026-10-28）：连着三个弹窗（文字是用户写的原文），最后一个是开发者的微信收款码
- "Evo 官方合作小程序：派圈助手"（2026-10-28 起在右上角、每一页都有；2026-11-15 用户要求挪到总览页"关注我"那一栏，和另外几个按钮并列）：
  前面是派圈助手的图标，样子和另外几个按钮一样，点了弹出小程序码（弹窗、码、扫码说明、关闭）；右上角不再有；
  没有小程序码图片时不显示；有图片时两张都是真的 PNG、面板能取到，文件夹里有许可说明
- 设置页"关于 Evo"下面的鸣谢卡片（2026-11-07）：开发者（只有黄指导，链到 GitHub）→ 贡献者（2026-12-03：合并 PR 最多的前五名，
  名单的读法见 test_contributors.py）→ 官方合作（派圈助手，弹同一个小程序码；
  后面是 APEX DATA TOOLBOX · 薄荷佬，2026-12-02 加的，链到他的网站）→ 特别鸣谢

运行：python tests/test_follow.py
"""

import contextlib
import re
import tempfile
from unittest import mock
import xml.etree.ElementTree as ET
from pathlib import Path

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import panel_app
import panel_overview
import panel_settings
import storage
from paths import PANEL_DIR

FOLDER = Path(tempfile.mkdtemp(prefix="evo-follow-", dir=storage.DB_PATH.parent.parent))  # 在测试的临时数据文件夹里
PNG_HEADER = bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10])  # PNG 文件开头的 8 个字节
EXPECTED = {"哔哩哔哩": "https://space.bilibili.com/26649278",
            "小黑盒": "https://www.xiaoheihe.cn/app/user/profile/765d6910c805",
            "Evo 官网": "https://evotracker.cn/",
            "Oopz 频道": "https://oopz.cn/i/iBXsvV"}


def follow_section(page):
    """总览页"关注我"那一块（整个 <section>），没有时是空字符串。"""
    found = re.search(r'<section class="card follow-card".*?</section>', page, re.S)
    return found.group(0) if found else ""


def follow_links(page):
    """总览页"关注我"那一块里的链接按钮：[(名字, 地址, 整个 <a> 标签)]（派圈助手是 <button>，不在里面）。"""
    return [(" ".join(re.sub(r"<[^>]+>", " ", body).split()).removesuffix(" ↗"), href, tag)
            for tag, href, body in re.findall(r'(<a [^>]*href="([^"]+)"[^>]*>)(.*?)</a>', follow_section(page), re.S)]


def main():
    print("总览页\"关注我\"：B 站、小黑盒、Evo 官网、Oopz 频道、派圈助手；设置页支持我、鸣谢卡片")
    path = FOLDER / "follow.db"
    conn = storage.connect(path)
    storage.insert_match(conn, {"ended_at": "2026-10-22 20:00:00", "placement": 3, "legend": "恶灵"})
    conn.close()
    empty = FOLDER / "empty.db"
    storage.connect(empty).close()

    panel_app.app.config.update(DB=path, TESTING=True)
    client = panel_app.app.test_client()
    page = client.get("/").get_data(as_text=True)
    links = follow_links(page)
    panel_app.app.config["DB"] = empty
    empty_links = follow_links(panel_app.app.test_client().get("/").get_data(as_text=True))
    panel_app.app.config["DB"] = path

    icons = {}
    for f in panel_overview.FOLLOW_LINKS:
        text = (PANEL_DIR / "static" / f["icon"]).read_text(encoding="utf-8")
        try:
            root = ET.fromstring(text)
            icons[f["name"]] = {"svg": root.tag.endswith("svg"), "color": root.get("fill") == "currentColor",
                                "paths": len(root.findall("{http://www.w3.org/2000/svg}path")),
                                "external": bool(re.search(r'href=|url\(|<image', text)),
                                "served": client.get("/static/" + f["icon"]).status_code}
        except ET.ParseError:
            icons[f["name"]] = {}

    checks = {
        "总览页\"关注我\"那一栏，四个链接按钮：哔哩哔哩、小黑盒、Evo 官网、Oopz 频道": [name for name, _, _ in links] == list(EXPECTED),
        "去掉了\"关注我\"三个字（没有标题），读屏软件照样念得出这一块是什么": bool(follow_section(page)) and (
            "<h2" not in follow_section(page) and ">关注我<" not in follow_section(page)
            and 'aria-label="关注我、官方合作小程序"' in follow_section(page)),
        "地址是正式地址（不带分享追踪参数）": {name: href for name, href, _ in links} == EXPECTED,
        "交给系统浏览器打开（target=_blank、rel=noopener noreferrer）":
            bool(links) and all('target="_blank"' in tag and 'rel="noopener noreferrer"' in tag for _, _, tag in links),
        "没有对局时也显示": [name for name, _, _ in empty_links] == list(EXPECTED),
        "有对局时在左边一列\"最近对局\"下面（不在最下面占满一行）":
            -1 < page.find('class="card list-card"') < page.find('class="card follow-card"') < page.find('class="ov-side"'),
        "四个图标都是写对了的 SVG": all(i.get("svg") and i.get("paths") for i in icons.values()) and len(icons) == 4,
        "图标单色、颜色跟随文字（fill=currentColor）": all(i.get("color") for i in icons.values()),
        "图标不引用别的文件（不联网）": all(i.get("external") is False for i in icons.values()),
        "面板能取到图标": all(i.get("served") == 200 for i in icons.values()),
    }
    checks.update(partner_checks(client))
    checks.update(support_checks(client))
    checks.update(credits_checks(client))
    return report(checks)


def credits_checks(client):
    """设置页"关于 Evo"下面的鸣谢卡片（2026-11-07）：开发者 → 贡献者（2026-12-03）→ 官方合作 → 特别鸣谢。"""
    def card(partner_qr, **patch):  # 小程序码是每一页都有的（panel_app），鸣谢名单在设置页（panel_settings）
        names = mock.patch.multiple(panel_settings, **patch) if patch else contextlib.nullcontext()
        with mock.patch.object(panel_app, "partner_qr", partner_qr), names:
            page = client.get("/settings").get_data(as_text=True)
        found = re.search(r'<section class="card credits-card".*?</section>', page, re.S)
        return page, found.group(0) if found else ""

    people = ({"login": "KellyCaesar", "merged": 3, "url": "https://github.com/KellyCaesar", "avatar": "avatars/KellyCaesar.png"},
              {"login": "EvilScho1ar", "merged": 2, "url": "https://github.com/EvilScho1ar", "avatar": "avatars/EvilScho1ar.png"},
              {"login": "CuteLittleSky", "merged": 2, "url": "https://github.com/CuteLittleSky", "avatar": "avatars/CuteLittleSky.png"},
              {"login": "wzxlll33", "merged": 1, "url": "https://github.com/wzxlll33", "avatar": None})  # 没有头像图片
    page, credits = card(partner_qr=lambda: panel_app.PARTNER_QR, CONTRIBUTORS=people)
    _, no_partner = card(partner_qr=lambda: None)
    _, no_thanks = card(partner_qr=lambda: panel_app.PARTNER_QR, THANKS=())
    _, no_contributors = card(partner_qr=lambda: panel_app.PARTNER_QR, CONTRIBUTORS=())
    _, no_avatar = card(partner_qr=lambda: panel_app.PARTNER_QR, github_avatar=lambda login, folder=None: None)
    blank = r'target="_blank" rel="noopener noreferrer"'
    dev_block = re.search(r'<div class="credit credit-devs">.*?</a>\s*</div>', credits, re.S)
    dev_block = dev_block.group(0) if dev_block else ""
    devs = re.findall(r'<a class="credit-dev credit-spot" href="([^"]+)" ' + blank + r'\s+aria-label="([^"]+)">'
                      r'.*?<span class="credit-dev-name">([^<]+)</span>', dev_block, re.S)
    contrib_block = re.search(r'<div class="credit credit-contributors">.*?</ol>', credits, re.S)
    contrib_block = contrib_block.group(0) if contrib_block else ""
    rows = re.findall(r'<a class="contrib-row credit-spot( contrib-top\d)?" href="([^"]+)"\s+' + blank + r'\s+aria-label="([^"]+)">'
                      r'\s*<span class="contrib-rank" aria-hidden="true">(\d)</span>\s*(<img [^>]+>|<span [^>]+>[^<]*</span>)'
                      r'\s*<span class="contrib-name">([^<]+)</span>'
                      r'\s*<span class="contrib-count" aria-hidden="true"><span class="num">(\d+)</span>PR</span>', contrib_block)
    avatars = [re.search(r'src="([^"]+)"', av).group(1) if av.startswith("<img") else av for _, _, _, _, av, _, _ in rows]
    # 合并过 PR 的人超过 5 个（2026-12-04 用户要的"查看全部贡献者"）：排行榜只列前五，其余点了展开一排头像
    crowd = people + tuple({"login": u, "merged": 1, "url": f"https://github.com/{u}", "avatar": a} for u, a in
                           (("MirrorChyanDesu", "avatars/MirrorChyanDesu.png"), ("C1ouD220", "avatars/C1ouD220.png"),
                            ("Koi-leo", None), ("Late", "avatars/Late.png")))
    _, many = card(partner_qr=lambda: panel_app.PARTNER_QR, CONTRIBUTORS=crowd)
    more = re.search(r'<details class="contrib-more">.*?</details>', many, re.S)
    more = more.group(0) if more else ""
    many_rows = re.findall(r'<a class="contrib-row ', many)
    wall = re.findall(r'<a class="contrib-wall-item" href="([^"]+)" ' + blank + r'\s+data-tip="([^"]+)"\s+aria-label="([^"]+)">'
                      r'\s*(<img [^>]+>|<span [^>]+>[^<]*</span>)\s*</a>', more)
    thanks = re.search(r'<ul class="thanks-list">(.*?)</ul>', credits, re.S)
    thanks = re.findall(r"<li>([^<]+)</li>", thanks.group(1)) if thanks else []
    return {
        "设置页右边一列：\"关于 Evo\"下面是鸣谢卡片": -1 < page.find('class="settings-side"') < page.find("about-card")
            < page.find("credits-card"),
        "顺序：开发者 → 贡献者 → 官方合作 → 特别鸣谢（放最下面）":
            -1 < credits.find(">开发者<") < credits.find(">贡献者 <small>") < credits.find(">官方合作<") < credits.find(">特别鸣谢<"),
        "开发者：只有黄指导（2026-12-03），一行头像 + 名字 + \"作者 · GitHub ↗\"，点了用浏览器打开 GitHub 主页，读屏念得出是谁":
            devs == [("https://github.com/AugustHuangMX", "黄指导（作者），用浏览器打开 GitHub 主页", "黄指导")]
            and [d["url"] for d in panel_settings.DEVELOPERS] == ["https://github.com/AugustHuangMX"]
            and 'src="/static/avatars/AugustHuangMX.png"' in dev_block and "作者 · <span class=\"credit-dev-link\">GitHub ↗</span>" in dev_block,
        "贡献者（排行榜样式，2026-12-03 用户选的）：按名单的顺序一人一行，名次、头像、GitHub 用户名、合并了几个 PR，点了用浏览器打开 GitHub 主页":
            [(rank, url, name, n) for _, url, _, rank, _, name, n in rows] == [
                ("1", "https://github.com/KellyCaesar", "KellyCaesar", "3"), ("2", "https://github.com/EvilScho1ar", "EvilScho1ar", "2"),
                ("3", "https://github.com/CuteLittleSky", "CuteLittleSky", "2"), ("4", "https://github.com/wzxlll33", "wzxlll33", "1")],
        "贡献者：前三名金银铜（contrib-top1~3），第四名起没有": [top.strip() for top, *_ in rows]
            == ["contrib-top1", "contrib-top2", "contrib-top3", ""],
        "贡献者：读屏念\"第几名 谁，合并了几个 PR\"（名次、数字本身读屏跳过，不单念一个数）":
            [label for _, _, label, *_ in rows][0] == "第 1 名 KellyCaesar，合并了 3 个 PR，用浏览器打开 GitHub 主页",
        "贡献者：有头像图片的显示头像（读屏跳过），没有的显示名字的第一个字":
            avatars[:3] == ["/static/avatars/KellyCaesar.png", "/static/avatars/EvilScho1ar.png", "/static/avatars/CuteLittleSky.png"]
            and avatars[3] == '<span class="credit-av credit-av-letter contrib-av" aria-hidden="true">w</span>'
            and all('alt=""' in av for _, _, _, _, av, _, _ in rows[:3]),
        "开发者没有头像图片时也显示名字的第一个字": '<span class="credit-av credit-av-letter credit-dev-av" aria-hidden="true">黄</span>' in no_avatar,
        "鸣谢卡片里鼠标在哪行哪行亮一圈光（页面上有改 --mx、--my 的脚本）": "credit-spot" in page and 'setProperty("--mx"' in page,
        "合并过 PR 的不超过 5 人时没有\"查看全部贡献者\"": "contrib-more" not in credits,
        "超过 5 人：排行榜只列前五，下面\"查看全部贡献者（还有 3 位）\"，展开以后是\"收起\"（details 自带展开收起，一开始收着）":
            len(many_rows) == panel_settings.CONTRIB_TOP == 5
            and bool(re.search(r'<summary class="contrib-more-btn">\s*<span class="contrib-more-show">查看全部贡献者'
                               r'<span class="contrib-more-n">（还有 3 位）</span></span>\s*<span class="contrib-more-hide">收起</span>', more))
            and '<details class="contrib-more">' in more,
        "展开的是一排头像，顺序接着排行榜（第 6 名起），点了用浏览器打开 GitHub 主页，鼠标放上去的提示写名字和 PR 数":
            [(url, tip) for url, tip, _, _ in wall] == [
                ("https://github.com/C1ouD220", "C1ouD220 · 1 PR"), ("https://github.com/Koi-leo", "Koi-leo · 1 PR"),
                ("https://github.com/Late", "Late · 1 PR")],
        "展开的头像：读屏念第几名、谁、几个 PR；没有头像图片的显示名字的第一个字":
            [label for _, _, label, _ in wall][0] == "第 6 名 C1ouD220，合并了 1 个 PR，用浏览器打开 GitHub 主页"
            and [label for _, _, label, _ in wall][-1].startswith("第 8 名 Late，")
            and 'src="/static/avatars/C1ouD220.png"' in wall[0][3]
            and wall[1][3] == '<span class="credit-av credit-av-letter contrib-wall-av" aria-hidden="true">K</span>',
        "贡献者名单空了不显示\"贡献者\"，开发者照样在": ">贡献者 <" not in no_contributors and "contrib-board" not in no_contributors
            and ">开发者<" in no_contributors,
        "官方合作：派圈助手按钮，点了弹出同一个小程序码": "data-partner-open" in credits and ">派圈助手<" in credits,
        "官方合作：派圈助手后面是 APEX DATA TOOLBOX · 薄荷佬，点了用浏览器打开他的网站（2026-12-02）":
            -1 < credits.find(">派圈助手<") < credits.find("partner-link")
            and bool(re.search(r'<a class="partner-btn partner-link" href="https://www\.bohedata\.site/" target="_blank" '
                               r'rel="noopener noreferrer"', credits))
            and ">APEX DATA TOOLBOX<" in credits and ">薄荷佬<" in credits,
        "没有小程序码图片时只少派圈助手，薄荷佬照样在": ">官方合作<" in no_partner and ">派圈助手<" not in no_partner
            and "partner-link" in no_partner,
        "特别鸣谢：名单里的名字都在、按顺序，一样大（不带字号档位）": thanks == list(panel_settings.THANKS) and bool(thanks),
        "名单空了不显示\"特别鸣谢\"": ">特别鸣谢<" not in no_thanks and ">开发者<" in no_thanks,
    }


def partner_checks(client):
    """总览页"关注我"那一栏里的"Evo 官方合作小程序：派圈助手"（2026-11-15 从右上角挪过来）。
    小程序码图片在不在都要能测：用 mock 换掉"有没有这张图"。"""
    with mock.patch.object(panel_app, "partner_qr", return_value=panel_app.PARTNER_QR):
        overview = client.get("/").get_data(as_text=True)
        others = [client.get(url).get_data(as_text=True) for url in ("/matches", "/stats", "/stats?view=all", "/settings")]
    with mock.patch.object(panel_app, "partner_qr", return_value=None):
        without = client.get("/").get_data(as_text=True)
    section = follow_section(overview)
    button = re.search(r'<button [^>]*data-partner-open[^>]*>.*?</button>', section, re.S)
    button = button.group(0) if button else ""
    dialog = re.search(r'<dialog class="dialog partner-dialog".*?</dialog>', overview, re.S)
    dialog = dialog.group(0) if dialog else ""
    out = {
        "总览页\"关注我\"那一栏有按钮\"Evo 官方合作小程序：派圈助手\"，放在链接按钮后面":
            "Evo 官方合作小程序：</span><span class=\"partner-name\">派圈助手" in button
            and -1 < section.find("Oopz 频道") < section.find("data-partner-open"),
        "样子和另外几个按钮一样（.btn），会弹窗（aria-haspopup）": 'class="btn follow-partner"' in button
            and 'aria-haspopup="dialog"' in button,
        "点了弹出小程序码：弹窗里有码（读屏写着是什么）、扫码说明、关闭按钮":
            f'src="/static/{panel_app.PARTNER_QR}"' in dialog and 'alt="派圈助手的小程序码"' in dialog and "扫一扫" in dialog
            and "data-partner-close" in dialog and 'querySelectorAll("[data-partner-open]")' in overview,
        "右上角不再有这个按钮（总览、战绩、数据、全体玩家、设置页）": all(
            "partner" not in page.split("</header>")[0] for page in [overview, *others]),
        "设置页鸣谢卡片里的派圈助手照样能弹出小程序码": 'id="partner-dialog"' in others[-1]
            and "data-partner-open" in others[-1],
        "没有小程序码图片时不显示按钮和弹窗": "data-partner-open" not in without and "partner-dialog" not in without,
    }
    image = PANEL_DIR / "static" / panel_app.PARTNER_QR
    if image.is_file():
        reply = client.get(f"/static/{panel_app.PARTNER_QR}")
        icon = PANEL_DIR / "static" / panel_app.PARTNER_ICON
        out["按钮前面是派圈助手的图标（PNG、面板能取到，读屏软件跳过）"] = (
            icon.read_bytes()[:8] == PNG_HEADER and client.get(f"/static/{panel_app.PARTNER_ICON}").status_code == 200
            and f'<img class="partner-icon" src="/static/{panel_app.PARTNER_ICON}" alt=""' in button)
        out["两张图都写明了不适用 AGPL（同一个文件夹里的 LICENSE.txt）"] = (image.parent / "LICENSE.txt").is_file()
        out["小程序码图片是 PNG、面板能取到"] = (image.read_bytes()[:8] == PNG_HEADER and reply.status_code == 200
                                       and panel_app.partner_qr() == panel_app.PARTNER_QR)
    else:
        print(f"  （还没有小程序码图片 {image}：真的图片那一项跳过）")
    return out


SUPPORT_TEXTS = (  # 用户写的原文（"Evo" 后面照面板的习惯加了空格）
    "谢谢你对我的支持！Evo 承诺给大家一个免费的使用体验，除非你真的喜欢这个产品，并且有余力，否则我强烈不建议你破费！",
    "是的，我就是想真金白银支持你",
    "看样子你真的很喜欢 Evo，我再一次感谢你的支持！不过，任何消费之前还请三思！你还有机会退出去",
    "我真的想好了！发码！",
)
JPEG_HEADER = bytes([0xFF, 0xD8, 0xFF])


def support_checks(client):
    """设置页"关于 Evo"下面的"支持我"：连着三个弹窗，最后一个是收款码。"""
    settings = client.get("/settings").get_data(as_text=True)
    about = re.search(r'<aside class="card about-card".*?</aside>', settings, re.S)
    about = about.group(0) if about else ""
    dialogs = {n: re.search(rf'<dialog [^>]*id="support-{n}".*?</dialog>', settings, re.S) for n in (1, 2, 3)}
    dialogs = {n: d.group(0) if d else "" for n, d in dialogs.items()}
    image = PANEL_DIR / "static" / "support" / "wechat-pay.jpg"
    return {
        "设置页\"关于 Evo\"最下面（意见反馈下面）有\"支持我\"按钮":
            -1 < about.find("feedback-btn") < about.find('id="support-open"')
            and re.search(r'id="support-open".*?</svg>\s*支持我\s*</button>', about, re.S) is not None,
        "第一个弹窗：原文 + \"是的，我就是想真金白银支持你\"（下一步）+ 关闭":
            SUPPORT_TEXTS[0] in dialogs[1] and f'data-support-next="2">{SUPPORT_TEXTS[1]}<' in dialogs[1]
            and "data-support-close" in dialogs[1],
        "第二个弹窗：原文 + \"我真的想好了！发码！\"（下一步）+ 关闭":
            SUPPORT_TEXTS[2] in dialogs[2] and f'data-support-next="3">{SUPPORT_TEXTS[3]}<' in dialogs[2]
            and "data-support-close" in dialogs[2],
        "第三个弹窗：收款码（读屏写着是什么）+ 关闭":
            'src="/static/support/wechat-pay.jpg"' in dialogs[3] and 'alt="开发者的微信收款码"' in dialogs[3]
            and "data-support-close" in dialogs[3],
        "收款码是 JPG、面板能取到，写明了不适用 AGPL":
            image.read_bytes()[:3] == JPEG_HEADER and client.get("/static/support/wechat-pay.jpg").status_code == 200
            and (image.parent / "LICENSE.txt").is_file(),
        "只在设置页（总览页没有）": "support-open" not in client.get("/").get_data(as_text=True),
    }


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
