"""云备份合并性能与数据等价契约测试：子表常数次批量读取、PRAGMA 元数据收敛、旧库缺表缺列兼容、同名多账号赛季区分与幂等重合并。

运行：python tests/test_cloud_backup_merge.py
"""

import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "code"))
sys.path.insert(0, str(ROOT / "tests"))

from fake_game import report  # noqa: E402  要在项目代码之前导入（设置临时数据文件夹）

import cloud_backup  # noqa: E402
import game_accounts  # noqa: E402
import platform_account  # noqa: E402
import storage  # noqa: E402


def _add_match(conn, player_name, idx, *, account_id=None, damage=1000):
    day = 1 + (idx // 24)
    hour = idx % 24
    return storage.insert_match(conn, {
        "started_at": f"2026-11-{day:02d} {hour:02d}:00:00",
        "ended_at": f"2026-11-{day:02d} {hour:02d}:15:00",
        "player_name": player_name,
        "account_id": account_id,
        "mode": "ranked",
        "map": "世界边缘",
        "legend": "恶灵",
        "placement": 3,
        "kills": 4,
        "damage": damage,
        "rp_delta": 30,
        "needs_review": 0,
    })


def _add_season(conn, player_name, season, *, account_id=None, games=50, kind="all", status="saved",
                read_at="2026-11-20 20:00:00"):
    conn.execute(
        "INSERT INTO season_stats (player_name, season, kind, season_name, games, wins, damage, kills, read_at, status, account_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (player_name, season, kind, f"第{season}赛季", games, 5, games * 500, games * 2, read_at, status, account_id),
    )


def _trace_merge(main_db, src_db, mapping=None):
    sql_log = []
    with closing(storage.connect(main_db)) as conn:
        conn.execute("ATTACH DATABASE ? AS src", (str(src_db),))
        try:
            conn.set_trace_callback(sql_log.append)
            conn.execute("BEGIN")
            counts = cloud_backup._merge_tables(conn, mapping)
            conn.commit()
        finally:
            conn.set_trace_callback(None)
            conn.execute("DETACH DATABASE src")
    return counts, sql_log


def _sql_stats(sql_log):
    selects = [s for s in sql_log if s.lstrip().upper().startswith("SELECT")]
    pragmas = [s for s in sql_log if s.lstrip().upper().startswith("PRAGMA")]
    return selects, pragmas


def sql_budget_and_idempotency_checks(folder):
    """Red-on-base 契约：合并 50 局含三张子表与赛季数据时 SELECT 与 PRAGMA 保持常数级，重复合并零子表扫描。"""
    out = {}
    main_db = folder / "budget_main.db"
    src_db = folder / "budget_src.db"

    with closing(storage.connect(main_db)) as conn:
        storage.sync_names(conn)

    with closing(storage.connect(src_db)) as conn:
        for i in range(50):
            mid = _add_match(conn, "Alpha", i, damage=1000 + i)
            storage.save_teammates(conn, mid, [
                {"slot": "left", "name": f"MateL{i}", "player_id": f"10{i:03d}", "legend": "命脉", "kills": 2},
                {"slot": "right", "name": f"MateR{i}", "player_id": f"20{i:03d}", "legend": "直布罗陀", "kills": 1},
            ])
            storage.save_readings(conn, mid, "总结页", {"damage": 1000 + i, "kills": 4}, f"2026-11-01 00:{i:02d}:00")
            storage.save_weapon_holds(conn, mid, [("r301", 0.0, 60.0), ("pk", 60.0, 120.0)])
        for i in range(10):
            storage.save_lobby(conn, {
                "read_at": f"2026-11-10 10:{i:02d}:00", "player_name": "Alpha",
                "rank_tier": "钻石", "rank_division": "II", "rank_progress": 100 + i * 10, "score": 14100 + i * 10,
            })
        for i in range(20):
            _add_season(conn, "Alpha", i + 1, games=10 + i, read_at=f"2026-11-12 12:{i:02d}:00")
        storage.sync_names(conn)
        conn.commit()

    counts, sql_log = _trace_merge(main_db, src_db, mapping={1: 1})
    selects, pragmas = _sql_stats(sql_log)
    out[f"合并 50 局含三张子表与赛季：SELECT 次数保持常数级（实测 {len(selects)} <= 15）"] = len(selects) <= 15
    out[f"合并 50 局含三张子表与赛季：PRAGMA 次数每表最多两次（实测 {len(pragmas)} <= 14）"] = len(pragmas) <= 14

    with closing(storage.connect(main_db)) as conn:
        m_cnt = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        t_cnt = conn.execute("SELECT COUNT(*) FROM teammates").fetchone()[0]
        r_cnt = conn.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
        w_cnt = conn.execute("SELECT COUNT(*) FROM weapon_holds").fetchone()[0]
        l_cnt = conn.execute("SELECT COUNT(*) FROM lobby_readings").fetchone()[0]
        s_cnt = conn.execute("SELECT COUNT(*) FROM season_stats").fetchone()[0]
        orphan_children = conn.execute(
            "SELECT COUNT(*) FROM teammates WHERE match_id NOT IN (SELECT match_id FROM matches)"
        ).fetchone()[0]
    out["批量预读合入后对局、三张子表、大厅与赛季行数完全准确且无悬空外键"] = (
        counts == {"matches": 50, "lobby": 10, "seasons": 20, "packs": 0}
        and (m_cnt, t_cnt, r_cnt, w_cnt, l_cnt, s_cnt, orphan_children) == (50, 100, 100, 100, 10, 20, 0)
    )

    counts2, sql_log2 = _trace_merge(main_db, src_db, mapping={1: 1})
    child_scans = [
        s for s in sql_log2
        if any(f"src.{t}" in s for t in cloud_backup.CHILD_TABLES) and s.lstrip().upper().startswith("SELECT")
    ]
    out["重复合并幂等且 id_map 为空时零次扫描子表"] = (
        counts2 == {"matches": 0, "lobby": 0, "seasons": 0, "packs": 0} and len(child_scans) == 0
    )
    return out


def legacy_schema_compat_checks(folder):
    """跨版本旧库缺表（无 readings/weapon_holds/season_stats/pack_batches）与缺列（无 account_id）安全降级。"""
    out = {}
    main_db = folder / "legacy_main.db"
    src_db = folder / "legacy_src.db"

    storage.connect(main_db).close()
    with closing(sqlite3.connect(src_db)) as raw:
        raw.execute(storage.NAME_TABLE)
        raw.execute(
            "CREATE TABLE matches (match_id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, ended_at TEXT, "
            "player_name TEXT, mode TEXT, damage INTEGER, account_id INTEGER)"
        )
        raw.execute(
            "CREATE TABLE teammates (match_id INTEGER NOT NULL, slot TEXT NOT NULL, name TEXT, kills INTEGER, "
            "PRIMARY KEY (match_id, slot))"
        )
        raw.execute(
            "CREATE TABLE lobby_readings (reading_id INTEGER PRIMARY KEY AUTOINCREMENT, read_at TEXT NOT NULL, "
            "player_name TEXT, rank_tier TEXT, score INTEGER)"
        )
        raw.execute(
            "INSERT INTO matches (started_at, ended_at, player_name, mode, damage) "
            "VALUES ('2026-10-01 20:00:00', '2026-10-01 20:15:00', 'LegacyPlayer', 'ranked', 1800)"
        )
        raw.execute("INSERT INTO teammates (match_id, slot, name, kills) VALUES (1, 'left', 'OldMate', 3)")
        raw.execute(
            "INSERT INTO lobby_readings (read_at, player_name, rank_tier, score) "
            "VALUES ('2026-10-01 20:20:00', 'LegacyPlayer', '白金', 8500)"
        )
        raw.commit()

    counts, _ = _trace_merge(main_db, src_db, mapping={})
    with closing(storage.connect(main_db)) as conn:
        m = conn.execute("SELECT player_name, damage, account_id FROM matches").fetchone()
        t = conn.execute("SELECT name, kills, legend FROM teammates").fetchone()
        lb = conn.execute("SELECT player_name, score, account_id FROM lobby_readings").fetchone()
    out["旧库缺表缺列安全降级合入且不抛异常"] = (
        counts == {"matches": 1, "lobby": 1, "seasons": 0, "packs": 0}
        and tuple(m) == ("LegacyPlayer", 1800, None)
        and tuple(t) == ("OldMate", 3, None)
        and tuple(lb) == ("LegacyPlayer", 8500, None)
    )
    return out


def skip_existing_and_orphan_child_checks(folder):
    """已有对局跳过保留本机数据，源端已跳过局的子表与孤立 match_id 绝不串挂。"""
    out = {}
    main_db = folder / "skip_main.db"
    src_db = folder / "skip_src.db"

    with closing(storage.connect(main_db)) as conn:
        m1 = _add_match(conn, "Main", 1, damage=1111)
        storage.save_teammates(conn, m1, [{"slot": "left", "name": "LocalMate", "kills": 5}])
        conn.commit()

    with closing(storage.connect(src_db)) as conn:
        s1 = _add_match(conn, "Main", 1, damage=9999)
        storage.save_teammates(conn, s1, [{"slot": "right", "name": "RemoteDupMate", "kills": 9}])
        s2 = _add_match(conn, "Main", 2, damage=2222)
        storage.save_teammates(conn, s2, [{"slot": "left", "name": "NewMate", "kills": 2}])
        storage.save_readings(conn, s2, "总结页", {"damage": 2222}, "2026-11-01 02:15:00")
        storage.save_weapon_holds(conn, s2, [("r99", 0.0, 90.0)])
        # 构造孤立子表记录 验证静默忽略且不串挂
        conn.execute("INSERT INTO teammates (match_id, slot, name, kills) VALUES (99999, 'left', 'GhostMate', 0)")
        conn.execute("INSERT INTO readings (match_id, field, source, value) VALUES (99999, 'damage', '总结页', 1)")
        conn.execute("INSERT INTO weapon_holds (match_id, weapon, start_s, end_s) VALUES (99999, 'r301', 0.0, 10.0)")
        conn.commit()

    counts, _ = _trace_merge(main_db, src_db, mapping={})
    with closing(storage.connect(main_db)) as conn:
        rows = {r["damage"]: r["match_id"] for r in conn.execute("SELECT match_id, damage FROM matches")}
        mates_m1 = [r["name"] for r in conn.execute("SELECT name FROM teammates WHERE match_id = ?", (rows[1111],))]
        mates_m2 = [r["name"] for r in conn.execute("SELECT name FROM teammates WHERE match_id = ?", (rows[2222],))]
        all_mates = [r["name"] for r in conn.execute("SELECT name FROM teammates")]
        all_readings = conn.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
        all_weapons = conn.execute("SELECT COUNT(*) FROM weapon_holds").fetchone()[0]
    out["已有局保留本机伤害与队友、新局子表正确重挂、孤立与跳过局子表不串挂"] = (
        counts["matches"] == 1
        and set(rows) == {1111, 2222}
        and mates_m1 == ["LocalMate"]
        and mates_m2 == ["NewMate"]
        and set(all_mates) == {"LocalMate", "NewMate"}
        and all_readings == 1
        and all_weapons == 1
    )
    return out


def same_name_season_stats_checks(folder):
    """同名两账号在源端各有赛季记录时按账号分别保留，单账号重复项按 seen_plain 跳过。"""
    out = {}
    main_db = folder / "season_main.db"
    src_db = folder / "season_src.db"

    id_a = platform_account.PlatformIdentity("steam", platform_account.hash_identity("steam", "76561198000010001"), "Twin", "test")
    id_b = platform_account.PlatformIdentity("steam", platform_account.hash_identity("steam", "76561198000010002"), "Twin", "test")
    id_solo = platform_account.PlatformIdentity("steam", platform_account.hash_identity("steam", "76561198000010003"), "Solo", "test")
    id_other = platform_account.PlatformIdentity("steam", platform_account.hash_identity("steam", "76561198000010004"), "SoloOther", "test")

    with closing(storage.connect(main_db)) as conn:
        acct_a = game_accounts.resolve_platform_account(conn, id_a, player_name="Twin")
        acct_b = game_accounts.resolve_platform_account(conn, id_b, player_name="Twin")
        acct_solo = game_accounts.resolve_platform_account(conn, id_solo, player_name="Solo")
        _add_season(conn, "Twin", 31, account_id=acct_a, games=100)
        _add_season(conn, "Solo", 31, account_id=acct_solo, games=50)
        conn.commit()

    with closing(storage.connect(src_db)) as conn:
        src_a = game_accounts.resolve_platform_account(conn, id_a, player_name="Twin")
        src_b = game_accounts.resolve_platform_account(conn, id_b, player_name="Twin")
        src_solo_other = game_accounts.resolve_platform_account(conn, id_other, player_name="SoloOther")
        # 同名两号在 src 各有一行（plain_counts == 2）：acct_a 已有应跳过，acct_b 应保留
        _add_season(conn, "Twin", 31, account_id=src_a, games=120, read_at="2026-11-21 20:00:00")
        _add_season(conn, "Twin", 31, account_id=src_b, games=220, read_at="2026-11-21 20:01:00")
        # 单号重复项（plain_counts == 1 且 plain in seen_plain）：即便映射为不同编号也应跳过
        _add_season(conn, "Solo", 31, account_id=src_solo_other, games=99, read_at="2026-11-21 20:02:00")
        conn.commit()

    mapping = {src_a: acct_a, src_b: acct_b, src_solo_other: acct_b}
    counts, _ = _trace_merge(main_db, src_db, mapping=mapping)
    with closing(storage.connect(main_db)) as conn:
        twin_rows = sorted(
            (r["account_id"], r["games"])
            for r in conn.execute("SELECT account_id, games FROM season_stats WHERE player_name = 'Twin'")
        )
        solo_rows = [
            (r["account_id"], r["games"])
            for r in conn.execute("SELECT account_id, games FROM season_stats WHERE player_name = 'Solo'")
        ]
    out["同名多账号 season_stats 按账号分别保留，单账号重复项按 seen_plain 跳过"] = (
        counts["seasons"] == 1
        and twin_rows == sorted([(acct_a, 100), (acct_b, 220)])
        and solo_rows == [(acct_solo, 50)]
    )
    return out


def main():
    with tempfile.TemporaryDirectory(prefix="evo-merge-test-") as tmp:
        folder = Path(tmp)
        checks = {
            **sql_budget_and_idempotency_checks(folder),
            **legacy_schema_compat_checks(folder),
            **skip_existing_and_orphan_child_checks(folder),
            **same_name_season_stats_checks(folder),
        }
    print("云备份合并（子表批量预读、列元数据缓存、Counter 赛季去重与数据等价契约）")
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
