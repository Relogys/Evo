"""录像按游戏账号隔离 删号转未归属 损坏 sidecar 保护 未归属直达路由与单文件快路径测试"""

import json
import os
import re
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "code"))
sys.path.insert(0, str(ROOT / "tests"))

from fake_game import report  # 先设临时数据目录 不碰真实 data

import app_settings
import game_accounts
import highlights
import match_recording
import panel_app
import panel_recordings
import paths
import platform_account
import recorder
import recording_accounts
import storage


def _ident(platform, raw_id, persona=None):
    return platform_account.PlatformIdentity(
        platform=platform,
        identity_key=platform_account.hash_identity(platform, raw_id),
        persona_hint=persona,
        source="test",
    )


def _make_video(base, started, label, *, duration=300, account=None, size=2048, make_thumb=False):
    month = base / started.strftime("%Y-%m")
    month.mkdir(parents=True, exist_ok=True)
    video = month / f"{started:%Y-%m-%d_%H%M%S}_{label}.mp4"
    video.write_bytes(b"\x00" * size)
    if make_thumb:
        video.with_suffix(".jpg").write_bytes(b"\xff\xd8\xff\xd9")
    match_meta = {"legend": "恶灵"}
    if account is not None:
        match_meta["account"] = account
    meta = {
        "version": 1,
        "video": video.name,
        "started": started.isoformat(timespec="seconds"),
        "ended": (started + timedelta(seconds=duration)).isoformat(timespec="seconds"),
        "duration": duration,
        "first_frame": 0.0,
        "match": match_meta,
        "events": [{"t": 60.0, "kind": "kill", "count": 1}],
    }
    recorder.write_sidecar(video, meta)
    return video


def _make_clip(full, started, name="击杀1", *, account=None):
    hl_dir = full.parent.parent / "highlights"
    hl_dir.mkdir(parents=True, exist_ok=True)
    clip = hl_dir / f"{full.stem}_{name}.mp4"
    clip.write_bytes(b"\x00" * 512)
    match_meta = {"legend": "恶灵"}
    if account is not None:
        match_meta["account"] = account
    meta = {
        "version": 1,
        "video": clip.name,
        "started": started.isoformat(timespec="seconds"),
        "ended": (started + timedelta(seconds=20)).isoformat(timespec="seconds"),
        "duration": 20.0,
        "match": match_meta,
        "events": [{"t": 5.0, "kind": "kill", "count": 1}],
        "highlight": {
            "of": full.name,
            "of_dir": full.parent.name,
            "of_duration": 300.0,
            "name": name,
            "from": 50.0,
            "to": 70.0,
            "index": 1,
        },
    }
    recorder.write_sidecar(clip, meta)
    return clip


def _group_id(video):
    return f"{video.parent.name}/{video.stem}"


def main():
    print("录像按游戏账号隔离与归属认领")
    out = {}
    folder = paths.DATA_DIR / "rec-accounts-tests"
    rec_dir = folder / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    db_a = folder / "evo_person_a.db"
    db_b = folder / "evo_person_b.db"

    steam_1 = _ident("steam", "76561198000010001", "Twin")
    steam_2 = _ident("steam", "76561198000010002", "Twin")
    ea_1 = _ident("ea", "1000000010003", "TwinEA")

    with closing(storage.connect(db_a)) as conn:
        acct_1 = game_accounts.resolve_platform_account(conn, steam_1, player_name="Twin")
        acct_2 = game_accounts.resolve_platform_account(conn, steam_2, player_name="Twin")
        acct_ea = game_accounts.resolve_platform_account(conn, ea_1, player_name="TwinEA")
        storage.insert_match(conn, {
            "started_at": "2026-12-10 18:00:00",
            "ended_at": "2026-12-10 18:05:00",
            "player_name": "Twin",
            "account_id": acct_1,
            "mode": "ranked",
            "map": "世界边缘",
            "legend": "恶灵",
            "placement": 1,
            "kills": 6,
            "damage": 1800,
        })
        storage.insert_match(conn, {
            "started_at": "2026-12-10 19:00:00",
            "ended_at": "2026-12-10 19:05:00",
            "player_name": "Twin",
            "account_id": acct_2,
            "mode": "ranked",
            "map": "奥林匹斯",
            "legend": "寻血猎犬",
            "placement": 5,
            "kills": 2,
            "damage": 700,
        })

    meta_1 = recording_accounts.build_account_meta(acct_1, identity=steam_1, player_name="Twin", db_name=db_a.name)
    meta_2 = recording_accounts.build_account_meta(acct_2, identity=steam_2, player_name="Twin", db_name=db_a.name)
    meta_ea = recording_accounts.build_account_meta(acct_ea, identity=ea_1, player_name="TwinEA", db_name=db_a.name)

    vid_1 = _make_video(rec_dir, datetime(2026, 12, 10, 17, 0, 0), "A1", account=meta_1, make_thumb=True)
    vid_2 = _make_video(rec_dir, datetime(2026, 12, 10, 17, 30, 0), "A2", account=meta_2, make_thumb=True)
    vid_ea = _make_video(rec_dir, datetime(2026, 12, 10, 17, 45, 0), "EA", account=meta_ea, make_thumb=True)
    vid_legacy = _make_video(rec_dir, datetime(2026, 12, 10, 18, 0, 0), "LegacyA1", account=None, make_thumb=True)
    vid_unowned = _make_video(rec_dir, datetime(2026, 12, 10, 20, 0, 0), "Unowned", account=None, make_thumb=True)
    clip_unowned = _make_clip(vid_unowned, datetime(2026, 12, 10, 20, 0, 0), "击杀1", account=None)
    # 损坏的 sidecar 文件 认领必须跳过绝不覆写
    vid_corrupt = _make_video(rec_dir, datetime(2026, 12, 10, 20, 10, 0), "Corrupt", account=None, make_thumb=True)
    corrupt_json = vid_corrupt.with_suffix(".json")
    recorder.set_hidden(corrupt_json, False)
    corrupt_json.write_text("{not valid json", encoding="utf-8")

    app_settings.set_value("recording_dir", str(rec_dir))
    app_settings.set_value("recording_enabled", True)

    with patch.dict(panel_app.app.config, {"DB": db_a}):
        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]

        def select(acct):
            return client.post("/account", data={"token": token, "account": str(acct), "next": "/recordings"},
                               follow_redirects=True).text

        html_1 = select(acct_1)
        html_2 = select(acct_2)
        out["同名双 Steam 账号录像严格隔离 历史录像自动通过战绩归属 未归属录像不串入具体账号"] = (
            _group_id(vid_1) in html_1
            and _group_id(vid_legacy) in html_1
            and _group_id(vid_2) not in html_1
            and _group_id(vid_unowned) not in html_1
            and _group_id(vid_2) in html_2
            and _group_id(vid_1) not in html_2
            and _group_id(vid_legacy) not in html_2
            and _group_id(vid_unowned) not in html_2
            and "未归属录像" in html_1
            and "data-evo-confirm=" in html_1
        )

        # 未归属录像在选中具体账号时直达路由 watch video thumb 必须放行 便于 unowned 视图观看
        select(acct_2)
        unowned_watch = client.get(f"/recordings/watch?v={_group_id(vid_unowned)}")
        unowned_vid = client.get(f"/recordings/video?v={_group_id(vid_unowned)}")
        unowned_thumb = client.get(f"/recordings/thumb?v={_group_id(vid_unowned)}")
        out["选中具体账号时未归属录像在 watch video thumb 直达路由放行"] = (
            unowned_watch.status_code == 200
            and unowned_vid.status_code == 200
            and unowned_thumb.status_code == 200
        )

        # 缩略图与视频流走单文件快路径 绝不触发 entries 全目录扫描
        with patch.object(panel_recordings, "entries", side_effect=AssertionError("不应全目录扫描")):
            fast_thumb = client.get(f"/recordings/thumb?v={_group_id(vid_2)}")
            fast_video = client.get(f"/recordings/video?v={_group_id(vid_2)}")
            fast_deny = client.get(f"/recordings/thumb?v={_group_id(vid_1)}")
        out["缩略图和视频流单文件快路径不扫全目录 且他号视频仍返回 404"] = (
            fast_thumb.status_code == 200 and fast_video.status_code == 200 and fast_deny.status_code == 404
        )

        select(acct_1)
        exp = client.get("/recordings/export")
        payload = json.loads(exp.get_data(as_text=True))
        raw_exp = exp.get_data(as_text=True)
        out["导出 JSON 遵守游戏账号隔离 绝不泄露原始 Steam EA ID 与本机路径"] = (
            exp.status_code == 200
            and {r["group"] for r in payload["recordings"]} == {_group_id(vid_1), _group_id(vid_legacy)}
            and "76561198000010001" not in raw_exp
            and "1000000010003" not in raw_exp
            and str(rec_dir) not in raw_exp
        )

        dry = client.post("/recordings/delete-range", data={
            "token": token, "from": "2026-12-10", "to": "2026-12-10", "dry": "1",
        }, headers={"X-Evo-Fetch": "1"}).get_json()
        out["按日期清理仅作用于当前游戏账号 不误删其他账号录像"] = (
            set(dry["ids"]) == {_group_id(vid_1), _group_id(vid_legacy)}
            and _group_id(vid_2) not in dry["ids"]
        )

        select(acct_2)
        by_id_video = client.get(f"/recordings/video?v={_group_id(vid_1)}")
        client.post("/recordings/delete-many", data={"token": token, "g": _group_id(vid_1)})
        out["按 ID 直达录像按当前账号复核 他号视频 404 且批量删除不越界删"] = (
            by_id_video.status_code == 404 and vid_1.is_file()
        )

        # 收藏：录像页的星标、星标以后的快捷按钮、战绩页的星标，都只动当前账号的
        def star(url, **fields):
            return client.post(url, data={"token": token, "favorite": "1", **fields}).status_code

        def starred():
            with closing(storage.connect(db_a)) as conn:
                return storage.get_match(conn, 1)["favorite"]

        star("/recordings/favorite", g=_group_id(vid_legacy))
        refused = [recorder.is_favorite(vid_legacy), star("/matches/1/favorite"), starred()]
        recorder.set_favorite(vid_legacy, True)
        refused += [star("/recordings/favorite/match", g=_group_id(vid_legacy), match_id=1), starred()]
        recorder.set_favorite(vid_legacy, False)
        select(acct_1)
        star("/recordings/favorite", g=_group_id(vid_legacy))
        note = "同时收藏战绩" in client.get("/recordings").text
        linked = star("/recordings/favorite/match", g=_group_id(vid_legacy), match_id=1)
        out["收藏只动当前账号：他号的录像、战绩收藏不了，自己的照常、出快捷提示"] = (
            refused == [False, 404, 0, 404, 0]
            and recorder.is_favorite(vid_legacy) and note and linked == 204 and starred() == 1)
        unowned = [re.findall(r"(\d+)</strong> 局未归属录像", client.get(f"/recordings{more}").text) for more in ("", "?favorites=1")]
        out["只看收藏时，未归属横幅写的局数和「一键认领全部」会认领的一样多"] = len(unowned[0]) == 1 and unowned[0] == unowned[1]
        recorder.set_favorite(vid_legacy, False)
        select(acct_2)

        # 空 g 参数不能退化成一键认领全部
        empty_g = client.post("/recordings/claim-unowned", data={
            "token": token, "account": str(acct_1), "g": "", "next": "/recordings?unowned=1",
        }, follow_redirects=True).text
        still_unowned_check = client.get("/recordings?unowned=1").text
        out["录像认领传入空 g 参数时拒绝不退化为认领全部"] = (
            "没有待认领" in empty_g and _group_id(vid_unowned) in still_unowned_check
        )

        # 认领时目录写失败返回友好错误提示 不抛 500
        with patch.object(recording_accounts, "claim_groups", side_effect=OSError("disk busy")):
            err_resp = client.post("/recordings/claim-unowned", data={
                "token": token, "account": str(acct_2), "next": "/recordings?unowned=1",
            }, follow_redirects=True)
        out["认领录像遇 OSError 返回友好错误提示不 500"] = (
            err_resp.status_code == 200 and "认领未归属录像失败" in err_resp.text
        )

        # 未归属视图与一键认领 损坏的 .json 必须跳过且原内容不覆写
        unowned_html = client.get("/recordings?unowned=1").text
        denied = client.post("/recordings/claim-unowned", data={"account": str(acct_2)})
        forged = client.post("/recordings/claim-unowned", data={
            "token": token, "account": str(acct_2), "g": _group_id(vid_1), "next": "/recordings?unowned=1",
        })
        claimed = client.post("/recordings/claim-unowned", data={
            "token": token, "account": str(acct_2), "next": "/recordings",
        }, follow_redirects=True)
        html_2_after = select(acct_2)
        side_full = recording_accounts.extract_sidecar_account(highlights.read_meta(vid_unowned))
        side_clip = recording_accounts.extract_sidecar_account(highlights.read_meta(clip_unowned))
        corrupt_intact = corrupt_json.read_text(encoding="utf-8") == "{not valid json"
        out["未归属录像可认领连同高光 sidecar 拒绝越权认领且不覆写已损坏 json"] = (
            _group_id(vid_unowned) in unowned_html
            and _group_id(vid_1) not in unowned_html
            and denied.status_code == 403
            and forged.status_code == 302
            and recording_accounts.extract_sidecar_account(highlights.read_meta(vid_1))["identity_short"] == steam_1.identity_key.split(":", 1)[1][:12]
            and "identity_key" not in recording_accounts.extract_sidecar_account(highlights.read_meta(vid_1))
            and claimed.status_code == 200
            and _group_id(vid_unowned) in html_2_after
            and side_full is not None and side_full["identity_short"] == steam_2.identity_key.split(":", 1)[1][:12]
            and side_clip is not None and side_clip["identity_short"] == steam_2.identity_key.split(":", 1)[1][:12]
            and corrupt_intact
            and "已跳过未改写" in claimed.text
        )
        # 清理损坏样本免干扰后续断言
        vid_corrupt.unlink(missing_ok=True)
        corrupt_json.unlink(missing_ok=True)
        vid_corrupt.with_suffix(".jpg").unlink(missing_ok=True)

        # Steam 与 EA 手动合并后 EA 录像自动归入合并后的主档案
        client.post("/accounts/merge", data={"token": token, "source": str(acct_ea), "target": str(acct_1)})
        html_1_merged = select(acct_1)
        out["合并 Steam 与 EA 账号后原 EA 录像凭短指纹自动归入合并账号"] = (
            _group_id(vid_ea) in html_1_merged and _group_id(vid_1) in html_1_merged
        )

        # 删除自家游戏账号 acct_2 后其同库录像转为未归属并可认领给 acct_1 不永久隐藏
        client.post("/accounts/delete", data={"token": token, "account": str(acct_2)})
        unowned_after_del = client.get("/recordings?unowned=1").text
        claim_del = client.post("/recordings/claim-unowned", data={
            "token": token, "account": str(acct_1), "g": _group_id(vid_2), "next": "/recordings",
        }, follow_redirects=True).text
        out["删除自家游戏账号后旧录像转未归属并可重新认领 不被当成外部隐藏"] = (
            _group_id(vid_2) in unowned_after_del and _group_id(vid_2) in claim_del
        )

        # 单账号时不展示未归属横幅
        single_html = client.get("/recordings").text
        out["单账号不展示未归属录像横幅"] = "unowned-banner" not in single_html

        # 关闭平台识别清空 account_identities 后本库活账号录像仍按 id 正常显示
        client.post("/settings/platform-account", data={"token": token, "on": "0", "next": "/recordings"})
        after_clear_html = client.get("/recordings").text
        out["关闭平台识别清空绑定后本库录像仍正常可见"] = _group_id(vid_1) in after_clear_html

    # 切到另一个独立库 绝不显示甲库的带标录像
    steam_other = _ident("steam", "76561198000099999", "PersonB")
    with closing(storage.connect(db_b)) as conn:
        acct_b = game_accounts.resolve_platform_account(conn, steam_other, player_name="PersonB")
        storage.insert_match(conn, {
            "started_at": "2026-12-10 20:30:00",
            "ended_at": "2026-12-10 20:35:00",
            "player_name": "PersonB",
            "account_id": acct_b,
            "mode": "ranked",
        })
    meta_b = recording_accounts.build_account_meta(acct_b, identity=steam_other, player_name="PersonB", db_name=db_b.name)
    vid_b = _make_video(rec_dir, datetime(2026, 12, 10, 20, 30, 0), "PersonB", account=meta_b)

    with patch.dict(panel_app.app.config, {"DB": db_b}):
        client_b = panel_app.app.test_client()
        html_b = client_b.get("/recordings").text
        out["同机切换不同 Evo 账户库后不显示另一位用户的带标录像"] = (
            _group_id(vid_b) in html_b
            and _group_id(vid_1) not in html_b
            and _group_id(vid_2) not in html_b
            and _group_id(vid_ea) not in html_b
            and _group_id(vid_unowned) not in html_b
        )

    # 隔离库视角 他库标记的录像判外部 认领锁内复核拦截他号
    with closing(storage.connect(db_a)) as conn:
        accounts_a = storage.accounts(conn)
    resolver_iso = recording_accounts.AccountResolver(
        accounts_a, db_name=f"evo_{'b' * 32}.db", isolated=True)
    foreign_item = {
        "sidecar_account": {**meta_1, "evo_db": "evo.db"},
        "match_account": None,
    }
    out["隔离库里他库标记的录像判外部 不被同身份短指纹认作自家"] = (
        resolver_iso.resolve_item(foreign_item) == (None, True)
        and not recording_accounts._meta_claimable(
            {"match": {"account": {**meta_1}}}, resolver_iso, f"evo_{'b' * 32}.db", acct_2)
    )

    # 1. 两个库隔离实测：隔离库（evo_<id>.db）看不到也不能认领主库升级前无标记录像，认领后不误伤主库
    two_dir = folder / "two-db-iso"
    two_dir.mkdir(parents=True, exist_ok=True)
    main_db = two_dir / "evo.db"
    iso_db = two_dir / "evo_userB.db"
    two_rec = two_dir / "recordings"
    two_rec.mkdir(parents=True, exist_ok=True)
    with closing(storage.connect(main_db)) as cm:
        storage.insert_match(cm, {"started_at": "2026-12-11 10:00:00", "ended_at": "2026-12-11 10:05:00",
                                  "player_name": "MainA", "mode": "ranked"})
        storage.insert_match(cm, {"started_at": "2026-12-11 10:10:00", "ended_at": "2026-12-11 10:15:00",
                                  "player_name": "AltA", "mode": "ranked"})
        storage.accounts(cm)
    with closing(storage.connect(iso_db)) as ci:
        storage.insert_match(ci, {"started_at": "2026-12-11 11:00:00", "ended_at": "2026-12-11 11:05:00",
                                  "player_name": "UserB1", "mode": "ranked"})
        storage.insert_match(ci, {"started_at": "2026-12-11 11:10:00", "ended_at": "2026-12-11 11:15:00",
                                  "player_name": "UserB2", "mode": "ranked"})
        b_main = storage.accounts(ci)[0]["id"]
    vid_pre = _make_video(two_rec, datetime(2026, 12, 11, 9, 0, 0), "PreUpgrade", account=None, make_thumb=True)
    app_settings.set_value("recording_dir", str(two_rec))
    with patch.object(storage, "DB_PATH", main_db):
        with patch.dict(panel_app.app.config, {"DB": iso_db}):
            c_iso = panel_app.app.test_client()
            tok_iso = panel_app.app.config["TOKEN"]
            iso_list = c_iso.get("/recordings").text
            iso_unowned = c_iso.get("/recordings?unowned=1").text
            iso_thumb = c_iso.get(f"/recordings/thumb?v={_group_id(vid_pre)}").status_code
            c_iso.post("/recordings/claim-unowned", data={
                "token": tok_iso, "account": str(b_main), "g": _group_id(vid_pre), "next": "/recordings",
            })
            still_unclaimed = recording_accounts.extract_sidecar_account(highlights.read_meta(vid_pre)) is None
        with patch.dict(panel_app.app.config, {"DB": main_db}):
            c_main = panel_app.app.test_client()
            main_unowned = c_main.get("/recordings?unowned=1").text
            # 顺手校验：/recordings 预热缓存后，/recordings/thumb 走零连库快路径
            connect_calls = []
            real_connect = storage.connect
            with patch.object(storage, "connect", side_effect=lambda *a, **kw: (connect_calls.append(1), real_connect(*a, **kw))[1]):
                main_thumb = c_main.get(f"/recordings/thumb?v={_group_id(vid_pre)}").status_code
    out["隔离库看不到也认领不了主库升级前录像，且主库缩略图命中零连库缓存"] = (
        _group_id(vid_pre) not in iso_list
        and _group_id(vid_pre) not in iso_unowned
        and iso_thumb == 404
        and still_unclaimed
        and _group_id(vid_pre) in main_unowned
        and main_thumb == 200
        and len(connect_calls) == 0
    )

    # 2. 手动认领到某账号的录像，该账号合并进另一账号后仍归目标账号（不掉回未归属）
    merge_rec_dir = folder / "merge-rec"
    merge_rec_dir.mkdir(parents=True, exist_ok=True)
    merge_db = folder / "merge_rec_accounts.db"
    with closing(storage.connect(merge_db)) as conn:
        storage.insert_match(conn, {"started_at": "2026-12-11 12:00:00", "ended_at": "2026-12-11 12:05:00",
                                    "player_name": "MergeKeep", "mode": "ranked"})
        storage.insert_match(conn, {"started_at": "2026-12-11 12:10:00", "ended_at": "2026-12-11 12:15:00",
                                    "player_name": "MergeOld", "mode": "ranked"})
        accts_m = storage.accounts(conn)
        keep_id = next(a["id"] for a in accts_m if a["name"] == "MergeKeep")
        old_id = next(a["id"] for a in accts_m if a["name"] == "MergeOld")
        storage.answer_account(conn, old_id)
    vid_claimed = _make_video(merge_rec_dir, datetime(2026, 12, 11, 13, 0, 0), "Claimed", account=None, make_thumb=True)
    app_settings.set_value("recording_dir", str(merge_rec_dir))
    with patch.dict(panel_app.app.config, {"DB": merge_db}):
        cm_client = panel_app.app.test_client()
        tok_m = panel_app.app.config["TOKEN"]
        cm_client.post("/recordings/claim-unowned", data={
            "token": tok_m, "account": str(old_id), "g": _group_id(vid_claimed), "next": "/recordings",
        })
        cm_client.post("/accounts/merge", data={"token": tok_m, "source": str(old_id), "target": str(keep_id)})
        after_merge_side = recording_accounts.extract_sidecar_account(highlights.read_meta(vid_claimed))
        after_merge_html = cm_client.get("/recordings").text
    out["手动认领录像所属账号合并后自动改挂目标账号，不掉回未归属"] = (
        after_merge_side is not None and after_merge_side.get("id") == keep_id
        and _group_id(vid_claimed) in after_merge_html
    )

    # 3. 容错与新格式 sidecar 边界：非 dict match 不 500、被占用 sidecar 不误报已损坏、
    #    新格式 sidecar 对不上战绩不按名字猜、开录暂挂录完补齐编号
    vid_bad_match = _make_video(merge_rec_dir, datetime(2026, 12, 11, 14, 0, 0), "BadMatch", account=None, make_thumb=True)
    bm_json = vid_bad_match.with_suffix(".json")
    recorder.set_hidden(bm_json, False)
    bm_json.write_text(json.dumps({"version": 1, "video": vid_bad_match.name, "match": ["not-a-dict"]}), encoding="utf-8")
    vid_busy = _make_video(merge_rec_dir, datetime(2026, 12, 11, 14, 10, 0), "BusyJson", account=None, make_thumb=True)
    with patch.dict(panel_app.app.config, {"DB": merge_db}):
        cm_client = panel_app.app.test_client()
        bad_thumb_status = cm_client.get(f"/recordings/thumb?v={_group_id(vid_bad_match)}").status_code
        real_read = recording_accounts._read_sidecar_strict
        with patch.object(recording_accounts, "_read_sidecar_strict",
                          side_effect=lambda p: ("busy", None) if p.stem == vid_busy.stem else real_read(p)):
            busy_resp = cm_client.post("/recordings/claim-unowned", data={
                "token": tok_m, "account": str(keep_id), "g": _group_id(vid_busy), "next": "/recordings",
            }, follow_redirects=True).text

    # 新格式 sidecar（含 evo_db，无 id）对不上战绩时绝不按 player_name 猜给幸存同名号
    res_new = recording_accounts.AccountResolver(
        [{"id": 2, "raw": ["Twin"], "identities": []}], db_name="evo.db", isolated=False
    )
    new_fmt_verdict = res_new.resolve_item({
        "sidecar_account": {"evo_db": "evo.db", "player_name": "Twin"},
        "match_account": None,
    })

    # MatchRecorder 开录时暂挂（无 id），录完时补齐最新 id 与平台摘要
    snap_state = [{"evo_db": "evo.db", "player_name": "Twin"}]
    saved_infos = []

    class _FakeRec:
        out_dir = merge_rec_dir
        ffmpeg = None
        def finish(self, info):
            saved_infos.append(info)
            return None
        def abort(self):
            pass

    mr = match_recording.MatchRecorder(log=lambda _m: None, account=lambda: snap_state[0])
    mr._background = lambda fn, _name: fn()
    mr.rec = _FakeRec()
    mr.genuine = True
    mr.limit = 10
    mr.keep_only = None
    mr.keep_rules = None
    mr.match_account = mr._snapshot_account()
    snap_state[0] = {"id": 7, "platform": "steam", "identity_short": "abcdef123456",
                     "player_name": "Twin", "evo_db": "evo.db"}
    mr._finish()
    out["非字典 match 不 500、占用不误报损坏、新格式无战绩不按名猜、录完补齐账号编号"] = (
        bad_thumb_status == 200
        and "被其他程序占用" in busy_resp and "已损坏" not in busy_resp
        and new_fmt_verdict == (None, False)
        and len(saved_infos) == 1
        and saved_infos[0].get("account", {}).get("id") == 7
        and saved_infos[0].get("account", {}).get("identity_short") == "abcdef123456"
    )

    # 4. 审计回归：高光片段母片删改立即失效缓存、隔离库合并绝不劫持无 evo_db 旧录像与临时目录、预热遇并发认领不投毒
    audit_dir = folder / "audit-rec-guard"
    audit_dir.mkdir(parents=True, exist_ok=True)
    parent_vid = _make_video(
        audit_dir, datetime(2026, 12, 12, 10, 0, 0), "ParentFull",
        account={"id": 1, "evo_db": "evo.db"}, make_thumb=True,
    )
    hl_dir = audit_dir / recorder.HIGHLIGHT_DIR
    hl_dir.mkdir(parents=True, exist_ok=True)
    clip_vid = hl_dir / f"{parent_vid.stem}_击杀1.mp4"
    clip_vid.write_bytes(b"mp4-clip")
    recorder.write_sidecar(clip_vid, {
        "version": 1, "video": clip_vid.name,
        "highlight": {"of": parent_vid.name, "of_dir": parent_vid.parent.name, "kind": "kill", "from": 1, "to": 5},
    })
    res_clip = recording_accounts.AccountResolver(
        [{"id": 1, "raw": ["P1"], "identities": []}, {"id": 2, "raw": ["P2"], "identities": []}],
        db_name="evo.db", isolated=False,
    )
    fake_stamp = ("test-audit-db", 1, (1, b"\x00\x00\x00\x01", 1, 1))
    v1 = recording_accounts.cached_video_owner(fake_stamp, clip_vid, res_clip, isolated=False)
    # 修改母片 sidecar 改挂到账号 2（evo.db 与片段自身 .json 均未改动）
    p_meta = highlights.read_meta(parent_vid)
    p_meta["match"]["account"]["id"] = 2
    recorder.write_sidecar(parent_vid, p_meta)
    v2 = recording_accounts.cached_video_owner(fake_stamp, clip_vid, res_clip, isolated=False)
    # 删除母片与母片 sidecar 后高光片段立即回退未归属
    parent_vid.unlink()
    parent_vid.with_suffix(".json").unlink(missing_ok=True)
    v3 = recording_accounts.cached_video_owner(fake_stamp, clip_vid, res_clip, isolated=False)

    # 隔离库下 reassign_account 绝不改写无 evo_db 旧录像，也不扫描 _recording_obs 临时目录
    iso_rec_dir = folder / "audit-iso-reassign"
    iso_rec_dir.mkdir(parents=True, exist_ok=True)
    legacy_vid = _make_video(iso_rec_dir, datetime(2026, 12, 12, 11, 0, 0), "LegacyNoDb", account={"id": 1})
    own_iso_vid = _make_video(
        iso_rec_dir, datetime(2026, 12, 12, 11, 10, 0), "OwnIso", account={"id": 1, "evo_db": "evo_userB.db"}
    )
    tmp_dir = iso_rec_dir / "_recording_obs"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_vid = tmp_dir / "temp.mp4"
    tmp_vid.write_bytes(b"tmp")
    recorder.write_sidecar(tmp_vid, {"version": 1, "match": {"account": {"id": 1, "evo_db": "evo_userB.db"}}})
    moved_iso = recording_accounts.reassign_account(
        iso_rec_dir, 1, {"id": 2, "name": "UserB", "identities": []}, db_name="evo_userB.db", isolated=True
    )
    legacy_after = recording_accounts.extract_sidecar_account(highlights.read_meta(legacy_vid))
    own_after = recording_accounts.extract_sidecar_account(highlights.read_meta(own_iso_vid))
    tmp_after = recording_accounts.extract_sidecar_account(highlights.read_meta(tmp_vid))

    # filter_cards_for_view 预热遇并发缓存失效（epoch 变化）绝不回写旧 verdict
    pre_ep = recording_accounts.video_cache_epoch()
    recording_accounts._clear_video_owner_cache()
    stale_card = {
        "path": own_iso_vid, "group": _group_id(own_iso_vid), "only_clips": False,
        "sidecar_account": {"id": 1, "evo_db": "evo_userB.db"}, "match_account": None, "clips": [],
    }
    recording_accounts.filter_cards_for_view(
        [stale_card], {"accounts": [{"id": 1, "raw": ["Old"], "identities": []}], "account_id": None},
        db_name="evo_userB.db", isolated=True, path_stamp=fake_stamp, cache_epoch=pre_ep,
    )
    with recording_accounts._RESOLVER_LOCK:
        warm_poisoned = any(k[0] == fake_stamp and os.path.normcase(str(own_iso_vid)) == k[1]
                            for k in recording_accounts._VIDEO_OWNER_CACHE)

    # MatchRecorder._finish 绝不将不同平台短摘要的 latest 合并进开录快照
    saved_mismatch = []
    mr2 = match_recording.MatchRecorder(
        log=lambda _m: None,
        account=lambda: {"id": 9, "platform": "ea", "identity_short": "bbbbbbbbbbbb", "evo_db": "evo.db"},
    )
    mr2._background = lambda fn, _name: fn()
    mr2.rec = type("_R", (), {
        "out_dir": audit_dir, "ffmpeg": None,
        "finish": lambda _s, info: saved_mismatch.append(info), "abort": lambda _s: None,
    })()
    mr2.genuine = True
    mr2.limit = 10
    mr2.keep_only = None
    mr2.keep_rules = None
    mr2.match_account = {"platform": "ea", "identity_short": "aaaaaaaaaaaa", "evo_db": "evo.db"}
    mr2._finish()

    out["高光母片删改失效缓存、隔离库合并守边界、并发预热不投毒且不混并异平台摘要"] = (
        v1 == (1, False) and v2 == (2, False) and v3 == (None, False)
        and moved_iso == 1
        and legacy_after == {"id": 1}
        and own_after is not None and own_after.get("id") == 2
        and tmp_after is not None and tmp_after.get("id") == 1
        and not warm_poisoned
        and len(saved_mismatch) == 1
        and saved_mismatch[0].get("account", {}).get("id") is None
    )

    return report(out)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
