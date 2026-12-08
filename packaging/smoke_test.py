#!/usr/bin/env python3
"""Check a built Tonearm (dist/Tonearm.app or dist/Tonearm) the way a user would run it, without a sound card.

    python packaging/smoke_test.py dist/Tonearm.app

It uses only the programs inside the bundle: the command line must pick the bundled FFmpeg over any installed one, convert losslessly
with verification and to each lossy format, play through the audio engine (on Tonearm's test output), serve the web
version, and the desktop app must start and keep running. Settings go to a temporary folder.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

EXE = ".exe" if os.name == "nt" else ""


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("bundle", type=Path, help="dist/Tonearm.app or dist/Tonearm")
    p.add_argument("--no-web", action="store_true", help="the web UI wasn't built: only check the server answers")
    args = p.parse_args()

    bundle = args.bundle.resolve()
    folder = bundle / "Contents" / "MacOS" if bundle.suffix == ".app" else bundle
    cli, app = folder / f"tonearm-cli{EXE}", folder / f"Tonearm{EXE}"
    for exe in (cli, app):
        if not exe.is_file():
            return fail(f"{exe} is missing")

    work = Path(tempfile.mkdtemp(prefix="tonearm-smoke-"))
    env = {**os.environ, "TONEARM_CONFIG_DIR": str(work / "config"), "TONEARM_AUDIO_OUTPUT": "null",
           "PYTHONIOENCODING": "utf-8", "QT_QPA_PLATFORM": "offscreen"}

    def cli_run(*cmd: str, timeout: float = 120) -> str:
        r = subprocess.run([str(cli), *cmd], env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        out = r.stdout + r.stderr
        if r.returncode != 0:
            raise Failure(f"tonearm-cli {' '.join(cmd)} exited with {r.returncode}:\n{out}")
        return out

    try:
        out = cli_run("--version")
        check("version", "tonearm " in out, out)

        out = cli_run("doctor")
        for tool in ("ffmpeg", "ffprobe", "fpcalc"):
            line = next((ln for ln in out.splitlines() if ln.startswith(f"✓ {tool}:")), "")
            check(f"bundled {tool} is used", str(bundle) in line, out)

        ffmpeg = next(bundle.rglob(f"bin/ffmpeg{EXE}"))
        conf = subprocess.run([str(ffmpeg), "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
        for enc in ("flac", "alac", "libmp3lame", "libopus", "libvorbis"):
            check(f"FFmpeg has the {enc} encoder", f" {enc} " in conf, "")

        source = work / "tone.flac"
        subprocess.run([str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                        "-ar", "96000", "-sample_fmt", "s32", "-metadata", "title=Smoke test",
                        "-metadata", "artist=Tonearm", str(source)], check=True)

        out_dir = work / "out"
        out = cli_run("convert", "--to", "alac", "-o", str(out_dir), str(source))
        check("lossless conversion, verified", (out_dir / "tone.m4a").is_file(), out)
        for target, suffix in (("mp3", ".mp3"), ("opus", ".opus"), ("vorbis", ".ogg"), ("aac", ".m4a")):
            sub = out_dir / target
            out = cli_run("convert", "--to", target, "-o", str(sub), str(source))
            check(f"conversion to {target}", any(sub.glob(f"*{suffix}")), out)

        out = cli_run("info", "--json", str(source))
        check("tags read back", "Smoke test" in json.dumps(json.loads(out)), out)

        out = cli_run("play", str(source), timeout=60)
        check("playback through the audio engine", True, out)

        check_web(cli, env, built_ui=not args.no_web)
        check_desktop(app, env)
        if bundle.suffix == ".app":
            check_mac_launch(bundle, work)
    except Failure as e:
        return fail(str(e))
    print("All checks passed.")
    return 0


def check_web(cli: Path, env: dict, built_ui: bool) -> None:
    proc = subprocess.Popen([str(cli), "web", "--no-browser", "--port", "0"], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    try:
        url, seen, deadline = None, [], time.monotonic() + 60
        while url is None and time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            seen.append(line)
            m = re.search(r"running at (http://\S+)", line)
            url = m.group(1).rstrip("/") if m else None
        if url is None:
            raise Failure("tonearm-cli web didn't start:\n" + "".join(seen))
        status = json.loads(urllib.request.urlopen(url + "/api/status", timeout=10).read())
        check("web server answers", "version" in status, str(status))
        page = urllib.request.urlopen(url + "/", timeout=10).read().decode("utf-8", "replace")
        if built_ui:
            check("web UI is included", "/assets/" in page, page[:500])
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


def check_desktop(app: Path, env: dict) -> None:
    proc = subprocess.Popen([str(app)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        proc.wait(15)
        out = proc.stdout.read().decode("utf-8", "replace")
        raise Failure(f"the desktop app quit by itself (exit {proc.returncode}):\n{out}")
    except subprocess.TimeoutExpired:
        check("desktop app starts and keeps running", True, "")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()


def check_mac_launch(bundle: Path, work: Path) -> None:
    """Open the app the way Finder does: it must become a regular app (Dock icon, comes to the front), which
    starting its program directly, as check_desktop does, doesn't show."""
    import plistlib
    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    check("app isn't marked background-only", not info.get("LSBackgroundOnly") and not info.get("LSUIElement"),
          str(info))
    subprocess.run(["open", "-n", "-g", "--env", f"TONEARM_CONFIG_DIR={work / 'config'}",
                    "--env", "TONEARM_AUDIO_OUTPUT=null", str(bundle)], check=True)
    pid, kind, deadline = None, None, time.monotonic() + 30
    while kind is None and time.monotonic() < deadline:
        time.sleep(1)
        listing = subprocess.run(["lsappinfo", "list"], capture_output=True, text=True).stdout
        for block in re.split(r"\n(?=\s*\d+\) )", listing):
            if f'bundle path="{bundle}"' in block:
                m = re.search(r'pid = (\d+).*?type="(\w+)"', block)
                if m:
                    pid, kind = int(m.group(1)), m.group(2)
    try:
        check("app opened from Finder is a regular app", kind == "Foreground", f"LaunchServices type: {kind}")
    finally:
        if pid:
            subprocess.run(["kill", str(pid)])


class Failure(Exception):
    pass


def check(what: str, ok: bool, detail: str) -> None:
    if not ok:
        raise Failure(f"{what}: failed\n{detail}")
    print(f"ok  {what}", flush=True)


def fail(message: str) -> int:
    print(f"FAILED  {message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
