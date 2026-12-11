"""战绩页（/matches；2026-12-11 从 panel_app.py 拆出来，代码没改）：对局列表、筛选和翻页、校准行、
修正和删除一局、识别截图。
"""

import json
import math
from urllib.parse import parse_qsl, urlencode

from flask import abort, flash, g, redirect, render_template, request, send_file, url_for

import calibration
import panel_recordings
import screenshots
import seasons
import storage
from panel_common import Routes, account_view, db, display_player_name, signed, time_text
from panel_ranges import DEFAULT_RANGE, MODES, MODE_TITLES, choose_mode, range_season, range_titles, ranges_now
from panel_rows import EDITABLE, mate_view, view
from panel_share import share_options
from paths import CONFIG_DIR, data_absolute, in_captures
from post_match import SOURCE_ROTATION

routes = Routes()  # panel_app 里 routes.register(app)


PER_PAGE = 20


try:
    MATCH_MAPS = tuple(json.loads((CONFIG_DIR / "match_start.json").read_text(encoding="utf-8"))["maps"])
except (OSError, ValueError, KeyError):
    MATCH_MAPS = ()


@routes.template_global()
def url_with(**changes):
    """在当前网址的筛选条件基础上，改动其中几项（值为 None 表示去掉这一项）。
    改了展开哪一局（open）时，"详情与修改"（detail）也收起，除非同时指定了 detail。
    网址里没写赛季或页码、是推断出来的（点开上赛季或后面页的一局、只看待确认，见 match_range / match_page）：
    写上，翻页、展开收起或换筛选时不跳回本赛季或第一页。"""
    args = request.args.to_dict()
    if "range" not in args and g.get("match_range") not in (None, DEFAULT_RANGE):
        args["range"] = g.match_range
    if "page" not in args and g.get("match_page", 1) > 1:
        args["page"] = g.match_page
    if "open" in changes and "detail" not in changes:
        args.pop("detail", None)
    for key, value in changes.items():
        if value is None:
            args.pop(key, None)
        else:
            args[key] = value
    return url_for("matches") + ("?" + urlencode(args) if args else "")


# ---------- 战绩页的校准行（2026-11-11 用户决定，见 calibration.py 开头） ----------

def calibration_rows(names=None, between=None):
    """战绩页要显示的校准行，最新的在前。names：只要这个账号的（None = 不分账号）；between：只要这段时间的（赛季筛选）。
    用所有账号的大厅读数和对局算（规则和记录时的 calibration.calibrate 一样），再按账号、时间挑出来。"""
    found = calibration.adjustments(storage.lobby_readings(db()), storage.all_matches(db()))
    if names is not None:
        keys = {storage.name_key(n) for n in names}
        found = [c for c in found if c["player_name"] and storage.name_key(c["player_name"]) in keys]
    if between is not None:
        found = [c for c in found if c["read_at"] >= between[0] and (between[1] is None or c["read_at"] < between[1])]
    return [calibration_view(c) for c in reversed(found)]


def calibration_view(c):
    """校准行只写"校准分数"和差值（2026-11-11 用户要简约：不写前后两次大厅的段位和中间几局的合计）。"""
    return {"kind": "calibration", "id": None, "read_at": c["read_at"], "time": time_text(c["read_at"]),
            "rp": signed(c["delta"]), "rp_class": "good" if c["delta"] >= 0 else "bad"}


def merge_calibration(rows, raw, cals, above, last_page):
    """把校准行插进战绩页的这一页（rows：这一页各局的显示内容，raw：对应的数据库行，都是最新的在前；cals：最新的在前）。
    校准行放在那次回大厅之前结束的第一局上面。比上一页最后一局（above）还晚的在上一页；
    比这一页所有局都早的在后面的页上，最后一页时放在最后。"""
    cals = [c for c in cals if above is None or c["read_at"] < above]
    out, i = [], 0
    for shown, r in zip(rows, raw):
        while i < len(cals) and cals[i]["read_at"] >= (r["ended_at"] or ""):
            out.append(cals[i])
            i += 1
        out.append(shown)
    return out + (cals[i:] if last_page else [])


@routes.route("/matches")
def matches():
    mode = choose_mode(request.args)  # 和数据页同一套（排位 / 匹配 / 外卡 / 其他），storage 的 SQL 也认这些键
    only_review = request.args.get("review") == "1"
    legend = request.args.get("legend") or None
    explicit_page = "page" in request.args
    page = max(1, request.args.get("page", 1, type=int))
    open_id = request.args.get("open", type=int)
    names = account_view()["names"]
    range_key = g.match_range = match_range(request.args, open_id, only_review)
    number = range_season(range_key)
    between = seasons.bounds(number) if number is not None else None
    if open_id is not None and not explicit_page:
        idx = storage.match_index(db(), open_id, mode, only_review, legend, names, between)
        if idx is not None:
            page = idx // PER_PAGE + 1
    g.match_page = page

    raw, total = storage.query_matches(db(), mode, only_review, legend, PER_PAGE, (page - 1) * PER_PAGE, names,
                                       between)
    rows = [view(r) for r in raw]
    if only_review and open_id is None and rows:
        open_id = rows[0]["id"]  # "只看待确认"时，自动展开第一局
    # 点开一局：先只展开两名队友；识别截图和修改表单要再点"详情与修改"（detail=1）。待确认的局直接全部展开
    # 分享这一局：待确认的局不能分享（数据还没确认）
    share = None
    for r in rows:
        if r["id"] == open_id:
            r["mates"] = [mate_view(m) for m in storage.teammates_of(db(), open_id)]
            r["show_detail"] = r["needs_review"] or request.args.get("detail") == "1"
            if r["show_detail"] and r["has_evidence"]:  # 截图的宽高：事先留好位置，下载完不把修改表单推下去
                r["shot_size"] = screenshots.image_size(storage.get_match(db(), open_id)["evidence_path"])
            if r["show_detail"]:  # 地图是按当时的轮换补上的（开局画面没认出来，2026-12-05）、玩家后来没改过
                edited = (storage.get_match(db(), open_id)["edited"] or "").split(",")
                r["map_from_rotation"] = "map" not in edited and any(
                    x["value"] == r["form"]["map"] for x in storage.readings_of(db(), open_id, "map")
                    if x["source"] == SOURCE_ROTATION)
            if not r["needs_review"]:
                share = {"player": None if r["player_name"] == "—" else display_player_name(r["player_name"]),
                         "options": [{**share_options("match", match_id=r["id"]), "label": "单局战绩"}]}
    pages = max(1, math.ceil(total / PER_PAGE))
    if mode in (None, "ranked") and not only_review and not legend:  # 校准行只在看全部、排位的时候显示
        above = None  # 上一页最后一局的结束时间：比它晚的校准行在上一页
        if page > 1:
            prev, _ = storage.query_matches(db(), mode, False, None, 1, (page - 1) * PER_PAGE - 1, names, between)
            above = prev[0]["ended_at"] if prev else None
        rows = merge_calibration(rows, raw, calibration_rows(names, between), above, page >= pages)

    return render_template(
        "matches.html",
        rows=rows,
        recordings=panel_recordings.match_links(raw),  # 有录像的局：{编号: 录像}，行里多一个"看录像"的小按钮
        keep_shots=screenshots.keep_all(),  # 保留全部截图时，确认、删除一局不删截图，也不用提示
        total=total,
        page=page,
        pages=pages,
        first=(page - 1) * PER_PAGE + 1 if total else 0,
        last=min(page * PER_PAGE, total),
        mode=mode,
        modes=MODES,
        mode_titles=MODE_TITLES,
        only_review=only_review,
        legend=legend,
        legends=storage.distinct_values(db(), "legend", names),
        open_id=open_id,
        review_count=storage.count_review(db(), names),
        editable=EDITABLE,
        maps=MATCH_MAPS,
        share=share,
        range_key=range_key,
        ranges=match_ranges(),
        range_titles=range_titles(),
    )


def match_ranges():
    """战绩页的赛季筛选：本赛季 / 上赛季 / 全部（没有"近 30 局"、"今天"：列表本来就是从新到旧分页的）。"""
    return {k: v for k, v in ranges_now().items() if k not in ("30", "today")}


def match_range(args, open_id=None, only_review=False):
    """战绩页的赛季筛选（2026-11-03 用户决定，默认本赛季）。网址里没写时：
    "只看待确认"看全部赛季（待确认的局可能是上赛季的，顶部的提醒按全部算）；点开某一局（open）看那一局所在的赛季，
    不在任何一个赛季里（配置里没有那么早的赛季）时看全部。"""
    key = args.get("range")
    if key in match_ranges():
        return key
    if only_review:
        return "all"
    if open_id is not None:
        row = storage.get_match(db(), open_id)
        stamp = row["ended_at"] if row else None
        for key in ("season", "last"):
            number = range_season(key)
            if number is not None and seasons.contains(number, stamp):
                return key
        return "all"
    return DEFAULT_RANGE


def back_to_list(**changes):
    """修改或删除后回到原来的列表页（保留筛选条件）。只允许跳回本面板的战绩页。"""
    target = request.form.get("next", "")
    if not target.startswith("/matches"):
        target = url_for("matches")
    if changes:
        base, _, query = target.partition("?")
        args = dict(parse_qsl(query))
        args.update({k: str(v) for k, v in changes.items()})
        target = base + "?" + urlencode(args)
    return redirect(target)


@routes.post("/matches/<int:match_id>/update")
def update(match_id):
    fields, errors = {}, []
    row = storage.get_match(db(), match_id)
    # 模式、地图从下拉框选：只收名单里的；原来的值不在名单里（比如以后地图从名单里去掉了）时，没改也照样收
    for name, label, allowed in (("mode", "模式", MODES), ("map", "地图", MATCH_MAPS)):
        if name not in request.form:
            continue
        value = request.form.get(name, "").strip()
        if value and value not in allowed and (row is None or value != row[name]):
            errors.append(f"{label}选项无效")
        else:
            fields[name] = value or None
    for name, (label, low, high) in EDITABLE.items():
        raw = request.form.get(name, "").strip().replace(",", "").replace("−", "-")
        if raw == "":
            fields[name] = None
            continue
        try:
            value = int(raw)
        except ValueError:
            errors.append(f"{label}必须是整数")
            continue
        if not low <= value <= high:
            errors.append(f"{label}应在 {low} 到 {high} 之间")
            continue
        fields[name] = value

    # 身份字段只改当前这一局，避免一次修正误改历史账号或队友统计。
    if "player_name" in request.form:
        player_name = " ".join(request.form.get("player_name", "").split()) or None
        if player_name and len(storage.name_key(player_name)) > 64:
            errors.append("本人游戏名最多 64 个字符")
        else:
            fields["player_name"] = player_name

    mate_updates = []
    for number, mate in enumerate(storage.teammates_of(db(), match_id), 1):  # number：表单上写的"队友 1 / 2"，顺序和页面一样
        slot = mate["slot"]
        name_key, id_key = f"mate_name_{slot}", f"mate_id_{slot}"
        if name_key not in request.form and id_key not in request.form:
            continue
        name = " ".join(request.form.get(name_key, "").split()) or None
        player_id = request.form.get(id_key, "").strip() or None
        if name and len(storage.name_key(name)) > 64:
            errors.append(f"队友 {number} 的游戏名最多 64 个字符")
        # 只认半角 0–9：isdigit() 也认全角数字（中文输入法全角时打的"０１６"），存进去和识别读到的"016"对不上，同一个人会被拆成两个
        if player_id and not (player_id.isascii() and player_id.isdigit() and len(player_id) <= 32):
            errors.append(f"队友 {number} 的 ID 只能填 0–9 的数字（半角，最多 32 位）")
        mate_updates.append((slot, {"name": name, "player_id": player_id}))

    if errors:
        flash("没有保存：" + "；".join(errors), "error")
        return back_to_list(open=match_id)

    if row is not None:  # 记下改过哪几项（只记改了哪项，不记原来的值；匿名统计的"识别情况"用，见 telemetry.py）
        edited = {f for f in (row["edited"] or "").split(",") if f} | {
            k for k in EDITABLE if fields[k] != row[k]
        } | {k for k in ("mode", "map", "player_name") if k in fields and fields[k] != row[k]}
        if edited:
            fields["edited"] = ",".join(sorted(edited))
    fields["needs_review"] = 0  # 人工确认过了，不再标记待确认（review_note 保留，记录当初为什么待确认）
    deleted = screenshots.discard(db(), row)  # 确认过了，截图不再需要（原则 2）；总结页截图留着
    for slot, mate_fields in mate_updates:
        storage.update_teammate(db(), match_id, slot, mate_fields)
    if deleted:
        fields["evidence_path"] = None
    storage.update_match(db(), match_id, fields)
    flash(f"已保存第 {match_id} 号对局" + ("，截图已删除" if deleted else ""), "ok")
    return back_to_list()


@routes.post("/matches/<int:match_id>/delete")
def delete(match_id):
    deleted = screenshots.discard(db(), storage.get_match(db(), match_id), removing=True)
    storage.delete_match(db(), match_id)
    flash(f"已删除第 {match_id} 号对局" + ("和它的截图" if deleted else ""), "ok")
    return back_to_list()


@routes.route("/evidence/<int:match_id>")
def evidence(match_id):
    """显示某一局的识别依据截图。只能看数据库里登记过的截图，不能随意读电脑上的文件。"""
    row = storage.get_match(db(), match_id)
    if row is None or not row["evidence_path"]:
        abort(404)
    path = data_absolute(row["evidence_path"])  # 相对路径按数据文件夹找
    if not in_captures(path) or not path.is_file():  # 只发截图文件夹里的文件
        abort(404)
    return send_file(path.resolve())
