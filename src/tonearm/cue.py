"""CUE sheet parsing (stand-alone .cue files and sheets embedded in FLAC files)."""

from __future__ import annotations

import re
import shlex
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .formats import AUDIO_EXTENSIONS

FRAMES_PER_SECOND = 75


@dataclass
class CueTrack:
    number: int
    file: str | None = None            # FILE entry the track's INDEX 01 lives in
    title: str | None = None
    performer: str | None = None
    songwriter: str | None = None
    isrc: str | None = None
    index0: int | None = None          # CD frames (1/75 s) from start of its file
    index1: int | None = None
    rem: dict[str, str] = field(default_factory=dict)
    index1_samples: int | None = None  # exact sample offset (binary FLAC cuesheets)

    def start_sample(self, sample_rate: int) -> int:
        if self.index1_samples is not None:
            return self.index1_samples
        return frames_to_samples(self.index1 or 0, sample_rate)


@dataclass
class CueSheet:
    path: Path | None = None
    title: str | None = None
    performer: str | None = None
    songwriter: str | None = None
    catalog: str | None = None
    rem: dict[str, str] = field(default_factory=dict)
    files: list[str] = field(default_factory=list)
    tracks: list[CueTrack] = field(default_factory=list)


def msf_to_frames(msf: str) -> int:
    m, s, f = (int(x) for x in msf.strip().split(":"))
    return (m * 60 + s) * FRAMES_PER_SECOND + f


def frames_to_samples(frames: int, sample_rate: int) -> int:
    return round(frames * sample_rate / FRAMES_PER_SECOND)


def decode_bytes(data: bytes) -> str:
    """CUE files come in many encodings (UTF-8, Windows-1252, Shift-JIS, GBK...)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # Most non-UTF-8 cue sheets are Windows-1252 (EAC on Western Windows). Accept that reading when
    # the non-ASCII characters it produces are mostly letters (é, ü, ñ...); mis-read Shift-JIS/GBK
    # turns into punctuation soup instead (‚ƒ„…Œ).
    try:
        text = data.decode("cp1252")
        odd = [c for c in text if ord(c) > 127]
        letters = sum(1 for c in odd if unicodedata.category(c).startswith("L") and c not in "ƒŠŒŽšœžŸ")
        if not odd or letters / len(odd) >= 0.85:
            return text
    except UnicodeDecodeError:
        pass
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(data).best()
        if best is not None:
            return str(best)
    except ImportError:
        pass
    return data.decode("latin-1")


def _args(rest: str) -> list[str]:
    try:
        return shlex.split(rest, posix=True)
    except ValueError:
        return rest.replace('"', "").split()


def parse_cue(text: str, path: Path | None = None) -> CueSheet:
    sheet = CueSheet(path=path)
    current_file: str | None = None
    track: CueTrack | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        cmd, _, rest = line.partition(" ")
        cmd = cmd.upper()
        if cmd == "REM":
            key, _, val = rest.strip().partition(" ")
            val = val.strip().strip('"')
            (track.rem if track else sheet.rem)[key.upper()] = val
        elif cmd == "FILE":
            # FILE "name with spaces.wav" WAVE  -> keep everything but the trailing type word
            m = re.match(r'"(.*)"\s*(\w+)?\s*$', rest.strip()) or re.match(r"(.*?)\s+(\w+)\s*$", rest.strip())
            current_file = (m.group(1) if m else rest.strip()).strip()
            sheet.files.append(current_file)
        elif cmd == "TRACK":
            a = _args(rest)
            try:
                num = int(a[0])
            except (IndexError, ValueError):
                continue
            kind = a[1].upper() if len(a) > 1 else "AUDIO"
            if kind != "AUDIO":
                track = None
                continue
            track = CueTrack(number=num, file=current_file)
            sheet.tracks.append(track)
        elif cmd == "INDEX" and track is not None:
            a = _args(rest)
            if len(a) >= 2:
                try:
                    n, frames = int(a[0]), msf_to_frames(a[1])
                except ValueError:
                    continue
                if n == 0:
                    track.index0 = frames
                elif n == 1:
                    track.index1 = frames
                    track.file = current_file          # INDEX 01 decides the track's file
        elif cmd in ("TITLE", "PERFORMER", "SONGWRITER"):
            val = " ".join(_args(rest)) if '"' not in rest else rest.strip().strip('"')
            target = track if track is not None else sheet
            setattr(target, cmd.lower(), val)
        elif cmd == "ISRC" and track is not None:
            track.isrc = rest.strip()
        elif cmd == "CATALOG":
            sheet.catalog = rest.strip()
    sheet.tracks = [t for t in sheet.tracks if t.index1 is not None]
    return sheet


CUE_ENCODINGS = ["auto", "utf-8", "cp1252", "shift_jis", "gbk", "big5", "euc-kr", "cp1251", "iso-8859-2"]


def load_cue(path: str | Path, encoding: str = "auto") -> CueSheet:
    path = Path(path)
    data = path.read_bytes()
    text = decode_bytes(data) if encoding in ("auto", "", None) else data.decode(encoding, "replace")
    return parse_cue(text, path)


def resolve_audio_file(sheet: CueSheet, name: str | None) -> Path | None:
    """Find the audio file a FILE line refers to, tolerating renamed extensions (WAV -> FLAC)."""
    if sheet.path is None:
        return None
    folder = sheet.path.parent
    if name:
        direct = folder / name
        if direct.is_file():
            return direct
        stem = Path(name).stem
        for ext in sorted(AUDIO_EXTENSIONS):
            cand = folder / (stem + ext)
            if cand.is_file():
                return cand
        lower = name.lower()
        for p in folder.iterdir():
            if p.name.lower() == lower:
                return p
    # Single FILE sheet: fall back to an audio file named like the .cue, or the only audio file.
    if len(set(sheet.files)) <= 1:
        for ext in sorted(AUDIO_EXTENSIONS):
            cand = sheet.path.with_suffix(ext)
            if cand.is_file():
                return cand
        audio = [p for p in folder.iterdir() if p.suffix.lower() in AUDIO_EXTENSIONS]
        if len(audio) == 1:
            return audio[0]
    return None


def embedded_cuesheet(path: str | Path) -> CueSheet | None:
    """A CUE sheet stored inside a FLAC file (CUESHEET tag or binary CUESHEET block)."""
    path = Path(path)
    if path.suffix.lower() != ".flac":
        return None
    try:
        from mutagen.flac import FLAC
        f = FLAC(str(path))
    except Exception:
        return None
    text = None
    if f.tags is not None:
        for key in ("CUESHEET", "cuesheet"):
            if key in f.tags:
                text = f.tags[key][0]
                break
    if text:
        sheet = parse_cue(text, path)
        sheet.files = [path.name]
        for t in sheet.tracks:
            t.file = path.name
        return sheet if sheet.tracks else None
    cs = getattr(f, "cuesheet", None)
    if cs is None or not cs.tracks:
        return None
    sr = f.info.sample_rate
    sheet = CueSheet(path=path, files=[path.name], catalog=(cs.media_catalog_number or b"").decode(
        "ascii", "replace").strip("\x00") or None)
    for t in cs.tracks:
        if t.track_number in (170, 255):          # lead-out
            continue
        start = t.start_offset
        idx1 = next((i.index_offset for i in t.indexes if i.index_number == 1), 0)
        frames = round((start + idx1) * FRAMES_PER_SECOND / sr)
        isrc = (t.isrc or b"").decode("ascii", "replace").strip("\x00") if isinstance(t.isrc, bytes) else (t.isrc or None)
        sheet.tracks.append(CueTrack(number=t.track_number, file=path.name, index1=frames, isrc=isrc or None,
                                     index1_samples=start + idx1))
    return sheet if sheet.tracks else None
