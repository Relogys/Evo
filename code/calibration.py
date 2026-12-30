"""大厅校准：用前后两次大厅读到的总分，核对中间各局的 RP、补上中间各局的段位（2026-10-18 用户决定：总分以大厅为准，是最高优先级）。

前后两次大厅读数之间的排位局，RP 加起来应该等于两次总分之差（总分 = 段位换算成的连续分数，见 ranks.score）：
- 对得上：没问题
- 只缺一局的 RP（比如没进经验值页、成盒后提前回了大厅）：用差值补上，来源记"大厅校准"。
  先按最近的参照点算（fix_rps，2026-11-13 用户同意）：中间几局读到了经验值页的段位，就等于知道了那几局结束时的总分，
  两次大厅之间分成好几小段；缺 RP 的那局只用它所在那一小段的前后总分算，别的小段里读错的 RP 不会算到它头上。
  大厅的总分不变，只是差值分得更准：2026-11-04 用户本机一局按两次大厅之差补成 -62，按前后经验值页的段位是 -38，
  差的 24 多半来自另一局对局中读的 +24（按段位算是 0），改过来以后那次回大厅显示一行校准分数 -24。
  这样也能补上两次大厅之间缺好几局 RP、但每一小段只缺一局的。以前按两次大厅之差补的，和按小段算的不一样时改过来；
  前后跨了大段（升段奖励、降段保护）、模式没读出的局不补；用户在战绩页改过 RP 的局不动。
  小段算不出时，照旧看两次大厅：整段只缺一局、没跨大段，就用差值补
- 对不上（某局的 RP 读错了、缺两局以上、跨大段的升段奖励和降段保护、没开 Evo 时打过、别人用这个号打过）：
  不标待确认，战绩页在那次回大厅的位置显示一行"校准分数"（总分之差 − 中间各局 RP 之和，见 adjustments）。
  2026-11-11 用户决定：以前对不上就把中间各局全标待确认，打完直接重新匹配的玩家两次大厅之间常隔十几局，
  一局的 RP 读错（比如右上角的 -38 赛后被免扣）整页都标黄。校准行不存进数据库，打开页面时现算：
  玩家在战绩页把某局的 RP 改对，校准行就跟着变小或消失。总览页的 RP 合计、场均 RP 不算校准行（用户决定）
- 两次大厅中间换了赛季（config/seasons.json，段位重置）：只写日志，也不显示校准行
- 读错的大厅读数（drop_misreads，2026-11-13 用户决定）：前后两次读到的总分一样、中间没打过排位，夹在中间那一次不一样的，
  删掉再核对（分数不会变了又变回去）。每次回大厅、开始记录、打开面板时看一遍。已经传到小程序的不跟着删
只看同一个玩家名的局（多账号），还不知道玩家名的局也算进去。

补段位（2026-11-11 用户定的规则）：一局的段位本来只有经验值页一个来源，玩家常常不看经验值页、在总结页直接排下一局，
连打几局才回一次大厅，约一半排位局没有段位（见 docs/识别经验.md"约一半排位局没有段位"）。
- 大厅之前最近的那一局没有段位（没进经验值页）：它结束后的段位就是这次大厅读到的，直接补上（仅补排位局或模式没读出但有 RP 的局；
  匹配等不算排位的局、模式没读出又没有 RP 的局、那一局结束一小时以后才读到的大厅、那一局是上个赛季的都不补，见 FILL_WITHIN）
- 其余的（fill_ranks）：参照点是大厅读数（一次回大厅读到几次的，下一段从最后一次算起）和段位完整的局（经验值页读到的）。
  两个参照点之间没有段位的排位局，用各局 RP 从前往后一路加、从后往前一路减，算出每局结束后的总分，换算成段位（ranks.rank_at）
- 前后两个参照点是同一个大段：中间的局都是这个大段，大段一定补。段和段内分数：RP 都有、加起来对得上就补；
  只缺一局的 RP，用前后之差推出它（在 RP_RANGE 里才算）再补；缺两局以上，从两头各推到缺 RP 的那局为止。
  RP 对不上、算不到、算出来出了这个大段的，只补大段
- 跨了大段（可能有升段奖励、降段保护）：只在 RP 都有、加起来正好对得上时补
- 不补：两个参照点中间换了赛季、只有一头有参照点的、匹配等不算排位的局。模式没读出、又没有 RP 的局可能是排位，
  不补它，RP 当作不知道（推到它这里就断了）。大师、猎杀者不分段（分数的写法没核实）：前后一样时只补大段
- "大厅校准"补出来的 RP 不当作读到的：它是用前后之差凑出来的，可能把别的局读错的部分吸进去（见上面 -62 那局）；
  用户在战绩页改过的 RP 当作读到的
- 只补空着的项，经验值页读到的段位不改（读到了段、没读到段内分数的：算出来的段一样才补分数）；例外是段数读错的，见下面"经验值页读错段数"。补上的在 readings 表
  记一行（来源"大厅校准"），推出来的局不当参照点
- 每次回大厅补这个账号的（calibrate）；开始记录、打开面板时补所有账号以前的局（匿名统计、小程序同步看到这一局变了会重发）

经验值页读错段数（fix_misread_ranks，2026-12-02 用户同意）："▶ 白银 Ⅱ"会读成"ⅡI"，当前段位往回推成白银 IV
（日志 SYWKJG：白银 III 的 8 局全错，大厅读到的是对的）。从大厅读数和段位核对过的局出发，往后一路加、往前一路减各局 RP，
推出的总分和读到的只差在段数上（同一个段位、差一段、段内进度一样）就改过来；中间只缺一局 RP 时，照读到的段位
那局的 RP 不合理、换成挨着的一段才合理的也改。分不清就不改、也不拿它当参照点。照读错的邻居推出来的段位一起改。
在补 RP（fix_rps）、补段位之前做，下面按改过的段位算。经验值页刚读到时记录程序先核对一遍（post_match.rank_anchor）
"""

from bisect import bisect_right
from collections import namedtuple
from datetime import datetime, timedelta
import threading

import game_accounts
import modes
import ranks
import seasons
import storage
from post_match import (RANK_CHECK_GAP, SOURCE_LOBBY, SOURCE_RANK_CHECK, _split_notes, checked_ranks, recheck_hud_rps,
                        settle, update_unedited)

RP_RANGE = (-200, 600)  # 补出来的 RP 不在这个范围里，说明中间还有别的变化（掉线惩罚、赛季重置……），不补
OLD_NOTE = "大厅校准："  # 以前对不上时写进各局备注的开头（见 clear_old_flags）
# 一局结束多久以内读到的大厅，才把段位补给那一局。打完回大厅一般只要几分钟；隔得久了中间可能换了赛季（段位重置）、
# 在别处打过：2026-11-03 第 31 赛季开始时，上一局是 10-27 没有段位的钻石局，会被补成新赛季的白银 I
FILL_WITHIN = timedelta(hours=1)
STAMP = "%Y-%m-%d %H:%M:%S"  # 数据库里时间的写法
RANK_FIELDS = ("rank_tier", "rank_division", "rank_progress")
# 补段位的参照点：time 时间；score 总分；tier 大段；match 是一局时为那一局（大厅读数为 None）
Point = namedtuple("Point", "time score tier match")


def _same_player(row_name, name):
    return name is None or row_name is None or storage.same_name(row_name, name)


def _row_account(row):
    try:
        return row["account_id"]
    except (KeyError, IndexError, TypeError):
        return None


def _owner_index(rows, conn=None):
    """计算唯一归属映射与单账号标识 同名多号不进唯一映射"""
    by_name = {}
    all_accts = set()
    seen_pairs = set()
    for r in rows:
        acct = _row_account(r)
        if acct is None:
            continue
        all_accts.add(acct)
        pn = r["player_name"]
        if pn:
            pair = (acct, pn)
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                by_name.setdefault(storage.name_match_key(pn), set()).add(acct)
    if conn is not None:
        tables = ["lobby_readings", "matches"]
        for extra in ("deleted_matches", "calibration_offsets"):
            if game_accounts._has_table(conn, extra):
                tables.append(extra)
        for table in tables:
            for r in conn.execute(
                f"SELECT DISTINCT account_id, player_name FROM {table} WHERE account_id IS NOT NULL"
            ):
                all_accts.add(r["account_id"])
                pn = r["player_name"]
                if pn:
                    pair = (r["account_id"], pn)
                    if pair not in seen_pairs:
                        seen_pairs.add(pair)
                        by_name.setdefault(storage.name_match_key(pn), set()).add(r["account_id"])
        for r in conn.execute("SELECT name_key, account_id FROM player_names"):
            all_accts.add(r["account_id"])
            pair = (r["account_id"], r["name_key"])
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                by_name.setdefault(storage.name_match_key(r["name_key"]), set()).add(r["account_id"])
    unique_owners = {k: next(iter(aids)) for k, aids in by_name.items() if len(aids) == 1}
    sole_account = next(iter(all_accts)) if len(all_accts) == 1 else None
    return unique_owners, sole_account


def _same_owner(row, target_name, target_account=None, *, legacy_only=False, unique_owners=None, sole_account=None):
    """按 account_id 判定同账号 唯一归属某账号的未归属行并入该账号桶 同名多号歧义行仍隔离"""
    row_acct = _row_account(row)
    if legacy_only:
        if target_name is None:  # 无名 legacy 桶只处理还没认出名字的未归属行
            return row_acct is None and row["player_name"] is None
        return row_acct is None and _same_player(row["player_name"], target_name)
    if target_account is not None:
        if row_acct is not None:
            return row_acct == target_account
        if row["player_name"]:
            return (unique_owners or {}).get(storage.name_match_key(row["player_name"])) == target_account
        return sole_account == target_account
    if target_account is None and row_acct is not None:
        return False
    return _same_player(row["player_name"], target_name)


def _owner_keys(rows, name=None, account_id=None, *, unique_owners=None, sole_account=None):
    """按归属分桶 已归属账号各一桶 仅对多号歧义或无映射未归属行建 legacy 桶"""
    unique_owners = unique_owners or {}
    if account_id is not None:
        return [(account_id, name, False)]
    if name is not None:
        aids = sorted({_row_account(r) for r in rows
                       if _row_account(r) is not None and r["player_name"] and storage.same_name(r["player_name"], name)})
        if not aids:
            mapped = unique_owners.get(storage.name_match_key(name))
            if mapped is not None:
                aids = [mapped]
        keys = [(aid, None, False) for aid in aids]
        if storage.name_match_key(name) not in unique_owners and any(
                _row_account(r) is None and r["player_name"] and storage.same_name(r["player_name"], name) for r in rows):
            keys.append((None, name, True))
        return keys or [(None, name, False)]
    acct_ids = sorted({_row_account(r) for r in rows if _row_account(r) is not None})
    keys = [(aid, None, False) for aid in acct_ids]
    legacy_names = sorted({
        storage.name_key(r["player_name"]) for r in rows
        if _row_account(r) is None and r["player_name"]
        and storage.name_match_key(r["player_name"]) not in unique_owners
    })
    keys += [(None, n, True) for n in legacy_names]
    if sole_account is None and any(_row_account(r) is None and not r["player_name"] for r in rows):
        keys.append((None, None, True))  # 多号或纯旧库时无名未归属行单独一桶
    return keys or [(None, None, False)]


def calibrate(conn, reading, log=print):
    """刚记下大厅读数后先删误读 再核对 RP 最后补该账号缺段位的局"""
    unique_owners, sole_account = _owner_index((), conn)
    acct = _row_account(reading) or (unique_owners.get(storage.name_match_key(reading["player_name"]))
                                     if reading["player_name"] else sole_account)
    for line in drop_misreads(conn, reading["player_name"], account_id=acct):
        log(f"           {line}")
    _check_rp(conn, reading, log)
    for _, _, line in fill_ranks(conn, reading["player_name"], account_id=acct):
        log(f"           {line}")


def _check_rp(conn, reading, log):
    name = reading["player_name"]
    unique_owners, sole_account = _owner_index((), conn)
    acct = _row_account(reading) or (unique_owners.get(storage.name_match_key(name)) if name else sole_account)
    legacy_only = acct is None
    previous = [r for r in storage.lobby_readings(conn) if r["score"] is not None
                and r["read_at"] < reading["read_at"]
                and _same_owner(r, name, acct, legacy_only=legacy_only,
                                unique_owners=unique_owners, sole_account=sole_account)]

    def games_before():
        return [m for m in conn.execute("SELECT * FROM matches WHERE ended_at <= ? ORDER BY ended_at, match_id",
                                        (reading["read_at"],))
                if _same_owner(m, name, acct, legacy_only=legacy_only,
                               unique_owners=unique_owners, sole_account=sole_account)]

    offsets = [m for m in _offset_rows(conn, before=reading["read_at"])
               if _same_owner(m, name, acct, legacy_only=legacy_only,
                              unique_owners=unique_owners, sole_account=sole_account)]
    deleted_markers = [m for m in _deleted_ranked_markers(conn, before=reading["read_at"])
                       if _same_owner(m, name, acct, legacy_only=legacy_only,
                                      unique_owners=unique_owners, sole_account=sole_account)]
    before_with_deleted = sorted(
        (*games_before(), *offsets, *deleted_markers),
        key=lambda m: (m["ended_at"], m["match_id"]),
    )
    _fill_last_rank(conn, reading, before_with_deleted, previous, log)
    for line in fix_rps(conn, name, account_id=acct):
        log(f"           {line}")
    if reading["score"] is None:
        return
    games = games_before()  # 上面可能补了、改了 RP
    if not previous:
        log(f"           大厅校准：这是第一次读到大厅的段位（总分 {reading['score']}），以后从这里开始对账")
        return
    prev = previous[-1]
    window_games = sorted(
        [m for m in (*games, *offsets) if m["ended_at"] > prev["read_at"]],
        key=lambda m: (m["ended_at"], m["match_id"]),
    )
    ranked, known, missing = _window(window_games)
    diff = reading["score"] - prev["score"]
    head = f"           大厅校准：上次大厅总分 {prev['score']}，这次 {reading['score']}（{diff:+d}）"
    if seasons.of(prev["read_at"]) != seasons.of(reading["read_at"]):
        log(f"{head}，中间换了赛季（段位重置），不核对")
        return
    if not ranked:
        if diff:
            log(f"{head}，但中间没有记下排位局（可能 Evo 没开的时候打过）：战绩页显示校准分数 {diff:+d}")
        return
    ids = "、".join(str(m["match_id"]) for m in ranked)
    rest = diff - known
    cross = prev["rank_tier"] != reading["rank_tier"]
    if len(missing) == 1:
        window_candidates = [m for m in window_games if m["mode"] in (None, modes.RANKED)]
        got = _missing_rp(
            Point(prev["read_at"], prev["score"], prev["rank_tier"], None),
            window_candidates,
            Point(reading["read_at"], reading["score"], reading["rank_tier"], None),
        )
        if got is not None:
            m, rp = got
            if _write_calibrated_rp(conn, m, rp, reading["read_at"], log=log) is not None:
                log(f"{head}，编号 {m['match_id']} 没有 RP，用差值补上 {rp:+d}")
                return
    sums = f"中间 {len(ranked)} 局（编号 {ids}）RP 加起来 {known:+d}" + \
        (f"，其中 {len(missing)} 局没读到 RP" if missing else "")
    if not rest:
        log(f"{head}，{sums}，对上了")
        return
    why = f"；跨了大段（{prev['rank_tier']} → {reading['rank_tier']}，可能有升段奖励或降段保护）" if cross else ""
    log(f"{head}，{sums}{why}，对不上：战绩页显示校准分数 {rest:+d}，不标待确认")


def _window(between):
    """两次大厅之间的局里，算排位的局（模式是排位，或者有 RP；外卡等轮换玩法不算）、读到的 RP 之和、没读到 RP 的局。"""
    ranked = [m for m in between if _ranked(m)]
    known = sum(m["rp_delta"] for m in ranked if m["rp_delta"] is not None)
    return ranked, known, [m for m in ranked if m["rp_delta"] is None]


_ADJ_LOCK = threading.Lock()
_ADJ_CACHE = {}
_ADJ_MAX = 4


def adjustments(lobby, games):
    """战绩页的"校准分数"行：前后两次大厅的总分之差，减去中间各局读到的 RP 之和，不是 0 的每次回大厅一行。
    lobby：大厅读数（storage.lobby_readings，所有账号）；games：对局（storage.all_matches，所有账号），都按时间从早到晚。
    规则和 calibrate 一样（同一个玩家名，还不知道玩家名的局也算；换了赛季的那一次不算）。
    返回 [{read_at, player_name, before, after（前后两次大厅读数）, games（中间的排位局数）, missing（其中没读到 RP 的）,
    known（读到的 RP 之和）, delta（校准分数）}]，按时间从早到晚。"""
    if not lobby:
        return []
    ends = [m["ended_at"] or "" for m in games]
    unique_owners, sole_account = _owner_index((*lobby, *games))
    # 按已归属账号记最近两条不同时间点的大厅读数，避免万条读数下 O(L^2) 回扫
    last_by_acct = {}
    out = []
    for i, now in enumerate(lobby):
        if now["score"] is None:
            continue
        now_acct = _row_account(now) or (
            unique_owners.get(storage.name_match_key(now["player_name"])) if now["player_name"] else sole_account
        )
        legacy_only = now_acct is None
        if not legacy_only:
            recent = last_by_acct.get(now_acct)
            if recent is None:
                prev = None
            elif recent[0]["read_at"] < now["read_at"]:
                prev = recent[0]
            else:
                prev = recent[1]
            if recent is None:
                last_by_acct[now_acct] = (now, None)
            elif recent[0]["read_at"] < now["read_at"]:
                last_by_acct[now_acct] = (now, recent[0])
            else:
                last_by_acct[now_acct] = (now, recent[1])
        else:
            prev = next((lobby[j] for j in range(i - 1, -1, -1)
                         if lobby[j]["score"] is not None and lobby[j]["read_at"] < now["read_at"]
                         and _same_owner(lobby[j], now["player_name"], now_acct, legacy_only=True,
                                         unique_owners=unique_owners, sole_account=sole_account)), None)
        if prev is None or seasons.of(prev["read_at"]) != seasons.of(now["read_at"]):
            continue
        between = games[bisect_right(ends, prev["read_at"]):bisect_right(ends, now["read_at"])]
        ranked, known, missing = _window([
            m for m in between
            if _same_owner(m, now["player_name"], now_acct, legacy_only=legacy_only,
                           unique_owners=unique_owners, sole_account=sole_account)
        ])
        delta = now["score"] - prev["score"] - known
        if delta:
            out.append({"read_at": now["read_at"], "player_name": now["player_name"], "account_id": now_acct,
                        "before": prev, "after": now,
                        "games": len(ranked), "missing": len(missing), "known": known, "delta": delta})
    return out


def cached_adjustments(conn):
    """按库变更指纹缓存战绩页校准行 避免每次翻页重复全表扫 2 万局与重建归属索引"""
    stamp = game_accounts.db_change_stamp(conn)
    if stamp is not None:
        with _ADJ_LOCK:
            hit = _ADJ_CACHE.get(stamp)
        if hit is not None:
            return hit
    lobby = storage.lobby_readings(conn)
    if not lobby:
        found = []
    else:
        # 战绩页对账合并已删局 RP 老库可能还没有抵扣表
        columns = "ended_at, mode, rp_delta, player_name, account_id, match_id"
        sql = f"SELECT {columns} FROM matches"
        if game_accounts._has_table(conn, "calibration_offsets"):
            sql += f" UNION ALL SELECT {columns} FROM calibration_offsets"
        games = conn.execute(sql + " ORDER BY ended_at, match_id").fetchall()
        found = adjustments(lobby, games)
    post_stamp = game_accounts.db_change_stamp(conn)
    if stamp is not None and post_stamp == stamp:
        with _ADJ_LOCK:
            if len(_ADJ_CACHE) >= _ADJ_MAX:
                _ADJ_CACHE.pop(next(iter(_ADJ_CACHE)))
            _ADJ_CACHE[stamp] = found
    return found


def clear_old_flags(conn):
    """以前大厅校准对不上时，把中间各局标了待确认、备注开头写"大厅校准："（2026-11-11 起改成显示校准行，见文件开头）。
    还没确认的局去掉这条备注；没有别的问题了就不再待确认。确认过的局不动（备注留着当初为什么待确认）。
    每次打开面板、开始记录时调用一次，没有这样的局时什么都不做。返回改了几局。"""
    rows = conn.execute("SELECT match_id, review_note FROM matches WHERE needs_review = 1 AND review_note LIKE ?",
                        (f"%{OLD_NOTE}%",)).fetchall()
    for row in rows:
        problems, info = _split_notes(row["review_note"])
        problems = [p for p in problems if not p.startswith(OLD_NOTE)]
        storage.update_match(conn, row["match_id"], {"review_note": "；".join(problems + info) or None,
                                                     "needs_review": int(bool(problems))})
    return len(rows)


def _fill_last_rank(conn, reading, games, previous, log):
    """大厅之前最近的那一局没有段位：它结束后的段位就是这次读到的（中间没有别的局）。"""
    if not games or reading["rank_tier"] is None:
        return
    last = games[-1]
    if _is_offset(last) or last["rank_tier"] is not None or not _ranked(last):
        return  # 已删局 已有段位 非排位局 或模式未知且无 RP 均不补段位
    if previous and previous[-1]["read_at"] >= last["ended_at"]:
        return  # 这一局之后已经回过大厅了，那次才是它结束后的段位
    if seasons.of(last["ended_at"]) != seasons.of(reading["read_at"]):
        log(f"           编号 {last['match_id']} 没有段位：是上个赛季的局，不补这个赛季读到的段位")
        return
    if datetime.strptime(reading["read_at"], STAMP) - datetime.strptime(last["ended_at"], STAMP) > FILL_WITHIN:
        log(f"           编号 {last['match_id']} 没有段位：结束一小时以后才回到大厅（中间可能换了赛季），不补")
        return
    fields = {k: reading[k] for k in RANK_FIELDS}
    storage.update_match(conn, last["match_id"], fields)
    storage.save_readings(conn, last["match_id"], SOURCE_LOBBY, fields, reading["read_at"])
    log(f"           编号 {last['match_id']} 没有段位：补上这次大厅读到的 "
        f"{ranks.rank_name(reading['rank_tier'], reading['rank_division'])} {reading['rank_progress']}")


def _offset_rows(conn, *, before=None):
    """读取已删排位局的只读 RP 抵扣记录 供校准对账与防误删使用 绝不回写 matches"""
    if not game_accounts._has_table(conn, "calibration_offsets"):
        return []
    where = " WHERE ended_at <= ?" if before is not None else ""
    params = (before,) if before is not None else ()
    return [
        {
            "match_id": r["match_id"],
            "ended_at": r["ended_at"],
            "mode": r["mode"],
            "rp_delta": r["rp_delta"],
            "rp_source": None,
            "player_name": r["player_name"],
            "account_id": r["account_id"],
            "rank_tier": None,
            "rank_division": None,
            "rank_progress": None,
            "edited": None,
            "_offset": True,
        }
        for r in conn.execute(
            f"SELECT match_id, ended_at, mode, rp_delta, player_name, account_id "
            f"FROM calibration_offsets{where} ORDER BY ended_at, match_id",
            params,
        )
    ]


def _deleted_ranked_markers(conn, *, before):
    """读取回收站内排位或未知模式局的时间占位 防 _fill_last_rank 越过已删局错写更早现存局"""
    if not game_accounts._has_table(conn, "deleted_matches"):
        return []
    return [
        {
            "match_id": r["match_id"],
            "ended_at": r["ended_at"],
            "mode": r["mode"],
            "rp_delta": None,
            "rp_source": None,
            "player_name": r["player_name"],
            "account_id": r["account_id"],
            "rank_tier": None,
            "rank_division": None,
            "rank_progress": None,
            "edited": None,
            "_offset": True,
        }
        for r in conn.execute(
            "SELECT match_id, ended_at, mode, player_name, account_id FROM deleted_matches "
            "WHERE ended_at IS NOT NULL AND ended_at <= ? ORDER BY ended_at, match_id",
            (before,),
        )
        if r["mode"] in (None, modes.RANKED)
    ]


def _is_offset(row):
    return isinstance(row, dict) and bool(row.get("_offset"))


def _ranked_games_with_offsets(conn):
    """合并现存排位局与只读抵扣记录 按时间排序供校准算法使用"""
    live = [m for m in conn.execute("SELECT * FROM matches WHERE ended_at IS NOT NULL ORDER BY ended_at, match_id")
            if m["mode"] in (None, modes.RANKED)]
    offsets = _offset_rows(conn)
    if not offsets:
        return live
    return sorted([*live, *offsets], key=lambda m: (m["ended_at"], m["match_id"]))


def drop_misreads(conn, name=None, *, account_id=None):
    """前后两次大厅总分一样且中间没打排位 删掉夹在中间的误读"""
    lobby = [r for r in storage.lobby_readings(conn) if r["score"] is not None]
    matches = [m for m in conn.execute("SELECT ended_at, mode, player_name, account_id FROM matches "
                                       "WHERE ended_at IS NOT NULL ORDER BY ended_at") if m["mode"] in (None, modes.RANKED)]
    for extra in ("calibration_offsets", "deleted_matches"):
        if game_accounts._has_table(conn, extra):
            matches.extend(
                m for m in conn.execute(f"SELECT ended_at, mode, player_name, account_id FROM {extra} "
                                        "WHERE ended_at IS NOT NULL")
                if m["mode"] in (None, modes.RANKED)
            )
    matches.sort(key=lambda m: m["ended_at"])
    unique_owners, sole_account = _owner_index((*lobby, *matches), conn)
    owners = _owner_keys(lobby, name=name, account_id=account_id,
                         unique_owners=unique_owners, sole_account=sole_account)
    out, dropped = [], set()
    for acct, who, legacy_only in owners:
        rows = [r for r in lobby
                if _same_owner(r, who, acct, legacy_only=legacy_only,
                               unique_owners=unique_owners, sole_account=sole_account)
                and r["reading_id"] not in dropped]
        games = [m["ended_at"] for m in matches
                 if _same_owner(m, who, acct, legacy_only=legacy_only,
                                unique_owners=unique_owners, sole_account=sole_account)]
        for before, mid, after in zip(rows, rows[1:], rows[2:]):
            # 已删记录不再充当下一组 before 锚点 防止交替误读级联删掉合法读数
            if before["score"] != after["score"] or mid["score"] == before["score"] \
                    or before["reading_id"] in dropped or mid["reading_id"] in dropped \
                    or seasons.of(before["read_at"]) != seasons.of(after["read_at"]) \
                    or bisect_right(games, after["read_at"]) > bisect_right(games, before["read_at"]):
                continue
            storage.delete_lobby_reading(conn, mid["reading_id"])
            dropped.add(mid["reading_id"])
            out.append(f"大厅读数：{mid['read_at']} 那次读成了 {ranks.rank_name(mid['rank_tier'], mid['rank_division'])} "
                       f"{mid['rank_progress']}（总分 {mid['score']}），前后两次都是 {before['score']}、中间没打排位："
                       "读错了，删掉")
    return out


# ---------- 按最近的参照点补 RP、补段位（规则见文件开头） ----------

def _write_calibrated_rp(conn, match, rp, read_at, log=lambda _: None):
    """安全落库大厅校准推算出的 RP 写入前重查最新行并尊重手动编辑"""
    if _is_offset(match):
        return None
    row = storage.get_match(conn, match["match_id"])  # 读最新的 没有玩家名的局几个账号都会看到
    if row is None or not _ranked(row):
        return None  # 推算期间可能已删局或改成自定义
    edited = _edited(row)
    if row["rp_delta"] == rp or "rp_delta" in edited:
        return None  # 已经是这个数或用户改过的不动
    if row["rp_delta"] is not None and row["rp_source"] != SOURCE_LOBBY:
        return None  # 经验值页或对局中读到的不改
    storage.save_readings(conn, row["match_id"], SOURCE_LOBBY, {"rp_delta": rp}, read_at)
    if edited:  # 用户已确认过的局只补 RP
        update_unedited(conn, row["match_id"], {"rp_delta": rp, "rp_source": SOURCE_LOBBY})
    else:
        settle(conn, row["match_id"], log=log)
    return row


def fix_rps(conn, name=None, *, account_id=None):
    """按相邻参照点推算缺一局的 RP 仅按本账号窗口核对"""
    out = []
    if name is None and account_id is None:
        rechecked = recheck_hud_rps(conn)
        out += [line for _, line in rechecked]
        out += _clear_window_fills(conn, [m for m, _ in rechecked])
    out += fix_misread_ranks(conn, name, account_id=account_id)
    for a, gap, b in _all_segments(conn, name, account_id=account_id):
        got = _missing_rp(a, gap, b)
        if got is None:
            continue
        m, rp = got
        row = _write_calibrated_rp(conn, m, rp, b.time)
        if row is None:
            continue
        if row["rp_delta"] is None:
            out.append(f"编号 {row['match_id']} 没有 RP：按前后的段位和各局 RP 补上 {rp:+d}")
        else:
            out.append(f"编号 {row['match_id']} 的 RP 按前后的段位改成 {rp:+d}（以前按两次大厅之差补的是 "
                       f"{row['rp_delta']:+d}，差的部分在这一段以外的局上）")
    return out


def fix_misread_ranks(conn, name=None, *, account_id=None):
    """沿时间线核对并修正经验值页读错的段数"""
    lobby = [r for r in storage.lobby_readings(conn) if r["score"] is not None]
    games = _ranked_games_with_offsets(conn)
    inferred, checked = _inferred(conn), checked_ranks(conn)
    unique_owners, sole_account = _owner_index((*lobby, *games), conn)
    owners = _owner_keys((*lobby, *games), name=name, account_id=account_id,
                         unique_owners=unique_owners, sole_account=sole_account)
    fixed, found = {}, []  # 往后往前两遍共用已修正的段位
    for acct, who, legacy_only in owners:
        events = sorted(
            [(m["ended_at"], 0, m) for m in games
             if _same_owner(m, who, acct, legacy_only=legacy_only,
                            unique_owners=unique_owners, sole_account=sole_account)]
            + [(r["read_at"], 1, r) for r in lobby
               if _same_owner(r, who, acct, legacy_only=legacy_only,
                              unique_owners=unique_owners, sole_account=sole_account)],
            key=lambda e: e[:2],
        )  # 同一秒的局算在大厅之前
        found += _walk(events, True, inferred, checked, fixed)
        found += _walk(events[::-1], False, inferred, checked, fixed)
    out = []
    for m, rank, division, why in found:
        row = storage.get_match(conn, m["match_id"])
        if row is None or not _ranked(row):
            continue
        edited = _edited(row)
        if "rank_division" in edited or "rank_tier" in edited:
            continue
        update_unedited(conn, m["match_id"], {"rank_division": division})
        source = SOURCE_LOBBY if m["match_id"] in inferred else SOURCE_RANK_CHECK
        # 时间记这一局结束的时间：改的是以前的局，记成现在的话，测试工具会以为这一局刚读过（见 tester_answers.evo_matches）
        storage.save_readings(conn, m["match_id"], source, {"rank_division": division}, m["ended_at"])
        was = f"{ranks.rank_name(rank[0], rank[1])} {rank[2]}"
        now = f"{ranks.rank_name(rank[0], division)} {rank[2]}"
        if m["match_id"] in inferred:
            out.append(f"编号 {m['match_id']} 的段位是照读错的邻居推出来的（{was}），按前后的总分改成 {now}")
        else:
            out.append(f"编号 {m['match_id']} 的段位：经验值页读成了 {was}，按{why}应该是 {now}（段数读错了：同一个段位、"
                       "差一段、段内进度一样），改过来")
    return out


def _inferred(conn):
    """段位是大厅校准推出来的局（readings 里段位那几项的来源是"大厅校准"）：不当参照点。"""
    return {r[0] for r in conn.execute("SELECT DISTINCT match_id FROM readings WHERE source = ? AND field IN (?, ?, ?)",
                                       (SOURCE_LOBBY, *RANK_FIELDS))}


def _rank_now(row, fixed):
    """这一局现在的段位（这一遍里改过段的用改过的）。"""
    return row["rank_tier"], fixed.get(row["match_id"], row["rank_division"]), row["rank_progress"]


def _walk(events, forward, inferred, checked, fixed):
    """fix_misread_ranks 的一遍：events 按时间往后（forward）或往前排好。anchor：往后推时是上一个可信的点之后的总分，
    往前推时是下一个可信的点那一刻的总分；pending：夹在中间、段位不能当证据的局（往前推时也包括刚核对过的那一局，
    它的 RP 要减掉）。返回 [(那一局, 原来的段位, 改成的段, 按什么改的)]。"""
    out, anchor, when, pending = [], None, None, []
    for time, kind, row in events:
        if anchor is not None and (seasons.of(time) != seasons.of(when) or abs(
                datetime.strptime(time, STAMP) - datetime.strptime(when, STAMP)) > RANK_CHECK_GAP):
            anchor, pending = None, []
        if kind == 1:
            if anchor is not None and pending:  # 中间推出来的段位，拿这次大厅读数核对一遍
                chain = pending if forward else pending[::-1]
                start, end = (anchor, row["score"]) if forward else (row["score"], anchor)
                out += _inferred_fixes(chain, start, end, inferred, fixed)
            anchor, when, pending = row["score"], time, []
            continue
        rank = _rank_now(row, fixed)
        score = ranks.score(*rank)
        if score is None or row["match_id"] in inferred:
            if anchor is not None:
                pending.append(row)
            continue
        if anchor is None:
            if row["match_id"] in checked or row["match_id"] in fixed:  # 核对过的局可以当参照点
                anchor, when, pending = score, time, ([] if forward else [row])
            continue
        resolved, division, why = _resolve(row, rank, score, anchor, pending, forward)
        if resolved is None:
            anchor, pending = None, []
            if row["match_id"] in checked:
                anchor, when, pending = score, time, ([] if forward else [row])
            continue
        if division is not None:
            if {"rank_division", "rank_tier"} & _edited(row):
                anchor, pending = None, []
                continue
            fixed[row["match_id"]] = division
            out.append((row, rank, division, why))
        if forward:  # 中间推出来的段位，按两头推一遍：往后推时这一局在最后，往前推时这一局在最前面（不算在里面）
            out += _inferred_fixes(pending + [row], anchor, resolved, inferred, fixed)
        else:
            out += _inferred_fixes(pending[::-1], resolved, anchor, inferred, fixed)
        anchor, when = resolved, time
        pending = [] if forward else [row]
    return out


def _resolve(row, rank, score, anchor, pending, forward):
    """这一局结束后应该是多少分，和读到的比。返回 (结束后的总分, 改成的段 / None, 按什么改的)；分不清、对不上返回三个 None。"""
    needed = pending + [row] if forward else pending  # 往后推要加上它自己的 RP；往前推要减掉它后面那几局的
    rps = [_rp(m) for m in needed]
    sign = 1 if forward else -1
    base = anchor + sign * sum(rp for rp in rps if rp is not None)
    unknown = sum(rp is None for rp in rps)
    if not unknown:
        if score == base:
            return score, None, None
        division = ranks.misread_division(*rank, base)
        return (base, division, "前后的大厅读数和各局 RP") if division else (None, None, None)
    if unknown > 1:
        return None, None, None

    def implied(total):  # 结束后是 total 时，缺的那局 RP 是多少
        return sign * (total - base)

    def fine(total):
        return RP_RANGE[0] <= implied(total) <= RP_RANGE[1]

    others = [(d, ranks.score(rank[0], d, rank[2])) for d in ranks.neighbor_divisions(rank[0], rank[1])]
    others = [(d, total) for d, total in others if total is not None and fine(total)]
    if fine(score) and not others:
        return score, None, None
    if not fine(score) and len(others) == 1:
        division, total = others[0]
        return total, division, (f"前后的大厅读数和各局 RP（中间缺一局 RP：照读到的段位那局是 {implied(score):+d}，"
                                 f"不合理；差一段是 {implied(total):+d}）")
    return None, None, None


def _inferred_fixes(chain, start, end, inferred, fixed):
    """chain：按时间排好、夹在两个总分之间的局（start = 第一局之前，end = 最后一局之后）。里面段位是推出来的局，
    按两头推出它结束后的总分，差一段、段内进度一样的改过来。返回同 _walk。"""
    out = []
    rps = [_rp(m) for m in chain]
    for i, m in enumerate(chain):
        if _is_offset(m) or m["match_id"] not in inferred or ({"rank_division", "rank_tier"} & _edited(m)):
            continue
        rank = _rank_now(m, fixed)
        if ranks.score(*rank) is None:
            continue
        before, after = rps[:i + 1], rps[i + 1:]
        if None not in before:
            total = start + sum(before)
        elif None not in after:
            total = end - sum(after)
        else:
            continue
        division = ranks.misread_division(*rank, total)
        if division is not None:
            fixed[m["match_id"]] = division
            out.append((m, rank, division, "前后的总分"))
    return out


def _clear_window_fills(conn, ids):
    """ids 这几局以前按右上角记的 RP 刚清掉（recheck_hud_rps）：同一段（前后两次大厅之间、同一个玩家名）里大厅校准补出来的 RP
    是拿那个数凑出来的（2026-12-01 反馈版 #31：右上角 -43 实际免扣了，旁边那局被补成 +106，实际 +63），也清掉，交给 fix_rps 重补。
    用户改过 RP 的不动。返回日志。"""
    lobby = [r for r in storage.lobby_readings(conn) if r["score"] is not None]
    unique_owners, sole_account = _owner_index(lobby, conn)
    out, done = [], set()
    for match_id in ids:
        row = storage.get_match(conn, match_id)
        if row is None or not row["ended_at"]:
            continue
        row_acct = _row_account(row) or (
            unique_owners.get(storage.name_match_key(row["player_name"])) if row["player_name"] else sole_account
        )
        legacy_only = row_acct is None
        mine = [r["read_at"] for r in lobby
                if _same_owner(r, row["player_name"], row_acct, legacy_only=legacy_only,
                               unique_owners=unique_owners, sole_account=sole_account)]
        before = max((t for t in mine if t < row["ended_at"]), default="")
        after = min((t for t in mine if t >= row["ended_at"]), default="9999")
        for m in conn.execute("SELECT * FROM matches WHERE rp_source = ? AND ended_at > ? AND ended_at <= ? "
                              "ORDER BY ended_at", (SOURCE_LOBBY, before, after)).fetchall():
            if m["match_id"] in done or "rp_delta" in _edited(m) or not _same_owner(
                    m, row["player_name"], row_acct, legacy_only=legacy_only,
                    unique_owners=unique_owners, sole_account=sole_account):
                continue
            conn.execute("DELETE FROM readings WHERE match_id = ? AND field = 'rp_delta' AND source = ?",
                         (m["match_id"], SOURCE_LOBBY))
            update_unedited(conn, m["match_id"], {"rp_delta": None, "rp_source": None})  # 一起提交
            done.add(m["match_id"])
            out.append(f"编号 {m['match_id']} 的 RP {m['rp_delta']:+d} 是大厅校准拿编号 {match_id} 以前的数凑出来的，清掉重补")
    return out


def _missing_rp(a, gap, b):
    """a、b 之间（同一个赛季、同一个分段的大段）只缺一局的 RP：(那一局, 前后总分之差减去其他各局 RP)；
    缺的不是一局、跨了大段、缺的那局可能不是排位（模式没读出）、算出来不在 RP_RANGE 里都返回 None。"""
    if seasons.of(a.time) != seasons.of(b.time) or not a.tier or a.tier != b.tier or not ranks.has_divisions(a.tier):
        return None
    chain = gap + ([b.match] if b.match is not None else [])  # b 是一局时，它的 RP 也在 a、b 之间
    if any(m["rank_tier"] is not None and m["rank_tier"] != a.tier for m in chain):
        return None  # 中间跨大段往返含升降段奖励或保护 不推算单局 RP
    rps = [_rp(m) for m in chain]
    missing = [m for m, rp in zip(chain, rps) if rp is None]
    if len(missing) != 1 or not _ranked(missing[0]):
        return None
    rp = b.score - a.score - sum(r for r in rps if r is not None)
    return (missing[0], rp) if RP_RANGE[0] <= rp <= RP_RANGE[1] else None


def fill_ranks(conn, name=None, *, account_id=None):
    """用前后参照点和各局 RP 补中间缺段位的排位局"""
    out = []
    for before, gap, after in _all_segments(conn, name, account_id=account_id):
        out += _fill_segment(conn, before, gap, after)
    return out


def _all_segments(conn, name=None, *, account_id=None):
    """返回指定账号或全部账号的前后参照点区间列表"""
    lobby = [r for r in storage.lobby_readings(conn) if r["score"] is not None]
    games = _ranked_games_with_offsets(conn)
    inferred = _inferred(conn)
    unique_owners, sole_account = _owner_index((*lobby, *games), conn)
    owners = _owner_keys((*lobby, *games), name=name, account_id=account_id,
                         unique_owners=unique_owners, sole_account=sole_account)
    out = []
    for acct, who, legacy_only in owners:
        events = sorted(
            [(m["ended_at"], 0, m) for m in games
             if _same_owner(m, who, acct, legacy_only=legacy_only,
                            unique_owners=unique_owners, sole_account=sole_account)]
            + [(r["read_at"], 1, r) for r in lobby
               if _same_owner(r, who, acct, legacy_only=legacy_only,
                              unique_owners=unique_owners, sole_account=sole_account)],
            key=lambda e: e[:2],
        )  # 同一秒的局算在大厅之前
        out += _segments(events, inferred)
    return out


def _score(row):
    """一局段位完整时的总分，否则 None。"""
    return ranks.score(row["rank_tier"], row["rank_division"], row["rank_progress"])


def _edited(row):
    """用户在战绩页改过哪几项。"""
    return {f for f in (row["edited"] or "").split(",") if f}


def _ranked(row):
    """模式为排位，或模式未知且读到了 RP。有明确模式的非排位局不参与校准。"""
    if row["mode"] not in (None, modes.RANKED):
        return False
    return row["mode"] == modes.RANKED or row["rp_delta"] is not None


def _rp(row):
    """推段位、推 RP 时用的 RP：大厅校准补出来的不算（见文件开头），用户在战绩页改过的算；没有为 None。"""
    if row["rp_delta"] is None or (row["rp_source"] == SOURCE_LOBBY and "rp_delta" not in _edited(row)):
        return None
    return row["rp_delta"]


def _segments(events, inferred):
    """按时间排好的 [(时间, 0 局 / 1 大厅读数, 那一行)] → [(前一个参照点, 中间的局, 后一个参照点)]，只要中间有局的。
    inferred：段位是推出来的局（不当参照点）。"""
    out, prev, gap = [], None, []
    for _, kind, row in events:
        if kind == 1:
            point = Point(row["read_at"], row["score"], row["rank_tier"], None)
            if prev is not None and prev.match is None and not gap:
                prev = point  # 同一次回大厅读到好几次：下一段从最后一次算起
                continue
        elif row["match_id"] not in inferred and _score(row) is not None:
            point = Point(row["ended_at"], _score(row), row["rank_tier"], row)
        else:
            gap.append(row)
            continue
        if prev is not None and gap:
            out.append((prev, gap, point))
        prev, gap = point, []
    return out


def _fill_segment(conn, a, gap, b):
    """补参照点 a、b 之间没有段位的排位局。"""
    todo = [m for m in gap if not _is_offset(m) and _ranked(m) and _score(m) is None]
    if not todo or seasons.of(a.time) != seasons.of(b.time):
        return []
    guesses = _guess(a, gap, b)
    out = []
    for m in todo:
        rank, why = guesses[m["match_id"]]
        done = _apply(conn, m, rank, why, b.time)
        if done:
            out.append(done)
    return out


def _guess(a, gap, b):
    """中间每一局结束后的段位：{编号: ((段位, 段, 段内进度) / (段位, None, None) 只知道大段 / None 不补, 为什么)}。"""
    same = a.tier == b.tier
    if not (ranks.has_divisions(a.tier) and ranks.has_divisions(b.tier)):
        return {m["match_id"]: ((a.tier, None, None) if same else None, "大师、猎杀者不分段")
                for m in gap if not _is_offset(m)}
    chain = gap + ([b.match] if b.match is not None else [])  # b 是一局时，它的 RP 也在 a、b 之间
    rps = [_rp(m) for m in chain]
    last = len(chain) - 1
    ahead = [None] * len(chain)  # 每局结束后的总分：从 a 往后一路加
    total = a.score
    for i, rp in enumerate(rps):
        if rp is None:
            break
        total += rp
        ahead[i] = total
    behind = [None] * len(chain)  # 从 b 往前一路减
    behind[last] = b.score
    for i in range(last, 0, -1):
        if rps[i] is None:
            break
        behind[i - 1] = behind[i] - rps[i]
    missing = [i for i, rp in enumerate(rps) if rp is None]
    out = {}
    for i, m in enumerate(gap):
        if _is_offset(m):
            continue
        total, why = None, None
        if not missing:
            diff = b.score - a.score - sum(rps)
            if diff:
                why = f"RP 对不上，差 {diff:+d}"
            else:
                total, why = ahead[i], "前后的段位和各局 RP 对得上"
        elif not same:
            why = f"跨了大段，缺 {len(missing)} 局 RP，没法核对"
        elif len(missing) == 1:
            j = missing[0]
            derived = behind[j] - (ahead[j - 1] if j else a.score)
            if RP_RANGE[0] <= derived <= RP_RANGE[1]:
                total = ahead[i] if ahead[i] is not None else behind[i]
                why = f"缺一局 RP，按前后之差是 {derived:+d}"
            else:
                why = f"缺一局 RP，按前后之差是 {derived:+d}，不合理"
        else:
            total = ahead[i] if ahead[i] is not None else behind[i]
            side = "从前面推" if ahead[i] is not None else "从后面推"
            why = f"缺 {len(missing)} 局 RP，" + (side if total is not None else "算不到")
        rank = ranks.rank_at(total) if total is not None else None
        if rank is not None and (not same or rank[0] == a.tier):
            out[m["match_id"]] = (rank, why)
        elif same:
            out[m["match_id"]] = ((a.tier, None, None), why if total is None else f"{why}，但算出来不在{a.tier}里")
        else:
            out[m["match_id"]] = (None, why)
    return out


def _apply(conn, m, rank, why, when):
    """把推出来的段位补进这一局的空项。返回 (编号, 补全了没有, 日志)；什么都没补返回 None。"""
    if rank is None:
        return None
    # 多账号下 player_name 为空的局会被每个账号的区间看到，写入前重查最新行防后一个账号覆写（同 fix_rps）
    latest = storage.get_match(conn, m["match_id"])
    if latest is None or not _ranked(latest):
        return None
    m = latest
    have = [m[k] for k in RANK_FIELDS]
    if any(old is not None and new is not None and old != new for old, new in zip(have, rank)):
        return None  # 经验值页读到的段和推出来的不一样：不改
    fields = {k: new for k, old, new in zip(RANK_FIELDS, have, rank) if old is None and new is not None}
    if not fields:
        return None
    storage.update_match(conn, m["match_id"], fields)
    storage.save_readings(conn, m["match_id"], SOURCE_LOBBY, fields, when)
    tier, division, progress = (fields.get(k, m[k]) for k in RANK_FIELDS)
    lack = "没有段位" if m["rank_tier"] is None else "没有段内分数"
    if progress is None:
        return m["match_id"], False, f"编号 {m['match_id']} {lack}：只补上大段 {tier}（{why}）"
    return m["match_id"], True, f"编号 {m['match_id']} {lack}：补上 {ranks.rank_name(tier, division)} {progress}（{why}）"
