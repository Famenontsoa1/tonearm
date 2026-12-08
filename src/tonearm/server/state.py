"""The server's library: the files the person added, addressed by IDs, kept in step with every browser tab.

Mirrors the desktop app's FileModel without Qt. All logic about quality words, albums and problems
comes from tonearm.library, so both apps show the same thing.
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

from .. import formats
from ..library import (PALETTES, Album, ChecksCache, _seed, FileItem, Loader, expand_sacd, forget_folder_images,
                       group_albums, item_issue, kind_of, long_quality, quality_kind, sacd_tracks, short_quality,
                       suggestions, track_gain_db)
from ..scan import expand
from ..settings import Settings
from .events import EventHub

LIBRARY_DEBOUNCE = 0.3


class OutsideRoots(ValueError):
    """A path the browser asked for is outside the folders this server may show."""


def item_id(path: Path) -> str:
    return hashlib.sha1(str(path).encode("utf-8", "surrogateescape")).hexdigest()[:16]


def album_id(album: Album) -> str:
    return hashlib.sha1(repr(album.key).encode("utf-8", "surrogateescape")).hexdigest()[:16]


class Library:
    def __init__(self, hub: EventHub, roots: list[Path], *, probe_threads: int = 3, remember: bool | None = None):
        self.hub = hub
        self.roots = [Path(r).expanduser().resolve() for r in roots]
        self.cache = ChecksCache()
        self._items: dict[str, FileItem] = {}
        self._order = 0
        self._lock = threading.RLock()
        self._loader = Loader(self._loaded, self.cache, probe_threads=probe_threads)
        self._version = 0
        self._albums_version = -1
        self._albums: list[Album] = []
        self._album_ids: dict[str, Album] = {}
        self._timer: threading.Timer | None = None
        s = Settings.load()
        self.remember = s.remember_library if remember is None else remember

    # ------------------------------------------------------------------ paths

    def allowed(self, path: str | Path) -> Path:
        """The resolved path, if it is inside one of the roots; raises OutsideRoots otherwise."""
        p = Path(path).expanduser()
        if not p.is_absolute():
            raise OutsideRoots(f"Give a full path: {path}")
        p = p.resolve()
        for root in self.roots:
            if p == root or p.is_relative_to(root):
                return p
        raise OutsideRoots(f"{p} is outside the folders this server may open.")

    def browse(self, path: str | None) -> dict:
        """A folder's sub-folders and media files, for the folder picker."""
        if not path:
            return {"path": None, "parent": None,
                    "folders": [{"name": str(r), "path": str(r)} for r in self.roots if r.is_dir()], "files": []}
        p = self.allowed(path)
        if not p.is_dir():
            raise FileNotFoundError(f"{p} is not a folder.")
        folders, files = [], []
        with os.scandir(p) as it:
            entries = sorted(it, key=lambda e: e.name.lower())
        for e in entries:
            if e.name.startswith("."):
                continue
            try:
                if e.is_dir():
                    folders.append({"name": e.name, "path": e.path})
                elif e.is_file() and kind_of(Path(e.path)):
                    files.append({"name": e.name, "path": e.path, "kind": kind_of(Path(e.path)),
                                  "size": e.stat().st_size})
            except OSError:
                continue
        parent = None
        if p not in self.roots:
            parent = str(p.parent)
        return {"path": str(p), "parent": parent, "folders": folders, "files": files}

    # ------------------------------------------------------------------ adding and removing

    def add(self, paths: list[str], *, remember: bool = True) -> list[str]:
        """Scan folders/files (server-side paths inside the roots) and start loading them. Returns new IDs."""
        given = [str(self.allowed(p)) for p in paths]
        found = expand(given, cue=True, sacd=True)
        if not remember:
            excluded = set(Settings.load().library_excluded)
            found = [f for f in found if str(f) not in excluded]
        else:
            forget_folder_images({os.path.dirname(str(f)) for f in found})    # added again: look for cover.jpg again
        new: list[FileItem] = []
        with self._lock:
            for f in found:
                f = Path(f).absolute()
                k = kind_of(f)
                key = item_id(f)
                if k is None or key in self._items:
                    continue
                self._order += 1
                it = FileItem(f, k, order=self._order)
                it.extra["id"] = key
                self._items[key] = it
                new.append(it)
        if remember and self.remember:
            def change(s: Settings) -> None:
                lib = list(s.library)
                for p in given:
                    if p not in lib:
                        lib.append(p)
                s.library = lib
                gone = {str(f) for f in found}
                s.library_excluded = [x for x in s.library_excluded if x not in gone]
            _update_settings(change)
        self._loader.submit(new)
        if new or remember:
            self.changed()
        return [it.extra["id"] for it in new]

    def restore(self) -> None:
        """Add back what the person added last time (same settings file as the desktop app)."""
        if not self.remember:
            return
        roots = []
        for p in Settings.load().library:
            try:
                if Path(p).exists():
                    roots.append(str(self.allowed(p)))
            except OutsideRoots:
                continue
        if roots:
            self.add(roots, remember=False)

    def remove(self, ids: list[str]) -> int:
        ids = [i.split(":", 1)[0] for i in ids]          # an SACD track ("disc:3") stands for its disc image
        with self._lock:
            gone = [self._items.pop(i) for i in ids if i in self._items]
        if not gone:
            return 0
        if self.remember:
            removed = {str(i.path) for i in gone}

            def change(s: Settings) -> None:
                lib = set(s.library)
                s.library = [p for p in s.library if p not in removed]
                s.library_excluded = sorted(set(s.library_excluded) | {p for p in removed if p not in lib})
            _update_settings(change)
        self.changed()
        return len(gone)

    def _loaded(self, it: FileItem) -> None:
        with self._lock:
            present = self._items.get(it.extra.get("id")) is it
        if present:
            self.hub.publish("item", self.item_json(it))
            self.changed()

    def close(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._loader.shutdown()
        self.cache.save()

    # ------------------------------------------------------------------ lookups and changes

    def get(self, ident: str) -> FileItem | None:
        """The item with this ID; "<disc id>:<n>" is track n of an SACD disc image."""
        disc, _, n = ident.partition(":")
        with self._lock:
            it = self._items.get(disc)
        if it is None or not n:
            return it
        if not n.isdigit() or not it.extra.get("sacd"):
            return None
        return next((t for t in sacd_tracks(it) if t.extra.get("sacd_track") == int(n)), None)

    def items(self) -> list[FileItem]:
        with self._lock:
            return list(self._items.values())

    def album(self, ident: str) -> Album | None:
        self.albums()
        return self._album_ids.get(ident)

    def set_status(self, it: FileItem, status: str, level: str, detail: str = "") -> None:
        it.status, it.level, it.detail = status, level, detail
        self.hub.publish("item", self.item_json(it))

    def set_checks(self, it: FileItem, **checks) -> None:
        for k, v in checks.items():
            if v is None:
                it.checks.pop(k, None)
            else:
                it.checks[k] = v
        self.cache.put(it)
        self.changed()

    def changed(self) -> None:
        """Something about the library changed: tell the tabs once things settle."""
        with self._lock:
            self._version += 1
            if self._timer is None:
                self._timer = threading.Timer(LIBRARY_DEBOUNCE, self._announce)
                self._timer.daemon = True
                self._timer.start()

    def _announce(self) -> None:
        with self._lock:
            self._timer = None
            version = self._version
            n = len(self._items)
            loaded = sum(1 for i in self._items.values() if i.loaded)
        self.hub.publish("library", {"version": version, "files": n, "loaded": loaded})

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def albums(self) -> list[Album]:
        with self._lock:
            if self._albums_version != self._version:
                self._albums = group_albums(list(self._items.values()))
                self._album_ids = {album_id(a): a for a in self._albums}
                self._albums_version = self._version
            return list(self._albums)

    # ------------------------------------------------------------------ JSON

    def item_json(self, it: FileItem) -> dict:
        t = it.tags
        return {
            "id": it.extra.get("id"), "path": str(it.path), "name": it.name, "kind": it.kind,
            "loaded": it.loaded, "order": it.order,
            "title": it.title, "artist": it.artist, "album": it.tag("album"), "albumartist": it.tag("albumartist"),
            "track": t.track_int() if t else None, "disc": t.disc_int() if t else None,
            "date": it.tag("date"), "genre": it.tag("genre"),
            "format": it.format, "quality": it.quality, "quality_short": short_quality(it),
            "quality_long": long_quality(it), "quality_kind": quality_kind(it),
            "lossless": it.lossless, "duration": it.duration, "length": formats.format_duration(it.duration)
            if it.duration else "", "size": it.size, "taggable": it.taggable, "has_video": it.has_video,
            "tracks": it.tracks, "track_gain": track_gain_db(it),
            "status": it.status, "level": it.level, "detail": it.detail,
            "checks": it.checks, "issue": item_issue(it), "play": play_info(it),
            "part_of": it.extra["sacd_disc"].extra.get("id") if "sacd_disc" in it.extra else None,
        }

    def album_json(self, a: Album) -> dict:
        chk = a.checks_summary()
        aid = album_id(a)
        cover = cover_version(a)
        rt = release_type(a)
        seed = _seed(a.key)
        return {
            "id": aid, "title": a.title, "artist": a.artist, "kind": a.kind, "year": a.year,
            "folder": str(a.folder) if a.folder else None, "loaded": a.loaded, "order": a.order,
            "quality": a.quality, "badge": a.badge(), "quality_text": a.quality_text(), "formats": a.formats(),
            "summary": a.summary(), "duration": a.duration, "size": a.size,
            "has_cover": a.has_cover, "cover": f"/api/albums/{aid}/cover?v={cover}" if cover else None,
            "release_type": rt, "release_kind": release_kind(a, rt),
            "art": {"seed": seed, "colors": list(PALETTES[seed % len(PALETTES)])}, "has_replaygain": a.has_replaygain, "album_gain": a.album_gain(),
            "splittable": a.splittable, "checks": {"text": chk[0], "level": chk[1]} if chk else None,
            "items": [i.extra.get("id") for i in expand_sacd(a.items)], "cues": [i.extra.get("id") for i in a.cues],
        }

    def snapshot(self) -> dict:
        with self._lock:
            version = self._version
            items = list(self._items.values())
        albums = self.albums()
        return {
            "version": version,
            "loaded": all(i.loaded for i in items),
            # An SACD disc image is listed with its tracks ("part_of" it), which the albums list instead of it.
            "items": [self.item_json(i) for i in items]
            + [self.item_json(t) for i in items if i.extra.get("sacd") for t in sacd_tracks(i)],
            "albums": [self.album_json(a) for a in albums],
            "suggestions": [{"key": s.key, "title": s.title, "text": s.text,
                             "albums": [album_id(a) for a in s.albums],
                             "items": [i.extra.get("id") for i in s.items]}
                            for s in suggestions(albums, items)],
        }


# What browsers may play as it is, by extension and codec (the browser itself has the last word: canPlayType).
_MIME = {".flac": "audio/flac", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".aif": "audio/aiff",
         ".aiff": "audio/aiff", ".oga": "audio/ogg", ".ogg": "audio/ogg", ".opus": "audio/ogg; codecs=\"opus\"",
         ".m4a": "audio/mp4", ".m4b": "audio/mp4", ".mp4": "audio/mp4", ".aac": "audio/aac"}
_CODEC_MIME = {("audio/ogg", "vorbis"): 'audio/ogg; codecs="vorbis"', ("audio/ogg", "opus"): 'audio/ogg; codecs="opus"',
               ("audio/ogg", "flac"): 'audio/ogg; codecs="flac"', ("audio/mp4", "aac"): 'audio/mp4; codecs="mp4a.40.2"',
               ("audio/mp4", "alac"): 'audio/mp4; codecs="alac"'}


def play_info(it: FileItem) -> dict:
    """How the browser can play this file: as it is (`mime`, for canPlayType), or as FLAC made on the fly
    (`stream` says what that does to the sound); or why it can't be played yet."""
    from ..playback import item_unplayable
    why = item_unplayable(it) if it.loaded or it.kind == "cue" else None
    mime = None
    codec = (it.qi.codec if it.qi else "") or ""
    if codec == "dsd" or formats.is_dsd(codec):
        return {"mime": None, "unplayable": why[0] if why else None, "why": why[1] if why else None,
                "stream": "Browsers can't play DSD, so Tonearm converts it to PCM (24-bit / 176.4 kHz) and sends "
                          "that as FLAC, made as it plays"}
    if it.kind == "audio":
        mime = _MIME.get(it.path.suffix.lower())
        mime = _CODEC_MIME.get((mime, codec), mime)
        if mime == "audio/mp4" and codec not in ("aac", "alac"):
            mime = None
    # What FFmpeg's FLAC (16 or 24 bits) keeps: everything from lossless sources up to 24 bits.
    if it.qi is not None and it.qi.lossless and (it.qi.bits or 0) > 24:
        stream = (f"Tonearm sends it as 24-bit FLAC, made as it plays. FLAC can't hold {it.qi.bits} bits, "
                  "so the lowest bits are dropped on the way")
    elif it.qi is not None and it.qi.lossless:
        stream = "Tonearm sends it as FLAC, made as it plays. FLAC is lossless: the sound doesn't change"
    else:
        stream = "Tonearm decodes it and sends the sound as 24-bit FLAC, made as it plays"
    return {"mime": mime, "unplayable": why[0] if why else None, "why": why[1] if why else None,
            "stream": stream}


def release_type(a: Album) -> str:
    """The MusicBrainz release type tag as words: 'album live', 'ep', ''."""
    return " ".join(a.items[0].tag("releasetype").lower().split("; ")) if a.items else ""


def release_kind(a: Album, rt: str) -> str:
    """The album page's kicker word, as in the desktop app: 'Live album', 'EP', 'Video'..."""
    if a.kind == "video":
        return "Video"
    return ("Live album" if "live" in rt else "Compilation" if "compilation" in rt else
            "EP" if " ep" in f" {rt}" else "Single" if "single" in rt else "Album")


def album_cover(a: Album) -> tuple[bytes, str] | None:
    """(image bytes, MIME type): the embedded front cover, else a cover image in the album's folder."""
    pic = a.front_cover()
    if pic is not None:
        return pic.data, pic.mime
    img = a.folder_image()
    if img is not None:
        try:
            data = img.read_bytes()
        except OSError:
            return None
        return data, "image/png" if img.suffix.lower() == ".png" else "image/jpeg"
    return None


def cover_version(a: Album) -> str | None:
    """Changes when the cover does, so browsers can cache cover URLs for good."""
    if "cover_version" not in a.memo:
        pic = a.front_cover()
        if pic is not None:
            key = getattr(pic, "key", None)       # library pictures: path, file stamp and position, no bytes
            v = hashlib.sha1(key.encode()).hexdigest()[:10] if key else pic.sha1[:10]
        else:
            img = a.folder_image()
            try:
                v = hashlib.sha1(f"{img}:{img.stat().st_mtime_ns}".encode()).hexdigest()[:10] if img else None
            except OSError:
                v = None
        a.memo["cover_version"] = v
    return a.memo["cover_version"]


_settings_lock = threading.Lock()


def _update_settings(change) -> None:
    """Read, change and save the shared settings file, so fields the desktop app wrote are kept."""
    with _settings_lock:
        s = Settings.load()
        change(s)
        s.save()
