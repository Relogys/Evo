"""运行测试：平时 python tests/run_all.py --quick 只跑和改动有关的组；python tests/run_all.py 跑全部（约 4 分钟，发版时）；--model 跑所有整局重放

什么时候跑哪一档、什么时候只跑相关的一组（python tests/test_xxx.py）、什么时候不用跑：见 docs/测试SOP.md。
全部 ✅ 才说明没改坏。结果表里每一组后面写着用了几秒。tests/ 里的 test_*.py 都会跑：TESTS 里写了名字的按 TESTS 的顺序，
没写的排在后面、名字取文件开头说明的第一句（2026-12-05：有 4 组忘了登记，发版跑全部时一直没跑）。

--quick（2026-12-05 用户定的："不发版、攒着更新的时候不用全量测试"）：平时改完用。全部的八成时间花在整局重放上
（用 fake_game 喂截图、把整个模型从头跑一遍的 26 组），所以平时不跑整局重放，留给发版（release.py 跑全部）。看 git 里还没提交的改动：
- 改了 code/ 里的程序（tests/ 里的帮手如 fake_game 也算）：跑顺着 import 能走到它的组（间接 import 的也算）
- 改了 config/ 里的 xxx.json：算作改了读它的程序（同 --model）；参照图这些认不出是谁读的，当作模型全改了
- 改了别的文件（tools/ 的脚本、panel/ 的页面……）：跑测试文件里写着这个文件名的组
- 改了某个 test_*.py、tests/ 里的正确答案（CSV、JSON）：跑这一组、读这份答案的组（是整局重放也跑）
- 整局重放只跑最短的一组（SMOKE_REPLAY，约 20 秒），而且只在它用到了改到的程序时跑（页面、电竞、更新这些它用不到，不跑）
- 没有组管到的改动、改了服务器（server/，要跑 node 的测试）：最后单独列出来
- 没有还没提交的改动、读不到 git：跑所有不是整局重放的组，加上最短的一组整局重放（约 1 分钟）
只改文档（.md、docs/、release/、.github/）不用跑。

几组同时跑（2026-11-21 用户要的：以前一组接一组，全部要 15 分钟）：每组单独一个进程（各自的临时数据文件夹，互不干扰），
默认同时跑 CPU 线程数的一半（-j N 改；-j 1 就是一组接一组）。上次用时久的先跑（记在 build/test_times.json，不进 git），
总时间最短；每组跑完就把它的输出整段打出来，最后的结果表照 TESTS 的顺序。一组 20 分钟没跑完当作卡住了，算没通过。

--model（2026-11-21 用户要的："只是改了录像，为什么还要测直播"）：核心模型（CORE_MODEL_MODULES）和录像（RECORDING_MODULES）
两组模块算模型。看 git 里还没提交的改动（含新文件），跑两种组：
① 测试文件里直接 import 了改到的程序的组；② 用 fake_game 喂截图、整局重放的组（FAKE_GAME_MODEL 里那几个；它们把整个模型
从头跑一遍）。
- 改了 config/ 里的 xxx.json（或 config/lang/<语言>/xxx.json）：算作改了读它的程序（code/ 里写着 "xxx.json" 的那几个）；
  参照图（config/templates/）这些认不出是谁读的，当作模型全改了
- 只改了"录像"一节的程序（含它们读的 recording.json）：整局重放只跑一组（SMOKE_REPLAY）。重放时录像是关着的，测不到录像；
  录像关着时什么都不做，由 test_recorder 查
- 没有还没提交的改动、读不到 git：当作模型全改了
新加的测试不用登记，自动按 import 判断。

测试用的截图不提交到仓库（太大，而且有其他玩家的名字和 ID），只在开发者电脑上项目文件夹的 captures/ 里；
找不到截图的测试会显示"跳过"。测试文件只 import 项目代码，项目代码不 import 测试，所以测试不会被打进安装包。
"""

import ast
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

TESTS = {"总结页停留": "test_summary_page", "轻量（按需加载模型）": "test_light", "整晚重放": "test_replay",
         "录像重放（把整局录像喂给记录程序，看只靠录像记下的五项对不对）": "test_replay_recordings",
         "传奇识别": "test_legends", "玩家名（区分账号）": "test_player_name", "多账号（对照表和弹窗）": "test_accounts",
         "队友（读卡片、队友表、战绩页）": "test_teammates", "截图留不留": "test_screenshots", "段位": "test_ranks",
         "源码运行（战绩记进安装版）": "test_source_run", "淘汰画面（名次入库、和总结页/经验值页核对）": "test_eliminated",
         "0.3.0 新流程（对局中、冠军、大厅校准、各来源优先级）": "test_in_match",
         "一键更新（下载、核对、安装、恢复、面板）": "test_updater",
         "录像共用的部分、剪高光、接进记录程序（设置、码率、超过上限；合成测试录像剪高光、快速剪辑；ffmpeg 跟着退；没有 ffmpeg 就只跑一部分）": "test_recorder",
         "录像页（导航什么时候有、列表、播放页的时间轴和事件、拖动、删除、战绩页的看录像按钮）": "test_recordings_page",
         "国内渠道 Mirror酱（问版本、检查更新、一键更新、增量包、设置页、发版的文件清单）": "test_mirrorchyan",
         "WebView2 检查（没有时问要不要装、不装用浏览器、不用 IE 内核、去掉 DLL 的下载标记）": "test_webview2",
         "窗口的启动画面（网页出来之前不是一块黑、颜色跟着主题、那行字的字体）": "test_splash",
         "游戏画面比例（16:10、4:3：换算、自动检测、设置页、整局重放）": "test_aspect",
         "游戏画面比例的核对（视频设置文件写错时看画面换、截图文件夹记下的比例和画面对得上）": "test_aspect_check",
         "第 31 赛季的新界面（简体、16:10：大厅、经验值页改写成'RP'，一局排位整段重放）": "test_season31",
         "游戏语言（规则按语言分开、认出游戏语言、设置页选游戏语言、匹配局不补段位）": "test_game_lang",
         "英文游戏画面（排位、匹配两局整段重放）": "test_english",
         "繁体中文游戏画面（匹配两局、排位一局整段重放）": "test_traditional",
         "外卡（Wildcard）：简中和繁中整局回放、模式口径": "test_wildcard",
         "统计对账（排位、匹配、外卡、未知各一局：本机和全体玩家口径一致，要 Node.js）": "test_mode_stats",
         "简体中文的匹配局（'三人赛'横幅、'未上榜'大厅，一局整段重放）": "test_simplified_pubs",
         "数据文件夹（放在哪里、搬家、指路文件、老玩家自动搬）": "test_data_move",
         "传奇头像（图标、许可文件、战绩页和总览页）": "test_legend_icons",
         "开机自动启动（启动项、任务管理器里关掉、换了位置、被拦住、面板）": "test_autostart",
         "提示音（声音文件、开关、什么时候响、记录程序、设置页）": "test_sounds",
         "分享战绩（三种卡片、不写队友名字、对话框、保存图片）": "test_share",
         "数据页（常一起玩的队友、传奇表现）": "test_stats_page",
         "数据页\"全体玩家\"（开了匿名统计才能看、下载汇总、和自己比、筛选、连不上）": "test_global_stats",
         "六维图（和同分段的玩家比、没开匿名统计时锁住、后台下载）": "test_radar",
         "总览页\"关注我\"（B 站、小黑盒、Evo 官网）、右上角派圈助手、设置页支持我和鸣谢卡片": "test_follow",
         "鸣谢卡片的贡献者名单和头像（按合并的 PR 数排前五、头像统一成 PNG、变了才改文件、面板读文件）": "test_contributors",
         "总览页的地图轮换（下载、中文名、倒计时、过了点、连不上、设置页的开关）": "test_map_rotation",
         "开发者公告（和检查新版本共用开关、读公告、显示规则、托盘提醒、公告卡片）": "test_notice",
         "赛事数据（赛事文件的格式和下载、查开播状态、抖音签名、发赛事数据的脚本）": "test_esports",
         "协作网页生成的赛事文件和 tools/esports.py 的一模一样（要 Node.js，没有就跳过）": "test_team_publish",
         "赛事页（导航、三块、没读到、几位选手在播）": "test_esports_page",
         "看直播页（页面、名单、给脚本的数据、开播状态接口、Apex 接口）": "test_esports_watch",
         "在 Evo 窗口里播斗鱼（FLV 拆标签和接续、斗鱼取地址、面板的两个接口）": "test_watch_play",
         "B站扫码登录和 B站原画（加密保存、二维码、登录、取地址、面板的登录接口）": "test_bili_login",
         "斗鱼登录和斗鱼原画（读 Cookie、续期、带着登录取地址、登录窗口、面板的登录接口）": "test_douyu_login",
         "HLS 中转（看直播页播 B站：播放列表和 TS 接成一条流）": "test_hls_relay",
         "弹幕（斗鱼、B站：要连哪里、面板的接口、页面上的开关）": "test_danmaku",
         "抖音的弹幕（签名、protobuf、WebSocket、转给页面）": "test_douyin_chat",
         "电竞页的关注和开播通知（谁刚开播、名单、接口、页面、托盘里的线程）": "test_follow_alerts",
         "推荐主播（认地址、本机先查、发出去的、服务器挡回来的、连不上、页面和入口）": "test_recommend",
         "最常用武器（认武器、计时、记进数据库、数据页）": "test_weapons",
         "匿名统计（同意了才发、只发说好的几项、日活、重发改过的局、Evo 的占用、连不上、面板）": "test_telemetry",
         "Evo 占用（读进程、现在的、对局中最近 10 局、侧边栏）": "test_usage",
         "电脑负担（可用内存、显存、显卡占用、Apex 和内置 OBS 的占用，写进日志）": "test_system_load",
         "侧边栏（导航、展开 / 收起、主题、切换账号、内容区按自己的宽度排）": "test_side",
         "测试工具（截屏、找 Evo、诊断信息、打包、看压缩包）": "test_tester",
         "截屏（dxcam 建不起来时：双显卡的笔记本设成节能、改用 mss）": "test_capture",
         "截屏方式（默认截整个屏幕、可选只抓 Apex 的窗口、中途改了换过去；只抓窗口用不了时退回；很久没看到游戏时重建）": "test_wgc_capture",
         "Apex 开在副屏上（Evo 只截主显示器）：总览页的提示条、日志": "test_game_window",
         "按赛季看（本赛季 / 上赛季：总览页、数据页、战绩页）": "test_season_ranges",
         "游戏里的数据页（认出、读两栏、核对，录入历史赛季数据用）": "test_season_stats",
         "录入历史赛季数据（新表、录入模式、记录程序读数据页）": "test_season_import",
         "\"赛季\"页面（录入按钮、待核对、保存、历史赛季表、设置页那一行）": "test_seasons_page",
         "局域网扫码传战绩（CSV 一致、一次性口令、取消和超时）": "test_phone_transfer",
         "联网出错的原因、国内备用线路的入口（GitHub 上没有备用线路时照旧；测试地址不走）": "test_net_route",
         "香港备用线路（直连不通换香港、记 30 分钟、4xx 不换、安装包不走、远程开关、第一次直连只等 5 秒、队徽地址）": "test_hk_route",
         "测试员 11-04 的截图（第 31 赛季 16:9、4:3：新地图、大厅分数、队友名字、经验值页段位）": "test_testers_1104",
         "网友 11-26 征集的截图（16:9 简体、繁体，16:10：外卡横幅、繁体'擊倒'、繁体剩余小队数，每张认对画面）": "test_adapt_1126",
         "训练小模型的素材和网页（分堆、考卷、训练用哪些答案、小模型读数、核对和成绩网页）": "test_train_data",
         "设置页「发送日志」/「导出日志」（打包、用户名换掉、发出去、出错、导出到桌面、按钮和接口）": "test_send_logs",
         "反馈版（反馈编号、页面和入口、列表和缓存、发帖、顶 / 举报 / 删、连不上）": "test_feedback",
         "工具页和启动项（侧边栏、卡片、清单、页面、感谢、本机配置读写、页面时长）": "test_panel_tools",
         "面板启动时挑端口（被占用的端口不硬绑、默认端口被占往后挑、全占满说一句、--port 被占报错）": "test_panel_port",
         "启动项的玩家方案（白名单对得上、列表、我的、分享、赞踩删、连不上、页面）": "test_community",
         "用玩家自己的 OBS 录（连 OBS 的控制接口、读 OBS 的设置、录完原样转 MP4、记录程序帮着打开 OBS、设置页的录制策略）": "test_obs",
         "内置 OBS 录像（设置翻译成 OBS 的、挑编码器、控制插件的管道、不联网；有精简版 OBS 时真录一段）": "test_obs_engine",
         "更新公告图（分组和网页、横版和抖音竖版出图、条数多时分两栏、太多时报错、publish.py 出不了图不停下；没有 Edge 跳过出图）": "test_release_card",
         "安装版（认得安装版、应用和功能里的登记、原地变成安装版、桌面快捷方式的提问；装了 Inno Setup 7 时真的编安装程序）": "test_installed",
         "发版时改官网下载区（安装程序、免安装版、两个 SHA-256；本机有官网时查真的官网）": "test_publish_site"}

# 云同步（微信小程序）和国内备用线路：2026-12-01 以前只在开发者电脑上，现在进 git 了
TESTS["云同步（二维码、绑定、上传、重传、删除、连不上、手机上解绑、账户页）"] = "test_cloud_sync"
TESTS["国内备用线路（经派圈助手的云环境取公开文件、记住连不上、两边都不行时说两边的原因）"] = "test_cloud_relay"
TESTS["Evo 账户和云备份（登录、钥匙失效、改昵称、换邮箱、退出、注销、备份、没变不传、恢复、坏的备份、合并、账户页、侧边栏的账户块）"] = "test_account"
PACK_TESTS = {
    "开箱视觉（OCR、按钮、奖励页、传家宝）": "test_pack_vision",
    "开箱计数（状态机、采集、凭证和独立日志）": "test_pack_counter",
    "开箱流水（数据库升级、账号保底、删除账号、备份合并和面板安全）": "test_pack_panel",
}
TESTS.update(PACK_TESTS)
TESTS["实战自动校准（首局、首箱和分辨率切换）"] = "test_ui_calibration_live_auto"
TESTS["官方区域优先（读得出来不用自动校准、读不出来才换、坏配置重启后照样停用、2 秒查一次校准文件夹）"] = "test_ui_calibration_official_first"
TESTS["素材池的侧边栏卡片和清理（卡片只剩去网站的入口、旧接口没了、删掉以前没传的截图和设置）"] = "test_pool_card"
TESTS["素材池的同步脚本（给训练的人批量下载：钥匙、只下截图、一样的只存一份、服务器上没了本机也删、对不上跳过、429 重试、中途停了接着下）"] = "test_pool_sync"
TESTS["更新日志（提交分类、草稿生成、幂等同步 CHANGELOG.md 与发版校验）"] = "test_changelog"
TESTS["赞助位（清单格式、下载和核对图片、挑哪一条、关掉、页面、接口、计数、上传工具）"] = "test_promo"
# 2026-12-01、12-02 加的 4 组忘了登记，0.8.2 发版跑全部时没跑（12-05 发现；现在没登记的也会跑，见开头的说明）
TESTS["电竞页的训练赛积分和每周总结（下载、60 秒内不重下、子页、选手、赛事通知、排序）"] = "test_scrims"
TESTS["总览页的猎杀线（谁能看到、先问一句、下载、卡片）"] = "test_predator_line"
TESTS["设置页的收支公示（什么时候下载、卡片、tools/finance.py）"] = "test_finance"
TESTS["找以前的战绩（新的数据文件夹没有战绩时找这台电脑上以前的、顶部问一次要不要接着用）"] = "test_old_data"


CORE_MODEL_MODULES = frozenset({
    "live_collect", "game_detect", "game_window", "wgc_capture", "wgc_winrt", "capture", "layout", "game_aspect",
    "game_lang", "screens", "summary_page", "teammates", "xp_page", "eliminated", "match_start",
    "lobby", "player_name", "in_match", "hud", "legends", "weapons", "post_match",
    "calibration", "ranks", "seasons", "screenshots", "modes", "season_stats", "season_rules",
    "season_import", "ocr",
    "pack_ocr", "pack_heirloom", "pack_vision", "pack_rewards", "pack_counter", "pack_watcher",
    "ui_calibration",  # 包括 page_calibrate 和大厅、经验值页、对局界面的校准模块
})
RECORDING_MODULES = frozenset({
    "recorder", "match_recording", "highlights", "obs_control", "obs_engine", "panel_recordings",
})
SMOKE_REPLAY = "test_simplified_pubs"  # 最短的一组整局重放（约 17 秒）：看记录程序带着改过的录像代码照样跑得通
FAKE_GAME_MODEL = {"run_collect", "FakeCamera", "FakeClock", "shot", "load", "SHOTS", "screen_ready", "MissingShots",
                   "BLACK"}  # fake_game 里喂截图、整局重放用的（ROOT、CODE、_TEMP、report 这些只是路径和打分，不算）


TIMES = ROOT / "build" / "test_times.json"  # 上次每组用了几秒：久的先跑
TIMEOUT = 20 * 60  # 一组超过这么久当作卡住了
SKIP_CODE = 3  # 子进程的退出码：0 通过、1 没通过（出错也是 1）、3 跳过


def code_module(path):
    """code/ 下的文件或子包 → 顶层导入名。"""
    return Path(Path(path).parts[1]).stem


def config_readers(path):
    """config/ 里改了的一个文件 → 读它的程序（模块名的集合）；认不出是谁读的返回 None。
    认得出的只有 config/xxx.json 和 config/lang/<语言>/xxx.json：code/ 里写着 "xxx.json" 的程序
    （load_config("xxx.json")、CONFIG_NAME = "xxx.json" 都是这样写的）。"""
    parts = Path(path).parts
    if not parts[-1].endswith(".json") or not (len(parts) == 2 or (len(parts) == 4 and parts[1] == "lang")):
        return None
    quoted = f'"{parts[-1]}"'
    readers = {code_module(code.relative_to(ROOT)) for code in (ROOT / "code").rglob("*.py")
               if quoted in code.read_text(encoding="utf-8")}
    return readers or None


def git_changes(*folders):
    """git 里还没提交的改动（含新文件）→ [(状态, 路径)]，状态如 "M"、"??"、"D"、"R"；读不到 git 返回 None。"""
    try:
        out = subprocess.run(["git", "-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=all",
                              "--", *folders], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return [(line[:2].strip(), line[3:].strip().split(" -> ")[-1].strip('"'))
            for line in out.stdout.splitlines() if line.strip()]


def changed_modules(model):
    """git 里还没提交的改动（含新文件）改到的程序 → (模块名的集合, 说明)。
    改到的 code/ 文件只算模型的；改了 config/ 算读它的程序（不管是不是模型）。当作模型全改了的情况见开头的说明。"""
    changes = git_changes("code", "config")
    if changes is None:
        return set(model), "读不到 git，当作模型全改了"
    paths = [path for _, path in changes]
    if not paths:
        return set(model), "没有还没提交的改动，当作模型全改了"
    changed = set()
    for path in paths:
        if path.startswith("config/"):
            readers = config_readers(path)
            if readers is None:
                return set(model), f"改了 {path}（认不出是哪个程序读的），当作模型全改了"
            changed |= readers
        elif path.startswith("code/") and path.endswith(".py") and code_module(path) in model:
            changed.add(code_module(path))
    return changed, "改到的：" + ("、".join(sorted(changed)) or "没有模型文件")


def test_uses(module):
    """这一组的测试文件 → (直接 import 的模块名, 是不是用 fake_game 喂截图、整局重放)。"""
    tree = ast.parse((HERE / f"{module}.py").read_text(encoding="utf-8"))
    imports, replay = set(), False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            base = node.module.split(".")[0]
            imports.add(base)
            replay = replay or (base == "fake_game" and any(a.name in FAKE_GAME_MODEL for a in node.names))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "fake_game" \
                and node.attr in FAKE_GAME_MODEL:
            replay = True
    # 开箱测试用几张合成帧，真实样本可选，和普通单元测试一起跑。
    return imports, replay and module not in PACK_TESTS.values()


def model_tests(tests):
    """--model：要跑的组和一行说明。"""
    model = model_modules()
    changed, note = changed_modules(model)
    replays = bool(changed & CORE_MODEL_MODULES)
    smoke = bool(changed) and not replays
    picked = {}
    for name, module in tests.items():
        imports, replay = test_uses(module)
        if imports & changed or (replay and (replays or (smoke and module == SMOKE_REPLAY))):
            picked[name] = module
    how = "整局重放都跑" if replays else ("只改了录像：整局重放只跑一组" if smoke else "不用跑整局重放")
    return picked, f"只跑用到模型的 {len(picked)} 组（共 {len(tests)} 组；{note}；{how}；跑全部去掉 --model）"


def model_modules():
    return set(CORE_MODEL_MODULES | RECORDING_MODULES)


QUIET = ("docs/", "release/", ".github/")  # --quick：只改了这些（和 .md）不用跑 Python 测试


def all_tests():
    """要跑的全部组：TESTS 在前，tests/ 里没登记的 test_*.py 排在后面，名字取文件开头说明的第一句。"""
    tests, known = dict(TESTS), set(TESTS.values())
    for path in sorted(HERE.glob("test_*.py")):
        # test_packs.py 是三组开箱测试的手动入口，三组各自纳入筛选。
        if path.stem not in known and path.stem != "test_packs":
            doc = (ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) or "").strip()
            name = doc.splitlines()[0].split("：")[0] if doc else path.stem
            tests[name if name not in tests else f"{name}（{path.stem}）"] = path.stem
    return tests


def module_files():
    """code/ 的程序和 tests/ 里的帮手（fake_game 这些，不含 test_*.py 和本文件）→ {模块名: 路径列表}。"""
    files = {}
    for path in (ROOT / "code").rglob("*.py"):
        files.setdefault(code_module(path.relative_to(ROOT)), []).append(path)
    files.update({path.stem: [path] for path in HERE.glob("*.py")
                  if not path.stem.startswith("test_") and path.stem != "run_all"})
    return files


def imported(path):
    """一个文件里 import 的模块名（写在函数里面的也算）。"""
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def reach(starts, graph):
    """从这几个模块出发，顺着 import 能走到的模块（含它们自己）。"""
    seen, todo = set(), list(starts)
    while todo:
        module = todo.pop()
        if module not in seen:
            seen.add(module)
            todo.extend(graph.get(module, ()))
    return seen


def quick_tests(tests, changes=None):
    """--quick：要跑的组和说明（几行）。changes 是 git_changes() 的结果，测这个函数时可以直接给。规则见开头的说明。"""
    changes = git_changes() if changes is None else changes
    files = module_files()
    graph = {module: set().union(*(imported(path) for path in paths)) & files.keys()
             for module, paths in files.items()}
    uses = {module: test_uses(module) for module in tests.values()}
    # 不是整局重放的组 import fake_game 只为了临时数据文件夹，用不到它带进来的记录程序：到 fake_game 就不往下找
    light = {**graph, "fake_game": set()}
    covers = {module: reach(imports & files.keys(), graph if replay else light)
              for module, (imports, replay) in uses.items()}
    smoke_covers = covers.get(SMOKE_REPLAY, set())
    if not changes:
        picked = {name: module for name, module in tests.items() if not uses[module][1] or module == SMOKE_REPLAY}
        why = "读不到 git" if changes is None else "没有还没提交的改动"
        return picked, (f"{why}：跑所有不是整局重放的组，加上最短的一组整局重放，共 {len(picked)} 组"
                        f"（共 {len(tests)} 组；跑全部去掉 --quick）")
    changed, forced, words, answers, servers, notes = set(), set(), {}, {}, set(), []
    for status, path in changes:
        parts = Path(path).parts
        if not parts or path.endswith(".md") or path.startswith(QUIET):
            continue
        name, top = parts[-1], parts[0]
        if top == "server":
            servers.add("/".join(parts[:2]))
        elif top == "code" and name.endswith(".py"):
            changed.add(code_module(path))
        elif top == "tests" and name.startswith("test_") and name.endswith(".py"):
            forced.add(Path(name).stem)
        elif top == "tests" and Path(name).stem in files:
            changed.add(Path(name).stem)
        elif top == "tests" and not name.endswith(".py"):
            answers[name] = path  # 正确答案（CSV、JSON）：读它的组都跑，是整局重放也跑
        elif top == "config":
            readers = config_readers(path)
            if readers is None:
                notes.append(f"改了 {path}（认不出是哪个程序读的），当作模型全改了")
                readers = model_modules()
            changed |= readers
        else:
            words[name] = path  # tools/ 的脚本、panel/ 的页面、tests/ 里的答案……：测试文件里写着这个文件名的组
    texts = {module: (HERE / f"{module}.py").read_text(encoding="utf-8") for module in tests.values()}
    smoke = bool(changed & smoke_covers)
    picked = {}
    for name, module in tests.items():
        replay = uses[module][1]
        if module in forced or any(a in texts[module] for a in answers):
            picked[name] = module
        elif replay:
            if smoke and module == SMOKE_REPLAY:
                picked[name] = module
        elif changed & covers[module] or any(word in texts[module] for word in words):
            picked[name] = module
    reached = set().union(*(covers[module] for module in picked.values()))
    loose = sorted(m for m in changed if m not in reached)
    loose += sorted(path for word, path in {**words, **answers}.items()
                    if not any(word in texts[m] for m in picked.values()))
    shown = "、".join(sorted(changed | forced | set(words) | set(answers))) or "没有要测的文件"
    lines = [f"--quick：只跑和改动有关的 {len(picked)} 组（共 {len(tests)} 组；改到的：{shown}；"
             f"{'加跑最短的一组整局重放' if smoke else '不加跑整局重放'}；全部的整局重放留给发版，跑全部去掉 --quick）"]
    lines += notes
    if loose:
        lines.append("这些改动没有组测到（写清楚是怎么验证的）：" + "、".join(loose))
    if servers:
        lines.append("改了服务器，另外跑：" + "、".join(f"node {s}/test*.mjs" for s in sorted(servers)))
    return picked, "\n".join(lines)


def run_one(module):
    """子进程里跑一组，返回退出码。"""
    import importlib

    import fake_game  # noqa: F401  要在项目代码之前导入（设置临时数据文件夹）
    import cv2
    cv2.setNumThreads(1)  # 几组同时跑：每组只用一个核，免得 OpenCV 在每个进程里都开满线程、互相抢（读出来的结果一样）
    ok = importlib.import_module(module).main()
    return SKIP_CODE if ok is None else (0 if ok else 1)


def run_group(module):
    """另开一个进程跑一组 → (退出码, 输出, 用了几秒)。"""
    began = time.perf_counter()
    try:
        done = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--one", module], cwd=ROOT,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8", "OPENBLAS_NUM_THREADS": "1"})
        code, text = done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired as e:
        text = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        code, text = 1, text + f"\n  ❌ {TIMEOUT // 60} 分钟没跑完，当作卡住了"
    return code, text.rstrip(), time.perf_counter() - began


def load_times():
    try:
        return json.loads(TIMES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_times(took):
    times = {**load_times(), **{module: round(seconds, 1) for module, seconds in took.items()}}
    try:
        TIMES.parent.mkdir(exist_ok=True)
        TIMES.write_text(json.dumps(times, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def option(argv, names, default=None):
    for i, arg in enumerate(argv):
        if arg in names and i + 1 < len(argv):
            return argv[i + 1]
    return default


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # 输出被管道接走时（| tail、release.py）Windows 默认是 GBK，打不出 ✅：和 fake_game 一样改成 UTF-8
    # （以前主进程 import 了 fake_game，顺带改了；现在主进程不 import 各组）
    sys.stdout.reconfigure(encoding="utf-8")
    one = option(argv, ("--one",))
    if one:
        return run_one(one)
    jobs = max(1, int(option(argv, ("-j", "--jobs"), max(1, (os.cpu_count() or 2) // 2))))
    tests = all_tests()
    if "--quick" in argv:
        tests, note = quick_tests(tests)
        print(note + "\n", flush=True)
    elif "--model" in argv:
        tests, note = model_tests(tests)
        print(note + "\n", flush=True)
    if not tests:
        print("没有要跑的组")
        return True
    names = {module: name for name, module in tests.items()}
    last = load_times()
    order = sorted(tests.values(), key=lambda module: -last.get(module, 10 ** 6))  # 没跑过的、上次久的先跑
    print(f"{len(order)} 组，同时跑 {min(jobs, len(order)) if order else 0} 组（-j N 改）\n", flush=True)
    start = time.perf_counter()
    codes, took = {}, {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(run_group, module): module for module in order}
        for count, future in enumerate(as_completed(futures), 1):
            module = futures[future]
            code, text, seconds = future.result()
            codes[module], took[module] = code, seconds
            mark = "⏭" if code == SKIP_CODE else ("✅" if code == 0 else "❌")
            print(f"[{count}/{len(order)}] {mark} {names[module]}（{seconds:.0f} 秒）\n{text}\n", flush=True)
    save_times(took)
    print(f"===== 结果（用时 {time.perf_counter() - start:.0f} 秒；同时跑 {jobs} 组，各组加起来 {sum(took.values()):.0f} 秒）=====")
    for name, module in tests.items():
        code = codes[module]
        state = "⏭ 跳过" if code == SKIP_CODE else ("✅ 通过" if code == 0 else "❌ 没通过")
        print(f"  {state}  {name}（{took[module]:.0f} 秒）")
    return all(code in (0, SKIP_CODE) for code in codes.values())


if __name__ == "__main__":
    if "--one" in sys.argv:
        raise SystemExit(main())
    raise SystemExit(0 if main() else 1)
