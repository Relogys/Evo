"""面板慢表单 data-busy 覆盖与反馈页异步保护契约测试。

覆盖：
- 7 个核心模板中的 16 个目标耗时/破坏性 POST 表单全部声明非空中文 data-busy 文案
- base.html 升级为 document 级冒泡委托、支持 e.submitter / 外部 form 按钮 / name+value 保留 / data-busy-orig 与 pageshow 还原
- feedback.html 补齐列表重试骨架屏恢复、#fb-confirm 弹窗忙碌锁定与 .fb-vote 按帖防并发

运行：python tests/test_panel_busy_guards.py
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "panel" / "templates"

# (模板相对路径, action 中必须命中的 url_for 片段, 该模板内期望带 data-busy 的目标表单数量)
TARGET_FORMS = [
    ("settings.html", "url_for('data.clean_shots')", 1),
    ("settings.html", "url_for('data.clear_data')", 1),
    ("_cloud.html", "url_for('cloud.sync_now')", 1),
    ("_cloud.html", "url_for('cloud.old')", 2),
    ("_cloud.html", "url_for('cloud.unbind')", 1),
    ("recordings_watch.html", "url_for('recordings.delete')", 2),
    ("matches.html", "url_for('delete'", 1),
    ("packs.html", "url_for('packs.claim_unowned')", 2),
    ("packs.html", "url_for('packs.delete'", 1),
    ("packs.html", "url_for('packs.manual')", 1),
    ("seasons.html", "url_for('seasons.delete'", 1),
    ("seasons.html", "url_for('seasons.save_clean')", 1),
    ("recordings.html", "url_for('recordings.claim_unowned')", 1),
]

FORM_TAG_RE = re.compile(r"<form\b[^>]*>", re.IGNORECASE | re.DOTALL)
DATA_BUSY_RE = re.compile(r'\bdata-busy="([^"]+)"')


def _read_template(name: str) -> str:
    return (TEMPLATES / name).read_text(encoding="utf-8", errors="replace")


def target_forms_checks() -> dict[str, bool]:
    out: dict[str, bool] = {}
    covered_total = 0
    for filename, action_needle, expected_count in TARGET_FORMS:
        html = _read_template(filename)
        matched = [
            tag
            for tag in FORM_TAG_RE.findall(html)
            if 'method="post"' in tag.lower() and action_needle in tag
        ]
        busy_ok = [
            m.group(1)
            for tag in matched
            if (m := DATA_BUSY_RE.search(tag)) and m.group(1).strip()
        ]
        covered_total += len(busy_ok)
        key = f"慢表单 data-busy：{filename} ({action_needle}) {len(busy_ok)}/{expected_count}"
        out[key] = len(matched) == expected_count and len(busy_ok) == expected_count
    out["16 个目标慢操作 POST 表单全部覆盖 data-busy"] = covered_total == 16
    return out


def base_handler_checks() -> dict[str, bool]:
    html = _read_template("base.html")
    return {
        "base.html 使用 document 冒泡阶段 submit 委托处理 form[data-busy]": (
            'document.addEventListener("submit"' in html
            and 'matches("form[data-busy]")' in html
            and "e.defaultPrevented" in html
        ),
        "base.html 优先取 e.submitter 并回退表单内及外部 form 关联提交按钮": (
            "e.submitter" in html
            and 'form.querySelector("button[type=submit]")' in html
            and 'button[type=submit][form="' in html
        ),
        "base.html 禁用提交按钮前保留带 name/value 的提交参数": (
            "btn.name" in html and "data-busy-submitter" in html
        ),
        "base.html 记录 data-busy-orig 并在 pageshow 恢复按钮状态与原始文案": (
            'setAttribute("data-busy-orig"' in html
            and 'querySelectorAll("[data-busy-orig]")' in html
            and "btn.disabled = false" in html
            and 'removeAttribute("aria-busy")' in html
            and 'removeAttribute("data-busy-orig")' in html
        ),
    }


def feedback_guard_checks() -> dict[str, bool]:
    html = _read_template("feedback.html")
    return {
        "feedback.html 列表重试前恢复 aria-busy、3 条骨架屏与加载文案": (
            "function showLoading()" in html
            and "fb-skeleton" in html
            and "showLoading();" in html
            and 'list.setAttribute("aria-busy", "true")' in html
            and '"正在读取反馈…"' in html
        ),
        "feedback.html #fb-confirm 确认期间保持开启并锁定双按钮及 cancel 事件": (
            "confirmBusy" in html
            and 'confirmYes.setAttribute("aria-busy", "true")' in html
            and 'confirmBox.addEventListener("cancel"' in html
            and "e.preventDefault()" in html
            and ".finally(" in html
        ),
        "feedback.html .fb-vote 按帖维护并发锁并在 finally 释放": (
            "var voting = {}" in html
            and "if (voting[n]) return;" in html
            and "voting[n] = true;" in html
            and 'vote.setAttribute("aria-busy", "true")' in html
            and "delete voting[n];" in html
        ),
    }


def main() -> bool:
    checks: dict[str, bool] = {}
    checks.update(target_forms_checks())
    checks.update(base_handler_checks())
    checks.update(feedback_guard_checks())
    passed = 0
    for name, ok in checks.items():
        mark = "OK  " if ok else "FAIL"
        print(f"  [{mark}] {name}")
        if ok:
            passed += 1
    print(f"\n总计：{passed}/{len(checks)} 通过")
    return passed == len(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
