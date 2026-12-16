"""多账号：账号对照表（storage.py）和"检测到新的玩家名"弹窗（panel_app.py + base.html）。不用截图。

- 对照表：第一个名字自动成为第一个账号；只差空格、1 / l / I OCR 混淆的算同一个名字；新名字先单独算一个账号、等回答；
  合并后局数加在一起、显示最近一局用的名字；"另一个账号"保持单独；名字还没登记时回答也有效；
  旧数据库（版本 2）升级后有对照表
- 弹窗（用 Flask 自带的测试客户端，不开浏览器）：有新名字时弹出，名字很像的账号排在前面；没有口令不能提交；
  选"同一个人"后合并、不再弹、有提示；选"另一个账号"后单独一个账号；选了不存在的账号不保存；
  "稍后再问"后同一个窗口里不再弹，新开的窗口（新的会话）照样问；没有新名字时不弹
- 切换账号：只有 1 个账号时不显示切换、全部照常显示（包括没认出玩家名的局）；2 个以上时默认看最近玩过的账号，
  总览、战绩、传奇筛选、待确认数都只算这个账号；切换后换页面还记得，去掉页码和展开的那一局；
  "全部账号"时段位和走势图提示选一个账号；每局详情里有玩家名
- 设置页"账号"一栏：把名字并到别的账号、再拆回来；并到不存在的账号不保存
- 删除一个账号：小号的局（连同队友、读数、武器、截图）、大厅读数、历史赛季都删掉，名字从对照表去掉（不管空格）；
  主号和没认出玩家名的局不动；删前备份；没有口令、不存在的账号不删；正在看的账号删了页面照常；以后再打当成新名字

运行：python tests/test_accounts.py
"""

import re
import shutil
import sqlite3
import tempfile
import threading
from pathlib import Path

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import panel_app
import panel_common
import paths
import storage

FOLDER = Path(tempfile.mkdtemp(prefix="evo-accounts-", dir=storage.DB_PATH.parent.parent))  # 在测试的临时数据文件夹里


def new_db(name, games):
    """新建一个数据库，按顺序存几局。games：[(玩家名, 结束时间), ...]。"""
    path = FOLDER / f"{name}.db"
    path.unlink(missing_ok=True)  # 同一个程序里跑第二遍时，从空的开始
    conn = storage.connect(path)
    for player, ended in games:
        storage.insert_match(conn, {"player_name": player, "ended_at": ended, "placement": 5})
    return path, conn


def summary(conn):
    """[(显示的名字, 局数, 是否已确认), ...]"""
    return [(a["name"], a["games"], a["confirmed"]) for a in storage.accounts(conn)]


def table_checks():
    out = {}
    _, conn = new_db("table", [("ImperialHzd", "2026-10-16 21:00:00"), ("Imperial Hzd", "2026-10-16 22:00:00")])
    out["first"] = summary(conn)
    storage.insert_match(conn, {"player_name": "Yukinoshita", "ended_at": "2026-10-17 20:00:00"})
    out["pending"] = summary(conn)
    storage.answer_name(conn, "Yukinoshita", storage.accounts(conn)[0]["id"])
    out["merged"] = summary(conn)
    out["names"] = storage.accounts(conn)[0]["names"]
    storage.insert_match(conn, {"player_name": "Alt2nd", "ended_at": "2026-10-17 21:00:00"})
    storage.answer_name(conn, "Alt2nd")  # 还没调用过 accounts()：名字还没登记进对照表，回答也要有效
    out["separate"] = summary(conn)
    conn.close()

    _, conn = new_db("ambiguous", [("Pilot1", "2026-10-16 21:00:00"), ("Pilotl", "2026-10-16 22:00:00")])
    out["ambiguous"] = (summary(conn), storage.accounts(conn)[0]["names"])
    storage.answer_name(conn, "Pilotl")  # 用户明确拆成两个账号以后，不再自动替用户合并
    storage.insert_match(conn, {"player_name": "PilotI", "ended_at": "2026-10-16 23:00:00"})
    out["ambiguous_conflict"] = summary(conn)
    conn.close()

    path = FOLDER / "v2.db"  # 版本 2 的数据库：有 player_name 列，没有对照表
    path.unlink(missing_ok=True)
    old = sqlite3.connect(path)
    old.execute(f"CREATE TABLE matches ({', '.join(f'{k} {v}' for k, v in storage.COLUMNS.items())})")
    old.execute("PRAGMA user_version = 2")
    old.execute("INSERT INTO matches (player_name, ended_at) VALUES ('ImperialHzd', '2026-10-17 17:00:00')")
    old.commit()
    old.close()
    conn = storage.connect(path)
    out["upgraded"] = (conn.execute("PRAGMA user_version").fetchone()[0], summary(conn))
    conn.close()
    return out


def variant_checks():
    """同一个名字的几种写法（只差战队标签、1 / l / I）：自动归到一起；老版本留下的待确认重复顺手归好；
    弹窗回答时几种写法一起处理（PR #12 审查的"必须改"）。截短的名字照旧问。返回每一步看到的结果。"""
    out = {}
    # 战队标签换了（2026-11-19 玩家反馈的 [238] → [248] → [258]）、不带标签、标签加 1 / l 混淆：都是同一个账号
    _, conn = new_db("tags", [("[238] Evil Scholar", "2026-10-25 16:18:00"), ("[248] Evil Scholar", "2026-11-07 17:17:00"),
                              ("[258]Evil Scholar", "2026-11-15 21:39:00"), ("Evil Scholar", "2026-11-16 20:00:00"),
                              ("【DOGE】Evi1 Scholar", "2026-11-16 21:00:00")])
    out["tags"] = (summary(conn), len(storage.accounts(conn)[0]["names"]))
    conn.close()

    # 截短的名字（少读最后一个字）：分不出是读漏了还是另一个号，照旧问
    _, conn = new_db("truncated", [("要公面前刀大关", "2026-11-12 15:00:00"), ("要公面前刀大", "2026-11-12 15:08:00")])
    out["truncated"] = summary(conn)
    conn.close()

    def legacy(name, rows):
        """老版本留下的对照表：rows = [(名字, 账号, 是否已确认), ...]，每个名字一局。"""
        _, conn = new_db(name, [(n, f"2026-10-1{i} 20:00:00") for i, (n, _, _) in enumerate(rows)])
        conn.executemany("INSERT INTO player_names (name_key, account_id, confirmed) VALUES (?, ?, ?)",
                         [(storage.name_key(n), a, c) for n, a, c in rows])
        conn.commit()
        found = [(sorted(a["names"]), a["games"], a["confirmed"]) for a in storage.accounts(conn)]
        conn.close()
        return found

    # 一种写法已确认、另一种还在待确认：归到已确认的账号，不再问
    out["legacy_one"] = legacy("legacy_one", [("Pilotl", 1, 1), ("Pilot1", 2, 0)])
    # 两种写法都还在待确认（各一个账号）：并成一个待确认账号，只问一次
    out["legacy_pending"] = legacy("legacy_pending", [("Main", 1, 1), ("Alt1", 2, 0), ("Altl", 3, 0)])
    # 两种写法都已确认、在不同账号：是用户拆开的，不动
    out["legacy_split"] = legacy("legacy_split", [("[238] Evil Scholar", 1, 1), ("[248] Evil Scholar", 2, 1)])

    # 弹窗：新号的 Alt1、Altl 是一个待确认账号；回答"另一个账号"或"同一个人"，两种写法都跟着走，弹窗不再出现
    token = panel_app.app.config["TOKEN"]
    for case in ("new", "merge"):
        path, conn = new_db(f"variants_{case}", [("Main", "2026-10-16 20:00:00"), ("Main", "2026-10-16 21:00:00"),
                                                  ("Main", "2026-10-16 22:00:00"), ("Alt1", "2026-10-17 20:00:00"),
                                                  ("Altl", "2026-10-17 21:00:00")])
        main_id = storage.accounts(conn)[0]["id"]
        panel_app.app.config.update(DB=path)
        client = panel_app.app.test_client()
        page = client.get("/matches").get_data(as_text=True)
        asked = re.search(r'id="name-dialog".*?name="name" value="([^"]+)"', page, re.S)
        done = client.post("/accounts/answer", data={"token": token, "name": asked[1] if asked else "",
                                                     "account": "new" if case == "new" else str(main_id)},
                           follow_redirects=True).get_data(as_text=True)
        out[case] = ([(sorted(a["names"]), a["games"], a["confirmed"]) for a in storage.accounts(conn)],
                     'id="name-dialog"' not in client.get("/matches").get_data(as_text=True),
                     "共 5 局" in done if case == "merge" else "（2 局）" in done)
        conn.close()

    # 设置页里回答（点了"稍后再问"）：待确认账号只有一行"属于哪个账号"，并过去时两种写法一起走；待确认的账号不能改展示名
    path, conn = new_db("variants_settings", [("Main", "2026-10-16 20:00:00"), ("Alt1", "2026-10-17 20:00:00"),
                                              ("Altl", "2026-10-17 21:00:00")])
    main_id, alt_id = [a["id"] for a in storage.accounts(conn)]
    panel_app.app.config.update(DB=path)
    client = panel_app.app.test_client()
    settings = client.get("/account").get_data(as_text=True)
    pending_rows = settings.count('action="/accounts/move"') == 2 and settings.count('action="/accounts/display-name"') == 1
    renamed = client.post("/accounts/display-name", data={"token": token, "account": str(alt_id), "display_name": "小号"},
                          follow_redirects=True).get_data(as_text=True)
    client.post("/accounts/move", data={"token": token, "name": "Altl", "account": str(main_id)})
    out["settings"] = (pending_rows, "账号不存在" in renamed and panel_common.account_display_names() == {},
                       [(sorted(a["names"]), a["games"], a["confirmed"]) for a in storage.accounts(conn)])
    conn.close()
    return out


def panel_checks():
    """用测试客户端走一遍弹窗。返回每一步看到的结果。"""
    path, conn = new_db("panel", [("ImperialHzd", "2026-10-16 21:00:00"), ("ImperialHzd", "2026-10-16 22:00:00"),
                                  ("Yukino2nd", "2026-10-17 12:00:00")])
    storage.answer_name(conn, "Yukino2nd")  # 已确认的另一个账号（最近玩过）
    storage.insert_match(conn, {"player_name": "Imperial_Hzd", "ended_at": "2026-10-17 14:40:00"})  # 新名字，和 ImperialHzd 很像
    conn.close()
    panel_app.app.config.update(DB=path, TESTING=True)
    token = panel_app.app.config["TOKEN"]
    out = {}

    def ids(page):  # 只看弹窗里的选项（侧边栏的账户菜单里也有切换游戏账号的按钮）
        start = page.find('id="name-dialog"')
        return re.findall(r'name="account" value="(\w+)"', page[start:page.find("</dialog>", start)])

    client = panel_app.app.test_client()
    page = client.get("/").get_data(as_text=True)
    out["shown"] = 'id="name-dialog"' in page and "Imperial_Hzd" in page
    conn = storage.connect(path)
    by_name = {a["name"]: a["id"] for a in storage.accounts(conn)}
    out["order"] = ids(page) == [str(by_name["ImperialHzd"]), str(by_name["Yukino2nd"]), "new"]
    out["hint"] = page.count("名字很像") == 1

    out["no_token"] = client.post("/accounts/answer", data={"name": "Imperial_Hzd", "account": "new"}).status_code
    form = {"token": token, "name": "Imperial_Hzd", "next": "/matches"}
    bad = client.post("/accounts/answer", data={**form, "account": "999"}, follow_redirects=True).get_data(as_text=True)
    out["bad_kept"] = "请选一项" in bad and summary(conn)[-1] == ("Imperial_Hzd", 1, False)

    other = panel_app.app.test_client()  # 另一个窗口：先点"稍后再问"
    other.post("/accounts/later", data={"token": token, "next": "/"})
    out["later_same"] = 'id="name-dialog"' not in other.get("/matches").get_data(as_text=True)
    out["later_new"] = 'id="name-dialog"' in panel_app.app.test_client().get("/").get_data(as_text=True)

    done = client.post("/accounts/answer", data={**form, "account": str(by_name["ImperialHzd"])}, follow_redirects=True)
    text = done.get_data(as_text=True)
    out["merged"] = summary(conn)
    out["merged_page"] = done.request.path == "/matches" and "已合并" in text and 'id="name-dialog"' not in text

    storage.insert_match(conn, {"player_name": "Third", "ended_at": "2026-10-17 23:00:00"})
    client.post("/accounts/answer", data={**form, "name": "Third", "account": "new"})
    out["separate"] = summary(conn)
    out["quiet"] = 'id="name-dialog"' not in client.get("/").get_data(as_text=True)
    conn.close()
    return out


def switch_checks():
    """切换账号和设置页的"账号"一栏。返回每一步看到的结果。"""
    token = panel_app.app.config["TOKEN"]
    out = {}

    def total(page):
        found = re.search(r"共 (\d+) 局", page)
        return int(found[1]) if found else None

    # 只有一个账号，另有一局没认出玩家名：不分账号
    path, conn = new_db("single", [("ImperialHzd", "2026-10-16 21:00:00"), (None, "2026-10-16 22:00:00")])
    conn.close()
    panel_app.app.config.update(DB=path)
    client = panel_app.app.test_client()
    page = client.get("/matches").get_data(as_text=True)
    out["single"] = ('id="acct-menu-games"' not in page, total(page))  # 账户菜单里没有切换游戏账号

    # 主号 3 局（侵蚀，1 局待确认），小号 2 局（恶灵，最近玩的），1 局没认出玩家名
    path, conn = new_db("two", [])
    for player, ended, legend, review in [("Main", "2026-10-16 20:00:00", "侵蚀", 1), ("Main", "2026-10-16 21:00:00", "侵蚀", 0),
                                          ("Main", "2026-10-16 22:00:00", "侵蚀", 0), (None, "2026-10-16 23:00:00", None, 0),
                                          ("Alt", "2026-10-17 20:00:00", "恶灵", 0), ("Alt", "2026-10-17 21:00:00", "恶灵", 0)]:
        storage.insert_match(conn, {"player_name": player, "ended_at": ended, "legend": legend, "needs_review": review,
                                    "placement": 3, "rank_tier": "钻石", "rank_division": "II", "rank_progress": 500})
    storage.accounts(conn)
    storage.answer_name(conn, "Alt")  # 两个都是已确认的账号
    ids = {a["name"]: a["id"] for a in storage.accounts(conn)}
    panel_app.app.config.update(DB=path)
    client = panel_app.app.test_client()

    renamed = client.post("/accounts/display-name", data={"token": token, "account": str(ids["Main"]),
                                                           "display_name": "我的主号"}, follow_redirects=True)
    renamed_page = renamed.get_data(as_text=True)
    main_match = storage.query_matches(conn, names=["Main"])[0][0]["match_id"]
    # 分享卡按当前游戏账号视图复核 用独立 client 切到主号再取
    share_client = panel_app.app.test_client()
    share_client.post("/account", data={"token": token, "account": str(ids["Main"]), "next": "/matches"})
    out["display_name"] = ("账号展示名已改为 我的主号" in renamed_page and
                           'value="我的主号"' in renamed_page and "游戏里的名字：Main" in renamed_page and
                           "我的主号" in share_client.get(f"/share/match/{main_match}.svg").get_data(as_text=True) and
                           summary(conn) == [("Main", 3, True), ("Alt", 2, True)])

    def legends(page):
        return re.findall(r'<option value="([^"]+)"\s*>', page.split('name="legend"')[1].split("</select>")[0]) \
            if 'name="legend"' in page else []

    page = client.get("/matches").get_data(as_text=True)
    out["default"] = ('id="acct-menu-games"' in page, total(page), legends(page), "需要你确认" in page)
    moved = client.post("/account", data={"token": token, "account": str(ids["Main"]),
                                          "next": "/matches?page=2&open=5&legend=恶灵&mode=ranked"})
    out["redirect"] = moved.headers["Location"]
    page = client.get("/matches").get_data(as_text=True)
    out["main"] = (total(page), legends(page), "有 1 局识别结果不确定" in page)
    first = storage.query_matches(conn, names=["Main"])[0][0]["match_id"]
    out["detail"] = "玩家名 Main" in client.get(f"/matches?open={first}&detail=1").get_data(as_text=True)
    overview = client.get("/").get_data(as_text=True)
    out["main_overview"] = 'class="rank-name"' in overview and "段位按账号分开" not in overview
    client.post("/account", data={"token": token, "account": "all", "next": "/"})
    overview = client.get("/").get_data(as_text=True)
    out["all"] = (total(client.get("/matches").get_data(as_text=True)),
                  "段位按账号分开" in overview and "RP 走势按账号分开" in overview)
    out["fresh_window"] = total(panel_app.app.test_client().get("/matches").get_data(as_text=True))  # 新窗口：又是最近玩的小号

    # 账户页"游戏账号"（2026-12-01 以前是设置页的"账号"一栏）：把小号的名字并到主号，再拆回来；并到不存在的账号
    settings = client.get("/account").get_data(as_text=True)
    out["settings_card"] = ('id="h-games"' in settings and settings.count('class="account-block"') == 2 and
                            settings.count('action="/accounts/move"') == 2)
    client.post("/accounts/move", data={"token": token, "name": "Alt", "account": str(ids["Main"])})
    out["moved"] = summary(conn)
    settings = client.get("/account").get_data(as_text=True)  # 并过的名字不再各占一块：一个账号一块，下面列出用过的名字
    out["grouped"] = (settings.count('class="account-block"') == 1 and "游戏里的名字：Alt、Main" in settings and
                      settings.count('action="/accounts/move"') == 2)
    client.post("/accounts/move", data={"token": token, "name": "Alt", "account": "new"})
    out["split"] = summary(conn)
    bad = client.post("/accounts/move", data={"token": token, "name": "Alt", "account": "999"}, follow_redirects=True)
    out["bad"] = "要并到的账号不存在" in bad.get_data(as_text=True) and summary(conn) == out["split"]
    reset = client.post("/accounts/display-name", data={"token": token, "account": str(ids["Main"]),
                                                         "display_name": ""}, follow_redirects=True)
    out["display_reset"] = ("已恢复使用识别名 Main" in reset.get_data(as_text=True) and
                            'value="Main"' in reset.get_data(as_text=True))
    # 设置页改了就存（2026-11-28，去掉"保存"按钮）：展示名填完按回车 / 点别处就存，页面重新打开（reload），结果写在账号标题下面；
    # "属于哪个账号"是搬战绩，留着按钮，改叫"确定"（用户选的）
    fetch = {"X-Evo-Fetch": "1"}
    quick = client.post("/accounts/display-name", data={"token": token, "account": str(ids["Main"]), "display_name": "主号"},
                        headers=fetch)
    too_long = client.post("/accounts/display-name", data={"token": token, "account": str(ids["Main"]),
                                                            "display_name": "x" * 40}, headers=fetch)
    page = client.get("/account").get_data(as_text=True)
    shown = re.sub(r"<noscript>.*?</noscript>", "", page, flags=re.S)
    out["display_autosave"] = (
        quick.status_code == 200
        and quick.get_json() == {"ok": True, "text": "账号展示名已改为 主号；识别和战绩匹配仍使用游戏里的名字", "reload": True}
        and too_long.status_code == 400 and too_long.get_json()["reload"] is False and "最多 32 个字符" in too_long.get_json()["text"]
        and panel_common.account_display_names().get(str(ids["Main"])) == "主号"
        and f'data-autosave-done="account-saved-{ids["Main"]}"' in page and f'id="account-saved-{ids["Main"]}"' in page
        and ">确定</button>" in shown and ">保存</button>" not in shown)
    client.post("/accounts/display-name", data={"token": token, "account": str(ids["Main"]), "display_name": ""})
    conn.close()
    return out


def delete_checks():
    """设置页"删除一个账号"：小号的局（连同队友、读数、武器、截图）、大厅读数、历史赛季都删掉，名字从对照表去掉；
    主号和没认出玩家名的局不动；删前有备份。返回每一步看到的结果。"""
    token = panel_app.app.config["TOKEN"]
    out = {}
    # 主号 2 局，小号 2 局（第二局名字读出了空格，算同一个名字），1 局没认出玩家名
    path, conn = new_db("delete", [("Main", "2026-10-16 20:00:00"), ("Main", "2026-10-16 21:00:00"),
                                   (None, "2026-10-16 22:00:00"), ("Alt", "2026-10-17 20:00:00"),
                                   ("A lt", "2026-10-17 21:00:00")])
    storage.accounts(conn)
    storage.answer_name(conn, "Alt")
    ids = {a["name"]: a["id"] for a in storage.accounts(conn)}
    games = [r["match_id"] for r in conn.execute("SELECT match_id FROM matches ORDER BY match_id")]
    main_game, alt_game = games[0], games[3]
    # 截图文件夹照记录程序的样子按时间起名，测完删掉：全部测试在同一个临时数据文件夹里接着跑，
    # 留下来会被后面的"截图留不留"当成最新的（正在记录的）文件夹
    folder = paths.CAPTURES_DIR / "live" / "20261017_195900"
    folder.mkdir(parents=True, exist_ok=True)
    shots = {}
    for game in (main_game, alt_game):  # 每边一局：队友、读数、武器、总结页截图都有
        shots[game] = folder / f"{game:02d}_summary.png"
        shots[game].write_bytes(b"png")
        storage.update_match(conn, game, {"evidence_path": str(paths.data_relative(shots[game]))})
        storage.save_teammates(conn, game, [{"slot": "left", "name": "Mate"}])
        storage.save_readings(conn, game, "总结页", {"placement": 5}, "2026-10-17 20:00:00")
        storage.save_weapon_holds(conn, game, [("r301", 0, 60)])
    for name in ("Main", "Alt", "A lt"):
        storage.save_lobby(conn, {"read_at": "2026-10-17 22:00:00", "player_name": name, "rank_tier": "钻石",
                                  "rank_division": "II", "rank_progress": 500, "score": 11500})
    for name in ("Main", "Alt"):
        storage.save_season_pending(conn, {"player_name": name, "season": 31, "kind": "all", "games": 10,
                                          "read_at": "2026-10-17 22:00:00"})
    panel_app.app.config.update(DB=path)
    client = panel_app.app.test_client()
    client.post("/account", data={"token": token, "account": str(ids["A lt"]), "next": "/"})  # 正在看小号

    settings = client.get("/account").get_data(as_text=True)
    out["form"] = 'id="delete-account-form"' in settings and settings.count('data-games="2"') == 2
    out["no_token"] = client.post("/accounts/delete", data={"account": str(ids["A lt"])}).status_code
    bad = client.post("/accounts/delete", data={"token": token, "account": "999"}, follow_redirects=True)
    out["bad"] = "请选一个账号" in bad.get_data(as_text=True) and summary(conn) == [("Main", 2, True), ("A lt", 2, True)]
    done = client.post("/accounts/delete", data={"token": token, "account": str(ids["A lt"])}, follow_redirects=True)
    text = done.get_data(as_text=True)
    out["flash"] = "已删除账号 A lt 的 2 局战绩、2 次大厅段位、1 条历史赛季数据和这些局的截图" in text
    out["page"] = 'id="delete-account-form"' not in text  # 只剩一个账号：没有这一行了
    out["left"] = summary(conn)

    def count(table, game=None):
        return conn.execute(f"SELECT COUNT(*) FROM {table}" + (" WHERE match_id = ?" if game else ""),
                            (game,) if game else ()).fetchone()[0]
    out["matches"] = count("matches")  # 主号 2 局 + 没认出玩家名的 1 局
    out["alt_gone"] = [count(t, alt_game) for t in ("teammates", "readings", "weapon_holds")]
    out["main_kept"] = [count(t, main_game) for t in ("teammates", "readings", "weapon_holds")]
    out["lobby"] = [r["player_name"] for r in storage.lobby_readings(conn)]
    out["seasons"] = [r["player_name"] for r in storage.season_rows(conn)]
    out["names"] = [r[0] for r in conn.execute("SELECT name_key FROM player_names")]
    out["shots"] = (shots[alt_game].exists(), shots[main_game].exists())
    out["backup"] = len(list(FOLDER.glob("delete.db.bak-account-*"))) == 1
    out["view"] = client.get("/").status_code  # 正在看的账号删了：换回剩下的那个，不出错
    storage.insert_match(conn, {"player_name": "Alt", "ended_at": "2026-10-18 20:00:00"})  # 以后在小号上再打
    out["again"] = summary(conn)
    conn.close()
    shutil.rmtree(folder, ignore_errors=True)
    return out


def mixup_checks():
    """多账号串数据的两个路径（2026-12-07）。

    ① `PostMatch._last_match`：session 里还没认出名字时，以前不分账号，会把"只有经验值页"的局并进
       别的账号最近一局（大号打完退出 → 换小号登、小号首局只有经验值页 → 小号 RP 写进大号那局）。
    ② `on_player_name` 的换号分支：以前只写日志，之前记在错名字下的局不动，挂在幽灵账号上。
    """
    import datetime

    import post_match

    out = {}
    mixup_db = FOLDER / "mixup.db"
    mixup_db.unlink(missing_ok=True)
    conn = storage.connect(mixup_db)

    def add(name, when, *, account_id=None, kills=1, assists=0):
        return storage.insert_match(conn, {"ended_at": when, "mode": "ranked", "placement": 5, "kills": kills,
                                           "assists": assists, "damage": 500, "player_name": name,
                                           "account_id": account_id, "needs_review": 0})

    big = add("大号", "2026-12-07 10:00:00")
    small = add(None, "2026-12-07 10:30:00")   # 名字还没认出来的局

    class FakePost(post_match.PostMatch):
        """只借 _last_match / on_player_name 的逻辑，不跑完整 PostMatch。"""

        name_slip = 0.8  # 和 PostMatch 的默认值一致（"很像"的门槛）

        def __init__(self):
            self.conn = conn
            self.player_name = None
            self.account_id = None
            self.saved, self.unnamed = [], []
            self.log = lambda *a, **k: None

    job = FakePost()
    when = datetime.datetime(2026, 12, 7, 10, 31, 0)
    got = job._last_match(when)
    out[f"还不知道玩家名时：只认名字也空着的那一局（拿到 {got and got['match_id']}，应为 {small}）"] = (
        got is not None and got["match_id"] == small)

    job.player_name = "小号"
    got = job._last_match(when)
    out[f"认出是小号以后：并进名字空着的那局、不碰大号（拿到 {got and got['match_id']}，应为 {small}）"] = (
        got is not None and got["match_id"] == small)
    # 把"名字空着"那局也填上大号，这时就没有能并的了
    storage.update_match(conn, small, {"player_name": "大号"})
    out["都是别的账号的局：一局都不并（返回 None）"] = job._last_match(when) is None

    # 未锁平台账号时换号保留旧局防错位污染 已锁同一平台账号且非大厅来源才回改误读旧名
    acct_main = storage.accounts(conn)[0]["id"]
    unswitched = add("大号", "2026-12-07 10:50:00", account_id=acct_main)
    job_unlocked = FakePost()
    job_unlocked.player_name = "大号"
    job_unlocked.saved = [unswitched]
    job_unlocked.on_player_name("小号", datetime.datetime(2026, 12, 7, 10, 55, 0), "总结页")
    out["未锁平台账号换号：旧局保留原名不跨号覆写"] = (
        storage.get_match(conn, unswitched)["player_name"] == "大号"
        and storage.get_match(conn, unswitched)["account_id"] == acct_main)

    wrong = add("读错的名字", "2026-12-07 11:00:00", account_id=acct_main)
    other_acct = add("读错的名字", "2026-12-07 11:00:10", account_id=acct_main + 99)
    job2 = FakePost()
    job2.account_id = acct_main
    job2.player_name = "读错的名字"
    job2.saved = [wrong, other_acct]
    job2.on_player_name("大厅误读", datetime.datetime(2026, 12, 7, 11, 0, 30), "大厅")
    lobby_kept = storage.get_match(conn, wrong)["player_name"] == "读错的名字"
    job2.player_name = "读错的名字"
    job2.on_player_name("真名字", datetime.datetime(2026, 12, 7, 11, 1, 0), "总结页")
    out[f"已锁平台账号纠错：总结页改同账号旧名 大厅与他号不动（{storage.get_match(conn, wrong)['player_name']}）"] = (
        lobby_kept
        and storage.get_match(conn, wrong)["player_name"] == "真名字"
        and storage.get_match(conn, other_acct)["player_name"] == "读错的名字"
        and storage.get_match(conn, big)["player_name"] == "大号")

    # 单账号已建档库下未知名字不得被 sole 兜底绕过严格核对
    sole_conn = storage.connect(":memory:")
    sole_m1 = storage.insert_match(sole_conn, {"ended_at": "2026-12-10 10:00:00", "mode": "ranked",
                                               "placement": 5, "kills": 3, "assists": 2, "damage": 900,
                                               "player_name": "大号", "needs_review": 0})
    storage.accounts(sole_conn)
    pm_sole = post_match.PostMatch(sole_conn, log=lambda *_: None)
    t_sole = datetime.datetime(2026, 12, 10, 10, 5, 0)
    smurf_xp = {"rp_delta": 15, "placement": 5, "kills": 0, "assists": 0,
                "rank_tier": "青铜", "rank_division": "IV", "rank_progress": 100}
    sole_strict_none = pm_sole._last_match(t_sole) is None
    sole_smurf_rejected = not pm_sole._xp_of_last_match(smurf_xp, [], t_sole)
    sole_m1_untouched = storage.get_match(sole_conn, sole_m1)["rp_delta"] is None
    out["单账号已建档库未知名字：严格匹配不走 sole 小号低击杀 XP 不写入大号"] = (
        sole_strict_none and sole_smurf_rejected and sole_m1_untouched)
    sole_conn.close()

    # 多账号未知名字重开经验值页 覆盖已有 old 计分击杀少于总结页 首次补写缺项拦截 与旧无名局不遮蔽最新局
    xp_conn = storage.connect(":memory:")
    storage.insert_match(xp_conn, {"ended_at": "2026-12-10 09:30:00", "mode": "ranked",
                                   "placement": 3, "kills": None, "assists": None, "damage": None,
                                   "player_name": None, "needs_review": 0})
    storage.insert_match(xp_conn, {"ended_at": "2026-12-10 10:00:00", "mode": "ranked",
                                   "placement": 5, "kills": 2, "assists": 1, "damage": 500,
                                   "player_name": "Alpha", "needs_review": 0})
    a2 = storage.insert_match(xp_conn, {"ended_at": "2026-12-10 11:00:00", "mode": "ranked",
                                        "placement": 3, "kills": 5, "assists": 2, "damage": 800,
                                        "player_name": "Beta", "needs_review": 0})
    accts = {a["name"]: a["id"] for a in storage.accounts(xp_conn)}
    storage.save_readings(xp_conn, a2, post_match.SOURCE_XP,
                          {"rp_delta": 120, "placement": 3, "kills": 4, "assists": 2,
                           "rank_tier": "白银", "rank_division": "II", "rank_progress": 300},
                          "2026-12-10 11:00:30")
    t_reopen = datetime.datetime(2026, 12, 10, 11, 5, 0)
    pm_unknown = post_match.PostMatch(xp_conn, log=lambda *_: None)
    no_place = {"rp_delta": 120, "placement": None, "kills": 4, "assists": 2,
                "rank_tier": "白银", "rank_division": "II", "rank_progress": 300}
    miss_kills = {"rp_delta": 120, "placement": 3, "kills": None, "assists": 2,
                  "rank_tier": "白银", "rank_division": "II", "rank_progress": 300}
    diff_kills = {"rp_delta": 120, "placement": 3, "kills": 0, "assists": 2,
                  "rank_tier": "白银", "rank_division": "II", "rank_progress": 300}
    same_xp = {"rp_delta": 120, "placement": 3, "kills": 4, "assists": 2,
               "rank_tier": "白银", "rank_division": "II", "rank_progress": 300}
    miss_rejected = not pm_unknown._xp_of_last_match(no_place, [], t_reopen)
    miss_k_rejected = not pm_unknown._xp_of_last_match(miss_kills, [], t_reopen)
    diff_rejected = not pm_unknown._xp_of_last_match(diff_kills, [], t_reopen)
    exact_reused = pm_unknown._xp_of_last_match(same_xp, [], t_reopen)
    pm_locked = post_match.PostMatch(xp_conn, log=lambda *_: None)
    pm_locked.set_account_id(accts["Alpha"])
    locked_isolated = not pm_locked._xp_of_last_match(same_xp, [], t_reopen)
    out[f"多账号未知名字放宽核对：旧 XP 计分击杀少于总结页能复用 缺项冲突拒绝 锁号不跨号（{(miss_rejected, miss_k_rejected, diff_rejected, exact_reused, locked_isolated)}）"] = (
        miss_rejected and miss_k_rejected and diff_rejected and exact_reused and locked_isolated)
    xp_conn.close()

    # 多账号首次补写 XP 时 淘汰局缺击杀或 XP 漏读击杀均不得跨号写库
    attach_conn = storage.connect(":memory:")
    storage.insert_match(attach_conn, {"ended_at": "2026-12-10 10:00:00", "mode": "ranked",
                                       "placement": 5, "kills": 2, "assists": 1, "damage": 500,
                                       "player_name": "Alpha", "needs_review": 0})
    elim_only = storage.insert_match(attach_conn, {"ended_at": "2026-12-10 11:00:00", "mode": "ranked",
                                                   "placement": 5, "kills": None, "assists": None, "damage": None,
                                                   "player_name": "Beta", "needs_review": 0})
    storage.accounts(attach_conn)
    pm_att = post_match.PostMatch(attach_conn, log=lambda *_: None)
    t_att = datetime.datetime(2026, 12, 10, 11, 5, 0)
    full_xp = {"rp_delta": 120, "placement": 5, "kills": 3, "assists": 2,
               "rank_tier": "黄金", "rank_division": "III", "rank_progress": 200}
    elim_rejected = not pm_att._xp_of_last_match(full_xp, [], t_att)
    storage.update_match(attach_conn, elim_only, {"kills": 3, "assists": 2})
    partial_xp = {"rp_delta": 120, "placement": 5, "kills": None, "assists": None,
                  "rank_tier": "黄金", "rank_division": "III", "rank_progress": 200}
    partial_rejected = not pm_att._xp_of_last_match(partial_xp, [], t_att)
    exact_attached = pm_att._xp_of_last_match(full_xp, [], t_att)
    out["多账号未知名字首次补写 XP：任一方缺击杀助攻必拒绝 三项全等才补写"] = (
        elim_rejected and partial_rejected and exact_attached
        and storage.get_match(attach_conn, elim_only)["rp_delta"] == 120)
    attach_conn.close()

    # 直接回归 test_player_name.rule_checks 避免缺本地截图时漏跑换号契约
    import test_player_name
    out["玩家名换号规则回归：换号后前 3 局保持原名"] = (
        test_player_name.rule_checks() == [test_player_name.ME] * 3 + ["Yukinoshita"])
    conn.close()
    return out


def concurrent_sync_checks():
    """storage.connect 启用 10s busy_timeout，多线程并发 sync_names 不触发 UNIQUE 冲突或锁超时。"""
    path = FOLDER / "concurrent_sync.db"
    path.unlink(missing_ok=True)
    conn = storage.connect(path)
    busy_ms = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    for i in range(6):
        storage.insert_match(conn, {"player_name": f"SyncUser{i}", "ended_at": f"2026-10-10 10:0{i}:00"})
    conn.close()

    barrier = threading.Barrier(8)
    errors = []

    def worker():
        c = storage.connect(path)
        try:
            barrier.wait()
            storage.sync_names(c)
            storage.sync_names(c)  # 第二次走无锁只读快路径
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            c.close()

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    check = storage.connect(path)
    names = sorted(r[0] for r in check.execute("SELECT name_key FROM player_names"))
    check.close()
    return {
        "busy_timeout": busy_ms,
        "errors": errors,
        "names": names,
    }


def main():
    print("多账号：账号对照表、新玩家名的弹窗、切换账号")
    t = table_checks()
    v = variant_checks()
    p = panel_checks()
    s = switch_checks()
    d = delete_checks()
    c = concurrent_sync_checks()
    return report({
        f"第一个名字自动成为账号，只差空格的算同一个名字（{t['first']}）": t["first"] == [("Imperial Hzd", 2, True)],
        f"1 / l / I 只差 OCR 易混字符时自动归到同一账号，原始识别名都保留（{t['ambiguous']}）":
            t["ambiguous"] == ([("Pilotl", 2, True)], ["Pilotl", "Pilot1"]),
        f"用户已确认成两个账号时，不强行重新合并（{t['ambiguous_conflict']}）":
            t["ambiguous_conflict"] == [("Pilot1", 1, True), ("Pilotl", 1, True), ("PilotI", 1, False)],
        f"新名字先单独算一个账号，等回答（{t['pending']}）":
            t["pending"] == [("Imperial Hzd", 2, True), ("Yukinoshita", 1, False)],
        f"合并后局数相加，显示最近一局的名字（{t['merged']}，用过的名字 {t['names']}）":
            t["merged"] == [("Yukinoshita", 3, True)] and t["names"] == ["Yukinoshita", "Imperial Hzd"],
        f"名字还没登记时回答\"另一个账号\"也有效（{t['separate']}）":
            t["separate"] == [("Yukinoshita", 3, True), ("Alt2nd", 1, True)],
        f"版本 2 的数据库升级后有对照表（{t['upgraded']}）":
            t["upgraded"] == (storage.SCHEMA_VERSION, [("ImperialHzd", 1, True)]),
        f"只差战队标签（换了、去掉、全角括号加 1 / l）的名字自动归到同一账号，每种写法都留着（{v['tags']}）":
            v["tags"] == ([("【DOGE】Evi1 Scholar", 5, True)], 5),
        f"截短的名字照旧等回答（{v['truncated']}）":
            v["truncated"] == [("要公面前刀大关", 1, True), ("要公面前刀大", 1, False)],
        f"老数据：一种写法已确认、另一种待确认，归到已确认的账号（{v['legacy_one']}）":
            v["legacy_one"] == [(["Pilot1", "Pilotl"], 2, True)],
        f"老数据：两种写法各是一个待确认账号，并成一个，只问一次（{v['legacy_pending']}）":
            v["legacy_pending"] == [(["Main"], 1, True), (["Alt1", "Altl"], 2, False)],
        f"老数据：两种写法都已确认、在不同账号（用户拆开的），不动（{v['legacy_split']}）":
            v["legacy_split"] == [(["[238] Evil Scholar"], 1, True), (["[248] Evil Scholar"], 1, True)],
        f"弹窗问 Alt1 / Altl 选\"另一个账号\"：两种写法一起成为一个账号，不再弹（{v['new']}）":
            v["new"] == ([(["Main"], 3, True), (["Alt1", "Altl"], 2, True)], True, True),
        f"弹窗问 Alt1 / Altl 选\"同一个人\"：两种写法都并过去，提示共 5 局，不再弹（{v['merge']}）":
            v["merge"] == ([(["Alt1", "Altl", "Main"], 5, True)], True, True),
        f"设置页回答待确认账号：只有一行，两种写法一起并过去；待确认的账号不能改展示名（{v['settings']}）":
            v["settings"] == (True, True, [(["Alt1", "Altl", "Main"], 3, True)]),
        "面板：有新名字时弹窗": p["shown"],
        "弹窗：名字很像的账号排在最前，最后是\"另一个账号\"；只有很像的那个有提示": p["order"] and p["hint"],
        f"没有口令不能提交（状态码 {p['no_token']}）": p["no_token"] == 403,
        "选了不存在的账号：不保存，提示\"请选一项\"": p["bad_kept"],
        "\"稍后再问\"后同一个窗口里换页面也不再弹；新开的窗口照样问": p["later_same"] and p["later_new"],
        f"选\"同一个人\"后合并（{p['merged']}），回到原来的页面，有提示，不再弹": p["merged"] == [
            ("Imperial_Hzd", 3, True), ("Yukino2nd", 1, True)] and p["merged_page"],
        f"选\"另一个账号\"后单独一个账号，没有新名字时不弹（{p['separate']}）":
            p["separate"][-1] == ("Third", 1, True) and p["quiet"],
        f"只有 1 个账号：不显示切换，没认出玩家名的局也照常显示（没有切换、局数：{s['single']}）": s["single"] == (True, 2),
        f"2 个账号：显示切换，默认看最近玩的小号，局数、传奇筛选、待确认都只算它（{s['default']}）":
            s["default"] == (True, 2, ["恶灵"], False),
        f"切到主号：换页面后还记得（局数、传奇、待确认提示：{s['main']}），每局详情有玩家名":
            s["main"] == (3, ["侵蚀"], True) and s["detail"] and s["main_overview"],
        f"切换后回到原来的页面，去掉页码、展开的局和传奇筛选（{s['redirect']}）": s["redirect"] == "/matches?mode=ranked",
        f"全部账号：所有局（含没认出玩家名的），段位和走势图提示选一个账号（{s['all']}）": s["all"] == (6, True),
        f"新开的窗口又默认看最近玩的账号（局数 {s['fresh_window']}）": s["fresh_window"] == 2,
        "设置页有\"账号\"一栏，每个账号一块，每个名字一行可以改属于哪个账号": s["settings_card"],
        "账号展示名可自定义；识别名和账号匹配不变；清空后恢复识别名": s["display_name"] and s["display_reset"],
        "设置页改展示名：改了就存（不用点保存，页面重新打开、结果写在账号标题下面），太长不存；\"属于哪个账号\"留着按钮、叫\"确定\"":
            s["display_autosave"],
        f"设置页：把小号并到主号（{s['moved']}），再拆回来（{s['split']}）":
            s["moved"] == [("Alt", 5, True)] and s["split"] == [("Main", 3, True), ("Alt", 2, True)],
        "设置页：并在一起的两个名字只占一块，写着用过的名字": s["grouped"],
        "设置页：并到不存在的账号，不保存": s["bad"],
        "设置页有\"删除一个账号\"，每个账号一项、写着局数": d["form"],
        f"删除账号：没有口令不能删（状态码 {d['no_token']}）；选了不存在的账号不删，有提示":
            d["no_token"] == 403 and d["bad"],
        "删除小号：有提示（几局、几次大厅段位、几条历史赛季、截图），只剩一个账号后这一行不显示":
            d["flash"] and d["page"],
        f"删除小号：只剩主号（{d['left']}），主号的局和没认出玩家名的局都在（{d['matches']} 局）":
            d["left"] == [("Main", 2, True)] and d["matches"] == 3,
        f"删除小号：它的队友、读数、武器删了（{d['alt_gone']}），主号的还在（{d['main_kept']}）":
            d["alt_gone"] == [0, 0, 0] and d["main_kept"] == [1, 1, 1],
        f"删除小号：大厅读数、历史赛季只剩主号的（{d['lobby']}、{d['seasons']}），名字从对照表去掉（{d['names']}）":
            d["lobby"] == ["Main"] and d["seasons"] == ["Main"] and d["names"] == ["Main"],
        f"删除小号：它的截图删了，主号的还在（小号、主号：{d['shots']}）；删前备份了数据库": d["shots"] == (False, True) and d["backup"],
        f"正在看的账号删了：页面照常打开（状态码 {d['view']}）": d["view"] == 200,
        f"以后在小号上再打：当成新名字，等回答（{d['again']}）": d["again"] == [("Main", 2, True), ("Alt", 1, False)],
        **mixup_checks(),
        f"storage.connect 设置 10s busy_timeout 且 8 线程并发 sync_names 零报错（timeout={c['busy_timeout']}ms，err={c['errors']}）":
            c["busy_timeout"] == 10000 and not c["errors"] and c["names"] == [f"SyncUser{i}" for i in range(6)],
    })


if __name__ == "__main__":
    raise SystemExit(0 if main() is not False else 1)
