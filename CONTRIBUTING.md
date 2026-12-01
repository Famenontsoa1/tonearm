# Contributing to Tonearm

Thanks for helping. Tonearm's promise is simple: it never changes the sound of a file by accident.
Changes are welcome as long as they keep that promise.

## Setting up

```bash
git clone https://github.com/Famenontsoa1/tonearm.git
cd tonearm
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

You need FFmpeg on your path (`brew install ffmpeg` on a Mac, `sudo apt install ffmpeg` on
Debian/Ubuntu). `python scripts/make_demo_library.py /tmp/tonearm-demo` builds a small library
with tagged albums and a few problem files to try things on.

## Before you open a pull request

- Add or update tests for engine changes. The test suite makes its own audio with FFmpeg.
- Anything that can change audio must say so before it runs, and lossless paths must stay verified.
- Keep the engine (`src/tonearm/*.py`) free of Qt and web code; the desktop app and the web
  version both build on it. See `docs/architecture.md`.
- Interface text: plain and specific, sentence case, buttons named after what they do.
- `python -m pyflakes src tests scripts` should report nothing.

## Reporting a problem

Open an issue with what you did, what you expected and what happened. For a wrong verdict or a
conversion problem, `tonearm info <file>` output helps a lot.

By contributing you agree that your contribution is licensed under GPL-3.0-or-later, like the rest
of the project.
