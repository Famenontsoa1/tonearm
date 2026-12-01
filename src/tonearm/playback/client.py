"""The app's side of playback: starts the audio process (engine.py) and talks to it.

    player = Player(on_event)          # on_event(dict) is called on a reader thread, one event at a time
    player.configure(device="", bitperfect=False, volume=0.8)
    player.play(Track(...), next=Track(...))

If the audio process dies, the app is told once ("error" with kind "engine") and the next command starts a new one with
the same settings. Nothing here imports Qt.
"""

from __future__ import annotations

import collections
import itertools
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from .. import tools
from . import AUDIO_SERVICE_FLAG, Track


def engine_command() -> list[str]:
    """How to start the audio process: `python -m tonearm.playback`, or the frozen app run again with a flag."""
    if getattr(sys, "frozen", False):
        return [sys.executable, AUDIO_SERVICE_FLAG]
    return [sys.executable, "-m", "tonearm.playback"]


def _engine_env() -> dict:
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[2])      # the folder holding the tonearm package
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


class Player:
    def __init__(self, on_event: Callable[[dict], None] | None = None):
        self.on_event = on_event
        self.proc: subprocess.Popen | None = None
        self.config: dict = {}                 # resent to a new process
        self.status: dict = {"state": "stopped", "track": None, "position": 0.0, "duration": None}
        self.output: dict | None = None
        self.stderr: collections.deque = collections.deque(maxlen=200)
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._waiting: dict[int, tuple[threading.Event, dict]] = {}
        self._closing = False

    # ------------------------------------------------------------------ the process

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        with self._lock:
            self._start_locked()

    def _start_locked(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        self._closing = False
        proc = subprocess.Popen(engine_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=_engine_env(), creationflags=tools._NO_WINDOW)
        self.proc = proc
        threading.Thread(target=self._read_events, args=(proc,), name="tonearm-player-events", daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(proc,), name="tonearm-player-log", daemon=True).start()
        if self.config:
            self._write_locked({"cmd": "config", **self.config})

    def _read_events(self, proc: subprocess.Popen) -> None:
        for raw in iter(proc.stdout.readline, b""):
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            self._note(event)
            if event.get("type") == "ack":
                waiter = self._waiting.get(event.get("id"))
                if waiter is not None:
                    waiter[1].update(event)
                    waiter[0].set()
                continue
            self._deliver(event)
        proc.wait()
        for ev, _ in list(self._waiting.values()):
            ev.set()
        with self._lock:
            gone = self.proc is proc
            if gone:
                self.proc = None
        if gone and not self._closing:
            last = next((l for l in reversed(self.stderr) if l.strip()), "")
            self.status.update(state="stopped")
            self._deliver({"type": "state", "state": "stopped", "track": self.status.get("track"),
                           "position": self.status.get("position", 0.0), "duration": self.status.get("duration"),
                           "released": False})
            self._deliver({"type": "error", "kind": "engine", "track": self.status.get("track"),
                           "message": "The audio engine stopped unexpectedly. Press play to start it again.",
                           "detail": last})

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        for raw in iter(proc.stderr.readline, b""):
            self.stderr.append(raw.decode("utf-8", "replace").rstrip())

    def _note(self, event: dict) -> None:
        t = event.get("type")
        if t in ("state", "position", "track"):
            for k in ("state", "track", "position", "duration"):
                if k in event:
                    self.status[k] = event[k]
            if t == "state":
                self.status["released"] = bool(event.get("released"))
        elif t == "output":
            self.output = {k: v for k, v in event.items() if k != "type"}
        elif t == "ended":
            self.status.update(state="stopped")

    def _deliver(self, event: dict) -> None:
        if self.on_event is not None:
            try:
                self.on_event(event)
            except Exception:                  # a bad handler mustn't stop events from flowing
                import traceback
                traceback.print_exc()

    def _write_locked(self, msg: dict) -> bool:
        proc = self.proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False
        try:
            proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
            proc.stdin.flush()
            return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    def send(self, cmd: str, **args) -> bool:
        """Send a command, starting the audio process first when it isn't running."""
        with self._lock:
            if self._closing:
                return False
            if self.proc is None or self.proc.poll() is not None:
                try:
                    self._start_locked()
                except OSError as e:
                    self._deliver({"type": "error", "kind": "engine", "message": f"Can't start the audio engine: {e}"})
                    return False
            return self._write_locked({"cmd": cmd, **args})

    def call(self, cmd: str, timeout: float = 3.0, **args) -> dict | None:
        """Send a command and wait until the audio process has done it. Returns its answer, or None on a timeout."""
        n = next(self._ids)
        ev, answer = threading.Event(), {}
        self._waiting[n] = (ev, answer)
        try:
            if not self.send(cmd, id=n, **args):
                return None
            if not ev.wait(timeout) or not answer:
                return None
            return answer
        finally:
            self._waiting.pop(n, None)

    def close(self, timeout: float = 2.0) -> None:
        with self._lock:
            self._closing = True
            proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.write(b'{"cmd": "quit"}\n')
                proc.stdin.flush()
                proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(1)

    # ------------------------------------------------------------------ what the app asks for

    def configure(self, **settings) -> None:
        """device (an id from the devices list, "" for the system's default), bitperfect, volume (0-1), ffmpeg,
        ffprobe, null (test output options). Remembered and sent again to a new process."""
        settings = {k: v for k, v in settings.items() if v is not None}
        self.config.update(settings)
        if self.running:
            self.send("config", **settings)

    def play(self, track: Track, next: Track | None = None, start: float = 0.0, paused: bool = False) -> None:
        self.status.update(track=track.uid, position=start)
        self.send("play", track=track.to_json(), next=next.to_json() if next else None, start=start, paused=paused)

    def set_next(self, track: Track | None) -> None:
        """What plays after the current file: gapless when it has the same format."""
        if self.running:
            self.send("next", track=track.to_json() if track else None)

    def pause(self) -> None:
        self.send("pause")

    def resume(self) -> None:
        self.send("resume")

    def toggle(self) -> None:
        self.send("toggle")

    def seek(self, position: float) -> None:
        self.send("seek", position=max(0.0, float(position)))

    def stop(self) -> None:
        if self.running:
            self.send("stop")

    def set_volume(self, value: float) -> None:
        self.config["volume"] = value
        if self.running:
            self.send("volume", value=value)

    def request_devices(self, refresh: bool = False) -> None:
        """The list arrives as a "devices" event."""
        self.send("devices", refresh=refresh)

    def release(self, paths=None, timeout: float = 3.0) -> dict | None:
        """Let go of the file being played (and the device) before Tonearm writes to one of `paths` (any file when
        None). When something was let go, returns {"position", "was_playing"}: resume() (or play() with the file's
        new path) picks up from there. None when nothing needed letting go."""
        if not self.running or self.status.get("state") == "stopped":
            return None
        answer = self.call("release", timeout=timeout, paths=[str(p) for p in paths] if paths is not None else None)
        return answer if answer and answer.get("released") else None
