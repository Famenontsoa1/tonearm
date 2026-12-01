"""Format conversion with a bit-perfect guarantee where one is possible.

Every conversion is planned first. The plan says whether the output will decode
to exactly the same samples as the source (bit-perfect), lists the warnings a
person should see (lossy re-encodes, resampling, bit-depth reduction, ...) and,
in strict mode, refuses anything that is not bit-perfect. Bit-perfect plans can
be verified after encoding by comparing MD5 checksums of the decoded audio.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import formats, tags as tagmod
from .jobs import JobContext, Skipped
from .probe import AudioStream, MediaInfo, probe
from .tools import ffmpeg_encoders, has_soxr, run_ffmpeg
from .verify import compare_codec, pcm_md5

MP3_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)
LOSSY_MAX_RATE = 48000


@dataclass
class ConvertOptions:
    target: str = "flac"
    quality: str | None = None
    out_dir: Path | None = None           # None = next to each source file
    mirror_root: Path | None = None       # keep sub-folders relative to this root (with out_dir)
    sample_rate: int | None = None        # None = keep
    bit_depth: int | None = None          # None = keep (lossless targets only)
    strict: bool = False                  # refuse anything that isn't bit-perfect
    verify: bool = False                  # MD5-compare decoded audio after bit-perfect conversions
    conflict: str = "rename"              # rename | skip | overwrite
    copy_tags: bool = True
    copy_pictures: bool = True
    stream: int | None = None             # audio stream (0-based among audio streams); None = default
    id3_version: int = 3


@dataclass
class ConvertPlan:
    src: Path
    dst: Path
    args: list[str]
    target: formats.Target
    stream: AudioStream | None
    bit_perfect: bool
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    blocked: str | None = None
    skip: str | None = None
    verify_codec: str | None = None
    duration: float | None = None
    short: list[str] = field(default_factory=list)   # one- or two-word versions of the warnings

    @property
    def runnable(self) -> bool:
        return not self.blocked and not self.skip

    def warn(self, text: str, short: str) -> None:
        self.warnings.append(text)
        self.short.append(short)


@dataclass
class ConvertResult:
    src: Path
    dst: Path
    bit_perfect: bool
    verified: bool | None
    warnings: list[str]
    short: list[str] = field(default_factory=list)
    lossy_output: bool = False


class Blocked(RuntimeError):
    pass


class VerificationFailed(RuntimeError):
    pass


# --------------------------------------------------------------------------- planning


_LOSSY_LIBS = {"mp3": "libmp3lame", "opus": "libopus", "vorbis": "libvorbis"}


def lossy_encoder(target_key: str) -> str | None:
    """The FFmpeg encoder for a lossy format, or None when this FFmpeg was built without it."""
    if target_key == "aac":
        return _aac_encoder()
    lib = _LOSSY_LIBS.get(target_key)
    return lib if lib and lib in ffmpeg_encoders() else None


def missing_encoder(target_key: str) -> str | None:
    """Why this FFmpeg can't make a format (None when it can).

    Homebrew's ffmpeg has left out libvorbis since January 2026, for example."""
    if target_key not in _LOSSY_LIBS or lossy_encoder(target_key) is not None:
        return None
    name = formats.TARGETS[target_key].label
    return (f"This FFmpeg can't encode {name}: it was built without {_LOSSY_LIBS[target_key]}. Choose another "
            "format, or use an FFmpeg that includes it (on a Mac: brew install ffmpeg-full).")


def _aac_encoder() -> str:
    if sys.platform == "darwin" and "aac_at" in ffmpeg_encoders():
        return "aac_at"   # Apple's AudioToolbox AAC encoder: better than FFmpeg's built-in one
    return "aac"


def _lossy_rate(sr: int, target: str) -> int:
    if target == "opus":
        return 48000
    if sr <= 0:
        return 44100
    if sr > LOSSY_MAX_RATE:
        return 48000 if sr % 48000 == 0 else 44100
    if target == "mp3" and sr not in MP3_RATES:
        return min(MP3_RATES, key=lambda r: abs(r - sr))
    return sr


def output_path(src: Path, opts: ConvertOptions, ext: str) -> Path:
    folder = Path(opts.out_dir) if opts.out_dir else src.parent
    if opts.out_dir and opts.mirror_root:
        try:
            folder = Path(opts.out_dir) / src.parent.relative_to(opts.mirror_root)
        except ValueError:
            pass
    return folder / (src.stem + ext)


def resolve_conflict(dst: Path, src: Path, policy: str, taken: set[str] | None = None) -> tuple[Path, str | None]:
    """Return (final path, skip reason). Never overwrites the source, nor another output of the same batch."""
    taken = taken if taken is not None else set()

    def busy(p: Path) -> bool:
        return p.exists() or str(p.resolve()) in taken

    same_as_source = dst.resolve() == src.resolve()
    in_batch = str(dst.resolve()) in taken
    chosen: Path | None = None
    skip = None
    if not busy(dst) and not same_as_source:
        chosen = dst
    elif policy == "skip" and not same_as_source and not in_batch:
        return dst, f"{dst.name} already exists"
    elif policy == "overwrite" and not same_as_source and not in_batch:
        chosen = dst
    else:
        n = 1
        while True:
            cand = dst.with_name(f"{dst.stem} ({n}){dst.suffix}")
            if not busy(cand) and cand.resolve() != src.resolve():
                chosen = cand
                break
            n += 1
    taken.add(str(chosen.resolve()))
    return chosen, skip


def plan_convert(info: MediaInfo, opts: ConvertOptions, taken: set[str] | None = None) -> ConvertPlan:
    target = formats.TARGETS[opts.target]
    src = Path(info.path)
    st = info.stream(opts.stream) if opts.stream is not None else info.primary
    dst, skip = resolve_conflict(output_path(src, opts, target.ext), src, opts.conflict, taken)
    plan = ConvertPlan(src, dst, [], target, st, bit_perfect=True, skip=skip, duration=info.duration)
    if st is None:
        plan.blocked = "No audio stream found."
        plan.bit_perfect = False
        return plan
    if info.has_video:
        plan.notes.append("Video input: only the audio track is converted.")

    args = ["-i", str(src), "-map", f"0:a:{st.audio_index}", "-map_metadata", "-1", "-vn", "-sn", "-dn"]
    src_name = st.display_codec
    af: list[str] = []
    resample_to: int | None = None

    if target.lossless:
        out_float = False
        if st.dsd:
            plan.bit_perfect = False
            plan.warn("DSD can't be converted to PCM bit-perfectly (it's a different kind of signal).", "from DSD")
            out_bits = opts.bit_depth or 24
            resample_to = opts.sample_rate or min(max(st.sample_rate // 4, 88200), 176400)
        elif not st.lossless:
            plan.bit_perfect = False
            plan.warn(f"Source is lossy ({src_name}): a {target.label} copy won't sound any better, "
                      "the file just gets bigger.", "lossy source")
            out_bits = opts.bit_depth or 16
        else:
            src_bits = st.bits or 16
            if st.is_float:
                if target.key in ("wav", "aiff") and not opts.bit_depth:
                    out_bits, out_float = src_bits, True
                else:
                    out_bits = opts.bit_depth or 24
                    plan.bit_perfect = False
                    plan.warn(f"{src_bits}-bit float source: {target.label} stores integers, "
                              f"so it becomes {out_bits}-bit (tiny rounding).", f"float → {out_bits}-bit")
            else:
                out_bits = opts.bit_depth or src_bits
                if out_bits < src_bits:
                    plan.bit_perfect = False
                    plan.warn(f"Bit depth reduced {src_bits} → {out_bits}-bit (with dither).", f"{src_bits} → {out_bits}-bit")
                elif out_bits > src_bits:
                    plan.notes.append(f"Padding {src_bits} → {out_bits}-bit adds no information.")
            if out_bits > 24 and not out_float and target.key == "alac":
                plan.bit_perfect = False
                plan.warn("FFmpeg's ALAC encoder stores at most 24 bits; 32-bit audio is truncated.", "32 → 24-bit")
                out_bits = 24
            if plan.bit_perfect:
                plan.verify_codec = compare_codec(min(st.bits or 16, out_bits), out_float)
        if opts.sample_rate and opts.sample_rate != st.sample_rate and not st.dsd:
            resample_to = opts.sample_rate
            plan.bit_perfect = False
            plan.verify_codec = None
            plan.warn(f"Resampled {formats.format_rate(st.sample_rate)} → "
                      f"{formats.format_rate(opts.sample_rate)}.", "resampled")

        q = target.quality(opts.quality)
        if target.key in ("wav", "aiff"):
            codec = formats.wav_codec(out_bits, out_float, big_endian=target.key == "aiff")
            args += ["-c:a", codec]
            if target.key == "wav":
                args += ["-rf64", "auto"]
        elif target.key == "flac":
            args += ["-c:a", "flac", "-sample_fmt", "s16" if out_bits <= 16 else "s32"]
            if out_bits > 24:
                args += ["-strict", "experimental"]   # 32-bit FLAC (libFLAC 1.4+); otherwise FFmpeg truncates
                plan.notes.append("32-bit FLAC needs a recent player (libFLAC 1.4 or newer).")
            elif out_bits > 16:
                args += ["-bits_per_raw_sample", "24"]
        elif target.key == "alac":
            args += ["-c:a", "alac", "-sample_fmt", "s16p" if out_bits <= 16 else "s32p"]
            if out_bits > 16:
                args += ["-bits_per_raw_sample", "24"]
        if q:
            args += list(q.args)

        reduce_bits = (not st.dsd and st.lossless and not st.is_float and st.bits and out_bits < st.bits)
        if resample_to or reduce_bits or st.dsd:
            parts = []
            if resample_to:
                parts.append(f"osr={resample_to}")
                if has_soxr():
                    parts += ["resampler=soxr", "precision=28"]
            if out_bits <= 16:
                parts += ["osf=s16", "dither_method=triangular_hp"]
            elif not out_float:
                parts.append("osf=s32")
            af.append("aresample=" + ":".join(parts))
    else:
        plan.bit_perfect = False
        if st.lossless or st.dsd:
            plan.notes.append(f"Lossy output ({target.label}): fine for listening, keep your lossless original.")
        else:
            plan.warn(f"Lossy → lossy ({src_name} → {target.label}): quality drops with every "
                      "re-encode. Convert from a lossless original if you have one.", "lossy → lossy")
        encoder = lossy_encoder(target.key)
        if encoder is None:
            plan.blocked = missing_encoder(target.key)
            plan.args = args
            return plan
        args += ["-c:a", encoder]
        q = target.quality(opts.quality)
        if q:
            args += list(q.args)
        rate = opts.sample_rate or st.sample_rate
        out_rate = _lossy_rate(rate, target.key)
        if out_rate != st.sample_rate:
            resample_to = out_rate
            if st.sample_rate and not st.dsd:
                plan.notes.append(f"Sample rate {formats.format_rate(st.sample_rate)} → "
                                  f"{formats.format_rate(out_rate)} for {target.label}.")
        if resample_to:
            res = f"aresample=osr={resample_to}" + (":resampler=soxr:precision=28" if has_soxr() else "")
            af.append(res)
        if target.key == "mp3" and st.channels > 2:
            args += ["-ac", "2"]
            plan.warn(f"Downmixed {st.channels} channels to stereo (MP3 supports 2).", "downmixed")
        if target.key == "mp3":
            args += ["-id3v2_version", "3", "-write_xing", "1"]

    if af:
        args += ["-af", ",".join(af)]
    plan.args = args
    if opts.strict and not plan.bit_perfect:
        plan.blocked = "Strict mode: " + (plan.warnings[0] if plan.warnings else
                                         f"{target.label} output is lossy, so it can't be bit-perfect.")
    return plan


def lossless_codec_args(target_key: str, bits: int | None, is_float: bool) -> tuple[list[str], bool, str | None]:
    """Encoder arguments that store `bits` exactly. Returns (args, bit_perfect, warning)."""
    bits = bits or 16
    if target_key in ("wav", "aiff"):
        return ["-c:a", formats.wav_codec(bits, is_float, big_endian=target_key == "aiff")], True, None
    warning = None
    perfect = True
    if is_float:
        perfect, warning, bits = False, f"{bits}-bit float audio is stored as 24-bit integers.", 24
    if target_key == "alac" and bits > 24:
        perfect, warning, bits = False, "ALAC stores at most 24 bits; 32-bit audio is truncated.", 24
    if target_key == "flac":
        args = ["-c:a", "flac", "-sample_fmt", "s16" if bits <= 16 else "s32"]
        if bits > 24:
            args += ["-strict", "experimental"]
        elif bits > 16:
            args += ["-bits_per_raw_sample", "24"]
        return args, perfect, warning
    if target_key == "alac":
        args = ["-c:a", "alac", "-sample_fmt", "s16p" if bits <= 16 else "s32p"]
        if bits > 16:
            args += ["-bits_per_raw_sample", "24"]
        return args, perfect, warning
    raise ValueError(f"{target_key} is not a lossless target")


# --------------------------------------------------------------------------- tag transforms


def _rg_to_r128(ts: tagmod.TagSet) -> tagmod.TagSet:
    """Opus uses R128_*_GAIN (Q7.8, -23 LUFS reference) instead of REPLAYGAIN_* tags."""
    for scope in ("track", "album"):
        g = ts.first(f"replaygain_{scope}_gain")
        if g:
            try:
                db = float(g.lower().replace("db", "").strip())
                ts.set(f"r128_{scope}_gain", str(int(round((db - 5.0) * 256))))
            except ValueError:
                pass
    for k in ("replaygain_track_gain", "replaygain_track_peak", "replaygain_album_gain", "replaygain_album_peak"):
        ts.set(k, None)
    return ts


def _r128_to_rg(ts: tagmod.TagSet) -> tagmod.TagSet:
    for scope in ("track", "album"):
        g = ts.first(f"r128_{scope}_gain")
        if g and not ts.first(f"replaygain_{scope}_gain"):
            try:
                ts.set(f"replaygain_{scope}_gain", f"{int(g) / 256 + 5.0:.2f} dB")
            except ValueError:
                pass
        ts.set(f"r128_{scope}_gain", None)
    return ts


# --------------------------------------------------------------------------- execution


def _part_path(dst: Path) -> Path:
    return dst.with_name(f".{dst.stem}.tonearm-part{dst.suffix}")


def plan_batch(paths: list[Path], opts: ConvertOptions, cancel=None) -> list[ConvertPlan | Exception]:
    """Plan a whole batch so that outputs never collide with each other."""
    taken: set[str] = set()
    plans: list[ConvertPlan | Exception] = []
    for p in paths:
        try:
            plans.append(plan_convert(probe(p, cancel), opts, taken))
        except Exception as e:  # unreadable file: report per file, keep going
            plans.append(e)
    return plans


def convert_file(src: str | Path, opts: ConvertOptions, ctx: JobContext | None = None,
                 info: MediaInfo | None = None, plan: ConvertPlan | None = None) -> ConvertResult:
    ctx = ctx or JobContext()
    src = Path(src)
    if plan is None:
        info = info or probe(src, ctx.cancel)
        plan = plan_convert(info, opts)
    if plan.blocked:
        raise Blocked(plan.blocked)
    if plan.skip:
        raise Skipped(plan.skip)
    for w in plan.warnings:
        ctx.log(f"{src.name}: {w}")
    plan.dst.parent.mkdir(parents=True, exist_ok=True)
    part = _part_path(plan.dst)
    try:
        run_ffmpeg(plan.args + [str(part)], cancel=ctx.cancel,
                   on_progress=lambda f: ctx.progress(f * (0.9 if opts.verify else 0.98)),
                   duration=plan.duration)
        if opts.copy_tags:
            transform = None
            if plan.target.key == "opus":
                transform = _rg_to_r128
            elif src.suffix.lower() == ".opus":
                transform = _r128_to_rg
            try:
                tagmod.copy_tags(src, part, include_pictures=opts.copy_pictures,
                                 id3_version=opts.id3_version, transform=transform)
            except tagmod.TagWriteUnsupported as e:
                ctx.log(f"{src.name}: tags not copied ({e})")
        verified = None
        if opts.verify and plan.bit_perfect and plan.verify_codec and plan.stream is not None:
            ctx.check()
            a = pcm_md5(src, plan.stream.audio_index, plan.verify_codec, cancel=ctx.cancel)
            b = pcm_md5(part, 0, plan.verify_codec, cancel=ctx.cancel)
            if a != b:
                raise VerificationFailed(f"{src.name}: decoded audio differs from the source (MD5 {a} vs {b}).")
            verified = True
            ctx.log(f"{src.name}: verified bit-perfect (MD5 {a[:12]}…)")
        os.replace(part, plan.dst)
    except BaseException:
        try:
            part.unlink()
        except FileNotFoundError:
            pass
        raise
    ctx.progress(1.0)
    return ConvertResult(src, plan.dst, plan.bit_perfect, verified, plan.warnings, plan.short,
                         not plan.target.lossless)


def summarize_plans(plans: list[ConvertPlan]) -> dict[str, int]:
    out = {"total": len(plans), "bit_perfect": 0, "lossy_to_lossy": 0, "blocked": 0, "skip": 0, "warnings": 0}
    for p in plans:
        if p.blocked:
            out["blocked"] += 1
        elif p.skip:
            out["skip"] += 1
        if p.bit_perfect:
            out["bit_perfect"] += 1
        if p.stream is not None and not p.target.lossless and not p.stream.lossless and not p.stream.dsd:
            out["lossy_to_lossy"] += 1
        if p.warnings:
            out["warnings"] += 1
    return out
