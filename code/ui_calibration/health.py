"""记住官方区域和校准配置读得好不好。存在配置仓库旁边，重启 Evo、重开游戏以后接着算。"""

import hashlib
import json
from pathlib import Path

from .profile_store import _atomic_write

FAILURE_THRESHOLD = 3  # 连续几局读不出来才算不行
FILE_NAME = "health.json"


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _clean(data):
    """文件缺了、坏了、字段不对时当作没记过。"""
    data = data if isinstance(data, dict) else {}
    official = data.get("official")
    profiles = data.get("profiles")
    return {
        "official": {key: value for key, value in (official if isinstance(official, dict) else {}).items()
                     if _count(value) is not None},
        "profiles": {key: {"saved": value["saved"], "failures": value["failures"]}
                     for key, value in (profiles if isinstance(profiles, dict) else {}).items()
                     if isinstance(value, dict) and isinstance(value.get("saved"), str)
                     and _count(value.get("failures")) is not None},
    }


def _version(profile):
    """配置的内容（改过任何一处都不一样）：玩家重新保存、恢复备份以后从头算。"""
    text = json.dumps(profile.to_dict(), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _key(page, size, aspect):
    width, height = size
    return f"{page}|{width}x{height}|{aspect or width / height:.2f}"


class CalibrationHealth:
    """两样东西：官方区域在每种画面上连续几次没读出来；每份配置连续几局没读出来。
    配置改过（内容不一样了）就从头算。"""

    def __init__(self, root):
        self.path = Path(root) / FILE_NAME
        self.context = None  # 已锁定的游戏语言和四侧黑边比例，未锁定时沿用旧键
        self._data = self._read()

    def _official_key(self, page, size, aspect, context):
        key = _key(page, size, aspect)
        if context and context[0] and page in ("summary", "lobby", "xp", "hud"):
            language, bars = context
            edges = (round(value * size[i % 2]) for i, value in enumerate(bars or (0, 0, 0, 0)))
            key += f"|{language}|" + ",".join(map(str, edges))
        return key

    def _read(self):
        try:
            return _clean(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError, RecursionError):
            return _clean(None)

    def reload(self):
        self._data = self._read()

    def _write(self):
        try:
            _atomic_write(self.path, (json.dumps(self._data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        except OSError:
            pass  # 存不下就只在这次运行里记着

    def official_failures(self, page, size, aspect):
        """连续几次没读出来；读出来过是 0，没试过是 None。"""
        return self._data["official"].get(self._official_key(page, size, aspect, self.context))

    def note_official(self, page, size, aspect, success, *, context=None):
        key = self._official_key(page, size, aspect, self.context if context is None else context)
        before = self._data["official"].get(key)
        after = 0 if success else min((before or 0) + 1, FAILURE_THRESHOLD)
        if after != before:
            self._data["official"][key] = after
            self._write()

    def profile_failures(self, profile):
        record = self._data["profiles"].get(profile.profile_id)
        return record["failures"] if record is not None and record["saved"] == _version(profile) else 0

    def note_profile(self, profile, success):
        """返回连续几局没读出来。"""
        before = self.profile_failures(profile)
        after = 0 if success else before + 1
        if after != before:
            self._data["profiles"][profile.profile_id] = {"saved": _version(profile), "failures": after}
            self._write()
        return after

    def forget_page(self, page):
        """玩家恢复默认：重新从官方区域读起，读不出来才再校准。"""
        self.reload()
        official = self._data["official"]
        for key in [key for key in official if key.startswith(f"{page}|")]:
            official[key] = 0
        self._write()
