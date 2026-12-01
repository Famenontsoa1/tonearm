"""Auto-tagging from MusicBrainz, using AcoustID audio fingerprints.

Flow for a batch of files:
 1. Fingerprint each file (Chromaprint: fpcalc, or FFmpeg's chromaprint muxer).
 2. Ask AcoustID which MusicBrainz recordings match (falls back to a MusicBrainz
    text search on the existing title/artist when there is no fingerprint match).
 3. Per folder, pick the release most files agree on, so an album gets tagged
    from one consistent release instead of a mix of compilations.
 4. Fetch that release from MusicBrainz and build the tags for each track,
    plus cover art from the Cover Art Archive.
Nothing is written until the person applies the proposals.

Services: AcoustID (max 3 requests/s, needs an application key and, from
1 January 2027, a user key) and MusicBrainz (max 1 request/s, needs a
meaningful User-Agent).
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, tags as tagmod
from .jobs import JobContext
from .probe import probe
from .tools import CancelToken, ToolNotFound, find_tool, has_chromaprint_muxer, run_capture

ACOUSTID_URL = "https://api.acoustid.org/v2/lookup"
MB_URL = "https://musicbrainz.org/ws/2"
CAA_URL = "https://coverartarchive.org"
ACOUSTID_REGISTER_URL = "https://acoustid.org/new-application"
ACOUSTID_USER_KEY_URL = "https://acoustid.org/api-key"


class OnlineError(RuntimeError):
    pass


class NeedsUserKey(OnlineError):
    pass


# --------------------------------------------------------------------------- data


@dataclass
class ReleaseRef:
    id: str
    title: str = ""
    date: str = ""
    country: str = ""
    status: str = ""
    artist: str = ""
    release_group_id: str = ""
    release_group_type: str = ""
    secondary_types: list[str] = field(default_factory=list)
    track_count: int | None = None
    medium_count: int | None = None
    medium_position: int | None = None
    track_position: int | None = None
    medium_format: str = ""

    def label(self) -> str:
        bits = [self.title or "?"]
        extra = [x for x in (self.date[:4] if self.date else "", self.country, self.medium_format) if x]
        if extra:
            bits.append("(" + ", ".join(extra) + ")")
        if self.release_group_type:
            bits.append("· " + "/".join([self.release_group_type, *self.secondary_types]))
        return " ".join(bits)


@dataclass
class Candidate:
    recording_id: str
    title: str = ""
    artist: str = ""
    artist_ids: list[str] = field(default_factory=list)
    duration: float | None = None
    score: float = 0.0
    source: str = "acoustid"
    acoustid: str | None = None
    releases: list[ReleaseRef] = field(default_factory=list)


@dataclass
class FileMatch:
    path: Path
    candidates: list[Candidate] = field(default_factory=list)
    chosen: Candidate | None = None
    release: ReleaseRef | None = None
    proposed: tagmod.TagSet | None = None
    cover: tagmod.Picture | None = None
    error: str | None = None
    duration: float | None = None

    @property
    def score(self) -> float:
        return self.chosen.score if self.chosen else 0.0

    def alternatives(self) -> list[tuple[Candidate, ReleaseRef | None]]:
        out = []
        for c in self.candidates:
            if c.releases:
                out.extend((c, r) for r in c.releases)
            else:
                out.append((c, None))
        return out


# --------------------------------------------------------------------------- helpers


class _RateLimiter:
    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._last = 0.0
        self._lock = threading.Lock()

    def wait(self, cancel: CancelToken | None = None) -> None:
        with self._lock:
            delay = self._last + self.min_interval - time.monotonic()
            while delay > 0:
                if cancel:
                    cancel.check()
                time.sleep(min(delay, 0.2))
                delay = self._last + self.min_interval - time.monotonic()
            self._last = time.monotonic()


def credit_string(credits: list | None) -> str:
    """MusicBrainz artist credit -> display string ('A feat. B')."""
    if not credits:
        return ""
    out = ""
    for c in credits:
        if isinstance(c, str):
            out += c
            continue
        name = c.get("name") or (c.get("artist") or {}).get("name", "")
        out += name + (c.get("joinphrase") or "")
    return out.strip()


def credit_ids(credits: list | None) -> list[str]:
    ids = []
    for c in credits or []:
        if isinstance(c, dict):
            a = c.get("artist") or c
            if a.get("id"):
                ids.append(a["id"])
    return ids


def _date_str(d) -> str:
    if not d:
        return ""
    if isinstance(d, str):
        return d
    y, m, dd = d.get("year"), d.get("month"), d.get("day")
    if not y:
        return ""
    s = f"{int(y):04d}"
    if m:
        s += f"-{int(m):02d}"
        if dd:
            s += f"-{int(dd):02d}"
    return s


_LUCENE = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')


def _lucene(text: str) -> str:
    return _LUCENE.sub(r"\\\1", text)


# --------------------------------------------------------------------------- fingerprinting


def fingerprint(path: str | Path, cancel: CancelToken | None = None) -> tuple[int, str]:
    """(duration in whole seconds, compressed base64 Chromaprint fingerprint of the first 120 s)."""
    path = Path(path)
    fpcalc = find_tool("fpcalc", required=False)
    if fpcalc:
        out = run_capture([fpcalc, "-json", "-length", "120", str(path)], cancel=cancel)
        data = json.loads(out.decode("utf-8", "replace"))
        return int(round(float(data["duration"]))), data["fingerprint"]
    if has_chromaprint_muxer():
        info = probe(path, cancel)
        out = run_capture([find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path),
                           "-map", "0:a:0", "-t", "120", "-f", "chromaprint", "-fp_format", "base64", "-"],
                          cancel=cancel)
        return int(round(info.duration or 0)), out.decode("ascii", "replace").strip()
    raise ToolNotFound("fpcalc")


# --------------------------------------------------------------------------- client


class Client:
    def __init__(self, app_key: str = "", user_key: str = "", contact: str = "", session=None,
                 cancel: CancelToken | None = None, timeout: float = 25.0):
        if session is None:
            import requests
            session = requests.Session()
        self.session = session
        self.app_key = (app_key or "").strip()
        self.user_key = (user_key or "").strip()
        contact = (contact or "").strip() or "personal use"
        self.user_agent = f"Tonearm/{__version__} ( {contact} )"
        self.cancel = cancel
        self.timeout = timeout
        self._acoustid = _RateLimiter(0.34)
        self._mb = _RateLimiter(1.05)
        self._caa = _RateLimiter(0.5)
        self._release_cache: dict[str, dict] = {}
        self._cover_cache: dict[str, tagmod.Picture | None] = {}

    # -- low level
    def _request(self, method: str, url: str, limiter: _RateLimiter, *, params=None, data=None,
                 headers=None, binary: bool = False, allow_404: bool = False):
        hdrs = {"User-Agent": self.user_agent, "Accept": "application/json"}
        hdrs.update(headers or {})
        last_err = None
        for attempt in range(4):
            limiter.wait(self.cancel)
            try:
                resp = self.session.request(method, url, params=params, data=data, headers=hdrs,
                                            timeout=self.timeout)
            except Exception as e:          # network problems: retry a couple of times
                last_err = e
                time.sleep(1.5 * (attempt + 1))
                continue
            if resp.status_code == 404 and allow_404:
                return None
            if resp.status_code in (429, 503):
                wait = float(resp.headers.get("Retry-After", 2 * (attempt + 1)) or 2)
                time.sleep(min(wait, 10))
                last_err = OnlineError(f"{url.split('/')[2]} is busy (HTTP {resp.status_code})")
                continue
            if resp.status_code >= 400 and not url.startswith(ACOUSTID_URL):
                raise OnlineError(f"{url.split('/')[2]} answered HTTP {resp.status_code}")
            if binary:
                return resp.content
            try:
                return resp.json()
            except ValueError:
                raise OnlineError(f"Unexpected answer from {url.split('/')[2]} (HTTP {resp.status_code})")
        raise OnlineError(f"Couldn't reach {url.split('/')[2]}: {last_err}")

    # -- AcoustID
    def acoustid_lookup(self, duration: int, fp: str) -> list[Candidate]:
        if not self.app_key:
            raise OnlineError("Add an AcoustID application key in Settings "
                              f"(free, register at {ACOUSTID_REGISTER_URL}).")
        headers = {"Acoustid-App-Key": self.app_key}
        if self.user_key:
            headers["Acoustid-User-Key"] = self.user_key
        data = {"format": "json", "meta": "recordings releasegroups releases tracks compress",
                "duration": str(int(duration)), "fingerprint": fp}
        j = self._request("POST", ACOUSTID_URL, self._acoustid, data=data, headers=headers)
        return parse_acoustid(j)

    # -- MusicBrainz
    def search_recordings(self, title: str, artist: str | None = None, album: str | None = None,
                          duration: float | None = None, limit: int = 8) -> list[Candidate]:
        q = f'recording:"{_lucene(title)}"'
        if artist:
            q += f' AND artist:"{_lucene(artist)}"'
        if album:
            q += f' AND release:"{_lucene(album)}"'
        j = self._request("GET", f"{MB_URL}/recording", self._mb,
                          params={"query": q, "limit": str(limit), "fmt": "json"})
        return parse_mb_search(j, duration)

    def get_release(self, release_id: str) -> dict:
        if release_id not in self._release_cache:
            self._release_cache[release_id] = self._request(
                "GET", f"{MB_URL}/release/{release_id}", self._mb,
                params={"inc": "recordings artist-credits labels release-groups isrcs genres", "fmt": "json"})
        return self._release_cache[release_id]

    def cover_art(self, release_id: str, size: str = "500", release_group_id: str | None = None) -> tagmod.Picture | None:
        key = f"{release_id}:{size}"
        if key in self._cover_cache:
            return self._cover_cache[key]
        suffix = "front" if size in ("original", "", None) else f"front-{size}"
        data = self._request("GET", f"{CAA_URL}/release/{release_id}/{suffix}", self._caa, binary=True,
                             allow_404=True)
        if not data and release_group_id:
            data = self._request("GET", f"{CAA_URL}/release-group/{release_group_id}/{suffix}", self._caa,
                                 binary=True, allow_404=True)
        pic = tagmod.Picture(data, "", 3) if data and data[:2] in (b"\xff\xd8", b"\x89P") else None
        self._cover_cache[key] = pic
        return pic


# --------------------------------------------------------------------------- parsing


def _acoustid_release(rel: dict, rg: dict | None) -> ReleaseRef:
    ref = ReleaseRef(
        id=rel.get("id", ""), title=rel.get("title") or (rg or {}).get("title", ""),
        date=_date_str(rel.get("date")), country=rel.get("country", "") or "",
        artist=credit_string(rel.get("artists") or (rg or {}).get("artists")),
        release_group_id=(rg or {}).get("id", ""), release_group_type=(rg or {}).get("type", "") or "",
        secondary_types=list((rg or {}).get("secondarytypes") or []),
        track_count=rel.get("track_count"), medium_count=rel.get("medium_count"))
    for med in rel.get("mediums") or []:
        tracks = med.get("tracks") or []
        if tracks:
            ref.medium_position = med.get("position")
            ref.track_position = tracks[0].get("position")
            ref.medium_format = med.get("format", "") or ""
            if med.get("track_count"):
                ref.track_count = med.get("track_count")
            break
    return ref


def parse_acoustid(j: dict) -> list[Candidate]:
    if not isinstance(j, dict):
        raise OnlineError("Unexpected answer from AcoustID.")
    if j.get("status") != "ok":
        err = j.get("error") or {}
        code, msg = err.get("code"), err.get("message", "unknown error")
        if code == 21 or "user_key_required" in str(msg).lower():
            raise NeedsUserKey("AcoustID now needs your personal user key: copy it from "
                               f"{ACOUSTID_USER_KEY_URL} into Settings.")
        if code in (4, 5) or "api key" in str(msg).lower():
            raise OnlineError(f"AcoustID rejected the key ({msg}). Check the keys in Settings.")
        raise OnlineError(f"AcoustID error {code}: {msg}")
    cands: list[Candidate] = []
    for res in j.get("results") or []:
        score = float(res.get("score") or 0)
        for rec in res.get("recordings") or []:
            if not rec.get("id"):
                continue
            releases = []
            for rg in rec.get("releasegroups") or []:
                for rel in rg.get("releases") or []:
                    releases.append(_acoustid_release(rel, rg))
                if not rg.get("releases") and rg.get("id"):
                    releases.append(ReleaseRef(id="", title=rg.get("title", ""), release_group_id=rg["id"],
                                               release_group_type=rg.get("type", "") or "",
                                               secondary_types=list(rg.get("secondarytypes") or [])))
            for rel in rec.get("releases") or []:
                releases.append(_acoustid_release(rel, None))
            cands.append(Candidate(
                recording_id=rec["id"], title=rec.get("title", ""), artist=credit_string(rec.get("artists")),
                artist_ids=credit_ids(rec.get("artists")), duration=rec.get("duration"), score=score,
                source="acoustid", acoustid=res.get("id"), releases=[r for r in releases if r.id]))
    cands.sort(key=lambda c: c.score, reverse=True)
    return cands


def parse_mb_search(j: dict, duration: float | None = None) -> list[Candidate]:
    cands = []
    for rec in (j or {}).get("recordings") or []:
        score = float(rec.get("score") or 0) / 100.0
        length = rec.get("length")
        if duration and length:
            diff = abs(length / 1000.0 - duration)
            if diff > 15:
                score *= 0.4
            elif diff > 5:
                score *= 0.8
        releases = []
        for rel in rec.get("releases") or []:
            rg = rel.get("release-group") or {}
            ref = ReleaseRef(id=rel.get("id", ""), title=rel.get("title", ""), date=rel.get("date", "") or "",
                             country=rel.get("country", "") or "", status=rel.get("status", "") or "",
                             artist=credit_string(rel.get("artist-credit")),
                             release_group_id=rg.get("id", ""), release_group_type=rg.get("primary-type", "") or "",
                             secondary_types=list(rg.get("secondary-types") or []),
                             track_count=rel.get("track-count"))
            for med in rel.get("media") or []:
                tr = (med.get("track") or med.get("tracks") or [])
                if tr:
                    ref.medium_position = med.get("position")
                    try:
                        ref.track_position = int(tr[0].get("number") or tr[0].get("position"))
                    except (TypeError, ValueError):
                        ref.track_position = None
                    ref.track_count = med.get("track-count") or ref.track_count
                    ref.medium_format = med.get("format", "") or ""
                    break
            if ref.id:
                releases.append(ref)
        cands.append(Candidate(recording_id=rec.get("id", ""), title=rec.get("title", ""),
                               artist=credit_string(rec.get("artist-credit")),
                               artist_ids=credit_ids(rec.get("artist-credit")),
                               duration=(length / 1000.0) if length else None, score=score, source="search",
                               releases=releases))
    cands.sort(key=lambda c: c.score, reverse=True)
    return [c for c in cands if c.recording_id]


# --------------------------------------------------------------------------- choosing releases


def _release_weight(ref: ReleaseRef) -> float:
    w = 1.0
    if ref.release_group_type == "Album" and not ref.secondary_types:
        w *= 1.15
    if "Compilation" in ref.secondary_types or "Live" in ref.secondary_types:
        w *= 0.85
    if ref.status and ref.status.lower() != "official":
        w *= 0.8
    return w


def choose_releases(matches: list[FileMatch]) -> None:
    """Pick, per folder, the release most files agree on; then the best candidate on it per file."""
    groups: dict[Path, list[FileMatch]] = {}
    for m in matches:
        groups.setdefault(m.path.parent, []).append(m)
    for files in groups.values():
        votes: dict[str, float] = {}
        refs: dict[str, ReleaseRef] = {}
        for m in files:
            best_per_release: dict[str, float] = {}
            for c in m.candidates:
                for r in c.releases:
                    best_per_release[r.id] = max(best_per_release.get(r.id, 0.0), c.score)
                    refs.setdefault(r.id, r)
            for rid, s in best_per_release.items():
                votes[rid] = votes.get(rid, 0.0) + s * _release_weight(refs[rid])
        ranked = sorted(votes, key=lambda rid: (votes[rid], -(int(refs[rid].date[:4]) if refs[rid].date[:4].isdigit() else 9999)),
                        reverse=True)
        for m in files:
            m.chosen, m.release = None, None
            for rid in ranked:
                hits = [(c, r) for c in m.candidates for r in c.releases if r.id == rid]
                if hits:
                    c, r = max(hits, key=lambda cr: cr[0].score)
                    m.chosen, m.release = c, r
                    break
            if m.chosen is None and m.candidates:
                m.chosen = m.candidates[0]
                m.release = m.chosen.releases[0] if m.chosen.releases else None


def select(match: FileMatch, candidate: Candidate, release: ReleaseRef | None) -> None:
    """Let the person override the automatic choice (call build_proposal afterwards)."""
    match.chosen, match.release = candidate, release


# --------------------------------------------------------------------------- proposals


def tags_from_release(rel: dict, recording_id: str, fallback: Candidate | None = None) -> tagmod.TagSet:
    ts = tagmod.TagSet()
    ts.set("album", rel.get("title"))
    ts.set("albumartist", credit_string(rel.get("artist-credit")))
    ts.set("musicbrainz_albumartistid", credit_ids(rel.get("artist-credit")))
    ts.set("date", rel.get("date"))
    ts.set("releasecountry", rel.get("country"))
    ts.set("releasestatus", (rel.get("status") or "").lower() or None)
    ts.set("barcode", rel.get("barcode"))
    ts.set("asin", rel.get("asin"))
    ts.set("script", (rel.get("text-representation") or {}).get("script"))
    ts.set("musicbrainz_albumid", rel.get("id"))
    rg = rel.get("release-group") or {}
    ts.set("musicbrainz_releasegroupid", rg.get("id"))
    ts.set("releasetype", "; ".join(t.lower() for t in [rg.get("primary-type"), *(rg.get("secondary-types") or [])] if t) or None)
    ts.set("originaldate", rg.get("first-release-date"))
    labels = rel.get("label-info") or []
    ts.set("label", [(li.get("label") or {}).get("name") for li in labels if (li.get("label") or {}).get("name")] or None)
    ts.set("catalognumber", [li.get("catalog-number") for li in labels if li.get("catalog-number")] or None)
    genres = sorted(rel.get("genres") or [], key=lambda g: g.get("count", 0), reverse=True)
    if genres:
        ts.set("genre", [g["name"].title() for g in genres[:2]])
    media = rel.get("media") or []
    ts.set("disctotal", str(len(media)) if media else None)
    found = False
    for med in media:
        for t in med.get("tracks") or []:
            recd = t.get("recording") or {}
            if recd.get("id") == recording_id:
                found = True
                ts.set("title", t.get("title") or recd.get("title"))
                credits = t.get("artist-credit") or recd.get("artist-credit")
                ts.set("artist", credit_string(credits))
                ts.set("musicbrainz_artistid", credit_ids(credits))
                ts.set("tracknumber", str(t.get("position") or t.get("number") or ""))
                ts.set("tracktotal", str(med.get("track-count") or len(med.get("tracks") or [])))
                ts.set("discnumber", str(med.get("position") or 1))
                ts.set("media", med.get("format"))
                ts.set("musicbrainz_trackid", t.get("id"))
                ts.set("isrc", (recd.get("isrcs") or [None])[0])
                break
        if found:
            break
    if not found and fallback is not None:
        ts.set("title", fallback.title)
        ts.set("artist", fallback.artist)
        ts.set("musicbrainz_artistid", fallback.artist_ids or None)
    ts.set("musicbrainz_recordingid", recording_id)
    return ts


def tags_from_candidate(c: Candidate, r: ReleaseRef | None) -> tagmod.TagSet:
    ts = tagmod.TagSet()
    ts.set("title", c.title)
    ts.set("artist", c.artist)
    ts.set("musicbrainz_artistid", c.artist_ids or None)
    ts.set("musicbrainz_recordingid", c.recording_id)
    if c.acoustid:
        ts.set("acoustid_id", c.acoustid)
    if r:
        ts.set("album", r.title)
        ts.set("albumartist", r.artist or None)
        ts.set("date", r.date or None)
        ts.set("musicbrainz_albumid", r.id)
        ts.set("musicbrainz_releasegroupid", r.release_group_id or None)
        if r.track_position:
            ts.set("tracknumber", str(r.track_position))
        if r.track_count:
            ts.set("tracktotal", str(r.track_count))
        if r.medium_position:
            ts.set("discnumber", str(r.medium_position))
    return ts


def build_proposal(client: Client, m: FileMatch, *, with_cover: bool = True, cover_size: str = "500") -> None:
    if m.chosen is None:
        m.proposed = None
        return
    if m.release and m.release.id:
        rel = client.get_release(m.release.id)
        m.proposed = tags_from_release(rel, m.chosen.recording_id, m.chosen)
        if m.chosen.acoustid:
            m.proposed.set("acoustid_id", m.chosen.acoustid)
        if with_cover:
            rg = (rel.get("release-group") or {}).get("id")
            m.cover = client.cover_art(m.release.id, cover_size, rg)
    else:
        m.proposed = tags_from_candidate(m.chosen, None)


def lookup(paths: list[str | Path], client: Client, ctx: JobContext | None = None, *, with_cover: bool = True,
           cover_size: str = "500", search_fallback: bool = True) -> list[FileMatch]:
    ctx = ctx or JobContext()
    matches: list[FileMatch] = []
    paths = [Path(p) for p in paths]
    n = len(paths)
    for i, p in enumerate(paths):
        ctx.check()
        m = FileMatch(p)
        try:
            dur, fp = fingerprint(p, ctx.cancel)
            m.duration = dur
            m.candidates = client.acoustid_lookup(dur, fp)
            if not m.candidates:
                ctx.log(f"{p.name}: no fingerprint match")
        except NeedsUserKey:
            raise
        except (ToolNotFound, OnlineError, ValueError, KeyError) as e:
            m.error = str(e)
            if isinstance(e, OnlineError) and "key" in str(e).lower():
                raise
        if not m.candidates and search_fallback:
            ts = tagmod.read_tags(p)
            title = ts.first("title")
            if title:
                try:
                    m.candidates = client.search_recordings(title, ts.first("artist") or None,
                                                            ts.first("album") or None, m.duration)
                    if m.candidates:
                        m.error = None
                        ctx.log(f"{p.name}: matched by title/artist search (less certain than a fingerprint)")
                except OnlineError as e:
                    m.error = str(e)
        matches.append(m)
        ctx.progress(0.6 * (i + 1) / n)
    choose_releases(matches)
    for i, m in enumerate(matches):
        ctx.check()
        try:
            build_proposal(client, m, with_cover=with_cover, cover_size=cover_size)
        except OnlineError as e:
            m.error = str(e)
        ctx.progress(0.6 + 0.4 * (i + 1) / n)
    return matches


MB_WRITE_KEYS = [
    "title", "artist", "album", "albumartist", "tracknumber", "tracktotal", "discnumber", "disctotal", "date",
    "originaldate", "genre", "isrc", "label", "catalognumber", "barcode", "asin", "media", "releasetype",
    "releasestatus", "releasecountry", "script", *tagmod.MUSICBRAINZ_KEYS,
]


def apply_match(m: FileMatch, *, cover: bool = True, keys: list[str] | None = None, id3_version: int = 3) -> bool:
    if m.proposed is None:
        return False
    ts = tagmod.read_tags(m.path)
    for k in keys or MB_WRITE_KEYS:
        if k in m.proposed.values:
            ts.values[k] = list(m.proposed.values[k])
    if cover and m.cover is not None:
        ts.pictures = [m.cover] + [p for p in ts.pictures if p.type != 3]
    return tagmod.write_tags(m.path, ts, id3_version)
