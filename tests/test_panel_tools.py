"""「工具」页（panel_tools.py、tools.html，2026-12-02 用户定的：一个长期的百宝箱）和第一个工具「启动项」
（launch_options.py、tools_launch.html）。

- 侧边栏在"电竞"下面多一项"工具"；工具页一页卡片，「启动项」那张点了进 /tools/launch-options
- 启动项页上侧边栏的"工具"照样是选中的（读屏念"当前一组"），左上角"← 工具"
- 清单本身：每项的 id 不重复（存在玩家电脑上）、参数里的 {数字} 都有对应的输入框、默认值在范围里、
  "选一个"的组至少两项；核实过已经没用或说法不对的（DX12 那条、-resX、-freq……）不在里面（用户定的：不放）
- 页面上：每一项的参数、要填数字的默认值；右边的框、复制、贴到哪儿（Steam、EA App）；最下面感谢 shengerq，
  点名字用浏览器打开他的 GitHub
- 启动项清单、工具页路由里不直接读写文件、不打开程序、不读注册表（launch_options.py、panel_tools.py）；
  游戏设置的本机读写在 apex_config_files.py 等里，要玩家预览确认、退出游戏才写，写前备份到数据文件夹的
  data/apex-config-backups（只留最近 20 次）；只读文件、链接（符号链接、目录联接）里的配置不碰，短文件名路径照常读。
  Steam 启动项只读（2026-12-05 用户定的：只读取 + 复制），没有预览、写入的接口
- 匿名统计的页面时长里有这两页

- 模板拆成了这些片段（只改其中某个片段时，run_all --quick 靠这一行认出来要跑这组）：`_tools_launch_mine.html`、`_tools_launch_copy.html`、`_tools_launch_dialogs.html`、`_tools_launch_pick_script.html`、`_tools_launch_copy_script.html`、`_tools_launch_tips_script.html`

运行：python tests/test_panel_tools.py
"""

import ctypes
import json
import os
import re
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）
from _bootstrap import panel_css

import launch_options
import panel_app
import panel_tools
import paths
import steam_nicknames
import game_aspect
import apex_config_edit
from apex_config_files import ConfigFile, write_changes
from apex_config_edit import ConfigError
import storage
import telemetry

ROOT = Path(__file__).resolve().parent.parent
GONE = ("-eac_launcher_settings", "-resX", "-resY", "-freq", "-forcenovsync", "-high", "+r_drawparticles",
        "+cl_ragdoll_collide", "+miles_channels", "-noforcem", "-dev",
        # 反馈版 #94 提的：游戏程序里没有这几个参数（12-04 在 r5apex_dx12.exe 里搜过）
        "-threads", "-preload", "-maxthreads", "+m_rawinput")  # 核实下来没用、有风险或说不清的


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def checks():
    out = {}
    client = panel_app.app.test_client()

    nav = [label for _, label in panel_app.NAV]
    out["侧边栏：\"工具\"在\"电竞\"下面"] = nav.index("工具") == nav.index("电竞") + 1

    tools = client.get("/tools")
    html = tools.get_data(as_text=True)
    side = re.search(r'<a href="/tools"[^>]*>', html)
    out["工具页能打开，侧边栏的\"工具\"是当前页"] = tools.status_code == 200 and bool(side) and 'aria-current="page"' in side.group(0)
    out["工具页：「启动项」卡片链到 /tools/launch-options"] = 'href="/tools/launch-options"' in html and "启动项" in text(html)
    for path, label in (("apex-settings", "游戏设置方案"), ("apex-help", "语音包与启动排查")):
        route = f"/tools/{path}"
        detail = client.get(route)
        detail_html = detail.get_data(as_text=True)
        detail_side = re.search(r'<a href="/tools"[^>]*>', detail_html)
        out[f"{label}：工具卡片、子页和侧边栏"] = (
            f'href="{route}"' in html and detail.status_code == 200 and label in text(detail_html)
            and bool(detail_side) and 'aria-current="true"' in detail_side.group(0))
    out["游戏设置方案的脚本可以加载"] = client.get("/static/tools_apex_settings.js").status_code == 200

    detail = client.get("/tools/apex-settings")
    out["游戏设置方案：打开页面时不出现 Steam 账号和启动项"] = (
        b'id="apex-steam-read"' not in detail.data and b'name="launch"' not in detail.data)
    script = (ROOT / "panel" / "static" / "tools_apex_settings.js").read_text(encoding="utf-8")
    out["游戏设置方案：分辨率下面说明菜单里没有的会被改回去、拉伸分辨率要把 videoconfig.txt 设成只读"] = (
        "游戏菜单里没有的分辨率" in script and "videoconfig.txt 设成只读" in script)
    source = r'''"users"
    {
        "76561197960265729" { "AccountName" "private" "PersonaName" "中文 \"昵称\"" }
        "76561197960265730" { "PersonaName" "中文 \"昵称\"" }
        "76561197960265731" { "PersonaName" "另一位" }
    }'''
    out["Steam 登录列表：保留昵称和引号，同名账号可分别选择"] = (
        steam_nicknames._accounts(source) == {"1": '中文 "昵称"', "2": '中文 "昵称"', "3": "另一位"})
    with TemporaryDirectory() as directory:
        out.update(local_config_checks(client, Path(directory)))

    page = client.get("/tools/launch-options")
    html = page.get_data(as_text=True)
    out["Steam 启动项：启动项页有读取账号、选账号、读取启动项，没有\"应用到 Steam\"和写入确认弹窗（只读取 + 复制）"] = (
        all(f'id="{name}"' in html for name in ("apex-steam-read", "apex-steam-dialog", "apex-steam-account", "apex-steam-load"))
        and not any(name in html for name in ("apex-steam-apply", "apex-config-dialog", "应用到 Steam")))
    words = text(html)
    side = re.search(r'<a href="/tools"[^>]*>', html)
    out["启动项页能打开，侧边栏的\"工具\"选中（当前一组）"] = (
        page.status_code == 200 and bool(side) and "active" in side.group(0) and 'aria-current="true"' in side.group(0))
    out["启动项页：左上角\"← 工具\"回到工具页"] = re.search(r'class="back-link" href="/tools">.*?工具</a>', html, re.S) is not None

    ids = [item["id"] for _, _, item in launch_options.entries()]
    out["清单：每项的 id 不重复"] = len(ids) == len(set(ids)) and len(ids) >= 10
    fields_ok = True
    for _, _, item in launch_options.entries():
        keys = [f["key"] for f in item.get("fields", ())]
        if sorted(launch_options.FIELD.findall(item["args"])) != sorted(keys):
            fields_ok = False
        for f in item.get("fields", ()):
            if not (f["min"] <= f["default"] <= f["max"]):
                fields_ok = False
    out["清单：参数里的 {数字} 都有输入框，默认值在范围里"] = fields_ok
    sets = [s for g in launch_options.GROUPS for s in g["sets"]]
    out["清单：\"选一个\"的组至少两项"] = all(len(s["options"]) >= 2 for s in sets) and len(sets) >= 3
    every = " ".join(item["args"] for _, _, item in launch_options.entries())
    out["清单：核实下来没用、有风险的不在里面（DX12 那条、-resX、-freq……）"] = not any(bad in every for bad in GONE)
    out["清单：分辨率用 -w / -h，中文配音是 mandarin（游戏文件夹里有 general_mandarin.mstr）"] = (
        "-w {w} -h {h}" in every and "+miles_language mandarin" in every)
    voice_set = next(s for g in launch_options.GROUPS for s in g["sets"] if s["id"] == "voice")
    out["清单与页面：配音语言精简说明并链到「语音包与启动排查」，三个选项不写文件名"] = (
        "语音包与启动排查" in voice_set["note"] and "进不了游戏" in voice_set["note"] and "删掉" in voice_set["note"]
        and '<a class="text-link" href="/tools/apex-help">语音包与启动排查</a>' in html
        and all(".mstr" not in opt["note"] and "audio\\ship" not in opt["note"] for opt in voice_set["options"]))
    help_html = client.get("/tools/apex-help").get_data(as_text=True)
    steam_voice_section = re.search(r"<section[^>]*>\s*<h2>Steam 语音包</h2>.*?</section>", help_html, re.S)
    steam_voice_text = text(steam_voice_section.group(0)) if steam_voice_section else ""
    out["语音包与启动排查：Steam 栏说明切回语言会删刚下的语音文件、备份 general_japanese .mstr 及更新后先删启动项"] = (
        bool(steam_voice_section)
        and "切回语言后 Steam 会删掉刚下的语音文件" in steam_voice_text
        and "audio\\ship" in steam_voice_text and "general_japanese" in steam_voice_text and ".mstr" in steam_voice_text
        and "先删掉配音启动项" in steam_voice_text
        and "验证文件完整性" not in steam_voice_text)
    out["清单：N 卡低延迟写对了（gfx_nvnUseLowLatency 中间是下划线，反馈版 #94 写成了空格）"] = (
        "+gfx_nvnUseLowLatency 1" in every and "+gfx nvn" not in every)
    out["清单：视野是\"选一个\"，约 120 是 1.7、约 116 是 1.6325（12-04 用户同意加）"] = (
        html.count('data-set="fov"') == 2 and "+cl_fovScale 1.7" in every and "+cl_fovScale 1.6325" in every)

    out["页面：每一项都在、写着参数（要填数字的先填默认值）"] = all(
        f'data-id="{item["id"]}"' in html and item["preview"] in html for _, _, item in launch_options.entries())
    fps = next(item for _, _, item in launch_options.entries() if item["id"] == "fps_cap")
    out["页面：锁帧默认 144，输入框限 30–1000"] = (fps["preview"] == "+fps_max 144"
                                            and re.search(r'value="144" data-min="30" data-max="1000"', html) is not None)
    out["页面：\"选一个\"的组标出来了，同组的几项带同一个 data-set"] = (
        "选一个" in words and html.count('data-set="window"') == 3 and html.count('data-set="voice"') == 3)
    out["页面：右边的框（已选几项、清空、复制、自己加）"] = all(
        f'id="{name}"' in html for name in ("lo-count", "lo-clear", "lo-cmd", "lo-copy", "lo-extra"))
    out["页面：启动项可以粘贴导入，有撤销入口"] = all(
        f'id="{name}"' in html for name in ("lo-import-form", "lo-import", "lo-import-undo"))
    out["页面：贴到哪儿写了 Steam 和 EA App"] = "贴到哪儿" in words and "启动选项" in words and "高级启动选项" in words
    credit = re.search(r'<p class="lo-credit">.*?</p>', html, re.S)
    out["页面最下面：感谢 shengerq，点名字用浏览器打开他的 GitHub"] = bool(credit) and (
        'href="https://github.com/shengerq" target="_blank" rel="noopener noreferrer"' in credit.group(0)
        and "感谢" in credit.group(0))
    out["页面：选了什么记在 localStorage 的 evo-launch，读写都包了 try"] = (
        'var KEY = "evo-launch"' in html and html.count("try {") >= 2)

    code = (Path(launch_options.__file__).read_text(encoding="utf-8")
            + Path(panel_tools.__file__).read_text(encoding="utf-8"))
    out["启动项清单、工具页路由里不直接读写文件、不打开程序、不读注册表（本机配置都交给 apex_config_files，要先预览确认）"] = not re.search(
        r"\bopen\(|read_text|write_text|subprocess|os\.startfile|Path\(|winreg", code)

    out["匿名统计：工具页和启动项页算页面时长"] = (
        telemetry.PAGES.get("tools.page") == "tools" and telemetry.PAGES.get("tools.launch") == "launch_options")
    css = panel_css()
    out["样式：要填数字的输入框没选上时藏起来（.lo-fields[hidden] 不被 display: flex 盖掉）"] = re.search(
        r"\.lo-fields\[hidden\]\s*\{\s*display:\s*none", css) is not None
    return out


def local_config_checks(client, root):
    out = {}
    video = root / "local" / "videoconfig.txt"
    profile = root / "profile" / "profile.cfg"
    settings = video.with_name("settings.cfg")
    steam = root / "Steam" / "userdata" / "123" / "config" / "localconfig.vdf"
    for file in (video, profile, steam):
        file.parent.mkdir(parents=True)
    video.write_bytes('"VideoConfig"\r\n{\r\n\t"setting.configversion" "10"\r\n\t"setting.sound_volume" "0.50"\r\n}\x00'.encode("utf-16"))
    profile.write_bytes(b'reticle_color ""\r\n')
    settings.write_bytes(b'bind_US_standard "MOUSE2" "+toggle_zoom" 0\r\nmouse_sensitivity "2"\r\nuntouched "yes"\r\n')
    steam.write_bytes(b'"UserLocalConfigStore" { "Software" { "Valve" { "Steam" { "apps" { "42" { "LaunchOptions" "other" }'
                      b' "1172470" { "LaunchOptions" "-novid +custom \\"two  spaces\\" C:\\\\test" } } } } } }')
    token = panel_app.app.config["TOKEN"]

    def post(scope, action, **data):
        return client.post(f"/tools/apex-settings/local/{scope}/{action}", data={"token": token, **data})

    backup_root = root / "backups"
    with (patch.object(game_aspect, "VIDEO_CONFIG", video), patch.object(paths, "DB_DIR", backup_root),
          patch.object(steam_nicknames, "login_list", return_value=(root / "Steam", {"123": "测试昵称"})),
          patch("game_detect.process_names", return_value={"explorer.exe"}) as processes):
        out["本机配置：读到音量和灵敏度"] = post("game", "read").json["values"] == {
            "masterVolume": 50, "mouseSens": 2, "mouseAim": "切换"}
        requested = json.dumps({"mouseSens": 1.25, "masterVolume": 60, "reticle": "#ff1000", "mouseAim": "按住"})
        preview = post("game", "preview", changes=requested).json
        original = {path.name: path.read_bytes() for path in (video, profile, settings)}
        out["本机配置：预览给出差异，执行需要有效预览"] = (
            len(preview["changes"]) == 4 and post("game", "apply", preview="invalid").status_code == 400
            and not backup_root.exists())
        processes.return_value = {"r5apex.exe"}
        out["本机配置：游戏运行时禁止写入"] = post("game", "apply", preview=preview["preview"]).status_code == 400
        processes.return_value = {"explorer.exe"}
        settings.write_bytes(original[settings.name] + b'changed "1"\r\n')
        out["本机配置：预览后文件有变化时拒绝应用"] = post("game", "apply", preview=preview["preview"]).status_code == 400
        settings.write_bytes(original[settings.name])
        applied = post("game", "apply", preview=preview["preview"])
        updated = post("game", "read").json
        out["本机配置：应用后读回一致，保留未知项、编码和尾部 NUL，原件已备份"] = (
            applied.status_code == 200 and updated["values"] == {"masterVolume": 60, "mouseSens": 1.25, "mouseAim": "按住"}
            and updated["colors"] == {"reticle": "#ff1000"} and b'untouched "yes"\r\n' in settings.read_bytes()
            and video.read_bytes() == original[video.name].replace('"0.50"'.encode("utf-16-le"), '"0.6"'.encode("utf-16-le"))
            and all((Path(applied.json["backup"]) / name).read_bytes() == raw for name, raw in original.items()))
        out["本机配置：原件备份在数据文件夹的 data/apex-config-backups 里"] = (
            Path(applied.json["backup"]).parent == backup_root / "apex-config-backups")
        out["本机配置：拒绝未知字段和非法数值"] = all(
            post("game", "preview", changes=json.dumps(changes)).status_code == 400
            for changes in ({"arbitrary": 1}, {"mouseSens": 100}, {"mouseSens": True}))

        selection = post("steam", "read").json["accounts"][0]
        selected = selection["key"]
        old_steam = steam.read_bytes()
        out["Steam 启动项：列出账号只给昵称和加了密的编号，读出选中账号的 Apex 那一行（不是别的游戏的）"] = (
            set(selection) == {"key", "name"} and selected != "123" and selection["name"] == "测试昵称"
            and post("steam", "read", account=selected).json == {"launch": r'-novid +custom "two  spaces" C:\test'}
            and post("steam", "read", account="not-a-key").status_code == 400)
        # 2026-12-05 用户定的：Steam 只读取 + 复制，Evo 不写 Steam 的文件
        refused = [post("steam", action, account=selected, changes=json.dumps({"launch": "-novid"}), preview="x")
                   for action in ("preview", "apply")]
        out["Steam 启动项：只读，没有预览、写入的接口，Steam 的文件一个字节没变"] = (
            all(response.status_code == 404 for response in refused) and steam.read_bytes() == old_steam
            and not (backup_root / "apex-config-backups" / "steam").exists())

    from apex_config_files import KEEP_BACKUPS
    prune_root = root / "prune"
    with patch("apex_config_files.KEEP_BACKUPS", 3):
        made = [Path(write_changes([(ConfigFile.read(settings), settings.read_bytes())], prune_root, lambda: None))
                for _ in range(5)]
    kept = sorted(prune_root.glob("backup-*"))
    out[f"本机配置：备份只留最近 {KEEP_BACKUPS} 次（这里改成 3 次试：写 5 次留最后 3 个）"] = (
        KEEP_BACKUPS == 20 and kept == sorted(made[-3:]))

    originals = [ConfigFile.read(path) for path in (video, settings)]
    from apex_config_files import _atomic

    def fail_second(path, raw):
        if path == settings:
            raise OSError("test")
        _atomic(path, raw)

    with patch("apex_config_files._atomic", side_effect=fail_second):
        try:
            write_changes([(item, b"new") for item in originals], backup_root / "rollback", lambda: None)
        except ConfigError:
            out["本机配置：第二个文件写入失败时恢复第一个文件"] = all(item.path.read_bytes() == item.raw for item in originals)
        else:
            out["本机配置：第二个文件写入失败时恢复第一个文件"] = False

    before = settings.read_bytes()
    settings.chmod(stat.S_IREAD)
    try:
        write_changes([(ConfigFile.read(settings), b"new")], backup_root / "readonly", lambda: None)
    except ConfigError as error:
        message = str(error)
    else:
        message = ""
    finally:
        settings.chmod(stat.S_IREAD | stat.S_IWRITE)
    out["本机配置：只读文件不改，提示可能是为拉伸分辨率设的、要先取消只读"] = (
        settings.read_bytes() == before and "settings.cfg 被设成了只读" in message
        and "拉伸分辨率" in message and "取消只读" in message)
    out.update(link_checks(root))
    out.update(measured_checks(client, root))
    return out


# 2026-12-04 在游戏里逐档调整后读 videoconfig.txt 的实测值（docs/面板.md「游戏设置的实测数值」）
MEASURED_ADAPTIVE = {10: (95000, 98000), 25: (38000, 39200), 30: (31668, 32667), 60: (15834, 16333), 100: (9500, 9800)}
MEASURED_TEXTURE = {"无": ("0", "2"), "很低": ("160000", "1"), "低": ("300000", "0"), "中": ("600000", "0"),
                    "高": ("1000000", "0"), "很高": ("2000000", "0"), "超高": ("3000000", "0")}
MEASURED_EFFECTS = {"低": ("0", "3", "2"), "中": ("1", "0", "1.75"), "高": ("2", "0", "1")}


def measured_checks(client, root):
    out = {}
    out["自适应分辨率：目标 → 帧时间和实测的 5 组一致，反过来也读得回；对不上的值留空"] = (
        all(apex_config_edit.adaptive_frame_times(t) == pair for t, pair in MEASURED_ADAPTIVE.items())
        and all(apex_config_edit.adaptive_target(str(lo), str(hi)) == t for t, (lo, hi) in MEASURED_ADAPTIVE.items())
        and apex_config_edit.adaptive_target("15000", "16500") is None
        and apex_config_edit.adaptive_target("", "9800") is None)
    out["纹理串流预算、特效细节的数值表和实测一致（不碰 dynamic_streaming_budget）"] = (
        apex_config_edit.TEXTURE == MEASURED_TEXTURE
        and "setting.dynamic_streaming_budget" not in apex_config_edit.TEXTURE_KEYS
        and {label: (raw, *apex_config_edit.PARTICLE_FALLBACK[raw]) for raw, label in
             apex_config_edit._enum(apex_config_edit.ENUMS["effects"][2]).items()} == MEASURED_EFFECTS)

    folder = root / "measured" / "local"
    folder.mkdir(parents=True)
    video = folder / "videoconfig.txt"
    keys = {"configversion": "10", "mat_antialias_mode": "12", "mat_vsync_mode": "0", "mat_backbuffer_count": "1",
            "dvs_enable": "0", "dvs_gpuframetime_min": "15000", "dvs_gpuframetime_max": "16500",
            "stream_memory": "600000", "mat_picmip": "0", "dynamic_streaming_budget": "1",
            "particle_cpu_level": "0", "cl_particle_fallback_base": "3", "cl_particle_fallback_multiplier": "2"}
    video.write_text('"VideoConfig"\n{\n' + "".join(f'\t"setting.{k}"\t\t"{v}"\n' for k, v in keys.items()) + "}\n",
                     encoding="utf-8")
    token = panel_app.app.config["TOKEN"]

    def post(action, **data):
        return client.post(f"/tools/apex-settings/local/game/{action}", data={"token": token, **data})

    with (patch.object(game_aspect, "VIDEO_CONFIG", video), patch.object(paths, "DB_DIR", root / "measured-backups"),
          patch("game_detect.process_names", return_value={"explorer.exe"})):
        before = post("read").json["values"]
        preview = post("preview", changes=json.dumps({"adaptiveFps": 30, "texture": "很低", "effects": "中"})).json
        applied = post("apply", preview=preview["preview"])
        after = post("read").json["values"]
    text_after = video.read_text(encoding="utf-8")
    out["本机配置：写自适应 30、纹理很低、特效中，写进去的就是游戏实测的值，读回一致"] = (
        before.get("adaptiveFps") == 0 and before.get("texture") == "中" and before.get("effects") == "低"
        and applied.status_code == 200
        and all(f'"setting.{k}"\t\t"{v}"' in text_after for k, v in {
            "dvs_enable": "1", "dvs_gpuframetime_min": "31668", "dvs_gpuframetime_max": "32667",
            "stream_memory": "160000", "mat_picmip": "1", "dynamic_streaming_budget": "1", "particle_cpu_level": "1",
            "cl_particle_fallback_base": "0", "cl_particle_fallback_multiplier": "1.75"}.items())
        and after.get("adaptiveFps") == 30 and after.get("texture") == "很低" and after.get("effects") == "中")
    return out


def link_checks(root):
    """路径检查：上层文件夹是目录联接时拒绝（提示写出是哪一级）；Windows 短文件名（XXXXXX~1）的路径照常读。"""
    out = {}
    real = root / "real-saved-games"
    (real / "Apex" / "local").mkdir(parents=True)
    raw = b'"VideoConfig"\r\n{\r\n}\r\n'
    (real / "Apex" / "local" / "videoconfig.txt").write_bytes(raw)
    link = root / "linked-saved-games"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], capture_output=True).returncode == 0
    try:
        message = ""
        if made:
            try:
                ConfigFile.read(link / "Apex" / "local" / "videoconfig.txt")
            except ConfigError as error:
                message = str(error)
        out["本机配置：上层文件夹是目录联接时不读，提示里写出是哪一级（「linked-saved-games」）"] = (
            made and "「linked-saved-games」" in message and "目录联接" in message)
    finally:
        if link.is_junction():
            os.rmdir(link)  # 只删联接本身，不碰里面的东西

    folder = root / "a long folder name for short path"
    folder.mkdir()
    target = folder / "videoconfig.txt"
    target.write_bytes(raw)
    buffer = ctypes.create_unicode_buffer(1024)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(target), buffer, len(buffer))
    short = buffer.value if 0 < length < len(buffer) else ""
    if not short or short.casefold() == str(target).casefold():
        print("  ⏭ 跳过：这个盘没有 Windows 短文件名（8.3 名字关掉了），没法试短文件名路径")
    else:
        try:
            ok = ConfigFile.read(Path(short)).raw == raw
        except ConfigError:
            ok = False
        out[f"本机配置：路径里有 Windows 短文件名（{Path(short).parent.name}）时照常读，不误判成链接"] = ok
    return out


def main():
    print("工具页和启动项（侧边栏、卡片、清单、页面、感谢、本机配置读写、页面时长）")
    db = storage.DB_PATH.parent / "tools-test.db"
    storage.connect(db).close()
    panel_app.app.config["DB"] = str(db)
    return report(checks())


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
