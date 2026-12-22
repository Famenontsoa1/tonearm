# Architecture

Tonearm is one Python engine with two faces: the desktop app (PySide6) and a web version. Both live
in this repository so that a fix to the engine reaches both, and both show the same albums, the same
verdicts and the same promises about what happens to your audio.

```
                 ┌───────────────────────────────┐
                 │ engine (src/tonearm/*.py)     │  FFmpeg, mutagen, numpy, requests
                 │ convert · tags · split · …    │  no UI code
                 ├───────────────────────────────┤
                 │ library.py                    │  files, albums, problems, check results
                 └──────┬──────────────────┬─────┘
                        │                  │
          ┌─────────────▼──────┐   ┌───────▼──────────────────────┐
          │ desktop/ (PySide6) │   │ server/ (planned, Python)    │
          │ tonearm-desktop    │   │ JSON API + events            │
          └────────────────────┘   └───────┬──────────────────────┘
                                           │ HTTP on 127.0.0.1
                                   ┌───────▼──────────────────────┐
                                   │ web/ (planned, browser UI)   │
                                   └──────────────────────────────┘
```

## The engine

| Module | Job |
|---|---|
| `convert.py` | Plans a batch (no name clashes, refuses blocked conversions up front), converts with FFmpeg, verifies lossless results by MD5 of the decoded PCM. |
| `split.py`, `cue.py` | Splits by cue sheet, embedded cue sheet or chapters in one pass, sample-accurately; verifies the concatenation. |
| `extract.py` | Copies audio streams out of videos without re-encoding; exports cover art and track lists. |
| `tags.py` | One tag model (`TagSet`) over ID3, Vorbis comments, MP4, APEv2 and ASF, with pictures. |
| `loudness.py` | EBU R128 measurement, ReplayGain 2.0 tags (R128 tags for Opus), album gain from gated blocks. |
| `spectrum.py`, `verify.py` | Fake-lossless detection (cut-off, upsampling, padded bits), spectrograms, integrity checks. |
| `musicbrainz.py` | AcoustID fingerprints → MusicBrainz releases → tags and Cover Art Archive images. |
| `organize.py`, `filename.py` | Rename/sort templates with undo logs; tags parsed from file names. |
| `jobs.py` | `BatchRunner`: parallel jobs with progress, logs and cancellation. |
| `library.py` | `FileItem` and `load_item`, quality words ("Hi-Res 24/96", "MP3 320"), problems that need attention, `ChecksCache`, `group_albums`, "worth a look" suggestions. |

Rule: nothing in the engine imports Qt or a web framework.

## Playback

```
 desktop app, tonearm play                         audio process: python -m tonearm.playback
 ┌─────────────────────────────┐  JSON lines on   ┌───────────────────────────────────────────┐
 │ playback/client.py  Player  │ ─ stdin/stdout ─▶│ playback/engine.py                        │
 │ playback/queue.py   queue   │ ◀──── events ─── │ FFmpeg decodes → ring buffer → PortAudio  │
 └─────────────────────────────┘                  │ (sounddevice) → the output device         │
                                                  └───────────────────────────────────────────┘
```

- **Its own process**, so the audio callback never waits for the app (Python's GIL, Qt painting,
  a big job), and a crash in a sound driver can't take the app down. When the process dies, the
  app says so once and the next command starts a new one with the same settings. A frozen app
  starts itself again with `--tonearm-audio-service`.
- **Decoding**: FFmpeg turns each file into raw PCM in the format picked for the device
  (`outputs.py` chooses it and words it). The next track is decoded into the same buffer before
  the current one ends, so tracks in the same format play gapless; a new format reopens the output.
- **Bit-perfect mode**: exclusive access (WASAPI exclusive on Windows, Core Audio hog mode plus
  switching the device to the file's rate on macOS, an ALSA `hw:` device on Linux), samples as
  integers, only ever widened (16-bit into a 24- or 32-bit device is exact), volume fixed, no
  dither. The engine hashes what it hands to PortAudio and, for a FLAC played from the start in
  its own bit depth, compares that with the MD5 stored in the file when it ends. Tested here through PortAudio and ALSA (captured output is
  bit-identical to the file); the Windows and macOS paths are written to their APIs but not yet
  tried on real hardware.
- **Shared mode**: float32 at the file's rate through the system's mixer; volume is a gain on the
  samples (`v³`, so the slider feels even).
- **Writing to a file that plays**: Windows can't write a file another process has open, so
  before tags, ReplayGain or renames the desktop asks the engine to `release` it (and the device),
  then resumes from the same position with the file's new path.
- **DSD** (DSF, DFF, SACD disc images; `playback/dsd.py`, `sacd.py`): converted to PCM by FFmpeg at
  176.4 kHz (88.2 or 44.1 kHz when a device in bit-perfect mode can't take it), the level as FFmpeg
  gives it. FFmpeg can't open SACD images, so `sacd.py` reads their frames and the engine pipes them
  in: plain DSD as raw bytes, DST frames wrapped in a minimal NUT stream. Each track is converted
  with the 1/75 s before and after it (`PcmFeed`), then trimmed, so music that carries on across a
  track change doesn't click. With DoP turned on
  (`Settings.play_dop`, off by default) and bit-perfect mode, plain DSD goes out untouched as DoP:
  Tonearm reads the bits itself, packs 16 per 24-bit sample, and the sound card's callback writes
  the alternating 0x05/0xFA markers and plays DoP silence (0x69), never zeros. DST discs only
  decode to PCM, so they are always converted, and the player says why. A device that refuses DoP
  gets PCM, and the player says that too. An SACD image is one library item (format "SACD",
  read-only); `library.sacd_tracks()` gives its tracks as items of their own for the queue and the
  album page (`Track.sacd_track`, `Track.sacd_area`). The stereo area plays unless a disc only has
  a multichannel one (`tonearm play --area multichannel` picks it). The other tools don't read disc
  images yet and say so.
- **Not yet**: Dolby/DTS passthrough. `playback.unplayable_reason()` says so in words, and the
  queue skips those files.
- The engine is driven by commands (`play`, `next`, `pause`, `seek`, `config`, `release`…) and
  answers with events (`state`, `position`, `track`, `output`, `verified`, `ended`, `error`).
  `TONEARM_AUDIO_OUTPUT=null` swaps PortAudio for a test output (the tests use it).

In the browser the browser plays: `GET /api/items/{id}/audio` sends the file as it is (with Range
requests, so it can seek) when `canPlayType` says the browser can read it; otherwise
`GET /api/items/{id}/stream?start=` sends FLAC made by FFmpeg as it plays (seeking asks for a new
stream). Every item says which (`play` in `/api/library`). Browsers mix and may resample, so the
web player bar says it isn't bit-perfect and points to the desktop app. DSD always comes as FLAC
(24-bit / 176.4 kHz); an SACD image's tracks are listed as items `"<disc id>:<n>"` (`part_of` the
disc) and stream through the same disc reader the desktop player uses.

## The desktop app

See `CLAUDE.md` for the moving parts. It runs the engine in worker threads and reports progress
with Qt signals.

## The web version (next)

Decision (November 2026): a **local web app on the same engine**. `tonearm web` starts a small
server on the user's computer (or a home server/NAS) and opens the browser. Every feature of the
desktop app works because the server calls the same engine on the same files. Nothing is uploaded
anywhere.

### Server: `src/tonearm/server/` (Python)

- Starlette or FastAPI on uvicorn, installed with `pip install "tonearm[web]"`.
- Binds to `127.0.0.1` by default. Binding to another address (home server, Docker) requires an
  access token, generated on first start and shown once. Every request carries it; the browser
  keeps it after the first visit.
- Files are addressed by IDs the server hands out, never by raw paths from the browser. Browsing
  for folders goes through the server and stays inside the folders the user added.
- A job manager mirrors the desktop's: one job at a time, a queue, Stop, the same titles and
  summaries. It wraps `jobs.BatchRunner` and the same `prepare`/`describe` logic.
- Progress, statuses and library changes stream to the browser with Server-Sent Events.

Sketch of the API:

| Method and path | Does |
|---|---|
| `GET /api/library` | Files (with status, quality words, checks) and albums from `library.group_albums` |
| `POST /api/library/add`, `DELETE /api/library/items` | Add folders/files by server-side path, remove from Tonearm |
| `GET /api/browse?path=` | Folder picker contents, limited to allowed roots |
| `GET /api/albums/{id}/cover?size=` | Cover art (or generated artwork) |
| `GET /api/items/{id}/spectrogram.png` | Spectrogram, rendered once and cached |
| `GET /api/items/{id}/audio`, `GET /api/items/{id}/stream?start=` | The file for the browser to play (Range requests), or its audio as FLAC made as it plays |
| `POST /api/convert/plan` | The Convert sheet's promise line and blocked state, from `convert.plan_batch` |
| `POST /api/jobs/{convert,check,verify,loudness,split,extract,tags,rename,undo,covers,export}` | Start a job; returns its ID |
| `DELETE /api/jobs/current` | Stop |
| `GET /api/events` | Server-Sent Events: job progress, item status, library changes |
| `POST /api/lookup` | MusicBrainz lookup job; matches come back for review before anything is written |
| `GET`, `PUT /api/settings` | Same settings file as the desktop app |

### Browser UI: `web/`

- TypeScript with Vite; React is the suggested starting point. The build output is copied into the
  Python package so `pip install "tonearm[web]"` needs no Node.
- Same screens and words as the desktop app: sidebar, Albums grid with "Worth a look", album page,
  details panel, job bar, Convert and Edit details sheets, Quality check, Extract and split,
  Rename, Loudness, Settings. Tokens and component rules are in `docs/design.md`; the fonts are the
  same OFL files.

### Differences the web version has to handle

- Browsers can't hand a real file path to a page. Adding files goes through the server's folder
  picker; dropping files onto the page can't add them in place (an optional "inbox" upload folder
  could cover that later).
- "Show in Finder" only makes sense when the server runs on the same computer as the browser.
- Several browser tabs may watch the same server: the event stream keeps them in step.

### Later

A Dockerfile with FFmpeg and Chromaprint for NAS installs; an in-browser-only edition (FFmpeg
compiled to WebAssembly) remains possible but would lose speed and some features.
