"""One tag model for every format.

Mutagen does the reading and writing; this module maps each container's native
fields (ID3 frames, Vorbis comments, iTunes atoms, APEv2 items, WMA attributes)
to a single set of lower-case keys such as ``title`` or ``musicbrainz_albumid``.

Writes are *synchronising*: only fields whose value actually changed are touched,
so frames Tonearm doesn't model (private frames, chapters, gapless info, ...)
survive edits untouched. Tag writes never touch the audio data.
"""

from __future__ import annotations

import base64
import hashlib
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import mutagen
from mutagen import id3 as _id3
from mutagen.flac import Picture as FlacPicture

from . import formats

# --------------------------------------------------------------------------- field catalogue

FIELD_LABELS: dict[str, str] = {
    "title": "Title", "artist": "Artist", "album": "Album", "albumartist": "Album artist",
    "tracknumber": "Track", "tracktotal": "Total tracks", "discnumber": "Disc", "disctotal": "Total discs",
    "date": "Date", "originaldate": "Original date", "genre": "Genre", "composer": "Composer",
    "lyricist": "Lyricist", "conductor": "Conductor", "comment": "Comment", "lyrics": "Lyrics",
    "isrc": "ISRC", "label": "Label", "catalognumber": "Catalog number", "barcode": "Barcode",
    "bpm": "BPM", "compilation": "Compilation", "grouping": "Grouping", "copyright": "Copyright",
    "encodedby": "Encoded by", "media": "Media", "releasetype": "Release type",
    "releasestatus": "Release status", "releasecountry": "Release country", "script": "Script",
    "language": "Language", "asin": "ASIN", "artistsort": "Artist sort", "albumartistsort": "Album artist sort",
    "titlesort": "Title sort", "albumsort": "Album sort", "composersort": "Composer sort",
    "discsubtitle": "Disc subtitle", "mood": "Mood", "key": "Key",
    "musicbrainz_recordingid": "MusicBrainz recording ID", "musicbrainz_trackid": "MusicBrainz track ID",
    "musicbrainz_albumid": "MusicBrainz release ID", "musicbrainz_artistid": "MusicBrainz artist ID",
    "musicbrainz_albumartistid": "MusicBrainz album artist ID",
    "musicbrainz_releasegroupid": "MusicBrainz release group ID", "musicbrainz_workid": "MusicBrainz work ID",
    "acoustid_id": "AcoustID",
    "replaygain_track_gain": "ReplayGain track gain", "replaygain_track_peak": "ReplayGain track peak",
    "replaygain_album_gain": "ReplayGain album gain", "replaygain_album_peak": "ReplayGain album peak",
    "r128_track_gain": "R128 track gain (Opus)", "r128_album_gain": "R128 album gain (Opus)",
}
KNOWN_KEYS = set(FIELD_LABELS)
EDITABLE_FIELDS = ["title", "artist", "album", "albumartist", "tracknumber", "tracktotal",
                   "discnumber", "disctotal", "date", "genre", "composer", "comment"]
REPLAYGAIN_KEYS = ["replaygain_track_gain", "replaygain_track_peak", "replaygain_album_gain",
                   "replaygain_album_peak", "r128_track_gain", "r128_album_gain"]
MUSICBRAINZ_KEYS = [k for k in FIELD_LABELS if k.startswith("musicbrainz_")] + ["acoustid_id"]

PICTURE_TYPES = {0: "Other", 1: "File icon", 2: "Other icon", 3: "Front cover", 4: "Back cover",
                 5: "Leaflet", 6: "Media", 7: "Lead artist", 8: "Artist", 9: "Conductor", 10: "Band",
                 11: "Composer", 12: "Lyricist", 13: "Recording location", 14: "During recording",
                 15: "During performance", 16: "Screen capture", 18: "Illustration", 19: "Band logo",
                 20: "Publisher logo"}


class TagWriteUnsupported(RuntimeError):
    pass


# --------------------------------------------------------------------------- pictures


def sniff_mime(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    return "image/jpeg"


def image_size(data: bytes) -> tuple[int, int]:
    """Width/height from a PNG/JPEG/GIF header without decoding the image."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
            return w, h
        if data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
            return w, h
        if data[:3] == b"\xff\xd8\xff":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                i += 2 + seg_len
    except struct.error:
        pass
    return 0, 0


@dataclass
class Picture:
    data: bytes
    mime: str = ""
    type: int = 3
    description: str = ""

    def __post_init__(self) -> None:
        if not self.mime or self.mime == "image/jpg":
            self.mime = sniff_mime(self.data)

    @property
    def ext(self) -> str:
        return {"image/png": ".png", "image/gif": ".gif", "image/webp": ".webp", "image/bmp": ".bmp"}.get(
            self.mime, ".jpg")

    @property
    def sha1(self) -> str:
        return hashlib.sha1(self.data).hexdigest()

    @property
    def size(self) -> tuple[int, int]:
        return image_size(self.data)

    @property
    def type_name(self) -> str:
        return PICTURE_TYPES.get(self.type, "Other")

    @classmethod
    def from_file(cls, path: str | Path, type: int = 3) -> "Picture":
        data = Path(path).read_bytes()
        return cls(data=data, mime=sniff_mime(data), type=type)


class PictureRef:
    """An embedded picture that stays in its file.

    The library keeps these instead of the image bytes: with a cover in every track, thousands of copies would
    otherwise sit in memory. Everything but `data` is known up front; `data` (and `sha1`, which needs it) reads
    the picture from the file again each time it's asked for."""

    __slots__ = ("path", "index", "mime", "type", "description", "size", "length", "key", "_sha1")

    def __init__(self, pic: Picture, path: str | Path, index: int, stamp: str = ""):
        self.path, self.index = Path(path), index
        self.mime, self.type, self.description = pic.mime, pic.type, pic.description
        self.size = pic.size
        self.length = len(pic.data)
        self.key = f"{self.path}|{stamp}|{index}|{self.length}"    # changes whenever the file does
        self._sha1: str | None = None

    @property
    def data(self) -> bytes:
        try:
            pics = read_tags(self.path).pictures
        except Exception:
            return b""
        if self.index < len(pics) and len(pics[self.index].data) == self.length:
            return pics[self.index].data
        same = [q for q in pics if q.type == self.type and len(q.data) == self.length]
        return same[0].data if same else b""

    @property
    def sha1(self) -> str:
        if self._sha1 is None:
            self._sha1 = hashlib.sha1(self.data).hexdigest()
        return self._sha1

    ext = Picture.ext
    type_name = Picture.type_name

    def load(self) -> Picture:
        return Picture(self.data, self.mime, self.type, self.description)


# --------------------------------------------------------------------------- tag set


def _clean(values: Iterable) -> list[str]:
    out = []
    for v in values:
        if v is None:
            continue
        s = str(v).strip()
        if s:
            out.append(s)
    return out


@dataclass
class TagSet:
    values: dict[str, list[str]] = field(default_factory=dict)
    extra: dict[str, list[str]] = field(default_factory=dict)   # unmodelled fields, UPPERCASE names
    pictures: list[Picture] = field(default_factory=list)

    def get(self, key: str, default: str = "") -> str:
        vals = self.values.get(key) or (self.extra.get(key.upper()) if key not in KNOWN_KEYS else None)
        return "; ".join(vals) if vals else default

    def first(self, key: str, default: str = "") -> str:
        vals = self.values.get(key)
        return vals[0] if vals else default

    def getlist(self, key: str) -> list[str]:
        return list(self.values.get(key, []))

    def set(self, key: str, value) -> None:
        """Set a field from a string ('; ' separates multiple values), list, int or None (= delete)."""
        if value is None:
            vals: list[str] = []
        elif isinstance(value, (list, tuple)):
            vals = _clean(value)
        elif isinstance(value, str) and key in KNOWN_KEYS and "; " in value:
            vals = _clean(value.split("; "))
        else:
            vals = _clean([value])
        if key in KNOWN_KEYS:
            if vals:
                self.values[key] = vals
            else:
                self.values.pop(key, None)
        else:
            name = key.upper()
            if vals:
                self.extra[name] = vals
            else:
                self.extra.pop(name, None)

    def update(self, other: "TagSet", keys: Iterable[str] | None = None) -> None:
        for k in (keys if keys is not None else other.values.keys()):
            if k in other.values:
                self.values[k] = list(other.values[k])

    def copy(self) -> "TagSet":
        return TagSet({k: list(v) for k, v in self.values.items()},
                      {k: list(v) for k, v in self.extra.items()},
                      [Picture(p.data, p.mime, p.type, p.description) for p in self.pictures])

    def front_cover(self) -> Picture | None:
        for p in self.pictures:
            if p.type == 3:
                return p
        return self.pictures[0] if self.pictures else None

    def track_int(self) -> int | None:
        return _to_int(self.first("tracknumber"))

    def disc_int(self) -> int | None:
        return _to_int(self.first("discnumber"))

    def as_flat_dict(self) -> dict[str, str]:
        d = {k: "; ".join(v) for k, v in self.values.items()}
        d.update({k: "; ".join(v) for k, v in self.extra.items()})
        return d


def _to_int(s: str | None) -> int | None:
    if not s:
        return None
    digits = ""
    for ch in str(s).strip():
        if ch.isdigit():
            digits += ch
        else:
            break
    return int(digits) if digits else None


def split_pair(value: str) -> tuple[str | None, str | None]:
    """'3/12' -> ('3', '12'); '3' -> ('3', None)."""
    if value is None:
        return None, None
    value = str(value).strip()
    if "/" in value:
        a, b = value.split("/", 1)
        return (a.strip() or None), (b.strip() or None)
    return (value or None), None


def _norm_num(v: str | None) -> str | None:
    """Drop leading zeros for numbers ('03' -> '3') but keep non-numeric text."""
    if v is None:
        return None
    s = str(v).strip()
    if s.isdigit():
        return str(int(s))
    return s or None


# --------------------------------------------------------------------------- base handler


class _Handler:
    kind = "base"

    def ensure_tags(self, f) -> None:
        if getattr(f, "tags", None) is None:
            f.add_tags()

    def read(self, f) -> TagSet:
        raise NotImplementedError

    def set_field(self, f, key: str, values: list[str]) -> None:
        raise NotImplementedError

    def set_pair(self, f, which: str, number: str | None, total: str | None) -> None:
        raise NotImplementedError

    def set_extra(self, f, name: str, values: list[str]) -> None:
        raise NotImplementedError

    def set_pictures(self, f, pictures: list[Picture]) -> None:
        raise NotImplementedError

    def save(self, f, id3_version: int = 3) -> None:
        f.save()


# --------------------------------------------------------------------------- ID3 (MP3, WAV, AIFF, DSF, TTA)

_ID3_TEXT = {
    "TIT2": "title", "TPE1": "artist", "TALB": "album", "TPE2": "albumartist", "TCOM": "composer",
    "TCON": "genre", "TDRC": "date", "TDOR": "originaldate", "TBPM": "bpm", "TSRC": "isrc",
    "TPUB": "label", "TCOP": "copyright", "TENC": "encodedby", "TIT1": "grouping", "TEXT": "lyricist",
    "TPE3": "conductor", "TSST": "discsubtitle", "TMED": "media", "TSOT": "titlesort",
    "TSOP": "artistsort", "TSOA": "albumsort", "TSO2": "albumartistsort", "TSOC": "composersort",
    "TMOO": "mood", "TKEY": "key", "TLAN": "language", "TCMP": "compilation",
}
_ID3_TEXT_REV = {v: k for k, v in _ID3_TEXT.items()}
_ID3_TXXX = {
    "musicbrainz_trackid": "MusicBrainz Release Track Id",
    "musicbrainz_albumid": "MusicBrainz Album Id",
    "musicbrainz_artistid": "MusicBrainz Artist Id",
    "musicbrainz_albumartistid": "MusicBrainz Album Artist Id",
    "musicbrainz_releasegroupid": "MusicBrainz Release Group Id",
    "musicbrainz_workid": "MusicBrainz Work Id",
    "releasetype": "MusicBrainz Album Type",
    "releasestatus": "MusicBrainz Album Status",
    "releasecountry": "MusicBrainz Album Release Country",
    "acoustid_id": "Acoustid Id",
    "catalognumber": "CATALOGNUMBER", "barcode": "BARCODE", "asin": "ASIN", "script": "SCRIPT",
    "replaygain_track_gain": "REPLAYGAIN_TRACK_GAIN", "replaygain_track_peak": "REPLAYGAIN_TRACK_PEAK",
    "replaygain_album_gain": "REPLAYGAIN_ALBUM_GAIN", "replaygain_album_peak": "REPLAYGAIN_ALBUM_PEAK",
}
_ID3_TXXX_REV = {v.lower(): k for k, v in _ID3_TXXX.items()}
_MB_UFID_OWNER = "http://musicbrainz.org"
_ID3_SKIP_TXXX = {"itunnorm", "itunsmpb", "itunpgap", "encoder", "encoding params"}


class _ID3Handler(_Handler):
    kind = "id3"

    def read(self, f) -> TagSet:
        ts = TagSet()
        tags = f.tags
        if tags is None:
            return ts
        for frame in tags.values():
            fid = frame.FrameID
            if fid in _ID3_TEXT:
                key = _ID3_TEXT[fid]
                if fid == "TCON":
                    vals = list(frame.genres)
                elif fid == "TCMP":
                    vals = ["1"] if str(frame.text[0]).strip() in ("1", "true", "True") else []
                else:
                    vals = [str(t) for t in frame.text]
                ts.values[key] = _clean(vals)
            elif fid in ("TRCK", "TPOS"):
                n, t = split_pair(str(frame.text[0]) if frame.text else "")
                base = "track" if fid == "TRCK" else "disc"
                if _norm_num(n):
                    ts.values[f"{base}number"] = [_norm_num(n)]
                if _norm_num(t):
                    ts.values[f"{base}total"] = [_norm_num(t)]
            elif fid == "COMM":
                if frame.desc == "" and "comment" not in ts.values:
                    ts.values["comment"] = _clean(frame.text)
            elif fid == "USLT":
                if "lyrics" not in ts.values:
                    ts.values["lyrics"] = _clean([frame.text])
            elif fid == "TXXX":
                desc = frame.desc
                key = _ID3_TXXX_REV.get(desc.lower())
                if key:
                    ts.values[key] = _clean(frame.text)
                elif desc.lower() in ("totaltracks", "tracktotal"):
                    ts.values.setdefault("tracktotal", _clean(frame.text))
                elif desc.lower() in ("totaldiscs", "disctotal"):
                    ts.values.setdefault("disctotal", _clean(frame.text))
                elif desc.lower() not in _ID3_SKIP_TXXX:
                    ts.extra[desc.upper()] = _clean(frame.text)
            elif fid == "UFID" and frame.owner == _MB_UFID_OWNER:
                ts.values["musicbrainz_recordingid"] = [frame.data.decode("ascii", "replace")]
            elif fid == "APIC":
                ts.pictures.append(Picture(frame.data, frame.mime, int(frame.type), frame.desc))
        ts.values = {k: v for k, v in ts.values.items() if v}
        return ts

    def set_field(self, f, key, values):
        tags = f.tags
        if key in _ID3_TEXT_REV:
            fid = _ID3_TEXT_REV[key]
            tags.delall(fid)
            if values:
                if fid == "TCMP":
                    values = ["1"]
                tags.add(getattr(_id3, fid)(encoding=3, text=values))
        elif key == "comment":
            for k in [k for k, fr in tags.items() if fr.FrameID == "COMM" and fr.desc == ""]:
                del tags[k]
            if values:
                tags.add(_id3.COMM(encoding=3, lang="eng", desc="", text=values))
        elif key == "lyrics":
            for k in [k for k, fr in tags.items() if fr.FrameID == "USLT" and fr.desc == ""]:
                del tags[k]
            if values:
                tags.add(_id3.USLT(encoding=3, lang="eng", desc="", text="\n".join(values)))
        elif key == "musicbrainz_recordingid":
            for k in [k for k, fr in tags.items() if fr.FrameID == "UFID" and fr.owner == _MB_UFID_OWNER]:
                del tags[k]
            if values:
                tags.add(_id3.UFID(owner=_MB_UFID_OWNER, data=values[0].encode("ascii", "replace")))
        elif key in _ID3_TXXX:
            self._set_txxx(tags, _ID3_TXXX[key], values)
        else:
            self._set_txxx(tags, key.upper(), values)

    @staticmethod
    def _set_txxx(tags, desc: str, values: list[str]) -> None:
        for k in [k for k, fr in tags.items() if fr.FrameID == "TXXX" and fr.desc.lower() == desc.lower()]:
            del tags[k]
        if values:
            tags.add(_id3.TXXX(encoding=3, desc=desc, text=values))

    def set_pair(self, f, which, number, total):
        fid = "TRCK" if which == "track" else "TPOS"
        f.tags.delall(fid)
        # Totals stored in TXXX by other taggers would contradict the new value.
        for k in [k for k, fr in f.tags.items() if fr.FrameID == "TXXX" and fr.desc.lower() in (
                f"total{which}s", f"{which}total")]:
            del f.tags[k]
        if number or total:
            text = f"{number or 0}/{total}" if total else f"{number}"
            f.tags.add(getattr(_id3, fid)(encoding=3, text=[text]))

    def set_extra(self, f, name, values):
        self._set_txxx(f.tags, name, values)

    def set_pictures(self, f, pictures):
        f.tags.delall("APIC")
        seen: set[str] = set()
        for i, p in enumerate(pictures):
            desc = p.description or ""
            while desc in seen:
                desc = f"{p.description or 'cover'} ({i + 1})"
                i += 1
            seen.add(desc)
            f.tags.add(_id3.APIC(encoding=3, mime=p.mime, type=p.type, desc=desc, data=p.data))

    def save(self, f, id3_version=3):
        try:
            f.save(v2_version=4 if id3_version == 4 else 3, v23_sep="/")
        except TypeError:
            f.save()


# --------------------------------------------------------------------------- Vorbis comments (FLAC, Ogg)

_VC = {
    "title": ["TITLE"], "artist": ["ARTIST"], "album": ["ALBUM"],
    "albumartist": ["ALBUMARTIST", "ALBUM ARTIST", "ALBUM_ARTIST"],
    "tracknumber": ["TRACKNUMBER"], "tracktotal": ["TRACKTOTAL", "TOTALTRACKS"],
    "discnumber": ["DISCNUMBER"], "disctotal": ["DISCTOTAL", "TOTALDISCS"],
    "date": ["DATE", "YEAR"], "originaldate": ["ORIGINALDATE"], "genre": ["GENRE"],
    "composer": ["COMPOSER"], "lyricist": ["LYRICIST"], "conductor": ["CONDUCTOR"],
    "comment": ["COMMENT", "DESCRIPTION"], "lyrics": ["LYRICS", "UNSYNCEDLYRICS"], "isrc": ["ISRC"],
    "label": ["LABEL", "ORGANIZATION"], "catalognumber": ["CATALOGNUMBER"], "barcode": ["BARCODE"],
    "bpm": ["BPM"], "compilation": ["COMPILATION"], "grouping": ["GROUPING"], "copyright": ["COPYRIGHT"],
    "encodedby": ["ENCODEDBY"], "media": ["MEDIA"], "releasetype": ["RELEASETYPE"],
    "releasestatus": ["RELEASESTATUS"], "releasecountry": ["RELEASECOUNTRY"], "script": ["SCRIPT"],
    "language": ["LANGUAGE"], "asin": ["ASIN"], "artistsort": ["ARTISTSORT"],
    "albumartistsort": ["ALBUMARTISTSORT"], "titlesort": ["TITLESORT"], "albumsort": ["ALBUMSORT"],
    "composersort": ["COMPOSERSORT"], "discsubtitle": ["DISCSUBTITLE"], "mood": ["MOOD"], "key": ["KEY"],
    "musicbrainz_recordingid": ["MUSICBRAINZ_TRACKID"], "musicbrainz_trackid": ["MUSICBRAINZ_RELEASETRACKID"],
    "musicbrainz_albumid": ["MUSICBRAINZ_ALBUMID"], "musicbrainz_artistid": ["MUSICBRAINZ_ARTISTID"],
    "musicbrainz_albumartistid": ["MUSICBRAINZ_ALBUMARTISTID"],
    "musicbrainz_releasegroupid": ["MUSICBRAINZ_RELEASEGROUPID"], "musicbrainz_workid": ["MUSICBRAINZ_WORKID"],
    "acoustid_id": ["ACOUSTID_ID"],
    "replaygain_track_gain": ["REPLAYGAIN_TRACK_GAIN"], "replaygain_track_peak": ["REPLAYGAIN_TRACK_PEAK"],
    "replaygain_album_gain": ["REPLAYGAIN_ALBUM_GAIN"], "replaygain_album_peak": ["REPLAYGAIN_ALBUM_PEAK"],
    "r128_track_gain": ["R128_TRACK_GAIN"], "r128_album_gain": ["R128_ALBUM_GAIN"],
}
_VC_REV = {name: key for key, names in _VC.items() for name in names}
_VC_SKIP = {"METADATA_BLOCK_PICTURE", "COVERART", "COVERARTMIME", "ENCODER", "VENDOR"}


class _VorbisHandler(_Handler):
    kind = "vorbis"

    def read(self, f) -> TagSet:
        ts = TagSet()
        tags = f.tags
        if tags is None:
            tags = {}
        found: dict[str, tuple[int, list[str]]] = {}
        for raw_key in list(tags.keys()):
            name = raw_key.upper()
            vals = _clean(tags[raw_key])
            if name in _VC_REV:
                key = _VC_REV[name]
                rank = _VC[key].index(name)
                if key not in found or rank < found[key][0]:
                    found[key] = (rank, vals)
            elif name not in _VC_SKIP:
                ts.extra[name] = vals
        for key, (_, vals) in found.items():
            ts.values[key] = vals
        for k in ("track", "disc"):
            num = ts.values.get(f"{k}number")
            if num and "/" in num[0]:
                n, t = split_pair(num[0])
                ts.values[f"{k}number"] = [_norm_num(n)] if _norm_num(n) else []
                if t and f"{k}total" not in ts.values:
                    ts.values[f"{k}total"] = [_norm_num(t)]
        ts.values = {k: v for k, v in ts.values.items() if v}
        # pictures
        if hasattr(f, "pictures"):          # FLAC picture blocks
            for p in f.pictures:
                ts.pictures.append(Picture(p.data, p.mime, int(p.type), p.desc))
        for b64 in (tags.get("METADATA_BLOCK_PICTURE", []) if hasattr(tags, "get") else []):
            try:
                p = FlacPicture(base64.b64decode(b64))
                ts.pictures.append(Picture(p.data, p.mime, int(p.type), p.desc))
            except Exception:
                continue
        if not ts.pictures and hasattr(tags, "get") and tags.get("COVERART"):
            try:
                data = base64.b64decode(tags.get("COVERART")[0])
                ts.pictures.append(Picture(data, (tags.get("COVERARTMIME") or [""])[0], 3))
            except Exception:
                pass
        return ts

    def set_field(self, f, key, values):
        names = _VC.get(key, [key.upper()])
        for n in names:
            if n in f.tags:
                del f.tags[n]
        if values:
            f.tags[names[0]] = values

    def set_pair(self, f, which, number, total):
        self.set_field(f, f"{which}number", [number] if number else [])
        self.set_field(f, f"{which}total", [total] if total else [])

    def set_extra(self, f, name, values):
        if name in f.tags:
            del f.tags[name]
        if values:
            f.tags[name] = values

    def set_pictures(self, f, pictures):
        if hasattr(f, "clear_pictures"):    # FLAC: real picture metadata blocks
            f.clear_pictures()
            for p in pictures:
                f.add_picture(_flac_picture(p))
            return
        for n in ("METADATA_BLOCK_PICTURE", "COVERART", "COVERARTMIME"):
            if n in f.tags:
                del f.tags[n]
        if pictures:
            f.tags["METADATA_BLOCK_PICTURE"] = [
                base64.b64encode(_flac_picture(p).write()).decode("ascii") for p in pictures]


def _flac_picture(p: Picture) -> FlacPicture:
    fp = FlacPicture()
    fp.type = p.type
    fp.mime = p.mime
    fp.desc = p.description or ""
    fp.data = p.data
    w, h = p.size
    fp.width, fp.height = w, h
    fp.depth = 24 if p.mime == "image/jpeg" else 32
    return fp


# --------------------------------------------------------------------------- MP4 / M4A

_MP4_TEXT = {
    "©nam": "title", "©ART": "artist", "©alb": "album", "aART": "albumartist", "©wrt": "composer",
    "©gen": "genre", "©day": "date", "©cmt": "comment", "©lyr": "lyrics", "©grp": "grouping",
    "cprt": "copyright", "©too": "encodedby", "soar": "artistsort", "soaa": "albumartistsort",
    "sonm": "titlesort", "soal": "albumsort", "soco": "composersort",
}
_MP4_TEXT_REV = {v: k for k, v in _MP4_TEXT.items()}
_FF = "----:com.apple.iTunes:"
_MP4_FREE = {
    "musicbrainz_recordingid": "MusicBrainz Track Id", "musicbrainz_trackid": "MusicBrainz Release Track Id",
    "musicbrainz_albumid": "MusicBrainz Album Id", "musicbrainz_artistid": "MusicBrainz Artist Id",
    "musicbrainz_albumartistid": "MusicBrainz Album Artist Id",
    "musicbrainz_releasegroupid": "MusicBrainz Release Group Id", "musicbrainz_workid": "MusicBrainz Work Id",
    "releasetype": "MusicBrainz Album Type", "releasestatus": "MusicBrainz Album Status",
    "releasecountry": "MusicBrainz Album Release Country", "acoustid_id": "Acoustid Id",
    "isrc": "ISRC", "label": "LABEL", "catalognumber": "CATALOGNUMBER", "barcode": "BARCODE",
    "asin": "ASIN", "media": "MEDIA", "script": "SCRIPT", "language": "LANGUAGE", "lyricist": "LYRICIST",
    "conductor": "CONDUCTOR", "mood": "MOOD", "key": "initialkey", "originaldate": "ORIGINALDATE",
    "discsubtitle": "DISCSUBTITLE",
    "replaygain_track_gain": "replaygain_track_gain", "replaygain_track_peak": "replaygain_track_peak",
    "replaygain_album_gain": "replaygain_album_gain", "replaygain_album_peak": "replaygain_album_peak",
}
_MP4_FREE_REV = {v.lower(): k for k, v in _MP4_FREE.items()}


class _MP4Handler(_Handler):
    kind = "mp4"

    def read(self, f) -> TagSet:
        ts = TagSet()
        tags = f.tags
        if tags is None:
            return ts
        for atom, vals in tags.items():
            if atom in _MP4_TEXT:
                ts.values[_MP4_TEXT[atom]] = _clean(vals)
            elif atom == "gnre" and "genre" not in ts.values:
                try:
                    ts.values["genre"] = [_id3.TCON.GENRES[int(vals[0]) - 1]]
                except (IndexError, ValueError, TypeError):
                    pass
            elif atom in ("trkn", "disk"):
                base = "track" if atom == "trkn" else "disc"
                try:
                    n, t = vals[0]
                except (TypeError, ValueError, IndexError):
                    continue
                if n:
                    ts.values[f"{base}number"] = [str(n)]
                if t:
                    ts.values[f"{base}total"] = [str(t)]
            elif atom == "tmpo":
                ts.values["bpm"] = _clean(vals)
            elif atom == "cpil":
                if vals:
                    ts.values["compilation"] = ["1"]
            elif atom == "covr":
                for c in vals:
                    mime = "image/png" if getattr(c, "imageformat", 13) == 14 else "image/jpeg"
                    ts.pictures.append(Picture(bytes(c), mime, 3))
            elif atom.startswith(_FF):
                name = atom[len(_FF):]
                texts = _clean(bytes(v).decode("utf-8", "replace") for v in vals)
                key = _MP4_FREE_REV.get(name.lower())
                if key:
                    ts.values[key] = texts
                elif not name.lower().startswith("itun") and name.lower() not in ("encoding params",):
                    ts.extra[name.upper()] = texts
        ts.values = {k: v for k, v in ts.values.items() if v}
        return ts

    def set_field(self, f, key, values):
        tags = f.tags
        if key in _MP4_TEXT_REV:
            atom = _MP4_TEXT_REV[key]
            tags.pop(atom, None)
            if key == "genre":
                tags.pop("gnre", None)
            if values:
                tags[atom] = values
        elif key == "bpm":
            tags.pop("tmpo", None)
            nums = [int(float(v)) for v in values if _is_number(v)]
            if nums:
                tags["tmpo"] = nums
        elif key == "compilation":
            tags.pop("cpil", None)
            if values and values[0] not in ("0", "false", "False"):
                tags["cpil"] = True
        else:
            name = _MP4_FREE.get(key, key.upper())
            self.set_extra(f, name, values)

    def set_pair(self, f, which, number, total):
        atom = "trkn" if which == "track" else "disk"
        f.tags.pop(atom, None)
        n, t = _to_int(number) or 0, _to_int(total) or 0
        if n or t:
            f.tags[atom] = [(n, t)]

    def set_extra(self, f, name, values):
        from mutagen.mp4 import MP4FreeForm
        for k in [k for k in f.tags.keys() if k.startswith(_FF) and k[len(_FF):].lower() == name.lower()]:
            del f.tags[k]
        if values:
            f.tags[_FF + name] = [MP4FreeForm(v.encode("utf-8")) for v in values]

    def set_pictures(self, f, pictures):
        from mutagen.mp4 import MP4Cover
        f.tags.pop("covr", None)
        covers = []
        for p in pictures:
            if p.mime == "image/png":
                covers.append(MP4Cover(p.data, imageformat=MP4Cover.FORMAT_PNG))
            elif p.mime == "image/jpeg":
                covers.append(MP4Cover(p.data, imageformat=MP4Cover.FORMAT_JPEG))
        if covers:
            f.tags["covr"] = covers


def _is_number(v: str) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------------------------- APEv2 (WavPack, APE, Musepack)

_APE = {
    "title": ["Title"], "artist": ["Artist"], "album": ["Album"],
    "albumartist": ["Album Artist", "AlbumArtist"], "tracknumber": ["Track"], "discnumber": ["Disc"],
    "date": ["Year"], "originaldate": ["Original Date"], "genre": ["Genre"], "composer": ["Composer"],
    "lyricist": ["Lyricist"], "conductor": ["Conductor"], "comment": ["Comment"], "lyrics": ["Lyrics"],
    "isrc": ["ISRC"], "label": ["Label"], "catalognumber": ["CatalogNumber"], "barcode": ["Barcode"],
    "bpm": ["BPM"], "compilation": ["Compilation"], "grouping": ["Grouping"], "copyright": ["Copyright"],
    "encodedby": ["EncodedBy"], "media": ["Media"], "releasetype": ["MUSICBRAINZ_ALBUMTYPE"],
    "releasestatus": ["MUSICBRAINZ_ALBUMSTATUS"], "releasecountry": ["RELEASECOUNTRY"], "script": ["Script"],
    "language": ["Language"], "asin": ["ASIN"], "artistsort": ["ArtistSort"],
    "albumartistsort": ["AlbumArtistSort"], "titlesort": ["TitleSort"], "albumsort": ["AlbumSort"],
    "composersort": ["ComposerSort"], "discsubtitle": ["DiscSubtitle"], "mood": ["Mood"], "key": ["Key"],
    "musicbrainz_recordingid": ["MUSICBRAINZ_TRACKID"], "musicbrainz_trackid": ["MUSICBRAINZ_RELEASETRACKID"],
    "musicbrainz_albumid": ["MUSICBRAINZ_ALBUMID"], "musicbrainz_artistid": ["MUSICBRAINZ_ARTISTID"],
    "musicbrainz_albumartistid": ["MUSICBRAINZ_ALBUMARTISTID"],
    "musicbrainz_releasegroupid": ["MUSICBRAINZ_RELEASEGROUPID"], "musicbrainz_workid": ["MUSICBRAINZ_WORKID"],
    "acoustid_id": ["ACOUSTID_ID"],
    "replaygain_track_gain": ["REPLAYGAIN_TRACK_GAIN"], "replaygain_track_peak": ["REPLAYGAIN_TRACK_PEAK"],
    "replaygain_album_gain": ["REPLAYGAIN_ALBUM_GAIN"], "replaygain_album_peak": ["REPLAYGAIN_ALBUM_PEAK"],
}
_APE_REV = {n.lower(): k for k, names in _APE.items() for n in names}
_APE_PICTURES = {"cover art (front)": 3, "cover art (back)": 4, "cover art (media)": 6,
                 "cover art (artist)": 8, "cover art (other)": 0}
_APE_PICTURE_KEYS = {3: "Cover Art (Front)", 4: "Cover Art (Back)", 6: "Cover Art (Media)",
                     8: "Cover Art (Artist)", 0: "Cover Art (Other)"}


class _APEHandler(_Handler):
    kind = "ape"

    def read(self, f) -> TagSet:
        ts = TagSet()
        tags = f.tags
        if tags is None:
            return ts
        for raw_key in list(tags.keys()):
            value = tags[raw_key]
            low = raw_key.lower()
            if low in _APE_PICTURES:
                blob = bytes(value.value) if hasattr(value, "value") else bytes(value)
                name, _, data = blob.partition(b"\x00")
                if data:
                    ts.pictures.append(Picture(data, "", _APE_PICTURES[low], name.decode("utf-8", "replace")))
                continue
            try:
                texts = _clean(list(value))
            except TypeError:
                continue
            if low in _APE_REV:
                key = _APE_REV[low]
                if key in ("tracknumber", "discnumber") and texts:
                    n, t = split_pair(texts[0])
                    base = key[:-6]
                    if _norm_num(n):
                        ts.values[key] = [_norm_num(n)]
                    if _norm_num(t):
                        ts.values[f"{base}total"] = [_norm_num(t)]
                else:
                    ts.values[key] = texts
            else:
                ts.extra[raw_key.upper()] = texts
        ts.values = {k: v for k, v in ts.values.items() if v}
        return ts

    def set_field(self, f, key, values):
        names = _APE.get(key, [key])
        for k in [k for k in f.tags.keys() if k.lower() in {n.lower() for n in names}]:
            del f.tags[k]
        if values:
            f.tags[names[0]] = values

    def set_pair(self, f, which, number, total):
        name = "Track" if which == "track" else "Disc"
        for k in [k for k in f.tags.keys() if k.lower() == name.lower()]:
            del f.tags[k]
        if number or total:
            f.tags[name] = f"{number or 0}/{total}" if total else f"{number}"

    def set_extra(self, f, name, values):
        self.set_field(f, name, values)

    def set_pictures(self, f, pictures):
        from mutagen.apev2 import APEValue, BINARY
        for k in [k for k in f.tags.keys() if k.lower() in _APE_PICTURES]:
            del f.tags[k]
        used = set()
        for p in pictures:
            key = _APE_PICTURE_KEYS.get(p.type, "Cover Art (Other)")
            if key in used:
                continue
            used.add(key)
            f.tags[key] = APEValue(b"cover" + p.ext.encode() + b"\x00" + p.data, BINARY)


# --------------------------------------------------------------------------- ASF / WMA

_ASF = {
    "title": "Title", "artist": "Author", "album": "WM/AlbumTitle", "albumartist": "WM/AlbumArtist",
    "tracknumber": "WM/TrackNumber", "tracktotal": "TotalTracks", "discnumber": "WM/PartOfSet",
    "disctotal": "TotalDiscs", "date": "WM/Year", "originaldate": "WM/OriginalReleaseYear",
    "genre": "WM/Genre", "composer": "WM/Composer", "lyricist": "WM/Writer", "conductor": "WM/Conductor",
    "comment": "Description", "lyrics": "WM/Lyrics", "isrc": "WM/ISRC", "label": "WM/Publisher",
    "catalognumber": "WM/CatalogNo", "barcode": "WM/Barcode", "bpm": "WM/BeatsPerMinute",
    "compilation": "WM/IsCompilation", "grouping": "WM/ContentGroupDescription", "copyright": "Copyright",
    "encodedby": "WM/EncodedBy", "mood": "WM/Mood", "key": "WM/InitialKey", "language": "WM/Language",
    "artistsort": "WM/ArtistSortOrder", "albumartistsort": "WM/AlbumArtistSortOrder",
    "titlesort": "WM/TitleSortOrder", "albumsort": "WM/AlbumSortOrder", "composersort": "WM/ComposerSortOrder",
    "discsubtitle": "WM/SetSubTitle",
    "musicbrainz_recordingid": "MusicBrainz/Track Id", "musicbrainz_trackid": "MusicBrainz/Release Track Id",
    "musicbrainz_albumid": "MusicBrainz/Album Id", "musicbrainz_artistid": "MusicBrainz/Artist Id",
    "musicbrainz_albumartistid": "MusicBrainz/Album Artist Id",
    "musicbrainz_releasegroupid": "MusicBrainz/Release Group Id", "musicbrainz_workid": "MusicBrainz/Work Id",
    "releasetype": "MusicBrainz/Album Type", "releasestatus": "MusicBrainz/Album Status",
    "releasecountry": "MusicBrainz/Album Release Country", "acoustid_id": "Acoustid/Id",
    "replaygain_track_gain": "replaygain_track_gain", "replaygain_track_peak": "replaygain_track_peak",
    "replaygain_album_gain": "replaygain_album_gain", "replaygain_album_peak": "replaygain_album_peak",
}
_ASF_REV = {v.lower(): k for k, v in _ASF.items()}
_ASF_SKIP = {"wm/picture", "wm/mediaprimaryclassid", "wm/encodingsettings", "wm/tooname", "wm/toolversion",
             "isvbr", "wmfsdkversion", "wmfsdkneeded", "deviceconformancetemplate", "wm/wmadrcpeakreference",
             "wm/wmadrcaveragereference", "wm/uniquefileidentifier", "wm/provider", "wm/wmcontentid",
             "wm/wmcollectionid", "wm/wmcollectiongroupid", "rating"}


class _ASFHandler(_Handler):
    kind = "asf"

    def read(self, f) -> TagSet:
        ts = TagSet()
        tags = f.tags
        if tags is None:
            return ts
        for raw_key in list(tags.keys()):
            vals = tags[raw_key]
            low = raw_key.lower()
            if low == "wm/picture":
                for v in vals:
                    pic = _parse_wm_picture(bytes(v.value))
                    if pic:
                        ts.pictures.append(pic)
                continue
            texts = _clean(str(v.value) if hasattr(v, "value") else str(v) for v in vals)
            if low in _ASF_REV:
                key = _ASF_REV[low]
                if key == "discnumber" and texts:
                    n, t = split_pair(texts[0])
                    if _norm_num(n):
                        ts.values["discnumber"] = [_norm_num(n)]
                    if _norm_num(t):
                        ts.values.setdefault("disctotal", [_norm_num(t)])
                elif key == "compilation":
                    if texts and texts[0].lower() in ("1", "true"):
                        ts.values["compilation"] = ["1"]
                else:
                    ts.values[key] = texts
            elif low not in _ASF_SKIP:
                ts.extra[raw_key.upper()] = texts
        ts.values = {k: v for k, v in ts.values.items() if v}
        return ts

    def set_field(self, f, key, values):
        name = _ASF.get(key, key)
        for k in [k for k in f.tags.keys() if k.lower() == name.lower()]:
            del f.tags[k]
        if values:
            f.tags[name] = values

    def set_pair(self, f, which, number, total):
        self.set_field(f, f"{which}number", [number] if number else [])
        self.set_field(f, f"{which}total", [total] if total else [])

    def set_extra(self, f, name, values):
        self.set_field(f, name, values)

    def set_pictures(self, f, pictures):
        from mutagen.asf import ASFByteArrayAttribute
        for k in [k for k in f.tags.keys() if k.lower() == "wm/picture"]:
            del f.tags[k]
        if pictures:
            f.tags["WM/Picture"] = [ASFByteArrayAttribute(_build_wm_picture(p)) for p in pictures]


def _parse_wm_picture(blob: bytes) -> Picture | None:
    try:
        ptype = blob[0]
        size = struct.unpack("<I", blob[1:5])[0]
        pos = 5

        def utf16z(pos):
            end = pos
            while end + 1 < len(blob) and blob[end:end + 2] != b"\x00\x00":
                end += 2
            return blob[pos:end].decode("utf-16-le", "replace"), end + 2

        mime, pos = utf16z(pos)
        desc, pos = utf16z(pos)
        data = blob[pos:pos + size]
        return Picture(data, mime, ptype, desc)
    except (IndexError, struct.error):
        return None


def _build_wm_picture(p: Picture) -> bytes:
    return (bytes([p.type]) + struct.pack("<I", len(p.data)) + p.mime.encode("utf-16-le") + b"\x00\x00"
            + (p.description or "").encode("utf-16-le") + b"\x00\x00" + p.data)


# --------------------------------------------------------------------------- dispatch

_HANDLERS = {
    "MP3": _ID3Handler, "WAVE": _ID3Handler, "AIFF": _ID3Handler, "DSF": _ID3Handler,
    "DSDIFF": _ID3Handler, "TrueAudio": _ID3Handler, "EasyMP3": _ID3Handler,
    "FLAC": _VorbisHandler, "OggVorbis": _VorbisHandler, "OggOpus": _VorbisHandler,
    "OggFLAC": _VorbisHandler, "OggSpeex": _VorbisHandler, "OggTheora": _VorbisHandler,
    "MP4": _MP4Handler,
    "WavPack": _APEHandler, "MonkeysAudio": _APEHandler, "Musepack": _APEHandler, "TAK": _APEHandler,
    "OptimFROG": _APEHandler, "APEv2File": _APEHandler,
    "ASF": _ASFHandler,
}


def _open(path: str | Path):
    try:
        f = mutagen.File(str(path))
    except (mutagen.MutagenError, OSError, ValueError, struct.error):
        return None, None
    if f is None:
        return None, None
    handler = _HANDLERS.get(type(f).__name__)
    return f, (handler() if handler else None)


def supports_tags(path: str | Path) -> bool:
    f, h = _open(path)
    return h is not None


def tag_kind(path: str | Path) -> str | None:
    f, h = _open(path)
    return h.kind if h else None


def read_tags(path: str | Path) -> TagSet:
    """Read tags. Falls back to ffprobe (read-only) for formats mutagen can't handle (MKV, MKA, AC3...)."""
    f, h = _open(path)
    if h is None:
        return _read_tags_ffprobe(path)
    return h.read(f)


def pictures_signature(pictures: list[Picture]) -> list[tuple[int, str]]:
    """Order-independent identity of a picture list (some formats don't keep order)."""
    return sorted((p.type, p.sha1) for p in pictures)


def write_tags(path: str | Path, new: TagSet, id3_version: int = 3) -> bool:
    """Make the file's tags match `new`. Returns True if anything was written."""
    f, h = _open(path)
    if h is None:
        raise TagWriteUnsupported(f"Tag writing isn't supported for {Path(path).suffix or 'this'} files.")
    h.ensure_tags(f)
    old = h.read(f)
    changed = False
    for which in ("track", "disc"):
        nk, tk = f"{which}number", f"{which}total"
        if old.values.get(nk) != new.values.get(nk) or old.values.get(tk) != new.values.get(tk):
            h.set_pair(f, which, (new.values.get(nk) or [None])[0], (new.values.get(tk) or [None])[0])
            changed = True
    pair_keys = {"tracknumber", "tracktotal", "discnumber", "disctotal"}
    for key in sorted((set(old.values) | set(new.values)) - pair_keys):
        if old.values.get(key) != new.values.get(key):
            h.set_field(f, key, new.values.get(key, []))
            changed = True
    for name in sorted(set(old.extra) | set(new.extra)):
        if old.extra.get(name) != new.extra.get(name):
            h.set_extra(f, name, new.extra.get(name, []))
            changed = True
    if pictures_signature(old.pictures) != pictures_signature(new.pictures):
        h.set_pictures(f, new.pictures)
        changed = True
    if changed:
        h.save(f, id3_version)
    return changed


def update_tags(path: str | Path, changes: dict[str, object], *, pictures: list[Picture] | None = None,
                id3_version: int = 3) -> bool:
    """Apply a few field changes (value None/'' deletes) and optionally replace pictures."""
    ts = read_tags(path)
    for k, v in changes.items():
        ts.set(k, v)
    if pictures is not None:
        ts.pictures = pictures
    return write_tags(path, ts, id3_version)


def copy_tags(src: str | Path, dst: str | Path, *, include_pictures: bool = True, id3_version: int = 3,
              transform=None) -> TagSet:
    ts = read_tags(src)
    if not include_pictures:
        ts.pictures = []
    if transform:
        ts = transform(ts) or ts
    write_tags(dst, ts, id3_version)
    return ts


# --------------------------------------------------------------------------- ffprobe fallback

_FFPROBE_KEYS = {
    "title": "title", "artist": "artist", "album": "album", "album_artist": "albumartist",
    "albumartist": "albumartist", "date": "date", "year": "date", "genre": "genre", "composer": "composer",
    "comment": "comment", "description": "comment", "lyrics": "lyrics", "isrc": "isrc", "label": "label",
    "publisher": "label", "copyright": "copyright", "encoded_by": "encodedby", "language": "language",
}


def _read_tags_ffprobe(path: str | Path) -> TagSet:
    from .probe import probe
    try:
        info = probe(path)
    except Exception:
        return TagSet()
    return tags_from_probe(info)


def tags_from_probe(info) -> TagSet:
    """The tags in an ffprobe result (probe.MediaInfo), for formats mutagen can't read (MKV, MKA, DTS...)."""
    ts = TagSet()
    tags = dict(info.tags)
    if info.primary:
        for k, v in info.primary.tags.items():
            tags.setdefault(k, v)
    for k, v in tags.items():
        k = k.lower()
        if k in _FFPROBE_KEYS:
            ts.values[_FFPROBE_KEYS[k]] = _clean([v])
        elif k in ("track", "tracknumber"):
            n, t = split_pair(str(v))
            if _norm_num(n):
                ts.values["tracknumber"] = [_norm_num(n)]
            if _norm_num(t):
                ts.values["tracktotal"] = [_norm_num(t)]
        elif k in ("disc", "discnumber"):
            n, t = split_pair(str(v))
            if _norm_num(n):
                ts.values["discnumber"] = [_norm_num(n)]
            if _norm_num(t):
                ts.values["disctotal"] = [_norm_num(t)]
    ts.values = {k: v for k, v in ts.values.items() if v}
    return ts


# --------------------------------------------------------------------------- quick info (fast listing)


@dataclass
class QuickInfo:
    codec: str = ""
    lossless: bool = False
    sample_rate: int = 0
    bits: int | None = None
    channels: int = 0
    bitrate: int | None = None
    duration: float | None = None

    def quality_label(self) -> str:
        rate = formats.format_rate(self.sample_rate)
        if self.codec == "dsd":
            mult = round(self.sample_rate / 44100) if self.sample_rate else 0
            return f"DSD{mult}" if mult else "DSD"
        if self.lossless:
            return " / ".join(p for p in ((f"{self.bits}-bit" if self.bits else ""), rate) if p)
        kbps = f"{round(self.bitrate / 1000)} kbps" if self.bitrate else ""
        return " / ".join(p for p in (kbps, rate) if p)


_CODEC_BY_TYPE = {
    "MP3": ("mp3", False), "FLAC": ("flac", True), "WAVE": ("pcm", True), "AIFF": ("pcm", True),
    "OggVorbis": ("vorbis", False), "OggOpus": ("opus", False), "OggFLAC": ("flac", True),
    "OggSpeex": ("speex", False), "WavPack": ("wavpack", True), "MonkeysAudio": ("ape", True),
    "TrueAudio": ("tta", True), "TAK": ("tak", True), "OptimFROG": ("optimfrog", True),
    "Musepack": ("musepack", False), "DSF": ("dsd", True), "DSDIFF": ("dsd", True), "AAC": ("aac", False),
    "AC3": ("ac3", False),
}


def read_file(path: str | Path) -> tuple[TagSet, QuickInfo | None]:
    """Tags plus quick technical info from a single mutagen parse (no ffprobe)."""
    tags, qi, _ = read_file_info(path)
    return tags, qi


def read_file_info(path: str | Path, *, ffprobe: bool = True) -> tuple[TagSet | None, QuickInfo | None, bool]:
    """Like read_file, plus whether Tonearm can write tags to the file (same parse, so no second read).

    With ffprobe=False, a file mutagen can't read gives (None, None, False) instead of tags read with ffprobe."""
    f, h = _open(path)
    if f is None:
        return (_read_tags_ffprobe(path) if ffprobe else None), None, False
    info = getattr(f, "info", None)
    qi = QuickInfo()
    name = type(f).__name__
    if name in _CODEC_BY_TYPE:
        qi.codec, qi.lossless = _CODEC_BY_TYPE[name]
    elif name == "MP4":
        c = (getattr(info, "codec", "") or "").lower()
        qi.codec, qi.lossless = ("alac", True) if c.startswith("alac") else (("aac", False) if c.startswith("mp4a") else (c, False))
    elif name == "ASF":
        cname = (getattr(info, "codec_name", "") or "")
        qi.codec, qi.lossless = ("wmalossless", True) if "lossless" in cname.lower() else ("wma", False)
    if info is not None:
        qi.sample_rate = int(getattr(info, "sample_rate", 0) or 0)
        qi.channels = int(getattr(info, "channels", 0) or 0)
        qi.bitrate = int(getattr(info, "bitrate", 0) or 0) or None
        qi.duration = float(getattr(info, "length", 0) or 0) or None
        bps = getattr(info, "bits_per_sample", None)
        qi.bits = int(bps) if bps else None
    tags = h.read(f) if h else TagSet()
    return tags, qi, h is not None
