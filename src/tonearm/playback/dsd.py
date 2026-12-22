"""DSD on its way to the sound card: reading DSF, DFF and SACD audio as plain DSD bytes, packing them as DoP, and the
FFmpeg commands that convert DSD to PCM.

Two ways out (outputs.describe says which one is in use):

- Converted to PCM (always possible): FFmpeg's DSD decoder (DST decoder for compressed discs and DFF files) gives
  float PCM at an eighth of the DSD rate, resampled to 176.4 kHz (88.2 or 44.1 kHz when a device in bit-perfect mode
  can't take that). The level stays as FFmpeg gives it: SACD's 0 dB is about 6 dB below PCM full scale.
- DoP, "DSD over PCM" (bit-perfect mode, when the person turned it on): the DSD bits themselves, 16 per channel in
  each 24-bit PCM sample, with a marker byte the DAC recognises. Tonearm reads them itself, no FFmpeg. DST can't be
  sent this way: FFmpeg's DST decoder only gives PCM.

SACD images: FFmpeg can't open them, so the frames come from tonearm.sacd and are piped in: plain DSD as raw bytes,
DST frames wrapped in a minimal NUT stream (FFmpeg's own container, which keeps the frame boundaries DST needs).

Converting works on a stretch of DSD at a time (it's a filter), so a track converted on its own starts from silence and
fades into it: a click wherever the music carries on across a track change. PcmFeed gives FFmpeg the moment before and
after each track too, and says which part of the result is the track. Nothing here imports Qt.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

import numpy as np

from .. import sacd

PCM_RATE = 176400                      # DSD64 converted to PCM: 4 x 44.1 kHz
PCM_FALLBACK = (88200, 44100)          # for devices that can't take 176.4 kHz in bit-perfect mode
DOP_MARKERS = (0x05, 0xFA)
DSD_IDLE = 0x69                        # DSD silence: an even pattern of ones and zeros, never all zeros
READ = 1 << 16                         # bytes per channel read at a time

_BITREV = np.array([int(f"{i:08b}"[::-1], 2) for i in range(256)], dtype=np.uint8)


def dsd_name(rate: int) -> str:
    """'DSD64' for 2.8224 MHz, 'DSD128'..."""
    return f"DSD{round(rate / 44100)}" if rate else "DSD"


# --------------------------------------------------------------------------- what a DSD source is


@dataclass
class DsdSource:
    kind: str                          # dsf | dff | sacd
    path: str
    channels: int
    rate: int                          # DSD rate, bits a second per channel
    dst: bool = False
    duration: float | None = None
    # dsf
    data_at: int = 0
    block: int = 4096
    lsb_first: bool = True
    samples: int = 0
    # dff
    data_size: int = 0
    # sacd
    disc: sacd.Disc | None = None
    area: sacd.Area | None = None
    track: sacd.SacdTrack | None = None

    @property
    def dop_possible(self) -> bool:
        return not self.dst

    @property
    def size(self) -> int:
        """Bytes per channel of a DSF or plain DFF file."""
        return (self.samples + 7) // 8 if self.kind == "dsf" else self.data_size // self.channels


def read_dsf(path: str | Path) -> DsdSource:
    with open(path, "rb") as f:
        head = f.read(28)
        if head[:4] != b"DSD ":
            raise ValueError("Not a DSF file")
        fmt = f.read(52)
        if fmt[:4] != b"fmt ":
            raise ValueError("Not a DSF file")
        (_, _, _, _, _, channels, rate, bits, samples, block, _) = struct.unpack("<4sQIIIIIIQII", fmt)
        f.seek(28 + struct.unpack_from("<Q", fmt, 4)[0])
        data = f.read(12)
        if data[:4] != b"data":
            raise ValueError("Not a DSF file")
        at = f.tell()
    return DsdSource("dsf", str(path), channels, rate, data_at=at, block=block, lsb_first=bits == 1,
                     samples=samples, duration=samples / rate if rate else None)


def read_dff(path: str | Path) -> DsdSource:
    """DSDIFF: big-endian chunks in a FRM8 form. Plain DSD ("DSD " chunk) or DST-compressed ("DST " chunk)."""
    src = DsdSource("dff", str(path), 2, 0)
    with open(path, "rb") as f:
        head = f.read(16)
        if head[:4] != b"FRM8" or head[12:16] != b"DSD ":
            raise ValueError("Not a DFF file")
        end = 12 + struct.unpack_from(">Q", head, 4)[0]
        pos = 16
        while pos + 12 <= end:
            f.seek(pos)
            ck = f.read(12)
            if len(ck) < 12:
                break
            cid, size = ck[:4], struct.unpack_from(">Q", ck, 4)[0]
            body = pos + 12
            if cid == b"PROP":
                f.seek(body + 4)                       # "SND "
                sub = body + 4
                while sub + 12 <= body + size:
                    f.seek(sub)
                    sh = f.read(12)
                    sid, ssize = sh[:4], struct.unpack_from(">Q", sh, 4)[0]
                    data = f.read(min(ssize, 64))
                    if sid == b"FS  ":
                        src.rate = struct.unpack_from(">I", data)[0]
                    elif sid == b"CHNL":
                        src.channels = struct.unpack_from(">H", data)[0]
                    elif sid == b"CMPR":
                        src.dst = data[:4] == b"DST "
                    sub += 12 + ssize + (ssize & 1)
            elif cid == b"DSD ":
                src.data_at, src.data_size = body, size
            elif cid == b"DST ":
                src.dst = True
            pos = body + size + (size & 1)
    if src.rate and src.data_size and src.channels:
        src.duration = src.data_size * 8 / src.channels / src.rate
    return src


def sacd_source(path: str | Path, track_number: int, area_kind: str = "", disc: sacd.Disc | None = None) -> DsdSource:
    disc = disc or sacd.read_disc(path)
    area = disc.area(area_kind or None)
    track = area.track(track_number or 1)
    return DsdSource("sacd", str(path), area.channels, area.dsd_rate, dst=area.dst, duration=track.duration,
                     disc=disc, area=area, track=track)


def open_source(path: str | Path, codec: str = "", track_number: int = 0, area_kind: str = "",
                disc: sacd.Disc | None = None) -> DsdSource:
    """What a DSD file or SACD track holds. Raises ValueError (or sacd.NotSacd) when it can't be read."""
    suffix = Path(path).suffix.lower()
    if track_number or suffix == ".iso":
        return sacd_source(path, track_number, area_kind, disc)
    if suffix == ".dsf":
        return read_dsf(path)
    if suffix in (".dff", ".dsdiff"):
        return read_dff(path)
    raise ValueError(f"Not a DSD file: {Path(path).name}")


# --------------------------------------------------------------------------- plain DSD bytes


def dsd_chunks(src: DsdSource, start: float = 0.0) -> Iterator[np.ndarray]:
    """The DSD bytes from `start` (seconds), as arrays of shape (bytes, channels): most significant bit first, oldest
    first. Not for DST sources."""
    if src.dst:
        raise ValueError("DST-compressed DSD can't be read as plain DSD")
    if src.kind != "sacd":
        yield from _file_chunks(src, int(start * src.rate) // 8)
    else:
        reader = sacd.FrameReader(src.path, src.area)
        ch = src.channels
        for _, frame in reader.track_frames(src.track, start):
            n = len(frame) // ch * ch
            yield np.frombuffer(frame, dtype=np.uint8, count=n).reshape(-1, ch)


def _file_chunks(src: DsdSource, first: int) -> Iterator[np.ndarray]:
    """A DSF or plain DFF file from byte `first` of each channel."""
    first = max(0, min(src.size, first))
    return _dsf_chunks(src, first) if src.kind == "dsf" else _dff_chunks(src, first)


def _dsf_chunks(src: DsdSource, first: int) -> Iterator[np.ndarray]:
    ch, block = src.channels, src.block
    total = src.size                               # what holds audio (the last block is padded)
    group = block * ch
    g = first // block
    skip = first - g * block
    left = total - g * block
    with open(src.path, "rb") as f:
        f.seek(src.data_at + g * group)
        per = max(1, READ // block)
        while left > 0:
            raw = f.read(group * per)
            n = len(raw) // group
            if n == 0:
                break
            a = np.frombuffer(raw, dtype=np.uint8, count=n * group).reshape(n, ch, block)
            a = a.transpose(0, 2, 1).reshape(n * block, ch)      # blocks per channel -> time order
            if src.lsb_first:
                a = _BITREV[a]
            a = a[skip:min(len(a), skip + left)]
            left -= len(a)
            skip = 0
            if len(a):
                yield np.ascontiguousarray(a)


def _dff_chunks(src: DsdSource, first: int) -> Iterator[np.ndarray]:
    ch = src.channels
    first *= ch
    left = src.data_size - first
    with open(src.path, "rb") as f:
        f.seek(src.data_at + first)
        while left > 0:
            raw = f.read(min(left, READ * ch))
            n = len(raw) // ch * ch
            if n == 0:
                break
            left -= len(raw)
            yield np.frombuffer(raw, dtype=np.uint8, count=n).reshape(-1, ch)


# --------------------------------------------------------------------------- DoP


class DopPacker:
    """Plain DSD bytes into DoP frames: per channel and frame, a marker byte on top and 16 DSD bits below (the older
    byte above the newer one). The markers are written again by the engine as the samples go out (they alternate
    0x05 / 0xFA frame by frame, also across silence), so here they are left at 0x05."""

    def __init__(self, channels_in: int, channels_out: int, dtype: str):
        if dtype not in ("int24", "int32"):
            raise ValueError("DoP needs 24- or 32-bit samples")
        self.cin, self.cout, self.dtype = channels_in, channels_out, dtype
        self.width = 3 if dtype == "int24" else 4
        self._left: np.ndarray | None = None

    def pack(self, a: np.ndarray) -> bytes:
        if self._left is not None:
            a = np.concatenate([self._left, a])
            self._left = None
        n = len(a) // 2 * 2
        if n < len(a):
            self._left = a[n:].copy()
        if n == 0:
            return b""
        older, newer = a[0:n:2], a[1:n:2]
        if self.cout > self.cin:                   # mono on both speakers: exact copies
            reps = -(-self.cout // self.cin)
            older = np.tile(older, (1, reps))[:, :self.cout]
            newer = np.tile(newer, (1, reps))[:, :self.cout]
        out = np.zeros((n // 2, self.cout, self.width), dtype=np.uint8)
        o = self.width - 3                         # 32-bit: a zero byte at the bottom
        out[..., o] = newer
        out[..., o + 1] = older
        out[..., o + 2] = DOP_MARKERS[0]
        return out.tobytes()


def dop_rate(dsd_rate: int) -> int:
    return dsd_rate // 16


class DopStamper:
    """Writes the alternating DoP markers into what goes to the sound card, and DoP silence where there's nothing to
    play: keeps the DAC locked in DSD mode across pauses and gaps."""

    def __init__(self, channels: int, dtype: str):
        self.channels = channels
        self.width = 3 if dtype == "int24" else 4
        self.frame_bytes = self.width * channels
        self.phase = 0
        n = 1 << 14
        self._marks = (np.tile(np.array(DOP_MARKERS, dtype=np.uint8), n // 2 + 1)[:n],
                       np.tile(np.array(DOP_MARKERS[::-1], dtype=np.uint8), n // 2 + 1)[:n])

    def silence(self, out, a: int, b: int) -> None:
        """Bytes a..b of `out` (frame-aligned) become DoP silence (the markers come with stamp())."""
        arr = np.frombuffer(out, dtype=np.uint8, count=b, offset=0)[a:b].reshape(-1, self.channels, self.width)
        o = self.width - 3
        if o:
            arr[..., 0] = 0
        arr[..., o] = DSD_IDLE
        arr[..., o + 1] = DSD_IDLE

    def stamp(self, out, frames: int) -> None:
        arr = np.frombuffer(out, dtype=np.uint8, count=frames * self.frame_bytes).reshape(frames, self.channels,
                                                                                          self.width)
        col = self.width - 1
        done = 0
        while done < frames:
            k = min(frames - done, len(self._marks[0]))
            marks = self._marks[(self.phase + done) & 1][:k]
            arr[done:done + k, :, col] = marks[:, None]
            done += k
        self.phase = (self.phase + frames) & 1


# --------------------------------------------------------------------------- SACD frames for FFmpeg


def _crc_table() -> list[int]:
    t = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if c & 0x80000000 else (c << 1) & 0xFFFFFFFF
        t.append(c)
    return t


_CRC_TABLE = _crc_table()


def nut_crc(data: bytes, c: int = 0) -> int:
    """CRC-32 as NUT uses it: polynomial 0x04C11DB7, most significant bit first, start 0, no final xor."""
    t = _CRC_TABLE
    for byte in data:
        c = ((c << 8) & 0xFFFFFFFF) ^ t[((c >> 24) ^ byte) & 0xFF]
    return c


def _v(n: int) -> bytes:
    """NUT variable-length unsigned number."""
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def _s(n: int) -> bytes:
    return _v(2 * n - 1 if n > 0 else -2 * n)


def _vb(b: bytes) -> bytes:
    return _v(len(b)) + b


_MAIN, _STREAM, _SYNC = 0x4E4D7A561F5F04AD, 0x4E5311405BF2F9DB, 0x4E4BE4ADEECA4569
_KEY, _CODED_PTS, _SIZE_MSB, _INVALID = 1, 8, 32, 8192
_SYNC_EVERY = 60000                    # bytes between syncpoints (NUT wants one at least every max_distance)


def _packet(code: int, body: bytes) -> bytes:
    fwd = len(body) + 4
    head = struct.pack(">Q", code) + _v(fwd)
    if fwd > 4096:
        head += struct.pack(">I", nut_crc(head))
    return head + body + struct.pack(">I", nut_crc(body))


def nut_header(rate: int, channels: int, fourcc: bytes = b"DST ") -> bytes:
    """A NUT file header for one audio stream of 1/75 s frames. `rate` is the DSD rate / 8 (FFmpeg's DSD rate)."""
    main = _v(3) + _v(1) + _v(65536) + _v(1) + _v(1) + _v(sacd.FPS)
    main += _v(_KEY | _CODED_PTS | _SIZE_MSB) + _v(6) + _s(0) + _v(1) + _v(0) + _v(0) + _v(0) + _v(1)
    main += _v(_INVALID) + _v(6) + _s(0) + _v(1) + _v(0) + _v(0) + _v(0) + _v(254)
    main += _v(0)
    stream = (_v(0) + _v(1) + _vb(fourcc) + _v(0) + _v(7) + _v(1 << 20) + _v(0) + _v(0) + _vb(b"")
              + _v(rate) + _v(1) + _v(channels))
    return b"nut/multimedia container\0" + _packet(_MAIN, main) + _packet(_STREAM, stream)


def _nut(rate: int, channels: int, frames: Iterable[bytes]) -> Iterator[bytes]:
    header = nut_header(rate // 8, channels)
    yield header
    pos = len(header)
    last_sync = None
    for pts, frame in enumerate(frames):
        out = b""
        if last_sync is None or pos - last_sync > _SYNC_EVERY:
            back = 0 if last_sync is None else (pos - last_sync) // 16
            out = _packet(_SYNC, _v(pts) + _v(back))
            last_sync = pos
        out += b"\x00" + _v(pts + 128) + _v(len(frame)) + frame
        pos += len(out)
        yield out


def nut_stream(src: DsdSource, start: float = 0.0) -> Iterator[bytes]:
    """An SACD track's DST frames as a NUT stream FFmpeg's DST decoder can read from a pipe."""
    return _nut(src.rate, src.channels, raw_stream(src, start))


def raw_stream(src: DsdSource, start: float = 0.0) -> Iterator[bytes]:
    """An SACD track's frames as they are on the disc (plain DSD: interleaved, most significant bit first)."""
    reader = sacd.FrameReader(src.path, src.area)
    for _, frame in reader.track_frames(src.track, start):
        yield frame


def _pipe_args(src: DsdSource) -> list[str]:
    if src.dst:
        return ["-f", "nut", "-c:a", "dst", "-i", "pipe:0"]
    return ["-f", "u8", "-ar", str(src.rate // 8), "-ac", str(src.channels), "-c:a", "dsd_msbf", "-i", "pipe:0"]


def ffmpeg_input(src: DsdSource, start: float = 0.0) -> tuple[list[str], Iterator[bytes] | None]:
    """FFmpeg's input arguments for this source on its own, and what to pipe into it (None when FFmpeg reads the
    file)."""
    if src.kind != "sacd":
        args = ["-ss", f"{start:.6f}"] if start > 0 else []
        return args + ["-i", src.path], None
    return _pipe_args(src), nut_stream(src, start) if src.dst else raw_stream(src, start)


class PcmFeed:
    """A track for FFmpeg to convert to PCM, with 1/75 s of what comes before and after it, so tracks that run into
    each other still do once converted. Pipe `chunks` into FFmpeg (started with `args`), then keep only the part of
    its output that span() gives.

    On a disc the neighbours are the frames around the track. For DSF and DFF files they are the file that just
    played (`before`) and the one `after` returns when this one has been read (None when nothing follows)."""

    def __init__(self, src: DsdSource, start: float = 0.0, before: DsdSource | None = None,
                 after: Callable[[], DsdSource | None] | None = None):
        self.src, self.args = src, _pipe_args(src)
        self.lead = 0                      # bytes per channel ahead of the start: known once the first chunk is read
        self._roll = src.rate // 8 // sacd.FPS
        if src.kind == "sacd":
            t = src.track
            self._first = t.start + max(0, min(t.frames, int(round(start * sacd.FPS))))
            self._end = t.start + t.frames
            self.length = (self._end - self._first) * self._roll
            self.chunks = self._disc()
            if src.dst:
                self.chunks = _nut(src.rate, src.channels, self.chunks)
        else:
            self._first = max(0, min(src.size, int(start * src.rate) // 8))
            self.length = src.size - self._first
            self.chunks = self._file(before, after)

    @staticmethod
    def handles(src: DsdSource) -> bool:
        """Discs always (FFmpeg can't open them); plain mono and stereo files. FFmpeg reads the rest itself: it knows
        a surround file's speakers, and DST files don't come as plain DSD."""
        return src.kind == "sacd" or (not src.dst and src.channels <= 2)

    def span(self, rate: int) -> tuple[int, int]:
        """(samples to drop, samples to keep) of the PCM at `rate`. Ask after FFmpeg's first output."""
        per_byte = 8 * rate / self.src.rate
        return round(self.lead * per_byte), round(self.length * per_byte)

    def _disc(self) -> Iterator[bytes]:
        reader = sacd.FrameReader(self.src.path, self.src.area)
        for t, frame in reader.frames(max(0, self._first - 1), self._end + 1):
            if t < self._first:
                self.lead += self._roll
            yield frame

    def _file(self, before: DsdSource | None, after) -> Iterator[bytes]:
        src, first = self.src, self._first
        if first:
            self.lead = min(first, self._roll)
        elif before is not None and self._joins(before):
            lead = self._edge(before, before.size - self._roll)
            self.lead = len(lead) // src.channels
            if lead:
                yield lead
        got = 0
        for a in _file_chunks(src, first - self.lead if first else 0):
            got += len(a)
            yield a.tobytes()
        nxt = after() if after is not None else None
        if nxt is not None and self._joins(nxt) and got == src.size - (first - self.lead if first else 0):
            yield self._edge(nxt, 0)

    def _joins(self, other: DsdSource) -> bool:
        return (other.kind != "sacd" and not other.dst and other.rate == self.src.rate
                and other.channels == self.src.channels)

    def _edge(self, other: DsdSource, first: int) -> bytes:
        """1/75 s of a neighbouring file. Nothing when it can't be read: that file's own turn reports why."""
        try:
            a = next(_file_chunks(other, first), None)
        except (OSError, ValueError):
            return b""
        return a[:self._roll].tobytes() if a is not None else b""


__all__ = ["DopPacker", "DopStamper", "DsdSource", "PcmFeed", "PCM_RATE", "PCM_FALLBACK", "dop_rate", "dsd_chunks",
           "dsd_name", "ffmpeg_input", "nut_header", "nut_stream", "open_source", "raw_stream", "read_dff",
           "read_dsf", "sacd_source"]
