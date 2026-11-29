"""Folder paths written like pos's file-tool paths.

pos's file tools show the open folder as `/` (so `/report.pdf`), while
commands run in the folder itself, where `/` is the real root. A path that
starts with `/`, doesn't exist, and would exist (or could be created) in the
current folder means the folder's file: rewrite it before argparse sees it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _fix(arg: str, cwd: Path) -> str:
    if not arg.startswith("/") or arg == "/" or Path(arg).exists():
        return arg
    local = cwd / arg.lstrip("/")
    real_parent = Path(arg).parent
    if local.exists() or (local.parent.exists() and (real_parent == Path("/") or not real_parent.exists())):
        return str(local)
    return arg


def fix_argv() -> None:
    cwd = Path(os.getcwd())
    if cwd == Path("/"):
        return
    sys.argv[1:] = [_fix(a, cwd) for a in sys.argv[1:]]
