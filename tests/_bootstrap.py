"""Shared path bootstrap helpers for tests."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
CODE = ROOT / "code"
TOOLS = ROOT / "tools"


def ensure_path(*dirs: Path) -> None:
    """Insert each directory at the front of sys.path if not already present."""
    for d in reversed(dirs):
        s = str(d)
        if s not in sys.path:
            sys.path.insert(0, s)


def add_tools_path() -> Path:
    """Ensure tools/ is on sys.path and return its Path."""
    ensure_path(TOOLS)
    return TOOLS


def panel_css(read=None) -> str:
    """面板的全部样式：panel/static/style.css 只是入口，各页的样式在它 @import 的 style_*.css 里，
    这里按顺序拼回一整份（和拆开以前一样读）。read(文件名) 不给时从磁盘读，给了可以经面板取（client.get）。"""
    import re
    static = ROOT / "panel" / "static"
    if read is None:
        read = lambda name: (static / name).read_text(encoding="utf-8")
    return re.sub(r'@import url\("([^"]+)"\);[^\n]*\n', lambda m: read(m.group(1)), read("style.css"))
