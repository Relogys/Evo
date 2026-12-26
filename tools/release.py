"""做发布用的压缩包：python tools/release.py  →  dist/Evo-<版本号>-win64.zip 和同名的 .sha256 文件

按顺序做下面几件事，任何一步出问题就停下：
1. 重新数设置页的贡献者名单、重新下载头像（tools/contributors.py：GitHub 上合并 PR 最多的前五名，2026-12-03 用户要的），
   有变化就停下，提交了再来；数不了（没装 gh、没联网）只提醒，用现在的名单和头像。
   再检查代码都已提交：压缩包要对应一个确定的提交，没提交的改动不会被悄悄打进去
2. 跑全部测试（tests/run_all.py）
3. 打包（build.py），再编"只登记"的小安装程序放进 Evo\\_internal\\setup\\（tools/installer.py；2026-11-30 起：
   压缩包版一键更新以后用它原地变成安装版，code/installed.py）
4. 用打包好的 Evo.exe 自检一张总结页截图，确认识别模型、参照图都打进去了（截图只在开发者电脑上，没有就跳过）
5. 压缩：最外层是一个 Evo 文件夹，附上《使用说明（先看这个）.txt》（原文在 release/使用说明.txt），
   最后放所有文件的清单 Evo/_internal/evo_files.json（2026-11-04 起，Mirror酱 的增量包靠它核对，见 update_patch.py）
6. 算 SHA-256：写在官网上，下载的人可以核对文件有没有被改过
7. 做 exe 安装程序 Evo-<版本号>-setup.exe（tools/installer.py，Inno Setup 7；2026-11-30 用户定的）：用压缩包里的文件做，
   装出来的和压缩包一模一样（补丁包、Mirror酱 的增量包靠清单逐个核对）。没装 Inno Setup 7 时正式版停下，测试版、试流程跳过
8. 做补丁包（增量更新，2026-10-24 用户决定，以后每次发布都这样；格式见 code/update_patch.py）：给 dist 里最近
   PATCH_FROM 个旧版本（2026-10-29 起只做上一版的一个）（不早于 DELTA_SINCE：更早的 Evo 不会用补丁包）各做一个，只放变了的文件
9. 写 dist/latest.json：Evo 检查新版本时读的就是它（update_check.py）。更新内容取自 release/更新内容.txt；
   还写上压缩包和补丁包的地址、SHA-256 和大小，Evo 里的一键更新（updater.py）按它下载、核对。

版本号取自 storage.py 的 APP_VERSION。压缩包里没有 data_location.txt，所以别人的数据会放在他们自己电脑上程序旁边的
Evo Tracker Data（规则见 paths.py）。
只是想试一下流程、还有没提交的改动时：python tools/release.py --allow-dirty（文件名会带上 -dirty，不要发布这种；也不写 latest.json）
测试版（版本号带 b，如 0.7.0b；2026-11-20 起，录像的实验版只发 QQ 群）：照样跑测试、打包、自检、压缩、算 SHA-256，
不做补丁包、不写 latest.json（不进一键更新；publish.py 也会拒绝上传测试版）

做好以后用 python tools/publish.py 上传和核对（压缩包、官网、最后 latest.json，见 publish.py 开头）。
它按下面的顺序做——上传到 R2（dl.evotracker.cn）：先传压缩包和补丁包，确认能下载、SHA-256 对得上，
最后再传 latest.json——latest.json 一换，所有开着自动检查的 Evo 就会提醒更新，所以压缩包必须先到位。
latest.json 只让 CDN 缓存 5 分钟（max-age=300），换了以后很快就能被查到
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from datetime import date
from pathlib import Path

import code_path  # noqa: F401  先把 code/ 加进搜索路径，下面才能 import 程序代码（见 code_path.py）
import changelog
import contributors  # tools/contributors.py：设置页鸣谢卡片的贡献者名单
import installer  # tools/installer.py：exe 安装程序和登记用的小安装程序
import update_check
import update_patch
from storage import APP_VERSION

ROOT = Path(__file__).resolve().parent.parent  # 项目文件夹（本文件在 tools/ 里）
DIST = ROOT / "dist"
APP = DIST / "Evo"
README = ROOT / "release" / "使用说明.txt"
README_NAME = "使用说明（先看这个）.txt"
NOTES = ROOT / "release" / "更新内容.txt"
CHANGELOG = ROOT / "CHANGELOG.md"
DOWNLOAD_PAGE = "https://evotracker.cn/#download"
DOWNLOAD_BASE = "https://dl.evotracker.cn"  # 压缩包传到 R2 后的地址（publish.py 也是这个）
DELTA_SINCE = "0.4.0"  # 从这个版本起 Evo 会用补丁包，更早的版本不做补丁包（它们只会下完整的）
PATCH_FROM = 1  # 给最近几个旧版本做补丁包（更早的下完整的安装包）。2026-10-29 用户定只做上一版的一个：每多一个就多传约 10 MB，
#   发版时上传太久；跟着更新的玩家照样只下 10 MB 左右，落后两个版本以上的下完整的


# 压缩包里带不带"只登记"的小安装程序（带了，压缩包版一键更新以后就会原地变成安装版，code/installed.py）。
# 2026-11-30 打开：用户从"应用和功能"卸载试过、小安装程序真的登记 + 卸载也试过，都正常（见 docs/底座.md「安装程序」）。
# 改成 False 就不带了（老玩家不会被变成安装版）。exe 安装程序照样做，只是 publish.py 还不传它
REGISTER_STUB = True

CHECK_IMAGE = ROOT / "captures" / "live" / "20261016_211452" / "05_222749.png"
CHECK_EXPECT = "总结页 第 8 名，击杀/助攻/击倒 3/0/3，伤害 688"  # 这张截图的正确结果


class Stop(Exception):
    """某一步出了问题，停下来不往下做。"""


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          check=True).stdout.strip()


def step(n, text):
    print(f"\n[{n}/9] {text}", flush=True)


def update_contributors(allow_dirty):
    """重新数贡献者名单。有变化时返回变更文件列表（由调用方统一提示提交）。"""
    try:
        rows, changed = contributors.update()
    except contributors.CountError as e:
        print(f"    ⚠ 贡献者名单这次没重新数（{e}），安装包里用现在的名单")
        return []
    names = "、".join(f"{r['login']}（{r['merged']}）" for r in rows)
    if not changed:
        print(f"    贡献者名单和头像都没变：{names}")
        return []
    files = "、".join(changed)
    if allow_dirty:
        print(f"    ⚠ 贡献者名单或头像变了：{names}（已经改好 {files}，正式发布前要提交）")
    else:
        print(f"    贡献者名单或头像已更新：{names}（{files}）")
    return list(changed)


def sync_release_changelog(allow_dirty, testing):
    """正式版打包前自动将 release/更新内容.txt 同步到 CHANGELOG.md。有改动时返回 ['CHANGELOG.md']。"""
    if testing:
        print(f"    ⏭ 跳过：{APP_VERSION} 是测试版，不检查也不同步 CHANGELOG.md")
        return []
    if not NOTES.is_file():
        raise Stop(f"找不到 {NOTES.name}：请先写好这一版的更新内容")
    notes = changelog.parse_notes_file(NOTES)
    problems = changelog.validate_notes(notes)
    if problems:
        raise Stop("更新内容校验未通过：\n      - " + "\n      - ".join(problems))
    for w in changelog.note_warnings(notes):
        print(f"    ⚠ {w}")
    try:
        status, _ = changelog.sync_changelog(version=APP_VERSION, notes_path=NOTES, changelog_path=CHANGELOG)
    except (changelog.ChangelogError, ValueError) as e:
        raise Stop(f"自动同步 CHANGELOG.md 失败：{e}") from None
    for w in changelog.date_warnings(version=APP_VERSION, changelog_path=CHANGELOG):
        print(f"    ⚠ {w}")
    if status == "updated":
        if allow_dirty:
            print(f"    ⚠ CHANGELOG.md 已按 {NOTES.name} 自动同步 {APP_VERSION}（正式发布前要提交）")
        else:
            print(f"    CHANGELOG.md 已按 {NOTES.name} 自动同步 {APP_VERSION}")
        return ["CHANGELOG.md"]
    print(f"    CHANGELOG.md 已与 {APP_VERSION} 同步")
    return []


def check_clean(allow_dirty):
    changes = git("status", "--porcelain")
    if not changes:
        print("    代码都已提交")
        return False
    if not allow_dirty:
        raise Stop("还有没提交的改动（下面这些），先提交再做压缩包；只是试流程就加 --allow-dirty：\n" + changes)
    print("    ⚠ 有没提交的改动，这次的压缩包只能自己试，不要发布")
    return True


def run_tests():
    result = subprocess.run([sys.executable, "tests/run_all.py"], cwd=ROOT, capture_output=True,
                            text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    output = result.stdout + result.stderr
    if result.returncode != 0:
        print(output)
        raise Stop("测试没有全部通过")
    print(output[output.find("===== 结果"):].rstrip())


def self_check():
    """用打包好的 Evo.exe 识别一张总结页截图。数据和日志写到临时文件夹，不碰任何真实数据。"""
    if not CHECK_IMAGE.is_file():
        print(f"    ⏭ 跳过：找不到截图 {CHECK_IMAGE}")
        return
    with tempfile.TemporaryDirectory(prefix="evo-release-") as tmp:
        subprocess.run([str(APP / "Evo.exe"), "--check-image", str(CHECK_IMAGE)], cwd=APP, timeout=180,
                       env={**os.environ, "EVO_DATA_DIR": tmp}, check=True)
        log = (Path(tmp) / "logs" / "evo.log").read_text(encoding="utf-8")
    if CHECK_EXPECT not in log:
        print(log)
        raise Stop("打包好的 Evo.exe 自检结果不对")
    print(f"    ✅ {CHECK_EXPECT}")


def make_zip(target, readme_text):
    """压缩包：dist/Evo 里的文件、使用说明，最后是文件清单（update_patch.MANIFEST：每个文件的大小和 SHA-256，
    2026-11-04 起；Mirror酱 的增量包靠它拼出新版本、逐个核对）。返回一共几个文件。"""
    files = sorted(p for p in APP.rglob("*") if p.is_file())
    # 开头带 BOM、Windows 换行：用记事本打开一定不乱码
    readme = ("﻿" + readme_text.replace("\r\n", "\n").replace("\n", "\r\n")).encode("utf-8")
    listed = {}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in files:
            name = (Path("Evo") / path.relative_to(APP)).as_posix()
            z.write(path, name)
            listed[name] = [path.stat().st_size, sha256(path)]
        z.writestr(f"Evo/{README_NAME}", readme)
        listed[f"Evo/{README_NAME}"] = [len(readme), hashlib.sha256(readme).hexdigest()]
        if update_patch.MANIFEST in listed:
            raise Stop(f"dist/Evo 里已经有 {update_patch.MANIFEST}，和文件清单重名")
        z.writestr(update_patch.MANIFEST, json.dumps({"version": APP_VERSION, "files": listed}, ensure_ascii=False, indent=1))
    return len(files) + 2


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def version_tuple(text):
    return update_check.version_tuple(text)  # 认得测试版的 b（"0.7.0b"），比同号的正式版旧


def old_packages():
    """dist 里要做补丁包的旧版本：比现在的旧、不早于 DELTA_SINCE 的最近 PATCH_FROM 个。返回 [(版本号, 压缩包)]。
    压缩包要和打包时记下的 SHA-256（.sha256 文件）一样：被改过就不用它（那个版本的人照样能下完整的安装包）。"""
    found = []
    for path in DIST.glob("Evo-*-win64.zip"):
        m = re.fullmatch(r"Evo-(\d+\.\d+\.\d+)-win64\.zip", path.name)
        if not m or not version_tuple(DELTA_SINCE) <= version_tuple(m.group(1)) < version_tuple(APP_VERSION):
            continue
        recorded = DIST / f"{path.name}.sha256"
        if not recorded.is_file() or recorded.read_text(encoding="utf-8").split()[0] != sha256(path):
            print(f"    ⚠ 跳过 {path.name}：和打包时记下的 SHA-256 不一样（或者没记），{m.group(1)} 的人会下完整的安装包")
            continue
        found.append((m.group(1), path))
    return sorted(found, key=lambda item: version_tuple(item[0]))[-PATCH_FROM:]


def make_patches(target):
    """给最近几个旧版本各做一个补丁包。返回 {旧版本号: (补丁包文件名, SHA-256, 大小)}。"""
    patches = {}
    for version, path in old_packages():
        name = update_patch.patch_name(APP_VERSION, version)
        took, total = update_patch.make(path, target, DIST / name, version, APP_VERSION)
        size = (DIST / name).stat().st_size
        patches[version] = (name, sha256(DIST / name), size)
        print(f"    {name}：{total} 个文件里变了 {took} 个，{size / 2**20:.1f} MB")
    if not patches:
        print(f"    没有要做补丁包的旧版本（dist 里没有 {DELTA_SINCE} 到 {APP_VERSION} 之间的压缩包）：大家都下完整的安装包")
    return patches


def write_latest(today, name, digest, size, patches):
    """写 dist/latest.json（格式见 update_check.py）。更新内容：release/更新内容.txt 里每行一条，# 开头的行不算。
    download 是一键更新用的（updater.py）：Evo 从这个地址下载压缩包，核对 SHA-256 和大小；太慢或连不上时改用 mirrors；
    patches 是补丁包（从这些版本升上来只下载变了的文件）。"""
    notes = [line.strip() for line in NOTES.read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.strip().startswith("#")] if NOTES.is_file() else []
    if len(notes) > 10 or any(len(n) > 200 for n in notes):
        raise Stop(f"{NOTES.name} 最多 10 条、每条不超过 200 字（Evo 只显示这么多）")
    latest = {"version": APP_VERSION, "date": today, "page": DOWNLOAD_PAGE, "notes": notes,
              "download": {"url": f"{DOWNLOAD_BASE}/{name}", "sha256": digest, "size": size,
                           "mirrors": [],
                           "patches": {version: {"url": f"{DOWNLOAD_BASE}/{patch}", "sha256": patch_digest,
                                                 "size": patch_size, "mirrors": []}
                                       for version, (patch, patch_digest, patch_size) in patches.items()}}}
    target = DIST / "latest.json"
    target.write_text(json.dumps(latest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"    {target}：版本 {APP_VERSION}，{len(notes)} 条更新内容")
    for note in notes:
        print(f"      · {note}")


def check_observer_edition_version(version=None, environ=None):
    """OB 专版发版硬护栏：EVO_OB_EDITION=1 时严禁使用正式版本号发布"""
    env = os.environ if environ is None else environ
    if env.get("EVO_OB_EDITION") != "1":
        return
    ver = APP_VERSION if version is None else version
    if not update_check.is_test_version(ver):
        raise Stop(
            f"禁止用正式版本号 {ver} 发布赛事 OB 专版（EVO_OB_EDITION=1）："
            "请改用测试版本号（如 0.8.9b1）防止误发进正式版自动更新通道"
        )


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="做发布用的压缩包（打包、自检、压缩、算 SHA-256）")
    parser.add_argument("--allow-dirty", action="store_true", help="有没提交的改动也继续（只用来试流程，不要发布）")
    args = parser.parse_args()

    try:
        check_observer_edition_version()
        step(1, "更新贡献者名单和 CHANGELOG.md，检查代码是否都已提交")
        testing = update_check.is_test_version(APP_VERSION)
        contrib_changed = update_contributors(args.allow_dirty)
        changelog_changed = sync_release_changelog(args.allow_dirty, testing)
        auto_changed = contrib_changed + changelog_changed
        if auto_changed and not args.allow_dirty:
            if contrib_changed and changelog_changed:
                hint = (
                    "    git add panel/static/contributors.json panel/static/avatars CHANGELOG.md\n"
                    f'    git commit -m "发版准备：更新贡献者名单和 {APP_VERSION} 更新日志"'
                )
            elif contrib_changed:
                hint = contributors.commit_hint()
            else:
                hint = f'    git add CHANGELOG.md\n    git commit -m "更新日志：同步 {APP_VERSION}"'
            raise Stop(
                f"已自动更新 {'、'.join(auto_changed)}，提交以后再运行：\n{hint}"
            )
        dirty = check_clean(args.allow_dirty)
        commit = git("rev-parse", "--short", "HEAD") + ("+改动" if dirty else "")
        if not testing:
            problems = changelog.check_all(notes_path=NOTES, changelog_path=CHANGELOG, version=APP_VERSION, strict_version=not dirty)
            if problems:
                raise Stop("更新日志校验未通过：\n      - " + "\n      - ".join(problems))
        with_installer = installer.find_iscc() is not None  # 做 exe 安装程序要 Inno Setup 7（只在开发电脑上）
        if not with_installer:
            if not (dirty or testing):
                raise Stop("没装 Inno Setup 7，做不了安装程序：winget install JRSoftware.InnoSetup.7 --scope user")
            print("    ⚠ 没装 Inno Setup 7：这次不做安装程序、不带登记用的小安装程序（测试版、试流程才允许）")

        step(2, "跑全部测试")
        run_tests()

        step(3, "打包（build.py）")
        subprocess.run([sys.executable, "tools/build.py"], cwd=ROOT, env=os.environ.copy(), check=True)
        if (APP / "data_location.txt").exists():
            raise Stop("dist/Evo 里有 data_location.txt，别人的数据会被指到你电脑上的文件夹，不能发布")
        if with_installer and REGISTER_STUB:
            try:
                stub = installer.register_stub(APP_VERSION, APP)
            except installer.InstallerError as e:
                raise Stop(f"编登记用的小安装程序出错：{e}") from None
            print(f"    登记用的小安装程序：Evo\\{stub.relative_to(APP)}（{stub.stat().st_size / 2**20:.1f} MB）")

        step(4, "用打包好的 Evo.exe 自检")
        self_check()

        step(5, "压缩")
        name = f"Evo-{APP_VERSION}{'-dirty' if dirty else ''}-win64.zip"
        target = DIST / name
        today = f"{date.today():%Y-%m-%d}"
        readme = README.read_text(encoding="utf-8").format(version=APP_VERSION, date=today, commit=commit)
        count = make_zip(target, readme)
        size = target.stat().st_size
        print(f"    {target}（{count} 个文件，{size / 2**20:.0f} MB）")

        step(6, "算 SHA-256")
        digest = sha256(target)
        (DIST / f"{name}.sha256").write_text(f"{digest}  {name}\n", encoding="utf-8")
        print(f"    {digest}")

        step(7, "做 exe 安装程序（Inno Setup 7）")
        setup = None
        if with_installer:
            try:
                setup, setup_digest = installer.build_setup(target, APP_VERSION + ("-dirty" if dirty else ""))
            except installer.InstallerError as e:
                raise Stop(f"做安装程序出错：{e}") from None
            print(f"    {setup}（{setup.stat().st_size / 2**20:.0f} MB）\n    {setup_digest}")
        else:
            print("    ⏭ 跳过：没装 Inno Setup 7")

        step(8, "做补丁包（一键更新只下载变了的文件）")
        if dirty:
            print("    ⏭ 跳过：有没提交的改动，这次的压缩包不能发布")
        elif testing:
            print(f"    ⏭ 跳过：{APP_VERSION} 是测试版，不进一键更新")
        else:
            patches = make_patches(target)

        step(9, "写版本号文件 latest.json")
        if dirty:
            print("    ⏭ 跳过：有没提交的改动，这次的压缩包不能发布")
        elif testing:
            print(f"    ⏭ 跳过：{APP_VERSION} 是测试版，不进一键更新")
        else:
            write_latest(today, name, digest, size, patches)
    except Stop as e:
        print(f"\n❌ 停下了：{e}")
        return 1
    except subprocess.CalledProcessError as e:
        print(f"\n❌ 停下了：{' '.join(map(str, e.cmd))} 出错（返回码 {e.returncode}）")
        return 1

    print(f"\n完成：{name}，{size / 2**20:.0f} MB，版本 {APP_VERSION}，代码 {commit}")
    print(f"SHA-256：{digest}")
    if setup:
        print(f"安装程序：{setup.name}，{setup.stat().st_size / 2**20:.0f} MB")
    if dirty:
        print("⚠ 这次有没提交的改动，只能自己试，不要发布")
    elif testing:
        print(f"\n{APP_VERSION} 是测试版：把压缩包直接发给测试的玩家（如 QQ 群），不要用 publish.py 上传")
    else:
        print("\n上传：python tools/publish.py（先传压缩包和官网、逐项核对；再 --github 传 GitHub Releases 和 Mirror酱；"
              "最后 python tools/publish.py --live 传 latest.json）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
