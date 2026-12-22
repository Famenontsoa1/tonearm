# PyInstaller spec for Tonearm on macOS, Windows and Linux. Run it through packaging/build.py, which first puts
# FFmpeg, ffprobe and fpcalc in build/tools/ and builds the web UI.
#
# One folder holds two programs sharing the same libraries:
#   Tonearm        the desktop app (Tonearm.app on macOS, Tonearm.exe on Windows)
#   tonearm-cli    the command line, including `tonearm-cli web` (a different name from the app's, because macOS
#                  and Windows don't tell "Tonearm" from "tonearm")
# Both run themselves again with --tonearm-audio-service to start the playback engine (see playback/client.py).
# FFmpeg & co. go in a `bin` folder next to the bundled data, where tonearm.tools.bundled_dirs() looks first.

import os
import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
HERE = ROOT / "packaging"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
TOOLS = Path(os.environ.get("TONEARM_TOOLS", ROOT / "build" / "tools"))
MAC = sys.platform == "darwin"
ICON = str(ROOT / "assets" / "tonearm.png")         # PyInstaller turns it into .icns / .ico (needs Pillow)
SIGN_ID = os.environ.get("TONEARM_CODESIGN_IDENTITY") or None   # macOS Developer ID; None: ad-hoc signature
ENTITLEMENTS = str(HERE / "macos" / "entitlements.plist") if MAC and SIGN_ID else None

if not (TOOLS / "bin").is_dir() or not any((TOOLS / "bin").iterdir()):
    raise SystemExit(f"No FFmpeg in {TOOLS / 'bin'}. Build with: python packaging/build.py")

tools = [(str(p), "bin") for p in sorted((TOOLS / "bin").iterdir()) if p.is_file()]
licences = [(str(ROOT / "LICENSE"), "licenses")]
licences += [(str(p), str(Path("licenses") / p.parent.relative_to(TOOLS / "licenses")))
             for p in sorted((TOOLS / "licenses").rglob("*")) if p.is_file()]
package_data = collect_data_files("tonearm")         # the desktop fonts, the web UI (tonearm/server/static)


def modules(skip: tuple[str, ...]) -> list[str]:
    return collect_submodules("tonearm", filter=lambda name: not name.startswith(skip))


common_excludes = ["tkinter", "pytest", "IPython"]

# Python's UTF-8 mode for both programs. A packaged Python ignores PYTHONUTF8 and PYTHONIOENCODING, so without
# this, on Windows, output sent to a pipe or a file uses the old code page (cp1252): "✓" and many file names come
# out as "?", and text read from FFmpeg is decoded wrongly.
utf8_mode = [("X utf8", None, "OPTION")]

app_analysis = Analysis(
    [str(HERE / "launch_desktop.py")],
    binaries=tools,
    datas=package_data + licences,
    hiddenimports=modules(("tonearm.server",)),
    runtime_hooks=[str(HERE / "rthook_portaudio.py")],
    excludes=common_excludes + ["tonearm.server", "starlette", "uvicorn"],
)
cli_analysis = Analysis(
    [str(HERE / "launch_cli.py")],
    hiddenimports=modules(("tonearm.desktop",)) + collect_submodules("uvicorn"),
    runtime_hooks=[str(HERE / "rthook_portaudio.py")],
    excludes=common_excludes + ["tonearm.desktop", "PySide6", "shiboken6"],
)

app_exe = EXE(
    PYZ(app_analysis.pure),
    app_analysis.scripts,
    utf8_mode,
    exclude_binaries=True,
    name="Tonearm",
    console=False,
    icon=ICON,
    codesign_identity=SIGN_ID,
    entitlements_file=ENTITLEMENTS,
)
cli_exe = EXE(
    PYZ(cli_analysis.pure),
    cli_analysis.scripts,
    utf8_mode,
    exclude_binaries=True,
    name="tonearm-cli",
    console=True,
    icon=ICON,
    codesign_identity=SIGN_ID,
    entitlements_file=ENTITLEMENTS,
)
folder = COLLECT(
    app_exe, cli_exe,
    app_analysis.binaries, app_analysis.datas,
    cli_analysis.binaries, cli_analysis.datas,
    name="Tonearm",
)


def oldest_macos(binaries) -> str:
    """The oldest macOS every bundled library runs on (Qt, Python and OpenSSL each set their own), for Info.plist."""
    import subprocess
    best = (11, 0)
    for _name, path, kind in binaries:
        if kind != "BINARY":
            continue
        words = subprocess.run(["otool", "-l", path], capture_output=True, text=True).stdout.split()
        for i, word in enumerate(words):
            if word in ("LC_BUILD_VERSION", "LC_VERSION_MIN_MACOSX"):
                key = "minos" if word == "LC_BUILD_VERSION" else "version"
                value = words[words.index(key, i) + 1]
                best = max(best, tuple(int(x) for x in value.split(".")[:2]))
                break
    return ".".join(map(str, best))


if MAC:
    app = BUNDLE(
        folder,
        name="Tonearm.app",
        icon=ICON,
        bundle_identifier="org.tonearm.app",
        version=VERSION,
        codesign_identity=SIGN_ID,
        entitlements_file=ENTITLEMENTS,
        info_plist={
            "CFBundleName": "Tonearm",
            "CFBundleDisplayName": "Tonearm",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSApplicationCategoryType": "public.app-category.music",
            "NSHighResolutionCapable": True,
            # PyInstaller copies `console` from the last program in the folder (tonearm-cli) and would mark the app
            # background-only: it would run with no Dock icon and never come to the front.
            "LSBackgroundOnly": False,
            "LSMinimumSystemVersion": oldest_macos(app_analysis.binaries + cli_analysis.binaries),
            "NSHumanReadableCopyright": "Tonearm contributors. GPL-3.0-or-later.",
        },
    )
