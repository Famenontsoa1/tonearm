"""Reading technical information about media files with ffprobe."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import formats
from .tools import CancelToken, ToolError, find_tool, run_capture


@dataclass
class AudioStream:
    index: int                 # absolute stream index in the file
    audio_index: int           # position among audio streams (for -map 0:a:N)
    codec: str
    codec_long: str = ""
    profile: str | None = None
    sample_rate: int = 0
    channels: int = 0
    channel_layout: str | None = None
    sample_fmt: str | None = None
    bits: int | None = None    # effective bit depth (lossless/PCM only)
    is_float: bool = False
    bit_rate: int | None = None
    duration: float | None = None
    language: str | None = None
    title: str | None = None
    default: bool = False
    tags: dict = field(default_factory=dict)

    @property
    def lossless(self) -> bool:
        return formats.is_lossless_codec(self.codec, self.profile)

    @property
    def dsd(self) -> bool:
        return formats.is_dsd(self.codec)

    @property
    def display_codec(self) -> str:
        return formats.codec_display(self.codec, self.profile)

    def quality_label(self) -> str:
        """Short human summary, e.g. '24-bit / 96 kHz' or '320 kbps / 44.1 kHz'."""
        rate = formats.format_rate(self.sample_rate)
        if self.dsd:
            mult = round(self.sample_rate * 8 / 44100) if self.sample_rate else 0
            return f"DSD{mult}" if mult else "DSD"
        if self.lossless:
            depth = f"{self.bits}-bit{' float' if self.is_float else ''}" if self.bits else ""
            return " / ".join(p for p in (depth, rate) if p)
        kbps = f"{round(self.bit_rate / 1000)} kbps" if self.bit_rate else ""
        return " / ".join(p for p in (kbps, rate) if p)


@dataclass
class Chapter:
    start: float
    end: float
    title: str | None = None


@dataclass
class MediaInfo:
    path: Path
    format_name: str = ""
    format_long: str = ""
    duration: float | None = None
    size: int | None = None
    bit_rate: int | None = None
    tags: dict = field(default_factory=dict)
    audio: list[AudioStream] = field(default_factory=list)
    has_video: bool = False
    has_cover: bool = False
    chapters: list[Chapter] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @property
    def primary(self) -> AudioStream | None:
        for s in self.audio:
            if s.default:
                return s
        return self.audio[0] if self.audio else None

    def stream(self, audio_index: int = 0) -> AudioStream | None:
        for s in self.audio:
            if s.audio_index == audio_index:
                return s
        return None


def _int(v) -> int | None:
    try:
        i = int(v)
        return i if i > 0 else None
    except (TypeError, ValueError):
        return None


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _lower_keys(d: dict | None) -> dict:
    return {str(k).lower(): v for k, v in (d or {}).items()}


def probe(path: str | Path, cancel: CancelToken | None = None) -> MediaInfo:
    path = Path(path)
    cmd = [find_tool("ffprobe"), "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", "-show_chapters", str(path)]
    try:
        out = run_capture(cmd, cancel=cancel)
    except ToolError as e:
        raise ToolError(f"Can't read {path.name}: {e}", e.stderr) from None
    data = json.loads(out.decode("utf-8", "replace") or "{}")
    return parse_probe(path, data)


def _bit_depth(codec: str, profile: str | None, st: dict) -> tuple[int | None, bool]:
    """Effective stored bit depth and float flag; None for lossy codecs (no fixed depth)."""
    raw = _int(st.get("bits_per_raw_sample"))
    pcm_bits, pcm_float = formats.pcm_bits_from_codec(codec)
    if pcm_bits and codec not in ("pcm_alaw", "pcm_mulaw"):
        if pcm_float:
            return pcm_bits, True
        return (raw if raw and raw <= pcm_bits else pcm_bits), False
    if formats.is_dsd(codec):
        return 1, False
    if formats.is_lossless_codec(codec, profile):
        fmt_bits, fmt_float = formats.bits_from_sample_fmt(st.get("sample_fmt"))
        if fmt_float:
            return fmt_bits, True
        return (raw or fmt_bits), False
    return None, False


def parse_probe(path: Path, data: dict) -> MediaInfo:
    fmt = data.get("format", {}) or {}
    info = MediaInfo(
        path=path,
        format_name=fmt.get("format_name", ""),
        format_long=fmt.get("format_long_name", ""),
        duration=_float(fmt.get("duration")),
        size=_int(fmt.get("size")),
        bit_rate=_int(fmt.get("bit_rate")),
        tags=_lower_keys(fmt.get("tags")),
        raw=data,
    )
    a_idx = 0
    for st in data.get("streams", []) or []:
        ctype = st.get("codec_type")
        disp = st.get("disposition", {}) or {}
        if ctype == "video":
            if disp.get("attached_pic"):
                info.has_cover = True
            else:
                info.has_video = True
            continue
        if ctype != "audio":
            continue
        codec = st.get("codec_name", "") or ""
        profile = st.get("profile")
        bits, is_float = _bit_depth(codec, profile, st)
        tags = _lower_keys(st.get("tags"))
        info.audio.append(AudioStream(
            index=int(st.get("index", 0)),
            audio_index=a_idx,
            codec=codec,
            codec_long=st.get("codec_long_name", ""),
            profile=st.get("profile"),
            sample_rate=_int(st.get("sample_rate")) or 0,
            channels=_int(st.get("channels")) or 0,
            channel_layout=st.get("channel_layout"),
            sample_fmt=st.get("sample_fmt"),
            bits=bits,
            is_float=is_float,
            bit_rate=_int(st.get("bit_rate")),
            duration=_float(st.get("duration")) or info.duration,
            language=tags.get("language"),
            title=tags.get("title"),
            default=bool(disp.get("default")),
            tags=tags,
        ))
        a_idx += 1
    # Some containers (FLAC, MKV) don't store a per-stream bitrate. The file's overall bitrate is only a
    # fair stand-in when the file is nothing but that one audio stream.
    if len(info.audio) == 1 and not info.has_video and info.audio[0].bit_rate is None and info.bit_rate:
        info.audio[0].bit_rate = info.bit_rate
    for ch in data.get("chapters", []) or []:
        start, end = _float(ch.get("start_time")), _float(ch.get("end_time"))
        if start is None or end is None:
            continue
        info.chapters.append(Chapter(start, end, _lower_keys(ch.get("tags")).get("title")))
    return info


def describe(info: MediaInfo) -> list[tuple[str, str]]:
    """Key/value rows for showing a file's technical details to a person."""
    rows: list[tuple[str, str]] = [
        ("File", info.path.name),
        ("Container", info.format_long or info.format_name),
        ("Duration", formats.format_duration(info.duration)),
        ("Size", formats.format_size(info.size)),
    ]
    if info.bit_rate:
        rows.append(("Overall bitrate", f"{round(info.bit_rate / 1000)} kbps"))
    for s in info.audio:
        label = f"Audio #{s.audio_index + 1}" + (f" ({s.language})" if s.language and s.language != "und" else "")
        detail = [s.display_codec]
        if s.profile and s.profile not in ("unknown",):
            detail.append(s.profile)
        detail.append(s.quality_label())
        if s.channels:
            detail.append(s.channel_layout or f"{s.channels} ch")
        detail.append("lossless" if s.lossless else ("DSD" if s.dsd else "lossy"))
        rows.append((label, " · ".join(d for d in detail if d)))
    if info.has_video:
        rows.append(("Video", "yes (audio can be extracted)"))
    rows.append(("Embedded cover art", "yes" if info.has_cover else "no"))
    if info.chapters:
        rows.append(("Chapters", str(len(info.chapters))))
    return rows
