"""Extracting things without changing them: audio tracks from videos, cover art, tag tables."""

from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import formats, tags as tagmod
from .convert import resolve_conflict
from .jobs import JobContext
from .probe import AudioStream, MediaInfo, probe
from .tools import run_ffmpeg


# --------------------------------------------------------------------------- audio from video


@dataclass
class ExtractOptions:
    out_dir: Path | None = None        # None = next to the source
    streams: str = "default"           # default | all
    container: str = "auto"            # auto (best match per codec) | mka (Matroska audio)
    conflict: str = "rename"


def container_for(st: AudioStream, container: str = "auto") -> tuple[str, list[str]]:
    """(extension, codec args) that keep the stream exactly as it is."""
    if container == "mka":
        return ".mka", ["-c:a", "copy"]
    codec = st.codec
    if codec.startswith("pcm_") and codec not in ("pcm_alaw", "pcm_mulaw"):
        bits, is_float = formats.pcm_bits_from_codec(codec)
        target = formats.wav_codec(st.bits or bits, is_float)
        # Same sample values; only the byte order may change (e.g. big-endian PCM from a .mov).
        return ".wav", (["-c:a", "copy"] if target == codec else ["-c:a", target])
    if codec in formats.COPY_CONTAINERS:
        return formats.COPY_CONTAINERS[codec], ["-c:a", "copy"]
    return ".mka", ["-c:a", "copy"]


def _stream_suffix(st: AudioStream, many: bool) -> str:
    if not many:
        return ""
    bits = [f"track{st.audio_index + 1}"]
    if st.language and st.language not in ("und",):
        bits.append(st.language)
    return "." + "-".join(bits)


def extract_audio(path: str | Path, opts: ExtractOptions, ctx: JobContext | None = None,
                  info: MediaInfo | None = None) -> list[Path]:
    """Copy audio stream(s) out of a video (or any container) without re-encoding."""
    ctx = ctx or JobContext()
    path = Path(path)
    info = info or probe(path, ctx.cancel)
    if not info.audio:
        raise ValueError(f"{path.name} has no audio track.")
    streams = info.audio if opts.streams == "all" else [info.primary]
    many = len(streams) > 1
    out_dir = Path(opts.out_dir) if opts.out_dir else path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    taken: set[str] = set()
    for n, st in enumerate(streams):
        ctx.check()
        ext, codec_args = container_for(st, opts.container)
        dst, skip = resolve_conflict(out_dir / f"{path.stem}{_stream_suffix(st, many)}{ext}", path,
                                     opts.conflict, taken)
        if skip:
            ctx.log(f"{path.name}: {skip}, skipped")
            continue
        part = dst.with_name(f".{dst.stem}.tonearm-part{dst.suffix}")
        args = ["-i", str(path), "-map", f"0:a:{st.audio_index}", "-vn", "-sn", "-dn", *codec_args,
                "-map_metadata", "0"]
        if ext == ".m4a":
            args += ["-movflags", "+faststart"]
        try:
            run_ffmpeg(args + [str(part)], cancel=ctx.cancel, duration=info.duration,
                       on_progress=lambda f, n=n: ctx.progress((n + f) / len(streams)))
            os.replace(part, dst)
        except BaseException:
            try:
                part.unlink()
            except FileNotFoundError:
                pass
            raise
        outputs.append(dst)
        ctx.log(f"{path.name}: audio track {st.audio_index + 1} ({st.display_codec}) → {dst.name}, no re-encoding")
    ctx.progress(1.0)
    return outputs


# --------------------------------------------------------------------------- cover art


@dataclass
class CoverExportResult:
    written: list[Path] = field(default_factory=list)
    without_art: list[Path] = field(default_factory=list)
    skipped_existing: list[Path] = field(default_factory=list)


def export_covers(paths: list[str | Path], *, out_dir: str | Path | None = None, per_folder: bool = True,
                  basename: str = "cover", overwrite: bool = False, all_pictures: bool = False) -> CoverExportResult:
    """Save embedded artwork as image files.

    per_folder=True writes one 'cover.jpg' per album folder (identical images are
    written once); otherwise each file gets '<file name>.cover.jpg'.
    """
    res = CoverExportResult()
    groups: dict[Path, list[tagmod.Picture]] = {}
    for p in map(Path, paths):
        ts = tagmod.read_tags(p)
        pics = ts.pictures if all_pictures else ([ts.front_cover()] if ts.front_cover() else [])
        if not pics:
            res.without_art.append(p)
            continue
        if per_folder:
            dest = Path(out_dir) / p.parent.name if out_dir else p.parent
            bucket = groups.setdefault(dest, [])
            for pic in pics:
                if pic.sha1 not in {x.sha1 for x in bucket}:
                    bucket.append(pic)
        else:
            dest = Path(out_dir) if out_dir else p.parent
            for i, pic in enumerate(pics):
                suffix = "" if i == 0 else f"-{i + 1}"
                _write_image(dest / f"{p.stem}.{basename}{suffix}{pic.ext}", pic, overwrite, res)
    for dest, pics in groups.items():
        for i, pic in enumerate(pics):
            name = basename if i == 0 else f"{basename}-{i + 1}"
            if all_pictures and pic.type != 3:
                name = f"{basename}-{pic.type_name.lower().replace(' ', '-')}" + (f"-{i + 1}" if i else "")
            _write_image(dest / f"{name}{pic.ext}", pic, overwrite, res)
    return res


def _write_image(path: Path, pic: tagmod.Picture, overwrite: bool, res: CoverExportResult) -> None:
    if path.exists() and not overwrite:
        if path.read_bytes() != pic.data:
            res.skipped_existing.append(path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pic.data)
    res.written.append(path)


# --------------------------------------------------------------------------- tag / tech export

TECH_COLUMNS = ["path", "folder", "file", "container", "codec", "lossless", "sample_rate", "bit_depth",
                "channels", "bitrate_kbps", "duration_s", "size_bytes", "cover_art", "chapters"]
TAG_COLUMNS = ["title", "artist", "album", "albumartist", "tracknumber", "tracktotal", "discnumber",
               "disctotal", "date", "genre", "composer", "comment", "isrc", "label",
               "replaygain_track_gain", "replaygain_album_gain", "musicbrainz_recordingid",
               "musicbrainz_albumid"]


def file_record(path: Path, full_tags: bool = False) -> dict:
    rec: dict = {"path": str(path), "folder": str(path.parent), "file": path.name}
    try:
        info = probe(path)
        st = info.primary
        rec.update({
            "container": info.format_name, "codec": st.display_codec if st else "",
            "lossless": (st.lossless if st else ""), "sample_rate": st.sample_rate if st else "",
            "bit_depth": (st.bits or "") if st else "", "channels": st.channels if st else "",
            "bitrate_kbps": round((st.bit_rate or info.bit_rate or 0) / 1000) or "" if st else "",
            "duration_s": round(info.duration, 3) if info.duration else "", "size_bytes": info.size or "",
            "chapters": len(info.chapters),
        })
    except Exception as e:
        rec["error"] = str(e)
    ts = tagmod.read_tags(path)
    rec["cover_art"] = len(ts.pictures)
    for k in TAG_COLUMNS:
        rec[k] = ts.get(k)
    if full_tags:
        rec["tags"] = {**{k: v for k, v in ts.values.items()}, **{k: v for k, v in ts.extra.items()}}
        rec["pictures"] = [{"type": p.type_name, "mime": p.mime, "width": p.size[0], "height": p.size[1],
                            "bytes": len(p.data)} for p in ts.pictures]
    return rec


def export_table(paths: list[str | Path], out_path: str | Path, fmt: str | None = None) -> Path:
    """Write technical info + tags for each file as CSV (spreadsheet-friendly) or JSON (everything)."""
    out_path = Path(out_path)
    fmt = (fmt or out_path.suffix.lstrip(".")).lower()
    records = [file_record(Path(p), full_tags=(fmt == "json")) for p in paths]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        out_path.write_text(json.dumps(records, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    else:
        cols = TECH_COLUMNS + TAG_COLUMNS + ["error"]
        with out_path.open("w", newline="", encoding="utf-8-sig") as f:   # BOM so Excel reads UTF-8
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for r in records:
                w.writerow(r)
    return out_path
