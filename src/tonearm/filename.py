"""Reading tags out of file and folder names, e.g. 'Artist/Album/01 - Title.flac'."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# placeholder -> (tag key, regex)
PLACEHOLDERS: dict[str, tuple[str | None, str]] = {
    "track": ("tracknumber", r"\d{1,3}"),
    "tracknumber": ("tracknumber", r"\d{1,3}"),
    "tracktotal": ("tracktotal", r"\d{1,3}"),
    "disc": ("discnumber", r"\d{1,2}"),
    "discnumber": ("discnumber", r"\d{1,2}"),
    "disctotal": ("disctotal", r"\d{1,2}"),
    "year": ("date", r"\d{4}"),
    "date": ("date", r"\d{4}(?:-\d{2}(?:-\d{2})?)?"),
    "title": ("title", r".+?"),
    "artist": ("artist", r".+?"),
    "album": ("album", r".+?"),
    "albumartist": ("albumartist", r".+?"),
    "genre": ("genre", r".+?"),
    "composer": ("composer", r".+?"),
    "comment": ("comment", r".+?"),
    "ignore": (None, r".*?"),
    "*": (None, r".*?"),
}

PRESETS = [
    "{track} - {artist} - {title}",
    "{track}. {artist} - {title}",
    "{track} - {title}",
    "{track}. {title}",
    "{track} {title}",
    "{artist} - {title}",
    "{disc}-{track} {title}",
    "{disc}-{track} - {title}",
    "{artist}/{album}/{track} - {title}",
    "{artist}/{album} ({year})/{track} - {title}",
    "{artist} - {album}/{track} - {title}",
]

_TOKEN = re.compile(r"\{([a-z*]+)\}")


@dataclass
class CompiledPattern:
    pattern: str
    regex: re.Pattern
    components: int
    groups: dict[str, str]   # regex group name -> tag key


def compile_pattern(pattern: str) -> CompiledPattern:
    pattern = pattern.strip().strip("/")
    if not pattern:
        raise ValueError("Empty pattern.")
    parts = pattern.split("/")
    groups: dict[str, str] = {}
    regex_parts = []
    counter = 0
    for comp in parts:
        out = []
        pos = 0
        for m in _TOKEN.finditer(comp):
            out.append(_literal(comp[pos:m.start()]))
            name = m.group(1)
            if name not in PLACEHOLDERS:
                raise ValueError(f"Unknown field {{{name}}}. Known: " + ", ".join(
                    "{" + k + "}" for k in PLACEHOLDERS if k != "*"))
            key, rx = PLACEHOLDERS[name]
            gname = f"g{counter}"
            counter += 1
            if key:
                groups[gname] = key
            out.append(f"(?P<{gname}>{rx})")
            pos = m.end()
        out.append(_literal(comp[pos:]))
        regex_parts.append("".join(out))
    regex = re.compile("/".join(regex_parts), re.IGNORECASE)
    return CompiledPattern(pattern, regex, len(parts), groups)


def _literal(text: str) -> str:
    # Be forgiving about spacing and underscores around separators: "01-Title", "01 - Title", "01_-_Title".
    pieces = re.split(r"\s+", text)
    return r"[\s_]*".join(re.escape(p) for p in pieces)


def _subject(path: Path, components: int) -> str:
    p = Path(path)
    parts = list(p.parent.parts[-(components - 1):]) if components > 1 else []
    return "/".join(parts + [p.stem])


def parse(path: str | Path, pattern: str | CompiledPattern, *, underscores_to_spaces: bool = True) -> dict[str, str] | None:
    cp = pattern if isinstance(pattern, CompiledPattern) else compile_pattern(pattern)
    m = cp.regex.fullmatch(_subject(Path(path), cp.components))
    if not m:
        return None
    out: dict[str, str] = {}
    for gname, key in cp.groups.items():
        val = m.group(gname)
        if val is None:
            continue
        if underscores_to_spaces:
            val = val.replace("_", " ")
        val = re.sub(r"\s+", " ", val).strip()
        if key in ("tracknumber", "tracktotal", "discnumber", "disctotal") and val.isdigit():
            val = str(int(val))
        if val:
            out[key] = val
    return out


def guess_pattern(paths: list[str | Path]) -> str | None:
    """The preset that matches the most files (ties: the one that extracts more fields)."""
    best, best_score = None, (0, 0)
    for preset in PRESETS:
        cp = compile_pattern(preset)
        hits = [parse(p, cp) for p in paths]
        matched = sum(1 for h in hits if h)
        fields = sum(len(h) for h in hits if h)
        score = (matched, fields)
        if matched and score > best_score:
            best, best_score = preset, score
    return best
