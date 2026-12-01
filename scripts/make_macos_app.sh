#!/usr/bin/env bash
# Build Tonearm.app on macOS. Run it on your Mac from the project folder:
#     bash scripts/make_macos_app.sh
# The app still uses the FFmpeg you installed with Homebrew (brew install ffmpeg chromaprint).
set -euo pipefail
cd "$(dirname "$0")/.."

python3 -m venv .venv-build
source .venv-build/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[app]"

# App icon: PNG -> .icns with Apple's own tools
mkdir -p build/tonearm.iconset
for s in 16 32 128 256 512; do
  sips -z "$s" "$s" assets/tonearm.png --out "build/tonearm.iconset/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2))
  sips -z "$d" "$d" assets/tonearm.png --out "build/tonearm.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns build/tonearm.iconset -o build/tonearm.icns

pyinstaller --noconfirm --windowed --name Tonearm \
  --icon build/tonearm.icns \
  --osx-bundle-identifier org.tonearm.app \
  --collect-submodules tonearm \
  --collect-data tonearm \
  --hidden-import sounddevice \
  scripts/launch_desktop.py

echo
echo "Built dist/Tonearm.app — drag it into Applications."
echo "First launch: right-click the app and choose Open (it isn't signed with an Apple developer ID)."
