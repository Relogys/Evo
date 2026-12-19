"""发布新版本。先改 storage.py 的 APP_VERSION 和 release/更新内容.txt 并提交，然后：

    python tools/publish.py --dry-run   试一遍：准备压缩包、预览官网要改的地方和更新日志的原文，不上传任何东西
    python tools/publish.py             第一段：确认更新日志的原文后，上传压缩包、安装程序和官网，逐项核对
    python tools/publish.py --github    第二段：传到 GitHub Releases（先 git push origin main），GitHub Actions 自动传给 Mirror酱
    python tools/publish.py --live      第三段：确认 Mirror酱 也收到了，上传 latest.json，开着"自动检查新版本"的 Evo 开始提醒更新

为什么分开：latest.json 一换，所有开着自动检查的 Evo 都会提醒更新，收不回来。
所以先把压缩包、官网、GitHub Releases 都传好、核对过，Mirror酱（国内渠道）也收到了，人也看过了，再做最后一步。
（2026-11-04 起 GitHub Releases 挪到 latest.json 之前：发 Release 时 GitHub Actions 把压缩包传给 Mirror酱，
.github/workflows/mirrorchyan_release.yml；它收到之前就提醒更新的话，选了国内渠道的玩家会下不到）

更新日志（2026-10-19 用户要求）：官网更新日志页要加的这一版，原文必须先给开发者看、点头以后才能发布。
--dry-run 会显示原文和核对码（按原文算的）；在终端里运行第一段会直接问你，否则要加 --changelog-ok 核对码。
确认以后更新内容又改过的话，核对码就对不上，要重新确认。

第一段：
  1. 准备压缩包：dist 里已经有当前提交打的压缩包就直接用，否则运行 release.py
     （检查提交、测试、打包、自检、压缩、算 SHA-256、做补丁包、写 latest.json）；
     然后显示更新日志页要加的这一版（原文），确认过才往下做，没确认就什么都不上传；
     同时出这一版的更新公告图（release_card.py，release/<版本号>截图/更新公告.png 和更新公告-竖版.png，只存本机、
     不上传；2026-12-01 用户要的横版发 QQ 群、B站，2026-12-07 加的竖版发抖音），出不了图只提醒、不挡发布
  2. 上传压缩包、安装程序（Evo-<版本号>-setup.exe，release.py 第 7 步做的，2026-11-30 起）和补丁包到 R2 存储桶
     （dl.evotracker.cn）；线上已经是同一个文件就跳过
  3. 从 dl.evotracker.cn 下载回来，核对 SHA-256
  4. 改官网：site/index.html 下载区的常规下载（安装程序，2026-11-30 起）、免安装版（压缩包）、国内下载链接、
     版本号、大小、两个 SHA-256（SITE_FIELDS）；
     site/changelog.html 最上面加这一版（内容来自 latest.json，也就是 release/更新内容.txt），"最新"标签挪过来
  5. 上传官网（Cloudflare Pages）；线上已经是新版本就跳过
  6. 打开 evotracker.cn，确认安装程序、免安装版的链接和 SHA-256 已经是新的，更新日志页有这一版
第二段（--github，2026-11-01 用户决定：多一个下载的地方；2026-11-04 起在 --live 之前）：
  10. 把压缩包和安装程序传到 GitHub Releases（标签 v<版本号>，说明是更新内容和 SHA-256）。要先 git push origin main。
      发布以后 GitHub Actions 把压缩包和更新日志传给 Mirror酱（只传压缩包；几分钟，gh run list 看进度）
第三段（--live）：
  7. 再核对一次线上的压缩包、补丁包（R2 比 MD5，不用重新下载）和官网；
     问一下 Mirror酱 上是不是已经是这个版本（还不是就停下；Mirror酱 出了问题、不想等就加 --skip-mirror）
  8. 上传 latest.json 到 R2
  9. 下载回来，确认和本机的一样

官网的国内下载链接保持指向 Mirror酱 的说明窗口（#cn-mirror：窗口里的海外下载链接一起换）。

上传 R2 用 Wrangler（Cloudflare 的命令行工具，只装在开发电脑上，第一次用要 wrangler login），不用打开 Cloudflare 网站；
上传 GitHub 用 gh（GitHub 的命令行工具，只装在开发电脑上，第一次用要 gh auth login）。
任何一步出问题就停下；改好后重新运行，已经做完的步骤会自动跳过。已经发布的版本不能再覆盖，要发就先改版本号。
"""

import argparse
import hashlib
import html as htmllib
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

import code_path  # noqa: F401  先把 code/ 加进搜索路径，下面才能 import 程序代码（见 code_path.py）
import changelog
import mirrorchyan
import release
import release_card
import update_check
from changelog import NOTE_GROUPS, changelog_groups
from release import DIST, README_NAME, Stop, git, sha256
from storage import APP_VERSION

ROOT = Path(__file__).resolve().parent.parent  # 项目文件夹（本文件在 tools/ 里）
SITE = ROOT.parent / "site"  # 官网仓库：Evo 仓库旁边的 site（E:\Evo-Apex\site，2026-12-03 起从 Evo 里拆出来，只在开发电脑上）
INDEX = SITE / "index.html"
CHANGELOG = SITE / "changelog.html"
BUCKET = "evotracker"         # R2 存储桶，公开地址是 dl.evotracker.cn
PAGES_PROJECT = "evotracker"  # Cloudflare Pages 项目，网址是 evotracker.cn
DL = "https://dl.evotracker.cn"
SITE_URL = "https://evotracker.cn/"
CHANGELOG_URL = f"{SITE_URL}changelog"
ZIP_NAME = f"Evo-{APP_VERSION}-win64.zip"
ZIP = DIST / ZIP_NAME
ZIP_URL = f"{DL}/{ZIP_NAME}"
# exe 安装程序（release.py 第 7 步用压缩包里的文件做的，2026-11-30 起）：官网的"常规下载"是它，压缩包是"免安装版"。
# 只传 R2 和 GitHub Releases；Mirror酱 只收压缩包（EXE 要另一个 RID，只能整包下）
SETUP_NAME = f"Evo-{APP_VERSION}-setup.exe"
SETUP = DIST / SETUP_NAME
SETUP_URL = f"{DL}/{SETUP_NAME}"
LATEST = DIST / "latest.json"
LATEST_URL = f"{DL}/latest.json"
# 官网的国内下载：<a … data-mirror href="#cn-mirror">，保持指向 Mirror酱 说明窗口
MIRROR_LINKS = 1
MIRROR_LINK = re.compile(r'(<a\s[^>]*\bdata-mirror\b[^>]*\bhref=")([^"]*)(")')
PAUSED_HREF = "#cn-mirror"  # 国内下载链接打开的 Mirror酱 说明窗口（site/index.html 最下面）；窗口里还有一个海外下载链接
GITHUB_REPO = "Evo-Apex/Evo"
TAG = f"v{APP_VERSION}"
CHECKSUMS_NAME = "SHA256SUMS.txt"


def step(n, text):
    print(f"\n[{n}/10] {text}", flush=True)


def version_tuple(text):
    """"0.10.2" → (0, 10, 2)，用来比较新旧。"""
    return tuple(int(x) for x in str(text).split("."))


def md5(path):
    digest = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def wrangler(*args, cwd=ROOT):
    exe = shutil.which("wrangler")
    if not exe:
        raise Stop("找不到 wrangler：先装 Node.js 和 Wrangler（npm install -g wrangler），再运行 wrangler login")
    subprocess.run([exe, *args], cwd=cwd, check=True)


# ---------- 读线上的文件（地址后面加时间参数，绕过 CDN 缓存，读到的一定是刚传上去的） ----------

def open_url(url, method="GET"):
    request = urllib.request.Request(f"{url}?t={int(time.time())}", method=method,
                                     headers={"User-Agent": f"Evo-publish/{APP_VERSION}", "Cache-Control": "no-cache"})
    return urllib.request.urlopen(request, timeout=60)


def remote_bytes(url):
    """下载一个小文件；不存在返回 None。"""
    try:
        with open_url(url) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def remote_info(url):
    """线上有这个文件就返回 (大小, MD5)，没有返回 None。R2 的 ETag 就是文件的 MD5（一次传完的文件）。"""
    try:
        with open_url(url, "HEAD") as r:
            return int(r.headers.get("Content-Length", -1)), r.headers.get("ETag", "").strip('"')
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def online_version():
    data = remote_bytes(LATEST_URL)
    return json.loads(data.decode("utf-8")).get("version") if data else None


def site_is_new(digest):
    """线上官网的安装程序、免安装版（压缩包）、国内下载链接和 SHA-256 是不是已经是这一版的，更新日志页有没有这一版。"""
    setup = setup_digest()
    html, changelog = remote_bytes(SITE_URL), remote_bytes(CHANGELOG_URL)
    html = html.decode("utf-8") if html is not None else ""
    return (ZIP_URL in html and digest in html
            and setup is not None and SETUP_URL in html and setup in html
            and changelog is not None and f'id="v{APP_VERSION}"' in changelog.decode("utf-8"))


def url_sha256(url, fresh=True):
    """下载一个文件、算 SHA-256。fresh：地址后面加时间参数绕过 CDN 缓存（R2 要）。"""
    request = urllib.request.Request(f"{url}?t={int(time.time())}" if fresh else url,
                                     headers={"User-Agent": f"Evo-publish/{APP_VERSION}", "Cache-Control": "no-cache"})
    digest = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=300) as r:
        for block in iter(lambda: r.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------- 第一段 ----------

def zip_commit(path):
    """压缩包是哪次提交打的：读使用说明第一行的"代码 xxx"（release.py 写的）；有没提交的改动时返回 None。"""
    with zipfile.ZipFile(path) as z:
        first = z.read(f"Evo/{README_NAME}").decode("utf-8-sig").splitlines()[0]
    m = re.search(r"代码 ([0-9a-f]+)(\+改动)?", first)
    return m.group(1) if m and not m.group(2) else None


def setup_digest():
    """安装程序打包时记下的 SHA-256（dist 里的 .sha256）；还没有安装程序时返回 None。"""
    record = DIST / f"{SETUP_NAME}.sha256"
    if not (SETUP.is_file() and record.is_file()):
        return None
    return record.read_text(encoding="utf-8").split()[0]


def need_setup():
    """dist 里要有这一版的安装程序，返回它的 SHA-256。"""
    digest = setup_digest()
    if digest is None:
        raise Stop(f"dist 里没有 {SETUP_NAME}（或它的 .sha256）：装好 Inno Setup 7，删掉 dist 里的压缩包，重新运行 python tools/publish.py")
    return digest


def packages(latest):
    """要传到 R2 的文件：[(文件名, 本机的文件, SHA-256)]。压缩包在最前面，然后是安装程序（有的话），补丁包来自 latest.json。"""
    out = [(ZIP_NAME, ZIP, latest["download"]["sha256"])]
    if setup_digest():
        out.append((SETUP_NAME, SETUP, setup_digest()))
    for patch in latest["download"].get("patches", {}).values():
        name = patch["url"].rsplit("/", 1)[-1]
        out.append((name, DIST / name, patch["sha256"]))
    return out


def ready(head):
    """dist 里的压缩包、SHA-256、补丁包、latest.json 都是当前提交、当前版本的吗？"""
    if not (ZIP.is_file() and LATEST.is_file() and (DIST / f"{ZIP_NAME}.sha256").is_file()) or setup_digest() is None:
        return False
    if SETUP.stat().st_mtime < ZIP.stat().st_mtime:  # 安装程序是用这个压缩包做的，比它晚
        return False
    commit = zip_commit(ZIP)
    same_commit = commit is not None and (head.startswith(commit) or commit.startswith(head))
    latest = json.loads(LATEST.read_text(encoding="utf-8"))
    if not (same_commit and latest.get("version") == APP_VERSION
            and latest.get("download", {}).get("mirrors", []) == []):
        return False
    return all(path.is_file() and sha256(path) == digest for _, path, digest in packages(latest)[1:])


def prepare():
    """确保 dist 里有当前提交打的压缩包和补丁包；没有就运行 release.py。返回 (SHA-256, 大小, latest.json 的内容)。"""
    release.check_clean(False)
    head = git("rev-parse", "--short", "HEAD")
    if ready(head):
        if not update_check.is_test_version(APP_VERSION):
            if changelog.NOTES_FILE.is_file():
                for w in changelog.note_warnings(changelog.parse_notes_file()):
                    print(f"    ⚠ {w}")
            for w in changelog.date_warnings():
                print(f"    ⚠ {w}")
            problems = changelog.check_all(strict_version=True)
            if problems:
                raise Stop("更新日志校验未通过：\n      - " + "\n      - ".join(problems))
        print(f"    dist 里已经有提交 {head} 打的 {ZIP_NAME}，不用重新打包")
    else:
        print("    运行 release.py（同步贡献者与更新日志、检查提交、测试、打包、自检、压缩、做补丁包，要几分钟）", flush=True)
        if subprocess.run([sys.executable, "tools/release.py"], cwd=ROOT).returncode != 0:
            raise Stop("release.py 没有做完（原因见上面）")
        if not ready(head):
            raise Stop("release.py 做完了，但压缩包、补丁包或 latest.json 和当前提交、版本号对不上")
    digest = sha256(ZIP)
    if (DIST / f"{ZIP_NAME}.sha256").read_text(encoding="utf-8").split()[0] != digest:
        raise Stop(f"{ZIP_NAME} 和打包时记下的 SHA-256 不一样，可能被改过：删掉它重新运行")
    return digest, ZIP.stat().st_size, json.loads(LATEST.read_text(encoding="utf-8"))


def content_type(name):
    return "application/zip" if name.endswith(".zip") else "application/octet-stream"  # 安装程序：浏览器直接下载


def upload_r2(files, dry_run):
    for name, path, _ in files:
        info = remote_info(f"{DL}/{name}")
        if info == (path.stat().st_size, md5(path)):
            print(f"    {name}：线上已经是这个文件（大小和 MD5 都一样），跳过")
            continue
        if info:
            print(f"    {name}：线上有同名的文件但内容不一样，会被覆盖（这个版本还没正式发布，可以覆盖）")
        if dry_run:
            print(f"    （试运行）会上传 {path} → R2 {BUCKET}/{name}")
            continue
        wrangler("r2", "object", "put", f"{BUCKET}/{name}", "--file", str(path), "--remote",
                 "--content-type", content_type(name))


def verify(files, base, fresh):
    """从线上下载回来核对 SHA-256。"""
    for name, path, digest in files:
        url = f"{base}/{name}"
        print(f"    下载 {url}（{path.stat().st_size / 2**20:.1f} MB）…", flush=True)
        got = url_sha256(url, fresh)
        if got != digest:
            raise Stop(f"线上 {url} 的 SHA-256 是 {got}，和本机的不一样")
        print("    ✅ 和本机的一样")


# 官网下载区发版时要换的地方（2026-11-30 起"常规下载"是安装程序，压缩包是"免安装版"）：
# (说明, 正则：第 2 组是要换的值, 网页里应该有几处)
SITE_FIELDS = (
    ("首屏版本号", r"(<span>v)(\d+\.\d+\.\d+)( 预览版</span>)", 1),
    ("下载区标题", r"(<h3>Evo )(\d+\.\d+\.\d+)( 预览版</h3>)", 1),
    ("安装程序链接", r'(https://dl\.evotracker\.cn/)(Evo-\d+\.\d+\.\d+-setup\.exe)(")', 2),  # 下载区、Mirror酱 说明窗口各一个
    ("免安装版链接", r'(https://dl\.evotracker\.cn/)(Evo-\d+\.\d+\.\d+-win64\.zip)(")', 1),
    ("安装程序大小", r'(data-size="setup">约 )(\d+)( MB)', 2),  # 首屏、下载区
    ("免安装版大小", r'(data-size="zip">约 )(\d+)( MB)', 1),
    ("安装程序 SHA-256", r'(<code data-sha="setup">)([0-9a-f]{64})(</code>)', 1),
    ("免安装版 SHA-256", r'(<code data-sha="zip">)([0-9a-f]{64})(</code>)', 1),
)


def update_site(digest, size, setup_sha, dry_run):
    """改 site/index.html 下载区的版本号、安装程序和免安装版（压缩包）的链接、大小、SHA-256，和国内下载链接。返回有没有改动。"""
    html = INDEX.read_bytes().decode("utf-8")  # 按原样读写，不改换行符
    values = {
        "首屏版本号": APP_VERSION, "下载区标题": APP_VERSION, "安装程序链接": SETUP_NAME, "免安装版链接": ZIP_NAME,
        "安装程序大小": str(round(SETUP.stat().st_size / 2**20)), "免安装版大小": str(round(size / 2**20)),
        "安装程序 SHA-256": setup_sha, "免安装版 SHA-256": digest,
    }
    new = html
    for label, pattern, expected in SITE_FIELDS:
        found = re.findall(pattern, new)
        if len(found) != expected:
            raise Stop(f"site/index.html 里的{label}应该有 {expected} 处，找到 {len(found)} 处：网页的写法可能变了，请手动改")
        olds, value = sorted({m[1] for m in found}), values[label]
        if olds != [value]:
            new = re.sub(pattern, lambda m: m.group(1) + value + m.group(3), new)
            print(f"    {label}（{expected} 处）：{'、'.join(olds)} → {value}")

    mirrors = {m[1] for m in MIRROR_LINK.findall(new)}  # 国内下载：带 data-mirror 的 <a>
    found = len(MIRROR_LINK.findall(new))
    if found != MIRROR_LINKS or len(mirrors) != 1:
        raise Stop(f"site/index.html 里的国内下载链接（带 data-mirror 的 <a>）应该有 {MIRROR_LINKS} 处、地址一样，"
                   f"找到 {found} 处、{len(mirrors)} 种地址：网页的写法可能变了，请手动改")
    if mirrors != {PAUSED_HREF}:
        raise Stop(f"官网的国内下载链接应该是 {PAUSED_HREF}（打开 Mirror酱 的说明窗口），"
                   f"现在是 {mirrors.pop()}：请手动核对")
    print(f"    国内下载链接：打开 Mirror酱 的说明窗口（{PAUSED_HREF}）")

    if new == html:
        print("    已经是这个版本，不用改")
        return False
    if dry_run:
        print("    （试运行）不写文件")
    else:
        INDEX.write_bytes(new.encode("utf-8"))
    return True


# ---------- 更新日志页（site/changelog.html） ----------
# 分组规则 NOTE_GROUPS 与 changelog_groups 由 tools/changelog.py 统一提供（顶部已导入）


def changelog_entry(latest):
    """这一版在更新日志页上的样子。返回 (给人看的原文, 网页里的 HTML, 核对码)。核对码按原文算，原文一变就不一样。"""
    version, day = latest["version"], date.fromisoformat(latest["date"])
    day_text = f"{day.year} 年 {day.month} 月 {day.day} 日"
    groups = changelog_groups(latest["notes"])
    if not groups:
        raise Stop("latest.json 里没有更新内容（来自 release/更新内容.txt），更新日志页没法写这一版")
    text = [f"{version} · {day_text} · 最新 · 预览版"]
    html = [
        f'      <li class="release release-latest" id="v{version}">',
        '        <div class="release-side">',
        f'          <h2 class="release-ver">{version}</h2>',
        f'          <p class="release-date"><time datetime="{day:%Y-%m-%d}">{day_text}</time></p>',
        '          <p class="release-tags"><span class="tag tag-latest">最新</span><span class="tag">预览版</span></p>',
        '        </div>',
        '        <div class="release-body">',
    ]
    for name, css, items in groups:
        text.append(name)
        text += [f"  · {item}" for item in items]
        html.append(f'          <h3 class="chg-title"><span class="{f"chg {css}" if css else "chg"}">{name}</span></h3>')
        html.append('          <ul class="chg-list">')
        html += [f"            <li>{htmllib.escape(item, quote=False)}</li>" for item in items]
        html.append('          </ul>')
    html += ['        </div>', '      </li>', '']
    text = "\n".join(text)
    return text, "\n".join(html), hashlib.sha256(text.encode("utf-8")).hexdigest()[:6]


def make_card(latest):
    """出这一版的更新公告图（同样的更新内容、发布日期）：横版发 QQ 群、B站，竖版发抖音（2026-12-07 起），和原文一起给开发者看。
    只存本机；出不了图只提醒，不挡发布。"""
    for portrait, use in ((False, "发 QQ 群、B站用"), (True, "抖音竖版")):
        out = release_card.default_path(APP_VERSION, portrait)
        try:
            layout = release_card.make(changelog_groups(latest["notes"]), APP_VERSION, latest["date"], out, portrait=portrait)
        except release_card.CardError as e:
            print(f"\n    ⚠ 更新公告图（{use}）没出来：{e}。不影响发布；改好后单独运行 python tools/release_card.py")
            continue
        print(f"\n    更新公告图（{use}，只存本机）：{out}（{layout}），打开看一眼")


def ask_yes(prompt):
    """在终端里问一句，输入 y 才算同意。没有终端可问（比如被别的程序调用）时返回 None。
    Windows 上标准输入接到 NUL 时 isatty() 也是 True，所以还要接住读不到输入的 EOFError。"""
    if not sys.stdin.isatty():
        return None
    try:
        return input(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return None


def confirm_changelog(code, given):
    """更新日志的原文要先给开发者看、点头以后才能发布。原文已经打在上面了。"""
    if given == code:
        print(f"    ✅ 已确认（核对码 {code}）")
        return
    if given:
        raise Stop(f"这段原文的核对码是 {code}，不是 {given}：更新内容在确认以后改过，请把上面的原文重新确认一遍")
    answer = ask_yes("    原文没问题吗？输入 y 后回车：")
    if answer is None:
        raise Stop(f"要先确认上面的原文：在终端里运行（会问你），或者确认过以后加 --changelog-ok {code}")
    if not answer:
        raise Stop("没有确认更新日志的原文，什么都没上传")


def update_changelog(entry, dry_run):
    """在 site/changelog.html 最上面加这一版，"最新"标签和蓝色圆点从上一版挪过来。返回有没有改动。"""
    html = CHANGELOG.read_bytes().decode("utf-8")  # 按原样读写，不改换行符
    nl = "\r\n" if "\r\n" in html else "\n"
    entry = entry.replace("\n", nl)
    if f'id="v{APP_VERSION}"' in html:
        if entry in html:
            print("    更新日志页已经有这一版，不用改")
            return False
        raise Stop(f"site/changelog.html 里已经有 {APP_VERSION}，但和这次的更新内容不一样：请手动核对")
    head = f'<ol class="releases">{nl}'
    top = re.search(r'<li class="release release-latest" id="v(\d+\.\d+\.\d+)">', html)
    marks = (head, ' release-latest"', '<span class="tag tag-latest">最新</span>')
    if not top or any(html.count(m) != 1 for m in marks):
        raise Stop("site/changelog.html 里找不到时间线的开头，或者\"最新\"的不止一版：网页的写法可能变了，请手动改")
    if version_tuple(top.group(1)) >= version_tuple(APP_VERSION):
        raise Stop(f"更新日志页最上面是 {top.group(1)}，不比 {APP_VERSION} 旧")
    new = html.replace(' release-latest"', '"').replace('<span class="tag tag-latest">最新</span>', "")
    new = new.replace(head, head + nl + entry)
    print(f"    更新日志页：最上面加 {APP_VERSION}，\"最新\"从 {top.group(1)} 挪过来")
    if dry_run:
        print("    （试运行）不写文件")
    else:
        CHANGELOG.write_bytes(new.encode("utf-8"))
    return True


def publish(dry_run, changelog_ok):
    step(1, "准备压缩包和补丁包")
    digest, size, latest = prepare()
    files = packages(latest)
    setup_sha = need_setup()
    print(f"    {ZIP_NAME}，{size / 2**20:.0f} MB，SHA-256 {digest}")
    for name, path, sha in files[1:]:
        if name == SETUP_NAME:
            print(f"    安装程序 {name}，{path.stat().st_size / 2**20:.0f} MB，SHA-256 {sha}")
        else:
            print(f"    补丁包 {name}，{path.stat().st_size / 2**20:.1f} MB")
    online = online_version()
    print(f"    线上的 latest.json 现在是 {online or '（没有）'}")
    if online and version_tuple(online) >= version_tuple(APP_VERSION):
        raise Stop(f"线上已经发布了 {online}，不比 {APP_VERSION} 旧：已经发布的版本不能再覆盖，要发新版本先改 storage.py 的 APP_VERSION")
    text, entry, code = changelog_entry(latest)
    print("\n    官网更新日志页最上面会加这一版（原文）：")
    for line in text.splitlines():
        print(f"      {line}")
    make_card(latest)
    print(f"    核对码：{code}")
    if dry_run:
        print(f"    （试运行）正式发布前要确认这段原文；确认过以后：python tools/publish.py --changelog-ok {code}")
    else:
        confirm_changelog(code, changelog_ok)

    step(2, "上传压缩包、安装程序和补丁包到 R2（dl.evotracker.cn）")
    upload_r2(files, dry_run)

    step(3, "从 dl.evotracker.cn 下载回来核对 SHA-256")
    if dry_run:
        print("    （试运行）跳过")
    else:
        verify(files, DL, fresh=True)

    step(4, "改官网 site/index.html 和更新日志页 site/changelog.html")
    update_site(digest, size, setup_sha, dry_run)
    update_changelog(entry, dry_run)

    step(5, "上传官网（Cloudflare Pages）")
    if site_is_new(digest):
        print("    线上的官网已经是新版本，跳过")
    elif dry_run:
        print(f"    （试运行）会在 {SITE} 里运行 wrangler pages deploy . --project-name {PAGES_PROJECT} --branch main")
    else:
        # 在官网仓库里传：Cloudflare 上记下的是官网仓库的提交（刚改的下载区、更新日志还没提交，所以带 --commit-dirty）
        wrangler("pages", "deploy", ".", "--project-name", PAGES_PROJECT, "--branch", "main", "--commit-dirty=true", cwd=SITE)
        print(f"    传好了。官网仓库（{SITE}）里刚改的下载区、更新日志还没提交：发完版在那里提交一次")

    step(6, "确认官网已经是新版本")
    if dry_run:
        print("    （试运行）跳过")
    else:
        for _ in range(12):  # 刚传上去可能要几秒才生效，最多等 1 分钟
            if site_is_new(digest):
                break
            time.sleep(5)
        else:
            raise Stop(f"{SITE_URL} 上还不是新的下载链接和 SHA-256，或者 {CHANGELOG_URL} 还没有这一版，过一会儿重新运行 python tools/publish.py 看看")
        print(f"    ✅ {SITE_URL} 的常规下载是 {SETUP_NAME}、免安装版是 {ZIP_NAME}，SHA-256 也对；"
              f"{CHANGELOG_URL} 有 {APP_VERSION}")

    if dry_run:
        print("\n试运行完成，没有上传任何东西。正式上传：python tools/publish.py")
    else:
        print(f"\n第一段完成：{APP_VERSION} 的压缩包、补丁包和官网都已经上线，但还没有任何 Evo 会提醒更新。")
        print("自己从官网下载试一下；确认没问题后：git push origin main（推之前查一遍没有小程序的文件），"
              "再 python tools/publish.py --github（GitHub Actions 会传给 Mirror酱），最后 python tools/publish.py --live")


# ---------- 第二段 ----------

def go_live(yes, skip_mirror=False):
    step(7, "核对线上的压缩包、补丁包、官网和 Mirror酱")
    if not (ZIP.is_file() and LATEST.is_file()):
        raise Stop(f"dist 里没有 {ZIP_NAME} 或 latest.json：先运行 python tools/publish.py")
    latest = json.loads(LATEST.read_text(encoding="utf-8"))
    if latest.get("version") != APP_VERSION:
        raise Stop(f"dist/latest.json 写的是 {latest.get('version')}，不是 {APP_VERSION}：先运行 python tools/publish.py")
    if latest.get("download", {}).get("mirrors", []) != []:
        raise Stop("dist/latest.json 里的 mirrors 不为空：删掉 dist 里的压缩包，重新运行 python tools/publish.py")
    need_setup()
    for name, path, digest in packages(latest):
        if not path.is_file() or remote_info(f"{DL}/{name}") != (path.stat().st_size, md5(path)):
            raise Stop(f"R2 上的 {name} 和本机的不一样（或者还没传）：先运行 python tools/publish.py")
    if not site_is_new(sha256(ZIP)):
        raise Stop("官网还不是这个版本：先运行 python tools/publish.py")
    print("    ✅ R2 上的压缩包、安装程序、补丁包，还有官网，都是这个版本")
    check_mirror(skip_mirror)
    local = LATEST.read_bytes()
    if remote_bytes(LATEST_URL) == local:
        print(f"\n线上的 latest.json（R2）已经是 {APP_VERSION}，不用再传")
        return
    online = online_version()
    if online and version_tuple(online) > version_tuple(APP_VERSION):
        raise Stop(f"线上已经是更新的 {online}，不能换回 {APP_VERSION}")

    print(f"\n    要发布：{online or '（没有）'} → {APP_VERSION}（{latest['date']}），开着自动检查的 Evo 会显示这些更新内容：")
    for note in latest["notes"]:
        print(f"      · {note}")
    if not yes:
        answer = ask_yes("    确认发布吗？输入 y 后回车：")
        if answer is None:
            raise Stop("需要确认：在终端里运行（会问你），或者确认过以后加 --yes")
        if not answer:
            print("    没有发布")
            return

    step(8, "上传 latest.json 到 R2")
    wrangler("r2", "object", "put", f"{BUCKET}/latest.json", "--file", str(LATEST), "--remote",
             "--cache-control", "max-age=300", "--content-type", "application/json; charset=utf-8")

    step(9, "确认线上的 latest.json 和本机的一样")
    if remote_bytes(LATEST_URL) != local:
        raise Stop(f"{LATEST_URL} 和本机的 dist/latest.json 不一样")
    print("    ✅ R2 上的和本机的一样")
    print(f"\n{APP_VERSION} 已发布。CDN 缓存最多 5 分钟，之后所有 Evo 检查更新都会看到新版本。")
    print("别忘了：提交发版改动并 git push origin main（推之前查一遍没有小程序的文件）")


def check_mirror(skip):
    """Mirror酱（国内渠道）上是不是已经是这个版本：GitHub Actions 在 --github 之后几分钟传过去。
    还不是就停下（不然选了国内渠道的玩家收到提醒却下不到）；skip：Mirror酱 出了问题、不等它（--skip-mirror）。"""
    if skip:
        print("    ⚠ 跳过 Mirror酱 的核对（--skip-mirror）：选了国内渠道的玩家要等 Mirror酱 收到才下得到")
        return
    try:
        online = mirrorchyan.latest(timeout=20)["version"]
    except mirrorchyan.MirrorError as e:
        raise Stop(f"问不到 Mirror酱 上的版本（{e}）：过一会儿再试；不等它就加 --skip-mirror") from e
    if online != APP_VERSION:
        raise Stop(f"Mirror酱 上还是 {online}：先 python tools/publish.py --github，等 GitHub Actions 把压缩包传给 Mirror酱"
                   "（gh run list 看进度，几分钟），再运行这一步；Mirror酱 出了问题、不等它就加 --skip-mirror")
    print(f"    ✅ Mirror酱 上也是 {APP_VERSION}")


# ---------- 第三段：GitHub Releases（2026-11-01 用户决定：多一个下载的地方） ----------

GH_PATHS = [Path(r"C:\Program Files\GitHub CLI\gh.exe")]  # 刚装好、终端还没重开时 PATH 里还没有它


def gh(*args):
    exe = shutil.which("gh") or next((str(p) for p in GH_PATHS if p.is_file()), None)
    if not exe:
        raise Stop("找不到 gh：先装 GitHub 的命令行工具（winget install --id GitHub.cli），再运行 gh auth login")
    return subprocess.run([exe, *args], cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def github_notes(latest, digest, setup_sha):
    """GitHub Releases 上这一版的说明（Markdown）：更新内容按"新增""改进""修复"分组（同官网更新日志页），怎么装、SHA-256。"""
    lines = []
    for name, _, items in changelog_groups(latest["notes"]):
        lines += [f"## {name}", *(f"- {item}" for item in items), ""]
    lines += [
        "---",
        f"下载下面的 `{SETUP_NAME}`，双击安装（可以自己选安装位置；开始菜单和 Windows 的\"应用和功能\"里有 Evo，能卸载）。",
        f"不想安装就下载 `{ZIP_NAME}`（免安装版），解压后打开 `Evo` 文件夹里的 `Evo.exe`。",
        "已经装了 Evo 的，在设置页点\"立即更新\"就行。",
        f"官网下载的是同样的文件：{SITE_URL}",
        "",
        f"SHA-256（安装程序）：`{setup_sha}`",
        f"SHA-256（免安装版）：`{digest}`",
    ]
    return "\n".join(lines) + "\n"


def github_sha256(name):
    url = f"https://github.com/{GITHUB_REPO}/releases/download/{TAG}/{name}"
    request = urllib.request.Request(url, headers={"User-Agent": f"Evo-publish/{APP_VERSION}"})
    got = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=300) as r:
        for block in iter(lambda: r.read(1 << 20), b""):
            got.update(block)
    return url, got.hexdigest()


def github_release_assets(dist_dir, zip_path, setup_path, zip_sha, setup_sha):
    """校验本地 .sha256 文件并生成 SHA256SUMS.txt，返回要上传和回验的 (文件名, 路径, SHA-256) 清单。"""
    checked = []
    for binary, want_sha in ((zip_path, zip_sha), (setup_path, setup_sha)):
        sha_path = dist_dir / f"{binary.name}.sha256"
        if not sha_path.is_file():
            raise Stop(f"dist 里没有 {sha_path.name}：先重新运行 python tools/publish.py 生成校验文件")
        parts = sha_path.read_text(encoding="utf-8").split()
        recorded = parts[0].lower() if parts else ""
        if recorded != want_sha.lower():
            raise Stop(f"{sha_path.name} 记录的 SHA-256 和本机 {binary.name} 不一致：请重新打包后再发布")
        checked.append(sha_path)
    sums_path = dist_dir / CHECKSUMS_NAME
    # 强制 LF 换行避免 Windows CRLF 破坏 GNU sha256sum 校验
    sums_path.write_text(
        f"{zip_sha}  {zip_path.name}\n{setup_sha}  {setup_path.name}\n",
        encoding="utf-8",
        newline="\n",
    )
    return [
        (zip_path.name, zip_path, zip_sha),
        (setup_path.name, setup_path, setup_sha),
        *((p.name, p, sha256(p)) for p in checked),
        (sums_path.name, sums_path, sha256(sums_path)),
    ]


def publish_github():
    step(10, "传到 GitHub Releases")
    if not (ZIP.is_file() and LATEST.is_file()):
        raise Stop(f"dist 里没有 {ZIP_NAME} 或 latest.json：先运行 python tools/publish.py")
    latest = json.loads(LATEST.read_text(encoding="utf-8"))
    if latest.get("version") != APP_VERSION:
        raise Stop(f"dist/latest.json 写的是 {latest.get('version')}，不是 {APP_VERSION}：先运行 python tools/publish.py")
    need_setup()
    # 2026-11-04 起在 --live 之前传（Mirror酱 从 GitHub Releases 拿压缩包）：只要第一段做完了，R2 和官网已经是这个版本
    on_r2 = all(remote_info(f"{DL}/{p.name}") == (p.stat().st_size, md5(p)) for p in (ZIP, SETUP))
    if not on_r2 or not site_is_new(sha256(ZIP)):
        raise Stop(f"R2 上的压缩包、安装程序或官网还不是 {APP_VERSION}：先运行 python tools/publish.py")
    commit = zip_commit(ZIP)
    if not commit:
        raise Stop(f"{ZIP_NAME} 不是从提交好的代码打的")
    full = git("rev-parse", commit)
    if "origin/main" not in git("branch", "-r", "--contains", full):
        raise Stop(f"压缩包的提交 {commit} 还没推到 GitHub：先 git push origin main（推之前查一遍没有小程序的文件）")
    digest = sha256(ZIP)
    setup_sha = sha256(SETUP)
    files = github_release_assets(DIST, ZIP, SETUP, digest, setup_sha)  # Mirror酱 的 Actions 只拿 Evo-*-win64.zip
    try:
        assets = json.loads(gh("release", "view", TAG, "--repo", GITHUB_REPO, "--json", "assets"))["assets"]
    except subprocess.CalledProcessError:
        assets = None  # 还没有这一版
    if assets is None:
        notes = DIST / f"github-notes-{APP_VERSION}.md"
        notes.write_text(github_notes(latest, digest, setup_sha), encoding="utf-8")
        print(f"    新建 {TAG}（提交 {commit}），上传 {ZIP_NAME}（{ZIP.stat().st_size / 2**20:.0f} MB）、"
              f"{SETUP_NAME}（{SETUP.stat().st_size / 2**20:.0f} MB）及校验文件…", flush=True)
        gh("release", "create", TAG, *(str(path) for _, path, _ in files), "--repo", GITHUB_REPO, "--target", full,
           "--title", f"Evo {APP_VERSION} 预览版", "--notes-file", str(notes))
    else:
        have = {a["name"] for a in assets}
        missing = [path for name, path, _ in files if name not in have]
        if missing:
            print(f"    {TAG} 已经有了，补传 {'、'.join(p.name for p in missing)} …", flush=True)
            gh("release", "upload", TAG, *map(str, missing), "--repo", GITHUB_REPO)
        else:
            print(f"    {TAG} 的全部资产（{'、'.join(name for name, _, _ in files)}）已经在 GitHub 上了")
    for name, _, want in files:
        print(f"    下载 {name} 回来核对 SHA-256 …", flush=True)
        url, got = github_sha256(name)
        if got != want:
            raise Stop(f"{url} 的 SHA-256 是 {got}，和本机的不一样")
    print(f"    ✅ 都和本机的一样：https://github.com/{GITHUB_REPO}/releases/tag/{TAG}")
    print("\nGitHub Actions 正在把压缩包和更新日志传给 Mirror酱（几分钟，gh run list 看进度）。"
          "传完以后最后一步：python tools/publish.py --live")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="发布新版本：上传压缩包、官网和 latest.json（说明见 publish.py 开头）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="试一遍：准备压缩包、预览官网要改的地方，不上传")
    mode.add_argument("--live", action="store_true", help="第三段：确认 Mirror酱 收到了，上传 latest.json，Evo 开始提醒更新")
    mode.add_argument("--github", action="store_true",
                      help="第二段：压缩包传到 GitHub Releases（先 git push origin main），GitHub Actions 自动传给 Mirror酱")
    parser.add_argument("--skip-mirror", action="store_true", help="和 --live 一起用：不等 Mirror酱 收到（它出了问题时）")
    parser.add_argument("--yes", action="store_true", help="和 --live 一起用：已经确认过，不再问")
    parser.add_argument("--changelog-ok", metavar="核对码", help="第一段用：更新日志的原文已经确认过（核对码见 --dry-run 的输出）")
    args = parser.parse_args()
    if update_check.is_test_version(APP_VERSION):  # 2026-11-20：测试版（如 0.7.0b）只发给测试的玩家，不上架
        print(f"❌ {APP_VERSION} 是测试版：不上传官网、GitHub Releases、Mirror酱 和 latest.json，把压缩包直接发给测试的玩家")
        return 1
    try:
        if args.live:
            go_live(args.yes, args.skip_mirror)
        elif args.github:
            publish_github()
        else:
            publish(args.dry_run, args.changelog_ok)
    except Stop as e:
        print(f"\n❌ 停下了：{e}")
        return 1
    except subprocess.CalledProcessError as e:
        print(f"\n❌ 停下了：{' '.join(map(str, e.cmd))} 出错（返回码 {e.returncode}）")
        return 1
    except (urllib.error.URLError, OSError) as e:
        print(f"\n❌ 停下了：网络或文件出错（{e}）")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
