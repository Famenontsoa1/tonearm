"""Test fixtures: real media files generated with FFmpeg (no binary files in the repo)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

FFMPEG = shutil.which("ffmpeg")

CUE_CP1252 = (
    'REM GENRE "Jazz"\r\nREM DATE 1999\r\nREM COMMENT "ExactAudioCopy v1.6"\r\n'
    'PERFORMER "Caf\xe9 Trio"\r\nTITLE "Live \xe0 Paris"\r\nFILE "album.wav" WAVE\r\n'
    '  TRACK 01 AUDIO\r\n    TITLE "Ouverture"\r\n    INDEX 01 00:00:00\r\n'
    '  TRACK 02 AUDIO\r\n    TITLE "Bl\xfces for Ren\xe9e"\r\n    PERFORMER "Guest"\r\n    ISRC FRZ039900212\r\n'
    '    INDEX 00 00:06:50\r\n    INDEX 01 00:07:13\r\n'
    '  TRACK 03 AUDIO\r\n    TITLE "Finale"\r\n    INDEX 01 00:13:40\r\n'
).encode("cp1252")

CHAPTERS = (";FFMETADATA1\ntitle=Audiobook\nartist=Narrator\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=4000\ntitle=Intro\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=4000\nEND=9000\ntitle=Middle\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=9000\nEND=12000\ntitle=End\n")


def ff(*args: str) -> None:
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def write_dsf(path: Path, seconds: float = 0.5, rate: int = 2822400, channels: int = 2) -> Path:
    """A valid DSF (DSD64 by default) with a random 1-bit payload: FFmpeg can read DSD but can't write it."""
    import os
    import struct
    block = 4096
    samples = int(rate * seconds)
    blocks = ((samples + 7) // 8 + block - 1) // block
    data_len = blocks * block * channels
    fmt = struct.pack("<4sQIIIIIIQII", b"fmt ", 52, 1, 0, 2 if channels == 2 else 1, channels, rate, 1,
                      samples, block, 0)
    data = struct.pack("<4sQ", b"data", 12 + data_len)
    head = struct.pack("<4sQQQ", b"DSD ", 28, 28 + len(fmt) + len(data) + data_len, 0)
    path.write_bytes(head + fmt + data + os.urandom(data_len))
    return path


def noise(dur: float, rate: int, color: str = "pink", amp: float = 0.3, seed: int = 1) -> list[str]:
    return ["-f", "lavfi", "-i", f"anoisesrc=d={dur}:c={color}:r={rate}:a={amp}:seed={seed}"]


@pytest.fixture(scope="session")
def media(tmp_path_factory) -> dict[str, Path]:
    if FFMPEG is None:
        pytest.skip("FFmpeg is required for these tests")
    d = tmp_path_factory.mktemp("media")
    m: dict[str, Path] = {}

    def out(name: str) -> str:
        m[name.split(".")[0]] = d / name
        return str(d / name)

    ff(*noise(6, 44100), "-ac", "2", "-c:a", "pcm_s16le", out("wav16.wav"))
    ff(*noise(4, 96000), "-ac", "2", "-c:a", "pcm_s24le", out("wav24.wav"))
    ff(*noise(2, 48000), "-ac", "2", "-c:a", "pcm_f32le", out("wavf32.wav"))
    ff(*noise(2, 48000), "-ac", "2", "-c:a", "pcm_s32le", out("wav32.wav"))
    ff("-i", str(m["wav16"]), "-c:a", "flac", out("flac16.flac"))
    ff("-i", str(m["wav24"]), "-c:a", "flac", out("flac24.flac"))
    ff("-i", str(m["wav16"]), "-c:a", "libmp3lame", "-b:a", "192k", out("mp3.mp3"))
    ff("-i", str(m["wav16"]), "-c:a", "libopus", "-b:a", "96k", out("opus.opus"))
    ff("-i", str(m["wav16"]), "-c:a", "aac", "-b:a", "128k", out("aac.m4a"))
    # album image + cp1252 cue sheet with a pregap
    ff(*noise(20, 44100, seed=7), "-ac", "2", "-c:a", "pcm_s16le", out("album.wav"))
    (d / "album.cue").write_bytes(CUE_CP1252)
    m["cue"] = d / "album.cue"
    # chapters
    (d / "chapters.txt").write_text(CHAPTERS)
    ff(*noise(12, 44100, seed=3), "-i", str(d / "chapters.txt"), "-map", "0", "-map_metadata", "1", "-ac", "2",
       "-c:a", "alac", out("chap_alac.m4a"))
    ff(*noise(12, 44100, seed=3), "-i", str(d / "chapters.txt"), "-map", "0", "-map_metadata", "1", "-ac", "2",
       "-c:a", "aac", "-b:a", "96k", out("chap_aac.m4b"))
    # videos
    ff("-f", "lavfi", "-i", "testsrc=s=160x120:d=3", "-f", "lavfi", "-i", "sine=f=440:d=3", "-c:v", "libx264",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-metadata", "title=Clip", out("clip.mp4"))
    ff("-f", "lavfi", "-i", "testsrc=s=160x120:d=3", "-f", "lavfi", "-i", "sine=f=440:d=3", "-f", "lavfi", "-i",
       "sine=f=660:d=3", "-f", "lavfi", "-i", "sine=f=880:d=3", "-map", "0", "-map", "1", "-map", "2", "-map", "3",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a:0", "libopus", "-c:a:1", "ac3", "-c:a:2", "flac",
       "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fra", out("movie.mkv"))
    ff("-f", "lavfi", "-i", "testsrc=s=160x120:d=2", "-f", "lavfi", "-i", "sine=f=440:d=2", "-c:v", "libx264",
       "-pix_fmt", "yuv420p", "-c:a", "pcm_s16be", out("cam.mov"))
    # images
    ff("-f", "lavfi", "-i", "color=c=blue:s=80x60", "-frames:v", "1", out("cover.jpg"))
    ff("-f", "lavfi", "-i", "color=c=red:s=64x48", "-frames:v", "1", out("back.png"))
    return m


@pytest.fixture
def copy(tmp_path):
    """Copy a fixture into this test's own folder (tests may modify files)."""

    def _copy(src: Path, name: str | None = None, folder: str | None = None) -> Path:
        dest_dir = tmp_path / folder if folder else tmp_path
        dest_dir.mkdir(parents=True, exist_ok=True)
        dst = dest_dir / (name or src.name)
        shutil.copy2(src, dst)
        return dst

    return _copy


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("TONEARM_CONFIG_DIR", str(tmp_path / "config"))


def pcm(path: Path, codec: str = "pcm_s16le", stream: int = 0) -> bytes:
    fmt = codec.replace("pcm_", "")
    return subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(path), "-map", f"0:a:{stream}",
                           "-c:a", codec, "-f", fmt, "-"], check=True, capture_output=True).stdout


def packets_md5(path: Path, stream: int = 0) -> str:
    return subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(path), "-map", f"0:a:{stream}",
                           "-c", "copy", "-f", "md5", "-"], check=True, capture_output=True, text=True).stdout.strip()
