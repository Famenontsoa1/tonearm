"""Splitting one file into tracks: CUE sheets (separate or embedded) and chapters.

Lossless sources are cut at exact sample positions in a single decoding pass and
re-encoded losslessly, so the tracks put back together are bit-identical to the
original (optionally verified with MD5). Lossy sources are cut without
re-encoding (stream copy), which is accurate to the codec's frame size (~26 ms
for MP3) and loses nothing.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import formats, organize, tags as tagmod
from .convert import lossless_codec_args
from .cue import CueSheet, embedded_cuesheet, load_cue, resolve_audio_file
from .jobs import JobContext
from .probe import MediaInfo, probe
from .tools import _NO_WINDOW, find_tool, run_ffmpeg

COVER_NAMES = ("cover", "folder", "front", "albumart", "album", "art")


@dataclass
class Segment:
    number: int
    start: int                 # first sample
    end: int | None            # sample after the last one (None = to the end)
    tags: tagmod.TagSet


@dataclass
class SplitSource:
    path: Path
    segments: list[Segment]
    info: MediaInfo | None = None


@dataclass
class SplitOptions:
    out_dir: Path | None = None        # None = next to the source
    lossless_format: str = "same"      # same (as the source, FLAC if impossible) | flac | alac | wav | aiff
    template: str = organize.FILENAME_TEMPLATE
    conflict: str = "rename"
    id3_version: int = 3
    embed_cover: bool = True
    verify: bool = True
    cue_encoding: str = "auto"


@dataclass
class SplitResult:
    outputs: list[Path] = field(default_factory=list)
    bit_perfect: bool = False
    verified: bool | None = None
    notes: list[str] = field(default_factory=list)


def find_folder_cover(folder: Path) -> tagmod.Picture | None:
    images = [p for p in folder.iterdir() if p.suffix.lower() in formats.IMAGE_EXTENSIONS and p.is_file()]
    for name in COVER_NAMES:
        for p in images:
            if p.stem.lower() == name or p.stem.lower().startswith(name):
                return tagmod.Picture.from_file(p)
    if len(images) == 1:
        return tagmod.Picture.from_file(images[0])
    return None


# --------------------------------------------------------------------------- building segments


def _clean_comment(c: str | None) -> str | None:
    if not c or c.lower().startswith(("exactaudiocopy", "eac ", "xld", "cuetools")):
        return None
    return c


def sources_from_cue(sheet: CueSheet) -> list[SplitSource]:
    by_file: dict[Path, list] = {}
    order: list[Path] = []
    for t in sheet.tracks:
        audio = resolve_audio_file(sheet, t.file)
        if audio is None:
            raise FileNotFoundError(f"Can't find the audio file '{t.file}' referenced by {sheet.path.name}.")
        if audio not in by_file:
            by_file[audio] = []
            order.append(audio)
        by_file[audio].append(t)
    total = len(sheet.tracks)
    out: list[SplitSource] = []
    for audio in order:
        info = probe(audio)
        st = info.primary
        if st is None:
            raise ValueError(f"{audio.name} has no audio.")
        sr = st.sample_rate
        file_tags = tagmod.read_tags(audio)
        tracks = sorted(by_file[audio], key=lambda t: t.start_sample(sr))
        segs = []
        for i, t in enumerate(tracks):
            start = 0 if i == 0 else t.start_sample(sr)     # first track keeps any lead-in: nothing is lost
            end = tracks[i + 1].start_sample(sr) if i + 1 < len(tracks) else None
            ts = tagmod.TagSet()
            ts.set("title", t.title or f"Track {t.number:02d}")
            ts.set("artist", t.performer or sheet.performer or file_tags.get("artist") or None)
            ts.set("albumartist", sheet.performer or file_tags.get("albumartist") or file_tags.get("artist") or None)
            ts.set("album", sheet.title or file_tags.first("album") or None)
            ts.set("tracknumber", str(t.number))
            ts.set("tracktotal", str(total))
            ts.set("date", sheet.rem.get("DATE") or file_tags.first("date") or None)
            ts.set("genre", sheet.rem.get("GENRE") or file_tags.get("genre") or None)
            ts.set("composer", t.songwriter or sheet.songwriter or None)
            ts.set("isrc", t.isrc)
            ts.set("comment", _clean_comment(sheet.rem.get("COMMENT")))
            ts.set("barcode", sheet.catalog)
            if sheet.rem.get("DISCNUMBER"):
                ts.set("discnumber", sheet.rem["DISCNUMBER"])
            if sheet.rem.get("TOTALDISCS"):
                ts.set("disctotal", sheet.rem["TOTALDISCS"])
            for scope in ("ALBUM_GAIN", "ALBUM_PEAK"):
                if sheet.rem.get("REPLAYGAIN_" + scope):
                    ts.set("replaygain_" + scope.lower(), sheet.rem["REPLAYGAIN_" + scope])
            for scope in ("TRACK_GAIN", "TRACK_PEAK"):
                if t.rem.get("REPLAYGAIN_" + scope):
                    ts.set("replaygain_" + scope.lower(), t.rem["REPLAYGAIN_" + scope])
            ts.pictures = list(file_tags.pictures)
            segs.append(Segment(t.number, start, end, ts))
        out.append(SplitSource(audio, segs, info))
    return out


def sources_from_chapters(path: Path, info: MediaInfo | None = None) -> list[SplitSource]:
    info = info or probe(path)
    st = info.primary
    if st is None or not info.chapters:
        return []
    sr = st.sample_rate
    file_tags = tagmod.read_tags(path)
    chapters = sorted(info.chapters, key=lambda c: c.start)
    total = len(chapters)
    segs = []
    for i, ch in enumerate(chapters):
        ts = tagmod.TagSet()
        ts.set("title", ch.title or f"Chapter {i + 1:02d}")
        ts.set("album", file_tags.first("album") or file_tags.first("title") or path.stem)
        ts.set("artist", file_tags.get("artist") or None)
        ts.set("albumartist", file_tags.get("albumartist") or file_tags.get("artist") or None)
        ts.set("date", file_tags.first("date") or None)
        ts.set("genre", file_tags.get("genre") or None)
        ts.set("tracknumber", str(i + 1))
        ts.set("tracktotal", str(total))
        ts.pictures = list(file_tags.pictures)
        start = 0 if i == 0 else round(ch.start * sr)
        end = round(chapters[i + 1].start * sr) if i + 1 < total else None
        segs.append(Segment(i + 1, start, end, ts))
    return [SplitSource(path, segs, info)]


def find_split_sources(path: str | Path, cue_encoding: str = "auto") -> list[SplitSource]:
    """A .cue file, a FLAC with an embedded cue sheet, or a file with chapters."""
    path = Path(path)
    if path.suffix.lower() == ".cue":
        return sources_from_cue(load_cue(path, cue_encoding))
    sheet = embedded_cuesheet(path)
    if sheet:
        return sources_from_cue(sheet)
    return sources_from_chapters(path)


def can_split(path: str | Path) -> bool:
    try:
        path = Path(path)
        if path.suffix.lower() == ".cue":
            return True
        if embedded_cuesheet(path):
            return True
        return bool(probe(path).chapters)
    except Exception:
        return False


# --------------------------------------------------------------------------- execution


def lossless_target_for(st, choice: str) -> str:
    if choice != "same":
        return choice
    if st.codec == "flac":
        return "flac"
    if st.codec == "alac":
        return "alac"
    if st.codec.startswith("pcm_"):
        return "aiff" if st.codec.endswith("be") else "wav"
    return "flac"      # APE, WavPack, TTA, DSD...: FLAC is the closest widely supported format


def _out_ext(st, opts: SplitOptions) -> str:
    if st.lossless or st.dsd:
        return formats.TARGETS[lossless_target_for(st, opts.lossless_format)].ext
    return formats.COPY_CONTAINERS.get(st.codec, ".mka")


def split_source(src: SplitSource, opts: SplitOptions, ctx: JobContext | None = None) -> SplitResult:
    ctx = ctx or JobContext()
    info = src.info or probe(src.path, ctx.cancel)
    st = info.primary
    if st is None:
        raise ValueError(f"{src.path.name} has no audio.")
    out_dir = Path(opts.out_dir) if opts.out_dir else src.path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = _out_ext(st, opts)
    result = SplitResult()
    cover = None
    if opts.embed_cover:
        cover = next((p for p in (src.segments[0].tags.pictures if src.segments else []) if p.type == 3), None)
        if cover is None and not (src.segments and src.segments[0].tags.pictures):
            cover = find_folder_cover(src.path.parent)

    taken: set[str] = set()
    finals: list[Path] = []
    for seg in src.segments:
        name = organize.render_path(opts.template, organize.field_values(seg.tags, None, src.path)).split("/")[-1]
        dst = out_dir / (name + ext)
        if dst.exists() and opts.conflict == "overwrite" and str(dst.resolve()) not in taken:
            final = dst
        else:
            final = organize._unique(dst, src.path, taken)
        taken.add(organize._key(final))
        finals.append(final)
    parts = [f.with_name(f".{f.stem}.tonearm-part{f.suffix}") for f in finals]

    try:
        if st.lossless or st.dsd:
            codec_args, perfect, warning = lossless_codec_args(lossless_target_for(st, opts.lossless_format),
                                                               st.bits if not st.dsd else 24, st.is_float or st.dsd)
            result.bit_perfect = perfect and not st.dsd
            if st.dsd:
                result.notes.append("DSD is converted to 24-bit PCM for the tracks (not bit-perfect).")
            elif warning:
                result.notes.append(warning)
            n = len(src.segments)
            graph = [f"[0:a:{st.audio_index}]asplit={n}" + "".join(f"[s{i}]" for i in range(n))] if n > 1 else []
            for i, seg in enumerate(src.segments):
                trim = f"atrim=start_sample={seg.start}" + (f":end_sample={seg.end}" if seg.end is not None else "")
                inp = f"[s{i}]" if n > 1 else f"[0:a:{st.audio_index}]"
                graph.append(f"{inp}{trim},asetpts=PTS-STARTPTS[o{i}]")
            args = ["-i", str(src.path), "-filter_complex", ";".join(graph)]
            for i, part in enumerate(parts):
                args += ["-map", f"[o{i}]", *codec_args, "-map_metadata", "-1", str(part)]
            run_ffmpeg(args, cancel=ctx.cancel, on_progress=lambda f: ctx.progress(f * 0.8), duration=info.duration)
        else:
            result.notes.append(f"{st.display_codec} is lossy: tracks are cut without re-encoding "
                                "(accurate to a few milliseconds).")
            sr = st.sample_rate or 44100
            for i, (seg, part) in enumerate(zip(src.segments, parts)):
                ctx.check()
                args = ["-ss", f"{seg.start / sr:.6f}", "-i", str(src.path)]
                if seg.end is not None:
                    args += ["-t", f"{(seg.end - seg.start) / sr:.6f}"]
                args += ["-map", f"0:a:{st.audio_index}", "-c", "copy", "-map_metadata", "-1", str(part)]
                run_ffmpeg(args, cancel=ctx.cancel)
                ctx.progress(0.8 * (i + 1) / len(parts))
        for seg, part in zip(src.segments, parts):
            ts = seg.tags.copy()
            if cover is not None:
                ts.pictures = [cover]
            elif not opts.embed_cover:
                ts.pictures = []
            try:
                tagmod.write_tags(part, ts, opts.id3_version)
            except tagmod.TagWriteUnsupported as e:
                result.notes.append(str(e))
        if opts.verify and result.bit_perfect:
            ctx.log(f"{src.path.name}: verifying tracks against the original…")
            result.verified = _verify_concatenation(src.path, st.audio_index, parts, st.bits, ctx)
            if not result.verified:
                raise RuntimeError(f"{src.path.name}: tracks don't add up to the original audio.")
        for part, final in zip(parts, finals):
            os.replace(part, final)
            result.outputs.append(final)
    except BaseException:
        for p in parts:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        raise
    ctx.progress(1.0)
    return result


def _hash_pcm(path: Path, audio_index: int, codec: str, h, ctx: JobContext) -> None:
    """Feed decoded PCM into a hash in chunks (albums can be gigabytes of PCM)."""
    import subprocess
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path),
           "-map", f"0:a:{audio_index}", "-c:a", codec, "-f", codec.replace("pcm_", ""), "-"]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=_NO_WINDOW)      # no console window popping up on Windows
    ctx.cancel.register(proc)
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
        proc.stdout.close()
        rc = proc.wait()
    finally:
        ctx.cancel.unregister(proc)
    ctx.check()
    if rc != 0:
        raise RuntimeError(f"Couldn't decode {path.name} for verification.")


def _verify_concatenation(source: Path, audio_index: int, parts: list[Path], bits: int | None,
                          ctx: JobContext) -> bool:
    codec = "pcm_s16le" if (bits or 16) <= 16 else ("pcm_s24le" if (bits or 16) <= 24 else "pcm_s32le")
    whole = hashlib.md5()
    _hash_pcm(source, audio_index, codec, whole, ctx)
    joined = hashlib.md5()
    for i, p in enumerate(parts):
        _hash_pcm(p, 0, codec, joined, ctx)
        ctx.progress(0.8 + 0.2 * (i + 1) / len(parts))
    return joined.hexdigest() == whole.hexdigest()


def split_file(path: str | Path, opts: SplitOptions, ctx: JobContext | None = None) -> SplitResult:
    """Split a .cue sheet, a FLAC with an embedded cue sheet, or a file with chapters."""
    ctx = ctx or JobContext()
    sources = find_split_sources(path, opts.cue_encoding)
    if not sources:
        raise ValueError(f"{Path(path).name}: no cue sheet or chapters found.")
    total = SplitResult(bit_perfect=True, verified=True)
    for i, s in enumerate(sources):
        r = split_source(s, opts, JobContext(ctx.cancel, lambda f, i=i: ctx.progress((i + f) / len(sources)),
                                             ctx.log_cb))
        total.outputs += r.outputs
        total.notes += r.notes
        total.bit_perfect = total.bit_perfect and r.bit_perfect
        total.verified = (total.verified and r.verified) if r.verified is not None else None
    if not total.bit_perfect:
        total.verified = None
    return total
