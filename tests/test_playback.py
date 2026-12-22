"""Playback: the audio engine (in this process and as its own), the play queue, the command line.

The engine plays on Tonearm's test output (TONEARM_AUDIO_OUTPUT=null), which keeps every byte it is given, so the
tests can check that what reached the "sound card" is exactly the decoded file. One test does the same through real
PortAudio and ALSA, into a file, when this machine has them.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from conftest import ff, pcm, write_dsf
from tonearm.playback import Track, engine, item_unplayable, outputs, unplayable_reason
from tonearm.playback.outputs import CantPlay, Device, Opened, SourceInfo, StreamFormat
from tonearm.playback.queue import PlayQueue

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def null_output(monkeypatch):
    monkeypatch.setenv("TONEARM_AUDIO_OUTPUT", "null")


@pytest.fixture
def whole_files(monkeypatch):
    """Decode everything before the test output starts taking it, so a fast test output never runs dry."""
    monkeypatch.setattr(engine, "RING_SECONDS", 60.0)
    monkeypatch.setattr(engine, "PREBUFFER_SECONDS", 1000.0)


class Run:
    def __init__(self, tmp_path: Path, speed: float = 0.0, bitperfect: bool = True, volume: float = 1.0):
        self.events: list[dict] = []
        self.capture = tmp_path / "captured.raw"
        self.eng = engine.Engine(self.events.append)
        self.eng.cmd_config(bitperfect=bitperfect, volume=volume,
                            null={"speed": speed, "capture": str(self.capture)})

    def play(self, *paths: Path, start: float = 0.0, paused: bool = False) -> None:
        tracks = [Track(uid=p.stem, path=str(p)).to_json() for p in paths]
        self.eng.cmd_play(tracks[0], next=tracks[1] if len(tracks) > 1 else None, start=start, paused=paused)

    def wait(self, cond, timeout: float = 20.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.eng.tick()
            if cond():
                return
            time.sleep(0.01)
        raise AssertionError(f"timed out; events: {[e for e in self.events if e['type'] != 'position']}")

    def of(self, kind: str) -> list[dict]:
        return [e for e in self.events if e["type"] == kind]

    def ended(self) -> bool:
        return bool(self.of("ended"))

    def captured(self) -> bytes:
        self.eng.shutdown()
        return self.capture.read_bytes()


def played(captured: bytes, *expected: bytes) -> bool:
    """The expected audio, back to back, somewhere in what the output got (it adds silence while it waits)."""
    whole = b"".join(expected)
    i = captured.find(whole[:4096])
    return i >= 0 and captured[i:i + len(whole)] == whole


# --------------------------------------------------------------------------- what can't be played, in words


def test_unplayable_reasons_are_plain():
    assert unplayable_reason("flac") is None and unplayable_reason("mp3") is None
    assert unplayable_reason("dsd_lsbf_planar") is None and unplayable_reason("dst") is None
    assert unplayable_reason("eac3")[0] == "Dolby audio can't be played yet"
    assert unplayable_reason("truehd")[0] == "Dolby audio can't be played yet"
    assert unplayable_reason("dts")[0] == "DTS audio can't be played yet"
    assert unplayable_reason(None, kind="cue")[0] == "Cue sheets play through their album file"


def test_item_unplayable(media, tmp_path):
    from tonearm.library import FileItem, kind_of, load_item

    def item(path):
        return load_item(FileItem(path, kind_of(path)))

    assert item_unplayable(item(media["flac16"])) is None
    assert item_unplayable(item(media["cue"]))[0].startswith("Cue sheets")
    assert item_unplayable(item(write_dsf(tmp_path / "x.dsf"))) is None


# --------------------------------------------------------------------------- formats and words


def test_bitperfect_only_widens_samples():
    hi = SourceInfo("flac", 96000, 2, bits=24, lossless=True)
    cd = SourceInfo("flac", 44100, 2, bits=16, lossless=True)
    lossy = SourceInfo("mp3", 44100, 2)
    assert outputs.candidates(hi, True) == ["int24", "int32"]
    assert outputs.candidates(cd, True) == ["int16", "int24", "int32"]
    assert outputs.candidates(lossy, True)[0] == "float32"
    assert outputs.candidates(hi, False) == ["float32"]


def test_channel_plan():
    mono = SourceInfo("pcm_s16le", 44100, 1, bits=16, lossless=True)
    assert outputs.channel_plan(mono, 2, True) == (2, ["-af", "pan=stereo|c0=c0|c1=c0"], "")
    surround = SourceInfo("flac", 48000, 6, bits=24, lossless=True)
    assert outputs.channel_plan(surround, 8, True)[0] == 6
    n, filters, note = outputs.channel_plan(surround, 2, False)
    assert (n, filters, note) == (2, ["-ac", "2"], "Mixed down from 5.1 to stereo")
    with pytest.raises(CantPlay, match="6 channels and the device has 2"):
        outputs.channel_plan(surround, 2, True)


def _opened(**kw) -> Opened:
    dev = Device("Core Audio: DAC", "DAC", "Core Audio", 1, 2, 48000)
    base = dict(stream=None, fmt=StreamFormat(44100, 2, "float32"), device=dev, exclusive=False, device_rate=48000,
                notes=[])
    base.update(kw)
    return Opened(**base)


def test_signal_path_words():
    cd = SourceInfo("flac", 44100, 2, bits=16, lossless=True, name="FLAC")
    d = outputs.describe(cd, _opened(), bitperfect=False, volume=1.0)
    assert (d["level"], d["title"]) == ("warn", "Resampled to 48 kHz")
    d = outputs.describe(cd, _opened(device_rate=44100), bitperfect=False, volume=0.5)
    assert d["title"] == "Shared output" and "Volume is turned down in Tonearm" in d["notes"]
    d = outputs.describe(cd, _opened(fmt=StreamFormat(44100, 2, "int16"), exclusive=True, device_rate=44100),
                         bitperfect=True, volume=0.5)
    assert (d["level"], d["title"]) == ("ok", "Bit-perfect")
    assert d["detail"] == "FLAC 16-bit / 44.1 kHz to DAC, exclusive, untouched"
    d = outputs.describe(cd, _opened(fmt=StreamFormat(44100, 2, "int16"), device_rate=44100), bitperfect=True,
                         volume=1.0)
    assert any("Other apps can still play" in n for n in d["notes"])
    mp3 = SourceInfo("mp3", 44100, 2, bitrate=320000, name="MP3")
    d = outputs.describe(mp3, _opened(fmt=StreamFormat(44100, 2, "int24"), exclusive=True, device_rate=44100),
                         bitperfect=True, volume=1.0)
    assert d["title"] == "No resampling" and "decoded to 24-bit" in d["detail"]


# --------------------------------------------------------------------------- the engine


def test_bitperfect_flac_plays_exactly_gapless_and_verified(media, copy, tmp_path, null_output, whole_files):
    a = media["flac24"]
    b = copy(media["flac24"], "again.flac")
    run = Run(tmp_path)
    run.play(a, b)
    run.wait(run.ended)
    assert played(run.captured(), pcm(a, "pcm_s24le"), pcm(b, "pcm_s24le"))
    order = [(e["type"], e.get("track")) for e in run.events if e["type"] in ("track", "verified", "ended")]
    assert order == [("track", "flac24"), ("verified", "flac24"), ("track", "again"), ("verified", "again"),
                     ("ended", "again")]
    assert all(e["ok"] and e["dropouts"] == 0 for e in run.of("verified"))
    out = run.of("output")
    assert len(out) == 1 and out[0]["title"] == "Bit-perfect" and out[0]["format"] == "int24"
    assert out[0]["rate"] == 96000 and run.of("state")[-1]["state"] == "stopped"


def test_bitperfect_16_bit_and_mono(media, tmp_path, null_output, whole_files):
    mono = tmp_path / "mono.wav"
    ff("-i", str(media["wav16"]), "-ac", "1", "-c:a", "pcm_s16le", str(mono))
    run = Run(tmp_path)
    run.play(media["flac16"], mono)
    run.wait(run.ended)
    data = run.captured()
    m = pcm(mono)
    both = b"".join(m[i:i + 2] * 2 for i in range(0, len(m), 2))       # each sample on the left and the right
    assert played(data, pcm(media["flac16"]), both)
    assert [e["format"] for e in run.of("output")] == ["int16"]         # same format: one output, no gap


def test_shared_mode_sends_float_with_the_volume(media, tmp_path, null_output, whole_files):
    import numpy as np
    run = Run(tmp_path, bitperfect=False, volume=0.5)
    run.play(media["flac16"])
    run.wait(run.ended)
    out = run.of("output")[0]
    assert (out["format"], out["title"], out["bitperfect"]) == ("float32", "Shared output", False)
    got = np.frombuffer(run.captured(), dtype=np.float32)
    want = np.frombuffer(pcm(media["flac16"], "pcm_f32le"), dtype=np.float32) * np.float32(0.125)
    i = int(np.argmax(np.abs(got) > 0))
    assert np.allclose(got[i:i + len(want)], want, atol=1e-7)


def test_a_new_format_reopens_the_output(media, tmp_path, null_output, whole_files):
    run = Run(tmp_path)
    run.play(media["flac24"], media["mp3"])
    run.wait(run.ended)
    out = run.of("output")
    assert [o["rate"] for o in out] == [96000, 44100]
    assert out[1]["detail"].startswith("MP3 192 kbps / 44.1 kHz, decoded and sent untouched")
    assert [e["track"] for e in run.of("track")] == ["flac24", "mp3"]
    assert not run.of("error")


def test_files_it_cant_play_say_why(media, tmp_path, null_output):
    ac3 = tmp_path / "film.ac3"
    ff("-f", "lavfi", "-i", "sine=f=440:d=1", "-ac", "2", "-c:a", "ac3", str(ac3))
    cases = {ac3: "Dolby audio can't be played yet.",
             tmp_path / "gone.flac": "gone.flac isn't there any more. It may have been moved, renamed or deleted."}
    run = Run(tmp_path)
    for path, message in cases.items():
        run.events.clear()
        run.play(path)
        run.wait(lambda: run.of("error"))
        err = run.of("error")[0]
        assert (err["message"], err["kind"], err["track"]) == (message, "cantplay", path.stem)
        assert run.of("state")[-1]["state"] == "stopped"
    run.eng.shutdown()


def test_pause_seek_release_and_resume(media, tmp_path, null_output):
    run = Run(tmp_path, speed=2.0)
    run.play(media["wav16"])
    run.wait(lambda: run.eng.state == "playing" and run.eng._position() > 0.4)
    run.eng.cmd_pause()
    assert run.of("state")[-1]["state"] == "paused"
    held = run.eng._position()
    time.sleep(0.2)
    assert run.eng._position() == pytest.approx(held, abs=0.01)
    run.eng.cmd_seek(4.0)
    assert run.eng.state == "paused" and run.eng._position() == pytest.approx(4.0, abs=0.01)
    assert run.eng.cmd_release(paths=[str(tmp_path / "other.flac")]) == {"released": False}
    answer = run.eng.cmd_release(paths=[str(media["wav16"])])
    assert answer["released"] and answer["position"] == pytest.approx(4.0, abs=0.01)
    assert run.eng.out is None and run.of("state")[-1]["released"] is True
    run.eng.cmd_resume()
    run.wait(lambda: run.eng._position() > 4.3)
    assert len(run.of("track")) == 1                     # seeking and resuming aren't new tracks
    run.wait(run.ended)
    run.eng.cmd_stop()
    run.eng.shutdown()


def test_player_runs_the_engine_in_its_own_process(media, tmp_path, null_output):
    from tonearm.playback.client import Player
    events: list[dict] = []
    p = Player(events.append)
    try:
        p.configure(bitperfect=True, null={"speed": 8})
        assert p.release() is None                      # nothing playing: nothing to let go
        p.play(Track("a", str(media["flac16"])))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not any(e["type"] == "ended" for e in events):
            time.sleep(0.02)
        kinds = [e["type"] for e in events]
        assert "ready" in kinds and "ended" in kinds and "verified" in kinds
        pid = next(e["pid"] for e in events if e["type"] == "ready")
        assert pid != os.getpid()
        # If the audio process dies, the app hears about it once, and the next command starts a new one.
        events.clear()
        p.proc.kill()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not any(e["type"] == "error" for e in events):
            time.sleep(0.02)
        err = next(e for e in events if e["type"] == "error")
        assert err["kind"] == "engine" and "stopped unexpectedly" in err["message"]
        events.clear()
        p.play(Track("b", str(media["flac16"])), start=5.5)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not any(e["type"] == "ended" for e in events):
            time.sleep(0.02)
        assert any(e["type"] == "ready" for e in events) and any(e["type"] == "ended" for e in events)
        assert p.config["bitperfect"] is True
    finally:
        p.close()
    assert not p.running


def test_cli_play_and_devices(media, tmp_path, null_output, capsys):
    from tonearm.cli import main
    short = tmp_path / "short.flac"
    ff("-i", str(media["flac16"]), "-t", "0.4", "-c:a", "flac", str(short))
    assert main(["devices"]) == 0
    assert "Test output" in capsys.readouterr().out
    assert main(["play", str(short), "--bit-perfect"]) == 0
    out = capsys.readouterr().out
    assert "Bit-perfect: FLAC 16-bit / 44.1 kHz to Test output" in out
    assert "[1/1] short.flac" in out and "Verified: Every sample sent to the device matched" in out


# --------------------------------------------------------------------------- the queue


def test_queue_order_repeat_and_shuffle():
    q = PlayQueue(random.Random(4))
    q.replace(list("abcde"), start=1)
    assert q.current.item == "b" and q.following() == 2 and q.preceding() == 0
    q.jump(4)
    assert q.following() is None
    q.set_repeat("all")
    assert q.following() == 0
    q.set_repeat("one")
    assert q.following(auto=True) == 4 and q.following(auto=False) == 0
    q.set_repeat("off")
    q.jump(1)
    q.set_shuffle(True)
    assert q.current.item == "b" and [e.item for e in q.entries[:2]] == ["a", "b"]
    assert sorted(e.item for e in q.upcoming) == ["c", "d", "e"]
    q.set_shuffle(False)
    assert [e.item for e in q.entries] == list("abcde") and q.current.item == "b"


def test_queue_add_remove_and_move():
    q = PlayQueue()
    q.replace(["a", "b", "c"])
    q.add_next(["x"])
    q.add(["z"])
    assert [e.item for e in q.entries] == ["a", "x", "b", "c", "z"]
    q.move(q.entries[4].uid, 0)
    assert [e.item for e in q.entries] == ["z", "a", "x", "b", "c"] and q.current.item == "a"
    q.remove([q.current.uid])
    assert q.current.item == "x"
    q.remove([e.uid for e in q.entries if e.item in ("b", "c")])
    assert [e.item for e in q.entries] == ["z", "x"] and q.current.item == "x"
    q.remove([q.current.uid])
    assert q.current is None and q.following() == 0
    q.clear()
    assert len(q) == 0 and q.following() is None


# --------------------------------------------------------------------------- through real PortAudio


ALSA_SCRIPT = textwrap.dedent("""
    import dataclasses, json, sys, time
    from tonearm.playback import engine, outputs
    engine.RING_SECONDS, engine.PREBUFFER_SECONDS = 60.0, 1000.0     # an ALSA file device has no clock
    dev = next(d for d in outputs.list_devices() if d.name == "tonearm_capture")
    dev = dataclasses.replace(dev, hardware=True)                     # stands in for a hw: device
    engine.find_device = lambda device_id, refresh=False: (dev, True)
    events = []
    eng = engine.Engine(events.append)
    eng.cmd_config(bitperfect=sys.argv[3] == "1", volume=0.5)
    eng.cmd_play({"uid": "a", "path": sys.argv[1]}, next={"uid": "b", "path": sys.argv[2]})
    end = time.monotonic() + 30
    while time.monotonic() < end and not any(e["type"] == "ended" for e in events):
        eng.tick(); time.sleep(0.02)
    eng.shutdown()
    print(json.dumps([e for e in events if e["type"] != "position"]))
""")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses an ALSA file device")
@pytest.mark.parametrize("bitperfect", [True, False])
def test_real_portaudio_into_an_alsa_file(media, copy, tmp_path, bitperfect):
    try:
        import sounddevice
        sounddevice.query_hostapis()
    except (ImportError, OSError):
        pytest.skip("PortAudio or sounddevice isn't installed")
    capture = tmp_path / "alsa.raw"
    home = tmp_path / "home"
    home.mkdir()
    (home / ".asoundrc").write_text(
        'pcm.tonearm_capture {\n  type file\n  slave.pcm "null"\n'
        f'  file "{capture}"\n  format "raw"\n}}\n')
    b = copy(media["flac24"], "again.flac")
    env = dict(os.environ, HOME=str(home), PYTHONPATH=str(SRC))
    env.pop("TONEARM_AUDIO_OUTPUT", None)
    r = subprocess.run([sys.executable, "-c", ALSA_SCRIPT, str(media["flac24"]), str(b), "1" if bitperfect else "0"],
                       capture_output=True, text=True, env=env, timeout=120)
    if r.returncode != 0 and "StopIteration" in r.stderr:
        pytest.skip("ALSA's file plugin isn't available here")
    assert r.returncode == 0, r.stderr[-2000:]
    events = json.loads(r.stdout.strip().splitlines()[-1])
    assert [e["type"] for e in events if e["type"] in ("track", "ended")] == ["track", "track", "ended"]
    data = capture.read_bytes()
    if bitperfect:
        assert played(data, pcm(media["flac24"], "pcm_s24le"), pcm(b, "pcm_s24le"))
        assert [e["ok"] for e in events if e["type"] == "verified"] == [True, True]
    else:                                   # shared: float samples with Tonearm's volume (0.5 -> 0.125)
        import numpy as np
        got = np.frombuffer(data[:len(data) // 4 * 4], dtype=np.float32)
        want = np.frombuffer(pcm(media["flac24"], "pcm_f32le"), dtype=np.float32)[:50000] * np.float32(0.125)
        i = int(np.argmax(np.abs(got) > 0))
        assert np.allclose(got[i:i + len(want)], want, atol=1e-7)


# --------------------------------------------------------------------------- the desktop player


@pytest.fixture
def desktop(null_output, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        pytest.skip("PySide6 not installed")
    app = QApplication.instance() or QApplication([])
    from tonearm.desktop import theme
    from tonearm.desktop.app import MainWindow
    theme.apply(app, "teal")
    w = MainWindow()
    w.show()

    def pump(sec=0.05):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def until(cond, limit=20.0):
        end = time.time() + limit
        while time.time() < end:
            pump()
            if cond():
                return
        raise AssertionError("timed out")

    w.pump, w.until = pump, until
    yield w
    w.playback.shutdown()
    w.close()
    pump(0.2)


def test_desktop_plays_an_album_and_lets_go_of_files_it_writes(desktop, media, copy, tmp_path):
    w = desktop
    a = copy(media["flac16"], "01 First.flac", folder="Album")
    b = copy(media["flac24"], "02 Second.flac", folder="Album")
    dsf = write_dsf(tmp_path / "Album" / "03 Third.dsf")
    from tonearm.tags import update_tags
    for i, path in enumerate((a, b), 1):
        update_tags(path, {"album": "Test Album", "artist": "Tester", "title": f"Track {i}", "tracknumber": str(i)})
    w.add_paths([str(tmp_path / "Album")])
    w.until(lambda: len(w.model.items) == 3 and all(i.loaded for i in w.model.items) and w.albums)
    w.pump(0.5)
    album = next(al for al in w.albums if any(i.path == a for i in al.items))
    w.open_album(album)
    w.album_page.btn_play.click()
    pb = w.playback
    assert [e.item.path.name for e in pb.queue.entries] == ["01 First.flac", "02 Second.flac"]
    dsd_item = next(i for i in w.model.items if i.path == dsf)
    assert pb.playable([dsd_item, album.items[0]]) == ([dsd_item, album.items[0]], {})
    w.until(lambda: pb.state == "playing" and pb.position > 0.3)
    assert w.player_bar.isVisible() and w.player_bar.title.text() == "Track 1"
    assert pb.output["title"] == "Shared output"
    assert w.album_page.btn_play.toolTip() == "Pause"

    # Saving tags on the playing file: the player lets go of it, then carries on where it was.
    calls = []
    real = pb.player.release
    pb.player.release = lambda paths=None, timeout=3.0: calls.append(paths) or real(paths, timeout)
    before = pb.position
    item = next(i for i in album.items if i.path == a)
    w.write_tags([(item, {"title": "Renamed track"})])
    w.until(lambda: not w.busy and pb.state == "playing")
    assert calls and str(a) in calls[0]
    assert pb.position >= before - 0.3
    from tonearm.tags import read_tags
    assert read_tags(a).get("title") == "Renamed track"

    # Next, the queue panel, bit-perfect from the menu, pause.
    pb.next()
    w.until(lambda: pb.current is not None and pb.current.path == b and pb.state == "playing")
    w.set_queue_visible(True)
    assert w.queue_panel.isVisible() and not w.inspector.isVisible()
    w.act_bitperfect.trigger()
    w.until(lambda: pb.output and pb.output["title"] == "Bit-perfect")
    assert not w.player_bar.vol.isEnabled()
    pb.toggle()
    w.until(lambda: pb.state == "paused")
    assert w.settings.play_bitperfect is True
    pb.clear()
    w.pump(0.2)
    assert not w.player_bar.isVisible() and not w.queue_panel.isVisible()
    assert dsf.exists()


def test_desktop_plays_an_sacd_disc_track_by_track(desktop, tmp_path):
    from conftest import write_sacd_iso
    w = desktop
    folder = tmp_path / "Discs"
    folder.mkdir()
    iso = write_sacd_iso(folder / "disc.iso", (0.6, 0.6))
    w.add_paths([str(folder)])
    w.until(lambda: len(w.model.items) == 1 and w.model.items[0].loaded and w.albums)
    w.pump(0.3)
    album = w.albums[0]
    assert album.title == "Test Disc" and album.summary().startswith("2 tracks")
    w.open_album(album)
    page = w.album_page
    assert [it.title for it in page.tracks.model_.items] == ["Track 1 é", "Track 2 é"]
    assert not page.btn_convert.isVisible() and not page.btn_edit.isVisible()
    page.btn_play.click()
    pb = w.playback
    assert [e.item.title for e in pb.queue.entries] == ["Track 1 é", "Track 2 é"]
    assert all(e.item.path == iso for e in pb.queue.entries)
    w.until(lambda: pb.state == "playing" and pb.output is not None)
    assert pb.output["title"] == "DSD to PCM 176.4 kHz" and pb.output["source"] == "SACD DSD64"
    assert page._album_playing()
    w.until(lambda: pb.current is pb.queue.entries[1].item, limit=20)

    # The other tools say they can't read disc images yet, instead of failing on them.
    said = []
    w.notify = lambda text, level="info": said.append(text)
    assert w.open_convert(list(page.tracks.model_.items)) is None
    assert said == ["Tonearm plays SACD disc images, but can't convert them yet."]

    # DoP: a switch in the output menu, for bit-perfect mode.
    from tonearm.desktop.player import output_menu
    pb.set_bitperfect(True)
    dop = next(a for a in output_menu(pb, w).actions() if a.text() == "Send DSD as DoP")
    assert dop.isEnabled() and not dop.isChecked()
    dop.trigger()
    assert w.settings.play_dop is True and pb.player.config["dop"] is True
    pb.clear()


@pytest.mark.skipif(sys.platform != "darwin", reason="the Mac's media keys")
def test_mac_media_keys_drive_the_player_and_fill_now_playing(desktop, media, copy, tmp_path):
    from ctypes import c_char_p, c_long, c_ulong, c_void_p
    from tonearm.desktop import mediakeys
    w = desktop
    assert w.media_keys.rt is None                 # offscreen: the Mac running the tests keeps its keys
    for i in (1, 2):
        path = copy(media["flac16"], f"0{i} T.flac", folder="Album")
        from tonearm.tags import update_tags
        update_tags(path, {"album": "Keys", "artist": "Tester", "title": f"Track {i}", "tracknumber": str(i)})
    w.add_paths([str(tmp_path / "Album")])
    w.until(lambda: len(w.model.items) == 2 and all(i.loaded for i in w.model.items) and w.albums)
    pb = w.playback
    keys = mediakeys.MediaKeys(pb, enabled=True)
    try:
        rt = keys.rt
        assert rt is not None
        press = lambda command: rt.send(c_long, rt.target, command + ":", None, argtypes=(c_void_p,))  # noqa: E731
        assert press("toggle") == 110                # nothing queued: macOS hears there's nothing to play
        pb.play(sorted(w.model.items, key=lambda i: i.path.name))
        w.until(lambda: pb.state == "playing")
        center = rt.send(c_void_p, rt.cls("MPNowPlayingInfoCenter"), "defaultCenter")
        info = rt.send(c_void_p, center, "nowPlayingInfo")
        title = rt.send(c_void_p, info, "objectForKey:", rt.const("MPMediaItemPropertyTitle"), argtypes=(c_void_p,))
        assert rt.send(c_char_p, title, "UTF8String") == b"Track 1"
        assert rt.send(c_ulong, center, "playbackState") == 1
        # the commands macOS sends for F8, F9 and F7, through the Objective-C methods it calls
        assert press("toggle") == 0
        w.until(lambda: pb.state == "paused")
        assert rt.send(c_ulong, center, "playbackState") == 2
        press("play")
        w.until(lambda: pb.state == "playing")
        press("next")
        w.until(lambda: pb.current.title == "Track 2")
        press("previous")
        w.until(lambda: pb.current.title == "Track 1")
        press("pause")
        w.until(lambda: pb.state == "paused")
    finally:
        keys.close()
