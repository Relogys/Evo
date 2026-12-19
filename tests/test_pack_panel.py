"""开箱库升级、保底、备份合并和开箱页（packs.html）的安全检查。"""

import json
import re
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from fake_game import BLACK, report  # 先设临时数据目录

import app_settings
import cloud_backup
import game_accounts
import pack_ocr
import pack_storage
import panel_app
import paths
import storage
from pack_counter import PackCounter
from pack_storage import save_receipt_webp


def catalog_checks(out, folder):
    catalog = json.loads((paths.CONFIG_DIR / "pack_catalog.json").read_text(encoding="utf-8"))
    theme, mastery = "传奇/武器主题组合包", "武器精通组合包"
    out["445 种包的保底目录覆盖 88 种常驻包"] = Counter(row[0] for row in catalog.values()) == {
        "稀有": 2, "史诗": 2, "传说": 2, theme: 53, mastery: 29, None: 357}
    out["所有三语名称及简称按目录归类，共用简称保留原名"] = all(
        pack_storage.pack_group(name) == (group if group and name != "全息喷漆" else name)
        for group, *names in catalog.values() for name in names)
    db = folder / "catalog.db"
    stamp = "2026-12-12 12:00:00"
    with closing(storage.connect(db)) as conn:
        # 模拟旧版按游戏原名存储的记录和汇总
        old = "班加罗尔旗帜造型组合包"
        conn.execute("INSERT INTO pack_batches (recorded_at, quantity, pack_type) VALUES (?, 3, ?)", (stamp, old))
        conn.execute("INSERT INTO pack_type_counts VALUES (?, 3, 0)", (old,))
        conn.commit()
        pack_storage.insert_pack_batch(conn, 2, "传说级狙击枪组合包", recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 1, "表情动作", recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 4, "30-30", recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 5, "全息喷漆", heirloom=True, recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 6, "传说级地平线皮肤组合包", recorded_at=stamp)
        pending = pack_storage.insert_pack_batch(conn, 1, "变幻", status="pending", recorded_at=stamp)
        summary = pack_storage.pack_summary(conn, grouped=True)
        out["历史主题包合并，活动包按名称分列，活动碎片和待核对均不动保底"] = (
            summary["total"] == 21 and summary["spark_count"] == 10 and summary["heirloom_count"] == 0
            and summary["pending_count"] == 1
            and {r["pack_type"]: r["total"] for r in summary["type_counts"]}
            == {theme: 6, mastery: 4, "全息喷漆": 5, "传说级地平线皮肤组合包": 6}
            and pack_storage.pack_summary(conn, only_unowned=True, grouped=True) == summary
            and pack_storage.pack_summary(conn, name_keys={"a"}, grouped=True)["total"] == 0)
    with patch.dict(panel_app.app.config, DB=db, TESTING=True):
        client = panel_app.app.test_client()
        html = client.get("/packs?type=" + quote(theme)).text
        out["面板主题筛选含新旧流水，核对可直接选择主题和精通"] = (
            set(re.findall(r'id="pack-(\d+)"', html)) == {"1", "2", "3", str(pending)}
            and f'<option value="{theme}"' in html and f'<option value="{mastery}"' in html
            and "表情动作" not in html and old not in html)
    with closing(storage.connect(db)) as conn:
        pack_storage.delete_pack_batch(conn, 1)
        pack_storage.update_pack_batch(conn, pending, 1, "Bangalore Pack", heirloom=True)
        pack_storage.insert_pack_batch(conn, 2, "R-301 卡宾枪", recorded_at=stamp)
        after = pack_storage.pack_summary(conn, grouped=True)
        out["删除旧原名、核对主题包出碎片后精通包重新累计"] = (
            after["spark_count"] == 2 and after["spark_total"] == 10 and after["total"] == 21
            and not conn.execute("SELECT 1 FROM pack_type_counts WHERE total <= 0").fetchone())

    # 复连已缓存 schema 的数据库须照常注册归类函数 且多账号保底 待核对弹窗箱型与旧汇总自愈均成立
    multi_db = folder / "catalog-multi.db"
    with closing(storage.connect(multi_db)) as conn:
        acct_a, acct_b = (game_accounts.allocate_account_id(conn) for _ in range(2))
        storage.insert_match(conn, {"player_name": "CatA", "ended_at": stamp, "account_id": acct_a})
        storage.insert_match(conn, {"player_name": "CatB", "ended_at": stamp, "account_id": acct_b})
        pack_storage.insert_pack_batch(conn, 3, "班加罗尔旗帜造型组合包", account_id=acct_a, player_name="CatA", recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 2, "30-30", account_id=acct_a, player_name="CatA", recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 4, "全息喷漆", account_id=acct_a, player_name="CatA", heirloom=True, recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 1, "R-301 卡宾枪", account_id=acct_b, player_name="CatB", recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 1, "表情动作", account_id=acct_b, player_name="CatB", heirloom=True, recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 2, "表情动作", recorded_at=stamp)
        pend_legacy = pack_storage.insert_pack_batch(conn, 1, "表情动作", status="pending", account_id=acct_a, player_name="CatA", recorded_at=stamp)
        # 模拟旧库 pack_batches 存原始英文名而 pack_type_counts 存已归一化中文名 编辑与删除时自动重算不出现负值或孤儿行
        conn.execute("INSERT INTO pack_batches (recorded_at, player_name, account_id, quantity, pack_type) VALUES (?, 'CatB', ?, 2, 'rare')",
                     (stamp, acct_b))
        legacy_rare_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute("INSERT INTO pack_batches (recorded_at, player_name, account_id, quantity, pack_type) VALUES (?, 'CatB', ?, 3, 'epic')",
                     (stamp, acct_b))
        legacy_epic_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute("INSERT INTO pack_type_counts (pack_type, total, counts_for_spark) VALUES ('稀有', 2, 1)")
        conn.execute("INSERT INTO pack_type_counts (pack_type, total, counts_for_spark) VALUES ('史诗', 3, 1)")
        conn.commit()
    with closing(storage.connect(multi_db)) as conn2:
        sum_a = pack_storage.pack_summary(conn2, account_id=acct_a, grouped=True)
        sum_b = pack_storage.pack_summary(conn2, account_id=acct_b, grouped=True)
        sum_unowned = pack_storage.pack_summary(conn2, only_unowned=True, grouped=True)
        theme_rows, theme_total = pack_storage.list_pack_batches(conn2, theme, account_id=acct_a)
        pack_storage.update_pack_batch(conn2, legacy_epic_id, 1, "传说", account_id=acct_b)
        pack_storage.delete_pack_batch(conn2, legacy_rare_id, account_id=acct_b)
        no_bad_counts = not conn2.execute("SELECT 1 FROM pack_type_counts WHERE total <= 0 OR pack_type IN ('稀有', '史诗')").fetchone()
        legendary_total = conn2.execute("SELECT total FROM pack_type_counts WHERE pack_type = '传说'").fetchone()[0]
    with patch.dict(panel_app.app.config, DB=multi_db, TESTING=True):
        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]
        client.post("/account", data={"token": token, "account": str(acct_a), "next": "/packs"})
        pend_items = client.get("/packs/pending", headers={"X-Evo-Token": token}).get_json()["items"]
        bulk_resp = client.post("/packs/pending/bulk-confirm", headers={"X-Evo-Fetch": "1"}, data={
            "token": token, "pack_type": mastery, "batch_id": [pend_legacy],
        })
    with closing(storage.connect(multi_db)) as conn3:
        sum_a_after = pack_storage.pack_summary(conn3, account_id=acct_a, grouped=True)
    out["目录保底对齐多账号缓存与待核对弹窗：复连不缺 SQL 函数 按号隔离 弹窗返回归类箱型 旧汇总删改自愈"] = (
        sum_a["spark_count"] == 5 and sum_a["heirloom_count"] == 0
        and sum_b["spark_count"] == 5 and sum_b["heirloom_count"] == 1
        and sum_unowned["total"] == 2 and {r["pack_type"]: r["total"] for r in sum_unowned["type_counts"]} == {theme: 2}
        and theme_total == 2 and len(theme_rows) == 2 and no_bad_counts and legendary_total == 1
        and len(pend_items) == 1 and pend_items[0]["pack_type"] == theme
        and bulk_resp.status_code == 200 and sum_a_after["spark_count"] == 6)


def storage_checks(out, folder):
    with closing(storage.connect(folder / "wishlist.db")) as conn:
        pack_storage.insert_pack_batch(conn, 1, "稀有")
        pack_storage.insert_pack_batch(conn, 3, "稀有级心愿单")
        pack_storage.insert_pack_batch(conn, 2, "史詩級願望清單組合包", source="manual")
        pending = pack_storage.insert_pack_batch(conn, 1, "传说级心愿单", status="pending")
        before = pack_storage.pack_summary(conn)
        pack_storage.update_pack_batch(conn, pending, 1, "Legendary Wishlist Pack")
        after = pack_storage.pack_summary(conn)
        out["心愿单并入同品质箱型，待核对不计保底，确认后只计一次"] = (
            before["total"] == before["spark_count"] == 6 and before["pending_count"] == 1
            and after["total"] == after["spark_count"] == 7 and after["pending_count"] == 0
            and {row["pack_type"]: row["total"] for row in after["type_counts"]}
            == {"稀有": 4, "史诗": 2, "传说": 1})

    db = folder / "upgrade.db"
    with closing(storage.connect(db)) as conn:
        storage.insert_match(conn, {"ended_at": "2026-11-01 20:00:00", "kills": 7})
        conn.executescript("DROP TABLE pack_batches; DROP TABLE pack_type_counts; PRAGMA user_version = 9;")
    with closing(storage.connect(db)) as conn:
        pack_storage.init_pack_tables(conn)
        out["v9 升到最新版本，保留原有对局，重复建表时保留传家宝列"] = (
            conn.execute("PRAGMA user_version").fetchone()[0] == storage.SCHEMA_VERSION
            and storage.get_match(conn, 1)["kills"] == 7 and pack_storage.pack_summary(conn)["total"] == 0
            and any(row["name"] == "heirloom" for row in conn.execute("PRAGMA table_info(pack_batches)")))
        out["简体、繁体、英语的火花箱名归一，活动箱保留活动名"] = (
            tuple(pack_ocr.load_packs_config()["spark_types"]) == pack_storage.SPARK_TYPES
            and [pack_storage.normalize_pack_type(s) for s in (
                "稀有", " RARE ", "史詩", "epic", "傳說", "LEGENDARY",
                "表情动作", "表情動作", "emote", "EMOTE PACK", "测试活动箱")]
            == ["稀有", "稀有", "史诗", "史诗", "传说", "传说",
                "表情动作", "表情动作", "表情动作", "表情动作", "测试活动箱"])
        shared = "packs/test.webp"
        rare = pack_storage.insert_pack_batch(conn, 6, "rare", qty_shot=shared, reward_shot=shared)
        emote = pack_storage.insert_pack_batch(conn, 2, "表情動作")
        pending = pack_storage.insert_pack_batch(conn, None, "史詩", status="pending", qty_shot=shared)
        pack_storage.insert_pack_batch(conn, 8, "测试活动箱", source="manual")
        # 旧库里表情动作包曾按非火花存过 counts_for_spark=0，汇总仍须实时计入火花。
        with conn:
            conn.execute("UPDATE pack_type_counts SET counts_for_spark = 0 WHERE pack_type = '表情动作'")
        summary = pack_storage.pack_summary(conn)
        out["已确认数量计入类型汇总，火花累计常规与表情动作箱，待核对数量留空"] = (
            (summary["total"], summary["spark_count"], summary["spark_remaining"], summary["pending_count"])
            == (16, 8, 492, 1)
            and pack_storage.pack_type_options(conn) == ["稀有", "史诗", "传说", "表情动作", "测试活动箱"]
            and pack_storage.list_pack_batches(conn, "epic", only_pending=True)[1] == 1)
        updated = pack_storage.update_pack_batch(conn, pending, 4, "LEGENDARY")
        out["编辑时确认流水并刷新汇总，删除只返回无其他引用的凭证"] = (
            updated and pack_storage.get_pack_batch(conn, pending)["edited"]
            and pack_storage.pack_summary(conn)["spark_count"] == 12
            and pack_storage.delete_pack_batch(conn, emote) == []
            and pack_storage.delete_pack_batch(conn, rare) == []
            and pack_storage.delete_pack_batch(conn, pending) == [shared]
            and pack_storage.pack_summary(conn)["total"] == 8)

    other = folder / "backup.db"
    stamp = "2026-11-02 12:00:00"
    with closing(storage.connect(db)) as conn:
        pack_storage.insert_pack_batch(conn, 2, "稀有", recorded_at=stamp)
    with closing(storage.connect(other)) as conn:
        pack_storage.insert_pack_batch(conn, 2, "rare", recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 3, "史詩", recorded_at=stamp)
    archive, _ = cloud_backup.make_archive(other)
    with patch.object(cloud_backup.game_detect, "game_running", return_value=False), \
         patch.object(cloud_backup.account, "call", return_value=archive):
        first = cloud_backup.merge("test-device", "2026-11-02", db)
        repeated = cloud_backup.merge("test-device", "2026-11-02", db)
    with closing(storage.connect(db)) as conn:
        summary = pack_storage.pack_summary(conn)
        out["云备份合并去重，重复合并不重复计入火花汇总"] = (
            first["packs"] == 1 and repeated["packs"] == 0
            and summary["batch_count"] == 3 and summary["spark_count"] == 5 and summary["total"] == 13)
    with patch.object(cloud_backup, "merge", return_value=first):
        client = panel_app.app.test_client()
        reply = client.post("/account/merge", data={"token": panel_app.app.config["TOKEN"]},
                            headers={"X-Requested-With": "XMLHttpRequest"}).get_json()
        out["只合并开箱记录时，账户页按次数显示结果"] = (
            reply["ok"] and "1 次开箱记录" in reply["text"])

    same_second = folder / "same-second.db"
    with closing(storage.connect(same_second)) as conn:
        pack_storage.insert_pack_batch(conn, 2, "稀有", recorded_at=stamp, player_name="同秒账号一", qty_shot=shared)
        pack_storage.insert_pack_batch(conn, 2, "稀有", recorded_at=stamp, player_name="同秒账号二", heirloom=True)
    archive, _ = cloud_backup.make_archive(same_second)
    merged = folder / "merged.db"
    with closing(storage.connect(merged)):
        pass
    with patch.object(cloud_backup.game_detect, "game_running", return_value=False), \
         patch.object(cloud_backup.account, "call", return_value=archive):
        first = cloud_backup.merge("test-device", "2026-11-02", merged)
        repeated = cloud_backup.merge("test-device", "2026-11-02", merged)
    with closing(storage.connect(merged)) as conn:
        rows = conn.execute("SELECT player_name, heirloom FROM pack_batches ORDER BY batch_id").fetchall()
        summary = pack_storage.pack_summary(conn)
        out["同秒、同数量、同箱型的两批都写进空库，保留碎片，重复合并加零批"] = (
            (first["packs"], repeated["packs"]) == (2, 0)
            and [tuple(row) for row in rows] == [("同秒账号一", 0), ("同秒账号二", 1)]
            and (summary["total"], summary["spark_count"], summary["heirloom_count"]) == (4, 0, 1))

    with closing(storage.connect(same_second)) as conn:
        pack_storage.insert_pack_batch(conn, 2, "稀有", recorded_at=stamp, player_name="同秒账号一", qty_shot=shared)
    archive, _ = cloud_backup.make_archive(same_second)
    with patch.object(cloud_backup.game_detect, "game_running", return_value=False), \
         patch.object(cloud_backup.account, "call", return_value=archive):
        first = cloud_backup.merge("test-device", "2026-11-02", merged)
        repeated = cloud_backup.merge("test-device", "2026-11-02", merged)
    with closing(storage.connect(merged)) as conn:
        out["全字段相同的流水按出现次数补齐，已有一次、备份两次只增一批"] = (
            (first["packs"], repeated["packs"]) == (1, 0)
            and pack_storage.pack_summary(conn)["batch_count"] == 3)


def route_v10_checks(out, folder):
    """2026-11-07 的 0.5.5b 行进路线测试版留下的库：版本号已经是 10，有路线表，没有开箱表。"""
    db = folder / "route-v10.db"
    with closing(storage.connect(db)) as conn:
        storage.insert_match(conn, {"ended_at": "2026-11-07 20:00:00", "kills": 3})
        conn.executescript("ALTER TABLE matches DROP COLUMN favorite; DROP TABLE pack_batches; DROP TABLE pack_type_counts; "
                           "CREATE TABLE match_routes (id INTEGER PRIMARY KEY); PRAGMA user_version = 10;")
    with closing(storage.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        pack_storage.insert_pack_batch(conn, 5, "稀有", recorded_at="2026-12-10 20:00:00")
        out["0.5.5b 路线测试版的 v10 库打开时补建开箱表并升到最新结构，原有对局（默认未收藏）和路线表都在"] = (
            {"pack_batches", "pack_type_counts", "match_routes", "game_accounts", "account_identities"} <= tables
            and conn.execute("PRAGMA user_version").fetchone()[0] == storage.SCHEMA_VERSION
            and storage.get_match(conn, 1)["favorite"] == 0
            and storage.get_match(conn, 1)["kills"] == 3 and pack_storage.pack_summary(conn)["spark_count"] == 5)


def pity_checks(out, folder):
    db = folder / "pity.db"
    stamp = "2026-12-02 20:00:00"
    with closing(storage.connect(db)) as conn:
        pack_storage.insert_pack_batch(conn, 100, "稀有", recorded_at=stamp)
        out["保底从已确认的常规箱开始累计"] = (
            pack_storage.pack_summary(conn)["spark_count"] == 100)
    next_ver = storage.SCHEMA_VERSION + 1
    with patch.object(storage, "SCHEMA_VERSION", next_ver), \
         patch.dict(storage.MIGRATIONS, {next_ver: [("加列", "matches", "test_next_col", "TEXT")]}), \
         closing(storage.connect(db)) as conn:
        out["从当前版本打开时实际执行下一版加列迁移，并更新 user_version"] = (
            conn.execute("PRAGMA user_version").fetchone()[0] == next_ver
            and any(row["name"] == "test_next_col" and row["type"] == "TEXT"
                    for row in conn.execute("PRAGMA table_info(matches)")))
    with closing(storage.connect(db)) as conn:
        drop = pack_storage.insert_pack_batch(conn, 12, "稀有", recorded_at=stamp, heirloom=True)
        after = pack_storage.pack_summary(conn)
        by_type = {row["pack_type"]: row["total"] for row in after["type_counts"]}
        out["确认碎片批次重置保底，出货批次 12 包仍计入历史累计和箱型汇总"] = (
            after["spark_count"] == after["spark_percent"] == 0 and after["spark_remaining"] == 500
            and after["spark_total"] == after["total"] == by_type["稀有"] == 112
            and after["batch_count"] == 2 and after["heirloom_count"] == 1 and after["last_heirloom_at"] == stamp)
        pack_storage.insert_pack_batch(conn, 5, "rare", recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 1, "表情动作", recorded_at=stamp)
        pack_storage.insert_pack_batch(conn, 2, "哥斯拉", recorded_at=stamp)
        summary = pack_storage.pack_summary(conn)
        scoped = pack_storage.pack_summary(conn, name_keys=["anyone"])
        out["同秒按批次编号排序，表情动作计入新一轮保底，活动箱不计入，未归属不串入其他账号"] = (
            summary["spark_count"] == 6 and scoped["spark_count"] == 0
            and summary["spark_remaining"] == 494 and summary["spark_percent"] == 1.2
            and summary["spark_total"] == 118 and summary["total"] == 120 and summary["heirloom_count"] == 1)
        pending = pack_storage.insert_pack_batch(conn, None, "稀有", status="pending", heirloom=True)
        rows, count = pack_storage.list_pack_batches(conn, only_heirloom=True)
        summary = pack_storage.pack_summary(conn)
        out["待核对碎片可筛出，确认之前不参与保底重置"] = (
            count == 2 and {row["batch_id"] for row in rows} == {pending, drop}
            and summary["spark_count"] == 6 and summary["heirloom_count"] == 1 and summary["pending_count"] == 1)
        pack_storage.update_pack_batch(conn, drop, 12, "稀有", heirloom=False)
        out["取消原标记立即恢复保底累计"] = pack_storage.pack_summary(conn)["spark_count"] == 118
        pack_storage.update_pack_batch(conn, drop, 12, "稀有", heirloom=True)
        earlier = pack_storage.insert_pack_batch(conn, 3, "史诗", recorded_at="2026-12-01 20:00:00", heirloom=True)
        newer = pack_storage.insert_pack_batch(conn, 8, "传说", recorded_at="2026-12-03 20:00:00", heirloom=True)
        pack_storage.update_pack_batch(conn, newer, 8, "传说")
        out["编辑时省略标记则保留，较晚日期优先于批次编号"] = (
            earlier > drop and pack_storage.get_pack_batch(conn, newer)["heirloom"] == 1
            and pack_storage.pack_summary(conn)["last_heirloom_at"] == "2026-12-03 20:00:00")
        pack_storage.delete_pack_batch(conn, newer)
        summary = pack_storage.pack_summary(conn)
        out["删除最新碎片批次后按上一次碎片计算保底"] = (
            summary["last_heirloom_at"] == stamp and summary["heirloom_count"] == 2 and summary["spark_count"] == 6
            and summary["spark_total"] == 121 and summary["total"] == 123)


def merge_overlap_checks(out, folder):
    old_bak = folder / "old-pack-bak.db"
    cur_db = folder / "cur-pack.db"
    t_same = "2026-12-02 21:00:00"
    with closing(storage.connect(old_bak)) as src:
        pack_storage.insert_pack_batch(src, 25, "稀有", recorded_at=t_same, player_name="A", qty_shot="q1.webp", reward_shot="r1.webp")
        pack_storage.insert_pack_batch(src, 25, "稀有", recorded_at=t_same, player_name="A", qty_shot="q2.webp", reward_shot="r2.webp")
        pack_storage.insert_pack_batch(src, 25, "稀有", recorded_at=t_same, player_name="A", qty_shot="q3.webp", reward_shot="r3.webp", heirloom=False)
        pack_storage.insert_pack_batch(src, None, "稀有", status="pending", recorded_at="2026-12-02 21:01:00", player_name="A", qty_shot="q4.webp", reward_shot="r4.webp")
    with closing(storage.connect(cur_db)) as dst:
        # 本地已有同秒最后一批（且本地已补记碎片），以及已确认的 q4
        pack_storage.insert_pack_batch(dst, 25, "稀有", recorded_at=t_same, player_name="A", qty_shot="q3.webp", reward_shot="r3-heirloom.webp", heirloom=True)
        pack_storage.insert_pack_batch(dst, 2, "稀有", status="confirmed", recorded_at="2026-12-02 21:01:00", player_name="A", qty_shot="q4.webp", reward_shot="r4.webp")
    archive, _ = cloud_backup.make_archive(old_bak)
    with patch.object(cloud_backup.game_detect, "game_running", return_value=False), \
         patch.object(cloud_backup.account, "call", return_value=archive):
        merged = cloud_backup.merge("test-device", "2026-12-02", cur_db)
        merged_again = cloud_backup.merge("test-device", "2026-12-02", cur_db)
    with closing(storage.connect(cur_db)) as dst:
        s = pack_storage.pack_summary(dst)
    out["云合并跳过旧备份的已核对/已标碎片批次，同秒补入较早批次仍保持保底顺序"] = (
        merged["packs"] == 2 and merged_again["packs"] == 0
        and (s["batch_count"], s["total"], s["pending_count"], s["heirloom_count"], s["spark_count"]) == (4, 77, 0, 1, 2))


def cold_single_checks(out, folder):
    db = folder / "cold-single.db"
    counter = PackCounter(pack_ocr.load_packs_config())
    counter.observe(pack_ocr.Screen("single"), 0)
    batch = counter.observe(pack_ocr.Screen("single"), .2)
    with closing(storage.connect(db)) as conn:
        batch_id = pack_storage.insert_pack_batch(conn, batch.quantity, batch.pack_type,
                                                  status=batch.status, reason=batch.reason)
        summary = pack_storage.pack_summary(conn)
        out["冷命中单包不进入累计、保底或箱型统计"] = (
            (summary["pending_count"], summary["total"], summary["spark_count"], summary["type_counts"]) == (1, 0, 0, []))

    archive, _ = cloud_backup.make_archive(db)
    restored = folder / "cold-restored.db"
    with patch.object(cloud_backup.game_detect, "game_running", return_value=False), \
         patch.object(cloud_backup.account, "call", return_value=archive):
        cloud_backup.merge("test-device", "2026-12-02", restored)
    with closing(storage.connect(restored)) as conn:
        summary = pack_storage.pack_summary(conn)
        row = pack_storage.get_pack_batch(conn, batch_id)
        pack_storage.delete_pack_batch(conn, batch_id)
        deleted = pack_storage.pack_summary(conn)
        out["云合并保留待核对单包，删除时不倒扣箱型统计"] = (
            (row["quantity"], row["pack_type"], row["status"]) == (1, "未识别类型", "pending")
            and summary["pending_count"] == 1 and deleted["batch_count"] == 0
            and all(not item["type_counts"] and item["spark_count"] == item["total"] == 0 for item in (summary, deleted)))

    with patch.dict(panel_app.app.config, DB=db, TESTING=True):
        client = panel_app.app.test_client()
        listing = client.get("/packs").text
        detail = client.get(f"/packs?open={batch_id}").text
        form = detail.partition(f'<form id="pack-edit-{batch_id}"')[2].partition("</form>")[0]
        out["单包列表显示 1 和待核对，核对表单预填 1 且不猜箱型"] = (
            '<td class="num right">1</td>' in listing and '<span class="tag-review">待核对</span>' in listing
            and '只看到单包奖励，缺少开箱前的箱型。' in detail and '确认这次' in detail
            and re.search(r'name="quantity"[^>]*value="1"', form) is not None
            and '<option value="未识别类型" selected>' in form)
        response = client.post(f"/packs/{batch_id}/edit", data={"token": panel_app.app.config["TOKEN"],
                                                              "quantity": "1", "pack_type": "表情动作"})
    with closing(storage.connect(db)) as conn:
        summary = pack_storage.pack_summary(conn)
        out["面板核对箱型后单包才计入保底"] = (
            response.status_code == 302 and (summary["pending_count"], summary["total"], summary["spark_count"]) == (0, 1, 1)
            and [(row["pack_type"], row["total"]) for row in summary["type_counts"]] == [("表情动作", 1)])

        single, *bulk = [
            pack_storage.insert_pack_batch(conn, batch.quantity, batch.pack_type, status=batch.status, reason=batch.reason)
            for _ in range(3)
        ]
    with patch.dict(panel_app.app.config, DB=db, TESTING=True):
        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]
        headers = {"X-Evo-Fetch": "1"}
        items = client.get("/packs/pending", headers={"X-Evo-Token": token}).get_json()["items"]
        saved = client.post(f"/packs/{single}/edit", headers=headers, data={
            "token": token, "quantity": "1", "pack_type": "稀有", "expected_heirloom": "0",
        })
        confirmed = client.post("/packs/pending/bulk-confirm", headers=headers, data={
            "token": token, "pack_type": "史诗", "batch_id": bulk,
        })
    with closing(storage.connect(db)) as conn:
        summary = pack_storage.pack_summary(conn)
        out["#150 冷命中单包在弹窗保留数量 1 和未知箱型，单卡和批量确认后才计入保底"] = (
            {item["batch_id"] for item in items} == {single, *bulk}
            and all((item["quantity"], item["pack_type"]) == (1, "未识别类型") for item in items)
            and saved.get_json()["ok"] and confirmed.get_json()["confirmed_ids"] == bulk
            and (summary["pending_count"], summary["total"], summary["spark_count"]) == (0, 4, 4)
            and {row["pack_type"]: row["total"] for row in summary["type_counts"]} == {"表情动作": 1, "稀有": 1, "史诗": 2})


def panel_checks(out, folder):
    db = folder / storage.DB_PATH.name
    frame = BLACK[:24, :48]
    qty = save_receipt_webp(frame)
    reward = save_receipt_webp(frame + 50)
    outside = paths.DATA_DIR / "outside.webp"
    outside.write_bytes(paths.data_absolute(qty).read_bytes())
    with closing(storage.connect(db)) as conn:
        pending = pack_storage.insert_pack_batch(conn, None, "史詩", status="pending", qty_shot=qty, reward_shot=reward)
        shared = pack_storage.insert_pack_batch(conn, 1, "稀有", qty_shot=qty)
        unsafe = pack_storage.insert_pack_batch(conn, 1, "稀有", qty_shot="packs/../outside.webp")
        for _ in range(19):
            pack_storage.insert_pack_batch(conn, 1, "史诗")
    with patch.dict(panel_app.app.config, DB=db, TESTING=True):
        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]
        response = client.get("/packs")
        html = response.get_data(as_text=True)
        out["开箱页渲染 Evo 卡片、火花进度、筛选和原生弹窗，每页 20 次"] = (
            response.status_code == 200 and len(re.findall(r'id="pack-\d+"', html)) == 20
            and all(label in html for label in ("开箱 · Evo", "火花保底进度", "开箱概览", "箱型分类统计",
                                                "开箱记录", 'id="pack-manual-dialog"', 'id="pack-shot-dialog"',
                                                'href="/packs?pending=1"', 'href="/packs?page=2"')))
        toggle_links = re.findall(r'class="detail-toggle" href="([^"]+)"', html)
        out["详情链接保留普通导航，脚本原地更新表体和地址"] = (
            len(toggle_links) == 20 and all(url.startswith("/packs?open=") and "#" not in url for url in toggle_links)
            and all(code in html for code in ('fetch(link.href, { credentials: "same-origin" })',
                                             'querySelector(".packs-table tbody")',
                                             "table.tBodies[0].replaceWith(tbody)",
                                             'history.replaceState(null, "", link.href)')))
        html = client.get(f"/packs?type=epic&pending=1&open={pending}").get_data(as_text=True)
        out["箱型与待核对筛选可叠加，展开待核对记录能看两张截图和确认表单"] = (
            len(re.findall(r'id="pack-\d+"', html)) == 1
            and 'class="detail-row"' in html and "确认这次" in html and "删除这次" in html
            and "已确认次数" in html and "自动兼容简繁英界面" not in html and "（重置 500 保底进度）" not in html
            and f'/packs/shot/{pending}/qty' in html and f'/packs/shot/{pending}/reward' in html)
        filtered_url = f"/packs?type={quote('史诗')}&amp;pending=1"
        out["收起链接和核对表单返回地址都没有跳转锚点"] = (
            f'class="detail-toggle" href="{filtered_url}" aria-expanded="true"' in html
            and html.count(f'name="next" value="{filtered_url}&amp;open={pending}"') == 2
            and not re.search(r'#pack-\d+', html))
        out["过大页码回到最后一页"] = (
            len(re.findall(r'id="pack-\d+"', client.get("/packs?page=999999999999999999999").text)) == 2)
        fields = {"quantity": "3", "pack_type": "", "custom_type": "哥斯拉", "next": "/packs?pending=1"}
        denied = client.post("/packs/manual", data=fields)
        manual = client.post("/packs/manual", data={**fields, "token": token})
        invalid = client.post("/packs/manual", data={**fields, "token": token, "quantity": "10000",
                                                     "next": "//another.host/packs"})
        out["手动补记检查 CSRF、数量范围和返回地址"] = (
            denied.status_code == 403 and manual.status_code == 302 and manual.location == "/packs?pending=1"
            and invalid.status_code == 302 and invalid.location == "/packs")
        edit = client.post(f"/packs/{pending}/edit", data={"quantity": "4", "pack_type": "LEGENDARY", "token": token})
        with closing(storage.connect(db)) as conn:
            rows, total = pack_storage.list_pack_batches(conn, "哥斯拉")
            row = pack_storage.get_pack_batch(conn, pending)
            out["补记生成手动已确认批次，编辑能确认原待核对记录"] = (
                total == 1 and rows[0]["source"] == "manual" and rows[0]["status"] == "confirmed"
                and rows[0]["app_version"] == storage.APP_VERSION
                and edit.status_code == 302 and (row["pack_type"], row["quantity"], row["status"]) == ("传说", 4, "confirmed"))
        with client.get(f"/packs/shot/{pending}/qty") as preview:
            out["凭证返回 WebP，越界路径和非法截图类型返回 404"] = (
                preview.status_code == 200 and preview.mimetype == "image/webp" and preview.data[8:12] == b"WEBP"
                and client.get(f"/packs/shot/{unsafe}/qty").status_code == 404
                and client.get(f"/packs/shot/{pending}/other").status_code == 404)
        deleted = client.post(f"/packs/{pending}/delete", data={"token": token})
        out["删除只清理无其他引用的截图，保留共用截图"] = (
            deleted.status_code == 302 and paths.data_absolute(qty).is_file()
            and not paths.data_absolute(reward).exists()
            and client.get(f"/packs/shot/{pending}/qty").status_code == 404)
        client.post(f"/packs/{shared}/delete", data={"token": token})
        client.post(f"/packs/{unsafe}/delete", data={"token": token})
        out["最后一条引用删除后清理 WebP，越界文件不被删除"] = (
            not paths.data_absolute(qty).exists() and outside.is_file())

        fields = {"quantity": "2", "pack_type": "稀有", "heirloom": "1", "token": token, "next": "/packs?heirloom=1"}
        manual = client.post("/packs/manual", data=fields)
        with closing(storage.connect(db)) as conn:
            rows, count = pack_storage.list_pack_batches(conn, only_heirloom=True)
            drop = rows[0]["batch_id"]
        html = client.get("/packs?heirloom=1&pending=1").text
        out["手动标记生效，传家宝单独筛选并标出红色行、碎片徽标与重置说明"] = (
            manual.status_code == 302 and manual.location == "/packs?heirloom=1" and count == 1
            and re.findall(r'id="pack-(\d+)"', html) == [str(drop)]
            and all(label in html for label in ('class="pack-row heirloom"', '<span class="tag-heirloom">传家宝碎片</span>',
                                                '已出 1 次传家宝', '后已重置保底 · 历史累计常规箱',
                                                'href="/packs?heirloom=1" class="on"')))
        html = client.get(f"/packs?heirloom=1&open={drop}").text
        out["详情表单预勾选碎片，手动表单的同一选项默认不勾选"] = (
            html.count('name="heirloom" value="1"') == 3 and html.count('name="heirloom" value="1" checked') == 1)
        edit = client.post(f"/packs/{drop}/edit", data={key: value for key, value in fields.items() if key != "heirloom"})
        out["详情取消勾选后从传家宝筛选消失"] = (
            edit.status_code == 302 and "没有符合条件的开箱记录" in client.get(edit.location).text)
        edit = client.post(f"/packs/{drop}/edit", data=fields)
        out["详情重新勾选立即恢复传家宝标记"] = (
            edit.status_code == 302 and f'id="pack-{drop}"' in client.get(edit.location).text)

        out["开箱页沿用面板的防嵌入、安全响应头和本机访问检查"] = (
            response.headers.get("X-Frame-Options") == "DENY"
            and response.headers.get("Content-Security-Policy") == "frame-ancestors 'none'"
            and response.headers.get("X-Content-Type-Options") == "nosniff"
            and response.headers.get("Referrer-Policy") == "no-referrer"
            and client.get("/packs", headers={"Host": "other.example"}).status_code == 403
            and client.get("/packs", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
            and client.post("/packs/manual", data=fields,
                            headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
            and client.post(f"/packs/{drop}/edit", data={**fields, "token": "错"}).status_code == 403
            and client.post(f"/packs/{drop}/delete").status_code == 403)

        label = '<pack data-label="纪念箱">'
        with closing(storage.connect(db)) as conn:
            escaped = pack_storage.insert_pack_batch(conn, 1, label, qty_shot=save_receipt_webp(frame))
        html = client.get(f"/packs?open={escaped}").text
        out["自定义箱型在列表和详情中经过 HTML 转义"] = (
            "&lt;pack data-label=&#34;纪念箱&#34;&gt;" in html and label not in html)
        source_shots = folder / "source-captures"
        source_receipt = save_receipt_webp(frame, source_shots / "packs")
        old_receipt = save_receipt_webp(frame, paths.DATA_DIR / "captures" / "packs")
        with closing(storage.connect(db)) as conn:
            source_batch = pack_storage.insert_pack_batch(conn, 1, "稀有", qty_shot=source_receipt)
            old_batch = pack_storage.insert_pack_batch(conn, 1, "稀有", qty_shot=old_receipt)
            malformed = pack_storage.insert_pack_batch(conn, 1, "稀有", qty_shot=b"packs/invalid.webp")
        with patch.object(paths, "CAPTURES_DIR", source_shots):
            with client.get(f"/packs/shot/{escaped}/qty") as installed:
                out["源码运行只使用数据文件夹的 packs，不使用源码或旧数据截图目录"] = (
                    re.fullmatch(r"packs/[0-9a-f]{32}\.webp", qty)
                    and installed.status_code == 200
                    and installed.headers.get("X-Content-Type-Options") == "nosniff"
                    and client.get(f"/packs/shot/{source_batch}/qty").status_code == 404
                    and client.get(f"/packs/shot/{old_batch}/qty").status_code == 404
                    and client.post(f"/packs/{source_batch}/delete", data={"token": token}).status_code == 302
                    and paths.data_absolute(source_receipt).is_file())
        out["备份中非文本的凭证路径不可读取或删除对应文件"] = (
            client.get(f"/packs/shot/{malformed}/qty").status_code == 404
            and client.post(f"/packs/{malformed}/delete", data={"token": token}).status_code == 302)


def pending_modal_checks(out, folder):
    db = folder / "pack-pending-modal.db"
    frame = BLACK[:24, :48]
    qty = save_receipt_webp(frame + 170)
    reward = save_receipt_webp(frame + 180)
    outside = paths.DATA_DIR / "pending-outside.webp"
    outside.write_bytes(paths.data_absolute(qty).read_bytes())
    with closing(storage.connect(db)) as conn:
        storage.insert_match(conn, {"player_name": "Pending A", "ended_at": "2026-12-10 20:00:00"})
        account_a = storage.accounts(conn)[0]["id"]
        storage.insert_match(conn, {"player_name": "Pending B", "ended_at": "2026-12-10 20:10:00"})
        storage.accounts(conn)
        edit_target = pack_storage.insert_pack_batch(
            conn, None, pack_storage.UNKNOWN_PACK_TYPE, status="pending", player_name="Pending A"
        )
        bulk_one = pack_storage.insert_pack_batch(
            conn, 3, pack_storage.UNKNOWN_PACK_TYPE, status="pending", player_name="Pending A",
            qty_shot=qty, reward_shot=reward, reason="箱型需要核对", heirloom=True,
            recorded_at="2026-12-10 20:20:00",
        )
        bulk_two = pack_storage.insert_pack_batch(
            conn, 2, pack_storage.UNKNOWN_PACK_TYPE, status="pending", player_name="Pending A",
            qty_shot=qty, reward_shot=reward,
        )
        no_quantity = pack_storage.insert_pack_batch(
            conn, None, pack_storage.UNKNOWN_PACK_TYPE, status="pending", player_name="Pending A"
        )
        unsafe = pack_storage.insert_pack_batch(
            conn, 1, pack_storage.UNKNOWN_PACK_TYPE, status="pending", player_name="Pending A",
            qty_shot=str(outside),
        )
        confirmed = pack_storage.insert_pack_batch(conn, 7, "稀有", player_name="Pending A")
        other_account = pack_storage.insert_pack_batch(
            conn, 4, pack_storage.UNKNOWN_PACK_TYPE, status="pending", player_name="Pending B"
        )
        delete_fetch = pack_storage.insert_pack_batch(conn, 1, "稀有", status="pending", player_name="Pending A")
        delete_form = pack_storage.insert_pack_batch(conn, 1, "稀有", player_name="Pending A")

    with patch.dict(panel_app.app.config, DB=db, TESTING=True):
        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]
        client.post("/account", data={"token": token, "account": str(account_a), "next": "/packs"})
        missing = client.get("/packs/pending")
        wrong = client.get("/packs/pending", headers={"X-Evo-Token": "wrong"})
        query_only = client.get("/packs/pending", query_string={"t": token})
        token_headers = {"X-Evo-Token": token}
        response = client.get("/packs/pending", headers=token_headers)
        data = response.get_json()
        items = {item["batch_id"]: item for item in data["items"]}
        expected_pending = {edit_target, bulk_one, bulk_two, no_quantity, unsafe, delete_fetch}
        out["待核对接口校验口令并按账号返回记录与安全凭证地址"] = (
            missing.status_code == wrong.status_code == query_only.status_code == 403
            and response.status_code == 200 and response.headers.get("Cache-Control") == "no-store"
            and data["pending_count"] == len(expected_pending) and set(items) == expected_pending
            and confirmed not in items and other_account not in items
            and items[bulk_one]["recorded_at"] == "2026-12-10 20:20"
            and items[bulk_one]["player_name"] == "Pending A"
            and items[bulk_one]["reason"] == "箱型需要核对" and items[bulk_one]["heirloom"] is True
            and items[bulk_one]["qty_shot_url"] == f"/packs/shot/{bulk_one}/qty"
            and items[bulk_one]["reward_shot_url"] == f"/packs/shot/{bulk_one}/reward"
            and items[unsafe]["qty_shot_url"] is None
        )

        html = client.get("/packs").text
        out["开箱页渲染单卡核对弹窗与保留降级链接的入口"] = all(marker in html for marker in (
            'id="pack-review-dialog"', "data-pack-review", 'data-pending-url="/packs/pending"',
            '"X-Evo-Token": token', 'name="expected_heirloom"', 'href="/packs?pending=1"',
            "确认这次", 'id="pack-review-bulk"',
        ))

        fetch_headers = {"X-Evo-Fetch": "1"}
        invalid_quantity = client.post(
            f"/packs/{edit_target}/edit",
            data={"token": token, "quantity": "", "pack_type": "稀有", "expected_heirloom": "0"}, headers=fetch_headers,
        )
        unknown_type = client.post(
            f"/packs/{edit_target}/edit",
            data={"token": token, "quantity": "5", "pack_type": pack_storage.UNKNOWN_PACK_TYPE,
                  "expected_heirloom": "0"}, headers=fetch_headers,
        )
        missing_edit = client.post(
            "/packs/999999/edit", data={"token": token, "quantity": "1", "pack_type": "稀有"},
            headers=fetch_headers,
        )
        invalid_expected = [client.post(
            f"/packs/{edit_target}/edit",
            data={"token": token, "quantity": "5", "pack_type": "稀有", **extra},
            headers=fetch_headers,
        ) for extra in ({}, {"expected_heirloom": "2"})]
        fields = {"token": token, "quantity": "5", "pack_type": "稀有", "expected_heirloom": "0"}
        saved = client.post(f"/packs/{edit_target}/edit", data=fields, headers=fetch_headers)
        regular_edit = client.post(
            f"/packs/{confirmed}/edit", data={"token": token, "quantity": "8", "pack_type": "稀有"}
        )
        out["Ajax 编辑返回 400、404、200 JSON，普通表单仍重定向"] = (
            invalid_quantity.status_code == unknown_type.status_code == 400
            and "数量" in invalid_quantity.get_json()["error"] and "箱型" in unknown_type.get_json()["error"]
            and all(reply.status_code == 400 and "传家宝" in reply.get_json()["error"] for reply in invalid_expected)
            and missing_edit.status_code == 404 and missing_edit.is_json
            and saved.status_code == 200 and saved.get_json() == {"ok": True, "message": "已保存开箱记录。"}
            and regular_edit.status_code == 302
        )

        stale_edit = client.post(f"/packs/{edit_target}/edit", headers=fetch_headers,
                                 data={**fields, "quantity": "99", "heirloom": "1", "pending_only": "0"})
        stale_delete = client.post(f"/packs/{edit_target}/delete", headers=fetch_headers, data={"token": token})
        with closing(storage.connect(db)) as conn:
            row = pack_storage.get_pack_batch(conn, edit_target)
            out["过期弹窗不能覆盖或删除已确认记录，普通表单仍可编辑"] = (
                all(reply.status_code == 409 and reply.get_json() == {
                    "ok": False, "stale": True, "error": "刚才那条已经核对过了。",
                } for reply in (stale_edit, stale_delete))
                and row is not None and (row["status"], row["quantity"], row["heirloom"]) == ("confirmed", 5, 0)
                and pack_storage.get_pack_batch(conn, confirmed)["quantity"] == 8
            )
            pack_storage.mark_pack_heirloom(conn, unsafe)
        late = client.post(f"/packs/{unsafe}/edit", headers=fetch_headers, data=fields)
        refreshed = client.get("/packs/pending", headers=token_headers).get_json()["items"]
        current = next(item for item in refreshed if item["batch_id"] == unsafe)
        out["加载后补记碎片，旧表单返回冲突，重新拉取仍有碎片且数量未变"] = (
            items[unsafe]["heirloom"] is False and late.status_code == 409
            and late.get_json()["stale"] and "传家宝" in late.get_json()["error"]
            and current["heirloom"] is True and current["quantity"] == 1
        )

        missing_delete = client.post("/packs/999999/delete", data={"token": token}, headers=fetch_headers)
        deleted = client.post(f"/packs/{delete_fetch}/delete", data={"token": token}, headers=fetch_headers)
        regular_delete = client.post(f"/packs/{delete_form}/delete", data={"token": token})
        with closing(storage.connect(db)) as conn:
            fetch_gone = pack_storage.get_pack_batch(conn, delete_fetch) is None
            form_gone = pack_storage.get_pack_batch(conn, delete_form) is None
        out["Ajax 删除返回 404、200 JSON，普通表单仍重定向"] = (
            missing_delete.status_code == 404 and missing_delete.is_json
            and deleted.status_code == 200
            and deleted.get_json() == {"ok": True, "message": "已删除开箱记录。"}
            and regular_delete.status_code == 302 and fetch_gone and form_gone
        )
        with closing(storage.connect(db)) as conn:
            receipt = save_receipt_webp(frame + 190)
            cleanup = pack_storage.insert_pack_batch(conn, 1, "稀有", status="pending", qty_shot=receipt)
        with patch.object(Path, "unlink", side_effect=PermissionError("文件被占用")):
            warning = client.post(f"/packs/{cleanup}/delete", data={"token": token}, headers=fetch_headers)
        with closing(storage.connect(db)) as conn:
            out["弹窗删除成功但凭证被占用时返回警告"] = (
                warning.status_code == 200 and warning.get_json()["ok"] and "截图" in warning.get_json()["warning"]
                and pack_storage.get_pack_batch(conn, cleanup) is None and paths.data_absolute(receipt).is_file())

        no_csrf = client.post(
            "/packs/pending/bulk-confirm", data={"pack_type": "传说", "batch_id": str(bulk_one)},
            headers=fetch_headers,
        )
        empty_type = client.post(
            "/packs/pending/bulk-confirm", data={"token": token, "pack_type": "", "batch_id": str(bulk_one)},
            headers=fetch_headers,
        )
        unknown_bulk = client.post(
            "/packs/pending/bulk-confirm",
            data={"token": token, "pack_type": pack_storage.UNKNOWN_PACK_TYPE, "batch_id": str(bulk_one)},
            headers=fetch_headers,
        )
        empty_ids = client.post(
            "/packs/pending/bulk-confirm", data={"token": token, "pack_type": "传说"}, headers=fetch_headers,
        )
        no_eligible = client.post(
            "/packs/pending/bulk-confirm",
            data={"token": token, "pack_type": "传说", "batch_ids": f"{no_quantity},{other_account}"},
            headers=fetch_headers,
        )
        with closing(storage.connect(db)) as conn:
            before = pack_storage.pack_summary(conn, name_keys={storage.name_key("Pending A")})
            preserved = {
                batch_id: (pack_storage.get_pack_batch(conn, batch_id)["heirloom"],
                           pack_storage.get_pack_batch(conn, batch_id)["qty_shot"],
                           pack_storage.get_pack_batch(conn, batch_id)["reward_shot"])
                for batch_id in (bulk_one, bulk_two)
            }
        bulk = client.post(
            "/packs/pending/bulk-confirm",
            data={"token": token, "pack_type": "传说", "batch_id": [bulk_one, bulk_two, no_quantity, confirmed,
                   other_account, bulk_one], "batch_ids": f"{bulk_two},{no_quantity}"},
            headers=fetch_headers,
        )
        with closing(storage.connect(db)) as conn:
            rows = {batch_id: pack_storage.get_pack_batch(conn, batch_id)
                    for batch_id in (bulk_one, bulk_two, no_quantity, confirmed, other_account)}
            after = pack_storage.pack_summary(conn, name_keys={storage.name_key("Pending A")})
            type_totals = {row["pack_type"]: row["total"] for row in after["type_counts"]}
        out["批量确认校验 CSRF 与箱型，隔离账号并跳过无数量或非待核对项"] = (
            no_csrf.status_code == 403
            and empty_type.status_code == unknown_bulk.status_code == 400
            and empty_ids.status_code == no_eligible.status_code == 400
            and no_eligible.get_json()["error"] == "这些记录已经核对过了，或者还没填数量。"
            and bulk.status_code == 200 and bulk.get_json()["confirmed"] == 2
            and bulk.get_json()["confirmed_ids"] == [bulk_one, bulk_two]
            and no_eligible.get_json()["skipped"] == 2
            and bulk.get_json()["skipped"] == 3
            and all(rows[batch_id]["status"] == "confirmed" and rows[batch_id]["pack_type"] == "传说"
                    for batch_id in (bulk_one, bulk_two))
            and rows[no_quantity]["status"] == "pending" and rows[confirmed]["status"] == "confirmed"
            and rows[other_account]["status"] == "pending"
        )
        out["批量确认保留每条传家宝与凭证并更新保底和箱型统计"] = (
            all((rows[batch_id]["heirloom"], rows[batch_id]["qty_shot"], rows[batch_id]["reward_shot"])
                == preserved[batch_id] for batch_id in (bulk_one, bulk_two))
            and after["total"] == before["total"] + 5
            and after["spark_count"] == before["spark_count"] + 2
            and after["heirloom_count"] == before["heirloom_count"] + 1
            and after["pending_count"] == before["pending_count"] - 2
            and type_totals["传说"] == 5
        )
        retry = client.post(f"/packs/{unsafe}/edit", headers=fetch_headers,
                            data={**fields, "quantity": "1", "expected_heirloom": "1", "heirloom": "1"})
        with closing(storage.connect(db)) as conn:
            row = pack_storage.get_pack_batch(conn, unsafe)
            out["重新核对后可确认并保留补记的碎片"] = (
                retry.status_code == 200 and row["status"] == "confirmed" and row["heirloom"] == 1)


def pending_account_checks(out, folder):
    """待核对弹窗、批量确认按游戏账号编号分开：同名两个号不串，没归属的先认领。"""
    db = folder / "pending-accounts.db"
    with closing(storage.connect(db)) as conn:
        first, second = (game_accounts.allocate_account_id(conn) for _ in range(2))
        for account_id in (first, second):
            storage.insert_match(conn, {"player_name": "Twin", "ended_at": "2026-12-10 20:00:00", "account_id": account_id})
        mine, theirs, nobody = (pack_storage.insert_pack_batch(
            conn, 1, status="pending", player_name="Twin" if account_id else None, account_id=account_id,
        ) for account_id in (first, second, None))
    with patch.dict(panel_app.app.config, DB=db, TESTING=True):
        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]

        def seen(account):
            client.post("/account", data={"token": token, "account": str(account), "next": "/packs"})
            items = client.get("/packs/pending", headers={"X-Evo-Token": token}).get_json()["items"]
            return {item["batch_id"]: item["player_name"] for item in items}

        everyone, only_first = seen("all"), seen(first)
        reply = client.post("/packs/pending/bulk-confirm", headers={"X-Evo-Fetch": "1"}, data={
            "token": token, "pack_type": "稀有", "batch_id": [mine, theirs, nobody]}).get_json()
    out["待核对弹窗和批量确认只有当前账号的；全部账号时同名两号、未归属写得出是谁的"] = (
        set(only_first) == {mine} and set(everyone) == {mine, theirs, nobody}
        and len(set(everyone.values())) == 3 and everyone[nobody] == "未归属"
        and reply["confirmed_ids"] == [mine] and reply["skipped"] == 2)


def pending_page_checks(out, folder):
    db = folder / "pending-pages.db"
    with closing(storage.connect(db)) as conn, pack_storage.pack_transaction(conn):
        ids = [pack_storage.insert_pack_batch(conn, 1, status="pending") for _ in range(101)]
    with patch.dict(panel_app.app.config, DB=db, TESTING=True):
        client = panel_app.app.test_client()
        token = panel_app.app.config["TOKEN"]

        def page(offset):
            return client.get("/packs/pending", query_string={"offset": offset},
                              headers={"X-Evo-Token": token}).get_json()

        first = page(0)
        second = page(100)
        out["101 条待核对按最新顺序分页，偏移量容错，页间不重不漏"] = (
            first["pending_count"] == second["pending_count"] == 101
            and first["offset"] == 0 and first["has_more"] and len(first["items"]) == 100
            and second["offset"] == 100 and not second["has_more"] and len(second["items"]) == 1
            and [item["batch_id"] for item in first["items"] + second["items"]] == ids[::-1]
            and page(-1) == page("bad") == first and page(10 ** 30)["items"] == [])

        def bulk(selected, **fields):
            return client.post("/packs/pending/bulk-confirm", headers={"X-Evo-Fetch": "1"},
                               data={"token": token, "pack_type": "稀有", "batch_id": selected, **fields})

        excess = bulk(list(range(1, 202)))
        excess_csv = bulk([], batch_ids=",".join(map(str, range(1, 202))))
        unset = bulk([ids[0]], pack_type="__unset__")
        out["批量箱型占位值不能当作活动名提交"] = unset.status_code == 400 and "箱型" in unset.get_json()["error"]
        out["批量超过 200 条直接拒绝，不写入任何记录"] = (
            excess.status_code == excess_csv.status_code == 400
            and "200" in excess.get_json()["error"] and page(0) == first)
        label = '<活动箱 "纪念" & 限定>'
        loaded = [item["batch_id"] for item in first["items"]]
        confirmed = bulk(loaded * 2, custom_type=label)
        remaining = page(0)
        out["200 个编号按首次出现顺序去重，处理完首页从偏移 0 续载最后一条"] = (
            confirmed.status_code == 200 and confirmed.get_json()["confirmed_ids"] == loaded
            and confirmed.get_json()["skipped"] == 0 and remaining["pending_count"] == 1
            and not remaining["has_more"] and remaining["items"] == second["items"])

        html = client.get("/packs").text
        options = html.partition('id="pack-review-bulk-type"')[2].partition("</select>")[0]
        escaped = "&lt;活动箱 &#34;纪念&#34; &amp; 限定&gt;"
        out["弹窗批量箱型首项默认未选，自定义活动箱的选项值和文字都转义"] = (
            options.partition(">")[2].lstrip().startswith('<option value="__unset__" selected>选择箱型</option>')
            and options.count(" selected") == 1 and f'<option value="{escaped}">{escaped}</option>' in options
            and label not in html)


def account_checks(out, folder):
    db = folder / "pack-accounts.db"
    frame = BLACK[:24, :48]
    shared = save_receipt_webp(frame + 60)
    exclusive = save_receipt_webp(frame + 120)
    token = panel_app.app.config["TOKEN"]

    def match(conn, name, time):
        return storage.insert_match(conn, {"player_name": name, "ended_at": f"2026-12-01 {time}:00"})

    def row_ids(html):
        return {int(value) for value in re.findall(r'id="pack-(\d+)"', html)}

    def progress(html, value):
        return f'<span class="num">{value}</span><span class="num packs-spark-target"> / 500</span>' in html

    def pity_open(html):
        """初始包数那一栏：展开 True，收进齿轮 False，没有这一栏或齿轮和它对不上 None。"""
        form = re.search(r'<form class="packs-pity-form"[^>]*>', html)
        gear = re.search(r'<button[^>]*id="pity-toggle"[^>]*aria-expanded="(true|false)"', html)
        if not form or not gear or (gear[1] == "true") == (" hidden" in form[0]):
            return None
        return gear[1] == "true"

    with patch.dict(panel_app.app.config, DB=db, TESTING=True):
        client = panel_app.app.test_client()

        def select(account):
            return client.post("/account", data={"token": token, "account": account, "next": "/packs"},
                               follow_redirects=True).text

        def save_base(value, **extra):
            return client.post("/packs/pity-base", data={"pity_base": value, "token": token, **extra})

        empty = client.get("/packs").text
        out["空表显示指定空状态文案和初始包数表单"] = (
            "还没有使用Evo开过任何箱子哦" in empty
            and "用 Evo 之前，上次出传家宝以后开了多少包" in empty
            and "只累计" not in empty
            and "共 <span class=\"num\">0</span> 次" in empty)
        out["没填过初始包数时，这一栏直接展开，右上角有齿轮"] = pity_open(empty)
        out["顶上常驻的测试提示带 Evo Pool 链接"] = (
            empty.count('class="packs-beta"') == 1 and 'href="https://pool.evotracker.cn/"' in
            empty.split('class="packs-beta"', 1)[1].split("</section>", 1)[0])
        denied = client.post("/packs/pity-base", data={"pity_base": "120"})
        bad_token = save_base("120", token="wrong")
        bad_values = ("-1", "500", "1.5", "1_2", "1e2", "", "9" * 5000)
        bad_replies = [save_base(value) for value in bad_values]
        out["初始包数要求正确的 CSRF token 和 0 到 499 的整数"] = (
            denied.status_code == bad_token.status_code == 403
            and all(reply.status_code == 302 for reply in bad_replies)
            and pack_storage.pity_bases(db.name) == {})
        saved = save_base("120", next="//another.host/packs")
        with closing(storage.connect(db)) as conn:
            unknown = pack_storage.insert_pack_batch(conn, 3, "稀有", recorded_at="2026-12-01 19:00:00")
        out["未识别账号的初始包数按 default 保存，拒绝站外返回地址"] = (
            saved.status_code == 302 and saved.location == "/packs"
            and pack_storage.pity_bases(db.name) == {"default": 120}
            and progress(client.get("/packs").text, 123))
        save_base("0")
        out["填过初始包数（填 0 也算）以后，这一栏收进齿轮"] = pity_open(client.get("/packs").text) is False
        save_base("120")

        with closing(storage.connect(db)) as conn:
            old_match = match(conn, "Old A", "20:00")
            account_a = storage.accounts(conn)[0]["id"]
            match(conn, "Player A", "20:10")
            storage.sync_names(conn)
            storage.answer_name(conn, "Player A", account_a)
            # 历史名字的最后一局已删除，账号对照表仍然保有这个名字。
            conn.execute("DELETE FROM matches WHERE match_id = ?", (old_match,))
            conn.commit()
            a = pack_storage.insert_pack_batch(conn, 4, "史诗", player_name="Old\tA", qty_shot=exclusive)
            named_a = pack_storage.insert_pack_batch(conn, 2, "传说", player_name="Player A", qty_shot=shared)
            unattributed = pack_storage.insert_pack_batch(conn, 1, "哥斯拉", player_name="未归属")
        one = client.get("/packs").text
        out["一个账号时展示所有流水且未归属计入保底，不显示未归属横幅，首个账号承接默认值"] = (
            progress(one, 129) and row_ids(one) == {unknown, a, named_a, unattributed}
            and "未归属开箱记录" not in one
            and pack_storage.pity_bases(db.name) == {str(account_a): 120})
        with closing(storage.connect(db)) as conn:
            match(conn, "Player B", "20:20")
            account_b = next(row["id"] for row in storage.accounts(conn) if row["name"] == "Player B")
            b = pack_storage.insert_pack_batch(conn, 11, "稀有", player_name="Player B",
                                               qty_shot=str(paths.data_absolute(shared)))
            event_b = pack_storage.insert_pack_batch(conn, 1, "哥斯拉", player_name="Player B")
        html_b = select(str(account_b))
        html_a = select(str(account_a))
        unowned_page = client.get("/packs?unowned=1").text
        out["切换账号隔离记录、所有曾用名、箱型统计和保底，两号以上显示未归属横幅且绝不串入具体账号"] = (
            row_ids(html_a) == {a, named_a} and progress(html_a, 126) and "哥斯拉" not in
            html_a.split("箱型分类统计", 1)[1].split("开箱记录", 1)[0]
            and "未归属开箱记录" in html_a and "data-evo-confirm=" in html_a
            and row_ids(unowned_page) == {unknown, unattributed}
            and row_ids(html_b) == {b, event_b} and progress(html_b, 11)
            and client.get(f"/packs/shot/{b}/qty").status_code == 404)
        all_html = select("all")
        all_save = save_base("200")
        out["全部账号显示完整流水和分类统计，保底提示切换具体账号"] = (
            row_ids(all_html) == {unknown, a, named_a, unattributed, b, event_b}
            and "火花保底按游戏账号计算" in all_html and "packs-spark-value" not in all_html
            and 'name="pity_base"' not in all_html and all_save.status_code == 302
            and pack_storage.pity_bases(db.name) == {str(account_a): 120})
        select(str(account_b))
        saved_b = save_base("200", next="/packs?type=rare")
        manual = client.post("/packs/manual", data={"token": token, "quantity": "1", "pack_type": "稀有"})
        with closing(storage.connect(db)) as conn:
            row = conn.execute("SELECT player_name, account_id FROM pack_batches WHERE source = 'manual'").fetchone()
        b_after_manual = client.get("/packs").text
        a_after_switch = select(str(account_a))
        out["手动补记使用当前账号与游戏名，两账号可独立设置初始包数"] = (
            saved_b.location == "/packs?type=rare" and manual.status_code == 302
            and row["player_name"] == "Player B" and row["account_id"] == account_b
            and progress(b_after_manual, 212) and progress(a_after_switch, 126))
        drop = client.post("/packs/manual", data={"token": token, "quantity": "5",
                                                 "pack_type": "稀有", "heirloom": "1"})
        after = client.get("/packs").text
        save_after_drop = save_base("250")
        client.post("/packs/manual", data={"token": token, "quantity": "2", "pack_type": "史诗"})
        out["确认传家宝后进度归零并隐藏初始包数表单，新开箱从零累计"] = (
            drop.status_code == save_after_drop.status_code == 302
            and progress(after, 0) and 'name="pity_base"' not in after
            and pack_storage.pity_bases(db.name) == {str(account_a): 120, str(account_b): 200}
            and progress(client.get("/packs").text, 2) and progress(select(str(account_b)), 212))

        deleted = client.post("/accounts/delete", data={"token": token, "account": str(account_a)}, follow_redirects=True)
        with closing(storage.connect(db)) as conn:
            remaining, _ = pack_storage.list_pack_batches(conn)
            totals = {row["pack_type"]: row["total"] for row in pack_storage.pack_summary(conn)["type_counts"]}
        out["删账号清理曾用名下的开箱和初始包数，保留其他账号、无名记录和共享凭证"] = (
            deleted.status_code == 200 and "4 次开箱记录" in deleted.text
            and {row["player_name"] for row in remaining} == {None, "Player B", "未归属"}
            and totals == {"稀有": 15, "哥斯拉": 2}
            and pack_storage.pity_bases(db.name) == {str(account_b): 200}
            and paths.data_absolute(shared).is_file() and not paths.data_absolute(exclusive).exists())
        with closing(storage.connect(db)) as conn:
            storage.answer_account(conn, account_b)
            match(conn, "Player C", "20:30")
            account_c = next(row["id"] for row in storage.accounts(conn) if row["name"] == "Player C")
        select(str(account_c))
        save_base("300")
        client.post("/accounts/answer", data={"token": token, "name": "Player C", "account": str(account_b)})
        with closing(storage.connect(db)) as conn:
            match(conn, "Player D", "20:40")
            account_d = next(row["id"] for row in storage.accounts(conn) if row["name"] == "Player D")
        out["合并游戏账号后保留目标账号已设置的初始包数 且旧编号单调递增不复用"] = (
            account_d > account_c and pack_storage.pity_bases(db.name) == {str(account_b): 200}
            and progress(select(str(account_d)), 0))


def backup_base_checks(out, folder):
    src = folder / "base-source.db"
    dst = folder / "base-destination.db"
    restored = folder / "base-restored.db"
    for db, names in ((src, ("B", "A", "C")), (dst, ("A", "B")), (restored, ("D",))):
        with closing(storage.connect(db)) as conn:
            for i, name in enumerate(names):
                storage.insert_match(conn, {"player_name": name, "ended_at": f"2026-12-02 22:0{i}:00"})
            storage.accounts(conn)
    app_settings.set_value(pack_storage.PITY_BASE_KEY, {
        **app_settings.get(pack_storage.PITY_BASE_KEY, {}),
        src.name: {"1": 120, "2": 240, "3": 360, "default": 0},
        dst.name: {"2": 5},
        restored.name: {"5": 7},
    })
    archive, _ = cloud_backup.make_archive(src)
    with patch.object(cloud_backup.game_detect, "game_running", return_value=False), \
         patch.object(cloud_backup.account, "call", return_value=archive):
        cloud_backup.merge("test-device", "2026-12-02", dst)
        cloud_backup.restore("test-device", "2026-12-02", restored)
    out["云备份恢复初始包数，合并按本机账号编号补值并保留本机已设置的值"] = (
        pack_storage.pity_bases(dst.name) == {"1": 240, "2": 5, "3": 360, "default": 0}
        and pack_storage.pity_bases(restored.name) == {"1": 120, "2": 240, "3": 360, "default": 0})


def main():
    print("开箱库升级、保底、备份合并和面板安全")
    out = {}
    folder = paths.DATA_DIR / "pack-panel-tests"
    folder.mkdir()
    catalog_checks(out, folder)
    storage_checks(out, folder)
    route_v10_checks(out, folder)
    pity_checks(out, folder)
    merge_overlap_checks(out, folder)
    cold_single_checks(out, folder)
    panel_checks(out, folder)
    pending_modal_checks(out, folder)
    pending_account_checks(out, folder)
    pending_page_checks(out, folder)
    account_checks(out, folder)
    backup_base_checks(out, folder)
    return report(out)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
