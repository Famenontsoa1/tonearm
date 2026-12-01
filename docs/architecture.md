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
