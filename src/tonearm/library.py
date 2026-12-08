"""The library: files with their tags and technical details, albums built from them, problems worth a look,
and remembered quality-check results.

Shared by the desktop app and the web version, so both show the same albums and the same verdicts.
Nothing here imports Qt.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import formats, tags as tagmod
from .formats import AUDIO_EXTENSIONS, CUE_EXTENSIONS, SACD_EXTENSIONS, VIDEO_EXTENSIONS
from .settings import config_dir

SHORT_CODECS = {"ALAC (Apple Lossless)": "ALAC", "PCM float": "PCM", "Monkey's Audio": "APE"}


@dataclass(eq=False)
class FileItem:
    path: Path
    kind: str                                 # audio | video | cue
    tags: tagmod.TagSet | None = None
    qi: tagmod.QuickInfo | None = None
    taggable: bool = False
    format: str = ""                          # FLAC, MP3, WAV, CUE sheet...
    quality: str = ""                         # 16-bit / 44.1 kHz, 320 kbps / 44.1 kHz...
    duration: float | None = None
    size: int = 0
    tracks: int | None = None                 # cue sheets: number of tracks
    cue_audio: Path | None = None             # cue sheets: the audio file they describe
    has_video: bool = False
    status: str = ""
    level: str = ""                           # "", ok, warn, error, busy, idle
    detail: str = ""                          # longer explanation (tooltip)
    loaded: bool = False
    order: int = 0                            # when it was added
    checks: dict = field(default_factory=dict)   # auth / integrity / reviewed
    extra: dict = field(default_factory=dict)

    @property
    def lossless(self) -> bool | None:
        return self.qi.lossless if self.qi else None

    @property
    def name(self) -> str:
        return self.path.name

    def tag(self, key: str) -> str:
        return self.tags.get(key) if self.tags else ""

    @property
    def title(self) -> str:
        return self.tag("title") or self.path.stem

    @property
    def artist(self) -> str:
        return self.tag("artist")


def kind_of(path: Path) -> str | None:
    s = path.suffix.lower()
    if s in AUDIO_EXTENSIONS:
        return "audio"
    if s in VIDEO_EXTENSIONS:
        return "video"
    if s in CUE_EXTENSIONS:
        return "cue"
    if s in SACD_EXTENSIONS:
        from .sacd import is_sacd
        return "audio" if is_sacd(path) else None
    return None


# --------------------------------------------------------------------------- SACD disc images


def is_sacd_item(it: FileItem) -> bool:
    """An SACD disc image, or one of its tracks (see sacd_tracks): Tonearm plays them; its other tools can't read
    them yet."""
    return it.format == "SACD"


def sacd_tracks(it: FileItem) -> list[FileItem]:
    """The tracks of an SACD disc image's default area, as items of their own (same path, read-only, made once per
    load): the queue and the album page show these. Any other item gives [it]."""
    disc = it.extra.get("sacd")
    if not disc or "sacd_track" in it.extra:
        return [it]
    made = it.extra.get("sacd_items")
    if made is not None:
        return made
    out = []
    total = len(disc["tracks"])
    for t in disc["tracks"]:
        ts = tagmod.TagSet()
        for key in ("album", "albumartist", "date", "label", "copyright", "catalognumber", "discnumber",
                    "disctotal"):
            v = it.tag(key)
            if v:
                ts.set(key, v)
        ts.set("title", t["title"] or f"Track {t['number']}")
        ts.set("artist", t["performer"] or it.tag("albumartist"))
        ts.set("tracknumber", str(t["number"]))
        ts.set("tracktotal", str(total))
        for key in ("composer", "isrc"):
            if t.get(key):
                ts.set(key, t[key])
        qi = tagmod.QuickInfo(codec="dsd", lossless=True, sample_rate=it.qi.sample_rate if it.qi else 0, bits=1,
                              channels=it.qi.channels if it.qi else 2, duration=t["duration"])
        out.append(FileItem(it.path, "audio", tags=ts, qi=qi, taggable=False, format="SACD", quality=it.quality,
                            duration=t["duration"], loaded=True, order=it.order,
                            extra={"sacd_track": t["number"], "sacd_area": disc["area"], "sacd_disc": it,
                                   "id": f"{it.extra.get('id')}:{t['number']}" if it.extra.get("id") else None}))
    it.extra["sacd_items"] = out
    return out


def expand_sacd(items: Iterable[FileItem]) -> list[FileItem]:
    """These items with each SACD disc image replaced by its tracks."""
    out = []
    for it in items:
        out.extend(sacd_tracks(it) if it.extra.get("sacd") else [it])
    return out


def _load_sacd(item: FileItem) -> None:
    from .sacd import read_disc
    disc = read_disc(item.path)
    area = disc.area()
    ts = tagmod.TagSet()
    ts.set("album", disc.title or disc.album_title or item.path.stem)
    ts.set("albumartist", disc.artist or disc.album_artist)
    ts.set("artist", disc.artist or disc.album_artist)
    ts.set("date", disc.date)
    ts.set("label", disc.publisher)
    ts.set("copyright", disc.copyright)
    ts.set("catalognumber", disc.catalog)
    if disc.set_size > 1:
        ts.set("discnumber", str(disc.set_number))
        ts.set("disctotal", str(disc.set_size))
    ts.set("title", disc.title or item.path.stem)
    item.tags = ts
    item.taggable = False
    item.format = "SACD"
    item.qi = tagmod.QuickInfo(codec="dsd", lossless=True, sample_rate=area.dsd_rate, bits=1, channels=area.channels,
                               duration=area.duration)
    item.duration = area.duration
    item.tracks = len(area.tracks)
    words = [item.qi.quality_label(), "stereo" if area.kind == "stereo" else f"{area.channels} channels"]
    if area.dst:
        words.append("DST")
    item.quality = ", ".join(words)
    item.extra.pop("sacd_items", None)
    item.extra["sacd"] = {
        "area": area.kind, "areas": [a.kind for a in disc.areas], "dst": area.dst, "channels": area.channels,
        "tracks": [{"number": t.number, "title": t.title, "performer": t.performer, "composer": t.composer,
                    "isrc": t.isrc, "duration": t.duration} for t in area.tracks],
    }


# --------------------------------------------------------------------------- quality words


def rate_short(sr: int | None) -> str:
    if not sr:
        return ""
    k = sr / 1000
    return f"{k:g}"


def codec_name(it: FileItem) -> str:
    f = it.format.replace("Video, ", "")
    return SHORT_CODECS.get(f, f)


def quality_kind(it: FileItem) -> str:
    """hires | lossless | lossy | '' (unknown)."""
    qi = it.qi
    if qi is None or not qi.codec:
        return ""
    if qi.codec == "dsd":
        return "hires"
    if qi.lossless:
        if (qi.bits or 16) > 16 or (qi.sample_rate or 44100) > 48000:
            return "hires"
        return "lossless"
    return "lossy"


def short_quality(it: FileItem, with_codec: bool = True) -> str:
    """'FLAC 16/44.1', 'MP3 320', 'DSD64': short enough for a chip."""
    qi = it.qi
    if it.kind == "cue":
        return f"{it.tracks} tracks" if it.tracks else "Cue sheet"
    if qi is None or not qi.codec:
        return it.format or ""
    name = codec_name(it) if with_codec else ""
    if qi.codec == "dsd":
        return qi.quality_label()
    if qi.lossless:
        body = "/".join(x for x in (str(qi.bits) if qi.bits else "", rate_short(qi.sample_rate)) if x)
    else:
        body = str(round(qi.bitrate / 1000)) if qi.bitrate else ""
    return " ".join(x for x in (name, body) if x)


def long_quality(it: FileItem) -> str:
    """'Lossless 16-bit / 44.1 kHz', 'Lossy MP3, 320 kbps'."""
    qi = it.qi
    if qi is None or not qi.codec:
        return it.format
    if qi.lossless:
        return ("Hi-Res " if quality_kind(it) == "hires" else "Lossless ") + qi.quality_label()
    return f"Lossy {codec_name(it)}" + (f", {round(qi.bitrate / 1000)} kbps" if qi.bitrate else "")


def channels_word(n: int) -> str:
    return {0: "", 1: "mono", 2: "stereo", 6: "5.1 surround", 8: "7.1 surround"}.get(n, f"{n} channels")


def track_gain_db(it: FileItem) -> float | None:
    """ReplayGain track gain (−18 LUFS reference), also from Opus R128 tags."""
    if not it.tags:
        return None
    v = it.tags.first("replaygain_track_gain")
    if v:
        try:
            return float(v.lower().replace("db", "").strip())
        except ValueError:
            return None
    v = it.tags.first("r128_track_gain")
    if v:
        try:
            return int(v) / 256.0 + 5.0
        except ValueError:
            return None
    return None


def db(v: float | None, digits: int = 1) -> str:
    if v is None:
        return ""
    s = f"{v:+.{digits}f} dB"
    return s.replace("-", "−")


# --------------------------------------------------------------------------- problems


WARN_VERDICTS = {"suspect", "upsampled", "padded"}


def item_issue(it: FileItem) -> str | None:
    """A short description of what needs a human look, or None."""
    if it.checks.get("reviewed"):
        return None
    integ = it.checks.get("integrity")
    if integ and not integ.get("ok", True):
        return integ.get("summary") or "Damaged"
    auth = it.checks.get("auth")
    if auth and auth.get("verdict") in WARN_VERDICTS:
        return auth.get("short") or "Worth a look"
    if it.level == "error":
        return it.status or "Failed"
    return None


def needs_attention(it: FileItem) -> bool:
    return item_issue(it) is not None


# --------------------------------------------------------------------------- remembered check results


class ChecksCache:
    """Quality-check results by file, kept while the file is unchanged (size + modification time)."""

    def __init__(self):
        self.path = config_dir() / "checks.json"
        self._data: dict[str, dict] = {}
        self._lock = threading.Lock()
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._data = {}

    @staticmethod
    def _stamp(p: Path) -> tuple[int, int] | None:
        try:
            st = p.stat()
        except OSError:
            return None
        return st.st_size, int(st.st_mtime)

    def get(self, p: Path) -> dict:
        stamp = self._stamp(p)
        with self._lock:
            d = self._data.get(str(p))
        if not d or stamp is None or (d.get("size"), d.get("mtime")) != stamp:
            return {}
        return {k: v for k, v in d.items() if k in ("auth", "integrity", "reviewed")}

    def put(self, it: FileItem) -> None:
        stamp = self._stamp(it.path)
        if stamp is None:
            return
        with self._lock:
            if it.checks:
                self._data[str(it.path)] = {"size": stamp[0], "mtime": stamp[1], **it.checks}
            else:
                self._data.pop(str(it.path), None)

    def save(self) -> None:
        with self._lock:
            data = dict(self._data)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass


def auth_to_dict(a) -> dict:
    return {"verdict": a.verdict, "short": a.short(), "messages": list(a.messages), "cutoff": a.cutoff_hz,
            "rate": a.sample_rate, "used_bits": a.used_bits}


def integrity_to_dict(r) -> dict:
    return {"ok": r.ok, "summary": r.summary(), "flac_md5": r.flac_md5, "errors": list(r.errors[:5])}


AUTH_LEVEL = {"genuine": "ok", "lossy": "idle", "inconclusive": "idle", "suspect": "warn", "upsampled": "warn",
              "padded": "warn", "dsd": "idle"}


def status_from_checks(it: FileItem) -> None:
    """Show remembered check results in the status column."""
    integ, auth = it.checks.get("integrity"), it.checks.get("auth")
    if integ and not integ.get("ok", True):
        it.status, it.level, it.detail = integ.get("summary", "Damaged"), "error", ""
    elif auth:
        it.status, it.level = auth.get("short", ""), AUTH_LEVEL.get(auth.get("verdict"), "idle")
        it.detail = " ".join(auth.get("messages", []))
        if it.checks.get("reviewed") and it.level == "warn":
            it.status, it.level = f"Reviewed: {it.status}", "idle"


# --------------------------------------------------------------------------- loading


# Reading tags with mutagen is pure Python work, so several threads doing it at once only take turns on the GIL:
# with 4 loader threads a big library loaded several times slower than with one, and the desktop window froze.
# Loaders take turns on the parse; waiting for ffprobe (videos, MKA, DTS...) still overlaps.
_PARSE_TURN = threading.Lock()


def load_item(item: FileItem, cache: ChecksCache | None = None) -> FileItem:
    """Read tags + technical summary (runs in a worker thread; safe to call from several at once)."""
    p = item.path
    try:
        st = p.stat()
        item.size, stamp = st.st_size, f"{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        item.size, stamp = 0, ""
    try:
        if p.suffix.lower() in SACD_EXTENSIONS:
            _load_sacd(item)
        elif item.kind == "cue":
            from .cue import load_cue, resolve_audio_file
            sheet = load_cue(p)
            item.format = "CUE sheet"
            item.tracks = len(sheet.tracks)
            item.quality = f"{item.tracks} tracks"
            ts = tagmod.TagSet()
            ts.set("album", sheet.title)
            ts.set("artist", sheet.performer)
            item.tags = ts
            item.taggable = False
            files = list(dict.fromkeys(sheet.files))
            item.cue_audio = resolve_audio_file(sheet, files[0]) if files else None
        else:
            with _PARSE_TURN:
                ts, qi, item.taggable = tagmod.read_file_info(p, ffprobe=False)
            info = None
            if ts is None or qi is None or item.kind == "video" or not qi.codec:
                from .probe import probe
                info = probe(p)                   # one ffprobe run gives both the streams and, if needed, the tags
                if ts is None:
                    ts = tagmod.tags_from_probe(info)
            # Keep what the app shows about embedded pictures, not their bytes: a cover in every track of a big
            # library would otherwise take gigabytes. The bytes are read again when a cover is drawn or exported.
            ts.pictures = [tagmod.PictureRef(pic, p, i, stamp) for i, pic in enumerate(ts.pictures)]
            item.tags = ts
            if info is not None:
                st = info.primary
                item.duration = info.duration
                item.has_video = info.has_video
                if st is not None:
                    item.qi = tagmod.QuickInfo(codec=st.codec, lossless=st.lossless, sample_rate=st.sample_rate,
                                               bits=st.bits, channels=st.channels, bitrate=st.bit_rate,
                                               duration=info.duration)
                    item.format = ("Video, " if info.has_video else "") + st.display_codec
                    item.quality = st.quality_label()
                else:
                    item.format = "No audio"
                    item.level, item.status = "warn", "No audio track"
            else:
                item.qi = qi
                item.duration = qi.duration
                if qi.codec == "pcm":
                    item.format = "AIFF" if p.suffix.lower() in (".aif", ".aiff", ".aifc") else "WAV"
                else:
                    item.format = formats.codec_display(qi.codec)
                item.quality = qi.quality_label()
        if cache is not None and item.kind != "cue":
            item.checks = cache.get(p)
            codec = item.qi.codec if item.qi else None
            if (codec == "dsd" or formats.is_dsd(codec)) and item.checks.get("auth", {}).get("verdict") == "lossy":
                item.checks.pop("auth")           # remembered from versions that called DSD lossy: check again
            if item.checks and item.level != "error":
                status_from_checks(item)
    except Exception as e:  # unreadable file: keep it in the list with a clear status
        item.level, item.status = "error", f"Can't read: {e}"
    item.loaded = True
    return item


# Audio formats mutagen can't open, so reading them means waiting for ffprobe (videos always do).
_FFPROBE_AUDIO = {".mka", ".dts", ".thd", ".caf", ".rf64", ".w64", ".amr"}


def needs_ffprobe(item: FileItem) -> bool:
    return item.kind == "video" or item.path.suffix.lower() in _FFPROBE_AUDIO


class Loader:
    """Reads files in the background (load_item) for the desktop app and the web version.

    Tags are read on one thread: that work is Python, so more threads only take turns on the GIL, and with four a
    10,000-track library loaded about 4x slower and froze the desktop window. Files that need ffprobe get a few
    threads of their own, because they mostly wait for it. For a file without an embedded cover, the loader also
    looks for a folder image, once per folder. `done(item)` is called on the loading thread."""

    def __init__(self, done: Callable[[FileItem], None], cache: ChecksCache | None = None, *,
                 probe_threads: int = 3):
        self.cache = cache
        self._done = done
        self._tags = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tonearm-load")
        self._probe = ThreadPoolExecutor(max_workers=max(1, probe_threads), thread_name_prefix="tonearm-probe")

    def submit(self, items: Iterable[FileItem]) -> None:
        for it in items:
            (self._probe if needs_ffprobe(it) else self._tags).submit(self._run, it)

    def _run(self, it: FileItem) -> None:
        load_item(it, self.cache)
        if it.kind != "cue" and not (it.tags and it.tags.front_cover()):
            _folder_image(it.path.parent)         # look for cover.jpg here, not on the UI thread while albums are built
        self._done(it)

    def shutdown(self) -> None:
        for pool in (self._tags, self._probe):
            pool.shutdown(wait=False, cancel_futures=True)



# --------------------------------------------------------------------------- albums

FOLDER_IMAGES = ("cover", "folder", "front", "album", "albumart")
IMAGE_EXT = (".jpg", ".jpeg", ".png")


@dataclass(eq=False)
class Album:
    key: tuple
    title: str
    artist: str
    kind: str                                     # audio | video
    items: list[FileItem] = field(default_factory=list)
    cues: list[FileItem] = field(default_factory=list)
    folder: Path | None = None
    memo: dict = field(default_factory=dict, repr=False)

    # -- facts
    @property
    def order(self) -> int:
        return max((i.order for i in self.items), default=0)

    @property
    def year(self) -> str:
        for it in self.items:
            d = it.tag("originaldate") or it.tag("date")
            if d[:4].isdigit():
                return d[:4]
        return ""

    @property
    def duration(self) -> float:
        return sum(i.duration or 0 for i in self.items)

    @property
    def size(self) -> int:
        return sum(i.size for i in self.items)

    @property
    def loaded(self) -> bool:
        return all(i.loaded for i in self.items)

    @property
    def quality(self) -> str:
        """hires | lossless | lossy | mixed | ''."""
        kinds = {quality_kind(i) for i in self.items} - {""}
        if not kinds:
            return ""
        if kinds == {"hires"}:
            return "hires"
        if kinds <= {"hires", "lossless"}:
            return "lossless"
        if kinds == {"lossy"}:
            return "lossy"
        return "mixed"

    def badge(self) -> str:
        """Short quality badge for album cards: '16/44.1', 'Hi-Res 24/96', 'MP3 320'."""
        q = self.quality
        qis = [i.qi for i in self.items if i.qi and i.qi.codec]
        if not qis:
            return "Video" if self.kind == "video" else ""
        if q in ("hires", "lossless"):
            forms = {(x.bits, x.sample_rate) for x in qis if x.codec != "dsd"}
            if any(x.codec == "dsd" for x in qis):
                return "DSD"
            if len(forms) == 1:
                bits, sr = forms.pop()
                body = "/".join(s for s in (str(bits) if bits else "", rate_short(sr)) if s)
                return ("Hi-Res " if q == "hires" else "") + body
            return "Hi-Res" if q == "hires" else "Lossless"
        if q == "lossy":
            names = {codec_name(i) for i in self.items if i.qi}
            name = names.pop() if len(names) == 1 else "Lossy"
            rates = [x.bitrate for x in qis if x.bitrate]
            if not rates:
                return name
            avg = round(sum(rates) / len(rates) / 1000)
            same = max(rates) - min(rates) < 2000
            return f"{name} {avg}" if same else f"{name} ~{avg}"
        return "Mixed"

    def quality_text(self) -> str:
        """Header chip: 'Lossless 16-bit / 44.1 kHz'."""
        q = self.quality
        qis = [i.qi for i in self.items if i.qi and i.qi.codec]
        if not qis:
            return ""
        if q in ("hires", "lossless"):
            labels = {x.quality_label() for x in qis}
            lead = "Hi-Res" if q == "hires" else "Lossless"
            return f"{lead} {labels.pop()}" if len(labels) == 1 else lead
        if q == "lossy":
            return f"Lossy {self.badge()}" + (" kbps" if self.badge()[-1:].isdigit() else "")
        return "Mixed quality"

    def formats(self) -> str:
        names = list(dict.fromkeys(codec_name(i) for i in self.items if i.format))
        return " and ".join(names[:3]) if names else ""

    def summary(self) -> str:
        n = len(expand_sacd(self.items))
        word = "file" if self.kind == "video" else "track"
        parts = [f"{n} {word}{'' if n == 1 else 's'}"]
        if self.duration:
            mins = round(self.duration / 60)
            parts.append(f"{mins} min" if mins < 90 else formats.format_duration(self.duration))
        if self.size:
            parts.append(formats.format_size(self.size))
        return ", ".join(parts)

    # -- art and tags
    def front_cover(self):
        if "cover" not in self.memo:
            self.memo["cover"] = None
            for it in self.items:
                if it.tags:
                    p = it.tags.front_cover()
                    if p is not None:
                        self.memo["cover"] = p
                        break
        return self.memo["cover"]

    def folder_image(self) -> Path | None:
        if "folder_image" not in self.memo:
            self.memo["folder_image"] = _folder_image(self.folder) if self.folder else None
        return self.memo["folder_image"]

    @property
    def has_cover(self) -> bool:
        return self.front_cover() is not None or self.folder_image() is not None

    @property
    def has_embedded_cover(self) -> bool:
        return all(it.tags and it.tags.front_cover() is not None for it in self.items if it.taggable)

    @property
    def has_replaygain(self) -> bool:
        tracks = [i for i in self.items if i.taggable and i.kind == "audio"]
        return bool(tracks) and all(track_gain_db(i) is not None for i in tracks)

    def album_gain(self) -> float | None:
        for it in self.items:
            if it.tags:
                v = it.tags.first("replaygain_album_gain")
                if v:
                    try:
                        return float(v.lower().replace("db", "").strip())
                    except ValueError:
                        pass
                v = it.tags.first("r128_album_gain")
                if v:
                    try:
                        return int(v) / 256.0 + 5.0
                    except ValueError:
                        pass
        return None

    @property
    def splittable(self) -> bool:
        """One long file that a cue sheet (or an embedded one) can split into tracks."""
        if self.cues:
            return True
        return (len(self.items) == 1 and self.items[0].tags is not None
                and "CUESHEET" in self.items[0].tags.extra)

    def checks_summary(self) -> tuple[str, str] | None:
        """(text, level) for the header chip about integrity checks."""
        res = [i.checks.get("integrity") for i in self.items]
        if not res or any(r is None for r in res):
            return None
        if all(r.get("ok") for r in res):
            if all(r.get("flac_md5") == "match" for r in res):
                return "FLAC checksums match", "ok"
            return "Decodes cleanly", "ok"
        bad = sum(1 for r in res if not r.get("ok"))
        return f"{bad} damaged file{'s' if bad != 1 else ''}", "warn"

    def search_text(self) -> str:
        bits = [self.title, self.artist] + [i.title for i in self.items] + [i.path.name for i in self.items]
        return " ".join(bits).lower()


# Cover images found per folder (cover.jpg, folder.png...). Kept from one album-list rebuild to the next: looking
# again each time listed every album folder on every rebuild, which took seconds on network shares. After Tonearm
# writes or moves files, or a folder is added again, forget_folder_images() makes it look again.
_FOLDER_IMG: dict[str, Path | None] = {}


def forget_folder_images(folders: Iterable[str | Path] | None = None) -> None:
    """Look for folder images again: in these folders and the folders above them, or everywhere."""
    if folders is None:
        _FOLDER_IMG.clear()
        return
    gone: set[str] = set()
    for f in folders:
        d = str(f)
        while d not in gone:
            gone.add(d)
            d, up = os.path.dirname(d), d
            if d == up:
                break
    for d in gone:
        _FOLDER_IMG.pop(d, None)


def _folder_image(folder: Path) -> Path | None:
    key = str(folder)
    if key in _FOLDER_IMG:
        return _FOLDER_IMG[key]
    found = None
    try:
        names = {e.name.lower(): e for e in os.scandir(folder) if e.is_file()}
    except OSError:
        names = {}
    for stem in FOLDER_IMAGES:
        for ext in IMAGE_EXT:
            e = names.get(stem + ext)
            if e is not None and found is None:
                found = Path(e.path)
    _FOLDER_IMG[key] = found
    return found


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


def _common(values: list[str]) -> str:
    vals = [v for v in values if v]
    if not vals:
        return ""
    first = vals[0]
    return first if all(_norm(v) == _norm(first) for v in vals) else ""


def group_albums(items: list[FileItem]) -> list[Album]:
    groups: dict[tuple, Album] = {}
    where: dict[tuple, set[Path]] = {}            # the folders each album's files are in
    parents: dict[str, tuple[Path, str]] = {}     # one Path per folder: Path.parent for every file was slow
    cues = []
    for it in items:
        if it.kind == "cue":
            cues.append(it)
            continue
        d = os.path.dirname(str(it.path))
        if d not in parents:
            parent = it.path.parent
            parents[d] = (parent, str(parent))
        folder, folder_s = parents[d]
        album = it.tag("album")
        aa = it.tag("albumartist")
        if album:
            key = ("a", it.kind, _norm(album), _norm(aa)) if aa else ("f", it.kind, _norm(album), folder_s)
        else:
            key = ("d", it.kind, folder_s)
        g = groups.get(key)
        if g is None:
            g = groups[key] = Album(key, album, aa, it.kind, folder=folder)
            where[key] = set()
        g.items.append(it)
        where[key].add(folder)

    for key, g in groups.items():
        g.items.sort(key=lambda i: ((i.tags.disc_int() or 0) if i.tags else 0,
                                    (i.tags.track_int() or 0) if i.tags else 0, i.path.name.lower()))
        folders = where[key]
        g.folder = Path(os.path.commonpath([str(f) for f in folders])) if len(folders) > 1 else next(iter(folders))
        if not g.artist:
            g.artist = _common([i.tag("albumartist") for i in g.items]) or _common([i.tag("artist") for i in g.items])
            if not g.artist:
                has = [i for i in g.items if i.tag("artist")]
                if g.kind == "video" and not has:
                    n = len(g.items)
                    g.artist = f"Video, {n} file{'s' if n != 1 else ''}"
                else:
                    g.artist = "Various artists" if has else "Unknown artist"
        if not g.title:
            if g.kind == "video" and len(g.items) == 1:
                g.title = g.items[0].title
            else:
                g.title = g.folder.name or str(g.folder)

    by_audio = {}
    by_folder: dict[Path, list[Album]] = {}
    for g in groups.values():
        for it in g.items:
            by_audio[str(it.path)] = g
        by_folder.setdefault(g.folder, []).append(g)
    for c in cues:
        g = by_audio.get(str(c.cue_audio)) if c.cue_audio else None
        if g is None:
            cands = [a for a in by_folder.get(c.path.parent, []) if a.kind == "audio"]
            g = cands[0] if len(cands) == 1 else None
        if g is not None:
            g.cues.append(c)
    return list(groups.values())


# --------------------------------------------------------------------------- worth a look


@dataclass
class Suggestion:
    key: str               # fake | nocover | noreplaygain | split | unreadable
    title: str
    text: str
    albums: list[Album] = field(default_factory=list)
    items: list[FileItem] = field(default_factory=list)


def suggestions(albums: list[Album], items: list[FileItem]) -> list[Suggestion]:
    out = []
    flagged = [i for i in items if i.checks.get("auth", {}).get("verdict") in ("suspect", "upsampled", "padded")
               and not i.checks.get("reviewed")]
    if flagged:
        n = len(flagged)
        first = flagged[0]
        a = first.checks["auth"]
        what = {"suspect": "probably fake lossless", "upsampled": "probably upsampled", "padded": "padded"}
        if all(i.checks["auth"]["verdict"] == "suspect" for i in flagged):
            title = f"{n} file{' is' if n == 1 else 's are'} probably fake lossless"
        else:
            title = f"{n} file{'' if n == 1 else 's'} worth a second look"
        cut = a.get("cutoff")
        detail = f"{first.path.name} stops at {cut / 1000:.1f} kHz" if cut and a["verdict"] == "suspect" \
            else f"{first.path.name} is {what.get(a['verdict'], 'flagged')}"
        out.append(Suggestion("fake", title, detail, items=flagged))
    damaged = [i for i in items if not i.checks.get("integrity", {}).get("ok", True) and not i.checks.get("reviewed")]
    if damaged:
        n = len(damaged)
        out.append(Suggestion("damaged", f"{n} file{' is' if n == 1 else 's are'} damaged",
                              "Decoding stopped with errors", items=damaged))
    unreadable = [i for i in items if i.status.startswith("Can't read")]
    if unreadable:
        n = len(unreadable)
        out.append(Suggestion("unreadable", f"{n} file{'' if n == 1 else 's'} couldn't be read",
                              unreadable[0].path.name, items=unreadable))
    audio = [a for a in albums if a.kind == "audio" and a.loaded]
    nocover = [a for a in audio if not a.has_cover]
    if nocover:
        n = len(nocover)
        out.append(Suggestion("nocover", f"{n} album{' has' if n == 1 else 's have'} no cover art",
                              "Look them up on MusicBrainz", albums=nocover))
    norg = [a for a in audio if not a.has_replaygain and any(i.taggable for i in a.items)]
    if norg:
        n = len(norg)
        out.append(Suggestion("noreplaygain", f"{n} album{'' if n == 1 else 's'} without ReplayGain",
                              "Players may jump in volume", albums=norg))
    split = [a for a in audio if a.splittable]
    if split:
        n = len(split)
        out.append(Suggestion("split", f"{n} album{' is a single file' if n == 1 else 's are single files'}",
                              "A cue sheet can split it into tracks" if n == 1 else "Cue sheets can split them",
                              albums=split))
    return out


# --------------------------------------------------------------------------- cover art

PALETTES = [
    ("#22304D", "#F2C879", "#0F1626"), ("#3B2F4F", "#E58FB0", "#251C33"), ("#1F3B36", "#9FD9C2", "#12261F"),
    ("#2E2A26", "#F08A5D", "#1B1916"), ("#34402A", "#D8E39A", "#202919"), ("#3F3A2E", "#F4EBD0", "#2A261E"),
    ("#1E2433", "#7FA7FF", "#131827"), ("#2B2F3A", "#E8B04B", "#1A1D25"), ("#1C2A2E", "#6FD0C9", "#10191C"),
    ("#2A1F33", "#C79BFF", "#1A1321"),
]


def _seed(key) -> int:
    return int(hashlib.md5(repr(key).encode()).hexdigest()[:8], 16)


def placeholder_colors(key) -> tuple[str, str, str]:
    return PALETTES[_seed(key) % len(PALETTES)]
