"""面板统一确认与提示弹窗契约测试"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "code"))
sys.path.insert(0, str(ROOT / "tests"))

from fake_game import report  # 先设临时数据目录 不碰真实 data

import panel_app
import platform_account


def _native_dialog_hits():
    pattern = re.compile(r"\b(?:confirm|alert)\s*\(")
    hits = []
    for folder in (ROOT / "panel" / "templates", ROOT / "panel" / "static"):
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix not in {".html", ".js"}:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    hits.append(f"{path.relative_to(ROOT)}:{lineno}")
    return hits


def run():
    out = {}
    hits = _native_dialog_hits()
    out["panel 模板与静态脚本不再调用原生 confirm 或 alert"] = not hits

    client = panel_app.app.test_client()

    platform_account.set_enabled(False)
    settings_off = client.get("/settings").get_data(as_text=True)
    platform_account.set_enabled(True)
    settings_on = client.get("/settings").get_data(as_text=True)
    platform_account.set_enabled(False)

    out["base 模板输出全局 evo-dialog 容器并绑定无障碍属性与封装接口"] = (
        'id="evo-dialog"' in settings_off
        and 'aria-labelledby="evo-dialog-title"' in settings_off
        and 'aria-describedby="evo-dialog-desc"' in settings_off
        and "window.evoConfirm" in settings_off
        and "window.evoAlert" in settings_off
    )

    off_block = settings_off.split('id="platform-account"', 1)[1].split("</div>\n      <div class=\"setting danger-zone\"", 1)[0]
    on_block = settings_on.split('id="platform-account"', 1)[1].split("</div>\n      <div class=\"setting danger-zone\"", 1)[0]
    out["设置页平台账号自动识别仅在关闭提交时触发危险二次确认"] = (
        "data-evo-confirm=" not in off_block
        and "data-evo-confirm=" in on_block
        and 'data-evo-confirm-danger="1"' in on_block
    )

    watch_html = (ROOT / "panel" / "templates" / "recordings_watch.html").read_text(encoding="utf-8")
    del_block = watch_html.split('getElementById("rec-delete")', 1)[1]
    out["录像播放页删除确认后先释放 video 再提交表单"] = (
        "window.evoConfirm" in del_block
        and del_block.index("window.evoConfirm") < del_block.index("releaseVideo()") < del_block.index("del.submit()")
    )

    apex_js = (ROOT / "panel" / "static" / "tools_apex_settings.js").read_text(encoding="utf-8")
    clear_block = apex_js.split("async clear()", 1)[1].split("displayPlan(", 1)[0] if "async clear()" in apex_js else ""
    out["Apex 配置工具清空表单在存在已填内容时先经 evoConfirm 确认"] = (
        bool(clear_block)
        and "window.evoConfirm" in clear_block
        and "danger: true" in clear_block
    )

    return out


if __name__ == "__main__":
    sys.exit(0 if report(run()) else 1)
