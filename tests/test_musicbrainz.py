"""Online lookup against fake AcoustID / MusicBrainz / Cover Art Archive answers."""

import pytest

from tonearm import musicbrainz as MB, tags as T

REL_A = "aaaaaaaa-0000-0000-0000-00000000000a"
REL_B = "bbbbbbbb-0000-0000-0000-00000000000b"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


def acoustid_answer(rec_id, title, pos):
    return {"status": "ok", "results": [{"id": "acid-" + rec_id, "score": 0.97, "recordings": [{
        "id": rec_id, "title": title, "duration": 21, "artists": [{"id": "art-1", "name": "The Band"}],
        "releasegroups": [
            {"id": "rg-a", "type": "Album", "title": "Great Album", "releases": [{
                "id": REL_A, "title": "Great Album", "country": "GB", "date": {"year": 2004, "month": 9, "day": 6},
                "track_count": 2, "mediums": [{"position": 1, "format": "CD", "track_count": 2,
                                               "tracks": [{"position": pos, "title": title}]}]}]},
            {"id": "rg-c", "type": "Album", "secondarytypes": ["Compilation"], "title": "Hits", "releases": [{
                "id": REL_B, "title": "Hits", "date": {"year": 2010}, "mediums": [{"position": 1, "track_count": 20,
                                                                                  "tracks": [{"position": 9}]}]}]}]}]}]}


RELEASE_A = {
    "id": REL_A, "title": "Great Album", "date": "2004-09-06", "country": "GB", "status": "Official",
    "artist-credit": [{"name": "The Band", "joinphrase": "", "artist": {"id": "art-1"}}],
    "release-group": {"id": "rg-a", "primary-type": "Album", "secondary-types": [], "first-release-date": "2004"},
    "label-info": [{"catalog-number": "CAT-1", "label": {"name": "Label"}}],
    "genres": [{"name": "rock", "count": 5}],
    "media": [{"position": 1, "format": "CD", "track-count": 2, "tracks": [
        {"id": "t1", "position": 1, "title": "First", "recording": {"id": "rec-1", "isrcs": ["GB0001"]},
         "artist-credit": [{"name": "The Band", "joinphrase": " feat. ", "artist": {"id": "art-1"}},
                           {"name": "Guest", "artist": {"id": "art-2"}}]},
        {"id": "t2", "position": 2, "title": "Second", "recording": {"id": "rec-2"}}]}]}


class Resp:
    def __init__(self, status, payload=None, content=b""):
        self.status_code, self._p, self.content, self.headers = status, payload, content, {}

    def json(self):
        if self._p is None:
            raise ValueError
        return self._p


class FakeSession:
    def __init__(self, answer=None):
        self.calls, self.n, self.answer = [], 0, answer

    def request(self, method, url, params=None, data=None, headers=None, timeout=None):
        self.calls.append((method, url, headers))
        if self.answer:
            return Resp(200, self.answer)
        if "acoustid" in url:
            self.n += 1
            return Resp(200, acoustid_answer(f"rec-{self.n}", ["First", "Second"][self.n - 1], self.n))
        if "musicbrainz.org/ws/2/release/" in url:
            return Resp(200, RELEASE_A)
        if "coverartarchive" in url:
            return Resp(200, None, JPEG)
        return Resp(404)


def client(session, app="APP", user="USER"):
    c = MB.Client(app, user, "me@example.com", session=session)
    c._acoustid.min_interval = c._mb.min_interval = c._caa.min_interval = 0
    return c


@pytest.fixture
def fake_fingerprint(monkeypatch):
    """These tests are about matching, not about fpcalc/Chromaprint being installed."""
    monkeypatch.setattr(MB, "fingerprint", lambda path, cancel=None: (21, "AQAAfakefingerprint"))


def test_lookup_prefers_the_shared_album_and_builds_full_tags(media, copy, fake_fingerprint):
    files = [copy(media["flac16"], "a.flac", "album"), copy(media["flac16"], "b.flac", "album")]
    session = FakeSession()
    matches = MB.lookup(files, client(session))
    assert [m.release.id for m in matches] == [REL_A, REL_A]          # not the compilation
    p = matches[0].proposed
    assert (p.first("title"), p.get("artist"), p.first("album"), p.first("tracknumber"), p.first("tracktotal"),
            p.first("date"), p.first("label"), p.first("catalognumber"), p.first("isrc"), p.first("genre")) == \
           ("First", "The Band feat. Guest", "Great Album", "1", "2", "2004-09-06", "Label", "CAT-1", "GB0001", "Rock")
    assert p.first("musicbrainz_recordingid") == "rec-1" and p.first("musicbrainz_albumid") == REL_A
    assert matches[0].cover is not None
    release_calls = [c for c in session.calls if "musicbrainz.org/ws/2/release/" in c[1]]
    assert len(release_calls) == 1                                       # cached for the whole album
    ua = session.calls[0][2]
    assert ua["Acoustid-App-Key"] == "APP" and ua["Acoustid-User-Key"] == "USER" and "Tonearm/" in ua["User-Agent"]
    assert MB.apply_match(matches[1])
    ts = T.read_tags(files[1])
    assert ts.first("title") == "Second" and len(ts.pictures) == 1


def test_missing_keys_give_clear_errors(media, copy, fake_fingerprint):
    f = copy(media["flac16"])
    with pytest.raises(MB.OnlineError, match="application key"):
        MB.lookup([f], client(FakeSession(), app=""))
    err = FakeSession({"status": "error", "error": {"code": 21, "message": "user_key_required"}})
    with pytest.raises(MB.NeedsUserKey, match="acoustid.org/api-key"):
        MB.lookup([f], client(err, user=""))


def test_search_results_parse_and_duration_penalty():
    j = {"recordings": [
        {"id": "r1", "score": 100, "title": "Song", "length": 200000, "artist-credit": [{"name": "A"}],
         "releases": [{"id": "x", "title": "LP", "release-group": {"primary-type": "Album"},
                       "media": [{"position": 1, "track-count": 10, "track": [{"number": "4"}]}]}]},
        {"id": "r2", "score": 100, "title": "Song (live)", "length": 400000, "artist-credit": [{"name": "A"}]}]}
    cands = MB.parse_mb_search(j, duration=201)
    assert [c.recording_id for c in cands] == ["r1", "r2"] and cands[1].score < cands[0].score
    assert cands[0].releases[0].track_position == 4 and cands[0].releases[0].track_count == 10


def test_fingerprint_with_ffmpeg_chromaprint(media):
    from tonearm.tools import find_tool, has_chromaprint_muxer
    if not (find_tool("fpcalc", required=False) or has_chromaprint_muxer()):
        pytest.skip("no fingerprinting tool available")
    dur, fp = MB.fingerprint(media["wav16"])
    assert dur == 6 and len(fp) > 50
