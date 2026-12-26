"""录像按游戏账号隔离与归属认领 从 panel_recordings 抽离多账号录像归属逻辑

规则
- 新录像 sidecar 只写账号标签和指纹前 12 位短摘要 不写明文 ID 也不写完整指纹
- 历史录像先按指纹对齐 再按同库对局归属 最后按无歧义的名字回退 别库录像不混显
- 删除自家游戏账号或关闭平台识别后 同库旧录像转回未归属或按账号编号继续归属 不被隐藏为外部录像
- 认领绝不覆盖已损坏但仍存在的 .json 文件 避免丢掉原事件和剪辑信息
- 硬盘上限仍按整机录像目录统一管理 不按账号拆算
"""

import json
import os
from pathlib import Path
import re
import threading

import game_accounts
import highlights
import recorder
import storage

_RESOLVER_LOCK = threading.Lock()
_RESOLVER_CACHE = {}
_RESOLVER_MAX = 8
_VIDEO_OWNER_CACHE = {}
_VIDEO_OWNER_MAX = 4096
_VIDEO_CACHE_EPOCH = 0
_ISOLATED_DB_RE = re.compile(r"^evo_([A-Za-z0-9_-]{1,64})\.db$")


def video_cache_epoch():
    with _RESOLVER_LOCK:
        return _VIDEO_CACHE_EPOCH


def _clear_video_owner_cache():
    global _VIDEO_CACHE_EPOCH
    with _RESOLVER_LOCK:
        _VIDEO_CACHE_EPOCH += 1
        _VIDEO_OWNER_CACHE.clear()


def is_isolated_db(path, *, primary_db=None):
    """当前数据库是否为其他 Evo 账户隔离库（evo_<id>.db）；若已合入 account_store 则优先复用其判定。"""
    target = Path(path)
    try:
        import account_store
    except ImportError:
        account_store = None
    if account_store is not None and hasattr(account_store, "isolated_owner"):
        if primary_db is not None:
            return account_store.isolated_owner(target, base=primary_db) is not None
        if storage.DB_PATH != account_store.DB_PATH:
            return account_store.isolated_owner(target, base=storage.DB_PATH) is not None
        return account_store.isolated_owner(target) is not None
    base = Path(primary_db or storage.DB_PATH)
    try:
        same_dir = os.path.normcase(str(target.resolve().parent)) == os.path.normcase(str(base.resolve().parent))
    except OSError:
        same_dir = os.path.normcase(str(target.parent)) == os.path.normcase(str(base.parent))
    return same_dir and bool(_ISOLATED_DB_RE.fullmatch(target.name))


def _sidecar_stat(video):
    """取 sidecar 文件的轻量变更戳，用于缩略图路由零解析缓存。"""
    try:
        st = os.stat(Path(video).with_suffix(".json"))
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _parent_sig(parent_path):
    """取母片 sidecar 与 MP4 存在状态签名，确保母片删改立即失效高光片段缓存。"""
    if parent_path is None:
        return None
    return (_sidecar_stat(parent_path), Path(parent_path).is_file())


def _read_sidecar_strict(sidecar_path):
    """区分 缺失 / 被占用不可读 / 内容损坏，避免文件被占时误报已损坏。返回 (status, data)。"""
    try:
        raw = sidecar_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "busy", None
    try:
        data = json.loads(raw)
    except ValueError:
        return "corrupt", None
    return ("ok", data) if isinstance(data, dict) else ("corrupt", None)


def build_account_meta(account_id=None, *, identity=None, player_name=None, db_name=None):
    """构造可安全写入录像 sidecar 的脱敏账号信息 不含原始平台 ID 与本机路径"""
    out = {}
    if isinstance(account_id, int):
        out["id"] = account_id
    if identity is not None:
        platform = getattr(identity, "platform", None) if not isinstance(identity, dict) else identity.get("platform")
        if platform in ("steam", "ea"):
            out["platform"] = platform
        # 只写指纹前 12 位 旧录像完整值读取时仍兼容
        ident_key = getattr(identity, "identity_key", None) if not isinstance(identity, dict) else identity.get("identity_key")
        if isinstance(ident_key, str) and ":" in ident_key:
            digest = ident_key.split(":", 1)[1]
            if len(digest) >= 12:
                out["identity_short"] = digest[:12]
    if isinstance(player_name, str) and player_name.strip():
        out["player_name"] = player_name.strip()
    if isinstance(db_name, str) and db_name.strip():
        out["evo_db"] = Path(db_name).name
    return out or None


def _is_observer_meta(meta):
    """判断 sidecar 元数据是否为赛事 OB 录像 兼容顶层与 match 嵌套标记"""
    if not isinstance(meta, dict):
        return False
    if meta.get("observer"):
        return True
    match_meta = meta.get("match")
    return isinstance(match_meta, dict) and bool(match_meta.get("observer"))


def _is_observer_item(item):
    return isinstance(item, dict) and bool(item.get("observer"))


def extract_sidecar_account(meta):
    """从录像 sidecar 读取脱敏账号信息 兼容 match.account 与顶层 account"""
    if not isinstance(meta, dict) or _is_observer_meta(meta):
        return None
    match_meta = meta.get("match")
    raw = match_meta.get("account") if isinstance(match_meta, dict) else None
    if not isinstance(raw, dict):
        raw = meta.get("account")
    if not isinstance(raw, dict):
        return None
    out = {}
    if type(raw.get("id")) is int:
        out["id"] = raw["id"]
    if raw.get("platform") in ("steam", "ea"):
        out["platform"] = raw["platform"]
    ident_key = raw.get("identity_key")
    if isinstance(ident_key, str) and ":" in ident_key:
        out["identity_key"] = ident_key
    short = raw.get("identity_short")
    if isinstance(short, str) and len(short) == 12 and all(c in "0123456789abcdef" for c in short.lower()):
        out["identity_short"] = short.lower()
    player_name = raw.get("player_name")
    if isinstance(player_name, str) and player_name.strip():
        out["player_name"] = player_name.strip()
    evo_db = raw.get("evo_db")
    if isinstance(evo_db, str) and evo_db.strip():
        out["evo_db"] = Path(evo_db).name
    return out or None


class AccountResolver:
    """将磁盘上的录像卡片解析为当前数据库中的 account_id 与 is_foreign"""

    def __init__(self, accounts, *, db_name=None, isolated=False):
        self.db_name = Path(db_name).name if db_name else None
        # isolated 为真时对不上归属的无标记录像按外部处理
        self.isolated = bool(isolated)
        self.valid_ids = {a["id"] for a in accounts}
        self.ident_to_acct = {}
        self.ident_short_to_acct = {}
        self.name_to_accts = {}
        for acct in accounts:
            aid = acct["id"]
            for ident in acct.get("identities") or ():
                key = ident.get("identity_key")
                if key:
                    self.ident_to_acct[key] = aid
                    digest = key.split(":", 1)[1] if ":" in key else key
                    short = digest[:12]
                    # 短摘要撞多个账号记冲突 不猜
                    if short in self.ident_short_to_acct and self.ident_short_to_acct[short] != aid:
                        self.ident_short_to_acct[short] = None
                    elif short not in self.ident_short_to_acct:
                        self.ident_short_to_acct[short] = aid
            for raw in acct.get("raw") or ():
                nk = storage.name_key(raw)
                if nk:
                    self.name_to_accts.setdefault(nk, set()).add(aid)

    def _same_db(self, side):
        return bool(isinstance(side, dict) and side.get("evo_db") and self.db_name and side["evo_db"] == self.db_name)

    def _other_db(self, side):
        return bool(isinstance(side, dict) and side.get("evo_db") and self.db_name and side["evo_db"] != self.db_name)

    def resolve_item(self, item):
        """返回 account_id 或 None 与 is_foreign 标记 is_foreign 为真时向当前库隐藏"""
        if _is_observer_item(item):
            return None, False
        side = item.get("sidecar_account")
        match_acct = item.get("match_account")

        # 1 明确标记为其他数据库文件的录像始终按外部隐藏
        if self._other_db(side):
            return None, True

        # 2 按平台指纹匹配 旧录像完整值 新录像短摘要
        if isinstance(side, dict) and (side.get("identity_key") or side.get("identity_short")):
            if side.get("identity_key"):
                matched = self.ident_to_acct.get(side["identity_key"])
            else:
                matched = self.ident_short_to_acct.get(side["identity_short"])
            if matched is not None:
                return matched, False
            if isinstance(match_acct, dict) and match_acct.get("account_id") in self.valid_ids:
                return match_acct["account_id"], False
            # 属于本库但账号已被删或平台绑定已清空 走下方编号与名字回退 未命中则归为未归属而非外部
            if not self._same_db(side) and (self.isolated or side.get("evo_db")):
                return None, True

        # 3 同库对局匹配自带的 account_id
        if isinstance(match_acct, dict) and match_acct.get("account_id") in self.valid_ids:
            return match_acct["account_id"], False

        # 4 sidecar 里的本地 account_id 仅限同库或无 evo_db 标记
        if isinstance(side, dict) and side.get("id") in self.valid_ids:
            return side["id"], False

        # sidecar 明确指向已删除的本地账号时不再按名字回退 防止同名幸存账号吞并旧录像
        if isinstance(side, dict) and side.get("id") is not None:
            if self._same_db(side):
                return None, False
            if not self.isolated and not side.get("evo_db") and not (
                side.get("identity_key") or side.get("identity_short")
            ):
                return None, False
            return None, True

        # 5 无歧义的 player_name 回退 同名多号绝不猜测；新格式 sidecar（含 evo_db）对不上战绩时不按名字猜
        is_new_sidecar = isinstance(side, dict) and bool(side.get("evo_db"))
        name_sources = (
            (match_acct.get("player_name") if isinstance(match_acct, dict) else None,)
            if is_new_sidecar else (
                match_acct.get("player_name") if isinstance(match_acct, dict) else None,
                side.get("player_name") if isinstance(side, dict) else None,
            )
        )
        for raw_name in name_sources:
            if raw_name:
                candidates = self.name_to_accts.get(storage.name_key(raw_name), set())
                if len(candidates) == 1:
                    return next(iter(candidates)), False

        # 带有未知库指纹或新格式库标记且全未命中时，仅本库归未归属，别库或未知库按外部隐藏
        if isinstance(side, dict) and (side.get("identity_key") or side.get("identity_short") or side.get("evo_db")):
            if self._same_db(side):
                return None, False
            return None, True
        return None, self.isolated

    def resolve_card(self, card):
        """整局卡片若主文件没归属 再检查高光片段取首个确定归属"""
        if _is_observer_item(card):
            return None, False
        acct_id, foreign = self.resolve_item(card)
        if acct_id is not None or foreign:
            return acct_id, foreign
        for clip in card.get("clips") or ():
            cid, cforeign = self.resolve_item(clip)
            if cid is not None or cforeign:
                return cid, cforeign
        return None, False


def cached_resolver(conn, accounts, *, db_name=None, isolated=False):
    """按数据库变更指纹缓存 AccountResolver 减少缩略图和视频流高频请求的重复构建"""
    stamp = game_accounts.db_change_stamp(conn) if conn is not None else None
    key = (stamp, Path(db_name).name if db_name else None, bool(isolated)) if stamp is not None else None
    if key is not None:
        with _RESOLVER_LOCK:
            hit = _RESOLVER_CACHE.get(key)
        if hit is not None:
            return hit
    resolver = AccountResolver(accounts, db_name=db_name, isolated=isolated)
    if key is not None:
        with _RESOLVER_LOCK:
            if len(_RESOLVER_CACHE) >= _RESOLVER_MAX:
                _RESOLVER_CACHE.pop(next(iter(_RESOLVER_CACHE)))
            _RESOLVER_CACHE[key] = resolver
    return resolver


def cached_resolver_for_stamp(path_stamp, accounts, *, db_name=None, isolated=False):
    """按文件变更指纹零连接缓存 AccountResolver，供缩略图与视频流高频路由直接复用。"""
    key = ("path", path_stamp, Path(db_name).name if db_name else None, bool(isolated)) if path_stamp is not None else None
    if key is not None:
        with _RESOLVER_LOCK:
            hit = _RESOLVER_CACHE.get(key)
        if hit is not None:
            return hit
    resolver = AccountResolver(accounts, db_name=db_name, isolated=isolated)
    if key is not None:
        with _RESOLVER_LOCK:
            if len(_RESOLVER_CACHE) >= _RESOLVER_MAX:
                _RESOLVER_CACHE.pop(next(iter(_RESOLVER_CACHE)))
            _RESOLVER_CACHE[key] = resolver
    return resolver


def cached_video_owner(path_stamp, video, resolver, *, match_lookup=None, isolated=False):
    """按库文件指纹 + sidecar（含片段母片）修改戳缓存单文件归属结果，所有磁盘 stat 均在锁外执行。"""
    if path_stamp is None:
        return resolve_single_video(video, resolver, match_lookup=match_lookup)
    norm_video = os.path.normcase(str(Path(video)))
    pre_epoch = video_cache_epoch()
    pre_self_stat = _sidecar_stat(video)
    key = (path_stamp, norm_video, pre_self_stat, bool(isolated))
    with _RESOLVER_LOCK:
        hit = _VIDEO_OWNER_CACHE.get(key)
    if hit is not None:
        verdict, parent_path, cached_parent_sig = hit
        if parent_path is None or _parent_sig(parent_path) == cached_parent_sig:
            return verdict
    result, parent_path, parent_sig = _resolve_single_video_info(video, resolver, match_lookup=match_lookup)
    post_self_stat = _sidecar_stat(video)
    post_parent_sig = _parent_sig(parent_path) if parent_path is not None else None
    if post_self_stat == pre_self_stat and post_parent_sig == parent_sig:
        with _RESOLVER_LOCK:
            if _VIDEO_CACHE_EPOCH == pre_epoch:
                if len(_VIDEO_OWNER_CACHE) >= _VIDEO_OWNER_MAX:
                    _VIDEO_OWNER_CACHE.pop(next(iter(_VIDEO_OWNER_CACHE)))
                _VIDEO_OWNER_CACHE[key] = (result, parent_path, parent_sig)
    return result


def _resolve_single_video_info(video, resolver, *, match_lookup=None):
    """单文件快速归属判定，同时返回所依赖的母片路径及其读前状态，供缓存校验复用。"""
    path = Path(video)
    meta = highlights.read_meta(path)
    if _is_observer_meta(meta):
        return (None, False), None, None
    side = extract_sidecar_account(meta)
    parent_path = None
    parent_sig = None
    if side is None and highlights.is_clip(meta):
        try:
            full = recorder.group_path(path, meta)
        except Exception:  # noqa: BLE001 sidecar 异常时跳过母片回退
            full = path
        if full != path:
            parent_path = full
            parent_sig = _parent_sig(full)
            if parent_sig[1]:
                side = extract_sidecar_account(highlights.read_meta(full))
    acct_id, foreign = resolver.resolve_item({"sidecar_account": side, "match_account": None})
    if acct_id is not None or foreign:
        return (acct_id, foreign), parent_path, parent_sig
    if callable(match_lookup):
        match_acct = match_lookup(path, meta)
        if match_acct is not None:
            return resolver.resolve_item({"sidecar_account": side, "match_account": match_acct}), parent_path, parent_sig
    return (acct_id, foreign), parent_path, parent_sig


def resolve_single_video(video, resolver, *, match_lookup=None):
    """单文件快速归属判定 最多读本文件与母片 sidecar 无须全目录扫描"""
    verdict, _, _ = _resolve_single_video_info(video, resolver, match_lookup=match_lookup)
    return verdict


def filter_cards_for_view(cards, view, *, db_name=None, only_unowned=False, isolated=False, conn=None,
                          path_stamp=None, cache_epoch=None, db_file=None):
    """按当前游戏账号视图过滤录像卡片 返回过滤后卡片 未归属数量和未归属组编号"""
    accounts = view.get("accounts") or []
    resolver = cached_resolver(conn, accounts, db_name=db_name, isolated=isolated)
    visible = []
    unowned = []
    warm_entries = []
    for card in cards:
        is_ob = _is_observer_item(card)
        acct_id, foreign = (None, False) if is_ob else resolver.resolve_card(card)
        card["account_id"] = acct_id
        card["foreign_account"] = foreign
        if path_stamp is not None:
            only_clips = bool(card.get("only_clips"))
            if not only_clips and card.get("path") is not None:
                warm_entries.append((
                    card["path"], card.get("sidecar_stat"), "sidecar_stat" in card,
                    None, None, (acct_id, foreign),
                ))
            for clip in card.get("clips") or ():
                clip_path = clip.get("path")
                if clip_path is None:
                    continue
                if not only_clips and card.get("path") is not None and card["path"] != clip_path:
                    parent_path = card["path"]
                    parent_expected = (card["sidecar_stat"], True) if "sidecar_stat" in card else None
                else:
                    full_p = clip.get("full_path")
                    parent_path = full_p if full_p is not None and full_p != clip_path else None
                    parent_expected = (None, False) if (only_clips and parent_path is not None) else None
                warm_entries.append((
                    clip_path, clip.get("sidecar_stat"), "sidecar_stat" in clip,
                    parent_path, parent_expected, (acct_id, foreign),
                ))
        if foreign:
            continue
        visible.append(card)
        if acct_id is None and not is_ob:
            unowned.append(card)
    if path_stamp is not None and warm_entries:
        # 全部 stat 与库指纹复核留在锁外，避免阻塞高频缩略图路由且防并发认领/删片导致 TOCTOU 投毒
        stamp_ok = db_file is None or game_accounts.path_change_stamp(db_file) == path_stamp
        ready = []
        if stamp_ok:
            for video_path, expected_self, has_self, parent_path, expected_parent, verdict in warm_entries:
                cur_self = _sidecar_stat(video_path)
                if has_self and cur_self != expected_self:
                    continue
                cur_parent = _parent_sig(parent_path) if parent_path is not None else None
                if expected_parent is not None and cur_parent != expected_parent:
                    continue
                key = (path_stamp, os.path.normcase(str(Path(video_path))), cur_self, bool(isolated))
                ready.append((key, (verdict, parent_path, cur_parent)))
        if ready and (db_file is None or game_accounts.path_change_stamp(db_file) == path_stamp):
            with _RESOLVER_LOCK:
                if cache_epoch is None or _VIDEO_CACHE_EPOCH == cache_epoch:
                    for key, entry in ready:
                        if len(_VIDEO_OWNER_CACHE) >= _VIDEO_OWNER_MAX:
                            _VIDEO_OWNER_CACHE.pop(next(iter(_VIDEO_OWNER_CACHE)))
                        _VIDEO_OWNER_CACHE[key] = entry

    unowned_ids = [c["group"] for c in unowned]
    unowned_count = len(unowned) if accounts else 0

    if only_unowned and accounts:
        return unowned, unowned_count, unowned_ids

    target_id = view.get("account_id")
    if target_id is not None:
        return [c for c in visible if _is_observer_item(c) or c["account_id"] == target_id], unowned_count, unowned_ids

    return visible, unowned_count, unowned_ids


def _meta_claimable(meta, resolver, db_name, target_id=None):
    """锁内复核 sidecar 是否仍可认领 命中他号或别库标记或赛事 OB 录像不覆盖 无 resolver 时失败关闭"""
    if resolver is None or _is_observer_meta(meta):
        return False
    side = extract_sidecar_account(meta)
    cur_db = Path(db_name).name if db_name else None
    if not isinstance(side, dict):
        # 隔离库下无库标记的旧录像属于主库/他库，绝不允许认领
        return not resolver.isolated
    if side.get("evo_db") and cur_db and side["evo_db"] != cur_db:
        return False
    same_db = bool(side.get("evo_db") and cur_db and side["evo_db"] == cur_db)
    if resolver.isolated and not same_db:
        return False
    if side.get("identity_key"):
        mapped = resolver.ident_to_acct.get(side["identity_key"])
        if mapped is not None:
            if target_id is None or mapped != target_id:
                return False
        elif not same_db:
            return False
    if side.get("identity_short"):
        mapped = resolver.ident_short_to_acct.get(side["identity_short"])
        if mapped is not None:
            if target_id is None or mapped != target_id:
                return False
        elif not same_db:
            return False
    return not (side.get("id") is not None and side["id"] in resolver.valid_ids)


def claim_groups(group_ids, target_account, *, folder, db_name=None, resolve_group_files, resolver=None,
                 skipped_out=None, busy_out=None):
    """认领整组录像 逐组在库锁内复核 区分被占用与已损坏的 sidecar 绝不覆写"""
    if not group_ids or target_account is None:
        return 0
    idents = target_account.get("identities") or []
    first_ident = idents[0] if idents else None
    meta_acct = build_account_meta(
        target_account["id"],
        identity=first_ident,
        player_name=target_account.get("name"),
        db_name=db_name,
    )
    if meta_acct is None:
        return 0
    claimed = 0
    for gid in dict.fromkeys(group_ids):
        videos = resolve_group_files(gid)
        if not videos:
            continue
        with recorder.library_lock(videos[0]):
            metas = []
            corrupt = False
            busy = False
            for video in videos:
                sidecar_path = Path(video).with_suffix(".json")
                status, meta = _read_sidecar_strict(sidecar_path)
                if status == "busy":
                    busy = True
                    metas = None
                    break
                if status == "corrupt":
                    corrupt = True
                    metas = None
                    break
                if status == "missing":
                    meta = {"version": 1, "video": Path(video).name, "match": {}}
                if not _meta_claimable(meta, resolver, db_name, target_account["id"]):
                    metas = None
                    break
                metas.append((video, meta))
            if metas is None:
                if busy and isinstance(busy_out, list):
                    busy_out.append(gid)
                elif corrupt and isinstance(skipped_out, list):
                    skipped_out.append(gid)
                continue
            for video, meta in metas:
                match_section = meta.get("match")
                if not isinstance(match_section, dict):
                    match_section = {}
                    meta["match"] = match_section
                match_section["account"] = dict(meta_acct)
                recorder.write_sidecar(video, meta)
            claimed += 1
    if claimed:
        _clear_video_owner_cache()
    return claimed


def reassign_account(folder, source_id, target_account, *, db_name=None, isolated=False):
    """账号合并后把挂在 source_id 下的本库录像 sidecar 改挂到 target_account，避免掉回未归属。"""
    root = Path(folder)
    if target_account is None or source_id == target_account["id"] or not root.is_dir():
        return 0
    cur_db = Path(db_name).name if db_name else None
    if isolated and not cur_db:
        return 0
    idents = target_account.get("identities") or []
    first_ident = idents[0] if idents else None
    target_meta = build_account_meta(
        target_account["id"],
        identity=first_ident,
        player_name=target_account.get("name"),
        db_name=cur_db,
    )
    if target_meta is None:
        return 0

    def _side_owned_by_source(side):
        if not isinstance(side, dict) or side.get("id") != source_id:
            return False
        if isolated:
            return bool(cur_db and side.get("evo_db") == cur_db)
        if side.get("evo_db") and cur_db and side["evo_db"] != cur_db:
            return False
        return True

    moved = 0
    for video in recorder.video_files(root):
        if video.is_symlink():
            continue
        sidecar = video.with_suffix(".json")
        if sidecar.is_symlink() or not sidecar.is_file():
            continue
        status, meta = _read_sidecar_strict(sidecar)
        if status != "ok" or _is_observer_meta(meta):
            continue
        if not _side_owned_by_source(extract_sidecar_account(meta)):
            continue
        try:
            with recorder.library_lock(video):
                status2, fresh = _read_sidecar_strict(sidecar)
                if status2 != "ok":
                    continue
                side2 = extract_sidecar_account(fresh)
                if not _side_owned_by_source(side2):
                    continue
                match_section = fresh.get("match")
                if not isinstance(match_section, dict):
                    match_section = {}
                    fresh["match"] = match_section
                updated = dict(side2)
                updated["id"] = target_account["id"]
                if cur_db and not updated.get("evo_db"):
                    updated["evo_db"] = cur_db
                if first_ident and not (updated.get("identity_key") or updated.get("identity_short")):
                    for key in ("platform", "identity_short"):
                        if key in target_meta:
                            updated[key] = target_meta[key]
                match_section["account"] = updated
                recorder.write_sidecar(video, fresh)
                moved += 1
        except OSError:
            continue
    if moved:
        _clear_video_owner_cache()
    return moved
