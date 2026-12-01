"""Spectrograms and 'is this really lossless?' checks.

Lossy encoders throw away high frequencies with a steep low-pass filter, so a
FLAC made from an MP3 shows a brick wall around 16-20 kHz. Upsampled "hi-res"
files show the same wall at ~22 kHz, and "24-bit" files padded from 16-bit have
their lowest 8 bits always zero. These are strong hints, not proof: some
recordings genuinely have little treble.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .probe import probe
from .tools import CancelToken, find_tool, run_capture, run_ffmpeg


# FFmpeg's showspectrumpic keeps every decoded sample (32-bit float, every channel) in memory until the file ends:
# a 4-minute 192 kHz stereo file took 450 MB, a 3-minute DSD64 file 560 MB, and an hour of hi-res would take
# gigabytes. So pictures are drawn from a mono mix, and a file with more samples than this is drawn from evenly
# spaced slices, one per pixel column; a CD-quality track up to 18 minutes is still drawn whole. Each slice fades
# in and out: joined bluntly, the cuts drew faint lines across the empty band above a lossy file's cutoff.
SPECTROGRAM_SAMPLES = 48_000_000          # about 190 MB


def spectrogram_slices(duration: float | None, sample_rate: int | None, width: int = 1200) -> tuple[int, int] | None:
    """(samples per slice, one slice kept in this many) when a file is too long to draw whole, else None."""
    if not duration or not sample_rate or duration * sample_rate <= SPECTROGRAM_SAMPLES:
        return None
    column = duration * sample_rate / width                  # samples per pixel column
    every = math.ceil(column / (SPECTROGRAM_SAMPLES / width))  # at least 2
    return max(1, int(column / every)), every


def spectrogram_png(path: str | Path, out_png: str | Path, *, audio_index: int = 0, width: int = 1200,
                    height: int = 480, cancel: CancelToken | None = None, legend: bool = True,
                    color: str = "intensity", info=None) -> Path:
    """Render a spectrogram of the whole file (FFmpeg showspectrumpic) from a mono mix of its channels.

    With legend=True FFmpeg draws frequency/time axes around it, except for a file drawn from slices (see
    SPECTROGRAM_SAMPLES), whose time axis would be wrong. Without them the image is exactly width x height: time
    left to right, frequency from 0 Hz (bottom) to half the decoded sample rate (top), linear. For DSD the decoded
    rate is an eighth of the DSD rate. `info` is the file's probe() result, if the caller has it."""
    out_png = Path(out_png)
    info = info or probe(path, cancel=cancel)
    st = info.stream(audio_index)
    if st is None:
        raise ValueError("There's no audio in this file to draw.")
    pre = "aformat=channel_layouts=mono"
    slices = spectrogram_slices(info.duration, st.sample_rate, width)
    if slices:
        n, every = slices                     # slices of exactly n samples, each faded in and out over 10% of it
        pre += (f",asetnsamples=n={n}:p=0,aselect='not(mod(n,{every}))',asetpts=N/SR/TB,"
                f"aeval=exprs='val(0)*pow(min(1,sin(PI*mod(n,{n})/{n})/sin(PI*0.1)),2)':c=same")
        legend = False
    graph = (f"[0:a:{audio_index}]{pre},showspectrumpic=s={width}x{height}:legend={1 if legend else 0}:"
             f"mode=combined:scale=log:color={color}:fscale=lin[v]")
    run_ffmpeg(["-i", str(path), "-filter_complex", graph, "-map", "[v]", "-frames:v", "1",
                "-update", "1", str(out_png)], cancel=cancel)
    return out_png


# LAME's default low-pass by bitrate (approximate), used to describe a cutoff in plain words.
_CUTOFF_HINTS = [
    (11500, "a very low bitrate (≤ 64 kbps)"),
    (15500, "about 96 kbps"),
    (17200, "about 128 kbps MP3"),
    (18000, "about 160 kbps"),
    (19000, "about 192 kbps (or AAC)"),
    (20000, "about 224–256 kbps / VBR V0"),
    (20800, "about 320 kbps MP3"),
]


def describe_cutoff(hz: float) -> str:
    for limit, text in _CUTOFF_HINTS:
        if hz <= limit:
            return text
    return "a high-bitrate lossy encoder"


@dataclass
class Authenticity:
    path: Path
    verdict: str = "inconclusive"     # genuine | suspect | upsampled | padded | inconclusive | lossy | dsd
    messages: list[str] = field(default_factory=list)
    sample_rate: int = 0
    cutoff_hz: float | None = None
    sharp_cutoff: bool = False
    declared_bits: int | None = None
    used_bits: int | None = None

    def summary(self) -> str:
        return self.messages[0] if self.messages else self.verdict

    def short(self) -> str:
        """A few words for a status column (the full explanation is in summary())."""
        if self.verdict == "genuine":
            return "Looks genuine"
        if self.verdict == "upsampled":
            return "Probably upsampled"
        if self.verdict == "padded":
            return f"Padded {self.used_bits}-bit" if self.used_bits else "Padded"
        if self.verdict == "suspect" and self.cutoff_hz:
            return f"Probably from lossy (cutoff {self.cutoff_hz / 1000:.1f} kHz)"
        if self.verdict == "suspect":
            return "Probably from lossy"
        if self.verdict == "lossy":
            return "Lossy file, no issues found"
        if self.verdict == "dsd":
            return "DSD: check doesn't apply"
        return "Inconclusive"


def _decode(path: Path, audio_index: int, start: float, seconds: float, fmt: str, codec: str,
            mono: bool, cancel: CancelToken | None) -> bytes:
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-t", f"{seconds:.3f}", "-i", str(path), "-map", f"0:a:{audio_index}"]
    if mono:
        cmd += ["-ac", "1"]
    cmd += ["-c:a", codec, "-f", fmt, "-"]
    return run_capture(cmd, cancel=cancel)


def power_spectrum(x: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """Averaged power spectrum in dB (Welch, Hann window, 50% overlap)."""
    nfft = 8192 if sr <= 48000 else (16384 if sr <= 96000 else 32768)
    if len(x) < nfft * 2:
        raise ValueError("Too little audio to analyse.")
    hop = nfft // 2
    n_frames = 1 + (len(x) - nfft) // hop
    step = max(1, n_frames // 400)               # cap the work on long excerpts
    win = np.hanning(nfft).astype(np.float32)
    acc = np.zeros(nfft // 2 + 1, dtype=np.float64)
    count = 0
    for i in range(0, n_frames, step):
        seg = x[i * hop:i * hop + nfft]
        acc += np.abs(np.fft.rfft(seg * win)) ** 2
        count += 1
    acc /= max(count, 1)
    freqs = np.fft.rfftfreq(nfft, 1.0 / sr)
    return freqs, 10.0 * np.log10(acc + 1e-30)


def find_brick_wall(freqs: np.ndarray, db: np.ndarray, sr: int) -> tuple[float | None, float, float, float]:
    """Return (cutoff_hz or None, drop_db, floor_db, reference_db)."""
    bin_hz = freqs[1] - freqs[0]
    k = max(1, int(round(100.0 / bin_hz)))
    s = np.convolve(db, np.ones(k) / k, mode="same")
    nyq = sr / 2.0
    usable = (freqs > 1000) & (freqs < nyq * 0.995)
    floor = float(np.percentile(s[usable], 3))
    ref = float(np.median(s[(freqs > 500) & (freqs < 5000)]))

    def band(lo: float, hi: float) -> np.ndarray:
        return s[(freqs >= lo) & (freqs <= hi)]

    best_f, best_drop = None, 0.0
    f = 8000.0
    top = nyq - 800.0
    while f <= top:
        below, above = band(f - 700, f - 150), band(f + 150, f + 700)
        rest = band(f + 150, min(nyq * 0.995, f + 4000))
        if below.size and above.size and rest.size:
            drop = float(np.median(below) - np.median(above))
            resurgence = float(np.percentile(rest, 90))
            if drop >= 25.0 and resurgence <= float(np.median(below)) - 20.0 and drop > best_drop:
                best_f, best_drop = f, drop
        f += 50.0
    return best_f, best_drop, floor, ref


def _highest_content(freqs: np.ndarray, db: np.ndarray, floor: float, ref: float, sr: int) -> float:
    """Highest frequency that still carries real content."""
    nyq = sr / 2.0
    if ref - floor < 20.0:
        # Nothing in the band sits far below the midrange: content is full-bandwidth.
        return nyq * 0.995
    k = max(1, int(round(100.0 / (freqs[1] - freqs[0]))))
    s = np.convolve(db, np.ones(k) / k, mode="same")
    thresh = floor + max(6.0, 0.25 * (ref - floor))
    idx = np.where((s > thresh) & (freqs < nyq * 0.995))[0]
    return float(freqs[idx[-1]]) if idx.size else 0.0


def used_bits(path: Path, audio_index: int, start: float, seconds: float, declared: int,
              cancel: CancelToken | None) -> int | None:
    """How many of the declared bits actually carry information (trailing zero bits = padding)."""
    if declared <= 16:
        raw = _decode(path, audio_index, start, seconds, "s16le", "pcm_s16le", False, cancel)
        a = np.frombuffer(raw, dtype="<i2").astype(np.int32) & 0xFFFF
        width = 16
    else:
        raw = _decode(path, audio_index, start, seconds, "s32le", "pcm_s32le", False, cancel)
        a = np.frombuffer(raw, dtype="<i4").view(np.uint32)
        width = 32
    if a.size == 0:
        return None
    combined = int(np.bitwise_or.reduce(a))
    if combined == 0:
        return None                                   # pure silence: can't tell
    tz = (combined & -combined).bit_length() - 1      # trailing zero bits shared by every sample
    # FFmpeg left-justifies samples, so genuine 24-bit audio in a 32-bit container has tz == 8.
    return min(declared, width - tz)


def analyze_authenticity(path: str | Path, *, audio_index: int = 0, seconds: float = 30.0,
                         cancel: CancelToken | None = None) -> Authenticity:
    path = Path(path)
    info = probe(path, cancel)
    st = info.stream(audio_index)
    res = Authenticity(path)
    if st is None:
        res.messages.append("No audio stream.")
        return res
    sr = st.sample_rate
    res.sample_rate = sr
    if st.dsd:
        # DSD is neither lossy nor PCM: its noise shaping fills the high frequencies, so the cutoff and
        # padding tests below would say nothing true about it. Say so instead of guessing (and skip the decode).
        res.verdict = "dsd"
        res.messages.append(f"{st.quality_label()} file. This check looks for lossy or upsampled sources in PCM "
                            "audio; it can't judge DSD, whose noise shaping fills the high frequencies.")
        return res
    dur = info.duration or st.duration or 0
    start = max(0.0, dur / 2 - seconds / 2) if dur > seconds + 2 else 0.0
    raw = _decode(path, audio_index, start, seconds, "f32le", "pcm_f32le", True, cancel)
    x = np.frombuffer(raw, dtype="<f4")
    try:
        freqs, db = power_spectrum(x, sr)
    except ValueError as e:
        res.messages.append(str(e))
        return res
    cutoff, drop, floor, ref = find_brick_wall(freqs, db, sr)
    nyq = sr / 2.0
    res.cutoff_hz = cutoff
    res.sharp_cutoff = cutoff is not None
    is_lossless = st.lossless

    if not is_lossless:
        res.verdict = "lossy"
        kbps = round(st.bit_rate / 1000) if st.bit_rate else None
        label = f"{st.display_codec}{f' {kbps} kbps' if kbps else ''}"
        if cutoff:
            msg = f"Lossy file ({label}); frequencies stop at {cutoff / 1000:.1f} kHz."
            if kbps and kbps >= 256 and cutoff < 17500:
                res.verdict = "suspect"
                msg += f" That's low for {kbps} kbps: it was probably re-encoded from {describe_cutoff(cutoff)}."
            res.messages.append(msg)
        else:
            res.messages.append(f"Lossy file ({label}); no unusual cutoff found.")
        return res

    # Smallest standard rate whose Nyquist (plus a margin for gentle resampling filters) explains the cutoff.
    source_rate = None
    if cutoff and sr > 48000 and cutoff < 0.9 * nyq:
        source_rate = next((r for r in (44100, 48000, 88200, 96000) if cutoff <= r / 2 * 1.15 and r < sr), None)
    if source_rate:
        res.verdict = "upsampled"
        family = "a CD-quality (44.1/48 kHz)" if source_rate <= 48000 else "an 88.2/96 kHz"
        res.messages.append(f"Probably upsampled: content stops abruptly at {cutoff / 1000:.1f} kHz although "
                            f"the file is {sr / 1000:g} kHz — as if it came from {family} source.")
    elif cutoff and cutoff < 0.93 * nyq:
        res.verdict = "suspect"
        res.messages.append(f"Probably made from a lossy source: content stops abruptly at "
                            f"{cutoff / 1000:.1f} kHz (drop of {drop:.0f} dB), typical of {describe_cutoff(cutoff)}.")
    else:
        top = _highest_content(freqs, db, floor, ref, sr)
        res.cutoff_hz = cutoff or top
        if top >= 0.9 * nyq:
            res.verdict = "genuine"
            res.messages.append(f"Looks genuine: content reaches {top / 1000:.1f} kHz with no abrupt cutoff.")
        else:
            res.messages.append(f"No abrupt cutoff; high frequencies fade out around {top / 1000:.1f} kHz. "
                                "That's normal for many recordings, so this is inconclusive.")

    if st.bits and st.bits > 16 and not st.is_float:
        ub = used_bits(path, audio_index, start, seconds, st.bits, cancel)
        res.declared_bits, res.used_bits = st.bits, ub
        if ub is not None and ub <= 16 < st.bits:
            msg = f"Declared {st.bits}-bit, but only {ub} bits are used: it's padded {ub}-bit audio."
            if res.verdict in ("genuine", "inconclusive"):
                res.verdict = "padded"
                res.messages.insert(0, msg)
            else:
                res.messages.append(msg)
    return res
