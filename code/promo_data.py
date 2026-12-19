"""赞助位：总览页、侧边栏预埋的两个广告位置，读服务器上的清单显示赞助内容。
2026-12-03 用户定的：0.8.2 先把位置埋进去，服务器上的清单空着时玩家什么都看不到；以后接到广告，传素材就显示，不用发版。

- 两个位置（slot）：side（侧边栏「Evo 占用」下面的小卡，只有图）、card（总览页右列「六维图」上面的卡片，图 + 标题 + 一句话）。
  图都是 2:1 的静态图，两个位置可以用同一张
- 清单：https://dl.evotracker.cn/promo/promo.json，图片放在同一个文件夹（tools/promo.py 生成、上传到 R2，随时改、不用发版）
- 什么时候联网：只有面板进程。打开任何一页时页面先画出来，脚本再 POST /promo/refresh（FRESH 秒内读过就不重读）。
  和"自动检查新版本"共用开关（和公告、收支公示一样，不另外问）：关着时不联网，也不显示。请求里只带"Evo/<版本号>"，
  不发送任何战绩、截图或电脑信息。连 evotracker.cn 走 net_route（连不上走香港备用线路，/promo/ 在 HK_PATHS 里）
- 图片下载到数据文件夹的 promo/ 里，按 SHA-256 核对过才存（文件名就是 SHA-256），**下好了下一次打开页面才显示**：
  不在页面打开以后再插进去（不让页面跳，docs/面板.md"显示规则"）。线上撤掉的图删掉；清单 404 时全部删掉
- 显示：同一个位置有几条时按 weight 随机挑一条；只显示在日期范围（from–until，电脑上的日期）里、版本对得上（versions，
  写法同公告）的。卡片上标"广告"（或"赞助""推荐"，清单里写）。用户 12-03 定的：侧边栏小卡**常驻、不能关**；
  总览页卡片右上角 ×，关掉这一条在总览页 CLOSE_DAYS（7）天里不再显示（侧边栏照常）
- 链接只认 https，在系统浏览器里打开（pywebview 把 target=_blank 交给浏览器），卡片上写着要去的网站。
  图片只从我们自己的服务器读（不加载广告商的图片、脚本），服务器回来的文字都只当纯文字显示
- 计数：每条的展示、点击、关掉次数按天累加进匿名统计的使用情况（telemetry.add_activity 的 promo），跟日活一起发；
  没开匿名统计不记（页面上的脚本在 base.html）

promo.json 的格式（tools/promo.py 生成）：
    {"v": 1, "items": [{"id": "uu_2612", "slots": ["side", "card"], "image": "uu_2612.webp", "sha256": "…64 位…",
                        "sponsor": "某某加速器", "title": "最多 20 个字", "text": "最多 40 个字，可以没有",
                        "link": "https://…", "tag": "广告", "from": "2026-12-10", "until": "2026-12-31",
                        "versions": ">=0.8.2", "weight": 1}]}
- id：[a-z][a-z0-9_]{0,23}（匿名统计按它计数）；slots：side / card，至少一个；image：同一个文件夹里的文件名（png / jpg / webp）
- sponsor：赞助商的名字（读屏软件念、鼠标指上去看到）；title、text：card 用；tag：广告 / 赞助 / 推荐，没写是"广告"
- from、until、versions、weight 都可以没有；格式不对的那一条去掉，不影响别的

测试时用环境变量 EVO_PROMO_URL 换成本机的测试地址。规则见 docs/面板.md"赞助位"、docs/底座.md"赞助位"。
用法：python code/promo_data.py   → 读一次并打印每个位置现在会显示什么
"""

import hashlib
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from urllib.parse import urljoin, urlparse

import app_settings
import net_route
import notice_check
import single_flight
import storage
from paths import DB_PATH

URL = os.environ.get("EVO_PROMO_URL", "https://dl.evotracker.cn/promo/promo.json")
CACHE_DIR = DB_PATH.parent / "promo"
LIST_PATH = CACHE_DIR / "promo.json"  # {"fetched": 读的时间（秒）, "data": 读到的原样}
CLOSED_KEY = "promo_closed"  # 设置里：{id: 总览页卡片关到什么时候（秒）}
TIMEOUT = 10
FRESH = 30 * 60  # 秒：这么久以内读过就不重读
FORMAT = 1
MAX_LIST = 64 * 1024
MAX_IMAGE = 512 * 1024
MAX_ITEMS = 10
CLOSE_DAYS = 7  # 总览页卡片点 × 以后几天不再显示（用户 12-03 定的；侧边栏小卡常驻，不能关）
CLOSABLE = ("card",)  # 能关的位置
SLOTS = ("side", "card")
TAGS = ("广告", "赞助", "推荐")
TITLE_MAX, TEXT_MAX, SPONSOR_MAX, LINK_MAX = 20, 40, 30, 500
ID_RE = re.compile(r"[a-z][a-z0-9_]{0,23}")
IMAGE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,60}\.(png|jpg|jpeg|webp)")
SHA_RE = re.compile(r"[0-9a-f]{64}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
CACHED_RE = re.compile(r"[0-9a-f]{64}\.(png|jpg|webp)")  # 存下来的图片：SHA-256 + 扩展名（jpeg 存成 jpg）
_lock = threading.Lock()


def enabled():
    """和"自动检查新版本"共用开关：开着时才联网、才显示。"""
    return app_settings.get("update_auto") is True


# ---------- 检查格式 ----------

def _text(value, limit):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def safe_link(url):
    """链接：只认 https、有网站名、不带用户名密码，不太长；不对返回 None（这一条不显示）。"""
    if not isinstance(url, str) or len(url) > LINK_MAX or any(c.isspace() for c in url):
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return None
    return url


def domain(url):
    """卡片上写的"要去的网站"：去掉开头的 www.。"""
    host = urlparse(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


def _date(value):
    return value if isinstance(value, str) and DATE_RE.fullmatch(value) else None


def clean_item(raw):
    """清单里的一条 → 整理好的 dict；格式不对返回 None。"""
    if not isinstance(raw, dict):
        return None
    pid, image, sha = raw.get("id"), raw.get("image"), raw.get("sha256")
    if not (isinstance(pid, str) and ID_RE.fullmatch(pid)):
        return None
    if not (isinstance(image, str) and IMAGE_RE.fullmatch(image)) or not (isinstance(sha, str) and SHA_RE.fullmatch(sha)):
        return None
    slots = raw.get("slots")
    slots = [s for s in SLOTS if isinstance(slots, list) and s in slots]
    link = safe_link(raw.get("link"))
    sponsor = _text(raw.get("sponsor"), SPONSOR_MAX)
    if not slots or not link or not sponsor:
        return None
    tag = raw.get("tag", "广告")
    weight = raw.get("weight", 1)
    versions = raw.get("versions")
    if tag not in TAGS or isinstance(weight, bool) or not isinstance(weight, int) or not 1 <= weight <= 100:
        return None
    if versions is not None and notice_check.versions_ok(versions) is None:
        return None
    start, until = raw.get("from"), raw.get("until")
    if (start is not None and not _date(start)) or (until is not None and not _date(until)):
        return None
    ext = image.rsplit(".", 1)[1].replace("jpeg", "jpg")
    return {"id": pid, "slots": slots, "image": image, "sha256": sha, "file": f"{sha}.{ext}", "sponsor": sponsor,
            "title": _text(raw.get("title"), TITLE_MAX), "text": _text(raw.get("text"), TEXT_MAX), "link": link,
            "domain": domain(link), "tag": tag, "from": start, "until": until, "versions": versions, "weight": weight}


def clean(data):
    """promo.json → [整理好的每一条]（id 重复的只留第一条）；整个不像样返回 None。"""
    if not isinstance(data, dict) or data.get("v") != FORMAT or not isinstance(data.get("items"), list):
        return None
    items, seen = [], set()
    for raw in data["items"][:MAX_ITEMS]:
        item = clean_item(raw)
        if item and item["id"] not in seen:
            seen.add(item["id"])
            items.append(item)
    return items


# ---------- 下载和存放 ----------

def cached():
    """存着的 {"fetched", "items"}；没有、坏了返回 None。"""
    try:
        saved = json.loads(LIST_PATH.read_text(encoding="utf-8"))
        fetched = float(saved["fetched"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    items = clean(saved.get("data"))
    return {"fetched": fetched, "items": items} if items is not None else None


def forget():
    """清单撤下了（404）：删掉存着的清单和所有图片。"""
    for path in CACHE_DIR.glob("*"):
        if path.is_file() and (path == LIST_PATH or CACHED_RE.fullmatch(path.name)):
            path.unlink(missing_ok=True)


class Missing(Exception):
    """线上没有 promo.json（404）：还没放过赞助，或者撤下了。"""


def _get(url, limit):
    request = urllib.request.Request(url, headers={"User-Agent": f"Evo/{storage.APP_VERSION}", "Cache-Control": "no-cache"})
    try:
        with net_route.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read(limit + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise Missing() from e
        raise
    if len(body) > limit:
        raise ValueError("太大")
    return body


def _fetch_images(items):
    """把还没存的图片下载下来，核对 SHA-256 才存。返回没下成的条数。"""
    failed = 0
    for item in items:
        target = CACHE_DIR / item["file"]
        if target.is_file():
            continue
        try:
            body = _get(urljoin(URL, item["image"]), MAX_IMAGE)
        except (Missing, ValueError, OSError):
            failed += 1
            continue
        if hashlib.sha256(body).hexdigest() != item["sha256"]:
            failed += 1
            continue
        single_flight.save_bytes(target, body)
    return failed


def _prune(items):
    """删掉清单里已经没有的图片。"""
    keep = {item["file"] for item in items}
    for path in CACHE_DIR.glob("*"):
        if path.is_file() and CACHED_RE.fullmatch(path.name) and path.name not in keep:
            path.unlink(missing_ok=True)


def refresh(force=False, now=None):
    """打开页面以后页面上的脚本调用：读清单、下载新图片。开关关着时不联网。
    返回 {"ok": 这次读到没有（没到时间不重读也算）, "off", "missing": 线上没有清单, "error": 没读到的原因, "items": 几条, "failed": 几张图没下成}。"""
    now = time.time() if now is None else now
    result = {"ok": False, "off": False, "missing": False, "error": None, "items": 0, "failed": 0}
    if not enabled():
        return {**result, "off": True}
    if not _lock.acquire(blocking=False):  # 别的页面正在读：这次不读（每打开一页都会来问）
        return {**result, "ok": True}
    try:
        saved = cached()
        if saved and not force and 0 <= now - saved["fetched"] < FRESH:
            return {**result, "ok": True, "items": len(saved["items"])}
        try:
            raw = json.loads(_get(URL, MAX_LIST).decode("utf-8"))
            items = clean(raw)
            if items is None:
                raise ValueError("格式不对")
        except Missing:
            forget()
            return {**result, "missing": True}
        except urllib.error.HTTPError as e:
            return {**result, "error": f"服务器回了 HTTP {e.code}"}
        except (ValueError, UnicodeDecodeError):
            return {**result, "error": "文件的格式不对"}
        except OSError as e:
            return {**result, "error": f"连不上（{net_route.describe(e)}）"}
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        failed = _fetch_images(items)
        _prune(items)
        single_flight.save_json(LIST_PATH, {"fetched": now, "data": raw})
        return {**result, "ok": True, "items": len(items), "failed": failed}
    finally:
        _lock.release()


# ---------- 挑哪一条显示、关掉 ----------

def _closed(now):
    value = app_settings.get(CLOSED_KEY)
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, (int, float)) and v > now}


def close(pid, now=None):
    """玩家点了总览页卡片的 ×：这一条在总览页 CLOSE_DAYS 天里不再显示（侧边栏小卡常驻，不受影响）。id 不像样返回 False。"""
    if not (isinstance(pid, str) and ID_RE.fullmatch(pid)):
        return False
    now = time.time() if now is None else now
    closed = _closed(now)
    closed[pid] = now + CLOSE_DAYS * 86400
    app_settings.set_value(CLOSED_KEY, dict(sorted(closed.items(), key=lambda kv: kv[1])[-50:]))
    return True


def candidates(slot, now=None, today=None):
    """这个位置现在能显示的几条（图片已经下载好、在日期范围里、版本对得上；总览页的还要没被关掉）。开关关着时是空的。"""
    if slot not in SLOTS or not enabled():
        return []
    saved = cached()
    if not saved:
        return []
    now = time.time() if now is None else now
    today = today or datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    closed = _closed(now) if slot in CLOSABLE else {}
    out = []
    for item in saved["items"]:
        if slot not in item["slots"] or item["id"] in closed:
            continue
        if (item["from"] and today < item["from"]) or (item["until"] and today > item["until"]):
            continue
        if item["versions"] is not None and not notice_check.versions_ok(item["versions"]):
            continue
        if (CACHE_DIR / item["file"]).is_file():
            out.append(item)
    return out


def pick(slot, now=None, today=None, rng=random):
    """这个位置这一次显示哪一条（几条时按 weight 随机）；没有返回 None。"""
    items = candidates(slot, now=now, today=today)
    if not items:
        return None
    return rng.choices(items, weights=[i["weight"] for i in items])[0]


def image_path(name):
    """面板发图片用：只发存下来的图片（文件名是 SHA-256 + 扩展名），别的返回 None。"""
    if not isinstance(name, str) or not CACHED_RE.fullmatch(name):
        return None
    path = CACHE_DIR / name
    return path if path.is_file() else None


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print(refresh(force=True))
    for where in SLOTS:
        chosen = candidates(where)
        print(f"{where}：", "、".join(f"{i['id']}（{i['sponsor']}）" for i in chosen) or "没有")
