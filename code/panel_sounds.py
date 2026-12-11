"""设置页"提示音"一栏：开关、换音效包、音量、换成自己的声音文件、试听。2026-12-10 从 panel_app.py 拆出来（地址不变）。
每一声什么时候响见 live_collect.SoundCues，声音文件见 sounds.py。
"""

from flask import Blueprint, abort, flash, jsonify, redirect, request, session, url_for

import app_settings
import sounds

bp = Blueprint("sounds", __name__)


SOUND_WHEN = {  # 设置页"提示音"一栏：每一声什么时候响（规则见 live_collect.SoundCues）
    "match_end": "小队打完了（淘汰画面、冠军、右下角出现\"返回大厅\"），提醒你去总结页",
    "summary": "Evo 读到了名次、击杀和伤害，可以离开了",
    "xp": "经验值页的数字停下来、Evo 读到了 RP，可以离开了",
}


def sound_view():
    """设置页"提示音"一栏：声音包、音量、三声（自己的文件选了哪个、上次选文件没成功的原因）。"""
    custom = sounds.custom_files()
    failed = session.pop("sound_failed", None)
    return {
        "packs": sounds.packs(),
        "pack": sounds.pack(),
        "default_name": next((one["name"] for one in sounds.packs() if one["key"] == sounds.DEFAULT_PACK), "声音"),
        "custom": sounds.CUSTOM,
        "volume": sounds.volume(),
        "volume_range": (sounds.VOLUME_MIN, sounds.VOLUME_MAX, sounds.VOLUME_STEP),
        "max_seconds": sounds.MAX_SECONDS,
        "list": [{"key": key, "label": label, "when": SOUND_WHEN[key], "file": custom.get(key),
                  "failed": failed["error"] if failed and failed.get("name") == key else None}
                 for key, label in sounds.SOUNDS.items()],
    }


def back_to_sounds():
    return redirect(url_for("settings.page") + "#h-sounds")


@bp.post("/settings/sounds")
def sounds_setting():
    """"提示音"开关（默认开）。记录程序每次要响时看一眼，所以马上生效。"""
    on = request.form.get("on") == "1"
    app_settings.set_value(sounds.SETTING_KEY, on)
    flash("已开启提示音：对局结束、总结页读完了、经验值页读完了各响一声。" if on
          else "已关闭提示音。", "ok")
    return redirect(url_for("settings.page"))


@bp.post("/settings/sound-pack")
def sound_pack():
    """换声音包（三声一起换）。页面上选了就提交，回到"提示音"这一栏（换成"自己的文件"时下面出现选文件的按钮）。"""
    try:
        sounds.set_pack(request.form.get("pack"))
    except ValueError:
        abort(400)
    return back_to_sounds()


@bp.post("/settings/sound-volume")
def sound_volume():
    """音量滑块：松手时页面用脚本提交（不刷新页面），回答存下的值；没有脚本时回到设置页。"""
    try:
        value = sounds.set_volume(request.form.get("volume", ""))
    except ValueError:
        abort(400)
    if request.headers.get("X-Evo-Fetch") == "1":
        return jsonify({"ok": True, "volume": value})
    return back_to_sounds()


@bp.post("/settings/sound-file")
def sound_file():
    """"自己的文件"里某一声的"选择文件…"：窗口已经把选的文件转成 WAV（settings.html），这里核对、存进数据文件夹。
    页面用脚本提交：回答成功没有、不成功的原因（显示在这一行下面）；没有脚本时回到设置页，原因同样写在这一行下面。"""
    name = request.form.get("name")
    upload = request.files.get("file")
    if name not in sounds.SOUNDS or upload is None:
        abort(400)
    try:
        sounds.save_custom(name, upload.read(sounds.MAX_BYTES + 1), request.form.get("filename"))
        error = None
    except sounds.SoundFileError as e:
        error = str(e)
    if request.headers.get("X-Evo-Fetch") == "1":
        return jsonify({"ok": error is None, "error": error})
    if error:
        session["sound_failed"] = {"name": name, "error": error}
    return back_to_sounds()


@bp.post("/settings/sound-file/clear")
def sound_file_clear():
    """"恢复默认"：这一声不用自己的文件了，用回默认的那套。"""
    name = request.form.get("name")
    if name not in sounds.SOUNDS:
        abort(400)
    sounds.clear_custom(name)
    return back_to_sounds()


@bp.post("/settings/sound-preview")
def sound_preview():
    """设置页的"试听"：按现在的声音包和音量，不管开关，响一声。页面用脚本提交（不刷新页面），回答放出来没有；
    没有脚本时回到设置页。"""
    name = request.form.get("name")
    if name not in sounds.SOUNDS:
        abort(400)
    ok = sounds.preview(name)
    if request.headers.get("X-Evo-Fetch") == "1":
        return jsonify({"ok": ok})
    return back_to_sounds()
