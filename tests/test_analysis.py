import subprocess

import numpy as np
import pytest
from conftest import FFMPEG, ff, write_dsf

from tonearm import loudness as L, tags as T
from tonearm.spectrum import analyze_authenticity, spectrogram_png
from tonearm.verify import check_integrity


@pytest.fixture(scope="module")
def suspects(tmp_path_factory):
    d = tmp_path_factory.mktemp("suspects")
    ff("-f", "lavfi", "-i", "anoisesrc=d=20:c=white:r=44100:a=0.2", "-ac", "2", "-c:a", "flac", "-sample_fmt", "s16",
       str(d / "genuine.flac"))
    ff("-i", str(d / "genuine.flac"), "-c:a", "libmp3lame", "-b:a", "128k", str(d / "m.mp3"))
    ff("-i", str(d / "m.mp3"), "-c:a", "flac", "-sample_fmt", "s16", str(d / "fake.flac"))
    ff("-i", str(d / "genuine.flac"), "-af", "aresample=96000", "-c:a", "flac", "-sample_fmt", "s32",
       "-bits_per_raw_sample", "24", str(d / "up.flac"))
    ff("-i", str(d / "genuine.flac"), "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
       str(d / "padded.flac"))
    ff("-i", str(d / "m.mp3"), "-c:a", "libmp3lame", "-b:a", "320k", str(d / "transcoded320.mp3"))
    return d


def test_authenticity_verdicts(suspects):
    assert analyze_authenticity(suspects / "genuine.flac").verdict == "genuine"
    fake = analyze_authenticity(suspects / "fake.flac")
    assert fake.verdict == "suspect" and 16000 < fake.cutoff_hz < 17600
    assert analyze_authenticity(suspects / "up.flac").verdict == "upsampled"
    padded = analyze_authenticity(suspects / "padded.flac")
    assert padded.verdict == "padded" and padded.used_bits == 16
    assert analyze_authenticity(suspects / "transcoded320.mp3").verdict == "suspect"


def test_quality_check_treats_dsd_as_dsd_not_lossy(tmp_path):
    a = analyze_authenticity(write_dsf(tmp_path / "x.dsf"))
    assert a.verdict == "dsd" and a.short() == "DSD: check doesn't apply"
    assert a.messages[0].startswith("DSD64 file.") and not a.messages[0].startswith("Lossy")


def test_old_lossy_verdict_for_dsd_is_forgotten(tmp_path):
    from tonearm.library import ChecksCache, FileItem, load_item
    dsf = write_dsf(tmp_path / "x.dsf")
    cache = ChecksCache()
    old = FileItem(dsf, "audio")
    old.checks = {"auth": {"verdict": "lossy", "short": "Lossy file, no issues found", "messages": []}}
    cache.put(old)
    assert "auth" not in load_item(FileItem(dsf, "audio"), cache).checks


def test_spectrogram_png(suspects, tmp_path):
    out = spectrogram_png(suspects / "fake.flac", tmp_path / "s.png", width=400, height=200)
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_long_files_are_drawn_from_faded_slices(suspects, tmp_path, monkeypatch, capsys):
    QtGui = pytest.importorskip("PySide6.QtGui")
    from tonearm import spectrum as S
    from tonearm.cli import main
    monkeypatch.setattr(S, "SPECTROGRAM_SAMPLES", 600_000)          # the 20 s test file has 882,000 samples
    assert S.spectrogram_slices(20.0, 44100, 100) == (4410, 2) and S.spectrogram_slices(10.0, 44100, 100) is None
    out = spectrogram_png(suspects / "fake.flac", tmp_path / "s.png", width=100, height=200)
    img = QtGui.QImage(str(out)).convertToFormat(QtGui.QImage.Format_RGB32)
    assert (img.width(), img.height()) == (100, 200)                  # no axes: their time labels would be wrong
    rgb = np.frombuffer(img.constBits(), np.uint8).reshape(200, img.bytesPerLine())[:, :400].reshape(200, 100, 4)
    level = rgb[:, :, :3].astype(int).sum(axis=2)
    # above the MP3's 16 kHz cutoff stays dark (blunt cuts between slices drew lines there: mean about 160)
    assert level[:40].mean() < 30 and level[100:].mean() > 200
    assert main(["spectrogram", str(suspects / "fake.flac"), "-o", str(tmp_path / "cli.png")]) == 0
    assert "Long file: drawn from 1,200 short slices" in capsys.readouterr().out


def test_integrity_check_catches_corruption(media, copy):
    good = copy(media["flac16"])
    r = check_integrity(good)
    assert r.ok and r.flac_md5 == "match"
    bad = copy(media["flac16"], "bad.flac")
    data = bytearray(bad.read_bytes())
    for i in range(len(data) // 2, len(data) // 2 + 4000, 7):
        data[i] ^= 0x5A
    bad.write_bytes(bytes(data))
    assert not check_integrity(bad).ok


def _ffmpeg_integrated(*paths):
    args = []
    for p in paths:
        args += ["-i", str(p)]
    graph = "".join(f"[{i}:a]" for i in range(len(paths))) + f"concat=n={len(paths)}:v=0:a=1,ebur128"
    err = subprocess.run([FFMPEG, "-hide_banner", "-nostats", *args, "-filter_complex", graph, "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    line = [l for l in err.split("Integrated loudness:")[1].splitlines() if "I:" in l][0]
    return float(line.split("I:")[1].split("LUFS")[0])


def test_replaygain_matches_ffmpeg_and_writes_tags(media, copy, tmp_path):
    quiet = tmp_path / "quiet.flac"
    ff("-f", "lavfi", "-i", "anoisesrc=d=8:c=pink:r=44100:a=0.08", "-ac", "2", "-c:a", "flac", str(quiet))
    loud = copy(media["flac16"], "loud.flac")
    for f in (quiet, loud):
        T.update_tags(f, {"album": "A", "albumartist": "B"})
    res = L.analyze([quiet, loud], L.LoudnessOptions(album_mode="tags"))
    for r, f in zip(res, (quiet, loud)):
        assert abs(r.integrated - _ffmpeg_integrated(f)) < 0.1
        assert abs(r.track_gain - (-18 - r.integrated)) < 1e-9
    assert abs(res[0].album_integrated - _ffmpeg_integrated(quiet, loud)) < 0.1
    ts = T.read_tags(quiet)
    assert ts.first("replaygain_track_gain").endswith(" dB") and ts.first("replaygain_album_gain")
    L.clear_replaygain(quiet)
    assert not T.read_tags(quiet).first("replaygain_track_gain")


def test_opus_gets_r128_tags(media, copy):
    f = copy(media["opus"])
    r = L.analyze([f], L.LoudnessOptions(album_mode="none"))[0]
    ts = T.read_tags(f)
    assert int(ts.first("r128_track_gain")) == round((r.track_gain - 5) * 256)
    assert not ts.first("replaygain_track_gain")


def test_integrated_from_blocks_gating():
    blocks = np.array([-80.0] * 10 + [-20.0] * 50 + [-40.0] * 5)
    assert abs(L.integrated_from_blocks(blocks) - (-20.0)) < 0.01   # -40 falls under the relative gate
    assert L.integrated_from_blocks(np.array([-90.0, -80.0])) is None
