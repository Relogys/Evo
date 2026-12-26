# PyInstaller 打包配置。一般不直接用它，运行 python tools/build.py 即可（会先生成图标，打包后再放入许可证）。
# 打包方式：文件夹模式（onedir）——一个很小的 Evo.exe 启动器 + _internal 文件夹（依赖、配置、网页、识别模型）。
import os
import subprocess

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

ROOT = os.path.dirname(SPECPATH)  # 项目文件夹（本文件在 tools/ 里）
CODE = os.path.join(ROOT, "code")  # 程序代码
# 素材只打包 git 里有的（2026-11-09 用户确认）：assets/ 里还有只在本机的东西（派圈助手的选手照片 2 GB、队标、头像），绝不能进安装包
ASSETS = subprocess.run(["git", "ls-files", "-z", "assets"], cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8").split("\0")
# 微信小程序（绑定、上传战绩：cloud_sync.py、panel_cloud.py、_cloud.html；国内备用线路 cloud_relay.py）：
# 2026-12-01 起在 git 里（以前只在开发者电脑上）。画二维码的 qr.py 总是打进安装包（看直播页的 B站扫码登录也用它）。
# 小程序上线以前不打进安装包（0.4.0–0.4.3），Evo 找不到它们就不显示那一栏、不同步；2026-10-29 派圈助手过审发布，0.5.0 起打进去（用户确认）
WITH_CLOUD = True
CLOUD_MODULES = ["cloud_sync", "panel_cloud", "cloud_relay"]  # cloud_relay：国内备用线路（2026-11-19）
WITH_OBSERVER = os.environ.get("EVO_OB_EDITION") == "1"
OBSERVER_MODULES = ["observer_mode", "observer_testlab", "observer_rooms", "panel_observer"]
OBSERVER_DATA_FILES = frozenset({
    "config/observer.json",
    "_observer_views.html",
    "_settings_observer.html",
    "_observer_bar.html",
})
OBSERVER_DATA_PREFIXES = ("config/templates/observer/",)


def _is_observer_data(entry):
    for raw in entry[:2]:
        norm = str(raw).replace("\\", "/").lstrip("./")
        if norm in OBSERVER_DATA_FILES or os.path.basename(norm) in OBSERVER_DATA_FILES:
            return True
        if any(norm == p.rstrip("/") or norm.startswith(p) or f"/{p}" in norm for p in OBSERVER_DATA_PREFIXES):
            return True
    return False

datas = [
    (os.path.join(ROOT, "config"), "config"),                    # 识别规则
    (os.path.join(ROOT, "panel", "templates"), "panel/templates"),  # 面板网页
    (os.path.join(ROOT, "panel", "static"), "panel/static"),        # 面板样式、字体
    (os.path.join(ROOT, "CHANGELOG.md"), "."),                      # 公告卡片的"更新日志"（notice_center.py，2026-12-07）
    # 微软的 WebView2 安装程序（build.py 先下载、核对签名；电脑上没有 WebView2 时用，见 webview2.py）
    (os.path.join(ROOT, "build", "webview2", "MicrosoftEdgeWebview2Setup.exe"), "webview2"),
]
datas += [(os.path.join(ROOT, path), os.path.dirname(path)) for path in ASSETS if path]  # 图标、传奇头像、段位徽章、提示音
datas += collect_data_files("rapidocr")      # 识别模型（.onnx）和识别引擎的配置（.yaml）
datas += copy_metadata("pystray")            # pystray 的许可证信息（LGPL 要求）
datas += copy_metadata("cryptography")      # 局域网传战绩用的临时证书
datas += copy_metadata("psutil")            # 局域网适配器和子网

a = Analysis(
    [os.path.join(CODE, "evo_app.py")],
    pathex=[CODE],
    datas=datas,
    excludes=[
        "tkinter",
        "matplotlib",
        "IPython",
        "pytest",
        *([] if WITH_CLOUD else CLOUD_MODULES),
        *([] if WITH_OBSERVER else OBSERVER_MODULES),
    ],  # 用不到的大模块
    # pystray 是 LGPL：以 .py 源文件形式放在 _internal/pystray 里（不压进程序内部），别人可以换成自己改过的版本
    module_collection_mode={"pystray": "py"},
)
# OpenCV 自带的视频读写组件（ffmpeg，29 MB）：Evo 只读写图片，用不到（2026-10-17 实测读图、存 PNG、缩放、比对都不会加载它）
a.binaries = [b for b in a.binaries if "opencv_videoio_ffmpeg" not in b[0]]
if not WITH_CLOUD:
    a.datas = [d for d in a.datas if os.path.basename(d[0]) != "_cloud.html"]
if not WITH_OBSERVER:
    a.datas = [d for d in a.datas if not _is_observer_data(d)]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Evo",
    console=False,  # 不显示黑色终端窗口；运行记录写在数据文件夹的 logs\evo.log（数据文件夹在哪见 paths.py）
    icon=os.path.join(ROOT, "build", "icon", "evo.ico"),
    upx=False,  # 不压缩：压缩过的 exe 更容易被杀毒软件误报
)
coll = COLLECT(exe, a.binaries, a.datas, name="Evo", upx=False)
