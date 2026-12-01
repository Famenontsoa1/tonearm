"""Tonearm's desktop app (PySide6)."""

from __future__ import annotations

import importlib.util
import sys


def main(argv: list[str] | None = None) -> int:
    """Entry point for `tonearm-desktop`, with a clear message when Qt isn't installed."""
    args = sys.argv if argv is None else argv
    from ..playback import AUDIO_SERVICE_FLAG
    if AUDIO_SERVICE_FLAG in args:
        # A packaged app runs itself again with this flag to get its audio engine (see playback/client.py).
        from ..playback.engine import main as audio_engine
        return audio_engine()
    if importlib.util.find_spec("PySide6") is None:
        sys.stderr.write("The desktop app needs PySide6. Install it with:  pip install 'tonearm[desktop]'\n")
        return 1
    from .app import main as run
    return run(argv)
