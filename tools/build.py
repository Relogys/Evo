"""打包成 Windows 程序：python tools/build.py  →  dist/Evo/Evo.exe

1. 生成程序图标 build/icon/evo.ico（用 assets/icon/ 里的图标，裁掉四周透明空白；没有就用 icons.py 里画的盾牌）
2. 准备微软的 WebView2 安装程序（webview2.py 用它，电脑上没有 WebView2 时问用户要不要装）：
   build/webview2 里没有就从微软下载，每次都核对是微软签名的
3. 用 PyInstaller 按 evo.spec 打包（文件夹模式：一个很小的 Evo.exe + _internal 文件夹）
4. 放入许可证：Evo 自己的 AGPL-3.0 许可证；pystray 的 LGPL 许可证（以及它引用的 GPL 全文）
5. 放进录像用的精简版 ffmpeg（WITH_FFMPEG；先 python tools/build_ffmpeg.py 编好，在 dist/ffmpeg）：
   Evo\\ffmpeg\\ 里是 ffmpeg.exe、它的许可证、BUILD.txt（源码地址、怎么编的）、evo_sources.json（源码指纹）。
   打包前校验源码指纹（build_ffmpeg.stale）与二进制能力/驱动下限（build_ffmpeg.self_check），过期或缺失即停下。
   0.7.0 起正式版也带（2026-11-21 用户定的：录像直接做正式版，设置页照旧标"实验"、默认关）；不带时设置页找不到 ffmpeg 就不显示"录像"一栏
6. 放进录像用的精简版 OBS（2026-11-30 用户定的：录制策略"Evo"用内置 OBS 录，见 docs/录像.md"内置 OBS"；
   先 python tools/obs_lite.py 做好，在 dist/obs）：Evo\\obs\\ 里是精简版 OBS（约 99 MB，压缩以后约 40 MB）。
   不带 obs\\config（开发电脑上测试留下的设置、日志）：玩家电脑上 Evo 每局重写设置、OBS 写日志，这些文件进了压缩包和
   一键更新的清单，补丁包拼新版本时核对不过（国内渠道直接更新不了）。小插件的源码（或 obs_lite.py）改过了、dist/obs 没重做时停下
   （obs_lite.stale 对 dist/obs 里记的 SHA-256；2026-11-30 用户定的：发版不用每次跑 obs_lite.py，停下时才跑）
7. 打印打包结果的大小

需要先安装 PyInstaller（只在开发时用，不会装进程序里）：python -m pip install pyinstaller
"""

import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

import code_path  # noqa: F401  先把 code/ 加进搜索路径，下面才能 import 程序代码（见 code_path.py）
import update_check
from storage import APP_VERSION
from webview2 import SETUP as WEBVIEW2_SETUP  # 用源码运行时在 build/webview2 里，evo.spec 从这里打包

ROOT = Path(__file__).resolve().parent.parent  # 项目文件夹（本文件在 tools/ 里）
ICON = ROOT / "build" / "icon" / "evo.ico"
DIST = ROOT / "dist" / "Evo"
ICON_SIZES = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]
# 录像用的 ffmpeg 放进哪些版本："test" 只有测试版（版本号带 b）；"all" 每个版本都放；"none" 都不放。
# 0.7.0b 只有测试版带，2026-11-21 用户定了录像直接做正式版 0.7.0，改成 "all"
WITH_FFMPEG = "all"
FFMPEG_BUILD = ROOT / "dist" / "ffmpeg"  # tools/build_ffmpeg.py 编好的
# 写进安装包许可证说明的一段。"改过两处源码"是 tools/build_ffmpeg.py 的 PATCHES，改了 PATCHES 这里跟着改
# （2026-11-29：以前写着"只在测试版里""没有改过源码"，0.7.0 起正式版也带、11-28 起改了源码，都过时了）
FFMPEG_NOTE = """
- ffmpeg\\ffmpeg.exe（录像用）：FFmpeg（https://ffmpeg.org），GNU LGPL 2.1 或更新版本，按 LGPL 的要求单独一个程序；
  是 Evo 的 tools/build_ffmpeg.py 编的精简版，改过两处源码（改了什么见 ffmpeg\\BUILD.txt，改过的地方写着 "Evo 2026-11-28"），
  源码地址和编译参数也见 ffmpeg\\BUILD.txt，它和静态链进去的库（libvpl 等）的许可证见 ffmpeg\\licenses
"""
OBS_BUILD = ROOT / "dist" / "obs"  # tools/obs_lite.py 做好的
OBS_CONTROL_MAX = 200 * 1024  # 控制接口那个位置放的必须是 Evo 自己的小插件（约 15 KB）：OBS 原来的 obs-websocket 约 1.2 MB，会监听网络
OBS_NOTE = """
- obs\\（录像用）：OBS Studio {version}（https://obsproject.com），GNU GPL 2.0 或更新版本，按 GPL 的要求单独一个程序，
  许可证全文见 obs\\data\\obs-studio\\license\\gplv2.txt，源码：https://github.com/obsproject/obs-studio（标签 {tag}）。
  是 Evo 的 tools/obs_lite.py 从官方程序精简的：只删了录像用不到的文件、没改 OBS 的程序，删了什么见 obs\\BUILD.txt。
  里面有两种小插件是 Evo 写的：core\\obs-websocket\\obs-websocket.dll（控制插件：本机命名管道，开始、停止录像）、
  其余 core 里换下来的空壳插件，源码在 Evo 仓库的 tools/obs_evo_control.c、tools/obs_stub.c（GNU AGPL-3.0）
"""
# 微软的 WebView2 常青版引导程序（Evergreen Bootstrapper），微软允许随软件分发
WEBVIEW2_URL = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"

LICENSE_NOTE = """Evo 自己的代码和提示音使用 GNU AGPL-3.0 许可证，见上一层的 LICENSE.txt。
Evo 的源代码：https://github.com/Evo-Apex/Evo

Evo 使用了以下第三方库，它们各自的许可证随库一起放在 _internal 文件夹里（*.dist-info）：

- pystray（托盘图标）：GNU LGPL v3，许可证见本文件夹的 pystray-COPYING.LGPL 和 pystray-COPYING。
  按 LGPL 的要求，pystray 以 Python 源文件的形式放在 _internal/pystray 文件夹里，
  你可以把它换成自己修改过的版本；pystray 的源代码：https://github.com/moses-palmer/pystray
- 其他主要依赖：RapidOCR（Apache 2.0）、ONNX Runtime（MIT）、OpenCV（Apache 2.0）、NumPy（BSD）、
  Flask（BSD）、Pillow（MIT-CMU）、dxcam（MIT）、mss（MIT，dxcam 用不了时截屏）、PP-OCR 模型（Apache 2.0）、
  cryptography（Apache 2.0 / BSD，内含 OpenSSL，传到手机时生成临时证书）、psutil（BSD，传到手机时列网卡）
- 面板字体 Chakra Petch：SIL Open Font License 1.1，见 _internal/panel/static/fonts/OFL.txt
- 窗口启动画面上那行字的字体 Cinzel、思源宋体（Noto Serif SC，都只含用到的几个字）：SIL Open Font License 1.1，
  见 _internal/assets/splash/OFL.txt
- 面板里传奇名字前的小头像：来自 Apex Legends Wiki（https://apexlegends.wiki.gg/），不适用 AGPL-3.0，
  每个文件的许可不一样，见 _internal/panel/static/legends/LICENSE.txt
- _internal/webview2/MicrosoftEdgeWebview2Setup.exe：微软的 Microsoft Edge WebView2 安装程序，按微软的许可随 Evo 分发。
  只在电脑上没有 WebView2、你同意安装时才运行
"""


def make_icon():
    from icons import base_icon  # 和托盘图标同一个来源：assets/icon/ 里的图标（裁掉四周空白），没有就用盾牌

    img, source = base_icon(256)
    print(f"图标：{source}")
    ICON.parent.mkdir(parents=True, exist_ok=True)
    img.save(ICON, sizes=ICON_SIZES)


def get_webview2_setup():
    if not WEBVIEW2_SETUP.exists():
        print(f"下载 WebView2 安装程序：{WEBVIEW2_URL}")
        WEBVIEW2_SETUP.parent.mkdir(parents=True, exist_ok=True)
        part = WEBVIEW2_SETUP.with_suffix(".part")
        urllib.request.urlretrieve(WEBVIEW2_URL, part)
        part.replace(WEBVIEW2_SETUP)
    # 核对数字签名：必须有效、签名的是微软
    check = ("[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
             "$s = Get-AuthenticodeSignature -LiteralPath $env:EVO_SIGNED_FILE; "
             "Write-Output $s.Status; Write-Output $s.SignerCertificate.Subject")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", check], capture_output=True, text=True,
                         encoding="utf-8", errors="replace",
                         env={**os.environ, "EVO_SIGNED_FILE": str(WEBVIEW2_SETUP)}, check=True).stdout.splitlines()
    status, subject = (out + ["", ""])[:2]
    if status.strip() != "Valid" or "O=Microsoft Corporation" not in subject:
        raise SystemExit(f"WebView2 安装程序的签名不对（{status.strip()}，{subject.strip()}），删掉 {WEBVIEW2_SETUP} 重新下载")
    print(f"WebView2 安装程序：{WEBVIEW2_SETUP.stat().st_size / 1024 ** 2:.1f} MB，微软签名有效")


def add_licenses():
    shutil.copy2(ROOT / "LICENSE", DIST / "LICENSE.txt")
    folder = DIST / "licenses"
    folder.mkdir(exist_ok=True)
    for f in importlib.metadata.distribution("pystray").files:
        if f.name.upper().startswith("COPYING"):
            shutil.copy2(f.locate(), folder / f"pystray-{f.name}")
    (folder / "README.txt").write_text(LICENSE_NOTE, encoding="utf-8")


def with_ffmpeg():
    return WITH_FFMPEG == "all" or (WITH_FFMPEG == "test" and update_check.is_test_version(APP_VERSION))


def add_ffmpeg():
    """放进录像用的精简版 ffmpeg（和它的许可证、BUILD.txt）。"""
    exe = FFMPEG_BUILD / "ffmpeg.exe"
    if not exe.exists():
        raise SystemExit(f"{APP_VERSION} 要带录像用的 ffmpeg，但 {FFMPEG_BUILD} 里没有：先 python tools/build_ffmpeg.py")
    import build_ffmpeg  # 和本文件都在 tools 目录里
    why = build_ffmpeg.stale(FFMPEG_BUILD)
    if why:
        raise SystemExit(f"录像用的 ffmpeg 编译脚本改过了、dist/ffmpeg 还是旧的（{why}）：先运行 python tools/build_ffmpeg.py")
    build_ffmpeg.self_check(exe)
    shutil.copytree(FFMPEG_BUILD, DIST / "ffmpeg")
    with open(DIST / "licenses" / "README.txt", "a", encoding="utf-8") as f:
        f.write(FFMPEG_NOTE)
    size = (DIST / "ffmpeg" / "ffmpeg.exe").stat().st_size
    print(f"录像用的 ffmpeg：{size / 1024 ** 2:.1f} MB（WITH_FFMPEG = {WITH_FFMPEG!r}，版本 {APP_VERSION}）")


def add_obs():
    """放进录像用的精简版 OBS（不带 config：运行时再建），许可证说明加一段 OBS 的。"""
    exe = OBS_BUILD / "bin" / "64bit" / "obs64.exe"
    control = OBS_BUILD / "core" / "obs-websocket" / "obs-websocket.dll"
    if not exe.exists():
        raise SystemExit(f"{APP_VERSION} 要带录像用的内置 OBS，但 {OBS_BUILD} 里没有：先 python tools/obs_lite.py")
    if not control.exists() or control.stat().st_size > OBS_CONTROL_MAX:
        raise SystemExit(f"{control} 不是 Evo 的控制插件（OBS 原来的 obs-websocket 会监听网络）：重新运行 python tools/obs_lite.py")
    import obs_lite  # 和本文件都在 tools/ 里
    why = obs_lite.stale(OBS_BUILD)
    if why:
        raise SystemExit(f"内置 OBS 的小插件的源码改过了、dist/obs 还是旧的（{why}）：先运行 python tools/obs_lite.py")
    shutil.copytree(OBS_BUILD, DIST / "obs", ignore=lambda folder, names: {"config"} if Path(folder) == OBS_BUILD else set())
    build_txt = (OBS_BUILD / "BUILD.txt").read_text(encoding="utf-8")
    found = re.search(r"OBS Studio (\d+\.\d+\.\d+)", build_txt)
    version = found.group(1) if found else "?"
    with open(DIST / "licenses" / "README.txt", "a", encoding="utf-8") as f:
        f.write(OBS_NOTE.format(version=version, tag=version))
    size = sum(p.stat().st_size for p in (DIST / "obs").rglob("*") if p.is_file())
    print(f"录像用的内置 OBS {version}：{size / 1024 ** 2:.0f} MB（不带 config）")


def check_observer_edition_version(version=None, environ=None):
    """OB 专版硬护栏：EVO_OB_EDITION=1 时严禁使用正式版本号构建 防止误发进正式版更新通道"""
    env = os.environ if environ is None else environ
    if env.get("EVO_OB_EDITION") != "1":
        return
    ver = APP_VERSION if version is None else version
    if not update_check.is_test_version(ver):
        raise SystemExit(
            f"禁止用正式版本号 {ver} 构建赛事 OB 专版（EVO_OB_EDITION=1）："
            "请改用测试版本号（如 0.8.9b1）防止误发进正式版自动更新通道"
        )


def main():
    check_observer_edition_version()
    make_icon()
    get_webview2_setup()
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "tools/evo.spec"],
        cwd=ROOT,
        env=os.environ.copy(),
        check=True,
    )
    add_licenses()
    if with_ffmpeg():
        add_ffmpeg()
        add_obs()  # 录制策略"Evo"用内置 OBS 录：带 ffmpeg（录完转 MP4、剪高光）的版本都带
    files = [p for p in DIST.rglob("*") if p.is_file()]
    size = sum(p.stat().st_size for p in files)
    exe = DIST / "Evo.exe"
    print(f"\n打包完成：{exe}（启动器 {exe.stat().st_size / 1024 ** 2:.1f} MB）")
    print(f"整个文件夹 {len(files)} 个文件，{size / 1024 ** 2:.0f} MB")


if __name__ == "__main__":
    main()
