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


def write_dsf_payload(path: Path, raw: bytes, channels: int = 2, rate: int = 2822400) -> Path:
    """A DSF holding `raw` (plain DSD as on an SACD: interleaved, most significant bit first), stored the DSF way:
    4096-byte blocks per channel, least significant bit first."""
    import struct

    import numpy as np
    block = 4096
    a = np.frombuffer(raw, dtype=np.uint8).reshape(-1, channels)
    per = len(a)
    rev = np.array([int(f"{i:08b}"[::-1], 2) for i in range(256)], dtype=np.uint8)
    blocks = -(-per // block)
    planes = np.zeros((channels, blocks * block), dtype=np.uint8)
    planes[:, :per] = rev[a.T]
    data_bytes = planes.reshape(channels, blocks, block).transpose(1, 0, 2).tobytes()
    fmt = struct.pack("<4sQIIIIIIQII", b"fmt ", 52, 1, 0, 2 if channels == 2 else 1, channels, rate, 1, per * 8,
                      block, 0)
    data = struct.pack("<4sQ", b"data", 12 + len(data_bytes))
    head = struct.pack("<4sQQQ", b"DSD ", 28, 28 + len(fmt) + len(data) + len(data_bytes), 0)
    path.write_bytes(head + fmt + data + data_bytes)
    return path


def write_dff(path: Path, raw: bytes, channels: int = 2, rate: int = 2822400) -> Path:
    """A DSDIFF file holding `raw` uncompressed (interleaved, most significant bit first)."""
    import struct

    def chunk(cid: bytes, body: bytes) -> bytes:
        return cid + struct.pack(">Q", len(body)) + body + (b"\0" if len(body) & 1 else b"")

    names = b"SLFTSRGTC   LFE LS  RS  "[:4 * channels]
    prop = b"SND " + chunk(b"FS  ", struct.pack(">I", rate)) + chunk(b"CHNL", struct.pack(">H", channels) + names) \
        + chunk(b"CMPR", b"DSD " + bytes([14]) + b"not compressed")
    body = b"DSD " + chunk(b"FVER", struct.pack(">I", 0x01050000)) + chunk(b"PROP", prop) + chunk(b"DSD ", raw)
    path.write_bytes(b"FRM8" + struct.pack(">Q", len(body)) + body)
    return path


def dsd_bytes(seconds: float, channels: int = 2) -> bytes:
    """DSD64 audio, byte-interleaved and most significant bit first, as on an SACD: a tone on each channel (960 Hz,
    1200 Hz, ...) from a first-order modulator, so it decodes to music-like levels instead of loud noise."""
    import numpy as np
    n = int(2822400 * seconds) // 8 * 8
    out = []
    for ch in range(channels):
        period = 2940 - 588 * (ch % 4)              # whole samples a period: 960, 1200, 1600, 2400 Hz
        x = 0.4 * np.sin(2 * np.pi * np.arange(2 * period) / period)
        acc, y, bits = 0.0, 0.0, []
        for v in x:                                 # run two periods, keep the settled second one
            acc += v - y
            y = 1.0 if acc >= 0 else -1.0
            bits.append(1 if acc >= 0 else 0)
        one = np.array(bits[period:], dtype=np.uint8)
        out.append(np.packbits(np.tile(one, n // period + 1)[:n]))
    return np.stack(out, axis=1).tobytes()


def dst_frame(raw: bytes, channels: int = 2, order: int = 32) -> bytes:
    """One DST-compressed frame holding `raw` (plain DSD, interleaved, most significant bit first), made the way discs
    are: each bit predicted from the ones before it, and an arithmetic coder storing how often the guess was wrong.
    One filter and one probability table for all channels."""
    import numpy as np
    bits = np.unpackbits(np.frombuffer(raw, dtype=np.uint8).reshape(-1, channels), axis=0)
    n = len(bits)
    before = np.tile([1, 0], order // 2)                       # the decoder starts from alternating bits
    x = np.concatenate([np.repeat(before[:, None], channels, axis=1), bits]).astype(np.float64) * 2 - 1
    # The filter: least squares over the frame, as 9-bit whole numbers.
    r = [sum(float(np.dot(x[k:, c], x[:len(x) - k, c])) for c in range(channels)) for k in range(order + 1)]
    m = np.array([[r[abs(i - j)] for j in range(order)] for i in range(order)]) + np.eye(order) * r[0] * 1e-3
    coef = np.linalg.solve(m, np.array(r[1:]))
    coef = np.round(coef * 250 / np.abs(coef).max()).astype(int)
    predict = np.stack([np.convolve(x[:, c], coef)[order - 1:order - 1 + n] for c in range(channels)], axis=1)
    predict = np.round(predict).astype(int)
    right = (predict >= 0) == (bits == 1)
    level = np.minimum(np.abs(predict) >> 3, 63)               # the surer the guess, the fewer bits it costs
    table = []
    for k in range(64):
        hit = right[level == k]
        table.append(int(np.clip(round(256 * (1 - hit.mean())), 1, 128)) if len(hit) else 128)
    head = "1" + "111" + "1" + "1" + "0" * channels            # compressed; one segment; one map for everything
    head += f"{order - 1:07b}" + "0" + "".join(f"{c & 511:09b}" for c in coef.tolist())
    head += f"{63:06b}" + "0" + "".join(f"{p - 1:07b}" for p in table) + "0"
    first = int(f"{int(coef[0]) & 127:07b}"[::-1], 2) + 1      # the probability of the bit that opens the coded data
    odds = [first, *np.array(table)[level].ravel().tolist()]
    low, a, count, value, total = 0, 4095, 0, 0, 0
    for ok, p in zip([True, *right.ravel().tolist()], odds):
        q = ((a >> 8) | ((a >> 7) & 1)) * p
        if ok:
            a -= q
        else:
            low += a - q
            a = q
        if a < 2048:
            shift = 12 - a.bit_length()
            a <<= shift
            low <<= shift
            count += shift
            if count > 512:
                value = (value << count) + (low >> 12)
                low, total, count = low & 4095, total + count, 0
    value, total = (value << (count + 12)) + low, total + count + 12
    out = head + f"{value:0{total}b}"
    out += "0" * (-len(out) % 8)
    return int(out, 2).to_bytes(len(out) // 8, "big")


def write_sacd_iso(path: Path, tracks=(0.5, 0.5), *, dst: bool | str = False, channels: int = 2,
                   multichannel: bool = False, title: str = "Test Disc", artist: str = "Test Ensemble",
                   payload: bytes | None = None) -> Path:
    """A small SACD disc image: master TOC and text, one area (stereo, or multichannel when asked), track times,
    text and ISRCs, and audio sectors. Plain DSD frames, or with `dst`, DST frames: stored uncompressed (a 0x00 byte,
    then the plain DSD, which a DST decoder reads too), or really compressed when it's "compressed" (dst_frame).
    Returns the path; the audio is `payload`, or dsd_bytes() for the total length."""
    import struct
    S = 2048
    frame_bytes = 4704 * channels
    counts = [int(round(s * 75)) for s in tracks]
    total = sum(counts)
    data = payload if payload is not None else dsd_bytes(total / 75, channels)
    data = (data + bytes(total * frame_bytes))[:total * frame_bytes]
    frames = []
    for k in range(total):
        raw = data[k * frame_bytes:(k + 1) * frame_bytes]
        frames.append(dst_frame(raw, channels) if dst == "compressed" else b"\x00" + raw if dst else raw)

    def tc(k):
        return bytes((k // 4500, k // 75 % 60, k % 75))

    # Audio sectors: up to 7 packets and 7 frame infos each.
    audio_start = 600
    sectors: list[bytes] = []
    frame_lsn: list[int] = []
    pending = [(k, 0) for k in range(total)]            # (frame, bytes of it already written)
    fi_size = 4 if dst else 3
    while pending:
        packets, infos, body = [], [], b""
        room = S - 1
        while pending and len(packets) < 7:
            k, done = pending[0]
            starts = done == 0
            need = 2 + (fi_size if starts else 0)
            if starts and len(infos) >= 7:
                break
            if room - need <= 0:
                break
            chunk = frames[k][done:done + min(2047, room - need)]
            if starts:
                infos.append(tc(k) + (b"\x00" if dst else b""))
                frame_lsn.append(audio_start + len(sectors))
            packets.append((starts, len(chunk)))
            body += chunk
            room -= need + len(chunk)
            done += len(chunk)
            if done >= len(frames[k]):
                pending.pop(0)
            else:
                pending[0] = (k, done)
        head = bytes([(len(packets) << 5) | (len(infos) << 2) | (1 if dst else 0)])
        pinfo = b"".join(struct.pack(">H", (0x8000 if st else 0) | (2 << 11) | n) for st, n in packets)
        sec = head + pinfo + b"".join(infos) + body
        sectors.append(sec + bytes(S - len(sec)))
    audio_end = audio_start + len(sectors) - 1

    # Area TOC and its tables.
    toc_lsn, toc_size = 540, 6
    starts, at = [], 0
    for c in counts:
        starts.append(at)
        at += c
    toc = bytearray(S * toc_size)
    toc[0:8] = b"MULCHTOC" if multichannel else b"TWOCHTOC"
    toc[8:10] = bytes((1, 20))
    struct.pack_into(">H", toc, 10, toc_size)
    struct.pack_into(">I", toc, 16, 0)
    toc[20] = 4
    toc[21] = 0 if dst else 2
    toc[32] = channels
    toc[33] = 0
    toc[64:67] = tc(total)
    toc[68], toc[69] = 0, len(counts)
    struct.pack_into(">II", toc, 72, audio_start, audio_end)
    toc[80] = 1
    toc[88:92] = b"en\x02\x00"
    trl1 = bytearray(S)
    trl1[0:8] = b"SACDTRL1"
    trl2 = bytearray(S)
    trl2[0:8] = b"SACDTRL2"
    for i, (s0, c) in enumerate(zip(starts, counts)):
        first = frame_lsn[s0]
        last = frame_lsn[s0 + c - 1] if c else first
        struct.pack_into(">I", trl1, 8 + 4 * i, first)
        struct.pack_into(">I", trl1, 1028 + 4 * i, last - first + 1)
        trl2[8 + 4 * i:11 + 4 * i] = tc(s0)
        trl2[1028 + 4 * i:1031 + 4 * i] = tc(c)
    igl = bytearray(S)
    igl[0:8] = b"SACD_IGL"
    for i in range(len(counts)):
        igl[8 + 12 * i:20 + 12 * i] = f"XXTON26{i + 1:05d}".encode()
    ttxt = bytearray(S)
    ttxt[0:8] = b"SACDTTxt"
    p = 8 + 2 * 255 + 2
    for i in range(len(counts)):
        struct.pack_into(">H", ttxt, 8 + 2 * i, p)
        entry = bytes((2, 0, 0, 0)) + bytes((1, 0)) + f"Track {i + 1} é".encode("latin-1") + b"\0" + bytes(1)
        entry += bytes((2, 0)) + f"Soloist {i + 1}".encode("latin-1") + b"\0\0\0"
        ttxt[p:p + len(entry)] = entry
        p += len(entry)
    for i, s in enumerate((trl1, trl2, igl, ttxt), 1):
        toc[i * S:(i + 1) * S] = s

    # Master TOC and text.
    mtoc = bytearray(S)
    mtoc[0:8] = b"SACDMTOC"
    mtoc[8:10] = bytes((1, 20))
    struct.pack_into(">HH", mtoc, 16, 1, 1)
    at = 72 if multichannel else 64
    struct.pack_into(">II", mtoc, at, toc_lsn, toc_lsn + 20)
    struct.pack_into(">H", mtoc, 86 if multichannel else 84, toc_size)
    mtoc[80] = 0
    mtoc[88:104] = b"TONEARM-0001".ljust(16, b" ")
    struct.pack_into(">H", mtoc, 120, 2026)
    mtoc[122], mtoc[123] = 12, 8
    mtoc[128] = 1
    mtoc[136:140] = b"en\x02\x00"
    text = bytearray(S)
    text[0:8] = b"SACDText"
    strings = {16: title, 18: artist, 32: title, 34: artist, 36: "Tonearm Records"}
    p = 64
    for off, s in strings.items():
        struct.pack_into(">H", text, off, p)
        b = s.encode("latin-1") + b"\0"
        text[p:p + len(b)] = b
        p += len(b) + (-(len(b)) % 4)

    with open(path, "wb") as f:
        f.write(bytes(S * 510))
        f.write(mtoc)
        f.write(text)
        f.write(bytes(S * (toc_lsn - 512)))
        f.write(toc)
        f.write(bytes(S * (audio_start - toc_lsn - toc_size)))
        for s in sectors:
            f.write(s)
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
