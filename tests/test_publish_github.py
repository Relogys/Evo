"""发版到 GitHub Releases（tools/publish.py 的 publish_github）：校验资产预检、上传与回验。

- 新建 Release 时上传全部 5 个资产（zip、setup.exe、两个 .sha256 与 SHA256SUMS.txt），生成 LF 换行的 SHA256SUMS.txt 并逐个回验
- 已有 Release 仅含二进制文件时，通过差量补传只上传缺失的校验资产，不重复覆盖已有二进制文件
- 远端校验资产哈希与本机不一致时抛出 Stop
- 本机 .sha256 缺失或与二进制实际哈希不一致时，在调用 gh 前抛出 Stop

运行：python tests/test_publish_github.py
"""

import hashlib
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

from _bootstrap import add_tools_path

add_tools_path()
import publish  # noqa: E402  tools/publish.py

BASE = Path(tempfile.mkdtemp(prefix="evo-publish-github-"))
FAKE_COMMIT = "abc1234"
FAKE_FULL_COMMIT = "abc1234567890abcdef1234567890abcdef12345"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _prepare_dist(case_name: str):
    """在临时目录造出一套可跑 publish_github 的 dist 文件，返回 (dist, zip_path, setup_path, latest_path, zip_sha, setup_sha)。"""
    dist = BASE / case_name
    dist.mkdir(parents=True, exist_ok=True)
    zip_path = dist / publish.ZIP_NAME
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr(f"Evo/{publish.README_NAME}", f"版本 {publish.APP_VERSION}，代码 {FAKE_COMMIT}\n")
    setup_path = dist / publish.SETUP_NAME
    setup_path.write_bytes(b"fake-evo-setup-binary")
    zip_sha = publish.sha256(zip_path)
    setup_sha = publish.sha256(setup_path)
    (dist / f"{publish.ZIP_NAME}.sha256").write_text(f"{zip_sha}  {publish.ZIP_NAME}\n", encoding="utf-8", newline="\n")
    (dist / f"{publish.SETUP_NAME}.sha256").write_text(
        f"{setup_sha}  {publish.SETUP_NAME}\n", encoding="utf-8", newline="\n"
    )
    latest_path = dist / "latest.json"
    latest_path.write_text(
        json.dumps({"version": publish.APP_VERSION, "notes": ["新增：校验资产上传"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return dist, zip_path, setup_path, latest_path, zip_sha, setup_sha


def _run_publish_github(dist, zip_path, setup_path, latest_path, *, existing_assets=None, tamper_remote=None):
    """在隔离环境下调用真实 publish.publish_github()，记录 gh 调用与下载回验清单。"""
    gh_calls = []
    verified = []
    remote_files = {}
    if existing_assets is not None:
        for name, path in existing_assets.items():
            remote_files[name] = path.read_bytes()

    def fake_gh(*args):
        gh_calls.append(args)
        if args[:2] == ("release", "view"):
            if existing_assets is None:
                raise subprocess.CalledProcessError(1, ["gh", *args])
            return json.dumps({"assets": [{"name": name} for name in existing_assets]})
        if args[:2] == ("release", "create"):
            for arg in args[3:]:
                if arg.startswith("--"):
                    break
                p = Path(arg)
                remote_files[p.name] = p.read_bytes()
            return ""
        if args[:2] == ("release", "upload"):
            for arg in args[3:]:
                if arg.startswith("--"):
                    break
                p = Path(arg)
                remote_files[p.name] = p.read_bytes()
            return ""
        raise AssertionError(f"unexpected gh call: {args}")

    def fake_git(*args):
        if args[:1] == ("rev-parse",):
            return FAKE_FULL_COMMIT
        if args[:2] == ("branch", "-r"):
            return "  origin/main\n"
        raise AssertionError(f"unexpected git call: {args}")

    def fake_remote_info(url):
        name = url.rsplit("/", 1)[-1]
        p = dist / name
        return p.stat().st_size, publish.md5(p)

    def fake_github_sha256(name):
        verified.append(name)
        url = f"https://github.com/{publish.GITHUB_REPO}/releases/download/{publish.TAG}/{name}"
        if tamper_remote == name:
            return url, "0" * 64
        return url, _sha256_bytes(remote_files[name])

    err = None
    with (
        mock.patch.object(publish, "DIST", dist),
        mock.patch.object(publish, "ZIP", zip_path),
        mock.patch.object(publish, "SETUP", setup_path),
        mock.patch.object(publish, "LATEST", latest_path),
        mock.patch.object(publish, "remote_info", fake_remote_info),
        mock.patch.object(publish, "site_is_new", lambda _digest: True),
        mock.patch.object(publish, "git", fake_git),
        mock.patch.object(publish, "gh", fake_gh),
        mock.patch.object(publish, "github_sha256", fake_github_sha256),
        mock.patch("builtins.print"),
    ):
        try:
            publish.publish_github()
        except publish.Stop as e:
            err = str(e)
    return err, gh_calls, verified, remote_files


def _uploaded_names(gh_calls, subcmd):
    for args in gh_calls:
        if args[:2] == ("release", subcmd):
            names = []
            for arg in args[3:]:
                if arg.startswith("--"):
                    break
                names.append(Path(arg).name)
            return names
    return None


def github_release_checks():
    expected_all = [
        publish.ZIP_NAME,
        publish.SETUP_NAME,
        f"{publish.ZIP_NAME}.sha256",
        f"{publish.SETUP_NAME}.sha256",
        "SHA256SUMS.txt",
    ]
    out = {}

    # 1. 新建 Release：上传全部 5 个资产并写出 LF 换行 SHA256SUMS.txt，全部回验
    dist, zip_path, setup_path, latest_path, zip_sha, setup_sha = _prepare_dist("create")
    err, gh_calls, verified, _ = _run_publish_github(dist, zip_path, setup_path, latest_path)
    sums_path = dist / "SHA256SUMS.txt"
    raw_sums = sums_path.read_bytes() if sums_path.is_file() else b""
    want_sums = f"{zip_sha}  {publish.ZIP_NAME}\n{setup_sha}  {publish.SETUP_NAME}\n".encode("utf-8")
    created_names = _uploaded_names(gh_calls, "create")
    out["新建 Release 上传全部 5 个资产并逐个回验"] = (
        err is None and created_names == expected_all and verified == expected_all
    )
    out["SHA256SUMS.txt 使用 UTF-8 与 LF 换行且内容匹配双空格标准格式"] = (
        sums_path.is_file() and b"\r\n" not in raw_sums and raw_sums == want_sums
    )

    # 2. 已有 Release 缺失校验资产：仅补传缺失的 3 个校验资产并回验全部 5 个
    dist, zip_path, setup_path, latest_path, _, _ = _prepare_dist("backfill")
    err, gh_calls, verified, _ = _run_publish_github(
        dist,
        zip_path,
        setup_path,
        latest_path,
        existing_assets={publish.ZIP_NAME: zip_path, publish.SETUP_NAME: setup_path},
    )
    uploaded_names = _uploaded_names(gh_calls, "upload")
    out["已有 Release 缺失校验资产时仅补传缺失的 3 个文件且不重传二进制"] = (
        err is None and uploaded_names == expected_all[2:] and verified == expected_all
    )

    # 3. 远端校验文件哈希不匹配时抛出 Stop
    dist, zip_path, setup_path, latest_path, _, _ = _prepare_dist("remote_mismatch")
    err, _, verified, _ = _run_publish_github(
        dist, zip_path, setup_path, latest_path, tamper_remote="SHA256SUMS.txt"
    )
    out["远端 SHA256SUMS.txt 哈希不匹配时抛出 Stop"] = (
        err is not None and "SHA256SUMS.txt" in err and "SHA256SUMS.txt" in verified
    )

    # 4a. 本地 zip.sha256 缺失时在调用 gh 前抛出 Stop
    dist, zip_path, setup_path, latest_path, _, _ = _prepare_dist("missing_zip_sha")
    (dist / f"{publish.ZIP_NAME}.sha256").unlink()
    err, gh_calls, _, _ = _run_publish_github(dist, zip_path, setup_path, latest_path)
    out["本地压缩包 .sha256 缺失时在调用 gh 前抛出 Stop"] = err is not None and not gh_calls

    # 4b. 本地 zip.sha256 与二进制哈希不一致时在调用 gh 前抛出 Stop
    dist, zip_path, setup_path, latest_path, _, _ = _prepare_dist("bad_zip_sha")
    (dist / f"{publish.ZIP_NAME}.sha256").write_text(
        f"{'f' * 64}  {publish.ZIP_NAME}\n", encoding="utf-8", newline="\n"
    )
    err, gh_calls, _, _ = _run_publish_github(dist, zip_path, setup_path, latest_path)
    out["本地压缩包 .sha256 与二进制不一致时在调用 gh 前抛出 Stop"] = err is not None and not gh_calls

    # 4c. 本地 setup.exe.sha256 与二进制哈希不一致时在调用 gh 前抛出 Stop
    dist, zip_path, setup_path, latest_path, _, _ = _prepare_dist("bad_setup_sha")
    (dist / f"{publish.SETUP_NAME}.sha256").write_text(
        f"{'e' * 64}  {publish.SETUP_NAME}\n", encoding="utf-8", newline="\n"
    )
    err, gh_calls, _, _ = _run_publish_github(dist, zip_path, setup_path, latest_path)
    out["本地安装程序 .sha256 与二进制不一致时在调用 gh 前抛出 Stop"] = err is not None and not gh_calls

    return out


def main():
    print("发版到 GitHub Releases（校验资产预检、上传、差量补传与回验）")
    try:
        return report(github_release_checks())
    finally:
        shutil.rmtree(BASE, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
