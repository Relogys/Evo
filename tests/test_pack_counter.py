"""开箱状态机、采集桥接和日志"""

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from unittest.mock import Mock, patch

import fake_game  # 先设临时数据目录
from fake_game import BLACK, FakeCamera, report, run_collect

import ocr
import pack_storage
import pack_watcher
import paths
import storage
from pack_counter import PackCounter
from pack_ocr import UNKNOWN, Screen, load_packs_config
from pack_storage import save_receipt_webp
from pack_vision import PackScreenDetector
from pack_watcher import PackWatcher


def counter_checks(out):
    def replay(*screens):
        counter = PackCounter(load_packs_config())
        return [batch for i, screen in enumerate(screens)
                if (batch := counter.observe(screen, i / 10)) is not None]

    single, batch, animation, outside = (Screen(page) for page in ("single", "batch", "other", "outside"))
    start = Screen("chooser", 5, "史诗")
    hold = Screen("chooser", 5, "史诗", holding=True)
    result = replay(Screen("chooser", 1, "稀有"), animation, single, single, single)
    out["单包只记一次，沿用选择时的箱型"] = [(b.quantity, b.pack_type) for b in result] == [(1, "稀有")]
    result = replay(start, hold, animation, batch, batch, batch)
    out["多包长按、动画和两次奖励图对上才确认数量"] = (
        [(b.quantity, b.pack_type, b.status) for b in result] == [(5, "史诗", "confirmed")])
    event = "哥斯拉"
    result = replay(Screen("chooser", 2, event), Screen("chooser", None, UNKNOWN, holding=True),
                    animation, batch, batch)
    out["活动箱长按时数量暂时被遮挡，沿用近期选择和活动名"] = (
        [(b.quantity, b.pack_type) for b in result] == [(2, event)])
    save = Mock(side_effect=(1, 2))
    counter = PackCounter(load_packs_config(), save)
    first = Screen("chooser", 2, "稀有")
    for i, screen in enumerate((first, Screen("chooser", 2, "稀有", holding=True), animation, batch, batch)):
        counter.observe(screen, i / 10)
    counter.observe(batch, 1.0)
    saved_first = counter.saved_batch_id
    counter.observe(Screen("chooser", None, UNKNOWN), 1.1)
    reset = counter.latched is None and counter.saved_batch_id is None
    for i, screen in enumerate((Screen("chooser", holding=True), animation, batch, batch, batch)):
        counter.observe(screen, 1.2 + i / 10)
    counter.finish()
    out["连开第二次时选择页未读到数量，仍保存一次待核对记录"] = (
        saved_first == 1 and reset
        and [(b.quantity, b.pack_type, b.status) for (b, *_), _ in save.call_args_list]
        == [(2, "稀有", "confirmed"), (None, UNKNOWN, "pending")])
    hidden_hold = Screen("chooser", holding=True)
    quiet = Screen("chooser")
    counter = PackCounter(load_packs_config())
    counter.observe(start, 0, "数量图")
    counter.observe(quiet, .30)
    counter.observe(quiet, .60)
    counter.observe(hidden_hold, .80)
    selected_at_hold = counter.locked
    counter.observe(quiet, 1.05)
    counter.observe(hidden_hold, 1.40)
    counter.observe(hidden_hold, 2.10)
    counter.observe(animation, 2.20)
    counter.observe(batch, 3.00)
    result = counter.observe(batch, 3.16)
    out["愿望清单无升级数量时，两次短暂漏读后仍锁住近期数量与凭证"] = (
        selected_at_hold is not None and selected_at_hold.frame == "数量图"
        and result is not None and (result.quantity, result.pack_type) == (5, "史诗")
        and counter.quantity_frame == "数量图")
    for label, interrupt, hold_at in (
        ("选择改变", Screen("chooser", selection_changed=True), .80),
        ("返回大厅或商店", outside, .80), ("离开选择页", animation, .80), ("数量过期", quiet, .90),
    ):
        counter = PackCounter(load_packs_config())
        counter.observe(start, 0)
        counter.observe(interrupt, .40)
        counter.observe(hidden_hold, hold_at)
        out[f"愿望清单在{label}后不沿用数字"] = counter.locked is None
    out["Esc 返回大厅丢弃选择，只有动画时没有流水"] = not replay(start, hold, outside, animation)
    result = replay(start, hold, outside, animation, batch, batch)
    out["返回大厅后再看到奖励，不挪用已取消的数量"] = (
        [(b.quantity, b.pack_type, b.status) for b in result] == [(None, UNKNOWN, "pending")])
    result = replay(start, hold, batch, batch)
    out["跳过动画或只有奖励画面时留下待核对记录"] = (
        len(result) == 1 and result[0].status == "pending" and result[0].reason
        and replay(single, single)[0].status == "pending")
    shiny = Screen("single", heirloom=True)
    result = replay(Screen("chooser", 1, "稀有"), animation, shiny, single,
                    Screen("chooser", 1, "稀有"), animation, single, single)
    out["首帧识别到碎片就锁存标记，下一批独立判断"] = [b.heirloom for b in result] == [True, False]
    save = Mock()
    counter = PackCounter(load_packs_config(), save)
    for i, screen in enumerate((Screen("chooser", 1, "稀有"), animation, shiny, single)):
        counter.observe(screen, i / 10, f"frame-{i}")
    counter.observe(single, 1, "settled")
    out["奖励稳定后优先保留首帧的碎片凭证"] = (
        save.call_count == 1 and save.call_args.args[0].heirloom and save.call_args.args[1] == "frame-2"
        and not counter.reward_heirloom and counter.heirloom_frame is None)


    # 换箱型时不能沿用上一箱型的数量。
    counter = PackCounter(load_packs_config())
    seq = [
        (0.0, Screen("chooser", 5, "稀有")),
        (0.1, Screen("chooser", None, "史诗")),
        (0.2, Screen("chooser", None, "史诗", holding=True)),
        (0.3, Screen("other")),
        (0.4, Screen("batch")),
        (0.5, Screen("batch")),
    ]
    found = [b for t, s in seq if (b := counter.observe(s, t)) is not None]
    out["换箱型时按钮数字漏读会清掉旧数量，落为待核对史诗而非沿用 5 稀有"] = (
        len(found) == 1 and found[0].status == "pending"
        and found[0].quantity is None and found[0].pack_type == "史诗")


def single_rearm_checks(out):
    animation = Screen("other")
    single = Screen("single")
    for before, gap, after, expected in (
        (None, 1.5, None, 1), (3, 1.5, 3, 1), (3, 1.5, None, 1),
        (None, 5, None, 2), (3, 3, None, 2), (None, 5, 0, 2),
        (3, 1, 2, 2), (3, 5, 2, 2), (1, 1, 0, 2), (3, 5, 3, 1), (3, 5, 4, 1),
    ):
        saved = []
        counter = PackCounter(load_packs_config(), lambda batch, *_: saved.append(batch))
        first = Screen("single", remaining=before)
        second = Screen("single", remaining=after)
        for tick, screen in ((0, Screen("chooser", 1, "史诗")), (.1, animation), (.5, first), (.7, single),
                             (1, animation), (1 + gap / 2, animation), (1 + gap, second)):
            counter.observe(screen, tick)
        waiting = len(saved) == 1 and counter.pending is None
        counter.observe(second, 1.2 + gap)
        counter.observe(second, 2 + gap)
        counter.finish()
        out[f"单包剩余 {before} → 动画 {gap} 秒 → {after}，两帧核对后共 {expected} 批"] = (
            waiting and [(item.quantity, item.pack_type, item.status) for item in saved]
            == [(1, "史诗", "confirmed")] + [(1, UNKNOWN, "pending")] * (expected - 1))

    for gap, remaining, expected in ((1, 2, 2), (5, 3, 1), (2.9, None, 1)):
        counter = PackCounter(load_packs_config())
        first = Screen("single", remaining=3)
        sequence = ((0, first), (.2, first), (1, animation), (1 + gap, Screen("single", heirloom=True)),
                    (1.2 + gap, Screen("single", remaining=remaining)))
        batches = [batch for tick, screen in sequence if (batch := counter.observe(screen, tick))]
        out[f"动画 {gap} 秒返回，第二帧才见剩余 {remaining}，保留首帧碎片且不把等待时间算入动画"] = (
            [batch.heirloom for batch in batches] == [False] + [True] * (expected - 1))

    counter = PackCounter(load_packs_config())
    sequence = (single, single, Screen("single", remaining=4), Screen("single", remaining=3),
                animation, Screen("single", remaining=2), single, animation, Screen("single", remaining=1), single)
    batches = [batch for tick, screen in enumerate(sequence) if (batch := counter.observe(screen, tick))]
    out["停留时晚读到库存或库存变化不重复记，之后可连续开两包"] = (
        len(batches) == 3 and counter.latched_remaining == 1 and all(batch.status == "pending" for batch in batches))

    for before_label, before, gap, after_label, after, expected in (
        ("史诗级组合包", 1, 5.0, "APEX组合包", 22, 2),
        ("史诗级组合包", 1, 1.5, "APEX组合包", 22, 1),
        ("史诗级组合包", 1, 5.0, "史诗级组合包", 1, 1),
        ("史诗级组合包", 2, 1.0, "史诗级组合包", 1, 2),
    ):
        saved = []
        counter = PackCounter(load_packs_config(), lambda batch, *_: saved.append(batch))
        first = Screen("single", remaining=before, single_label=before_label)
        second = Screen("single", remaining=after, single_label=after_label)
        for tick, screen in ((0, Screen("chooser", 1, "史诗")), (.1, animation), (.5, first), (.7, first),
                             (1, animation), (1 + gap / 2, animation), (1 + gap, second), (1.2 + gap, second)):
            counter.observe(screen, tick)
        counter.finish()
        out[f"跨箱型连开 {before}{before_label} → {gap}秒 → {after}{after_label}，共 {expected} 批"] = (
            [(item.quantity, item.pack_type, item.status) for item in saved]
            == [(1, "史诗", "confirmed")] + [(1, UNKNOWN, "pending")] * (expected - 1))

    def replay_labels(returned):
        saved = []
        counter = PackCounter(load_packs_config(), lambda item, *_: saved.append(item))
        first = Screen("single", remaining=1, single_label="史诗级组合包")
        for tick, screen in ((0, Screen("chooser", 1, "史诗")), (.1, animation), (.5, first), (.7, first),
                             (1, animation), (4, animation)):
            counter.observe(screen, tick)
        for index, screen in enumerate(returned):
            counter.observe(screen, 7 + index * .2)
        counter.finish()
        return [(item.quantity, item.pack_type, item.status) for item in saved]

    one_batch = [(1, "史诗", "confirmed")]
    two_batches = [*one_batch, (1, UNKNOWN, "pending")]
    out["返回首帧箱名错字、第二帧恢复时不把同一包重复记账"] = replay_labels((
        Screen("single", remaining=1, single_label="史诗极组合包"),
        Screen("single", remaining=1, single_label="史诗级组合包"),
        Screen("single", remaining=1, single_label="史诗级组合包"),
    )) == one_batch
    out["返回首帧残留旧箱名、随后两帧稳定为新箱名时记下第二批"] = replay_labels((
        Screen("single", remaining=1, single_label="史诗级组合包"),
        Screen("single", remaining=22, single_label="APEX组合包"),
        Screen("single", remaining=22, single_label="APEX组合包"),
    )) == two_batches
    out["返回前两帧漏读箱名、随后两帧稳定为新箱名时记下第二批"] = replay_labels((
        Screen("single", remaining=22), Screen("single", remaining=22),
        Screen("single", remaining=22, single_label="APEX组合包"),
        Screen("single", remaining=22, single_label="APEX组合包"),
    )) == two_batches

    cfg = load_packs_config()
    counter = PackCounter(cfg)
    for tick, screen in ((0, Screen("chooser", 1, "史诗")), (.1, animation), (.5, single), (.7, single), (1, animation)):
        counter.observe(screen, tick)
    waiting = counter.interval
    counter.observe(animation, 2 + cfg["counter"]["match_window"])
    out["单包奖励页之后等下一包时照样快看，过了配对时限才放慢"] = (
        waiting == cfg["reward_interval"] and counter.interval == cfg["probe_interval"])


def watcher_checks(out, folder):
    now = datetime(2026, 12, 2, 20, 0)
    frame = BLACK[::4, ::4].copy()
    with closing(storage.connect(folder / "watch.db")) as conn:
        engine = ocr.LazyEngine(ocr.SMALL_CROP_PARAMS)
        logs = []
        watcher = PackWatcher(engine, conn, logs.append)
        with patch.object(watcher.detector, "read", wraps=watcher.detector.read) as read:
            for blocked in ({"in_match": True}, {"screen": "summary"}, {"screen": "xp"},
                            {"screen": "match_start"}, {"screen": "eliminated"}, {"season_importing": True},
                            {"screen": "lobby"}):
                watcher.update(frame, now, **blocked)
            out["对局、结算、赛季录入、已认出大厅时不进入开箱识别"] = read.call_count == 0 and not watcher.active
        watcher.update(BLACK, now)
        out["记录程序的开箱观察器不在空白画面加载 OCR"] = engine.loads == 0

        with patch.object(watcher.detector, "read", side_effect=(Screen("chooser", 1, "稀有"),
                          Screen("other"), Screen("single"), Screen("single"), Screen("single", heirloom=True),
                          Screen("single"))):
            for i in range(6):
                watcher.update(frame + i * 32, now + timedelta(seconds=i / 10),
                               player_name="测试账号" if i < 4 else "后来认出的账号")
                if i == 0:
                    out["选择页每 0.067 秒截一张"] = watcher.active and watcher.wait == 0.067
                elif i == 2:
                    out["开箱动画和奖励页每 0.16 秒截一张"] = watcher.active and watcher.wait == 0.16
        watcher.update(frame, now + timedelta(seconds=0.6), screen="summary")
        out["进入总结页后先交还截屏节奏，凭证等到有空时再写"] = not watcher.active and watcher.saved == 0
        watcher.finish(now + timedelta(seconds=1))
        watcher.finish(now + timedelta(seconds=2))
        row = pack_storage.get_pack_batch(conn, 1)
        shots = [paths.data_absolute(row[key]) for key in ("qty_shot", "reward_shot")]
        out["结束采集时刷盘一次，写入识别时的账号和两张不同的 WebP 凭证"] = (
            row["quantity"] == 1 and row["app_version"] == storage.APP_VERSION
            and row["player_name"] == "测试账号" and watcher.saved == 1
            and not watcher.active and shots[0] != shots[1]
            and watcher.folder == paths.DATA_DIR / "packs"
            and all(p.parent == watcher.folder and p.read_bytes()[8:12] == b"WEBP" for p in shots))
        out["单包在奖励稳定期间识别到碎片，入库、保留可见帧并记录重置日志"] = (
            row["heirloom"] == 1 and pack_storage.pack_summary(conn)["spark_count"] == 0
            and row["reward_shot"] == save_receipt_webp(frame + 128, watcher.folder))

        # 待核对场景：进入过开箱页但未稳读数字，仍应保留开箱前完整画面作为数量截图，并与奖励截图区分
        chooser_f = frame + 24
        reward_f = frame + 180
        with patch.object(watcher.detector, "read", side_effect=(Screen("chooser", None, "稀有"),
                          Screen("other"), Screen("batch"), Screen("batch"))):
            watcher.update(chooser_f, now + timedelta(seconds=10), player_name="测试账号")
            watcher.update(frame, now + timedelta(seconds=10.5), player_name="测试账号")
            watcher.update(reward_f, now + timedelta(seconds=11.0), player_name="测试账号")
            watcher.update(reward_f, now + timedelta(seconds=11.2), player_name="测试账号")
        watcher.finish(now + timedelta(seconds=12.0))
        pend = pack_storage.get_pack_batch(conn, 2)
        p_shots = [paths.data_absolute(pend[key]) for key in ("qty_shot", "reward_shot")] if pend else []
        out["待核对批次同样保留开箱前数量截图与开箱后奖励截图，且两张不同"] = (
            pend is not None and pend["status"] == "pending" and pend["quantity"] is None
            and len(p_shots) == 2 and p_shots[0] != p_shots[1]
            and all(p.is_file() and p.read_bytes()[8:12] == b"WEBP" for p in p_shots))
        pack_log_text = watcher.log_path.read_text(encoding="utf-8") if watcher.log_path.is_file() else ""
        out["开箱日志单独写入 logs/packs.log，记录关键状态与入库且不污染主日志"] = (
            watcher.log_path == paths.LOG_DIR / "packs.log"
            and "开箱计数器已启动" in pack_log_text
            and "选择页 1 × 稀有" in pack_log_text
            and "识别到单包奖励页" in pack_log_text
            and "已记账：+1 稀有（单包，已确认，凭证：数量图+奖励图）" in pack_log_text
            and "待核对：" in pack_log_text
            and "开箱前的数量没有稳定读到" in pack_log_text
            and pack_log_text.count("开出传家宝碎片，保底进度已重置") == 1
            and not logs)

    screens = {"选择": Screen("chooser", 1, "稀有"), "动画": Screen("other"), "奖励": Screen("single")}
    for heirloom in (False, True):
        screens["奖励"] = Screen("single", heirloom=heirloom)
        log_path = paths.LOG_DIR / "packs.log"
        log_path.unlink(missing_ok=True)
        with patch.object(PackScreenDetector, "read", side_effect=lambda _: screens[FakeCamera.showing]):
            _, sleeps, log = run_collect(["选择", "动画", "奖励", "奖励"], lambda _: BLACK)
        with closing(storage.connect(fake_game.last_db)) as conn:
            row = pack_storage.get_pack_batch(conn, 1)
        pack_log = log_path.read_text(encoding="utf-8")
        out[f"采集主循环回放（碎片={heirloom}）按画面切换间隔，开箱日志只写 packs.log"] = (
            sleeps == [("选择", 0.067), ("动画", 0.16), ("奖励", 0.16), ("奖励", 0.16)]
            and row is not None and (row["quantity"], row["heirloom"]) == (1, int(heirloom))
            and pack_log.count("已记账：+1 稀有") == 1
            and pack_log.count("开出传家宝碎片，保底进度已重置") == int(heirloom)
            and not any(word in line for line in log for word in ("开箱", "传家宝", "已记账", "奖励页")))

    with patch.object(PackScreenDetector, "read", side_effect=lambda _: screens[FakeCamera.showing]) as read:
        run_collect(["选择", "动画", "奖励", "缓存"], lambda name: None if name == "缓存" else BLACK)
    with closing(storage.connect(fake_game.last_db)) as conn:
        out["沿用一次缓存奖励图不会满足两张新帧的核对条件"] = (
            read.call_count == 3 and pack_storage.get_pack_batch(conn, 1) is None)


    # 保存异常时也只写 packs.log。
    err_log = folder / "err-packs.log"
    main_logs = []
    with closing(storage.connect(":memory:")) as conn:
        watcher = PackWatcher(None, conn, main_logs.append, log_path=err_log)
        with patch.object(watcher.counter, "finish", side_effect=OSError("磁盘只读")):
            watcher.finish(now)
    out["保存开箱记录异常也只写 packs.log，不向主日志发送开箱行"] = (
        "保存开箱记录失败：磁盘只读" in err_log.read_text(encoding="utf-8") and not main_logs)


def cold_reward_checks(out, folder):
    now = datetime(2026, 12, 2, 20, 0)
    frame = BLACK[::4, ::4].copy()
    with closing(storage.connect(":memory:")) as conn:
        log_path = folder / "cold-packs.log"
        with patch.object(pack_watcher, "datetime") as clock:
            clock.now.return_value = now
            watcher = PackWatcher(None, conn, Mock(), folder=folder, log_path=log_path)
        pages = (Screen("batch"), Screen("batch"), Screen("other"), Screen("batch"),
                 Screen("chooser", 1, "稀有"), Screen("other"), Screen("single"), Screen("single"))
        with patch.object(watcher.detector, "read", side_effect=pages):
            for i in range(len(pages)):
                watcher.update(frame, now + timedelta(seconds=i / 10), tick=i / 10)
        watcher.finish(now + timedelta(seconds=1))
        log = log_path.read_text(encoding="utf-8")
        rows = conn.execute("SELECT quantity, status FROM pack_batches ORDER BY batch_id").fetchall()
        out["冷启动撞见奖励页只提示一次启动时间，原有待核对与确认门槛继续生效"] = (
            log.count("本轮采集启动于 20:00:00，尚未进入选择页") == 1
            and "选择页 1 × 稀有" in log
            and [tuple(row) for row in rows] == [(None, "pending"), (1, "confirmed")])


def late_heirloom_checks(out, folder):
    now = datetime(2026, 12, 2, 20, 0)
    frame = BLACK[::16, ::16].copy()
    chooser = Screen("chooser", 1, "稀有")
    animation = Screen("other")
    reward = Screen("single")
    shiny = Screen("single", heirloom=True)
    reset = "开出传家宝碎片，保底进度已重置"
    logs = []

    def observe(watcher, at, page, level=0):
        with patch.object(watcher.detector, "read", return_value=page):
            watcher.update(frame + level, now + timedelta(seconds=at), tick=at)

    def save_normal_reward(watcher, start=0):
        for at, page in ((0, chooser), (.16, animation), (1.00, reward), (1.20, reward), (1.80, reward)):
            observe(watcher, start + at, page, 32)

    with closing(storage.connect(":memory:")) as conn:
        watcher = PackWatcher(None, conn, logs.append, log_path=folder / "cold-single.log")
        prior = pack_storage.insert_pack_batch(conn, 7, "稀有", recorded_at=now)
        empty = Screen("single", remaining=0)
        for tick, page in ((1, reward), (1.2, empty), (1.9, empty)):
            observe(watcher, tick, page, 32)
        before = pack_storage.get_pack_batch(conn, prior + 1)
        observe(watcher, 2, shiny, 96)
        after = pack_storage.get_pack_batch(conn, prior + 1)
        summary = pack_storage.pack_summary(conn)
        out["冷命中单包保留数量，晚到碎片换图，确认前不动保底"] = (
            (before["quantity"], before["pack_type"], before["status"], before["heirloom"]) == (1, UNKNOWN, "pending", 0)
            and after["heirloom"] == 1 and after["reward_shot"] != before["reward_shot"]
            and after["reward_shot"] == save_receipt_webp(frame + 96, watcher.folder)
            and (summary["total"], summary["spark_count"], summary["heirloom_count"]) == (7, 7, 0)
            and watcher.log_path.read_text(encoding="utf-8").count("识别到单包奖励页（剩余 0）") == 1 and not logs)
        pack_storage.update_pack_batch(conn, prior + 1, 1, "稀有")
        summary = pack_storage.pack_summary(conn)
        out["核对冷命中碎片后才重置保底"] = (
            (summary["total"], summary["spark_count"], summary["heirloom_count"]) == (8, 0, 1))

    log_path = folder / "late-packs.log"
    with closing(storage.connect(folder / "late-heirloom.db")) as conn:
        watcher = PackWatcher(None, conn, logs.append, log_path=log_path)
        earlier = pack_storage.insert_pack_batch(conn, 7, "稀有", recorded_at=now)
        save_normal_reward(watcher)
        batch_id = earlier + 1
        before = pack_storage.get_pack_batch(conn, batch_id)
        previous_pity = pack_storage.pack_summary(conn)["spark_count"]
        observe(watcher, 2.00, shiny, 96)
        observe(watcher, 2.20, shiny, 192)
        after = pack_storage.get_pack_batch(conn, batch_id)
        shot = paths.data_absolute(after["reward_shot"])
        summary = pack_storage.pack_summary(conn)
        out["1.80 秒已入库，2.00 秒只补记这一批并换成首张碎片 WebP，2.20 秒不重复写"] = (
            before["heirloom"] == 0 and previous_pity == 8
            and after["heirloom"] == 1 and after["reward_shot"] != before["reward_shot"]
            and after["reward_shot"] == save_receipt_webp(frame + 96, watcher.folder)
            and shot.read_bytes()[8:12] == b"WEBP" and pack_storage.get_pack_batch(conn, earlier)["heirloom"] == 0
            and (summary["batch_count"], summary["spark_count"], summary["total"], summary["heirloom_count"])
            == (2, 0, 8, 1) and log_path.read_text(encoding="utf-8").count(reset) == 1 and not logs)

        save_normal_reward(watcher, start=10)
        stale_batch_id = batch_id + 1
        observe(watcher, 12.00, chooser)
        observe(watcher, 12.16, animation)
        observe(watcher, 13.00, shiny, 128)
        observe(watcher, 13.20, shiny, 128)
        observe(watcher, 13.80, shiny, 128)
        out["下一批的碎片只写到下一批"] = (
            pack_storage.get_pack_batch(conn, stale_batch_id)["heirloom"] == 0
            and pack_storage.get_pack_batch(conn, stale_batch_id + 1)["heirloom"] == 1)

    for label, leave in (
        ("进入选择页", lambda watcher: observe(watcher, 1.90, chooser)),
        ("进入其他画面", lambda watcher: observe(watcher, 1.90, animation)),
        ("返回大厅或商店", lambda watcher: observe(watcher, 1.90, Screen("outside"))),
        ("取消新选择", lambda watcher: (
            observe(watcher, 1.85, chooser), observe(watcher, 1.90, Screen("outside")))),
        ("中断采集", lambda watcher: watcher.update(frame, now, in_match=True)),
        ("结束采集", lambda watcher: watcher.finish(now)),
    ):
        with closing(storage.connect(":memory:")) as conn:
            watcher = PackWatcher(None, conn, logs.append, log_path=log_path)
            save_normal_reward(watcher)
            before = pack_storage.get_pack_batch(conn, 1)
            leave(watcher)
            observe(watcher, 2.00, shiny, 224)
            observe(watcher, 2.20, shiny, 224)
            out[f"{label}后再见碎片，不修改上一批"] = (
                before is not None and pack_storage.get_pack_batch(conn, 1) == before and not logs)


def pack_log_rotation_checks(out, folder):
    now = datetime(2026, 12, 2, 20, 0)
    later = datetime(2026, 12, 2, 20, 0, 0, 345678)
    log_path = folder / "locked-packs.log"
    log_path.write_text("原日志\n", encoding="utf-8")
    for idx in (1, 2, 3):
        log_path.with_name(f"{log_path.name}.{idx}").write_text(f"旧归档{idx}\n", encoding="utf-8")
    real_replace = Path.replace

    def lock_active(self, target):
        if self == log_path:
            raise PermissionError("日志正在被跟读")
        return real_replace(self, target)

    with patch.object(pack_watcher, "PACK_LOG_MAX_BYTES", 1), \
         patch.object(Path, "replace", lock_active):
        pack_watcher._append_pack_log(log_path, now, "当前消息1")
        pack_watcher._append_pack_log(log_path, later, "当前消息2")
    out["Windows 锁住活动日志轮转时仍追加当前消息且不误删旧归档（含毫秒时间戳）"] = (
        log_path.read_text(encoding="utf-8").splitlines() == [
            "原日志", "2026-12-02 20:00:00.000 [INFO] 当前消息1", "2026-12-02 20:00:00.345 [INFO] 当前消息2",
        ]
        and all(log_path.with_name(f"{log_path.name}.{idx}").read_text(encoding="utf-8") == f"旧归档{idx}\n"
                for idx in (1, 2, 3)))

    with patch.object(pack_watcher, "PACK_LOG_MAX_BYTES", 1):
        pack_watcher._append_pack_log(log_path, later, "轮转后消息")
    out["活动日志解锁后按顺序轮转，保留最近三份归档"] = (
        log_path.read_text(encoding="utf-8").splitlines() == ["2026-12-02 20:00:00.345 [INFO] 轮转后消息"]
        and "当前消息2" in log_path.with_name(f"{log_path.name}.1").read_text(encoding="utf-8")
        and log_path.with_name(f"{log_path.name}.2").read_text(encoding="utf-8") == "旧归档1\n"
        and log_path.with_name(f"{log_path.name}.3").read_text(encoding="utf-8") == "旧归档2\n"
        and not log_path.with_name(f"{log_path.name}.rotating").exists())


def account_resolve_error_checks(out, folder):
    now = datetime(2026, 12, 2, 20, 0)
    frame = BLACK[::16, ::16].copy()
    pages = (Screen("chooser", 1, "稀有"), Screen("other"), Screen("single"), Screen("single"))

    def fail_resolve():
        raise sqlite3.OperationalError("database is locked")

    # 首批账号解析失败不崩溃 正常落盘且留空 account_id
    first_log = folder / "resolve-first-packs.log"
    with closing(storage.connect(folder / "resolve-first.db")) as conn:
        watcher = PackWatcher(None, conn, Mock(), folder=folder / "resolve-first-shots", log_path=first_log)
        first_err = None
        try:
            with patch.object(watcher.detector, "read", side_effect=(*pages, Screen("single"))):
                for i in range(4):
                    watcher.update(frame + i * 16, now + timedelta(seconds=i * 0.2), player_name="FirstPlayer",
                                   resolve_account=fail_resolve, tick=i * 0.2)
                # 奖励稳定后的下一帧触发 flush
                watcher.update(frame + 64, now + timedelta(seconds=1.5), player_name="FirstPlayer",
                               resolve_account=fail_resolve, tick=1.5)
            watcher.finish(now + timedelta(seconds=2.0))
        except TypeError as err:
            first_err = err
        rows = conn.execute(
            "SELECT recorded_at, player_name, account_id, quantity, status FROM pack_batches ORDER BY batch_id"
        ).fetchall()
        log_text = first_log.read_text(encoding="utf-8") if first_log.is_file() else ""
        expected_at = (now + timedelta(seconds=0.6)).strftime("%Y-%m-%d %H:%M:%S")
        out["首批账号解析失败不抛出 TypeError，按当次时间与玩家名落盘并记录告警"] = (
            first_err is None
            and len(rows) == 1
            and tuple(rows[0]) == (expected_at, "FirstPlayer", None, 1, "confirmed")
            and watcher.receipt_info is None
            and "[WARN] 解析开箱账号失败：database is locked" in log_text)

    # 次批账号解析失败不串号 不沿用上一批的 account_id 玩家名或时间戳
    second_log = folder / "resolve-second-packs.log"
    with closing(storage.connect(folder / "resolve-second.db")) as conn:
        watcher = PackWatcher(None, conn, Mock(), folder=folder / "resolve-second-shots", log_path=second_log)
        with patch.object(watcher.detector, "read", side_effect=pages):
            for i in range(4):
                watcher.update(frame + i * 16, now + timedelta(seconds=i * 0.2), player_name="AccountA",
                               resolve_account=lambda: 101, tick=i * 0.2)
        watcher.finish(now + timedelta(seconds=2.0))
        cleared_after_first = watcher.receipt_info is None

        second_start = now + timedelta(seconds=10)
        with patch.object(watcher.detector, "read", side_effect=pages):
            for i in range(4):
                watcher.update(frame + i * 16, second_start + timedelta(seconds=i * 0.2), player_name="AccountB",
                               resolve_account=fail_resolve, tick=10.0 + i * 0.2)
        watcher.finish(second_start + timedelta(seconds=2.0))
        rows = conn.execute(
            "SELECT recorded_at, player_name, account_id, quantity, status FROM pack_batches ORDER BY batch_id"
        ).fetchall()
        first_at = (now + timedelta(seconds=0.6)).strftime("%Y-%m-%d %H:%M:%S")
        second_at = (second_start + timedelta(seconds=0.6)).strftime("%Y-%m-%d %H:%M:%S")
        out["次批账号解析失败不沿用上一批账号信息，保留当前玩家与时间且 account_id 留空"] = (
            cleared_after_first
            and len(rows) == 2
            and tuple(rows[0]) == (first_at, "AccountA", 101, 1, "confirmed")
            and tuple(rows[1]) == (second_at, "AccountB", None, 1, "confirmed")
            and rows[1]["recorded_at"] != rows[0]["recorded_at"]
            and watcher.receipt_info is None)


def main():
    print("开箱状态机、采集桥接和日志")
    out = {}
    folder = paths.DATA_DIR / "pack-counter-tests"
    folder.mkdir()
    counter_checks(out)
    single_rearm_checks(out)
    watcher_checks(out, folder)
    cold_reward_checks(out, folder)
    late_heirloom_checks(out, folder)
    pack_log_rotation_checks(out, folder)
    account_resolve_error_checks(out, folder)
    return report(out)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
