"""Evo 窗口的「设置」页面（/settings，settings.html）和页面上大部分"改了就存"的开关。2026-12-10 从 panel_app.py 拆出来。
- 侧边栏自动收起、游戏画面比例、截屏方式、游戏语言、开机自启、桌面快捷方式
- 匿名统计、发送 / 保存日志、地图轮换、赛季倒计时、猎杀线、赞助（finance）
- 右边"关于 Evo"下面的鸣谢卡片：开发者、贡献者、官方合作、特别鸣谢
提示音在 panel_sounds.py，数据文件夹和截图在 panel_data.py，检查更新在 panel_update.py。规则见 docs/面板.md"设置页"。
"""

import json
import threading

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for

import app_settings
import autostart
import finance_data
import game_aspect
import game_lang
import game_window
import installed
import live_status
import map_rotation
import mirrorchyan
import panel_esports
import predator_line
import recorder  # game_window 本来就带上了它（找窗口），不多占内存
import screenshots
import seasons
import send_logs
import sounds
import storage
import telemetry
import update_check
import updater
from panel_common import autosave, back_to_page, db, db_path, screen_size, setting_saved, size_text
from panel_data import move_view
from panel_sounds import sound_view
from paths import CAPTURES_DIR, PANEL_DIR

bp = Blueprint("settings", __name__)


SOURCE_URL = "https://github.com/Evo-Apex/Evo"
FEEDBACK_URL = "https://qm.qq.com/q/6L2kTbmCWc"  # "意见反馈"：加 QQ 群（和 README、隐私政策里的是同一个群）
FEEDBACK_GROUP = "1128519951"
# 设置页右边"关于 Evo"下面的鸣谢卡片（2026-11-07 用户要求）：特别鸣谢（打赏的人）、开发者、官方合作（派圈助手）。
# 名单写在这里，不联网（用户决定）：有新的人打赏，改这里、下一个版本显示。开发者显示的名字由各自取，点了用浏览器打开 GitHub 主页
THANKS = ("伯乐相马", "司渊", "素语落", "翻书风", "Halisonc", "sHadoow", "没有小猫le", "espaL",
          "Super_BR", "RBLSummer", "KIKF", "葱烧鸡", "Komaeda307", "喵喵喵喵喵喵磷")  # 打赏的人（显示的名字，用户给的），按时间先后
DEVELOPERS = (  # 2026-12-03 用户定的：只留用户自己，学弟 wzx 和其他网友都按合并的 PR 数排进下面的贡献者
    {"name": "黄指导", "role": "作者", "login": "AugustHuangMX", "url": "https://github.com/AugustHuangMX"},  # 用户
)
CONTRIBUTORS_FILE = PANEL_DIR / "static" / "contributors.json"
AVATAR_DIR = PANEL_DIR / "static" / "avatars"  # 鸣谢卡片的 GitHub 头像，发版时 tools/contributors.py 下载好（96×96 的 PNG）
CONTRIB_TOP = 5  # 排行榜列几个人；其余合并过 PR 的人点"查看全部贡献者"展开成一排头像（2026-12-04 用户要的）


def github_avatar(login, folder=AVATAR_DIR):
    """鸣谢卡片上这个人的头像（static 下面的路径）；没有这张图时 None，页面上显示名字的第一个字。"""
    return f"avatars/{login}.png" if (folder / f"{login}.png").is_file() else None


def load_contributors(path=CONTRIBUTORS_FILE, avatars=AVATAR_DIR):
    """鸣谢卡片的"贡献者"（2026-12-03 用户要的）：GitHub 上合并过 PR 的人，按 PR 数排好。名单和头像是发版时 tools/contributors.py
    数好、打进安装包的，这里只读文件、不联网。返回 ({"login", "merged", "url", "avatar"}, ...)；没有文件、读不懂时是空的
    （不显示这一栏）。用户名只认 GitHub 允许的字母、数字、减号，主页地址、头像路径在这里拼，不用文件里写的。"""
    def valid(login):
        return isinstance(login, str) and 0 < len(login) <= 39 and login.isascii() and all(c.isalnum() or c == "-" for c in login)
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))["contributors"]
        return tuple({"login": r["login"], "merged": int(r["merged"]), "url": f"https://github.com/{r['login']}",
                      "avatar": github_avatar(r["login"], avatars)}
                     for r in rows if valid(r.get("login")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ()


CONTRIBUTORS = load_contributors()


# 鸣谢卡片"官方合作"里派圈助手后面的 APEX DATA TOOLBOX · 薄荷佬（2026-12-02 用户要的；合作时他同意的做法里写了
# "设置页鸣谢也加上他"）：点了用浏览器打开他的网站，地址和电竞页「训练赛积分」最底下的署名是同一个。叶子图标是 Evo 自己画的，没用他的 logo
DATA_PARTNER = {"name": "APEX DATA TOOLBOX", "author": "薄荷佬", "url": panel_esports.SCRIMS_POWERED_URL}


def sidebar_auto_seconds():
    value = app_settings.get("sidebar_auto_seconds", 0)
    return value if type(value) is int and 0 <= value <= 600 else 0


@bp.post("/settings/sidebar")
def sidebar_setting():
    try:
        seconds = int(request.form.get("seconds", ""))
    except ValueError:
        seconds = None
    if seconds is None or not 0 <= seconds <= 600:
        if autosave():
            return setting_saved("没保存：要填 0 到 600 之间的整数", error=True)
        abort(400)
    app_settings.set_value("sidebar_auto_seconds", seconds)
    if autosave():  # 脚本把新的秒数交给侧边栏（base.html 的 evoSetAutoSeconds），不用刷新页面
        return setting_saved("已保存" if seconds else "已保存：不自动收起", seconds=seconds)
    return redirect(url_for("settings.page"))


@bp.route("/settings")
def page():
    # 截图有几张、能删几张这里不数（截图多时要好几秒，整页都等着），页面打开后脚本再取 /settings/shots（_shots.html）
    size = screen_size()
    return render_template(
        "settings.html",
        resolution=f"{size[0]} × {size[1]}" if size else None,
        aspect=aspect_view(),
        capture=capture_view(),
        language=language_view(),
        move=move_view(),
        autostart={**autostart.status(), "blocked": autostart.unavailable(),
                   "failed": session.pop("autostart_failed", None)},
        sounds_on=sounds.enabled(),
        maps_on=map_rotation.enabled(),
        predator_on=predator_line.enabled(),
        season_cd_on=season_countdown_on(),
        sound=sound_view(),
        data_dir=db_path().parent,
        db_file=db_path().name,
        db_size=size_text(db_path().stat().st_size) if db_path().exists() else "0 KB",
        total=storage.query_matches(db(), limit=1)[1],
        review_count=storage.count_review(db()),
        captures_dir=CAPTURES_DIR / "live",
        keep_shots=app_settings.get(screenshots.KEEP_ALL_KEY, False) is True,
        shots_locked=screenshots.in_project(),  # 用源码运行：永远保留全部，开关和删除按钮都不能用
        version=storage.APP_VERSION,
        source_url=SOURCE_URL,
        feedback_url=FEEDBACK_URL,
        feedback_group=FEEDBACK_GROUP,
        thanks=THANKS,
        developers=[{**dev, "avatar": github_avatar(dev["login"])} for dev in DEVELOPERS],
        contributors=CONTRIBUTORS[:CONTRIB_TOP],
        more_contributors=CONTRIBUTORS[CONTRIB_TOP:],
        data_partner=DATA_PARTNER,
        update_auto=app_settings.get("update_auto") is True,
        stats_on=telemetry.consent() is True,
        last_check=app_settings.get("update_last_check"),
        newest=update_check.known_newer(),
        job=updater.state(update_check.known_newer()),
        update_channel=mirrorchyan.channel(),  # 更新渠道（国际 / 国内 Mirror酱），见 mirrorchyan.py
        cdk_set=mirrorchyan.cdk() is not None,  # 页面上只说填没填，不把 CDK 放进网页
        cdk_check=app_settings.get(mirrorchyan.CHECK_KEY),
        mirror_page=mirrorchyan.PAGE,
        mirror_notice_off=app_settings.get(mirrorchyan.NOTICE_KEY) is True,  # 点国内渠道时的说明点过"不再提示"
    )


def aspect_view():
    """设置页"游戏画面比例"：选了什么、自动检测出什么（见 game_aspect.py）。文件里没有能用的全屏分辨率时，
    记录程序看游戏画面认（结果写在日志里，这个页面不知道），这里只说会这样认。"""
    found, why = game_aspect.from_video_config()
    if found is None:
        why = f"{why}，{game_aspect.GUESS_HINT}（对局中左下角的传奇、大厅等画面）"
    return {"choice": game_aspect.choice(), "auto": game_aspect.AUTO, "options": list(game_aspect.CHOICES),
            "detected": game_aspect.name(found) if found else None, "why": why}


CAPTURE_NAMES = {game_window.CAPTURE_SCREEN: "截整个屏幕", game_window.CAPTURE_WINDOW: "只抓 Apex 的窗口"}


def capture_view():
    """设置页"截屏方式"（2026-12-02 用户定的，见 wgc_capture.GameCamera）：选了哪种；Windows 10 上只抓窗口有关不掉的黄框，
    不能选（recorder.window_capture_has_border，和录像一样），记录程序那时照样截整个屏幕，页面上也显示截整个屏幕。"""
    window_ok = not recorder.window_capture_has_border()
    choice = game_window.capture_choice() if window_ok else game_window.CAPTURE_SCREEN
    return {"choice": choice, "screen": game_window.CAPTURE_SCREEN, "window": game_window.CAPTURE_WINDOW,
            "window_ok": window_ok}


def language_view():
    """设置页"游戏语言"：选了什么、下拉框里有哪几种（还没做好的显示但不能选，见 game_lang.options）。"""
    options = [{"value": lang, "name": name, "ready": ready} for lang, name, ready in game_lang.options()]
    return {"choice": game_lang.choice(), "auto": game_lang.AUTO, "options": options,
            "pending": [o["name"] for o in options if not o["ready"]]}


@bp.post("/settings/game-aspect")
def game_aspect_setting():
    """"游戏画面比例"：自动检测 / 16:9 / 16:10 / 4:3 / 5:4 / 21:9（game_aspect.CHOICES）。记录程序每隔几秒看一眼设置，所以几秒内生效。"""
    value = request.form.get("aspect")
    if value != game_aspect.AUTO and value not in game_aspect.CHOICES:
        abort(400)
    app_settings.set_value(game_aspect.SETTING_KEY, value)
    if autosave():
        return setting_saved("已保存：正在记录的话，几秒内就按新的比例识别")
    picked = "自动检测" if value == game_aspect.AUTO else value
    flash(f"游戏画面比例已改成\"{picked}\"：正在记录的话，几秒内就按新的比例识别。", "ok")
    return redirect(url_for("settings.page"))


@bp.post("/settings/capture-method")
def capture_method_setting():
    """"截屏方式"：截整个屏幕 / 只抓 Apex 的窗口（game_window.CAPTURE_CHOICES）。记录程序每隔几秒看一眼设置，几秒内换过去。
    Windows 10 上只抓窗口不能选（页面上也是灰的）。"""
    value = request.form.get("method")
    if value not in game_window.CAPTURE_CHOICES:
        abort(400)
    if value == game_window.CAPTURE_WINDOW and recorder.window_capture_has_border():
        return setting_saved("没改：Windows 10 上只抓窗口时屏幕上会有一圈黄框（系统画的，关不掉）", error=True)
    app_settings.set_value(game_window.CAPTURE_KEY, value)
    if autosave():
        return setting_saved("已保存：正在记录的话，几秒内就换过去")
    flash(f"截屏方式已改成\"{CAPTURE_NAMES[value]}\"：正在记录的话，几秒内就换过去。", "ok")
    return redirect(url_for("settings.page"))


@bp.post("/settings/game-language")
def game_language_setting():
    """"游戏语言"：自动识别 / 某一种做好了的语言。记录程序每隔几秒看一眼设置，所以几秒内生效。"""
    value = request.form.get("language")
    if value != game_lang.AUTO and value not in game_lang.languages():
        abort(400)
    app_settings.set_value(game_lang.SETTING_KEY, value)
    if autosave():
        return setting_saved("已保存：正在记录的话，几秒内就按新的设置识别")
    picked = "自动识别" if value == game_lang.AUTO else game_lang.label(value)
    flash(f"游戏语言已改成\"{picked}\"：正在记录的话，几秒内就按新的设置识别。", "ok")
    return redirect(url_for("settings.page"))


@bp.post("/settings/autostart")
def autostart_setting():
    """"开机自动启动"：设置页的开关，和首页顶部提问的"开启"（next 回到原来的页面）。
    没开成 / 没关成：从设置页的开关点的，写在开关下面（inline）；从顶部提问点的，写在页面顶部。
    在设置页关掉也算推迟一次：15 天以内首页不来问。"""
    if autostart.unavailable():
        abort(400)
    on = request.form.get("on") == "1"
    ok = autostart.enable() if on else autostart.disable()
    if not on:
        autostart.snooze()
    if not ok:
        problem = autostart.FAILED_ON if on else autostart.FAILED_OFF
        if request.form.get("inline") == "1":
            session["autostart_failed"] = problem
        else:
            flash(problem, "error")
    elif on:
        flash("已开启开机自动启动：开机后 Evo 会在托盘里运行（不弹出窗口），打游戏时自动记录。", "ok")
    else:
        flash("开机时不会自动启动 Evo。需要时可以在\"设置\"里打开。", "ok")
    return back_to_page()


@bp.post("/settings/autostart/remind")
def autostart_remind():
    """首页提问的"15天之后提醒我"（when=later）和"永远不再提醒我"（when=never）。"""
    if autostart.unavailable():
        abort(400)
    when = request.form.get("when")
    if when == "later":
        autostart.snooze()
        flash(f"好的，{autostart.REMIND_DAYS} 天之后再提醒你。也可以随时在\"设置\"里打开开机自动启动。", "ok")
    elif when == "never":
        autostart.never_ask()
        flash("以后不再提醒。需要时可以在\"设置\"里打开开机自动启动。", "ok")
    else:
        abort(400)
    return back_to_page()


@bp.post("/installed/desktop-shortcut")
def desktop_shortcut():
    """刚原地变成安装版时页面顶部的提问：要不要在桌面加一个 Evo 的快捷方式（installed.py）。"""
    import logging

    yes = request.form.get("on") == "1"
    if installed.answer_desktop(logging.getLogger("evo").info, yes):
        if yes:
            flash("已在桌面加上 Evo 的快捷方式。", "ok")
    else:
        flash("没加上桌面快捷方式，可能被杀毒软件拦住了。可以从开始菜单打开 Evo。", "error")
    return back_to_page()


@bp.get("/settings/finance")
def finance_card():
    """设置页的「收支公示」卡片和明细弹窗（_finance.html，finance_data.py）：设置页先打开、卡片写着"正在读取…"，
    页面上的脚本再来取，按 id 换掉。开着"自动检查新版本"时读线上的；关着时只给存着的，?load=1（玩家点了"读取"）才联网。"""
    load = request.args.get("load") == "1"
    return render_template("_finance.html", finance=finance_data.view(
        finance_data.get(allowed=load or finance_data.enabled(), force=load)))


@bp.post("/settings/telemetry")
def telemetry_setting():
    """匿名统计：第一次打开时页面顶部的提问，和设置页的开关（next 回到原来的页面）。打开时马上在后台发一次。"""
    on = request.form.get("on") == "1"
    was = telemetry.consent()
    telemetry.set_consent(on)
    if on:
        threading.Thread(target=telemetry.send, name="telemetry-now", daemon=True).start()
        flash("已开启匿名统计：Evo 开着时每小时发送一次同意以后的新对局。谢谢你帮助改进 Evo！", "ok")
    elif was is None:
        flash("好的，不发送。以后可以在\"设置\"里打开。", "ok")
    else:
        flash("已关闭匿名统计，不会再发送任何数据。", "ok")
    return back_to_page()


@bp.post("/settings/telemetry/source")
def telemetry_source():
    """"你是从哪儿知道 Evo 的"：总览页顶部的问卷，点一个选项或者"跳过"（2026-11-30）。答案跟下一份日活一起发。"""
    if telemetry.consent() is True and telemetry.set_source(request.form.get("source")):
        if request.form.get("source") != telemetry.SKIPPED:
            flash("谢谢！", "ok")
    return back_to_page()


@bp.post("/telemetry/activity")
def telemetry_activity():
    """Evo 窗口里的页面在后台报的（base.html、看直播页的脚本，每分钟一次、离开页面时一次）：这一页在前台的秒数、
    是不是刚打开、看直播各平台播了几秒、跳到浏览器去哪个平台看了几次、赞助位的展示 / 点击 / 关掉次数。
    累加进本机，跟日活一起发（telemetry.add_activity）。
    没开匿名统计时什么都不记。"""
    def numbers(field):  # {平台: 数字}，只留看直播页认识的平台（config/watch.json）
        try:
            value = json.loads(request.form.get(field) or "{}")
        except ValueError:
            return None
        return {k: v for k, v in value.items() if k in live_status.PLATFORMS} if isinstance(value, dict) else None

    try:
        seconds = int(request.form.get("seconds") or 0)
    except ValueError:
        seconds = 0
    try:  # 赞助位每一条的 [侧边栏展示, 侧边栏点击, 总览页展示, 总览页点击, 关掉]（_promo.html；telemetry 查写法和范围）
        promo_counts = json.loads(request.form.get("promo") or "{}")
    except ValueError:
        promo_counts = None
    telemetry.add_activity(page=request.form.get("page"), seconds=seconds, opened=request.form.get("open") == "1",
                           live=numbers("live"), jump=numbers("jump"), promo=promo_counts)
    return "", 204


@bp.post("/settings/send-logs")
def send_logs_setting():
    """设置页「关于 Evo」→「发送日志」：玩家在弹窗里点了"发送"才来这里。打包发给开发者，回 JSON（短码或没发出去的原因；30 分钟内同内容重复发送自动复用短码不重传），见 send_logs.py。"""
    return jsonify(send_logs.send(request.form.get("note", "")))


@bp.post("/settings/save-logs")
def save_logs_setting():
    """设置页「关于 Evo」→「导出日志文件」：打包存到桌面、在资源管理器里选中它，不上传（EVOLogs-日期.zip，原子写入防覆盖）。"""
    result = send_logs.save(request.form.get("note", ""))
    if result["ok"]:
        send_logs.reveal(result["path"])
    return jsonify(result)


@bp.post("/settings/maps")
def maps_setting():
    """总览页的"当前地图"：卡片上问的那一次（"显示" / "不用了"，next 回到总览页），和设置页"常规"里的开关。
    打开以后才联网下载地图轮换（2026-10-28 用户决定先问）。"""
    on = request.form.get("on") == "1"
    app_settings.set_value(map_rotation.SETTING_KEY, on)
    flash("总览页会显示各模式现在的地图。" if on else "好的，总览页不显示地图，也不下载地图轮换。以后可以在\"设置\"里打开。", "ok")
    return back_to_page()


SEASON_CD_KEY = "show_season_countdown"  # 总览页的赛季倒计时：没有 / True = 显示（默认），False = 不显示（2026-12-03 用户要的开关）


def season_countdown_on():
    """总览页显示不显示赛季倒计时：默认显示（纯离线，不用先问），设置页"常规"里关了才不显示。"""
    return app_settings.get(SEASON_CD_KEY) is not False


def season_countdown():
    """_season_countdown.html 用：开着时是 seasons.countdown_card() 的结果（当前赛季没配结束时间时也是 None），关着时 None。"""
    return seasons.countdown_card() if season_countdown_on() else None


@bp.post("/settings/season-countdown")
def season_countdown_setting():
    """设置页"常规"里的"总览页显示赛季倒计时"（2026-12-03 用户要的，和猎杀线一样的开关；纯离线，默认开）。"""
    on = request.form.get("on") == "1"
    app_settings.set_value(SEASON_CD_KEY, on)
    flash("总览页会显示赛季倒计时。" if on else "好的，总览页不显示赛季倒计时。以后可以在\"设置\"里打开。", "ok")
    return back_to_page()


@bp.post("/settings/predator")
def predator_setting():
    """总览页的"猎杀线"：卡片上问的那一次（"显示" / "不用了"，next 回到总览页），和设置页"常规"里的开关。
    打开以后才联网下载猎杀线，所有账号都显示（没问过时只有钻石以上的账号出现卡片，见 predator_line.py）。"""
    on = request.form.get("on") == "1"
    app_settings.set_value(predator_line.SETTING_KEY, on)
    flash("总览页会显示猎杀线。" if on else "好的，总览页不显示猎杀线，也不下载。以后可以在\"设置\"里打开。", "ok")
    return back_to_page()
