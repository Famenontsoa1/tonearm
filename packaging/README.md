# Packaging Tonearm

Tonearm ships as one folder holding two programs that share the same libraries, plus FFmpeg:

| | Desktop app | Command line | Download |
|---|---|---|---|
| macOS | `Tonearm.app` | `Tonearm.app/Contents/MacOS/tonearm-cli` | `Tonearm-<version>-macos-<arm64\|x86_64>.dmg` |
| Windows | `Tonearm.exe` | `tonearm-cli.exe` | `…-windows-x86_64-setup.exe` (installer) and `.zip` |
| Linux | `Tonearm` | `tonearm-cli` (`Tonearm-….AppImage cli …`) | `…-linux-x86_64.AppImage` and `.tar.gz` |

The command line is called `tonearm-cli` because macOS and Windows don't tell `Tonearm` from `tonearm`. Both
programs start the playback engine by running themselves again with `--tonearm-audio-service`. FFmpeg, ffprobe
and fpcalc sit in a `bin` folder next to the bundled data; Tonearm looks there first, after any path chosen in
**Settings → Tools** (`tonearm.tools.bundled_dirs`).

## Building

Each system builds for itself (PyInstaller doesn't cross-compile). GitHub Actions does all four
(`.github/workflows/package.yml`); to build on your own computer:

```bash
bash scripts/make_macos_app.sh            # macOS: sets up .venv-build, then runs packaging/build.py
```

Anywhere (Python 3.12, Node.js for the web UI):

```bash
python -m venv .venv-build && . .venv-build/bin/activate      # Windows: .venv-build\Scripts\activate
pip install -e ".[app]" cmake -c packaging/constraints.txt
python packaging/build.py                                     # --help for the options
```

`packaging/build.py` does this, in order:

1. Builds the web UI into `src/tonearm/server/static/` (`npm run build:server`), so `tonearm-cli web` works.
2. Puts FFmpeg, ffprobe, fpcalc and their licences in `build/tools/`:
   - **macOS:** `packaging/ffmpeg/build_macos.sh` compiles FFmpeg 9.1 with only what Tonearm uses: LAME (MP3),
     Opus, Vorbis, the SoX resampler (better resampling than FFmpeg's own), Apple's AAC encoder, FFmpeg's own
     lossless codecs. It's static (about 24 MB each for ffmpeg and ffprobe) and links to nothing outside macOS.
     It takes a few minutes the first time; later builds reuse `build/ffmpeg-macos-<arch>/`.
   - **Windows and Linux:** a dated GPL build from [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds).
   - **fpcalc:** Chromaprint's own release.

   Every download is checked against the SHA-256 written in the scripts.
3. Runs PyInstaller on `packaging/tonearm.spec`.
4. Checks the result with `packaging/smoke_test.py` (below).
5. Makes the download: a `.dmg` (macOS), an installer with [Inno Setup](https://jrsoftware.org/isinfo.php) and
   a `.zip` (Windows), an AppImage with [appimagetool](https://github.com/AppImage/appimagetool) and a `.tar.gz`
   (Linux). Without Inno Setup or appimagetool it makes the `.zip` / `.tar.gz` only.
6. With `--sources`: `dist/Tonearm-<version>-<system>-ffmpeg-source.tar`, the FFmpeg source to publish next to
   the downloads (see Licences).

### The smoke test

`python packaging/smoke_test.py dist/Tonearm.app` (or `dist/Tonearm`) runs the built programs the way a user
would, without a sound card: the command line must pick the bundled FFmpeg, convert to ALAC with the MD5 check, to
MP3, Opus, Vorbis and AAC, read tags back, play through the audio engine (Tonearm's test output), serve the web
version with its UI, and the desktop app must start and keep running. On macOS it also opens the app the way Finder
does, and on Windows the way Explorer does, and waits for its window. Every part runs even when one fails; on GitHub
the reasons are shown on the run's page.

## Oldest systems the builds run on

- **macOS 15** for CI builds. PySide6 decides it: 6.12 needs macOS 26, 6.10 and 6.11 need macOS 15, 6.9 needs
  macOS 12. `packaging/constraints.txt` keeps the app on PySide6 6.11. The build writes the real minimum into
  `Info.plist` (`LSMinimumSystemVersion`) from the libraries it collected.
- A Mac build made on your own Mac also takes that Mac's Python (and its OpenSSL), which is usually built for
  the macOS you run: it may only open on that version and later. Use the CI builds for releases.
- **Windows 10 and 11**, 64-bit.
- **Linux** with glibc 2.35 or newer (Ubuntu 22.04, Debian 12, Fedora 36 and later), x86_64.

## Signing

### macOS

Without a Developer ID the app gets an ad-hoc signature: it runs, but Gatekeeper refuses the first launch of a
downloaded copy until the user chooses **Open Anyway** in **System Settings → Privacy & Security**.

To sign and notarize, join the [Apple Developer Program](https://developer.apple.com/programs/) (US$99 a year),
then:

1. Create a **Developer ID Application** certificate and export it with its key as a `.p12` file.
2. In App Store Connect → Users and Access → Integrations, create an API key with the Developer role; download
   the `.p8` file and note its key ID and issuer ID.
3. Add these repository secrets (Settings → Secrets and variables → Actions):
   `MACOS_CERTIFICATE` (`base64 -i cert.p12`), `MACOS_CERTIFICATE_PASSWORD`, `MACOS_SIGNING_IDENTITY`
   (`Developer ID Application: Your Name (TEAMID)`), `MACOS_NOTARY_KEY` (`base64 -i AuthKey_….p8`),
   `MACOS_NOTARY_KEY_ID`, `MACOS_NOTARY_ISSUER`.

The workflow then signs every binary with the hardened runtime (`packaging/macos/entitlements.plist` holds the
one exception Python's audio callback needs), signs the `.dmg`, sends it to Apple's notary service and staples
the ticket. Locally, set `TONEARM_CODESIGN_IDENTITY`, `TONEARM_NOTARY_KEY`, `TONEARM_NOTARY_KEY_ID` and
`TONEARM_NOTARY_ISSUER` before running `packaging/build.py`.

### Windows

Not signed yet, so SmartScreen warns on first run (**More info → Run anyway**). Signing needs a code-signing
certificate (or Azure Trusted Signing); it would be one `signtool` step on `Tonearm.exe`, `tonearm-cli.exe` and
the installer in `package_windows()`.

## Releases

Run the workflow from the Actions tab to get the files as artifacts of the run. Push a tag (`git tag v0.2.0 &&
git push origin v0.2.0`) to also get a **draft** release with every file attached; nothing is published until
someone publishes the draft. Keep the tag and `version` in `pyproject.toml` the same.

## Licences

Tonearm is GPL-3.0-or-later, so it may ship FFmpeg built with `--enable-gpl --enable-version3`. Never add
`--enable-nonfree` or a non-free library (fdk-aac and the like): the result couldn't be distributed at all.

Each bundle carries the licences in `licenses/` (in `Contents/Resources/` on macOS, `_internal/` elsewhere):
Tonearm's, FFmpeg's and its libraries', fpcalc's, the fonts', and `THIRD-PARTY.txt` naming each part and where
its source is. The GPL also asks for FFmpeg's source next to the binaries: the release workflow attaches the
`…-ffmpeg-source.tar` files for that.

- macOS: that archive holds the exact source of FFmpeg and every library compiled in, and the build script.
- Windows and Linux: it holds FFmpeg's source at the commit FFmpeg-Builds built from. Those builds also compile
  in many other libraries (x264, x265, libvpx and more), whose sources aren't in it yet; FFmpeg-Builds' scripts
  name them. To close that gap, and to make these builds several times smaller, the next step is compiling our
  own small FFmpeg for Windows and Linux the way `build_macos.sh` does for macOS.

## Updating versions

- **FFmpeg on macOS and its libraries:** change the `SOURCES` list in `packaging/ffmpeg/build_macos.sh` (name,
  URL, SHA-256) and the version in its paths. Check FFmpeg's archive against its `.asc` signature before
  recording a new hash. CI rebuilds it because the script changed.
- **FFmpeg on Windows and Linux:** pick a newer `autobuild-…` release on FFmpeg-Builds, then update
  `FFMPEG_RELEASE`, `FFMPEG_COMMIT` and `FFMPEG` in `packaging/build.py` from its asset names and SHA-256
  digests. Take one from the last day of a month: FFmpeg-Builds keeps those for about two years, and deletes the
  others after two weeks. A build that says it couldn't download FFmpeg needs this.
- **fpcalc:** `FPCALC_RELEASE` and `FPCALC` in `packaging/build.py`.
- **appimagetool:** the URL and SHA-256 in the workflow.
