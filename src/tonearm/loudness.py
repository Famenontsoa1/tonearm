"""ReplayGain 2.0 loudness tags, measured with EBU R128 / ITU-R BS.1770.

Measuring only reads the audio; writing only adds tags. Players that support
ReplayGain use the tags to play every track (or album) at the same loudness.

Album loudness is computed exactly as if the album were one long file: the
400 ms measurement blocks of all its tracks go through the BS.1770 gating
together, so no second decoding pass is needed.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import tags as tagmod
from .jobs import JobContext
from .probe import probe
from .tools import CancelToken, ToolError, run_ffmpeg

REPLAYGAIN_REFERENCE = -18.0    # LUFS, ReplayGain 2.0
OPUS_REFERENCE = -23.0          # LUFS, R128_*_GAIN tags in Opus files (RFC 7845)
ABSOLUTE_GATE = -70.0
RELATIVE_GATE = -10.0

_M_RE = re.compile(r"lavfi\.r128\.M=(-?[\d.]+|-?inf|nan)")
_TP_RE = re.compile(r"lavfi\.r128\.true_peak=([\d.]+)")
_PEAK_DB_RE = re.compile(r"Peak level dB:\s*(-?[\d.]+|-?inf)")


@dataclass
class Measurement:
    path: Path
    integrated: float | None          # LUFS; None for silence
    sample_peak: float                # linear, 1.0 = full scale
    true_peak: float                  # linear
    blocks: np.ndarray = field(repr=False, default_factory=lambda: np.zeros(0))


def integrated_from_blocks(blocks: np.ndarray) -> float | None:
    """BS.1770 gated loudness from momentary (400 ms) block loudness values in LUFS."""
    b = blocks[np.isfinite(blocks)]
    b = b[b > ABSOLUTE_GATE]
    if b.size == 0:
        return None
    energy = 10.0 ** (b / 10.0)
    rel = 10.0 * math.log10(energy.mean()) + RELATIVE_GATE
    kept = energy[b > rel]
    if kept.size == 0:
        return None
    return 10.0 * math.log10(kept.mean())


def measure(path: str | Path, *, audio_index: int = 0, cancel: CancelToken | None = None,
            on_progress=None, duration: float | None = None) -> Measurement:
    path = Path(path)
    if duration is None:
        duration = probe(path, cancel).duration
    chain = ("ebur128=peak=true:metadata=1,ametadata=mode=print:key=lavfi.r128.M,"
             "ametadata=mode=print:key=lavfi.r128.true_peak")
    try:
        log = run_ffmpeg(["-i", str(path), "-map", f"0:a:{audio_index}", "-af",
                          chain + ",astats=metadata=0:measure_perchannel=none:measure_overall=Peak_level",
                          "-f", "null", "-"], cancel=cancel, on_progress=on_progress, duration=duration,
                         keep_stderr=True)
    except ToolError:
        # Older FFmpeg without astats measure_* options.
        log = run_ffmpeg(["-i", str(path), "-map", f"0:a:{audio_index}", "-af", chain + ",astats=metadata=0",
                          "-f", "null", "-"], cancel=cancel, on_progress=on_progress, duration=duration,
                         keep_stderr=True)
    blocks = np.array([float(v) for v in _M_RE.findall(log)], dtype=np.float64)
    tps = _TP_RE.findall(log)
    true_peak = float(tps[-1]) if tps else 0.0
    sample_peak = 0.0
    overall = log.rfind("Overall")
    peaks = _PEAK_DB_RE.findall(log[overall:] if overall >= 0 else log)
    if peaks:
        db = float(peaks[-1])
        sample_peak = 0.0 if math.isinf(db) else 10.0 ** (db / 20.0)
    return Measurement(path, integrated_from_blocks(blocks), sample_peak, max(true_peak, sample_peak), blocks)


@dataclass
class LoudnessOptions:
    album_mode: str = "tags"     # tags | folder | none
    peak: str = "sample"         # sample | true
    write: bool = True
    id3_version: int = 3


@dataclass
class LoudnessResult:
    path: Path
    integrated: float | None = None
    peak: float | None = None
    track_gain: float | None = None
    album: str | None = None
    album_integrated: float | None = None
    album_gain: float | None = None
    album_peak: float | None = None
    written: bool = False
    error: str | None = None


def album_key(path: Path, mode: str) -> tuple[str, str] | None:
    """(grouping key, display label) of the album a file belongs to, or None."""
    if mode == "none":
        return None
    if mode == "folder":
        return str(path.parent), path.parent.name
    ts = tagmod.read_tags(path)
    album = ts.first("album").strip()
    if not album:
        return None
    artist = (ts.first("albumartist") or ts.first("artist")).strip()
    return f"{artist.lower()}\x00{album.lower()}", (f"{artist} – {album}" if artist else album)


def compute(measurements: list[Measurement], opts: LoudnessOptions) -> list[LoudnessResult]:
    results: list[LoudnessResult] = []
    groups: dict[str, list[int]] = {}
    labels: dict[str, str] = {}
    for i, m in enumerate(measurements):
        r = LoudnessResult(m.path, m.integrated, m.true_peak if opts.peak == "true" else m.sample_peak)
        if m.integrated is not None:
            r.track_gain = REPLAYGAIN_REFERENCE - m.integrated
        else:
            r.error = "silent (no loudness to measure)"
        key = album_key(m.path, opts.album_mode)
        if key is not None:
            groups.setdefault(key[0], []).append(i)
            labels.setdefault(key[0], key[1])
        results.append(r)
    for key, idxs in groups.items():
        blocks = np.concatenate([measurements[i].blocks for i in idxs]) if idxs else np.zeros(0)
        integ = integrated_from_blocks(blocks)
        peak = max((results[i].peak or 0.0) for i in idxs)
        label = labels[key]
        for i in idxs:
            results[i].album = label
            results[i].album_integrated = integ
            results[i].album_gain = (REPLAYGAIN_REFERENCE - integ) if integ is not None else None
            results[i].album_peak = peak
    return results


def _fmt_gain(db: float) -> str:
    return f"{db:.2f} dB"


def _r128(db_rg: float) -> str:
    q = int(round((db_rg - (REPLAYGAIN_REFERENCE - OPUS_REFERENCE)) * 256))
    return str(max(-32768, min(32767, q)))


def write_result(r: LoudnessResult, id3_version: int = 3) -> bool:
    if r.track_gain is None:
        return False
    is_opus = r.path.suffix.lower() == ".opus"
    changes: dict[str, object] = {}
    if is_opus:
        changes.update({"r128_track_gain": _r128(r.track_gain),
                        "r128_album_gain": _r128(r.album_gain) if r.album_gain is not None else None,
                        "replaygain_track_gain": None, "replaygain_track_peak": None,
                        "replaygain_album_gain": None, "replaygain_album_peak": None})
    else:
        changes.update({"replaygain_track_gain": _fmt_gain(r.track_gain),
                        "replaygain_track_peak": f"{r.peak or 0.0:.6f}",
                        "replaygain_album_gain": _fmt_gain(r.album_gain) if r.album_gain is not None else None,
                        "replaygain_album_peak": f"{r.album_peak:.6f}" if r.album_gain is not None else None})
    tagmod.update_tags(r.path, changes, id3_version=id3_version)
    r.written = True
    return True


def clear_replaygain(path: str | Path, id3_version: int = 3) -> bool:
    return tagmod.update_tags(path, {k: None for k in tagmod.REPLAYGAIN_KEYS}, id3_version=id3_version)


def analyze(paths: list[str | Path], opts: LoudnessOptions, ctx: JobContext | None = None) -> list[LoudnessResult]:
    """Measure, compute track/album gains and (optionally) write tags — sequential convenience API."""
    ctx = ctx or JobContext()
    ms = []
    for i, p in enumerate(paths):
        ctx.check()
        ms.append(measure(p, cancel=ctx.cancel, on_progress=lambda f, i=i: ctx.progress((i + f) / len(paths))))
    results = compute(ms, opts)
    if opts.write:
        for r in results:
            write_result(r, opts.id3_version)
    return results
