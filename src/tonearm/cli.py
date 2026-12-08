"""Command-line interface: every feature of the app, scriptable.

Examples
    tonearm info ~/Music/Album
    tonearm convert ~/Music/Album --to alac -o ~/Converted
    tonearm convert song.flac --to mp3 --quality v0
    tonearm split album.cue
    tonearm extract concert.mkv --all-streams
    tonearm tags set *.flac --album "Kind of Blue" --artist "Miles Davis"
    tonearm tags from-filename *.mp3 --pattern "{track} - {artist} - {title}"
    tonearm tags lookup ~/Music/Unknown --apply
    tonearm rename ~/Music/Album --dest ~/Library --dry-run
    tonearm loudness ~/Music/Album
    tonearm check ~/Downloads/suspicious.flac
    tonearm play ~/Music/Album --bit-perfect
    tonearm play disc.iso --bit-perfect --dop
    tonearm web
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, formats
from .jobs import BatchRunner, Job, summarize
from .scan import expand
from .settings import Settings
from .tools import CancelToken, ToolError, ToolNotFound, find_tool, tool_version


def _p(*a, **k):
    print(*a, **k, flush=True)


def _files(args, cue: bool = False) -> list[Path]:
    files = expand(args.paths, cue=cue)
    if not files:
        raise SystemExit("No matching audio/video files found.")
    return files


def _run_batch(jobs: list[Job], workers: int) -> int:
    n = len(jobs)

    def on_event(kind, i, payload):
        if kind == "log":
            _p(f"    {payload}")
        elif kind == "done":
            r = payload
            label = jobs[i].label
            if r.skipped:
                _p(f"[{i + 1}/{n}] {label}: skipped ({r.error})")
            elif r.ok:
                _p(f"[{i + 1}/{n}] {label}: {r.value if isinstance(r.value, str) else 'done'}")
            elif r.cancelled:
                _p(f"[{i + 1}/{n}] {label}: cancelled")
            else:
                _p(f"[{i + 1}/{n}] {label}: FAILED — {r.error}")

    runner = BatchRunner(workers, CancelToken())
    try:
        results = runner.run(jobs, on_event)
    except KeyboardInterrupt:
        runner.cancel.cancel()
        _p("Cancelled.")
        return 130
    _p(summarize(results))
    return 0 if all(r.ok for r in results) else 1


# --------------------------------------------------------------------------- commands


def cmd_doctor(args, s: Settings) -> int:
    ok = True
    for name, required in (("ffmpeg", True), ("ffprobe", True), ("fpcalc", False)):
        path = find_tool(name, required=False)
        ver = tool_version(name) if path else None
        if path:
            _p(f"✓ {name}: {path}  ({ver})")
        else:
            from .tools import INSTALL_HINTS, has_chromaprint_muxer
            if name == "fpcalc" and find_tool("ffmpeg", required=False) and has_chromaprint_muxer():
                _p("• fpcalc: not found — OK, your FFmpeg can fingerprint by itself (chromaprint muxer).")
                continue
            _p(f"{'✗' if required else '•'} {name}: not found. {INSTALL_HINTS[name]}")
            ok = ok and not required
    _p(f"Settings: {Settings.path()}")
    _p(f"AcoustID application key: {'set' if s.acoustid_app_key else 'not set'}; "
       f"user key: {'set' if s.acoustid_user_key else 'not set (required from 1 Jan 2027)'}")
    return 0 if ok else 1


def cmd_info(args, s: Settings) -> int:
    from .probe import describe, probe
    from .tags import read_tags
    out = []
    for f in _files(args):
        try:
            info = probe(f)
        except ToolError as e:
            _p(f"{f}: {e}")
            continue
        ts = read_tags(f)
        if args.json:
            from .extract import file_record
            out.append(file_record(f, full_tags=True))
            continue
        _p(f"── {f}")
        for k, v in describe(info):
            _p(f"   {k:20s} {v}")
        for k in ("title", "artist", "album", "albumartist", "tracknumber", "tracktotal", "date", "genre"):
            if ts.get(k):
                _p(f"   {k:20s} {ts.get(k)}")
    if args.json:
        _p(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    return 0


def cmd_verify(args, s: Settings) -> int:
    from .verify import check_integrity
    bad = 0
    for f in _files(args):
        r = check_integrity(f)
        bad += not r.ok
        _p(f"{'OK  ' if r.ok else 'BAD '} {f}: {r.summary()}")
        for e in r.errors[1:4]:
            _p(f"      {e}")
    return 1 if bad else 0


def cmd_check(args, s: Settings) -> int:
    """Exit code: 1 if some files couldn't be checked, else 2 if some are worth a look, else 0."""
    from .spectrum import analyze_authenticity
    flagged = failed = 0
    for f in _files(args):
        try:
            r = analyze_authenticity(f)
        except (ToolError, ValueError, OSError) as e:   # one damaged file must not stop the others
            failed += 1
            msg = str(e).rstrip(".")
            what = msg if msg.startswith("Can't") else "Can't check it: " + msg
            _p(f"ERR  {f.name}: {what}. "
               "'tonearm verify' tells you whether it's damaged.")
            continue
        mark = {"genuine": "OK  ", "lossy": "lossy", "inconclusive": "??  ", "dsd": "DSD "}.get(r.verdict, "WARN")
        flagged += r.verdict in ("suspect", "upsampled", "padded")
        _p(f"{mark} {f.name}: " + " ".join(r.messages))
    if failed:
        _p(f"{failed} file{'s' if failed != 1 else ''} couldn't be checked.")
        return 1
    return 0 if not flagged else 2


def cmd_spectrogram(args, s: Settings) -> int:
    from .probe import probe
    from .spectrum import spectrogram_png, spectrogram_slices
    failed = 0
    for f in _files(args):
        out = Path(args.output) if args.output and len(args.paths) == 1 else f.with_suffix(".spectrogram.png")
        try:
            info = probe(f)
            spectrogram_png(f, out, info=info)
        except (ToolError, ValueError, OSError) as e:
            failed += 1
            _p(f"✗ {f.name}: Can't draw a spectrogram: {e}")
            continue
        _p(f"{f.name} → {out}")
        st = info.stream(0)
        if st and spectrogram_slices(info.duration, st.sample_rate):
            _p(f"  Long file: drawn from 1,200 short slices spread over all of it, so without axes. Time runs left "
               f"to right; frequency runs from 0 Hz at the bottom to {st.sample_rate / 2000:g} kHz at the top.")
    return 1 if failed else 0


def cmd_convert(args, s: Settings) -> int:
    from .convert import ConvertOptions, convert_file, plan_batch
    files = _files(args)
    opts = ConvertOptions(
        target=args.to, quality=args.quality, out_dir=Path(args.output) if args.output else None,
        mirror_root=Path(args.keep_structure) if args.keep_structure else None,
        sample_rate=args.sample_rate, bit_depth=args.bit_depth, strict=args.strict,
        verify=not args.no_verify, conflict=args.on_conflict, copy_tags=not args.no_tags,
        copy_pictures=not args.no_cover, id3_version=s.id3_version)
    plans = plan_batch(files, opts)
    jobs = []
    blocked = 0
    for f, plan in zip(files, plans):
        if isinstance(plan, Exception):
            _p(f"✗ {f.name}: {plan}")
            blocked += 1
            continue
        if plan.blocked:
            _p(f"✗ {f.name}: {plan.blocked}")
            blocked += 1
            continue
        tag = "bit-perfect" if plan.bit_perfect else "not bit-perfect"
        _p(f"• {f.name} → {plan.dst.name} [{tag}]" + "".join(f"\n    ! {w}" for w in plan.warnings))
        if not args.dry_run:
            jobs.append(Job(f.name, lambda ctx, f=f, plan=plan: (
                lambda r: f"→ {r.dst.name}" + (" (verified bit-perfect)" if r.verified else ""))(
                convert_file(f, opts, ctx, plan=plan)), f))
    if args.dry_run:
        return 0
    if not jobs:
        return 1 if blocked else 0
    rc = _run_batch(jobs, args.jobs or s.jobs)
    return rc or (1 if blocked else 0)


def cmd_extract(args, s: Settings) -> int:
    from .extract import ExtractOptions, extract_audio
    opts = ExtractOptions(out_dir=Path(args.output) if args.output else None,
                          streams="all" if args.all_streams else "default",
                          container="mka" if args.mka else "auto", conflict=args.on_conflict)
    jobs = [Job(f.name, lambda ctx, f=f: "→ " + ", ".join(p.name for p in extract_audio(f, opts, ctx)), f)
            for f in _files(args)]
    return _run_batch(jobs, args.jobs or s.jobs)


def cmd_split(args, s: Settings) -> int:
    from .split import SplitOptions, can_split, split_file
    opts = SplitOptions(out_dir=Path(args.output) if args.output else None, lossless_format=args.format,
                        template=args.template, verify=not args.no_verify, id3_version=s.id3_version,
                        cue_encoding=args.encoding)
    files = expand(args.paths, cue=True)
    cues = [f for f in files if f.suffix.lower() == ".cue"]
    covered = set()
    for c in cues:          # don't split an image twice when both the .cue and the audio were given
        from .cue import load_cue, resolve_audio_file
        try:
            sheet = load_cue(c, args.encoding)
            covered |= {resolve_audio_file(sheet, t.file) for t in sheet.tracks}
        except OSError:
            pass
    targets = cues + [f for f in files if f.suffix.lower() != ".cue" and f not in covered and can_split(f)]
    if not targets:
        raise SystemExit("Nothing to split: give a .cue file, a FLAC with an embedded cue sheet, or a file with chapters.")

    def run(ctx, f):
        r = split_file(f, opts, ctx)
        extra = " (verified bit-perfect)" if r.verified else ""
        for n in r.notes:
            ctx.log(n)
        return f"{len(r.outputs)} tracks{extra}"

    return _run_batch([Job(f.name, lambda ctx, f=f: run(ctx, f), f) for f in targets], args.jobs or s.jobs)


def cmd_covers(args, s: Settings) -> int:
    from .extract import export_covers
    r = export_covers(_files(args), out_dir=args.output, per_folder=not args.per_file,
                      overwrite=args.overwrite, all_pictures=args.all)
    for p in r.written:
        _p(f"saved {p}")
    for p in r.skipped_existing:
        _p(f"exists, not overwritten: {p}")
    _p(f"{len(r.written)} image(s) saved, {len(r.without_art)} file(s) without cover art.")
    return 0


def cmd_export(args, s: Settings) -> int:
    from .extract import export_table
    out = export_table(_files(args), args.output)
    _p(f"Wrote {out}")
    return 0


def _tag_changes(args) -> dict:
    fields = ["title", "artist", "album", "albumartist", "tracknumber", "tracktotal", "discnumber",
              "disctotal", "date", "genre", "composer", "comment"]
    changes = {f: getattr(args, f) for f in fields if getattr(args, f) is not None}
    for f in args.clear or []:
        changes[f] = None
    return changes


def cmd_tags(args, s: Settings) -> int:
    from . import tags as T
    files = _files(args)
    if args.tags_cmd == "show":
        for f in files:
            ts = T.read_tags(f)
            _p(f"── {f}")
            for k, v in sorted(ts.as_flat_dict().items()):
                _p(f"   {k:28s} {v[:120]}")
            for p in ts.pictures:
                w, h = p.size
                _p(f"   {'picture':28s} {p.type_name}, {p.mime}, {w}×{h}, {len(p.data) // 1024} KB")
        return 0
    if args.tags_cmd == "set":
        changes = _tag_changes(args)
        pictures = None
        if args.cover:
            pictures = [T.Picture.from_file(args.cover)]
        if args.remove_cover:
            pictures = []
        if not changes and pictures is None:
            raise SystemExit("Nothing to change: give e.g. --album \"Name\" or --cover front.jpg")
        for f in files:
            try:
                changed = T.update_tags(f, changes, pictures=pictures, id3_version=s.id3_version)
                _p(f"{'updated' if changed else 'unchanged'}: {f.name}")
            except T.TagWriteUnsupported as e:
                _p(f"skipped {f.name}: {e}")
        return 0
    if args.tags_cmd == "number":
        total = str(len(files))
        for i, f in enumerate(files, 1):
            T.update_tags(f, {"tracknumber": str(i), "tracktotal": total}, id3_version=s.id3_version)
            _p(f"{i:>3}/{total}  {f.name}")
        return 0
    if args.tags_cmd == "from-filename":
        from .filename import guess_pattern, parse
        pattern = args.pattern or guess_pattern(files)
        if not pattern:
            raise SystemExit("Couldn't guess a pattern; pass --pattern, e.g. \"{track} - {artist} - {title}\"")
        _p(f"Pattern: {pattern}")
        for f in files:
            vals = parse(f, pattern)
            if not vals:
                _p(f"  no match: {f.name}")
                continue
            _p(f"  {f.name}: " + ", ".join(f"{k}={v}" for k, v in vals.items()))
            if not args.dry_run:
                T.update_tags(f, vals, id3_version=s.id3_version)
        if args.dry_run:
            _p("(dry run: nothing written)")
        return 0
    if args.tags_cmd == "lookup":
        from . import musicbrainz as MB
        client = MB.Client(s.acoustid_app_key, s.acoustid_user_key, s.mb_contact)
        matches = MB.lookup(files, client, with_cover=not args.no_cover, cover_size=s.cover_size)
        for m in matches:
            if not m.proposed:
                _p(f"✗ {m.path.name}: {m.error or 'no match'}")
                continue
            p = m.proposed
            _p(f"✓ {m.path.name} ({m.score:.0%}): {p.get('tracknumber')}. {p.get('artist')} — {p.get('title')} "
               f"[{p.get('album')}{', ' + p.get('date')[:4] if p.get('date') else ''}]")
            if args.apply:
                MB.apply_match(m, cover=not args.no_cover, id3_version=s.id3_version)
        if not args.apply:
            _p("(preview only — add --apply to write these tags)")
        return 0
    return 2


def cmd_rename(args, s: Settings) -> int:
    from .organize import DEFAULT_TEMPLATE, FILENAME_TEMPLATE, apply_renames, plan_renames
    files = _files(args)
    template = args.template or (DEFAULT_TEMPLATE if args.dest else FILENAME_TEMPLATE)
    items = plan_renames(files, template, args.dest)
    changes = [i for i in items if i.status == "ok"]
    for i in items:
        if i.status == "error":
            _p(f"✗ {i.src.name}: {i.note}")
        elif i.status == "ok":
            _p(f"  {i.src}\n→ {i.dst}")
    if not changes:
        _p("Nothing to rename.")
        return 0
    if args.dry_run:
        _p(f"(dry run: {len(changes)} file(s) would be {'copied' if args.copy else 'moved'})")
        return 0
    log = apply_renames(items, copy=args.copy)
    _p(f"{len(changes)} file(s) {'copied' if args.copy else 'moved'}." + (f" Undo with: tonearm undo \"{log}\"" if log else ""))
    return 0


def cmd_undo(args, s: Settings) -> int:
    from .organize import undo
    problems = undo(args.log)
    for p in problems:
        _p(f"! {p}")
    _p("Undo finished." if not problems else f"Undo finished with {len(problems)} problem(s).")
    return 0 if not problems else 1


def cmd_loudness(args, s: Settings) -> int:
    from . import loudness as L
    files = _files(args)
    if args.clear:
        for f in files:
            L.clear_replaygain(f, s.id3_version)
            _p(f"cleared: {f.name}")
        return 0
    opts = L.LoudnessOptions(album_mode=args.album_mode, peak="true" if args.true_peak else "sample",
                             write=not args.dry_run, id3_version=s.id3_version)
    ms: list = [None] * len(files)

    def measure(ctx, i, f):
        ms[i] = L.measure(f, cancel=ctx.cancel, on_progress=ctx.progress)
        return f"{ms[i].integrated:.2f} LUFS" if ms[i].integrated is not None else "silent"

    rc = _run_batch([Job(f.name, lambda ctx, i=i, f=f: measure(ctx, i, f), f) for i, f in enumerate(files)],
                    args.jobs or s.jobs)
    done = [m for m in ms if m is not None]
    for r in L.compute(done, opts):
        album = f" | album {r.album_gain:+.2f} dB" if r.album_gain is not None else ""
        if r.track_gain is not None:
            _p(f"{r.path.name}: track {r.track_gain:+.2f} dB, peak {r.peak:.4f}{album}")
        if opts.write:
            L.write_result(r, s.id3_version)
    if args.dry_run:
        _p("(dry run: no tags written)")
    return rc


def cmd_devices(args, s: Settings) -> int:
    from .playback.outputs import PlaybackUnavailable, list_devices
    try:
        devices = list_devices()
    except PlaybackUnavailable as e:
        _p(f"Error: {e}")
        return 3
    if not devices:
        _p("No sound outputs found.")
        return 1
    for i, d in enumerate(devices, 1):
        notes = [f"{d.channels} channels"] + ([f"now at {d.rate / 1000:g} kHz"] if d.rate else [])
        if d.default:
            notes.append("system default")
        if d.id == s.play_device:
            notes.append("picked in Tonearm")
        if not d.hardware:
            notes.append("goes through the system mixer, so not for bit-perfect playback")
        _p(f"{i:>2}. {d.name} ({', '.join(notes)})")
        _p(f"    id: {d.id}")
    return 0


def cmd_play(args, s: Settings) -> int:
    import threading

    from .playback import Track
    from .playback.client import Player

    files = expand(args.paths, sacd=True)
    if not files:
        raise SystemExit("No matching audio/video files found.")
    device = s.play_device if args.device is None else args.device
    if device.isdigit():
        from .playback.outputs import list_devices
        devices = list_devices()
        k = int(device)
        if not 1 <= k <= len(devices):
            _p(f"Error: there is no output number {k}. See: tonearm devices")
            return 2
        device = devices[k - 1].id
    bitperfect = s.play_bitperfect if args.bit_perfect is None else args.bit_perfect
    volume = s.play_volume if args.volume is None else max(0, min(100, args.volume)) / 100
    dop = s.play_dop if args.dop is None else args.dop
    tracks: list[Track] = []
    names: list[str] = []
    for f in files:
        if f.suffix.lower() == ".iso":           # an SACD disc image: each of its tracks
            from .sacd import NotSacd, read_disc
            try:
                area = read_disc(f).area(args.area)
            except NotSacd as e:
                _p(f"Error: {e}")
                continue
            for t in area.tracks:
                tracks.append(Track(uid=str(len(tracks)), path=str(f), title=t.title, duration=t.duration,
                                    sacd_track=t.number, sacd_area=area.kind))
                names.append(f"{f.name}, track {t.number}" + (f": {t.title}" if t.title else ""))
        else:
            tracks.append(Track(uid=str(len(tracks)), path=str(f), title=f.name))
            names.append(f.name)
    if not tracks:
        return 1
    done = threading.Event()
    playing = {"index": 0, "failed": 0}
    shown_output: list[dict] = []

    def after(i: int) -> Track | None:
        return tracks[i + 1] if i + 1 < len(tracks) else None

    def on_event(e: dict) -> None:
        kind = e.get("type")
        if kind == "output":
            what = {k: e.get(k) for k in ("title", "detail", "notes")}
            if not shown_output or shown_output[-1] != what:
                shown_output.append(what)
                _p(f"  {e['title']}: {e['detail']}")
                for n in e.get("notes") or []:
                    _p(f"    {n}")
        elif kind == "track":
            i = int(e["track"])
            playing["index"] = i
            _p(f"[{i + 1}/{len(tracks)}] {names[i]}  ({e.get('source') or ''})")
            player.set_next(after(i))
        elif kind == "verified":
            _p(f"  {'Verified' if e.get('ok') else 'Not verified'}: {e['message']}")
        elif kind == "warning":
            _p(f"  Note: {e['message']}")
        elif kind == "error":
            _p(f"  Error: {e['message']}")
            playing["failed"] += 1
            if e.get("kind") in ("cantplay", "decode") and e.get("track") is not None:
                nxt = after(int(e["track"]))
                if nxt is not None:
                    player.play(nxt, next=after(int(nxt.uid)))
                    return
            done.set()
        elif kind == "ended":
            done.set()

    player = Player(on_event)
    player.configure(device=device, bitperfect=bitperfect, volume=volume, dop=dop, ffmpeg=s.ffmpeg_path or None,
                     ffprobe=s.ffprobe_path or None)
    start = max(0.0, args.start or 0.0)
    player.play(tracks[0], next=after(0), start=start)
    try:
        while not done.wait(0.5):
            pass
    except KeyboardInterrupt:
        _p("Stopped.")
        return 130
    finally:
        player.close()
    return 0 if playing["failed"] == 0 else 1


def cmd_web(args, s: Settings) -> int:
    from .server import DEFAULT_PORT, MissingWebPackages, run
    try:
        return run(args.host, DEFAULT_PORT if args.port is None else args.port, roots=args.root or None,
                   open_browser=not args.no_browser, new_token=args.new_token, say=_p)
    except MissingWebPackages as e:
        _p(f"Error: {e}")
        return 3


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tonearm", description="Non-destructive audio toolbox: convert, tag, "
                                "extract, split, rename, loudness and inspection.")
    p.add_argument("--version", action="version", version=f"tonearm {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, func, help_, paths=True):
        sp = sub.add_parser(name, help=help_, description=help_)
        if paths:
            sp.add_argument("paths", nargs="+", help="files or folders (folders are scanned recursively)")
        sp.set_defaults(func=func)
        return sp

    add("doctor", cmd_doctor, "check that FFmpeg & co. are installed", paths=False)
    sp = add("info", cmd_info, "show technical details and main tags")
    sp.add_argument("--json", action="store_true", help="machine-readable output")
    add("verify", cmd_verify, "decode everything; for FLAC, compare with the stored MD5 checksum")
    add("check", cmd_check, "spot fake lossless, upsampled or padded files")
    sp = add("spectrogram", cmd_spectrogram, "save a spectrogram PNG")
    sp.add_argument("-o", "--output", help="output PNG (single input only)")

    sp = add("convert", cmd_convert, "convert to another format (bit-perfect when lossless)")
    sp.add_argument("--to", required=True, choices=list(formats.TARGETS), help="target format")
    sp.add_argument("--quality", help="preset: flac 0/5/8, mp3 v0/v2/320/256/192/128, aac 256/192/128, "
                                      "opus 192/160/128/96, vorbis q8/q6/q5")
    sp.add_argument("-o", "--output", help="output folder (default: next to each source)")
    sp.add_argument("--keep-structure", metavar="ROOT", help="recreate sub-folders below ROOT in the output folder")
    sp.add_argument("--sample-rate", type=int, help="resample (not bit-perfect)")
    sp.add_argument("--bit-depth", type=int, choices=(16, 24, 32), help="change bit depth (lossless targets)")
    sp.add_argument("--strict", action="store_true", help="refuse anything that isn't bit-perfect")
    sp.add_argument("--no-verify", action="store_true", help="skip the MD5 check of bit-perfect outputs")
    sp.add_argument("--on-conflict", choices=("rename", "skip", "overwrite"), default="rename")
    sp.add_argument("--no-tags", action="store_true", help="don't copy tags")
    sp.add_argument("--no-cover", action="store_true", help="don't copy cover art")
    sp.add_argument("--dry-run", action="store_true", help="only show what would happen")
    sp.add_argument("-j", "--jobs", type=int, help="parallel jobs")

    sp = add("extract", cmd_extract, "copy the audio out of video files without re-encoding")
    sp.add_argument("-o", "--output")
    sp.add_argument("--all-streams", action="store_true", help="every audio track, not just the default one")
    sp.add_argument("--mka", action="store_true", help="always use Matroska audio (.mka)")
    sp.add_argument("--on-conflict", choices=("rename", "skip", "overwrite"), default="rename")
    sp.add_argument("-j", "--jobs", type=int)

    sp = add("split", cmd_split, "split by .cue sheet, embedded cue sheet or chapters")
    sp.add_argument("-o", "--output")
    sp.add_argument("--format", default="same", choices=("same", "flac", "alac", "wav", "aiff"),
                    help="format for lossless sources (default: same as source)")
    sp.add_argument("--template", default="[{track:02} - ]{title}", help="track file name template")
    sp.add_argument("--encoding", default="auto", help="cue sheet text encoding (auto, cp1252, shift_jis, gbk...)")
    sp.add_argument("--no-verify", action="store_true")
    sp.add_argument("-j", "--jobs", type=int)

    sp = add("covers", cmd_covers, "save embedded cover art as image files")
    sp.add_argument("-o", "--output")
    sp.add_argument("--per-file", action="store_true", help="one image per file instead of one per folder")
    sp.add_argument("--all", action="store_true", help="all pictures, not just the front cover")
    sp.add_argument("--overwrite", action="store_true")

    sp = add("export", cmd_export, "export tags + technical info to CSV or JSON")
    sp.add_argument("-o", "--output", required=True, help="output .csv or .json")

    tp = sub.add_parser("tags", help="read and write tags")
    tsub = tp.add_subparsers(dest="tags_cmd", required=True)
    for name, help_ in (("show", "show all tags"), ("set", "set or clear fields"),
                        ("number", "number tracks 1..N in the given order"),
                        ("from-filename", "fill tags from file names"),
                        ("lookup", "identify with AcoustID/MusicBrainz")):
        sp = tsub.add_parser(name, help=help_, description=help_)
        sp.add_argument("paths", nargs="+")
        sp.set_defaults(func=cmd_tags)
        if name == "set":
            for f in ("title", "artist", "album", "albumartist", "tracknumber", "tracktotal", "discnumber",
                      "disctotal", "date", "genre", "composer", "comment"):
                sp.add_argument(f"--{f}")
            sp.add_argument("--clear", nargs="+", metavar="FIELD", help="fields to delete")
            sp.add_argument("--cover", help="image to embed as front cover")
            sp.add_argument("--remove-cover", action="store_true")
        if name == "from-filename":
            sp.add_argument("--pattern", help='e.g. "{track} - {artist} - {title}" (default: auto-detect)')
            sp.add_argument("--dry-run", action="store_true")
        if name == "lookup":
            sp.add_argument("--apply", action="store_true", help="write the proposed tags")
            sp.add_argument("--no-cover", action="store_true")

    sp = add("rename", cmd_rename, "rename / organise files from their tags")
    sp.add_argument("--template", help="default: '[{track:02} - ]{title}' in place, or "
                                       "'{albumartist}/{album}[ ({year})]/[{track:02} - ]{title}' with --dest")
    sp.add_argument("--dest", help="organise into this folder (creates sub-folders)")
    sp.add_argument("--copy", action="store_true", help="copy instead of move")
    sp.add_argument("--dry-run", action="store_true")
    sp = sub.add_parser("undo", help="undo a rename (give the log file it printed)")
    sp.add_argument("log")
    sp.set_defaults(func=cmd_undo)

    sp = add("loudness", cmd_loudness, "measure loudness and write ReplayGain tags")
    sp.add_argument("--album-mode", choices=("tags", "folder", "none"), default="tags",
                    help="group albums by album tag (default), by folder, or track gain only")
    sp.add_argument("--true-peak", action="store_true", help="store true peak instead of sample peak")
    sp.add_argument("--dry-run", action="store_true", help="measure only")
    sp.add_argument("--clear", action="store_true", help="remove ReplayGain tags")
    sp.add_argument("-j", "--jobs", type=int)

    sp = add("play", cmd_play, "play files in order (Ctrl+C stops)")
    sp.add_argument("--bit-perfect", dest="bit_perfect", action="store_true", default=None,
                    help="send the samples untouched: the device switches to each file's sample rate and the "
                         "volume is left to your DAC or amplifier")
    sp.add_argument("--shared", dest="bit_perfect", action="store_false",
                    help="play like any app, mixed with other sounds (the default)")
    sp.add_argument("--device", help="an output's number or id from `tonearm devices` (default: the one picked in "
                                     "the app, or the system's)")
    sp.add_argument("--dop", dest="dop", action="store_true", default=None,
                    help="with --bit-perfect, send DSD (DSF, DFF, SACD) untouched as DoP, for DACs that take it")
    sp.add_argument("--no-dop", dest="dop", action="store_false", help="convert DSD to 176.4 kHz PCM (the default)")
    sp.add_argument("--area", choices=["stereo", "multichannel"],
                    help="which area of an SACD disc to play (default: stereo, if the disc has it)")
    sp.add_argument("--volume", type=float, help="0 to 100 (shared mode only)")
    sp.add_argument("--start", type=float, help="start this many seconds into the first file")
    add("devices", cmd_devices, "list the sound outputs Tonearm can play on", paths=False)

    sp = add("web", cmd_web, "start the web version on this computer and open it in the browser", paths=False)
    sp.add_argument("--host", default="127.0.0.1", help="address to listen on (default: 127.0.0.1, this computer "
                                                        "only; any other address needs the access token)")
    sp.add_argument("--port", type=int, help="port (default: 8710, or the next free one; 0 picks any)")
    sp.add_argument("--root", action="append", metavar="FOLDER",
                    help="a folder the browser may open and add from (repeatable; default: your home folder)")
    sp.add_argument("--no-browser", action="store_true", help="don't open the browser")
    sp.add_argument("--new-token", action="store_true", help="make a new access token (other addresses only)")
    return p


def main(argv: list[str] | None = None) -> int:
    from .playback import AUDIO_SERVICE_FLAG
    if AUDIO_SERVICE_FLAG in (sys.argv[1:] if argv is None else argv):
        # The packaged command line runs itself again with this flag to get its audio engine (playback/client.py).
        from .playback.engine import main as audio_engine
        return audio_engine()
    parser = build_parser()
    args = parser.parse_args(argv)
    s = Settings.load()
    try:
        return int(args.func(args, s) or 0)
    except ToolNotFound as e:
        _p(f"Error: {e}")
        return 3
    except KeyboardInterrupt:
        return 130
    except (ToolError, ValueError, OSError, RuntimeError) as e:
        _p(f"Error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
