"""赛事 OB 专版自定义直播间与轮班池：纯本地 5 平台白名单解析、UTF-8 原子持久化与批量导入导出。

严格零 SSRF：parse_stream_url() 仅在本地按 5 平台域名白名单与正则解析 绝不发起任何网络请求
普通版在 WITH_OBSERVER=False 构建时整文件 0 字节剔除
本模块保持顶层轻量导入 严禁静态导入 cv2 numpy rapidocr onnxruntime dxcam
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs, urlparse

import live_status
import paths

ROOMS_FILENAME = "observer_rooms.json"
MAX_ROOMS = 24
VALID_ROLES = ("ob", "player")
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")

_BILI_HOSTS = frozenset({"live.bilibili.com"})
_DOUYIN_HOSTS = frozenset({"live.douyin.com"})
_DOUYU_HOSTS = frozenset({"douyu.com", "www.douyu.com", "m.douyu.com"})
_HUYA_HOSTS = frozenset({"huya.com", "www.huya.com", "m.huya.com"})
_TWITCH_HOSTS = frozenset({"twitch.tv", "www.twitch.tv", "m.twitch.tv"})

_BILI_PATH_RE = re.compile(r"^/(?:(?:blanc|h5)/)?(\d{1,24})/?$")
_DOUYIN_PATH_RE = re.compile(r"^/([A-Za-z0-9_]{1,24})/?$")
_DOUYU_PATH_RE = re.compile(r"^/(\d{1,24})/?$")
_HUYA_PATH_RE = re.compile(r"^/([A-Za-z0-9_]{1,24})/?$")
_TWITCH_PATH_RE = re.compile(r"^/([A-Za-z0-9_]{1,25})/?$")

_ROLE_ALIASES = {
    "ob": "ob",
    "导播": "ob",
    "主舞台": "ob",
    "赛事ob": "ob",
    "observer": "ob",
    "player": "player",
    "选手": "player",
    "主播": "player",
    "焦点": "player",
    "焦点选手": "player",
    "焦点队伍": "player",
}


def _clean_text(value: object, limit: int = 40) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text[:limit]


def normalize_role(raw_role: object, default: str = "ob") -> str:
    """规范化角色标识 仅返回 ob 或 player"""
    if not isinstance(raw_role, str):
        return default
    key = "".join(raw_role.strip().lower().split())
    return _ROLE_ALIASES.get(key, default)


def _is_ip_literal(host: str) -> bool:
    if not host:
        return True
    cleaned = host.strip("[]")
    try:
        ipaddress.ip_address(cleaned)
        return True
    except ValueError:
        return False


def parse_stream_url(raw_url: str) -> tuple[str, str]:
    """纯本地 5 平台白名单链接解析 严禁发起任何网络请求 校验失败抛出 ValueError"""
    if not isinstance(raw_url, str):
        raise ValueError("请输入有效的直播间链接")
    text = raw_url.strip()
    if not text or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("直播间链接为空或包含非法控制字符")
    if "://" not in text:
        raise ValueError("直播间链接必须以 http:// 或 https:// 开头")

    try:
        parsed = urlparse(text)
    except ValueError as err:
        raise ValueError("无法解析直播间链接格式") from err

    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("仅支持 http:// 或 https:// 直播间链接")
    if parsed.username or parsed.password:
        raise ValueError("直播间链接不允许包含账号密码凭据")

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or _is_ip_literal(host) or host == "localhost" or host.endswith(".local"):
        raise ValueError("不支持 IP 地址或本机域名，请填写 5 大直播平台官方链接")

    try:
        port = parsed.port
    except ValueError as err:
        raise ValueError("直播间链接端口非法") from err
    if port is not None and port not in (80, 443):
        raise ValueError("直播间链接不支持非标准端口")

    path = parsed.path or "/"
    query = parse_qs(parsed.query or "", keep_blank_values=False)

    platform = ""
    room = ""
    if host in _BILI_HOSTS:
        match = _BILI_PATH_RE.fullmatch(path)
        if not match:
            raise ValueError("B站链接格式应为 https://live.bilibili.com/<数字房间号>")
        platform, room = "bilibili", match.group(1)
    elif host in _DOUYIN_HOSTS:
        match = _DOUYIN_PATH_RE.fullmatch(path)
        if not match:
            raise ValueError("抖音链接格式应为 https://live.douyin.com/<房间号或抖音号>")
        platform, room = "douyin", match.group(1)
    elif host in _DOUYU_HOSTS:
        rid_list = query.get("rid") or []
        if rid_list and rid_list[0].isdigit():
            platform, room = "douyu", rid_list[0]
        else:
            match = _DOUYU_PATH_RE.fullmatch(path)
            if not match:
                raise ValueError("斗鱼链接格式应为 https://www.douyu.com/<数字房间号> 或含 ?rid=<数字>")
            platform, room = "douyu", match.group(1)
    elif host in _HUYA_HOSTS:
        match = _HUYA_PATH_RE.fullmatch(path)
        if not match:
            raise ValueError("虎牙链接格式应为 https://www.huya.com/<数字房间号>")
        platform, room = "huya", match.group(1)
    elif host in _TWITCH_HOSTS:
        match = _TWITCH_PATH_RE.fullmatch(path)
        if not match:
            raise ValueError("Twitch 链接格式应为 https://www.twitch.tv/<频道登录名>")
        platform, room = "twitch", match.group(1).lower()
    else:
        raise ValueError("仅支持 B站、抖音、斗鱼、虎牙、Twitch 官方直播间链接")

    if not live_status.room_ok(platform, room):
        raise ValueError(f"{live_status.NAMES.get(platform, platform)}房间号格式非法，请检查链接")
    return platform, room


def make_room_id(platform: str, room: str) -> str:
    """生成稳定且符合 esports_data.ID_RE 的房间唯一 ID"""
    norm_room = room.lower() if platform == "twitch" else str(room)
    candidate = f"ob-{platform}-{norm_room}"
    if ID_RE.fullmatch(candidate):
        return candidate
    digest = hashlib.sha256(f"{platform}:{norm_room}".encode("utf-8")).hexdigest()[:12]
    return f"ob-{platform[:3]}-{digest}"


def rooms_path(data_dir: str | Path | None = None) -> Path:
    base = paths.DATA_DIR if data_dir is None else Path(data_dir)
    return base / ROOMS_FILENAME


def clean_room_record(raw: object) -> dict | None:
    """校验并规范化单条自定义房间记录 格式不合法返回 None"""
    if not isinstance(raw, dict):
        return None
    platform = raw.get("platform")
    room = raw.get("room")
    if isinstance(raw.get("url"), str) and (not platform or not room):
        try:
            platform, room = parse_stream_url(raw["url"])
        except ValueError:
            return None
    if not isinstance(platform, str) or not isinstance(room, str):
        return None
    platform = platform.strip().lower()
    room = room.strip().lower() if platform == "twitch" else room.strip()
    if not live_status.room_ok(platform, room):
        return None
    name = _clean_text(raw.get("name"), 40) or f"{live_status.NAMES.get(platform, platform)} {room}"
    role = normalize_role(raw.get("role"), default="ob")
    rid = raw.get("id")
    if not isinstance(rid, str) or not ID_RE.fullmatch(rid):
        rid = make_room_id(platform, room)
    return {
        "id": rid,
        "name": name,
        "platform": platform,
        "room": room,
        "role": role,
    }


def _dedup_rooms(items: list[dict], limit: int = MAX_ROOMS) -> list[dict]:
    out: list[dict] = []
    seen_key: set[tuple[str, str]] = set()
    seen_id: set[str] = set()
    for raw in items:
        rec = clean_room_record(raw)
        if rec is None:
            continue
        key = (rec["platform"], rec["room"])
        if key in seen_key or rec["id"] in seen_id:
            continue
        seen_key.add(key)
        seen_id.add(rec["id"])
        out.append(rec)
        if len(out) >= limit:
            break
    return out


def load_rooms(data_dir: str | Path | None = None) -> list[dict]:
    """读取本地自定义直播间列表 损坏或缺失时优雅返回空列表"""
    target = rooms_path(data_dir)
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        items = data.get("rooms")
    elif isinstance(data, list):
        items = data
    else:
        return []
    if not isinstance(items, list):
        return []
    return _dedup_rooms(items)


def save_rooms(rooms: list[dict], data_dir: str | Path | None = None) -> list[dict]:
    """锁外 UTF-8 原子写入自定义直播间列表 自动去重并截断至 MAX_ROOMS"""
    cleaned = _dedup_rooms(rooms)
    target = rooms_path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    body = json.dumps({"version": 1, "rooms": cleaned}, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return cleaned


def add_room(
    raw_url: str,
    name: str,
    role: str = "ob",
    *,
    data_dir: str | Path | None = None,
) -> tuple[dict, list[dict]]:
    """新增或按 (platform, room) 原位更新一条自定义直播间"""
    platform, room = parse_stream_url(raw_url)
    clean_name = _clean_text(name, 40)
    if not clean_name:
        raise ValueError("请填写主播或 OB 昵称")
    clean_role = normalize_role(role, default="ob")
    record = {
        "id": make_room_id(platform, room),
        "name": clean_name,
        "platform": platform,
        "room": room,
        "role": clean_role,
    }
    existing = load_rooms(data_dir)
    replaced = False
    updated: list[dict] = []
    for item in existing:
        if (item["platform"], item["room"]) == (platform, room):
            updated.append(record)
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        if len(updated) >= MAX_ROOMS:
            raise ValueError(f"自定义直播间最多保存 {MAX_ROOMS} 条，请先删除不需要的房间")
        updated.append(record)
    saved = save_rooms(updated, data_dir)
    return record, saved


def delete_room(room_id: str, *, data_dir: str | Path | None = None) -> tuple[bool, list[dict]]:
    """按房间 ID 删除一条自定义直播间"""
    rid = str(room_id or "").strip()
    existing = load_rooms(data_dir)
    remaining = [item for item in existing if item["id"] != rid]
    if len(remaining) == len(existing):
        return False, existing
    saved = save_rooms(remaining, data_dir)
    return True, saved


def export_rooms_text(rooms: list[dict]) -> str:
    """导出纯文本轮班名单 每行格式：角色, 昵称, 直播链接"""
    lines: list[str] = []
    for item in rooms:
        url = live_status.room_url(item["platform"], item["room"]) or ""
        if not url:
            continue
        lines.append(f"{item.get('role', 'ob')}, {item.get('name', '')}, {url}")
    return "\n".join(lines)


def export_rooms_json(rooms: list[dict]) -> str:
    """导出 JSON 格式轮班名单"""
    return json.dumps({"version": 1, "rooms": rooms}, ensure_ascii=False, indent=2)


def _parse_import_payload(raw_text: str) -> tuple[list[dict], list[str]]:
    text = str(raw_text or "").strip()
    if not text:
        raise ValueError("导入内容为空")

    if text.startswith("{") or text.startswith("["):
        try:
            data = json.loads(text)
        except ValueError as err:
            raise ValueError(f"JSON 格式无效：{err}") from err
        items = data.get("rooms") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ValueError("JSON 中缺少 rooms 列表")
        parsed: list[dict] = []
        errors: list[str] = []
        for idx, entry in enumerate(items, start=1):
            rec = clean_room_record(entry)
            if rec is None:
                errors.append(f"第 {idx} 条 JSON 房间无效，已跳过")
            else:
                parsed.append(rec)
        return parsed, errors

    parsed = []
    errors = []
    for idx, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[,，\t]+", line) if p.strip()]
        if len(parts) == 2:
            role_raw, name_raw, url_raw = "ob", parts[0], parts[1]
        elif len(parts) >= 3:
            role_raw, name_raw, url_raw = parts[0], parts[1], parts[2]
        else:
            errors.append(f"第 {idx} 行格式应为「角色, 昵称, 直播链接」")
            continue
        try:
            platform, room = parse_stream_url(url_raw)
        except ValueError as err:
            errors.append(f"第 {idx} 行：{err}")
            continue
        clean_name = _clean_text(name_raw, 40)
        if not clean_name:
            errors.append(f"第 {idx} 行缺少昵称")
            continue
        parsed.append(
            {
                "id": make_room_id(platform, room),
                "name": clean_name,
                "platform": platform,
                "room": room,
                "role": normalize_role(role_raw, default="ob"),
            }
        )
    return parsed, errors


def import_rooms_text(
    raw_text: str,
    *,
    replace: bool = False,
    data_dir: str | Path | None = None,
) -> tuple[list[dict], list[str]]:
    """批量导入纯文本或 JSON 轮班名单 自动去重并落盘"""
    incoming, errors = _parse_import_payload(raw_text)
    if not incoming:
        if errors:
            raise ValueError(errors[0])
        raise ValueError("未解析到任何有效直播间")
    if replace:
        merged = incoming
    else:
        existing = load_rooms(data_dir)
        by_key: dict[tuple[str, str], dict] = {}
        order: list[tuple[str, str]] = []
        for item in existing:
            key = (item["platform"], item["room"])
            by_key[key] = item
            order.append(key)
        for item in incoming:
            key = (item["platform"], item["room"])
            if key not in by_key:
                order.append(key)
            by_key[key] = item
        merged = [by_key[k] for k in order]
    saved = save_rooms(merged, data_dir)
    return saved, errors
