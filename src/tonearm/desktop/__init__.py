"""Tonearm's desktop app (PySide6)."""

from __future__ import annotations

import importlib.util
import sys


def main(argv: list[str] | None = None) -> int:
    """Entry point for `tonearm-desktop`, with a clear message when Qt isn't installed."""
    if importlib.util.find_spec("PySide6") is None:
        sys.stderr.write("The desktop app needs PySide6. Install it with:  pip install 'tonearm[desktop]'\n")
        return 1
    from .app import main as run
    return run(argv)
