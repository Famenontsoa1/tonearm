# Tonearm: notes for Claude Code

Tonearm is a non-destructive audio toolbox: convert, tag, extract, split, rename, measure loudness and
check quality without ever changing the audio by accident. One Python engine drives a desktop app
(PySide6, done) and a web version (a local web app on the same engine, next: see
`docs/architecture.md`). Licence: GPL-3.0-or-later.

## Rules the product keeps

- The audio never changes unless the user picked something that changes it (lossy format,
  resampling, fewer bits), and the UI says so *before* the job runs. "Bit-perfect only" refuses it.
- Lossless results are verified: an MD5 of the decoded PCM of output vs source (`convert.py`,
  `split.py`). Don't remove or weaken verification to make something faster.
- Originals are only touched when the user saves tags or renames (renames write an undo log).
  New files go next to the originals or into a folder the user picked; name clashes follow
  `Settings.conflict`.
- Playback says what reaches the device. In bit-perfect mode samples are never resampled, narrowed
  or scaled (the volume is fixed); anything less shows in the player bar ("No resampling",
  "Resampled to 48 kHz"). Browsers are never bit-perfect, and the web player says so.
- Words in the interface: plain and specific, sentence case, no ALL-CAPS labels. Buttons say what
  happens ("Convert 8 tracks", "Save changes"); errors say what went wrong and what to do.

## Commands

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"                           # engine + desktop + test tools
pytest -q                                         # needs FFmpeg (with libmp3lame, libopus, libx264)
tonearm-desktop                                   # the desktop app
tonearm --help                                    # the command line
tonearm devices; tonearm play ~/Music/Album       # sound outputs; play (--bit-perfect)
python scripts/make_demo_library.py /tmp/demo     # tagged albums + problem files to try things on
bash scripts/make_macos_app.sh                    # Tonearm.app + .dmg with FFmpeg inside (packaging/README.md)
```

GUI tests run offscreen (`QT_QPA_PLATFORM=offscreen` is set by the `qapp` fixture). Tests build
their own media with FFmpeg in `tests/conftest.py`; `TONEARM_CONFIG_DIR` points settings at a temp
folder per test. Keep `python -m pyflakes src tests scripts` clean.

## Where things are

```
src/tonearm/
  convert.py split.py cue.py extract.py   conversion, splitting, extraction (FFmpeg)
  tags.py                                 one tag model over ID3 / Vorbis / MP4 / APEv2 / ASF (mutagen)
  loudness.py spectrum.py verify.py       EBU R128 + ReplayGain, fake-lossless check, integrity
  musicbrainz.py                          AcoustID + MusicBrainz + Cover Art Archive
  organize.py filename.py                 rename/sort templates (+ undo), tags from file names
  probe.py tools.py jobs.py scan.py       ffprobe, finding tools, parallel jobs, folder scanning
  settings.py                             JSON settings in the platform config folder
  library.py                              files, albums, quality words, problems, remembered checks
  sacd.py                                 SACD disc images: disc text, areas, tracks, audio frames
  playback/                               audio engine in its own process (engine.py: FFmpeg → ring buffer
                                          → PortAudio via sounddevice; outputs.py: formats, devices, words;
                                          dsd.py: DSF/DFF/SACD readers, DoP, DSD → PCM commands),
                                          client.py (Player, JSON lines over stdin/stdout), queue.py
  cli.py                                  command line
  desktop/                                PySide6 app (see below)
web/                                      the web version's browser UI (planned)
docs/architecture.md                      engine / desktop / web split and the web plan
docs/design.md                            colours, type, components: the web UI must match these
packaging/                                build.py (desktop app + CLI + FFmpeg for this OS), tonearm.spec,
                                          smoke_test.py, ffmpeg/build_macos.sh; CI: .github/workflows/package.yml
tests/  scripts/  assets/
```

Packaged builds find FFmpeg in their own `bin` folder (`tools.bundled_dirs()`); it must stay a GPL build, never
`--enable-nonfree`. The engine modules and `library.py` never import Qt or web frameworks. UI code goes through them
instead of calling FFmpeg itself.

## Desktop app (src/tonearm/desktop)

- `app.py` `MainWindow` owns the `FileModel` (all files), `CoverCache`, `Spectrograms`, the pages
  and every action. Work runs through `run_batch(title, prepare, describe, ...)`: `prepare` returns
  `(item, Job)` pairs (it runs off the UI thread), `describe(result, item)` returns
  `(status, level[, detail])` for the track's status. `run_task` runs one function. Jobs started
  while another runs wait in a queue; Stop clears the queue.
- `pages.py` album grid, album page, file lists. `toolpages.py` Quality check, Extract and split,
  Rename, Loudness: each works on a scope set when the page opens (`set_scope`).
- `sheets.py` modal sheets drawn inside the window (`Overlay.show_sheet()` returns at once,
  `exec()` waits): Convert, Edit details, file-name parsing, MusicBrainz review, Settings, `ask()`.
- `model.py` Qt table model over `library.FileItem`; status changes go through
  `FileModel.set_status`, check results through `set_checks` (remembered in `checks.json`).
- `theme.py` colours and the stylesheet; `widgets.py` building blocks; fonts in `fonts/` are static
  instances because Qt ignores weights in variable fonts.
- `player.py` `PlayerController` drives the engine through `playback.Player` and keeps the
  `PlayQueue`; `PlayerBar`, `QueuePanel` and `output_menu` show it. Jobs that write to files pass
  `writes=` to `run_batch`/`run_task`, so playback lets go of those files first (`hold()` /
  `unhold()`) and resumes after. Tests use `TONEARM_AUDIO_OUTPUT=null` (a test output, no sound card).
- What actions apply to: `MainWindow.target_items()` = the selection in the current view, or
  everything shown there.

## Design reference

`docs/design.md` has the tokens and component rules; screenshots are in `docs/`. The original
design canvas lives outside the repo (a claude.ai artifact) and isn't needed: the docs and the
desktop code are the source of truth.
