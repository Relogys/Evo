"""一局结束后，把各个来源的数据归到同一局里，按优先级定下每一项（规则见 docs/对局全流程图.md"数据来源和优先级"）。

来源（readings 表的 source）：总结页、经验值页、淘汰画面、冠军横幅、对局中（右上角最后一次读数，见 in_match.py）、
大厅校准（见 calibration.py）。每个来源读到的数都记进 readings 表（每局 × 每项 × 每个来源一行），不只记最后采用的那个；
每一项最后用哪个来源的数，由 settle() 统一定：

| 项 | 来源（从高到低） |
|---|---|
| 名次 | 总结页、经验值页、冠军横幅、淘汰画面互相核对，对不上标待确认；都没有时用对局中的剩余小队数（自己中途回了大厅的不用） |
| 击杀、助攻 | 总结页 → 对局中 → 经验值页（计分次数，可能偏少） |
| 伤害 | 总结页 → 对局中 |
| 老板分（参与分） | 对局中 |
| RP | 经验值页 → 对局中（只限自己最后被淘汰；先成盒的、拿冠军的、自己中途回了大厅的、队伍不满又是负分的不用） → 大厅校准 |

队友退出、掉线的局（2026-12-02 用户定的，排查见 docs/识别经验.md"队友退出的局"）：游戏会免扣这局的 RP（失败豁免，
实际变化是 0；本来是正分的照加），自己中途退出也不是右上角那个数（免扣时是 0，不免扣时是弃赛惩罚），右上角显示的却是
免扣之前的门票分。所以"自己中途回了大厅"和"队伍不满（对局中只认出 0–1 名队友、没有总结页）又是负分"的局，右上角的 RP
只留着核对，等经验值页（这种局显示 +0，读得对）、大厅校准（退出后马上就回大厅，前后只隔这一局，补出来的就是准的）；
补不出来就空着。以前按右上角记的局，开始记录、打开面板时照这个规矩重算一遍（recheck_hud_rps）。
开局就退出、什么数据都没有的局照样记一局，但场次和平均数不算它（in_stats；小程序不传、匿名统计不发）。

对局中的读数比总结页少是正常的（最后一秒的击杀、伤害没截到）；比总结页多，说明有一边读错了，标待确认。
总结页没读全（停留太短）时，缺的项能用别的来源补上，就不标待确认（2026-10-18 用户决定：玩家很快跳过时，
对局中的数据要可靠到不需要玩家确认）。

怎么归到同一局：
- 以开局画面为界：两次开局画面之间的淘汰画面、总结页、经验值页、对局中的数据算同一局。回到大厅也算这一局结束
- 只有经验值页、没有总结页的局（第 2 名有时没有总结页；或者很快跳过了），在这一局结束时单独记一局
- 在大厅里重新打开上一局的经验值页（0.4.1 起）：这一轮还没有别的数据、读到的每一项都和上一次用过的经验值页一样，
  就是上一局的，不再记（2026-10-27 玩家反馈：每打开一次就多记一局）。关了游戏再开（新的记录程序不记得上一次的）、
  这一轮也没看到开局画面时，对数据库里最近的一局（2026-12-02 反馈版 #37，见 _xp_of_last_match）：它有一样的经验值页读数就不再记；
  它没有经验值页（没进经验值页就回了大厅）、名次一样、计分击杀和助攻不比它多，就把 RP、段位补进它，不另记一局
- 经验值页读到的段位要核对（2026-12-02 用户同意，见 _rank_fields、rank_anchor）："▶ 白银 Ⅱ"会读成"ⅡI"，当前段位
  往回推成白银 IV。和前一个可信的总分（大厅读数，或段位核对过的上一局）加这局 RP 对得上的记一行"段位核对"；
  同一个段位、差一段、段内进度一样的是段数读错了，改过来；对不上又不是这样的照读到的记，日志写出"下一段位"读成了什么。
  回大厅时大厅校准再核对一遍（calibration.fix_misread_ranks）
- 总结页、经验值页都没有，但有对局中的数据（结算画面一出来就跳过、提前回大厅）：也单独记一局。没看到开局画面、
  也没看到结算画面（比如靶场）的对局中数据不记
- 只看到淘汰画面的局：单独记一局，只有名次（加上模式、地图、传奇）
- 一局只认第一次读到的淘汰画面名次。淘汰画面、冠军横幅、对局中的数据都在总结页、经验值页之前出现：
  它们出现 SAME_MATCH_SECONDS 秒以后又来了，说明是新的一局（没认出开局画面），上一局先收尾。
  对局中的数据看的是开始的时间：读数要等回到大厅、下一局开局时才交来（先读结算画面，见 in_match.py），总结页存下以后才到也照样补进这一局
- 经验值页和总结页对不上（名次不同、计分击杀比总结页多、时间相差太久），说明不是同一局：单独记一局并标记待确认
- 开局画面读到的模式和地图、对局中认出的传奇，属于接下来这一局：存这一局时一起写进去。
  开局画面没读出模式、但有 RP 的局，记为排位（只有排位赛才有排位点数）。
  开局画面没读出地图的排位、匹配局，收尾时按这局排队到开局那段时间的地图轮换补上（2026-12-05 用户定的，_fill_map）
- 队友：名字和传奇以对局中左下角为准，总结页（ID 和这一局的数据）按名字对上（_merge_mates）。
  总结页上的队友、自己的名字、顶部"捍卫者"先留着，回到大厅、下一局开局时再读（2026-11-01，on_summary_later），
  在对局中的数据交来之前
- 玩家名（区分账号用，见 player_name.py）：整次记录通用，不随每局清掉（换账号要重启游戏）。
  存一局时还不知道名字的，等认出名字后补上
- 一局彻底结束（finish）时调用 on_round_end：记录程序在这里删掉不需要的截图（见 screenshots.py）
"""

import sqlite3
import threading
from datetime import datetime, timedelta

import game_accounts
import modes
import ranks
import seasons
import storage
from paths import data_relative

SOURCE_SUMMARY, SOURCE_XP, SOURCE_ELIM = "总结页", "经验值页", "淘汰画面"  # 读数来源（readings 表的 source）
SOURCE_CHAMPION, SOURCE_HUD, SOURCE_LOBBY = "冠军横幅", "对局中", "大厅校准"
# 段位核对过（2026-12-02，见 rank_anchor、calibration.fix_misread_ranks）：这一局的段位和前一个可信的总分加各局 RP 对得上，
# 或者段数读错、已经改过来了；记的是这一局最后的段。核对过的局可以当下一局的参照点
SOURCE_RANK_CHECK = "段位核对"
# 开局画面没认出地图、按当时的地图轮换补上的（2026-12-05，见 PostMatch._fill_map）：只记 map 一项，不是画面上读的，
# settle 不看它；战绩页详情里写"地图按当时的轮换补上"
SOURCE_ROTATION = "地图轮换"
RANK_CHECK_GAP = timedelta(hours=2)  # 参照点离这一局超过这么久不用（中间可能有没记下的局）
XP_REOPEN_WINDOW = timedelta(hours=6)  # 大厅里打开的经验值页，只对这么久以内的上一局（见 PostMatch._xp_of_last_match）
STAMP = "%Y-%m-%d %H:%M:%S"
PLACEMENT_SOURCES = (SOURCE_SUMMARY, SOURCE_XP, SOURCE_CHAMPION, SOURCE_ELIM)  # 互相核对；对不上时先用排在前面的
XP_FIELDS = ("rp_delta", "placement", "kills", "assists", "rank_tier", "rank_division", "rank_progress")
HUD_FIELDS = ("kills", "assists", "participation", "damage")  # 对局中右上角读到就记（成盒以后读不到，用成盒前的）

# 备注里的"说明"：只是说明这一局缺什么，不算要确认的问题。旧版本写的说明也认（面板靠它判断"这局没进总结页"）
XP_ONLY_NOTE = "没有总结页：伤害、生存时间缺失；击杀/助攻是计入排位点数的次数，可能比实际少"
OLD_XP_ONLY_NOTE = "没有总结页（第 2 名、冠军时没有这一页）：伤害、生存时间缺失；击杀/助攻是计入排位点数的次数，可能比实际少"
HUD_ONLY_NOTE = "没有总结页：击杀、助攻、伤害来自对局中右上角；击倒、生存时间、急救、重生缺失"
ELIM_ONLY_NOTE = "只看到淘汰画面（没进总结页和经验值页）：只有名次，击杀、伤害、RP、段位缺失"
CUSTOM_ELIM_NOTE = "没有总结页，自定义对局的击杀和伤害缺失"
CUSTOM_LEFT_NOTE = "自定义对局已回到房间，没看到结算名次，请核对"
LEFT_EARLY_NOTE = "提前回了大厅（没看到结算画面）：名次、RP 等下次回大厅时校准"
REQUEUE_NOTE = "成盒后直接进了下一局（队长重新匹配），没看到结算画面"
# 开局就退出、什么数据都没有的局（2026-12-02 用户定的：记下来，但场次和平均数不算它，见 in_stats）
QUIT_EARLY_NOTE = "开局就退出了，没打出数据：记下这一局，但场次和平均数不算它；名次空着"
QUIT_EARLY_RP_NOTE = QUIT_EARLY_NOTE + "，RP 等下次回大厅时校准"
# 队伍不满（对局中只认出 0–1 名队友）、右上角是负分、又没有经验值页：不用右上角的 RP（2026-12-02，见 settle）
SHORT_SQUAD_NOTE = "队伍不满（队友退出或掉线）：游戏一般会免扣这局的 RP，所以不用对局中右上角的 RP，以经验值页、大厅为准"
NO_SUMMARY_NOTES = (XP_ONLY_NOTE, OLD_XP_ONLY_NOTE, HUD_ONLY_NOTE, ELIM_ONLY_NOTE, CUSTOM_ELIM_NOTE)
INFO_NOTES = NO_SUMMARY_NOTES + (LEFT_EARLY_NOTE, CUSTOM_LEFT_NOTE, REQUEUE_NOTE, QUIT_EARLY_RP_NOTE,
                                 QUIT_EARLY_NOTE, SHORT_SQUAD_NOTE)
COUNTED_KILLS_NOTES = (XP_ONLY_NOTE, OLD_XP_ONLY_NOTE)  # 击杀是"计分次数"的局（总览页的场均击杀不算它们）
NO_END_NOTE = "没看到结算画面（可能队长直接重新匹配、掉线、游戏崩溃或中途停止记录），请核对"
# 掉线重连（2026-12-02 用户定的，见 PostMatch._merge_reconnect）：游戏关了（停止记录）时还活着的那一局，
# 这么久以内又认出了同样两名队友的一局、中间没读到大厅，就是重连回了同一局
RECONNECT_WINDOW = timedelta(minutes=15)

MAX_GAP_SECONDS = 600  # 同一局的总结页和经验值页，时间不会相差这么久
SAME_MATCH_SECONDS = 120  # 总结页、经验值页之后这么久之内看到的淘汰画面等算同一局（新的一局从排队到被淘汰，至少要这么久）
MIN_NEW_MATCH_XP_SECONDS = 60  # 经验值页距上一局至少隔这么久且读数不同，才按新一局先收尾上一局
HUD_STALE_SECONDS = 300  # 淘汰与结算过渡后判定 HUD 过期与滞留交接的统一窗口 秒
MODE_LABELS = modes.LABELS
MATE_SIMILAR = 0.6  # 对局中和总结页的队友名字这么像就算同一个人（名字里有游戏显示不了的字，两边可能读得不一样）
# 自己的名字：一个是另一个的开头、短的至少这么多个字（不管空格），才当作被截短了（游戏只截短长名字；
# 太短的可能真是两个账号，如 "Bob" 和 "Bobby"）
TRUNCATED_NAME_MIN = 8
PLAYER_NAME_AUTHORITY = {"对局中": 1, "总结页": 2, "大厅": 3}  # 玩家名来源权威等级 大厅最高 对局中最低


def xp_score(reading, problems):
    """经验值页读数的好坏：核对通过的最好；否则读到的项越多越好。"""
    filled = sum(reading[k] is not None for k in ("rp_delta", "placement", "kills", "assists"))
    return (not problems, filled)


RANK_FIELDS = ("rank_tier", "rank_division", "rank_progress")


def _rank_retry(previous, reading, problems):
    """只补同一张已核对经验值页缺失的完整段位；不把另一局或不一致的读数合进来。"""
    if problems or ranks.score(*(reading.get(k) for k in RANK_FIELDS)) is None:
        return False
    if ranks.score(*(previous.get(k) for k in RANK_FIELDS)) is not None:
        return False
    if any(previous.get(k) is None or previous.get(k) != reading.get(k) for k in ("rp_delta", "placement")):
        return False
    if any(previous.get(k) is not None and reading.get(k) is not None and previous[k] != reading[k]
           for k in ("kills", "assists", *RANK_FIELDS)):
        return False
    return True


def _xp_differs(previous, reading):
    """两次经验值读数在共同非空字段或完整段位总分上是否不同。"""
    if any(previous.get(k) is not None and reading.get(k) is not None and previous[k] != reading[k]
           for k in ("rp_delta", "placement", "kills", "assists", *RANK_FIELDS)):
        return True
    prev_score = ranks.score(*(previous.get(k) for k in RANK_FIELDS))
    cur_score = ranks.score(*(reading.get(k) for k in RANK_FIELDS))
    return prev_score is not None and cur_score is not None and prev_score != cur_score


def _xp_score_advanced(last, old, read_at, reading, when):
    """战绩相同、没看到新开局时，两张完整经验页能否按本局 RP 串成相邻两局。"""
    rp = reading["rp_delta"]
    if (not rp or last["needs_review"] or last["rp_source"] != SOURCE_XP
            or set((last["edited"] or "").split(",")).intersection(XP_FIELDS)
            or any(reading[k] is None for k in ("placement", "kills", "assists"))):
        return False
    # 经验页可能比总结页晚读很久。同页动画不能按较早的总结时间计算间隔。
    cutoff = when - timedelta(seconds=MIN_NEW_MATCH_XP_SECONDS)
    if not read_at or max(last["ended_at"], read_at) > cutoff.strftime(STAMP):
        return False
    previous = datetime.strptime(last["ended_at"], STAMP).timestamp()
    if any(boundary and previous < boundary <= when.timestamp() for meta in seasons.SEASON_META.values()
           for boundary in (meta["start"], meta["split2_start"])):
        return False
    before, after = (tuple(r.get(k) for k in RANK_FIELDS) for r in (old, reading))
    score = ranks.score(*before)
    # 反算段位排除越界进度，允许正好跨段。上次读数后来被纠正过也不作证据。
    return (score is not None and before == tuple(last[k] for k in RANK_FIELDS)
            and ranks.rank_at(score) == before and ranks.rank_at(score + rp) == after)


def xp_conflicts(reading, xp_time, summary, summary_time):
    """经验值页和总结页对不上的地方。空列表 = 对得上，是同一局。"""
    out = []
    if reading["placement"] is not None and summary.get("placement") is not None \
            and reading["placement"] != summary["placement"]:
        out.append(f"名次 {reading['placement']} ≠ 总结页的 {summary['placement']}")
    kda = summary.get("kda")
    if kda:
        for i, key, label in ((0, "kills", "击杀"), (1, "assists", "助攻")):
            if reading[key] is not None and reading[key] > kda[i]:
                out.append(f"计分{label} {reading[key]} 多于总结页的 {kda[i]}")
    gap = abs((xp_time - summary_time).total_seconds())
    if gap > MAX_GAP_SECONDS:
        out.append(f"时间相差 {gap / 60:.0f} 分钟")
    return out


def rank_text(reading):
    if reading["rank_tier"] is None:
        # 经验值页的段位没读到：写出那两行读成了什么，下次看日志就知道原因（2026-11-04：16:9 测试员 7 局里 5 局"段位 -"，
        # 诊断包里缩小的截图却读得出，原尺寸的经验值页又没截到，查不出是哪一行读错了）
        raw = reading.get("raw") or {}
        seen = [f"{label}'{raw[k]}'" for k, label in (("next_rank", "下一段位"), ("progress", "段内进度")) if raw.get(k)]
        return f"-（没读到：{'、'.join(seen) or '两行都没读到'}）" if raw else "-"
    name = ranks.rank_name(reading['rank_tier'], reading['rank_division'])
    if reading.get("rank_progress") is None:
        raw = reading.get("raw") or {}
        seen = [f"{label}'{raw[k]}'" for k, label in (("next_rank", "下一段位"), ("progress", "段内进度")) if raw.get(k)]
        return f"{name}（段内进度没读到；{'、'.join(seen) or '两行都没读到'}）"
    return f"{name} {reading['rank_progress']}"


def signed(n):
    return "-" if n is None else f"{n:+d}"


def _num(n):
    return "-" if n is None else str(n)


# ---------- 核对经验值页读到的段位（2026-12-02 用户同意） ----------

def checked_ranks(conn):
    """段位核对过的局的编号（readings 里有"段位核对"一行）。"""
    return {r[0] for r in conn.execute("SELECT DISTINCT match_id FROM readings WHERE source = ?", (SOURCE_RANK_CHECK,))}


def _owner_map(conn):
    """一次查询构造 唯一归属名映射 与 单账号标识 供 rank_anchor / _last_match O(1) 判定"""
    by_name = {}
    all_accts = set()
    seen_pairs = set()
    for table in ("matches", "lobby_readings"):
        for r in conn.execute(f"SELECT DISTINCT account_id, player_name FROM {table} WHERE account_id IS NOT NULL"):
            aid = r["account_id"]
            all_accts.add(aid)
            pn = r["player_name"]
            if pn:
                pair = (aid, pn)
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    by_name.setdefault(storage.name_match_key(pn), set()).add(aid)
    for r in conn.execute("SELECT name_key, account_id FROM player_names"):
        aid = r["account_id"]
        all_accts.add(aid)
        pair = (aid, r["name_key"])
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            by_name.setdefault(storage.name_match_key(r["name_key"]), set()).add(aid)
    unique_owners = {k: next(iter(aids)) for k, aids in by_name.items() if len(aids) == 1}
    sole = next(iter(all_accts)) if len(all_accts) == 1 else None
    return unique_owners, sole


def _unique_name_account(conn, name):
    if not name:
        return None
    unique_owners, _ = _owner_map(conn)
    return unique_owners.get(storage.name_match_key(name))


def _sole_account(conn):
    """库里仅存在一个已归属账号时返回其编号 多号或纯旧库返回 None"""
    _, sole = _owner_map(conn)
    return sole


def rank_anchor(conn, ended_at, match_id=None, player_name=None, account_id=None):
    """这一局之前最近的可信总分 优先按 account_id 隔离 唯一归属某账号的旧行也纳入"""
    unique_owners, sole = _owner_map(conn)
    eff_acct = account_id or (unique_owners.get(storage.name_match_key(player_name)) if player_name else sole)

    def mine(row):
        row_acct = row["account_id"] if "account_id" in row.keys() else None
        if eff_acct is not None and row_acct is not None:
            return row_acct == eff_acct
        if eff_acct is not None and row_acct is None:
            if row["player_name"] is None:
                return sole == eff_acct
            return unique_owners.get(storage.name_match_key(row["player_name"])) == eff_acct
        if eff_acct is None and row_acct is not None:
            return False
        name = row["player_name"]
        return player_name is None or name is None or storage.same_name(name, player_name)

    lobby_cur = conn.execute(
        "SELECT * FROM lobby_readings WHERE score IS NOT NULL AND read_at < ? ORDER BY read_at DESC, reading_id DESC",
        (ended_at,),
    )
    lobby = next((r for r in lobby_cur if mine(r)), None)
    rows = conn.execute("SELECT * FROM matches WHERE ended_at < ? OR (ended_at = ? AND match_id < ?) "
                        "ORDER BY ended_at DESC, match_id DESC LIMIT 30",
                        (ended_at, ended_at, -1 if match_id is None else match_id)).fetchall()
    prev = next((m for m in rows if m["mode"] in (None, modes.RANKED) and mine(m)), None)
    if lobby is not None and (prev is None or lobby["read_at"] >= prev["ended_at"]):
        point = (lobby["score"], lobby["read_at"])
    elif prev is not None and prev["match_id"] in checked_ranks(conn) \
            and ranks.score(*(prev[k] for k in RANK_FIELDS)) is not None:
        point = (ranks.score(*(prev[k] for k in RANK_FIELDS)), prev["ended_at"])
    else:
        return None
    gap = datetime.strptime(ended_at, STAMP) - datetime.strptime(point[1], STAMP)
    if gap > RANK_CHECK_GAP or seasons.of(point[1]) != seasons.of(ended_at):
        return None
    return point


# ---------- 每一项最后用哪个来源（settle） ----------

def _split_notes(text):
    """把备注拆成 (问题列表, 说明列表)。说明本身含"；"，先整条拿出来再拆。"""
    text = text or ""
    info = []
    for n in INFO_NOTES:  # 先取含 RP 的完整说明，再找同样开头的自定义局说明
        if n in text:
            info.append(n)
            text = text.replace(n, "")
    return [p for p in text.split("；") if p], info


def _first(got, order):
    """按 order 的顺序，第一个读到的来源和值：(来源, 值)；都没有返回 (None, None)。"""
    for source in order:
        if got.get(source) is not None:
            return source, got[source]
    return None, None


def _hud_mate_count(conn, match_id):
    """对局中认出了几名队友。只在没有总结页的局上用：这时队友表里就是对局中左下角认出的（hud1、hud2）。"""
    return len(storage.teammates_of(conn, match_id))


def short_squad(conn, match_id, got, sources):
    """队伍不满、右上角又是负分（这时游戏一般会免扣，右上角的 RP 不用）：对局中只认出 0–1 名队友、右上角的 RP 是负的、
    没有总结页（缺队友时总结页认不出；认出了总结页的局几乎都是满编的）、不是自己中途回了大厅（那种另算，见 settle）。
    got、sources 同 settle。对局中漏认了一名队友（新传奇、头像被挡住）也会算进来：那样只是 RP 先空着、等大厅补，不会记错。"""
    hud_rp = got.get("rp_delta", {}).get(SOURCE_HUD)
    return (hud_rp is not None and hud_rp < 0 and SOURCE_SUMMARY not in sources
            and got.get("end_screen", {}).get(SOURCE_HUD) != "lobby"
            and _hud_mate_count(conn, match_id) < 2)


def _no_data(got, sources):
    """自己中途退出的局什么数据都没有：没有总结页、经验值页，右上角的击杀、助攻、伤害都是 0（或没显示过）。"""
    return (SOURCE_SUMMARY not in sources and SOURCE_XP not in sources
            and all(not got.get(k, {}).get(SOURCE_HUD) for k in ("kills", "assists", "damage")))


def in_stats(row):
    """这一局算不算进场次和平均数（总览页、数据页、六维图、分享图，小程序同步、匿名统计也照这个）：
    开局就退出、什么数据都没有的局不算（2026-12-02 用户定的：记下来，但不算平均数）。战绩页照样列出来。"""
    return QUIT_EARLY_NOTE not in (row["review_note"] or "")


def update_unedited(conn, match_id, fields):
    """只补写本局未手改的项。面板可能在读完这一行后才提交，必须在 UPDATE 内检查最新的 edited。"""
    data = {k: v for k, v in fields.items() if k in storage.COLUMNS and k not in ("match_id", "edited")}
    if not data:
        return
    # RP 的来源和姓名对应的账号随主字段一起保护，包括用户明确清空的情况。
    linked = {"rp_source": "rp_delta", "account_id": "player_name"}
    sets = ", ".join(
        f"{k} = CASE WHEN instr(',' || COALESCE(edited, '') || ',', ',{linked.get(k, k)},') THEN {k} ELSE ? END"
        for k in data)
    conn.execute(f"UPDATE matches SET {sets} WHERE match_id = ?", [*data.values(), match_id])
    conn.commit()
    game_accounts.invalidate_cache()


def recheck_hud_rps(conn):
    """以前的版本按对局中右上角记的 RP，照现在的规矩重新定一遍（2026-12-02 用户定的：以前记错的局自动改过来）：
    自己中途回了大厅、队伍不满又是负分的局，右上角的 RP 不用了（清掉，交给大厅校准补，见 calibration.fix_rps），
    退出那一刻的剩余小队数不当名次。开始记录、打开面板时调用（calibration.fix_rps 补以前的局之前）。
    玩家在战绩页改过 RP 的局不动；改过别的项的只清掉未改的 RP 和退出时的名次。
    返回改了的局 [(编号, 日志)]。"""
    out = []
    for row in conn.execute("SELECT * FROM matches WHERE rp_source = ? ORDER BY match_id", (SOURCE_HUD,)).fetchall():
        got, sources = {}, set()
        for r in storage.readings_of(conn, row["match_id"]):
            sources.add(r["source"])
            if r["value"] is not None:
                got.setdefault(r["field"], {})[r["source"]] = r["value"]
        quit_ = got.get("end_screen", {}).get(SOURCE_HUD) == "lobby"
        if not (quit_ or short_squad(conn, row["match_id"], got, sources)):
            continue
        edited = {f for f in (row["edited"] or "").split(",") if f}
        if "rp_delta" in edited:
            continue
        if edited:
            fields = {"rp_delta": None, "rp_source": None}
            if quit_ and "placement" not in edited and row["placement"] == got.get("placement", {}).get(SOURCE_HUD):
                fields["placement"] = None
            update_unedited(conn, row["match_id"], fields)
        else:
            settle(conn, row["match_id"], log=lambda _: None)
        why = "自己中途回了大厅" if quit_ else "队伍不满"
        out.append((row["match_id"], f"编号 {row['match_id']}（{why}）：以前按右上角记的 RP {row['rp_delta']:+d} 不用了"
                                     "（游戏一般会免扣），等大厅校准补"))
    return out


def settle(conn, match_id, log=print):
    """按这一局各来源的读数（readings 表）定下名次、击杀、助攻、伤害、老板分、RP，并重写备注、待确认。
    备注里其他来源写的问题（经验值页明细对不上……）保留。"""
    row = storage.get_match(conn, match_id)
    if row is None:
        return
    custom = row["mode"] == modes.CUSTOM
    got, sources = {}, set()  # 项 → {来源: 值}；这一局有哪些来源（没读到的也算，比如总结页上名次没读到）
    for r in storage.readings_of(conn, match_id):
        if r["source"] == SOURCE_ROTATION:  # 不是画面上读的，不算这一局的来源
            continue
        # 玩家改为自定义后，历史读数还在。重新结算时不再采用排位来源和误读的 RP。
        if custom and (r["source"] in (SOURCE_XP, SOURCE_LOBBY) or r["field"].startswith("rp_")):
            continue
        sources.add(r["source"])
        if r["value"] is not None:
            got.setdefault(r["field"], {})[r["source"]] = r["value"]
    problems, old_info = _split_notes(row["review_note"])
    edited = set((row["edited"] or "").split(","))
    fields, notes, filled = {}, [], []
    end = got.get("end_screen", {}).get(SOURCE_HUD)
    quit_ = end == "lobby"  # 自己中途回了大厅（还活着：成盒的局右上角的 RP 本来就另记成 rp_at_death）

    # 名次：几个来源互相核对
    placement = {} if "placement" in edited else got.get("placement", {})
    order = [s for s in PLACEMENT_SOURCES if s in placement]
    if order:
        value = placement[order[0]]
        fields["placement"] = value
        problems = [p for p in problems if not p.startswith("名次")]
        if len({placement[s] for s in order}) > 1:
            notes.append("名次对不上：" + "、".join(f"{s}第 {placement[s]}" for s in order) + "，请核对")
            log(f"           ⚠ {notes[-1]}（编号 {match_id}，先记第 {value} 名）")
        elif row["placement"] is None:
            log(f"           名次没读到，用{order[0]}的第 {value} 名补上（编号 {match_id}）")
        elif len(order) > 1:
            log(f"           名次核对：{'、'.join(order)}都是第 {value}（编号 {match_id}）")
    elif placement.get(SOURCE_HUD) is not None and quit_:
        fields["placement"] = None  # 退出那一刻还剩几队，不是名次（以前的版本记过，清掉）
    elif placement.get(SOURCE_HUD) is not None:  # 只有对局中的剩余小队数：只用来补，不参与核对
        fields["placement"] = placement[SOURCE_HUD]
        problems = [p for p in problems if not p.startswith("名次")]
        if row["placement"] is None:
            filled.append(f"名次 {placement[SOURCE_HUD]}（对局中的剩余小队数）")

    # 击杀、助攻、伤害：总结页为准，对局中补空、核对
    labels = {"kills": "击杀", "assists": "助攻", "damage": "伤害"}
    counted = False  # 击杀来自经验值页（计分次数）
    for field, label in labels.items():
        if field in edited:
            continue
        order = (SOURCE_SUMMARY, SOURCE_HUD, SOURCE_XP) if field != "damage" else (SOURCE_SUMMARY, SOURCE_HUD)
        source, value = _first(got.get(field, {}), order)
        if source is None:
            continue
        fields[field] = value
        hud = got.get(field, {}).get(SOURCE_HUD)
        if source == SOURCE_SUMMARY and hud is not None and hud > value:
            notes.append(f"对局中读到的{label} {hud} 多于总结页的 {value}，请核对")
        if source != SOURCE_SUMMARY and row[field] is None:
            filled.append(f"{label} {value}（{source}）")
        counted |= field == "kills" and source == SOURCE_XP
    if all(fields.get(k) is not None or k in edited for k in ("kills", "assists")):
        problems = [p for p in problems if not p.startswith("击杀/助攻/击倒")]
    if fields.get("damage") is not None or "damage" in edited:
        problems = [p for p in problems if not p.startswith("伤害")]

    # 老板分：只有对局中有
    if got.get("participation", {}).get(SOURCE_HUD) is not None:
        fields["participation"] = got["participation"][SOURCE_HUD]

    # RP：经验值页 → 对局中（只在自己最后被淘汰时记）→ 大厅校准。拿冠军的局不用对局中的：
    # 冠军的名次分是比赛结束后才加的（2026-10-18 实战：右上角最后 +210，经验值页 +263）
    # 自己中途回了大厅、队伍不满又是负分的局也不用：游戏会免扣（见文件开头"队友退出、掉线的局"）
    champion = got.get("placement", {}).get(SOURCE_CHAMPION) == 1
    hud_rp = got.get("rp_delta", {}).get(SOURCE_HUD)
    # 提前成盒与吃鸡跳过经验页时只留存中间 RP 仅作排位存在性证据不写最终 rp_delta
    hud_has_rp = any(got.get(k, {}).get(SOURCE_HUD) is not None for k in ("rp_delta", "rp_at_death", "rp_before_win"))
    short = short_squad(conn, match_id, got, sources)
    distrust = champion or quit_ or short
    order = (SOURCE_XP, SOURCE_LOBBY) if distrust else (SOURCE_XP, SOURCE_HUD, SOURCE_LOBBY)
    source, value = _first(got.get("rp_delta", {}), order)
    if "rp_delta" not in edited and source is None and (quit_ or short) and hud_rp is not None:
        if row["rp_source"] == SOURCE_HUD:  # 以前的版本按右上角记的：清掉，等大厅校准
            fields["rp_delta"], fields["rp_source"] = None, None
        why = "自己中途回了大厅" if quit_ else f"队伍不满（对局中只认出 {_hud_mate_count(conn, match_id)} 名队友）"
        log(f"           {why}：右上角的 RP {hud_rp:+d} 不是最终的（游戏一般会免扣），等经验值页、大厅校准（编号 {match_id}）")
    if row["mode"] is None and (source is not None or hud_has_rp):
        fields["mode"] = modes.RANKED  # 有排位点数说明是排位赛，RP 本身未必采用
    if source is not None and "rp_delta" not in edited:
        fields["rp_delta"], fields["rp_source"] = value, source
        hud = got["rp_delta"].get(SOURCE_HUD)
        if source == SOURCE_XP and hud is not None and hud != value:
            log(f"           RP 核对：经验值页 {value:+d}，对局中最后读到 {hud:+d}（编号 {match_id}；记经验值页的）")
        elif source == SOURCE_XP and hud is not None:
            log(f"           RP 核对：经验值页、对局中都是 {value:+d}（编号 {match_id}）")
        if source != SOURCE_XP:
            problems = [p for p in problems if not p.startswith("RP：")]
            if row["rp_delta"] is None:
                filled.append(f"RP {value:+d}（{source}）")

    # 总结页停留太短：缺的项都补上了，就不用确认
    if "placement" in edited:
        problems = [p for p in problems if not p.startswith("名次")]
    if "rp_delta" in edited:
        problems = [p for p in problems if not p.startswith("RP：")]
    if all(fields.get(k, row[k]) is not None or k in edited for k in ("placement", "kills", "assists", "damage")):
        problems = [p for p in problems if not p.startswith(("总结页停留太短", "在总结页等了"))]
    problems = [p for p in problems if not p.startswith("对局中读到的") and p != NO_END_NOTE]

    # 说明：这一局缺什么（0.3.0 以前记的局没有各来源的读数，原来的说明不动）
    info = [] if sources - {SOURCE_LOBBY} else old_info
    if sources - {SOURCE_LOBBY} and SOURCE_SUMMARY not in sources:
        if counted:
            info.append(XP_ONLY_NOTE)
        elif any(SOURCE_HUD in got.get(k, {}) for k in HUD_FIELDS):
            info.append(HUD_ONLY_NOTE)
        elif SOURCE_XP not in sources:
            info.append(CUSTOM_ELIM_NOTE if custom else ELIM_ONLY_NOTE)
    if quit_:  # 开局就退出、什么数据都没有：记下，但场次和平均数不算它（in_stats）
        if _no_data(got, sources) and (not custom or all(
                got.get(k, {}).get(SOURCE_HUD) == 0 for k in ("kills", "assists", "damage"))):
            info.append(QUIT_EARLY_NOTE if custom else QUIT_EARLY_RP_NOTE)
        elif custom:
            if fields.get("placement", row["placement"]) is None:
                notes.append(CUSTOM_LEFT_NOTE)
        else:
            info.append(LEFT_EARLY_NOTE)
    elif end == "requeue":
        info.append(REQUEUE_NOTE)
    elif end in ("stop", "next"):  # 还活着就没了下文：掉线、崩溃、停止记录
        notes.append(NO_END_NOTE)
    if short and source != SOURCE_XP:
        info.append(SHORT_SQUAD_NOTE)

    all_notes = notes + problems
    fields["review_note"] = "；".join(all_notes + info) or None
    fields["needs_review"] = int(bool(all_notes))
    update_unedited(conn, match_id, fields)
    if filled:
        log(f"           用别的来源补上（编号 {match_id}）：{'、'.join(filled)}")
    for note in notes:
        if note.startswith("对局中读到的"):
            log(f"           ⚠ {note}（编号 {match_id}）")


def save_rotation_map(conn, match_id, name, label, log):
    """下载完成时再次核对，只给地图仍为空、没有手动修改过地图的非自定义局补地图。
    readings 记一行来源"地图轮换"。label：模式的名字（排位、匹配），写日志用。"""
    cur = conn.execute("UPDATE matches SET map = ? WHERE match_id = ? AND map IS NULL AND mode IS NOT ? "
                       "AND ',' || COALESCE(edited, '') || ',' NOT LIKE '%,map,%'", (name, match_id, modes.CUSTOM))
    conn.commit()
    if cur.rowcount:
        storage.save_readings(conn, match_id, SOURCE_ROTATION, {"map": name}, f"{datetime.now():{STAMP}}")
        log(f"           开局画面没认出地图，按当时的{label}轮换补上：{name}（编号 {match_id}）")


def fill_map_later(db_path, match_id, mode, window, log):
    """PostMatch._fill_map 的后半：存着的轮换没覆盖到这一局，下载一次再查（在另一个线程里跑，用自己的数据库连接）。
    出了错只写日志，不影响记录。"""
    import map_rotation

    label = MODE_LABELS.get(mode, mode)
    try:
        result = map_rotation.fetch()
        if not result["ok"]:
            log(f"           开局画面没认出地图；下载地图轮换没成功（{result['error']}），地图空着（编号 {match_id}）")
            return
        name, covered = map_rotation.map_between(mode, *window)
        if not name:
            why = f"排队到开局之间{label}换过图（或者不是大逃杀的图）" if covered else "下载的轮换也没覆盖到这局的时间"
            log(f"           开局画面没认出地图；{why}，不按轮换补（编号 {match_id}）")
            return
        conn = storage.connect(db_path)
        try:
            save_rotation_map(conn, match_id, name, label, log)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001  补不上就空着，记录程序照常
        log(f"           按地图轮换补地图出错：{e!r}（编号 {match_id}）")


def _db_file(conn):
    """数据库文件的路径；内存里的数据库是 None。"""
    return conn.execute("PRAGMA database_list").fetchone()[2] or None


def _valid_place(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else None


class PostMatch:
    _player_name_source = None
    _known_names = None

    def __init__(self, conn, log=print, name_slip=0.8, on_round_end=None, on_match_saved=None):
        self.conn, self.log, self.on_round_end = conn, log, on_round_end
        self.on_match_saved = on_match_saved
        self.inserted = 0  # 由这里新记下的局数（没有总结页的局）
        self.info = {}  # 开局画面读到的这一局的模式、地图，对局中认出的传奇
        self.unknown_maps = set()  # 开局画面上读到、但不在已知地图名单里的文字
        self.player_name = None  # 这次记录认出的玩家名
        self._player_name_source = None  # 当前玩家名的来源 用于高权威来源纠偏相似误读
        self.account_id = None  # 平台探测锁定的游戏账号编号 未开启或未认出为 None
        self.name_slip = name_slip  # 和之前的名字这么像，就当作识别误差（见 config/player_name.json）
        self.unnamed = []  # 这次记录里存下时还不知道玩家名的局，认出名字后补上
        self.unattributed = []  # 这次记录里存下时还未锁定 account_id 的局 首次锁定后补上
        self.saved = []  # 这次记录里存下的所有局（之前记的名字原来是截短的，改成完整的时用）
        self.last_xp = None  # 上一次用过的经验值页读数（补进了一局或单独记了一局），不随每局清掉
        self._known_names = self._load_known_names()
        self.reset()

    def set_account_id(self, account_id):
        """锁定或切换当前会话的平台账号 切号或清空时清旧名防串号"""
        if self.account_id is not None and self.account_id != account_id:
            self.saw_start, self.last_xp = False, None
        if account_id is None:
            if self.account_id is None:
                return
            self.account_id = None
            self.player_name = None
            self._player_name_source = None
            self.unnamed = []
            self.saved = []
            return
        if account_id == self.account_id:
            return
        prev = self.account_id
        self.account_id = account_id
        if prev is None:
            if self.unattributed:
                try:
                    # 只补名字对得上或还没认出名字的局 防把别的号盖上新号
                    known = {r[0] for r in self.conn.execute(
                        "SELECT name_key FROM player_names WHERE account_id = ?", (account_id,))}
                    keep = []
                    for match_id in self.unattributed:
                        row = storage.get_match(self.conn, match_id)
                        name = row["player_name"] if row else None
                        if name is None or storage.name_key(name) in known or (
                                self.player_name and storage.same_name(name, self.player_name)):
                            update_unedited(self.conn, match_id, {"account_id": account_id})
                        else:
                            keep.append(match_id)
                    self.unattributed = keep
                except sqlite3.Error:
                    self.account_id = prev
                    raise
        else:
            self.player_name = None
            self._player_name_source = None
            self.unnamed = []
            self.unattributed = []
            self.saved = []
            self.reset()
            self.info = {}
            self.unknown_maps = set()

    def reset(self):
        self.saw_start = False  # 只认本轮实际出现过的开局横幅，模式和地图可能来自上一次读取
        self.match_id = None  # 这一局总结页存进数据库后的编号
        self.summary = None  # 这一局总结页的读数和时间
        self.xp = None  # 这一局读得最好的一次经验值页：(读数, 问题, 截图路径, 时间)
        self.xp_done = False  # 核对通过的经验值页已经用过了（补进这一局，或单独记成一局）
        self.xp_match_id = None  # 经验值页实际写进的局；与总结页冲突时可能不是 self.match_id
        self.elim = None  # 这一局淘汰画面读到的名次：(名次, 置信度, 时间)
        self.champion = None  # 认出"捍卫者"（冠军）的时间
        self.hud = None  # 这一局对局中最后的读数（见 in_match.py 的 InMatchWatcher._hand_over）
        self.hud_end = None  # 对局中看到这一局结束的时间（读数要等回到大厅、下一局开局时才交来）
        self._reopened_hud_end = None

    def info_complete(self):
        return "mode" in self.info and "map" in self.info

    def place(self):
        """这一局的名次（1 = 吃鸡）；还没读到返回 None。

        2026-12-08：录像拼好 MP4 时把它写进 .json 的 match.place（match_recording 的 place= 接的就是这里），
        按条件删整局之前拿它和 champion 事件互相核对（highlights.keep_verdict）。优先级对齐
        PLACEMENT_SOURCES（总结页 / 无错经验值页 / 淘汰画面），冠军横幅与无错赛后第 1 名优先保护。"""
        if self.champion is not None:
            return 1
        summary_values = self.summary[0] if self.summary else None
        summary_place = _valid_place(summary_values.get("placement")) if isinstance(summary_values, dict) else None
        xp_values = self.xp[0] if self.xp and not self.xp[1] else None
        xp_place = _valid_place(xp_values.get("placement")) if isinstance(xp_values, dict) else None
        elim_place = _valid_place(self.elim[0]) if self.elim is not None else None
        if summary_place == 1 or xp_place == 1:
            return 1
        return next((p for p in (summary_place, xp_place, elim_place) if p is not None), None)

    def _locked_placement(self):
        """赛后结算来源已确认的有效名次 未锁定时返回 None"""
        if self.champion is not None:
            return 1
        summary_values = self.summary[0] if self.summary else None
        summary_place = _valid_place(summary_values.get("placement")) if isinstance(summary_values, dict) else None
        if summary_place is not None:
            return summary_place
        xp_values = self.xp[0] if self.xp and not self.xp[1] else None
        return _valid_place(xp_values.get("placement")) if isinstance(xp_values, dict) else None

    def _pages_time(self):
        """这一局总结页、经验值页最晚出现的时间；都还没有为 None。"""
        pages = [t for t in (self.summary and self.summary[1], self.xp and self.xp[3]) if t]
        return max(pages) if pages else None

    def _late(self, when):
        """when 比这一局的总结页、经验值页晚了 SAME_MATCH_SECONDS 秒以上：是新的一局（没认出开局画面）。"""
        pages = self._pages_time()
        return pages is not None and (when - pages).total_seconds() > SAME_MATCH_SECONDS

    def _match_exists(self, match_id):
        return match_id is not None and storage.get_match(self.conn, match_id) is not None

    def _stale_hud(self, hud):
        # 此处有意为之 取最早结算页时间 避免同局在结算页停留过久后切经验值页误判为过期
        pages = [t for t in (self.summary and self.summary[1], self.xp and self.xp[3]) if t]
        earliest = min(pages) if pages else None
        ended = hud.get("ended")
        return earliest is not None and ended is not None and (earliest - ended).total_seconds() > HUD_STALE_SECONDS

    # ---------- 各个画面交来的数据 ----------

    def on_match_start(self, reading, when):
        """开局画面上读了一帧之后调用（reading 来自 match_start.read_match_start）。读到的项记下来，留给这一局用。"""
        self.saw_start = True
        if reading is None:  # 反复进入开局横幅，模式和地图已读全
            return
        new = {k: reading[k] for k in ("mode", "map") if reading[k] is not None and k not in self.info}
        if reading["map"] is None and len(reading["raw_map"]) >= 2:
            self.unknown_maps.add(reading["raw_map"])
        if new:
            self.info.update(new)
            text = "、".join(MODE_LABELS.get(v, v) if k == "mode" else v for k, v in new.items())
            self.log(f"[{when:%H:%M:%S}] 开局画面：读到 {text}")

    def on_legend(self, legend, when):
        """对局中认出了自己用的传奇（中文名）之后调用，留给这一局用。
        legend 为 None：新的一局开始了，之前认出的不算数（比如之前在靶场里认出的）。"""
        if legend is None:
            self.info.pop("legend", None)
            return
        self.info["legend"] = legend
        self.log(f"[{when:%H:%M:%S}] 对局中：认出传奇 {legend}")

    @staticmethod
    def _source_rank(where):
        return PLAYER_NAME_AUTHORITY.get(where, 0)

    def _load_known_names(self):
        """初始化缓存库内历史规范玩家名集合 避免 0.3s 采集热循环重复查库"""
        if self.conn is None:
            return set()
        known = set()
        saved = set(getattr(self, "saved", ()))
        try:
            if saved:
                for row in self.conn.execute(
                        "SELECT match_id, player_name FROM matches WHERE player_name IS NOT NULL AND TRIM(player_name) != ''"):
                    if row["match_id"] not in saved:
                        known.add(storage.name_key(row["player_name"]))
            else:
                for row in self.conn.execute(
                        "SELECT DISTINCT player_name FROM matches WHERE player_name IS NOT NULL AND TRIM(player_name) != ''"):
                    known.add(storage.name_key(row["player_name"]))
            for row in self.conn.execute(
                    "SELECT DISTINCT player_name FROM lobby_readings WHERE player_name IS NOT NULL AND TRIM(player_name) != ''"):
                known.add(storage.name_key(row["player_name"]))
            for row in self.conn.execute(
                    "SELECT DISTINCT name_key FROM player_names WHERE name_key IS NOT NULL AND TRIM(name_key) != ''"):
                known.add(storage.name_key(row["name_key"]))
        except sqlite3.Error:
            return set()
        return known

    def _known_name_set(self):
        if self._known_names is None:
            self._known_names = self._load_known_names()
        return self._known_names

    def _backfill_session_name(self, old, new):
        """回修本会话未手改且仍挂在旧名下的对局记录"""
        if self.conn is None:
            return []
        current_id = getattr(self, "match_id", None)
        candidates = list(dict.fromkeys([*self.saved, *([current_id] if current_id is not None else [])]))
        fixed = []
        for match_id in candidates:
            row = storage.get_match(self.conn, match_id)
            if row is None or row["player_name"] is None or not storage.same_name(row["player_name"], old):
                continue
            row_acct = row["account_id"] if "account_id" in row.keys() else None
            if self.account_id is not None and row_acct is not None and row_acct != self.account_id:
                continue
            update_unedited(self.conn, match_id, {"player_name": new})
            fixed.append(match_id)
        return fixed

    def on_player_name(self, name, when, where):
        """读到自己的玩家名之后调用（where：在哪读到的，写日志用）。
        - 第一次读到：记下，并补上这次记录里之前存下、还不知道名字的局
        - 和之前的一样（不管空格）：不用管，更高权威度来源时升级权威度
        - 一个是另一个的开头（2026-11-04：总结页卡片上名字太长时游戏会截短，"Asuna[dkaldad"）：记完整的那个；
          之前记的是截短的，这次记录里已经存下的局改成完整的（以前存下的局不动：账号对照表会照常问是不是同一个人）
        - 和之前的很像：新来源权威度更高或命中本地库历史规范名时纠偏并回修本会话错写记录，否则当作识别误差
        - 完全不一样：换了账号（用终端运行时，一次记录可能跨过重启游戏），之后的局记在新名字下"""
        old = self.player_name
        old_source = self._player_name_source
        old_rank = self._source_rank(old_source)
        new_rank = self._source_rank(where)
        if old is not None and storage.same_name(name, old):
            if new_rank > old_rank:
                self._player_name_source = where
            return
        full = storage.truncated_of(name, old) if old is not None else None
        if full is not None and len(storage.name_key(old if full == name else name)) >= TRUNCATED_NAME_MIN:
            if full == old:
                self.log(f"[{when:%H:%M:%S}] {where}读到玩家名 {name}，是 {old} 被截短了，仍记在 {old} 下")
                return
            self.player_name = full
            if new_rank >= old_rank:
                self._player_name_source = where
            fixed = self._backfill_session_name(old, full)
            self.log(f"[{when:%H:%M:%S}] {where}读到玩家名 {full}，之前的 {old} 是被截短的，改记 {full}"
                     + (f"（这次记录里的 {len(fixed)} 局也改过来：编号 {'、'.join(map(str, fixed))}）" if fixed else ""))
            return
        if old is not None and storage.name_similarity(name, old) >= self.name_slip:
            if new_rank > old_rank:
                prev_where = old_source or "此前"
                self.player_name = name
                self._player_name_source = where
                fixed = self._backfill_session_name(old, name)
                self.log(f"[{when:%H:%M:%S}] {where}读到玩家名 {name}，覆盖{prev_where}的相似读数 {old}"
                         + (f"（这次记录里的 {len(fixed)} 局也改过来：编号 {'、'.join(map(str, fixed))}）"
                            if fixed else ""))
                return
            known = self._known_name_set()
            if storage.name_key(name) in known and storage.name_key(old) not in known:
                self.player_name = name
                self._player_name_source = where
                fixed = self._backfill_session_name(old, name)
                self.log(f"[{when:%H:%M:%S}] {where}读到玩家名 {name}，命中历史已知玩家名，纠正 {old} 为 {name}"
                         + (f"（这次记录里的 {len(fixed)} 局也改过来：编号 {'、'.join(map(str, fixed))}）" if fixed else ""))
                return
            self.log(f"[{when:%H:%M:%S}] {where}读到玩家名 {name}，和 {old} 很像，当作识别误差，仍记在 {old} 下")
            return
        self.player_name = name
        self._player_name_source = where
        if old is None:
            self.log(f"[{when:%H:%M:%S}] {where}：认出玩家名 {name}")
        else:
            # 只有平台账号已锁定且新名字来自总结页或对局中才回改同账号本轮旧名
            # 未锁平台账号时完全不同的名字视为真实换号 不得回改之前存下的局
            moved = []
            if self.account_id is not None and where != "大厅":
                moved = [m for m in self.saved
                         if (row := storage.get_match(self.conn, m)) is not None
                         and (row["account_id"] if "account_id" in row.keys() else None) == self.account_id
                         and row["player_name"] is not None and storage.same_name(row["player_name"], old)]
                for match_id in moved:
                    update_unedited(self.conn, match_id, {"player_name": name})
            self.log(f"[{when:%H:%M:%S}] {where}：玩家名从 {old} 变成 {name}（换了账号？），之后的局记在 {name} 下"
                     + (f"；这次记录里记在 {old} 下的 {len(moved)} 局也改过来（编号 {'、'.join(map(str, moved))}）"
                        if moved else ""))
        if self.unnamed:
            for match_id in self.unnamed:
                update_unedited(self.conn, match_id, {"player_name": name})
            self.log(f"           之前存下的 {len(self.unnamed)} 局（编号 {'、'.join(map(str, self.unnamed))}）补上玩家名")
            self.unnamed = []

    def on_eliminated(self, placement, score, when):
        """淘汰画面读到名次之后调用（见 eliminated.py）。一局只认第一次读到的。"""
        if self._late(when):
            self.finish()  # 新的一局（没认出开局画面）：上一局先收尾
        elif self.elim is not None and placement == self.elim[0]:
            return  # 同一个画面又出现了一次
        elif self.elim is not None:
            gap = (when - self.elim[2]).total_seconds()
            if gap > SAME_MATCH_SECONDS:
                self.log(f"[{when:%H:%M:%S}] 两次淘汰画面相隔 {gap:.0f} 秒，中间没看到大厅或新开局，"
                         f"可能是观战，保留第 {self.elim[0]} 名，忽略第 {placement} 名")
                return
            self.log(f"[{when:%H:%M:%S}] 这一局又看到\"排名第 {placement}\"（之前是第 {self.elim[0]}），只认第一次")
            return
        locked = self._locked_placement()
        if locked is not None and placement != locked:
            # 此处有意为之 保留同排名切回实况核对 仅忽略赛后已锁定名次后的异名次观战淘汰横幅
            self.log(f"[{when:%H:%M:%S}] 赛后结算已确认第 {locked} 名，忽略迟到的淘汰画面第 {placement} 名")
            return
        self.elim = (placement, score, when)
        if self.match_id is not None:  # 总结页已经存下了（淘汰画面这次比它晚）
            if not self._match_exists(self.match_id):
                # 此处有意为之 删局后清空整轮状态防止 finish 复活
                self.reset()
                return
            self._save_elim(self.match_id)
            self._settle(self.match_id)

    def on_champion(self, when, where):
        """认出"捍卫者"（冠军）：拿冠军那一刻的横幅，或者总结页顶部的标题。名次就是第 1。"""
        # 此处有意为之 仅对非总结页来源按超窗切局 保留总结页标题防误切保护
        if where != SOURCE_SUMMARY and self._late(when):
            self.finish()
        if self.champion is None:
            self.log(f"[{when:%H:%M:%S}] {where}：捍卫者（冠军），记第 1 名")
        self.champion = self.champion or when
        if self.match_id is not None:
            if not self._match_exists(self.match_id):
                # 此处有意为之 删局后清空整轮状态防止 finish 复活
                self.reset()
                return
            self._save_champion(self.match_id)
            self._settle(self.match_id)

    def on_hud_end(self, when):
        """对局中看到这一局结束了（结算画面）。对局中的读数等回到大厅、下一局开局时才交来（先读结算画面，见 in_match.py）。"""
        self.hud_end = when

    def on_hud_final(self, hud):
        """对局中最后的读数（一局结束以后，回到大厅、下一局开局、停止记录时，见 in_match.InMatchWatcher._hand_over）：
        started、ended（时间）、end（怎么结束的：eliminated / champion / summary / xp / lobby / next / stop）、
        saw_start（看到了这一局的开局画面）、own_dead（结束时自己已经成盒）、values（右上角各项，没有的为 None）、
        mates（[{slot, name, legend}]）、weapons（每一段拿在手上的武器 [(编号, 开始秒, 结束秒)]，见 weapons.WeaponTimer）。"""
        if (self._reopened_hud_end is not None and not hud.get("saw_start")
                and hud.get("ended") == self._reopened_hud_end):
            # 此处有意为之 丢弃已命中重开经验值页去重的延迟交接幽灵 HUD
            self._reopened_hud_end = None
            self.log(f"[{hud['ended']:%H:%M:%S}] 对局中的数据属于已去重的重开经验值页，跳过")
            return
        if self._late(hud["started"]):
            self.finish()  # 这些数据比上一局的结算画面还晚：是新的一局
        if self._stale_hud(hud):
            self.log(f"[{hud['ended']:%H:%M:%S}] 对局中的数据已过期（早于本局结算），丢弃，不并入当前这一局")
            return
        if self.match_id is not None:
            row = storage.get_match(self.conn, self.match_id)
            if row is None:
                self.log(f"           编号 {self.match_id} 已被删除，跳过对局中的数据")
                # 此处有意为之 整轮 reset 阻断残留 elim champion xp 在 finish 时复活已删战绩
                self.reset()
                return
            self.hud = hud
            if hud.get("legend") and row["legend"] is None:
                update_unedited(self.conn, self.match_id, {"legend": hud["legend"]})
            self._save_hud(self.match_id)
            self._merge_mates(self.match_id)
            self._settle(self.match_id)
            return
        self.hud = hud

    def _check_hud_mode(self, evidence, match_id):
        """收尾时用独立来源核对 HUD 的模式证据。"""
        if len(evidence) > 1:
            labels = "、".join(modes.label(mode) for mode in sorted(evidence))
            self.log(f"           ⚠ 模式核对：右上角同时出现{labels}证据")
            return
        detected, = evidence
        row = storage.get_match(self.conn, match_id) if match_id is not None else None
        mode = row["mode"] if row is not None else self.info.get("mode")
        signal = "排位 RP" if detected == modes.RANKED else f"{modes.label(detected)}圆标"
        # 模式是靠右上角的 RP 推出来的：开局画面没读出排位、经验值页没给 RP，右上角有 RP（队伍不满、中途退出的局，
        # 右上角的 RP 不采用，模式照样按它记成排位，见 settle）
        hud_rp = row is not None and any(r["source"] == SOURCE_HUD and r["value"] is not None
                                         for r in storage.readings_of(self.conn, match_id, "rp_delta"))
        hud_inferred = (row is not None and mode == modes.RANKED and hud_rp and row["rp_source"] != SOURCE_XP
                        and self.info.get("mode") != modes.RANKED
                        and "mode" not in (row["edited"] or "").split(","))
        if hud_inferred:
            self.log(f"           模式核对：右上角出现{signal}，战绩排位由 HUD RP 推断，缺少独立模式证据")
        elif mode == detected:
            self.log(f"           模式核对：右上角{signal}与本局模式一致")
        elif mode is None:
            self.log(f"           模式核对：右上角出现{signal}，开局和结算未确认模式")
        else:
            self.log(f"           ⚠ 模式核对：右上角出现{signal}，本局记录为{modes.label(mode)}")

    def on_summary_saved(self, match_id, values, when, player_name=None):
        """总结页存进数据库之后调用（总结页的读数、队友已经记进去了）。player_name：总结页中间卡片上读到的名字（没读到为 None）。"""
        if self.match_id is not None or (
            self.hud is not None and self.hud.get("ended") is not None
            and (when - self.hud["ended"]).total_seconds() > HUD_STALE_SECONDS
        ):  # 没看到开局画面，又来了一局新的总结页：上一局先收尾
            # 此处有意为之 滞留超窗的无总结页旧局 HUD 先独立收尾 不并入新总结页
            self.finish()
        self.match_id, self.summary = match_id, (values, when)
        if player_name is not None:
            self.on_player_name(player_name, when, "总结页")
        fields = dict(self.info)
        if self._legend():
            fields["legend"] = self._legend()
        if self.player_name is not None:
            fields["player_name"] = self.player_name
        if self.account_id is not None:
            fields["account_id"] = self.account_id
        if fields:
            update_unedited(self.conn, match_id, fields)
        self._wait_for_name(match_id)
        if self.elim is not None:
            self._save_elim(match_id)
        if self.champion is not None:
            self._save_champion(match_id)
        if self.hud is not None:
            self._save_hud(match_id)
            self._merge_mates(match_id)
        self._settle(match_id)
        self._use_xp()

    def on_summary_mode(self, match_id, mode, when):
        """总结页上认出了这一局是某个轮换玩法（最后两行是这个玩法的标签，见 summary_page.detect_mode）：模式记成它。
        开局横幅漏读模式时，以总结页的识别结果兜底。
        排位那套不算它（见 modes.is_ranked）。"""
        row = storage.get_match(self.conn, match_id)
        if row is None or row["mode"] in (mode, modes.CUSTOM) or "mode" in (row["edited"] or "").split(","):
            return
        before = row["mode"]
        name = modes.label(mode)
        update_unedited(self.conn, match_id, {"mode": mode})
        self.log(f"[{when:%H:%M:%S}] 总结页：最后两行是{name}的标签，这一局记为{name}"
                 + (f"（开局画面读到的模式是 {MODE_LABELS.get(before, before)}，改成{name}）" if before else ""))

    def on_summary_upgraded(self, match_id, values, when):
        """同一局的总结页后来又读全了（原来没读全就离开、存成了待确认）：把读数补进那一局，不新插一局、也不再 finish。
        只重新结算总结页那几项：模式、地图、传奇在第一次存下时已经写在这一局上了。这一局已经不是当前这一局时忽略。"""
        if self.match_id != match_id:
            self.log(f"[{when:%H:%M:%S}] 总结页补全时编号 {match_id} 已不是当前局（当前 {self.match_id}），跳过")
            return
        self.summary = (values, when)
        self._settle(match_id)
        self._use_xp()

    def on_summary_later(self, match_id, when, mates, name, champion):
        """总结页上先留着、晚点才读的（2026-11-01，见 live_collect.SummaryWatcher.catch_up）：两名队友、自己的名字（没读到为 None）、
        顶部是不是"捍卫者"。一般在对局中的数据交来之前读（队友等它来了再对上）；已经交来了就马上对上。
        万一这一局已经收尾了（没认出大厅、开局画面就进了下一局），也补进那一局。"""
        if name is not None:
            before = self.player_name
            self.on_player_name(name, when, "总结页")
            if not self._match_exists(match_id):
                if match_id == self.match_id:
                    self.reset()
                return
            if self.player_name != before:  # 第一次认出、或者换了账号：这一局记在新名字下
                update_unedited(self.conn, match_id, {"player_name": self.player_name})
        elif not self._match_exists(match_id):
            if match_id == self.match_id:
                self.reset()
            return
        storage.save_teammates(self.conn, match_id, mates)
        current = match_id == self.match_id
        if current and self.hud is not None:
            self._merge_mates(match_id)
        if champion and current:
            self.on_champion(when, SOURCE_SUMMARY)
        elif champion:
            self.log(f"[{when:%H:%M:%S}] 总结页：捍卫者（冠军），记第 1 名（编号 {match_id}）")
            storage.save_readings(self.conn, match_id, SOURCE_CHAMPION, {"placement": 1}, f"{when:%Y-%m-%d %H:%M:%S}")
            self._settle(match_id)

    def _custom_match(self):
        """已认出自定义开局，或战绩页已把本局改为自定义。"""
        if self.info.get("mode") == modes.CUSTOM:
            return True
        row = storage.get_match(self.conn, self.match_id) if self.match_id is not None else None
        return row is not None and row["mode"] == modes.CUSTOM

    def xp_pending(self):
        """这一局有别的数据（总结页、对局中、淘汰画面、冠军），经验值页还没用上：这时屏幕上的经验值页就是这一局的，
        RP 一对上就能先响提示音（见 live_collect.ScreenWatcher）。没有别的数据时可能是在大厅里重新打开的上一局，等读完整页再说。"""
        return not self.xp_done and not self._custom_match() and any(
            x is not None for x in (self.match_id, self.hud, self.hud_end, self.elim, self.champion))

    def on_xp(self, reading, problems, path, when):
        """识别了一张经验值页之后调用：数字停下来的那一张，或者离开时的最后一帧（见 live_collect.ScreenWatcher）。
        返回 True：这一局第一次读全（"经验值页"那一声在这时响，2026-11-04 用户决定）。"""
        if self._custom_match():
            return False  # 自定义没有排位结算，不用误认的经验值页补 RP、段位或另记一局
        if self.xp is not None:
            prev_xp, _, _, prev_when = self.xp
            gap = (when - prev_when).total_seconds()
            if self.xp_done and _rank_retry(prev_xp, reading, problems):
                self._upgrade_xp_rank(reading, problems, when)
                return False
            differs = _xp_differs(prev_xp, reading)
            has_data = not problems or reading.get("rp_delta") is not None or reading.get("placement") is not None
            if (gap > SAME_MATCH_SECONDS and has_data) or (gap >= MIN_NEW_MATCH_XP_SECONDS and not problems and differs):
                why = "，读数有变化" if differs else ""
                self.log(f"[{when:%H:%M:%S}] 经验值页距上一局已过 {gap:.0f} 秒{why}，先收尾上一局再核对")
                self.finish()
        if self.xp_done:
            if not self._upgrade_xp_rank(reading, problems, when):
                self.log(f"[{when:%H:%M:%S}] 经验值页：本局已记录经验值页，跳过重复读数"
                         f"（RP {signed(reading.get('rp_delta'))}，第 {reading.get('placement') or '-'} 名）")
            return False
        if self._reopened_xp(reading, problems):
            if all(x is None for x in (self.match_id, self.elim, self.champion)) and not self.info:
                # 此处有意为之 命中重开经验值页去重时清除残留幽灵 HUD 与延迟交接标记 防 finish 再落库仅 HUD 局
                if self.hud_end is not None:
                    self._reopened_hud_end = self.hud_end
                    self.hud_end = None
                if self.hud is not None and not self.hud.get("saw_start"):
                    self.hud = None
            self.log(f"[{when:%H:%M:%S}] 回到了上一局的经验值页（在大厅里打开的），不重复记")
            return False
        if (self.xp is not None and not self.xp[1] and not problems
                and ranks.score(*(self.xp[0].get(k) for k in RANK_FIELDS)) is None):
            previous = self.xp[0]
            if any(previous.get(k) is None or previous.get(k) != reading.get(k) for k in ("rp_delta", "placement")):
                self.log(f"[{when:%H:%M:%S}] 经验值页：与本局已核对读数不一致"
                         f"（RP {signed(reading.get('rp_delta'))}，第 {reading.get('placement') or '-'} 名），跳过不覆盖")
                return False  # 不能用不一致的读数覆盖已核对的 RP 和名次
            if (ranks.score(*(reading.get(k) for k in RANK_FIELDS)) is not None
                    and not _rank_retry(previous, reading, problems)):
                self.log(f"[{when:%H:%M:%S}] 经验值页：与本局已核对读数不一致"
                         f"（RP {signed(reading.get('rp_delta'))}，第 {reading.get('placement') or '-'} 名），跳过不覆盖")
                return False  # 段位完整，但其他已读字段不一致
        first_full = not problems and (self.xp is None or bool(self.xp[1]))
        if self.xp is None or xp_score(reading, problems) > xp_score(*self.xp[:2]):
            self.xp = (reading, problems, path, when)
        elif not self.xp[1] and _rank_retry(self.xp[0], reading, problems):
            previous, notes, old_path, old_when = self.xp
            self.xp = ({**previous, **{k: reading[k] for k in RANK_FIELDS}, "raw": reading.get("raw")},
                       notes, old_path, old_when)
        if self.xp[1]:  # 到目前为止还没有一次读全
            self.log(f"[{when:%H:%M:%S}] 经验值页没读全（{problems[0]}）。下次等数字停下再离开")
        self._use_xp()
        return first_full

    def finish(self, *, returned_to_lobby=False):
        """这一局彻底结束（下一局开局、回到大厅，或停止运行）。没有总结页的局在这里单独记一局。
        开局画面会反复进出。回到大厅或已有本局数据时，清掉开局画面读到的模式、地图。"""
        had_match = any(x is not None for x in (self.match_id, self.xp, self.elim, self.hud, self.champion))
        match_id = self.match_id
        if match_id is None:
            if self.xp is not None and not self.xp_done:
                reading, problems, path, when = self.xp
                if not (self._xp_alone() and self._xp_of_last_match(reading, problems, when)):
                    match_id = self._insert_xp_only(reading, not problems, problems, path, when, with_others=True)
            elif self._hud_counts():
                match_id = self._insert_hud_only()
            elif self.elim is not None or self.champion is not None:
                match_id = self._insert_elim_only()
        if match_id is not None and self.hud is not None:
            self._merge_reconnect(match_id)
        if self.hud and self.hud.get("modes"):
            self._check_hud_mode(self.hud["modes"], match_id)
        if match_id is not None:  # 模式定下来以后（上面可能刚补成排位）
            self._fill_map(match_id)
        if had_match and "map" not in self.info and self.unknown_maps:
            self.log(f"           开局画面没认出地图（读到：{'、'.join(sorted(self.unknown_maps))}）。"
                     "如果是新地图，可以加进 config/match_start.json")
        if had_match or returned_to_lobby:
            self.info, self.unknown_maps = {}, set()
        self.reset()
        if self.on_round_end is not None:
            self.on_round_end()

    # ---------- 内部 ----------

    def _settle(self, match_id):
        settle(self.conn, match_id, self.log)

    def _fill_map(self, match_id):
        """开局画面没认出地图（2026-12-05 用户定的）：排位、匹配局按这局排队到开局那段时间的地图轮换补上，规则见
        map_rotation.map_between。存着的轮换没覆盖到、"当前地图"又开着时，另开一个线程下载一次再补（fill_map_later），
        不耽误记录程序看下一局的大厅、开局画面。玩家在战绩页改过地图的局不动。"""
        import map_rotation  # 用的时候才 import：map_rotation → telemetry → post_match 会绕回来

        row = storage.get_match(self.conn, match_id)
        if (row is None or row["map"] or row["mode"] not in map_rotation.FILL["modes"] or not row["ended_at"]
                or "map" in (row["edited"] or "").split(",")):
            return
        started = (self.hud or {}).get("started")  # 这一局第一次看到自己界面的时间
        if started is not None:  # 往前算排队、选传奇、跳伞
            end = started.timestamp()
            window = (end - map_rotation.FILL["queue_minutes"] * 60, end)
        else:  # 不知道什么时候开的：从结束往前算排队加最长的一局
            end = datetime.strptime(row["ended_at"], STAMP).timestamp()
            window = (end - map_rotation.FILL["longest_minutes"] * 60, end)
        name, covered = map_rotation.map_between(row["mode"], *window)
        label = MODE_LABELS.get(row["mode"], row["mode"])
        if name:
            save_rotation_map(self.conn, match_id, name, label, self.log)
        elif covered:
            self.log(f"           开局画面没认出地图；排队到开局之间{label}换过图（或者不是大逃杀的图），不按轮换补（编号 {match_id}）")
        elif map_rotation.enabled():
            path = _db_file(self.conn)
            if path:
                # daemon=True（2026-12-06）：记录子进程退出时不等这个线程（它可能还在下载地图轮换，单次最多 15 秒，
                # 直连不通还要走备用线路）。不设也不会卡住：托盘停记录时最多等子进程 100 秒就强制结束。
                # 代价：下载还没完就关了游戏的话，这一局的地图不补了（以后也不会再补，留空）
                threading.Thread(target=fill_map_later, args=(path, match_id, row["mode"], window, self.log),
                                 name="fill-map", daemon=True).start()

    def _hud_counts(self):
        """对局中的数据能不能单独记一局：看到了开局画面，或者看到了结算画面（靶场里的不算）。"""
        h = self.hud
        if h is not None and h["saw_start"] and self.info.get("mode") == modes.CUSTOM:
            return True  # 自定义开局和本人 HUD 都已确认，右上角漏读也保留这一局
        return h is not None and (h["saw_start"] or h["end"] in ("eliminated", "champion", "summary", "xp", "squad_out")) \
            and (any(h["values"].get(k) is not None for k in HUD_FIELDS) or h["mates"])

    def _reopened_xp(self, reading, problems):
        """是不是在大厅里重新打开了上一局的经验值页：纯净空轮按已读项与上次一致拦截；
        若仅伴随无开局证据的幽灵 HUD 或孤立 hud_end，则在无读数问题且 RP、名次、完整段位总分与所有非空项全一致时同样拦截。"""
        if self.last_xp is None or self.saw_start:
            return False
        if all(x is None for x in (self.match_id, self.hud, self.hud_end, self.elim, self.champion)):
            if not self.info and all(self.last_xp.get(k) is not None and self.last_xp[k] == reading.get(k)
                                     for k in ("kills", "assists")) and _rank_retry(self.last_xp, reading, problems):
                return True  # 上次只缺段位；重新打开时读全也不是新的一局
            read = {k: reading[k] for k in XP_FIELDS if reading[k] is not None}
            return bool(read) and all(self.last_xp[k] == v for k, v in read.items())
        # 此处有意为之 仅在无开局证据的幽灵 HUD 或孤立 hud_end 下按总分和全字段强重合去重
        if (any(x is not None for x in (self.match_id, self.elim, self.champion)) or self.info
                or (self.hud is not None and self.hud.get("saw_start"))):
            return False
        if problems or reading.get("rp_delta") is None or reading.get("placement") is None:
            return False
        cur_score = ranks.score(*(reading.get(k) for k in RANK_FIELDS))
        last_score = ranks.score(*(self.last_xp.get(k) for k in RANK_FIELDS))
        if cur_score is None or last_score is None or cur_score != last_score:
            return False
        read = {k: reading[k] for k in XP_FIELDS if reading[k] is not None}
        return bool(read) and all(self.last_xp.get(k) == v for k, v in read.items())

    def _merge_reconnect(self, match_id):
        """掉线重连（2026-12-02 用户定的）：游戏关了（停止记录）时还活着的那一局，RECONNECT_WINDOW 以内又认出了同样的队友、
        中间没读到大厅、模式和地图对得上（读到了的话），就是重连回了同一局：前半局拿过的武器并进这一局（排在前面），前半局删掉。
        2026-12-01 反馈版 #88 的日志：游戏关了 2 分钟后重连回去，Evo 记成两局，前半局按右上角记了 -43，大厅只扣了后半局
        经验值页的 -38。只看紧挨着的上一局；玩家在战绩页改过的那一局不动。"""
        h = self.hud
        started = h.get("started")
        names = [m["name"] for m in h["mates"] if m["name"]]
        names += [m["name"] for m in storage.teammates_of(self.conn, match_id) if m["name"]]
        if started is None or not names:
            return
        stamp = f"{started:%Y-%m-%d %H:%M:%S}"
        prev = self.conn.execute("SELECT * FROM matches WHERE match_id != ? AND ended_at >= ? AND ended_at <= ? "
                                 "ORDER BY ended_at DESC, match_id DESC LIMIT 1",
                                 (match_id, f"{started - RECONNECT_WINDOW:%Y-%m-%d %H:%M:%S}", stamp)).fetchone()
        if prev is None or prev["edited"]:
            return
        hud = {r["field"]: r["value"] for r in storage.readings_of(self.conn, prev["match_id"]) if r["source"] == SOURCE_HUD}
        if hud.get("end_screen") != "stop" or "rp_at_death" in hud:
            return  # 不是"游戏关了时还活着"
        row = storage.get_match(self.conn, match_id)
        if row is None:
            return
        for key in ("mode", "map"):
            if prev[key] and row[key] and prev[key] != row[key]:
                return
        prev_acct = prev["account_id"] if "account_id" in prev.keys() else None
        row_acct = row["account_id"] if "account_id" in row.keys() else None
        if prev_acct is not None and row_acct is not None and prev_acct != row_acct:
            return
        if prev["player_name"] and row["player_name"] and not storage.same_name(prev["player_name"], row["player_name"]):
            return
        if self.conn.execute("SELECT 1 FROM lobby_readings WHERE read_at > ? AND read_at < ?",
                             (prev["ended_at"], stamp)).fetchone():
            return  # 中间回过大厅：是新的一局（和同一批朋友连着打）
        before = [m["name"] for m in storage.teammates_of(self.conn, prev["match_id"]) if m["name"]]
        if not before or not all(any(storage.truncated_of(b, n) or storage.name_similarity(b, n) >= MATE_SIMILAR
                                     for n in names) for b in before):
            return
        old = storage.weapon_holds_of(self.conn, prev["match_id"])
        if old:  # 前半局的武器排在前面，这一局的往后挪（两段各自从第一次拿到武器算起）
            gap = max(0.0, (started - datetime.strptime(prev["ended_at"], "%Y-%m-%d %H:%M:%S")).total_seconds())
            shift = max(w["end_s"] for w in old) + gap
            now = storage.weapon_holds_of(self.conn, match_id)
            storage.save_weapon_holds(self.conn, match_id, [(w["weapon"], w["start_s"], w["end_s"]) for w in old]
                                      + [(w["weapon"], w["start_s"] + shift, w["end_s"] + shift) for w in now])
        backfill = {key: prev[key] for key in ("legend", "mode", "map") if row[key] is None and prev[key]}
        if backfill:
            update_unedited(self.conn, match_id, backfill)
        storage.delete_match(self.conn, prev["match_id"])
        for ids in (self.saved, self.unnamed, self.unattributed):
            if prev["match_id"] in ids:
                ids.remove(prev["match_id"])
        self.log(f"           编号 {prev['match_id']} 是这一局掉线（游戏关了）以前的半局：{prev['ended_at'][11:]} 游戏关了时还活着，"
                 f"重连回来队友还是 {'、'.join(before)}。合进编号 {match_id}（武器时长并进来），删掉编号 {prev['match_id']}")

    def _xp_alone(self):
        """本轮没看到开局横幅或本人传奇，也没有其他结算证据。残留的模式、地图不算开局。"""
        return not self.saw_start and "legend" not in self.info and all(
            x is None for x in (self.match_id, self.hud, self.hud_end, self.elim, self.champion))

    def _last_match(self, when, *, unknown_name_ok=False):
        """数据库里最近的一局 同账号优先 超出重开时间窗不算

        还不知道玩家名且未锁定账号时默认只认未归属且名字为空的局 避免跨号误并
        unknown_name_ok=True 时允许匹配已知账号或名字的上一局 供 _xp_of_last_match 配合更硬读数核对使用"""
        stamp = f"{when:{STAMP}}"
        unique_owners, sole = _owner_map(self.conn)
        eff_acct = self.account_id or (unique_owners.get(storage.name_match_key(self.player_name))
                                       if self.player_name else None)
        for m in self.conn.execute("SELECT * FROM matches WHERE ended_at <= ? ORDER BY ended_at DESC, match_id DESC "
                                   "LIMIT 10", (stamp,)):
            m_acct = m["account_id"] if "account_id" in m.keys() else None
            if eff_acct is not None and m_acct is not None:
                same = m_acct == eff_acct
            elif eff_acct is not None and m_acct is None:
                same = (sole == eff_acct) if m["player_name"] is None else (
                    unique_owners.get(storage.name_match_key(m["player_name"])) == eff_acct
                )
            elif eff_acct is None and m_acct is not None and self.player_name is not None:
                same = False
            elif self.player_name is None:
                same = (m["player_name"] is None and m_acct is None) or unknown_name_ok
            else:
                same = m["player_name"] is None or storage.same_name(m["player_name"], self.player_name)
            if same:
                return m if when - datetime.strptime(m["ended_at"], STAMP) <= XP_REOPEN_WINDOW else None
        return None

    def _xp_of_last_match(self, reading, problems, when):
        """这一轮只有经验值页，多半是在大厅里打开了上一局的（2026-12-02 反馈版 #37：关了游戏再开，新的记录程序不记得上一次
        用过的经验值页，同一局记成了两条）。对上数据库里最近的一局（排位或模式没读出）：
        - 已有经验值页且已读战绩相同 → 仅完整总分与本局 RP 能串起来时另记，否则按回看处理
        - 它没有经验值页，这张读全了、名次一样、计分击杀和助攻不比它多 → 补进它（RP、段位），不另记一局
        返回 True = 处理了；False = 照旧单独记一局。"""
        relaxed = False
        if self.player_name is None and self.account_id is None:
            # 此处有意为之 未知账号重开大厅经验值页只对最新一局 已有归属或名字时按放宽路径强核对
            last = self._last_match(when, unknown_name_ok=True)
            last_acct = (last["account_id"] if "account_id" in last.keys() else None) if last is not None else None
            relaxed = last is not None and (last["player_name"] is not None or last_acct is not None)
        else:
            last = self._last_match(when)
        if last is None or last["mode"] not in (None, modes.RANKED):
            return False
        xp_rows = [r for r in storage.readings_of(self.conn, last["match_id"]) if r["source"] == SOURCE_XP]
        old = {r["field"]: r["value"] for r in xp_rows}
        if old:
            if reading["rp_delta"] is None and (relaxed or any(
                    reading[k] is None for k in ("placement", "kills", "assists"))):
                return False
            if relaxed:
                if reading["placement"] is None or not all(
                        old.get(k) == reading[k] for k in ("rp_delta", "placement", "kills", "assists")):
                    return False
            else:
                read = {k: reading[k] for k in ("rp_delta", "placement", "kills", "assists")
                        if reading[k] is not None}
                if not all(old.get(k) == v for k, v in read.items()):
                    return False
            read_at = max(r["read_at"] or "" for r in xp_rows)
            if not relaxed and not problems and _xp_score_advanced(last, old, read_at, reading, when):
                self.log(f"[{when:%H:%M:%S}] 经验值页与编号 {last['match_id']} 的战绩相同，"
                         f"段位总分变化与本局 RP {signed(reading['rp_delta'])} 一致，另记一局")
                return False
            self.last_xp = reading
            self.log(f"[{when:%H:%M:%S}] 回到了上一局（编号 {last['match_id']}）的经验值页"
                     "（已读战绩相同，段位总分不足以确认新局），不重复记")
            return True
        if problems or reading["placement"] is None or last["placement"] != reading["placement"]:
            return False
        if relaxed:
            if not all(reading[k] is not None and last[k] is not None and reading[k] == last[k]
                       for k in ("kills", "assists")):
                return False
        elif any(reading[k] is not None and last[k] is not None and reading[k] > last[k]
                 for k in ("kills", "assists")):
            return False
        self._attach_xp(last, reading, when)
        return True

    def _attach_xp(self, last, reading, when):
        """把在大厅里打开的上一局经验值页补进那一局（见 _xp_of_last_match）。玩家在战绩页改过的项不动。"""
        match_id = last["match_id"]
        storage.save_readings(self.conn, match_id, SOURCE_XP, {k: reading[k] for k in XP_FIELDS}, f"{when:{STAMP}}")
        self.last_xp = reading
        note = None
        if last["rank_tier"] is None:
            fields, note, checked = self._rank_fields(reading, match_id, when)
            storage.update_match(self.conn, match_id, fields)
            if checked:
                self._mark_checked(match_id, fields, when)
        edited = {f for f in (last["edited"] or "").split(",") if f}
        rank = f"、段位 {rank_text(reading)}" if last["rank_tier"] is None else ""
        self.log(f"[{when:%H:%M:%S}] 在大厅里打开了上一局（编号 {match_id}，第 {last['placement']} 名）的经验值页："
                 f"补上 RP {signed(reading['rp_delta'])}{rank}，不另记一局")
        if note:
            self.log(note)
        if not edited:
            self._settle(match_id)
        elif "rp_delta" in edited:
            if last["rp_delta"] != reading["rp_delta"]:
                self.log(f"           RP 玩家在战绩页改成了 {signed(last['rp_delta'])}，不动（编号 {match_id}）")
        else:  # 玩家已确认过的局只补 RP
            update_unedited(self.conn, match_id, {"rp_delta": reading["rp_delta"], "rp_source": SOURCE_XP})

    def _rank_fields(self, reading, match_id, when):
        """要写进这一局的段位（G1，2026-12-02 用户同意）：经验值页读到的；和前一个可信的总分（rank_anchor）加这局 RP
        对得上的，记一行"段位核对"；段数读错的（同一个段位、差一段、段内进度一样，ranks.misread_division）改过来，也记；
        对不上又不是读错段数的，照读到的记，不记"段位核对"。改了、对不上的都在日志里写出"下一段位"那一行读成了什么（G0）。
        返回 (段位那三项, 要写的日志或 None, 核对过了没有)；核对过的由调用的地方写进这一局以后记（_mark_checked）。"""
        fields = {k: reading.get(k) for k in RANK_FIELDS}
        got = ranks.score(*fields.values())
        rp = reading.get("rp_delta")
        row = storage.get_match(self.conn, match_id) if match_id is not None else None
        if got is None or rp is None or row is None or not row["ended_at"] or not ranks.has_divisions(fields["rank_tier"]):
            return fields, None, False  # 大师、猎杀者不分段（分数写法也没核实），不核对
        row_acct = row["account_id"] if "account_id" in row.keys() else None
        anchor = rank_anchor(self.conn, row["ended_at"], match_id, row["player_name"] or self.player_name,
                             account_id=row_acct if row_acct is not None else self.account_id)
        if anchor is None:
            return fields, None, False
        expected = anchor[0] + rp
        raw = (reading.get("raw") or {}).get("next_rank")
        seen = f"（下一段位读成'{raw}'）" if raw else ""
        shown = f"{ranks.rank_name(fields['rank_tier'], fields['rank_division'])} {fields['rank_progress']}"
        fixed = None if expected == got else ranks.misread_division(*fields.values(), expected)
        note = None
        if expected != got and fixed is None:
            return fields, (f"           经验值页的段位 {shown}{seen}和前一个参照点的总分 {anchor[0]} 加这局 RP {rp:+d}"
                            f"（{expected}）对不上，照读到的记（编号 {match_id}）"), False
        if fixed:
            fields["rank_division"] = fixed
            note = (f"           经验值页的段位读成了 {shown}{seen}，按前一个参照点的总分 {anchor[0]} 加这局 RP {rp:+d} 是 "
                    f"{ranks.rank_name(fields['rank_tier'], fixed)} {fields['rank_progress']}：段数读错了（同一个段位、差一段、"
                    f"段内进度一样），改过来（编号 {match_id}）")
        return fields, note, True

    def _mark_checked(self, match_id, fields, when):
        """记一行"段位核对"：这一局的段位核对过了（下一局可以拿它当参照点，见 rank_anchor）。"""
        storage.save_readings(self.conn, match_id, SOURCE_RANK_CHECK, {"rank_division": fields["rank_division"]},
                              f"{when:{STAMP}}")

    def _wait_for_name(self, match_id):
        """刚存下一局 还不知道玩家名或平台账号时记下编号 认出后补上"""
        self.saved.append(match_id)
        if self.player_name is None:
            self.unnamed.append(match_id)
        if self.account_id is None:
            self.unattributed.append(match_id)
        if self.on_match_saved is not None:
            self.on_match_saved(match_id)

    def _use_xp(self):
        if self.xp_done or self.xp is None or self.xp[1] or self.match_id is None:
            return  # 还没有核对通过的经验值页，或者还没有总结页
        reading, _, path, when = self.xp
        conflicts = xp_conflicts(reading, when, *self.summary)
        if conflicts:
            note = "经验值页和这段时间的总结页对不上（" + "；".join(conflicts) + "），可能是另一局，请核对"
            self.xp_match_id = self._insert_xp_only(reading, True, [note], path, when, with_others=False)
        else:
            self._apply(reading)
            self.xp_match_id = self.match_id
        self.xp_done = True

    def _upgrade_xp_rank(self, reading, problems, when):
        """已有经验值页只补段位：保留 RP、名次、用户修改及原先匹配的那一局。"""
        if self.xp is None or self.xp_match_id is None or not _rank_retry(self.xp[0], reading, problems):
            return False
        previous, notes, path, old_when = self.xp
        row = storage.get_match(self.conn, self.xp_match_id)
        edited = set((row["edited"] or "").split(",")) if row else set()
        if (row is None or row["mode"] == modes.CUSTOM or edited.intersection(RANK_FIELDS)
                or any(row[k] != previous.get(k) for k in RANK_FIELDS)):
            return False
        values = {k: reading[k] for k in RANK_FIELDS}  # 读到的（readings 表、self.xp 照这个记）
        fields, note, checked = self._rank_fields(reading, self.xp_match_id, when)  # 写进这一局的：段数读错的改过来（G1）
        cur = self.conn.execute("UPDATE matches SET rank_tier=?, rank_division=?, rank_progress=? "
                                "WHERE match_id=? AND rank_tier IS ? AND rank_division IS ? AND rank_progress IS ? "
                                "AND COALESCE(edited, '')=?",
                                [*(fields[k] for k in RANK_FIELDS), self.xp_match_id,
                                 *(previous.get(k) for k in RANK_FIELDS), row["edited"] or ""])
        if not cur.rowcount:
            self.conn.rollback()
            return False
        try:
            # save_readings 一次提交段位和来源读数，异常时一起回滚。
            storage.save_readings(self.conn, self.xp_match_id, SOURCE_XP, values, f"{when:%Y-%m-%d %H:%M:%S}")
            if checked:
                self._mark_checked(self.xp_match_id, fields, when)
        except Exception:
            self.conn.rollback()
            raise
        merged = {**previous, **values, "raw": reading.get("raw")}
        self.xp = (merged, notes, path, old_when)
        self.last_xp = merged
        self.log(f"           经验值页：补上段位 {rank_text(merged)}（编号 {self.xp_match_id}）")
        if note:
            self.log(note)
        return True

    def _apply(self, reading):
        """把核对通过的经验值页补进这一局：段位、段内进度；RP、名次交给 settle 按优先级定。"""
        if not self._match_exists(self.match_id):
            # 此处有意为之 删局后清空整轮状态避免补写孤儿 readings 或在 finish 复活
            self.reset()
            return
        fields, note, checked = self._rank_fields(reading, self.match_id, self.xp[3])  # 段数读错的改过来（G1）
        storage.update_match(self.conn, self.match_id, fields)
        if checked:
            self._mark_checked(self.match_id, fields, self.xp[3])
        self.log(f"           经验值页：RP {signed(reading['rp_delta'])}，第 {reading['placement']} 名，"
                 f"段位 {rank_text(reading)} → 已补进编号 {self.match_id}")
        if note:
            self.log(note)
        self._save_xp(self.match_id)
        self._settle(self.match_id)

    def _save_xp(self, match_id):
        reading, _, _, when = self.xp
        self.last_xp = reading
        storage.save_readings(self.conn, match_id, SOURCE_XP, {k: reading[k] for k in XP_FIELDS},
                              f"{when:%Y-%m-%d %H:%M:%S}")

    def _save_elim(self, match_id):
        placement, score, when = self.elim
        storage.save_readings(self.conn, match_id, SOURCE_ELIM, {"placement": placement},
                              f"{when:%Y-%m-%d %H:%M:%S}", {"placement": score})

    def _save_champion(self, match_id):
        storage.save_readings(self.conn, match_id, SOURCE_CHAMPION, {"placement": 1},
                              f"{self.champion:%Y-%m-%d %H:%M:%S}")

    def _save_hud(self, match_id):
        """对局中最后的读数记进 readings 表，拿过的武器记进 weapon_holds 表。自己先成盒的局（队友后被淘汰），RP 和剩余小队数不是最终的：
        RP 另记成 rp_at_death（只留着以后核对，不采用），剩余小队数不记。end_screen：这一局怎么结束的（settle 写说明用）。"""
        h = self.hud
        values = {k: h["values"].get(k) for k in HUD_FIELDS}
        rp = None if self._custom_match() else h["values"].get("rp_delta")
        if h["own_dead"]:
            values["rp_at_death"] = rp
        elif h["end"] == "champion":  # 冠军的名次分比赛结束后才加：右上角最后的 RP 不是最终的，只留着核对
            values["rp_before_win"] = rp
            values["placement"] = 1
        else:
            values["rp_delta"] = rp
            values["placement"] = 1 if h["end"] == "champion" else h["values"].get("squads_left")
        values["end_screen"] = h["end"]
        storage.save_readings(self.conn, match_id, SOURCE_HUD, values, f"{h['ended']:%Y-%m-%d %H:%M:%S}")
        if h.get("weapons"):
            storage.save_weapon_holds(self.conn, match_id, h["weapons"])  # 数据页"最常用武器"

    def _merge_mates(self, match_id):
        """对局中认出的队友（名字、传奇）和总结页上的队友（名字、ID、数据）按名字对上。
        名字以对局中的为准（2026-10-18 用户决定），总结页的补空；一个是另一个的开头（有一边被截短了，2026-11-04）时
        算同一个人、记长的那个。对不上的只在日志里记一笔。没有总结页的局，记成 hud1、hud2。"""
        hud_mates = [m for m in (self.hud["mates"] if self.hud else []) if m["name"] or m["legend"]]
        if not hud_mates:
            return
        rows = storage.teammates_of(self.conn, match_id)
        if not rows:
            storage.save_teammates(self.conn, match_id, [{**m, "slot": m["slot"]} for m in hud_mates])
            return
        free = list(range(len(hud_mates)))
        pairs = []
        for row in rows:
            scores = [(1.0 if storage.truncated_of(hud_mates[i]["name"], row["name"])
                       else storage.name_similarity(hud_mates[i]["name"], row["name"]), i) for i in free
                      if hud_mates[i]["name"] and row["name"]]
            best = max(scores, default=None)
            if best and best[0] >= MATE_SIMILAR:
                pairs.append((row, hud_mates[best[1]]))
                free.remove(best[1])
        left = [row for row in rows if row not in [p[0] for p in pairs]]
        if len(left) == 1 and len(free) == 1 and not (left[0]["name"] and hud_mates[free[0]]["name"]):
            pairs.append((left[0], hud_mates[free[0]]))  # 只剩一个对一个，而且有一边名字没读到：就是同一个人
            free = []
        for row, mate in pairs:
            fields = {"legend": mate["legend"]}
            if mate["name"]:
                fields["name"] = mate["name"]
                if row["name"] and storage.name_key(mate["name"]) != storage.name_key(row["name"]):
                    full = storage.truncated_of(mate["name"], row["name"])
                    if full:
                        fields["name"] = full
                    which = "对局中的" if fields["name"] == mate["name"] else "总结页的"
                    self.log(f"           队友名字：对局中读到 {mate['name']}，总结页读到 {row['name']}，记{which}"
                             + ("（另一边被截短了）" if full else ""))
            storage.update_teammate(self.conn, match_id, row["slot"], {k: v for k, v in fields.items() if v})
        for i in free:
            self.log(f"           对局中的队友 {hud_mates[i]['name'] or '（名字没读到）'}"
                     f"（{hud_mates[i]['legend'] or '传奇认不出'}）在总结页上没对上，不记")

    def _base_fields(self, when):
        return {
            "ended_at": f"{when:%Y-%m-%d %H:%M:%S}",
            "mode": self.info.get("mode"),
            "map": self.info.get("map"),
            "legend": self._legend(),
            "player_name": self.player_name,
            "account_id": self.account_id,
        }

    def _legend(self):
        """这一局自己的传奇：对局中认出的；对局中的数据交上来时一起带着，免得下一局开局时被清掉
        （2026-10-18 实战：成盒后直接进下一局的那局，传奇认出来了却没记上）。"""
        return self.info.get("legend") or (self.hud or {}).get("legend")

    def _save_others(self, match_id):
        """没有总结页的局：把淘汰画面、冠军横幅、对局中的读数和队友都记进这一局。"""
        if self.elim is not None:
            self._save_elim(match_id)
        if self.champion is not None:
            self._save_champion(match_id)
        if self.hud is not None:
            self._save_hud(match_id)
            self._merge_mates(match_id)

    def _insert_elim_only(self):
        """单独记一局：只看到了淘汰画面（或冠军横幅），没进总结页和经验值页，也没有对局中的数据。"""
        when = self.elim[2] if self.elim else self.champion
        match_id = storage.insert_match(self.conn, self._base_fields(when))
        self._save_others(match_id)
        self._settle(match_id)
        self._wait_for_name(match_id)
        self.inserted += 1
        row = storage.get_match(self.conn, match_id)
        self.log(f"[{when:%H:%M:%S}] 记下一局（编号 {match_id}，只看到{'淘汰画面' if self.elim else '冠军横幅'}）："
                 f"第 {row['placement']} 名")
        return match_id

    def _insert_hud_only(self):
        """单独记一局：没有总结页和经验值页，数据来自对局中右上角（加上淘汰画面、冠军横幅）。"""
        h = self.hud
        fields = self._base_fields(h["ended"])
        if fields["mode"] == modes.CUSTOM and any(h["values"].get(k) is None for k in ("kills", "assists", "damage")):
            fields.update(needs_review=1, review_note="自定义对局右上角数据没读全，请核对")
        match_id = storage.insert_match(self.conn, fields)
        self._save_others(match_id)
        self._settle(match_id)
        self._wait_for_name(match_id)
        self.inserted += 1
        row = storage.get_match(self.conn, match_id)
        self.log(f"[{h['ended']:%H:%M:%S}] 记下一局（编号 {match_id}，没有总结页和经验值页，用对局中的数据）："
                 f"第 {_num(row['placement'])} 名，击杀/助攻 {_num(row['kills'])}/{_num(row['assists'])}，"
                 f"老板分 {_num(row['participation'])}，伤害 {_num(row['damage'])}，RP {signed(row['rp_delta'])}")
        if row["needs_review"]:
            self.log(f"           ⚠ {row['review_note']}")
        return match_id

    def _insert_xp_only(self, reading, verified, notes, path, when, with_others):
        """单独记一局（这一局没有总结页）。verified = 经验值页读数核对通过（段位才可信）；
        with_others = 这一局淘汰画面、对局中的读数也算这一局的（经验值页和总结页对不上、另记一局时不算）。"""
        match = {**self._base_fields(when), "review_note": "；".join(notes) or None,
                 "needs_review": int(bool(notes)), "evidence_path": data_relative(path) if path else None}
        if verified:
            match.update({k: reading[k] for k in ("rank_tier", "rank_division", "rank_progress")})
        match_id = storage.insert_match(self.conn, match)
        self.last_xp = reading
        storage.save_readings(self.conn, match_id, SOURCE_XP, {k: reading[k] for k in XP_FIELDS},
                              f"{when:%Y-%m-%d %H:%M:%S}")
        note = None
        if verified:  # 段数读错的改过来（G1）
            fields, note, checked = self._rank_fields(reading, match_id, when)
            if any(fields[k] != reading[k] for k in RANK_FIELDS):
                storage.update_match(self.conn, match_id, fields)
            if checked:
                self._mark_checked(match_id, fields, when)
        if with_others:
            self._save_others(match_id)
        self._settle(match_id)
        self._wait_for_name(match_id)
        self.inserted += 1
        row = storage.get_match(self.conn, match_id)
        self.log(f"[{when:%H:%M:%S}] 记下一局（编号 {match_id}，只有经验值页）：第 {row['placement'] or '-'} 名，"
                 f"RP {signed(row['rp_delta'])}，段位 {rank_text(reading) if verified else '-'}")
        if note:
            self.log(note)
        for n in notes:
            self.log(f"           ⚠ {n}")
        return match_id
