#!/usr/bin/env bash
# Build the FFmpeg that ships inside Tonearm.app: static ffmpeg + ffprobe for this Mac's architecture, with only
# what Tonearm uses (MP3 via LAME, Opus, Vorbis, SoX resampler, Apple's AAC encoder, FFmpeg's own codecs).
#
#     bash packaging/ffmpeg/build_macos.sh            # needs Xcode command line tools, cmake and pkg-config
#
# Output: build/ffmpeg-macos-<arch>/bin/{ffmpeg,ffprobe}, plus sources/ (the exact source archives, for the GPL
# source offer) and BUILDINFO.txt (versions and the configure line). Every download is checked against a SHA-256
# written below; FFmpeg's archive was also checked against its release signature when the hash was recorded.
#
# Licence: FFmpeg is built with --enable-gpl --enable-version3, so the binaries are GPL-3.0-or-later, the same
# licence as Tonearm. Nothing non-free (fdk-aac and the like) goes in: that would make the app undistributable.
set -euo pipefail
cd "$(dirname "$0")/../.."
REPO="$PWD"

ARCH="$(uname -m)"
OUT="$PWD/build/ffmpeg-macos-$ARCH"
WORK="$PWD/build/ffmpeg-work-$ARCH"
PREFIX="$WORK/prefix"
export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-12.0}"
JOBS="$(sysctl -n hw.ncpu)"

# name | url | sha256
SOURCES=(
  "ffmpeg-9.1.tar.xz|https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz|1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
  "lame-3.100.tar.gz|https://downloads.sourceforge.net/project/lame/lame/3.100/lame-3.100.tar.gz|ddfe36cab873794038ae2c1210557ad34857a4b6bdc515785d1da9e175b1da1e"
  "opus-1.6.1.tar.gz|https://downloads.xiph.org/releases/opus/opus-1.6.1.tar.gz|6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1"
  "libogg-1.3.6.tar.xz|https://downloads.xiph.org/releases/ogg/libogg-1.3.6.tar.xz|5c8253428e181840cd20d41f3ca16557a9cc04bad4a3d04cce84808677fa1061"
  "libvorbis-1.3.7.tar.xz|https://downloads.xiph.org/releases/vorbis/libvorbis-1.3.7.tar.xz|b33cc4934322bcbf6efcbacf49e3ca01aadbea4114ec9589d1b1e9d20f72954b"
  "soxr-0.1.3-Source.tar.xz|https://downloads.sourceforge.net/project/soxr/soxr-0.1.3-Source.tar.xz|b111c15fdc8c029989330ff559184198c161100a59312f5dc19ddeb9b5a15889"
)

for tool in cmake pkg-config make cc; do
  command -v "$tool" >/dev/null || { echo "Building FFmpeg needs $tool. (cmake: pip install cmake)"; exit 1; }
done

rm -rf "$WORK" "$OUT"
mkdir -p "$WORK/src" "$PREFIX" "$OUT/bin" "$OUT/sources"

for entry in "${SOURCES[@]}"; do
  IFS='|' read -r name url sha <<<"$entry"
  file="$OUT/sources/$name"
  cached="${TONEARM_SOURCE_CACHE:-}/$name"
  if [[ -n "${TONEARM_SOURCE_CACHE:-}" && -f "$cached" ]]; then cp "$cached" "$file"; else
    echo "Downloading $name"
    curl -fsSL --retry 4 -o "$file" "$url"
  fi
  got="$(shasum -a 256 "$file" | cut -d' ' -f1)"
  [[ "$got" == "$sha" ]] || { echo "$name: SHA-256 is $got, expected $sha. Not building from it."; exit 1; }
  tar -xf "$file" -C "$WORK/src"
done

export PKG_CONFIG_LIBDIR="$PREFIX/lib/pkgconfig"     # only our libraries, never Homebrew's
export PKG_CONFIG_PATH="$PKG_CONFIG_LIBDIR"
export CFLAGS="-O2 -arch $ARCH -mmacosx-version-min=$MACOSX_DEPLOYMENT_TARGET -I$PREFIX/include"
export LDFLAGS="-arch $ARCH -mmacosx-version-min=$MACOSX_DEPLOYMENT_TARGET -L$PREFIX/lib"
static=(--prefix="$PREFIX" --disable-shared --enable-static)
LOG="$WORK/build.log"

# Run a build step quietly; on failure show the end of its log.
run() { "$@" >>"$LOG" 2>&1 || { echo "Failed: $*"; tail -40 "$LOG"; exit 1; }; }

echo "Building LAME"
cd "$WORK/src/lame-3.100"
sed -i '' '/lame_init_old/d' include/libmp3lame.sym      # a symbol 3.100 lists but no longer has
run ./configure "${static[@]}" --disable-frontend --disable-decoder
run make -j"$JOBS"; run make install

echo "Building Opus"
cd "$WORK/src/opus-1.6.1"
run ./configure "${static[@]}" --disable-doc --disable-extra-programs
run make -j"$JOBS"; run make install

echo "Building Ogg and Vorbis"
cd "$WORK/src/libogg-1.3.6"
run ./configure "${static[@]}"
run make -j"$JOBS"; run make install
cd "$WORK/src/libvorbis-1.3.7"
sed -i '' 's/ -force_cpusubtype_ALL//g' configure       # an old Apple flag today's linker refuses
run ./configure "${static[@]}" --with-ogg="$PREFIX" --disable-docs --disable-examples
run make -j"$JOBS"; run make install

echo "Building the SoX resampler"
run cmake -S "$WORK/src/soxr-0.1.3-Source" -B "$WORK/soxr-build" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$PREFIX" -DCMAKE_OSX_ARCHITECTURES="$ARCH" -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
  -DBUILD_SHARED_LIBS=OFF -DBUILD_TESTS=OFF -DBUILD_EXAMPLES=OFF -DWITH_OPENMP=OFF -DWITH_LSR_BINDINGS=OFF
run cmake --build "$WORK/soxr-build" -j"$JOBS"; run cmake --install "$WORK/soxr-build"

echo "Building FFmpeg (a few minutes)"
cd "$WORK/src/ffmpeg-9.1"
asm=()
if [[ "$ARCH" == "x86_64" ]] && ! command -v nasm >/dev/null; then
  echo "nasm not found: building without x86 assembly (slower). brew install nasm to fix."
  asm=(--disable-x86asm)
fi
CONFIGURE=(
  --prefix="$WORK/ffmpeg-out" --arch="$ARCH" --cc=clang
  --enable-gpl --enable-version3
  --disable-autodetect --enable-audiotoolbox --enable-zlib
  --enable-libmp3lame --enable-libopus --enable-libvorbis --enable-libsoxr
  --disable-shared --enable-static --disable-ffplay --disable-doc --disable-network --disable-debug
  --pkg-config-flags=--static
  --extra-cflags="-I$PREFIX/include -mmacosx-version-min=$MACOSX_DEPLOYMENT_TARGET"
  --extra-ldflags="-L$PREFIX/lib -mmacosx-version-min=$MACOSX_DEPLOYMENT_TARGET"
  "${asm[@]+"${asm[@]}"}"
)
unset CFLAGS LDFLAGS                                     # FFmpeg takes them through --extra-*
./configure "${CONFIGURE[@]}" >>"$LOG" 2>&1 || { echo "FFmpeg's configure failed:"; tail -30 ffbuild/config.log; exit 1; }
run make -j"$JOBS"
cp ffmpeg ffprobe "$OUT/bin/"
strip "$OUT/bin/ffmpeg" "$OUT/bin/ffprobe"

# Only system libraries may remain: anything from Homebrew or our prefix would break on other Macs.
for b in "$OUT/bin/ffmpeg" "$OUT/bin/ffprobe"; do
  if otool -L "$b" | tail -n +2 | grep -vE '^\s+(/usr/lib/|/System/Library/)'; then
    echo "$b links to a library outside macOS (above). Not using it."; exit 1
  fi
done

{
  echo "FFmpeg 9.1 for Tonearm, macOS $ARCH, built $(date -u +%Y-%m-%d) for macOS $MACOSX_DEPLOYMENT_TARGET and later"
  echo "Sources (in sources/): ${SOURCES[*]%%|*}"
  echo "configure ${CONFIGURE[*]}" | sed "s|$WORK|<build>|g; s|$REPO|<repo>|g"
  "$OUT/bin/ffmpeg" -hide_banner -version | head -1
} >"$OUT/BUILDINFO.txt"
# The licence of every part, kept with the binaries.
mkdir -p "$OUT/licenses"
cp "$WORK/src/ffmpeg-9.1/COPYING.GPLv3" "$OUT/licenses/FFmpeg-COPYING.GPLv3"
cp "$WORK/src/ffmpeg-9.1/COPYING.LGPLv2.1" "$OUT/licenses/FFmpeg-COPYING.LGPLv2.1"
cp "$WORK/src/lame-3.100/COPYING" "$OUT/licenses/LAME-COPYING"
cp "$WORK/src/opus-1.6.1/COPYING" "$OUT/licenses/Opus-COPYING"
cp "$WORK/src/libogg-1.3.6/COPYING" "$OUT/licenses/libogg-COPYING"
cp "$WORK/src/libvorbis-1.3.7/COPYING" "$OUT/licenses/libvorbis-COPYING"
cp "$WORK/src/soxr-0.1.3-Source/LICENCE" "$OUT/licenses/soxr-LICENCE"
cp "$WORK/src/soxr-0.1.3-Source/COPYING.LGPL" "$OUT/licenses/soxr-COPYING.LGPL"
rm -rf "$WORK"
echo "Built $OUT/bin/ffmpeg and ffprobe"
