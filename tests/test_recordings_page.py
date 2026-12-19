"""录像页（panel_recordings.py、recordings.html、recordings_watch.html）和战绩页的"看录像"按钮。

不用 ffmpeg：录像文件用假数据，时长写在 .json 里，缩略图用现成的 .jpg。
- 导航："录像"常驻，在"战绩"后面（2026-12-01 起；以前没打开录像、也没有录像时没有）；没开过录像时录像页写试验阶段的提示
- 列表：从新到旧，每张卡片有缩略图、时长、占用空间、传奇、模式和地图（对上的战绩里的）、名次、击杀、伤害、事件数；
  没 .json 的（上次崩了拼回来的）标"未完成"；上面写共多大、上限；没有录像时的说明
- 播放页：播放器不自动播放；时间轴上事件标在对应位置（时长 120 秒、60 秒处的倒地在 50%），每个是按钮、念得出名字和时刻；
  挨得很近的几个合成一个标记（几段颜色、个数、悬停写出全部），下面的列表照样一条一条列；
  断掉的那段画出来；下面的事件列表、高光和剪辑各自的占用空间；对上的战绩能点过去；网址带 t= 从那一刻开始；删除要先确认
- 录像文件支持拖动（Range 请求回 206）；缩略图；网址不能指到录像文件夹以外、分段文件夹里的文件
- 删除：MP4、.json、.jpg 一起删；没有口令不让删
- 批量删除（2026-11-29）：每张卡片一个勾选框；勾的每一局连同高光片段、快速剪辑一起删，没勾的不动，id 不对的不理；
  没有口令不让删；有文件删不掉时那一局留着、说出来
- 高光片段存在哪（2026-12-06）：新的片段在录像根目录的「highlights」文件夹里（和月份文件夹同级），老的还在整局旁边；
  两处都列、和整局是一张卡片，个数、占用大小、播放、缩略图、删除、批量删除都覆盖新文件夹；只录高光（整局删了）的照样列
- 筛选（反馈版 #87、#209、#224、#228）：类型（全部 / 有高光 / 有剪辑 / 没剪过的整局）、日期（从、到）、传奇、模式、
  地图，都在服务端做（网址参数），能叠加；选项从现有的录像里去重；上面写"筛出 N 个 / 共 M 个"；有"清除筛选"；最近 7 / 30 天
- 右键删除（反馈版 #87、#209、#224、#228）：卡片上右键弹出自己写的一层 div 菜单（role=menu），里面有"删除这个录像"；
  二次确认写明文件名、多大、不能恢复，确认以后照原来的删除接口（delete-many，一局全删）提交，删完停在原来的滚动位置
- 按日期清理（反馈版 #87、#209、#224、#228）：入口在"批量删除"旁边；选一个日期区间，先列出会删掉哪几局、共多大、并把
  那几局的 id 回给页面（dry=1），确认时只删这几个 id（预览以后刚录完的一局不会被删）；收藏的（整局旁边的 .favorite 文件）
  和快速剪辑不删，跳过的在话里写清有几个、多大；日期不对、没先看一遍的不删；只删录像文件，数据库里的战绩不动
- 战绩页：有录像的局多一个"看录像"按钮，指到那个录像；没录像的局没有
- 手动刷新（matches.html、_page_refresh.html）：战绩页、录像列表为空时也能刷新；录像页的刷新跟标题在一行；点了图标转圈
- 设置页"录像"一栏（假的 ffmpeg 和编码器检测）：没有 ffmpeg 时整栏不显示、打不开（正式版）；配置里只有一种格式时不显示编码格式；
  H.264、AV1 两种（2026-11-26 加回 AV1）：显卡编不了的 AV1 不能选、不保存，编得了的能选、保存；页面脚本问 WebView2 放不放得了 AV1；
  加回 AV1 以前检测的结果里没有 AV1：重新检测；
  打开时检测编码器、记住；画质四项一起保存，选了编不了的 AV1、乱填的不保存；声音两档（默认只录 Apex）；麦克风开关（默认关）、
  音量滑块（松手保存、范围）、测试麦克风（假的麦克风：录的时候有音量、录完取得回 WAV、正在录时不能再点、麦克风用不了时说原因）；
  估一局多大；硬盘上限的范围；
  保存位置（不是完整路径、在程序文件夹里的不行，填的留在输入框里；换了以后说原来的录像还在哪；改回默认）；关掉

- 模板拆成了这些片段（只改其中某个片段时，run_all --quick 靠这一行认出来要跑这组）：`_recordings_watch_edit.html`、`_recordings_watch_clips.html`、`_recordings_watch_edit_render.html`、`_recordings_watch_edit_preview.html`、`_recordings_watch_edit_drag.html`、`_recordings_watch_edit_keys.html`

运行：python tests/test_recordings_page.py
"""

import html
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlencode

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）
from _bootstrap import panel_css

import app_settings
import panel_app
import panel_matches
import obs_engine
import panel_recordings
import recorder
import storage

NOW = datetime.now().replace(microsecond=0)


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def nav_labels(raw):
    nav = re.findall(r'<nav class="nav".*?</nav>', raw, re.S)[0]
    return text(nav).split()


def set_size_mib(video, size):
    with video.open("r+b") as f:
        f.truncate(size * 2 ** 20)


def card_has_size(card, size):
    title = re.search(r'<h3 class="rec-title".*?</h3>', card, re.S)
    return (
        re.search(rf'<p class="rec-sub">[^<]*<span class="num rec-size">{size}</span></p>', card) is not None
        and title is not None
        and re.search(rf'<span class="sr-only">[^<]*，{size}(?:，|</span>)', title[0]) is not None)


def make_recording(base, started, name, duration, events=(), outages=(), legend="班加罗尔", sidecar=True):
    month = base / started.strftime("%Y-%m")
    month.mkdir(parents=True, exist_ok=True)
    video = month / f"{started:%Y-%m-%d_%H%M%S}_{name}.mp4"
    video.write_bytes(bytes(range(256)) * 16)  # 4 KB 的假录像
    video.with_suffix(".jpg").write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    if sidecar:
        video.with_suffix(".json").write_text(json.dumps({
            "version": 1, "video": video.name, "started": started.isoformat(timespec="seconds"),
            "first_frame": 0.4, "duration": duration, "match": {"legend": legend} if legend else {},
            "events": list(events), "outages": list(outages), "hud_changes": []}, ensure_ascii=False), encoding="utf-8")
    return video


def make_clip(full, name, index, count, start, end, events=(), of_duration=600, started=None, legend="恶灵", folder=None):
    """一段假的高光片段（highlights.save 存的样子），名字是整局的名字 + "_击杀1" 这样。默认放在整局旁边
    （2026-12-06 以前的存法，.json 里没有 of_dir）；folder 给「highlights」文件夹时是现在的存法，.json 里多一个
    of_dir（整局在哪个月份文件夹）。full 可以不存在（只录高光）。"""
    clip = Path(folder or full.parent) / f"{full.stem}_{name}.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    clip.write_bytes(bytes(range(256)) * 4)
    clip.with_suffix(".jpg").write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    clip.with_suffix(".json").write_text(json.dumps({
        "version": 1, "video": clip.name, "started": (started or NOW).isoformat(timespec="seconds"), "first_frame": 0.4,
        "highlight": {"of": full.name, **({"of_dir": full.parent.name} if clip.parent != full.parent else {}),
                      "name": name, "kind": "kill", "index": index, "count": count, "from": start, "to": end,
                      "of_duration": of_duration, "hits": ["kill"]},
        "duration": end - start, "match": {"legend": legend}, "events": list(events), "outages": []}, ensure_ascii=False),
        encoding="utf-8")
    return clip


def edit_page_checks(client, token, base):
    """快速剪辑（2026-11-26）：整局录像的播放页上有、片段上没有；导出（假的切，不用 ffmpeg）；剪辑在片段里排在后面、
    写"剪辑 1""整局的 2 段"；自己剪过照样能"保存高光"。"""
    import highlights
    out = {}
    started = NOW - timedelta(hours=12)
    full = make_recording(base, started, "排位_恶灵", 300, legend="恶灵",
                          events=[{"t": 40, "kind": "kill", "kills": 1, "count": 1}, {"t": 120, "kind": "knock"}])
    set_size_mib(full, 12)
    fid = f"{full.parent.name}/{full.stem}"
    real = highlights.save_edit
    calls = []
    result = {"error": None}

    def fake_edit(ffmpeg, video, pieces, log=print):
        calls.append((Path(video), pieces))
        if result["error"]:
            raise highlights.HighlightError(result["error"])
        highlights.check_pieces(pieces, 300)
        clip = Path(video).with_name(f"{Path(video).stem}_剪辑1.mp4")
        clip.write_bytes(bytes(range(256)) * 4)
        set_size_mib(clip, 3)
        clip.with_suffix(".json").write_text(json.dumps({
            "version": 1, "video": clip.name, "started": started.isoformat(timespec="seconds"), "first_frame": 0.4,
            "highlight": {"of": Path(video).name, "name": "剪辑1", "kind": "edit", "index": 1, "from": 118.0, "to": 45.0,
                          "of_duration": 300, "pieces": [[118.0, 125.0], [38.0, 45.0]]},
            "duration": 14.0, "match": {"legend": "恶灵"}, "events": [{"t": 2.0, "kind": "knock"}, {"t": 9.0, "kind": "kill"}],
            "outages": []}, ensure_ascii=False), encoding="utf-8")
        return clip
    highlights.save_edit = fake_edit
    try:
        raw = client.get("/recordings/watch", query_string={"v": fid}).get_data(as_text=True)
        panel = (re.findall(r'<section class="rec-edit" id="rec-edit".*?</section>', raw, re.S) or [""])[0]
        suggested = json.loads(html.unescape((re.findall(r'data-suggested="([^"]*)"', panel) or ["null"])[0]))
        out[f"整局的播放页：有'快速剪辑'（没有脚本时按钮藏着）、剪辑轨、局部放大微调条和左右把手、起点 / 终点（I / O）、预览、导出；"
            f"'把这局的高光加进来'按设置页勾的事件算好了（{suggested}）"] = (
            'id="rec-edit-toggle" aria-expanded="false" aria-controls="rec-edit" hidden' in raw and "hidden" in panel[:400]
            and 'id="rec-lane"' in raw and 'id="rec-zoom"' in panel
            and 'id="rec-handle-start"' in panel and 'id="rec-handle-end"' in panel and 'id="rec-edit-add"' in panel
            and 'aria-keyshortcuts="I"' in panel and 'aria-keyshortcuts="O"' in panel and 'id="rec-edit-export"' in panel
            and 'id="rec-edit-preview"' in panel and f'data-v="{fid}"' in panel and f'data-token="{token}"' in panel
            and suggested == [[10.0, 50.0], [100.0, 130.0]] and "把这局的高光加进来（<span class=\"num\">2</span> 段）" in panel)

        def post(pieces, with_token=True):
            data = {"v": fid, "pieces": pieces if isinstance(pieces, str) else json.dumps(pieces)}
            if with_token:
                data["token"] = token
            return client.post("/recordings/edit", data=data, headers={"X-Evo-Fetch": "1"})
        r = post([[118, 125], [38, 45]], with_token=False)
        out["导出：没有口令不让剪"] = r.status_code != 200 and calls == []
        r = post("这不是 JSON")
        out[f"导出：段不对（不是 JSON）不剪，回答原因（{r.get_json()}）"] = (
            r.status_code == 400 and r.get_json() == {"ok": False, "error": "没剪成：还没有挑要剪的段"})
        result["error"] = "读不出录像里的关键帧"
        r = post([[118, 125]])
        out["导出：切不成时回答原因，挑好的几段留在页面上（页面上的脚本只是写出原因）"] = (
            r.status_code == 400 and r.get_json()["error"] == "没剪成：读不出录像里的关键帧")
        result["error"] = None
        r = post([[118, 125], [38, 45]])
        data = r.get_json() or {}
        clip_id = f"{full.parent.name}/{full.stem}_剪辑1"
        out[f"导出：按页面上排的先后交给 save_edit，回答新剪辑的播放页（{data}）"] = (
            data.get("ok") is True and unquote(data.get("url", "")).endswith("v=" + clip_id)
            and calls[-1] == (full, [[118, 125], [38, 45]]))
        raw = client.get(data.get("url", "/")).get_data(as_text=True)
        clip_panel = (re.findall(r'<section class="rec-edit" id="rec-edit".*?</section>', raw, re.S) or [""])[0]
        clip_suggested = json.loads(html.unescape((re.findall(r'data-suggested="([^"]*)"', clip_panel) or ["null"])[0]))
        out["新剪辑的播放页：写着剪好了、不会被自动删；标题'剪辑 1'、'整局的 2 段'；删除写'删除这个剪辑'；片段上也支持快速剪辑且无重复高光建议"] = (
            'role="status">剪好了：2 段接成一个视频' in raw and "不会因为硬盘超过上限被自动删掉" in raw and "· 剪辑 1" in raw
            and "整局的 <span class=\"num\">2 段</span>" in raw and "删除这个剪辑" in raw and "确定删除这个剪辑吗" in raw
            and 'id="rec-edit"' in raw and 'id="rec-lane"' in raw and 'data-clip="1"' in clip_panel
            and clip_suggested == [] and 'id="rec-edit-suggest"' not in clip_panel)
        highlight = make_clip(full, "击杀1", 1, 1, 28.0, 50.0, started=started)
        set_size_mib(highlight, 2)
        raw = client.get("/recordings/watch", query_string={"v": fid}).get_data(as_text=True)
        strip = (re.findall(r'<section class="rec-clips".*?</section>', raw, re.S) or [""])[0]
        names = re.findall(r'<span class="rec-clip-name">([^<]*)</span>', strip)
        out[f"整局那一页：标题'高光和剪辑'，剪辑排在自动剪的高光后面（{names}）"] = (
            "高光和剪辑" in strip and names == ["击杀 1", "剪辑 1"])
        clip_cards = re.findall(r'<a class="rec-clip" .*?</a>', strip, re.S)
        expected = [("击杀 1", "0:28–0:50", "2 MB"), ("剪辑 1", "2 段", "3 MB")]
        out["播放页小卡片：高光 2 MB、剪辑 3 MB，分别显示各自的文件大小，读屏文案也包含大小"] = (
            len(clip_cards) == len(expected) and all(
                f'<span class="rec-clip-name">{name}</span>' in card
                and f'<span class="rec-clip-range num" aria-hidden="true">{span} · {size}</span>' in card
                and re.search(rf'<span class="sr-only">[^<]*，{size}，', card) is not None
                for card, (name, span, size) in zip(clip_cards, expected))
            and '· <span class="num">5 MB</span>' in strip)
        listed = client.get("/recordings").get_data(as_text=True)
        card = re.search(rf'<li data-group="{re.escape(fid)}">.*?</li>', listed, re.S)
        out["列表卡片：整局 12 MB 加高光 2 MB 和剪辑 3 MB，显示合计 17 MB，读屏文案也包含合计"] = (
            card is not None and card_has_size(card[0], "17 MB"))
        (full.with_name(f"{full.stem}_击杀1.mp4")).unlink()
        (full.with_name(f"{full.stem}_击杀1.json")).unlink()
        raw = client.get("/recordings/watch", query_string={"v": fid}).get_data(as_text=True)
        saved = []
        real_save = highlights.save
        highlights.save = lambda ffmpeg, video, picked, log=print: saved.append(video) or []
        try:
            client.post("/recordings/highlights", data={"v": fid, "token": token})
        finally:
            highlights.save = real_save
        out["只有自己剪的：'保存高光'照样能点、能存（自己剪过不算存过高光）"] = (
            re.search(r'<button type="submit" class="btn" >保存高光</button>', raw) is not None and saved == [full])
    finally:
        highlights.save_edit = real
        for video in base.glob(f"*/{started:%Y-%m-%d_%H%M%S}*"):
            video.unlink(missing_ok=True)
    return out


def show_checks(client, token, base):
    base = base / "Evo 录像,备份"
    video = make_recording(base, NOW, "排位, 高光", 20)
    rid = f"{video.parent.name}/{video.stem}"
    back = "/recordings/watch?" + urlencode({"v": rid, "t": 10})
    form = {"token": token, "v": rid, "next": back}
    shell, ole = mock.Mock(), mock.Mock()
    libraries = {"shell32": shell, "ole32": ole}
    with (mock.patch.object(panel_recordings, "folder", return_value=base),
          mock.patch("ctypes.OleDLL", side_effect=libraries.__getitem__), mock.patch("subprocess.Popen"),
          mock.patch("os.startfile") as open_folder):
        shown = client.post("/recordings/show", data=form)
        parsed = shell.SHParseDisplayName.call_args
        selected = shell.SHOpenFolderAndSelectItems.call_args
        exact = (parsed is not None and selected is not None and parsed.args[0].value == str(video.resolve())
                 and parsed.args[2]._obj is selected.args[0] and selected.args[1:] == (0, None, 0)
                 and ole.CoTaskMemFree.call_count == ole.CoUninitialize.call_count == 1 and not open_folder.called
                 and shown.status_code == 302 and shown.headers["Location"] == back)

        shell.SHOpenFolderAndSelectItems.side_effect = OSError("无法选中")
        fallback = client.post("/recordings/show", data=form)
        with client.session_transaction() as state:
            flash_messages = state.pop("_flashes", [])
        parent = (open_folder.call_args == mock.call(video.parent.resolve()) and fallback.headers["Location"] == back
                  and any("未能选中" in msg for _, msg in flash_messages)
                  and ole.CoTaskMemFree.call_count == ole.CoUninitialize.call_count == 2)

        open_folder.reset_mock()
        missing = client.post("/recordings/show", data={**form, "v": "2099-01/已删除"}, follow_redirects=True)
        reports_missing = (missing.request.path == "/recordings" and "找不到这个录像" in missing.get_data(as_text=True)
                           and not open_folder.called and shell.SHOpenFolderAndSelectItems.call_count == 2)

        root = client.post("/recordings/show", data={"token": token, "next": "/settings#recording"})
        opens_root = open_folder.call_args == mock.call(base) and root.headers["Location"] == "/settings#recording"
    shutil.rmtree(base)
    return {
        "在资源管理器中显示：完整路径含空格、逗号和中文时，选中路径对应的 MP4": exact,
        "Windows 无法选中录像时，打开实际所在目录并给出提示": parent,
        "录像已找不到时，提示并回录像列表": reports_missing,
        "打开文件夹：未指定录像时打开保存根目录，返回设置页": opens_root,
    }


def clip_checks(client, token, base, conn):
    """高光片段（highlights.py 存的）在录像页上：列表里和整局归成一张卡片、播放页下面的"高光片段"、"保存高光"按钮、删一段。"""
    import highlights
    out = {}
    start = NOW - timedelta(hours=6)
    full = make_recording(base, start, "排位_恶灵", 600, legend="恶灵",
                          events=[{"t": 100, "kind": "kill", "kills": 1, "count": 1}, {"t": 300, "kind": "knock"}])
    fid = f"{full.parent.name}/{full.stem}"
    c1 = make_clip(full, "击杀1", 1, 2, 70.0, 110.0, [{"t": 30, "kind": "kill", "kills": 1, "count": 1}], started=start)
    c2 = make_clip(full, "击倒1", 2, 2, 280.0, 310.0, [{"t": 20, "kind": "knock"}], started=start)
    ids = [f"{c.parent.name}/{c.stem}" for c in (c1, c2)]
    alone = base / full.parent.name / f"{NOW - timedelta(hours=8):%Y-%m-%d_%H%M%S}_匹配.mp4"  # 只录高光：整局删了
    a1 = make_clip(alone, "成盒1", 1, 1, 400.0, 415.0, [{"t": 10, "kind": "dead"}], started=NOW - timedelta(hours=8))
    match = storage.insert_match(conn, {"player_name": "Me", "ended_at": f"{start + timedelta(seconds=590):%Y-%m-%d %H:%M:%S}",
                                        "placement": 2, "kills": 1, "mode": "ranked", "legend": "恶灵"})
    lonely = storage.insert_match(conn, {"player_name": "Me", "ended_at": f"{NOW - timedelta(hours=8) + timedelta(seconds=420):%Y-%m-%d %H:%M:%S}",
                                         "placement": 12, "legend": "恶灵"})
    try:
        raw = client.get("/recordings").get_data(as_text=True)
        out["打开录像页：以前录的旁边的 .json、.jpg 设成隐藏（反馈版 #12），列表照样读得出来"] = (
            all(recorder.is_hidden(p.with_suffix(s)) for p in (full, c1) for s in (".json", ".jpg")) and "rec-card" in raw)
        cards = [text(c) for c in re.findall(r'<article class="rec-card".*?</article>', raw, re.S)]
        mine = [c for c in cards if "排名" not in c and "#2" in c]
        out[f"列表：整局和它的高光片段是一张卡片，写着'高光 2 段'（{mine}）"] = (
            len(mine) == 1 and "高光 2 段" in mine[0] and "10:00" in mine[0] and not any("击杀1" in c for c in cards))
        only = [c for c in cards if "只有高光" in c]
        link = re.findall(r'<a class="rec-thumb" href="([^"]+)"', raw)
        out[f"只录高光（整局删了）：标'只有高光'、时长写片段加起来的（0:15），点了放第一段（{only}）"] = (
            len(only) == 1 and "0:15" in only[0] and "高光 1 段" in only[0] and "#12" in only[0]
            and any(f"{a1.stem}" in l or "%E6%88%90%E7%9B%921" in l for l in link))
        with panel_app.app.app_context():
            links = panel_recordings.match_links([{"match_id": match}, {"match_id": lonely}])
        out[f"战绩页的'看录像'：有整局去整局，只有高光去第一段（{links}）"] = (
            links.get(match) == fid and links.get(lonely) == f"{a1.parent.name}/{a1.stem}")

        def mark(mid, state="1", **fields):
            return client.post(f"/matches/{mid}/favorite", data={"token": token, "favorite": state, **fields}).get_json()

        with mock.patch.object(recorder, "library_lock", side_effect=PermissionError):
            warning = mark(match)["warning"]
        out["录像目录忙时提示单独重试，战绩仍已收藏"] = (
            "录像收藏失败" in warning and storage.get_match(conn, match)["favorite"] and not recorder.is_favorite(full))
        out["收藏战绩保护对应整局和高光，不影响别局"] = (
            not mark(match)["warning"] and recorder.kept(full) and recorder.kept(c1) and not recorder.kept(a1))
        out["自动收藏在确认前不改任何星标"] = (
            mark(match, "0").get("confirm") == fid and storage.get_match(conn, match)["favorite"]
            and recorder.favorite_owner(full) == match)
        out["只有高光也按整组收藏，取消战绩收藏时可保留录像收藏"] = (
            not mark(lonely)["warning"] and recorder.is_favorite(alone) and recorder.kept(a1)
            and not mark(match, "0", recording="keep", video=fid)["warning"]
            and recorder.is_favorite(full) and not storage.get_match(conn, match)["favorite"])
        out["明确保留变为手动收藏，以后取消战绩不再询问"] = (
            recorder.favorite_owner(full) is None and not mark(match)["warning"]
            and mark(match, "0").get("kept") == fid and recorder.kept(full))
        out["录像不匹配时不取消任何录像收藏"] = (
            mark(lonely, "0", recording="remove", video=fid)["warning"]
            and recorder.is_favorite(full) and recorder.is_favorite(alone))
        out["同时取消收藏只去掉保护，保留高光文件和战绩"] = (
            not mark(lonely)["warning"] and not mark(lonely, "0", recording="remove", video=links[lonely])["warning"]
            and not recorder.kept(a1) and a1.is_file() and not storage.get_match(conn, lonely)["favorite"])

        def video_mark(value):
            return client.post("/recordings/favorite", data={"token": token, "g": fid, "favorite": value,
                               "next": "/recordings?favorites=1"}, follow_redirects=True).get_data(as_text=True)

        def shortcut(value, mid=match):
            return client.post("/recordings/favorite/match", data={
                "token": token, "g": fid, "favorite": value, "match_id": mid}).status_code

        video_mark("0")
        note = video_mark("1")
        out["手动收藏录像只提示一次，不自动改战绩"] = (
            "同时收藏战绩" in note and note.index('id="favorite-note"') > note.index("</main>")
            and not storage.get_match(conn, match)["favorite"]
            and "同时收藏战绩" not in client.get("/recordings").get_data(as_text=True))
        out["快捷收藏核对战绩，收藏后不再重复提示"] = (
            shortcut("1", lonely) == 409 and shortcut("1") == 204 and storage.get_match(conn, match)["favorite"]
            and "同时收藏战绩" not in video_mark("1"))
        out["在只看收藏里取消录像，战绩保留到主动点击快捷操作"] = (
            "同时取消战绩收藏" in video_mark("0") and storage.get_match(conn, match)["favorite"]
            and shortcut("1") == 409 and shortcut("0") == 204 and not storage.get_match(conn, match)["favorite"]
            and not recorder.is_favorite(full))
        full.with_suffix(".favorite").touch()
        out["旧空标记按手动收藏保护，即使过期弹窗要求移除也保留"] = (
            not mark(match)["warning"] and mark(match, "0", recording="remove", video=fid).get("kept") == fid
            and recorder.kept(full) and full.with_suffix(".favorite").stat().st_size == 0)
        video_mark("0")
        mark(match)
        real_lock = recorder.library_lock

        def turned_manual(video):  # 看过标记以后、拿到锁以前，录像页那边转成了手动收藏
            recorder.set_favorite(full, True)
            return real_lock(video)

        with mock.patch.object(recorder, "library_lock", turned_manual):
            raced = mark(match, "0", recording="remove", video=fid)
        out["拿到锁以前被转成手动收藏：在锁里看出来，不移除，说了原因"] = (
            bool(raced["warning"]) and recorder.is_favorite(full) and recorder.favorite_owner(full) is None)

        raw = client.get("/recordings/watch", query_string={"v": fid}).get_data(as_text=True)
        strip = (re.findall(r'<section class="rec-clips".*?</section>', raw, re.S) or [""])[0]
        out[f"整局的播放页：下面'高光片段'列出两段（名字、在整局的哪一段、时长、事件图标），'保存高光'不能再点（{text(strip)[:90]}）"] = (
            "击杀 1" in strip and "击倒 1" in strip and "1:10–1:50" in strip and "4:40–5:10" in strip and "0:40" in strip
            and strip.count('class="rec-clip') >= 2 and "ev-kill" in strip and re.search(r"<button[^>]*disabled[^>]*>已保存高光", strip)
            and 'aria-current="page"' not in strip)
        out["删整局时说高光片段不删"] = "高光片段不删" in raw
        raw = client.get("/recordings/watch", query_string={"v": ids[1]}).get_data(as_text=True)
        strip = (re.findall(r'<section class="rec-clips".*?</section>', raw, re.S) or [""])[0]
        current = re.findall(r'<a class="rec-clip current" href="([^"]+)" aria-current="page">', strip)
        out["片段的播放页：标题写片段的名字、整局的哪一段；正在放的那段标出来；有'看整局'；没有'保存高光'"] = (
            "· 击倒 1" in raw and "整局的 <span class=\"num\">4:40–5:10</span>" in raw and len(current) == 1
            and "看整局" in strip and "保存高光" not in strip and "删除这一段" in raw and f'name="back" value="{fid}"' in raw)
        raw = client.get("/recordings/watch", query_string={"v": f"{a1.parent.name}/{a1.stem}"}).get_data(as_text=True)
        out["只有高光的片段页：没有'看整局'，删掉回列表"] = "看整局" not in raw and 'name="back"' not in raw

        # 保存高光：假的切（不用 ffmpeg）
        bare = make_recording(base, NOW - timedelta(hours=10), "匹配_恶灵", 300, legend="恶灵",
                              events=[{"t": 50, "kind": "kill", "kills": 1, "count": 1}])
        bid = f"{bare.parent.name}/{bare.stem}"
        raw = client.get("/recordings/watch", query_string={"v": bid}).get_data(as_text=True)
        out["还没存高光的整局：写着'还没有保存高光'，'保存高光'能点"] = (
            "还没有保存高光" in raw and re.search(r'<button type="submit" class="btn" >保存高光</button>', raw))
        real = highlights.save
        calls = []
        result = {"clips": None, "error": None}

        def fake_save(ffmpeg, video, picked, log=print):
            calls.append((Path(video), picked))
            if result["error"]:
                raise highlights.HighlightError(result["error"])
            return result["clips"](video) if result["clips"] else []
        highlights.save = fake_save
        try:
            r = client.post("/recordings/highlights", data={"v": bid})
            out["保存高光：没有口令不让存"] = r.status_code != 302 and calls == []
            result["error"] = "读不出录像里的关键帧"
            r = client.post("/recordings/highlights", data={"v": bid, "token": token})
            raw = client.get(r.headers["Location"]).get_data(as_text=True)
            out["切不成：写出原因（红字）"] = 'role="alert">没存成：读不出录像里的关键帧' in raw
            result["error"] = None
            r = client.post("/recordings/highlights", data={"v": bid, "token": token})
            raw = client.get(r.headers["Location"]).get_data(as_text=True)
            out["一个勾了的事件都没有：说没有存"] = "这一局没有设置页里勾选的事件" in raw
            result["clips"] = lambda video: [make_clip(Path(video), "击杀1", 1, 1, 20.0, 60.0, started=NOW - timedelta(hours=10))]
            app_settings.set_value("recording_highlights", {"kill": {"on": True, "before": 12, "after": 3}})
            r = client.post("/recordings/highlights", data={"v": bid, "token": token})
            location = r.headers.get("Location", "")
            raw = client.get(location).get_data(as_text=True)
            out[f"保存高光：按设置页现在的切（击杀前 12 后 3），存好了跳回'高光片段'，写着存了几段（{location}）"] = (
                r.status_code == 302 and location.endswith("#h-clips") and calls[-1][0] == bare
                and calls[-1][1]["kill"] == {"on": True, "before": 12, "after": 3}
                and 'role="status">存好了 1 段高光' in raw and "击杀 1" in raw and "已保存高光" in raw)
            n = len(calls)
            r = client.post("/recordings/highlights", data={"v": bid, "token": token})
            raw = client.get(r.headers["Location"]).get_data(as_text=True)
            out["已经存过高光：不再切"] = len(calls) == n and "这一局已经存过高光了" in raw
        finally:
            highlights.save = real
            app_settings.set_value("recording_highlights", None)

        r = client.post("/recordings/delete", data={"v": ids[0], "token": token, "back": fid})
        out["删一段高光：只删这一段（MP4、.json、.jpg），回到整局那一页的'高光片段'"] = (
            r.status_code == 302 and r.headers["Location"].endswith("#h-clips") and "/recordings/watch" in r.headers["Location"]
            and not c1.exists() and not c1.with_suffix(".json").exists() and c2.exists() and full.exists())
    finally:
        for video in base.glob("*/*"):
            if video.stem.startswith((f"{start:%Y-%m-%d_%H%M%S}", f"{NOW - timedelta(hours=8):%Y-%m-%d_%H%M%S}",
                                      f"{NOW - timedelta(hours=10):%Y-%m-%d_%H%M%S}")):
                video.unlink(missing_ok=True)
    return out


def favorite_checks(client, token, base):
    base = base / "favorites"
    full = make_recording(base, NOW, "收藏整局", 60)
    clip = make_clip(full, "击杀1", 1, 1, 5, 15, folder=base / "highlights")
    clip_start = NOW - timedelta(days=35)
    clip_source = base / f"{clip_start:%Y-%m}" / f"{clip_start:%Y-%m-%d_%H%M%S}_只有高光.mp4"
    only_clip = make_clip(clip_source, "击杀1", 1, 1, 5, 15, started=clip_start, folder=base / "highlights")
    ordinary = make_recording(base, NOW - timedelta(hours=2), "旧录像", 60, sidecar=False)
    edit = make_clip(ordinary, "剪辑1", 1, 1, 0, 10, started=NOW - timedelta(hours=2))
    edit_meta = edit.with_suffix(".json")
    meta = json.loads(edit_meta.read_text(encoding="utf-8"))
    meta["highlight"]["kind"] = "edit"
    recorder.write_sidecar(edit, meta)
    for video, mb in ((full, 4), (clip, 2), (only_clip, 1), (ordinary, 3), (edit, 2)):
        with video.open("r+b") as f:
            f.truncate(mb * 2 ** 20)
    group = f"{full.parent.name}/{full.stem}"
    clip_group = f"{clip_source.parent.name}/{clip_source.stem}"
    ordinary_group = f"{ordinary.parent.name}/{ordinary.stem}"

    def post(gid, value="1", **fields):
        return client.post("/recordings/favorite", data={"g": gid, "favorite": value, **fields})

    def shown():
        raw = client.get("/recordings?favorites=1").get_data(as_text=True)
        return [html.unescape(g) for g in re.findall(r'<li data-group="([^"]+)"', raw)]

    out = {}
    with mock.patch.object(panel_recordings, "folder", return_value=base):
        denied = post(group)
        bad_value = post(group, "yes", token=token)
        missing = post("../outside", token=token)
        out["录像收藏：没有口令、非法状态或无效路径均不能收藏"] = (
            denied.status_code == 403 and bad_value.status_code == 400
            and missing.status_code == 302 and shown() == [])
        star = post(group, token=token)
        retry = post(group, token=token)
        post(clip_group, token=token)
        post(ordinary_group, token=token)
        out["录像收藏：按对局筛选，整局、只有高光和没有 .json 的旧录像都能收藏，重试不反转状态"] = (
            star.status_code == retry.status_code == 302 and shown() == [group, ordinary_group, clip_group])
        with mock.patch.object(recorder, "is_favorite", side_effect=PermissionError):
            unavailable = client.get("/recordings")
        out["录像收藏：收藏状态读不到时仍能查看录像，并写明原因"] = (
            unavailable.status_code == 200 and "收藏状态读不到" in unavailable.get_data(as_text=True))
        r = post(ordinary_group, "0", token=token, favorites="1")
        out["录像收藏：取消后留在收藏筛选，录像文件仍存在"] = (
            r.headers.get("Location") == "/recordings?favorites=1" and shown() == [group, clip_group] and ordinary.exists())
        was_enabled = app_settings.get("recording_enabled")
        app_settings.set_value("recording_enabled", True)  # 录像开着才有"硬盘上限"那一行和两条提醒
        with (mock.patch.object(panel_recordings, "limit_gb", return_value=9 / 1024),
              mock.patch.object(panel_recordings, "_ffmpeg", return_value=Path("ffmpeg.exe"))):
            listed = text(client.get("/recordings?favorites=1").get_data(as_text=True))
            settings = text(client.get("/settings").get_data(as_text=True))
        out["录像收藏：筛选时仍显示全部用量，收藏和快速剪辑占满上限时两页都提醒"] = (
            "共 12 MB" in listed and "收藏 7 MB" in listed and "超过从最旧的删起" in listed
            and "收藏和快速剪辑共占 9 MB" in listed and "收藏和快速剪辑共占 9 MB" in settings)

        def near_limit(limit_mb):  # 收藏和剪辑约 9 MB，一局按 2 MB 估
            with (mock.patch.object(panel_recordings, "limit_gb", return_value=limit_mb / 1024),
                  mock.patch.object(panel_recordings, "one_match_bytes", return_value=2 * 2 ** 20),
                  mock.patch.object(panel_recordings, "_ffmpeg", return_value=Path("ffmpeg.exe"))):
                return (text(client.get("/recordings").get_data(as_text=True)),
                        text(client.get("/settings").get_data(as_text=True)))
        near_list, near_settings = near_limit(10)
        room_list, room_settings = near_limit(12)
        out["录像收藏：收藏和剪辑没到上限、但放不下新录的一局时，两页也提醒；放得下时不提醒"] = (
            all("再录一局（约 2 MB" in page and "就超过上限" in page and "已达到上限" not in page
                for page in (near_list, near_settings))
            and "收藏和快速剪辑共占" not in room_list and "收藏和快速剪辑共占" not in room_settings)
        app_settings.set_value("recording_enabled", False)
        with (mock.patch.object(panel_recordings, "limit_gb", return_value=9 / 1024),
              mock.patch.object(panel_recordings, "_ffmpeg", return_value=Path("ffmpeg.exe"))):
            off_list = text(client.get("/recordings").get_data(as_text=True))
            off_settings = client.get("/settings").get_data(as_text=True)
        app_settings.set_value("recording_enabled", was_enabled)
        out["录像收藏：录像关着时设置页不显示硬盘上限，两页都不提醒（不录新的，也不会自动清理）"] = (
            'id="rec-limit-form"' not in off_settings and 'id="h-video"' in off_settings
            and "收藏和快速剪辑共占" not in off_list and "收藏和快速剪辑共占" not in text(off_settings)
            and "共 12 MB" in off_list)
        with recorder.library_lock(full):
            busy = client.post("/recordings/delete", data={"v": group, "token": token}, follow_redirects=True)
        out["录像目录锁被占用时，手动删除提示目录可能正忙，录像仍在"] = (
            busy.status_code == 200 and "录像目录可能正忙" in busy.get_data(as_text=True) and full.exists())
        client.post("/recordings/delete", data={"v": group, "token": token})
        out["录像收藏：手动删整局后仍保护同局片段，有片段的收藏卡继续显示"] = (
            not full.exists() and clip.exists() and group in shown())
        damaged = make_clip(full, "助攻1", 1, 1, 5, 15, folder=base / "highlights")
        damaged.with_suffix(".json").write_text("{", encoding="utf-8")
        client.post("/recordings/delete-many", data={"g": [group, clip_group], "token": token})
        out["录像收藏：最后一个可识别的片段手动删除后，损坏旁注的同组高光仍受保护"] = (
            not clip.exists() and damaged.exists() and recorder.kept(damaged))
        client.post("/recordings/delete", data={"v": f"highlights/{damaged.stem}", "token": token})
        out["录像收藏：手动删整张卡后移除收藏记录，普通录像保留"] = (
            not damaged.exists() and not only_clip.exists() and ordinary.exists() and not list(base.glob("*/*.favorite")))
    return out


def clip_folder_checks(client, token, base):
    """新的高光片段存在录像根目录的「highlights」文件夹里（2026-12-06 用户定的：不和整局混在月份文件夹里）：
    列表上和整局是一张卡片、个数和占用大小都算得上，播放页列得出来、能放、有缩略图、能删；整局留在原来的月份文件夹、
    老的片段（整局旁边的）也照旧在、两处一起列；批量删除两处都删；只录高光（整局删了）的片段照样列、照样放。"""
    import highlights
    out = {}
    start = NOW - timedelta(hours=13)
    full = make_recording(base, start, "排位_高光文件夹", 600, legend="恶灵",
                          events=[{"t": 60, "kind": "kill", "kills": 1, "count": 1}])
    fid = f"{full.parent.name}/{full.stem}"
    hi = base / highlights.HIGHLIGHT_DIR
    old = make_clip(full, "击杀1", 1, 2, 40.0, 70.0, started=start)  # 老位置：和整局放一个月份文件夹（没有 of_dir）
    new = make_clip(full, "击倒1", 2, 2, 240.0, 270.0, started=start, folder=hi)
    new_id = f"{new.parent.name}/{new.stem}"
    # 只录高光：整局已经删了，片段在「highlights」里（.json 里记着整局原来在哪个月份文件夹）
    gone_start = NOW - timedelta(hours=14)
    gone = base / f"{gone_start:%Y-%m}" / f"{gone_start:%Y-%m-%d_%H%M%S}_匹配.mp4"
    gone_gid = f"{gone.parent.name}/{gone.stem}"
    a1 = make_clip(gone, "成盒1", 1, 2, 400.0, 415.0, started=gone_start, folder=hi)
    set_size_mib(a1, 4)
    a1_id = f"{a1.parent.name}/{a1.stem}"
    a2 = None
    try:
        out[f"「highlights」文件夹：新的片段在录像根目录下、和月份文件夹同级，老的片段还在整局旁边；两处都找得到"
            f"（{highlights.folder(full)}，{[c.parent.name for c in highlights.existing(full)]}）"] = (
            hi.is_dir() and new.parent == hi and hi.parent == base and old.parent == full.parent
            and highlights.folder(new) == hi and highlights.existing(full) == [old, new])

        raw = client.get("/recordings").get_data(as_text=True)
        card = text((re.findall(r'<li data-group="' + re.escape(fid) + r'">.*?</li>', raw, re.S) or [""])[0])
        box = re.findall(r'<input type="checkbox"[^>]*name="g" value="' + re.escape(fid) + r'"[^>]*>', raw)
        size = full.stat().st_size + old.stat().st_size + new.stat().st_size
        want_total = panel_recordings.size_text(sum(p.stat().st_size for p in recorder.video_files(base)))
        out[f"列表：整局和两处片段是一张卡片（'高光 2 段'）、勾选框里三段的占用大小都算；上面的总数、占用大小也算新文件夹"
            f"（{' '.join(card.split())[:80]}）"] = (
            "高光 2 段" in card and "10:00" in card and len(box) == 1 and f'data-size="{size}"' in box[0]
            and 'data-clips="2"' in box[0] and f'共 <span class="num">{want_total}</span>' in raw)

        raw = client.get("/recordings/watch", query_string={"v": fid}).get_data(as_text=True)
        strip = (re.findall(r'<section class="rec-clips".*?</section>', raw, re.S) or [""])[0]
        links = [unquote(url) for url in re.findall(r'<a class="rec-clip[^"]*" href="([^"]+)"', strip)]
        out[f"整局的播放页：'高光片段'两处都列（老的击杀 1、新的击倒 1），新的那个能点进去"
            f"（{re.findall(r'<span class=\"rec-clip-name\">([^<]*)</span>', strip)}）"] = (
            "击杀 1" in strip and "击倒 1" in strip and "0:40–1:10" in strip and "4:00–4:30" in strip
            and any(("v=" + new_id) in url for url in links))
        raw = client.get("/recordings/watch", query_string={"v": new_id}).get_data(as_text=True)
        strip = (re.findall(r'<section class="rec-clips".*?</section>', raw, re.S) or [""])[0]
        out["新片段的播放页：标题'击倒 1'、整局的 4:00–4:30，有'看整局'，正在放的那段标出来"] = (
            "· 击倒 1" in raw and "整局的 <span class=\"num\">4:00–4:30</span>" in raw and "看整局" in strip
            and 'aria-current="page"' in strip)
        r = client.get("/recordings/video", query_string={"v": new_id}, headers={"Range": "bytes=0-9"})
        thumb = client.get("/recordings/thumb", query_string={"v": new_id})
        playing = (r.status_code, r.data, thumb.status_code, thumb.data[:2])
        r.close()  # 下面要删这两个文件：Windows 上被 send_file 开着的文件删不掉
        thumb.close()
        out[f"新片段能播放（Range 回 {playing[0]}、那一段）和取缩略图（{playing[2]}）"] = (
            playing[0] == 206 and playing[1] == bytes(range(10)) and playing[2] == 200 and playing[3] == b"\xff\xd8")

        listed = client.get("/recordings").get_data(as_text=True)
        card = (re.findall(r'<li data-group="' + re.escape(gone_gid) + r'">.*?</li>', listed, re.S) or [""])[0]
        links = [unquote(url) for url in re.findall(r'<a class="rec-thumb" href="([^"]+)"', listed)]
        out["只录高光：整局删了、片段在新文件夹里，列表照样标'只有高光'、时长写片段加起来的，点了放这一段"] = (
            "只有高光" in card and "0:15" in card and any(("v=" + a1_id) in url for url in links))
        raw = client.get("/recordings/watch", query_string={"v": a1_id}).get_data(as_text=True)
        out["只有高光（片段在 highlights 里）的片段页：没有'看整局'，删掉回列表"] = "看整局" not in raw and 'name="back"' not in raw

        a2 = make_clip(gone, "击杀1", 2, 2, 440.0, 450.0, started=gone_start, folder=hi)
        set_size_mib(a2, 5)
        listed = client.get("/recordings").get_data(as_text=True)
        card = re.search(rf'<li data-group="{re.escape(gone_gid)}">.*?</li>', listed, re.S)
        out["列表卡片：只有高光时合计 4 MB 和 5 MB，显示 9 MB，读屏文案也包含合计"] = (
            card is not None and card_has_size(card[0], "9 MB"))

        files = panel_recordings.group_files(fid)
        out[f"批量删除按卡片 id 找这一局的全部文件：整局和两处片段都找得到（{[p.name for p in files]}）"] = (
            {p.resolve() for p in files} == {full.resolve(), old.resolve(), new.resolve()})
        r = client.post("/recordings/delete", data={"v": new_id, "token": token, "back": fid})
        out["删一段新片段：只删这一段（MP4、.json、.jpg），回到整局那一页；整局和老的片段都还在"] = (
            r.status_code == 302 and r.headers["Location"].endswith("#h-clips") and not new.exists()
            and not new.with_suffix(".json").exists() and not new.with_suffix(".jpg").exists()
            and full.exists() and old.exists())
        r = client.post("/recordings/delete-many", data={"g": [fid, gone_gid], "token": token})
        raw = client.get(r.headers["Location"]).get_data(as_text=True)
        left = [p for video in (full, old, a1, a2) for p in (video, video.with_suffix(".json"), video.with_suffix(".jpg"))]
        out["批量删除：整局旁边的老片段和「highlights」里的片段一起删（MP4、.json、.jpg），只录高光的那一局也删"] = (
            r.status_code == 302 and not any(p.exists() for p in left) and "删掉了 2 局录像" in raw and fid not in raw)
    finally:
        for video in (full, old, new, a1, a2):
            if video is None:
                continue
            for path in (video, video.with_suffix(".json"), video.with_suffix(".jpg")):
                path.unlink(missing_ok=True)
        if hi.is_dir() and not any(hi.iterdir()):
            hi.rmdir()
    return out


def bulk_delete_checks(client, token, base):
    """列表页的"批量删除"（2026-11-29）：每张卡片一个勾选框（值是这一局的 id，带上多大、几段高光、几个剪辑），
    勾的每一局连同高光片段、快速剪辑一起删；没勾的不动；id 不对的不理；有文件删不掉时那一局留着、说出来。"""
    import highlights
    out = {}
    times = [NOW - timedelta(hours=h) for h in (20, 22, 24, 26)]
    full = make_recording(base, times[0], "排位_班加罗尔", 600)
    c1 = make_clip(full, "击杀1", 1, 2, 70.0, 110.0, started=times[0])
    c2 = make_clip(full, "击倒1", 2, 2, 280.0, 310.0, started=times[0])
    e1 = make_clip(full, "剪辑1", 1, 1, 0.0, 30.0, started=times[0])
    meta = json.loads(e1.with_suffix(".json").read_text(encoding="utf-8"))
    meta["highlight"].update(kind=highlights.EDIT_KIND, pieces=[[0, 10], [50, 70]])
    e1.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    alone = base / full.parent.name / f"{times[1]:%Y-%m-%d_%H%M%S}_匹配.mp4"  # 只录高光：整局删了
    a1 = make_clip(alone, "成盒1", 1, 1, 400.0, 415.0, started=times[1])
    keep = make_recording(base, times[2], "匹配_恶灵", 300)
    locked = make_recording(base, times[3], "排位_恶灵", 300)
    gid, aid, kid, lid = (f"{v.parent.name}/{v.stem}" for v in (full, alone, keep, locked))
    group = [full, c1, c2, e1]
    try:
        raw = client.get("/recordings").get_data(as_text=True)
        boxes = {html.unescape(m.group(1)): m.group(0) for m in re.finditer(r'<input type="checkbox" class="rec-check" name="g" value="([^"]+)"[^>]*>', raw, re.S)}
        size = sum(v.stat().st_size for v in group)
        mine = boxes.get(gid, "")
        out[f"列表：'批量删除'按钮（没有脚本时藏着）、每张卡片一个勾选框，值是这一局的 id，写着多大、几段高光、几个剪辑（{mine[:160]}）"] = (
            re.search(r'<button type="button" class="btn" id="rec-select-btn"[^>]*hidden>批量删除</button>', raw) is not None
            and {gid, aid, kid, lid} <= set(boxes) and f'data-size="{size}"' in mine and 'data-clips="2"' in mine
            and 'data-edits="1"' in mine and 'form="rec-bulk-form"' in mine and 'id="rec-bulk-form"' in raw
            and 'action="/recordings/delete-many"' in raw)

        client.post("/recordings/delete-many", data={"g": [gid, aid]})
        out["批量删除：没有口令不让删"] = all(v.exists() for v in group + [a1])

        r = client.post("/recordings/delete-many", data={"g": [gid, aid, gid, "../evo", f"{full.parent.name}\\x", "nope"], "token": token})
        raw = client.get(r.headers["Location"]).get_data(as_text=True)
        gone = [v.with_suffix(s) for v in group + [a1] for s in (".mp4", ".json", ".jpg")]
        out["批量删除：勾的两局连同高光片段、快速剪辑一起删（MP4、.json、.jpg），没勾的不动、id 不对的不理，回到列表说删了几局"] = (
            r.status_code == 302 and r.headers["Location"].endswith("/recordings") and not any(p.exists() for p in gone)
            and keep.exists() and locked.exists() and "删掉了 2 局录像" in raw and gid not in raw and kid in raw)

        r = client.post("/recordings/delete-many", data={"g": [gid], "token": token})
        raw = client.get(r.headers["Location"]).get_data(as_text=True)
        out["批量删除：选的已经删掉了：说没有删掉"] = "没有删掉录像" in raw

        real_unlink = Path.unlink

        def busy(self, missing_ok=False):
            if self == locked:
                raise PermissionError("正在播放")
            return real_unlink(self, missing_ok=missing_ok)
        with mock.patch.object(Path, "unlink", busy):
            r = client.post("/recordings/delete-many", data={"g": [lid, kid], "token": token})
        raw = client.get(r.headers["Location"]).get_data(as_text=True)
        out["批量删除：有文件删不掉（正被占用）：那一局留着、说出来，别的照删"] = (
            locked.exists() and locked.with_suffix(".json").exists() and not keep.exists()
            and "删掉了 1 局录像" in raw and "1 局有文件删不掉" in raw)
    finally:
        for video in base.glob("*/*"):
            if video.stem.startswith(tuple(f"{t:%Y-%m-%d_%H%M%S}" for t in times)):
                video.unlink(missing_ok=True)
    return out


def filter_and_export_checks(client, token, base, conn):
    """录像页区间筛选（名次 / 击杀 / 伤害）、筛选后删除与导出事件节点 JSON。"""
    out = {}
    # 放在很久以前（200 天前），不和 #103 那几组测试的"十天、二十天前"撞上（战绩按时间对上录像）
    t1 = NOW - timedelta(days=200)
    t2 = NOW - timedelta(days=199)
    t3 = NOW - timedelta(days=198)
    v1 = make_recording(base, t1, "筛1_恶灵", 300, legend="恶灵", events=[
        {"t": 45.2, "kind": "knock"},
        {"t": 52.8, "kind": "kill", "count": 2},
        {"t": 110.0, "kind": "assist", "count": 1},
        {"t": 180.5, "kind": "knocked"},
    ])
    v2 = make_recording(base, t2, "筛2_班加罗尔", 420, legend="班加罗尔", events=[
        {"t": 30.0, "kind": "assist_knock"},
        {"t": 95.0, "kind": "kill", "count": 1},
    ])
    v3 = make_recording(base, t3, "筛3_未关联", 200, legend="寻血猎犬", events=[{"t": 12.0, "kind": "dead"}])
    c1 = make_clip(v1, "击杀1", 1, 1, 42.0, 60.0, events=[{"t": 10.8, "kind": "kill", "count": 2}],
                   of_duration=300, started=t1, legend="恶灵", folder=base / "highlights")
    m1 = storage.insert_match(conn, {"player_name": "Me", "ended_at": f"{t1 + timedelta(seconds=310):%Y-%m-%d %H:%M:%S}",
                                     "placement": 1, "kills": 8, "damage": 2400, "mode": "ranked", "legend": "恶灵"})
    m2 = storage.insert_match(conn, {"player_name": "Me", "ended_at": f"{t2 + timedelta(seconds=430):%Y-%m-%d %H:%M:%S}",
                                     "placement": 7, "kills": 2, "damage": 650, "mode": "ranked", "legend": "班加罗尔"})
    g1 = f"{v1.parent.name}/{v1.stem}"
    g2 = f"{v2.parent.name}/{v2.stem}"
    g3 = f"{v3.parent.name}/{v3.stem}"

    # 区间筛选（含上下限反填自动对调、未对上战绩的局不命中区间）：和 #103 的筛选在同一个表单里、同一个"筛出 N 个"
    r_high = client.get("/recordings", query_string={"pmin": "3", "pmax": "1", "kmin": "5", "dmin": "2000"})
    html_high = r_high.get_data(as_text=True)
    filters_form = html_high.split('id="rec-filters"', 1)[-1].split("</form>", 1)[0]
    out["录像筛选：名次/击杀/伤害区间过滤准确，上下限反填自动对调，未对上战绩的局不命中"] = (
        r_high.status_code == 200 and f'data-group="{g1}"' in html_high
        and f'data-group="{g2}"' not in html_high and f'data-group="{g3}"' not in html_high
        and 'id="rec-filter-delete"' in html_high)
    out["录像筛选：区间框在 #103 的筛选表单里（只有一条筛选栏），填的数对调后回显，导出链接带着筛选条件"] = (
        all(f'name="{key}"' in filters_form for key in ("pmin", "pmax", "kmin", "kmax", "dmin", "dmax"))
        and 'name="pmin" value="1"' in filters_form and 'name="pmax" value="3"' in filters_form
        and "rec-filter-bar" not in html_high and html_high.count('id="rec-filters"') == 1
        and "/recordings/export?pmin=3&amp;pmax=1&amp;kmin=5&amp;dmin=2000" in html_high)
    r_none = client.get("/recordings", query_string={"kmin": "1"})
    out["录像筛选：只填一头（击杀至少 1）时没对上战绩的局不算，没有筛选条件时不出\"删除筛选结果…\""] = (
        f'data-group="{g3}"' not in r_none.get_data(as_text=True)
        and f'data-group="{g1}"' in r_none.get_data(as_text=True)
        and 'id="rec-filter-delete"' not in client.get("/recordings").get_data(as_text=True))

    # 导出 JSON：和战绩页的"导出 CSV"一样是个下载链接（只读）；按筛选导出包含全部事件节点与高光片段节点
    r_exp = client.get("/recordings/export", query_string={"pmin": "1", "pmax": "3", "kmin": "5", "dmin": "2000"})
    payload = json.loads(r_exp.get_data(as_text=True)) if r_exp.status_code == 200 else {}
    rec0 = (payload.get("recordings") or [{}])[0]
    node_kinds = [n["kind"] for n in rec0.get("nodes", [])]
    clip0 = (rec0.get("clips") or [{}])[0]
    out["录像导出 JSON：按筛选导出并包含完整事件节点（击倒/击杀/助攻/倒地）与片段节点"] = (
        r_exp.status_code == 200
        and "attachment;" in r_exp.headers.get("Content-Disposition", "")
        and payload.get("count") == 1 and rec0.get("group") == g1 and payload.get("picked") is False
        and payload.get("filters", {}).get("placement") == {"min": 1, "max": 3}
        and rec0.get("match", {}).get("placement") == 1 and rec0.get("match", {}).get("damage") == 2400
        and node_kinds == ["knock", "kill", "assist", "knocked"]
        and rec0["nodes"][1]["count"] == 2 and rec0["nodes"][2]["t"] == 110.0
        and clip0.get("name") == "击杀 1" and [n["kind"] for n in clip0.get("nodes", [])] == ["kill"])

    # 按勾选 g 导出指定视频；一个都对不上时回到列表、说一声
    r_pick = client.get("/recordings/export", query_string={"g": [g2]})
    picked_payload = json.loads(r_pick.get_data(as_text=True)) if r_pick.status_code == 200 else {}
    r_empty = client.get("/recordings/export", query_string={"g": ["2000-01/没有这一局"], "kmin": "5"})
    out["录像导出 JSON：支持按批量勾选 g 导出指定局节点，对不上时回到列表"] = (
        r_pick.status_code == 200 and picked_payload.get("count") == 1 and picked_payload.get("picked") is True
        and picked_payload["recordings"][0]["group"] == g2
        and [n["kind"] for n in picked_payload["recordings"][0]["nodes"]] == ["assist_knock", "kill"]
        and r_empty.status_code == 302 and r_empty.headers.get("Location", "").endswith("/recordings?kmin=5"))

    # 导出里没有本机路径（path，带着 Windows 用户名）；只剩高光的局（整局删了）整局那几项是 null，不指到第一段高光上
    t4 = NOW - timedelta(days=197)
    gone = base / t4.strftime("%Y-%m") / f"{t4:%Y-%m-%d_%H%M%S}_筛4_只剩高光.mp4"
    c4 = make_clip(gone, "击杀1", 1, 1, 20.0, 40.0, events=[{"t": 5.0, "kind": "kill"}], of_duration=300, started=t4,
                   folder=base / "highlights")
    g4 = f"{gone.parent.name}/{gone.stem}"
    r_all = client.get("/recordings/export", query_string={"g": [g1, g4]})
    all_text = r_all.get_data(as_text=True)
    all_payload = json.loads(all_text) if r_all.status_code == 200 else {}
    by_group = {rec["group"]: rec for rec in all_payload.get("recordings", [])}

    def keys(value):
        if isinstance(value, dict):
            return set(value) | set().union(*(keys(v) for v in value.values()))
        if isinstance(value, list):
            return set().union(*(keys(v) for v in value))
        return set()
    only = by_group.get(g4, {})
    out["录像导出 JSON：没有本机路径（path），只剩高光的局 file / id 是空的、高光在 clips 里"] = (
        r_all.status_code == 200 and "path" not in keys(all_payload)
        and json.dumps(str(base))[1:-1] not in all_text and str(base) not in all_text
        and by_group.get(g1, {}).get("file") == f"{g1}.mp4"
        and [cl.get("file") for cl in by_group.get(g1, {}).get("clips", [])] == [f"highlights/{c1.stem}.mp4"]
        and only.get("only_clips") is True and only.get("file") is None and only.get("id") is None
        and only.get("duration") is None and only.get("nodes") == []
        and [cl.get("file") for cl in only.get("clips", [])] == [f"highlights/{c4.stem}.mp4"]
        and [n["kind"] for n in only["clips"][0]["nodes"]] == ["kill"])
    remove(c4)

    # 从播放页回来还是同样的筛选：卡片链到播放页时带着全部筛选条件，播放页的"‹ 录像"、换片段、删除的表单都带着
    query = {"favorites": "1", "type": "clips", "pmin": "1", "pmax": "3", "kmin": "5"}
    keep = "favorites=1&type=clips&pmin=1&pmax=3&kmin=5"
    recorder.set_favorite(v1, True)
    list_raw = unquote(html.unescape(client.get("/recordings", query_string=query).get_data(as_text=True)))
    watch_raw = client.get("/recordings/watch", query_string={"v": g1, **query}).get_data(as_text=True)
    watch_text = unquote(html.unescape(watch_raw))
    r_gone = client.post("/recordings/delete", data={"token": token, "v": "2000-01/没有这一局", "pmin": "1", "kmin": "5"})
    out["录像筛选：从播放页回来带着全部筛选条件（列表→播放页、\"‹ 录像\"、换片段、删除都带着）"] = (
        f'href="/recordings/watch?v={g1}&{keep}"' in list_raw
        and f'class="btn-text rec-back" href="/recordings?{keep}"' in watch_text
        and f'href="/recordings/watch?v=highlights/{c1.stem}&{keep}"' in watch_text
        and '<input type="hidden" name="pmin" value="1"><input type="hidden" name="pmax" value="3">' in watch_raw
        and r_gone.headers.get("Location", "").endswith("/recordings?pmin=1&kmin=5"))
    recorder.set_favorite(v1, False)

    # 筛选后删除：确认框的表单里只有筛出来的那几局，删完回到同样的筛选（#103 的 next），不误删别的
    r_low = client.get("/recordings", query_string={"dmax": "1000"})
    purge_form = r_low.get_data(as_text=True).split('id="rec-purge-form"', 1)[-1].split("</form>", 1)[0]
    r_del = client.post("/recordings/delete-many", data={"token": token, "g": [g2], "next": "/recordings?dmax=1000"})
    out["录像筛选后删除：只删命中局并保留筛选条件跳转，其它录像不受影响"] = (
        f'name="g" value="{g2}"' in purge_form and f'value="{g1}"' not in purge_form and f'value="{g3}"' not in purge_form
        and r_del.status_code == 302 and r_del.headers.get("Location", "").endswith("/recordings?dmax=1000")
        and not v2.exists() and v1.exists() and c1.exists() and v3.exists())

    # 清理本次新增假文件和战绩（别的组按时间对战绩）
    for video in (v1, c1, v3):
        for extra in (video, video.with_suffix(".json"), video.with_suffix(".jpg")):
            extra.unlink(missing_ok=True)
    for match_id in (m1, m2):
        storage.delete_match(conn, match_id)
    return out


def filter_delete_protect_checks(client, token, conn):
    """"删除筛选结果…"（PR #120）跳过收藏和快速剪辑（和按日期清理一个规矩）：确认框的表单里只有会删的几局、写清几局收藏、
    几个快速剪辑不删；服务端照样再挡一遍（页面带了收藏那一局的 id 也不删）；删完回到同样的筛选。"""
    import highlights
    out = {}
    base = own_folder("evo-rec-purge-")
    times = [NOW - timedelta(days=210, hours=h) for h in range(4)]
    plain, fav, cutting, low = (make_recording(base, t, f"清筛{i}", 300) for i, t in enumerate(times))
    plain_clip = make_clip(plain, "击杀1", 1, 1, 10.0, 30.0, started=times[0])
    fav_clip = make_clip(fav, "击杀1", 1, 1, 10.0, 30.0, started=times[1])
    recorder.set_favorite(fav, True)
    cut = make_clip(cutting, "剪辑1", 1, 1, 0.0, 30.0, started=times[2])
    cut_meta = json.loads(cut.with_suffix(".json").read_text(encoding="utf-8"))
    cut_meta["highlight"]["kind"] = highlights.EDIT_KIND
    cut.with_suffix(".json").write_text(json.dumps(cut_meta, ensure_ascii=False), encoding="utf-8")
    ids = [storage.insert_match(conn, {"player_name": "Me", "ended_at": f"{t + timedelta(seconds=290):%Y-%m-%d %H:%M:%S}",
                                       "placement": 5, "kills": 3, "damage": damage, "mode": "ranked"})
           for t, damage in zip(times, (3100, 3200, 3300, 100))]
    matches_before = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]

    def gid(video):
        return f"{video.parent.name}/{video.stem}"
    try:
        raw = client.get("/recordings", query_string={"dmin": "3000"}).get_data(as_text=True)
        form = raw.split('id="rec-purge-form"', 1)[-1].split("</form>", 1)[0]
        out["删除筛选结果：确认框只带会删的几局（收藏的那局不带），写清几局收藏、几个快速剪辑不删"] = (
            sorted(card_groups(raw)) == sorted(gid(v) for v in (plain, fav, cutting))
            and f'name="g" value="{gid(plain)}"' in form and f'name="g" value="{gid(cutting)}"' in form
            and gid(fav) not in form and gid(low) not in form and 'name="protect" value="1"' in form
            and "删除筛选出的 2 局录像？" in form and "（包括 1 段高光）" in form
            and re.search(r"不能恢复。收藏的 1 局、快速剪辑 1 个（[^）]+）不删。</p>", form) is not None)
        r = client.post("/recordings/delete-many", data={"token": token, "protect": "1", "next": "/recordings?dmin=3000",
                                                         "g": [gid(plain), gid(fav), gid(cutting)]})
        shown = client.get(r.headers.get("Location", "/recordings")).get_data(as_text=True)
        out["删除筛选结果：收藏的整局连片段、快速剪辑都留着，别的删掉；战绩不动；回到同样的筛选"] = (
            r.status_code == 302 and r.headers.get("Location", "").endswith("/recordings?dmin=3000")
            and not plain.exists() and not plain_clip.exists() and not cutting.exists()
            and fav.exists() and fav_clip.exists() and fav.with_suffix(".favorite").exists() and cut.exists()
            and low.exists()
            and conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == matches_before)
        out["删除筛选结果：删完的提示写删了几局、收藏和快速剪辑不删"] = re.search(
            r"删掉了 2 局录像，腾出 [^。]+。收藏的 1 局、快速剪辑 1 个（[^）]+）不删。", shown) is not None
        r = client.post("/recordings/delete-many", data={"token": token, "protect": "1", "g": [gid(fav), gid(cutting)]})
        shown = client.get(r.headers.get("Location", "/recordings")).get_data(as_text=True)
        out["删除筛选结果：剩下的只有收藏和快速剪辑时一个也不删，说清楚"] = (
            fav.exists() and cut.exists() and "没有删掉录像。收藏的 1 局、快速剪辑 1 个（" in shown)
    finally:
        for match_id in ids:
            storage.delete_match(conn, match_id)
        drop_folder()
        shutil.rmtree(base, ignore_errors=True)
    return out


def count_text(raw, shown, total):
    """"筛出 N 个 / 共 M 个"。"""
    return f'筛出 <span class="num">{shown}</span> 个 / 共 <span class="num">{total}</span> 个' in raw


def card_groups(raw):
    """列表上现在有哪几张卡片（每张的 group）。"""
    return [html.unescape(g) for g in re.findall(r'<li data-group="([^"]+)">', raw)]


def own_folder(prefix):
    """这几组测试各用一个空的录像文件夹（改设置里的 recording_dir）：不受别的组留下的录像影响。返回那个文件夹，
    用完自己把设置改回去、把文件夹删掉。"""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    app_settings.set_value("recording_dir", str(path))
    return path


def drop_folder():
    app_settings.set_value("recording_dir", None)


def remove(*videos):
    for video in videos:
        for path in (video, video.with_suffix(".json"), video.with_suffix(".jpg")):
            path.unlink(missing_ok=True)


def filter_checks(client, token, base):
    """筛选（2026-12-08）：类型（只有高光片段 / 只有剪辑 / 整局没剪过的）、日期（从到、最近 7 天）、传奇、模式、地图，
    全在服务端做（网址参数），几个条件能叠加；选项从现有的录像里去重；写着"筛出 N 个 / 共 M 个"；有"清除筛选"。"""
    import highlights
    out = {}
    base = own_folder("evo-rec-filter-")
    # 四局：一局有自动剪的高光、一局只有自己剪的（快速剪辑）、一局整局没剪过、一局上次崩了拼回来的（没有 .json）
    kept_start = NOW - timedelta(days=2)
    clips_full = make_recording(base, kept_start, "排位_恶灵", 600, legend="恶灵")
    c1 = make_clip(clips_full, "击杀1", 1, 1, 60.0, 90.0, started=kept_start)
    edit_start = NOW - timedelta(days=20)
    edited = make_recording(base, edit_start, "匹配_恶灵", 300, legend="恶灵")
    e1 = make_clip(edited, "剪辑1", 1, 1, 0.0, 30.0, started=edit_start)
    meta = json.loads(e1.with_suffix(".json").read_text(encoding="utf-8"))
    meta["highlight"].update(kind=highlights.EDIT_KIND, pieces=[[0, 10], [50, 70]])
    e1.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    plain = make_recording(base, NOW - timedelta(hours=3), "排位_班加罗尔", 480, legend="班加罗尔")
    broken = make_recording(base, NOW - timedelta(days=40), "未完成", 120, sidecar=False)
    # 哪张卡片该出现在哪种筛选里，直接从磁盘上算（不抄服务端的结果）
    cards = {c["group"]: c for c in panel_recordings.groups(panel_recordings.entries())}
    want_clips = sorted(g for g, c in cards.items() if any(not x["clip"]["edit"] for x in c["clips"]))
    want_edits = sorted(g for g, c in cards.items() if c["edit_count"])
    want_full = sorted(g for g, c in cards.items() if not c["only_clips"] and not c["clips"])
    total = len(cards)
    try:
        raw = client.get("/recordings").get_data(as_text=True)
        out[f"筛选：页面上有类型（全部 / 有高光 / 有剪辑 / 没剪过的整局）、日期两个框、筛选和清除筛选"
            f"（{total} 张卡片）"] = (
            'id="rec-filters"' in raw and 'role="group" aria-label="录像类型"' in raw
            and "有高光" in raw and "有剪辑" in raw and "没剪过的整局" in raw
            and "只有高光片段" not in raw and "整局（没剪过的）" not in raw
            and '<input type="date" name="from"' in raw and '<input type="date" name="to"' in raw
            and 'aria-label="清除筛选，显示全部录像"' in raw and count_text(raw, total, total)
            and '<span class="rec-quick">最近</span>' in raw and "最近 7 天" not in raw)  # “最近”只写一遍

        raw = client.get("/recordings", query_string={"type": "clips"}).get_data(as_text=True)
        out[f"筛选：只有高光片段：只有那局有自动剪的高光的（{[g.split('/')[1][-9:] for g in card_groups(raw)]}）"] = (
            sorted(card_groups(raw)) == want_clips and len(want_clips) == 1 and count_text(raw, 1, total))
        raw = client.get("/recordings", query_string={"type": "edits"}).get_data(as_text=True)
        out["筛选：只有剪辑：只有那局有快速剪辑的"] = sorted(card_groups(raw)) == want_edits and len(want_edits) == 1
        raw = client.get("/recordings", query_string={"type": "full"}).get_data(as_text=True)
        out[f"筛选：整局（没剪过的）：只剩整局还在、也没剪过的两局（{[g.split('/')[1][-9:] for g in card_groups(raw)]}）"] = (
            sorted(card_groups(raw)) == want_full and len(want_full) == 2
            and f"{plain.parent.name}/{plain.stem}" in card_groups(raw) and f"{broken.parent.name}/{broken.stem}" in card_groups(raw))
        raw = client.get("/recordings", query_string={"type": "all"}).get_data(as_text=True)
        out["筛选：类型给个认不出的值就当全部，卡片一张不少"] = len(card_groups(raw)) == total
        raw = client.get("/recordings", query_string={"legend": "恶灵"}).get_data(as_text=True)
        raw_all = client.get("/recordings").get_data(as_text=True)
        legend_box = re.findall(r'<select name="legend">(.*?)</select>', raw_all, re.S)
        out[f"筛选：按传奇（恶灵两局），选项从现有的录像里去重（{re.findall(r'<option value=\"([^\"]+)\"', legend_box[0]) if legend_box else []}）"] = (
            len(card_groups(raw)) == 2 and bool(legend_box)
            and set(re.findall(r'<option value="([^"]+)"', legend_box[0])) == {"恶灵", "班加罗尔"})
        raw = client.get("/recordings", query_string={"type": "clips", "legend": "班加罗尔"}).get_data(as_text=True)
        out["筛选：两个条件叠加（只有高光片段 + 班加罗尔）一个都没有：写\"没有符合筛选条件的录像\"和清除筛选"] = (
            'class="empty-card rec-empty"' in raw and "没有符合筛选条件的录像" in raw and card_groups(raw) == [])
        raw = client.get("/recordings", query_string={"type": "full", "legend": "班加罗尔"}).get_data(as_text=True)
        out["筛选：两个条件叠加（整局没剪过 + 班加罗尔）只剩那一局，写筛出 1 个 / 共 4 个"] = (
            card_groups(raw) == [f"{plain.parent.name}/{plain.stem}"] and count_text(raw, 1, total))
        out["清除筛选：链回 /recordings，条件都不带"] = (
            'class="btn-text rec-clear" href="/recordings" id="rec-clear"' in raw)
        raw = client.get("/recordings").get_data(as_text=True)
        out["清除筛选以后卡片全回来"] = len(card_groups(raw)) == total
    finally:
        remove(clips_full, c1, edited, e1, plain, broken)
        drop_folder()
        shutil.rmtree(base, ignore_errors=True)
    return out


def filter_match_checks(client, token, base, conn):
    """筛选里的模式、地图、日期（2026-12-08）：模式、地图取自对上的战绩（matches.mode / map，显示的名字），
    选项从现有的录像里去重（不硬编码）；日期可以只填一头，也有"最近 7 天 / 30 天"；几个条件能叠加。"""
    out = {}
    base = own_folder("evo-rec-filtermatch-")
    times = {"新": NOW - timedelta(hours=2), "十": NOW - timedelta(days=10), "二十": NOW - timedelta(days=20),
             "四十": NOW - timedelta(days=40)}
    videos, ids, match_ids = [], {}, {}
    try:
        for name, when, legend, mode, place in (("新", times["新"], "班加罗尔", "pubs", "残月"),
                                               ("十", times["十"], "恶灵", "ranked", "奥林匹斯"),
                                               ("二十", times["二十"], "恶灵", "ranked", "残月"),
                                               ("四十", times["四十"], "班加罗尔", "wildcard", "残月")):
            video = make_recording(base, when, f"筛选_{legend}", 300, legend=legend)
            videos.append(video)
            match_ids[name] = storage.insert_match(conn, {
                "player_name": "Me", "ended_at": f"{when + timedelta(seconds=290):%Y-%m-%d %H:%M:%S}",
                "placement": 5, "mode": mode, "map": place, "legend": legend})
            ids[name] = f"{video.parent.name}/{video.stem}"

        raw = client.get("/recordings").get_data(as_text=True)
        selects = {name: re.findall(rf'<select name="{name}">(.*?)</select>', raw, re.S) for name in ("legend", "mode", "map")}
        want_modes = re.findall(r'<option value="([^"]+)"', selects["mode"][0]) if selects["mode"] else []
        filled = {name: re.findall(r"<option value=\"([^\"]+)\"", box[0]) for name, box in selects.items() if box}
        out[f"筛选项从现有的录像里去重：传奇 {filled.get('legend')}、模式 {want_modes}、地图 {filled.get('map')}"] = (
            filled.get("legend") is not None and set(filled["legend"]) == {"班加罗尔", "恶灵"}
            and want_modes == ["排位", "匹配", "外卡"]  # modes.py 里的顺序，没出现的不列
            and set(filled.get("map") or []) == {"残月", "奥林匹斯"})

        raw = client.get("/recordings", query_string={"legend": "恶灵"}).get_data(as_text=True)
        out["筛选：按传奇（恶灵）"] = sorted(card_groups(raw)) == sorted([ids["十"], ids["二十"]])
        raw = client.get("/recordings", query_string={"mode": "排位"}).get_data(as_text=True)
        out["筛选：按模式（排位，取自 matches.mode，显示的是名字）"] = sorted(card_groups(raw)) == sorted([ids["十"], ids["二十"]])
        raw = client.get("/recordings", query_string={"map": "奥林匹斯"}).get_data(as_text=True)
        out["筛选：按地图（奥林匹斯，取自 matches.map）"] = sorted(card_groups(raw)) == sorted([ids["十"]])
        raw = client.get("/recordings", query_string={"legend": "恶灵", "map": "奥林匹斯"}).get_data(as_text=True)
        out["筛选：几个条件叠加（恶灵 + 奥林匹斯）"] = sorted(card_groups(raw)) == sorted([ids["十"]])
        raw = client.get("/recordings", query_string={"legend": "恶灵", "map": "残月", "mode": "排位"}).get_data(as_text=True)
        out["筛选：三个条件叠加（恶灵 + 残月 + 排位）"] = card_groups(raw) == [ids["二十"]]

        day = times["十"].date().isoformat()
        raw = client.get("/recordings", query_string={"from": day, "to": day}).get_data(as_text=True)
        out[f"筛选：按日期（从 = 到 = {day}）"] = card_groups(raw) == [ids["十"]]
        raw = client.get("/recordings", query_string={"from": times["二十"].date().isoformat()}).get_data(as_text=True)
        out["筛选：只填开始日期（那天以后都算）"] = sorted(card_groups(raw)) == sorted([ids["十"], ids["二十"], ids["新"]])
        raw = client.get("/recordings", query_string={"to": times["二十"].date().isoformat()}).get_data(as_text=True)
        out["筛选：只填结束日期（那天以前都算）"] = sorted(card_groups(raw)) == sorted([ids["二十"], ids["四十"]])
        raw = client.get("/recordings", query_string={"days": "7"}).get_data(as_text=True)
        out[f"筛选：最近 7 天（{[g.split('/')[1][-6:] for g in card_groups(raw)]}）"] = card_groups(raw) == [ids["新"]]
        raw = client.get("/recordings", query_string={"days": "30"}).get_data(as_text=True)
        out["筛选：最近 30 天"] = sorted(card_groups(raw)) == sorted([ids["新"], ids["十"], ids["二十"]])
        raw = client.get("/recordings", query_string={"from": "2026-13-45", "to": "瞎写"}).get_data(as_text=True)
        out["筛选：日期认不出当没填，照样全部列出来"] = len(card_groups(raw)) == 4
        raw = client.get("/recordings", query_string={"days": "3"}).get_data(as_text=True)
        out["筛选：认不出的快捷天数当没填"] = len(card_groups(raw)) == 4
        # 条件是网址参数：刷新、分享链接都还在；换类型时别的条件都留着（链接里带着）
        raw = client.get("/recordings", query_string={"type": "clips", "legend": "恶灵", "from": day, "to": day}).get_data(as_text=True)
        out["筛选状态在网址上：日期框、传奇下拉都还选着；换类型的链接带着别的条件；最近 7 天只多一个 days"] = (
            f'<input type="date" name="from" value="{day}" aria-label="开始日期">' in raw
            and f'<input type="date" name="to" value="{day}" aria-label="结束日期">' in raw
            and '<option value="恶灵" selected>' in raw
            and f'from={day}' in raw.replace("&amp;", "&") and "type=clips" in raw
            and f"days=7" in raw and f"legend=%E6%81%B6%E7%81%B5" in raw)

        # 战绩页手动改过传奇（录像旁边记的是录的时候认出的，认错了）：录像按改后的显示、筛选；没手动改过的照旧以录像记的为准
        storage.update_match(conn, match_ids["新"], {"legend": "恶灵", "edited": "legend"})
        storage.update_match(conn, match_ids["四十"], {"legend": "恶灵"})
        fixed = card_groups(client.get("/recordings", query_string={"legend": "恶灵"}).get_data(as_text=True))
        old = card_groups(client.get("/recordings", query_string={"legend": "班加罗尔"}).get_data(as_text=True))
        out["战绩页手动改过传奇：录像按改后的传奇显示和筛选；没手动改过的照旧用录像记的"] = (
            ids["新"] in fixed and ids["新"] not in old and ids["四十"] in old and ids["四十"] not in fixed)
    finally:
        remove(*videos)
        drop_folder()
        shutil.rmtree(base, ignore_errors=True)
    return out


def filter_back_checks(client, token, base):
    """审 PR #103（2026-12-08）的两条：① 在"只看收藏"里点"筛选"不能跳回"全部"，列表头的"全部 / 只看收藏"要带着
    现在的筛选条件（docs/面板.md 写的"URL 上一起带着"）；② 在筛选过的列表里删除 / 星标 / 批量删除 / 右键删除，
    表单带着这一页的网址（next，只认 /recordings 开头），回来还是同样的筛选。"""
    out = {}
    base = own_folder("evo-rec-filterback-")
    when = NOW - timedelta(hours=4)
    a1 = make_recording(base, when, "返工_恶灵1", 120, legend="恶灵")
    a2 = make_recording(base, when + timedelta(minutes=1), "返工_恶灵2", 120, legend="恶灵")
    b1 = make_recording(base, when + timedelta(minutes=2), "返工_班1", 120, legend="班加罗尔")
    b2 = make_recording(base, when + timedelta(minutes=3), "返工_班2", 120, legend="班加罗尔")
    gid = lambda video: f"{video.parent.name}/{video.stem}"
    q = "/recordings?" + urlencode({"legend": "恶灵"})
    try:
        recorder.set_favorite(a1, True)
        raw = client.get("/recordings", query_string={"favorites": "1", "legend": "恶灵"}).get_data(as_text=True)
        seg = re.search(r'<div class="seg" role="group" aria-label="录像筛选">(.*?)</div>', raw, re.S)
        links = dict((name.strip(), html.unescape(href)) for href, name in
                     re.findall(r'<a href="([^"]+)"[^>]*>([^<]+)</a>', seg.group(1) if seg else "", re.S))
        out["只看收藏里点筛选还是只看收藏（筛选表单带着 favorites=1）；全部 / 只看收藏都带着现在的筛选条件"] = (
            '<input type="hidden" name="favorites" value="1">' in raw
            and links.get("只看收藏", "").find("favorites=1") >= 0
            and links.get("全部", "").find("favorites") < 0
            and "legend=%E6%81%B6%E7%81%B5" in links.get("全部", "")
            and "legend=%E6%81%B6%E7%81%B5" in links.get("只看收藏", ""))

        raw = client.get(q).get_data(as_text=True)
        nexts = [unquote(html.unescape(v)) for v in re.findall(r'<input type="hidden" name="next" value="([^"]*)"', raw)]
        out[f"会回到列表的表单都带着这一页的网址（星标、批量删除、右键删除、按日期清理、打开文件夹，共 {len(nexts)} 个）"] = (
            len(nexts) >= 5 and all(value == unquote(q) for value in nexts) and count_text(raw, 2, 4))

        # 带着筛选条件删一局（右键菜单走 delete-many）：回来还是这个筛选
        r = client.post("/recordings/delete-many", data={"token": token, "g": gid(a1), "next": q})
        raw = client.get(r.headers["Location"]).get_data(as_text=True)
        out[f"带着筛选条件删一局，回来还在同样的筛选里（Location={r.headers.get('Location')}，"
            f"卡片={card_groups(raw)}，共 {len(card_groups(raw))}）"] = (
            r.status_code == 302 and unquote(r.headers["Location"]) == unquote(q) and not a1.exists()
            and card_groups(raw) == [gid(a2)] and '<option value="恶灵" selected>' in raw and count_text(raw, 1, 3))

        # 批量删除（右键删除走同一个接口）：删完还是这个筛选，不是"全部"
        r = client.post("/recordings/delete-many", data={"token": token, "g": gid(a2), "next": q})
        raw = client.get(r.headers["Location"]).get_data(as_text=True)
        out[f"删完最后一局，筛选条件还留在下拉框里（筛出 0 个，传奇还选着；"
            f"Location={r.headers.get('Location')}，卡片={card_groups(raw)}）"] = (
            r.status_code == 302 and unquote(r.headers["Location"]) == unquote(q) and not a2.exists()
            and "没有符合筛选条件的录像" in raw and '<option value="恶灵" selected>' in raw)

        # 星标：回来还是这个筛选
        r = client.post("/recordings/favorite", data={"token": token, "g": gid(b2), "favorite": "1", "next": q})
        out["带着筛选条件星标，回来还在同样的筛选里"] = (
            r.status_code == 302 and unquote(r.headers["Location"]) == unquote(q) and recorder.is_favorite(b2))

        # next 只认 /recordings 开头：带了别的网址就回普通列表
        r = client.post("/recordings/delete-many", data={"token": token, "g": gid(b1), "next": "https://example.com/"})
        out["next 只认 /recordings 开头：带别的网址就回普通列表，不跟着走"] = (
            r.status_code == 302 and r.headers["Location"] == "/recordings" and not b1.exists())
    finally:
        remove(a1, a2, b1, b2)
        drop_folder()
        shutil.rmtree(base, ignore_errors=True)
    return out


def right_click_checks(client, token, base):
    """右键删除（2026-12-08）：卡片上右键弹出一个自己写的小菜单（.rec-menu，绝对定位的 div，不用第三方库），
    菜单项"删除这个录像"；二次确认（文件名、多大、不能恢复）以后照原来的删除接口（delete-many，一局全删）提交；
    删完记一个记号，刷新列表停在原来的滚动位置。"""
    out = {}
    base = own_folder("evo-rec-rightclick-")
    started = NOW - timedelta(hours=5)
    full = make_recording(base, started, "右键_班加罗尔", 300)
    clip = make_clip(full, "击杀1", 1, 1, 40.0, 70.0, started=started)
    gid = f"{full.parent.name}/{full.stem}"
    try:
        raw = client.get("/recordings").get_data(as_text=True)
        cards = re.findall(r'<article class="rec-card"[^>]*>', raw)
        menu = re.search(r'<div class="rec-menu" id="rec-menu"[^>]*>.*?</div>', raw, re.S)
        out[f"右键菜单：页面上有一层 .rec-menu（role=menu，绝对定位的 div，不用第三方库）；卡片带着这一局的 id、文件名、"
            f"多大、几段高光/剪辑（{cards[0][:150] if cards else ''}）"] = (
            bool(menu) and 'role="menu"' in menu[0] and "hidden" in menu[0].split(">")[0]
            and f'data-group="{html.escape(gid)}"' in raw and f'data-file="{full.name}"' in raw
            and f'data-size="{panel_recordings.size_text(clip.stat().st_size + full.stat().st_size)}"' in raw
            and 'data-bytes="' in raw and 'data-clips="1"' in raw and 'data-edits="0"' in raw)
        out["右键菜单：\"删除这个录像\"是按钮（role=menuitem，带 aria-label）；Esc、点别处、滚动、改窗口大小都关掉"] = (
            bool(menu) and 'role="menuitem"' in menu[0] and 'aria-label="删除这个录像"' in menu[0]
            and 'e.key === "Escape"' in raw and 'addEventListener("contextmenu"' in raw
            and '"scroll"' in raw and '"resize"' in raw)
        out["右键菜单：\"打开文件所在位置\"走 recordings.show，带着这张卡片的视频 id；卡片右上角\"…\"打开同一个菜单"] = (
            bool(menu) and 'data-act="show"' in menu[0] and "打开文件所在位置" in menu[0]
            and f'data-video="{html.escape(gid)}"' in raw
            and re.search(r'<form method="post" action="/recordings/show" id="rec-show-file" hidden>', raw) is not None
            and 'class="rec-more" hidden aria-haspopup="menu"' in raw and 'aria-controls="rec-menu"' in raw)
        out["右键删除要二次确认：弹窗里写文件名、多大、不能恢复；确认以后提交到原来的删除接口（一局全删）"] = (
            'id="rec-del-dialog"' in raw and 'id="rec-del-form"' in raw
            and 'action="/recordings/delete-many"' in raw
            and "会从电脑上删掉，不能恢复" in raw and 'name="g"' in raw)
        out["删完刷新列表停在原来的滚动位置：提交前记下这一页的网址，回来还是这一页才用记下的位置"] = (
            'sessionStorage.setItem("evo-rec-keep", location.pathname + location.search)' in raw
            and 'sessionStorage.getItem("evo-rec-keep") === location.pathname + location.search' in raw
            and "if (keep) { scroller.scrollTop = top; return; }" in raw)
        client.post("/recordings/delete-many", data={"g": gid})
        out["右键删除：没有口令不让删"] = full.exists() and clip.exists()
        r = client.post("/recordings/delete-many", data={"g": gid, "token": token})
        raw = client.get(r.headers["Location"]).get_data(as_text=True)
        gone = [v.with_suffix(s) for v in (full, clip) for s in (".mp4", ".json", ".jpg")]
        out["右键删除：一局全删（整局和它的高光片段，MP4、.json、.jpg），回到列表写着删掉了"] = (
            r.status_code == 302 and not any(p.exists() for p in gone) and "删掉了 1 局录像" in raw)
    finally:
        remove(full, clip)
        drop_folder()
        shutil.rmtree(base, ignore_errors=True)
    return out


def range_delete_checks(client, token, base, conn):
    """按日期清理（反馈版 #87、#209、#224、#228）：入口在"批量删除"旁边（不看上面的筛选）；选一个日期区间，先列出会删掉
    哪几局、共多大（dry=1，回 JSON，不删），并把那几局的 id 回给页面，确认时只删这几个 id——预览以后刚录完的一局不会被删；
    收藏的（整局旁边的 .favorite 文件，PR #84）和快速剪辑不删，跳过的在话里写清有几个、多大、大小不算它们；
    日期不对、没先看一遍的不删；只删录像文件 + sidecar + 缩略图，数据库里的战绩不动；"按日期清理…"没有脚本时藏着。"""
    import highlights
    out = {}
    base = own_folder("evo-rec-range-")
    times = [NOW - timedelta(days=1), NOW - timedelta(days=2), NOW - timedelta(days=30)]
    videos = [make_recording(base, t, f"清理{i}", 300) for i, t in enumerate(times)]
    # 真的 .favorite 文件（#84 收藏的就是整局旁边的这个文件，load() 里没有 favorite 这一项）
    recorder.set_favorite(videos[0], True)
    assert videos[0].with_suffix(".favorite").exists()
    # 这一局里的快速剪辑：和超过上限的自动清理一样不删（recorder.kept 看 .json 里的 kind）
    cut = make_clip(videos[1], "剪辑1", 1, 1, 0.0, 30.0, started=times[1])
    cut_meta = json.loads(cut.with_suffix(".json").read_text(encoding="utf-8"))
    cut_meta["highlight"]["kind"] = highlights.EDIT_KIND
    cut.with_suffix(".json").write_text(json.dumps(cut_meta, ensure_ascii=False), encoding="utf-8")
    matches_before = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    start, end = times[2].date().isoformat(), times[0].date().isoformat()

    def gid(video):
        return f"{video.parent.name}/{video.stem}"

    want = sorted([gid(videos[1]), gid(videos[2])])  # 收藏的、只有快速剪辑的都不在这份里
    try:
        raw = client.get("/recordings").get_data(as_text=True)
        out["按日期清理：入口在\"批量删除\"旁边（在筛选栏前面、没有脚本时藏着）；弹窗里两个日期框、放 id 的地方、先看不删"] = (
            'id="rec-range-btn"' in raw and "按日期清理…" in raw
            and re.search(r'id="rec-select-btn"[^>]*>批量删除</button>\s*<button type="button" class="btn rec-range-btn" '
                          r'id="rec-range-btn"[^>]*hidden>', raw) is not None
            and raw.find('id="rec-range-btn"') < raw.find('class="rec-filters-bar"')
            and 'id="rec-range-dialog"' in raw and 'id="rec-range-form"' in raw and 'id="rec-range-ids"' in raw
            and 'action="/recordings/delete-range"' in raw and 'id="rec-range-go"' in raw
            and raw.count('type="date" name="from"') >= 2)
        out["按日期清理：弹窗里的说明小字去掉了（收藏/战绩那句不在页面上）"] = (
            'class="rec-range-note"' not in raw and "收藏的录像不会被删掉" not in raw and "战绩不受影响" not in raw)
        r = client.post("/recordings/delete-range", data={"from": start, "to": end, "dry": "1", "token": token},
                        headers={"X-Evo-Fetch": "1"})
        data = r.get_json() or {}
        size = videos[1].stat().st_size + videos[2].stat().st_size  # 收藏的那局、快速剪辑那份都不算
        ids = data.get("ids") or []
        out[f"按日期清理：先列出会删掉哪几局、共多大（{data.get('text')}；dry 只是看，文件都还在）"] = (
            r.status_code == 200 and data.get("ok") is True and data.get("count") == 2 and data.get("size") == size
            and sorted(ids) == want
            and "收藏的 1 局" in (data.get("text") or "") and "快速剪辑 1 个" in (data.get("text") or "")
            and all(v.exists() for v in videos) and cut.exists())
        client.post("/recordings/delete-range", data={"from": start, "to": end})
        out["按日期清理：没有口令不让删"] = all(v.exists() for v in videos)
        r = client.post("/recordings/delete-range", data={"from": "明天", "to": end, "token": token},
                        headers={"X-Evo-Fetch": "1"})
        out["按日期清理：日期认不出就不删，回答原因"] = (
            r.status_code == 200 and (r.get_json() or {}).get("ok") is False and all(v.exists() for v in videos))
        r = client.post("/recordings/delete-range", data={"from": end, "to": start, "token": token},
                        headers={"X-Evo-Fetch": "1"})
        out["按日期清理：开始晚于结束也不删"] = (r.get_json() or {}).get("ok") is False and all(v.exists() for v in videos)

        r = client.post("/recordings/delete-range", data={"from": start, "to": end, "token": token},
                        follow_redirects=True)
        out["按日期清理：没先\"查看会删掉什么\"（表单里没有 id）就不删，说清楚"] = (
            "先点“查看会删掉什么”" in r.get_data(as_text=True)
            and all(v.exists() for v in videos) and cut.exists())

        # 预览以后又录完一局（落在这一段里）：确认时只删预览列出的那几局，新的那局留着。
        # 日期要落在“昨天”以内：以前写 times[0] + 30 分钟，23:30 以后跑就落到今天、不在清理范围里（2026-12-08 审 PR #103）
        late = make_recording(base, times[0] - timedelta(minutes=30), "刚录完", 300)
        r = client.post("/recordings/delete-range", data={"from": start, "to": end, "token": token, "id": ids})
        raw = client.get(r.headers["Location"]).get_data(as_text=True)
        out["按日期清理：只删预览列出的两局；收藏的那局（真的 .favorite 文件）、快速剪辑、预览以后刚录完的一局都留着"] = (
            r.status_code == 302 and videos[0].exists() and videos[0].with_suffix(".favorite").exists()
            and not videos[1].exists() and cut.exists() and not videos[2].exists() and late.exists()
            and not videos[1].with_suffix(".json").exists() and not videos[1].with_suffix(".jpg").exists()
            and conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == matches_before
            and "删掉了 2 局录像" in raw and "快速剪辑 1 个" in raw)  # 收藏的那局不在 id 里，压根没碰
        r = client.post("/recordings/delete-range", data={"from": start, "to": end, "dry": "1", "token": token},
                        headers={"X-Evo-Fetch": "1"})
        data = r.get_json() or {}
        out[f"按日期清理：收藏的那局和快速剪辑再清一遍也不在\"会删掉\"里（只剩刚录完那一局：{data.get('text')}）"] = (
            sorted(data.get("ids") or []) == [gid(late)] and data.get("count") == 1
            and videos[0].exists() and cut.exists())

        # 页面给的 id 不能乱删：不在这次选的日期里、不在录像文件夹里的都不删
        far = make_recording(base, NOW - timedelta(days=90), "段外", 300)
        r = client.post("/recordings/delete-range",
                        data={"from": start, "to": end, "token": token, "id": [gid(far), "../secret"]},
                        headers={"X-Evo-Fetch": "1"})
        data = r.get_json() or {}
        out[f"按日期清理：id 不在这次选的日期里、或者不在录像文件夹里，一律不删、说出来（{data.get('text')}）"] = (
            r.status_code == 200 and data.get("count") == 0 and far.exists() and late.exists()
            and "2 局已经不在这段时间里" in (data.get("text") or ""))
    finally:
        remove(*videos, cut, late, far)
        drop_folder()
        shutil.rmtree(base, ignore_errors=True)
    return out



def main():
    print("录像页（列表、播放、删除、批量删除、筛选、右键删除、按日期清理、战绩页的看录像按钮；设置页的\"录像\"一栏）")
    real_border = recorder.window_capture_has_border
    try:
        recorder.window_capture_has_border = lambda build=None: False  # 下面照 Windows 11 写；在 Windows 10 上跑也一样
        return checks()
    finally:
        recorder.window_capture_has_border = real_border  # 全部测试在同一个临时数据文件夹里跑：留下录像、开着录像，后面几组的导航会多出"录像"
        app_settings.set_value("recording_dir", None)
        shutil.rmtree(panel_recordings.folder(), ignore_errors=True)
        for key in ("recording_enabled", panel_recordings.CHECK_KEY, "recording_size", "recording_fps",
                    "recording_quality", "recording_kbps", "recording_codec", "recording_limit_gb", "recording_audio_source", "recording_mic",
                    "recording_mic_volume", "recording_mode", "recording_highlights", "recording_keep_rules",
                    "recording_audio_device", "recording_mic_device"):
            app_settings.set_value(key, None)
        panel_recordings.PLAYBACK_DEVICES = panel_recordings.MICROPHONES = None


def section(raw):
    """设置页里"录像"那一栏的 HTML。"""
    found = re.findall(r'<section class="card settings-card" aria-labelledby="h-video">.*?</section>', raw, re.S)
    return found[0] if found else ""


def note(client, path, data, token):
    """提交设置，跟着跳回设置页，返回（"录像"那一栏，那一项下面写的结果）。"""
    r = client.post(path, data={**data, "token": token})
    if r.status_code != 302 or not r.headers["Location"].endswith("/settings#h-video"):
        return "", f"没跳回设置页（{r.status_code}）"
    box = section(client.get("/settings").get_data(as_text=True))
    found = re.findall(r'<div class="setting-desc rec-note-line[^"]*"\s*role="(\w+)" id="rec-note-\w+">([^<]*)</div>', box)
    return box, (f"{found[0][0]}:{found[0][1]}" if found else "")


class FakeMicCheck(threading.Thread):
    """假的内置 OBS 测试麦克风（obs_engine.MicCheck 的样子）：先 starting 0.15 秒（OBS 在启动），再 recording（音量 0.5），
    录完写一个小文件当录好的 MP4；error_next 不为空就在启动时出错。devices 记下每次录的是哪个麦克风（反馈版 #19）。"""
    error_next = None
    devices = []

    def __init__(self, obs_dir, folder, seconds, device=""):
        super().__init__(daemon=True)
        self.folder, self.seconds = Path(folder), seconds
        FakeMicCheck.devices.append(device)
        self.state, self.error, self.path, self.until = "starting", None, None, None

    def status(self):
        if self.state == "recording":
            return {"state": "recording", "left": max(0.0, round(self.until - time.monotonic(), 1)), "level": 0.5}
        if self.state == "error":
            return {"state": "error", "error": self.error}
        return {"state": self.state}

    def run(self):
        time.sleep(0.15)
        if FakeMicCheck.error_next:
            self.error, self.state = FakeMicCheck.error_next, "error"
            return
        self.until = time.monotonic() + self.seconds
        self.state = "recording"
        time.sleep(self.seconds)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "2026-11-30 21-00-00.mp4"
        self.path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 100)
        self.state = "done"


def mic_test_checks(client, token):
    """设置页的"测试麦克风"（2026-11-30 改成用内置 OBS 录；假的 MicCheck，测试只录 0.3 秒）。"""
    out = {}
    real = panel_recordings.MIC_CHECK, panel_recordings.MIC_TEST_SECONDS
    panel_recordings.MIC_CHECK, panel_recordings.MIC_TEST_SECONDS = FakeMicCheck, 0.3
    try:
        started = client.post("/settings/recording/mic-test", data={"token": token}).get_json()
        preparing = client.get("/settings/recording/mic-test").get_json()
        again = client.post("/settings/recording/mic-test", data={"token": token}).get_json()
        time.sleep(0.25)
        during = client.get("/settings/recording/mic-test").get_json()
        time.sleep(0.5)
        after = client.get("/settings/recording/mic-test").get_json()
        audio = client.get("/settings/recording/mic-test-audio")
        out[f"测试麦克风：开始（{started}）、内置 OBS 启动时是'正在准备'（{preparing}）、录的时候有音量和剩几秒（{during}）、"
            f"正在录时再点不行（{again}）"] = (
            started.get("ok") is True and preparing.get("state") == "starting" and during.get("state") == "recording"
            and during.get("level") == 0.5 and 0 <= during.get("left", -1) <= 0.3 and again.get("ok") is False
            and "正在录" in again.get("error", ""))
        out[f"测试麦克风：录完是 done（{after}），取得回那段录音（内置 OBS 录的 MP4，{audio.status_code}，{audio.mimetype}）"] = (
            after.get("state") == "done" and audio.status_code == 200 and audio.mimetype == "audio/mp4"
            and audio.data[4:8] == b"ftyp")
        # 上一段还被占着（像页面正在放、这个回答还没关）时再测一次：每次一个新文件夹，照样能测
        second = client.post("/settings/recording/mic-test", data={"token": token}).get_json()
        time.sleep(0.8)
        second_done = client.get("/settings/recording/mic-test").get_json()
        audio.close()
        out[f"上一段录音还被占着时再测一次也行（{second}，{second_done}）"] = (
            second.get("ok") is True and second_done.get("state") == "done")
        FakeMicCheck.error_next = "内置 OBS 打不开（拒绝访问。）"
        broken = client.post("/settings/recording/mic-test", data={"token": token}).get_json()
        time.sleep(0.3)
        broken_now = client.get("/settings/recording/mic-test").get_json()
        none_now = client.get("/settings/recording/mic-test-audio").status_code
        out[f"测试不了：开始以后状态里说原因（{broken_now}），也取不到录音（{none_now}）"] = (
            broken.get("ok") is True and broken_now.get("state") == "error" and "打不开" in broken_now.get("error", "")
            and none_now == 404)
        real_dir = panel_recordings._obs_dir
        panel_recordings._obs_dir = lambda: None
        try:
            no_obs = client.post("/settings/recording/mic-test", data={"token": token}).get_json()
        finally:
            panel_recordings._obs_dir = real_dir
        out[f"没有内置 OBS：开始不了，说原因（{no_obs}）"] = no_obs.get("ok") is False and "内置的 OBS" in no_obs.get("error", "")
        nobody = client.post("/settings/recording/mic-test").status_code
        out["没有口令不让开始测试"] = nobody != 200
        box = section(client.get("/settings").get_data(as_text=True))
        mic_form = (re.findall(r'<form[^>]*id="rec-mic-form".*?</form>', box, re.S) or [""])[0]
        css = panel_css()
        out["麦克风电平条默认隐藏且仅在录音或回放时显示"] = (
            re.search(r'<div[^>]*class="rec-meter"[^>]*\bhidden\b', mic_form) is not None
            and 'id="rec-mic-volume"' in mic_form and 'id="rec-mic-volume-value"' in mic_form
            and 'id="rec-mic-test"' in mic_form and 'id="rec-mic-replay"' in mic_form
            and re.search(r"\.rec-meter\[hidden\]\s*\{\s*display:\s*none", css) is not None
            and "setMeterVisible(true)" in box and "setMeterVisible(false)" in box)
    finally:
        FakeMicCheck.error_next = None
        panel_recordings.MIC_CHECK, panel_recordings.MIC_TEST_SECONDS = real
    return out


def trial_recording_checks(client, token):
    """试录走真实的面板路由和后台流程，只换掉 OBS 和系统采样。"""
    import game_detect

    out, chosen, cancelled = {}, [], []
    release = threading.Event()
    settings = {**app_settings.load(), "recording_enabled": False, "recording_strategy": "evo",
                "recording_source": "desktop", "recording_fps": 60}
    watch = mock.Mock()
    watch.text.return_value = "电脑：可用内存 8.0 GB；内置 OBS：CPU 3% 个核"

    class FakeRecording:
        lost = False

        def __init__(self, ffmpeg, options, folder, log, rules, settings=None, **kwargs):
            self.options, self.folder, self.settings = options, Path(folder), settings

        def start(self, pid):
            chosen.append((pid, self.options, self.settings, self.folder))
            if not release.wait(3):
                raise RuntimeError("测试未放行")
            if self.settings and self.settings.get("recording_obs", {}).get("port") == 4444:
                raise recorder.RecordingUnavailable("OBS 已经在录了")

        def poll(self):
            pass

        def finish(self):
            video = self.folder / "test.mp4"
            video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\0" * 100)
            recorder.write_sidecar(video, {"duration": 10.0, "size": [1280, 720], "encoder": "h264_texture_amf"})
            return video

        def abort(self):
            cancelled.append(self.folder)

    url = "/settings/recording/test"
    video_url = "/settings/recording/test-video"

    stop_url = url + "/stop"
    delete_url = url + "/delete"
    open_url = url + "/open-folder"

    def wait_state(*expected):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = client.get(url).get_json()
            if state and state["state"] in expected:
                return state
            time.sleep(0.02)
        return {}

    with (tempfile.TemporaryDirectory() as tmp,
          mock.patch.object(panel_recordings, "RECORD_TEST_DIR", Path(tmp), create=True),
          mock.patch.object(panel_recordings, "recording_test", panel_recordings.RecordingTest()),
          mock.patch.object(app_settings, "load", side_effect=lambda: settings.copy()),
          mock.patch.object(game_detect, "processes", return_value=[(123, "r5apex.exe")]),
          mock.patch.object(recorder, "find_ffmpeg",
                            mock.create_autospec(panel_recordings._REAL_FIND_FFMPEG, return_value="ffmpeg.exe")),
          mock.patch.object(obs_engine, "EmbeddedRecording", FakeRecording),
          mock.patch.object(obs_engine.obs_control, "ObsRecording", FakeRecording),
          mock.patch.object(obs_engine.system_load, "Watch", return_value=watch),
          mock.patch.object(panel_recordings.log, "info") as log):
        box = section(client.get("/settings").get_data(as_text=True))
        css = panel_css()
        test_form = (re.findall(r'<form[^>]*id="rec-test-form".*?</form>', box, re.S) or [""])[0]
        first = client.post(url, data={"token": token})
        out["试录路由已接入设置页"] = first.status_code == 200 and 'id="rec-test-button"' in box
        out["试录模块按状态切换单行按钮且说明明确仅临时预览"] = (
            f'data-delete="{delete_url}"' in test_form and f'data-open-folder="{open_url}"' in test_form
            and "临时预览" in test_form and "不会加入录像库" in test_form
            and re.search(r'id="rec-test-save"[^>]*hidden', test_form) is not None
            and re.search(r'id="rec-test-discard"[^>]*hidden', test_form) is not None
            and re.search(r'id="rec-test-busy"[^>]*disabled[^>]*hidden', test_form) is not None
            and re.search(r'id="rec-test-open"[^>]*hidden', test_form) is not None
            and re.search(r'id="rec-test-delete"[^>]*hidden', test_form) is not None
            and re.search(r"#rec-test-form\s+\.btn\[hidden\]\s*\{\s*display:\s*none", css) is not None
            and all(label in box for label in ("取消试录", "停止试录", "重新试录", "打开所在目录", "删除试录"))
            and "video.removeAttribute(\"src\")" in box and "videoLoaded = false" in box)
        if first.status_code != 200:
            return out
        try:
            preparing = client.get(url).get_json()
            duplicate = client.post(url, data={"token": token}).get_json()
            forbidden = client.post(url).status_code
            before = client.get(video_url).status_code
        finally:
            release.set()
        recording = wait_state("recording")
        time.sleep(0.15)
        still_recording = client.get(url).get_json()
        delete_busy = client.post(delete_url, data={"token": token}).get_json() or {}
        open_busy = client.post(open_url, data={"token": token}).get_json() or {}
        unauthorized_stop = client.post(stop_url, data={"keep": "1"}).status_code
        stopped = client.post(stop_url, data={"token": token, "keep": "1"}).get_json() or {}
        first_done = wait_state("done", "error")
        out["试录等待手动停止，提供已录时间，停止接口校验口令"] = (
            recording.get("state") == still_recording.get("state") == "recording"
            and still_recording.get("elapsed", -1) > 0 and unauthorized_stop == 403 and stopped.get("ok") is True
            and delete_busy.get("ok") is False and open_busy.get("ok") is False)
        with client.get(video_url, headers={"Range": "bytes=4-7"}) as clip:
            out["试录关着自动录像也可开始；重复点不会重录；临时视频支持回放和拖动"] = (
                first.get_json()["ok"] and preparing["state"] == "starting" and not duplicate["ok"]
                and forbidden == 403 and before == 404 and first_done.get("state") == "done"
                and clip.status_code == 206 and clip.data == b"ftyp" and clip.mimetype == "video/mp4")
        lock_held_during_send = []
        real_send = panel_recordings.send_file

        def spy_send(*args, **kwargs):
            lock_held_during_send.append(panel_recordings.recording_test.lock.locked())
            return real_send(*args, **kwargs)

        with mock.patch.object(panel_recordings, "send_file", side_effect=spy_send):
            with client.get(video_url, headers={"Range": "bytes=4-7"}) as clip2:
                send_status = clip2.status_code
        with mock.patch.object(panel_recordings, "send_file", side_effect=PermissionError("busy")):
            denied_status = client.get(video_url).status_code
        saved_path = panel_recordings.recording_test.check.path
        panel_recordings.recording_test.check.path = None
        try:
            missing_path_status = client.get(video_url).status_code
        finally:
            panel_recordings.recording_test.check.path = saved_path
        out[f"试录回放锁外发文件，空路径和文件占用均返回 404（{(lock_held_during_send, send_status, denied_status, missing_path_status)}）"] = (
            lock_held_during_send == [False] and send_status == 206
            and denied_status == 404 and missing_path_status == 404)

        shell, ole = mock.Mock(), mock.Mock()
        libraries = {"shell32": shell, "ole32": ole}
        with (mock.patch("ctypes.OleDLL", side_effect=libraries.__getitem__),
              mock.patch("os.startfile") as open_dir):
            open_no_token = client.post(open_url).status_code
            open_ok = client.post(open_url, data={"token": token}).get_json() or {}
            parsed = shell.SHParseDisplayName.call_args
            selected = shell.SHOpenFolderAndSelectItems.call_args
            shell.SHOpenFolderAndSelectItems.side_effect = OSError("无法选中")
            open_fallback = client.post(open_url, data={"token": token}).get_json() or {}
            open_dir_called = open_dir.call_args == mock.call(saved_path.parent.resolve())
        del_no_token = client.post(delete_url).status_code
        del_ok = client.post(delete_url, data={"token": token}).get_json() or {}
        after_del = client.get(url).get_json()
        after_del_video = client.get(video_url).status_code
        del_idle = client.post(delete_url, data={"token": token}).get_json() or {}
        open_idle = client.post(open_url, data={"token": token}).get_json() or {}
        out["试录完成后可打开所在目录和删除试录，删除后清理临时目录并回到空闲"] = (
            open_no_token == 403 and open_ok.get("ok") is True
            and parsed is not None and selected is not None and parsed.args[0].value == str(saved_path.resolve())
            and open_fallback.get("ok") is True and open_dir_called
            and del_no_token == 403 and del_ok.get("ok") is True and not chosen[0][3].exists()
            and after_del == {"state": "idle"} and after_del_video == 404
            and del_idle.get("ok") is False and open_idle.get("ok") is False)
        own_obs = {"port": 4456, "password": "fake-test-password"}
        settings.update(recording_strategy="obs", recording_obs=own_obs, recording_fps=30)
        second = client.post(url, data={"token": token}).get_json()
        wait_state("recording")
        discarded = client.post(stop_url, data={"token": token, "keep": "0"}).get_json() or {}
        second_done = wait_state("discarded", "error")
        out["停止并删后不提供回放，临时目录已经清理"] = (
            discarded.get("ok") is True and second_done.get("state") == "discarded"
            and client.get(video_url).status_code == 404 and cancelled == [chosen[-1][3]]
            and not chosen[-1][3].exists())
        out["每次试录用最新的录制策略、设置和独立目录"] = (
            second["ok"] and second_done.get("state") == "discarded" and len(chosen) == 2
            and chosen[0][0] == 123 and chosen[0][1].fps == 60 and chosen[0][1].source == "desktop"
            and chosen[0][2] is None and chosen[1][2]["recording_obs"] == own_obs
            and chosen[1][1].fps == 30 and chosen[0][3] != chosen[1][3])
        settings["recording_obs"] = {**own_obs, "port": 4444}
        client.post(url, data={"token": token})
        failed = wait_state("error")
        lines = [str(call.args) for call in log.call_args_list if "试录结果：" in str(call.args)]
        out["试录复用系统采样，写入成功和失败摘要；自己的 OBS 在录时只报原因"] = (
            watch.start.call_count == watch.text.call_count == watch.close.call_count == 2
            and len(lines) == 3 and "已丢弃" in lines[1] and all("fake-test-password" not in line for line in lines)
            and "可用内存" in lines[0] and "1280×720" in lines[0]
            and failed.get("state") == "error" and "OBS 已经在录" in failed.get("error", "")
            and client.get(video_url).status_code == 404 and len(cancelled) == 1)

        settings["recording_obs"] = own_obs
        restarted = client.post(url, data={"token": token}).get_json()
        active = wait_state("recording")
        panel_recordings.recording_test.close()
        closed = client.get(url).get_json()
        out["退出 Evo 时停止活动的试录并清理临时视频"] = (
            restarted["ok"] and active.get("state") == "recording" and closed.get("state") == "discarded"
            and cancelled[-1] == chosen[-1][3] and not chosen[-1][3].exists())

        stuck_started = threading.Event()
        release.clear()

        class StuckRecording(FakeRecording):
            def start(self, pid):
                stuck_started.set()
                release.wait(2.5)
                raise recorder.RecordingUnavailable("退出前未就绪")

        hung_test = panel_recordings.RecordingTest()
        with (mock.patch.object(panel_recordings, "recording_test", hung_test),
              mock.patch.object(panel_recordings, "RECORD_TEST_CLOSE_TIMEOUT", 0.15, create=True),
              mock.patch.object(obs_engine, "EmbeddedRecording", StuckRecording),
              mock.patch.object(obs_engine.obs_control, "ObsRecording", StuckRecording)):
            started_hung = client.post(url, data={"token": token}).get_json()
            entered = stuck_started.wait(2)
            t0 = time.monotonic()
            hung_test.close()
            first_close = time.monotonic() - t0
            t1 = time.monotonic()
            hung_test.close()
            second_close = time.monotonic() - t1
            stuck_thread = hung_test.check
            still_alive = stuck_thread is not None and stuck_thread.is_alive()
            release.set()
            if stuck_thread is not None:
                stuck_thread.join(3)
            hung_test.clean()
        out[f"退出时试录卡住按超时返回且重复关闭不二次阻塞（{(started_hung, entered, round(first_close, 2), round(second_close, 2), still_alive)}）"] = (
            bool(started_hung and started_hung.get("ok")) and entered
            and first_close < 0.8 and second_close < 0.15 and still_alive)

        release.clear()
        starting_test = panel_recordings.RecordingTest()
        with mock.patch.object(panel_recordings, "recording_test", starting_test):
            start_ok = client.post(url, data={"token": token}).get_json() or {}
            starting_state = client.get(url).get_json()
            del_starting = client.post(delete_url, data={"token": token}).get_json() or {}
            open_starting = client.post(open_url, data={"token": token}).get_json() or {}
            abort_starting = client.post(stop_url, data={"token": token, "keep": "0"}).get_json() or {}
            release.set()
            aborted_done = wait_state("discarded", "error")
            aborted_video = client.get(video_url).status_code
        out["试录准备阶段可立即取消并丢弃临时目录"] = (
            start_ok.get("ok") is True and starting_state.get("state") == "starting"
            and del_starting.get("ok") is False and open_starting.get("ok") is False
            and abort_starting.get("ok") is True and aborted_done.get("state") == "discarded"
            and aborted_video == 404 and not starting_test.check.folder.exists())
    return out


def mic_device_checks(client, token):
    """设置页"麦克风设备"（反馈版 #19，2026-12-05 用户定的：一直显示、不写说明）：假装有两个麦克风（耳机上的、
    NGENUITY 的虚拟麦克风，默认通信设备是虚拟的那个）。录麦克风的开关关着时调用。"""
    out = {}
    mics = [{"id": "{mic-headset}", "name": "麦克风 (HyperX Cloud III)", "default": False},
            {"id": "{mic-ngenuity}", "name": "NGENUITY - Microphone", "default": True}]
    real = panel_recordings.MICROPHONES, panel_recordings.MIC_CHECK, panel_recordings.MIC_TEST_SECONDS
    panel_recordings.MICROPHONES = lambda: list(mics)
    panel_recordings.MIC_CHECK, panel_recordings.MIC_TEST_SECONDS = FakeMicCheck, 0.05
    fetch = {"X-Evo-Fetch": "1"}

    def row():
        box = section(client.get("/settings").get_data(as_text=True))
        group = (re.findall(r'<div class="rec-group" id="rec-mic"[^>]*>.*?id="rec-mic-form"', box, re.S) or [""])[0]
        return (re.findall(r'<form[^>]*id="rec-mic-device-row".*?</form>', group, re.S) or [""])[0]

    def test_mic(data):  # 点"测试"、等它录完，返回录的是哪个麦克风
        FakeMicCheck.devices.clear()
        client.post("/settings/recording/mic-test", data={**data, "token": token})
        t0 = time.monotonic()
        while client.get("/settings/recording/mic-test").get_json().get("state") in ("starting", "recording") \
                and time.monotonic() - t0 < 3:
            time.sleep(0.05)
        return FakeMicCheck.devices[:1]
    try:
        shown = row()
        names = re.findall(r'<option value="[^"]*"[^>]*>([^<]*)</option>', shown)
        desc = re.sub(r"<[^>]+>", "", " ".join(re.findall(r'<div class="setting-desc[^"]*"[^>]*>.*?</div>', shown, re.S))).strip()
        out[f"录麦克风关着也显示'设备'（在开关和音量中间），默认 Windows 默认、写着现在的默认通信设备，"
            f"列出麦克风（{names}），没有说明（{desc or '空'}）"] = (
            app_settings.get("recording_mic") is False and bool(shown) and 'data-autosave' in shown
            and '<label class="setting-name" for="rec-mic-device">设备</label>' in shown
            and names == ["Windows 默认（现在是：NGENUITY - Microphone）", "麦克风 (HyperX Cloud III)", "NGENUITY - Microphone"]
            and '<option value="" selected>' in shown and desc == "")
        saved = client.post("/settings/recording/mic-device", data={"device": "{mic-headset}", "token": token}, headers=fetch)
        out[f"选耳机上的麦克风：改了就存（{saved.get_json()}），存下 ID 和名字，页面上选着"] = (
            saved.status_code == 200 and saved.get_json().get("ok") is True and "保存了" in saved.get_json().get("text", "")
            and app_settings.get("recording_mic_device") == {"id": "{mic-headset}", "name": "麦克风 (HyperX Cloud III)"}
            and '<option value="{mic-headset}" selected>麦克风 (HyperX Cloud III)</option>' in row())
        wrong = client.post("/settings/recording/mic-device", data={"device": "{nope}", "token": token}, headers=fetch)
        nobody = client.post("/settings/recording/mic-device", data={"device": "{mic-ngenuity}"}).status_code
        out[f"列表里没有的麦克风不存（{wrong.status_code}），没有口令不存（{nobody}）"] = (
            wrong.status_code == 400 and "没保存" in wrong.get_json().get("text", "") and nobody != 302
            and app_settings.get("recording_mic_device", {}).get("id") == "{mic-headset}")
        picked, saved_one = test_mic({"device": "{mic-ngenuity}"}), test_mic({})
        out[f"测试：录下拉框里现在选的（{picked}），页面没带时录设置里存的（{saved_one}）"] = (
            picked == ["{mic-ngenuity}"] and saved_one == ["{mic-headset}"])
        mics.pop(0)  # 耳机拔了
        unplugged, odd = row(), test_mic({"device": "{mic-headset}"})
        out[f"选过的麦克风没连着：照样列出来、选着，写着录的时候用 Windows 默认；这时测试录 Windows 默认（{odd}）"] = (
            '<option value="{mic-headset}" selected>麦克风 (HyperX Cloud III)（没连着，录的时候用 Windows 默认）</option>' in unplugged
            and odd == [""])
        back = client.post("/settings/recording/mic-device", data={"device": "", "token": token}, headers=fetch)
        out[f"改回 Windows 默认：设置里不再记麦克风（{back.get_json()}）"] = (
            back.get_json().get("ok") is True and app_settings.get("recording_mic_device") is None)
    finally:
        panel_recordings.MICROPHONES, panel_recordings.MIC_CHECK, panel_recordings.MIC_TEST_SECONDS = real
        FakeMicCheck.devices.clear()
    return out


def highlight_form(box):
    """设置页"剪高光"那一组现在的样子：(录制模式, {事件: 勾没勾}, {事件: (前, 后)})。"""
    form = (re.findall(r'<form[^>]*id="rec-highlights".*?</form>', box, re.S) or [""])[0]
    mode = re.findall(r'<option value="(\w+)" selected>', form)
    on = {k: "checked" in rest for k, rest in re.findall(r'name="on_(\w+)" value="1" data-hl-on="\w+" ?(checked)?', form)}
    seconds = {}
    for side, kind, value in re.findall(r'name="(before|after)_(\w+)" min="0" max="\d+" step="1"\s*value="([\d.]+)"', form):
        seconds.setdefault(kind, [None, None])[side == "after"] = float(value)
    return (mode[0] if mode else None), on, {k: tuple(v) for k, v in seconds.items()}, form


def keep_settings_checks(client, token):
    """设置页"整局保留条件"（2026-12-04）：整局模式下显示、只录高光时隐藏；默认全部保留；切到按条件保留可存、
    至少勾一项、最少击杀数 1–20；切回全部保留恢复。"""
    import highlights
    out = {}
    app_settings.set_value(highlights.MODE_KEY, "full")
    app_settings.set_value(highlights.KEEP_RULES_KEY, None)
    box = section(client.get("/settings").get_data(as_text=True))
    form = (re.findall(r'<form[^>]*id="rec-keep-form".*?</form>', box, re.S) or [""])[0]
    out["设置页整局保留条件：默认全部保留、条件区藏着；切到只录高光时整块藏着"] = (
        "整局保留条件" in form and '<option value="all" selected>全部保留</option>' in form
        and re.search(r'id="rec-keep-options"[^>]*hidden', form) is not None
        and re.search(r'id="rec-keep-form"[^>]*hidden', form) is None)
    # 勾选区的 class 有 .rec-hl-pick { display: block }，会盖过 hidden：样式表里要有 [hidden] 那一条，不然选"全部保留"时照样露着
    css = panel_css()
    out["整局保留条件的勾选区藏着时真的看不见（样式表 .rec-hl-pick[hidden] 是 display: none）"] = (
        'class="setting rec-hl-pick" id="rec-keep-options"' in form
        and re.search(r"\.rec-hl-pick\[hidden\]\s*\{\s*display:\s*none", css) is not None)
    r = client.post("/settings/recording/keep",
                    data={"keep_mode": "filtered", "keep_champion": "1", "keep_kill": "1", "min_kills": "3", "token": token},
                    headers={"X-Evo-Fetch": "1"})
    data = r.get_json() or {}
    box = section(client.get("/settings").get_data(as_text=True))
    out[f"设置页保存按条件保留（吃鸡 / 击杀 ≥ 3）：存上了并显示条件勾选（{data}）"] = (
        r.status_code == 200 and data.get("ok") is True and "击杀 ≥ 3" in data.get("text", "")
        and app_settings.get(highlights.KEEP_RULES_KEY) == {"enabled": True, "events": ["champion", "kill"], "min_kills": 3}
        and '<option value="filtered" selected>只保留满足条件的局</option>' in box
        and 'id="rec-keep-min-kills"' in box and 'value="3"' in box)
    bad_empty = client.post("/settings/recording/keep", data={"keep_mode": "filtered", "min_kills": "1", "token": token},
                            headers={"X-Evo-Fetch": "1"})
    bad_num = client.post("/settings/recording/keep",
                          data={"keep_mode": "filtered", "keep_kill": "1", "min_kills": "99", "token": token},
                          headers={"X-Evo-Fetch": "1"})
    out["设置页按条件保留校验：一个都不勾、最少击杀数越界都存不上"] = (
        bad_empty.status_code == 400 and bad_num.status_code == 400
        and app_settings.get(highlights.KEEP_RULES_KEY)["min_kills"] == 3)
    back = client.post("/settings/recording/keep", data={"keep_mode": "all", "min_kills": "3", "token": token},
                       headers={"X-Evo-Fetch": "1"})
    app_settings.set_value(highlights.MODE_KEY, "highlights")
    hl_box = section(client.get("/settings").get_data(as_text=True))
    app_settings.set_value(highlights.MODE_KEY, "full")
    out["设置页切回全部保留存得上；只录高光模式下整局保留条件藏着"] = (
        back.status_code == 200 and app_settings.get(highlights.KEEP_RULES_KEY)["enabled"] is False
        and re.search(r'<form[^>]*id="rec-keep-form"[^>]*hidden', hl_box) is not None)
    # 预设只保留吃鸡局 选中存成吃鸡一条且条件勾选区隐藏
    box = section(client.get("/settings").get_data(as_text=True))
    form = (re.findall(r'<form[^>]*id="rec-keep-form".*?</form>', box, re.S) or [""])[0]
    wins = client.post("/settings/recording/keep", data={"keep_mode": "wins", "min_kills": "3", "token": token},
                       headers={"X-Evo-Fetch": "1"})
    wins_data = wins.get_json() or {}
    full_settings_html = client.get("/settings").get_data(as_text=True)
    box = section(full_settings_html)
    wins_form = (re.findall(r'<form[^>]*id="rec-keep-form".*?</form>', box, re.S) or [""])[0]
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", full_settings_html, re.S)
    js_ok = True
    if shutil.which("node") and scripts:
        for i, body in enumerate(scripts):
            res = subprocess.run(["node", "--check", "-"], input=body, text=True, encoding="utf-8",
                                 capture_output=True, timeout=10)
            if res.returncode != 0:
                js_ok = False
                break
    out[f"设置页整局保留条件有「只保留吃鸡局」这一项；选它存的是吃鸡一条、条件勾选区藏着、前端 syncRules 同步且语法合法（{wins_data.get('text')}）"] = (
        '<option value="wins"' in form and "只保留吃鸡局" in form
        and wins.status_code == 200 and wins_data.get("ok") is True
        and app_settings.get(highlights.KEEP_RULES_KEY) == {"enabled": True, "events": ["champion"],
                                                           "min_kills": 3, "preset": "wins"}
        and '<option value="wins" selected>只保留吃鸡局</option>' in wins_form
        and re.search(r'id="rec-keep-options"[^>]*hidden', wins_form) is not None
        and "吃鸡（冠军）" in wins_data.get("text", "")
        and "function syncRules(" in full_settings_html
        and "syncRules(res.data.rules)" in full_settings_html
        and js_ok)
    back = client.post("/settings/recording/keep", data={"keep_mode": "all", "min_kills": "3", "token": token},
                       headers={"X-Evo-Fetch": "1"})
    out["从吃鸡预设切回全部保留：存成关闭，预设字段不留下"] = (
        back.status_code == 200
        and app_settings.get(highlights.KEEP_RULES_KEY) == {"enabled": False,
                                                           "events": ["champion", "kill"], "min_kills": 3})
    return out


def start_point_checks(client, token):
    """设置页"从哪里开始录"（2026-12-01 用户要的）：默认跳伞时，下面写着说明；改成选传奇时存得上、说明跟着换；
    不认得的值不存；改了就存（X-Evo-Fetch）回 JSON。"""
    out = {}
    app_settings.set_value("recording_start", None)
    box = section(client.get("/settings").get_data(as_text=True))
    form = re.findall(r'<form[^>]*id="rec-start-form".*?</form>', box, re.S)
    form = form[0] if form else ""
    picked = re.findall(r'<option value="(\w+)" selected>', form)
    out[f"录像开着时有'从哪里开始录'：跳伞时 / 选传奇时，默认跳伞时（{picked}），说明写着认出左下角才开录、认不出 2 分钟后照样录；改了就存"] = (
        "从哪里开始录" in form and ">跳伞时<" in form and ">选传奇时<" in form and picked == ["drop"]
        and "认出左下角你的传奇时开始录" in form and "2 分钟后照样开始录" in form and "data-autosave" in form)
    box, said = note(client, "/settings/recording/start", {"start": "select"}, token)
    out[f"改成选传奇时：存上了，写'从下一局开始生效'，说明换成看到开局画面就录（{said}）"] = (
        app_settings.get("recording_start") == "select" and said == "status:已保存，从下一局开始生效"
        and "看到开局画面就开始录" in box)
    box, said = note(client, "/settings/recording/start", {"start": "lobby"}, token)
    fetched = client.post("/settings/recording/start", data={"start": "drop", "token": token},
                          headers={"X-Evo-Fetch": "1"}).get_json() or {}
    out[f"不认得的值不存（{said}）；改了就存时回 JSON、存上跳伞时（{fetched}）"] = (
        said.startswith("alert:没保存") and fetched.get("ok") is True and app_settings.get("recording_start") == "drop")
    return out


def mode_filter_page_checks(client, token):
    """设置页"录哪些模式"（2026-12-04 网友 PR #39 加的，比如只录排位）：排位 / 匹配 / 外卡三个勾默认全勾、改了就存；只勾排位存得上；
    全勾上时不记（和没设过一样）；一个都不勾、不认得的值（含"其他"：认不出的照常录，2026-12-05 维护者定的）不存。"""
    out = {}
    app_settings.set_value("recording_modes", None)

    def picked():
        box = section(client.get("/settings").get_data(as_text=True))
        form = (re.findall(r'<form[^>]*id="rec-modes-form".*?</form>', box, re.S) or [""])[0]
        boxes = re.findall(r'name="modes" value="(\w+)" ?(checked)?', form)
        return form, [v for v, on in boxes if on], [v for v, _ in boxes]

    form, on, all_ = picked()
    out[f"录像开着时有'录哪些模式'：排位 / 匹配 / 外卡三个勾（没有其他），默认全勾（{on}），写着认不出的照样录；改了就存"] = (
        "录哪些模式" in form and all_ == ["ranked", "pubs", "wildcard"] and on == all_
        and all(f"<span>{n}</span>" in form for n in ("排位", "匹配", "外卡")) and "<span>其他</span>" not in form
        and "认不出" in form and "照样录" in form and "data-autosave" in form)
    box, said = note(client, "/settings/recording/modes", {"modes": ["ranked"]}, token)
    _, on, _ = picked()
    out[f"只勾排位：存上了，写'从下一局开始生效'，页面上只有排位勾着（{said}，{on}）"] = (
        app_settings.get("recording_modes") == ["ranked"] and said == "status:已保存，从下一局开始生效" and on == ["ranked"])
    box, said = note(client, "/settings/recording/modes", {}, token)
    out[f"一个都不勾：存不上，写至少要勾一种，还是只录排位（{said}）"] = (
        said.startswith("alert:没保存") and "至少" in said and app_settings.get("recording_modes") == ["ranked"])
    box, said = note(client, "/settings/recording/modes", {"modes": ["ranked", "人机"]}, token)
    _, other_said = note(client, "/settings/recording/modes", {"modes": ["ranked", "other"]}, token)
    out[f"不认得的值不存，'其他'也不收（{said}；{other_said}）"] = (
        said.startswith("alert:没保存") and other_said.startswith("alert:没保存")
        and app_settings.get("recording_modes") == ["ranked"])
    fetched = client.post("/settings/recording/modes", data={"modes": ["ranked", "pubs", "wildcard"], "token": token},
                          headers={"X-Evo-Fetch": "1"}).get_json() or {}
    _, on, _ = picked()
    out[f"改了就存时回 JSON；全勾上不记（和没设过一样：以后加了新模式也录），页面上全勾着（{fetched}）"] = (
        fetched.get("ok") is True and app_settings.get("recording_modes") is None and len(on) == 3)
    return out


def highlight_settings_checks(client, token):
    """设置页的剪高光：录制模式、高光包括哪些事件、每种事件前后录几秒（滑块）。"""
    out = {}
    kinds = ["kill", "knock", "assist_knock", "assist", "champion", "knocked", "revived", "respawned", "dead"]
    box = section(client.get("/settings").get_data(as_text=True))
    mode, on, seconds, form = highlight_form(box)
    out[f"录制模式默认整局录像；高光包括 9 种事件（带图标），默认勾 6 种（{[k for k, v in on.items() if v]}）"] = (
        mode == "full" and list(on) == kinds and [k for k, v in on.items() if v] == ["kill", "knock", "assist_knock", "champion",
                                                                                     "knocked", "dead"]
        and form.count('class="ev-icon"') == 18 and "自己倒地" in form and "只录高光" in form)
    out[f"高级选项折叠着（按钮样式，只写“高级选项”），无显式保存按钮（自动保存），每种事件两个滑块（0–60 秒），默认照 Outplayed（击杀 {seconds.get('kill')}、被复活 {seconds.get('respawned')}）"] = (
        '<details class="move-data rec-hl-more" id="rec-hl-more">' in form and form.count('type="range"') == 18
        and 'class="btn rec-hl-more-btn"' in form and ">高级选项<" in form and "每种事件前后录几秒" not in form
        and '<noscript><div class="setting"><div class="setting-text"></div><button type="submit" class="btn">保存</button></div></noscript>' in form
        and seconds.get("kill") == (30, 10) and seconds.get("respawned") == (9, 20) and seconds.get("assist_knock") == (20, 10)
        and 'aria-label="击杀：事件前录几秒"' in form and "前 30 秒" in form and "后 10 秒" in form)
    out["写着击倒、助攻击倒还在适配多语种，反馈群能点（用系统浏览器开）"] = (
        "还在适配多语种" in form and re.search(r'<a href="https://qm\.qq\.com/[^"]+" target="_blank"[^>]*>反馈群</a>', form))

    fields = {"mode": "highlights", **{f"on_{k}": "1" for k in ("kill", "knock", "champion")},
              **{f"before_{k}": "20" for k in kinds}, **{f"after_{k}": "8" for k in kinds}}
    fields["before_kill"], fields["after_kill"] = "45", "5"
    box, said = note(client, "/settings/recording/highlights", fields, token)
    mode, on, seconds, _ = highlight_form(box)
    saved = app_settings.get("recording_highlights") or {}
    out[f"保存：录制模式、勾的事件、秒数都存下，页面上照着显示（{said}）"] = (
        said == "status:保存了：从下一局开始只录高光" and app_settings.get("recording_mode") == "highlights" and mode == "highlights"
        and [k for k, v in on.items() if v] == ["kill", "knock", "champion"] and seconds["kill"] == (45, 5)
        and seconds["dead"] == (20, 8) and saved.get("kill") == {"on": True, "before": 45, "after": 5}
        and saved.get("dead") == {"on": False, "before": 20, "after": 8})
    for wrong, why in ((dict(fields, before_kill="61"), "超过 60 秒"), (dict(fields, after_dead="-1"), "负数"),
                       (dict(fields, after_dead="abc"), "不是数"), (dict(fields, mode="其他"), "录制模式不认得")):
        _, said = note(client, "/settings/recording/highlights", wrong, token)
        out[f"{why}：不保存（{said}）"] = said.startswith("alert:没保存") and (app_settings.get("recording_highlights") or {}) == saved
    nothing = {k: v for k, v in fields.items() if not k.startswith("on_")}
    _, said = note(client, "/settings/recording/highlights", nothing, token)
    out[f"只录高光时一种都没勾：不保存（{said}）"] = said == "alert:没保存：只录高光时至少要勾一种事件"
    _, said = note(client, "/settings/recording/highlights", dict(nothing, mode="full"), token)
    out[f"整局录像时可以一种都不勾（{said}）"] = said == "status:保存了" and app_settings.get("recording_mode") == "full"
    box, said = note(client, "/settings/recording/highlights", dict(fields, reset="1"), token)
    mode, on, seconds, _ = highlight_form(box)
    out[f"恢复默认的秒数：秒数改回默认，勾的照表单上的（{said}）"] = (
        "改回默认" in said and seconds["kill"] == (30, 10) and seconds["dead"] == (10, 5)
        and [k for k, v in on.items() if v] == ["kill", "knock", "champion"])
    r = client.post("/settings/recording/highlights", data=fields)
    out["剪高光的设置：没有口令不让改"] = r.status_code != 302
    # 异步自动保存（X-Evo-Fetch: 1，不刷新页面）
    hdr = {"X-Evo-Fetch": "1"}
    r_ok = client.post("/settings/recording/highlights", data={**fields, "token": token}, headers=hdr)
    r_err = client.post("/settings/recording/highlights", data={**nothing, "token": token}, headers=hdr)
    r_rst = client.post("/settings/recording/highlights", data={**fields, "token": token, "reset": "1"}, headers=hdr)
    j_ok, j_err, j_rst = r_ok.get_json() or {}, r_err.get_json() or {}, r_rst.get_json() or {}
    out["自动保存接口（X-Evo-Fetch）：成功返回 JSON、不合法返回 400、恢复默认返回默认秒数"] = (
        r_ok.status_code == 200 and j_ok.get("ok") is True and "只录高光" in j_ok.get("text", "")
        and r_err.status_code == 400 and j_err.get("ok") is False and "至少要勾一种" in j_err.get("error", "")
        and r_rst.status_code == 200 and j_rst.get("ok") is True
        and (j_rst.get("picked") or {}).get("kill", {}).get("before") == 30)
    for key in ("recording_mode", "recording_highlights"):
        app_settings.set_value(key, None)
    return out


def settings_checks(client, token, base):
    """设置页的"录像"一栏。base：现在的录像文件夹（里面有一个录像）。"""
    out = {}
    real_find, real_probe, real_dir = recorder.find_ffmpeg, obs_engine.probe, panel_recordings._obs_dir
    real_exe_dir = panel_recordings.EXE_DIR
    ffmpeg = {"path": None}
    recorder.find_ffmpeg = lambda *_, **__: ffmpeg["path"]
    panel_recordings._obs_dir = lambda: FAKE_OBS
    machine = {"encoders": ["obs_nvenc_h264_tex", "obs_x264"]}  # 这台电脑：NVIDIA，编得了 H.264、编不了 AV1
    tried = []

    def fake_probe(obs_dir, log=print, timeout=None, fresh=False):
        tried.append(fresh)
        if Path(obs_dir) != FAKE_OBS:  # 问的不是内置 OBS 的文件夹（0.7.7 保存画质时传成了 ffmpeg 的路径）：OBS 启动不了
            return {"encoders": [], "driver": None, "started": False}
        return {"encoders": list(machine["encoders"]), "driver": None, "started": True}
    obs_engine.probe = fake_probe
    try:
        app_settings.set_value("recording_enabled", False)
        app_settings.set_value(panel_recordings.CHECK_KEY, None)
        raw = client.get("/settings").get_data(as_text=True)
        out["没有 ffmpeg（正式版）、录像也没开：设置页整栏\"录像\"都不显示"] = 'id="h-video"' not in raw and "设置" in raw
        r = client.post("/settings/recording", data={"on": "1", "token": token})
        out["没有 ffmpeg 时直接提交\"打开\"也打不开"] = (
            r.status_code == 302 and app_settings.get("recording_enabled") is not True)
        app_settings.set_value("recording_enabled", True)
        box = section(client.get("/settings").get_data(as_text=True))
        out["开着、ffmpeg 却不见了：照样显示这一栏（能关掉），写着找不到 ffmpeg"] = (
            'aria-checked="true"' in box and "找不到录像要用的组件" in box)
        app_settings.set_value("recording_enabled", False)
        r = client.post("/settings/recording", data={"on": "1"})
        out["没有口令不让改"] = r.status_code != 302 and app_settings.get("recording_enabled") is not True

        ffmpeg["path"] = "ffmpeg.exe"
        evo_off_page = client.get("/settings").get_data(as_text=True)
        evo_off_box = section(evo_off_page)
        evo_toggle_form = (re.findall(r'<form[^>]*action="/settings/recording"[^>]*>.*?</form>', evo_off_box, re.S) or [""])[0]
        box, said = note(client, "/settings/recording", {"on": "1"}, token)
        on_toggle_form = (re.findall(r'<form[^>]*action="/settings/recording"[^>]*>.*?</form>', box, re.S) or [""])[0]
        css_raw = panel_css()
        out[f"录下每一局开关忙碌态：evo 关→开标检测中、开→关标关闭中（三个字，和已开启、已关闭一样宽），圆点内嵌隐藏 <progress> 不走 data-busy，脚本跳过抢先翻状态、提交时换开关旁边的字且监听 pageshow 换回来"] = (
            'data-switch-busy="检测中"' in evo_toggle_form and 'data-busy=' not in evo_toggle_form
            and '<span class="switch-knob"><progress class="switch-spinner" aria-hidden="true" hidden></progress></span>' in evo_toggle_form
            and 'data-switch-live' in evo_toggle_form
            and 'data-switch-busy="关闭中"' in on_toggle_form
            and 'state.textContent = form.dataset.switchBusy;' in evo_off_page
            and 'state.textContent = btn.dataset.stateText;' in evo_off_page
            and 'if (sw.hasAttribute("data-switch-busy")) return;' in evo_off_page
            and 'addEventListener("pageshow"' in evo_off_page
            and '.switch[disabled]:not([aria-busy="true"])' in css_raw
            and 'forced-colors: active' in css_raw)
        check = app_settings.get(panel_recordings.CHECK_KEY) or {}
        out[f"有 ffmpeg 时显示这一栏，标着\"实验\"；打开：问内置 OBS 检测了编码器（重新探了 {tried}）、记住了；"
            f"写着用 NVIDIA 显卡；显示画质、上限、位置（{said}）"] = (
            app_settings.get("recording_enabled") is True and said == "status:已开启" and ">实验<" in box
            and check == {"obs": str(FAKE_OBS), "version": panel_recordings.CHECK_VERSION,
                          "encoders": ["obs_nvenc_h264_tex", "obs_x264"], "why": None,
                          "h264": "obs_nvenc_h264_tex", "hevc": None, "av1": None}
            and tried == [True] and "重新检测" not in box
            and "NVIDIA 显卡" in box and 'aria-checked="true"' in box and 'id="rec-size"' in box
            and "硬盘上限" in box and "保存位置" in box)
        tried.clear()
        client.get("/settings")
        out["记住了就不再检测（打开设置页不启动内置 OBS）"] = tried == []
        win11_box = box
        recorder.window_capture_has_border = lambda build=None: True
        try:
            win10_box = section(client.get("/settings").get_data(as_text=True))
        finally:
            recorder.window_capture_has_border = lambda build=None: False
        out["Windows 10：开关下面写明有黄框、已自动改用桌面复制（用户写的原文）；Windows 11 不写"] = (
            panel_recordings.WIN10_NOTE in win10_box and "黄色边框" not in win11_box
            and panel_recordings.WIN10_NOTE == "你当前的系统为 Windows 10，使用游戏窗口录制会导致出现黄色边框，已自动使用桌面复制的录制策略。")
        src_w11 = win11_box.split('id="rec-source"')[1].split("</select>")[0] if 'id="rec-source"' in win11_box else ""
        src_w10 = win10_box.split('id="rec-source"')[1].split("</select>")[0] if 'id="rec-source"' in win10_box else ""
        box_d, said_d = note(client, "/settings/recording/source", {"source": "desktop"}, token)
        _, said_bad = note(client, "/settings/recording/source", {"source": "bogus"}, token)
        bad_kept = app_settings.get("recording_source")
        recorder.window_capture_has_border = lambda build=None: True
        try:
            _, said_w10 = note(client, "/settings/recording/source", {"source": "window"}, token)
        finally:
            recorder.window_capture_has_border = lambda build=None: False
        box_w, said_w = note(client, "/settings/recording/source", {"source": "window"}, token)
        out[f"录制画面默认只录 Apex 的窗口（排第一）；Win11 可切录整个屏幕、拒非法值；Win10 禁用窗口且拒绝保存（{said_d} / {said_w10}）"] = (
            src_w11.index('value="window"') < src_w11.index('value="desktop"')
            and '<option value="window" selected>只录 Apex 的窗口</option>' in src_w11
            and '<option value="desktop">录整个屏幕</option>' in src_w11 and "推荐" not in src_w11
            and 'value="window" disabled' in src_w10 and "只录 Apex 的窗口（Windows 10 上用不了）" in src_w10
            and '<option value="desktop" selected>' in src_w10
            and said_d.startswith("status:已保存") and '<option value="desktop" selected>' in box_d
            and said_bad.startswith("alert:没保存") and bad_kept == "desktop"
            and said_w10.startswith("alert:没保存：Windows 10")
            and said_w.startswith("status:已保存") and '<option value="window" selected>' in box_w
            and app_settings.get("recording_source") == "window")
        codec = re.findall(r'<option value="av1"[^>]*>[^<]*</option>', box)
        hevc_opt = re.findall(r'<option value="hevc"[^>]*>[^<]*</option>', box)
        why = re.findall(r'id="rec-codec-why">(.*?)</div>', box, re.S)
        out[f"H.264、H.265、AV1 三种（H.265 2026-12-09 加、AV1 2026-11-26 加回来）：显示编码格式那一项，"
            f"这台电脑的显卡编不了的 AV1 不能选（{codec}），H.265 也在（{hevc_opt}），原因写在说明下面、不写进选项（{why}）"] = (
            'id="rec-codec"' in box and len(codec) == 1 and "disabled" in codec[0] and "不能选" in codec[0]
            and len(hevc_opt) == 1 and why and "AV1（要 RTX 40" in why[0])
        page = client.get("/settings").get_data(as_text=True)
        out["页面脚本问 Evo 窗口（WebView2）放不放得了 AV1 / H.265：放不了也变灰、写原因（codec 串要写到 profile，"
            "只写 hvc1 时 Chromium 一律回 no）"] = (
            'codecs="av01.0.08M.08"' in page and "AV1 视频扩展" in page
            and 'codecs="hvc1.1.6.L153.B0"' in page and "HEVC 视频扩展" in page)
        out["默认：1080p、60 帧、标准、H.264；画质四档按很高、高、标准、省空间排"] = all(re.search(p, box) for p in (
            r'<option value="1080p" selected>1080p（推荐）', r'<option value="60" selected>',
            r'<option value="standard" selected>标准（推荐）', r'<option value="h264" selected>H.264')) and (
            re.findall(r'<option value="(best|high|standard|small)"', box) == ["best", "high", "standard", "small"])

        rules = recorder.load_rules()
        line = panel_recordings.estimate(rules, (2560, 1440), "1080p", 60, "best", "h264", 30)
        out[f"估一局多大：1080p 60 帧很高约 12 Mbps、一局 1.7 GB、30 GB 存 17 局；写着硬盘上限能存几局（{line}）"] = (
            "1920 × 1080" in line and "约 12.4 Mbps" in line and "约 1.7 GB" in line
            and "硬盘上限 30 GB 约能存 17 局" in line and "你现在" not in line)
        line = panel_recordings.estimate(rules, (2560, 1440), "1080p", 60, "standard", "h264", 30)
        out[f"默认那一档（1080p 60 帧标准）约 5.6 Mbps、一局约 800 MB、30 GB 存 38 局（{line}）"] = (
            "约 5.6 Mbps" in line and "约 801 MB" in line
            and "硬盘上限 30 GB 约能存 38 局" in line)
        table = json.loads(re.findall(r"data-estimates='([^']*)'", box)[0].replace("&#34;", '"')) if "data-estimates" in box else {}
        out[f"每种组合都先算好了（{len(table)} 种，加上自定义的每种码率），页面上改选项时换那一行"] = (
            len(table) == len(rules["sizes"]) * len(rules["fps"]) * len(rules["bits_per_pixel"]) * len(rules["encoders"])
            + len(rules["custom_kbps"]) and 'id="rec-estimate"' in box
            and table.get("custom|100000", "").startswith("按 100000 kbps 算，一局（20 分钟）约 14.0 GB"))
        options = re.findall(r'<option value="(\w+)"[^>]*>([^<]*)</option>', box.split('id="rec-quality-select"')[1].split("</select>")[0])
        out[f"画质下拉框：四档后面写出码率（按 1080p 60 帧 H.264 算），最后是'自定义'；没选自定义时码率那一行藏着（{options}）"] = (
            options == [("best", "很高 · 12.4 Mbps"), ("high", "高 · 8.7 Mbps"), ("standard", "标准（推荐）· 5.6 Mbps"),
                        ("small", "省空间 · 3.5 Mbps"), ("custom", "自定义")]
            and re.search(r'id="rec-kbps-row"\s+hidden', box) is not None and "data-quality-labels" in box)

        good = {"size": "720p", "fps": "30", "quality": "small", "codec": "h264"}
        box, said = note(client, "/settings/recording/quality", good, token)
        out[f"画质四项一起保存（{said}），页面上选着刚保存的；码率跟着写成 720p 30 帧的（省空间 0.8 Mbps）"] = (
            said.startswith("status:保存了") and app_settings.get("recording_size") == "720p"
            and app_settings.get("recording_fps") == 30 and app_settings.get("recording_quality") == "small"
            and '<option value="720p" selected>' in box and '<option value="30" selected>' in box
            and '<option value="small" selected>省空间 · 0.8 Mbps</option>' in box)
        box, said = note(client, "/settings/recording/quality",
                         {"size": "1080p", "fps": "120", "quality": "standard", "codec": "h264"}, token)
        out[f"帧数支持 120 帧：可保存并在页面选中，码率按 120 帧算（1080p 标准 11.2 Mbps，{said}）"] = (
            said.startswith("status:保存了") and app_settings.get("recording_fps") == 120
            and '<option value="120" selected>120 帧</option>' in box
            and '<option value="standard" selected>标准（推荐）· 11.2 Mbps</option>' in box
            and "1080p|120|standard|h264" in table)
        box, said = note(client, "/settings/recording/quality", good, token)
        box, said = note(client, "/settings/recording/quality", {**good, "quality": "custom", "kbps": "50000"}, token)
        out[f"选自定义、50000 kbps：存下（{said}），码率那一行露出来、选着 50000，估算按 50000 kbps 算"] = (
            said.startswith("status:保存了") and app_settings.get("recording_quality") == "custom"
            and app_settings.get("recording_kbps") == 50000 and re.search(r'id="rec-kbps-row"\s+hidden', box) is None
            and '<option value="50000" selected>50000</option>' in box and "按 50000 kbps 算" in box)
        wrong = [note(client, "/settings/recording/quality", {**good, "quality": "custom", **extra}, token)[1]
                 for extra in ({"kbps": "12345"}, {"kbps": "abc"}, {})]
        out[f"自定义码率乱填的（12345、abc、没填）不保存（{wrong[0]}）"] = (
            all(w.startswith("alert:没保存") for w in wrong) and app_settings.get("recording_kbps") == 50000)
        box, said = note(client, "/settings/recording/quality", good, token)
        out["再改回省空间：存下，码率框里还记着 50000（下次选自定义时还是它）"] = (
            app_settings.get("recording_quality") == "small" and app_settings.get("recording_kbps") == 50000
            and '<option value="50000" selected>50000</option>' in box)
        mic_switch = re.findall(r'<button type="submit" class="switch"[^>]*aria-labelledby="rec-mic-name"', box)
        out["声音默认只录 Apex；麦克风单独一个开关，默认关；音量滑块默认 100%、0–200%，有测试按钮"] = (
            '<option value="game" selected>只录 Apex 的声音' in box and app_settings.get("recording_audio_source") == "game"
            and len(mic_switch) == 1 and 'aria-checked="false"' in mic_switch[0]
            and 'id="rec-mic-volume" name="volume" min="0" max="200"' in box and 'value="100"' in box
            and 'id="rec-mic-test"' in box)
        mic_group = re.findall(r'<div class="rec-group" id="rec-mic"([^>]*)>\s*<h3 class="rec-subhead" id="(\w[\w-]*)">([^<]*)</h3>', box)
        out[f"麦克风那一组上面有小标题'麦克风'（2026-12-05 用户要的），整组是一个 group、用小标题当名字（{mic_group}）；"
            f"下面几行改短成'录制 / 音量'（设备那一行在后面查）"] = (
            len(mic_group) == 1 and mic_group[0][2] == "麦克风"
            and f'role="group" aria-labelledby="{mic_group[0][1]}"' in mic_group[0][0]
            and 'id="rec-mic-name">录制</div>' in box and '<label class="setting-name" for="rec-mic-volume">音量</label>' in box)
        # 录哪个播放设备（2026-12-02 用户要的）：假装这台电脑上有三个（NGENUITY 把游戏、语音分开，最后混好的是耳机本身）
        devices = [{"id": "{dev-spatial}", "name": "NGENUITY - 8 Channel Spatial", "default": True},
                   {"id": "{dev-chat}", "name": "NGENUITY - Chat", "default": False},
                   {"id": "{dev-headset}", "name": "耳机 (HyperX Cloud III)", "default": False}]
        panel_recordings.PLAYBACK_DEVICES = lambda: list(devices)
        game_box = section(client.get("/settings").get_data(as_text=True))  # 只录 Apex 的声音时这一行藏着
        box, said = note(client, "/settings/recording/quality", {**good, "audio_source": "system"}, token)
        out[f"选电脑上所有的声音：存下，页面上选着（{said}）"] = (
            said.startswith("status:保存了") and app_settings.get("recording_audio_source") == "system"
            and '<option value="system" selected>电脑上所有的声音' in box)
        row = re.findall(r'<div class="setting" id="rec-device-row"[^>]*>.*?</select>', box, re.S)
        row = row[0] if row else ""
        names = re.findall(r'<option value="[^"]*"[^>]*>([^<]*)</option>', row)
        out[f"电脑上所有的声音：下面有'录哪个播放设备'（没藏），默认 Windows 默认、写着现在是哪个，列出正在用的（{names}），"
            f"下面写着建议选和游戏、语音软件一样的输出设备"] = (
            bool(row) and 'id="rec-device-row" hidden' not in box
            and names == ["Windows 默认（现在是：NGENUITY - 8 Channel Spatial）", "NGENUITY - 8 Channel Spatial",
                          "NGENUITY - Chat", "耳机 (HyperX Cloud III)"]
            and '<option value="" selected>' in row and "建议选择和你的游戏、语音软件一样的输出设备" in row
            and 'id="rec-device-row" hidden' in game_box)
        # .setting 是 display: flex，会盖过 hidden：样式表里要有 [hidden] 那一条（2026-12-02 起漏了，只录 Apex 时照样露着）
        css = panel_css()
        out["只录 Apex 的声音时'录哪个播放设备'真的看不见（样式表 #rec-device-row[hidden] 是 display: none）"] = (
            re.search(r"#rec-device-row\[hidden\]\s*\{\s*display:\s*none", css) is not None)
        box, said = note(client, "/settings/recording/quality", {**good, "audio_source": "system", "audio_device": "{dev-headset}"}, token)
        out[f"选耳机本身：存下设备 ID 和名字，页面上选着（{said}）"] = (
            said.startswith("status:保存了")
            and app_settings.get("recording_audio_device") == {"id": "{dev-headset}", "name": "耳机 (HyperX Cloud III)"}
            and '<option value="{dev-headset}" selected>耳机 (HyperX Cloud III)</option>' in box)
        _, said = note(client, "/settings/recording/quality", {**good, "audio_source": "system", "audio_device": "{nope}"}, token)
        out[f"列表里没有的设备不保存（{said}）"] = (
            said.startswith("alert:没保存") and app_settings.get("recording_audio_device", {}).get("id") == "{dev-headset}")
        devices.pop()  # 耳机拔了
        box = section(client.get("/settings").get_data(as_text=True))
        out["选过的设备没连着：照样列出来、选着，写着录的时候用 Windows 默认（设置没丢）"] = (
            '<option value="{dev-headset}" selected>耳机 (HyperX Cloud III)（没连着，录的时候用 Windows 默认）</option>' in box)
        _, said = note(client, "/settings/recording/quality", {**good, "audio_source": "system", "audio_device": ""}, token)
        out[f"改回 Windows 默认：设置里不再记设备（{said}）"] = (
            said.startswith("status:保存了") and app_settings.get("recording_audio_device") is None)
        _, said = note(client, "/settings/recording/quality", {**good, "audio_source": "everything"}, token)
        out["声音乱填的不保存"] = said.startswith("alert:没保存") and app_settings.get("recording_audio_source") == "system"
        box, said = note(client, "/settings/recording/mic", {"on": "1"}, token)
        mic_switch = re.findall(r'<button type="submit" class="switch"[^>]*aria-labelledby="rec-mic-name"', box)
        out[f"打开录麦克风：开关是开着的，下面不另写结果（{said or '没写'}）"] = (
            app_settings.get("recording_mic") is True and said == "" and 'aria-checked="true"' in mic_switch[0])
        fetch = {"X-Evo-Fetch": "1"}
        saved = client.post("/settings/recording/mic-volume", data={"volume": "150", "token": token}, headers=fetch)
        wrong = [client.post("/settings/recording/mic-volume", data={"volume": v, "token": token}, headers=fetch).status_code
                 for v in ("250", "-5", "abc")]
        box = section(client.get("/settings").get_data(as_text=True))
        out[f"麦克风音量：脚本提交 150 存下（{saved.get_json()}），超出范围、不是数的不存（{wrong}），页面上是 150%"] = (
            saved.get_json() == {"ok": True, "volume": 150} and wrong == [400, 400, 400]
            and app_settings.get("recording_mic_volume") == 150 and ">150%</output>" in box)
        out.update(mic_test_checks(client, token))
        out.update(trial_recording_checks(client, token))
        note(client, "/settings/recording/mic", {"on": "0"}, token)
        out.update(mic_device_checks(client, token))
        note(client, "/settings/recording/quality", good, token)  # 改回默认，后面的检查照旧
        _, said = note(client, "/settings/recording/quality", {**good, "codec": "av1"}, token)
        out[f"显卡编不了 AV1：提交了也不保存（{said}）"] = (
            said.startswith("alert:没保存：这台电脑的显卡编不了 AV1") and app_settings.get("recording_codec") == "h264")
        _, said = note(client, "/settings/recording/quality", {**good, "codec": "vvc"}, token)
        out[f"配置里没有的编码格式（vvc）：不保存（{said}）"] = (
            said.startswith("alert:没保存：选项不对") and app_settings.get("recording_codec") == "h264")
        # 以前（Evo 自己用 ffmpeg 录时）检测的结果不算：打开设置页时重新检测一次；这台电脑编得了 AV1 时能选、保存
        machine["encoders"] = ["obs_nvenc_av1_tex", "obs_nvenc_h264_tex", "obs_x264"]
        app_settings.set_value(panel_recordings.CHECK_KEY, {"ffmpeg": "ffmpeg.exe", "version": 3, "h264": "h264_nvenc", "av1": None})
        tried.clear()
        box = section(client.get("/settings").get_data(as_text=True))
        codec = re.findall(r'<option value="av1"[^>]*>[^<]*</option>', box)
        why = re.findall(r'id="rec-codec-why">([^<]*)<', box)
        out[f"以前用 ffmpeg 检测的结果不算：打开设置页问内置 OBS 重新检测（{tried}），编得了 AV1 就能选（{codec}），"
            f"编不了的 H.265 仍写原因（{why}）"] = (
            tried == [True] and (app_settings.get(panel_recordings.CHECK_KEY) or {}).get("av1") == "obs_nvenc_av1_tex"
            and len(codec) == 1 and "disabled" not in codec[0]
            and why and "H.265（要 GTX 900" in why[0])
        box, said = note(client, "/settings/recording/quality", {**good, "codec": "av1"}, token)
        want = panel_recordings.estimate(recorder.load_rules(), (1920, 1080), "720p", 30, "small", "av1", panel_recordings.limit_gb())
        out[f"选 AV1 保存（{said}），页面上选着 AV1，估算按 AV1 算（{want}）"] = (
            said.startswith("status:保存了") and app_settings.get("recording_codec") == "av1"
            and '<option value="av1" selected>AV1' in box and want in box)
        note(client, "/settings/recording/quality", good, token)  # 改回 H.264
        machine["encoders"] = ["obs_nvenc_hevc_tex", "obs_nvenc_h264_tex", "obs_x264"]
        app_settings.set_value(panel_recordings.CHECK_KEY, {"obs": str(FAKE_OBS), "version": panel_recordings.CHECK_VERSION,
                                                            "encoders": machine["encoders"], "why": None,
                                                            "h264": "obs_nvenc_h264_tex", "hevc": "obs_nvenc_hevc_tex", "av1": None})
        full_h264 = client.get("/settings").get_data(as_text=True)
        box_h264 = section(full_h264)
        box_hevc, said_hevc = note(client, "/settings/recording/quality", {**good, "codec": "hevc"}, token)
        out[f"默认 H.264 时 H.265 降级提示 hidden，切到 hevc 保存后显示且脚本绑定切换（{said_hevc}）"] = (
            'id="rec-codec-hevc-note" hidden' in box_h264
            and said_hevc.startswith("status:保存了")
            and app_settings.get("recording_codec") == "hevc"
            and 'id="rec-codec-hevc-note">' in box_hevc
            and 'id="rec-codec-hevc-note" hidden' not in box_hevc
            and 'getElementById("rec-codec-hevc-note")' in full_h264
            and 'hevcNote.hidden = f.codec.value !== "hevc"' in full_h264)
        note(client, "/settings/recording/quality", good, token)  # 改回 H.264
        machine["encoders"] = ["obs_nvenc_h264_tex", "obs_x264"]
        app_settings.set_value(panel_recordings.CHECK_KEY, {"obs": str(FAKE_OBS), "version": panel_recordings.CHECK_VERSION,
                                                            "encoders": machine["encoders"], "why": None,
                                                            "h264": "obs_nvenc_h264_tex", "av1": None})
        real_rules = recorder.load_rules
        one = {**real_rules(), "encoders": {"h264": real_rules()["encoders"]["h264"]}}
        recorder.load_rules = lambda: one  # 配置里只有一种时
        try:
            box = section(client.get("/settings").get_data(as_text=True))
        finally:
            recorder.load_rules = real_rules
        out["配置里只有一种（H.264）时：不显示编码格式那一项，提交时带着 h264"] = (
            'id="rec-codec"' not in box and '<input type="hidden" name="codec" value="h264">' in box)
        bad = [{**good, "size": "4k"}, {**good, "fps": "144"}, {**good, "quality": "ultra"}, {**good, "fps": "abc"}]
        results = [note(client, "/settings/recording/quality", b, token)[1] for b in bad]
        out["乱填的（4k、144 帧、ultra、abc）都不保存"] = (
            all(r.startswith("alert:没保存") for r in results) and app_settings.get("recording_size") == "720p")

        results = {gb: note(client, "/settings/recording/limit", {"gb": gb}, token)[1] for gb in ("0.5", "abc", "20000")}
        out[f"硬盘上限：不到 1、不是数、太大都不保存（{results['0.5']}）"] = (
            all(r.startswith("alert:没保存") for r in results.values()) and app_settings.get("recording_limit_gb") is None)
        box, said = note(client, "/settings/recording/limit", {"gb": "50"}, token)
        want_limit_line = panel_recordings.estimate(recorder.load_rules(), (1920, 1080), "720p", 30, "small", "h264", 50)
        out[f"硬盘上限填 50：存成 50（{said}），框里是 50，写着现在几个录像、多大，估算跟着写 50 GB 能存几局"] = (
            app_settings.get("recording_limit_gb") == 50 and said == "status:保存了" and 'value="50"' in box
            and "2</span> 个录像" in box and "硬盘上限 50 GB 约能存" in box and want_limit_line in box)

        box, said = note(client, "/settings/recording/folder", {"folder": "录像"}, token)
        out[f"保存位置不是完整路径：不保存，\"更改保存位置\"展开着，填的留在框里，原因写在框下面（{said}）"] = (
            said.startswith("alert:请写完整的路径") and app_settings.get("recording_dir") is None
            and re.search(r'<details class="move-data" id="rec-folder"\s+open>', box) is not None
            and 'name="folder" value="录像"' in box and 'aria-describedby="rec-note-folder rec-folder-status"' in box)
        # 模拟程序目录，让临时保存位置可以在工作区内，同时位于程序目录外。
        panel_recordings.EXE_DIR = base.parent / "program"
        _, said = note(client, "/settings/recording/folder", {"folder": str(panel_recordings.EXE_DIR / "录像")}, token)
        out[f"保存位置在程序文件夹里：不保存（{said}）"] = (
            "程序文件夹" in said and app_settings.get("recording_dir") is None)
        elsewhere = Path(tempfile.mkdtemp(prefix="evo-rec-elsewhere-"))
        box, said = note(client, "/settings/recording/folder", {"folder": f'"{elsewhere}"'}, token)
        out[f"换到别的文件夹：存下（带引号也行），说原来的 2 个录像没搬、还在哪（{said[:60]}…）"] = (
            app_settings.get("recording_dir") == str(elsewhere) and said.startswith("status:保存了")
            and "原来的 2 个录像没有搬" in said and str(base) in said and str(elsewhere) in box
            and "改回默认位置" in box)
        box, said = note(client, "/settings/recording/folder", {"reset": "1"}, token)
        out[f"改回默认位置（{said}）"] = (
            app_settings.get("recording_dir") is None and said.startswith("status:改回默认位置了")
            and "改回默认位置（" not in box)
        # 设置页改了就存（2026-11-28 用户要的：去掉"保存"按钮）：脚本带 X-Evo-Fetch 提交，回 JSON，结果写在那一项下面；
        # 硬盘上限、保存位置存好了页面重新打开（reload：画质下面"能存几局"、上面显示的路径跟着变），画质不用
        fetch = {"X-Evo-Fetch": "1"}

        def quick(path, data):
            r = client.post(path, data={**data, "token": token}, headers=fetch)
            return r.status_code, r.get_json()
        page = client.get("/settings").get_data(as_text=True)
        box = section(page)
        shown = re.sub(r"<noscript>.*?</noscript>", "", box, flags=re.S)
        forms = re.findall(r'<form [^>]*id="(rec-quality|rec-limit-form|rec-folder-form)"[^>]*data-autosave', box, re.S)
        results = [quick("/settings/recording/quality", {**good, "fps": "60"}), quick("/settings/recording/quality", {**good, "size": "4k"}),
                   quick("/settings/recording/limit", {"gb": "40"}), quick("/settings/recording/limit", {"gb": "0.5"}),
                   quick("/settings/recording/folder", {"folder": "录像"})]
        out[f"录像一栏改了就存：看不到'保存'按钮；画质存了不刷新、硬盘上限存了刷新、乱填的回 400 写原因（{[r[0] for r in results]}）"] = (
            ">保存</button>" not in shown and sorted(forms) == ["rec-folder-form", "rec-limit-form", "rec-quality"]
            and 'data-autosave-done="rec-folder-saved"' in box and 'id="rec-folder-saved"' in box
            and results[0] == (200, {"ok": True, "text": "保存了：从下一局开始按这个录", "reload": False})
            and results[1][0] == 400 and results[1][1]["text"].startswith("没保存")
            and results[2] == (200, {"ok": True, "text": "保存了", "reload": True})
            and results[3][0] == 400 and results[3][1]["text"].startswith("没保存")
            and results[4][0] == 400 and results[4][1]["text"].startswith("请写完整的路径")
            and app_settings.get("recording_fps") == 60 and app_settings.get("recording_limit_gb") == 40
            and app_settings.get("recording_dir") is None)
        moved = quick("/settings/recording/folder", {"folder": str(elsewhere)})
        same = quick("/settings/recording/folder", {"folder": str(elsewhere)})
        out[f"保存位置改了就存：换了刷新页面（结果写在'保存位置'那一行），没变不刷新（{moved[1]['text'][:20]}…）"] = (
            moved[0] == 200 and moved[1]["reload"] is True and moved[1]["text"].startswith("保存了")
            and same == (200, {"ok": True, "text": "保存位置没变", "reload": False}) and app_settings.get("recording_dir") == str(elsewhere))
        client.post("/settings/recording/folder", data={"reset": "1", "token": token})
        shutil.rmtree(elsewhere, ignore_errors=True)

        out.update(highlight_settings_checks(client, token))
        out.update(keep_settings_checks(client, token))
        out.update(start_point_checks(client, token))
        out.update(mode_filter_page_checks(client, token))

        box, said = note(client, "/settings/recording", {"on": "0"}, token)
        out[f"关掉：只剩开关，下面写'已关闭'（2026-11-29 用户改的说法，{said}）"] = (
            app_settings.get("recording_enabled") is False and said == "status:已关闭" and "rec-size" not in box)
        app_settings.set_value(panel_recordings.obs_control.STRATEGY_KEY, "obs")
        try:
            obs_off_box = section(client.get("/settings").get_data(as_text=True))
            obs_toggle_form = (re.findall(r'<form[^>]*action="/settings/recording"[^>]*>.*?</form>', obs_off_box, re.S) or [""])[0]
            out["录下每一局开关忙碌态（OBS 策略）：关→开标开启中（不显示检测中）"] = (
                'data-switch-busy="开启中"' in obs_toggle_form and '已关闭</span>' in obs_toggle_form)
        finally:
            app_settings.set_value(panel_recordings.obs_control.STRATEGY_KEY, None)
    finally:
        panel_recordings.EXE_DIR = real_exe_dir
        recorder.find_ffmpeg, obs_engine.probe, panel_recordings._obs_dir = real_find, real_probe, real_dir
    return out


FAKE_OBS = Path("C:/假的/Evo/obs")  # 测试里假装内置 OBS 在这里（obs_engine.probe 也换成假的，不真的启动）


def encoder_check_checks(client, token):
    """设置页检测编码器（2026-11-30 改成问内置 OBS，obs_engine.probe 换成假的）：以前用 ffmpeg 检测记着的结果作废；
    N 卡驱动太旧时（OBS 的日志里写着）写原因、放"重新检测"；重新检测通过了能打开；没有内置 OBS、OBS 启动不了时说清楚。"""
    out = {}
    real_find, real_probe, real_dir = recorder.find_ffmpeg, obs_engine.probe, panel_recordings._obs_dir
    real_gpu_for = obs_engine.gpu_for
    recorder.find_ffmpeg = lambda *_, **__: "ffmpeg.exe"
    panel_recordings._obs_dir = lambda: FAKE_OBS
    obs_engine.gpu_for = lambda monitor, found=None: (0, "N 卡", "nvenc")  # 主显示器接在 N 卡上（OBS 用 N 卡）
    machine = {"driver_ok": False, "started": True, "busy": False}
    asked = []

    def fake_probe(obs_dir, log=print, timeout=None, fresh=False):  # N 卡（驱动新不新看 machine）+ 锐龙核显
        asked.append(fresh)
        if machine["busy"]:
            return {"encoders": [], "driver": None, "started": False, "nvenc": None, "retry": True, "loaded": None, "busy": True}
        if not machine["started"]:
            return {"encoders": [], "driver": None, "started": False}
        if machine["driver_ok"]:
            return {"encoders": ["obs_nvenc_av1_tex", "obs_nvenc_h264_tex", "h264_texture_amf", "obs_x264"],
                    "driver": None, "started": True}
        # 驱动太旧：OBS 不列 N 卡的编码器，只列核显的 AMF（反馈版 #102 那台：RTX 4070 笔记本 + AMD 610M）
        return {"encoders": ["h264_texture_amf", "h265_texture_amf", "obs_x264"], "driver": "570.0", "started": True,
                "nvenc": "outdated_driver"}
    obs_engine.probe = fake_probe
    evo_log, lines = logging.getLogger("evo"), []
    catcher = logging.Handler()
    catcher.emit = lambda record: lines.append((record.levelname, record.getMessage()))
    old_level = evo_log.level
    evo_log.addHandler(catcher)
    evo_log.setLevel(logging.INFO)
    try:
        app_settings.set_value("recording_enabled", False)
        # 以前 Evo 自己用 ffmpeg 检测记下的（version 3，还有 2026-11-28 以前把 N 卡说成 AMD 的）：不算，没开录像时也不检测
        app_settings.set_value(panel_recordings.CHECK_KEY, {"ffmpeg": "ffmpeg.exe", "version": 3, "h264": "h264_amf", "av1": None})
        box = section(client.get("/settings").get_data(as_text=True))
        out["以前用 ffmpeg 检测记着的\"AMD\"不算：设置页不写用 AMD 显卡、开关能点、没开录像时不启动内置 OBS"] = (
            "AMD" not in box and asked == [] and "rec-blocked" not in box)
        box, said = note(client, "/settings/recording", {"on": "1"}, token)
        check = app_settings.get(panel_recordings.CHECK_KEY) or {}
        out[f"打开：问内置 OBS，N 卡驱动太旧（OBS 要 570 以上）、只列出核显的 AMF → 不用 AMF（#102：OBS 在 N 卡上，"
            f"交给核显编码游戏会卡），打不开，说要更新驱动（{said}）"] = (
            said == "alert:无法开启：NVIDIA 显卡驱动太旧，请更新至 570.0 以上，更新以后请点击重新检测"
            and app_settings.get("recording_enabled") is not True and check.get("h264") is None and asked == [True]
            and check.get("skipped") == ["h264_texture_amf", "h265_texture_amf"] and "AMD" not in section(
                client.get("/settings").get_data(as_text=True)))
        said_log = lines[-1] if lines else ("", "")
        out[f"检测不过：evo.log 里写一行，原因、OBS 列出的编码器、N 卡插件说的原因、没用核显的 AMF（{said_log}）"] = (
            said_log[0] == "WARNING" and "内置 OBS" in said_log[1] and "570.0" in said_log[1] and "obs_x264" in said_log[1]
            and "N 卡插件：outdated_driver" in said_log[1] and "没用 h264_texture_amf, h265_texture_amf" in said_log[1])
        blocked = re.findall(r'id="rec-blocked">([^<]*)<', box)
        switch = re.findall(r'<button type="submit" class="switch"[^>]*aria-labelledby="rec-name"[^>]*>', box)
        out[f"开关下面写原因（{blocked}），开关不能点，下面有\"重新检测\"按钮（点了显示\"正在检测…\"）"] = (
            blocked == ["NVIDIA 显卡驱动太旧，请更新至 570.0 以上，更新以后请点击重新检测"]
            and bool(switch) and "disabled" in switch[0]
            and 'action="/settings/recording/recheck"' in box and 'data-busy="正在检测…"' in box and ">重新检测</button>" in box)
        box, said = note(client, "/settings/recording/recheck", {}, token)
        out[f"驱动还没更新就点重新检测：依旧无法使用（{said}），原因和按钮照旧"] = (
            said == "alert:重新检测了一遍，依旧无法使用" and ">重新检测</button>" in box and "570.0" in box)
        machine["driver_ok"] = True  # 玩家更新了驱动
        box, said = note(client, "/settings/recording/recheck", {}, token)
        switch = re.findall(r'<button type="submit" class="switch"[^>]*aria-labelledby="rec-name"[^>]*>', box)
        out[f"更新驱动以后点重新检测：通过，写着用 NVIDIA 显卡（不是核显的 AMD，{said}），原因、按钮不见了，开关能点"] = (
            said == "status:检测通过：这台电脑用 NVIDIA 显卡编码，现在可以正常录制"
            and (app_settings.get(panel_recordings.CHECK_KEY) or {}).get("h264") == "obs_nvenc_h264_tex"
            and "rec-blocked" not in box and "重新检测</button>" not in box and bool(switch) and "disabled" not in switch[0])
        said_log = lines[-1] if lines else ("", "")
        out[f"检测通过：evo.log 里也写一行，每种格式用哪个编码器（{said_log}）"] = said_log == (
            "INFO", "录像：检测显卡硬件编码器（内置 OBS）：H.264 用 obs_nvenc_h264_tex、H.265 用 不能用、AV1 用 obs_nvenc_av1_tex")
        _, said = note(client, "/settings/recording", {"on": "1"}, token)
        out[f"然后就能打开（{said}）"] = said == "status:已开启" and app_settings.get("recording_enabled") is True
        saved_ok = dict(app_settings.get(panel_recordings.CHECK_KEY) or {})
        machine["busy"] = True
        _, busy_recheck = note(client, "/settings/recording/recheck", {}, token)
        after_recheck = app_settings.get(panel_recordings.CHECK_KEY)
        app_settings.set_value("recording_enabled", False)
        _, busy_toggle = note(client, "/settings/recording", {"on": "1"}, token)
        after_toggle = app_settings.get(panel_recordings.CHECK_KEY)
        machine["busy"] = False
        out[f"内置 OBS 被占用（busy）：提示正被占用，且不覆盖设置里原有的检测结果（{busy_recheck} / {busy_toggle}）"] = (
            busy_recheck == f"alert:{panel_recordings.OBS_BUSY}"
            and busy_toggle == f"alert:无法开启：{panel_recordings.OBS_BUSY}"
            and after_recheck == saved_ok and after_toggle == saved_ok
            and app_settings.get("recording_enabled") is not True
        )
        machine["started"] = False  # 内置 OBS 启动不了（被杀毒软件拦了之类）
        app_settings.set_value("recording_enabled", False)
        _, said = note(client, "/settings/recording", {"on": "1"}, token)
        box = section(client.get("/settings").get_data(as_text=True))
        out[f"内置 OBS 启动不了：说清楚（{said}），也有重新检测"] = (
            said == "alert:无法开启：内置 OBS 启动不了，请重新安装 Evo 试试" and ">重新检测</button>" in box)
        panel_recordings._obs_dir = lambda: None  # 安装包里没有内置 OBS（没装全）
        app_settings.set_value("recording_enabled", True)
        box = section(client.get("/settings").get_data(as_text=True))
        app_settings.set_value("recording_enabled", False)
        _, said = note(client, "/settings/recording", {"on": "1"}, token)
        out[f"找不到内置 OBS：开着时写原因、没有重新检测（{re.findall(r'id="rec-blocked">([^<]*)<', box)}），打不开（{said}）"] = (
            panel_recordings.NO_OBS in box and ">重新检测</button>" not in box and said == "alert:无法开启"
            and app_settings.get("recording_enabled") is not True)
    finally:
        evo_log.removeHandler(catcher)
        evo_log.setLevel(old_level)
        recorder.find_ffmpeg, obs_engine.probe, panel_recordings._obs_dir = real_find, real_probe, real_dir
        obs_engine.gpu_for = real_gpu_for
        app_settings.set_value(panel_recordings.CHECK_KEY, None)
        app_settings.set_value("recording_enabled", False)
    return out


def checks(extra=None):
    out = dict(extra or {})
    folder = Path(tempfile.mkdtemp(prefix="evo-recordings-"))
    db = folder / "evo.db"
    conn = storage.connect(db)
    panel_app.app.config["DB"] = str(db)
    client = panel_app.app.test_client()
    token = panel_app.app.config["TOKEN"]
    base = panel_recordings.folder()

    # 没打开录像、也没有录像：导航里照样有"录像"（2026-12-01 用户要的：常驻侧边栏），录像页写试验阶段的提示
    app_settings.set_value("recording_enabled", False)
    raw = client.get("/matches").get_data(as_text=True)
    out["没打开录像、也没有录像：导航里照样有\"录像\"（常驻，在\"战绩\"后面），战绩页不扫录像文件夹"] = (
        nav_labels(raw)[:3] == ["总览", "战绩", "录像"] and panel_recordings.match_links([]) == {})
    out["战绩页为空时也能手动刷新"] = 'aria-label="刷新战绩"' in raw
    raw = client.get("/recordings").get_data(as_text=True)
    out["录像关着、列表为空时也能手动刷新"] = 'aria-label="刷新录像"' in raw
    out["录像页的刷新跟标题在一行（不放进右边那组按钮里，默认窗口里不会单独掉到下一行）"] = re.search(
        r'<div class="rec-head-title">\s*<h2 id="h-rec">.*?</h2>\s*<button[^>]*aria-label="刷新录像"', raw, re.S) is not None
    refresh_tag = (re.findall(r'<button[^>]*aria-label="刷新录像"[^>]*>', raw) or [""])[0]
    out["点了刷新图标转圈（aria-busy，样式是公共的 .refresh-btn），按钮上不写内联 onclick"] = (
        "data-page-refresh" in refresh_tag and "onclick" not in refresh_tag
        and re.search(r'\[data-page-refresh\]"\)\.forEach.*?setAttribute\("aria-busy", "true"\);\s*location\.reload\(\)',
                      raw, re.S) is not None
        and '.refresh-btn[aria-busy="true"] svg' in panel_css())
    intro = text(re.findall(r'<div class="rec-intro">.*?</div>', raw, re.S)[0]) if 'class="rec-intro"' in raw else ""
    want = ("录像功能当前尚处于试验性阶段，如果有录像不稳定的情况，请下载OBS软件之后在设置里选用OBS方案录制、"
            "如果事件识别有问题，请点击反馈页进行反馈！")
    out[f"没开过录像：录像页写试验阶段的提示（用户的原文），'在设置里选用OBS方案'链到录制策略、'反馈页'链到反馈页，"
        f"下面'去设置里打开录像'链到录像那一栏（{intro}）"] = (
        want in intro.replace(" ", "") and '/settings#rec-strategy-form">在设置里选用OBS方案</a>' in raw
        and 'href="/feedback">反馈页</a>' in raw and 'href="/settings#h-video">去设置里打开录像</a>' in raw)
    app_settings.set_value("recording_enabled", True)
    raw = client.get("/recordings").get_data(as_text=True)
    out["打开了录像：导航里\"录像\"在\"战绩\"后面，选中；还没有录像时写说明"] = (
        nav_labels(raw)[:3] == ["总览", "战绩", "录像"] and 'aria-current="page"' in re.findall(
            r'<a href="/recordings"[^>]*>', raw)[0] and "还没有录像" in raw and 'class="rec-intro"' not in raw)

    # 两局录像：新的那局对得上战绩，旧的那局是上次崩了拼回来的（没有 .json）
    first = NOW - timedelta(hours=3)
    second = NOW - timedelta(minutes=30)
    old = make_recording(base, first, "未完成", 0, sidecar=False)
    new = make_recording(base, second, "班加罗尔", 120,
                         events=[{"t": 60, "kind": "knocked"}, {"t": 90, "kind": "dead"}, {"t": 100, "kind": "unknown"},
                                 {"t": 30, "kind": "kill", "kills": 2, "count": 2},
                                 {"t": 45, "kind": "assist", "assists": 1, "count": 1}],
                         outages=[[30, 36]])
    set_size_mib(old, 2)
    set_size_mib(new, 12)
    linked = storage.insert_match(conn, {"player_name": "Me", "ended_at": f"{second + timedelta(seconds=118):%Y-%m-%d %H:%M:%S}",
                                         "placement": 3, "kills": 4, "damage": 1234, "mode": "pubs", "map": "残月",
                                         "legend": "班加罗尔"})
    other = storage.insert_match(conn, {"player_name": "Me", "ended_at": f"{NOW - timedelta(days=2):%Y-%m-%d %H:%M:%S}",
                                        "placement": 9, "legend": "恶灵"})
    app_settings.set_value("recording_enabled", False)
    raw = client.get("/recordings").get_data(as_text=True)
    cards = re.findall(r'<article class="rec-card".*?</article>', raw, re.S)
    out["没打开录像但已经有录像：导航里照样有\"录像\""] = "录像" in nav_labels(raw)
    newest = text(cards[0]) if cards else ""
    out[f"列表：从新到旧两张卡片；新的这张有时长 2:00、传奇、对上的战绩（匹配 · 残月、#3、击杀 4、伤害 1,234）、4 个事件（{newest}）"] = (
        len(cards) == 2 and "2:00" in newest and "班加罗尔" in newest and "匹配 · 残月" in newest and "#3" in newest
        and "击杀 4" in newest and "伤害 1,234" in newest and "4 个事件" in newest)
    oldest = text(cards[1]) if len(cards) > 1 else ""
    out["列表：没有 .json 的（上次崩了拼回来的）标\"未完成\"、写\"没对上战绩\""] = "未完成" in oldest and "没对上战绩" in oldest
    out["列表：缩略图按需加载、先占好位置；上面写共多大、上限 30 GB"] = (
        'loading="lazy"' in cards[0] and 'width="480" height="270"' in cards[0] and "上限" in raw and "30 GB" in raw)
    out["列表卡片：没有片段的两局显示各自占用的 12 MB 和 2 MB，读屏文案也包含大小，顶部合计 14 MB"] = (
        len(cards) == 2 and card_has_size(cards[0], "12 MB") and card_has_size(cards[1], "2 MB")
        and '共 <span class="num">14 MB</span>' in raw)

    rid = f"{new.parent.name}/{new.stem}"
    raw = client.get("/recordings/watch", query_string={"v": rid, "t": "61.5"}).get_data(as_text=True)
    out["播放页顶部：当前整局录像的文件大小是 12 MB"] = (
        re.search(r'<p class="note">[^\n]* · <span class="num">2:00</span> · <span class="num">12 MB</span></p>', raw)
        is not None)
    marks = re.findall(r'<button type="button" class="rec-mark [^"]*"[^>]*>', raw)
    out["播放页：播放器不自动播放、先只读时长；网址带 t= 时从那一刻开始"] = (
        "<video" in raw and "autoplay" not in raw and 'preload="metadata"' in raw and 'data-start="61.5"' in raw)
    out[f"时间轴：认得的事件才标（4 个，按时间），位置按时长算（60 秒在 50%），按钮念得出名字和时刻；一下子两个击杀写'×2'（{marks[:2]}）"] = (
        len(marks) == 4 and "left: 25.000%" in marks[0] and "击杀 ×2，0:30" in marks[0] and "ev-kill" in marks[0]
        and "left: 37.500%" in marks[1] and "助攻，0:45" in marks[1] and "ev-assist" in marks[1]
        and "left: 50.000%" in marks[2] and "倒地，1:00" in marks[2] and "ev-knocked" in marks[2]
        and "left: 75.000%" in marks[3] and "成盒，1:30" in marks[3])
    out["时间轴：断掉的那段（30–36 秒）画出来"] = 'class="rec-gap" style="left: 25.000%; width: 5.000%"' in raw
    events = text("".join(re.findall(r'<ol class="rec-events".*?</ol>', raw, re.S)))
    out[f"事件列表：按时间（{events}）"] = events == "0:30 击杀 ×2 0:45 助攻 1:00 倒地 1:30 成盒"
    out["对上的战绩：名次、击杀、伤害，点了去战绩页展开那一局"] = (
        f'href="/matches?open={linked}"' in raw and "在战绩里看" in raw)
    out["删除要先确认（写着文件名、多大、不能恢复）"] = "data-confirm" in raw and new.name in raw and "不能恢复" in raw
    watched = re.findall(r'sessionStorage\.setItem\("evo-rec-watched", ("[^"]*")\)', raw)
    listed = client.get("/recordings").get_data(as_text=True)
    out["从播放页回录像列表停在原来的地方（2026-12-04）：播放页记下这一局的 id，列表每张卡片带着 id、刚从播放页回来时滚回原位置"] = (
        len(watched) == 1 and json.loads(watched[0]) == rid and f'<li data-group="{html.escape(rid)}">' in listed
        and 'sessionStorage.getItem("evo-rec-watched")' in listed and '"evo-rec-top"' in listed
        and '"/recordings/watch?"' in listed)

    # 挨得很近的事件合成一个标记（11-21 那局：6:21.8 倒地、6:22.1 助攻击倒；2:50.3 击杀、2:50.6 助攻）
    close = make_recording(base, NOW - timedelta(minutes=50), "挨得近", 617, events=[
        {"t": 160.4, "kind": "knock"}, {"t": 170.3, "kind": "kill", "kills": 1, "count": 1},
        {"t": 170.6, "kind": "assist", "assists": 1, "count": 1}, {"t": 381.8, "kind": "knocked"},
        {"t": 382.1, "kind": "assist_knock"}, {"t": 500, "kind": "dead"}])
    raw = client.get("/recordings/watch", query_string={"v": f"{close.parent.name}/{close.stem}"}).get_data(as_text=True)
    marks = re.findall(r'<button type="button" class="rec-mark [^"]*"[^>]*>.*?</button>', raw, re.S)
    groups = [m for m in marks if "rec-mark-group" in m]
    listed = text("".join(re.findall(r'<ol class="rec-events".*?</ol>', raw, re.S)))
    first, second = (groups + ["", ""])[:2]
    opening = second.split(">")[0]  # 第二个标记的 <button ...>：class 里写着画哪个事件
    out[f"挨得很近的（相隔不到时长的 2.4%，这一局约 15 秒）合成一个标记：6 个事件 3 个标记；画最要紧的那个的图标"
        f"（击杀优先于击倒、助攻；倒地优先于助攻击倒），角上写个数、悬停写出全部、点了从第一个开始（{len(marks)} 个）"] = (
        len(marks) == 3 and len(groups) == 2
        and "ev-kill" in first.split(">")[0] and '>3</span>' in first and 'data-t="160.4"' in first
        and "ev-knocked" in opening and "ev-assist-knock" not in opening and '>2</span>' in second
        and 'data-label="6:21 倒地 · 6:22 助攻击倒"' in second and 'data-t="381.8"' in second
        and "2 个事件：倒地 6:21，助攻击倒 6:22" in second)
    out["每个标记、下面列表的每一项都有图标（不只靠颜色分）"] = (
        all(m.count('class="ev-icon"') == 1 for m in marks)
        and raw.count('class="ev-icon"') == len(marks) + 6)
    out[f"下面的事件列表照样一条一条列，助攻击倒有自己的名字（{listed}）"] = (
        listed.count("助攻击倒") == 1 and listed.count(":") == 6 and "6:22 助攻击倒" in listed)
    for extra in (close, close.with_suffix(".json"), close.with_suffix(".jpg")):
        extra.unlink(missing_ok=True)

    # 录完抽帧看出整段全黑（.json 里 black，2026-12-05 方案 D）：列表标"黑屏"，播放页标题旁标、播放器上面说为什么、怎么办
    dark = {}
    for who, embedded in (("内置", True), ("自己的", False)):
        video = make_recording(base, NOW - timedelta(minutes=55 + embedded), f"黑屏{who}", 300)
        meta = json.loads(video.with_suffix(".json").read_text(encoding="utf-8"))
        meta.update({"black": True, "obs": {"embedded": embedded}})
        video.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        dark[who] = video
    listed = client.get("/recordings").get_data(as_text=True)
    black_cards = [c for c in re.findall(r'<article class="rec-card".*?</article>', listed, re.S) if "黑屏" in c]
    page = {who: client.get("/recordings/watch", query_string={"v": f"{v.parent.name}/{v.stem}"}).get_data(as_text=True)
            for who, v in dark.items()}
    note = {who: text("".join(re.findall(r'<div class="banner-warn rec-black-note".*?</div>', raw, re.S)))
            for who, raw in page.items()}
    plain = client.get("/recordings/watch", query_string={"v": rid}).get_data(as_text=True)
    out[f"黑屏的录像：列表卡片缩略图上标'黑屏'（{len(black_cards)} 张），读屏也念'画面是黑的'；有画面的不标"] = (
        len(black_cards) == 2 and all('<span class="rec-tag">黑屏</span>' in c and "，画面是黑的" in c for c in black_cards)
        and "rec-black-note" not in plain and ">黑屏<" not in plain)
    out["录像播放页：离开页面时通过 pagehide 释放 video 解码缓冲"] = (
        'window.addEventListener("pagehide", releaseVideo)' in plain
        and 'video.removeAttribute("src")' in plain)
    out[f"黑屏的播放页：标题旁标'黑屏'，播放器上面一条说明（播放器用 aria-describedby 指着它）。内置 OBS 录的说 Evo 会自动换显卡、"
        f"还黑请去反馈页发日志（{note['内置']}）；玩家自己的 OBS 录的教他看预览、把 OBS 设成节能（{note['自己的']}）"] = (
        all('<span class="rec-tag inline">黑屏</span>' in raw and 'aria-describedby="rec-black-note"' in raw for raw in page.values())
        and "画面是黑的" in note["内置"] and "自动换" in note["内置"] and 'href="/feedback">反馈页</a>' in page["内置"]
        and "预览" in note["自己的"] and "节能" in note["自己的"] and "反馈页" not in note["自己的"])
    for video in dark.values():
        for extra in (video, video.with_suffix(".json"), video.with_suffix(".jpg")):
            extra.unlink(missing_ok=True)

    # 旁边的 .json 是外面的/改坏的数据（不是对象）：录像列表、播放页照样打得开（2026-12-06，以前整页 500）
    broken = []
    for i, content in enumerate(("[1, 2, 3]", '"abc"', "true")):
        video = make_recording(base, NOW - timedelta(minutes=44 + i), f"坏json{i}", 60)
        video.with_suffix(".json").write_text(content, encoding="utf-8")
        broken.append(video)
    listed = client.get("/recordings")
    watched = [client.get("/recordings/watch", query_string={"v": f"{v.parent.name}/{v.stem}"}) for v in broken]
    out[f"旁边的 .json 不是对象（[1,2,3]、\"abc\"、true）：录像列表和播放页照样打开（{listed.status_code}、"
        f"{[r.status_code for r in watched]}）"] = (
        listed.status_code == 200 and all(r.status_code == 200 for r in watched)
        and all(v.name in r.get_data(as_text=True) for v, r in zip(broken, watched)))
    for video in broken:
        for extra in (video, video.with_suffix(".json"), video.with_suffix(".jpg")):
            extra.unlink(missing_ok=True)

    # 高光片段旁边的 .json：from 是 "0.5"、index 是 "abc"（改坏的）。列表把片段归成一张卡片时要排序、
    # 播放页要显示片段的时间，以前两页都 500（highlights.existing 守住了，panel_recordings.load 里的没守）
    import highlights
    full = make_recording(base, NOW - timedelta(minutes=48), "坏片段", 600)
    bad_clips = []
    for name, kind, start, index in (("击杀1", "kill", "0.5", 1), ("击杀2", "kill", 2.0, 2),
                                     ("剪辑1", highlights.EDIT_KIND, 1.0, "abc"), ("剪辑2", highlights.EDIT_KIND, 2.0, 2)):
        clip = make_clip(full, name, index, 1, 0, 10)
        meta = json.loads(clip.with_suffix(".json").read_text(encoding="utf-8"))
        meta["highlight"].update({"kind": kind, "from": start})
        clip.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        bad_clips.append(clip)
    listed = client.get("/recordings")
    watched = [client.get("/recordings/watch", query_string={"v": f"{v.parent.name}/{v.stem}"}) for v in (full, *bad_clips)]
    full_page = watched[0].get_data(as_text=True)
    out[f"高光片段的 .json 里 from 是 \"0.5\"、index 是 \"abc\"：录像列表和播放页照样打开，整局的播放页列出全部 4 段"
        f"（{listed.status_code}、{[r.status_code for r in watched]}）"] = (
        listed.status_code == 200 and all(r.status_code == 200 for r in watched)
        and all(n in full_page for n in ("击杀 1", "击杀 2", "剪辑 1", "剪辑 2")))
    for video in (full, *bad_clips):
        for extra in (video, video.with_suffix(".json"), video.with_suffix(".jpg")):
            extra.unlink(missing_ok=True)

    r = client.get("/recordings/video", query_string={"v": rid}, headers={"Range": "bytes=0-9"})
    out[f"录像文件支持拖动：Range 请求回 206 和那一段（{r.status_code}，{len(r.data)} 字节）"] = (
        r.status_code == 206 and r.data == bytes(range(10)) and r.headers.get("Content-Type", "").startswith("video/mp4"))
    r = client.get("/recordings/thumb", query_string={"v": rid})
    out["缩略图：录像旁边的 .jpg"] = r.status_code == 200 and r.data.startswith(b"\xff\xd8")
    work = base / "_recording" / "x"
    work.mkdir(parents=True, exist_ok=True)
    (work / "part.mp4").write_bytes(b"0")
    outside = folder / "secret.mp4"
    outside.write_bytes(b"0")
    bad = ["../secret", "..\\..\\secret", "_recording/part", "2026-11/../../secret", rid + "/x", ""]
    codes = [client.get("/recordings/video", query_string={"v": b}).status_code for b in bad]
    watch_bad = client.get("/recordings/watch", query_string={"v": "../secret"})
    out[f"网址不能指到录像文件夹以外、分段文件夹里的文件（{codes}）"] = (
        all(c == 404 for c in codes) and watch_bad.status_code == 302)

    raw = client.get("/matches").get_data(as_text=True)
    rows = {int(mid): row for mid, row in re.findall(r'<tr id="m(\d+)"(.*?)</tr>', raw, re.S)}  # 每一局那一行
    link = re.findall(r'class="rec-link" href="([^"]+)"', rows.get(linked, ""))
    out["战绩页：有录像的局多一个\"看录像\"按钮，指到那个录像；没录像的局没有"] = (
        len(link) == 1 and link[0].startswith("/recordings/watch?v=") and "rec-link" not in rows.get(other, "-")
        and "看第" in rows.get(linked, ""))

    out.update(settings_checks(client, token, base))
    out.update(encoder_check_checks(client, token))
    out.update(clip_checks(client, token, base, conn))
    out.update(edit_page_checks(client, token, base))
    out.update(clip_folder_checks(client, token, base))
    out.update(show_checks(client, token, base))
    out.update(bulk_delete_checks(client, token, base))
    out.update(favorite_checks(client, token, base))
    out.update(filter_and_export_checks(client, token, base, conn))
    out.update(filter_delete_protect_checks(client, token, conn))
    out.update(filter_checks(client, token, base))
    out.update(filter_match_checks(client, token, base, conn))
    out.update(filter_back_checks(client, token, base))
    out.update(right_click_checks(client, token, base))
    out.update(range_delete_checks(client, token, base, conn))

    r = client.post("/recordings/delete", data={"v": rid})
    still = new.exists()
    r = client.post("/recordings/delete", data={"v": rid, "token": token})
    out["删除：没有口令不让删；有口令时 MP4、.json、.jpg 一起删，回到列表"] = (
        still and r.status_code == 302 and r.headers["Location"].endswith("/recordings") and not new.exists()
        and not new.with_suffix(".json").exists() and not new.with_suffix(".jpg").exists() and old.exists())

    # 战绩页翻到后面几页看录像再切回（2026-12-04）：补足超过一页的对局，让三天前的那一局落到第 2 页
    older = storage.insert_match(conn, {"player_name": "Me", "ended_at": f"{NOW - timedelta(days=3):%Y-%m-%d %H:%M:%S}",
                                        "placement": 5, "kills": 3, "damage": 900, "mode": "ranked", "legend": "恶灵"})
    for i in range(panel_matches.PER_PAGE + 2):
        stamp = NOW - timedelta(minutes=1 + i)
        storage.insert_match(conn, {"player_name": "Me", "ended_at": f"{stamp:%Y-%m-%d %H:%M:%S}",
                                    "placement": 10, "mode": "ranked", "legend": "班加罗尔"})
    idx = storage.match_index(conn, older)
    want_page = (idx // panel_matches.PER_PAGE + 1) if idx is not None else 0
    opened_old = client.get("/matches", query_string={"open": str(older)}).get_data(as_text=True)
    explicit_p1 = client.get("/matches", query_string={"open": str(older), "page": "1"}).get_data(as_text=True)
    out[f"战绩页：/matches?open= 指向后面页的对局时自动跳到第 {want_page} 页并展开、保留页码（不再跳回第一页）"] = (
        want_page >= 2 and storage.match_index(conn, 999999) is None
        and storage.match_index(conn, older, legend="班加罗尔") is None
        and f'id="m{older}"' in opened_old and f'aria-expanded="true" aria-label="收起第 {older} 号对局的队友"' in opened_old
        and f"当前显示 {(want_page - 1) * panel_matches.PER_PAGE + 1}–" in opened_old
        and f"page={want_page}" in opened_old and f"page={want_page - 1}" in opened_old
        and f'id="m{older}"' not in explicit_p1 and "当前显示 1–20" in explicit_p1
        and '"evo-matches-back"' in opened_old and '"/recordings/watch?"' in opened_old)
    conn.close()
    return report(out)


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
