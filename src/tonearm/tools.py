"""Finding and running the external tools Tonearm relies on (ffmpeg, ffprobe, fpcalc).

Everything that touches audio data goes through FFmpeg. This module knows where
to look for the binaries (a path chosen in Settings, then the copies a packaged
Tonearm ships with, then PATH and Homebrew locations, which GUI apps on macOS do
not get on their PATH), how to run them with cancellation and progress
reporting, and how to turn failures into readable errors.
"""

from __future__ import annotations

import collections
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Iterable, Sequence

INSTALL_HINTS = {
    "ffmpeg": "Install FFmpeg. On macOS: `brew install ffmpeg`. On Windows: `winget install Gyan.FFmpeg`.",
    "ffprobe": "ffprobe ships with FFmpeg. On macOS: `brew install ffmpeg`.",
    "fpcalc": "fpcalc ships with Chromaprint. On macOS: `brew install chromaprint`.",
}

if os.name == "nt":
    _EXTRA_DIRS = [
        r"C:\ffmpeg\bin",
        str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ffmpeg" / "bin"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links"),
    ]
else:
    # Homebrew on Apple Silicon, Homebrew on Intel / manual installs, MacPorts, system.
    _EXTRA_DIRS = ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin", "/usr/bin"]



def bundled_dirs() -> list[Path]:
    """Where a packaged Tonearm keeps the FFmpeg, ffprobe and fpcalc it ships with (none when run from source).

    PyInstaller unpacks data next to the program (`_internal/` on Windows and Linux, `Contents/Frameworks/` in the
    macOS app); the build puts the tools in a `bin` folder there (see packaging/tonearm.spec)."""
    if not getattr(sys, "frozen", False):
        return []
    base = getattr(sys, "_MEIPASS", None)
    dirs = [Path(base) / "bin"] if base else []
    return dirs + [Path(sys.executable).resolve().parent / "bin"]


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class ToolNotFound(RuntimeError):
    """A required external program is not installed or not configured."""

    def __init__(self, name: str):
        self.name = name
        super().__init__(f"Could not find '{name}'. {INSTALL_HINTS.get(name, '')}".strip())


class ToolError(RuntimeError):
    """An external program ran but failed."""

    def __init__(self, message: str, stderr: str = ""):
        super().__init__(message)
        self.stderr = stderr


class Cancelled(Exception):
    """Raised when the user cancels a running job."""


# --------------------------------------------------------------------------- lookup

_overrides: dict[str, str] = {}
_cache: dict[str, str | None] = {}
_lock = threading.Lock()


def set_tool_path(name: str, path: str | None) -> None:
    """Force a specific binary for `name` (empty/None restores auto-detection)."""
    with _lock:
        if path:
            _overrides[name] = path
        else:
            _overrides.pop(name, None)
        _cache.pop(name, None)
        _buildconf_cache.clear()
        _encoder_cache.clear()


def find_tool(name: str, required: bool = True) -> str | None:
    """Return the full path of an external tool, or raise ToolNotFound."""
    with _lock:
        if name in _cache and _cache[name]:
            return _cache[name]
        found: str | None = None
        override = _overrides.get(name)
        if override and Path(override).is_file():
            found = override
        exe = name + (".exe" if os.name == "nt" else "")
        if not found:
            for d in bundled_dirs():
                candidate = d / exe
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    found = str(candidate)
                    break
        if not found:
            found = shutil.which(name)
        if not found:
            for d in _EXTRA_DIRS:
                candidate = Path(d) / exe
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    found = str(candidate)
                    break
        _cache[name] = found
    if not found and required:
        raise ToolNotFound(name)
    return found


def tool_version(name: str) -> str | None:
    path = find_tool(name, required=False)
    if not path:
        return None
    flag = "-version" if name in ("ffmpeg", "ffprobe") else "-version"
    try:
        out = subprocess.run([path, flag], capture_output=True, text=True, timeout=10,
                             creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    first = (out.stdout or out.stderr).strip().splitlines()
    return first[0] if first else None


_buildconf_cache: dict[str, str] = {}
_encoder_cache: dict[str, set[str]] = {}


def ffmpeg_buildconf() -> str:
    if "conf" not in _buildconf_cache:
        out = subprocess.run([find_tool("ffmpeg"), "-hide_banner", "-buildconf"],
                             capture_output=True, text=True, creationflags=_NO_WINDOW)
        _buildconf_cache["conf"] = out.stdout + out.stderr
    return _buildconf_cache["conf"]


def ffmpeg_encoders() -> set[str]:
    if "enc" not in _encoder_cache:
        out = subprocess.run([find_tool("ffmpeg"), "-hide_banner", "-encoders"],
                             capture_output=True, text=True, creationflags=_NO_WINDOW)
        names = set()
        started = False
        for line in out.stdout.splitlines():
            if line.strip().startswith("------"):
                started = True
                continue
            if started:
                parts = line.split()
                if len(parts) >= 2:
                    names.add(parts[1])
        _encoder_cache["enc"] = names
    return _encoder_cache["enc"]


def has_soxr() -> bool:
    return "--enable-libsoxr" in ffmpeg_buildconf()


def has_chromaprint_muxer() -> bool:
    return "--enable-chromaprint" in ffmpeg_buildconf()


# --------------------------------------------------------------------------- cancel


class CancelToken:
    """Shared flag that lets the UI stop running jobs (and kill their processes)."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            _terminate(p)

    def check(self) -> None:
        if self._event.is_set():
            raise Cancelled()

    def register(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.add(proc)
        if self._event.is_set():
            _terminate(proc)

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.discard(proc)


def _terminate(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
    except OSError:
        pass


# --------------------------------------------------------------------------- running


def _tail(lines: Iterable[str], n: int = 12) -> str:
    return "\n".join(list(lines)[-n:])


def _reader(stream, sink: collections.deque) -> None:
    for raw in iter(stream.readline, b""):
        sink.append(raw.decode("utf-8", "replace").rstrip())
    stream.close()


def run_ffmpeg(
    args: Sequence[str],
    *,
    cancel: CancelToken | None = None,
    on_progress: Callable[[float], None] | None = None,
    duration: float | None = None,
    keep_stderr: bool = False,
) -> str:
    """Run ffmpeg with `args` (without the binary name).

    Adds -hide_banner/-nostdin/-y. When `on_progress` and `duration` are given,
    progress is read from `-progress pipe:1` and reported as a 0..1 fraction.
    Returns stderr text when keep_stderr is True (used for analysis filters).
    """
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-y"]
    want_progress = on_progress is not None and duration and duration > 0
    if want_progress:
        cmd += ["-progress", "pipe:1", "-nostats"]
    cmd += list(args)
    stderr_lines: collections.deque[str] = collections.deque(maxlen=None if keep_stderr else 400)

    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, creationflags=_NO_WINDOW)
    if cancel:
        cancel.register(proc)
    t = threading.Thread(target=_reader, args=(proc.stderr, stderr_lines), daemon=True)
    t.start()
    try:
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            if not want_progress:
                continue
            line = raw.decode("ascii", "replace").strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                on_progress(max(0.0, min(1.0, us / 1_000_000 / duration)))
        proc.stdout.close()
        rc = proc.wait()
        t.join(timeout=5)
    finally:
        if cancel:
            cancel.unregister(proc)
    if cancel and cancel.cancelled:
        raise Cancelled()
    if rc != 0:
        raise ToolError(_summarize_ffmpeg_error(stderr_lines), _tail(stderr_lines, 30))
    if want_progress:
        on_progress(1.0)
    return "\n".join(stderr_lines) if keep_stderr else ""


def run_capture(cmd: Sequence[str], *, cancel: CancelToken | None = None,
                input_bytes: bytes | None = None, with_stderr: bool = False):
    """Run a command and return stdout bytes (or (stdout, stderr_text) with with_stderr)."""
    stderr_lines: collections.deque[str] = collections.deque(maxlen=400)
    proc = subprocess.Popen(list(cmd), stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NO_WINDOW)
    if cancel:
        cancel.register(proc)
    t = threading.Thread(target=_reader, args=(proc.stderr, stderr_lines), daemon=True)
    t.start()
    try:
        if input_bytes is not None:
            assert proc.stdin is not None
            proc.stdin.write(input_bytes)
            proc.stdin.close()
        assert proc.stdout is not None
        out = proc.stdout.read()
        proc.stdout.close()
        rc = proc.wait()
        t.join(timeout=5)
    finally:
        if cancel:
            cancel.unregister(proc)
    if cancel and cancel.cancelled:
        raise Cancelled()
    if rc != 0:
        name = Path(cmd[0]).name
        msg = _summarize_ffmpeg_error(stderr_lines) if "ff" in name else f"{name} failed: {_tail(stderr_lines, 3)}"
        raise ToolError(msg, _tail(stderr_lines, 30))
    if with_stderr:
        return out, "\n".join(stderr_lines)
    return out


def _summarize_ffmpeg_error(lines: Iterable[str]) -> str:
    lines = [l for l in lines if l.strip()]
    interesting = [l for l in lines if any(k in l.lower() for k in (
        "error", "invalid", "not supported", "unsupported", "no such file", "permission denied",
        "could not", "unable", "failed", "does not contain", "matches no streams"))]
    pick = (interesting or lines)[-3:]
    return "FFmpeg failed: " + " | ".join(s.strip() for s in pick) if pick else "FFmpeg failed."
