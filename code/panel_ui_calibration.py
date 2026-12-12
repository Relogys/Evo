"""提供识别校准中心的截图、试读和本地配置接口。"""

import io
import json
import math
import os
import re
import secrets
import stat
import subprocess
import sys
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

from flask import Blueprint, Response, current_app, jsonify, render_template, request, send_file, url_for
from PIL import Image

import game_aspect
import game_lang
import layout
import paths
import storage
from ui_calibration import (
    SUMMARY_FIELDS, SUPPORTED_PAGES, CalibrationProfile, CalibrationValidationError, ProfileStore, RoiResolver,
    bars_to_content_rect, build_calibration_status, official_pack_boxes, official_summary_boxes,
    set_onboarding_dismissed,
)
from ui_calibration.health import CalibrationHealth
from ui_calibration.models import PAGE_FIELDS as EDITABLE_FIELDS, packs_rule_fingerprint, validate_profile_id
from ui_calibration.pack_calibrate import PACK_FIELD_LABELS
from ui_calibration.profile_store import MAX_IMPORT_BYTES, _atomic_write
from ui_calibration.resolver import (OFFICIAL_PAGE_BOXES, PAGE_FINGERPRINTS, base_transform, matches_environment,
                                     with_derived_teammates)
from ui_calibration.state import set_guided_calibration

bp = Blueprint("ui_calibration", __name__, url_prefix="/tools/ui-calibration")
api = Blueprint("ui_calibration_api", __name__, url_prefix="/api/ui-calibration")

PAGE_TYPES = (("summary", "战绩总结页", True), ("pack", "开箱页 / 奖励页", True), ("xp", "经验值页", True),
              ("lobby", "大厅", True), ("hud", "对局界面", True), ("custom", "通用试读", True))
MAX_IMAGE_BYTES = 20 * 1024 * 1024
WORKSPACE_LIMIT = 10
_IMAGE_ID = re.compile(r"[0-9a-f]{24}")
_IMAGE_FORMATS = ("PNG", "JPEG", "WEBP")
_ANNOTATED_DIR = Path("ui_calibration") / "annotated"
_ANNOTATED_NAME = re.compile(
    rf"(?:{'|'.join(SUPPORTED_PAGES)})_[1-9][0-9]{{0,3}}x[1-9][0-9]{{0,3}}_[0-9]{{8}}_[0-9]{{6}}\.png"
)
_IMAGE_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError)
_workspace_lock = Lock()
_profile_lock = Lock()


def run_worker(payload, timeout=60):
    """启动一次试读进程，等它返回结果并退出。"""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    if paths.FROZEN:
        command = [sys.executable, "--ui-cal-worker"]
    else:
        code_dir = Path(__file__).resolve().parent
        pythonpath = env.get("PYTHONPATH")
        env["PYTHONPATH"] = os.pathsep.join([str(code_dir), pythonpath] if pythonpath else [str(code_dir)])
        command = [sys.executable, str(code_dir / "ui_calibration" / "worker.py")]
    process = subprocess.run(command, input=json.dumps(payload, ensure_ascii=False), encoding="utf-8",
                             env=env, capture_output=True, timeout=timeout, check=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return json.loads(process.stdout)


@bp.after_request
@api.after_request
def prevent_caching(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def _error(message, status=400):
    return jsonify(ok=False, error=message), status


@bp.errorhandler(CalibrationValidationError)
@api.errorhandler(CalibrationValidationError)
def invalid_request(error):
    return _error(str(error))


@bp.errorhandler(OSError)
@api.errorhandler(OSError)
def file_error(_exception):
    return _error("无法读取或保存校准文件，请检查数据文件夹", 500)


@bp.errorhandler(413)
@api.errorhandler(413)
def request_too_large(_exception):
    return _error("上传内容超出大小限制", 413)


def _language(value):
    if value in (None, "", game_lang.AUTO):
        choice = game_lang.choice()
        return game_lang.DEFAULT if choice == game_lang.AUTO else choice
    if value not in game_lang.languages():
        raise CalibrationValidationError("没有这种游戏语言的识别规则")
    return value


def _dimensions(width, height):
    if not (16 <= width <= 7680 and 16 <= height <= 4320):
        raise CalibrationValidationError("截图宽度须为 16–7680 像素，高度须为 16–4320 像素")
    return width, height


def _form_json(name, default=None, max_bytes=MAX_IMPORT_BYTES):
    raw = request.form.get(name)
    if raw is None or not raw:
        return default
    if len(raw.encode("utf-8")) > max_bytes:
        raise CalibrationValidationError(f"{name} 超出大小限制")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise CalibrationValidationError(f"{name} 必须是有效的 JSON") from exc


@api.get("/onboarding-status")
def onboarding_status():
    return jsonify(ok=True, status=build_calibration_status())


@api.post("/onboarding-dismiss")
def onboarding_dismiss():
    dismissed = _form_json("dismissed", True)
    if type(dismissed) is not bool:
        return _error("dismissed 必须是布尔值")
    set_onboarding_dismissed(dismissed)
    return onboarding_status()


@api.post("/start-auto-calibration")
def start_auto_calibration():
    set_guided_calibration(True)
    return onboarding_status()


@api.post("/stop-auto-calibration")
def stop_auto_calibration():
    set_guided_calibration(False)
    return onboarding_status()


def _environment():
    page_type = request.form.get("page_type", "summary")
    if page_type not in EDITABLE_FIELDS:
        raise CalibrationValidationError("请选择支持校准的页面")
    language = _language(request.form.get("language"))
    ratio = request.form.get("aspect")
    aspect = None
    if ratio and ratio != game_aspect.AUTO:
        try:
            aspect = game_aspect.CHOICES[ratio] if ratio in game_aspect.CHOICES else float(ratio)
        except ValueError as exc:
            raise CalibrationValidationError("画面比例必须是正数或已支持的宽高比") from exc
        if not math.isfinite(aspect) or aspect <= 0:
            raise CalibrationValidationError("画面比例必须是正数或已支持的宽高比")
    return page_type, language, aspect, _form_json("bars")


def _official_geometry(resolution, page_type, language, aspect, bars):
    content_rect = bars_to_content_rect(resolution, bars)
    width, height = resolution
    effective_aspect = aspect or width / height
    bars = bars or (0, 0, 0, 0)
    boxes, fingerprint = {}, None
    try:
        transform = base_transform(layout.Mapping((height, width), (1920, 1080), None, effective_aspect, bars))
        if min(transform[2:]) <= 0 or not all(math.isfinite(value) for value in transform):
            raise ValueError("invalid mapping")
        if page_type == "summary":
            cfg = game_lang.load("summary.json", language)
            boxes = official_summary_boxes(resolution, language, effective_aspect, bars, cfg, include_teammates=True)
            fingerprint = PAGE_FINGERPRINTS[page_type](cfg=cfg)
        elif page_type == "pack":
            fingerprint = packs_rule_fingerprint()
            ref_w, ref_h = game_lang.load("packs.json")["reference"]
            cx, cy, cw, ch = content_rect
            transform = (cx, cy, cw / ref_w, ch / ref_h)
            boxes = official_pack_boxes(resolution, language, ref_w / ref_h, bars)
            aspect = None
        elif page_type in OFFICIAL_PAGE_BOXES:
            boxes = OFFICIAL_PAGE_BOXES[page_type](resolution, language, effective_aspect, bars)
            fingerprint = PAGE_FINGERPRINTS[page_type](language)
    except (ArithmeticError, ValueError) as exc:
        raise CalibrationValidationError("当前画面比例和黑边无法换算识别区域") from exc
    return {"official_boxes": boxes, "official_fingerprint": fingerprint, "content_rect": content_rect,
            "base_transform": transform, "game_aspect": aspect, "language": language}


def _updated_at(profile):
    updated = datetime.fromisoformat(profile.updated_at)
    return updated if updated.tzinfo else updated.replace(tzinfo=timezone.utc)


def _defaults(resolution, page_type, language, aspect, bars, store, profile_id=None):
    data = _official_geometry(resolution, page_type, language, aspect, bars)
    width, height = resolution
    effective_aspect = aspect or width / height
    fingerprint = data["official_fingerprint"]
    resolved = RoiResolver(store).resolve_page(page_type, resolution, language, aspect, bars, fingerprint)
    profiles = store.list_profiles()
    # 编辑器还要能找回未验证的草稿，包括新版规则下需要复查的配置。
    matching = [profile for profile in profiles if matches_environment(
        profile, page_type, resolution, language, None if page_type == "pack" else effective_aspect, bars)]
    editor = max(matching, key=lambda profile: (profile.profile_id == profile_id, _updated_at(profile)), default=None)
    saved = {profile.profile_id: profile.to_dict() for profile in profiles}
    if editor and page_type == "summary":
        cfg = game_lang.load("summary.json", language)
        editor = with_derived_teammates(editor, cfg, data["official_boxes"]["kda"]["base_transform"])
    return {**data, "active_profile": saved.get(resolved.profile_ids[0]) if resolved.profile_ids else None,
            "resolved": asdict(resolved),
            "editor_profile": editor.to_dict() if editor else None, "profiles": list(saved.values())}


def _workspace():
    folder = paths.DB_DIR.resolve() / "ui_calibration" / "workspace"
    if folder.resolve() != folder or folder.is_relative_to(paths.CONFIG_DIR.resolve()):
        raise CalibrationValidationError("截图暂存区必须位于本地数据文件夹内")
    return folder


def _image_path(image_id):
    if not _IMAGE_ID.fullmatch(image_id):
        return None
    path = _workspace() / f"{image_id}.png"
    try:
        if path.resolve() == path and stat.S_ISREG(path.lstat().st_mode):
            return path
    except FileNotFoundError:
        pass
    return None


def _match_image_path(evidence_path):
    if not evidence_path:
        return None
    try:
        path = paths.data_absolute(evidence_path).resolve()
        if paths.in_captures(path) and path.is_file() and path.stat().st_size <= MAX_IMAGE_BYTES:
            return path
    except (OSError, ValueError, TypeError):
        pass
    return None


def _recent_matches():
    recent = []
    with closing(storage.connect(current_app.config["DB"])) as conn:
        rows = conn.execute("SELECT match_id, ended_at, evidence_path FROM matches WHERE evidence_path IS NOT NULL "
                            "ORDER BY match_id DESC")
        for row in rows:
            path = _match_image_path(row["evidence_path"])
            if path is None:
                continue
            try:
                with Image.open(path, formats=_IMAGE_FORMATS) as image:
                    _dimensions(*image.size)
                    image.verify()
            except _IMAGE_ERRORS:
                continue
            recent.append({"match_id": row["match_id"], "ended_at": row["ended_at"]})
            if len(recent) == 12:
                break
    return recent


def _clean_image(stream, *, formats=_IMAGE_FORMATS):
    raw = stream.read(MAX_IMAGE_BYTES + 1)
    if len(raw) > MAX_IMAGE_BYTES:
        raise CalibrationValidationError("截图文件不能超过 20 MB")
    source = io.BytesIO(raw)
    try:
        with Image.open(source, formats=formats) as image:
            _dimensions(*image.size)
            if formats == ("PNG",) and getattr(image, "is_animated", False):
                raise CalibrationValidationError("标注图须为单帧 PNG")
            image.verify()
        source.seek(0)
        with Image.open(source, formats=formats) as image:
            alpha = formats == ("PNG",) and ("A" in image.getbands() or "transparency" in image.info)
            clean = image.convert("RGBA" if alpha else "RGB")
            clean.info.clear()
            return clean
    except CalibrationValidationError:
        raise
    except _IMAGE_ERRORS as exc:
        choices = "PNG 标注图" if formats == ("PNG",) else "PNG、JPEG 或 WEBP 截图"
        raise CalibrationValidationError(f"请提供可以正常读取的 {choices}") from exc


def _stage_image(stream):
    environment = _environment()
    with _workspace_lock, _clean_image(stream) as clean:
        width, height = clean.size
        store = ProfileStore()
        with _profile_lock:
            defaults = _defaults(clean.size, *environment, store)
        folder = _workspace()
        folder.mkdir(parents=True, exist_ok=True)
        recent = []
        for path in folder.glob("*.png"):
            if not _IMAGE_ID.fullmatch(path.stem):
                continue
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                recent.append((info.st_mtime_ns, path))
        image_id = secrets.token_hex(12)
        destination = folder / f"{image_id}.png"
        output = destination.open("xb")
        try:
            with output:
                clean.save(output, format="PNG")
            for _, expired in sorted(recent, reverse=True)[WORKSPACE_LIMIT - 1:]:
                expired.unlink(missing_ok=True)
        except OSError:
            destination.unlink(missing_ok=True)
            raise

    return jsonify(ok=True, image_id=image_id, width=width, height=height,
                   url=url_for(".image", image_id=image_id), **defaults)


@bp.get("")
def page():
    languages = [(code, game_lang.label(code)) for code in game_lang.languages()]
    language = _language(game_lang.choice())
    size = (1920, 1080)
    fields = official_summary_boxes(size, language, include_teammates=True)
    page_fields = {page: [{"name": name, "label": entry["label"]} for name, entry in getter(size, language).items()]
                   for page, getter in OFFICIAL_PAGE_BOXES.items()}
    return render_template("tools_ui_calibration.html", page_types=PAGE_TYPES, languages=languages,
                           settings={"language": language, "aspect": game_aspect.choice()}, aspects=game_aspect.CHOICES,
                           summary_fields=[{"name": name, "label": entry["label"]} for name, entry in fields.items()],
                           pack_fields=[{"name": name, "label": label} for name, label in PACK_FIELD_LABELS.items()],
                           extra_page_fields=page_fields,
                           profiles=[profile.to_dict() for profile in ProfileStore().list_profiles()],
                           recent_matches=_recent_matches())


@bp.post("/image/upload")
def upload():
    file = request.files.get("file")
    if file is None:
        return _error("请选择要上传的截图")
    return _stage_image(file.stream)


def _annotated_folder():
    folder = paths.DATA_DIR.resolve() / _ANNOTATED_DIR
    if folder.resolve() != folder or folder.is_relative_to(paths.CONFIG_DIR.resolve()):
        raise CalibrationValidationError("标注图目录必须位于本地数据文件夹内")
    return folder


@bp.post("/annotated/save")
def save_annotated():
    page_type = request.form.get("page_type")
    if page_type not in SUPPORTED_PAGES:
        return _error("未知的校准页面")
    file = request.files.get("file")
    if file is None:
        return _error("请提供要保存的 PNG 标注图")
    folder = _annotated_folder()
    with _clean_image(file.stream, formats=("PNG",)) as clean, io.BytesIO() as output:
        width, height = clean.size
        clean.save(output, format="PNG")
        content = output.getvalue()
    if len(content) > MAX_IMAGE_BYTES:
        return _error("标注图文件不能超过 20 MB", 413)

    timestamp = datetime.now()
    while True:
        filename = f"{page_type}_{width}x{height}_{timestamp:%Y%m%d_%H%M%S}.png"
        try:
            _atomic_write(folder / filename, content, overwrite=False)
        except FileExistsError:
            timestamp += timedelta(seconds=1)
        else:
            break
    return jsonify(ok=True, filename=filename, relative_path=(_ANNOTATED_DIR / filename).as_posix(),
                   download_url=url_for(".download_annotated", filename=filename, t=current_app.config["TOKEN"]))


@bp.get("/annotated/<filename>")
def download_annotated(filename):
    token = request.args.get("t", "")
    if not secrets.compare_digest(token.encode("utf-8"), current_app.config["TOKEN"].encode("utf-8")):
        return _error("口令无效", 403)
    if not _ANNOTATED_NAME.fullmatch(filename):
        return _error("找不到标注图", 404)
    path = _annotated_folder() / filename
    try:
        if path.resolve() == path and stat.S_ISREG(path.lstat().st_mode):
            return send_file(path, mimetype="image/png", as_attachment=True, download_name=filename,
                             conditional=False, etag=False)
    except FileNotFoundError:
        pass
    return _error("找不到标注图", 404)


@bp.post("/image/from-match")
def from_match():
    match_id = request.form.get("match_id", type=int)
    if match_id is None or not 0 < match_id < 2**63:
        return _error("战绩编号格式不对")
    with closing(storage.connect(current_app.config["DB"])) as conn:
        row = storage.get_match(conn, match_id)
    path = _match_image_path(row["evidence_path"]) if row else None
    if path is None:
        return _error("找不到这局可用的识别截图", 404)
    try:
        stream = path.open("rb")
    except FileNotFoundError:
        return _error("找不到这局可用的识别截图", 404)
    with stream:
        return _stage_image(stream)


@bp.get("/image/<image_id>")
def image(image_id):
    with _workspace_lock:
        path = _image_path(image_id)
        if path is None:
            return _error("找不到暂存截图，请重新上传", 404)
        return send_file(path, mimetype="image/png", conditional=False, etag=False)


@bp.post("/defaults")
def defaults():
    width, height = (request.form.get(side, type=int) for side in ("width", "height"))
    if width is None or height is None:
        return _error("请提供截图宽度和高度")
    resolution = _dimensions(width, height)
    environment = _environment()
    with _profile_lock:
        return jsonify(ok=True, **_defaults(resolution, *environment, ProfileStore(), request.form.get("profile_id")))


def _roi(value, size):
    if type(value) is list and len(value) == 4 and all(type(part) in (int, float) for part in value):
        x, y, w, h = value
        width, height = size
        if 0 <= x < width and 0 <= y < height and 1 <= w <= width - x and 1 <= h <= height - y:
            return value
    raise CalibrationValidationError("识别区域必须是截图内的 [x, y, 宽, 高]")


def _worker_response(payload, timeout=None):
    executor = current_app.config.get("UI_CAL_WORKER") or run_worker
    try:
        result = executor(payload) if timeout is None else executor(payload, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "识别进程超时，请重试"}, 504
    except (subprocess.SubprocessError, OSError, ValueError):
        return {"ok": False, "error": "识别进程执行失败，请重试"}, 502
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        return {"ok": False, "error": "识别进程返回了无效结果"}, 502
    return result, 200 if result["ok"] else 400


def _run_test(action):
    page_type, language, aspect, bars = _environment()
    allowed = EDITABLE_FIELDS[page_type]
    supports_custom = page_type in ("summary", "custom")
    with _workspace_lock:
        path = _image_path(request.form.get("image_id", ""))
        if path is None:
            return _error("找不到暂存截图，请重新上传", 404)
        with Image.open(path, formats=("PNG",)) as screenshot:
            size = screenshot.size
    bars_to_content_rect(size, bars)
    payload = {"action": action, "image_path": str(path), "language": language, "page_type": page_type}
    if page_type in OFFICIAL_PAGE_BOXES:
        payload.update(aspect=aspect, bars=bars)
    if action == "test_field":
        name = request.form.get("field_name")
        if name not in allowed and not (supports_custom and name == "custom"):
            return _error("未知的识别字段")
        payload.update(field_name=name, pixel_roi=_roi(_form_json("pixel_roi"), size))
    else:
        rois = _form_json("field_rois")
        if type(rois) is not dict or not rois:
            return _error("请提供要试读的识别区域")
        if any(name not in allowed and not (supports_custom and name.startswith("custom")) for name in rois):
            return _error("含有未知的识别字段")
        payload["field_rois"] = {name: _roi(roi, size) for name, roi in rois.items()}

    result, status = _worker_response(payload)
    return jsonify(result), status


@bp.post("/test-field")
def test_field():
    return _run_test("test_field")


@bp.post("/test-all")
def test_all():
    return _run_test("test_all")


def _profile_candidates(size, language, aspect, profile_id, page_type):
    # 黑边由子进程探测。相同画面范围只需传优先级最高的一份配置。
    width, height = size
    effective_aspect = aspect or width / height
    with _profile_lock:
        store = ProfileStore()
        preferred = store.load(profile_id) if profile_id else None
        profiles = store.list_profiles(page_type)
    matching = [profile for profile in profiles if profile.resolution == size and (
        page_type == "pack" or (profile.language == language and (
            profile.game_aspect is None or abs(profile.game_aspect - effective_aspect) < layout.SAME_ASPECT)))]
    matching.sort(key=lambda profile: (profile.profile_id == profile_id, _updated_at(profile)), reverse=True)
    by_content = {}
    for profile in matching:
        by_content.setdefault(profile.content_rect, profile)
    history = max((profile for profile in profiles if page_type == "summary" and profile.verified
                   and profile.fields.keys() & set(SUMMARY_FIELDS)),
                  key=lambda profile: (profile.profile_id == profile_id, profile.language == language,
                                       profile.resolution == size, _updated_at(profile)), default=None)
    return ([profile.to_dict() for profile in by_content.values()], None if preferred else profile_id,
            history.to_dict() if history else None)


def _run_calibration(action, timeout):
    page_type, language, aspect, bars = _environment()
    if page_type == "custom" or (action == "recalibrate_field" and page_type != "summary"):
        return _error("单框重校准适用于战绩总结页" if action == "recalibrate_field" else "通用试读不支持自动校准")
    with _workspace_lock:
        path = _image_path(request.form.get("image_id", ""))
        if path is None:
            return _error("找不到暂存截图，请重新上传", 404)
        with Image.open(path, formats=("PNG",)) as screenshot:
            size = screenshot.size
        payload = {"action": action, "image_path": str(path), "language": language, "aspect": aspect,
                   "page_type": page_type}
        bars_to_content_rect(size, bars)
        if action == "auto_calibrate":
            confirmed = _form_json("confirmed_fields", {})
            allowed = EDITABLE_FIELDS[page_type]
            if type(confirmed) is not dict or confirmed.keys() - set(allowed):
                return _error("已确认区域必须对应当前页面的识别字段")
            unconfirmed = _form_json("unconfirmed_fields", [])
            if type(unconfirmed) is not list or any(name not in allowed for name in unconfirmed):
                return _error("解除确认的字段必须属于当前页面")
            profile_id = request.form.get("profile_id") or None
            if profile_id is not None:
                validate_profile_id(profile_id)
            force = request.form.get("force_overwrite", "").lower() in ("true", "1")
            candidates, history = [], None
            if not force:
                candidates, profile_id, history = _profile_candidates(size, language, aspect, profile_id, page_type)
            payload.update(profile_id=profile_id, existing_profile=candidates[0] if candidates else None,
                           alternate_profiles=candidates[1:], migration_profile=history,
                           force_overwrite=force, unconfirmed_fields=unconfirmed,
                           confirmed_fields={name: _roi(roi, size) for name, roi in confirmed.items()})
            if page_type != "summary":
                payload["bars"] = bars
        else:
            name = request.form.get("field_name")
            if name not in SUMMARY_FIELDS:
                return _error("未知的总结页识别字段")
            roi = _form_json("current_roi")
            payload.update(field_name=name, current_roi=_roi(roi, size) if roi is not None else None, bars=bars)
        reply, status = _worker_response(payload, timeout)
    if status != 200 or action == "recalibrate_field":
        return jsonify(reply), status
    result = reply.get("result")
    if not isinstance(result, dict) or result.get("mode") not in ("auto", "assisted", "failed"):
        return _error("识别进程返回了无效校准结果", 502)
    profile = result.get("profile") or {}
    fitted = profile.get("metadata", {}).get("fitted_aspect") if page_type in OFFICIAL_PAGE_BOXES else None
    geometry = _official_geometry(size, page_type, language, fitted or aspect, result.get("bars"))
    if fitted is not None:
        geometry.update(fitted_aspect=fitted, game_aspect=profile.get("game_aspect"))
    return jsonify(ok=True, **{**result, **geometry})


@bp.post("/auto-calibrate")
def auto_calibrate():
    return _run_calibration("auto_calibrate", 90)


@bp.post("/recalibrate-field")
def recalibrate_field():
    return _run_calibration("recalibrate_field", 60)


@bp.post("/profile/save")
def save_profile():
    data = _form_json("profile")
    if type(data) is not dict:
        return _error("请提供校准配置 JSON")
    store = ProfileStore()
    now = datetime.now(timezone.utc).isoformat()
    with _profile_lock:
        if "created_at" not in data:
            previous = store.load(data["profile_id"]) if "profile_id" in data else None
            data["created_at"] = previous.created_at if previous else now
        data.setdefault("updated_at", now)
        page_type = data.get("page_type", "summary")
        if page_type in PAGE_FINGERPRINTS:
            language = _language(data.get("language"))
            data["language"] = language
            if not data.get("official_fingerprint"):
                data["official_fingerprint"] = PAGE_FINGERPRINTS[page_type](language)
        if page_type == "pack":
            data["game_aspect"] = None
            data.setdefault("language", "auto")
            data.setdefault("official_fingerprint", packs_rule_fingerprint())
        profile = CalibrationProfile.from_dict(data)
        if page_type in OFFICIAL_PAGE_BOXES and profile.fields.keys() - set(EDITABLE_FIELDS[page_type]):
            return _error("识别字段必须属于当前页面")
        profile.metadata["saved_in_calibration_center"] = True  # 玩家自己存的：识别时先用它（见 resolver.is_user_calibration）
        store.save(profile)
        count = len(store.list_backups(profile.profile_id))
    return jsonify(ok=True, profile=profile.to_dict(), backups_count=count)


@bp.post("/profile/reset")
def reset_profile():
    page_type = request.form.get("page_type", "summary")
    if page_type not in SUPPORTED_PAGES:
        return _error("未知的校准页面")
    profile_id = request.form.get("profile_id")
    language = request.form.get("language") or None
    resolution = _form_json("resolution")
    if resolution is not None:
        if (type(resolution) is not list or len(resolution) != 2
                or any(type(side) is not int or side <= 0 for side in resolution)):
            return _error("分辨率必须是 [宽, 高]")
        resolution = tuple(resolution)
    store = ProfileStore()
    with _profile_lock:
        if not profile_id:
            deleted = store.reset_page(page_type, language, resolution)
        else:
            profile = store.load(profile_id)
            matches = (profile and profile.page_type == page_type and (language is None or language == profile.language)
                       and (resolution is None or resolution == profile.resolution))
            deleted = int(bool(matches) and store.delete(profile_id))
        CalibrationHealth(store.root).forget_page(page_type)  # 恢复默认：重新从官方区域读起，不会马上又校准回来
    return jsonify(ok=True, deleted=deleted)


@bp.get("/profile/export/<profile_id>")
def export_profile(profile_id):
    token = request.args.get("t", "")
    if not secrets.compare_digest(token.encode("utf-8"), current_app.config["TOKEN"].encode("utf-8")):
        return _error("口令无效", 403)
    try:
        content = ProfileStore().export_json(profile_id)
    except FileNotFoundError:
        return _error("找不到校准配置", 404)
    return Response(content, mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{profile_id}.json"'})


@bp.post("/profile/import")
def import_profile():
    raw = request.form.get("raw_json")
    if not raw:
        file = request.files.get("file")
        if file is None:
            return _error("请提供要导入的校准 JSON")
        content = file.stream.read(MAX_IMPORT_BYTES + 1)
        if len(content) > MAX_IMPORT_BYTES:
            return _error("校准 JSON 超出导入大小限制")
        try:
            raw = content.decode("utf-8")
        except UnicodeDecodeError:
            return _error("校准 JSON 必须使用 UTF-8 编码")
    with _profile_lock:
        profile = ProfileStore().import_json(raw)
    return jsonify(ok=True, profile=profile.to_dict())
