"""Evo 窗口的看直播页（panel_esports.py、esports_watch.html）。不联网：赛事文件是临时文件夹里的一个文件，
查开播状态、Apex 在不在运行都换成假的。页面上的脚本（点亮在播的、切换选手、放播放器）在浏览器里看，这里测服务器给的东西。

- 页面：占满窗口、没有侧边栏，有"← 赛事"；赛事名、阶段；正在进行的写"进行中"，没开始的写什么时候开始；
  三个去平台的按钮、同队视角、延迟的说明、Apex 提示条（先藏着）；没有"上一位 / 下一位"
- 右边：每支队一栏（服务器按赛程里的顺序画，页面上的脚本再按队名排；队标的位置是队名第一个字），每位选手一行，写着平台，先都不能点；
  "全部 N 支 / 有人在播的"；最下面不写每 60 秒刷新（2026-12-08 用户要去掉的）
- 给脚本的数据：每位选手的直播间地址只按配置拼；只有 B站有嵌入播放器的地址；网址里的 p 是名单里的人才选中；
  名字里的尖括号不会变成网页的一部分
- 开播状态接口：只查这场赛事名单里的人；50 秒内再问不重查；带上平台开关；头像只要 https 的；
  没有这场赛事回 404（页面据此回赛事页）
- Twitch（2026-11-25）：名单里的那一行照样能点、带着问播放地址和弹幕的接口；页面有它的弹幕（IRC over WebSocket，
  匿名只读）和"连不上"那一行说明（role=status）；开播状态带着 unreachable；连不上时那一格的话（用户定的）和"重试"：retry=1 马上重查
- 页面播放器 mpegts.js 带着 Evo 的补丁（tools/mpegts_patch.py：Twitch 的视频 PES 没对齐到帧开头时把开头那截接回上一帧），补丁工具找不到地方就报错
- Apex 在不在运行的接口
- 别的页面照旧有侧边栏（导航和主题按钮）

运行：python tests/test_esports_watch.py
"""

import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from flask import render_template

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）
from _bootstrap import panel_css

import esports_data
import game_detect
import live_status
import panel_app
import panel_common
import panel_esports
import storage
import watch_proxy

NOW = datetime.now().astimezone().replace(microsecond=0)
TEAMS = ("甲队", "<b>乙队</b>", "丙队")


STREAMERS = [{"id": "douyu-901", "name": "大主播", "platform": "douyu", "room": "901"},
             {"id": "huya-902", "name": "<i>二主播</i>", "platform": "huya", "room": "902"},
             {"id": "bilibili-903", "name": "三主播", "platform": "bilibili", "room": "903"}]


def play_url(path):
    """取播放地址的网址带上面板的口令（t=；2026-12-03 起要带，别的网页不能让 Evo 去连平台）。"""
    return path + ("&" if "?" in path else "?") + "t=" + panel_app.app.config["TOKEN"]


def serve(folder, platforms=None, teams=None, main=None, off=False, streamers=None, observers=None, nobody=False):
    """observers：老文件里"观战的人"那一项（2026-11-21 去掉了，Evo 不再读；测试用它看是不是真的不读）。"""
    players = []
    for team, platform in zip(TEAMS, ("douyu", "bilibili", "douyin")):
        players += [{"id": f"{platform}-{n}", "name": f"{team[:1]}{n}号" if n > 1 else "kite</script>", "team": team,
                     "platform": platform if n < 3 else "huya", "room": str(100 + n)} for n in (1, 2, 3)]
    events = [{"id": "live", "name": "职业联赛 第 3 周", "type": "联赛", "stage": "B 组对 C 组",
               "start": (NOW - timedelta(hours=1)).isoformat(), "end": (NOW + timedelta(hours=3)).isoformat(),
               "teams": ["丙队", "甲队", "<b>乙队</b>", "没有人的队"]},
              {"id": "soon", "name": "明天的训练赛", "type": "训练赛", "stage": "",
               "start": (NOW + timedelta(days=1)).isoformat(), "end": (NOW + timedelta(days=1, hours=3)).isoformat(),
               "teams": ["甲队"]}]
    if main:
        events[0]["main"] = main
    if observers:
        events[0]["observers"] = observers
    if nobody:  # 选手库是空的（只看另外加的主播时用）
        players = []
    if off:  # 甲队的第三个人不开直播
        players[2].update(id="none-0123456789ab", platform="none", room="")
    path = Path(folder) / "esports.json"
    path.write_text(json.dumps({"version": 1, "updated": NOW.isoformat(), "players": players, "events": events,
                                "platforms": platforms or {}, **({"teams": teams} if teams else {}),
                                **({"streamers": streamers} if streamers else {})}), encoding="utf-8")
    esports_data.URL = str(path)
    esports_data.CACHE_PATH.unlink(missing_ok=True)
    panel_esports._status.update(at=0.0, found={})


def text(page):
    """网页上看得到的字（去掉标签和脚本，&lt; 这类还原成原来的字）。"""
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>", " ", page, flags=re.S)).split()))


def page_data(page):
    found = re.search(r'<script type="application/json" id="watch-data">(.*?)</script>', page, re.S)
    return json.loads(found.group(1)) if found else {}


def main():
    print("看直播页（页面、名单、给脚本的数据、开播状态接口、Apex 接口）")
    out = {}
    folder = tempfile.mkdtemp(prefix="evo-watch-")
    db = Path(folder) / "evo.db"
    storage.connect(db).close()
    panel_app.app.config["DB"] = str(db)
    client = panel_app.app.test_client()
    serve(folder, {"douyin": False})

    raw = client.get("/esports/live/watch").get_data(as_text=True)
    words = text(raw)
    head = raw[raw.index('<div class="watch-head">'):raw.index('<div class="watch-apex"')]
    out["占满窗口、没有侧边栏（导航、主题按钮），有\"← 赛事\"能回去；写着赛事名、阶段和\"进行中\""] = (
        '<nav class="nav"' not in raw and 'id="theme-toggle"' not in raw and 'id="side"' not in raw
        and 'class="wrap watch-wrap"' in raw
        and 'href="/esports"' in head and text(head).split() == ["电竞", "职业联赛", "第", "3", "周", "B", "组对", "C", "组", "进行中", "单屏", "双屏", "三屏", "四屏", "四宫格", "左右", "上下", "一大一小", "多屏全屏"]
        and "es-live-tag" in head)
    out["多屏同看：顶上有\"单屏 / 双屏 / 三屏 / 四屏 / 四宫格\"（默认单屏）；播放器那一块的格子由脚本画，每格问播放地址时带着是第几格"] = (
        [(m, on) for m, on in re.findall(r'aria-pressed="(true|false)" data-layout="(\d)"', head)]
        == [("true", "1"), ("false", "2"), ("false", "3"), ("false", "4"), ("false", "4")]
        and head.count('data-grid="1"') == 1 and 'data-layout="4" data-grid="1" title="四格一样大（2×2）">四宫格</button>' in head
        and '<div class="watch-stage-box n1">' in raw and 'id="watch-screen"></div>' in raw and "function makeCell(index)" in raw
        and 'p.play + "?s=" + cell.slot' in raw and 'data-filter="all"' in raw and '"[data-filter]"' in raw)
    css = panel_css()
    out["三屏（一大两小）、四屏（一大三小）：主位格是大屏（只换样式里的位置，格子不动）；点小格子控制条上的按钮不换"] = (
        ".watch-stage-box.n3 .watch-cell.main-slot { grid-column: 1; grid-row: 1 / span 2; }" in css
        and ".watch-stage-box.n3 { aspect-ratio: 8 / 3; max-width: calc(var(--multi-h) * 8 / 3); }" in css
        and ".watch-stage-box.n4:not(.grid) .watch-cell.main-slot { grid-column: 1; grid-row: 1 / span 3; }" in css
        and ".watch-stage-box.n4:not(.grid) { aspect-ratio: 64 / 27; max-width: calc(var(--multi-h) * 64 / 27); }" in css
        and ".watch-stage-box:is(.n3, .n4:not(.grid)) .watch-cell:not(.main-slot) { grid-column: 2; }" in css
        and ".watch-stage-box.n4.grid { max-width: calc(var(--multi-h) * 16 / 9); }" in css
        and ".watch-stage-box.n2 { aspect-ratio: 32 / 9; max-width: calc(var(--multi-h) * 32 / 9); }" in css
        and 'function big() { return st.layout === 3 || (st.layout === 4 && !st.grid) || (st.layout === 2 && st.dualMode === "focus"); }' in raw
        and 'if (big() && e.target.closest && e.target.closest(".watch-controls")) return;' in raw
        and 'big() ? "换到大屏" : "选这一格"' in raw)
    out["双屏排版切换（左右/上下/一大一小）、可拖拽分隔条与防 iframe 吞事件 CSS 与模板契约"] = (
        'id="watch-dual-head" role="group" aria-label="双屏排版" hidden' in head
        and 'id="watch-dual-side" role="group" aria-label="双屏排版" hidden' in raw
        and raw.count('data-dual="side"') == 2
        and raw.count('data-dual="stack"') == 2
        and raw.count('data-dual="focus"') == 2
        and 'var DUAL_MODE_KEY = "evo-watch-dual-mode";' in raw
        and 'var DUAL_SPLIT_KEY = "evo-watch-dual-split";' in raw
        and 'dualResizer.setAttribute("role", "separator");' in raw
        and 'dualResizer.setAttribute("tabindex", "0");' in raw
        and ".watch-stage-box.is-resizing iframe { pointer-events: none; }" in css
        and ".watch-stage-box.n2.dual-stack { aspect-ratio: auto; height: var(--multi-h);" in css
        and ".watch-stage-box.n2.dual-focus .watch-cell.main-slot { grid-column: 1; grid-row: 1; }" in css
        and ".watch.side-off:not(:fullscreen) .watch-stage-box.n2.dual-stack:not(:fullscreen) { height: var(--stage-h);" in css
        and ".watch:fullscreen .watch-stage-box.n2.dual-stack {" in css
        and ".watch:fullscreen .watch-seg.watch-side-dual:not([hidden]) { display: flex; }" in css)
    out["四宫格（2×2，四格一样大：原来的四屏）还留着，和四屏（一大三小）是两个按钮"] = (
        ".watch-stage-box.n2 .watch-screen, .watch-stage-box.n4.grid .watch-screen { grid-template-columns: repeat(2, minmax(0, 1fr)); }" in css
        and 'st.grid = count === 4 && !!grid;' in raw and '(st.grid ? " grid" : "")' in raw
        and 'setLayout(parseInt(btn.dataset.layout, 10), !!btn.dataset.grid);' in raw)
    out["控制条平时藏着：鼠标在画面上动一下才出来，4 秒没动、移出画面藏起来；暂停、菜单开着、鼠标停在上面、键盘选到时不藏"] = (
        'box.addEventListener("mousemove", showBar);' in raw and 'box.addEventListener("mouseleave", hideBar);' in raw
        and "idle = setTimeout(hideBar, 4000);" in raw
        and 'return video.paused || !wait.hidden || !menu.hidden || (!!look && !look.hidden)' in raw
        and '|| bar.matches(":hover") || !!bar.querySelector(":focus-visible");' in raw
        and ".watch-player.ui-on .watch-controls, .watch-controls:has(:focus-visible) { opacity: 1; pointer-events: auto; }" in css
        and ".watch-player:not(.ui-on) { cursor: none; }" in css)
    out["控制条上播放 / 暂停旁边有\"刷新\"：这一格重新连（四屏的小格子收起来）"] = (
        'bar.append(playBtn, reloadBtn, muteBtn, volume, el("span", "grow"));' in raw
        and 'reloadBtn.addEventListener("click", function () { cell.key = null; render(); });' in raw
        and ".watch-stage-box.n4:not(.grid) .watch-cell:not(.main-slot) :is(.watch-mute-btn, .watch-reload-btn) { display: none; }" in css)
    out["多屏时点哪一格的全屏，就只放大那一格（并选中它，声音跟过去）；单屏是整个看直播区全屏（2026-12-08 起，能从右边拉出名单）"] = (
        "var target = multi() ? cell.node : watchBox;" in raw
        and 'var stageBox = document.querySelector(".watch-stage-box"), screen = $("watch-screen"), watchBox = $("watch");' in raw
        and "if (multi() && (st.focus !== cell.index || st.audio !== cell.index)) focusCell(cell.index);" in raw
        and ".watch-cell:fullscreen { width: 100vw; height: 100vh; background: #050506; }" in css
        and ".watch-cell:fullscreen .watch-cell-tools, .watch-stage-box.multi .watch-cell:fullscreen::after { display: none; }" in css
        and ".watch-stage-box:fullscreen {" not in css and "stageBox.requestFullscreen()" not in raw)
    wall_btn = re.search(r'<button type="button" class="watch-wall-btn" id="watch-wall-full"[^>]*>.*?</button>', head, re.S)
    out["多屏全屏按钮位于顶栏布局组与侧栏按钮之间 仅多屏时显示 整块按比例放大居中"] = (
        wall_btn is not None and "多屏全屏" in wall_btn.group(0)
        and head.index("watch-layout") < head.index('id="watch-wall-full"') < head.index('id="watch-side-toggle"')
        and "watch-wall-row" not in raw
        and 'if (wallBtn) wallBtn.hidden = !multi();' in raw
        and "if (multi() && watchBox.requestFullscreen) watchBox.requestFullscreen();" in raw
        and ".watch:fullscreen .watch-main > :not(.watch-stage-box) { display: none; }" in css
        and ".watch:fullscreen .watch-stage-box.n2 { --wall-w: 32; }" in css and ".watch:fullscreen .watch-stage-box.n3 { --wall-w: 24; }" in css
        and ".watch:fullscreen .watch-stage-box.n4:not(.grid) { --wall-w: 64; --wall-h: 27; }" in css
        and ".watch:fullscreen .watch-screen { margin: auto; width: min(100vw, calc(100vh * var(--wall-w) / var(--wall-h)));" in css)
    out["多屏全屏、单屏全屏时鼠标移到屏幕最右边，右边一栏滑出来（收起过的也能拉出来）；离开、退出全屏就收回去"] = (
        raw.index("</aside>") < raw.index('<div class="watch-edge" id="watch-edge" aria-hidden="true"></div>') < raw.index('id="login-dialog"')
        and '$("watch-edge").addEventListener("mouseenter", function () { if (wallFull()) slideSide(true); });' in raw
        and 'sideTimer = setTimeout(function () { slideSide(false); }, 300);' in raw and 'side.addEventListener("mouseleave", hideSideSoon);' in raw
        and 'stageBox.addEventListener("mouseover", hideSideSoon);' in raw
        and 'window.addEventListener("blur", function () { if (wallFull()) slideSide(false); });' in raw
        and 'side.addEventListener("focusin", function () { if (wallFull()) slideSide(true); });' in raw
        and 'document.addEventListener("fullscreenchange", function () { if (!wallFull()) slideSide(false); });' in raw
        and ".watch:fullscreen .watch-edge { display: block;" in css and ".watch:fullscreen .watch-side.open { transform: none;" in css
        and "transform: translateX(100%)" in css and ".watch.side-off:not(:fullscreen) .watch-side { display: none; }" in css)
    side_seg = re.search(r'<div class="watch-seg watch-side-layout" role="group" aria-label="同时看几路直播">.*?</div>', raw, re.S)
    out["拉出来的那一栏顶上也能换单屏 / 双屏 / 三屏 / 四屏 / 四宫格（只在多屏全屏时有，和顶上那一排同一套 data-layout）"] = (
        side_seg is not None and raw.index('id="watch-side"') < side_seg.start() < raw.index('id="h-watch-teams"')
        and [(m, on) for m, on in re.findall(r'aria-pressed="(true|false)" data-layout="(\d)"', side_seg.group(0))]
        == [("true", "1"), ("false", "2"), ("false", "3"), ("false", "4"), ("false", "4")]
        and text(side_seg.group(0)).split() == ["单屏", "双屏", "三屏", "四屏", "四宫格"]
        and 'document.querySelectorAll("[data-layout]").forEach(function (btn) {' in raw
        and ".watch-seg.watch-side-layout { display: none; }" in css and ".watch:fullscreen .watch-seg.watch-side-layout { display: flex; }" in css
        and ".watch:fullscreen .watch-stage-box.n1 .watch-chips:not([hidden]) { display: flex; }" in css)
    side_brand = re.search(r'<div class="watch-side-brand">.*?</div>', raw, re.S)
    out["全屏时拉出来的那一栏最下面有 Evo 的标志和 evotracker.cn（只是字、不是链接；平时不显示）"] = (
        side_brand is not None and raw.index('id="watch-none"') < side_brand.start() < raw.index("</aside>")
        and text(side_brand.group(0)) == "EVO evotracker.cn" and 'fill="#3B9EFF"' in side_brand.group(0) and "<a " not in side_brand.group(0)
        and ".watch-side-brand { display: none; }" in css and ".watch:fullscreen .watch-side-brand { display: flex;" in css)
    out["顶上那一行最右边能收起 / 展开右边那一栏，记在这台电脑上，画出来之前就收好；收起了播放器变大但不高过窗口"] = (
        '<button type="button" class="watch-side-toggle" id="watch-side-toggle" aria-controls="watch-side" aria-expanded="true" title="收起右边的队伍栏"' in raw
        and '<aside class="watch-side" id="watch-side"' in raw
        and 'if (localStorage.getItem("evo-watch-side") === "0") document.currentScript.parentNode.classList.add("side-off");' in raw
        and 'save("evo-watch-side", on ? "1" : "0");' in raw
        and ".watch.side-off:not(:fullscreen) .watch-side { display: none; }" in css
        and ".watch.side-off:not(:fullscreen) .watch-stage-box:not(:fullscreen) { align-self: center; --stage-h: max(270px, calc(100vh - 110px)); }" in css)
    out["多屏只有主声道那一格有声音（四屏的大屏也是）"] = (
        "cell.video.muted = off || (multi() && cell !== main);" in raw)
    out["换成更少的格子：先留最近当过主声道的格子 空格子最后 留下的不挪接着播"] = (
        "var recent = [];" in raw and "function noteFocus() {" in raw
        and "var now = audioCell();" in raw
        and "if (now) recent = [now].concat(recent.filter(function (cell) { return cell !== now && cells.indexOf(cell) >= 0; }));" in raw
        and "return (cell.id ? 0 : 2000) + (r >= 0 ? r : 1000 + cell.index);" in raw
        and "var keep = cells.slice().sort(function (a, b) { return rank(a) - rank(b); }).slice(0, count);" in raw
        and "if (keep.indexOf(cell) < 0) { stopCell(cell); cell.node.remove(); }" in raw
        and "var nextAudio = keep.indexOf(wasAudio) >= 0 ? wasAudio : keep[0];" in raw
        and "cells.pop()" not in raw)
    out["每一格占着后台固定的一路中转（?s=，不跟着排第几变）：格子挪了位置也不会和别的格子抢同一路"] = (
        "var cell = { index: index, slot: freeSlot(), id: null," in raw
        and "if (!cells.some(function (cell) { return cell.slot === s; })) return s;" in raw
        and 'fetch(p.danmaku + "?s=" + cell.slot,' in raw and '"?s=" + cell.index' not in raw)
    soon = client.get("/esports/soon/watch").get_data(as_text=True)
    start = NOW + timedelta(days=1)
    soon_head = re.findall(r'<div class="watch-head">.*?</div>', soon, re.S)[0]
    out["没开始的赛事也能进来：右上角写什么时候开始，不写\"进行中\""] = (
        f"{panel_esports.day_text(start, NOW)} {start:%H:%M} 开始" in text(soon_head) and "进行中" not in soon_head
        and "es-live-tag" not in soon_head and len(page_data(soon)["players"]) == 3)
    out["三个去平台的按钮（用浏览器打开）、同队视角；没有延迟的说明（用户删了）、没有\"上一位 / 下一位\""] = (
        all(word in words for word in ("发送弹幕", "给主播送礼物", "同队视角")) and "延迟" not in words
        and raw.count('target="_blank" rel="noopener noreferrer"') == 4  # 三个去平台的按钮，加最下面的官网
        and "上一位" not in raw and "下一位" not in raw)
    brand = re.findall(r'<footer class="watch-brand">.*?</footer>', raw, re.S)
    out["最下面一行：Evo 的标志、标语\"APEX 爱好者\"和官网的网址（用浏览器打开）"] = (
        len(brand) == 1 and text(brand[0]) == "EVO evotracker.cn APEX 爱好者" and 'fill="#3B9EFF"' in brand[0]  # 原来的图标（蓝色的一横），网址紧挨着
        and 'href="https://evotracker.cn/" target="_blank" rel="noopener noreferrer"' in brand[0])
    apex = re.findall(r'<div class="watch-apex"[^>]*>.*?</div>', raw, re.S)[0]
    out["Apex 提示条先藏着，写着会占用显卡，有\"继续看\"和\"关闭直播\""] = (
        " hidden" in apex.split(">")[0] and "Apex 正在运行。看直播会占用显卡，可能让游戏掉帧。" in text(apex)
        and text(apex).endswith("继续看 关闭直播"))

    boxes = re.findall(r'<details class="watch-team-box".*?</details>', raw, re.S)
    names = [text(re.findall(r'<span class="watch-team-name[^"]*">(.*?)</span>', box, re.S)[0]) for box in boxes]
    logos = [text(re.findall(r'<span class="watch-team-logo"[^>]*>(.*?)</span>', box, re.S)[0]) for box in boxes]
    buttons = re.findall(r'<button type="button" class="watch-p"[^>]*>', raw)
    side = re.findall(r'<aside class="watch-side".*?</aside>', raw, re.S)[0]
    out["右边每支队一栏，服务器按赛程里的顺序画（脚本再按队名排），队标的位置是队名第一个字；没有选手的队也在"] = (
        names == ["丙队", "甲队", "<b>乙队</b>", "没有人的队"] and logos == ["丙", "甲", "<", "没"]
        and "名单里还没有这支队的选手" in text(boxes[3]))
    out["名单按名字排（2026-12-08）：英文不分大小写、汉字认拼音首字母，数字符号开头的在后面；队伍按队名（主舞台照旧最前），"
        "每支队、主播名单里在播的在前再按名字，\"我关注的\"一组也按名字"] = (
        'var zhSort = window.Intl && Intl.Collator ? new Intl.Collator("zh-Hans-CN", { sensitivity: "base" }) : null;' in raw
        and 'if (zhSort.compare(ch, "\\uFDD0" + PINYIN_INITIALS[i].toUpperCase()) >= 0) return PINYIN_INITIALS[i];' in raw
        and 'var PINYIN_INITIALS = "abcdefghjklmnopqrstwxyz";' in raw
        and 'if (pinyinInitial("吧") !== "b" || pinyinInitial("在") !== "z") zhSort = null;' in raw
        and 'sortKeys[name] = (/^[a-z]/.test(key) ? "0" : "1") + key;' in raw
        and "|| byName(nameOf(a.dataset.row), nameOf(b.dataset.row)) || a.dataset.order - b.dataset.order;" in raw
        and "if (!main && !fav) sortRows(list, rows);" in raw and raw.count("sortRows(list, rows);") == 2
        and 'window.evoFollow.state.ids.slice().sort(function (a, b) { return byName(nameOf(a), nameOf(b)); })' in raw
        and 'document.querySelectorAll("#watch-list > details[data-team]:not([data-main])")).sort(' in raw
        and '}).forEach(function (box) { $("watch-list").insertBefore(box, $("watch-none")); });' in raw)
    out["每位选手一行，写着平台，查到在播之前都不能点"] = (
        len(buttons) == 9 and all(" disabled" in b and 'aria-pressed="false"' in b for b in buttons)
        and text(boxes[1]).count("斗鱼") == 2 and text(boxes[1]).count("虎牙") == 1 and "kite</script>" in text(boxes[1]))
    out["\"全部 N 支 / 有人在播的\"、在播人数的位置；最下面不写每 60 秒刷新（2026-12-08 用户要去掉的，全屏、不全屏都不写）"] = (
        "全部 4 支" in text(side) and "有人在播的" in text(side) and 'id="watch-count"' in side
        and "60 秒" not in text(side) and "watch-side-foot" not in raw)

    data = page_data(raw)
    by_id = {p["id"]: p for p in data.get("players", [])}
    out["给脚本的数据：直播间地址按配置拼；只有 B站有嵌入播放器的地址；带上平台开关和两个接口的地址"] = (
        list(by_id) == [f"{p}-{n}" for p in ("douyin", "douyu", "bilibili") for n in (1, 2, 3)]
        and by_id["douyu-1"]["url"] == "https://www.douyu.com/101" and by_id["douyu-3"]["url"] == "https://www.huya.com/103"
        and by_id["bilibili-2"]["embed"] == "https://www.bilibili.com/blackboard/live/live-activity-player.html?cid=102&quality=1"
        and [p["id"] for p in by_id.values() if p["embed"]] == ["bilibili-1", "bilibili-2"]
        and data["platforms"] == {"douyu": True, "huya": True, "bilibili": True, "douyin": False, "twitch": True}
        and data["status_url"] == "/esports/live/status" and data["game_url"] == "/esports/game")
    picked = page_data(client.get("/esports/live/watch?p=bilibili-2").get_data(as_text=True))
    wrong = page_data(client.get("/esports/live/watch?p=nobody").get_data(as_text=True))
    out["网址里的 p 是名单里的选手才选中；不是的话不选"] = (
        data["selected"] is None and picked["selected"] == "bilibili-2" and wrong["selected"] is None)
    out["名字里的尖括号不会变成网页的一部分"] = (
        "kite</script>" not in raw and "<b>乙队</b>" not in raw and by_id["douyu-1"]["name"] == "kite</script>"
        and by_id["bilibili-1"]["team"] == "<b>乙队</b>")

    asked = []

    def fake_query(players):
        asked.append(sorted(p["id"] for p in players))
        return {p["id"]: live_status.result(
            "live" if p["id"].endswith("-1") else "error" if p["id"] == "douyu-2" else "offline", name="平台上的名字",
            title="比赛日", since=1794900000 if p["id"].endswith("-1") else None,
            avatar={"douyu-1": "http://apic.douyucdn.cn/a.jpg", "bilibili-1": "javascript:alert(1)",
                    "douyin-1": "https://p3.douyinpic.com/a.jpeg"}.get(p["id"], ""),
            error="连不上" if p["id"] == "douyu-2" else "") for p in players}

    real_query, live_status.query = live_status.query, fake_query
    real_game = game_detect.game_running
    try:
        got = client.get("/esports/live/status").get_json()
        again = client.get("/esports/live/status").get_json()
        players = got["players"]
        out["开播状态接口：只查这场赛事名单里的人，回每个人在不在播、标题、开播时刻；不把没查到的原因发给页面"] = (
            asked == [sorted(by_id)] and players["douyu-1"] == {"state": "live", "loop": False, "title": "比赛日",
                                                              "since": 1794900000, "avatar": "https://apic.douyucdn.cn/a.jpg",
                                                              "unreachable": False}
            and players["douyu-2"]["state"] == "error" and players["douyu-3"]["state"] == "offline"
            and "连不上" not in json.dumps(got, ensure_ascii=False))
        out["头像只要 https 的（http 的换成 https），别的不要"] = (
            players["douyu-1"]["avatar"] == "https://apic.douyucdn.cn/a.jpg" and players["bilibili-1"]["avatar"] == ""
            and players["douyin-1"]["avatar"] == "https://p3.douyinpic.com/a.jpeg")
        out["带上平台开关（esports.json 里关掉的平台，页面改成去平台看）"] = got["platforms"]["douyin"] is False
        out["50 秒内再问不重查"] = len(asked) == 1 and again["players"] == players
        panel_esports._status["at"] -= 51
        client.get("/esports/live/status")
        out["页面每 60 秒问一次，那时会重查（开播、下播后 2 分钟内页面跟着变）"] = len(asked) == 2
        missing = client.get("/esports/no-such/status")
        out["没有这场赛事：回 404（页面据此回赛事页），不去查直播间"] = missing.status_code == 404 and len(asked) == 2
        game_detect.game_running = lambda: True
        on = client.get("/esports/game").get_json()
        game_detect.game_running = lambda: False
        off = client.get("/esports/game").get_json()
        out["Apex 在不在运行的接口（只看进程名）"] = on == {"running": True} and off == {"running": False}
    finally:
        live_status.query, game_detect.game_running = real_query, real_game

    serve(folder, teams={"甲队": {"logo": "3fa9c1d2e4b5a6f7.webp"}, "<b>乙队</b>": {"logo": "https://example.invalid/x.png"}})
    with_logo = client.get("/esports/live/watch").get_data(as_text=True)
    marks = [m for m in re.findall(r'<span class="watch-team-logo[^"]*"[^>]*>.*?</span>', with_logo, re.S)
             if "is-fav" not in m]  # 名单最上面"我关注的"一组的星星不是队徽
    out["有队徽的队显示队徽（图片只从 dl.evotracker.cn 的 esports/logos/ 加载，加载不出来时页面换回第一个字）；没有的、写得不对的照旧是队名第一个字"] = (
        len(marks) == 4 and sum("<img " in m for m in marks) == 1
        and 'class="watch-team-logo has-img"' in marks[1] and 'data-initial="甲"' in marks[1]
        and 'src="https://dl.evotracker.cn/esports/logos/3fa9c1d2e4b5a6f7.webp"' in marks[1]
        and 'referrerpolicy="no-referrer"' in marks[1] and 'alt=""' in marks[1]
        and [text(m) for m in (marks[0], marks[2], marks[3])] == ["丙", "<", "没"] and "example.invalid" not in with_logo)
    serve(folder, main=[{"id": "bilibili-900", "name": "官方直播", "platform": "bilibili", "room": "900"},
                        {"id": "douyin-xxfps", "name": "<i>解说</i>", "platform": "douyin", "room": "xxfps"},
                        {"id": "douyu-1", "name": "和选手同一个 id", "platform": "douyu", "room": "101"}])
    staged = client.get("/esports/live/watch").get_data(as_text=True)
    stage_boxes = [box for box in re.findall(r'<details class="watch-team-box[^>]*>.*?</details>', staged, re.S)
                   if "data-fav" not in box.split(">", 1)[0]]  # "我关注的"一组不算
    stage_data = page_data(staged)
    out["赛程里写了主舞台：右边最上面多一栏\"主舞台\"（默认展开、图标不是队名的字），下面照旧是队伍；\"全部 N 支\"不数它"] = (
        len(stage_boxes) == 5 and 'data-main open' in stage_boxes[0] and 'class="watch-team-logo is-main"' in stage_boxes[0]
        and "主舞台" in text(stage_boxes[0]) and "官方直播" in text(stage_boxes[0]) and "<i>解说</i>" in text(stage_boxes[0])
        and "<i>解说</i>" not in staged and len(re.findall(r'<button type="button" class="watch-p"', stage_boxes[0])) == 2
        and all("data-main" not in box for box in stage_boxes[1:]) and "全部 4 支" in text(staged)
        and len(re.findall(r'<details class="watch-team-box"[^>]*>', raw)) == 4 and "data-main" not in raw.split("<script>")[0])
    out["给脚本的数据：主舞台的两路排在最前面、标着是主舞台；和选手同一个房间的那一路不算；网址里的 p 也能选主舞台"] = (
        [(p["id"], p["main"], p["team"]) for p in stage_data["players"][:3]] == [
            ("bilibili-900", True, "主舞台"), ("douyin-xxfps", True, "主舞台"), ("douyin-1", False, "丙队")]
        and len(stage_data["players"]) == 11 and stage_data["players"][0]["url"] == "https://live.bilibili.com/900"
        and stage_data["players"][1]["url"] == "https://live.douyin.com/xxfps"
        and page_data(client.get("/esports/live/watch?p=douyin-xxfps").get_data(as_text=True))["selected"] == "douyin-xxfps")
    asked_ids = []
    real_query = live_status.query
    live_status.query = lambda players, get=None: (asked_ids.extend(p["id"] for p in players) or
                                                   {p["id"]: live_status.result("offline") for p in players})
    try:
        panel_esports._status.update(at=0.0, found={})
        got = client.get("/esports/live/status").get_json()
        count = client.get("/esports/live").get_json()
    finally:
        live_status.query = real_query
        panel_esports._status.update(at=0.0, found={})
    out["查开播状态时主舞台的直播间也查；赛事页\"几位选手在播\"不数主舞台"] = (
        asked_ids[:2] == ["bilibili-900", "douyin-xxfps"] and len(got["players"]) == 11
        and count["events"]["live"]["total"] == 9)
    serve(folder, off=True)
    quiet = client.get("/esports/live/watch").get_data(as_text=True)
    quiet_data = page_data(quiet)
    row = [b for b in re.findall(r'<button type="button" class="watch-p".*?</button>', quiet, re.S) if "none-0123456789ab" in b]
    silent = {p["id"]: p for p in quiet_data["players"]}.get("none-0123456789ab", {})
    out["不开直播的选手照样列在队里：一行、不能点，右边写\"不直播\"，没有平台的色点；不能在窗口里播、没有直播间地址"] = (
        len(row) == 1 and " disabled" in row[0] and "不直播" in text(row[0]) and "es-dot" not in row[0]
        and len(re.findall(r'<button type="button" class="watch-p"', quiet)) == 9
        and silent.get("off") is True and silent.get("platform_name") == "不直播" and silent.get("url") is None
        and silent.get("play") is None and silent.get("embed") is None
        and sum(p["off"] for p in quiet_data["players"]) == 1
        and page_data(client.get("/esports/live/watch?p=none-0123456789ab").get_data(as_text=True))["selected"] is None)
    asked_ids = []
    real_query = live_status.query
    live_status.query = lambda players, get=None: (asked_ids.extend(p["id"] for p in players) or
                                                   {p["id"]: live_status.result("offline") for p in players})
    try:
        panel_esports._status.update(at=0.0, found={})
        got = client.get("/esports/live/status").get_json()
        count = client.get("/esports/live").get_json()
        gone = client.get(play_url("/esports/play/none-0123456789ab")).status_code
    finally:
        live_status.query = real_query
        panel_esports._status.update(at=0.0, found={})
    out["不开直播的选手不去查开播状态，\"几位选手在播\"不数他，也问不到播放地址"] = (
        "none-0123456789ab" not in asked_ids and len(asked_ids) == 8 and len(got["players"]) == 8
        and count["events"]["live"]["total"] == 8 and gone == 404)
    # ---- 主播的看直播页（2026-11-19）----
    serve(folder, observers=[{"id": "bilibili-1", "team": "丙队"}, {"id": "douyin-2", "team": "甲队"}])
    seen = client.get("/esports/live/watch?p=bilibili-1").get_data(as_text=True)
    seen_data = page_data(seen)
    seen_side = seen[seen.find('<aside class="watch-side"'):seen.find("</aside>")]
    boxes = {re.search(r'class="watch-team-name es-ell">(.*?)</span>', box, re.S).group(1): box
             for box in re.findall(r"<details.*?</details>", seen_side, re.S)}
    order = [(p["id"], p["team"]) for p in seen_data["players"]]
    out["\"观战\"去掉了（2026-11-21）：老赛程里写了观战的人也不读，每位都在自己的队里，页面上没有\"观战\"的标签"] = (
        order[:6] == [("douyin-1", "丙队"), ("douyin-2", "丙队"), ("douyin-3", "丙队"), ("douyu-1", "甲队"), ("douyu-2", "甲队"), ("douyu-3", "甲队")]
        and len(order) == 9 and all("ob" not in p for p in seen_data["players"]) and seen_data["selected"] == "bilibili-1"
        and "watch-ob" not in seen and "观战" not in text(seen_side)
        and boxes["丙队"].count('class="watch-p"') == 3 and boxes["&lt;b&gt;乙队&lt;/b&gt;"].count('class="watch-p"') == 3)
    # ---- 主舞台最多 24 路（2026-11-21）----
    serve(folder, main=[{"id": f"bilibili-9{n:02d}", "name": f"第 {n} 路", "platform": "bilibili", "room": f"9{n:02d}"} for n in range(1, 31)])
    wide = client.get("/esports/live/watch").get_data(as_text=True)
    stage = re.search(r'<details class="watch-team-box watch-main-box".*?</details>', wide, re.S).group(0)
    out["主舞台最多 24 路：多出来的不要；这一栏最下面有一行\"没开播的 N 路\"（脚本填字，在播的排前面、没开播的收起来，点了才列出来）"] = (
        stage.count('class="watch-p"') == 24 and stage.count("data-main-more") == 1 and 'aria-expanded="false" hidden' in stage
        and sum(1 for p in page_data(wide)["players"] if p["main"]) == 24
        and "var MAIN_FOLD = 4;" in wide and "st.mainOpen = !st.mainOpen; renderList();" in wide
        and wide.count("data-main-more aria") == 1)
    serve(folder)
    out["没有主舞台的赛事没有\"没开播的 N 路\"那一行"] = (
        "data-main-more aria" not in client.get("/esports/live/watch").get_data(as_text=True))
    serve(folder, nobody=True)
    none = client.get("/esports/streamers")
    out["名单里一位开直播的都没有：主播的看直播页回电竞页并说明，状态接口回 404"] = (
        none.status_code == 302 and none.headers["Location"].endswith("/esports")
        and "现在没有主播名单" in client.get("/esports").get_data(as_text=True)
        and client.get("/esports/streamers/status").status_code == 404)
    serve(folder, streamers=STREAMERS)
    everyone = page_data(client.get("/esports/streamers?p=douyu-1").get_data(as_text=True))
    out["主播的看直播页列的是名单里所有开直播的选手（带着队名），后面接另外加的主播；选手也能选来看"] = (
        [p["id"] for p in everyone["players"]][:3] == ["douyu-1", "douyu-2", "douyu-3"] and len(everyone["players"]) == 12
        and everyone["players"][0]["team"] == "甲队" and everyone["players"][-1]["id"] == "bilibili-903"
        and everyone["players"][-1]["team"] == "" and everyone["selected"] == "douyu-1")
    serve(folder, streamers=STREAMERS, nobody=True)
    solo = client.get("/esports/streamers?p=huya-902").get_data(as_text=True)
    side = solo[solo.find('<aside class="watch-side"'):solo.find("</aside>")]
    rows = re.findall(r'<button type="button" class="watch-p".*?</button>', side, re.S)
    info = page_data(solo)
    out["主播的看直播页：和赛事的是同一个页面，标题写\"主播\"、能回电竞页；右边不分队伍，一位一行、写着平台，先都不能点"] = (
        "<title>主播 · Evo</title>" in solo and 'href="/esports"' in solo and "watch-mark" not in solo[:solo.find("<aside")]
        and side.count("<details") == 1 and 'id="watch-fav" data-fav' in side  # 只有"我关注的"那一组能折叠
        and 'data-solo' in side and len(rows) == 3 and all(" disabled" in row for row in rows)
        and [text(row).split()[-2] for row in rows] == ["斗鱼", "虎牙", "B站"] and "<i>二主播</i>" not in side
        and text(side).startswith("单屏 双屏 三屏 四屏 四宫格 左右 上下 一大一小 主播 正在看谁在播… 全部 3 位 在播的") and "现在没有主播在播。" in side)  # 前八个只在多屏全屏时显示
    out["给脚本的数据：是主播名单（solo）、页面上称呼\"主播\"、问状态的地址是主播的；网址里的 p 是名单里的主播才选中；能播的平台带着问播放地址的接口"] = (
        info.get("solo") is True and info.get("noun") == "主播" and info.get("status_url") == "/esports/streamers/status"
        and info.get("selected") == "huya-902" and [p["id"] for p in info["players"]] == [s["id"] for s in STREAMERS]
        and all(p["team"] == "" and not p["main"] and not p["off"] for p in info["players"])
        and info["players"][0]["play"] == "/esports/play/douyu-901" and info["players"][1]["play"] is None
        and info["players"][1]["url"] == "https://www.huya.com/902"
        and page_data(client.get("/esports/streamers?p=douyu-101").get_data(as_text=True)).get("selected") is None)
    event_page = page_data(client.get("/esports/live/watch").get_data(as_text=True))
    out["赛事的看直播页照旧：不是 solo，称呼\"选手\"，右边还是队伍"] = (
        event_page.get("solo") is False and event_page.get("noun") == "选手" and event_page.get("status_url") == "/esports/live/status")
    asked_ids = []

    def streamer_query(players):
        asked_ids.extend(p["id"] for p in players)
        return {p["id"]: live_status.result("live" if p["id"] == "douyu-901" else "offline", title="今晚上分") for p in players}

    real_query, live_status.query = live_status.query, streamer_query
    try:
        got = client.get("/esports/streamers/status").get_json()
    finally:
        live_status.query = real_query
        panel_esports._status.update(at=0.0, found={})
    out["主播的状态接口：只查主播名单里的房间，格式和赛事的一样"] = (
        sorted(asked_ids) == sorted(s["id"] for s in STREAMERS) and set(got) == {"checked", "platforms", "players"}
        and got["players"]["douyu-901"]["state"] == "live" and got["players"]["douyu-901"]["title"] == "今晚上分"
        and got["players"]["huya-902"]["state"] == "offline")
    out["主播的直播间也能问播放地址（按 id 找得到）：能在窗口里播的平台不回 404，虎牙、名单外的回 404"] = (
        panel_esports._player("douyu-901") == STREAMERS[0] and client.get(play_url("/esports/play/huya-902")).status_code == 404
        and client.get(play_url("/esports/play/douyu-999")).status_code == 404)
    serve(folder)
    home = client.get("/esports").get_data(as_text=True)
    esports_data.wait_refresh()
    out["别的页面照旧有侧边栏（导航和主题按钮）"] = '<nav class="nav"' in home and 'id="theme-toggle"' in home and 'id="side"' in home
    # ---- Twitch（2026-11-25）----
    now = datetime.now().astimezone()
    twitch_players = [{"id": "twitch-imperialhal__", "name": "ImperialHal", "team": "甲队", "platform": "twitch",
                       "room": "imperialhal__"},
                      {"id": "douyu-101", "name": "Kite", "team": "甲队", "platform": "douyu", "room": "101"}]
    twitch_event = {"id": "live", "name": "示例联赛", "type": "联赛", "stage": "",
                    "start": (now - timedelta(hours=1)).isoformat(), "end": (now + timedelta(hours=2)).isoformat(),
                    "teams": ["甲队"]}
    (Path(folder) / "esports.json").write_text(
        json.dumps({"version": 1, "updated": now.isoformat(), "players": twitch_players, "events": [twitch_event]}),
        encoding="utf-8")
    esports_data.URL = str(Path(folder) / "esports.json")
    esports_data.CACHE_PATH.unlink(missing_ok=True)
    panel_esports._status.update(at=0.0, found={})
    twitch_page = client.get("/esports/live/watch").get_data(as_text=True)
    twitch_data = page_data(twitch_page)
    twitch = next(p for p in twitch_data["players"] if p["platform"] == "twitch")
    out["Twitch：名单里的那一行能在页面里点（脚本按在播点亮），带着问播放地址和弹幕的接口；直播间地址按配置拼"] = (
        twitch["play"] == "/esports/play/twitch-imperialhal__"
        and twitch["danmaku"] == "/esports/danmaku/twitch-imperialhal__"
        and twitch["url"] == "https://www.twitch.tv/imperialhal__" and twitch["embed"] is None
        and 'data-player="twitch-imperialhal__"' in twitch_page and '<span class="es-dot pf-twitch"' in twitch_page)
    out["页面上的 Twitch 弹幕（IRC over WebSocket，匿名只读）和\"连不上\"那一行说明、退路里的那句话"] = (
        "function twitchRead(cell, chat, socket, text)" in twitch_page
        and 'socket.send("CAP REQ :twitch.tv/tags");' in twitch_page
        and 'socket.send("PASS SCHMOOPIIE");' in twitch_page
        and 'socket.send("NICK justinfan" + (1000 + Math.floor(Math.random() * 99000)));' in twitch_page
        and 'socket.send("JOIN #" + found.room);' in twitch_page
        and 'found.platform === "twitch"' in twitch_page
        and 'id="watch-unreachable" role="status" hidden>连不上 Twitch：在国内要能访问国外网站' in twitch_page
        and 's && s.unreachable ? "连不上"' in twitch_page
        and "Twitch 在国内要能访问国外网站" in twitch_page
        and 'message("啊哦，看起来你不具备看Twitch的“环境”，重试一下吧", "你知道怎么做的，对吧")' in twitch_page
        and "return twitchDown(" in twitch_page and 'el("button", "watch-primary", "重试")' in twitch_page
        and '"retry=1"' in twitch_page)
    asked = []

    def twitch_query(players):
        asked.extend(p["id"] for p in players)
        return {p["id"]: live_status.result("error" if p["platform"] == "twitch" else "live",
                                            unreachable=p["platform"] == "twitch") for p in players}

    def twitch_live(players):
        return {p["id"]: live_status.result("live", since=1794900000) for p in players}

    real_query = live_status.query
    try:
        live_status.query = twitch_live
        panel_esports._status.update(at=0.0, found={})
        on_air = client.get("/esports/live/status").get_json()
        live_status.query = twitch_query
        panel_esports._status.update(at=0.0, found={})
        status = client.get("/esports/live/status").get_json()
        # 玩家点了"重试"（retry=1）：忘掉 Twitch 的"连不上"、不用 50 秒内查过的，马上重查
        asked.clear()
        client.get("/esports/live/status")  # 刚查过：用上次的，不重查
        cached_asked = list(asked)
        live_status._twitch_down[0] = time.time() + 999
        client.get("/esports/live/status?retry=1")
        retried = (sorted(asked) == ["douyu-101", "twitch-imperialhal__"] and live_status._twitch_down[0] == 0.0)
    finally:
        live_status.query = real_query
        live_status._twitch_down[0] = 0.0
        panel_esports._status.update(at=0.0, found={})
    out["Twitch 连不上时点\"重试\"（retry=1）：忘掉刚才的连不上，不用 50 秒内查过的、马上重查；不带 retry 照旧用上次的"] = (
        cached_asked == [] and retried)
    out["Twitch 连不上时开播状态带着 unreachable（别的平台照旧 False），页面据此写\"连不上\"和那一行说明"] = (
        status["players"]["twitch-imperialhal__"]["unreachable"] is True
        and status["players"]["douyu-101"]["unreachable"] is False
        and sorted(asked) == ["douyu-101", "twitch-imperialhal__"])
    out["Twitch 在播时和别的平台一样（状态是 live、带开播时刻），页面据此把那一行点亮"] = (
        on_air["players"]["twitch-imperialhal__"]["state"] == "live"
        and on_air["players"]["twitch-imperialhal__"]["since"] == 1794900000)

    # 2026-11-26：页面播放器 mpegts.js 打了 Evo 的补丁（Twitch 的视频 PES 约两成没对齐到帧开头，不打会拖影、重影）
    root = Path(__file__).resolve().parent.parent
    vendor = (root / "panel" / "static" / "vendor" / "mpegts.js").read_text(encoding="utf-8")
    sys.path.insert(0, str(root / "tools"))
    import mpegts_patch  # tools/mpegts_patch.py
    try:
        mpegts_patch.patch(vendor)
        again = None
    except mpegts_patch.PatchError as e:
        again = str(e)
    fake = "var x=1;" + mpegts_patch.OLD + "BODY" + mpegts_patch.OLD2 + "=function(){}"
    patched = mpegts_patch.patch(fake)
    try:
        mpegts_patch.patch("var x=1;")
        unknown = None
    except mpegts_patch.PatchError as e:
        unknown = str(e)
    out["播放器 mpegts.js 带着 Evo 的补丁（没对齐的 H.264 PES 把开头那截接回上一帧），开头写明改过；再打一次不会重复打"] = (
        vendor.startswith("/* mpegts.js 1.8.0") and "EVO-PATCH" in vendor[:200] and vendor.count("evo_h264_held_") == 3
        and mpegts_patch.NEW in vendor and mpegts_patch.NEW2 in vendor and mpegts_patch.OLD not in vendor and again == "已经打过补丁了")
    out["补丁工具：原版的两处都换掉、加上说明；mpegts.js 版本变了找不到要改的地方 → 报错、一处都不改"] = (
        patched.startswith(mpegts_patch.HEADER) and mpegts_patch.NEW in patched and mpegts_patch.NEW2 in patched
        and mpegts_patch.OLD not in patched and unknown is not None and "版本变了" in unknown)
    out["看直播页：收紧 mpegts 回溯缓冲并在停播切流时移除全局点击监听、分步销毁播放器与清空视频和 iframe"] = (
        "autoCleanupMaxBackwardDuration: 30" in raw
        and "autoCleanupMinBackwardDuration: 15" in raw
        and 'document.removeEventListener("click", cell.onDocClick)' in raw
        and "try { player.destroy(); } catch (e) {}" in raw
        and 'video.removeAttribute("src")' in raw
        and 'frame.src = "about:blank"' in raw)

    # ---- 状态缓存锁收缩与差量查询契约测试 ----
    serve(folder, main=[{"id": "bilibili-900", "name": "官方直播", "platform": "bilibili", "room": "900"}])
    client.get("/esports")
    esports_data.wait_refresh()
    delta_asked = []

    def delta_query(players):
        delta_asked.append([p["id"] for p in players])
        return {p["id"]: live_status.result("live" if p["id"] == "bilibili-900" else "offline") for p in players}

    real_query = live_status.query
    try:
        live_status.query = delta_query
        client.get("/esports/live")
        warm_at = panel_esports._status["at"]
        time.sleep(0.02)
        got_delta = client.get("/esports/live/status").get_json()
        after_at = panel_esports._status["at"]
    finally:
        live_status.query = real_query
        panel_esports._status.update(at=0.0, found={})
    out["有效缓存内部分选手缺失时仅差量查询缺失子集，返回全部状态且不延长旧缓存时间戳"] = (
        len(delta_asked) == 2 and len(delta_asked[0]) == 9 and delta_asked[1] == ["bilibili-900"]
        and len(got_delta["players"]) == 10 and got_delta["players"]["bilibili-900"]["state"] == "live"
        and after_at == warm_at)

    serve(folder, main=[{"id": "bilibili-900", "name": "官方直播", "platform": "bilibili", "room": "900"}])
    client.get("/esports")
    esports_data.wait_refresh()
    entered = threading.Event()
    release = threading.Event()

    def slow_miss_query(players):
        entered.set()
        release.wait(timeout=0.6)
        return {p["id"]: live_status.result("live", title="慢查询结果") for p in players}

    real_query = live_status.query
    try:
        live_status.query = lambda players: {p["id"]: live_status.result("offline") for p in players}
        client.get("/esports/live")
        live_status.query = slow_miss_query
        a_res = {}

        def run_miss():
            c = panel_app.app.test_client()
            resp = c.get("/esports/live/status")
            a_res["code"] = resp.status_code
            a_res["data"] = resp.get_json()

        t_a = threading.Thread(target=run_miss)
        t_a.start()
        entered_ok = entered.wait(timeout=2.0)
        hit_done = threading.Event()
        hit_res = {}

        def run_hit():
            c = panel_app.app.test_client()
            resp = c.get("/esports/live")
            hit_res["code"] = resp.status_code
            hit_done.set()

        t_hit = threading.Thread(target=run_hit)
        t_hit.start()
        hit_fast = hit_done.wait(timeout=0.25)

        proxy_done = threading.Event()
        proxy_res = {}

        def run_proxy():
            c = panel_app.app.test_client()
            resp = c.post("/esports/proxy", data={"token": panel_app.app.config["TOKEN"], "on": "0"},
                          headers={"X-Evo-Fetch": "1"})
            proxy_res["code"] = resp.status_code
            proxy_res["data"] = resp.get_json()
            proxy_done.set()

        t_proxy = threading.Thread(target=run_proxy)
        t_proxy.start()
        proxy_fast = proxy_done.wait(timeout=0.25)
        release.set()
        t_a.join(timeout=2.0)
        t_hit.join(timeout=2.0)
        t_proxy.join(timeout=2.0)
        stale_skipped = panel_esports._status["at"] == 0.0 and panel_esports._status["found"] == {}
    finally:
        release.set()
        live_status.query = real_query
        watch_proxy.save(enabled_flag=False, address="")
        panel_esports._status.update(at=0.0, found={})
    out["慢网络查询期间并发缓存命中与代理保存不被阻塞，且代理失效后旧查询不回写缓存"] = (
        entered_ok and hit_fast and hit_res.get("code") == 200
        and proxy_fast and proxy_res.get("code") == 200 and proxy_res.get("data", {}).get("ok") is True
        and a_res.get("code") == 200 and "bilibili-900" in a_res.get("data", {}).get("players", {})
        and stale_skipped)
    root = Path(__file__).resolve().parent.parent
    watch_html = (root / "panel" / "templates" / "esports_watch.html").read_text(encoding="utf-8")
    out["弹幕复用单个 TextDecoder，保留安全播放器参数"] = (
        "var chatDecoder = null;" in watch_html
        and watch_html.count("new TextDecoder()") == 1
        and "enableWorker: false" in watch_html
        and "liveBufferLatencyChasing: false" in watch_html)

    # 自定义备选多视角模板渲染与转义校验
    custom_members = [
        {"id": "douyu-901", "name": "<b>主播甲</b>", "team": "<script>team</script>", "platform": "douyu",
         "platform_name": "斗鱼", "room": "901", "initial": "主", "off": False, "main": False,
         "url": "https://www.douyu.com/901", "play": "/esports/play/douyu-901",
         "danmaku": "/esports/danmaku/douyu-901", "embed": None},
        {"id": "bilibili-903", "name": "主播乙", "team": "乙队", "platform": "bilibili",
         "platform_name": "B站", "room": "903", "initial": "乙", "off": False, "main": False,
         "url": "https://live.bilibili.com/903", "play": "/esports/play/bilibili-903",
         "danmaku": "/esports/danmaku/bilibili-903",
         "embed": "https://www.bilibili.com/blackboard/live/live-activity-player.html?cid=903&quality=1"},
    ]
    custom_seed = {
        "douyu-901": {"state": "live", "loop": False, "title": "测试标题", "since": 1794900000, "avatar": "",
                      "unreachable": False}
    }
    custom_page_data = {
        "solo": True, "custom": True, "noun": "主播", "players": custom_members,
        "custom_ids": ["douyu-901", "bilibili-903"], "custom_status_base": "/esports/custom/status",
        "esports_url": "/esports", "selected": "douyu-901", "status_seed": custom_seed,
        "status_url": "/esports/custom/status?ids=douyu-901,bilibili-903", "game_url": "/esports/game",
        "failed_url": "/esports/failed/", "mpegts_url": "/static/vendor/mpegts.js",
        "platforms": {"douyu": True, "huya": True, "bilibili": True, "douyin": True, "twitch": True},
        "accounts": {}, "login": {}, "token": panel_app.app.config["TOKEN"], "follow": {"ids": []},
    }
    with panel_app.app.test_request_context("/esports/custom/watch?ids=douyu-901,bilibili-903&p=douyu-901"):
        custom_html = render_template(
            "esports_watch.html", solo=True, custom=True, noun="主播", teams=[],
            team_count=len(custom_members), total=len(custom_members), selected="douyu-901",
            event={"name": "自选多视角", "stage": f"{len(custom_members)} 位", "state": None, "mark": None},
            members=custom_members, rec=None, page_data=custom_page_data,
        )
    out["自选多视角纯备选侧栏渲染与 HTML 转义"] = (
        "watch-suggest" not in custom_html
        and 'id="watch-fav"' not in custom_html
        and 'data-filter="live"' not in custom_html
        and 'id="watch-mates"' not in custom_html
        and 'class="watch-row-rm"' in custom_html
        and 'id="watch-menu"' in custom_html
        and "自选主播" in custom_html
        and "右键可移出" in custom_html
        and "<b>主播甲</b>" not in custom_html
        and "<script>team</script>" not in custom_html
        and "&lt;b&gt;主播甲&lt;/b&gt;" in custom_html
        and "&lt;script&gt;team&lt;/script&gt;" in custom_html
        and 'id="watch-stage"' in custom_html
        and 'class="watch-custom-empty"' in custom_html
    )

    watch_css = (root / "panel" / "static" / "style_watch.css").read_text(encoding="utf-8")
    dm_item_rule = re.search(r"\.watch-danmaku-item\s*\{[^}]*\}", watch_css)
    out["看直播样式移除弹幕 will-change 且无重渲染属性 多屏视口自适应并隐藏主区底部品牌"] = (
        dm_item_rule is not None
        and "will-change" not in dm_item_rule.group(0)
        and "content-visibility" not in watch_css
        and "backdrop-filter" not in watch_css
        and ".watch-menu" in watch_css
        and ".watch-row-rm" in watch_css
        and "html:has(.watch-wrap) .side-holiday-lights span { animation: none; }" in watch_css
        and ".watch-stage-box.n2, .watch-stage-box.n3, .watch-stage-box.n4 { max-width: none; }" not in watch_css
        and ".watch-stage-box.n4.grid { max-width: calc(var(--multi-h) * 16 / 9); }" in watch_css
        and ".watch.watch-is-multi:not(:fullscreen) .watch-brand { display: none; }" in watch_css
        and ".watch.watch-is-multi .watch-side-brand { display: flex;" in watch_css
        and ".watch-stage-box.n3 .watch-cell.main-slot" in watch_css
        and ".watch-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; min-height: 32px; }" in watch_css
        and ".watch.watch-is-multi:not(:fullscreen) .watch-info { gap: 8px 10px; flex-wrap: wrap; min-height: 40px; }" in watch_css
        and ".watch.watch-is-multi:not(:fullscreen) .watch-who { flex: 1 1 160px; min-width: 140px; }" in watch_css
        and len(re.findall(r"@media \(max-width:", watch_css)) == 1
    )

    back_results = {}
    back_statuses = {}
    for target in (
        "/esports/custom/watch?ids=a,b&p=a",
        "/esports/streamers",
        "/esports/ev1/watch",
        "/esports/scrims",
        "/esports/weekly",
        "//evil.com",
        "/esports/../settings",
        "https://evil.com/esports/ev1/watch",
        "/esports/bad!id/watch",
        "/esports/custom/watch?ids=a\r\nX-Test: 1",
        "/esports/ev1/watch?p=a\x00b",
    ):
        with panel_app.app.test_request_context("/", method="POST", data={"next": target}):
            resp = panel_common.back_to_page()
            back_statuses[target] = resp.status_code
            back_results[target] = resp.headers.get("Location")
    out["back_to_page 白名单放行观看与电竞子页 拒绝外部路径穿越及控制字符跳回首页"] = (
        back_results["/esports/custom/watch?ids=a,b&p=a"] == "/esports/custom/watch?ids=a,b&p=a"
        and back_results["/esports/streamers"] == "/esports/streamers"
        and back_results["/esports/ev1/watch"] == "/esports/ev1/watch"
        and back_results["/esports/scrims"] == "/esports/scrims"
        and back_results["/esports/weekly"] == "/esports/weekly"
        and back_results["//evil.com"] == "/"
        and back_results["/esports/../settings"] == "/"
        and back_results["https://evil.com/esports/ev1/watch"] == "/"
        and back_results["/esports/bad!id/watch"] == "/"
        and back_statuses["/esports/custom/watch?ids=a\r\nX-Test: 1"] == 302
        and back_results["/esports/custom/watch?ids=a\r\nX-Test: 1"] == "/"
        and back_statuses["/esports/ev1/watch?p=a\x00b"] == 302
        and back_results["/esports/ev1/watch?p=a\x00b"] == "/"
    )

    with panel_app.app.test_request_context("/esports/custom/watch"):
        suppressed_watch = render_template(
            "esports_watch.html", solo=True, custom=True, noun="主播", teams=[],
            team_count=0, total=0, selected=None,
            event={"name": "自选多视角", "stage": "0 位", "state": None, "mark": None},
            members=[], rec=None, page_data=custom_page_data,
            ask_telemetry=True, ask_platform_account=True,
        )
    with panel_app.app.test_request_context("/"):
        shown_overview = render_template("base.html", ask_telemetry=True, ask_platform_account=True)
    out["观看页隐藏全局询问卡片 总览页照常显示"] = (
        'id="h-ask-stats"' not in suppressed_watch
        and 'id="h-ask-platform-account"' not in suppressed_watch
        and 'id="h-ask-stats"' in shown_overview
        and 'id="h-ask-platform-account"' in shown_overview
    )

    # 非 JSON 脚本语法检查与 Node VM 行为验证
    node_bin = shutil.which("node")
    script_blocks = [
        body for attrs, body in re.findall(r"<script([^>]*)>(.*?)</script>", custom_html, re.S)
        if "application/json" not in attrs and body.strip()
    ]
    syntax_ok = bool(node_bin) and len(script_blocks) >= 2
    if syntax_ok:
        for idx, code in enumerate(script_blocks):
            tmp_js = Path(folder) / f"watch_check_{idx}.js"
            tmp_js.write_text(code, encoding="utf-8")
            res = subprocess.run([node_bin, "--check", str(tmp_js)], capture_output=True, text=True, timeout=10)
            syntax_ok = syntax_ok and res.returncode == 0
    out["看直播页内联脚本通过 node --check"] = syntax_ok

    # 提取主内联脚本并在轻量 DOM 桩下验证核心交互
    main_js = next((b for b in script_blocks if 'getElementById("watch-data")' in b), "")
    vm_harness = r"""
const fs = require("fs");
const vm = require("vm");
const scriptCode = fs.readFileSync(process.argv[2], "utf8");

function runScenario(opts) {
  const fetchCalls = [];
  const replaceCalls = [];
  const sessionMap = Object.assign({}, opts.sessionMap || {});
  const localMap = Object.assign({}, opts.localMap || {});
  const clearedTimers = [];
  const createdTimers = [];
  const createdImgs = [];
  const listeners = { docCapture: {}, doc: {}, win: {} };
  let fakeNow = 1000000;
  let sortCalls = 0;

  function makeClassList(el) {
    const set = new Set();
    return {
      add: (...cs) => cs.forEach((c) => c && set.add(c)),
      remove: (...cs) => cs.forEach((c) => set.delete(c)),
      contains: (c) => set.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !set.has(c) : !!force;
        if (on) set.add(c); else set.delete(c);
        return on;
      },
      toString: () => Array.from(set).join(" "),
      _set: set,
    };
  }

  function makeEl(tag, id) {
    const el = {
      tagName: String(tag || "DIV").toUpperCase(),
      id: id || "",
      className: "",
      _text: "",
      hidden: false,
      disabled: false,
      open: false,
      value: "",
      href: "",
      title: "",
      src: "",
      dataset: {},
      style: {},
      attrs: {},
      children: [],
      parentNode: null,
      isConnected: true,
      listeners: {},
      clientWidth: 800,
      clientHeight: 450,
      offsetWidth: 100,
      offsetHeight: 36,
      addEventListener(type, fn) {
        (this.listeners[type] = this.listeners[type] || []).push(fn);
      },
      removeEventListener(type, fn) {
        if (!this.listeners[type]) return;
        this.listeners[type] = this.listeners[type].filter((f) => f !== fn);
      },
      dispatch(type, evt) {
        const e = Object.assign({
          type, target: this, stopped: false,
          preventDefault() {},
          stopPropagation() { this.stopped = true; },
          stopImmediatePropagation() { this.stopped = true; },
        }, evt || {});
        let cur = this;
        while (cur && !e.stopped) {
          (cur.listeners && cur.listeners[type] || []).forEach((fn) => {
            if (!e.stopped) fn.call(cur, e);
          });
          cur = cur.parentNode;
        }
      },
      setAttribute(k, v) {
        this.attrs[k] = String(v);
        if (k === "id") this.id = String(v);
        if (k === "data-row") this.dataset.row = String(v);
        if (k === "data-player") this.dataset.player = String(v);
        if (k === "data-remove") this.dataset.remove = String(v);
        if (k === "data-layout") this.dataset.layout = String(v);
        if (k === "data-grid") this.dataset.grid = String(v);
        if (k === "data-dual") this.dataset.dual = String(v);
      },
      getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; },
      removeAttribute(k) { delete this.attrs[k]; },
      hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); },
      append(...nodes) {
        nodes.forEach((n) => {
          if (n && typeof n === "object") {
            if (n.tagName === "FRAGMENT") {
              n.children.slice().forEach((c) => this.appendChild(c));
              n.children = [];
            } else this.appendChild(n);
          } else {
            this._text += String(n);
          }
        });
      },
      appendChild(n) {
        if (n.parentNode) n.parentNode.children = n.parentNode.children.filter((c) => c !== n);
        n.parentNode = this;
        this.children.push(n);
        return n;
      },
      insertBefore(n, ref) {
        if (n.parentNode) n.parentNode.children = n.parentNode.children.filter((c) => c !== n);
        n.parentNode = this;
        const i = ref ? this.children.indexOf(ref) : -1;
        if (i >= 0) this.children.splice(i, 0, n); else this.children.push(n);
        return n;
      },
      replaceChildren(...nodes) {
        this.children = [];
        this._text = "";
        this.append(...nodes);
      },
      remove() {
        if (this.parentNode) {
          this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
          this.parentNode = null;
        }
        this.isConnected = false;
      },
      contains(target) {
        let cur = target;
        while (cur) {
          if (cur === this) return true;
          cur = cur.parentNode;
        }
        return false;
      },
      closest(sel) {
        let cur = this;
        while (cur) {
          if (sel === ".watch-p-row" && cur.classList.contains("watch-p-row")) return cur;
          if (sel === ".watch-row-rm" && cur.classList.contains("watch-row-rm")) return cur;
          if (sel === "details" && cur.tagName === "DETAILS") return cur;
          if (sel === ".watch-controls" && cur.classList.contains("watch-controls")) return cur;
          cur = cur.parentNode;
        }
        return null;
      },
      getBoundingClientRect() { return { left: 20, top: 40, bottom: 80, right: 220, width: 200, height: 40 }; },
      focus() { doc.activeElement = this; },
      matches() { return false; },
      pause() {},
      load() {},
      play() { return Promise.resolve(); },
      currentTime: 0,
      get childElementCount() { return this.children.length; },
      get textContent() {
        return this._text + this.children.map((c) => c.textContent).join("");
      },
      set textContent(v) {
        this._text = String(v);
        this.children = [];
      },
      querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
      querySelectorAll(sel) {
        const res = [];
        const walk = (node, directOnly) => {
          node.children.forEach((c) => {
            if (matchSel(c, sel, node)) res.push(c);
            if (!directOnly) walk(c, false);
          });
        };
        if (sel.startsWith(":scope > ")) walk(this, true);
        else walk(this, false);
        return res;
      },
    };
    el.classList = makeClassList(el);
    Object.defineProperty(el, "className", {
      get: () => el.classList.toString(),
      set: (v) => {
        el.classList._set.clear();
        String(v || "").split(/\s+/).filter(Boolean).forEach((c) => el.classList._set.add(c));
      },
    });
    return el;
  }

  function matchSel(el, sel, root) {
    if (sel.startsWith(":scope > ")) return el.parentNode === root && matchSel(el, sel.slice(9), root);
    if (sel === ".watch-team-box") return el.classList.contains("watch-team-box");
    if (sel === ".watch-p") return el.classList.contains("watch-p");
    if (sel === ".watch-p-row") return el.classList.contains("watch-p-row");
    if (sel === ".watch-row-rm") return el.classList.contains("watch-row-rm");
    if (sel === ".watch-players") return el.classList.contains("watch-players");
    if (sel === ".watch-custom-back") return el.classList.contains("watch-custom-back");
    if (sel === ".watch-cell") return el.classList.contains("watch-cell");
    if (sel === ".watch-cell-btn") return el.classList.contains("watch-cell-btn");
    if (sel === ".watch-dual-resizer") return el.classList.contains("watch-dual-resizer");
    if (sel === ".watch-player") return el.classList.contains("watch-player");
    if (sel === ".watch-video") return el.classList.contains("watch-video");
    if (sel === "button") return el.tagName === "BUTTON";
    if (sel === ".watch-msg-title") return el.classList.contains("watch-msg-title");
    if (sel === "iframe") return el.tagName === "IFRAME";
    if (sel === "[data-avatar]") return el.hasAttribute("data-avatar");
    if (sel === "[data-time]") return el.hasAttribute("data-time");
    if (sel === "[data-act=\"remove\"]") return el.getAttribute("data-act") === "remove";
    if (sel === "[data-layout]") return el.hasAttribute("data-layout");
    if (sel === "[data-dual]") return el.hasAttribute("data-dual");
    if (sel === "[data-filter]") return el.hasAttribute("data-filter");
    if (sel === "[data-main-more]") return el.hasAttribute("data-main-more");
    if (sel === ".watch-team-logo img") return el.tagName === "IMG" && el.parentNode && el.parentNode.classList.contains("watch-team-logo");
    if (sel === "#watch-list .watch-p") return el.classList.contains("watch-p");
    if (sel === "#watch-list .watch-p-row") return el.classList.contains("watch-p-row");
    if (sel.startsWith('#watch-list .watch-p-row[data-row="')) {
      const m = sel.match(/data-row="([^"]+)"/);
      return !!m && el.classList.contains("watch-p-row") && el.dataset.row === m[1].replace(/\\/g, "");
    }
    if (sel.startsWith('.watch-p[data-player="')) {
      const m = sel.match(/data-player="([^"]+)"/);
      return !!m && el.classList.contains("watch-p") && el.dataset.player === m[1].replace(/\\/g, "");
    }
    if (sel === "#watch-list > details[data-team]:not([data-main])") return false;
    return false;
  }

  const byIdEl = {};
  function reg(tag, id, cls) {
    const e = makeEl(tag, id);
    if (cls) e.className = cls;
    if (id) byIdEl[id] = e;
    return e;
  }

  const rootWatch = reg("div", "watch", "watch");
  const stageBox = makeEl("div");
  stageBox.className = "watch-stage-box n1";
  const stageStyleProps = {};
  stageBox.style.setProperty = (k, v) => { stageStyleProps[k] = String(v); };
  stageBox.style.getPropertyValue = (k) => stageStyleProps[k] || "";
  stageBox.style.removeProperty = (k) => { delete stageStyleProps[k]; };
  const screen = reg("div", "watch-screen", "watch-screen");
  screen.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1000, height: 600, right: 1000, bottom: 600 });
  stageBox.appendChild(screen);
  rootWatch.appendChild(stageBox);
  reg("span", "watch-stage", "watch-stage");
  reg("div", "watch-info", "watch-info");
  reg("span", "watch-avatar", "es-avatar watch-avatar");
  reg("span", "watch-name", "watch-name");
  reg("span", "watch-team", "watch-team");
  reg("span", "watch-live-title", "watch-live-title");
  reg("span", "watch-room-dot", "es-dot");
  reg("span", "watch-room-text");
  reg("a", "watch-danmu");
  reg("a", "watch-gift");
  reg("a", "watch-go");
  reg("span", "watch-go-text");
  reg("button", "watch-follow");
  reg("button", "watch-login");
  reg("button", "watch-wall-full");
  const dualHead = reg("div", "watch-dual-head", "watch-seg watch-dual-layout");
  dualHead.hidden = true;
  const dualSide = reg("div", "watch-dual-side", "watch-seg watch-side-dual");
  dualSide.hidden = true;
  const dualBtns = ["side", "stack", "focus"].map((m) => {
    const b = makeEl("button");
    b.setAttribute("data-dual", m);
    dualHead.appendChild(b);
    return b;
  });
  const dualSideBtns = ["side", "stack", "focus"].map((m) => {
    const b = makeEl("button");
    b.setAttribute("data-dual", m);
    dualSide.appendChild(b);
    return b;
  });
  reg("div", "watch-edge");
  const side = reg("aside", "watch-side", "watch-side");
  reg("span", "watch-count", "watch-count");
  reg("p", "watch-unreachable", "watch-offline-note");
  const listWrap = reg("div", "watch-list", "watch-list");
  side.appendChild(listWrap);
  const soloBox = makeEl("div");
  soloBox.className = "watch-team-box watch-solo";
  soloBox.setAttribute("data-solo", "");
  const playersBox = makeEl("div");
  playersBox.className = "watch-players";
  const origAppendChild = playersBox.appendChild.bind(playersBox);
  playersBox.appendChild = function (n) {
    sortCalls++;
    return origAppendChild(n);
  };
  opts.pageData.players.forEach((p) => {
    const row = makeEl("div");
    row.className = "watch-p-row";
    row.setAttribute("data-row", p.id);
    const btn = makeEl("button");
    btn.className = "watch-p";
    btn.setAttribute("data-player", p.id);
    const av = makeEl("span");
    av.className = "es-avatar";
    av.setAttribute("data-avatar", "");
    av.textContent = p.initial;
    const tm = makeEl("span");
    tm.className = "watch-p-time num";
    tm.setAttribute("data-time", "");
    tm.textContent = "…";
    btn.append(av, tm);
    const rm = makeEl("button");
    rm.className = "watch-row-rm";
    rm.setAttribute("data-remove", p.id);
    row.append(btn, rm);
    origAppendChild(row);
  });
  soloBox.appendChild(playersBox);
  listWrap.appendChild(soloBox);
  const emptyBox = reg("div", "watch-custom-empty", "watch-custom-empty");
  emptyBox.hidden = opts.pageData.players.length > 0;
  const backLink = makeEl("a");
  backLink.className = "btn watch-custom-back";
  backLink.textContent = "返回电竞页";
  emptyBox.appendChild(backLink);
  listWrap.appendChild(emptyBox);
  reg("p", "watch-none", "watch-empty");
  const menuEl = reg("div", "watch-menu", "watch-menu");
  menuEl.hidden = true;
  const menuBtn = makeEl("button");
  menuBtn.className = "watch-menu-item";
  menuBtn.setAttribute("data-act", "remove");
  menuEl.appendChild(menuBtn);
  rootWatch.appendChild(menuEl);
  rootWatch.appendChild(side);
  const sideToggle = reg("button", "watch-side-toggle");
  sideToggle.dataset.name = "主播栏";
  reg("div", "watch-failed");
  reg("span", "watch-failed-text");
  reg("button", "watch-failed-retry");
  reg("div", "watch-embed-login");
  reg("span", "watch-embed-login-text");
  reg("button", "watch-embed-login-go");
  reg("button", "watch-embed-login-close");
  reg("div", "watch-apex");
  reg("button", "watch-apex-keep");
  reg("button", "watch-apex-close");
  reg("dialog", "login-dialog");
  reg("button", "login-close");
  reg("button", "login-refresh");
  reg("button", "login-logout");
  reg("h2", "h-login");
  reg("p", "login-status");
  reg("p", "login-note");
  reg("div", "login-qr-box");
  reg("img", "login-qr");
  const dataNode = reg("script", "watch-data");
  dataNode.textContent = JSON.stringify(opts.pageData);

  const layoutBtns = [
    ["1", ""],
    ["2", ""],
    ["3", ""],
    ["4", ""],
    ["4", "1"],
  ].map(([l, g]) => {
    const b = makeEl("button");
    b.setAttribute("data-layout", l);
    if (g) b.setAttribute("data-grid", g);
    return b;
  });

  const headEl = makeEl("head");
  const origHeadAppend = headEl.appendChild.bind(headEl);
  headEl.appendChild = function (n) {
    origHeadAppend(n);
    if (opts.onScriptAppend && n.tagName === "SCRIPT") opts.onScriptAppend(n);
    return n;
  };
  const doc = {
    head: headEl,
    visibilityState: "visible",
    activeElement: null,
    fullscreenElement: null,
    getElementById: (id) => byIdEl[id] || null,
    createElement: (tag) => {
      const e = makeEl(tag);
      if (String(tag).toLowerCase() === "img") createdImgs.push(e);
      return e;
    },
    createElementNS: (_ns, tag) => makeEl(tag),
    createDocumentFragment: () => makeEl("FRAGMENT"),
    querySelector: (sel) => {
      if (sel === ".watch-stage-box") return stageBox;
      return listWrap.querySelector(sel) || rootWatch.querySelector(sel);
    },
    querySelectorAll: (sel) => {
      if (sel === "[data-layout]") return layoutBtns;
      if (sel === "[data-dual]") return dualBtns.concat(dualSideBtns);
      if (sel === ".watch-team-box") return [soloBox];
      if (sel === ".watch-p") return listWrap.querySelectorAll(".watch-p");
      if (sel === "#watch-list .watch-p") return listWrap.querySelectorAll(".watch-p");
      if (sel === "#watch-list .watch-p-row") return listWrap.querySelectorAll(".watch-p-row");
      if (sel === "#watch-list > details[data-team]:not([data-main])") return [];
      return [];
    },
    addEventListener: (t, fn, capture) => {
      const bucket = capture ? listeners.docCapture : listeners.doc;
      (bucket[t] = bucket[t] || []).push(fn);
    },
    removeEventListener: (t, fn) => {
      if (listeners.doc[t]) listeners.doc[t] = listeners.doc[t].filter((f) => f !== fn);
      if (listeners.docCapture[t]) listeners.docCapture[t] = listeners.docCapture[t].filter((f) => f !== fn);
    },
  };
  function dispatchDoc(type, evt) {
    let immStopped = false;
    const e = Object.assign({
      type,
      target: doc,
      preventDefault() {},
      stopPropagation() {},
      stopImmediatePropagation() { immStopped = true; },
    }, evt || {});
    (listeners.docCapture[type] || []).forEach((fn) => {
      if (!immStopped) fn.call(doc, e);
    });
    (listeners.doc[type] || []).forEach((fn) => {
      if (!immStopped) fn.call(doc, e);
    });
    return { immStopped };
  }

  let timerSeq = 1;
  const pendingFetches = [];
  const origDate = Date;
  function FakeDate() { return new origDate(fakeNow); }
  FakeDate.now = () => fakeNow;
  const win = {
    document: doc,
    Date: FakeDate,
    location: { pathname: opts.pathname || "/esports/custom/watch" },
    history: { replaceState: (_s, _t, u) => replaceCalls.push(u) },
    sessionStorage: {
      getItem: (k) => (k in sessionMap ? sessionMap[k] : null),
      setItem: (k, v) => { sessionMap[k] = String(v); },
    },
    localStorage: {
      getItem: (k) => (k in localMap ? localMap[k] : null),
      setItem: (k, v) => { localMap[k] = String(v); },
    },
    CSS: { escape: (s) => String(s) },
    ResizeObserver: undefined,
    Intl: undefined,
    evoFollow: {
      state: { ids: [] },
      paint() {},
      paintAll() {},
      onChange() {},
      onFail() {},
    },
    requestAnimationFrame: (fn) => { fn(); return 1; },
    cancelAnimationFrame: () => {},
    performance: { now: () => 1000 },
    addEventListener: (t, fn) => { (listeners.win[t] = listeners.win[t] || []).push(fn); },
    removeEventListener: (t, fn) => {
      if (listeners.win[t]) listeners.win[t] = listeners.win[t].filter((f) => f !== fn);
    },
    setTimeout: (fn, ms) => {
      const id = timerSeq++;
      createdTimers.push({ id, ms, fn });
      return id;
    },
    clearTimeout: (id) => { if (id) clearedTimers.push(id); },
    setInterval: () => 1,
    clearInterval: () => {},
    fetch: (url) => {
      fetchCalls.push(url);
      if (opts.onFetch) {
        const mockResp = opts.onFetch(url);
        if (mockResp) return Promise.resolve(mockResp);
      }
      return new Promise((resolve) => pendingFetches.push({ url, resolve }));
    },
    URLSearchParams,
    innerWidth: 1280,
    innerHeight: 720,
  };
  win.window = win;
  const ctx = vm.createContext(win);
  vm.runInContext(scriptCode, ctx);

  function dispatchWin(type, evt) {
    const e = Object.assign({ type, target: win, preventDefault() {}, stopPropagation() {} }, evt || {});
    (listeners.win[type] || []).slice().forEach((fn) => fn.call(win, e));
  }
  return {
    doc, win, side, menuEl, menuBtn, rootWatch, stageBox, byIdEl, screen, listWrap, layoutBtns, dualHead, dualSide, dualBtns, dualSideBtns,
    fetchCalls, replaceCalls, sessionMap, localMap, createdTimers, clearedTimers, createdImgs, pendingFetches,
    dispatchDoc, dispatchWin,
    advanceNow: (ms) => { fakeNow += ms; },
    getSortCalls: () => sortCalls,
    resetSortCalls: () => { sortCalls = 0; },
    flushFetch: (idx, payload) => pendingFetches[idx].resolve({ ok: true, status: 200, json: () => Promise.resolve(payload) }),
    waitTicks: () => new Promise((r) => setTimeout(r, 15)),
  };
}

(async () => {
  const mkPlayer = (id, name, plat) => ({
    id, name, team: "测试队", platform: plat, platform_name: plat === "bilibili" ? "B站" : "斗鱼",
    room: id.split("-")[1], initial: name[0], off: false, main: false,
    url: plat === "bilibili" ? "https://live.bilibili.com/903" : "https://www.douyu.com/901",
    play: "/esports/play/" + id, danmaku: "/esports/danmaku/" + id,
    embed: plat === "bilibili" ? "https://www.bilibili.com/blackboard/live/live-activity-player.html?cid=903&quality=1" : null,
  });

  // 场景 1: 已命中 status_seed 的 B站主播首屏立即播放，不显示加载文案
  const s1 = runScenario({
    pageData: {
      solo: true, custom: true, noun: "主播",
      players: [mkPlayer("bilibili-903", "乙主播", "bilibili"), mkPlayer("douyu-901", "甲主播", "douyu")],
      custom_ids: ["bilibili-903", "douyu-901"], custom_status_base: "/esports/custom/status",
      esports_url: "/esports", selected: "bilibili-903",
      status_seed: { "bilibili-903": { state: "live", loop: false, title: "开播了", since: 1794900000, avatar: "https://example.com/a.jpg", unreachable: false } },
      status_url: "/esports/custom/status?ids=bilibili-903,douyu-901", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: { bilibili: { start: "/s", poll: "/p", logout: "/l", state: "/st" } }, token: "tok", follow: { ids: [] },
    },
  });
  const seededImmediate = s1.screen.querySelectorAll("iframe").length === 1
    && s1.screen.textContent.indexOf("正在看谁在播…") < 0
    && s1.createdImgs.length >= 1
    && s1.createdImgs.every((img) => img.loading === "lazy" && img.decoding === "async")
    && s1.sessionMap["evo-esports-custom-ids"] === '["bilibili-903","douyu-901"]';

  // 切换布局和选中不触发全量 sortRows 且保留 ids 参数
  s1.resetSortCalls();
  s1.layoutBtns[1].dispatch("click");
  s1.listWrap.querySelectorAll(".watch-p")[1].dispatch("click");
  const activeOnlyOk = s1.getSortCalls() === 0
    && s1.replaceCalls[s1.replaceCalls.length - 1] === "?ids=bilibili-903,douyu-901&p=douyu-901";
  // 切换回单屏验证 syncUrl 保留 ids 和 p
  s1.layoutBtns[0].dispatch("click");
  const layoutBackUrlOk = s1.replaceCalls[s1.replaceCalls.length - 1] === "?ids=bilibili-903,douyu-901&p=douyu-901";
  const layoutUrlOk = s1.replaceCalls.length >= 2;

  // 场景 2: 未命中 status_seed 的选中主播首屏仍显示正在看谁在播直到 refresh 完成
  const s2 = runScenario({
    pageData: {
      solo: true, custom: true, noun: "主播",
      players: [mkPlayer("bilibili-903", "乙主播", "bilibili"), mkPlayer("douyu-901", "甲主播", "douyu")],
      custom_ids: ["bilibili-903", "douyu-901"], custom_status_base: "/esports/custom/status",
      esports_url: "/esports", selected: "douyu-901",
      status_seed: { "bilibili-903": { state: "live", loop: false, title: "乙", since: 1794900000, avatar: "", unreachable: false } },
      status_url: "/esports/custom/status?ids=bilibili-903,douyu-901", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  const unseededWaits = s2.screen.textContent.indexOf("正在看谁在播…") >= 0
    && s2.byIdEl["watch-live-title"].textContent === "…";
  s2.flushFetch(0, {
    players: {
      "bilibili-903": { state: "live", loop: false, title: "乙", since: 1794900000, avatar: "", unreachable: false },
      "douyu-901": { state: "live", loop: false, title: "甲开播", since: 1794900000, avatar: "", unreachable: false },
    },
    platforms: { douyu: true, bilibili: true },
  });
  await s2.waitTicks();
  const unseededHydrated = s2.byIdEl["watch-live-title"].textContent === "甲开播";

  // 场景 3: removeCustom 清空播放格并更新 session 与 URL 与人数 全空后停止轮询且忽略在途旧回包
  const playingIframe = s1.screen.querySelectorAll("iframe")[0];
  const rmBtn1 = s1.listWrap.querySelectorAll(".watch-p-row")[0].querySelector(".watch-row-rm");
  rmBtn1.dispatch("click");
  const afterOneRm = s1.sessionMap["evo-esports-custom-ids"] === '["douyu-901"]'
    && s1.byIdEl["watch-stage"].textContent === "1 位"
    && s1.listWrap.querySelectorAll(".watch-p-row").length === 1
    && s1.replaceCalls[s1.replaceCalls.length - 1] === "?ids=douyu-901&p=douyu-901"
    && (!playingIframe || playingIframe.src === "about:blank");
  const rmBtn2 = s1.listWrap.querySelectorAll(".watch-p-row")[0].querySelector(".watch-row-rm");
  rmBtn2.dispatch("click");
  const fetchCountAfterEmpty = s1.fetchCalls.length;
  // 模拟移空前发出的在途 refresh 晚到回包 不得恢复已移出主播
  s1.flushFetch(0, {
    players: {
      "bilibili-903": { state: "live", loop: false, title: "旧", since: 1794900000, avatar: "", unreachable: false },
      "douyu-901": { state: "live", loop: false, title: "旧", since: 1794900000, avatar: "", unreachable: false },
    },
    platforms: { douyu: true, bilibili: true },
  });
  await s1.waitTicks();
  const afterAllRm = s1.sessionMap["evo-esports-custom-ids"] === "[]"
    && s1.byIdEl["watch-stage"].textContent === "0 位"
    && s1.byIdEl["watch-custom-empty"].hidden === false
    && s1.replaceCalls[s1.replaceCalls.length - 1] === "/esports/custom/watch"
    && s1.screen.textContent.indexOf("备选列表已清空") >= 0
    && s1.screen.textContent.indexOf("返回电竞页") >= 0
    && s1.fetchCalls.length === fetchCountAfterEmpty;

  // 场景 4: 移除正在播放的主播时单次 syncUrl 且更新 status_url 且清空格并支持 focusCell 与 clearCell
  const s3 = runScenario({
    pageData: {
      solo: true, custom: true, noun: "主播",
      players: [mkPlayer("bilibili-903", "乙主播", "bilibili"), mkPlayer("douyu-901", "甲主播", "douyu")],
      custom_ids: ["bilibili-903", "douyu-901"], custom_status_base: "/esports/custom/status",
      esports_url: "/esports", selected: "bilibili-903",
      status_seed: { "bilibili-903": { state: "live", loop: false, title: "直播中", since: 1794900000, avatar: "", unreachable: false } },
      status_url: "/esports/custom/status?ids=bilibili-903,douyu-901", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: { bilibili: { start: "/s", poll: "/p", logout: "/l", state: "/st" } }, token: "tok", follow: { ids: [] },
    },
  });
  s3.flushFetch(0, {
    players: {
      "bilibili-903": { state: "live", loop: false, title: "乙", since: 1794900000, avatar: "", unreachable: false },
      "douyu-901": { state: "live", loop: false, title: "甲", since: 1794900000, avatar: "", unreachable: false },
    },
    platforms: { douyu: true, bilibili: true },
  });
  await s3.waitTicks();
  // 双屏模式下测试 focusCell 与 clearCell 保留 ids 参数（扩容后红框已在空格 1 先点格 0 再点空格 1 验证不静音）
  s3.layoutBtns[1].dispatch("click");
  s3.replaceCalls.length = 0;
  const s3Cells = s3.screen.querySelectorAll(".watch-cell");
  s3Cells[0].dispatch("click");
  s3Cells[1].dispatch("click");
  const focusCellUrlOk = s3.replaceCalls[s3.replaceCalls.length - 1] === "?ids=bilibili-903,douyu-901&p=bilibili-903";
  s3Cells[0].dispatch("click");
  const clearCloseBtn = s3Cells[0].querySelectorAll(".watch-cell-btn")[1];
  clearCloseBtn.dispatch("click");
  const clearCellUrlOk = s3.replaceCalls[s3.replaceCalls.length - 1] === "?ids=bilibili-903,douyu-901";
  // 恢复选中并测试移除正在播放的主播仅触发 1 次 replaceState 且更新 status_url
  s3.listWrap.querySelectorAll(".watch-p")[0].dispatch("click");
  const s3Iframe = s3.screen.querySelectorAll("iframe")[0];
  s3.replaceCalls.length = 0;
  s3.listWrap.querySelectorAll(".watch-p-row")[0].querySelector(".watch-row-rm").dispatch("click");
  const s3SingleReplace = s3.replaceCalls.length === 1;
  s3.advanceNow(61000);
  s3.dispatchDoc("visibilitychange");
  const statusUrlUpdated = s3.fetchCalls[s3.fetchCalls.length - 1] === "/esports/custom/status?ids=douyu-901";
  const removePlayingOk = !!s3Iframe
    && s3Iframe.src === "about:blank"
    && s3SingleReplace
    && s3.replaceCalls[0] === "?ids=douyu-901"
    && s3.sessionMap["evo-esports-custom-ids"] === '["douyu-901"]'
    && statusUrlUpdated
    && focusCellUrlOk
    && clearCellUrlOk;

  // 场景 5: 全屏键盘右键菜单焦点保持与 Escape 捕获阶段拦截与回车移出后焦点顺延
  const s4 = runScenario({
    pageData: {
      solo: true, custom: true, noun: "主播",
      players: [mkPlayer("bilibili-903", "乙主播", "bilibili"), mkPlayer("douyu-901", "甲主播", "douyu")],
      custom_ids: ["bilibili-903", "douyu-901"], custom_status_base: "/esports/custom/status",
      esports_url: "/esports", selected: "bilibili-903",
      status_seed: {
        "bilibili-903": { state: "live", loop: false, title: "乙", since: 1794900000, avatar: "", unreachable: false },
        "douyu-901": { state: "live", loop: false, title: "甲", since: 1794900000, avatar: "", unreachable: false },
      },
      status_url: "/esports/custom/status?ids=bilibili-903,douyu-901", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: { bilibili: { start: "/s", poll: "/p", logout: "/l", state: "/st" } }, token: "tok", follow: { ids: [] },
    },
  });
  let bubbleEscHit = false;
  s4.doc.addEventListener("keydown", (e) => { if (e.key === "Escape") bubbleEscHit = true; });
  s4.doc.fullscreenElement = s4.rootWatch;
  s4.side.classList.add("open");
  const s4FirstBtn = s4.listWrap.querySelectorAll(".watch-p")[0];
  s4FirstBtn.focus();
  s4FirstBtn.dispatch("keydown", { key: "F10", shiftKey: true });
  const menuOpened = s4.menuEl.hidden === false && s4.doc.activeElement === s4.menuBtn;
  s4.side.dispatch("focusout", { relatedTarget: s4.menuBtn });
  const fullscreenSideStayedOpen = s4.side.classList.contains("open") && s4.menuEl.hidden === false;
  const escRes = s4.dispatchDoc("keydown", { key: "Escape" });
  const escClosedAndRestored = s4.menuEl.hidden === true
    && s4.doc.activeElement === s4FirstBtn
    && escRes.immStopped === true
    && bubbleEscHit === false;
  s4FirstBtn.dispatch("keydown", { key: "F10", shiftKey: true });
  s4.menuBtn.dispatch("click");
  const nextRowBtn = s4.listWrap.querySelectorAll(".watch-p")[0];
  const menuRemoveFocusMoved = s4.listWrap.querySelectorAll(".watch-p-row").length === 1
    && s4.doc.activeElement === nextRowBtn;

  // 场景 6: 非自选模式 syncUrl 维持原格式 ?p= 与 location.pathname
  const sNormal = runScenario({
    pathname: "/esports/live/watch",
    pageData: {
      solo: true, custom: false, noun: "主播",
      players: [mkPlayer("bilibili-903", "乙主播", "bilibili"), mkPlayer("douyu-901", "甲主播", "douyu")],
      selected: "bilibili-903",
      status_seed: { "bilibili-903": { state: "live", loop: false, title: "乙", since: 1794900000, avatar: "", unreachable: false } },
      status_url: "/esports/live/status", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: { bilibili: { start: "/s", poll: "/p", logout: "/l", state: "/st" } }, token: "tok", follow: { ids: [] },
    },
  });
  sNormal.listWrap.querySelectorAll(".watch-p")[0].dispatch("click");
  const normalSelectUrlOk = sNormal.replaceCalls[sNormal.replaceCalls.length - 1] === "?p=bilibili-903";
  sNormal.layoutBtns[1].dispatch("click");
  const nCells = sNormal.screen.querySelectorAll(".watch-cell");
  nCells[0].querySelectorAll(".watch-cell-btn")[1].dispatch("click");
  const normalClearUrlOk = sNormal.replaceCalls[sNormal.replaceCalls.length - 1] === "/esports/live/watch";

  // 场景 7: showBar 250ms 节流与 stallTimer 在 removeCustom 时被 clearTimeout 清理
  const sTimer = runScenario({
    onScriptAppend: (scriptEl) => {
      if (scriptEl.onload) scriptEl.onload();
    },
    onFetch: (url) => {
      if (url.indexOf("/esports/play/douyu-901") === 0) {
        return {
          ok: true, status: 200,
          json: () => Promise.resolve({
            ok: true, kind: "flv", stream: "http://127.0.0.1/s", applied: "0", logged: false,
            qualities: [{ id: "0", name: "原画" }, { id: "1", name: "蓝光" }],
          }),
        };
      }
      return null;
    },
    pageData: {
      solo: true, custom: true, noun: "主播",
      players: [mkPlayer("douyu-901", "甲主播", "douyu")],
      custom_ids: ["douyu-901"], custom_status_base: "/esports/custom/status",
      esports_url: "/esports", selected: "douyu-901",
      status_seed: { "douyu-901": { state: "live", loop: false, title: "甲", since: 1794900000, avatar: "", unreachable: false } },
      status_url: "/esports/custom/status?ids=douyu-901", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  sTimer.win.mpegts = {
    Events: { ERROR: "error", LOADING_COMPLETE: "complete" },
    getFeatureList: () => ({ mseLivePlayback: true }),
    createPlayer: () => ({ on() {}, attachMediaElement() {}, load() {}, pause() {}, unload() {}, detachMediaElement() {}, destroy() {} }),
  };
  await sTimer.waitTicks();
  const pBox = sTimer.screen.querySelector(".watch-player");
  const pVideo = sTimer.screen.querySelector(".watch-video");
  pBox.dispatch("mousemove");
  const tCountBefore = sTimer.createdTimers.length;
  sTimer.advanceNow(50);
  pBox.dispatch("mousemove");
  const throttleSkipped = sTimer.createdTimers.length === tCountBefore;
  sTimer.advanceNow(300);
  pBox.dispatch("mousemove");
  const throttleAllowed = sTimer.createdTimers.length === tCountBefore + 1;
  pVideo.currentTime = 10;
  pVideo.dispatch("waiting");
  sTimer.advanceNow(1000);
  pVideo.dispatch("waiting");
  sTimer.advanceNow(1000);
  pVideo.dispatch("waiting");
  const stallTimerEntry = sTimer.createdTimers.filter((t) => t.ms === 10000).pop();
  sTimer.listWrap.querySelectorAll(".watch-p-row")[0].querySelector(".watch-row-rm").dispatch("click");
  const stallTimerCleared = !!stallTimerEntry && sTimer.clearedTimers.indexOf(stallTimerEntry.id) >= 0;

  // 场景 8: 部分 status_seed 加 refresh 失败时未命中主播显示没查到且播放格带重试按钮
  const sPartialFail = runScenario({
    pageData: {
      solo: true, custom: true, noun: "主播",
      players: [mkPlayer("bilibili-903", "乙主播", "bilibili"), mkPlayer("douyu-901", "甲主播", "douyu")],
      custom_ids: ["bilibili-903", "douyu-901"], custom_status_base: "/esports/custom/status",
      esports_url: "/esports", selected: "douyu-901",
      status_seed: { "bilibili-903": { state: "offline", loop: false, title: "", since: null, avatar: "", unreachable: false } },
      status_url: "/esports/custom/status?ids=bilibili-903,douyu-901", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  sPartialFail.pendingFetches[0].resolve({ ok: false, status: 500, json: () => Promise.resolve({}) });
  await sPartialFail.waitTicks();
  const pfBtns = sPartialFail.listWrap.querySelectorAll(".watch-p");
  const pfSeededTime = pfBtns[0].querySelector("[data-time]").textContent;
  const pfUnseededTime = pfBtns[1].querySelector("[data-time]").textContent;
  const pfCellText = sPartialFail.screen.textContent;
  const partialSeedFailOk = pfSeededTime === "未开播"
    && pfUnseededTime === "没查到"
    && sPartialFail.byIdEl["watch-live-title"].textContent === "没查到"
    && pfCellText.indexOf("没查到谁在播") >= 0
    && pfCellText.indexOf("重试") >= 0;

  // 场景 9: 扩容与点选自动跳下一个空格子 声音主位按 2A 规则切换 三屏保持大屏在主位格
  const mkMultiPlayers = (n) => Array.from({ length: n }, (_, i) => mkPlayer("bilibili-90" + (i + 1), "主播" + (i + 1), "bilibili"));
  const mp = mkMultiPlayers(5);
  const seedAll = {};
  mp.forEach((p) => { seedAll[p.id] = { state: "live", loop: false, title: p.name, since: 1794900000, avatar: "", unreachable: false }; });
  const sAuto = runScenario({
    pathname: "/esports/ev1/watch",
    pageData: {
      solo: true, custom: false, noun: "主播", players: mp, selected: "bilibili-901",
      status_seed: seedAll, status_url: "/esports/ev1/status", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  // 单屏(0=A) -> 四宫格: 红框自动跳到空格 1 声音与 watch-info 留在 A
  sAuto.layoutBtns[4].dispatch("click");
  let aCells = sAuto.screen.querySelectorAll(".watch-cell");
  const autoExpandOk = aCells.length === 4
    && aCells[0].classList.contains("focus") === false
    && aCells[1].classList.contains("focus") === true
    && sAuto.byIdEl["watch-name"].textContent === "主播1"
    && sAuto.rootWatch.classList.contains("watch-is-multi") === true;
  // 点 B -> 填入格 1 声音切 B 红框跳格 2
  const aBtns = sAuto.listWrap.querySelectorAll(".watch-p");
  aBtns[1].dispatch("click");
  aCells = sAuto.screen.querySelectorAll(".watch-cell");
  const autoPickBOk = aCells[1].classList.contains("focus") === false
    && aCells[2].classList.contains("focus") === true
    && sAuto.byIdEl["watch-name"].textContent === "主播2";
  // 点 C -> 填格 2 声音 C 红框跳格 3
  aBtns[2].dispatch("click");
  aCells = sAuto.screen.querySelectorAll(".watch-cell");
  const autoPickCOk = aCells[3].classList.contains("focus") === true
    && sAuto.byIdEl["watch-name"].textContent === "主播3";
  // 点 D -> 填格 3 声音 D 满格后红框停在格 3
  aBtns[3].dispatch("click");
  aCells = sAuto.screen.querySelectorAll(".watch-cell");
  const autoPickDOk = aCells[3].classList.contains("focus") === true
    && sAuto.byIdEl["watch-name"].textContent === "主播4";
  // 点已在格 0 的 A -> 聚焦格 0 声音切 A 不重复开播
  aBtns[0].dispatch("click");
  aCells = sAuto.screen.querySelectorAll(".watch-cell");
  const autoFocusExistingOk = aCells[0].classList.contains("focus") === true
    && sAuto.byIdEl["watch-name"].textContent === "主播1"
    && JSON.parse(sAuto.sessionMap["evo-watch-slots:/esports/ev1/watch"]).slots.filter((x) => x === "bilibili-901").length === 1;
  // 三屏从单屏扩容时 main-slot 留在已播 A 红框落在空小格 1
  const sBig = runScenario({
    pathname: "/esports/ev2/watch",
    pageData: {
      solo: true, custom: false, noun: "主播", players: mp, selected: "bilibili-901",
      status_seed: seedAll, status_url: "/esports/ev2/status", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  sBig.layoutBtns[2].dispatch("click");
  const bCells = sBig.screen.querySelectorAll(".watch-cell");
  const bigSlotOk = bCells.length === 3
    && bCells[0].classList.contains("main-slot") === true
    && bCells[0].classList.contains("focus") === false
    && bCells[0].querySelectorAll(".watch-cell-btn")[0].hidden === false
    && bCells[1].classList.contains("main-slot") === false
    && bCells[1].classList.contains("focus") === true
    && bCells[1].querySelectorAll(".watch-cell-btn")[0].hidden === true;

  // 场景 10: 布局与格位持久化恢复 3A 规则 容量不足降级不覆盖全局偏好 非法浮点索引安全回退 URL 选中不覆盖焦点
  const mp9 = mkMultiPlayers(9);
  const seed9 = {};
  mp9.forEach((p) => { seed9[p.id] = { state: "live", loop: false, title: p.name, since: 1794900000, avatar: "", unreachable: false }; });
  const savedLayoutStr = JSON.stringify({ count: 4, grid: true });
  const sRestore = runScenario({
    pathname: "/esports/ev9/watch",
    localMap: { "evo-watch-layout": savedLayoutStr },
    sessionMap: { "evo-watch-slots:/esports/ev9/watch": JSON.stringify({ slots: ["bilibili-901", "bilibili-902", "bilibili-903", "bilibili-904"], focus: 2, audio: 1 }) },
    pageData: {
      solo: true, custom: false, noun: "主播", players: mp9, selected: null,
      status_seed: seed9, status_url: "/esports/ev9/status", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  let rCells = sRestore.screen.querySelectorAll(".watch-cell");
  const restoreFullOk = rCells.length === 4
    && sRestore.stageBox.classList.contains("grid") === true
    && sRestore.byIdEl["watch-name"].textContent === "主播2"
    && rCells[2].classList.contains("focus") === true;
  // 已占用格 focus=2 且 audio=1 时 点击格 2 应立即切换声音到主播 3
  rCells[2].dispatch("click");
  const clickFocusDiffAudioOk = sRestore.byIdEl["watch-name"].textContent === "主播3"
    && rCells[2].classList.contains("focus") === true;
  // 扩容时若 focus!=audio 应保留原主声道与 watch-info 并把红框跳至空格
  const sExpandKeep = runScenario({
    pathname: "/esports/evk/watch",
    localMap: { "evo-watch-layout": JSON.stringify({ count: 2, grid: false }) },
    sessionMap: { "evo-watch-slots:/esports/evk/watch": JSON.stringify({ slots: ["bilibili-901", "bilibili-902"], focus: 1, audio: 0 }) },
    pageData: {
      solo: true, custom: false, noun: "主播", players: mp9, selected: null,
      status_seed: seed9, status_url: "/esports/evk/status", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  sExpandKeep.layoutBtns[4].dispatch("click");
  const ekCells = sExpandKeep.screen.querySelectorAll(".watch-cell");
  const expandKeepAudioOk = ekCells.length === 4
    && sExpandKeep.byIdEl["watch-name"].textContent === "主播1"
    && ekCells[2].classList.contains("focus") === true
    && ekCells[1].classList.contains("focus") === false;
  // 非法浮点 audio 和 focus 启动不崩溃且安全回退
  const sFloat = runScenario({
    pathname: "/esports/evf/watch",
    localMap: { "evo-watch-layout": savedLayoutStr },
    sessionMap: { "evo-watch-slots:/esports/evf/watch": JSON.stringify({ slots: ["bilibili-901", "bilibili-902", "bilibili-903", "bilibili-904"], focus: 0.5, audio: 1.5 }) },
    pageData: {
      solo: true, custom: false, noun: "主播", players: mp9, selected: null,
      status_seed: seed9, status_url: "/esports/evf/status", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  const fCells = sFloat.screen.querySelectorAll(".watch-cell");
  const floatSafeBootOk = fCells.length === 4
    && sFloat.byIdEl["watch-name"].textContent === "主播1"
    && fCells[0].classList.contains("focus") === true;
  // 满格恢复时显式 URL 参数 p 应同步聚焦到对应格不被旧 focus 覆盖
  const sUrlFull = runScenario({
    pathname: "/esports/evu/watch",
    localMap: { "evo-watch-layout": savedLayoutStr },
    sessionMap: { "evo-watch-slots:/esports/evu/watch": JSON.stringify({ slots: ["bilibili-901", "bilibili-902", "bilibili-903", "bilibili-904"], focus: 2, audio: 1 }) },
    pageData: {
      solo: true, custom: false, noun: "主播", players: mp9, selected: "bilibili-904",
      status_seed: seed9, status_url: "/esports/evu/status", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  const uCells = sUrlFull.screen.querySelectorAll(".watch-cell");
  const urlFullFocusOk = uCells.length === 4
    && sUrlFull.byIdEl["watch-name"].textContent === "主播4"
    && uCells[3].classList.contains("focus") === true
    && uCells[2].classList.contains("focus") === false;
  const sDowngrade = runScenario({
    pathname: "/esports/custom/watch",
    localMap: { "evo-watch-layout": savedLayoutStr },
    pageData: {
      solo: true, custom: true, noun: "主播",
      players: [mkPlayer("bilibili-901", "主播1", "bilibili"), mkPlayer("bilibili-902", "主播2", "bilibili")],
      custom_ids: ["bilibili-901", "bilibili-902"], custom_status_base: "/esports/custom/status",
      esports_url: "/esports", selected: "bilibili-901",
      status_seed: {
        "bilibili-901": { state: "live", loop: false, title: "1", since: 1794900000, avatar: "", unreachable: false },
        "bilibili-902": { state: "live", loop: false, title: "2", since: 1794900000, avatar: "", unreachable: false },
      },
      status_url: "/esports/custom/status?ids=bilibili-901,bilibili-902", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: {}, token: "tok", follow: { ids: [] },
    },
  });
  const dCells = sDowngrade.screen.querySelectorAll(".watch-cell");
  const downgradeOk = dCells.length === 2
    && sDowngrade.stageBox.classList.contains("grid") === false
    && sDowngrade.localMap["evo-watch-layout"] === savedLayoutStr;

  // 场景 11: 双屏排版切换（左右/上下/一大一小）、主副互换、拖拽/键盘/双击重置、防 iframe 吞事件与不断流不重载
  const sDual = runScenario({
    pathname: "/esports/custom/watch",
    pageData: {
      solo: true, custom: true, noun: "主播", initial_grid: 2,
      players: [mkPlayer("bilibili-901", "OB1", "bilibili"), mkPlayer("bilibili-902", "OB2", "bilibili")],
      custom_ids: ["bilibili-901", "bilibili-902"], custom_status_base: "/esports/custom/status",
      esports_url: "/esports", selected: "bilibili-901",
      status_seed: {
        "bilibili-901": { state: "live", loop: false, title: "OB1", since: 1794900000, avatar: "", unreachable: false },
        "bilibili-902": { state: "live", loop: false, title: "OB2", since: 1794900000, avatar: "", unreachable: false },
      },
      status_url: "/esports/custom/status?ids=bilibili-901,bilibili-902", game_url: "/esports/game",
      failed_url: "/esports/failed/", mpegts_url: "/static/vendor/mpegts.js",
      platforms: { douyu: true, bilibili: true }, accounts: {}, login: { bilibili: { start: "/s", poll: "/p", logout: "/l", state: "/st" } }, token: "tok", follow: { ids: [] },
    },
  });
  const dualFramesBefore = sDual.screen.querySelectorAll("iframe");
  const resizer = sDual.screen.querySelector(".watch-dual-resizer");
  const dualInitOk = dualFramesBefore.length === 2
    && sDual.dualHead.hidden === false
    && sDual.dualSide.hidden === false
    && !!resizer && resizer.hidden === false
    && resizer.getAttribute("role") === "separator"
    && resizer.getAttribute("aria-orientation") === "vertical"
    && resizer.getAttribute("aria-valuenow") === "50"
    && sDual.stageBox.classList.contains("dual-side")
    && sDual.stageBox.style.getPropertyValue("--dual-split") === "50%";
  // 切换上下模式：垂直堆叠且不重载 iframe
  sDual.dualBtns[1].dispatch("click");
  const dualStackOk = sDual.stageBox.classList.contains("dual-stack")
    && resizer.getAttribute("aria-orientation") === "horizontal"
    && sDual.localMap["evo-watch-dual-mode"] === "stack"
    && sDual.screen.querySelectorAll("iframe")[0] === dualFramesBefore[0]
    && sDual.screen.querySelectorAll("iframe")[1] === dualFramesBefore[1];
  // 切换一大一小模式：默认 70%，big() 生效并给主屏加 main-slot，点副屏一键切主副且不重载 iframe
  sDual.dualBtns[2].dispatch("click");
  const dualCells = sDual.screen.querySelectorAll(".watch-cell");
  const dualFocusBeforeSwap = sDual.stageBox.classList.contains("dual-focus")
    && sDual.stageBox.style.getPropertyValue("--dual-split") === "70%"
    && dualCells[0].classList.contains("main-slot") === true
    && dualCells[1].classList.contains("main-slot") === false
    && dualCells[1].querySelectorAll(".watch-cell-btn")[0].title === "换到大屏（声音跟着这一格）";
  dualCells[1].querySelectorAll(".watch-cell-btn")[0].dispatch("click");
  const dualFocusSwapped = dualCells[0].classList.contains("main-slot") === false
    && dualCells[1].classList.contains("main-slot") === true
    && sDual.byIdEl["watch-name"].textContent === "OB2"
    && sDual.screen.querySelectorAll("iframe")[0] === dualFramesBefore[0]
    && sDual.screen.querySelectorAll("iframe")[1] === dualFramesBefore[1];
  // 拖拽分隔条：pointerdown 加 is-resizing，pointermove 限幅 25%-75%，pointerup 移除 is-resizing 并持久化
  resizer.dispatch("pointerdown", { button: 0, pointerType: "mouse", pointerId: 1 });
  const resizingDuringDrag = sDual.stageBox.classList.contains("is-resizing") === true;
  sDual.dispatchWin("pointermove", { clientX: 900, clientY: 100 });
  const clampedMaxOk = sDual.stageBox.style.getPropertyValue("--dual-split") === "75%"
    && resizer.getAttribute("aria-valuenow") === "75";
  sDual.dispatchWin("pointermove", { clientX: 100, clientY: 100 });
  const clampedMinOk = sDual.stageBox.style.getPropertyValue("--dual-split") === "25%"
    && resizer.getAttribute("aria-valuenow") === "25";
  sDual.dispatchWin("pointermove", { clientX: 620, clientY: 100 });
  sDual.dispatchWin("pointerup", {});
  const dragReleasedOk = sDual.stageBox.classList.contains("is-resizing") === false
    && sDual.stageBox.style.getPropertyValue("--dual-split") === "62%"
    && sDual.localMap["evo-watch-dual-split"] === "62";
  // 方向键微调 ±5% 与双击恢复默认 70%
  resizer.dispatch("keydown", { key: "ArrowRight" });
  const keyStepOk = sDual.stageBox.style.getPropertyValue("--dual-split") === "67%";
  resizer.dispatch("dblclick");
  const dblclickResetOk = sDual.stageBox.style.getPropertyValue("--dual-split") === "70%"
    && sDual.localMap["evo-watch-dual-split"] === "70";
  // 切回单屏时隐藏双屏切换组与分隔条
  sDual.layoutBtns[0].dispatch("click");
  const dualHiddenOnSingle = sDual.dualHead.hidden === true
    && sDual.dualSide.hidden === true
    && resizer.hidden === true;

  const result = {
    seededImmediate, layoutUrlOk, activeOnlyOk, layoutBackUrlOk, unseededWaits, unseededHydrated,
    afterOneRm, afterAllRm, removePlayingOk,
    menuOpened, fullscreenSideStayedOpen, escClosedAndRestored, menuRemoveFocusMoved,
    normalSelectUrlOk, normalClearUrlOk,
    throttleSkipped, throttleAllowed, stallTimerCleared,
    partialSeedFailOk,
    autoExpandOk, autoPickBOk, autoPickCOk, autoPickDOk, autoFocusExistingOk, bigSlotOk,
    restoreFullOk, clickFocusDiffAudioOk, expandKeepAudioOk, floatSafeBootOk, urlFullFocusOk, downgradeOk,
    dualInitOk, dualStackOk, dualFocusBeforeSwap, dualFocusSwapped,
    resizingDuringDrag, clampedMaxOk, clampedMinOk, dragReleasedOk,
    keyStepOk, dblclickResetOk, dualHiddenOnSingle,
  };
  console.log(JSON.stringify(result));
  if (!Object.values(result).every(Boolean)) process.exit(1);
})();
"""
    vm_ok = False
    if node_bin and main_js:
        main_js_path = Path(folder) / "watch_main.js"
        main_js_path.write_text(main_js, encoding="utf-8")
        vm_path = Path(folder) / "watch_vm.js"
        vm_path.write_text(vm_harness, encoding="utf-8")
        vm_res = subprocess.run([node_bin, str(vm_path), str(main_js_path)], capture_output=True, text=True, timeout=15)
        vm_ok = vm_res.returncode == 0
        if not vm_ok:
            print("VM 校验失败:", vm_res.stdout, vm_res.stderr)
    out["Node VM 验证首屏直出与未命中等待及 URL 同步与移出清空与轻量高亮"] = vm_ok
    return report(out)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
