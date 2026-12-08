# Playing SACD ISO images and DSD files: plan and findings

Work in progress on `feat/playing_iso_sacd`. Nothing in the code has changed yet: this file holds the research and the
design so the work can carry on where it stopped. Delete it once the feature is in.

## What it does

- Plays SACD disc images (`.iso`): the stereo area by default (the multichannel area when a disc has no stereo
  area), one queue entry per track, with titles and artists from the disc's own text.
- Plays DSF and DFF files (today `playback.unplayable_reason` says "DSD can't be played yet").
- Two ways to the device, and the player bar says which:
  - **Converted to PCM** (always works): FFmpeg's DSD decoder, then resampled to 176.4 kHz (88.2 or 44.1 kHz when
    the device can't take it in bit-perfect mode). Level kept as FFmpeg gives it (SACD 0 dB is about −6 dBFS).
  - **DoP** (DSD over PCM), opt-in (`Settings.play_dop`, default off), bit-perfect mode only: the DSD bits reach the
    DAC untouched. Not possible for DST-compressed discs (FFmpeg's DST decoder only gives PCM), so those are
    converted, and the bar says why. Native DSD isn't possible through PortAudio / Core Audio.

## Verified with FFmpeg 9.1 (Homebrew)

- Decoders: `dsd_lsbf`, `dsd_lsbf_planar`, `dsd_msbf`, `dsd_msbf_planar`, `dst`. Demuxers `dsf`, `iff`. No SACD
  demuxer, no libsoxr.
- DSD decoders output float at DSD rate / 8 (352.8 kHz for DSD64).
- The `iff` (DFF) demuxer needs a seekable input: DFF can't come from a pipe.
- Plain DSD from a pipe works: `ffmpeg -f u8 -ar <dsd_rate/8> -ac N -c:a dsd_msbf -i pipe:0 ...`.
- DST frames from a pipe work when wrapped in a NUT stream: `ffmpeg -f nut -c:a dst -i pipe:0 ...` (the warning
  "Unknown codec tag '0x20545344'" is harmless). Output was bit-identical to the plain decode, also when starting at
  frame 40. An uncompressed DST frame is a 0x00 byte followed by the raw interleaved DSD (handy for test discs).
  Pass rate = DSD rate / 8 in the NUT stream header.

## DoP

PCM rate = DSD rate / 16 (176.4 kHz for DSD64), 24-bit samples. Per channel and frame: marker byte in the top 8 bits
(0x05 and 0xFA alternating frame by frame), then 16 DSD bits (older byte in bits 15..8, newer in 7..0). As s24le
bytes: [newer][older][marker]; as s32le: [0][newer][older][marker]. DoP silence is the DSD idle pattern 0x69 with
markers, never zeros. DoP is only valid untouched (no mixing, no volume): bit-perfect mode, fixed volume.

## SACD ISO layout (big-endian, 2048-byte sectors; ripped images are decrypted)

- Master TOC at sector 510, signature "SACDMTOC": version @8–9; album set size u16 @16; album sequence u16 @18;
  album catalog @24–39; album genres @40–55; area 1 (stereo) TOC-1 start u32 @64, TOC-2 @68; area 2 (multichannel)
  TOC-1 @72, TOC-2 @76; disc type @80 (bit 7 hybrid); area TOC sizes u16 @84, @86; disc catalog @88–103; disc genres
  @104–119; date year u16 @120, month @122, day @123; text area count @128; locales[8] @136 (2-byte language,
  charset at @138 & 0x07).
- Sectors 511–518 "SACDText" (one per locale): u16 offsets from the sector start, NUL-terminated strings: album title
  @16, album artist @18, publisher @20, copyright @22, disc title @32, disc artist @34, disc publisher @36, disc
  copyright @38. Charsets: 1 ISO 646, 2 ISO-8859-1, 3 Shift-JIS, 4 EUC-KR, 5 GB2312, 6 Big5, 7 ISO-8859-1.
- Area TOC "TWOCHTOC" / "MULCHTOC": size u16 @10; max byte rate u32 @16; sample frequency @20 (4 = 64 fs); frame
  format = byte 21 & 0x0F (0 DST, 2 DSD 3-in-14, 3 DSD 3-in-16); channel count @32; loudspeaker config = byte 33 >> 3
  (stereo area: 2 channels, config 0); total play time m,s,f @64–66; track offset @68; track count @69; track start
  LSN u32 @72; track end @76; text area count @80; languages @88; track text offset u16 @128.
- The sectors after the area TOC are found by signature (scan them all): "SACDTTxt" (per-track text offsets, u16
  from byte 8, relative to that sector), "SACD_IGL" (ISRC, 12 bytes × 255 from byte 8; genres), "SACD_ACC" (32
  sectors, skip), "SACDTRL1" (track start LSN u32 × 255 @8, track length LSN u32 × 255 @1028), "SACDTRL2" (start
  time × 255 @8, duration × 255 @1028; 4 bytes m,s,f,flags each; frames = m×4500 + s×75 + f, binary).
- Track text entry: byte 0 = item count, skip 4 bytes; each item: type (1 title, 2 performer, 3 songwriter,
  4 composer, 5 arranger, 6 message, 7 extra message; 0x81–0x87 phonetic), one skipped byte, NUL-terminated string,
  then NUL padding.
- Audio sector: header byte b: packet count = b >> 5, frame info count = (b >> 2) & 7, DST = b & 1. Packet infos,
  2 bytes each: frame start = b0 >> 7, data type = (b0 >> 3) & 7 (2 audio, 3 supplementary, 7 padding), length =
  ((b0 & 7) << 8) | b1. Frame infos: DST 4 bytes (m, s, f, then sector count and channel bits), plain DSD 3 bytes.
  Then the packets' payloads in order (skip non-audio). An audio packet with frame start begins a new frame and
  takes the next frame info's time code. Plain DSD frame = channels × 4704 bytes, byte-interleaved, MSB first. 75
  frames a second. Seek: binary search on the sectors' first frame time codes, start at a frame boundary.

## NUT writer (prototype that FFmpeg accepted)

```python
def crc(data, c=0):          # CRC-32, poly 0x04C11DB7, MSB first, init 0, no final xor
    ...
def v(n):                    # NUT variable-length unsigned
    out = [n & 0x7F]; n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F)); n >>= 7
    return bytes(reversed(out))
def s(n): return v(2 * n - 1 if n > 0 else -2 * n)
def vb(b): return v(len(b)) + b
MAIN, STREAM, SYNC = 0x4E4D7A561F5F04AD, 0x4E5311405BF2F9DB, 0x4E4BE4ADEECA4569
def packet(code, body):
    fwd = len(body) + 4
    head = struct.pack(">Q", code) + v(fwd)
    if fwd > 4096: head += struct.pack(">I", crc(head))
    return head + body + struct.pack(">I", crc(body))
KEY, CODED_PTS, SIZE_MSB, INVALID = 1, 8, 32, 8192
def header(rate, channels, fourcc=b"DST "):
    main = v(3) + v(1) + v(65536) + v(1) + v(1) + v(75)
    main += v(KEY | CODED_PTS | SIZE_MSB) + v(6) + s(0) + v(1) + v(0) + v(0) + v(0) + v(1)
    main += v(INVALID) + v(6) + s(0) + v(1) + v(0) + v(0) + v(0) + v(254)
    main += v(0)
    stream = (v(0) + v(1) + vb(fourcc) + v(0) + v(7) + v(1 << 20) + v(0) + v(0) + vb(b"")
              + v(rate) + v(1) + v(channels))
    return b"nut/multimedia container\0" + packet(MAIN, main) + packet(STREAM, stream)
# Frames: a syncpoint packet (v(pts) + v(back_ptr // 16)) before the first frame and whenever the next frame would
# start more than ~64 KB after the last syncpoint; then b"\x00" + v(pts + 128) + v(len(data)) + data.
```

## Where the code goes

- `src/tonearm/sacd.py` (new, no Qt): `is_sacd(path)`, `read_disc(path)` → disc text, areas, tracks; a frame reader
  with time-code seek.
- `src/tonearm/playback/dsd.py` (new): DSF/DFF raw readers (DSF is block-interleaved and LSB-first), DoP packing
  (numpy), the NUT writer, FFmpeg commands for each source kind.
- `playback/__init__.py`: `Track` gets `sacd_track` and `sacd_area`; DSD is no longer refused.
- `playback/outputs.py`: `StreamFormat.dop`; DSD and DoP words in `describe` ("DoP, DSD64 untouched", "Converted
  to PCM 176.4 kHz").
- `playback/engine.py`: decode strategies (FFmpeg file; ISO plain DSD → raw pipe; ISO DST → NUT pipe; DoP → own
  reader, no FFmpeg); DoP marker stamping and 0x69 silence in the callback; gapless only between same-format tracks.
- `library.py` / `scan.py`: an `.iso` is listed only when it is an SACD; one FileItem (format "SACD", codec "dsd",
  tags from the disc text, not taggable) with its tracks in `extra["sacd"]`; tools that can't read it say so.
- Desktop: playing an ISO queues its tracks; the album page lists them; DoP switch in the output menu and Settings.
- CLI: `tonearm play disc.iso`, `--dop`. Web: right words in `server/state.play_info` (it would say "FLAC is
  lossless" for DSD today), ISO tracks streamed through the reader.
- Docs: `docs/architecture.md` ("Not yet: DSD"), README, the playback package docstring.

## Tests

- Synthetic SACD ISO builder (plain DSD 3-in-14 and DST with uncompressed frames), DoP packing, NUT pipe, seeking.
- Update the tests that expect "DSD can't be played yet": `tests/test_playback.py` (around lines 85, 100, 213,
  450) and `tests/test_server.py` (around 256–293).
- Baseline before any change: 90 passed, 4 skipped (web server tests skip: starlette isn't installed in the
  project's environment). Keep `python -m pyflakes src tests scripts` clean.

## Choices to confirm

- DoP off by default, opt-in in bit-perfect mode.
- PCM conversion at 176.4 kHz.
- Stereo area by default.
- Installing the dev extras (`pip install -e ".[dev]"`) so the web tests run too.
