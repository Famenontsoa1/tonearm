"""Turning files and folders the person picked into a list of media files."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

from .formats import AUDIO_EXTENSIONS, CUE_EXTENSIONS, SACD_EXTENSIONS, VIDEO_EXTENSIONS


def _wanted(p: Path, audio: bool, video: bool, cue: bool, sacd: bool = False) -> bool:
    if p.name.startswith(".") or ".tonearm-part" in p.name:
        return False
    s = p.suffix.lower()
    if sacd and s in SACD_EXTENSIONS:
        from .sacd import is_sacd
        return is_sacd(p)
    return (audio and s in AUDIO_EXTENSIONS) or (video and s in VIDEO_EXTENSIONS) or (cue and s in CUE_EXTENSIONS)


def expand(paths: Iterable[str | Path], *, audio: bool = True, video: bool = True, cue: bool = False,
           sacd: bool = False, recursive: bool = True) -> list[Path]:
    """The media files in these files and folders, sorted by folder and name. `sacd` adds SACD disc images (.iso
    files that are SACDs), which only playback reads for now."""
    out: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_dir():
            walker = os.walk(p) if recursive else [(str(p), [], os.listdir(p))]
            for root, dirs, files in walker:
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for name in sorted(files, key=str.lower):
                    fp = Path(root) / name
                    if _wanted(fp, audio, video, cue, sacd) and str(fp) not in seen:
                        seen.add(str(fp))
                        out.append(fp)
        elif p.is_file():
            if str(p) not in seen:
                seen.add(str(p))
                out.append(p)
    return out
