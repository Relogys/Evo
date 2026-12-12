"""在用户数据目录中保存、备份和恢复界面校准配置。"""

import json
import os
import re
import stat
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from threading import RLock

import paths

from .models import SUPPORTED_PAGES, CalibrationProfile, CalibrationValidationError, _resolution, validate_profile_id

BACKUP_LIMIT = 20
MAX_IMPORT_BYTES = 256 * 1024

_BACKUP_NAME = re.compile(r"(.+)_([0-9]{20})\.json")
_WRITE_LOCK = RLock()  # 串行化同一进程中来自不同请求的写操作，读取只看原子替换后的文件。


def _atomic_write(path, content, *, overwrite=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".ui-calibration-", suffix=".tmp", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temp, path)
        elif os.name == "nt":
            os.rename(temp, path)  # Windows 上目标已存在时失败。
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _regular_stat(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise CalibrationValidationError("校准文件必须是普通文件")
    return info


def _read_bytes(path):
    _regular_stat(path)
    return path.read_bytes()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CalibrationValidationError(f"校准 JSON 含有重复的键 {key!r}")
        result[key] = value
    return result


def _decode_profile(raw):
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        data = json.loads(text, object_pairs_hook=_unique_object)
    except CalibrationValidationError:
        raise
    except (ValueError, RecursionError) as exc:
        raise CalibrationValidationError("无法读取校准 JSON") from exc
    return CalibrationProfile.from_dict(data)


def _read_profile(path, profile_id):
    profile = _decode_profile(_read_bytes(path))
    if profile.profile_id != profile_id:
        raise CalibrationValidationError("profile_id 与文件名不一致")
    return profile


def _encode_profile(data):
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


class ProfileStore:
    """管理玩家的本地校准配置和最近二十份备份。"""

    def __init__(self, root=None):
        self.root = Path(paths.DB_DIR / "ui_calibration" if root is None else root).resolve()
        self._config_dir = paths.CONFIG_DIR.resolve()
        self.writes = 0  # 这个对象存过、删过几次（同一进程里刚改过的，读的人马上就知道）
        if self.root.is_relative_to(self._config_dir):
            raise CalibrationValidationError("校准配置必须存放在官方配置目录之外")

    def _directory(self, name):
        folder = self.root / name
        if folder.resolve() != folder or folder.is_relative_to(self._config_dir):
            raise CalibrationValidationError("校准子目录必须位于本地校准仓库内")
        return folder

    def _profile_path(self, profile_id):
        profile_id = validate_profile_id(profile_id)
        path = self._directory("profiles") / f"{profile_id}.json"
        if path.resolve().stem != profile_id:
            raise CalibrationValidationError("profile_id 必须与现有文件名的大小写一致")
        return path

    def _scan_profiles(self):
        profiles, invalid = [], {}
        for path in sorted(self._directory("profiles").glob("*.json")):
            try:
                profiles.append(_read_profile(path, validate_profile_id(path.stem)))
            except FileNotFoundError:
                continue  # 扫描时可能正好删除了这个文件。
            except (OSError, CalibrationValidationError) as exc:
                invalid[path] = str(exc)
        return profiles, invalid

    def list_profiles(self, page_type=None) -> list[CalibrationProfile]:
        """列出有效配置，按文件名排序，可限制为一个页面。"""
        profiles, _ = self._scan_profiles()
        return [profile for profile in profiles if page_type is None or profile.page_type == page_type]

    def list_invalid(self) -> dict[Path, str]:
        """返回当前损坏或无法读取的配置路径和原因。"""
        return self._scan_profiles()[1]

    def load(self, profile_id) -> CalibrationProfile | None:
        """读取一份配置，缺失时返回 None，损坏时抛出校验异常。"""
        path = self._profile_path(profile_id)
        try:
            return _read_profile(path, profile_id)
        except FileNotFoundError:
            return None

    def _backup_entries(self):
        entries = []
        for path in self._directory("backups").glob("*.json"):
            match = _BACKUP_NAME.fullmatch(path.name)
            if match is None:
                continue
            profile_id, timestamp = match.groups()
            try:
                validate_profile_id(profile_id)
                _regular_stat(path)
            except (FileNotFoundError, CalibrationValidationError):
                continue
            entries.append((int(timestamp), profile_id, path))
        return sorted(entries, reverse=True)

    def _backup(self, path):
        try:
            content = _read_bytes(path)
        except FileNotFoundError:
            return
        entries = self._backup_entries()
        latest = entries[0][0] if entries else 0
        timestamp = max(time.time_ns(), latest + 1)
        backup = self._directory("backups") / f"{path.stem}_{timestamp:020d}.json"
        _atomic_write(backup, content)
        for _, _, expired in entries[BACKUP_LIMIT - 1:]:
            expired.unlink(missing_ok=True)

    def save(self, profile, backup=True, *, overwrite=True) -> Path:
        """校验并原子写入配置，允许覆盖时按需备份旧文件。"""
        if not isinstance(profile, CalibrationProfile):
            raise CalibrationValidationError("save 需要 CalibrationProfile")
        data = profile.to_dict()
        content = _encode_profile(data).encode("utf-8")
        with _WRITE_LOCK:
            path = self._profile_path(data["profile_id"])
            if overwrite and backup:
                self._backup(path)
            elif overwrite:
                try:
                    _regular_stat(path)
                except FileNotFoundError:
                    pass
            _atomic_write(path, content, overwrite=overwrite)
            self.writes += 1
            return path

    def delete(self, profile_id, backup=True) -> bool:
        """按需备份并删除指定配置，文件不存在时返回 False。"""
        with _WRITE_LOCK:
            path = self._profile_path(profile_id)
            try:
                _regular_stat(path)
                if backup:
                    self._backup(path)
                path.unlink()
            except FileNotFoundError:
                return False
            self.writes += 1
            return True

    def reset_page(self, page_type, language=None, resolution=None, backup=True) -> int:
        """移除匹配的本地校准配置，让该页面回退到官方默认配置。"""
        if page_type not in SUPPORTED_PAGES:
            raise CalibrationValidationError("page_type 必须是已支持的页面")
        size = None if resolution is None else _resolution(resolution)
        deleted = 0
        with _WRITE_LOCK:
            for profile in self.list_profiles(page_type):
                if language is not None and language != profile.language:
                    continue
                if size is not None and size != profile.resolution:
                    continue
                deleted += self.delete(profile.profile_id, backup=backup)
        return deleted

    def export_json(self, profile_or_id) -> str:
        """把配置对象或仓库中的指定配置导出为带缩进的 JSON 文本。"""
        if isinstance(profile_or_id, CalibrationProfile):
            profile = profile_or_id
        else:
            profile = self.load(profile_or_id)
            if profile is None:
                raise FileNotFoundError(f"找不到校准配置 {profile_or_id}")
        return _encode_profile(profile.to_dict())

    def import_json(self, raw_text, overwrite=True, max_bytes=MAX_IMPORT_BYTES) -> CalibrationProfile:
        """限制导入字节数并校验 JSON；导入配置必须在本机重新验证后才能识别。"""
        if type(raw_text) is not str or type(max_bytes) is not int or max_bytes <= 0:
            raise CalibrationValidationError("导入需要 JSON 文本和正整数大小限制")
        try:
            if len(raw_text) > max_bytes or len(raw_text.encode("utf-8")) > max_bytes:
                raise CalibrationValidationError("校准 JSON 超出导入大小限制")
        except UnicodeEncodeError as exc:
            raise CalibrationValidationError("校准 JSON 含有无效的 Unicode 字符") from exc
        imported = _decode_profile(raw_text)
        profile = replace(imported, verified=False,
                          fields={name: replace(field, verified=False)
                                  for name, field in imported.fields.items()})
        with _WRITE_LOCK:
            if not overwrite and self._profile_path(profile.profile_id).exists():
                raise FileExistsError(f"校准配置已存在：{profile.profile_id}")
            self.save(profile)
        return profile

    def list_backups(self, profile_id=None) -> list[Path]:
        """按时间从新到旧列出全部备份或指定配置的备份。"""
        if profile_id is not None:
            validate_profile_id(profile_id)
        return [path for _, name, path in self._backup_entries() if profile_id is None or profile_id == name]

    def restore_backup(self, backup_path) -> CalibrationProfile:
        """从仓库的备份目录恢复一份配置，恢复前备份当前版本。"""
        path = Path(backup_path)
        match = _BACKUP_NAME.fullmatch(path.name)
        if path.parent.resolve() != self._directory("backups") or match is None:
            raise CalibrationValidationError("只能恢复本地校准备份目录中的备份文件")
        profile_id = validate_profile_id(match[1])
        with _WRITE_LOCK:
            profile = _read_profile(path, profile_id)
            self.save(profile)
        return profile

    def revision_token(self) -> tuple:
        """扫描配置文件名、修改时间和大小，供记录进程检测变更。"""
        entries = []
        for path in sorted(self._directory("profiles").glob("*.json")):
            try:
                info = _regular_stat(path)
            except (OSError, CalibrationValidationError):
                continue
            entries.append((path.name, info.st_mtime_ns, info.st_size))
        return tuple(entries)
