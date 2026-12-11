"""数 GitHub 上合并进 Evo 的 PR，合并过的人按 PR 数排好写进 panel/static/contributors.json，头像存进 panel/static/avatars/，设置页鸣谢卡片读它们。

    python tools/contributors.py           重新数一遍、重新下载头像，变了就改文件（要装好 gh，而且 gh auth login 过）
    python tools/contributors.py --check   只数、只下载，不改文件；有变化时退出码是 1

规则（2026-12-03 用户定的）："开发者"只留用户自己；"贡献者"按合并了多少个 PR 排，提了没合并、被关掉的不算；
Mirror酱 的账号不专门去掉。一样多时先合并的排前面。合进哪个分支都算（main、beta）。
文件里是所有合并过 PR 的人（2026-12-04 用户要的"查看全部贡献者"，算法用户选了"合并过的都算"）：鸣谢卡片排行榜只列前五，
其余的点"查看全部贡献者"展开成一排头像（前五名有几个由面板定，panel_settings.CONTRIB_TOP）。
不算的：开发者自己（SKIP，开发者那一栏已经有了），GitHub 的机器人账号（比如 dependabot，账号类型就是机器人），
用户点名不列的人（EXCLUDE：合并过 PR 也不列，头像也不下载；按 GitHub 用户名认，他改了名会重新出现）。

头像（2026-12-03 用户选了"排行榜"样式，带头像）：名单上所有人和开发者的 GitHub 头像，统一成 96×96 的 PNG
（GitHub 上有的是 JPEG），存成 panel/static/avatars/<用户名>.png；不在名单上的旧头像删掉。

什么时候更新：每次发版时 release.py 第 1 步自动跑一次，有变化就停下，提交了才往下打包。所以安装包里的名单和头像是发版那天的，
玩家那边不联网（鸣谢卡片不联网是 2026-11-07 用户定的）。数不了、头像下不下来（没装 gh、没联网）只提醒一句，
什么都不改，照样用现在的名单和头像（先把头像全下载好才一起写，不会只改一半）。
文件里只放 GitHub 用户名和合并了几个 PR，主页地址、头像路径由面板拼（panel_settings.load_contributors）。
"""

import argparse
import io
import json
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent.parent  # 项目文件夹（本文件在 tools/ 里）
FILE = ROOT / "panel" / "static" / "contributors.json"
AVATARS = ROOT / "panel" / "static" / "avatars"
REPO = "Evo-Apex/Evo"
SKIP = {"AugustHuangMX"}  # 开发者（panel_settings.DEVELOPERS 里的 GitHub 用户名），不重复列进贡献者；tests/test_contributors.py 查两边对得上
EXCLUDE = {  # 用户点名不列进贡献者的人（GitHub 用户名，不分大小写）。不要和 SKIP 合在一起：SKIP 里的人要下载头像、显示在开发者那一栏
    "CuteLittleSky",  # 2026-12-03 用户要的
}
GH_PATHS = [Path(r"C:\Program Files\GitHub CLI\gh.exe")]  # 刚装好、终端还没重开时 PATH 里还没有它（同 publish.py）
NOTE = "tools/contributors.py 生成的，不要手改：发版时 release.py 自动重新数一遍"
AVATAR_URL = "https://github.com/{login}.png?size={size}"  # GitHub 跳转到 avatars.githubusercontent.com
AVATAR_SIZE = 96  # 页面上最大 44px，96 在高分屏上也清楚；一张 2–20 KB
AVATAR_MAX_BYTES = 2_000_000


class CountError(Exception):
    """没数成（没装 gh、没登录、没联网、一个都没数到、头像下不下来）：什么都不改。"""


def rank(prs, top=None, skip=SKIP | EXCLUDE):
    """prs：gh pr list --json author,mergedAt 的结果。按合并的 PR 数排，一样多时先合并的在前，返回
    [{"login": 用户名, "merged": 合并了几个}]（默认所有合并过的人，给了 top 就只要前 top 个）。
    作者是机器人、开发者自己、点名不列的人、账号已注销（author 是空的）的不算。"""
    skip = {name.lower() for name in skip}
    people = {}
    for pr in prs:
        author = pr.get("author") or {}
        login = author.get("login")
        if not login or author.get("is_bot") or login.lower() in skip:
            continue
        person = people.setdefault(login, {"login": login, "merged": 0, "first": pr["mergedAt"]})
        person["merged"] += 1
        person["first"] = min(person["first"], pr["mergedAt"])  # 时间是 2026-11-28T16:29:13Z 这样的，按字符串比就是按时间比
    ordered = sorted(people.values(), key=lambda p: (-p["merged"], p["first"]))
    return [{"login": p["login"], "merged": p["merged"]} for p in ordered[:top]]


def fetch():
    """用 gh 读 GitHub 上所有合并了的 PR。"""
    exe = shutil.which("gh") or next((str(p) for p in GH_PATHS if p.is_file()), None)
    if not exe:
        raise CountError("找不到 gh（GitHub 的命令行工具）")
    try:
        out = subprocess.run([exe, "pr", "list", "--repo", REPO, "--state", "merged", "--limit", "1000",
                              "--json", "number,author,mergedAt"],
                             capture_output=True, text=True, encoding="utf-8", check=True, timeout=60).stdout
        return json.loads(out)
    except subprocess.CalledProcessError as e:
        raise CountError(f"gh 出错：{(e.stderr or '').strip() or e}") from None
    except (subprocess.TimeoutExpired, OSError, ValueError) as e:
        raise CountError(f"没读到 GitHub 上的 PR：{e}") from None


def to_png(data, size=AVATAR_SIZE):
    """下载来的头像（PNG、JPEG、GIF 都可能）→ size×size 的 PNG 字节（不是正方形的从中间裁）。"""
    with Image.open(io.BytesIO(data)) as img:
        img.seek(0)  # 动图只要第一帧
        img = img.convert("RGBA" if "A" in img.getbands() or img.mode == "P" else "RGB")
        img = ImageOps.fit(img, (size, size), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, "PNG", optimize=True)
        return out.getvalue()


def fetch_avatar(login):
    """下载一个人的 GitHub 头像，返回 PNG 字节。"""
    request = urllib.request.Request(AVATAR_URL.format(login=login, size=AVATAR_SIZE), headers={"User-Agent": "evo-release"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = response.read(AVATAR_MAX_BYTES + 1)
        if len(data) > AVATAR_MAX_BYTES:
            raise ValueError("文件太大")
        return to_png(data)
    except (OSError, ValueError) as e:  # 连不上、404、不是图片（PIL 的 UnidentifiedImageError 也是 OSError）
        raise CountError(f"{login} 的头像没下载下来：{e}") from None


def read(path=None):
    """现在文件里的名单（path 默认是 FILE）；没有文件、读不懂时是空的。"""
    try:
        return json.loads((path or FILE).read_text(encoding="utf-8"))["contributors"]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def write(rows, path=None):
    text = json.dumps({"_说明": NOTE, "contributors": rows}, ensure_ascii=False, indent=2) + "\n"
    (path or FILE).write_text(text, encoding="utf-8", newline="\n")


def avatar_changes(pngs, folder):
    """和文件夹里现在的头像比：返回 (要写的 {文件名: 字节}, 要删的文件名)。"""
    to_write = {f"{login}.png": png for login, png in pngs.items()
                if not (folder / f"{login}.png").is_file() or (folder / f"{login}.png").read_bytes() != png}
    to_delete = sorted(p.name for p in folder.glob("*.png") if p.stem not in pngs) if folder.is_dir() else []
    return to_write, to_delete


def update(path=None, check_only=False, folder=None):
    """重新数一遍、重新下载头像（path 默认是 FILE，folder 默认是 AVATARS）。
    返回 (新名单, 变了的文件名列表)；有变化而且不是 check_only 就改文件。头像全下载好了才动文件。"""
    path, folder = path or FILE, folder or AVATARS
    rows = rank(fetch())
    if not rows:  # 至少有几个合并了的 PR，一个都没数到说明是哪里出错了，别把名单清空
        raise CountError("GitHub 上一个合并了的 PR 都没数到")
    pngs = {login: fetch_avatar(login) for login in sorted(SKIP) + [r["login"] for r in rows]}
    to_write, to_delete = avatar_changes(pngs, folder)
    changed = ([path.name] if rows != read(path) else []) + [f"avatars/{n}" for n in sorted(to_write) + to_delete]
    if changed and not check_only:
        write(rows, path)
        folder.mkdir(parents=True, exist_ok=True)
        for name, png in to_write.items():
            (folder / name).write_bytes(png)
        for name in to_delete:
            (folder / name).unlink()
    return rows, changed


def commit_hint():
    """有变化时提示怎么提交（新头像要先 git add，git commit -- 路径 不认还没进 git 的新文件）。"""
    paths = f"{FILE.relative_to(ROOT).as_posix()} {AVATARS.relative_to(ROOT).as_posix()}"
    return f"    git add {paths}\n    git commit -m \"贡献者名单：发版前重新数\" -- {paths}"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="数 GitHub 上合并进 Evo 的 PR，更新设置页的贡献者名单和头像")
    parser.add_argument("--check", action="store_true", help="只数、只下载，不改文件；有变化时退出码是 1")
    args = parser.parse_args()
    try:
        rows, changed = update(check_only=args.check)
    except CountError as e:
        print(f"没数成：{e}")
        return 2
    for n, row in enumerate(rows, 1):
        print(f"  {n}. {row['login']}：合并了 {row['merged']} 个 PR")
    if not changed:
        print("名单和头像都没变")
    elif args.check:
        print(f"有变化（没改文件）：{'、'.join(changed)}；运行 python tools/contributors.py 更新")
    else:
        print(f"改好了：{'、'.join(changed)}。记得提交：\n{commit_hint()}")
    return 1 if changed and args.check else 0


if __name__ == "__main__":
    sys.exit(main())
