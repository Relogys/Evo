"""设置页鸣谢卡片的"贡献者"名单和头像（2026-12-03 用户要的：GitHub 上合并 PR 最多的前五名，tools/contributors.py 数、
下载头像，panel_settings.load_contributors 读）。不联网：GitHub 上的 PR、头像都用假的代替。页面上怎么显示在 test_follow.py 里查。

- 排名：按合并的 PR 数，一样多时先合并的在前，合并过的都列上（排行榜列前五、其余展开看是面板的事，2026-12-04）；
  机器人账号、开发者自己、点名不列的人（contributors.EXCLUDE，大小写不同也算）、已注销的账号（作者是空的）不算
- 开发者自己（contributors.SKIP）和 panel_settings.DEVELOPERS 里的 GitHub 用户名对得上
- 更新：名单变了才改文件，没变不动；只看（check_only）不改；一个都没数到时报错、不把名单清空；没装 gh 时报错
- 头像：GitHub 上的 JPEG、PNG、不是正方形的都统一成 96×96 的 PNG；名单上的人和开发者都下载，掉出前五的旧头像删掉；
  头像变了也算有变化；有一个下不下来就报错、名单和头像都不动
- 面板读文件：主页地址、头像路径自己拼；没有头像图片时是 None（页面上显示名字的第一个字）；不像 GitHub 用户名的跳过；
  没有文件、读不懂时是空的（不显示这一栏）
- 仓库里的名单（panel/static/contributors.json）读得出来，没有开发者自己、点名不列的人，每个人（加上开发者）都有 96×96 的头像

运行：python tests/test_contributors.py
"""

import io
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

from _bootstrap import add_tools_path

add_tools_path()
import contributors  # noqa: E402  tools/contributors.py
import panel_settings  # noqa: E402
from PIL import Image  # noqa: E402

TEMP = Path(tempfile.mkdtemp(prefix="evo-contributors-"))


def pr(login, merged_at, bot=False):
    return {"number": 1, "author": {"login": login, "is_bot": bot}, "mergedAt": merged_at}


PRS = [  # 和 GitHub 上 2026-12-03 的差不多，再加几种不算的
    pr("KellyCaesar", "2026-11-28T16:29:13Z"), pr("KellyCaesar", "2026-11-25T20:07:44Z"), pr("KellyCaesar", "2026-11-15T10:00:00Z"),
    pr("Tied", "2026-11-05T12:00:00Z"), pr("Tied", "2026-11-06T12:00:00Z"),
    pr("EvilScho1ar", "2026-11-25T20:09:58Z"), pr("EvilScho1ar", "2026-11-03T08:00:00Z"),  # 和 Tied 一样多，但先合并
    pr("MirrorChyanDesu", "2026-11-04T09:00:00Z"), pr("wzxlll33", "2026-11-18T09:00:00Z"),
    pr("Late", "2026-12-01T09:00:00Z"),  # 第六名：排行榜放不下，展开才看得到
    pr("dependabot", "2026-11-01T00:00:00Z", bot=True), pr("dependabot", "2026-11-02T00:00:00Z", bot=True),
    pr("AugustHuangMX", "2026-11-01T00:00:00Z"), pr("augusthuangmx", "2026-11-02T00:00:00Z"),  # 开发者自己（大小写不同也算）
    pr("CuteLittleSky", "2026-11-05T12:00:00Z"), pr("cutelittlesky", "2026-11-06T12:00:00Z"),  # 用户点名不列的（EXCLUDE，大小写不同也算）
    {"number": 2, "author": None, "mergedAt": "2026-11-01T00:00:00Z"},  # 账号注销了
]
EXPECTED = [{"login": "KellyCaesar", "merged": 3}, {"login": "EvilScho1ar", "merged": 2}, {"login": "Tied", "merged": 2},
            {"login": "MirrorChyanDesu", "merged": 1}, {"login": "wzxlll33", "merged": 1}]
ALL = EXPECTED + [{"login": "Late", "merged": 1}]  # 合并过的都在文件里


def rank_checks():
    return {
        "排名：按合并的 PR 数，一样多时先合并的在前，合并过的都列上（第六名也在）": contributors.rank(PRS) == ALL,
        "给了 top 就只要前几个": contributors.rank(PRS, top=5) == EXPECTED,
        "机器人账号、开发者自己、已注销的账号不算": not {"dependabot", "AugustHuangMX", "augusthuangmx"}
            & {r["login"] for r in contributors.rank(PRS, top=99)},
        "点名不列的人（EXCLUDE）合并过 PR 也不算，大小写不同也认得": "CuteLittleSky" in contributors.EXCLUDE
            and not {"cutelittlesky"} & {r["login"].lower() for r in contributors.rank(PRS, top=99)},
        "点名不列的人和开发者分开放（不然会下载他的头像、和 DEVELOPERS 对不上）": not contributors.EXCLUDE & contributors.SKIP,
        "Mirror酱 的账号照样算（用户说不用专门去掉）": "MirrorChyanDesu" in {r["login"] for r in contributors.rank(PRS)},
        "一个都没有时是空的": contributors.rank([]) == [],
        "开发者自己（SKIP）和 panel_settings.DEVELOPERS 里的 GitHub 用户名对得上":
            {d["url"].rstrip("/").rsplit("/", 1)[-1] for d in panel_settings.DEVELOPERS} == contributors.SKIP,
    }


def fake_avatar(version=1):
    """假的下载头像：每个人的字节不一样，version 换了表示这个人换了头像。"""
    return lambda login: f"PNG {login} v{version if login == 'KellyCaesar' else 1}".encode()


def update_checks():
    path, folder = TEMP / "contributors.json", TEMP / "avatars"
    folder.mkdir()
    (folder / "Gone.png").write_bytes(b"old")  # 以前在前五、现在掉出去的人
    people = ["AugustHuangMX"] + [r["login"] for r in ALL]
    out = {}
    with mock.patch.object(contributors, "fetch", return_value=PRS), \
            mock.patch.object(contributors, "fetch_avatar", side_effect=fake_avatar()):
        rows, changed = contributors.update(path, folder=folder)
        saved = json.loads(path.read_text(encoding="utf-8"))
        out["第一次：名单变了，写进文件（带一句不要手改）"] = (rows == ALL and saved["contributors"] == ALL
                                               and "不要手改" in saved["_说明"] and changed[0] == "contributors.json")
        out["头像：名单上的人和开发者都存下来，不在名单上的旧头像删掉"] = (
            sorted(p.name for p in folder.iterdir()) == sorted(f"{u}.png" for u in people)
            and (folder / "KellyCaesar.png").read_bytes() == b"PNG KellyCaesar v1" and "avatars/Gone.png" in changed)
        before = [p.stat().st_mtime_ns for p in sorted(folder.iterdir())] + [path.stat().st_mtime_ns]
        _, changed = contributors.update(path, folder=folder)
        out["再数一遍：名单、头像都没变，不动文件"] = (changed == [] and before
                                         == [p.stat().st_mtime_ns for p in sorted(folder.iterdir())] + [path.stat().st_mtime_ns])
    with mock.patch.object(contributors, "fetch", return_value=PRS), \
            mock.patch.object(contributors, "fetch_avatar", side_effect=fake_avatar(2)):
        _, changed = contributors.update(path, folder=folder)
        out["有人换了头像：也算有变化，只改那一张"] = (changed == ["avatars/KellyCaesar.png"]
                                           and (folder / "KellyCaesar.png").read_bytes() == b"PNG KellyCaesar v2")
    more = PRS + [pr("Late", "2026-12-02T09:00:00Z"), pr("Late", "2026-12-03T09:00:00Z"), pr("Newbie", "2026-12-04T09:00:00Z")]
    with mock.patch.object(contributors, "fetch", return_value=more), \
            mock.patch.object(contributors, "fetch_avatar", side_effect=fake_avatar(2)):
        rows, changed = contributors.update(path, check_only=True, folder=folder)
        out["只看（--check）：说变了，但不改文件、不下新头像"] = (rows[1] == {"login": "Late", "merged": 3}
            and "contributors.json" in changed and "avatars/Newbie.png" in changed
            and contributors.read(path) == ALL and not (folder / "Newbie.png").exists())

    def broken(login):
        if login == "Newbie":
            raise contributors.CountError("Newbie 的头像没下载下来：404")
        return fake_avatar(2)(login)
    with mock.patch.object(contributors, "fetch", return_value=more), \
            mock.patch.object(contributors, "fetch_avatar", side_effect=broken):
        try:
            contributors.update(path, folder=folder)
            out["有一个头像下不下来：报错，名单和头像都不动"] = False
        except contributors.CountError as e:
            out["有一个头像下不下来：报错，名单和头像都不动"] = ("Newbie" in str(e) and contributors.read(path) == ALL
                                                       and not (folder / "Newbie.png").exists())
    with mock.patch.object(contributors, "fetch", return_value=[pr("dependabot", "2026-11-01T00:00:00Z", bot=True)]):
        try:
            contributors.update(path, folder=folder)
            out["一个都没数到：报错、不清空名单"] = False
        except contributors.CountError:
            out["一个都没数到：报错、不清空名单"] = contributors.read(path) == ALL
    with mock.patch.object(contributors.shutil, "which", return_value=None), \
            mock.patch.object(contributors, "GH_PATHS", [TEMP / "没有这个" / "gh.exe"]):
        try:
            contributors.fetch()
            out["没装 gh：报错（发版时只提醒，用现在的名单）"] = False
        except contributors.CountError as e:
            out["没装 gh：报错（发版时只提醒，用现在的名单）"] = "gh" in str(e)
    return out


def png_checks():
    """GitHub 上的头像有 JPEG、PNG，个别不是正方形、带透明：都变成 96×96 的 PNG。"""
    def encode(img, fmt):
        buf = io.BytesIO()
        img.save(buf, fmt)
        return buf.getvalue()

    def opened(data):
        img = Image.open(io.BytesIO(data))
        return img.format, img.size, img.mode
    jpeg = encode(Image.new("RGB", (120, 100), (200, 40, 40)), "JPEG")
    gif = Image.new("P", (40, 40), 0)
    gif.info["transparency"] = 0
    try:
        contributors.to_png(b"not an image")
        not_image = False
    except OSError:
        not_image = True
    return {
        "头像：JPEG、不是正方形的变成 96×96 的 PNG": opened(contributors.to_png(jpeg)) == ("PNG", (96, 96), "RGB"),
        "头像：带透明的（调色板 GIF）留着透明": opened(contributors.to_png(encode(gif, "GIF"))) == ("PNG", (96, 96), "RGBA"),
        "头像：同一张图转两次字节一样（发版时不会白白算成\"变了\"）": contributors.to_png(jpeg) == contributors.to_png(jpeg),
        "头像：不是图片时报错（fetch_avatar 把它变成\"没下载下来\"）": not_image,
    }


def panel_checks():
    good = TEMP / "panel_good.json"
    good.write_text(json.dumps({"contributors": [
        {"login": "KellyCaesar", "merged": 3},
        {"login": "<script>", "merged": 9}, {"login": "a/../b", "merged": 9}, {"login": "x" * 40, "merged": 9},  # 不像 GitHub 用户名
        {"login": "wzxlll33", "merged": "1", "url": "https://example.com/"},  # 文件里的地址不用
    ]}), encoding="utf-8")
    bad = TEMP / "panel_bad.json"
    bad.write_text("{不是 JSON", encoding="utf-8")
    pics = TEMP / "panel_avatars"
    pics.mkdir()
    (pics / "KellyCaesar.png").write_bytes(b"png")  # wzxlll33 没有头像图片
    shipped = panel_settings.load_contributors()
    shipped_pics = [panel_settings.AVATAR_DIR / f"{u}.png" for u in sorted(contributors.SKIP) + [c["login"] for c in shipped]]
    return {
        "面板读名单：主页地址、头像路径自己拼，没有头像图片时是 None，不像 GitHub 用户名的跳过":
            panel_settings.load_contributors(good, pics) == (
                {"login": "KellyCaesar", "merged": 3, "url": "https://github.com/KellyCaesar", "avatar": "avatars/KellyCaesar.png"},
                {"login": "wzxlll33", "merged": 1, "url": "https://github.com/wzxlll33", "avatar": None}),
        "没有文件、读不懂时是空的（不显示这一栏）": panel_settings.load_contributors(TEMP / "没有.json") == ()
            and panel_settings.load_contributors(bad) == (),
        "仓库里的名单读得出来，没有开发者自己、点名不列的人": len(shipped) > 0
            and not {u.lower() for u in contributors.SKIP | contributors.EXCLUDE} & {c["login"].lower() for c in shipped}
            and panel_settings.CONTRIBUTORS == shipped,
        "仓库里每个人（加上开发者）都有 96×96 的 PNG 头像，没有多余的": all(
            p.is_file() and Image.open(p).format == "PNG" and Image.open(p).size == (96, 96) for p in shipped_pics)
            and sorted(panel_settings.AVATAR_DIR.glob("*.png")) == sorted(shipped_pics)
            and all(c["avatar"] for c in shipped),
    }


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    checks = {}
    checks.update(rank_checks())
    checks.update(update_checks())
    checks.update(png_checks())
    checks.update(panel_checks())
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
