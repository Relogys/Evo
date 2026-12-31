"""开箱状态机、采集桥接和日志"""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from unittest.mock import Mock, patch

from _bootstrap import evo_log_list
import fake_game  # 先设临时数据目录
from fake_game import BLACK, FakeCamera, report, run_collect

import ocr
import pack_storage
import pack_watcher
import paths
import storage
from pack_counter import Batch, PackCounter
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
    for label, quantity, reward in (("里程碑组合包", 1, single), ("活动组合包", 5, batch)):
        save = Mock()
        counter = PackCounter(load_packs_config(), save)
        counter.observe(Screen("chooser", quantity, label), 0, "数量图")
        if quantity > 1:
            counter.observe(Screen("chooser", quantity, label, holding=True), .1, "长按图")
        counter.observe(animation, .2)
        counter.observe(reward, .5)
        item = counter.observe(reward, .7, "奖励图")
        counter.finish()
        out[f"选择页只读到{label}时保留数量和两张凭证，箱型待核对"] = (
            item is not None and (item.quantity, item.pack_type, item.status) == (quantity, UNKNOWN, "pending")
            and item.reason == "已核对开启数量，但未识别出箱型，请核对箱型。"
            and save.call_count == 1 and save.call_args.args == (item, "奖励图", "数量图"))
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

    # 确认会话结束后必须清零跨会话锁存 否则下次直接开单包与传家宝会被静默丢弃
    saved_single = []
    counter = PackCounter(load_packs_config(), lambda b, *_: saved_single.append(b))
    for tick, scr in (
        (0.0, Screen("chooser", 1, "稀有")),
        (0.1, animation),
        (0.5, Screen("single", remaining=0, single_label="史诗级组合包")),
        (0.7, Screen("single", remaining=0, single_label="史诗级组合包")),
    ):
        counter.observe(scr, tick)
    counter.finish()
    latch_cleared = (
        counter.latched is None
        and counter.latched_remaining is None
        and counter.latched_label is None
    )
    counter.observe(Screen("single", remaining=0, heirloom=True, single_label="史诗级组合包"), 2.0)
    counter.observe(Screen("single", remaining=0, heirloom=True, single_label="史诗级组合包"), 2.2)
    counter.finish()
    out["单包结束后确认退出会话，再直接见单包碎片奖励页仍生成第二批并保留碎片标记"] = (
        latch_cleared
        and [(b.quantity, b.pack_type, b.status, b.heirloom) for b in saved_single]
        == [(1, "稀有", "confirmed", False), (1, UNKNOWN, "pending", True)])

    # 多包结束后确认退出会话 再直接冷启动见多包奖励页 必须生成第二条待核对批次
    saved_batch = []
    counter = PackCounter(load_packs_config(), lambda b, *_: saved_batch.append(b))
    for tick, scr in ((0.0, start), (0.1, hold), (0.2, animation), (0.5, batch), (0.7, batch)):
        counter.observe(scr, tick)
    counter.finish()
    batch_latch_cleared = counter.latched is None
    counter.observe(batch, 2.0)
    counter.observe(batch, 2.2)
    counter.finish()
    out["多包结束后确认退出会话，再直接见冷启动多包奖励页仍生成第二条待核对批次"] = (
        batch_latch_cleared
        and [(b.quantity, b.pack_type, b.status) for b in saved_batch]
        == [(5, "史诗", "confirmed"), (None, UNKNOWN, "pending")])

    # 同页停留中途插入一次 outside 抖动再回到同一奖励页 保留锁存且不重复生成批次
    jitter_single = []
    counter = PackCounter(load_packs_config(), lambda b, *_: jitter_single.append(b))
    for tick, scr in (
        (0.0, Screen("chooser", 1, "稀有")),
        (0.1, animation),
        (0.5, Screen("single", remaining=0, single_label="史诗级组合包")),
        (0.7, Screen("single", remaining=0, single_label="史诗级组合包")),
        (1.0, outside),
        (1.2, Screen("single", remaining=0, single_label="史诗级组合包")),
        (1.4, Screen("single", remaining=0, single_label="史诗级组合包")),
    ):
        counter.observe(scr, tick)
    single_still_latched = counter.latched == "single"
    counter.finish()

    jitter_batch = []
    counter = PackCounter(load_packs_config(), lambda b, *_: jitter_batch.append(b))
    for tick, scr in (
        (0.0, start), (0.1, hold), (0.2, animation),
        (0.5, batch), (0.7, batch), (1.0, outside), (1.2, batch), (1.4, batch),
    ):
        counter.observe(scr, tick)
    batch_still_latched = counter.latched == "batch"
    counter.finish()
    out["同页中途插入一次 outside 再回来不重复生成批次"] = (
        single_still_latched and batch_still_latched
        and [(b.quantity, b.pack_type, b.status) for b in jitter_single] == [(1, "稀有", "confirmed")]
        and [(b.quantity, b.pack_type, b.status) for b in jitter_batch] == [(5, "史诗", "confirmed")])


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
            == [(1, "史诗", "confirmed")] + [(1, "史诗", "confirmed")] * (expected - 1))

    def run_single_chain(first_screen, *next_screens, selection=None):
        batches = []
        counter = PackCounter(load_packs_config())
        tick = 0.0
        if selection is not None:
            counter.observe(selection, tick)
            counter.observe(animation, tick + .1)
            tick += .5
        for index, screen in enumerate((first_screen, *next_screens)):
            if index:
                counter.observe(animation, tick)
                counter.observe(animation, tick + 3.0)
                tick += 3.5
            for offset in (0, .2):
                if item := counter.observe(screen, tick + offset):
                    batches.append(item)
            tick += .5
        return batches

    for before, after, gap in ((1, 1, 3), (2, 1, 6), (4, 1, 18), (12, 1, 6)):
        first = Screen("single", remaining=before, single_label="恶灵组合包")
        second = Screen("single", remaining=after, single_label="动力小子组合包")
        saved = []
        counter = PackCounter(load_packs_config(), lambda item, *_: saved.append(item))
        for tick, screen in ((0, Screen("chooser", 1, pack_storage.THEME)), (.1, animation),
                             (.5, first), (.7, first), (1, animation)):
            counter.observe(screen, tick)
        fast = counter.observe(second, 1 + gap)
        returned = counter.observe(second, 1.2 + gap)
        remaining = counter.latched_remaining
        counter.finish()
        out[f"恶灵 {before} → 动力小子 {after}，相隔 {gap} 秒，换池等两帧且不核账"] = (
            fast is None and returned is not None and counter.last_reconciled is None
            and remaining == after
            and [(b.quantity, b.pack_type, b.status) for b in saved] == [(1, pack_storage.THEME, "confirmed")] * 2)

    epic_button = Screen("single", remaining=1, single_label="史诗级组合包")
    rare_22 = Screen("single", remaining=22, single_label="APEX组合包")
    rare_21 = Screen("single", remaining=21, single_label="APEX组合包")
    result = run_single_chain(
        epic_button, rare_22, rare_21, selection=Screen("chooser", 1, "传说"))
    out["选择传说后按史诗、稀有按钮三连开，三批依次按开箱前箱型确认"] = (
        [(item.quantity, item.pack_type, item.status) for item in result]
        == [(1, "传说", "confirmed"), (1, "史诗", "confirmed"), (1, "稀有", "confirmed")])

    result = run_single_chain(epic_button, rare_22, rare_21)
    out["冷命中首包待核对，后续两包按各自上一页按钮箱型确认"] = (
        [(item.quantity, item.pack_type, item.status) for item in result]
        == [(1, UNKNOWN, "pending"), (1, "史诗", "confirmed"), (1, "稀有", "confirmed")])

    milestone = Screen("single", remaining=1, single_label="里程碑组合包")
    result = run_single_chain(milestone, rare_22)
    out["里程碑泛称按钮连开不自动归类或计入保底"] = (
        [(item.quantity, item.pack_type, item.status) for item in result]
        == [(1, UNKNOWN, "pending"), (1, UNKNOWN, "pending")])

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
    two_batches = [*one_batch, (1, "史诗", "confirmed")]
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

    result = replay_labels((
        Screen("single", remaining=1, single_label="史诗级组合包"),
        Screen("single", remaining=1, single_label="史诗级组合包"),
    ))
    out["同库存遮挡六秒后返回同一单包页不重复记账"] = result == one_batch

    counter = PackCounter(load_packs_config())
    first = Screen("single", remaining=1, single_label="史诗级组合包")
    counter.observe(first, 0)
    cold = counter.observe(first, .2)
    counter.finish()
    after_lobby = counter.observe(rare_22, 4.0)
    after_lobby = counter.observe(rare_22, 4.2) or after_lobby
    out["返回大厅后再冷命中，不串用旧的连开按钮箱名"] = (
        cold is not None and cold.pack_type == UNKNOWN and cold.status == "pending"
        and after_lobby is not None and after_lobby.pack_type == UNKNOWN
        and after_lobby.status == "pending")

    cfg = load_packs_config()
    counter = PackCounter(cfg)
    counter.observe(Screen("single", remaining=5, single_label="APEX组合包"), 0.0)
    counter.observe(Screen("single", remaining=5, single_label="APEX组合包"), 0.16)
    counter.observe(Screen("other"), 1.0)
    during_chain = counter.interval
    counter.observe(Screen("other"), 8.0)
    mid_chain = counter.interval
    counter.observe(Screen("other"), 1.0 + cfg["counter"]["single_chain_window"] + .5)
    after_timeout = counter.interval
    resumed_at = 2.0 + cfg["counter"]["single_chain_window"]
    counter.observe(Screen("single", remaining=4, single_label="APEX组合包"), resumed_at)
    counter.observe(Screen("single", remaining=4, single_label="APEX组合包"), resumed_at + .16)
    counter.observe(Screen("other"), resumed_at + 1.0)
    before_outside = counter.interval
    counter.observe(Screen("outside"), resumed_at + 1.5)
    after_outside_iv = counter.interval
    out["单包连开动画窗口内保持 0.16 秒高频，超时或回大厅立即退回空闲频率"] = (
        during_chain == mid_chain == before_outside == cfg["reward_interval"]
        and after_timeout == after_outside_iv == cfg["probe_interval"])


    cfg = load_packs_config()
    counter = PackCounter(cfg)
    for tick, screen in ((0, Screen("chooser", 1, "史诗")), (.1, animation), (.5, single), (.7, single), (1, animation)):
        counter.observe(screen, tick)
    waiting = counter.interval
    counter.observe(animation, 2 + cfg["counter"]["match_window"])
    out["单包奖励页之后等下一包时照样快看，过了配对时限才放慢"] = (
        waiting == cfg["reward_interval"] and counter.interval == cfg["probe_interval"])


def single_bundle_checks(out):
    cfg = load_packs_config()
    animation = Screen("other")
    rare = "APEX组合包"

    def armed_counter(remaining):
        saved = []

        def save(batch, reward_frame, quantity_frame):
            saved.append((batch, reward_frame, quantity_frame))
            return len(saved)

        counter = PackCounter(cfg, save)
        first = Screen("single", remaining=remaining, single_label=rare)
        counter.observe(Screen("chooser", 1, "稀有"), 0.0, "数量图")
        counter.observe(animation, .1)
        counter.observe(first, .5, "锚点奖励")
        counter.observe(first, .7, "锚点奖励")
        counter.observe(first, 1.3, "锚点奖励")
        saved.clear()
        return counter, saved

    counter, saved = armed_counter(51)
    sequence = (
        (2.0, animation, None),
        (7.0, Screen("single", remaining=50, single_label=rare), "奖励-50"),
        (7.2, animation, None),
        (12.2, Screen("single", remaining=49, single_label=rare), "奖励-49"),
        (12.4, animation, None),
        (17.4, Screen("single", remaining=48, single_label=rare), "奖励-48"),
        (17.6, animation, None),
        (22.6, Screen("single", single_label=rare), "奖励-47-漏数字"),
        (22.8, animation, None),
        (28.8, Screen("single", remaining=46, single_label=rare), "奖励-46-a"),
        (28.96, Screen("single", remaining=46, single_label=rare), "奖励-46-b"),
        (29.2, animation, None),
        (34.2, Screen("single", remaining=45, single_label=rare), "奖励-45"),
    )
    returned = []
    for tick, screen, frame in sequence:
        if batch := counter.observe(screen, tick, frame):
            returned.append(batch)
    counter.finish()
    batches = [item[0] for item in saved]
    out["6 包快速连开含单帧确认与漏页核账，共记 6 包且不重复、不待核对"] = (
        sum(batch.quantity or 0 for batch in batches) == 6
        and len(batches) == 6 and all(batch.status == "confirmed" for batch in batches)
        and len(returned) == 5)
    out["单帧 48 保留真实奖励图，漏掉的 47 以无截图核账批次排在 46 当前包之前"] = (
        any(batch.quantity == 1 and frame == "奖励-48" for batch, frame, _ in saved)
        and [(batch.quantity, frame) for batch, frame, _ in saved[3:5]]
        == [(1, None), (1, "奖励-46-b")])

    for before, after, gap, expected_extra in ((54, 51, 23.0, 2), (2, 0, 16.0, 1)):
        counter, saved = armed_counter(before)
        counter.observe(animation, 2.0)
        current = Screen("single", remaining=after, single_label=rare)
        counter.observe(current, 2.0 + gap, f"奖励-{after}-a")
        batch = counter.observe(current, 2.16 + gap, f"奖励-{after}-b")
        stopped_at_zero = not counter.chaining_single and counter.interval == cfg["probe_interval"]
        counter.finish()
        out[f"库存 {before}→{after} 在物理窗口内补 {expected_extra} 包并确认当前包"] = (
            batch is not None and sum(item[0].quantity for item in saved) == expected_extra + 1
            and saved[0][0].quantity == expected_extra and saved[0][1:] == (None, None)
            and all(item[0].status == "confirmed" for item in saved)
            and counter.last_reconciled == saved[0][0])
        if after == 0:
            out["库存核账落到 0 后立即退出单包连开高频"] = stopped_at_zero

    counter, saved = armed_counter(49)
    counter.observe(animation, 2.0)
    bad = Screen("single", remaining=40, single_label=rare)
    counter.observe(bad, 9.0, "异常-40-a")
    counter.observe(bad, 9.16, "异常-40-b")
    clean_anchor = counter.latched_remaining == 49 and not saved
    counter.observe(animation, 9.3)
    real = counter.observe(Screen("single", remaining=48, single_label=rare), 14.3, "真实-48")
    final_remaining = counter.latched_remaining
    counter.finish()
    out["7 秒内 49→40 被物理下界拒绝且不毒化锚点，随后真实 48 正常确认"] = (
        clean_anchor and real is not None and real.quantity == 1 and real.status == "confirmed"
        and len(saved) == 1 and saved[0][1] == "真实-48" and final_remaining == 48)

    counter, saved = armed_counter(54)
    counter.observe(animation, 2.0)
    late = Screen("single", remaining=51, single_label=rare)
    counter.observe(late, 42.0, "晚-51-a")
    counter.observe(late, 42.16, "晚-51-b")
    counter.finish()
    extra, current = (item[0] for item in saved)
    out["核账跨度超过逐包合理上界时补齐批次降为待核对，不计入自动保底"] = (
        (extra.quantity, extra.status, current.quantity, current.status) == (2, "pending", 1, "confirmed")
        and "可能漏记 2 包" in extra.reason)

    counter, saved = armed_counter(5)
    counter.observe(animation, 2.0)
    changed = Screen("single", remaining=2, single_label="APEX组合包")
    # 把锚点改成另一种明确箱型，验证跨箱型只记当前看到的一包。
    counter.latched_label = "史诗级组合包"
    counter.observe(changed, 8.0, "跨型-a")
    counter.observe(changed, 8.16, "跨型-b")
    counter.finish()
    out["5 史诗切到 2 稀有不按库存差值补账"] = (
        len(saved) == 1 and saved[0][0].quantity == 1 and counter.last_reconciled is None)

    counter, saved = armed_counter(49)
    counter.observe(animation, 2.0)
    fast = Screen("single", remaining=48, single_label=rare)
    first = counter.observe(fast, 7.0, "快速-48")
    repeats = [counter.observe(fast, tick, f"停留-{tick}") for tick in (7.16, 7.32, 7.48)]
    shiny = counter.observe(Screen("single", remaining=48, single_label=rare, heirloom=True), 7.5, "迟到碎片")
    counter.finish()
    out["单帧强确认后停留不重复记账，迟到碎片仍回填同一批"] = (
        first is not None and all(item is None for item in (*repeats, shiny)) and len(saved) == 1
        and saved[0][0].heirloom and saved[0][1] == "迟到碎片")


def single_hint_checks(out):
    detector = PackScreenDetector(None)
    frame = BLACK.copy()
    anchor = (900, 1100, 500, 180)

    discovered = False

    def discover(_frame, **_kwargs):
        nonlocal discovered
        if discovered:
            return Screen("other")
        discovered = True
        detector.last_discovered_rois["pack_single_anchor"] = anchor
        return Screen("single")

    with patch.object(detector, "_read_standard", side_effect=discover) as standard, \
         patch.object(detector, "_saved_single", return_value=True) as saved_single, \
         patch.object(detector, "_single_caption", return_value="APEX组合包"), \
         patch.object(detector, "_single_remaining", return_value=48), \
         patch.object(detector, "_single_icon", return_value=None):
        first = detector.read(frame)
        hinted = detector.read(frame, single_hint=True)
        smaller = detector.read(frame[::2, ::2], single_hint=True)
    out["single_hint 用最近单包锚点直接命中并跳过全屏标准搜索"] = (
        first.page == hinted.page == "single" and standard.call_count == 2 and saved_single.call_count == 1)
    out["画面分辨率变化时清空最近单包锚点并回落标准识别"] = (
        smaller.page == "other" and detector._last_frame_size == (1280, 720)
        and detector._last_single_anchor is None)


def watcher_checks(out, folder):
    now = datetime(2026, 12, 2, 20, 0)
    frame = BLACK[::4, ::4].copy()
    with closing(storage.connect(folder / "watch.db")) as conn:
        engine = ocr.LazyEngine(ocr.SMALL_CROP_PARAMS)
        logs = evo_log_list()
        watcher = PackWatcher(engine, conn)
        with patch.object(watcher.detector, "read", wraps=watcher.detector.read) as read:
            for blocked in ({"in_match": True}, {"screen": "summary"}, {"screen": "xp"},
                            {"screen": "match_start"}, {"screen": "eliminated"}, {"season_importing": True},
                            {"screen": "lobby"}):
                watcher.update(frame, now, **blocked)
            out["对局、结算、赛季录入、已认出大厅时不进入开箱识别"] = read.call_count == 0 and not watcher.active
        watcher.update(BLACK, now)
        out["记录程序的开箱观察器不在空白画面加载 OCR"] = engine.loads == 0

        watcher.counter._chaining_single = True
        with patch.object(watcher.detector, "read", return_value=Screen("other")) as hinted_read:
            watcher.update(frame, now)
        out["观察器在单包连开态向视觉检测传入 single_hint"] = (
            hinted_read.call_args.kwargs == {"single_hint": True})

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

    reconcile_log = folder / "reconcile-packs.log"
    with closing(storage.connect(":memory:")) as conn:
        watcher = PackWatcher(None, conn, folder=folder, log_path=reconcile_log)
        watcher.receipt_info = now, "测试账号", None
        watcher._save(Batch(now.timestamp(), 2, "稀有", "强闭环", "single"), None, None)
        watcher._save(Batch(now.timestamp(), 2, "稀有", "弱闭环", "single", pending=True), None, None)
        rows = conn.execute("SELECT quantity, status FROM pack_batches ORDER BY batch_id").fetchall()
    reconcile_text = reconcile_log.read_text(encoding="utf-8")
    out["单包核账多包记录按确认状态写清数量、状态与无截图凭证"] = (
        [tuple(row) for row in rows] == [(2, "confirmed"), (2, "pending")]
        and "已记账：+2 稀有（单包，已确认，凭证：无截图）" in reconcile_text
        and "待核对：+2 稀有（单包）— 弱闭环（凭证：无截图）" in reconcile_text)

    with closing(storage.connect(":memory:")) as conn:
        watcher = PackWatcher(None, conn, folder=folder, log_path=reconcile_log)
        first = Screen("single", remaining=5, single_label="APEX组合包")
        last = Screen("single", remaining=2, single_label="APEX组合包")
        pages = (Screen("chooser", 1, "稀有"), Screen("other"), first, first, Screen("other"), last, last)
        with patch.object(watcher.detector, "read", side_effect=pages):
            for tick in (0, .1, .5, .7, 1, 19, 19.2):
                watcher.update(frame, now + timedelta(seconds=tick), player_name="测试账号", account_id=101, tick=tick)
        insert = pack_storage.insert_pack_batch

        def fail_current(conn, quantity, *args, **kwargs):
            if quantity == 1:
                raise sqlite3.OperationalError("database is locked")
            return insert(conn, quantity, *args, **kwargs)

        with patch.object(pack_storage, "insert_pack_batch", side_effect=fail_current):
            watcher.finish(now + timedelta(seconds=20))
        retry = watcher.receipt_info == (now + timedelta(seconds=19.2), "测试账号", 101)
        watcher.finish(now + timedelta(seconds=21))
        rows = conn.execute(
            "SELECT quantity, recorded_at, player_name, account_id FROM pack_batches ORDER BY batch_id"
        ).fetchall()
        out["库存补记与当前包共用账号和时间，当前包重试不重复补记且提交后清空账号"] = (
            retry and watcher.receipt_info is None and len(rows) == 3
            and [tuple(row) for row in rows[1:]] == [
                (n, "2026-12-02 20:00:19", "测试账号", 101) for n in (2, 1)]
            and "库存核账：" in reconcile_log.read_text(encoding="utf-8"))

    screens = {"选择": Screen("chooser", 1, "稀有"), "动画": Screen("other"), "奖励": Screen("single")}
    for heirloom in (False, True):
        screens["奖励"] = Screen("single", heirloom=heirloom)
        log_path = paths.LOG_DIR / "packs.log"
        log_path.unlink(missing_ok=True)
        with patch.object(PackScreenDetector, "read", side_effect=lambda _, **kw: screens[FakeCamera.showing]):
            _, sleeps, log = run_collect(["选择", "动画", "奖励", "奖励"], lambda _: BLACK)
        with closing(storage.connect(fake_game.last_db)) as conn:
            row = pack_storage.get_pack_batch(conn, 1)
        pack_log = log_path.read_text(encoding="utf-8")
        out[f"采集主循环回放（碎片={heirloom}）按画面切换间隔，开箱日志只写 packs.log"] = (
            sleeps == [("选择", 0.067), ("动画", 0.16), ("奖励", 0.16), ("奖励", 0.16)]
            and row is not None and (row["quantity"], row["heirloom"]) == (1, int(heirloom))
            and pack_log.count("已记账：+1 稀有") == 1
            and pack_log.count("开出传家宝碎片，保底进度已重置") == int(heirloom)
            # 主日志允许保留 live_collect 的当前状态行（如“局外｜开箱选择页”），但开箱流水明细只进 packs.log。
            and not any(word in line for line in log for word in ("传家宝", "已记账", "识别到单包奖励页")))

    with patch.object(PackScreenDetector, "read", side_effect=lambda _, **kw: screens[FakeCamera.showing]) as read:
        run_collect(["选择", "动画", "奖励", "缓存"], lambda name: None if name == "缓存" else BLACK)
    with closing(storage.connect(fake_game.last_db)) as conn:
        out["沿用一次缓存奖励图不会满足两张新帧的核对条件"] = (
            read.call_count == 3 and pack_storage.get_pack_batch(conn, 1) is None)


    # 保存异常时也只写 packs.log。
    err_log = folder / "err-packs.log"
    main_logs = evo_log_list()
    with closing(storage.connect(":memory:")) as conn:
        watcher = PackWatcher(None, conn, log_path=err_log)
        with patch.object(watcher.counter, "finish", side_effect=OSError("磁盘只读")):
            watcher.finish(now)
    out["保存开箱记录异常也只写 packs.log，不向主日志发送开箱行"] = (
        "保存开箱记录失败：磁盘只读" in err_log.read_text(encoding="utf-8") and not main_logs)

    # 短暂切换非大厅 screen 保留锁存防止重复记账 返回大厅与进入对局时清零锁存
    with closing(storage.connect(":memory:")) as conn:
        watcher = PackWatcher(None, conn, folder=folder / "latch-watcher", log_path=folder / "latch.log")
        with patch.object(watcher.detector, "read", side_effect=(
            Screen("chooser", 1, "稀有"), Screen("other"), Screen("single"), Screen("single"), Screen("single"),
        )):
            for i, dt in enumerate((0.0, 0.1, 0.5, 0.7, 1.5)):
                watcher.update(frame + i * 16, now + timedelta(seconds=dt), tick=dt)
        watcher.update(frame, now + timedelta(seconds=1.6), screen="summary", tick=1.6)
        kept_on_summary = watcher.counter.latched == "single"
        with patch.object(watcher.detector, "read", side_effect=(Screen("single"), Screen("single"))):
            watcher.update(frame, now + timedelta(seconds=1.8), tick=1.8)
            watcher.update(frame, now + timedelta(seconds=2.0), tick=2.0)
        no_dup_after_summary = watcher.saved == 1
        # 离开奖励页待机使 active 降为 False 后 进入对局仍清零锁存
        with patch.object(watcher.detector, "read", return_value=Screen("outside")):
            watcher.update(frame, now + timedelta(seconds=2.2), tick=2.2)
        watcher.update(frame, now + timedelta(seconds=2.4), in_match=True, tick=2.4)
        cleared_on_match = watcher.counter.latched is None
        with patch.object(watcher.detector, "read", side_effect=(Screen("batch"), Screen("batch"), Screen("outside"))):
            watcher.update(frame, now + timedelta(seconds=3.0), tick=3.0)
            watcher.update(frame, now + timedelta(seconds=3.2), tick=3.2)
            watcher.update(frame, now + timedelta(seconds=3.4), tick=3.4)
        watcher.update(frame, now + timedelta(seconds=3.6), screen="lobby", tick=3.6)
        cleared_on_lobby = watcher.counter.latched is None and watcher.saved == 2
    out["短暂切屏保留锁存防同页重复记账，返回大厅与进入对局清零锁存"] = (
        kept_on_summary and no_dup_after_summary and cleared_on_match and cleared_on_lobby)


def cold_reward_checks(out, folder):
    now = datetime(2026, 12, 2, 20, 0)
    frame = BLACK[::4, ::4].copy()
    with closing(storage.connect(":memory:")) as conn:
        log_path = folder / "cold-packs.log"
        with patch.object(pack_watcher, "datetime") as clock:
            clock.now.return_value = now
            watcher = PackWatcher(None, conn, folder=folder, log_path=log_path)
        pages = (Screen("batch"), Screen("batch"), Screen("other"), Screen("batch"),
                 Screen("chooser", 1, "稀有"), Screen("other"), Screen("single"), Screen("single"))
        with patch.object(watcher.detector, "read", side_effect=pages):
            for i in range(len(pages)):
                watcher.update(frame, now + timedelta(seconds=i / 10), tick=i / 10)
        watcher.finish(now + timedelta(seconds=1))
        log = log_path.read_text(encoding="utf-8")
        rows = conn.execute("SELECT quantity, status FROM pack_batches ORDER BY batch_id").fetchall()
        out["冷启动撞见奖励页只提示一次未进入选择页，原有待核对与确认门槛继续生效"] = (
            log.count("本次采集尚未进入选择页") == 1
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
    logs = evo_log_list()

    def observe(watcher, at, page, level=0):
        with patch.object(watcher.detector, "read", return_value=page):
            watcher.update(frame + level, now + timedelta(seconds=at), tick=at)

    def save_normal_reward(watcher, start=0):
        for at, page in ((0, chooser), (.16, animation), (1.00, reward), (1.20, reward), (1.80, reward)):
            observe(watcher, start + at, page, 32)

    with closing(storage.connect(":memory:")) as conn:
        watcher = PackWatcher(None, conn, log_path=folder / "cold-single.log")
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
        watcher = PackWatcher(None, conn, log_path=log_path)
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
            watcher = PackWatcher(None, conn, log_path=log_path)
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
         patch.object(pack_watcher.time, "monotonic", side_effect=[100.0, 100.345]), \
         patch.object(Path, "replace", lock_active):
        pack_watcher._append_pack_log(log_path, now, "当前消息1")
        pack_watcher._append_pack_log(log_path, later, "当前消息2")
    out["Windows 锁住活动日志轮转时仍追加当前消息且不误删旧归档（含毫秒时间戳）"] = (
        log_path.read_text(encoding="utf-8").splitlines() == [
            "原日志",
            "[100.000 2026-12-02 20:00:00.000] [I|pack_watcher] 当前消息1",
            "[100.345 2026-12-02 20:00:00.345] [I|pack_watcher] 当前消息2",
        ]
        and all(log_path.with_name(f"{log_path.name}.{idx}").read_text(encoding="utf-8") == f"旧归档{idx}\n"
                for idx in (1, 2, 3)))

    with patch.object(pack_watcher, "PACK_LOG_MAX_BYTES", 1), \
         patch.object(pack_watcher.time, "monotonic", return_value=101.0):
        pack_watcher._append_pack_log(log_path, later, "轮转后消息")
    out["活动日志解锁后按顺序轮转，保留最近三份归档"] = (
        log_path.read_text(encoding="utf-8").splitlines() == [
            "[101.000 2026-12-02 20:00:00.345] [I|pack_watcher] 轮转后消息",
        ]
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
        watcher = PackWatcher(None, conn, folder=folder / "resolve-first-shots", log_path=first_log)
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
            and "[W|pack_watcher] 解析开箱账号失败：database is locked" in log_text)

    # 次批账号解析失败不串号 不沿用上一批的 account_id 玩家名或时间戳
    second_log = folder / "resolve-second-packs.log"
    with closing(storage.connect(folder / "resolve-second.db")) as conn:
        watcher = PackWatcher(None, conn, folder=folder / "resolve-second-shots", log_path=second_log)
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


def icon_chain_checks(out):
    base = Screen("single", remaining=5, single_label="活动组合包", icon_pack_type="史诗", icon_pity=True)
    event = replace(base, icon_pack_type="哥斯拉", icon_pity=False)
    unclear = replace(base, icon_pack_type=None, icon_pity=None, icon_ambiguous=True)
    animation = Screen("other")

    def latch(first):
        counter = PackCounter(load_packs_config())
        counter.observe(first, 0)
        counter.observe(first, .2)
        return counter

    def resume(counter, after):
        counter.observe(animation, 1)
        counter.observe(after, 12)
        return counter.observe(after, 12.2)

    for later in (event, replace(event, icon_pack_type=None), unclear):
        counter = latch(base)
        counter.observe(later, .4)
        counter.observe(base, .6)
        counter.observe(base, .8)
        revoked = (counter.latched_icon_ambiguous and counter.latched_icon_type is None
                   and counter.latched_icon_pity is None)
        item = resume(counter, replace(base, remaining=3))
        title = later.icon_pack_type or ("歧义" if later.icon_ambiguous else "无名称非保底")
        out[f"锁存后同页出现{title}图标，不能重新自动确认或补记"] = (
            revoked and item.pending and counter.last_reconciled.pending and not counter.latched_icon_ambiguous)

    counter = latch(event)
    counter.observe(replace(base, single_label="传说级组合包", icon_pack_type=None, icon_pity=None), .4)
    counter.observe(event, .6)
    replaced = counter.latched_icon_type is None and counter.latched_label == "传说级组合包"
    item = resume(counter, replace(event, remaining=4))
    out["锁存后明确 OCR 覆盖图标，后续泛称不撤销文字"] = replaced and not item.pending and item.pack_type == "传说"

    for pity in (False, None):
        wrong = replace(base, icon_pity=pity)
        counter = latch(wrong)
        item = resume(counter, replace(wrong, remaining=3))
        chooser = replace(wrong, page="chooser", pack_type="活动组合包")
        out[f"图标史诗与保底值 {pity} 不符，选择、连开和补记均不自动确认"] = (
            item.pending and counter.last_reconciled.pending
            and counter._clear_pack_type(chooser) == UNKNOWN)

    for after in (event, replace(base, icon_pack_type="传说"), unclear,
                  replace(base, icon_pack_type=None, icon_pity=None)):
        counter = latch(base)
        item = resume(counter, replace(after, remaining=3))
        extra = counter.last_reconciled
        out[f"相同泛称转为{after.icon_pack_type or ('歧义' if after.icon_ambiguous else '缺失')}图标不自动补包"] = (
            item.pack_type == "史诗" and not item.pending and (extra is None or extra.pending))
    counter = latch(base)
    resume(counter, replace(base, remaining=3))
    extra = counter.last_reconciled
    out["泛称下两页同一明确品质图标仍可核账"] = extra and not extra.pending and extra.pack_type == "史诗"


def receipt_outside_transaction_checks(out, folder):
    now = datetime(2026, 12, 2, 20, 0)
    frame = BLACK[::16, ::16].copy()

    # 记账保存路径 真实 save_receipt_webp 必须在 SQLite 写事务之外执行
    save_shots_dir = folder / "tx-save-shots"
    save_log = folder / "tx-save-packs.log"
    save_in_tx = []
    with closing(storage.connect(folder / "tx-save.db")) as conn:
        watcher = PackWatcher(None, conn, folder=save_shots_dir, log_path=save_log)

        def spy_save(img, target=None, *args, **kwargs):
            save_in_tx.append(conn.in_transaction)
            return save_receipt_webp(img, target, *args, **kwargs)

        pages = (Screen("chooser", 1, "稀有"), Screen("other"), Screen("single"), Screen("single"))
        with patch.object(pack_watcher, "save_receipt_webp", side_effect=spy_save), \
             patch.object(watcher.detector, "read", side_effect=pages):
            for i in range(4):
                watcher.update(frame + i * 24, now + timedelta(seconds=i * 0.2), player_name="TxPlayer", tick=i * 0.2)
            watcher.finish(now + timedelta(seconds=1.0))
        row = pack_storage.get_pack_batch(conn, 1)
        shots = [paths.data_absolute(row[key]) for key in ("qty_shot", "reward_shot")] if row else []
        log_text = save_log.read_text(encoding="utf-8") if save_log.is_file() else ""
        out["记账写入凭证时不在 SQLite 写事务内，落盘文件、数据库字段与日志不变"] = (
            save_in_tx == [False, False]
            and not conn.in_transaction
            and row is not None
            and (row["quantity"], row["pack_type"], row["status"], row["player_name"]) == (1, "稀有", "confirmed", "TxPlayer")
            and len(shots) == 2 and shots[0] != shots[1]
            and all(p.parent == save_shots_dir and p.is_file() and p.read_bytes()[8:12] == b"WEBP" for p in shots)
            and "已记账：+1 稀有（单包，已确认，凭证：数量图+奖励图）" in log_text)

    # 晚到碎片补记路径 真实 save_receipt_webp 必须在 SQLite 写事务之外执行
    heirloom_shots_dir = folder / "tx-heirloom-shots"
    heirloom_log = folder / "tx-heirloom-packs.log"
    heirloom_in_tx = []
    with closing(storage.connect(folder / "tx-heirloom.db")) as conn:
        watcher = PackWatcher(None, conn, folder=heirloom_shots_dir, log_path=heirloom_log)
        normal_seq = (
            (0.0, Screen("chooser", 1, "稀有")),
            (0.16, Screen("other")),
            (1.00, Screen("single")),
            (1.20, Screen("single")),
            (1.80, Screen("single")),
        )
        for at, page in normal_seq:
            with patch.object(watcher.detector, "read", return_value=page):
                watcher.update(frame + 32, now + timedelta(seconds=at), tick=at)
        before = pack_storage.get_pack_batch(conn, 1)

        def spy_heirloom(img, target=None, *args, **kwargs):
            heirloom_in_tx.append(conn.in_transaction)
            return save_receipt_webp(img, target, *args, **kwargs)

        with patch.object(pack_watcher, "save_receipt_webp", side_effect=spy_heirloom), \
             patch.object(watcher.detector, "read", return_value=Screen("single", heirloom=True)):
            watcher.update(frame + 128, now + timedelta(seconds=2.00), tick=2.00)
        after = pack_storage.get_pack_batch(conn, 1)
        shot = paths.data_absolute(after["reward_shot"]) if after and after["reward_shot"] else None
        log_text = heirloom_log.read_text(encoding="utf-8") if heirloom_log.is_file() else ""
        out["晚到碎片补记写入凭证时不在 SQLite 写事务内，落盘文件、数据库字段与日志不变"] = (
            heirloom_in_tx == [False]
            and not conn.in_transaction
            and before is not None and before["heirloom"] == 0
            and after is not None and after["heirloom"] == 1
            and after["reward_shot"] != before["reward_shot"]
            and after["reward_shot"] == save_receipt_webp(frame + 128, heirloom_shots_dir)
            and shot is not None and shot.parent == heirloom_shots_dir and shot.read_bytes()[8:12] == b"WEBP"
            and "开出传家宝碎片，保底进度已重置" in log_text)


def hdr_watcher_checks(out, folder):
    frame = BLACK[:1440, :2560].copy()
    now = datetime(2026, 12, 31, 13, 25, 0)
    state = {"hdr": "on", "tick": 0.0}
    calls = []

    def hdr_provider():
        calls.append(state["tick"])
        return state["hdr"]

    log_path = folder / "hdr-packs.log"
    with closing(storage.connect(folder / "hdr.db")) as conn:
        watcher = PackWatcher(
            None, conn, folder=folder / "hdr-shots", log_path=log_path,
            hdr_provider=hdr_provider, clock=lambda: state["tick"],
        )
        for at, page in (
            (0.0, Screen("chooser", None, UNKNOWN)),
            (0.2, Screen("other")),
            (1.0, Screen("batch")),
            (1.2, Screen("batch")),
        ):
            state["tick"] = at
            with patch.object(watcher.detector, "read", return_value=page):
                watcher.update(frame, now + timedelta(seconds=at), player_name="P1", account_id=1, tick=at)
        watcher.finish(now + timedelta(seconds=1.5))
        first_batch = pack_storage.get_pack_batch(conn, 1)

        state["hdr"] = "off"
        state["tick"] = 5.0
        for at, page in ((5.0, Screen("chooser", None, UNKNOWN)), (5.2, Screen("other")),
                         (6.0, Screen("batch")), (6.2, Screen("batch"))):
            state["tick"] = at
            with patch.object(watcher.detector, "read", return_value=page):
                watcher.update(frame, now + timedelta(seconds=at), player_name="P1", account_id=1, tick=at)
        watcher.finish(now + timedelta(seconds=6.5))
        second_batch = pack_storage.get_pack_batch(conn, 2)

    log_text = log_path.read_text(encoding="utf-8")
    out["HDR 开启时 packs.log 标明 HDR 开、待核对文案附带紧凑 HDR 说明，关闭后恢复正常且走缓存"] = (
        "｜HDR 开" in log_text
        and "Windows HDR 已开启｜截屏易过曝" in log_text
        and "进入选择页（暂未读到数量，箱型 未识别类型，画面 2560×1440）｜HDR 开" in log_text
        and first_batch is not None and "Windows HDR 已开启" in (first_batch["reason"] or "")
        and "Windows HDR 已关闭" in log_text
        and "进入选择页（暂未读到数量，箱型 未识别类型，画面 2560×1440）｜HDR 关" in log_text
        and second_batch is not None and "Windows HDR" not in (second_batch["reason"] or "")
        and len(calls) <= 4
    )

    unk_log = folder / "hdr-unk-packs.log"
    with closing(storage.connect(folder / "hdr-unk.db")) as conn:
        watcher = PackWatcher(
            None, conn, folder=folder / "hdr-unk-shots", log_path=unk_log,
            hdr_provider=lambda: (_ for _ in ()).throw(OSError("boom")),
        )
        with patch.object(watcher.detector, "read", return_value=Screen("chooser", None, UNKNOWN)):
            watcher.update(frame, now, tick=0.0)
    unk_text = unk_log.read_text(encoding="utf-8")
    out["HDR 读取异常时降级为未知（不误判为关，不中断开箱采集）"] = (
        "｜HDR 未知" in unk_text and "｜HDR 关" not in unk_text and "Windows HDR 已开启" not in unk_text
    )


def main():
    print("开箱状态机、采集桥接和日志")
    out = {}
    folder = paths.DATA_DIR / "pack-counter-tests"
    folder.mkdir()
    counter_checks(out)
    single_rearm_checks(out)
    single_bundle_checks(out)
    icon_chain_checks(out)
    single_hint_checks(out)
    watcher_checks(out, folder)
    cold_reward_checks(out, folder)
    late_heirloom_checks(out, folder)
    pack_log_rotation_checks(out, folder)
    account_resolve_error_checks(out, folder)
    receipt_outside_transaction_checks(out, folder)
    hdr_watcher_checks(out, folder)
    return report(out)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
