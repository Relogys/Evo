"""账户页（/account，2026-12-01 账户系统第一版，界面照用户点过头的样子图）。
从侧边栏的账户块进来（_side.html 的菜单里"账户设置"）。三块：账户（邮箱验证码登录、昵称、换邮箱、退出、注销）、
云备份（立即备份、从云端恢复）、游戏账号（原来设置页的"账号"一栏挪过来，加"打开 Evo 时先看"）；加换头像的弹窗。

- 登录、改账户调 account.py，备份、恢复调 cloud_backup.py；都回 JSON，页面上的脚本把结果写在那一行下面（account.html）
- 头像（用户定的：只存在本机、不上传云端）：settings.json 的 avatar = {"kind", "value", "color"}：
  kind 是 letter（昵称的第一个字，默认）、legend（传奇头像，value 是 config/legends.json 的编号）、rank（段位徽章，value 是段位）、
  photo（自己的图片，存在数据库旁边的 avatar.png，256×256）。color 只对 letter、legend 有用（AVATAR_COLORS 里的一个）
- 游戏账号的展示名、合并拆开、删除是 panel_game_accounts.py 里的那几个路由（/accounts/...），做完跳回这一页
- panel_app 在启动时把它要用的两样东西交给这里：game_accounts（现在的游戏账号列表）、db_name（数据库文件名，展示名按它分开存）
"""

import json
import threading
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, send_file, url_for

import account
import app_settings
import cloud_backup
import match_sync
import screenshots
from account import AccountError
from paths import CONFIG_DIR, DB_PATH, PANEL_DIR

bp = Blueprint("account", __name__)

AVATAR_KEY = "avatar"
PHOTO_PATH = DB_PATH.parent / "avatar.png"
PHOTO_SIZE = 256
MAX_PHOTO = 8 * 1024 * 1024
AVATAR_COLORS = (("red", "红"), ("orange", "橙"), ("yellow", "黄"), ("green", "绿"), ("teal", "青"),
                 ("blue", "蓝"), ("purple", "紫"), ("pink", "粉"), ("gray", "灰"))
RANKS = (("predator", "猎杀者"), ("master", "大师"), ("diamond", "钻石"), ("platinum", "铂金"),
         ("gold", "黄金"), ("silver", "白银"), ("bronze", "青铜"))

game_accounts = lambda: []  # noqa: E731  panel_app 设：[{id, name, display_name, games, last_text, names, name_stats, confirmed}]
db_name = lambda: DB_PATH.name  # noqa: E731  panel_app 设：现在用的数据库文件名
match_total = lambda: 0  # noqa: E731  panel_app 设：这台电脑上一共几局（"从云端恢复"的弹窗里说会换掉几局）


def _legends():
    """传奇头像：[(编号, 中文名)]，只要 panel/static/legends/ 里有图标的。"""
    try:
        legends = json.loads((CONFIG_DIR / "legends.json").read_text(encoding="utf-8"))["legends"]
    except (OSError, ValueError, KeyError):
        return []
    folder = PANEL_DIR / "static" / "legends"
    return sorted(((key, info.get("zh") or key) for key, info in legends.items() if (folder / f"{key}.svg").is_file()),
                  key=lambda x: x[0])


LEGENDS = _legends()


def avatar_choice():
    """存着的头像设置（不对的当作默认）：{"kind", "value", "color"}。"""
    saved = app_settings.get(AVATAR_KEY)
    saved = saved if isinstance(saved, dict) else {}
    kind, value = saved.get("kind"), saved.get("value")
    color = saved.get("color") if saved.get("color") in dict(AVATAR_COLORS) else "red"
    if kind == "legend" and value in dict(LEGENDS):
        return {"kind": kind, "value": value, "color": color}
    if kind == "rank" and value in dict(RANKS):
        return {"kind": kind, "value": value, "color": color}
    if kind == "photo" and PHOTO_PATH.is_file():
        return {"kind": kind, "value": None, "color": color}
    return {"kind": "letter", "value": None, "color": color}


def me_view():
    """侧边栏、菜单、账户页都要的"我"：没登录是 None；登录了 {id, nickname, email, masked, initial, avatar}。不联网。"""
    me = account.state()
    if me is None:
        return None
    nickname = me["nickname"] or "玩家"
    avatar = avatar_choice()
    if avatar["kind"] == "photo":
        avatar["src"] = url_for("account.photo", v=int(PHOTO_PATH.stat().st_mtime))
    return {**me, "nickname": nickname, "masked": account.mask(me["email"]), "initial": nickname[0], "avatar": avatar}


def _ok(text="", **extra):
    return jsonify({"ok": True, "text": text, **extra})


def _fail(e, status=400):
    return jsonify({"ok": False, "text": str(e), "error": str(e), "code": getattr(e, "code", None)}), status


def _wants_json():
    return request.headers.get("X-Evo-Fetch") == "1"


def _nickname_hint():
    """第一次登录时建议的昵称：打得最多的那个游戏账号的名字（展示名）。"""
    accounts = game_accounts()
    best = max(accounts, key=lambda a: a.get("games") or 0, default=None)
    return best["display_name"] if best else ""


def _when(iso):
    """上次备份的时间：今天 18:07 / 昨天 18:07 / 11-30 18:07。"""
    try:
        moment = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    if moment.date() == date.today():
        return f"今天 {moment:%H:%M}"
    if moment.date() == date.today() - timedelta(days=1):
        return f"昨天 {moment:%H:%M}"
    return f"{moment:%m-%d %H:%M}"


@bp.route("/account")
def page():
    view = default_view_for(db_name())
    backup = cloud_backup.last()
    me = me_view()
    wait = account.nick_next() if me else None  # 昵称 30 天只能改一次（2026-12-05）：还没到时间时写哪天能再改
    return render_template("account.html", me=me, accounts=game_accounts(), backup=backup,
                           nick_wait=account.nick_time_text(wait) if wait else None,
                           backup_text=_when(backup.get("at")) if backup else None,
                           match_sync_enabled=bool(me and match_sync.enabled(me["id"])),
                           match_sync_text=_when(match_sync.status(me["id"])) if me else None,
                           default_view=str(view) if view is not None else "recent",
                           legends=LEGENDS, ranks=RANKS, colors=AVATAR_COLORS,
                           has_photo=PHOTO_PATH.is_file(),
                           photo_version=int(PHOTO_PATH.stat().st_mtime) if PHOTO_PATH.is_file() else 0,
                           total=match_total() if me else 0,
                           keep_shots=screenshots.keep_all() or screenshots.in_project())


@bp.post("/account/match-sync")
def phone_sync():
    me = account.state()
    if not me:
        return _fail(AccountError("请先登录 Evo 账户", code="signed_out"), 401)
    value = request.form.get("enabled")
    if value not in ("1", "0"):
        abort(400)
    app_settings.set_value(match_sync.SETTING, me["id"] if value == "1" else None)
    return _ok("已开启手机战绩同步" if value == "1" else "已暂停这台电脑上传战绩")


# ---------- 登录 ----------

@bp.post("/account/code")
def send_code():
    try:
        return _ok(wait=account.send_code(request.form.get("email", "")))
    except AccountError as e:
        return _fail(e)


@bp.post("/account/login")
def login():
    try:
        me = account.login(request.form.get("email", ""), request.form.get("code", ""), nickname=_nickname_hint())
    except AccountError as e:
        return _fail(e)
    flash(f"已登录：{me['nickname']}。Evo 开着、没在打游戏的时候会自动把战绩备份到云端", "ok")
    return _ok(f"已登录：{me['nickname']}")


@bp.post("/account/refresh")
def refresh():
    """账户页打开以后在后台核对一次：在别的电脑上改过昵称、邮箱，或者在别处注销了，页面重新打开。"""
    before = (account.state(), account.nick_next())
    after = account.refresh()
    return _ok(changed=before != (after, account.nick_next()))


@bp.post("/account/logout")
def logout():
    account.logout()
    flash("已退出登录。云端的备份还在，再登录就回来", "ok")
    if _wants_json():
        return _ok("已退出登录")
    return redirect(url_for("account.page"))


@bp.post("/account/delete")
def delete():
    try:
        n = account.delete_account()
    except AccountError as e:
        return _fail(e)
    app_settings.set_value(cloud_backup.LAST_KEY, None)
    text = f"账户已注销，云端的 {n} 份备份也删了。这台电脑上的战绩不受影响" if n else "账户已注销。这台电脑上的战绩不受影响"
    flash(text, "ok")
    return _ok(text)


# ---------- 改账户 ----------

@bp.post("/account/nickname")
def nickname():
    """改昵称（账户页：2026-12-05 起 30 天只能改一次，所以不再改了就存，点"保存"、确认以后才发；没到时间服务器回 nickname_wait）。"""
    try:
        me = account.set_nickname(request.form.get("nickname", ""))
    except AccountError as e:
        if _wants_json():
            return _fail(e)
        flash(f"没保存：{e}", "error")
        return redirect(url_for("account.page"))
    if _wants_json():
        return _ok(f"已保存：{me['nickname']}", reload=True)
    return redirect(url_for("account.page"))


@bp.post("/account/email/code")
def email_code():
    try:
        return _ok(wait=account.email_code(request.form.get("email", "")))
    except AccountError as e:
        return _fail(e)


@bp.post("/account/email")
def change_email():
    try:
        me = account.change_email(request.form.get("email", ""), request.form.get("code", ""))
    except AccountError as e:
        return _fail(e)
    flash(f"邮箱已换成 {account.mask(me['email'])}", "ok")
    return _ok(f"邮箱已换成 {account.mask(me['email'])}")


# ---------- 头像 ----------

@bp.post("/account/avatar")
def set_avatar():
    """换头像：kind + value（点一个就换好）；color 只改颜色。"""
    now = avatar_choice()
    kind, value, color = request.form.get("kind"), request.form.get("value"), request.form.get("color")
    if color is not None:
        if color not in dict(AVATAR_COLORS):
            abort(400)
        now["color"] = color
    if kind is not None:
        if kind == "letter":
            now.update(kind="letter", value=None)
        elif kind == "legend" and value in dict(LEGENDS):
            now.update(kind="legend", value=value)
        elif kind == "rank" and value in dict(RANKS):
            now.update(kind="rank", value=value)
        elif kind == "photo" and PHOTO_PATH.is_file():
            now.update(kind="photo", value=None)
        else:
            abort(400)
    app_settings.set_value(AVATAR_KEY, now)
    return _ok("已换好")


@bp.post("/account/avatar/photo")
def upload_photo():
    """自己的图片：从中间裁成正方形、缩到 256×256，存成数据库旁边的 avatar.png（只在这台电脑上，不上传）。"""
    file = request.files.get("photo")
    data = file.read(MAX_PHOTO + 1) if file else b""
    if not data:
        return _fail(AccountError("没选图片"))
    if len(data) > MAX_PHOTO:
        return _fail(AccountError("图片太大了（最大 8 MB）"))
    import cv2  # 用到时才加载：面板平时不加载识别用的库（轻量，tests/test_light.py 查这个）
    import numpy as np

    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return _fail(AccountError("读不出这张图片（支持 PNG、JPG、BMP、WEBP）"))
    h, w = image.shape[:2]
    side = min(h, w)
    top, left = (h - side) // 2, (w - side) // 2
    square = cv2.resize(image[top:top + side, left:left + side], (PHOTO_SIZE, PHOTO_SIZE), interpolation=cv2.INTER_AREA)
    ok, png = cv2.imencode(".png", square)
    if not ok:
        return _fail(AccountError("图片存不下来"))
    PHOTO_PATH.parent.mkdir(parents=True, exist_ok=True)
    PHOTO_PATH.write_bytes(png.tobytes())
    app_settings.set_value(AVATAR_KEY, {**avatar_choice(), "kind": "photo", "value": None})
    return _ok("已换好")


@bp.route("/account/avatar.png")
def photo():
    if not PHOTO_PATH.is_file():
        abort(404)
    return send_file(PHOTO_PATH, mimetype="image/png", max_age=0)


# ---------- 云备份 ----------

def _size(n):
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{max(1, n // 1024)} KB"


@bp.post("/account/backup")
def backup():
    try:
        result = cloud_backup.backup_now(force=True)
    except AccountError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001  打包、读数据库出的错：写在按钮旁边
        return _fail(AccountError(f"没备份上（{e}）"))
    if result is None:
        return _fail(AccountError("还没登录"))
    flash(f"已备份到云端：{result['matches']} 局，{_size(result['size'])}", "ok")
    return _ok(f"已备份：{result['matches']} 局，{_size(result['size'])}")


@bp.route("/account/backups")
def backups():
    try:
        items = cloud_backup.list_backups()
    except AccountError as e:
        return _fail(e)
    return _ok(backups=[{**b, "size_text": _size(b.get("size") or 0)} for b in items])


_restoring = threading.Lock()


@bp.post("/account/restore")
def restore():
    if not _restoring.acquire(blocking=False):
        return _fail(AccountError("正在恢复，等一下"))
    try:
        done = cloud_backup.restore(request.form.get("device", ""), request.form.get("day", ""))
    except AccountError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(AccountError(f"没恢复成（{e}）"))
    finally:
        _restoring.release()
    text = f"已从云端恢复 {done['matches']} 局。这台电脑原来的数据库另存在 {done['saved']}"
    flash(text, "ok")
    return _ok(text)


@bp.post("/account/merge")
def merge():
    """"从云端恢复"弹窗的"合并进来"（2026-12-01 用户要的）：那一份里这台电脑没有的局加进来，已有的不动（cloud_backup.merge）。"""
    if not _restoring.acquire(blocking=False):
        return _fail(AccountError("正在合并，等一下"))
    try:
        done = cloud_backup.merge(request.form.get("device", ""), request.form.get("day", ""))
    except AccountError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(AccountError(f"没合并成（{e}）"))
    finally:
        _restoring.release()
    also = "".join(f"、{n} {what}" for n, what in (
        (done["lobby"], "次大厅段位"), (done["seasons"], "条赛季数据"), (done["packs"], "次开箱记录")) if n)
    text = (f"已合并：加进来 {done['matches']} 局{also}；这台电脑原来有的没动。合并前的数据库另存在 {done['saved']}"
            if done["matches"] or also else "这份备份里的记录这台电脑都有了，没有要加的")
    flash(text, "ok")
    return _ok(text)


# ---------- 游戏账号 ----------

@bp.post("/account/default-view")
def default_view():
    """"打开 Evo 时先看"：recent（最近玩过的，默认）、all（全部游戏账号）或游戏账号编号。按数据库文件名分开存。"""
    choice = request.form.get("view", "recent")
    ids = {str(a["id"]) for a in game_accounts() if a.get("confirmed")}
    if choice not in ("recent", "all") and choice not in ids:
        return _fail(AccountError("没保存：这个游戏账号不存在"))
    everything = app_settings.get(cloud_backup.DEFAULT_VIEW_KEY, {})
    everything = dict(everything) if isinstance(everything, dict) else {}
    if choice == "recent":
        everything.pop(db_name(), None)
    else:
        everything[db_name()] = choice if choice == "all" else int(choice)
    app_settings.set_value(cloud_backup.DEFAULT_VIEW_KEY, everything)
    return _ok("已保存")


def default_view_for(db):
    """panel_common.account_view 用：这个数据库"打开 Evo 时先看"哪个（"all"、账号编号；None = 最近玩过的）。"""
    everything = app_settings.get(cloud_backup.DEFAULT_VIEW_KEY, {})
    return everything.get(db) if isinstance(everything, dict) else None
