"""SACD disc images (.iso): the disc's text, its areas and tracks, and the audio frames of a track.

Ripped SACD images are decrypted copies of the disc, 2048-byte sectors, big-endian. The layout (Scarlet Book):

- Sector 510, "SACDMTOC": the master table of contents (disc and album details, where each area's TOC is).
- Sectors 511-518, "SACDText": the disc's and album's text, one sector per language.
- Each area (stereo "TWOCHTOC", multichannel "MULCHTOC") has a TOC followed by sectors found by their signature:
  track text "SACDTTxt", ISRC "SACD_IGL", track positions "SACDTRL1" and track times "SACDTRL2".
- Audio sectors hold packets (audio, supplementary data, padding) and the time code of each frame that starts in
  them. A frame is 1/75 s: plain DSD (channels x 4704 bytes, byte-interleaved, most significant bit first) or one
  DST-compressed frame.

Nothing here imports Qt or decodes audio: playback/dsd.py turns frames into sound.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

SECTOR = 2048
MASTER_TOC = 510
FPS = 75                                  # SACD frames a second
DSD64 = 64 * 44100                        # 2,822,400 bits a second per channel
PLAIN_FRAME = 4704                        # bytes per channel in a plain DSD64 frame (DSD64 / 8 / 75)

CHARSETS = {1: "ascii", 2: "latin-1", 3: "shift_jis", 4: "euc_kr", 5: "gb2312", 6: "big5", 7: "latin-1"}


class NotSacd(ValueError):
    """The file isn't an SACD disc image (or a part of it can't be read)."""


@dataclass
class SacdTrack:
    number: int                           # 1, 2, ... within its area
    start: int                            # in frames (1/75 s) from the start of the area
    frames: int                           # length in frames
    lsn: int = 0                          # first sector
    sectors: int = 0
    title: str = ""
    performer: str = ""
    songwriter: str = ""
    composer: str = ""
    arranger: str = ""
    message: str = ""
    isrc: str = ""

    @property
    def duration(self) -> float:
        return self.frames / FPS


@dataclass
class Area:
    kind: str                             # stereo | multichannel
    toc_lsn: int
    toc_size: int
    channels: int = 2
    dsd_rate: int = DSD64
    dst: bool = False                     # DST-compressed (lossless, but only decodes to PCM)
    frame_format: int = 0                 # 0 DST, 2 DSD 3-in-14, 3 DSD 3-in-16
    loudspeakers: int = 0
    start_lsn: int = 0                    # the area's audio sectors
    end_lsn: int = 0
    frames: int = 0                       # total play time
    tracks: list[SacdTrack] = field(default_factory=list)

    @property
    def name(self) -> str:
        return "Stereo" if self.kind == "stereo" else f"Multichannel ({self.channels} channels)"

    @property
    def duration(self) -> float:
        return self.frames / FPS if self.frames else sum(t.duration for t in self.tracks)

    def track(self, number: int) -> SacdTrack:
        for t in self.tracks:
            if t.number == number:
                return t
        raise NotSacd(f"This disc's {self.kind} area has no track {number}.")


@dataclass
class Disc:
    path: Path
    title: str = ""
    artist: str = ""
    publisher: str = ""
    copyright: str = ""
    album_title: str = ""                 # the set of discs this one belongs to
    album_artist: str = ""
    catalog: str = ""
    year: int = 0
    month: int = 0
    day: int = 0
    set_size: int = 1
    set_number: int = 1
    hybrid: bool = False                  # also has a CD layer
    version: str = ""
    areas: list[Area] = field(default_factory=list)

    @property
    def date(self) -> str:
        if not self.year:
            return ""
        if self.month and self.day:
            return f"{self.year:04d}-{self.month:02d}-{self.day:02d}"
        return f"{self.year:04d}"

    def area(self, kind: str | None = None) -> Area:
        """The area asked for; by default the stereo one, or the multichannel one when there is no stereo area."""
        if not self.areas:
            raise NotSacd("This disc has no audio area.")
        if kind:
            for a in self.areas:
                if a.kind == kind:
                    return a
        for a in self.areas:
            if a.kind == "stereo":
                return a
        return self.areas[0]


# --------------------------------------------------------------------------- reading the tables


def is_sacd(path: str | Path) -> bool:
    """True when the file is an SACD disc image (looks at 8 bytes only)."""
    try:
        with open(path, "rb") as f:
            f.seek(MASTER_TOC * SECTOR)
            return f.read(8) == b"SACDMTOC"
    except OSError:
        return False


def _u16(b: bytes, at: int) -> int:
    return struct.unpack_from(">H", b, at)[0]


def _u32(b: bytes, at: int) -> int:
    return struct.unpack_from(">I", b, at)[0]


def _text(b: bytes, at: int, charset: str) -> str:
    if at <= 0 or at >= len(b):
        return ""
    end = b.find(b"\0", at)
    raw = b[at:end if end >= 0 else len(b)]
    return raw.decode(charset, "replace").strip()


def _tc(b: bytes, at: int) -> int:
    """A time code (minutes, seconds, frames) in frames."""
    return b[at] * 60 * FPS + b[at + 1] * FPS + b[at + 2]


def _sectors(f, lsn: int, count: int = 1) -> bytes:
    f.seek(lsn * SECTOR)
    data = f.read(count * SECTOR)
    if len(data) < count * SECTOR:
        raise NotSacd("The disc image ends early: it may be incomplete.")
    return data


def read_disc(path: str | Path) -> Disc:
    """The disc's text, areas and tracks. Raises NotSacd when the file isn't an SACD image."""
    path = Path(path)
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size < (MASTER_TOC + 1) * SECTOR:
                raise NotSacd(f"{path.name} isn't an SACD disc image.")
            m = _sectors(f, MASTER_TOC)
            if m[:8] != b"SACDMTOC":
                raise NotSacd(f"{path.name} isn't an SACD disc image.")
            disc = Disc(path, version=f"{m[8]}.{m[9]:02d}", set_size=_u16(m, 16) or 1, set_number=_u16(m, 18) or 1,
                        catalog=m[88:104].rstrip(b"\0 ").decode("latin-1", "replace").strip(),
                        hybrid=bool(m[80] & 0x80), year=_u16(m, 120), month=m[122], day=m[123])
            charset = CHARSETS.get(m[138] & 0x07, "latin-1") if m[128] else "latin-1"
            texts = _sectors(f, MASTER_TOC + 1)
            if texts[:8] == b"SACDText":
                disc.album_title = _text(texts, _u16(texts, 16), charset)
                disc.album_artist = _text(texts, _u16(texts, 18), charset)
                disc.publisher = _text(texts, _u16(texts, 36), charset) or _text(texts, _u16(texts, 20), charset)
                disc.copyright = _text(texts, _u16(texts, 38), charset) or _text(texts, _u16(texts, 22), charset)
                disc.title = _text(texts, _u16(texts, 32), charset) or disc.album_title
                disc.artist = _text(texts, _u16(texts, 34), charset) or disc.album_artist
            for kind, at, size_at in (("stereo", 64, 84), ("multichannel", 72, 86)):
                lsn, toc_size = _u32(m, at), _u16(m, size_at)
                if lsn and toc_size:
                    area = _read_area(f, kind, lsn, toc_size)
                    if area is not None:
                        disc.areas.append(area)
    except OSError as e:
        raise NotSacd(f"Can't read {path.name}: {e.strerror or e}")
    except (struct.error, IndexError):
        raise NotSacd(f"{path.name} looks like an SACD image, but its tables can't be read: it may be damaged.")
    if not disc.areas:
        raise NotSacd(f"{path.name} has no stereo or multichannel area Tonearm can read.")
    return disc


def _read_area(f, kind: str, lsn: int, toc_size: int) -> Area | None:
    toc = _sectors(f, lsn, toc_size)
    if toc[:8] not in (b"TWOCHTOC", b"MULCHTOC"):
        return None
    fs = toc[20]
    if fs != 4:                                     # 4 = 64 x 44.1 kHz, the only rate SACD discs use
        return None
    area = Area(kind, lsn, toc_size, channels=toc[32] or 2, dsd_rate=DSD64, frame_format=toc[21] & 0x0F,
                loudspeakers=toc[33] >> 3, start_lsn=_u32(toc, 72), end_lsn=_u32(toc, 76), frames=_tc(toc, 64))
    area.dst = area.frame_format == 0
    count = toc[69]
    charset = CHARSETS.get(toc[90] & 0x07, "latin-1") if toc[80] else "latin-1"
    starts = lengths = times = durations = isrc = text_at = None
    text_sector = None
    for i in range(1, toc_size):
        s = toc[i * SECTOR:(i + 1) * SECTOR]
        sig = s[:8]
        if sig == b"SACDTRL1" and starts is None:
            starts = [_u32(s, 8 + 4 * k) for k in range(count)]
            lengths = [_u32(s, 1028 + 4 * k) for k in range(count)]
        elif sig == b"SACDTRL2" and times is None:
            times = [_tc(s, 8 + 4 * k) for k in range(count)]
            durations = [_tc(s, 1028 + 4 * k) for k in range(count)]
        elif sig == b"SACD_IGL" and isrc is None:
            isrc = [s[8 + 12 * k:20 + 12 * k].rstrip(b"\0 ").decode("latin-1", "replace") for k in range(count)]
        elif sig == b"SACDTTxt" and text_at is None:
            text_sector = i * SECTOR
            text_at = [_u16(s, 8 + 2 * k) for k in range(count)]
    if times is None:
        return None
    for k in range(count):
        t = SacdTrack(k + 1, times[k], durations[k], lsn=starts[k] if starts else 0,
                      sectors=lengths[k] if lengths else 0, isrc=(isrc[k] if isrc else "").strip())
        if text_at and text_at[k]:
            _track_text(t, toc, text_sector + text_at[k], charset)
        area.tracks.append(t)
    if not area.frames and area.tracks:
        last = area.tracks[-1]
        area.frames = last.start + last.frames
    return area


_TEXT_FIELDS = {1: "title", 2: "performer", 3: "songwriter", 4: "composer", 5: "arranger", 6: "message"}


def _track_text(t: SacdTrack, toc: bytes, at: int, charset: str) -> None:
    n = toc[at]
    p = at + 4
    for _ in range(n):
        if p >= len(toc):
            return
        kind = toc[p]
        p += 2
        end = toc.find(b"\0", p)
        if end < 0:
            return
        value = toc[p:end].decode(charset, "replace").strip()
        p = end + 1
        while p < len(toc) and toc[p] == 0:
            p += 1
        name = _TEXT_FIELDS.get(kind)
        if name and value and not getattr(t, name):
            setattr(t, name, value)


# --------------------------------------------------------------------------- audio frames


@dataclass
class _SectorHead:
    packets: list[tuple[bool, int, int]]          # (frame start, data type, length)
    times: list[int]                              # time code of each frame that starts here
    dst: bool
    body: int                                     # where the packets' payloads begin


def _head(s: bytes) -> _SectorHead:
    h = s[0]
    npk, nfi, dst = h >> 5, (h >> 2) & 7, bool(h & 1)
    p = 1
    packets = []
    for _ in range(npk):
        b0, b1 = s[p], s[p + 1]
        packets.append((bool(b0 >> 7), (b0 >> 3) & 7, ((b0 & 7) << 8) | b1))
        p += 2
    times = []
    for _ in range(nfi):
        times.append(_tc(s, p))
        p += 4 if dst else 3
    return _SectorHead(packets, times, dst, p)


AUDIO, SUPPLEMENTARY, PADDING = 2, 3, 7


class FrameReader:
    """Reads one area's audio frames: frames(start, end) yields (time code, frame bytes) in order."""

    def __init__(self, path: str | Path, area: Area):
        self.path, self.area = Path(path), area

    def _first_time(self, f, lsn: int, limit: int = 64) -> int | None:
        """The time code of the first frame starting at or after this sector."""
        for k in range(lsn, min(lsn + limit, self.area.end_lsn + 1)):
            h = _head(_sectors(f, k))
            if h.times:
                return h.times[0]
        return None

    def _find(self, f, frame: int) -> int:
        """The last sector whose first frame starts at or before `frame` (a binary search on time codes)."""
        lo, hi = self.area.start_lsn, self.area.end_lsn
        while lo < hi:
            mid = (lo + hi + 1) // 2
            t = self._first_time(f, mid)
            if t is None or t > frame:
                hi = mid - 1
            else:
                lo = mid
        return lo

    def frames(self, start: int, end: int | None = None) -> Iterator[tuple[int, bytes]]:
        """Frames with time codes from `start` up to (not including) `end`, as (time code, bytes)."""
        a = self.area
        with open(self.path, "rb") as f:
            lsn = self._find(f, start)
            cur: bytearray | None = None
            cur_t = 0
            batch = 32                              # sectors read at a time
            while lsn <= a.end_lsn:
                n = min(batch, a.end_lsn - lsn + 1)
                f.seek(lsn * SECTOR)
                block = f.read(n * SECTOR)
                if not block:
                    break
                for i in range(0, len(block) - SECTOR + 1, SECTOR):
                    s = block[i:i + SECTOR]
                    h = _head(s)
                    p, fi = h.body, 0
                    for starts, kind, length in h.packets:
                        payload = s[p:p + length]
                        p += length
                        if kind != AUDIO:
                            continue
                        if starts:
                            if cur is not None and cur_t >= start:
                                yield cur_t, bytes(cur)
                            if fi >= len(h.times):
                                cur = None
                                continue
                            cur_t = h.times[fi]
                            fi += 1
                            if end is not None and cur_t >= end:
                                return
                            cur = bytearray()
                        if cur is not None:
                            cur += payload
                lsn += n
            if cur is not None and cur_t >= start and (end is None or cur_t < end):
                yield cur_t, bytes(cur)

    def track_frames(self, track: SacdTrack, start_seconds: float = 0.0) -> Iterator[tuple[int, bytes]]:
        first = track.start + max(0, min(track.frames, int(round(start_seconds * FPS))))
        return self.frames(first, track.start + track.frames)


__all__ = ["Area", "Disc", "FrameReader", "NotSacd", "SacdTrack", "is_sacd", "read_disc", "FPS", "DSD64"]
