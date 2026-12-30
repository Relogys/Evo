"""设置页"数据"一节的路由：搬数据文件夹、截图占用和清理、打开文件夹、清空战绩、导出 CSV、扫码把战绩传到手机，
以及新装的 Evo 找到以前的战绩时顶部那个提问。2026-12-10 从 panel_app.py 拆出来（地址不变）。
"""

import base64
import io
import logging
import os
import threading
from datetime import date, datetime

from flask import Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, session, url_for

import app_settings
import app_shell
import data_move
import old_data
import paths
import phone_transfer
import screenshots
import storage
from panel_common import back_to_page, db, db_path, size_text, switch_saved
from paths import CAPTURES_DIR

bp = Blueprint("data", __name__)


def move_view():
    """设置页"战绩数据"一栏的"更改位置"（data_move.py）：能不能改、上次检查的结果（检查后回到这一页时显示）。"""
    import panel_recordings

    checked = session.pop("move_check", None)
    auto = data_move.auto_target()
    return {"blocked": data_move.blocker(), "check": checked, "name": paths.DATA_NAME,
            "videos": panel_recordings.has_videos(paths.DATA_DIR / "recordings"),
            "legacy": paths.DATA_SOURCE == "legacy", "auto_target": str(auto) if auto else None,
            "auto_failed": app_settings.get(data_move.AUTO_FAILED_KEY)}


@bp.post("/data/check")
def check_data_move():
    """"更改位置"选好文件夹后："下一步"：检查能不能搬（data_move.check），回到设置页显示结果和"开始搬"按钮。"""
    session["move_check"] = data_move.check(request.form.get("folder", ""))
    return redirect(url_for("settings.page") + "#data-move")


@bp.post("/data/move")
def start_data_move():
    """"开始搬"或"改用那份数据"：在后台搬，顶部显示进度；搬好后 Evo 自己重新打开（data_move.start）。"""
    try:
        data_move.start(request.form.get("folder", ""), use_existing=request.form.get("use_existing") == "1")
    except data_move.MoveError as e:
        flash(f"没开始搬：{e}", "error")
        return redirect(url_for("settings.page") + "#data-move")
    return back_to_page()


@bp.post("/data/dismiss")
def dismiss_data_move():
    """搬失败的提示上点了"知道了"。"""
    data_move.dismiss()
    return back_to_page()


@bp.get("/data/progress")
def data_move_progress():
    """页面每半秒问一次搬的进度（base.html 里的脚本）；阶段变了，页面就重新打开一次。"""
    return jsonify(data_move.state() or {"phase": "none"})


@bp.post("/old-data")
def old_data_answer():
    """页面顶部"找到了你以前的战绩"的回答（old_data.py）：接着用（和设置页"改用那份数据"一样，Evo 会重新打开）/ 不用了。"""
    log = logging.getLogger("evo").info
    if request.form.get("use") != "1":
        old_data.decline(log)
        flash("好的，接着用现在这个数据文件夹。以后想换，可以在\"设置\"→\"数据与隐私\"里改。", "ok")
        return back_to_page()
    try:
        old_data.use(log)
    except data_move.MoveError as e:
        flash(f"没改成：{e}", "error")
    return back_to_page()


@bp.post("/data/pick-folder")
def pick_folder_dialog():
    """非 WebView2 环境下弹出 Windows 原生选目录对话框，供设置页数据搬家与录像目录浏览按钮使用。"""
    start = str(request.form.get("start") or "")
    chosen = app_shell.pick_folder(start=start)
    return jsonify({"ok": True, "folder": chosen})


@bp.post("/settings/open-folder")
def open_folder():
    """在资源管理器里打开数据或截图文件夹。只能打开这两个固定的文件夹。"""
    target = {"data": db_path().parent, "captures": CAPTURES_DIR / "live"}.get(request.form.get("which"))
    if target is None:
        abort(400)
    target.mkdir(parents=True, exist_ok=True)
    os.startfile(target)
    flash(f"已在资源管理器中打开 {target}", "ok")
    return redirect(url_for("settings.page"))


@bp.get("/settings/shots")
def shots_usage():
    """设置页"截图""删除已识别完的截图"两行的数字（_shots.html）：设置页先打开、写着"正在统计…"，页面上的脚本再来取，
    按 id 换掉。截图多时数一遍要一会儿（2026-11-11 群友反映：几万张截图时设置页要等十几秒才打开，像是点不进去）。"""
    count, size, clean = screenshots.usage(db())
    return render_template("_shots.html", shots_locked=screenshots.in_project(), shots={
        "count": count, "size": size_text(size), "recording": screenshots.recording_folder() is not None,
        "clean_count": clean.deleted, "clean_convert": clean.converted, "clean_size": size_text(clean.freed)})


@bp.post("/settings/keep-shots")
def keep_shots_setting():
    """"保留全部截图"开关。记录程序每局结束时看一眼，所以从下一局开始生效（live_collect.collect 里的 round_end）。"""
    if screenshots.in_project():
        abort(400)
    on = request.form.get("keep") == "1"
    app_settings.set_value(screenshots.KEEP_ALL_KEY, on)
    if on:
        text = "已开启\"保留全部截图\"：从下一局开始，每局的截图都会留着。"
    else:
        text = "已关闭\"保留全部截图\"：从下一局开始识别完就删，总结页截图转成 JPG 留着。之前存下的截图不会自动删。"
    return switch_saved(text, on, redirect_to=url_for("settings.page"))


@bp.post("/settings/clean-shots")
def clean_shots():
    """"删除已识别完的截图"按钮：留总结页截图（转成 JPG）和"待确认"的局要用的截图，正在记录的这一次不动
    （screenshots.clean_up）。"""
    if screenshots.in_project():
        abort(400)
    done = screenshots.clean_up(db())
    left = screenshots.cleanable(db())
    stuck = left.deleted + left.converted
    if done.deleted or done.converted:
        parts = ([f"删除 {done.deleted} 张截图"] if done.deleted else []) + (
            [f"把 {done.converted} 张总结页截图转成了 JPG"] if done.converted else [])
        flash(f"已{'，'.join(parts)}，腾出 {size_text(done.freed)}"
              + (f"。还有 {stuck} 张没处理（可能正被别的程序打开），关掉后再试一次" if stuck else ""), "ok")
    elif stuck:
        flash(f"{stuck} 张截图没处理（可能正被别的程序打开），关掉后再试一次", "error")
    else:
        flash("没有可以删的截图", "ok")
    return redirect(url_for("settings.page"))


@bp.post("/settings/clear")
def clear_data():
    """清空所有战绩。清空前先把数据库备份一份；截图不删。"""
    total = storage.query_matches(db(), limit=1)[1]
    if not total and not storage.has_match_data(db()):
        flash("没有可清空的战绩", "ok")
        return redirect(url_for("settings.page"))
    backup = db_path().with_name(f"{db_path().name}.bak-clear-{datetime.now():%Y%m%d-%H%M%S}")
    storage.backup_db(db(), backup)
    storage.delete_all_matches(db())
    # 此处有意为之 懒加载避免与 panel_common 循环导入
    import panel_recordings

    panel_recordings.stop_duo_alignment(reason="data_cleared")
    if total:
        flash(f"已清空 {total} 局战绩。清空前的数据备份在 {backup}", "ok")
    else:
        flash(f"已清空回收站与关联战绩数据。清空前的数据备份在 {backup}", "ok")
    return redirect(url_for("settings.page"))


@bp.route("/export.csv")
def export():
    buf = io.StringIO()
    storage.write_csv(db(), buf)
    filename = f"evo_matches_{date.today():%Y%m%d}.csv"
    return Response(
        buf.getvalue().encode("utf-8-sig"),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


_phone_lock = threading.Lock()
_phone_session = None
_phone_generation = 0
_phone_latest_session = None


@bp.post("/settings/phone-transfer")
def phone_transfer_action():
    global _phone_session, _phone_generation, _phone_latest_session
    action = request.form.get("action")
    session = request.form.get("session", "")
    if len(session) != 36:
        abort(400)
    if action == "interfaces":
        return jsonify(interfaces=[
            {"ip": ip, "name": name} for ip, (name, _) in phone_transfer.interfaces().items()
        ])
    if action == "state":
        with _phone_lock:
            transfer = _phone_session[1] if _phone_session and _phone_session[0] == session else None
        return jsonify(state=transfer.state() if transfer else "cancelled")
    if action == "cancel":
        with _phone_lock:
            transfer = None
            if _phone_session and _phone_session[0] == session:
                transfer = _phone_session[1]
                _phone_session = None
            if _phone_latest_session == session:
                _phone_generation += 1
                _phone_latest_session = None
        if transfer:
            transfer.stop()
        return jsonify(state=transfer.state() if transfer else "cancelled")
    if action != "start":
        abort(400)
    with _phone_lock:
        _phone_generation += 1
        gen = _phone_generation
        _phone_latest_session = session
    # 锁外完成网卡探测 导出 CSV 与证书监听准备 仅在切换会话引用时短暂持锁
    adapters = phone_transfer.interfaces()
    ip = request.form.get("ip") or next(iter(adapters), "")
    if ip not in adapters:
        return jsonify(error="电脑没有可用的局域网地址，请检查网络连接。"), 409
    buf = io.StringIO()
    if not storage.write_csv(db(), buf):
        return jsonify(error="这台电脑还没有可传输的战绩。"), 409
    payload = buf.getvalue().encode("utf-8-sig")
    if len(payload) > phone_transfer.MAX_BYTES:
        return jsonify(error="战绩超过 16 MB，无法导入当前版本的 App。"), 413
    try:
        transfer = phone_transfer.Transfer(ip, adapters[ip][1], payload)
    except (OSError, ImportError):
        logging.getLogger("evo").exception("手机传战绩：开启传输失败")
        return jsonify(error="暂时无法开启传输，请检查网络，然后重试。"), 503
    try:
        svg = base64.b64encode(transfer.svg().encode()).decode("ascii")
    except Exception:
        transfer.stop()
        raise
    old_transfer = None
    stale = False
    with _phone_lock:
        if _phone_generation != gen:
            stale = True
        else:
            if _phone_session:
                old_transfer = _phone_session[1]
            _phone_session = (session, transfer)
    if stale:
        transfer.stop()
        return jsonify(error="本次传输已取消，请重新生成二维码。"), 409
    if old_transfer:
        old_transfer.stop()
    response = jsonify(image="data:image/svg+xml;base64," + svg, seconds=phone_transfer.TTL)
    response.headers["Cache-Control"] = "no-store"
    return response
