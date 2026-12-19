"""云同步（2026-10-24 用户决定，方案见 docs/小程序.md）：绑定微信小程序以后，把战绩传到微信云开发，手机上随时能看。
没绑定时一个请求都不发，和以前完全一样。

- 身份：云开发的匿名登录。第一次绑定时随机生成一个设备编号（存在设置里），同一个编号永远是同一个匿名用户，
  云端按它认电脑（云函数 evo_pc，在派圈助手仓库）。Evo 里不放任何密钥
- 绑定：账户页点"绑定微信"→ 云端给一个绑定码（5 分钟内有效）→ Evo 画成二维码（qr.py）→ 小程序里"扫码绑定"。
  账户页每 2 秒问一次绑定好了没有（check_bind）；绑好后问一次绑定前记录的局要不要也传（choose_old，用户决定要问）
- 上传：托盘程序启动 1 分钟（开机自启 3 分钟）后一次，之后每 2 分钟看一次（start）；只传没传过、或传过以后又变了的
  （大厅校准、在战绩页修正、合并账号），电脑上删掉的局云端也删。传过的摘要记在 data/cloud_sent.json。
  记录子进程不联网，不影响游戏；一局只有几 KB
- 传什么：自己的每局战绩（含队友的名字、ID、传奇、数据）、大厅读数、账号（哪几个名字是同一个人）、段位分数线。
  2026-11-15 起每局还带自己每把武器拿在手上几秒（weapons，和匿名统计、数据页"最常用武器"一样只算第一次拿到武器
  1 分钟以后的；小程序首页「最常用武器」用）。没记下武器的局（0.4.0 以前）不带这一项，传过的这些局摘要不变、不重传。
  不传截图、各来源的原始读数（readings）、日志、设置
- 解绑：账户页或小程序里都能解绑，解绑就删掉这台电脑传到云端的数据（2026-11-11 用户决定；原来每次问删不删，
  "只解绑、云端留着"的数据手机上看不到、也删不掉，玩家以为全没了）。在手机上解绑后，下次上传时云端回
  not_bound，Evo 这边也改成没绑定

用到的设置（app_settings）：
- cloud_device：设备编号（匿名登录用，等于这台电脑的钥匙）
- cloud_bound：True 绑定了；cloud_bound_at：绑定的时间
- cloud_from：绑定时最新的局号、大厅读数编号（{"match", "reading"}），之前的算"绑定前记录的"
- cloud_old：绑定前记录的要不要传（True / False；None = 还没回答，先只传绑定以后的）
- cloud_last：上次上传的时间和结果（账户页显示）

测试时把 CLOUD_URL 换成本机的测试地址（或者设环境变量 EVO_CLOUD_URL）：tests/test_cloud_sync.py。
用法：python code/cloud_sync.py   → 打印绑定状态和一局要传的内容（不联网）
"""

import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import account_store
import app_settings
import game_accounts
import net_route
import ranks
import storage
import telemetry
from paths import DB_PATH
from post_match import COUNTED_KILLS_NOTES, NO_SUMMARY_NOTES, in_stats

# 微信云开发的环境：2026-10-27 起是合作者的小程序「派圈助手」的环境（同那个仓库 miniprogram/app.js 的 CLOUD_ENV）；
# 之前我们自己的 EVO Tracker 用的是 evo-tracker-d9gxbsamvb3e3b063（已搁置）
ENV_ID = "cloud1-d8ggx095757c58e20"
CLOUD_URL = os.environ.get("EVO_CLOUD_URL", f"https://{ENV_ID}.api.tcloudbasegateway.com").rstrip("/")
FUNCTION = "evo_pc"  # 电脑这边调的云函数（派圈助手仓库 cloudfunctions/evo_pc）
# 二维码里写的网址：小程序"扫码绑定"读出 c=…；以后在微信后台配置了"扫普通链接二维码打开小程序"，
# 用微信自带的扫一扫也能直接打开绑定页
BIND_URL = "https://evotracker.cn/bind?c={code}"
DEVICE_KEY, BOUND_KEY, BOUND_AT_KEY = "cloud_device", "cloud_bound", "cloud_bound_at"
FROM_KEY, OLD_KEY, LAST_KEY = "cloud_from", "cloud_old", "cloud_last"
SENT_PATH = DB_PATH.parent / "cloud_sent.json"  # 传过的：{"m": {局号: 摘要}, "l": {大厅读数编号: 摘要}, "a": 账号的摘要}
BATCH_MATCHES = 20  # 一次请求最多带几局（云函数默认 3 秒超时，也只收这么多）
BATCH_LOBBY = 100
BATCH_DELETED = 100
TIMEOUT = 15  # 秒
MAX_REPLY = 256 * 1024
FIRST_DELAY, FIRST_DELAY_BACKGROUND = 60, 180  # 托盘程序启动后等一会儿再传（开机自启时等网络连上）
EVERY = 120  # 之后每 2 分钟看一次（没有要传的不联网）
HELLO_EVERY = 1800  # 没有要传的时候，每 30 分钟问一次云端还绑没绑定（在手机上解绑了，这边要知道）
MATE_FIELDS = ("slot", "name", "player_id", "legend", "kills", "assists", "knockdowns", "damage", "survival_time",
               "revives", "respawns")
MATCH_FIELDS = ("match_id", "started_at", "ended_at", "player_name", "mode", "map", "legend", "placement",
                "squad_kills", "kills", "assists", "knockdowns", "participation", "damage", "survival_time", "revives",
                "respawns", "rp_delta", "rp_source", "rank_tier", "rank_division", "rank_progress", "app_version")
_lock = threading.Lock()  # 托盘的定时上传和账户页的按钮可能同时来，一次只让一个传
_token_lock = threading.Lock()  # 保护匿名令牌缓存防并发串用
_stamp_lock = threading.Lock()  # 保护空闲指纹缓存 仅做纯内存字典读写
_token = {"value": None, "expires": 0.0, "device": None}  # 匿名登录拿到的令牌（2 小时有效），本进程里记着
_hello = {"at": 0.0, "device": None}  # 上次问云端绑没绑定的时间和设备编号 本进程里记着
_idle_stamps = {}  # 规范化库路径到上次确认无待传数据时的指纹


class CloudError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code  # 云函数回的错误代号（如 not_bound），连不上时为 None


def tz_minutes():
    """这台电脑的时区（比 UTC 快几分钟）：云端算"今天"用。"""
    offset = datetime.now().astimezone().utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else None


# ---------- 状态 ----------

def _resolve_db(db_path=None):
    """未指定库时按当前登录账户解析 指定时沿用指定路径"""
    return account_store.active_db(db_path)


def _key(base, db_path):
    """设置项按库分键 主库沿用旧键名 其余附加库文件名"""
    path = Path(db_path)
    if account_store.same_file(path, DB_PATH):
        return base
    return f"{base}@{path.stem}"


def _sent_path(db_path):
    """已发送记录按库分文件 主库沿用 cloud_sent.json 其余附加库文件名"""
    path = Path(db_path)
    if account_store.same_file(path, DB_PATH):
        return SENT_PATH
    return SENT_PATH.with_name(f"cloud_sent_{path.stem}.json")


def bound(db_path=None):
    return app_settings.get(_key(BOUND_KEY, _resolve_db(db_path))) is True


def device_id(db_path=None):
    """设备编号按库独立生成 主库沿用 cloud_device 隔离库各自生成避免串绑"""
    key = _key(DEVICE_KEY, _resolve_db(db_path))
    value = app_settings.get(key)
    if not isinstance(value, str) or len(value) < 20:
        value = secrets.token_urlsafe(24)
        app_settings.set_value(key, value)
    return value


def old_count(db_path=None):
    """绑定前记录的局数（绑定时问要不要也传）。"""
    db_path = _resolve_db(db_path)
    start = app_settings.get(_key(FROM_KEY, db_path)) or {}
    conn = storage.connect(db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM matches WHERE match_id <= ?", (start.get("match") or 0,)).fetchone()[0]
    finally:
        conn.close()


def status(db_path=None):
    """账户页显示的：绑定了没有、什么时候绑定的、绑定前的局要不要传（还没回答时有几局）、上次上传。"""
    db_path = _resolve_db(db_path)
    on = bound(db_path)
    old = app_settings.get(_key(OLD_KEY, db_path))
    return {"bound": on, "bound_at": app_settings.get(_key(BOUND_AT_KEY, db_path)) if on else None,
            "old": old if isinstance(old, bool) else None,
            "old_count": old_count(db_path) if on and not isinstance(old, bool) else 0,
            "last": app_settings.get(_key(LAST_KEY, db_path)) if on else None}


def _load_sent(db_path):
    try:
        data = json.loads(_sent_path(db_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {"m": data.get("m") if isinstance(data.get("m"), dict) else {},
            "l": data.get("l") if isinstance(data.get("l"), dict) else {}, "a": data.get("a")}


def _save_sent(sent, db_path):
    path = _sent_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(sent, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _stamp_key(db_path):
    """规范化库路径作为空闲指纹缓存键 支持多账号独立库隔离"""
    try:
        resolved = str(Path(db_path).resolve())
    except OSError:
        resolved = str(db_path)
    return os.path.normcase(resolved)


def _clear_idle_stamp(db_path):
    """失效指定库的空闲同步指纹 锁内仅做纯内存字典移除"""
    key = _stamp_key(db_path)
    with _stamp_lock:
        _idle_stamps.pop(key, None)


def _sent_file_stamp(db_path):
    """零解析读取已发送记录文件元数据 文件缺失或异常返回 None 触发回退扫描"""
    try:
        st = os.stat(_sent_path(db_path))
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def _idle_fingerprint(db_path, device, db_stamp=None):
    """不打开 SQLite 连接组合库文件与已传记录和同步配置指纹 任一缺失返回 None fail-closed"""
    if db_stamp is None:
        db_stamp = game_accounts.path_change_stamp(db_path)
    sent_stamp = _sent_file_stamp(db_path)
    if db_stamp is None or sent_stamp is None:
        return None
    raw_from = app_settings.get(_key(FROM_KEY, db_path))
    start = raw_from if isinstance(raw_from, dict) else {}
    from_tuple = (start.get("match") or 0, start.get("reading") or 0)
    old = app_settings.get(_key(OLD_KEY, db_path)) is True
    return db_stamp, sent_stamp, device, from_tuple, old


def _set_unbound(db_path):
    app_settings.set_value(_key(BOUND_KEY, db_path), False)
    app_settings.set_value(_key(OLD_KEY, db_path), None)
    _sent_path(db_path).unlink(missing_ok=True)
    _clear_idle_stamp(db_path)


# ---------- 要传的内容 ----------

def _safe(fn, *args):
    try:
        return fn(*args)
    except (KeyError, ValueError, TypeError):  # 段位名不认识（如别的语言的旧数据）：这一项留空
        return None


def match_payload(conn, row, mates=None, holds=None):
    """一局要传的内容。没读出来的项是空的（None），不当作 0。"""
    match_id = row["match_id"]
    note = row["review_note"] or ""
    tier, division = row["rank_tier"], row["rank_division"]
    mate_rows = storage.teammates_of(conn, match_id) if mates is None else mates
    out = {k: row[k] for k in MATCH_FIELDS}
    out.update(
        player_key=storage.name_key(row["player_name"]) if row["player_name"] else None,
        rank_name=_safe(ranks.rank_name, tier, division) if tier else None,
        rank_score=_safe(ranks.score, tier, division, row["rank_progress"]) if tier else None,
        needs_review=bool(row["needs_review"]),
        review_note=note or None,
        no_summary=any(n in note for n in NO_SUMMARY_NOTES),  # 没有总结页：队友只能靠对局中认
        kills_counted=any(n in note for n in COUNTED_KILLS_NOTES),  # 击杀是"计分次数"：不算进场均击杀
        edited=sorted({f for f in (row["edited"] or "").split(",") if f}),
        mates=[{k: m[k] for k in MATE_FIELDS} for m in mate_rows[:2]],
    )
    weapons = telemetry.weapon_payload(conn, match_id, holds=holds)  # {武器编号: 秒数}；这一局没记下武器是 None
    if weapons is not None:
        out["weapons"] = weapons
    return out


def lobby_payload(row):
    tier, division = row["rank_tier"], row["rank_division"]
    return {"reading_id": row["reading_id"], "read_at": row["read_at"], "player_name": row["player_name"],
            "player_key": storage.name_key(row["player_name"]) if row["player_name"] else None,
            "rank_tier": tier, "rank_division": division, "rank_progress": row["rank_progress"],
            "rank_name": _safe(ranks.rank_name, tier, division) if tier else None, "score": row["score"]}


def accounts_payload(conn):
    """账号：哪几个名字是同一个人（只读对照表，不改数据库），显示的名字是这个账号最近一局用的。
    连同段位分数线（小程序画 RP 走势图用）。"""
    groups = {}
    for r in conn.execute("SELECT name_key, account_id FROM player_names"):
        groups.setdefault(r["account_id"], set()).add(r["name_key"])
    latest, known = {}, set().union(*groups.values()) if groups else set()
    next_id = max(groups, default=0) + 1
    for r in conn.execute("SELECT player_name, MIN(ended_at) AS first, MAX(ended_at) AS last FROM matches "
                          "WHERE player_name IS NOT NULL GROUP BY player_name ORDER BY first"):
        key = storage.name_key(r["player_name"])
        latest[key] = max(latest.get(key, ("", "")), (r["last"] or "", r["player_name"]))
        if key and key not in known:  # 还没登记进对照表的新名字（打开 Evo 窗口时才登记）：和 storage.sync_names 一样先单独算一个账号
            known.add(key)
            groups[next_id] = {key}
            next_id += 1
    accounts = []
    for account_id, keys in sorted(groups.items()):
        seen = sorted((latest[k] for k in keys if k in latest), reverse=True)
        accounts.append({"id": account_id, "name": seen[0][1] if seen else sorted(keys)[0], "keys": sorted(keys)})
    bounds = _safe(ranks.boundaries) or []
    return {"accounts": accounts, "bounds": [[s, name] for s, name in bounds]}


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def pending(conn, sent, db_path=None):
    """要传的：(局 [(编号, 摘要, 内容)], 大厅 [(编号, 摘要, 内容)], 删掉的局号, 账号 (摘要, 内容) 或 None)。
    绑定前记录的，用户说要传才传（还没回答时先不传）。"""
    db_path = _resolve_db(db_path)
    start = app_settings.get(_key(FROM_KEY, db_path)) or {}
    old = app_settings.get(_key(OLD_KEY, db_path)) is True
    first_match, first_reading = (0, 0) if old else (start.get("match") or 0, start.get("reading") or 0)
    rows = conn.execute("SELECT * FROM matches WHERE match_id > ? ORDER BY match_id", (first_match,)).fetchall()
    # 开局就退出 什么数据都没有的局不传 以前传过的下面当作删掉了
    stats_rows = [row for row in rows if in_stats(row)]
    if stats_rows:
        min_id, max_id = stats_rows[0]["match_id"], stats_rows[-1]["match_id"]
        mates_map = storage.teammates_by_match(conn, min_id, max_id)
        holds_map = storage.weapon_holds_by_match(conn, min_id, max_id)
    else:
        mates_map, holds_map = {}, {}
    matches = []
    for row in stats_rows:
        mid = row["match_id"]
        payload = match_payload(conn, row, mates=mates_map.get(mid, ()), holds=holds_map.get(mid, ()))
        digest = _digest(payload)
        if sent["m"].get(str(mid)) != digest:
            matches.append((str(mid), digest, payload))
    if not sent["m"]:
        deleted = []
    else:
        all_ids = {str(row["match_id"]) for row in stats_rows}
        if first_match > 0 and any(int(k) <= first_match for k in sent["m"]):
            old_rows = conn.execute("SELECT match_id, review_note FROM matches WHERE match_id <= ?", (first_match,))
            all_ids.update(str(r["match_id"]) for r in old_rows if in_stats(r))
        deleted = [int(k) for k in sent["m"] if k not in all_ids]
    lobby = []
    for row in conn.execute("SELECT * FROM lobby_readings WHERE reading_id > ? ORDER BY reading_id", (first_reading,)):
        payload = lobby_payload(row)
        digest = _digest(payload)
        if sent["l"].get(str(row["reading_id"])) != digest:
            lobby.append((str(row["reading_id"]), digest, payload))
    acc = accounts_payload(conn)
    acc_digest = _digest(acc)
    return matches, lobby, deleted, (acc_digest, acc) if sent["a"] != acc_digest else None


# ---------- 联网 ----------

def _post(path, body, headers=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(CLOUD_URL + path, data=data, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": f"Evo/{storage.APP_VERSION}",
        **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(response.read(MAX_REPLY).decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise CloudError(f"云端拒绝了（{e.code}）", code=f"http_{e.code}") from e
    except OSError as e:
        raise CloudError(f"连不上云端（{net_route.describe(e)}）") from e
    except ValueError as e:
        raise CloudError("云端的回答格式不对") from e


def _sign_in(db_path=None):
    """按库对应设备编号匿名登录拿令牌 本进程加锁按设备缓存"""
    device = device_id(db_path)
    with _token_lock:
        if _token["value"] and _token.get("device") == device and time.time() < _token["expires"] - 60:
            return _token["value"]
    reply = _post("/auth/v1/signin/anonymously", {}, {"x-device-id": device})
    if not isinstance(reply, dict) or not reply.get("access_token"):
        raise CloudError("云端没有让登录（匿名登录）")
    value = f"{reply.get('token_type') or 'Bearer'} {reply['access_token']}"
    expires = time.time() + float(reply.get("expires_in") or 3600)
    with _token_lock:
        _token.update(value=value, expires=expires, device=device)
    return value


def call(action, _db_path=None, **body):
    """调云函数 pc。云函数回 ok 不是 true 时 CloudError（code 是它回的错误代号）。"""
    payload = {"action": action, "app_version": storage.APP_VERSION, "tz": tz_minutes(), **body}
    for attempt in (1, 2):
        used_token = _sign_in(_db_path)
        try:
            reply = _post(f"/v1/functions/{FUNCTION}", payload, {"Authorization": used_token})
            break
        except CloudError as e:
            if e.code == "http_401" and attempt == 1:  # 令牌失效了：重新登录再试一次
                with _token_lock:
                    if _token.get("value") == used_token:
                        _token["value"] = None
                continue
            raise
    if not isinstance(reply, dict):
        raise CloudError("云端的回答格式不对")
    if reply.get("ok") is not True:
        raise CloudError(reply.get("message") or "云端没有收下", code=reply.get("error"))
    return reply


# ---------- 绑定、解绑（账户页） ----------

def start_bind(db_path=None):
    """要一个绑定码。云端的码池里有小程序码就用它（image：PNG 的 base64，用微信扫一扫直接打开小程序的绑定页；
    云函数 qrpool 定时生成），没有就自己画二维码（svg，要在小程序里点"扫码绑定"扫）。
    返回 {"code", "url", "image", "svg", "expires_in"}（image、svg 只有一个）；连不上时 CloudError。"""
    db_path = _resolve_db(db_path)
    call("hello", _db_path=db_path)
    reply = call("bind_code", _db_path=db_path)
    url = BIND_URL.format(code=reply["code"])
    raw_image = reply.get("image")
    image = raw_image if isinstance(raw_image, str) and re.fullmatch(r"[A-Za-z0-9+/=]+", raw_image) else None
    svg = None
    if image is None:
        import qr  # 只有码池空了才用得到

        svg = qr.svg(url)
    return {"code": reply["code"], "url": url, "image": image, "svg": svg, "expires_in": reply.get("expires_in") or 300}


def check_bind(db_path=None):
    """问云端绑定好了没有（账户页显示二维码时每 2 秒一次）。刚绑好时记下绑定前最新的局号，回 old_count（绑定前记录的局数）。"""
    db_path = _resolve_db(db_path)
    reply = call("hello", _db_path=db_path)
    if not reply.get("bound"):
        return {"bound": False}
    _hello.update(at=time.time(), device=device_id(db_path))
    if not bound(db_path):
        conn = storage.connect(db_path)
        try:
            last_match = conn.execute("SELECT COALESCE(MAX(match_id), 0) FROM matches").fetchone()[0]
            last_reading = conn.execute("SELECT COALESCE(MAX(reading_id), 0) FROM lobby_readings").fetchone()[0]
        finally:
            conn.close()
        _sent_path(db_path).unlink(missing_ok=True)  # 重新绑定：云端的数据可能已经删了，都重新传
        _clear_idle_stamp(db_path)
        app_settings.set_value(_key(FROM_KEY, db_path), {"match": last_match, "reading": last_reading})
        app_settings.set_value(_key(OLD_KEY, db_path), None if last_match else True)  # 绑定前一局都没有：不用问
        app_settings.set_value(_key(LAST_KEY, db_path), None)
        app_settings.set_value(_key(BOUND_AT_KEY, db_path), datetime.now().strftime("%Y-%m-%d %H:%M"))
        app_settings.set_value(_key(BOUND_KEY, db_path), True)
    return {"bound": True, "old_count": old_count(db_path) if app_settings.get(_key(OLD_KEY, db_path)) is None else 0}


def refresh(db_path=None):
    """问云端还绑没绑定（账户页打开时、托盘程序没东西传时每 30 分钟）。在手机上解绑了就改成没绑定，回 False；
    还绑着回 True；没绑定、连不上回 None（连不上时保持原样）。"""
    db_path = _resolve_db(db_path)
    if not bound(db_path):
        return None
    try:
        reply = call("hello", _db_path=db_path)
    except CloudError:
        return None
    _hello.update(at=time.time(), device=device_id(db_path))
    if not reply.get("bound"):
        _set_unbound(db_path)
        return False
    return True


def choose_old(upload, db_path=None):
    """绑定前记录的局要不要也传（绑好后问一次）。"""
    db_path = _resolve_db(db_path)
    app_settings.set_value(_key(OLD_KEY, db_path), bool(upload))
    _clear_idle_stamp(db_path)


def unbind(db_path=None):
    """解绑，同时删掉这台电脑传到云端的数据。连不上时 CloudError，这边保持绑定（可以在手机上解绑）。
    delete_data 照旧传 True：2026-11-11 起云函数一律删，之前的云函数也照这个删。"""
    db_path = _resolve_db(db_path)
    try:
        call("unbind", _db_path=db_path, delete_data=True)
    except CloudError as e:
        if e.code != "not_bound":
            raise
    _set_unbound(db_path)


# ---------- 上传 ----------

def _idle_result(db_path, device):
    """构造无待传结果并保留 30 分钟解绑心跳"""
    result = {"ok": True, "matches": 0, "lobby": 0, "deleted": 0, "error": None,
              "at": datetime.now().strftime("%Y-%m-%d %H:%M")}
    last_hello = _hello["at"] if _hello.get("device") == device else 0.0
    if time.time() - last_hello >= HELLO_EVERY and refresh(db_path) is False:
        _clear_idle_stamp(db_path)
        result.update(ok=False, error="已在手机上解绑，不再上传")
    return result


def sync(db_path=None):
    """传一次：没传过、或传过以后又变了的局和大厅读数，电脑上删掉的局，变了的账号。没绑定时什么都不做，返回 None。
    没有要传的也不联网。返回 {"ok", "matches", "lobby", "deleted", "error", "at"}，联网了就记进设置。"""
    db_path = _resolve_db(db_path)
    if not bound(db_path):
        return None
    if not _lock.acquire(blocking=False):  # 另一个线程正在传
        return None
    try:
        device = device_id(db_path)
        stamp_key = _stamp_key(db_path)
        pre_db_stamp = game_accounts.path_change_stamp(db_path)
        stamp = _idle_fingerprint(db_path, device, db_stamp=pre_db_stamp) if pre_db_stamp is not None else None
        if stamp is not None:
            with _stamp_lock:
                if _idle_stamps.get(stamp_key) == stamp:
                    hit = True
                else:
                    hit = False
            if hit:
                return _idle_result(db_path, device)
        sent = _load_sent(db_path)
        conn = storage.connect(db_path)
        try:
            matches, lobby, deleted, acc = pending(conn, sent, db_path)
        finally:
            conn.close()
        if not (matches or lobby or deleted or acc):
            result = _idle_result(db_path, device)
            if result["ok"] and stamp is not None:
                with _stamp_lock:
                    _idle_stamps[stamp_key] = stamp
            return result
        result = {"ok": True, "matches": 0, "lobby": 0, "deleted": 0, "error": None,
                  "at": datetime.now().strftime("%Y-%m-%d %H:%M")}
        rounds = max(1, -(-len(matches) // BATCH_MATCHES), -(-len(lobby) // BATCH_LOBBY), -(-len(deleted) // BATCH_DELETED))
        try:
            for i in range(rounds):
                part_m = matches[i * BATCH_MATCHES:(i + 1) * BATCH_MATCHES]
                part_l = lobby[i * BATCH_LOBBY:(i + 1) * BATCH_LOBBY]
                part_d = deleted[i * BATCH_DELETED:(i + 1) * BATCH_DELETED]
                body = {"matches": [p for _, _, p in part_m], "lobby": [p for _, _, p in part_l], "deleted": part_d}
                if acc is not None and i == 0:
                    body.update(accounts=acc[1]["accounts"], bounds=acc[1]["bounds"])
                call("upload", _db_path=db_path, **body)
                _hello.update(at=time.time(), device=device)  # 传上了说明还绑着
                for key, digest, _ in part_m:
                    sent["m"][key] = digest
                for key, digest, _ in part_l:
                    sent["l"][key] = digest
                for match_id in part_d:
                    sent["m"].pop(str(match_id), None)
                if "accounts" in body:
                    sent["a"] = acc[0]
                _save_sent(sent, db_path)
                result["matches"] += len(part_m)
                result["lobby"] += len(part_l)
                result["deleted"] += len(part_d)
        except CloudError as e:
            _clear_idle_stamp(db_path)
            if e.code == "not_bound":  # 在手机上解绑了
                _set_unbound(db_path)
                result.update(ok=False, error="已在手机上解绑，不再上传")
                return result
            result.update(ok=False, error=str(e))
        if result["ok"]:
            post_stamp = _idle_fingerprint(db_path, device)
            # 仅当上传期间库文件指纹未变化才写回缓存 防止跳过并发新写对局
            if pre_db_stamp is not None and post_stamp is not None and post_stamp[0] == pre_db_stamp:
                with _stamp_lock:
                    _idle_stamps[stamp_key] = post_stamp
            else:
                _clear_idle_stamp(db_path)
        app_settings.set_value(_key(LAST_KEY, db_path), result)
        return result
    finally:
        _lock.release()


def sync_in_background(db_path=None):
    """账户页的按钮（如"立即同步"、刚回答了要不要传绑定前的局）：在后台传一次，页面不用等。"""
    threading.Thread(target=sync, args=(db_path,), name="cloud-sync-now", daemon=True).start()


def start(log, stop, background=False):
    """托盘程序里定时上传：启动 1 分钟（开机自启 3 分钟）后一次，之后每 2 分钟一次。没绑定时不联网；
    传了什么、没传上写进日志（同样的错误只写一次，免得日志里一直重复）。"""

    def loop():
        if stop.wait(FIRST_DELAY_BACKGROUND if background else FIRST_DELAY):
            return
        last_error = None
        while True:
            try:
                result = sync()
            except Exception as e:  # noqa: BLE001  后台线程：出错写进日志，下次照样传
                result = {"ok": False, "error": f"出错了（{e}）", "matches": 0, "lobby": 0, "deleted": 0}
            if result is not None and not result["ok"]:
                if result["error"] != last_error:
                    log(f"云同步：没传上（{result['error']}），下次再传")
                last_error = result["error"]
            elif result is not None:
                last_error = None
                if result["matches"] or result["lobby"] or result["deleted"]:
                    log(f"云同步：传了 {result['matches']} 局、{result['lobby']} 次大厅读数"
                        + (f"，删了 {result['deleted']} 局" if result["deleted"] else ""))
            if stop.wait(EVERY):
                return

    threading.Thread(target=loop, name="cloud-sync", daemon=True).start()


# ---------- 开发时看 ----------

if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    print(f"绑定了没有：{'绑定了' if bound() else '没绑定'}；云端：{CLOUD_URL}")
    connection = storage.connect()
    last = connection.execute("SELECT * FROM matches ORDER BY match_id DESC LIMIT 1").fetchone()
    if last is not None:
        print(json.dumps(match_payload(connection, last), ensure_ascii=False, indent=2))
    print(json.dumps(accounts_payload(connection), ensure_ascii=False, indent=2))
    connection.close()
