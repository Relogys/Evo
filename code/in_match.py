"""对局中（开局画面之后、结算画面之前）：认自己和队友，记下自己的状态，连续保存右上角，一局结束时交给 PostMatch。

规则见 docs/对局全流程图.md 第 4–6 步。每张截图调用一次 update(画面, 截图, 时间)：
- 先排除观战，再认左下角自己的传奇 = 这一张是自己的界面（见 hud.py）。只在这种截图上：
  - 认自己的传奇：同一个传奇认出 2 次算数（之前在靶场里认出的不算，开局画面会清掉）
  - 认两名队友的传奇（同样 2 次算数，一局只认一次）；名字那一条裁下来先留着（认出传奇 MATE_NAME_DELAY 秒以后才裁：
    第 31 赛季起名字是逐字出来的动画；留 3 块，结束时都读，取读到最多的、一样多取长的；一块都没等到才用之前裁的）
  - 还不知道自己的玩家名时，把头像旁边的名字裁下来先留着（最多 max_hud_reads 块）
  - 右上角那一块存在内存里：内容变了才存，只留最近的 keep 块（一局结束时每块要读约 0.2 秒）
  - 自己那一行变红 = 倒地；看到"观战"标签 = 成盒；成盒后又看到自己的界面 = 被复活
  - 没倒地时看右下角手上那把武器（weapons.py：图标变了才和参照图比），记下每一段拿在手上的时间（2026-10-24）
- 交火时一律不用识别引擎（原则 3）。一局结束（淘汰画面、冠军横幅、总结页、经验值页、返回大厅按钮、回到大厅、下一局开局、停止记录）
  以后才读：右上角从最新的一块往回读，每一项取最后一次读到的值；击杀、助攻、老板分、伤害从没显示过就是 0
  （前提是这几块确实是右上角：剩余小队数或 RP 至少读到过一次，否则全部当作没读到）
- 在结算画面上结束的，先记下结束了，等回到大厅、下一局开局、停止记录时才读（都没认出来时，等下一局看到自己的界面，
  那时也让 PostMatch 马上把上一局存下，2026-12-05；
  2026-10-27 用户决定"停在总结页时只读总结页"：
  笔记本上读右上角要 3–7 秒，这期间看不到总结页，玩家常常没等读完就离开了；存下的几块在内存里，晚点读结果一样）
- 对局中截图加快到每 match_interval 秒一张（config/hud.json，2026-10-18 用户决定先用 0.3 秒测 CPU）：
  从开局画面或看到自己的界面起，到结算画面或回到大厅为止（active）
"""

from collections import deque
from datetime import timedelta

import modes
from hud import TOP_FIELDS, TOP_LABELS
from post_match import HUD_STALE_SECONDS
from storage import name_key
from weapons import WeaponDetector, WeaponTimer

END_SCREENS = ("eliminated", "champion", "summary", "xp", "squad_out")  # 这一局打完了（squad_out：右下角"返回大厅"）
ZERO_IF_HIDDEN = ("kills", "assists", "participation", "damage")  # 右上角没显示 = 0
STATE_ALIVE, STATE_KNOCKED, STATE_DEAD = "存活", "倒地", "成盒"
SAME_MATCH_SECONDS = 180  # 看到自己的界面以后这么久之内又出现开局画面（横幅闪回来），还是同一局
# 认出队友的传奇以后过这么久才裁名字：第 31 赛季起左下角队友的名字是逐字出来的动画，刚出现时每 0.3 秒一张
# 会截到前半截（2026-11-04 测试员 16:9 的日志："trigger"记成"trigg"，太短的和总结页对不上，队友的传奇就丢了）
MATE_NAME_DELAY = 2.0
MATE_NAME_STEP = 5.0  # 队友延迟名字切片最小采样间隔秒数 分散到跨多秒窗口避免短时遮挡全空
AFTER_END_SECONDS = 60  # 结算以后这么久之内又看到自己的界面（拿冠军后还能跑几秒），不算新的一局
FALSE_END_RECOVER_SECONDS = 15  # 伪结算后这么久之内连续看到自己存活界面则撤销误判
FALSE_END_RECOVER_FRAMES = 3  # 撤销伪结算所需的连续存活帧数
KNOCK_CONFIRM_FRAMES = 2  # 存活与倒地互切需连续同判帧数 过滤单帧受击红闪
SHORT_KNOCK_SECONDS = 3.0  # 倒地后不足此秒数即起身按异常短时抖动计数
KNOCK_FLAP_WINDOW = 180.0  # 统计异常短时倒地抖动的滚动窗口秒数
KNOCK_FLAP_LIMIT = 3  # 窗口内短时倒地起身达此次数即告警并折叠后续抖动日志
MATE_INITIAL_PROBES = 10  # 空队友槽位开局维持原采样频率的连续探测次数
MATE_BACKOFF_STEPS = (1.0, 2.0, 4.0, 8.0, 15.0, 30.0)  # 空队友槽位持续未命中后的退避间隔秒数
BADGE_INITIAL_PROBES = 5  # 模式圆标开局维持 1 秒间隔的连续探测次数
BADGE_BACKOFF_STEPS = (2.0, 4.0, 8.0, 16.0, 30.0, 60.0)  # 模式圆标持续未命中后的退避间隔秒数 收敛后每 60 秒低频巡检


class InMatchWatcher:
    VOTES = 2  # 同一个传奇认出这么多次才算数

    def __init__(self, hud, post, log, name_cfg, save=None, keep_all=lambda: False, weapons=None,
                 before_hand_over=None, before_next_match=None):
        """save(截图, 文件名)：存一张截图（记录程序的截图文件夹）；keep_all()：现在是不是"保留全部截图"。
        保留全部截图时（用源码运行时永远是），一局结束时存下最后一张自己的界面（hud_时间_last.png），用来校准对局中的区域。
        weapons：武器识别（weapons.WeaponDetector，不给就新建一个：读 config/weapons.json 和参照图）。
        before_hand_over()：把数据交给 PostMatch 之前先调用（记录程序用它读总结页上先留着的队友，好和对局中认出的对上）。
        before_next_match()：确认前一局结束、下一局启用前调用，用于清理或校准上一局的 HUD 缓冲。"""
        self.hud, self.post, self.log = hud, post, log
        self.before_hand_over = before_hand_over
        self.before_next_match = before_next_match
        self.weapons = WeaponTimer(weapons or WeaponDetector())
        self.save, self.keep_all = save, keep_all
        self.last_frame = None  # 保留全部截图时：最近一张右上角有变化的自己的界面（整张）
        self.name_place = name_cfg["places"]["hud"]  # 头像旁边的名字（roi、anchor）
        self.max_names = name_cfg["max_hud_reads"]
        top = hud.cfg["top_right"]
        self.keep = top["keep"]
        self.checks = 0  # 看了几次左下角（统计用）
        self.name_reads = 0  # 一局结束时读了几次自己的名字（统计用）
        self.top_reads = 0  # 一局结束时读了几块右上角（统计用）
        self.skip_highlight_frame = False  # 采集循环逐帧设置，跳过缓存帧、黑帧和未确认的结束画面
        self.saw_game = False  # 这一张上认出了自己的界面或观战（记录程序看"很久没看到游戏"用，见 live_collect.NoGameWatch）
        self.active = False  # 正在对局中：截图加快
        self._reset(saw_start=False)

    def _reset(self, saw_start):
        self.saw_start = saw_start  # 这一局看到了开局画面（靶场没有开局画面）
        self.started = None  # 这一局第一次看到自己界面的时间
        self.state = None  # 存活 / 倒地 / 成盒
        self.state_at = None  # 当前状态起始时刻
        self._pending_state = None  # 待确认切换的存活或倒地目标状态
        self._pending_frames = 0  # 目标状态已连续命中帧数
        self._knocks = 0  # 本局倒地次数统计
        self._short_knocks = 0  # 本局短时倒地起身抖动次数
        self._revives = 0  # 本局复活次数统计
        self._short_knock_times = []  # 滚动窗口内短时倒地起身时刻
        self._knock_muted = False  # 倒地抖动告警后本局折叠后续存活与倒地刷屏
        self._knock_suppressed = 0  # 告警后被折叠的存活与倒地日志条数
        self.dead_at = None  # 成盒的时间（被复活后清掉）
        self.spectator_view = False  # 录像只用它排除观战，不据此补记成盒或开始对局
        self.spectated = {}  # 成盒以后观战的人用的传奇（编号 → 次数）：是队友 = 队友还活着；不是 = 自己是最后一个
        self.votes, self.legend = {}, None
        self.mate_votes = [{}, {}]
        self.mates = [None, None]  # 两名队友的传奇（编号）
        self.mate_names = [[], []]  # 两名队友的名字那一条（最多 3 块）
        self.mate_seen = [None, None]  # 每个队友位置第一次认出传奇的时间：过了 MATE_NAME_DELAY 秒才裁名字
        self.mate_name_at = [None, None]  # 各队友槽位最近一次写入 mate_names 时刻
        self.mate_early = [[], []]  # 那之前裁的（最多 3 块）：没等到就结束了（刚认出队友就退出）才用
        self.mate_misses = [0, 0]  # 各队友槽位连续未命中次数
        self.mate_next_at = [None, None]  # 各队友槽位下次允许探测时刻
        self.own_names = []  # 自己的名字那一条
        self.tops = deque(maxlen=self.keep)  # 右上角
        self._hud_replay = None  # 校准后的末帧读数，交局时补齐缺项
        self.badge_checked_at = None
        self.badge_next_at = None  # 模式圆标下次允许检查时刻
        self.badge_misses = 0  # 模式圆标连续未命中次数
        self.badge_mode = None
        self.badge_votes = 0
        self.ranked_rp_seen = False
        self.weapons.reset()  # 每一段拿在手上的武器
        self.last_frame = None
        self.dead_frame = None
        self.done = False  # 这一局已经结束了
        self.done_at = None
        self.ending = None  # 怎么结束的（见 _END_TEXT）；还没读、没交给 PostMatch 时才有
        self._recover_frames = 0

    @property
    def pending(self):
        return self.started is not None and not self.done

    def update(self, screen, frame, now, *, player_view=None):
        """复用同帧的（本人传奇，观战标签）。None 表示还没查，(None, False) 表示都没认出。"""
        self.saw_game = False
        if screen == "match_start":
            self._pending_state, self._pending_frames, self._recover_frames = None, 0, 0
            # 新的一局：上一局已经交完；或者手上的数据不是这一局的（靶场里的、自己已经成盒、看到自己的界面已经很久）。
            # 刚看到自己的界面、横幅又闪回来（同一局的跳伞阶段）不算
            if self.done or (self.pending and (not self.saw_start or self.dead_at is not None
                                                or (now - self.started).total_seconds() > SAME_MATCH_SECONDS)):
                if self.pending:
                    self._end(now, "next")
                self._hand_over(now)
                if self.before_next_match is not None:
                    self.before_next_match()
                self._reset(saw_start=True)
                self.post.on_legend(None, now)
            # 整局没认出头像时没有 pending，直排下一局也要放开上一局的观战限制。
            if not self.pending:
                self.spectator_view = False
            self.saw_start = self.active = True
            return
        if screen in END_SCREENS or screen == "lobby":
            self._recover_frames = 0
            if self.pending:
                self._end(now, screen)
            stale_end = (
                self.done and self.ending is not None and self.done_at is not None
                and (now - self.done_at).total_seconds() > HUD_STALE_SECONDS
            )
            if screen == "lobby" or stale_end:
                self._hand_over(now)
            if stale_end and screen != "lobby":
                # 此处有意为之 仅在旧局超窗交接后推进 done_at 避免新局结算页期间偶发误认 HUD 立即触发 finish
                self.done_at = now
            if not self.done:
                # 未进局即离开开局阶段时清零开局标记 避免后续靶场误判为正式对局
                self.saw_start = False
            self.active = self.spectator_view = False
            return
        if screen is not None:
            self._pending_state, self._pending_frames, self._recover_frames = None, 0, 0
            return
        self.checks += 1
        # 此处有意为之 复用采集循环同帧结果避免双查 始终保持全量 min_margin 比对
        own, spectating = self.hud.player_view(frame) if player_view is None else player_view
        if own is None:
            self._pending_state, self._pending_frames, self._recover_frames = None, 0, 0
            if self.active and spectating:
                self.spectator_view = True
            if self.pending and spectating:
                self.saw_game = True
                if self.dead_at is None:
                    self.dead_at = now
                    self._set_state(STATE_DEAD, now)
                    if self.save is not None and self.keep_all():
                        self.dead_frame = frame.copy(), now
                watched = self.hud.spectated_legend(frame)
                if watched is not None:
                    self.spectated[watched] = self.spectated.get(watched, 0) + 1
            return
        self.spectator_view = False
        self.saw_game = True
        if self.done:  # 结算之后又看到了自己的界面：过了一会儿才算新的一局（没认出开局画面）
            elapsed = (now - self.done_at).total_seconds()
            if elapsed <= AFTER_END_SECONDS:
                can_recover = (
                    self.ending in ("squad_out", "eliminated")
                    and elapsed <= FALSE_END_RECOVER_SECONDS
                    and getattr(self.post, "match_id", None) is None
                    and getattr(self.post, "xp", None) is None
                    and getattr(self.post, "champion", None) is None
                )
                if can_recover:
                    self._recover_frames += 1
                    if self._recover_frames >= FALSE_END_RECOVER_FRAMES:
                        prev_ending, prev_done_at = self.ending, self.done_at
                        self.done, self.done_at, self.ending = False, None, None
                        self._recover_frames = 0
                        self.active = True
                        if (getattr(self.post, "hud_end", None) is not None
                                and getattr(self.post, "match_id", None) is None):
                            self.post.hud_end = None
                        elim = getattr(self.post, "elim", None)
                        if (prev_ending == "eliminated" and elim is not None and prev_done_at is not None
                                and prev_done_at - timedelta(seconds=2) <= elim[2] <= now):
                            self.post.elim = None
                        self.log(f"[{now:%H:%M:%S}] 对局中：连续看到自己界面，撤销误判的对局结束，恢复记录")
                    else:
                        return
                else:
                    self._recover_frames = 0
                    return
            else:
                self._recover_frames = 0
                self._hand_over(now)
                # 上一局到这里彻底结束：马上存下，不等回大厅、下一局开局画面（打完直接进下一局时这两个可能都没认出，以前要等到
                # 这一局也打完才存，中间电脑重启、Evo 被关就丢了：2026-12-05 群友日志，见 docs/对局全流程图.md 第 6 步）
                self.post.finish()
                if self.before_next_match is not None:
                    self.before_next_match()
                self._reset(saw_start=False)
                self.post.on_legend(None, now)
        if self.started is None:
            # 战绩和录像共用本局开局横幅对应的区域。没看到开局时不继承上一局。
            self.hud.match_mode = getattr(self.post, "info", {}).get("mode") if self.saw_start else None
            self.started = now
            self.log(f"[{now:%H:%M:%S}] 对局中：看到自己的界面，开始记录右上角")
        self.active = True
        checked_weapon = self.hud.knocked(frame)
        if checked_weapon:
            target = STATE_ALIVE if self.weapons.holding(frame) else STATE_KNOCKED
        else:
            target = STATE_ALIVE
        if self.dead_at is not None:
            self.dead_at, self.spectated = None, {}
            self._pending_state, self._pending_frames = None, 0
            self._revives += 1
            if target == STATE_KNOCKED:
                self._knocks += 1
            self.state, self.state_at = target, now
            self.log(f"[{now:%H:%M:%S}] 对局中：成盒 → {target}（被复活了，继续记录）")
        elif self.state in (STATE_ALIVE, STATE_KNOCKED) and target != self.state:
            # 此处有意为之 仅对存活与倒地互切要求连续帧确认 首帧立判且成盒复活不延迟
            if self._pending_state == target:
                self._pending_frames += 1
            else:
                self._pending_state, self._pending_frames = target, 1
            if self._pending_frames >= KNOCK_CONFIRM_FRAMES:
                self._pending_state, self._pending_frames = None, 0
                self._set_state(target, now)
        else:
            self._pending_state, self._pending_frames = None, 0
            self._set_state(target, now)
        if self.state == STATE_ALIVE:  # 倒地时拿不了武器
            self.weapons.update(frame, now, checked=checked_weapon)
        self._vote_own(own, now)
        self._vote_mates(frame, now)
        if self.badge_votes < self.VOTES and (self.badge_next_at is None or now >= self.badge_next_at):
            self.badge_checked_at = now
            mode = self.hud.mode_badge(frame)
            if mode is None:
                self.badge_votes = 0
                self.badge_mode = None
                self.badge_misses += 1
                if self.badge_misses < BADGE_INITIAL_PROBES:
                    delay = 1.0
                else:
                    step = min(self.badge_misses - BADGE_INITIAL_PROBES, len(BADGE_BACKOFF_STEPS) - 1)
                    delay = BADGE_BACKOFF_STEPS[step]
                self.badge_next_at = now + timedelta(seconds=delay)
            else:
                self.badge_votes = self.badge_votes + 1 if mode == self.badge_mode else 1
                self.badge_mode = mode
                self.badge_misses = 0
                self.badge_next_at = now + timedelta(seconds=1.0)
        if self.post.player_name is None and len(self.own_names) < self.max_names:
            self.own_names.append(self.hud.own_name_snip(frame, self.name_place["roi"], self.name_place.get("anchor")))
        snip = self.hud.top_snip(frame)
        if self.hud.changed(snip, self.tops[-1] if self.tops else None):
            self.tops.append(snip)
            if self.save is not None and self.keep_all():
                self.last_frame = frame.copy()

    def stop(self, now):
        """停止记录时：还有没交的数据就交上去（还没结束的，PostMatch 会标"没看到结算画面"）。"""
        if self.pending:
            self._end(now, "stop")
        self._hand_over(now)
        if not self.done:
            self.saw_start = False
        self.active = False

    def _set_state(self, state, now):
        if state != self.state:
            prev = self.state
            dur = max(0.0, (now - self.state_at).total_seconds()) if prev == STATE_KNOCKED and self.state_at is not None else None
            if state == STATE_KNOCKED:
                self._knocks += 1
            short_flap = prev == STATE_KNOCKED and state == STATE_ALIVE and dur is not None and dur < SHORT_KNOCK_SECONDS
            if short_flap:
                self._short_knocks += 1
                self._short_knock_times = [t for t in self._short_knock_times
                                           if (now - t).total_seconds() <= KNOCK_FLAP_WINDOW]
                self._short_knock_times.append(now)
            if prev is not None or state != STATE_ALIVE:
                knock_toggle = {prev, state} == {STATE_ALIVE, STATE_KNOCKED}
                # 此处有意为之 正常倒地全程保留时间戳与持续秒数 仅在窗口内反复短时抖动触发告警后折叠后续刷屏
                if knock_toggle and self._knock_muted:
                    self._knock_suppressed += 1
                else:
                    extra = ""
                    if dur is not None:
                        extra = f"（持续 {dur:.1f} 秒）" if dur < 10 else f"（持续 {dur:.0f} 秒）"
                    self.log(f"[{now:%H:%M:%S}] 对局中：{prev or '开始'} → {state}{extra}")
                    if short_flap and len(self._short_knock_times) >= KNOCK_FLAP_LIMIT:
                        self._knock_muted = True
                        self.log(f"[{now:%H:%M:%S}] ⚠ 对局中：倒地判定异常抖动（{KNOCK_FLAP_WINDOW / 60:.0f} 分钟内 "
                                 f"{len(self._short_knock_times)} 次不足 {SHORT_KNOCK_SECONDS:g} 秒的倒地/起身，"
                                 "多为左下角偏红误判，本局后续存活↔倒地改为局末汇总）")
            self.state, self.state_at = state, now

    def _vote_own(self, key, now):
        if self.legend is not None:
            return
        self.votes[key] = self.votes.get(key, 0) + 1
        if self.votes[key] >= self.VOTES:
            self.legend = key
            self.post.on_legend(self.hud.legends.name(key), now)

    def _mate_done(self, slot):
        return self.mates[slot] is not None and len(self.mate_names[slot]) >= 3

    def _vote_mates(self, frame, now):
        due = [slot for slot in range(len(self.mates))
               if not self._mate_done(slot) and (self.mate_next_at[slot] is None or now >= self.mate_next_at[slot])]
        if not due:
            return
        for slot in due:
            key = self.hud.mate_legend(frame, slot)
            if key is None:
                self.mate_misses[slot] += 1
                if self.mate_misses[slot] >= MATE_INITIAL_PROBES:
                    step = min(self.mate_misses[slot] - MATE_INITIAL_PROBES, len(MATE_BACKOFF_STEPS) - 1)
                    self.mate_next_at[slot] = now + timedelta(seconds=MATE_BACKOFF_STEPS[step])
                continue
            self.mate_misses[slot] = 0
            self.mate_next_at[slot] = None
            self.mate_seen[slot] = self.mate_seen[slot] or now
            later = (now - self.mate_seen[slot]).total_seconds() >= MATE_NAME_DELAY
            if later:
                if (len(self.mate_names[slot]) < 3
                        and (self.mate_name_at[slot] is None
                             or (now - self.mate_name_at[slot]).total_seconds() >= MATE_NAME_STEP)):
                    self.mate_names[slot].append(self.hud.mate_name_snip(frame, slot))
                    self.mate_name_at[slot] = now
            elif len(self.mate_early[slot]) < 3:
                self.mate_early[slot].append(self.hud.mate_name_snip(frame, slot))
            if self.mates[slot] is None:
                votes = self.mate_votes[slot]
                votes[key] = votes.get(key, 0) + 1
                if votes[key] >= self.VOTES:
                    self.mates[slot] = key
            if self.mates[slot] is not None and not self._mate_done(slot):
                # 传奇已锁定且当前窗口无需再裁切片时推迟下次探测 避免冷却期内空转比对头像
                if not later and len(self.mate_early[slot]) >= 3:
                    self.mate_next_at[slot] = self.mate_seen[slot] + timedelta(seconds=MATE_NAME_DELAY)
                elif later and self.mate_name_at[slot] is not None:
                    self.mate_next_at[slot] = self.mate_name_at[slot] + timedelta(seconds=MATE_NAME_STEP)

    def note_calibration_alive(self, now):
        """官方框没认出头像时，用采样的存活证据把缓冲归到当前这一局。"""
        if self.done:
            return
        self.started = self.started or now
        self.saw_game = self.active = True
        if self.dead_at is not None:
            self.dead_at = None
            self.spectated.clear()
        self._pending_state, self._pending_frames = None, 0
        if self.state != STATE_ALIVE:
            self.state_at = now
        self.state = STATE_ALIVE

    def replay_hud_frame(self, frame, *, field_rois):
        """赛后使用刚保存的区域试读末帧，只留读数供这一局交接。"""
        self.hud.field_rois = field_rois
        own = self.hud.own_legend(frame)
        if own is None or self.hud.knocked(frame):
            return
        self.top_reads += 1
        values, scores, shown = self.hud.read_top(self.hud.top_snip(frame))
        name = self.hud.read_name(self.hud.own_name_snip(frame, self.name_place["roi"], self.name_place.get("anchor")))
        left = self.hud.cfg["teammates"]["name_left"]
        mates = [(key, self.hud.read_name(self.hud.mate_name_snip(frame, slot), left) if key else None)
                 for slot, key in enumerate(self.hud.mate_legends(frame))]
        self._hud_replay = {"values": values, "scores": scores, "shown": shown, "name": name, "mates": mates}
        self.legend = self.legend or own

    def _read_top(self):
        """从最新的一块往回读，每一项取最后一次读到的值。"""
        got, shown = {}, set()
        for snip in reversed(self.tops):
            values, scores, seen = self.hud.read_top(snip)
            self.top_reads += 1
            self.ranked_rp_seen |= scores.get("ranked_rp") is not None
            shown |= seen
            for name in TOP_FIELDS:
                if name not in got and values[name] is not None:
                    got[name] = values[name]
            if len(got) == len(TOP_FIELDS):
                break
        if (replay := self._hud_replay) is not None:
            if "squads_left" not in got and "rp_delta" not in got:
                got.clear()  # 旧区域缺少独立证据，只采用校准后重新读到的值。
            for name, value in replay["values"].items():
                if value is not None:
                    got.setdefault(name, value)
            shown |= replay["shown"]
            self.ranked_rp_seen |= replay["scores"].get("ranked_rp") is not None
        if "squads_left" not in got and "rp_delta" not in got:
            return {name: None for name in TOP_FIELDS}  # 这几块不像右上角（分辨率、界面不对？），不当作 0
        # 没显示过的才算 0；显示着但没读出来的留空（宁可空着，也不写错的 0）
        # 自定义布局目前只有一张局内实拍，未识别的图标不能推断为零。
        infer_zero = self._hud_replay is None and not any(getattr(s, "custom", False) for s in self.tops)
        return {name: got.get(name, 0 if infer_zero and name in ZERO_IF_HIDDEN and name not in shown else None)
                for name in TOP_FIELDS}

    def _was_last(self):
        """自己成盒以后，观战的都不是队友（认出了被观战的人，队友的传奇也认出来了）：自己是小队最后一个被淘汰的。
        队友还活着时，游戏默认观战队友；全队被淘汰后观战的是对手。认不出来时当作不是（保守：名次、RP 不用右上角的）。"""
        mates = {k for votes in self.mate_votes for k in votes}  # 队友位置上认出过的传奇（认出一次也算，宁可当作队友）
        if self._hud_replay is not None:
            mates.update(key for key, _ in self._hud_replay["mates"] if key is not None)
        return bool(self.spectated) and bool(mates) and not (set(self.spectated) & mates)

    def _read_mates(self):
        out = []
        left = self.hud.cfg["teammates"]["name_left"]
        for slot in range(2):
            # 几块都读：取读到次数最多的，一样多取长的（有一块赶上了动画、只读到前半截也不怕）
            reads = [n for n in (self.hud.read_name(s, left) for s in self.mate_names[slot]) if n]
            if not reads and self.mate_early[slot]:
                # 延迟切片全部读空时回退早期切片 避免短暂遮挡导致整局丢队友名
                reads = [n for n in (self.hud.read_name(s, left) for s in self.mate_early[slot]) if n]
            name = max(reads, key=lambda n: (reads.count(n), len(name_key(n)))) if reads else None
            key = self.mates[slot]
            if self._hud_replay is not None:
                replay_key, replay_name = self._hud_replay["mates"][slot]
                if key is None or key == replay_key:
                    key, name = key or replay_key, name or replay_name
            if name or key:
                out.append({"slot": f"hud{slot + 1}", "name": name, "legend": self.hud.legends.name(key) if key else None})
        return out

    def _end(self, now, end):
        """一局结束：先记下什么时候、怎么结束的，存下的右上角、名字等 _hand_over 再读。"""
        self.done, self.done_at, self.active = True, now, False
        self.ending = end
        self.post.on_hud_end(now)
        if self.dead_frame is not None:
            frame, when = self.dead_frame
            self.dead_frame = None
            self.save(frame, f"hud_{when:%H%M%S}_dead.png")

    def _hand_over(self, now):
        """读存下来的右上角、名字，交给 PostMatch（回到大厅、下一局开局、认出了新的一局、停止记录时；
        已经交过、还没结束的不用管）。"""
        if self.ending is None:
            return
        if self.before_hand_over is not None:
            self.before_hand_over()
        ended, end = self.done_at, self.ending
        self.ending = None
        if not self.saw_start and end not in END_SCREENS:
            self.log(f"[{ended:%H:%M:%S}] 对局中的数据不记：没看到开局画面，也没看到结算画面（可能是靶场）")
            self._hud_replay = None
            return
        if self.post.player_name is None:
            for snip in self.own_names:
                self.name_reads += 1
                name = self.hud.read_name(snip)
                if name:
                    self.post.on_player_name(name, now, "对局中")
                    break
            if self.post.player_name is None and self._hud_replay is not None and self._hud_replay["name"]:
                self.post.on_player_name(self._hud_replay["name"], now, "对局中")
        values = self._read_top()
        mates = self._read_mates()
        own_dead = self.dead_at is not None
        last_one = own_dead and self._was_last()
        if own_dead and end == "next":
            end = "requeue"  # 成盒以后直接进了下一局（队长重新匹配）：这一局已经打完了，不是掉线
        top = "，".join(f"{TOP_LABELS[k]} {'-' if values[k] is None else values[k]}" for k in TOP_FIELDS)
        mate_text = "、".join(f"{m['name'] or '名字没读到'}（{m['legend'] or '传奇认不出'}）" for m in mates) or "没认出"
        weapons = self.weapons.result()
        stat_bits = []
        if self._knocks:
            stat_bits.append(f"倒地 {self._knocks} 次")
        if self._short_knocks:
            stat_bits.append(f"其中 <{SHORT_KNOCK_SECONDS:g}s 抖动 {self._short_knocks} 次")
        if self._revives:
            stat_bits.append(f"复活 {self._revives} 次")
        if self._knock_suppressed:
            stat_bits.append(f"折叠抖动日志 {self._knock_suppressed} 条")
        state_extra = f"（{'、'.join(stat_bits)}）" if stat_bits else ""
        summary_lines = [
            f"[{now:%H:%M:%S}] 对局中的数据（{ended:%H:%M:%S} 结束，{_END_TEXT.get(end, end)}）："
            f"右上角最后读到 {top}｜自己最后是{self.state or '-'}{state_extra}｜"
            f"队友 {mate_text}｜武器 {self._weapon_text(weapons)}"
        ]
        if last_one:
            watched = "、".join(self.hud.legends.name(k) for k in self.spectated)
            summary_lines.append(f"           成盒以后观战的是 {watched}，不是队友：自己是小队最后一个被淘汰的，右上角最后的名次、RP 就是最终的")
        self.log("\n".join(summary_lines))
        hud_modes = set()
        if self.badge_votes >= self.VOTES:
            hud_modes.add(self.badge_mode)
        if self.ranked_rp_seen:
            hud_modes.add(modes.RANKED)
        self.post.on_hud_final({
            "started": self.started, "ended": ended, "end": end, "saw_start": self.saw_start,
            "own_dead": own_dead and not last_one, "values": values, "mates": mates,
            "modes": hud_modes,
            "legend": self.hud.legends.name(self.legend) if self.legend else None,
            "weapons": weapons,
        })
        if self._hud_replay is not None:
            self.log("已用刚保存的对局界面校准重读首局末帧数据并补录本局战绩")
            self._hud_replay = None
        if self.last_frame is not None:
            name = f"hud_{ended:%H%M%S}_last.png"
            self.save(self.last_frame, name)
            self.log(f"           保留全部截图：存下最后一张自己的界面（{name}），用来核对右上角、队友的区域")
        self.tops.clear()  # 读完就放掉，省内存
        self.own_names, self.mate_names, self.mate_early, self.last_frame = [], [[], []], [[], []], None


    def _weapon_text(self, holds):
        """日志里的武器：每把拿了多久（拿得最久的在前），如"R-301 3:12、辅助手枪 0:45"。"""
        total = {}
        for key, start, end in holds:
            total[key] = total.get(key, 0) + end - start
        if not total:
            return "没认出"
        return "、".join(f"{self.weapons.detector.name(k)} {int(s // 60)}:{int(s % 60):02d}"
                        for k, s in sorted(total.items(), key=lambda kv: -kv[1]))


_END_TEXT = {"eliminated": "淘汰画面", "champion": "冠军横幅", "summary": "总结页", "xp": "经验值页",
             "lobby": "回到大厅", "next": "下一局开局", "requeue": "成盒后直接进了下一局", "stop": "停止记录",
             "squad_out": "返回大厅按钮：小队已淘汰"}
