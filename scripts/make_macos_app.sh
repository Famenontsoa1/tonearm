#!/usr/bin/env bash
# Build Tonearm.app and a .dmg on this Mac, with FFmpeg inside. Run it from anywhere:
#     bash scripts/make_macos_app.sh
# The work is done by packaging/build.py (see packaging/README.md); this sets up its Python environment first.
# The first build also compiles FFmpeg (a few minutes); later builds reuse it.
set -euo pipefail
cd "$(dirname "$0")/.."

[[ -d .venv-build ]] || python3 -m venv .venv-build
source .venv-build/bin/activate
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -e ".[app]" cmake -c packaging/constraints.txt
python packaging/build.py "$@"
