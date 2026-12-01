"""Renaming and organising files from their tags, with preview and undo.

Template syntax
    {field}         tag value, e.g. {artist}, {album}, {title}
    {field:02}      zero-padded number, e.g. {track:02} -> 07
    [ ... ]         optional section: dropped when any field inside it is empty
    /               folder separator (used when organising into a destination folder)

Fields: title, artist, album, albumartist (falls back to artist), track, tracktotal,
disc, disctotal, year, date, genre, composer, label, format, filename.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from . import tags as tagmod

DEFAULT_TEMPLATE = "{albumartist}/{album}[ ({year})]/[{track:02} - ]{title}"
FILENAME_TEMPLATE = "[{track:02} - ]{title}"
TEMPLATE_PRESETS = [
    DEFAULT_TEMPLATE,
    "{albumartist}/{album}[ ({year})]/[{disc}-][{track:02} ]{title}",
    "{albumartist}/[{year} - ]{album}/[{track:02}. ]{title}",
    "{genre}/{albumartist}/{album}/[{track:02} - ]{title}",
    "{format}/{albumartist}/{album}/[{track:02} - ]{title}",
    FILENAME_TEMPLATE,
    "[{track:02} - ]{artist} - {title}",
]
FIELDS = ["title", "artist", "album", "albumartist", "track", "tracktotal", "disc", "disctotal", "year",
          "date", "genre", "composer", "label", "format", "filename"]
FALLBACKS = {"artist": "Unknown Artist", "albumartist": "Unknown Artist", "album": "Unknown Album",
             "genre": "Unknown Genre", "year": "0000", "track": "00", "disc": "1"}
JUNK_FILES = {".DS_Store", "Thumbs.db", "desktop.ini", "._.DS_Store"}

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_PLACEHOLDER = re.compile(r"\{([a-z]+)(?::(\d+))?\}")


def field_values(ts: tagmod.TagSet, qi: tagmod.QuickInfo | None, path: Path) -> dict[str, str]:
    date = ts.first("date")
    year = date[:4] if len(date) >= 4 and date[:4].isdigit() else ""
    fmt = ""
    if qi and qi.codec:
        from .formats import codec_display
        fmt = "PCM" if qi.codec == "pcm" else codec_display(qi.codec)
    return {
        "title": ts.first("title"), "artist": ts.get("artist"), "album": ts.first("album"),
        "albumartist": ts.get("albumartist") or ts.get("artist"),
        "track": ts.first("tracknumber"), "tracktotal": ts.first("tracktotal"),
        "disc": ts.first("discnumber"), "disctotal": ts.first("disctotal"),
        "year": year, "date": date, "genre": ts.first("genre"), "composer": ts.get("composer"),
        "label": ts.first("label"), "format": fmt, "filename": path.stem,
    }


def sanitize_component(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    text = _ILLEGAL.sub("_", text).strip()
    text = text.rstrip(". ") or "_"
    if text.upper().split(".")[0] in _RESERVED:
        text += "_"
    raw = text.encode("utf-8")
    if len(raw) > 200:                      # stay well under the 255-byte limit of most filesystems
        text = raw[:200].decode("utf-8", "ignore").rstrip(". ") or "_"
    return text


def _render_part(text: str, values: dict[str, str], optional: bool) -> str | None:
    missing = False

    def sub(m: re.Match) -> str:
        nonlocal missing
        name, width = m.group(1), m.group(2)
        if name not in values:
            raise ValueError(f"Unknown field {{{name}}}. Known: " + ", ".join("{" + f + "}" for f in FIELDS))
        val = (values.get(name) or "").strip()
        if not val:
            if optional:
                missing = True
                return ""
            val = FALLBACKS.get(name, "") if name != "title" else values.get("filename", "")
        if width and val.isdigit():
            val = val.zfill(int(width))
        return val

    out = _PLACEHOLDER.sub(sub, text)
    return None if (optional and missing) else out


def render(template: str, values: dict[str, str]) -> str:
    """Render a template into a relative path (folders separated by '/'), without extension."""
    pieces: list[str] = []
    pos = 0
    for m in re.finditer(r"\[([^\[\]]*)\]", template):       # optional [...] sections
        pieces.append(_render_part(template[pos:m.start()], values, False) or "")
        pieces.append(_render_part(m.group(1), values, True) or "")
        pos = m.end()
    pieces.append(_render_part(template[pos:], values, False) or "")
    return "".join(pieces)


def render_path(template: str, values: dict[str, str]) -> str:
    """Like render(), but a '/' inside a tag value never creates a folder."""
    safe = {k: (v or "").replace("/", "\x00") for k, v in values.items()}
    rendered = render(template, safe)
    comps = [sanitize_component(c.replace("\x00", "_")) for c in rendered.split("/") if c.strip()]
    return "/".join(comps) if comps else sanitize_component(values.get("filename", "untitled"))


@dataclass
class RenameItem:
    src: Path
    dst: Path
    status: str = "ok"         # ok | unchanged | error
    note: str = ""


def plan_renames(paths: list[str | Path], template: str, dest_root: str | Path | None = None,
                 tag_source=None) -> list[RenameItem]:
    """Work out new names. Without dest_root, files stay in their folder (only the file-name part
    of the template is used); with dest_root, the full folder structure is created there.
    `tag_source(path) -> (TagSet, QuickInfo)` can supply already-loaded tags."""
    items: list[RenameItem] = []
    taken: set[str] = set()
    for p in paths:
        src = Path(p)
        try:
            ts, qi = tag_source(src) if tag_source else tagmod.read_file(src)
            rel = render_path(template, field_values(ts, qi, src))
        except ValueError as e:
            items.append(RenameItem(src, src, "error", str(e)))
            continue
        if dest_root is None:
            rel = rel.split("/")[-1]
            base = src.parent
        else:
            base = Path(dest_root)
        dst = base / (rel + src.suffix.lower())
        if _same(dst, src):
            if dst.name == src.name:
                items.append(RenameItem(src, src, "unchanged"))
                taken.add(_key(src))
                continue
        dst = _unique(dst, src, taken)
        taken.add(_key(dst))
        items.append(RenameItem(src, dst))
    return items


def _key(p: Path) -> str:
    return os.path.normcase(str(p.absolute()))


def _same(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def _unique(dst: Path, src: Path, taken: set[str]) -> Path:
    cand, n = dst, 2
    while (cand.exists() and not _same(cand, src)) or _key(cand) in taken:
        cand = dst.with_name(f"{dst.stem} ({n}){dst.suffix}")
        n += 1
    return cand


def apply_renames(items: list[RenameItem], *, copy: bool = False, remove_empty_dirs: bool = True,
                  log_dir: str | Path | None = None) -> Path | None:
    """Move (or copy) files. Writes an undo log (moves only) and returns its path."""
    done = []
    emptied: set[Path] = set()
    for it in items:
        if it.status != "ok" or it.src == it.dst:
            continue
        it.dst.parent.mkdir(parents=True, exist_ok=True)
        if copy:
            shutil.copy2(it.src, it.dst)
        elif _same(it.dst, it.src):          # case-only rename on a case-insensitive disk
            tmp = it.src.with_name(it.src.name + ".tonearm-tmp")
            os.rename(it.src, tmp)
            os.rename(tmp, it.dst)
        else:
            shutil.move(str(it.src), str(it.dst))
            emptied.add(it.src.parent)
        done.append({"src": str(it.src), "dst": str(it.dst), "op": "copy" if copy else "move"})
        it.note = "copied" if copy else "moved"
    if remove_empty_dirs and not copy:
        for d in sorted(emptied, key=lambda p: len(p.parts), reverse=True):
            _remove_if_empty(d)
    if not done or copy:
        return None
    log_dir = Path(log_dir) if log_dir else _default_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / time.strftime("rename-%Y%m%d-%H%M%S.json")
    log.write_text(json.dumps(done, indent=1, ensure_ascii=False), encoding="utf-8")
    return log


def _remove_if_empty(d: Path) -> None:
    """Remove a folder emptied by a move (ignoring Finder/Explorer junk files), then its empty parents."""
    while True:
        try:
            entries = list(d.iterdir())
        except OSError:
            return
        if any(e.name not in JUNK_FILES for e in entries):
            return
        try:
            for e in entries:
                e.unlink()
            d.rmdir()
        except OSError:
            return
        d = d.parent


def undo(log_path: str | Path) -> list[str]:
    """Move files back to where they were. Returns problems (if any)."""
    problems = []
    entries = json.loads(Path(log_path).read_text(encoding="utf-8"))
    moved_from: set[Path] = set()
    for e in reversed(entries):
        if e.get("op") != "move":
            continue
        src, dst = Path(e["src"]), Path(e["dst"])
        if not dst.exists():
            problems.append(f"{dst} is gone")
            continue
        if src.exists() and not _same(src, dst):
            problems.append(f"{src} exists again, not overwriting")
            continue
        src.parent.mkdir(parents=True, exist_ok=True)
        if _same(src, dst):
            tmp = dst.with_name(dst.name + ".tonearm-tmp")
            os.rename(dst, tmp)
            os.rename(tmp, src)
        else:
            shutil.move(str(dst), str(src))
        moved_from.add(dst.parent)
    for d in sorted(moved_from, key=lambda p: len(p.parts), reverse=True):
        _remove_if_empty(d)
    return problems


def _default_log_dir() -> Path:
    from .settings import config_dir
    return config_dir() / "rename-logs"
