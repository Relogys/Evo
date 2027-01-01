"""大厅：读自己的玩家名、段位和段内分数（规则在 config/lobby.json），换算成总分。总分以大厅为准（2026-10-18 用户决定）。

- 段位那一栏整块读一遍，按格式找出段位那一行（"钻石II"）和段内分数那一行（"868/1000 排位点数"）：
  组队、有活动文字时这一栏会上下移动，按格式找就不怕
- 段（I–IV）以段位徽章下面的罗马数字为准：段位那一行的文字常把"钻石 II"读成"钻石I""钻石ⅡI"
- 这一栏里有两行以段位名开头、写的不一样时，用徽章下面的罗马数字分出哪行是自己的，分不出就这次不记（pick_tier）
- 段内分数那一行的斜杠在 4:3 压扁的画面上常读错（"6817750 RP""436/750.RP"，2026-11-04 测试员的截图）：
  格式对不上时用这一段的满分和右边"▶ 69 RP"（还差多少）拆开（split_progress）
- 玩家名：左上角组队列表第一行（自己）
- 进大厅后每张都读，连续两次读到一样的段位和分数就定下来（总分短时间内不会变），记进 lobby_readings 表，
  然后用它校准前后两次大厅之间各局的 RP（见 calibration.py），这次停在大厅就不再读
- 打完一局通常不回大厅，所以每次回大厅都要抓住

检查截图：python code/lobby.py 截图1.png [截图2.png ...]
"""

import argparse
from functools import lru_cache
import re
import sys
from pathlib import Path

import calibration
from evo_log import EVO_LOGI
import game_lang
import ranks
import storage
from hud import Snip, read_name
from ocr import crop, load_config, load_image, normalize_hdr_frame

CONFIG_NAME = "lobby.json"
ROMAN = {"Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III", "Ⅳ": "IV", "1": "I", "l": "I", "|": "I", "Ⅴ": "V"}


def roman(text):
    """"ⅡI"、"II"、"Ⅱ" → 罗马数字；不是 I–IV 返回 None。"""
    text = "".join(ROMAN.get(c, c) for c in text.replace(" ", ""))
    return text if text in ranks.DIVISIONS else None


def parse_tier(text, names=None):
    """以段位名开头的一行（"钻石II"、"大师"）→ (段位, 文字里的段)；不是这样的一行返回 None。
    names：画面上的段位名 → 简体段位名（ranks.tier_names，别的语言如 "Diamond"）；不给就是简体。"""
    names = names or ranks.tier_names()
    text = text.replace(" ", "")
    for shown in sorted(names, key=len, reverse=True):
        key = shown.replace(" ", "")
        if text.lower().startswith(key.lower()):
            return names[shown], roman(text[len(key):])
    return None


def pick_tier(tiers, emblem):
    """段位那一栏里以段位名开头的几行 [(段位, 文字里的段)] → 自己的段位是哪一行；分不出返回 None（这次不记）。
    只有一种段位：就是它。有两种不一样的：2026-10-22 用户本机连着两张把钻石 I 412 读成了大师 412（截图删了，
    多半是画面上多了一行以"大师"开头的活动、奖励说明，以前取第一行）。徽章下面有罗马数字（只有分段的段位有）时，
    取分段的那一行（几行都分段时，先看文字里的段和徽章对不对得上），还分不出、或者徽章没读到，都不记。"""
    if len({tier for tier, _ in tiers}) <= 1:
        return tiers[0] if tiers else None
    if not emblem:
        return None
    fits = [t for t in tiers if ranks.has_divisions(t[0])]
    fits = [t for t in fits if t[1] == emblem] or fits
    return fits[0] if len({tier for tier, _ in fits}) == 1 else None


SUFFIX = r"[^\dA-Za-z]*(?:RP|排位点数)"  # 数字后面的"RP"，中间可能多读出一个点
BODY = re.compile(rf"(\d[\d/\\|lI.]*?){SUFFIX}")  # "436/750"这一串：斜杠可能读成 7、1、l、I、|、点
DEFAULT_ARROWS = "▶▸►>»"  # 配置缺省时的默认箭头字符集
FRACTION = re.compile(r"(\d{1,5})/(\d{2,5})")  # 从 progress 命中段同步提取分子与分母


@lru_cache(maxsize=8)
def _arrow_patterns(arrows=DEFAULT_ARROWS):
    chars = re.escape(arrows or DEFAULT_ARROWS)
    return (
        re.compile(rf"[{chars}](\d{{1,5}})(?:RP|排位点数)"),
        re.compile(rf"[{chars}]"),
    )


def split_progress(lines, size, remaining=(), arrows=DEFAULT_ARROWS):
    """段内分数那一行的斜杠读错了时（4:3 压扁的画面常见："436/750.RP""6817750 RP"），用这一段的满分拆开。
    lines：段位那一栏读到的每一行（去掉空格）；size：这一段满分（白银 750，ranks.division_size）；
    remaining：右边"▶ 314 RP"（离下一段还差多少）读到的数，有的话用来核对：分数 + 还差多少 = 满分。
    拆不出、拆出两种又没法核对时返回 None（宁可读不到，也不要读错）。"""
    if not size:
        return None
    arrow_remaining, arrow_split = _arrow_patterns(arrows)
    tail = str(size)
    compact_lines = [line.replace(" ", "") for line in lines]
    expected = set(remaining)
    for compact in compact_lines:
        expected.update(int(x) for x in arrow_remaining.findall(compact))
    for compact in compact_lines:
        left = arrow_split.split(compact, maxsplit=1)[0]
        m = BODY.fullmatch(left)
        if not m or not m[1].endswith(tail) or len(m[1]) <= len(tail):
            continue
        head = m[1][:-len(tail)]
        # 斜杠没读出来（"436750"），或者读成了一个别的字（"6817750"的 7）
        values = {int(h) for h in (head, head[:-1]) if h.isdigit() and int(h) < size}
        if expected:
            # 此处有意为之 存在差值时强制核对 核对失败宁可返回 None 也不放行矛盾候选
            values = {v for v in values if (size - v) in expected}
        if len(values) == 1:
            return values.pop()
    return None


class LobbyReader:
    def __init__(self, engine, cfg=None):
        self.engine = engine
        self.cfg = cfg or load_config(CONFIG_NAME)

    def _lines(self, frame, spec, pixel_roi=None):
        result = self.engine(crop(frame, spec["roi"], {**self.cfg, "upscale": spec["upscale"]}, spec.get("anchor"),
                                  pixel_roi=pixel_roi))
        return list(zip(result.txts or (), result.scores or ()))

    @staticmethod
    def _spots(spec):
        """主区域，再加上 also 里的几处（只写和主区域不一样的项，如第 30 赛季的位置）：前面的读不到才读后面的。"""
        return [spec, *({**spec, **other} for other in spec.get("also", []))]

    def read(self, frame, field_rois=None):
        """读一张大厅截图。返回字典：name、tier、division、progress、score（读不出的为 None），
        以及 text_division、emblem（文字和徽章各自读到的段，写日志用）。"""
        frame = normalize_hdr_frame(frame)
        c = self.cfg
        rois = field_rois or {}
        out = {"name": None, "tier": None, "division": None, "progress": None, "score": None,
               "text_division": None, "emblem": None}
        panel, patterns = c["panel"], c["patterns"]
        arrow_chars = patterns.get("arrows") or DEFAULT_ARROWS
        arrow_remaining, _ = _arrow_patterns(arrow_chars)
        names = ranks.tier_names(c.get("language"))
        lines = []  # 这一栏读到的每一行（去掉空格）：段内分数那一行格式对不上时再拆一遍，见下面
        progresses = []  # 形如分子分母的候选列表 待确定段位与段数后核验分母与上界
        remaining = []  # 带箭头前缀的右侧差值
        wholes = []  # 无箭头整分 兼作大师总分与漏读箭头时的差值核对
        tiers = []  # 以段位名开头的每一行：(段位, 文字里的段)，见 pick_tier
        panel_roi = rois.get("lobby_panel")
        panel_lines = self._lines(frame, panel) if panel_roi is None else self._lines(frame, panel, panel_roi)
        for text, score in panel_lines:
            tier = parse_tier(text, names)
            if tier and score >= panel.get("tier_min_score", panel["min_score"]):
                tiers.append((tier[0], tier[1] if score >= c["text_division_score"] else None))
            if score < panel["min_score"]:
                continue
            compact = text.replace(" ", "")
            lines.append(compact)
            for m in re.finditer(patterns["progress"], compact):
                fm = FRACTION.search(m[0])
                if fm:
                    progresses.append((int(fm[1]), int(fm[2])))
            remaining.extend(int(x) for x in arrow_remaining.findall(compact))
            m = re.match(patterns["whole_progress"], compact)
            if m:
                wholes.append(int(m[1]))
        emblem_spots = [(spot, None) for spot in self._spots(c["emblem"])]
        if "lobby_emblem" in rois:
            emblem_spots.insert(0, (c["emblem"], rois["lobby_emblem"]))
        for emblem, roi in emblem_spots:
            emblem_lines = self._lines(frame, emblem) if roi is None else self._lines(frame, emblem, roi)
            out["emblem"] = next((roman(text) for text, score in emblem_lines
                                  if score >= emblem["min_score"] and roman(text)), None)
            if out["emblem"]:
                break
        picked = pick_tier(tiers, out["emblem"])
        if picked:
            out["tier"], out["text_division"] = picked
        if out["tier"] is not None:
            if ranks.has_divisions(out["tier"]):
                out["division"] = out["emblem"] or out["text_division"]
                size = ranks.division_size(out["tier"], out["division"])
                if size is not None:
                    out["progress"] = next((p for p, denom in progresses if denom == size and 0 <= p <= size), None)
                    if out["progress"] is None:  # 斜杠读错了（4:3 常见）：用这一段的满分和右边"还差多少"拆开
                        out["progress"] = split_progress(lines, size, remaining + wholes, arrows=arrow_chars)
            else:
                floor = ranks.score(out["tier"], None, 0)
                totals = [v for v in wholes if floor is not None and v >= floor]
                if totals:
                    out["progress"] = max(totals)
                elif len(wholes) == 1:
                    # 此处有意为之 仅单条整分兼容旧回退 多条小数值留空避免误把差值当总分
                    out["progress"] = wholes[0]
            out["score"] = ranks.score(out["tier"], out["division"], out["progress"])
        name_spots = self._spots(c["name"])
        name_regions = [(spot, None) for spot in name_spots]
        if "lobby_name" in rois:
            name_regions = [(spot, rois["lobby_name"]) for spot in name_spots] + name_regions
        for n, roi in name_regions:
            snip = Snip(frame, n["roi"], c["base_resolution"], n.get("anchor"), pixel_roi=roi)
            out["name"] = read_name(self.engine, snip,
                                    n["left"], n["min_score"])
            if out["name"]:
                break
        return out


def describe(r):
    rank = ranks.rank_name(r["tier"], r["division"]) if r["tier"] else "段位没读到"
    return f"{r['name'] or '名字没读到'}，{rank} {'-' if r['progress'] is None else r['progress']}" \
           f"（总分 {'-' if r['score'] is None else r['score']}）"


class LobbyWatcher:
    """在记录程序里每张截图调用一次 update(画面, 截图, 时间)。"""

    def __init__(self, reader, post, conn, max_reads=None, on_official=None):
        """on_official(截图, 读出来没有)：用官方区域读完这一次大厅时调用（读得出来就不用校准）。"""
        self.reader, self.post, self.conn = reader, post, conn
        self.on_official = on_official
        self.user_regions = False  # 校准区域是玩家自己保存的：先用它读（平时先用官方区域）
        self.max_reads = max_reads or reader.cfg["max_reads"]
        self.reads = 0  # 一共读了几次（统计用）
        self.saved = 0  # 记下了几次大厅读数（统计用）
        self._blank_streak = 0  # 同环境下连续未读到段位的回大厅次数
        self._blank_env = None  # 上次未读到段位时的语言与区域指纹
        self._leave()

    @staticmethod
    def _env_key(frame, cfg, field_rois, user_regions):
        shape = frame.shape[:2] if hasattr(frame, "shape") else None
        roi_key = tuple(sorted((k, repr(v)) for k, v in field_rois.items())) if field_rois else None
        return cfg.get("language"), shape, user_regions, roi_key

    def _leave(self):
        self.last, self.tries, self.done, self.blank = None, 0, False, 0
        self._last_name, self._name_reported = None, False
        self.calibrated = False  # 这次用校准过的区域读出来过

    def _read(self, frame, rois):
        """先用官方区域读，读不出总分再用校准过的区域；玩家自己保存的校准反过来。"""
        orders = (None,) if not rois else (rois, None) if self.user_regions else (None, rois)
        results = []
        for regions in orders:
            r = self.reader.read(frame) if regions is None else self.reader.read(frame, field_rois=regions)
            if r["score"] is not None:
                self.calibrated |= regions is not None
                return r
            results.append(r)
        # 无总分时按段位完整度择优保留 仅在缺名时跨候选补全玩家名
        best = max(results, key=lambda item: (item.get("tier") is not None) + (item.get("progress") is not None))
        if not best.get("name"):
            name = next((item.get("name") for item in results if item.get("name")), None)
            if name:
                return {**best, "name": name}
        return best

    def update(self, screen, frame, now, field_rois=None):
        if screen != "lobby":
            if screen in ("match_start", "summary", "eliminated", "champion", "xp", "squad_out"):
                self._blank_streak, self._blank_env = 0, None
            if self.last is not None or self.tries:
                self._leave()
            return
        if self.done:
            return
        r = self._read(frame, field_rois)
        self.reads += 1
        self.tries += 1
        name = r.get("name")
        if not self._name_reported:
            # 玩家名经两帧一致即独立上报 避免非排位或段位识别失败时丢弃大厅锚定名
            if name and self._last_name and storage.name_key(name) == storage.name_key(self._last_name):
                self._name_reported = True
                self.post.on_player_name(name, now, "大厅")
            else:
                self._last_name = name if name and storage.name_key(name) else None
        # 选的不是排位（英文按左下角的模式框认大厅，匹配时也认得出）：段位那一栏不在，连续几次什么都没读到就不读了
        self.blank = self.blank + 1 if r["tier"] is None and r["progress"] is None else 0
        give_up = self.reader.cfg.get("give_up_blank_reads")
        if give_up and self.blank >= give_up:
            self.done = True
            env = self._env_key(frame, self.reader.cfg, field_rois, self.user_regions)
            if env != self._blank_env:
                self._blank_streak, self._blank_env = 0, env
            self._blank_streak += 1
            # 此处有意为之 首次保留完整说明 同环境连读未果改极简回执 避免静默制造卡死错觉
            if self._blank_streak == 1:
                EVO_LOGI("lobby", "大厅：未读到段位，可能为非排位模式或识别失败，这次不读")
            else:
                EVO_LOGI("lobby", f"大厅：仍未读到段位（连续第 {self._blank_streak} 次）")
            return
        key = (r["tier"], r["division"], r["progress"]) if r["score"] is not None else None
        if key is not None and self.last is not None and key == self.last[0]:
            self.done = True
            if self.on_official is not None and not self.calibrated:
                self.on_official(frame, True)
            self._save(r if r["name"] else {**r, "name": self.last[1]}, now)
            return
        self.last = (key, r["name"]) if key is not None else None
        if self.tries >= self.max_reads:
            self.done = True
            self._blank_streak, self._blank_env = 0, None
            if self.on_official is not None:
                self.on_official(frame, False)
            EVO_LOGI("lobby", f"大厅：读了 {self.tries} 次，段位和分数没有连续两次一样（最后一次：{describe(r)}），"
                     "这次不记，等下次回大厅")

    def _save(self, r, now):
        self._blank_streak, self._blank_env = 0, None
        if r["name"] and not self._name_reported:
            self._name_reported = True
            self.post.on_player_name(r["name"], now, "大厅")
        reading = {"read_at": f"{now:%Y-%m-%d %H:%M:%S}", "player_name": self.post.player_name or r["name"],
                   "account_id": self.post.account_id,
                   "rank_tier": r["tier"], "rank_division": r["division"], "rank_progress": r["progress"],
                   "score": r["score"]}
        storage.save_lobby(self.conn, reading)
        self.saved += 1
        note = f"（段位文字读成 {r['text_division']}，以徽章的 {r['emblem']} 为准）" \
            if r["emblem"] and r["text_division"] and r["emblem"] != r["text_division"] else ""
        EVO_LOGI("lobby", f"大厅：{describe({**r, 'name': reading['player_name']})}{note}")
        calibration.calibrate(self.conn, reading)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="读大厅截图上的玩家名、段位和段内分数")
    parser.add_argument("images", type=Path, nargs="+", help="大厅截图")
    parser.add_argument("--lang", choices=game_lang.languages(), default=game_lang.DEFAULT,
                        help="游戏语言（默认简体中文 zh-CN）")
    args = parser.parse_args()

    from ocr import SMALL_CROP_PARAMS, create_engine
    reader = LobbyReader(create_engine(SMALL_CROP_PARAMS), load_config(CONFIG_NAME, args.lang))
    for path in args.images:
        r = reader.read(load_image(path))
        extra = f"（徽章 {r['emblem'] or '-'}，文字 {r['text_division'] or '-'}）" if r["tier"] else ""
        print(f"{path.parent.name}/{path.name}：{describe(r)}{extra}")


if __name__ == "__main__":
    main()
