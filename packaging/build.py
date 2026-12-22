#!/usr/bin/env python3
"""Build Tonearm's desktop app for the computer this runs on, with FFmpeg inside.

    python -m venv .venv-build && . .venv-build/bin/activate     (Windows: .venv-build\\Scripts\\activate)
    pip install -e ".[app]" cmake -c packaging/constraints.txt
    python packaging/build.py

What it makes, in dist/:
    macOS     Tonearm.app and Tonearm-<version>-macos-<arch>.dmg
    Windows   Tonearm\\ (Tonearm.exe + tonearm-cli.exe), a .zip of it, and an installer if Inno Setup is installed
    Linux     Tonearm/ (Tonearm + tonearm-cli), a .tar.gz of it, and an AppImage if appimagetool is found

Steps: build the web UI (npm), put FFmpeg, ffprobe and fpcalc in build/tools/ (macOS: compiled by
packaging/ffmpeg/build_macos.sh; Windows and Linux: FFmpeg-Builds' GPL builds; fpcalc: Chromaprint's releases),
run PyInstaller on packaging/tonearm.spec, make the installer, then check the result with packaging/smoke_test.py.
Every download is checked against the SHA-256 below.

macOS signing and notarization happen only when these are set (otherwise the app gets an ad-hoc signature):
    TONEARM_CODESIGN_IDENTITY   "Developer ID Application: Name (TEAMID)", in the keychain
    TONEARM_NOTARY_KEY, TONEARM_NOTARY_KEY_ID, TONEARM_NOTARY_ISSUER
                                an App Store Connect API key (.p8 file path), its key ID and issuer ID
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "packaging"
BUILD = ROOT / "build"
DIST = ROOT / "dist"
TOOLS = BUILD / "tools"
DOWNLOADS = BUILD / "downloads"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]

# FFmpeg 9.1 for Windows and Linux: a dated build from https://github.com/FFmpeg-Builds/FFmpeg-Builds (GPL variant:
# no non-free codecs). To update, pick a newer autobuild-… release and copy the asset names and SHA-256 digests.
# Take one from the last day of a month: those are kept for about two years, the other days only for two weeks.
FFMPEG_RELEASE = "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/"
FFMPEG_COMMIT = "b19b76de55"        # the FFmpeg source these builds come from (release/9.1 branch)
FFMPEG = {
    "windows-x86_64": ("ffmpeg-n9.1-7-gb19b76de55-win64-gpl-9.1.zip",
                       "9eed0a1d7afe36f2ecb44c03104a545c62ef87cc017f7d862ea18bffe0204a14"),
    "linux-x86_64": ("ffmpeg-n9.1-7-gb19b76de55-linux64-gpl-9.1.tar.xz",
                     "1baa4ab43583a6c9882e7c7e61ed3bf16f8f09254c9a4265d616c30fe1fdf173"),
}
# fpcalc (AcoustID fingerprints) from https://github.com/acoustid/chromaprint/releases
FPCALC_RELEASE = "https://github.com/acoustid/chromaprint/releases/download/v1.6.2/"
FPCALC = {
    "macos-arm64": ("chromaprint-fpcalc-1.6.2-macos-arm64.tar.gz",
                    "f3bc56cb42d89a01237bb3f3629329e4ec75f7c1b0217acf6e9bf952ac47979b"),
    "macos-x86_64": ("chromaprint-fpcalc-1.6.2-macos-x86_64.tar.gz",
                     "5f7b21964163e9e1719ca76d89e71873e2bdba87e9c01d1bcb06da67132da2bb"),
    "windows-x86_64": ("chromaprint-fpcalc-1.6.2-windows-x86_64.zip",
                       "b74369726676670af3ab0eadff45f960cf969fdf4a87a971ba37eaf8d530e874"),
    "linux-x86_64": ("chromaprint-fpcalc-1.6.2-linux-x86_64.tar.gz",
                     "c968ad4a0821592a79b158fb2e1f46cbe0a22a0a1dbc0743c67d68e75d15d2bb"),
}

EXE = ".exe" if os.name == "nt" else ""


def say(text: str) -> None:
    print(f"==> {text}", flush=True)


def run(cmd: list, **kw) -> None:
    """Run a build step, showing its output; if it fails, stop with the end of that output in the message."""
    cmd = [str(c) for c in cmd]
    print("    $ " + " ".join(cmd), flush=True)
    env = {**kw.pop("env", os.environ), "PYTHONUTF8": "1"}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", env=env, **kw)
    tail: collections.deque[str] = collections.deque(maxlen=40)
    for line in proc.stdout:
        print(line, end="", flush=True)
        tail.append(line)
    if proc.wait() != 0:
        name = " ".join(Path(c).name for c in cmd[:3])
        raise SystemExit(f"{name} failed (exit code {proc.returncode}). The end of its output:\n{''.join(tail)}")


def platform_key() -> str:
    system = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "x64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    return f"{system}-{arch}"


# --------------------------------------------------------------------------- downloads


def download(base: str, name: str, sha256: str) -> Path:
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    dest = DOWNLOADS / name
    if not dest.is_file() or _sha256(dest) != sha256:
        say(f"Downloading {name}")
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            with urllib.request.urlopen(base + name, timeout=120) as r, open(tmp, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
        except urllib.error.HTTPError as e:
            raise SystemExit(f"Couldn't download {base + name}: {e}. If that release is gone, choose a newer one "
                             "(packaging/README.md, Updating versions).") from None
        tmp.replace(dest)
    got = _sha256(dest)
    if got != sha256:
        dest.unlink()
        raise SystemExit(f"{name}: SHA-256 is {got}, expected {sha256}. Not using it.")
    return dest


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def extract(archive: Path, wanted: dict[str, Path]) -> None:
    """Copy the archive members whose file names are the keys of `wanted` to the paths given."""
    found: set[str] = set()
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                base = info.filename.rsplit("/", 1)[-1]
                if base in wanted and base not in found:
                    wanted[base].write_bytes(z.read(info))
                    found.add(base)
    else:
        with tarfile.open(archive) as t:
            for member in t.getmembers():
                base = member.name.rsplit("/", 1)[-1]
                if member.isfile() and base in wanted and base not in found:
                    wanted[base].write_bytes(t.extractfile(member).read())
                    found.add(base)
    missing = set(wanted) - found
    if missing:
        raise SystemExit(f"{archive.name} has no {', '.join(sorted(missing))}.")
    for path in wanted.values():
        path.chmod(0o755)


# --------------------------------------------------------------------------- steps


def build_web(required: bool) -> bool:
    """Build the web UI; False when it was left out because npm isn't installed."""
    npm = shutil.which("npm")
    if not npm:
        if required:
            raise SystemExit("Building the web UI needs Node.js (npm). Install it, or pass --skip-web.")
        say("npm not found: the bundle's `tonearm-cli web` will show a placeholder page")
        return False
    say("Building the web UI")
    web = ROOT / "web"
    if not (web / "node_modules").is_dir():
        run([npm, "ci"], cwd=web)
    run([npm, "run", "build:server"], cwd=web)
    return True


def prepare_tools(key: str) -> None:
    say(f"Collecting FFmpeg, ffprobe and fpcalc for {key}")
    shutil.rmtree(TOOLS, ignore_errors=True)
    bin_dir, lic = TOOLS / "bin", TOOLS / "licenses"
    bin_dir.mkdir(parents=True)
    (lic / "ffmpeg").mkdir(parents=True)

    if key.startswith("macos"):
        arch = key.split("-", 1)[1]
        built = BUILD / f"ffmpeg-macos-{arch}"
        if not (built / "bin" / "ffmpeg").is_file():
            say("Compiling FFmpeg (once; later builds reuse it)")
            run(["bash", HERE / "ffmpeg" / "build_macos.sh"])
        for name in ("ffmpeg", "ffprobe"):
            shutil.copy2(built / "bin" / name, bin_dir / name)
        shutil.copy2(built / "BUILDINFO.txt", lic / "ffmpeg" / "BUILDINFO.txt")
        for f in (built / "licenses").iterdir():
            shutil.copy2(f, lic / "ffmpeg" / f.name)
        sources = "the source archives listed in BUILDINFO.txt (published with each release)"
    else:
        if key not in FFMPEG:
            raise SystemExit(f"No FFmpeg build is set up for {key}.")
        archive = download(FFMPEG_RELEASE, *FFMPEG[key])
        extract(archive, {f"ffmpeg{EXE}": bin_dir / f"ffmpeg{EXE}", f"ffprobe{EXE}": bin_dir / f"ffprobe{EXE}",
                          "LICENSE.txt": lic / "ffmpeg" / "LICENSE.txt"})
        (lic / "ffmpeg" / "BUILDINFO.txt").write_text(
            f"FFmpeg 9.1 for Tonearm, {key}: {FFMPEG_RELEASE}{FFMPEG[key][0]}\n"
            f"SHA-256 {FFMPEG[key][1]}\nBuilt by https://github.com/FFmpeg-Builds/FFmpeg-Builds from FFmpeg "
            f"commit {FFMPEG_COMMIT} (https://github.com/FFmpeg/FFmpeg/tree/{FFMPEG_COMMIT}).\n", encoding="utf-8")
        sources = (f"FFmpeg at commit {FFMPEG_COMMIT} (published with each release) and the build scripts at "
                   "https://github.com/FFmpeg-Builds/FFmpeg-Builds")

    fp_archive = download(FPCALC_RELEASE, *FPCALC[key])
    extract(fp_archive, {f"fpcalc{EXE}": bin_dir / f"fpcalc{EXE}"})

    (lic / "THIRD-PARTY.txt").write_text(f"""Tonearm {VERSION} ships these programs, unchanged, in its `bin` folder:

FFmpeg and ffprobe (https://ffmpeg.org), licensed under the GNU GPL version 3 or later as built here
(--enable-gpl --enable-version3); see ffmpeg/. Corresponding source: {sources}.

fpcalc from Chromaprint 1.6.2 (https://github.com/acoustid/chromaprint), MIT licence; it includes parts of
FFmpeg under the GNU LGPL 2.1. Source: {FPCALC_RELEASE}chromaprint-1.6.2.tar.gz

Tonearm itself is GPL-3.0-or-later (LICENSE). Its desktop app uses Qt for Python (PySide6, LGPL-3.0) and
the fonts listed in OFL-*.txt (SIL Open Font License); playback uses PortAudio (MIT) through sounddevice.
""", encoding="utf-8")
    for f in (ROOT / "src" / "tonearm" / "desktop" / "fonts").glob("OFL-*.txt"):
        shutil.copy2(f, lic / f.name)


def run_pyinstaller() -> None:
    say("Running PyInstaller")
    shutil.rmtree(DIST / "Tonearm", ignore_errors=True)
    shutil.rmtree(DIST / "Tonearm.app", ignore_errors=True)
    run([sys.executable, "-m", "PyInstaller", HERE / "tonearm.spec", "--noconfirm", "--clean",
         "--distpath", DIST, "--workpath", BUILD / "pyinstaller"], env={**os.environ, "TONEARM_TOOLS": str(TOOLS)})


def package_macos(key: str) -> list[Path]:
    app = DIST / "Tonearm.app"
    run(["codesign", "--verify", "--deep", "--strict", app])
    identity = os.environ.get("TONEARM_CODESIGN_IDENTITY")
    dmg = DIST / f"Tonearm-{VERSION}-{key}.dmg"
    say(f"Making {dmg.name}")
    stage = BUILD / "dmg"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    run(["ditto", app, stage / "Tonearm.app"])                   # ditto keeps signatures and symlinks intact
    (stage / "Applications").symlink_to("/Applications")
    dmg.unlink(missing_ok=True)
    run(["hdiutil", "create", "-volname", f"Tonearm {VERSION}", "-srcfolder", stage, "-fs", "HFS+",
         "-format", "UDZO", "-ov", dmg])
    if identity:
        run(["codesign", "--force", "--timestamp", "--sign", identity, dmg])
        key_file, key_id, issuer = (os.environ.get(k) for k in
                                    ("TONEARM_NOTARY_KEY", "TONEARM_NOTARY_KEY_ID", "TONEARM_NOTARY_ISSUER"))
        if key_file and key_id and issuer:
            say("Notarizing (this waits for Apple, usually a few minutes)")
            run(["xcrun", "notarytool", "submit", dmg, "--key", key_file, "--key-id", key_id, "--issuer", issuer,
                 "--wait"])
            run(["xcrun", "stapler", "staple", dmg])
        else:
            say("Signed but not notarized: TONEARM_NOTARY_KEY, _KEY_ID and _ISSUER aren't all set")
    else:
        say("Not signed with a Developer ID: on first launch, people open it from System Settings > "
            "Privacy & Security > Open Anyway")
    return [dmg]


def package_windows(key: str) -> list[Path]:
    folder = DIST / "Tonearm"
    out = [Path(shutil.make_archive(str(DIST / f"Tonearm-{VERSION}-{key}"), "zip", DIST, "Tonearm"))]
    iscc = shutil.which("iscc") or next((str(p) for p in (
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe") if p.is_file()),
        None)
    if iscc:
        say("Making the installer")
        from PIL import Image
        icon = BUILD / "tonearm.ico"
        Image.open(ROOT / "assets" / "tonearm.png").save(icon, sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
        run([iscc, f"/DAppVersion={VERSION}", f"/DSourceDir={folder}", f"/DOutputDir={DIST}", f"/DIconFile={icon}",
             f"/DOutputName=Tonearm-{VERSION}-{key}-setup", HERE / "windows" / "tonearm.iss"])
        out.append(DIST / f"Tonearm-{VERSION}-{key}-setup.exe")
    else:
        say("Inno Setup not found: made the zip only (install it with: winget install JRSoftware.InnoSetup)")
    return out


def package_linux(key: str) -> list[Path]:
    out = [Path(shutil.make_archive(str(DIST / f"Tonearm-{VERSION}-{key}"), "gztar", DIST, "Tonearm"))]
    tool = os.environ.get("APPIMAGETOOL") or shutil.which("appimagetool")
    if not tool:
        say("appimagetool not found: made the .tar.gz only (set APPIMAGETOOL to its path)")
        return out
    say("Making the AppImage")
    appdir = BUILD / "Tonearm.AppDir"
    shutil.rmtree(appdir, ignore_errors=True)
    shutil.copytree(DIST / "Tonearm", appdir / "usr" / "lib" / "tonearm", symlinks=True)
    shutil.copy2(HERE / "linux" / "AppRun", appdir / "AppRun")
    (appdir / "AppRun").chmod(0o755)
    shutil.copy2(HERE / "linux" / "org.tonearm.Tonearm.desktop", appdir / "org.tonearm.Tonearm.desktop")
    shutil.copy2(ROOT / "assets" / "tonearm.png", appdir / "tonearm.png")
    icons = appdir / "usr" / "share" / "icons" / "hicolor" / "512x512" / "apps"
    icons.mkdir(parents=True)
    shutil.copy2(ROOT / "assets" / "tonearm.png", icons / "tonearm.png")
    image = DIST / f"Tonearm-{VERSION}-{key}.AppImage"
    arch = {"x86_64": "x86_64", "arm64": "aarch64"}[key.split("-", 1)[1]]
    run([tool, "--no-appstream", appdir, image], env={**os.environ, "ARCH": arch})
    out.append(image)
    return out


def collect_sources(key: str) -> Path:
    """The FFmpeg source that the bundled binaries were built from, to publish next to them (GPL section 6)."""
    out = DIST / f"Tonearm-{VERSION}-{key}-ffmpeg-source.tar"
    say(f"Collecting the FFmpeg source in {out.name}")
    with tarfile.open(out, "w") as t:
        if key.startswith("macos"):
            built = BUILD / f"ffmpeg-macos-{key.split('-', 1)[1]}"
            for f in sorted((built / "sources").iterdir()):
                t.add(f, arcname=f"sources/{f.name}")
            t.add(built / "BUILDINFO.txt", arcname="BUILDINFO.txt")
            t.add(HERE / "ffmpeg" / "build_macos.sh", arcname="build_macos.sh")
        else:
            name = f"ffmpeg-{FFMPEG_COMMIT}.tar.gz"
            archive = DOWNLOADS / name
            if not archive.is_file():
                say(f"Downloading {name}")
                with urllib.request.urlopen(f"https://github.com/FFmpeg/FFmpeg/archive/{FFMPEG_COMMIT}.tar.gz",
                                            timeout=300) as r, open(archive, "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
            t.add(archive, arcname=f"sources/{name}")
            t.add(TOOLS / "licenses" / "ffmpeg" / "BUILDINFO.txt", arcname="BUILDINFO.txt")
    return out


def main() -> int:
    p = argparse.ArgumentParser(description="Build Tonearm's desktop app for this computer.")
    p.add_argument("--skip-web", action="store_true", help="don't build the web UI (needs Node.js)")
    p.add_argument("--skip-tools", action="store_true", help="reuse build/tools from the last build")
    p.add_argument("--no-package", action="store_true", help="stop after PyInstaller (no dmg, installer, AppImage)")
    p.add_argument("--no-test", action="store_true", help="skip the smoke test of the result")
    p.add_argument("--sources", action="store_true", help="also write the FFmpeg source archive for a release")
    args = p.parse_args()

    key = platform_key()
    say(f"Tonearm {VERSION} for {key}")
    has_web = not args.skip_web and build_web(required=bool(os.environ.get("CI")))
    if not (args.skip_tools and (TOOLS / "bin").is_dir()):
        prepare_tools(key)
    run_pyinstaller()
    built = DIST / ("Tonearm.app" if key.startswith("macos") else "Tonearm")
    if not args.no_test:
        say("Checking the result")
        run([sys.executable, HERE / "smoke_test.py", built] + ([] if has_web else ["--no-web"]))
    made = [built]
    if not args.no_package:
        package = {"macos": package_macos, "windows": package_windows, "linux": package_linux}[key.split("-")[0]]
        made += package(key)
    if args.sources:
        made.append(collect_sources(key))
    say("Done:\n" + "\n".join(f"    {m.relative_to(ROOT)}" for m in made))
    return 0


def annotate(message: str) -> None:
    """Put the reason of a failure on the GitHub Actions run page, readable without opening the log."""
    text = message[-3500:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
    sys.stdout.flush()
    sys.stdout.buffer.write(f"::error title=Packaging failed::{text}\n".encode())
    sys.stdout.flush()


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")       # a Windows console or log may not have every character
    try:
        sys.exit(main())
    except SystemExit as e:
        if isinstance(e.code, str) and os.environ.get("GITHUB_ACTIONS"):
            annotate(e.code)
        raise
