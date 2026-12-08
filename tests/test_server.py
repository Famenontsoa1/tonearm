"""The web version's server: library API, jobs with progress events, and who may call it."""

from __future__ import annotations

import json
import shutil
import threading
import time

import pytest

pytest.importorskip("starlette")
pytest.importorskip("uvicorn")
httpx = pytest.importorskip("httpx")

from starlette.testclient import TestClient  # noqa: E402

from tonearm.server import auth, bind  # noqa: E402
from tonearm.server.app import create_app  # noqa: E402
from tonearm.server.events import EventHub  # noqa: E402
from tonearm.server.jobmanager import JobManager  # noqa: E402
from tonearm.server.state import Library  # noqa: E402

LOCAL = "http://127.0.0.1"


@pytest.fixture
def music(media, tmp_path):
    """A small folder with two lossless tracks, an MP3, a video and a cue sheet with its audio."""
    root = tmp_path / "Music"
    alb = root / "Album"
    alb.mkdir(parents=True)
    for name in ("flac16", "flac24", "mp3", "clip"):
        shutil.copy(media[name], alb / media[name].name)
    shutil.copy(media["cover"], alb / "cover.jpg")
    from tonearm.tags import update_tags
    update_tags(alb / "flac16.flac", {"releasetype": "album; live"})
    cue = root / "Live"
    cue.mkdir()
    shutil.copy(media["album"], cue / "album.wav")
    shutil.copy(media["cue"], cue / "album.cue")
    return root


@pytest.fixture
def server(music):
    hub = EventHub()
    lib = Library(hub, [music], probe_threads=2)
    jobs = JobManager(lib, workers=2)
    app = create_app(lib, jobs)
    yield app, lib, jobs
    jobs.stop()
    jobs.wait(10)
    lib.close()


def wait_loaded(lib: Library, n: int, timeout: float = 30) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        items = lib.items()
        if len(items) >= n and all(i.loaded for i in items):
            return
        time.sleep(0.05)
    raise AssertionError("library didn't finish loading")


def post(client, url, data):
    return client.post(url, content=json.dumps(data), headers={"Content-Type": "application/json"})


def test_add_browse_and_library(server, music):
    app, lib, jobs = server
    c = TestClient(app, base_url=LOCAL)

    roots = c.get("/api/browse").json()
    assert roots["folders"] == [{"name": str(music.resolve()), "path": str(music.resolve())}]
    inside = c.get("/api/browse", params={"path": str(music / "Album")}).json()
    assert {f["name"] for f in inside["files"]} == {"flac16.flac", "flac24.flac", "mp3.mp3", "clip.mp4"}
    assert c.get("/api/browse", params={"path": str(music.parent)}).status_code == 403

    r = post(c, "/api/library/add", {"paths": [str(music)]})
    assert r.status_code == 200 and len(r.json()["added"]) == 6
    assert post(c, "/api/library/add", {"paths": [str(music)]}).json()["added"] == []
    assert post(c, "/api/library/add", {"paths": ["/etc"]}).status_code == 403
    wait_loaded(lib, 6)

    snap = c.get("/api/library").json()
    by_name = {i["name"]: i for i in snap["items"]}
    assert by_name["flac24.flac"]["quality_kind"] == "hires"
    assert by_name["mp3.mp3"]["quality_short"].startswith("MP3")
    assert by_name["clip.mp4"]["has_video"] and not by_name["clip.mp4"]["status"].startswith("Can't read")
    assert by_name["album.cue"]["tracks"] == 3
    live = next(a for a in snap["albums"] if a["folder"].endswith("Live"))
    assert live["splittable"] and live["cues"] == [by_name["album.cue"]["id"]]
    assert any(s["key"] == "split" for s in snap["suggestions"])

    # covers, release type and the seed for generated art
    album = next(a for a in snap["albums"] if a["folder"].endswith("Album") and a["kind"] == "audio")
    assert album["release_kind"] == "Live album" and album["release_type"] == "album live"
    r = c.get(album["cover"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.content == (music / "Album" / "cover.jpg").read_bytes()
    assert c.get(album["cover"] + "&size=32").status_code == 200
    assert live["cover"] is None and len(live["art"]["colors"]) == 3 and isinstance(live["art"]["seed"], int)
    assert c.get(f"/api/albums/{live['id']}/cover").status_code == 404

    # the shared settings file remembers the folder, like the desktop app
    from tonearm.settings import Settings
    assert Settings.load().library == [str(music.resolve())]

    r = c.request("DELETE", "/api/library/items", content=json.dumps({"ids": [by_name["mp3.mp3"]["id"]]}),
                  headers={"Content-Type": "application/json"})
    assert r.json()["removed"] == 1
    assert len(c.get("/api/library").json()["items"]) == 5
    assert str(music.resolve() / "Album" / "mp3.mp3") in Settings.load().library_excluded


def test_jobs_report_progress_and_results(server, music):
    app, lib, jobs = server
    seen: list[tuple[str, dict]] = []
    orig = lib.hub.publish
    lib.hub.publish = lambda kind, data: (seen.append((kind, json.loads(json.dumps(data)))), orig(kind, data))

    c = TestClient(app, base_url=LOCAL)
    post(c, "/api/library/add", {"paths": [str(music / "Album")]})
    wait_loaded(lib, 4)
    album = c.get("/api/library").json()["albums"]
    ids = [i for a in album for i in a["items"]]

    r = post(c, "/api/jobs/verify", {"ids": ids})
    assert r.status_code == 202
    r2 = post(c, "/api/jobs/check", {"ids": ids[:1]})
    assert r2.json()["queued"] is True
    assert jobs.wait(60)

    kinds = [k for k, _ in seen]
    assert "job.started" in kinds and "job.progress" in kinds and "job.queued" in kinds
    finished = [d for k, d in seen if k == "job.finished"]
    assert [f["done_title"] for f in finished] == ["Integrity check finished", "Quality check finished"]
    assert finished[0]["summary"].startswith(f"{len(ids)} decode cleanly") and finished[0]["level"] == "ok"
    assert any(k == "item" and d["status"] == "Verifying…" for k, d in seen)

    snap = c.get("/api/library").json()
    flac = next(i for i in snap["items"] if i["name"] == "flac16.flac")
    assert flac["checks"]["integrity"]["flac_md5"] == "match"
    assert flac["status"].startswith("OK")
    assert c.get("/api/jobs").json() == {"current": None, "queue": []}

    assert post(c, "/api/jobs/nope", {"ids": ids}).status_code == 404
    assert post(c, "/api/jobs/check", {"ids": ["missing"]}).status_code == 404


def test_stop_clears_the_queue(server, music):
    app, lib, jobs = server
    c = TestClient(app, base_url=LOCAL)
    post(c, "/api/library/add", {"paths": [str(music)]})
    wait_loaded(lib, 6)
    ids = [i["id"] for i in c.get("/api/library").json()["items"]]
    post(c, "/api/jobs/check", {"ids": ids})
    post(c, "/api/jobs/verify", {"ids": ids})
    assert c.delete("/api/jobs/current").json()["stopped"] is True
    assert jobs.wait(30)
    assert c.get("/api/jobs").json()["queue"] == []


def test_local_server_refuses_other_hosts_and_sites(server):
    app, _, _ = server
    c = TestClient(app, base_url="http://evil.example:8710")
    assert c.get("/api/library").status_code == 403          # DNS rebinding
    c = TestClient(app, base_url=LOCAL)
    assert c.get("/").status_code == 200
    r = c.post("/api/library/add", content='{"paths": []}', headers={"Content-Type": "text/plain"})
    assert r.status_code == 415                               # simple cross-site form posts
    r = c.post("/api/library/add", content='{"paths": ["/x"]}',
               headers={"Content-Type": "application/json", "Origin": "http://evil.example"})
    assert r.status_code == 403


def test_token_needed_on_other_addresses(music):
    hub = EventHub()
    lib = Library(hub, [music])
    jobs = JobManager(lib)
    app = create_app(lib, jobs, require_token=True, loopback_only_hosts=False)
    token = auth.ensure_token()
    assert token and auth.ensure_token() is None              # shown once
    c = TestClient(app, base_url="http://nas.local:8710")
    assert c.get("/api/library").status_code == 401
    assert c.get("/api/library", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    r = c.get(f"/?token={token}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert c.get("/api/library").status_code == 200           # the cookie carries it from now on
    assert token not in auth.token_path().read_text()
    lib.close()


def test_event_stream_over_real_http(server, music):
    """SSE through uvicorn: hello first, then library and job events as they happen."""
    import uvicorn
    app, lib, jobs = server
    sock = bind("127.0.0.1", 0)
    port = sock.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off", timeout_graceful_shutdown=1))
    th = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    th.start()
    while not srv.started:
        time.sleep(0.02)
    base = f"http://127.0.0.1:{port}"
    events: list[str] = []
    try:
        with httpx.Client(base_url=base, timeout=30) as c:
            with c.stream("GET", "/api/events") as resp:
                assert resp.headers["content-type"].startswith("text/event-stream")
                lines = resp.iter_lines()
                for line in lines:
                    if line.startswith("event: "):
                        events.append(line[7:])
                        break
                c2 = httpx.Client(base_url=base, timeout=30)
                c2.post("/api/library/add", json={"paths": [str(music / "Album" / "flac16.flac")]})
                for line in lines:
                    if line.startswith("event: "):
                        events.append(line[7:])
                        if line == "event: library":
                            break
                ident = lib.items()[0].extra["id"]
                c2.post("/api/jobs/verify", json={"ids": [ident]})
                for line in lines:
                    if line.startswith("event: "):
                        events.append(line[7:])
                        if line == "event: job.finished":
                            break
                c2.close()
    finally:
        srv.should_exit = True
        th.join(5)
    assert events[0] == "hello"
    assert "library" in events and "item" in events
    assert events.index("job.started") < events.index("job.progress") < events.index("job.finished")


def test_cli_web_without_packages(monkeypatch, capsys):
    import tonearm.server as srv
    from tonearm.cli import main

    def missing():
        raise srv.MissingWebPackages('Install them with: pip install "tonearm[web]"')
    monkeypatch.setattr(srv, "check_packages", missing)
    assert main(["web", "--no-browser"]) == 3
    assert "tonearm[web]" in capsys.readouterr().out


def test_browser_playback(server, music, tmp_path):
    """The file as it is (with ranges, so the browser can seek), or FLAC made on the fly: the same audio."""
    from conftest import pcm, write_dsf
    app, lib, jobs = server
    write_dsf(music / "Album" / "dsd.dsf")
    c = TestClient(app, base_url=LOCAL)
    post(c, "/api/library/add", {"paths": [str(music)]})
    wait_loaded(lib, 7)
    by_name = {i["name"]: i for i in c.get("/api/library").json()["items"]}
    flac = by_name["flac16.flac"]
    assert flac["play"]["mime"] == "audio/flac" and flac["play"]["unplayable"] is None
    assert "lossless: the sound doesn't change" in flac["play"]["stream"]
    assert by_name["mp3.mp3"]["play"]["mime"] == "audio/mpeg"
    assert by_name["clip.mp4"]["play"]["mime"] is None          # a video: its sound comes as FLAC
    assert "decodes it" in by_name["clip.mp4"]["play"]["stream"]
    dsf = by_name["dsd.dsf"]
    assert dsf["play"]["unplayable"] is None and dsf["play"]["mime"] is None
    assert "converts it to PCM (24-bit / 176.4 kHz)" in dsf["play"]["stream"]

    src = music / "Album" / "flac16.flac"
    r = c.get(f"/api/items/{flac['id']}/audio", headers={"Range": "bytes=100-199"})
    assert r.status_code == 206 and r.content == src.read_bytes()[100:200]
    assert r.headers["content-type"] == "audio/flac"
    assert c.get(f"/api/items/{flac['id']}/audio").content == src.read_bytes()

    def streamed(ident: str, codec: str = "pcm_s16le", **params) -> bytes:
        r = c.get(f"/api/items/{ident}/stream", params=params)
        assert r.status_code == 200 and r.headers["content-type"] == "audio/flac", r.text
        out = tmp_path / f"{ident}-{len(params)}.flac"
        out.write_bytes(r.content)
        return pcm(out, codec)

    whole = pcm(src)
    assert streamed(flac["id"]) == whole                          # lossless
    assert streamed(flac["id"], start=2) == whole[2 * 44100 * 4:]  # starts exactly 2 s in
    hires = music / "Album" / "flac24.flac"
    assert streamed(by_name["flac24.flac"]["id"], "pcm_s24le") == pcm(hires, "pcm_s24le")
    assert len(streamed(by_name["clip.mp4"]["id"])) > 0

    for kind in ("audio", "stream"):
        r = c.get(f"/api/items/{by_name['album.cue']['id']}/{kind}")
        assert r.status_code == 409 and r.json()["error"], kind
    r = c.get(f"/api/items/{dsf['id']}/audio")
    assert r.status_code == 409 and "Browsers can't play DSD as it is" in r.json()["error"]
    r = c.get(f"/api/items/{dsf['id']}/stream")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/flac"
    out = tmp_path / "dsd.flac"
    out.write_bytes(r.content)
    from tonearm.probe import probe
    st = probe(out).primary
    assert (st.sample_rate, st.bits) == (176400, 24)
    assert c.get(f"/api/items/{flac['id']}/stream", params={"start": "soon"}).status_code == 400
    assert c.get("/api/items/nope/audio").status_code == 404
    (music / "Album" / "mp3.mp3").unlink()
    r = c.get(f"/api/items/{by_name['mp3.mp3']['id']}/audio")
    assert r.status_code == 404 and "isn't there any more" in r.json()["error"]


def test_stream_stops_ffmpeg_when_the_browser_goes_away(server, music, monkeypatch):
    import subprocess

    import uvicorn
    app, lib, jobs = server
    started: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    def popen(*a, **k):
        p = real_popen(*a, **k)
        started.append(p)
        return p
    monkeypatch.setattr(subprocess, "Popen", popen)
    lib.add([str(music / "Live" / "album.wav")])
    wait_loaded(lib, 1)
    ident = lib.items()[0].extra["id"]
    sock = bind("127.0.0.1", 0)
    srv = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off", timeout_graceful_shutdown=1))
    th = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    th.start()
    while not srv.started:
        time.sleep(0.02)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", timeout=30) as c:
            with c.stream("GET", f"/api/items/{ident}/stream") as resp:
                assert resp.status_code == 200
                assert next(resp.iter_bytes()).startswith(b"fLaC")
        ffmpeg = [p for p in started if "flac" in p.args]
        assert len(ffmpeg) == 1
        end = time.monotonic() + 10
        while ffmpeg[0].poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        assert ffmpeg[0].poll() is not None, "FFmpeg kept running after the browser left"
    finally:
        srv.should_exit = True
        th.join(5)


def test_sacd_disc_tracks_in_the_browser(server, music, tmp_path):
    """A disc image is listed once, its album lists its tracks, and each track streams as FLAC (converted DSD)."""
    from conftest import dsd_bytes, write_sacd_iso
    app, lib, jobs = server
    discs = music / "Discs"
    discs.mkdir()
    write_sacd_iso(discs / "disc.iso", (0.4, 0.4), dst=True, payload=dsd_bytes(0.8))
    c = TestClient(app, base_url=LOCAL)
    files = c.get("/api/browse", params={"path": str(discs)}).json()["files"]
    assert [(f["name"], f["kind"]) for f in files] == [("disc.iso", "audio")]
    post(c, "/api/library/add", {"paths": [str(discs)]})
    wait_loaded(lib, 1)
    snap = c.get("/api/library").json()
    disc = next(i for i in snap["items"] if i["name"] == "disc.iso" and not i["part_of"])
    tracks = [i for i in snap["items"] if i["part_of"] == disc["id"]]
    assert [t["title"] for t in tracks] == ["Track 1 é", "Track 2 é"]
    assert [t["id"] for t in tracks] == [f"{disc['id']}:1", f"{disc['id']}:2"]
    album = next(a for a in snap["albums"] if a["title"] == "Test Disc")
    assert album["items"] == [t["id"] for t in tracks] and album["summary"].startswith("2 tracks")
    assert tracks[0]["play"]["mime"] is None and "converts it to PCM" in tracks[0]["play"]["stream"]
    r = c.get(f"/api/items/{tracks[1]['id']}/stream", params={"start": 0.2})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/flac"
    out = tmp_path / "track2.flac"
    out.write_bytes(r.content)
    from conftest import pcm
    from tonearm.probe import probe
    assert probe(out).primary.sample_rate == 176400
    assert len(pcm(out, "pcm_s32le")) / 8 / 176400 == pytest.approx(0.2, abs=0.02)     # from 0.2 s to the end
    assert c.get(f"/api/items/{tracks[0]['id']}/audio").status_code == 409
    assert c.get(f"/api/items/{disc['id']}:9/stream").status_code == 404
    from tonearm.server.jobmanager import media_items
    assert media_items([lib.get(disc["id"]), lib.get(tracks[0]["id"])]) == []     # the tools leave them alone
