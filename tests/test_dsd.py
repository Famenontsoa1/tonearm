"""DSD playback: SACD disc images (plain DSD and DST), DSF and DFF files, converted to PCM or sent as DoP.

The disc images and files are made here (conftest.write_sacd_iso, write_dsf_payload, write_dff) from a known DSD
signal, so the tests can check that what reached the test output is exactly FFmpeg's conversion of those bits, or,
for DoP, the bits themselves with the markers a DAC looks for.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

from conftest import FFMPEG, dsd_bytes, write_dff, write_dsf_payload, write_sacd_iso
from tonearm import sacd
from tonearm.playback import Track, dsd, engine, outputs
from tonearm.playback.outputs import CantPlay, Device, Opened, SourceInfo, StreamFormat

pytestmark = pytest.mark.skipif(FFMPEG is None, reason="FFmpeg is required for these tests")

SECONDS = (0.6, 0.4)                      # two tracks


@pytest.fixture(scope="module")
def payload() -> bytes:
    return dsd_bytes(sum(SECONDS))


@pytest.fixture
def null_output(monkeypatch):
    monkeypatch.setenv("TONEARM_AUDIO_OUTPUT", "null")


@pytest.fixture
def whole_files(monkeypatch):
    monkeypatch.setattr(engine, "RING_SECONDS", 60.0)
    monkeypatch.setattr(engine, "PREBUFFER_SECONDS", 1000.0)


def to_pcm(raw: bytes, rate: int = 176400, channels: int = 2) -> bytes:
    """FFmpeg's conversion of plain DSD64 bytes (interleaved, MSB first) to float PCM: what playback should send."""
    return subprocess.run([FFMPEG, "-hide_banner", "-v", "error", "-f", "u8", "-ar", "352800", "-ac", str(channels),
                           "-c:a", "dsd_msbf", "-i", "pipe:0", "-ar", str(rate), "-c:a", "pcm_f32le", "-f", "f32le",
                           "-"], input=raw, capture_output=True, check=True).stdout


def track_bytes(payload: bytes, first: float, seconds: float, channels: int = 2) -> bytes:
    fb = 4704 * channels
    a = int(round(first * 75))
    return payload[a * fb:(a + int(round(seconds * 75))) * fb]


class Run:
    def __init__(self, tmp_path: Path, bitperfect: bool = True, dop: bool = False, volume: float = 1.0):
        self.events: list[dict] = []
        self.capture = tmp_path / "captured.raw"
        self.capture.unlink(missing_ok=True)
        self.eng = engine.Engine(self.events.append)
        self.eng.cmd_config(bitperfect=bitperfect, dop=dop, volume=volume,
                            null={"speed": 0, "capture": str(self.capture)})

    def play(self, *tracks: Track, start: float = 0.0) -> None:
        tj = [t.to_json() for t in tracks]
        self.eng.cmd_play(tj[0], next=tj[1] if len(tj) > 1 else None, start=start)

    def wait(self, timeout: float = 30.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.eng.tick()
            if self.of("ended") or self.of("error"):
                return
            time.sleep(0.01)
        raise AssertionError(f"timed out; events: {[e for e in self.events if e['type'] != 'position']}")

    def of(self, kind: str) -> list[dict]:
        return [e for e in self.events if e["type"] == kind]

    def captured(self) -> bytes:
        self.eng.shutdown()
        return self.capture.read_bytes()


def played(captured: bytes, *expected: bytes) -> bool:
    whole = b"".join(expected)
    i = captured.find(whole[:4096])
    return i >= 0 and captured[i:i + len(whole)] == whole


def dop_frames(captured: bytes, channels: int = 2, width: int = 3) -> np.ndarray:
    return np.frombuffer(captured[:len(captured) // (channels * width) * channels * width],
                         dtype=np.uint8).reshape(-1, channels, width)


def dop_bits(frames: np.ndarray) -> bytes:
    """The DSD bytes a DoP stream carries (older byte, then newer), interleaved by channel."""
    o = frames.shape[2] - 3
    older, newer = frames[:, :, o + 1], frames[:, :, o]
    return np.stack([older, newer], axis=1).reshape(-1, frames.shape[1]).tobytes()


def sacd_tracks(path: Path) -> list[Track]:
    return [Track(f"t{n}", str(path), sacd_track=n) for n in (1, 2)]


# --------------------------------------------------------------------------- reading a disc image


def test_sacd_disc_text_areas_and_tracks(tmp_path, payload):
    iso = write_sacd_iso(tmp_path / "disc.iso", SECONDS, payload=payload, title="Les Noces", artist="Ensemble Été")
    assert sacd.is_sacd(iso) and not sacd.is_sacd(tmp_path / "missing.iso")
    disc = sacd.read_disc(iso)
    assert (disc.title, disc.artist, disc.date, disc.catalog) == ("Les Noces", "Ensemble Été", "2026-12-08",
                                                                   "TONEARM-0001")
    area = disc.area()
    assert (area.kind, area.channels, area.dst, area.dsd_rate) == ("stereo", 2, False, 2822400)
    t1, t2 = area.tracks
    assert (t1.number, t1.start, t1.frames, t1.title, t1.performer, t1.isrc) == (
        1, 0, 45, "Track 1 é", "Soloist 1", "XXTON2600001")
    assert (t2.start, t2.frames) == (45, 30) and t2.duration == pytest.approx(0.4)
    reader = sacd.FrameReader(iso, area)
    frames = list(reader.frames(0))
    assert [t for t, _ in frames] == list(range(75)) and {len(f) for _, f in frames} == {9408}
    assert b"".join(f for _, f in frames) == payload[:75 * 9408]
    # Starting part-way finds the right frame (a binary search over the sectors' time codes).
    later = list(reader.track_frames(t2, 0.2))
    assert [t for t, _ in later] == list(range(60, 75))
    assert later[0][1] == payload[60 * 9408:61 * 9408]

    dst = sacd.read_disc(write_sacd_iso(tmp_path / "dst.iso", SECONDS, dst=True, payload=payload))
    assert dst.area().dst
    multi = sacd.read_disc(write_sacd_iso(tmp_path / "mch.iso", (0.2,), channels=6, multichannel=True))
    assert multi.area().kind == "multichannel" and multi.area().channels == 6     # no stereo area: this one

    not_sacd = tmp_path / "data.iso"
    not_sacd.write_bytes(bytes(2048 * 600))
    with pytest.raises(sacd.NotSacd, match="isn't an SACD disc image"):
        sacd.read_disc(not_sacd)


@pytest.mark.parametrize("dst", [True, "compressed"])
def test_nut_stream_carries_dst_frames(tmp_path, payload, dst):
    """FFmpeg's DST decoder, fed through the NUT pipe, gives the same PCM as the plain DSD the frames hold."""
    iso = write_sacd_iso(tmp_path / "dst.iso", SECONDS, dst=dst, payload=payload)
    src = dsd.open_source(iso, track_number=2)
    args, feed = dsd.ffmpeg_input(src, 0.0)
    assert args[:4] == ["-f", "nut", "-c:a", "dst"]
    out = subprocess.run([FFMPEG, "-hide_banner", "-v", "error", *args, "-ar", "176400", "-c:a", "pcm_f32le", "-f",
                          "f32le", "-"], input=b"".join(feed), capture_output=True, check=True).stdout
    assert out == to_pcm(track_bytes(payload, 0.6, 0.4))


# --------------------------------------------------------------------------- converted to PCM


def test_compressed_surround_dst(tmp_path):
    raw = dsd_bytes(0.1, channels=6)
    raw = raw[:len(raw) // (4704 * 6) * 4704 * 6]
    iso = write_sacd_iso(tmp_path / "mch.iso", (len(raw) / (4704 * 6) / 75,), channels=6, multichannel=True,
                         dst="compressed", payload=raw)
    src = dsd.open_source(iso, track_number=1)
    frames = [f for _, f in sacd.FrameReader(iso, src.area).track_frames(src.track)]
    assert src.dst and src.channels == 6 and max(map(len, frames)) < 4704 * 6 * 0.8       # they did get smaller
    args, feed = dsd.ffmpeg_input(src)
    out = subprocess.run([FFMPEG, "-hide_banner", "-v", "error", *args, "-ar", "176400", "-c:a", "pcm_f32le", "-f",
                          "f32le", "-"], input=b"".join(feed), capture_output=True, check=True).stdout
    assert out == to_pcm(raw, channels=6)


@pytest.mark.parametrize("dst", [False, True, "compressed"])
def test_sacd_converted_to_pcm_gapless(tmp_path, payload, null_output, whole_files, dst):
    iso = write_sacd_iso(tmp_path / "disc.iso", SECONDS, dst=dst, payload=payload)
    run = Run(tmp_path)
    run.play(*sacd_tracks(iso))
    run.wait()
    assert not run.of("error")
    # Exactly what converting the disc in one piece gives: no click where one track runs into the next.
    assert played(run.captured(), to_pcm(track_bytes(payload, 0, 1.0)))
    out = run.of("output")
    assert len(out) == 1                                       # the second track follows in the same stream
    o = out[0]
    assert (o["title"], o["rate"], o["format"], o["dsd"], o["dop"]) == ("DSD to PCM 176.4 kHz", 176400,
                                                                         "float32", True, False)
    assert o["source"] == ("SACD DSD64, DST" if dst else "SACD DSD64")
    assert any("6 dB below" in n for n in o["notes"])
    assert [e["track"] for e in run.of("track")] == ["t1", "t2"]


def test_sacd_seeking(tmp_path, payload, null_output, whole_files):
    iso = write_sacd_iso(tmp_path / "disc.iso", SECONDS, payload=payload)
    run = Run(tmp_path, bitperfect=False)
    run.play(sacd_tracks(iso)[1], start=0.2)
    run.wait()
    whole = to_pcm(track_bytes(payload, 0, 1.0))
    assert played(run.captured(), whole[int(0.8 * 176400) * 8:])       # the last 0.2 s, as in the whole disc
    assert run.of("track")[0]["position"] == pytest.approx(0.2)


@pytest.mark.parametrize("kind", ["dsf", "dff"])
@pytest.mark.parametrize("cut", [40 * 4704, 40 * 4704 + 1000])      # also when a file doesn't end on 1/75 s
def test_dsd_files_run_into_each_other(tmp_path, payload, null_output, whole_files, kind, cut):
    """An album ripped to one DSF or DFF file per track, where the music carries on across the tracks."""
    write = write_dsf_payload if kind == "dsf" else write_dff
    raw = payload[:60 * 9408]
    one, two = write(tmp_path / f"1.{kind}", raw[:cut * 2]), write(tmp_path / f"2.{kind}", raw[cut * 2:])
    run = Run(tmp_path)
    run.play(Track("a", str(one)), Track("b", str(two)))
    run.wait()
    assert not run.of("error") and len(run.of("output")) == 1
    assert [e["track"] for e in run.of("track")] == ["a", "b"]
    assert played(run.captured(), to_pcm(raw))


def test_dsd_files_that_dont_match_are_left_alone(tmp_path, payload):
    """Only DSD of the same kind goes into a neighbour's conversion, and an unreadable neighbour doesn't matter."""
    raw = payload[:20 * 9408]
    a, b = dsd.open_source(write_dff(tmp_path / "a.dff", raw)), dsd.open_source(write_dff(tmp_path / "b.dff", raw))
    feed = dsd.PcmFeed(a, 0.0, before=b, after=lambda: b)
    assert b"".join(feed.chunks) == raw[-9408:] + raw + raw[:9408] and feed.span(176400) == (2352, 20 * 2352)
    b.rate *= 2
    feed = dsd.PcmFeed(a, 0.0, before=b, after=lambda: b)
    assert b"".join(feed.chunks) == raw and feed.span(88200) == (0, 20 * 1176)
    b.rate = a.rate
    Path(b.path).unlink()
    feed = dsd.PcmFeed(a, 0.0, before=b, after=lambda: b)
    assert b"".join(feed.chunks) == raw and feed.lead == 0


def test_dsf_and_dff_play_converted(tmp_path, payload, null_output, whole_files):
    raw = payload[:int(0.5 * 75) * 9408]
    for path in (write_dsf_payload(tmp_path / "a.dsf", raw), write_dff(tmp_path / "a.dff", raw)):
        run = Run(tmp_path, bitperfect=True)
        run.play(Track(path.stem + path.suffix, str(path)))
        run.wait()
        out = run.of("output")[0]
        assert out["title"] == "DSD to PCM 176.4 kHz" and out["source"].endswith("DSD64")
        assert out["source"].startswith(path.suffix[1:].upper())
        want = np.frombuffer(to_pcm(raw), dtype=np.float32)
        got = np.frombuffer(run.captured(), dtype=np.float32)
        i = int(np.argmax(np.abs(got) > 0))
        assert np.allclose(got[i:i + len(want) - 512], want[:len(want) - 512], atol=1e-6), path.name


# --------------------------------------------------------------------------- DoP


def check_dop(captured: bytes, *expected: bytes, channels: int = 2) -> None:
    frames = dop_frames(captured, channels)
    marks = frames[:, :, 2]
    assert set(np.unique(marks)) <= {0x05, 0xFA}
    assert np.all(marks[1:, 0] != marks[:-1, 0]) and np.all(marks == marks[:, :1])     # alternating, every frame
    bits = dop_bits(frames)
    whole = b"".join(expected)
    i = bits.find(whole[:4096])
    assert i >= 0 and bits[i:i + len(whole)] == whole
    assert np.all(frames[:4, :, :2] == 0x69)                    # waiting for the audio: DoP silence, not zeros


def test_sacd_as_dop_untouched(tmp_path, payload, null_output, whole_files):
    iso = write_sacd_iso(tmp_path / "disc.iso", SECONDS, payload=payload)
    run = Run(tmp_path, dop=True)
    run.play(*sacd_tracks(iso))
    run.wait()
    check_dop(run.captured(), payload[:75 * 9408])
    out = run.of("output")
    assert len(out) == 1 and (out[0]["title"], out[0]["format"], out[0]["rate"], out[0]["dop"]) == (
        "DoP, DSD64 untouched", "int24", 176400, True)
    assert any("must understand DoP" in n for n in out[0]["notes"])


def test_dsf_and_dff_as_dop(tmp_path, payload, null_output, whole_files):
    raw = payload[:30 * 9408]
    for path in (write_dsf_payload(tmp_path / "b.dsf", raw), write_dff(tmp_path / "b.dff", raw)):
        run = Run(tmp_path, dop=True)
        run.play(Track("x", str(path)))
        run.wait()
        assert run.of("output")[0]["title"] == "DoP, DSD64 untouched"
        check_dop(run.captured(), raw)


def test_dop_needs_bit_perfect_and_plain_dsd(tmp_path, payload, null_output, whole_files):
    iso = write_sacd_iso(tmp_path / "dst.iso", (0.3,), dst=True, payload=payload)
    run = Run(tmp_path, dop=True)
    run.play(sacd_tracks(iso)[0])
    run.wait()
    out = run.of("output")[0]
    assert out["title"] == "DSD to PCM 176.4 kHz"
    assert any("DST-compressed" in n and "can't go out as DoP" in n for n in out["notes"])
    run.eng.shutdown()
    plain = write_sacd_iso(tmp_path / "plain.iso", (0.3,), payload=payload)
    run = Run(tmp_path, bitperfect=False, dop=True)             # shared mode: never DoP
    run.play(sacd_tracks(plain)[0])
    run.wait()
    assert run.of("output")[0]["title"] == "DSD to PCM 176.4 kHz"
    run.eng.shutdown()


def test_a_device_that_refuses_dop_gets_pcm(tmp_path, payload, null_output, whole_files, monkeypatch):
    real = engine.open_stream
    tried = []

    def picky(device, info, *a, **k):
        tried.append((info.dop, info.rate))
        if info.dop or info.rate > 88200:
            raise CantPlay(f"{device.name} can't play {outputs.khz(info.rate)}, so this file can't be played "
                           "bit-perfect on it. Turn off bit-perfect mode to hear it converted.")
        return real(device, info, *a, **k)

    monkeypatch.setattr(engine, "open_stream", picky)
    iso = write_sacd_iso(tmp_path / "disc.iso", SECONDS, payload=payload)
    run = Run(tmp_path, dop=True)
    run.play(*sacd_tracks(iso))
    run.wait()
    assert tried == [(True, 176400), (False, 176400), (False, 88200)]      # once: the second track follows on
    out = run.of("output")
    assert len(out) == 1 and out[0]["title"] == "DSD to PCM 88.2 kHz" and out[0]["level"] == "warn"
    assert any(n.endswith("converted to PCM (Test output can't play 176.4 kHz)") for n in out[0]["notes"])
    assert played(run.captured(), to_pcm(track_bytes(payload, 0, 1.0), 88200))


def test_dop_packing_and_markers():
    a = np.array([[0x11, 0x21], [0x12, 0x22], [0x13, 0x23]], dtype=np.uint8)
    p = dsd.DopPacker(2, 2, "int24")
    first = p.pack(a)                                           # an odd byte waits for the next one
    assert first == bytes([0x12, 0x11, 0x05, 0x22, 0x21, 0x05])
    assert p.pack(np.array([[0x14, 0x24]], dtype=np.uint8)) == bytes([0x14, 0x13, 0x05, 0x24, 0x23, 0x05])
    mono = dsd.DopPacker(1, 2, "int32").pack(np.array([[0xAA], [0xBB]], dtype=np.uint8))
    assert mono == bytes([0, 0xBB, 0xAA, 0x05] * 2)
    st = dsd.DopStamper(2, "int24")
    buf = bytearray(6 * 3)
    st.silence(buf, 0, 18)
    st.stamp(buf, 3)
    assert buf == bytes([0x69, 0x69, 0x05] * 2 + [0x69, 0x69, 0xFA] * 2 + [0x69, 0x69, 0x05] * 2)
    st.stamp(buf, 1)                                            # the next buffer carries on where this one stopped
    assert buf[2] == 0xFA


def test_dsd_words():
    dev = Device("Core Audio: DAC", "DAC", "Core Audio", 1, 2, 48000)

    def opened(fmt, **kw):
        base = dict(stream=None, fmt=fmt, device=dev, exclusive=True, device_rate=fmt.rate, notes=[])
        base.update(kw)
        return Opened(**base)

    sacd_info = SourceInfo("dsd_msbf", 176400, 2, name="SACD", dsd_rate=2822400, alt_rates=(88200, 44100))
    d = outputs.describe(sacd_info, opened(StreamFormat(176400, 2, "int24", True)), bitperfect=True, volume=1.0)
    assert (d["level"], d["title"]) == ("ok", "DoP, DSD64 untouched")
    assert d["detail"] == "SACD DSD64 to DAC as DoP, exclusive: the DAC gets the DSD bits as they are"
    d = outputs.describe(sacd_info, opened(StreamFormat(176400, 2, "float32")), bitperfect=True, volume=1.0)
    assert (d["level"], d["title"]) == ("idle", "DSD to PCM 176.4 kHz")
    assert any("turn on DoP" in n for n in d["notes"])
    d = outputs.describe(sacd_info, opened(StreamFormat(176400, 2, "float32"), device_rate=48000, exclusive=False),
                         bitperfect=False, volume=0.5)
    assert (d["level"], d["title"]) == ("warn", "Resampled to 48 kHz")
    assert d["notes"][0] == "Volume is turned down in Tonearm"
    assert outputs.candidates(SourceInfo("dsd", 176400, 2, dop=True, dsd_rate=2822400), True) == ["int24", "int32"]
    with pytest.raises(CantPlay, match="can't go out as DoP"):
        outputs.channel_plan(SourceInfo("dsd", 176400, 6, dop=True, dsd_rate=2822400), 2, True)


# --------------------------------------------------------------------------- the library, the CLI


def test_library_lists_a_disc_with_its_tracks(tmp_path, payload):
    from tonearm.library import (FileItem, expand_sacd, group_albums, is_sacd_item, kind_of, load_item,
                                 sacd_tracks as tracks_of, short_quality)
    from tonearm.playback import item_unplayable, make_track
    from tonearm.scan import expand
    folder = tmp_path / "Discs"
    folder.mkdir()
    iso = write_sacd_iso(folder / "disc.iso", SECONDS, payload=payload)
    (folder / "linux.iso").write_bytes(bytes(2048 * 520))     # not an SACD: never listed
    assert expand([folder]) == []
    assert expand([folder], sacd=True) == [iso]
    assert kind_of(iso) == "audio" and kind_of(folder / "linux.iso") is None
    it = load_item(FileItem(iso, "audio"))
    assert (it.format, it.quality, it.tracks, it.taggable) == ("SACD", "DSD64, stereo", 2, False)
    assert (it.tag("album"), it.tag("albumartist"), it.duration) == ("Test Disc", "Test Ensemble", pytest.approx(1.0))
    assert item_unplayable(it) is None and short_quality(it) == "DSD64"
    tracks = tracks_of(it)
    assert tracks_of(it) is tracks                                 # made once: the queue and pages share them
    assert [t.title for t in tracks] == ["Track 1 é", "Track 2 é"] and tracks[1].artist == "Soloist 2"
    assert all(is_sacd_item(t) for t in tracks) and tracks[0].tags.track_int() == 1
    t = make_track(tracks[1], "u")
    assert (t.path, t.sacd_track, t.sacd_area, t.duration) == (str(iso), 2, "stereo", pytest.approx(0.4))
    album, = group_albums([it])
    assert album.summary().startswith("2 tracks") and album.badge() == "DSD"
    assert expand_sacd(album.items) == tracks


def test_cli_plays_a_disc_as_dop(tmp_path, payload, null_output, capsys):
    from tonearm.cli import main
    iso = write_sacd_iso(tmp_path / "disc.iso", (0.2, 0.2), payload=payload)
    assert main(["play", str(iso), "--bit-perfect", "--dop"]) == 0
    out = capsys.readouterr().out
    assert "DoP, DSD64 untouched: SACD DSD64 to Test output" in out
    assert "[1/2] disc.iso, track 1: Track 1 é" in out and "[2/2] disc.iso, track 2: Track 2 é" in out
    assert main(["play", str(iso), "--shared"]) == 0
    assert "DSD to PCM 176.4 kHz" in capsys.readouterr().out
