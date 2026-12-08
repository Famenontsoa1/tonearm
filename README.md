# Tonearm

[![Tests](https://github.com/Famenontsoa1/tonearm/actions/workflows/ci.yml/badge.svg)](https://github.com/Famenontsoa1/tonearm/actions/workflows/ci.yml)
[![Licence: GPL v3](https://img.shields.io/badge/licence-GPL--3.0--or--later-5FD3BC)](LICENSE)

A desktop app (and command-line tool) for working with audio files **without editing the audio**:
convert, tag, extract, split, rename, measure loudness and check quality. Lossless conversions are
checked bit-perfect after encoding; anything that can't be bit-perfect is flagged before it runs.

![An album converting to ALAC, each track verified bit-perfect](docs/screenshot-converting.png)

## The app

Your files show up as **albums**, the way a music app shows them: cover art, quality badges
(Hi-Res 24/96, 16/44.1, MP3 320…) and a "Worth a look" shelf that points out albums without cover
art or ReplayGain, single-file albums that a cue sheet can split, and files a quality check flagged.
Open an album to work on it or play it: the round buttons play and convert it, and every track
shows what happened to it.

| Where | What you can do |
|---|---|
| **Albums** and **album pages** | Browse by album, filter by Hi-Res / Lossless / Lossy / Needs attention, sort, search. Each track shows its quality, ReplayGain and status; the details panel shows the selected track's sound, checks and tags. |
| **Convert** | FLAC, ALAC, WAV, AIFF (lossless) and MP3, AAC, Opus, Ogg Vorbis (lossy). Keeps bit depth and sample rate by default, copies tags and cover art, verifies lossless results with an MD5 of the decoded audio. The sheet says up front whether the result will be bit-perfect; "Bit-perfect only" refuses anything that would change the audio. |
| **Edit details** | Album fields for every track at once (fields that differ show "Multiple values"), per-track titles and artists, numbering, cover art, tags from file names, and online lookup (AcoustID fingerprint → MusicBrainz, cover art from the Cover Art Archive). Nothing is written until you save. |
| **Quality check** | Spots MP3-to-FLAC transcodes, upsampled "hi-res" and 16-bit audio padded to 24-bit, with a spectrogram that marks the cut-off; integrity check decodes every sample and checks FLAC's stored MD5. Results are remembered while a file is unchanged; anything suspicious lands in **Needs attention** until you mark it reviewed. |
| **Extract and split** | Copy the audio out of MP4/MKV/MOV without re-encoding (one or all tracks); split albums by `.cue` sheet, cue sheet embedded in FLAC, or chapters (sample-accurate, verified bit-identical for lossless); save cover art as `cover.jpg`; export the list with tags and technical info to CSV/JSON. |
| **Rename** | Rename in place or sort into Artist / Album folders from tags, with a live preview and undo. Pattern example: `{albumartist}/{album}[ ({year})]/[{track:02} - ]{title}` |
| **Loudness** | EBU R128 measurement → ReplayGain 2.0 track and album tags (R128 gain tags for Opus). Only tags are written. |
| **Playback** | Play albums and tracks, gapless, with a queue, shuffle and repeat. A bit-perfect mode sends every sample to your DAC untouched, and FLAC files played whole are checked against their stored checksum. See [Playback](#playback). |

Jobs run in the bar at the bottom (with a time-left estimate, a log and a Stop button); start another
job while one runs and it waits its turn. Drop files or folders anywhere in the window to add them;
Tonearm remembers them for next time (you can turn that off in Settings).

| | |
|---|---|
| ![Albums](docs/screenshot-albums.png) | ![Convert sheet](docs/screenshot-convert.png) |
| ![Edit album details](docs/screenshot-details.png) | ![Quality check](docs/screenshot-quality.png) |

## What "not altering" means here

| Operation | Audio changed? |
|---|---|
| WAV ↔ FLAC ↔ ALAC ↔ AIFF (same bit depth and sample rate) | No. Bit-perfect, and verified by MD5 of the decoded samples. |
| Audio extracted from a video | No. Packets are copied as they are. |
| Splitting a lossless album by CUE/chapters | No. The tracks put back together are bit-identical to the original (verified). |
| Splitting a lossy file (MP3, AAC) | No re-encoding; cuts land on the codec's frame boundaries (a few ms). |
| Tags, cover art, ReplayGain, renaming | No. Only metadata or file names. |
| Anything → MP3/AAC/Opus/Vorbis | **Yes**: lossy encoding. Flagged; refused in "Bit-perfect only" mode. |
| Lossy → lossy (e.g. MP3 → AAC) | **Yes**, and quality drops each time. Warned about. |
| Resampling, reducing bit depth, float → integer, DSD → PCM | **Yes**. Flagged; refused in "Bit-perfect only" mode. |
| 32-bit integer audio → ALAC | **Yes**: FFmpeg's ALAC encoder stores at most 24 bits. Flagged. (32-bit FLAC is fine.) |

## Playback

Press the round play button on an album (or the one on its cover in the grid), or the play button
that appears on a track's number. The player bar shows what's playing; the queue (Playback →
Queue, or the button at the right of the player bar) holds what comes next, and you can drag to
reorder it. Space plays and pauses.

The button with the lamp in the player bar says what happens to the sound on its way:

- **Bit-perfect** (turn it on in the Playback menu, in that button's menu or in Settings →
  Playback): Tonearm takes the output for itself, switches it to each file's sample rate and sends
  the samples untouched. The volume stays at 100 %: use your DAC's or amplifier's. On Windows this
  is WASAPI exclusive mode, on a Mac Core Audio "hog" mode, on Linux an ALSA `hw:` device.
  A FLAC file played from start to end this way is checked against the MD5 stored in it ("Every
  sample sent to the device matched the FLAC's checksum").
- **No resampling**: bit-perfect mode with a lossy or 32-bit float file and a device that takes
  no floating-point samples: the rate is kept, but the decoded sound is converted to whole numbers
  for the device.
- **Shared output** (the default): plays alongside other apps, through the system's mixer. The
  volume slider works. It reads **Resampled to 48 kHz** (in amber) when the system converts the
  file's sample rate for the device.

The audio engine runs in its own process, so a busy job never makes the sound stutter. Before
Tonearm writes to a file that is playing (tags, ReplayGain, renaming), it lets go of it and picks
up where it was afterwards.

DSD plays too: DSF and DFF files, and SACD disc images (`.iso` rips), track by track with the
disc's own titles. It is converted to PCM at 176.4 kHz (**DSD to PCM 176.4 kHz**), which
every device plays. A DAC that takes DoP can get the DSD untouched: turn on **Send DSD as DoP**
(Settings, Playback, or the output menu) in bit-perfect mode, and the player reads **DoP, DSD64
untouched**. DST-compressed discs only decode to PCM, so they are always converted. Not yet: Dolby
or DTS passthrough; those files say they can't be played yet.

From the command line: `tonearm devices` lists the outputs, `tonearm play ~/Music/Album
--bit-perfect` plays, `tonearm play disc.iso --bit-perfect --dop` plays an SACD as DoP.

## Ready-made apps

Packaged builds carry their own FFmpeg, so there is nothing else to install. GitHub Actions makes them
for macOS (Apple Silicon and Intel, macOS 15 or later), 64-bit Windows 10 and 11, and 64-bit Linux (an
AppImage); a tagged version gets them on its release page. Each one also holds the command line,
`tonearm-cli` (the same commands as `tonearm` below).

- **macOS:** open the `.dmg` and drag Tonearm into Applications. Until builds are signed with an Apple
  Developer ID, the first launch is refused: open **System Settings → Privacy & Security** and choose
  **Open Anyway**.
- **Windows:** run the installer. Until builds are signed, SmartScreen warns on first run: choose
  **More info → Run anyway**.
- **Linux:** make the AppImage executable (`chmod +x Tonearm-*.AppImage`) and run it;
  `./Tonearm-*.AppImage cli doctor` runs the command line.

How the builds are made, signed and checked: [packaging/README.md](packaging/README.md).

## Install from source on a Mac

1. Install the audio tools with [Homebrew](https://brew.sh):
   ```bash
   brew install ffmpeg chromaprint
   ```
   (`chromaprint` provides `fpcalc`, used to identify songs online. Everything else works without it.)

   Since January 2026 Homebrew's `ffmpeg` leaves out the Ogg Vorbis encoder, so Tonearm shows
   Ogg Vorbis as unavailable; MP3, AAC, Opus and every lossless format work. If you need Ogg Vorbis,
   `brew install ffmpeg-full`, and if Tonearm doesn't pick it up by itself, point **Settings → Tools**
   at the `ffmpeg` and `ffprobe` in `/opt/homebrew/opt/ffmpeg-full/bin/`.
2. Get Tonearm and install it in a virtual environment (Python 3.10 or newer):
   ```bash
   git clone https://github.com/Famenontsoa1/tonearm.git
   cd tonearm
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[desktop]"
   ```
3. Start it:
   ```bash
   tonearm-desktop        # the desktop app
   tonearm doctor         # checks that FFmpeg & co. are found
   ```

To get a double-clickable **Tonearm.app** with FFmpeg inside, run `bash scripts/make_macos_app.sh`
on the Mac. It makes `dist/Tonearm.app` and a `.dmg` (see [packaging/README.md](packaging/README.md)).

Windows and Linux work too: install FFmpeg (`winget install Gyan.FFmpeg` on Windows,
`sudo apt install ffmpeg libportaudio2` on Debian/Ubuntu, PortAudio being for playback), then the
same `pip install -e ".[desktop]"`.
Without the `[desktop]` extra you get the engine and the command line only, no Qt.

## A web version is next

Tonearm's web version will be a local web app: `tonearm web` will start a small server on your
computer (or a home server) and open Tonearm in the browser, with the same screens and every
feature, because it runs the same engine on the same files. Nothing gets uploaded anywhere. The
plan is in [docs/architecture.md](docs/architecture.md); the browser UI will live in [`web/`](web/).

In the browser, your browser plays the sound: it gets the file as it is, or FLAC made as it plays
when it can't read the format itself (lossless). Browsers always go through the system's mixer,
so this is never bit-perfect, and the player bar says so.

## Online lookup (MusicBrainz)

Identifying songs by their sound uses [AcoustID](https://acoustid.org). In **Settings → Online lookup**:

- **Application key**: free, register at <https://acoustid.org/new-application>.
- **User key**: required for every lookup **from 1 January 2027**. Sign in at acoustid.org and copy it from <https://acoustid.org/api-key>.
- **Contact**: your email or website; MusicBrainz asks clients to identify themselves.

Matches are shown for review before anything is written. Files from the same folder are matched to
the same release when possible (the original album rather than a compilation).

## Command line

Every feature is scriptable. Folders are scanned recursively.

```bash
tonearm info ~/Music/Album
tonearm convert ~/Music/Album --to alac -o ~/Converted          # verified bit-perfect
tonearm convert song.flac --to mp3 --quality v0
tonearm convert ~/Music --to flac --strict --dry-run            # what would happen?
tonearm split album.cue                                          # or a FLAC with an embedded cue / chapters
tonearm extract concert.mkv --all-streams
tonearm tags set *.flac --album "Kind of Blue" --artist "Miles Davis" --cover front.jpg
tonearm tags from-filename *.mp3 --pattern "{track} - {artist} - {title}"
tonearm tags lookup ~/Music/Unknown            # preview; add --apply to write
tonearm rename ~/Music/Inbox --dest ~/Music/Library --dry-run
tonearm undo "<log file printed by rename>"
tonearm loudness ~/Music/Album                 # ReplayGain tags
tonearm verify ~/Music/Album                   # integrity + FLAC checksums
tonearm check ~/Downloads/suspicious.flac      # fake lossless?
tonearm export ~/Music/Album -o album.csv
tonearm devices                                # sound outputs
tonearm play ~/Music/Album --bit-perfect       # Ctrl+C stops
```

## Project layout

```
src/tonearm/            the engine: no UI code, shared by the desktop app and the web version
  convert.py            planning + conversion, bit-perfect guard, MD5 verification
  tags.py               one tag model over ID3, Vorbis comments, MP4, APEv2 and WMA (via mutagen)
  split.py, cue.py      CUE / embedded cue / chapter splitting
  extract.py            audio from video, cover art export, CSV/JSON export
  loudness.py           EBU R128 measurement and ReplayGain 2.0 tags
  musicbrainz.py        AcoustID + MusicBrainz + Cover Art Archive
  spectrum.py           spectrograms and fake-lossless detection
  organize.py, filename.py  rename/organise templates, tags from file names
  library.py            files, albums, quality words, problems, remembered check results
  playback/             the audio engine (its own process), the client that talks to it, the queue
  verify.py, probe.py, tools.py, jobs.py, settings.py, scan.py
  cli.py                command-line interface
  desktop/              PySide6 desktop app
    app.py                main window: navigation, job queue, every action
    pages.py              album grid, album page, file lists
    toolpages.py          quality check, extract and split, rename, loudness
    sheets.py             convert, edit details, settings and other sheets
    albums.py, model.py   cover art, the Qt file model
    player.py             player bar, queue panel, output menu
    theme.py, widgets.py, icons.py, brand.py, sidebar.py, inspector.py, jobbar.py
    fonts/                Bricolage Grotesque and Manrope (SIL Open Font License)
web/                    the web version's browser UI (planned)
docs/                   architecture, design tokens, screenshots
tests/                  pytest suite; builds its own test media with FFmpeg
scripts/                macOS app build, demo library for screenshots
```

Run the tests with `pip install -e ".[dev]"` and then `pytest`. To try the app with realistic
data, `python scripts/make_demo_library.py /tmp/tonearm-demo` builds a few tagged albums with
cover art, plus files with problems for the quality check (needs Pillow, included in `[dev]`).
See [CONTRIBUTING.md](CONTRIBUTING.md) to help out.

## Good to know

- The fake-lossless check is a strong hint, not proof: some genuine recordings have little treble.
- MP3/WAV/AIFF tags are written as ID3v2.3 by default (most compatible). In v2.3, several artists in
  one field are stored as "A/B"; choose v2.4 in Settings to keep them separate.
- Tags in Matroska files (.mkv/.mka) are read but not written.
- Settings, including the AcoustID keys, are stored as plain JSON in
  `~/Library/Application Support/Tonearm/settings.json`; remembered check results sit next to it
  in `checks.json`.
- The interface uses Bricolage Grotesque and Manrope, both under the SIL Open Font License
  (included in `src/tonearm/desktop/fonts`).

## Licence

Tonearm is free software under the [GNU General Public License v3.0 or later](LICENSE).
It uses [Mutagen](https://github.com/quodlibet/mutagen) (GPL-2.0-or-later),
[PySide6](https://doc.qt.io/qtforpython-6/) (LGPL-3.0), NumPy, Requests and
[python-sounddevice](https://github.com/spatialaudio/python-sounddevice) (MIT, with PortAudio), and calls
[FFmpeg](https://ffmpeg.org) as a separate program. The fonts are under the SIL Open Font License 1.1.
