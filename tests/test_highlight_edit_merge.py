"""高光片段二次剪辑与同局无损合并契约测试。

覆盖：
- 只录高光模式下整局删除后，对单个高光片段执行 highlights.save_edit() 的目录、编号防冲突、对局血缘、事件重映射与免清理保护
- highlights.merge_clips() 同局多段无损合并（含高光与剪辑混拼）、音轨标题透传、事件/中断时间戳累加映射与异常清理
- 播放页高光片段的快速剪辑入口（data-clip / suggested=[]）、合并交互元素与 POST /recordings/merge 权限/边界校验
"""

import html
import json
import re
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

import _bootstrap  # noqa: F401
from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import highlights
import panel_app
import panel_recordings
import recorder

NOW = datetime(2026, 12, 19, 12, 0, 0)


def _write_clip(base, full_stem, month_dir, suffix_name, *, kind="kill", index=1, start=10.0, end=25.0,
                duration=15.0, of_duration=300.0, started=NOW, events=None, outages=None,
                encoder="h264_nvenc", size=(1920, 1080), codec="h264", fps=60, tracks=None,
                account_id=None, in_month=False):
    out_dir = (base / month_dir) if in_month else (base / highlights.HIGHLIGHT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    clip = out_dir / f"{full_stem}_{suffix_name}.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x01" * 1024)
    hl = {
        "of": f"{full_stem}.mp4",
        "name": suffix_name,
        "kind": kind,
        "index": index,
        "from": start,
        "to": end,
        "of_duration": of_duration,
    }
    if not in_month:
        hl["of_dir"] = month_dir
    if kind == highlights.EDIT_KIND:
        hl["pieces"] = [[start, end]]
    meta = {
        "version": 1,
        "video": clip.name,
        "highlight": hl,
        "started": started.isoformat(timespec="seconds"),
        "ended": (started + timedelta(seconds=of_duration)).isoformat(timespec="seconds"),
        "first_frame": 0.4,
        "duration": duration,
        "match": {"legend": "恶灵", "mode": "排位", "map": "残月"},
        "events": events if events is not None else [{"t": 5.0, "kind": "kill", "kills": 1, "count": 1}],
        "outages": outages if outages is not None else [],
        "options": {"codec": codec, "fps": fps},
        "encoder": encoder,
        "size": list(size),
        "audio": {"tracks": tracks if tracks is not None else ["游戏声音", "麦克风"]},
    }
    if account_id is not None:
        meta["account"] = {"id": account_id}
    clip.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return clip


def _fake_ffmpeg_runner(calls, *, fail_concat=False):
    def fake_run(ffmpeg, args, timeout=300, cwd=None):
        calls.append({"args": list(args), "cwd": cwd})
        out = Path(args[-1])
        if "-f" in args and "concat" in args:
            if fail_concat:
                out.write_bytes(b"broken")
                return 1, "Non-monotonous DTS in output stream\nInvalid data found when processing input"
            out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x02" * 2048)
            return 0, ""
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x03" * 512)
        return 0, ""
    return fake_run


def save_edit_clip_checks():
    """只录高光模式下整局已删除：高光片段二次裁剪写入 highlights/、防编号冲突、保留血缘与免清理保护。"""
    out = {}
    with tempfile.TemporaryDirectory(prefix="evo-clip-edit-") as td:
        base = Path(td)
        month = "2026-12"
        stem = "2026-12-19_120000_排位_恶灵"
        clip = _write_clip(
            base, stem, month, "击杀1", duration=20.0, of_duration=420.0,
            events=[{"t": 4.0, "kind": "knock"}, {"t": 11.5, "kind": "kill", "kills": 1, "count": 1}],
            outages=[[6.0, 7.5]],
        )
        # 故意在旧月份目录放一个已有的 剪辑1，验证编号扫描两处并自动递增为 剪辑2
        _write_clip(base, stem, month, "剪辑1", kind=highlights.EDIT_KIND, index=1, in_month=True)
        full = base / month / f"{stem}.mp4"
        assert not full.exists()

        calls = []
        with (mock.patch.object(highlights, "keyframes", return_value=[0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0, 16.0, 18.0]),
              mock.patch.object(recorder, "run_ffmpeg", side_effect=_fake_ffmpeg_runner(calls)),
              mock.patch.object(recorder, "mp4_duration", return_value=None),
              mock.patch.object(recorder, "make_thumbnail", return_value=True)):
            try:
                edited = highlights.save_edit("ffmpeg", clip, [[3.2, 13.0]], log=lambda _: None)
                err = None
            except Exception as e:
                edited, err = None, e

        out[f"只录高光片段二次裁剪成功且写入 highlights 目录、避开旧目录 剪辑1 命名为 剪辑2（err={err}）"] = (
            edited is not None
            and edited.parent == base / highlights.HIGHLIGHT_DIR
            and edited.name == f"{stem}_剪辑2.mp4"
            and edited.is_file()
            and not list(edited.parent.glob("*.part"))
        )
        if edited is not None:
            meta = highlights.read_meta(edited) or {}
            hl = meta.get("highlight") or {}
            ev_t = {e["kind"]: e["t"] for e in meta.get("events") or []}
            out["二次裁剪 sidecar 保留原对局 of/of_dir/of_duration/started/ended/match/first_frame 与 kind=edit"] = (
                hl.get("of") == f"{stem}.mp4"
                and hl.get("of_dir") == month
                and hl.get("kind") == highlights.EDIT_KIND
                and hl.get("index") == 2
                and hl.get("of_duration") == 420.0
                and meta.get("started") == NOW.isoformat(timespec="seconds")
                and meta.get("ended") == (NOW + timedelta(seconds=420.0)).isoformat(timespec="seconds")
                and (meta.get("match") or {}).get("legend") == "恶灵"
                and meta.get("first_frame") == 0.4
            )
            # 起点 3.2 吸附到关键帧 2.0：knock(4.0)->2.0, kill(11.5)->9.5, outage([6.0,7.5])->[4.0,5.5]
            out[f"二次裁剪事件与中断时间戳按吸附起点重映射（events={ev_t}, outages={meta.get('outages')}）"] = (
                ev_t == {"knock": 2.0, "kill": 9.5} and meta.get("outages") == [[4.0, 5.5]]
            )
            loaded = panel_recordings.load(edited)
            out["二次裁剪被 recorder.kept() 保护且 panel_recordings.load() 正确归属原对局分组"] = (
                recorder.kept(edited) is True
                and loaded["group"] == f"{month}/{stem}"
                and loaded["clip"] is not None
                and loaded["clip"]["edit"] is True
            )
    return out


def merge_clips_engine_checks():
    """highlights.merge_clips() 同局无损合并、音轨保留、事件/中断累加映射与错误校验。"""
    out = {}
    if not hasattr(highlights, "merge_clips"):
        return {"highlights.merge_clips 存在": False}
    with tempfile.TemporaryDirectory(prefix="evo-clip-merge-") as td:
        base = Path(td)
        month = "2026-12"
        stem = "2026-12-19_130000_排位_恶灵"
        c1 = _write_clip(
            base, stem, month, "击杀1", index=1, duration=12.0, of_duration=500.0,
            events=[{"t": 3.0, "kind": "knock"}, {"t": 8.5, "kind": "kill"}],
            outages=[[1.0, 2.0]],
        )
        c2 = _write_clip(
            base, stem, month, "剪辑1", kind=highlights.EDIT_KIND, index=1, duration=8.0, of_duration=500.0,
            events=[{"t": 2.5, "kind": "champion"}],
            outages=[[5.0, 6.5]],
        )
        other_match = _write_clip(base, "2026-12-19_140000_排位_恶灵", month, "击杀1", duration=10.0)
        bad_codec = _write_clip(base, stem, month, "击杀2", index=2, duration=10.0, encoder="av1_nvenc", codec="av1")

        calls = []
        concat_text = {}

        def run_capture(ffmpeg, args, timeout=300, cwd=None):
            if cwd and (Path(cwd) / "list.txt").is_file():
                concat_text["body"] = (Path(cwd) / "list.txt").read_text(encoding="utf-8")
            return _fake_ffmpeg_runner(calls)(ffmpeg, args, timeout=timeout, cwd=cwd)

        durations = {c1.resolve(): 12.0, c2.resolve(): 8.0}
        with (mock.patch.object(recorder, "run_ffmpeg", side_effect=run_capture),
              mock.patch.object(recorder, "mp4_duration", side_effect=lambda p: durations.get(Path(p).resolve())),
              mock.patch.object(recorder, "make_thumbnail", return_value=True)):
            merged = highlights.merge_clips("ffmpeg", [c1, c2], log=lambda _: None)

        meta = highlights.read_meta(merged) or {}
        hl = meta.get("highlight") or {}
        ff_args = calls[-1]["args"] if calls else []
        out["merge_clips 使用 ffconcat 无损拼接并透传多音轨标题，编号递增为 剪辑2"] = (
            merged.parent == base / highlights.HIGHLIGHT_DIR
            and merged.name == f"{stem}_剪辑2.mp4"
            and "-f" in ff_args and "concat" in ff_args and "-safe" in ff_args and "-c" in ff_args and "copy" in ff_args
            and "title=游戏声音" in ff_args and "title=麦克风" in ff_args
            and "ffconcat version 1.0" in concat_text.get("body", "")
            and c1.name in concat_text.get("body", "") and c2.name in concat_text.get("body", "")
        )
        ev_map = [(e["kind"], e["t"]) for e in meta.get("events") or []]
        out[f"merge_clips 按各段实际时长累加映射 events 与 outages，保留对局血缘与免清理保护（events={ev_map}）"] = (
            ev_map == [("knock", 3.0), ("kill", 8.5), ("champion", 14.5)]
            and meta.get("outages") == [[1.0, 2.0], [17.0, 18.5]]
            and hl.get("of") == f"{stem}.mp4"
            and hl.get("of_dir") == month
            and hl.get("kind") == highlights.EDIT_KIND
            and hl.get("index") == 2
            and hl.get("of_duration") == 500.0
            and len(hl.get("pieces") or []) == 2
            and recorder.kept(merged) is True
        )

        # 错误边界：不足 2 段、超过上限、跨对局、编码参数不一致、ffmpeg 失败不残留 .part
        errs = {}
        for label, vids in [
            ("one", [c1]),
            ("too_many", [c1] * (highlights.EDIT_MAX_PIECES + 1)),
            ("cross_match", [c1, other_match]),
            ("incompatible", [c1, bad_codec]),
        ]:
            try:
                highlights.merge_clips("ffmpeg", vids, log=lambda _: None)
                errs[label] = None
            except highlights.HighlightError as e:
                errs[label] = str(e)
        out[f"merge_clips 拦截不足 2 段/超上限/跨对局/编码不兼容（{errs}）"] = all(errs.values())

        fail_err = None
        with (mock.patch.object(recorder, "run_ffmpeg", side_effect=_fake_ffmpeg_runner([], fail_concat=True)),
              mock.patch.object(recorder, "mp4_duration", side_effect=lambda p: durations.get(Path(p).resolve()))):
            try:
                highlights.merge_clips("ffmpeg", [c1, c2], log=lambda _: None)
            except highlights.HighlightError as e:
                fail_err = str(e)
        out["merge_clips ffmpeg 拼接失败抛出中文错误且清理 .part 文件"] = (
            bool(fail_err)
            and not list((base / highlights.HIGHLIGHT_DIR).glob("*.part"))
            and not (base / highlights.HIGHLIGHT_DIR / f"{stem}_剪辑3.mp4").exists()
        )
    return out


def watch_and_merge_route_checks():
    """播放页高光快速剪辑、合并按钮与 POST /recordings/merge 路由契约检查。"""
    out = {}
    with tempfile.TemporaryDirectory(prefix="evo-watch-merge-") as td:
        base = Path(td)
        month = "2026-12"
        stem = "2026-12-19_150000_排位_恶灵"
        other_stem = "2026-12-19_160000_排位_恶灵"
        c1 = _write_clip(base, stem, month, "击杀1", index=1, duration=14.0, account_id=1)
        c2 = _write_clip(base, stem, month, "击杀2", index=2, duration=11.0, account_id=1)
        other_match = _write_clip(base, other_stem, month, "击杀1", index=1, duration=10.0, account_id=1)
        other_acct = _write_clip(base, stem, month, "击杀3", index=3, duration=9.0, account_id=2)
        c1_id = f"{highlights.HIGHLIGHT_DIR}/{c1.stem}"
        c2_id = f"{highlights.HIGHLIGHT_DIR}/{c2.stem}"
        other_match_id = f"{highlights.HIGHLIGHT_DIR}/{other_match.stem}"
        other_acct_id = f"{highlights.HIGHLIGHT_DIR}/{other_acct.stem}"

        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]
        with mock.patch.object(panel_recordings, "folder", return_value=base):
            # 1. 只录高光片段播放页：快速剪辑可用（data-clip="1"、suggested=[]）、高光区域带合并入口
            raw = client.get("/recordings/watch", query_string={"v": c1_id}).get_data(as_text=True)
            panel = (re.findall(r'<section class="rec-edit" id="rec-edit".*?</section>', raw, re.S) or [""])[0]
            suggested = json.loads(html.unescape((re.findall(r'data-suggested="([^"]*)"', panel) or ["null"])[0]))
            out["只录高光片段播放页展示快速剪辑面板，data-clip=1 且 suggested 为空（无重复高光建议按钮）"] = (
                'id="rec-edit-toggle"' in raw
                and 'id="rec-lane"' in raw
                and 'data-clip="1"' in panel
                and suggested == []
                and 'id="rec-edit-suggest"' not in panel
                and '整段' in raw
            )
            out["同局有 2 段及以上片段时，播放页高光区域展示合并片段按钮与合并操作栏"] = (
                'id="rec-merge-toggle"' in raw
                and 'id="rec-merge-bar"' in raw
                and 'id="rec-merge-submit"' in raw
                and 'data-merge-action="/recordings/merge' in raw
            )

            # 2. 仅 1 段片段的对局不显示合并片段按钮
            raw_one = client.get("/recordings/watch", query_string={"v": other_match_id}).get_data(as_text=True)
            out["同局仅 1 段片段时不展示合并片段按钮"] = 'id="rec-merge-toggle"' not in raw_one

            # 3. POST /recordings/merge：CSRF、数量边界、路径穿越、跨对局、跨账号越权
            r_csrf = client.post("/recordings/merge", data={"clips": json.dumps([c1_id, c2_id])},
                                 headers={"X-Evo-Fetch": "1"})
            r_short = client.post("/recordings/merge", data={"token": token, "clips": json.dumps([c1_id])},
                                  headers={"X-Evo-Fetch": "1"})
            r_many = client.post("/recordings/merge",
                                 data={"token": token, "clips": json.dumps([c1_id] * (highlights.EDIT_MAX_PIECES + 1))},
                                 headers={"X-Evo-Fetch": "1"})
            r_trav = client.post("/recordings/merge",
                                 data={"token": token, "clips": json.dumps([c1_id, "../secret"])},
                                 headers={"X-Evo-Fetch": "1"})
            with mock.patch.object(panel_recordings, "_ffmpeg", return_value="ffmpeg"):
                r_cross = client.post("/recordings/merge",
                                      data={"token": token, "clips": json.dumps([c1_id, other_match_id])},
                                      headers={"X-Evo-Fetch": "1"})
            out["POST /recordings/merge 校验 CSRF、数量边界（400）、路径穿越（404）与跨对局（400）"] = (
                r_csrf.status_code != 200
                and r_short.status_code == 400 and (r_short.get_json() or {}).get("ok") is False
                and r_many.status_code == 400 and (r_many.get_json() or {}).get("ok") is False
                and r_trav.status_code == 404 and (r_trav.get_json() or {}).get("ok") is False
                and r_cross.status_code == 400 and (r_cross.get_json() or {}).get("ok") is False
            )

            # 4. 越权拦截：_recording_visible 返回 False 时拒绝合并（HTTP 404）
            with mock.patch.object(panel_recordings, "_recording_visible", side_effect=lambda p: Path(p).resolve() != other_acct.resolve()):
                r_unauth = client.post("/recordings/merge",
                                       data={"token": token, "clips": json.dumps([c1_id, other_acct_id])},
                                       headers={"X-Evo-Fetch": "1"})
            out["POST /recordings/merge 拦截无权限账号录像（HTTP 404）"] = (
                r_unauth.status_code == 404 and (r_unauth.get_json() or {}).get("ok") is False
            )

            # 5. 正常合并：返回与 /recordings/edit 一致的 JSON 并跳转新视频播放页
            calls = []
            with (mock.patch.object(panel_recordings, "_ffmpeg", return_value="ffmpeg"),
                  mock.patch.object(recorder, "run_ffmpeg", side_effect=_fake_ffmpeg_runner(calls)),
                  mock.patch.object(recorder, "mp4_duration", return_value=25.0),
                  mock.patch.object(recorder, "make_thumbnail", return_value=True)):
                r_ok = client.post("/recordings/merge",
                                   data={"token": token, "clips": json.dumps([c2_id, c1_id])},
                                   headers={"X-Evo-Fetch": "1"})
                data = r_ok.get_json() or {}
                merged_id = f"{highlights.HIGHLIGHT_DIR}/{stem}_剪辑1"
                watch_new = client.get(data.get("url", "/")).get_data(as_text=True) if data.get("ok") else ""
            out[f"POST /recordings/merge 成功返回新剪辑播放页并在播放页提示合并完成（{data}）"] = (
                r_ok.status_code == 200
                and data.get("ok") is True
                and unquote(data.get("url", "")).endswith("v=" + merged_id)
                and 'role="status">合并好了：2 段接成一个视频' in watch_new
            )
    return out


def main():
    print("高光片段二次剪辑与同局无损合并")
    checks = {}
    checks.update(save_edit_clip_checks())
    checks.update(merge_clips_engine_checks())
    checks.update(watch_and_merge_route_checks())
    return report(checks)


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
