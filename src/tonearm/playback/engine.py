"""The audio engine: a process of its own that plays what the app asks, talking JSON lines over stdin and stdout.

    python -m tonearm.playback          (started for you by playback.Player)

Why a separate process: Python threads take turns, and while the app was busy (a big library loading, a quality
check) an audio-style thread inside it woke up to 70 ms late. Here nothing else runs, so the sound card gets its
samples on time, and if anything here crashes, the app carries on.

Inside, FFmpeg decodes each file into a ring buffer (one feeder thread), PortAudio's own thread empties it into the
sound card, and the main thread answers commands and reports positions. When the next file has the same format, the
feeder carries straight on into it, so albums play without gaps.

DSD takes one of two roads (see dsd.py): converted to PCM by FFmpeg (Tonearm reads the DSD and pipes it in, with the
moment before and after each track so nothing clicks where one runs into the next), or, as DoP, packed into PCM samples
with no FFmpeg at all. With DoP the sound card's thread writes the DoP markers as the samples go out, and plays DoP
silence, never zeros.

Commands (one JSON object per line, "cmd" says which):
  config {ffmpeg, ffprobe, device, bitperfect, volume, null, dop}  play {track, next, start, paused}
  next {track}  pause  resume  toggle  seek {position}  stop  release  volume {value}  devices {refresh}  quit
Events (one JSON object per line, "type" says which):
  ready  state  position  track  output  ended  verified  error  warning  devices
"""

from __future__ import annotations

import collections
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

from .. import formats, sacd, tools
from . import Track, dsd
from .outputs import (CantPlay, Opened, PlaybackUnavailable, SourceInfo, StreamFormat, candidates, channel_plan,
                      describe, find_device, khz, list_devices, open_stream)

CHUNK = 64 * 1024
RING_SECONDS = 4.0
PREBUFFER_SECONDS = 0.3
POSITION_EVERY = 0.25
RELEASE_AFTER_PAUSE = 15.0         # seconds paused before the device is given back to other apps
UNDERRUN_NOTE_EVERY = 10.0


# --------------------------------------------------------------------------- what a file holds


def probe_source(path: str, want_md5: bool = True) -> SourceInfo:
    from ..probe import probe
    info = probe(path)
    st = info.primary
    if st is None:
        raise CantPlay("This file has no audio track.")
    src = SourceInfo(codec=st.codec, rate=st.sample_rate, channels=st.channels, bits=st.bits,
                     is_float=st.is_float, lossless=st.lossless, audio_index=st.audio_index,
                     duration=st.duration or info.duration, layout=st.channel_layout, name=st.display_codec,
                     bitrate=st.bit_rate or (info.bit_rate if len(info.audio) == 1 else None))
    if src.codec.startswith("pcm_"):
        src.name = "AIFF" if Path(path).suffix.lower() in (".aif", ".aiff", ".aifc") else "WAV"
    if formats.is_dsd(src.codec):
        src.dsd_rate = (src.rate or 0) * 8              # FFmpeg counts DSD bytes: an eighth of the DSD rate
        src.dst = src.codec == "dst"
        src.lossless = False
        src.name = {".dsf": "DSF", ".dff": "DFF", ".dsdiff": "DFF"}.get(Path(path).suffix.lower(), "DSD")
    if want_md5 and src.codec == "flac" and Path(path).suffix.lower() == ".flac":
        try:
            from mutagen.flac import FLAC
            sig = FLAC(path).info.md5_signature
            if sig:
                src.flac_md5 = f"{sig:032x}"
        except Exception:
            pass
    return src


def unplayable(info: SourceInfo) -> str | None:
    from . import unplayable_reason
    r = unplayable_reason(info.codec)
    return r[0] if r else None


# --------------------------------------------------------------------------- one file on its way to the speakers


class Source:
    def __init__(self, track: Track, info: SourceInfo, start: float, dsd_src: dsd.DsdSource | None = None):
        self.track, self.info, self.start = track, info, max(0.0, start)
        self.dsd = dsd_src             # where the DSD bits come from (sent as DoP, or piped into FFmpeg)
        self.proc: subprocess.Popen | None = None
        self.written = 0
        self.read = 0
        self.error: str | None = None
        self.complete = False          # FFmpeg finished without an error
        self.md5 = None                # running checksum of what reached the sound card (bit-perfect FLAC only)
        self.dropouts = 0              # times the sound card ran out of audio while playing this file
        self.reported = False

    @property
    def uid(self) -> str:
        return self.track.uid


class Ring:
    """Bytes from the feeder to the sound card, with marks where each file starts.

    Positions are byte counts since the ring was (re)started, so they only ever grow; the buffer index is the count
    modulo the size. The sound card's thread takes the lock for a copy and nothing more."""

    def __init__(self, fmt: StreamFormat, seconds: float | None = None):
        self.fmt = fmt
        fb = fmt.frame_bytes
        seconds = seconds or RING_SECONDS
        self.size = max(fb * 4096, int(fmt.rate * seconds) * fb)
        self.buf = bytearray(self.size)
        self.mv = memoryview(self.buf)
        self.lock = threading.Lock()
        self.space = threading.Condition(self.lock)
        self.gen = 0
        self._reset()

    def _reset(self) -> None:
        self.r = self.w = 0
        self.marks: collections.deque = collections.deque()
        self.current: Source | None = None
        self.current_at = 0
        self.eof = False
        self.drained = False
        self.events: list[tuple[str, Source]] = []   # ("started" | "finished", source), in order, for the main thread

    def reset(self) -> int:
        with self.lock:
            self.gen += 1
            self._reset()
            self.space.notify_all()
            return self.gen

    def close(self) -> None:
        """Stop the feeder: its writes fail from now on."""
        with self.lock:
            self.gen += 1
            self.space.notify_all()

    # -- feeder side
    def mark(self, src: Source, gen: int) -> bool:
        with self.lock:
            if gen != self.gen:
                return False
            self.marks.append((self.w, src))
            return True

    def write(self, data: bytes, gen: int) -> bool:
        view = memoryview(data)
        while len(view):
            with self.lock:
                while self.w - self.r >= self.size and gen == self.gen:
                    self.space.wait(0.2)
                if gen != self.gen:
                    return False
                free = self.size - (self.w - self.r)
                k = min(free, len(view))
                i = self.w % self.size
                first = min(k, self.size - i)
                self.mv[i:i + first] = view[:first]
                if k > first:
                    self.mv[0:k - first] = view[first:k]
                self.w += k
            view = view[k:]
        return True

    def finish(self, gen: int) -> None:
        with self.lock:
            if gen == self.gen:
                self.eof = True

    # -- sound card side
    def available(self) -> int:
        return self.w - self.r

    def read_into(self, out, n: int) -> int:
        """Copy up to n bytes into `out`; returns how many. Crossing a mark switches to the next file."""
        copied = 0
        with self.lock:
            while copied < n:
                while self.marks and self.marks[0][0] <= self.r:
                    at, src = self.marks.popleft()
                    if self.current is not None:
                        self.events.append(("finished", self.current))
                    self.current, self.current_at = src, at
                    self.events.append(("started", src))
                limit = self.w - self.r
                if not self.eof:
                    limit -= limit % self.fmt.frame_bytes      # whole frames only (DoP markers go by frame)
                if self.marks:
                    limit = min(limit, self.marks[0][0] - self.r)
                k = min(n - copied, limit)
                if k <= 0:
                    break
                i = self.r % self.size
                first = min(k, self.size - i)
                part = self.mv[i:i + first]
                out[copied:copied + first] = part
                src = self.current
                if src is not None and src.md5 is not None:
                    src.md5.update(part)
                if k > first:
                    part = self.mv[0:k - first]
                    out[copied + first:copied + k] = part
                    if src is not None and src.md5 is not None:
                        src.md5.update(part)
                if src is not None:
                    src.read += k
                self.r += k
                copied += k
            if copied < n and self.eof and self.r >= self.w and not self.marks:
                if not self.drained and self.current is not None:
                    self.events.append(("finished", self.current))
                self.drained = True
            self.space.notify()
        return copied

    def take_events(self) -> list[tuple[str, Source]]:
        with self.lock:
            events, self.events = self.events, []
            return events

    def position(self) -> tuple[Source | None, int]:
        """(file being played, bytes of it played so far)."""
        with self.lock:
            return self.current, self.r - self.current_at


# --------------------------------------------------------------------------- the engine


class Engine:
    def __init__(self, emit):
        self.emit = emit
        self.lock = threading.RLock()
        self.device_id = ""
        self.bitperfect = False
        self.dop = False                   # DSD as DoP (bit-perfect mode only)
        self.stamper: dsd.DopStamper | None = None
        self._no_dop: dict[tuple, str] = {}       # (device id, rate): why it didn't take DoP
        self._discs: dict[str, tuple] = {}        # SACD images read so far: path -> (size, mtime, Disc)
        self.volume = 1.0
        self.gain = 1.0
        self.null_options: dict = {}
        self.out: Opened | None = None
        self.filters: list[str] = []
        self.ring: Ring | None = None
        self.feeder: threading.Thread | None = None
        self.feeding: Source | None = None
        self.current: Source | None = None
        self.next_track: Track | None = None
        self.state = "stopped"
        self.paused = False
        self.buffering = False
        self.released = False
        self.held = 0.0                    # position kept while the device is given back
        self.paused_since: float | None = None
        self.underruns = 0
        self._underrun_seen = 0
        self._underrun_noted = 0.0
        self._last_position = 0.0
        self.errors: queue.Queue = queue.Queue()
        self._zeros = memoryview(bytes(1 << 20))
        self.path_info: dict | None = None

    # ------------------------------------------------------------------ the sound card's thread

    def _callback(self, outdata, frames, time_info, status) -> None:
        try:
            fmt = self.out.fmt if self.out is not None else None
            n = frames * (fmt.frame_bytes if fmt else 4)
            stamper = self.stamper if fmt is not None and fmt.dop else None
            self._fill(outdata, n, fmt, stamper, status)
            if stamper is not None:
                stamper.stamp(outdata, frames)
        except Exception:                 # never let the sound card's thread die: play silence instead
            try:
                self._silence(outdata, 0, len(outdata))
            except Exception:
                pass

    def _fill(self, outdata, n: int, fmt: StreamFormat | None, stamper, status) -> None:
        ring = self.ring
        if status is not None and getattr(status, "output_underflow", False):
            self.underruns += 1
        if ring is None or self.paused or fmt is None:
            self._silence(outdata, 0, n, stamper)
            return
        if self.buffering:
            if ring.available() >= int(PREBUFFER_SECONDS * fmt.rate) * fmt.frame_bytes or ring.eof:
                self.buffering = False
            else:
                self._silence(outdata, 0, n, stamper)
                return
        got = ring.read_into(outdata, n)
        if got < n:
            self._silence(outdata, got, n, stamper)
            if not ring.eof:
                self.underruns += 1
                src = ring.current
                if src is not None:
                    src.dropouts += 1
        if got and stamper is None and self.gain != 1.0 and fmt.dtype == "float32":
            import numpy as np
            a = np.frombuffer(outdata, dtype=np.float32, count=got // 4)
            a *= self.gain

    def _silence(self, out, a: int, b: int, stamper: dsd.DopStamper | None = None) -> None:
        """Bytes a..b of `out` become silence: zeros, or for DoP the DSD idle pattern (stamped with markers after)."""
        if stamper is not None:
            stamper.silence(out, a, b)
            return
        z = self._zeros
        while a < b:
            k = min(b - a, len(z))
            out[a:a + k] = z[:k]
            a += k

    # ------------------------------------------------------------------ commands

    def handle(self, msg: dict) -> bool:
        """Run one command; False means quit. A command with an "id" is answered with an "ack" once it's done."""
        cmd = msg.get("cmd")
        rid = msg.get("id")
        answer: dict | None = None
        try:
            if cmd == "quit":
                return False
            fn = getattr(self, f"cmd_{cmd}", None)
            if fn is None:
                self.emit({"type": "error", "message": f"Unknown command: {cmd}"})
            else:
                args = {k: v for k, v in msg.items() if k not in ("cmd", "id")}
                answer = fn(**args)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.emit({"type": "error", "message": f"{type(e).__name__}: {e}", "kind": "engine"})
        finally:
            if rid is not None and cmd != "quit":
                self.emit({"type": "ack", "id": rid, **(answer if isinstance(answer, dict) else {})})
        return True

    def cmd_config(self, ffmpeg=None, ffprobe=None, device=None, bitperfect=None, volume=None, null=None, dop=None):
        if ffmpeg is not None:
            tools.set_tool_path("ffmpeg", ffmpeg or None)
        if ffprobe is not None:
            tools.set_tool_path("ffprobe", ffprobe or None)
        if null is not None:
            self.null_options = dict(null)
        if volume is not None:
            self._set_volume(float(volume))
        changed = False
        if device is not None and device != self.device_id:
            self.device_id, changed = device, True
        if bitperfect is not None and bool(bitperfect) != self.bitperfect:
            self.bitperfect, changed = bool(bitperfect), True
            self._set_volume(self.volume)
        if dop is not None and bool(dop) != self.dop:
            self.dop = bool(dop)
            changed = changed or (self.bitperfect and self.current is not None and self.current.info.dsd)
        if changed:
            self._no_dop.clear()
        if changed and self.current is not None and self.state in ("playing", "paused", "loading"):
            pos = self._position()
            self._start(self.current.track, pos, paused=self.paused, reopen=True, announce=False)

    def cmd_play(self, track, next=None, start=0.0, paused=False):
        self.next_track = Track.from_json(next) if next else None
        self._start(Track.from_json(track), float(start or 0.0), paused=bool(paused))

    def cmd_next(self, track=None):
        with self.lock:
            self.next_track = Track.from_json(track) if track else None

    def cmd_pause(self):
        if self.state in ("playing", "loading") and not self.paused:
            self.paused = True
            self.paused_since = time.monotonic()
            self._state("paused")

    def cmd_resume(self):
        if self.current is None:
            return
        if self.released or self.out is None:
            self._start(self.current.track, self.held, paused=False, announce=False)
            return
        if self.paused:
            self.paused = False
            self.paused_since = None
            self._state("playing")

    def cmd_toggle(self):
        if self.state == "paused" or self.released:
            self.cmd_resume()
        elif self.state in ("playing", "loading"):
            self.cmd_pause()

    def cmd_seek(self, position=0.0):
        if self.current is None:
            return
        pos = max(0.0, float(position or 0.0))
        if self.released or self.out is None:
            self.held = pos
            self._emit_position(force=True)
            return
        self._start(self.current.track, pos, paused=self.paused, announce=False)

    def cmd_stop(self):
        self._stop_feeder()
        self._close_output()
        last = self.current
        self.current = None
        self.next_track = None
        self.paused = self.released = False
        self.held = 0.0
        self._state("stopped", track=last.uid if last else None)

    def cmd_release(self, paths=None):
        """Give the files and the device back (Tonearm is about to write to one of `paths`, or to any file when
        None); resume picks up again."""
        if self.current is None or self.released:
            return {"released": False}
        if paths is not None:
            wanted = {_same_file_key(p) for p in paths}
            busy = [s.track.path for s in (self.current, self.feeding) if s is not None]
            if self.next_track is not None:
                busy.append(self.next_track.path)
            if not any(_same_file_key(p) in wanted for p in busy):
                return {"released": False}
        was_playing = self.state in ("playing", "loading") and not self.paused
        self.held = self._position()
        self._stop_feeder()
        self._close_output()
        self.paused = self.released = True
        self._state("paused")
        return {"released": True, "was_playing": was_playing, "position": self.held}

    def cmd_volume(self, value=1.0):
        self._set_volume(float(value))

    def cmd_devices(self, refresh=False):
        try:
            devs = list_devices(refresh=bool(refresh) and self.out is None)
            self.emit({"type": "devices", "devices": [d.to_json() for d in devs]})
        except PlaybackUnavailable as e:
            self.emit({"type": "devices", "devices": [], "error": str(e)})

    def _set_volume(self, v: float) -> None:
        self.volume = max(0.0, min(1.0, v))
        self.gain = 1.0 if self.bitperfect else self.volume ** 3      # a cubic curve sounds even across the slider

    # ------------------------------------------------------------------ starting, feeding, stopping

    def _start(self, track: Track, start: float, paused: bool = False, reopen: bool = False,
               drain: bool = False, announce: bool = True) -> None:
        """Play `track` from `start`. `announce` is False when it's the same track picking up again (a seek, a resume
        after release, a new output): then no "track" event."""
        self.buffering = True
        self._stop_feeder()
        self.released = False
        self._state("loading", track=track.uid, position=start, duration=track.duration)
        try:
            if not os.path.exists(track.path):
                raise CantPlay(f"{Path(track.path).name} isn't there any more. It may have been moved, renamed or "
                               "deleted.")
            info, dsd_src = self._probe(track, want_md5=self.bitperfect and start == 0)
            why = unplayable(info)
            if why:
                raise CantPlay(why + ".")
            device, found = find_device(self.device_id)
            if self.device_id and not found:
                self.emit({"type": "warning", "message": f"The output you picked isn't connected, so Tonearm is "
                                                         f"playing on {device.name}."})
            info, notes = self._plan(info, dsd_src, device)
            fmt_ok = False
            if self.out is not None and not reopen and self.out.device.id == device.id:
                filters = self._fits(self.out.fmt, info, device)
                fmt_ok = filters is not None
                if fmt_ok:
                    self.filters = filters
            if not fmt_ok:
                self._close_output(drain=drain)
                opened, self.filters, info = self._open(device, info, notes)
                self.stamper = dsd.DopStamper(opened.fmt.channels, opened.fmt.dtype) if opened.fmt.dop else None
                self.out = opened
                self.ring = Ring(opened.fmt)
            gen = self.ring.reset()
        except (CantPlay, PlaybackUnavailable, tools.ToolError, tools.ToolNotFound, OSError, ValueError) as e:
            self._close_output()
            self.current = None
            self.paused = False
            self.held = 0.0
            self._state("stopped", track=track.uid, position=0.0, duration=track.duration)
            self.emit({"type": "error", "track": track.uid, "message": _plain(e),
                       "kind": "cantplay" if isinstance(e, (CantPlay, ValueError)) else "unavailable"
                       if isinstance(e, PlaybackUnavailable) else "decode"})
            return
        src = Source(track, info, start, dsd_src)
        src.md5 = self._checksum_for(src)
        self.current = src
        self.paused = paused
        self.paused_since = time.monotonic() if paused else None
        self.held = start
        self._feed(src, gen)
        if not self.out.stream.active:
            self.out.stream.start()
        info_out = describe(info, self.out, bitperfect=self.bitperfect, volume=self.volume)
        if announce or info_out != self.path_info:
            self.emit({"type": "output", **info_out})
        self.path_info = info_out
        if announce:
            self._emit_track(src)
        self._state("paused" if paused else "playing")

    # ------------------------------------------------------------------ what a track holds and how it goes out

    def _disc(self, path: str) -> sacd.Disc:
        st = os.stat(path)
        hit = self._discs.get(path)
        if hit is not None and hit[:2] == (st.st_size, st.st_mtime_ns):
            return hit[2]
        disc = sacd.read_disc(path)
        self._discs[path] = (st.st_size, st.st_mtime_ns, disc)
        return disc

    def _probe(self, track: Track, want_md5: bool) -> tuple[SourceInfo, dsd.DsdSource | None]:
        """What the track holds, and for DSD where its bits can be read (None when only FFmpeg can)."""
        path = track.path
        if track.sacd_track or Path(path).suffix.lower() == ".iso":
            try:
                src = dsd.sacd_source(path, track.sacd_track or 1, track.sacd_area, self._disc(path))
            except sacd.NotSacd as e:
                raise CantPlay(str(e))
            info = SourceInfo(codec="dst" if src.dst else "dsd_msbf", rate=src.rate // 8, channels=src.channels,
                              duration=src.duration, name="SACD", dsd_rate=src.rate, dst=src.dst)
            return info, src
        info = probe_source(path, want_md5=want_md5)
        src = None
        if info.dsd and not info.dst:
            try:
                src = dsd.open_source(path)
                if src.dst:
                    info.dst, src = True, None
            except (OSError, ValueError):
                src = None
        return info, src

    def _plan(self, info: SourceInfo, src: dsd.DsdSource | None, device) -> tuple[SourceInfo, list[str]]:
        """How a DSD source goes out (as DoP, or converted to PCM at which rates), with notes on why when DoP was
        asked for and isn't possible. Other sources are left as they are."""
        if not info.dsd:
            return info, []
        notes = []
        if self.bitperfect and self.dop:
            rate = dsd.dop_rate(info.dsd_rate)
            if info.dst:
                notes.append("This recording is DST-compressed, which only decodes to PCM, so it can't go out as DoP")
            elif src is None:
                notes.append("Tonearm can't read the DSD bits of this file itself, so it can't go out as DoP")
            elif (device.id, rate) in self._no_dop:
                notes.append(self._no_dop[(device.id, rate)])
            else:
                return replace(info, rate=rate, dop=True, alt_rates=()), notes
        alt = tuple(r for r in dsd.PCM_FALLBACK if r < dsd.PCM_RATE) if self.bitperfect else ()
        return replace(info, rate=dsd.PCM_RATE, dop=False, alt_rates=alt), notes

    def _fits(self, fmt: StreamFormat, info: SourceInfo, device) -> list[str] | None:
        """The FFmpeg filters for this source when it can follow in the open stream (no gap); None when it can't."""
        try:
            ch, filters, _ = channel_plan(info, device.channels, self.bitperfect)
        except CantPlay:
            return None
        rates = info.rates if info.dsd and self.bitperfect else ((info.rate or 44100),)
        if (fmt.rate in rates and fmt.channels == ch and fmt.dop == info.dop
                and fmt.dtype in candidates(info, self.bitperfect)):
            return filters
        return None

    def _open(self, device, info: SourceInfo, notes: list[str]) -> tuple[Opened, list[str], SourceInfo]:
        """Open the output for this source: DSD tries DoP first when asked, then PCM at each rate that will do."""
        attempts = [info]
        if info.dop:
            attempts.append(replace(info, rate=dsd.PCM_RATE, dop=False,
                                    alt_rates=tuple(r for r in dsd.PCM_FALLBACK if r < dsd.PCM_RATE)))
        first_error: CantPlay | None = None
        for att in attempts:
            rates = att.rates if att.dsd and self.bitperfect else (att.rate,)
            for r in rates:
                try:
                    opened, filters = open_stream(device, replace(att, rate=r) if r != att.rate else att,
                                                  self._callback, bitperfect=self.bitperfect,
                                                  null_options=self.null_options)
                except CantPlay as e:
                    first_error = first_error or e
                    if att.dop:
                        reason = str(e).split(", so ")[0].rstrip(".")        # not "turn off bit-perfect mode": it plays
                        why = (f"{device.name} didn't take DoP at {khz(att.rate)}, so the DSD is converted to PCM "
                               f"({reason})")
                        self._no_dop[(device.id, att.rate)] = why
                        notes = notes + [why]
                    continue
                opened.notes[0:0] = notes
                return opened, filters, att
        raise first_error or CantPlay("This recording can't be played on this device.")

    def _checksum_for(self, src: Source):
        """Keep a checksum of what reaches the sound card when it can be held against the FLAC's own."""
        info, fmt = src.info, self.out.fmt
        if not (self.bitperfect and info.flac_md5 and src.start == 0 and info.exact_ints):
            return None
        native = {8: None, 16: "int16", 24: "int24", 32: "int32"}.get(info.bits or 0)
        if native != fmt.dtype or fmt.channels != info.channels:
            return None
        return hashlib.md5()

    def _feed(self, first: Source, gen: int) -> None:
        ring, fmt = self.ring, self.out.fmt
        device = self.out.device

        def run():
            src, before = first, None
            filters = self.filters
            while src is not None:
                if not ring.mark(src, gen):
                    return
                self.feeding = src
                self._decode(src, ring, fmt, filters, gen, before)
                if ring.gen != gen:
                    return
                before = src if src.complete else None
                src, filters = self._take_next(fmt, device, gen)
            ring.finish(gen)

        self.feeder = threading.Thread(target=run, name="tonearm-feeder", daemon=True)
        self.feeder.start()

    def _take_next(self, fmt: StreamFormat, device, gen: int):
        """The next file, if it can follow in the same stream (same rate, channels and a sample format that holds it):
        then there's no gap between them."""
        with self.lock:
            t = self.next_track
        if t is None:
            return None, []
        try:
            info, dsd_src = self._probe(t, want_md5=self.bitperfect)
            if unplayable(info):
                return None, []
            info, _ = self._plan(info, dsd_src, device)
            filters = self._fits(fmt, info, device)
        except Exception:
            return None, []                # let the main thread start it, and report what's wrong
        if filters is None:
            return None, []
        with self.lock:
            if self.next_track is not t or self.ring is None or self.ring.gen != gen:
                return None, []
            self.next_track = None
        src = Source(t, info, 0.0, dsd_src)
        src.md5 = self._checksum_for(src)
        return src, filters

    def _next_dsd(self) -> dsd.DsdSource | None:
        """The DSF or DFF file that follows, if one does (its first moment goes into the end of this one's
        conversion)."""
        with self.lock:
            t = self.next_track
        if t is None or t.sacd_track:
            return None
        try:
            return dsd.open_source(t.path)
        except Exception:
            return None                    # its own turn reports what's wrong

    def _decode(self, src: Source, ring: Ring, fmt: StreamFormat, filters: list[str], gen: int,
                before: Source | None = None) -> None:
        if fmt.dop:
            self._decode_dop(src, ring, fmt, gen)
            return
        codec, raw = fmt.ffmpeg
        cmd = [tools.find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error"]
        feed = None
        index = src.info.audio_index
        if src.dsd is not None and dsd.PcmFeed.handles(src.dsd):
            feed = dsd.PcmFeed(src.dsd, src.start, before.dsd if before is not None else None, self._next_dsd)
            index = 0
            cmd += feed.args
        else:
            if src.start > 0:
                cmd += ["-ss", f"{src.start:.6f}"]
            cmd += ["-i", src.track.path]
        rate = ["-ar", str(fmt.rate)] if src.info.dsd else []         # DSD decodes at an eighth of its rate
        cmd += ["-map", f"0:a:{index}", "-vn", "-sn", "-dn", *filters, *rate, "-c:a", codec, "-f", raw, "pipe:1"]
        err: collections.deque = collections.deque(maxlen=40)
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if feed is not None else subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=tools._NO_WINDOW)
        except OSError as e:
            src.error = f"Can't start FFmpeg: {e}"
            self.errors.put({"type": "error", "track": src.uid, "message": src.error, "kind": "decode"})
            return
        src.proc = proc
        t = threading.Thread(target=tools._reader, args=(proc.stderr, err), daemon=True)
        t.start()
        writer = None
        if feed is not None:
            writer = threading.Thread(target=self._pipe_in, args=(proc, feed.chunks, src, ring, gen), daemon=True,
                                      name="tonearm-dsd-reader")
            writer.start()
        skip = left = None                       # bytes to drop, then to keep, when more than the track was fed
        try:
            while True:
                chunk = proc.stdout.read1(CHUNK)
                if not chunk:
                    break
                if feed is not None:
                    if left is None:
                        skip, left = (n * fmt.frame_bytes for n in feed.span(fmt.rate))
                    drop = min(skip, len(chunk))
                    chunk = chunk[drop:drop + left]
                    skip -= drop
                    left -= len(chunk)
                    if not chunk:
                        continue
                if not ring.write(chunk, gen):
                    return
                src.written += len(chunk)
        finally:
            if ring.gen != gen:
                _kill(proc)
            rc = proc.wait()
            t.join(timeout=2)
            if writer is not None:
                writer.join(timeout=2)
        if ring.gen != gen:
            return
        if rc != 0 or src.error:
            msg = src.error or tools._summarize_ffmpeg_error(err).replace("FFmpeg failed: ", "")
            name = Path(src.track.path).name
            src.error = (f"Can't play {name}: {msg}" if src.written == 0 else f"{name} stopped early: {msg}")
            self.errors.put({"type": "error" if src.written == 0 else "warning", "track": src.uid,
                             "message": src.error, "kind": "decode"})
        else:
            src.complete = True

    def _pipe_in(self, proc: subprocess.Popen, feed, src: Source, ring: Ring, gen: int) -> None:
        """Write a disc image's or file's DSD into FFmpeg (a thread of its own, while _decode reads what comes out)."""
        try:
            for chunk in feed:
                if ring.gen != gen:
                    break
                proc.stdin.write(chunk)
        except (BrokenPipeError, ValueError):
            pass                                   # FFmpeg stopped (a seek, stop, or an error it reports itself)
        except (OSError, sacd.NotSacd) as e:
            what = "disc image" if src.dsd.kind == "sacd" else "file"
            src.error = f"the {what} can't be read ({e})"
            _kill(proc)
        finally:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass

    def _decode_dop(self, src: Source, ring: Ring, fmt: StreamFormat, gen: int) -> None:
        """DSD bits straight from the file into DoP samples: no FFmpeg, nothing changed."""
        packer = dsd.DopPacker(src.dsd.channels, fmt.channels, fmt.dtype)
        try:
            for a in dsd.dsd_chunks(src.dsd, src.start):
                data = packer.pack(a)
                if data:
                    if not ring.write(data, gen):
                        return
                    src.written += len(data)
        except (OSError, ValueError, sacd.NotSacd) as e:
            if ring.gen != gen:
                return
            name = Path(src.track.path).name
            src.error = f"Can't play {name}: {e}" if src.written == 0 else f"{name} stopped early: {e}"
            self.errors.put({"type": "error" if src.written == 0 else "warning", "track": src.uid,
                             "message": src.error, "kind": "decode"})
            return
        if ring.gen == gen:
            src.complete = True

    def _stop_feeder(self) -> None:
        ring, th, src = self.ring, self.feeder, self.feeding
        if ring is not None:
            ring.close()
        if src is not None and src.proc is not None:
            _kill(src.proc)
        if th is not None and th is not threading.current_thread():
            th.join(timeout=3)
        self.feeder = self.feeding = None

    def _close_output(self, drain: bool = False) -> None:
        """Close the sound output. `drain` lets what PortAudio already holds play out first (the end of the last
        track); otherwise it stops at once."""
        out, self.out = self.out, None
        if out is None:
            return
        try:
            if drain:
                out.stream.stop()
            else:
                out.stream.abort()
        except Exception:
            pass
        try:
            out.stream.close()
        except Exception:
            pass
        if out.release is not None:
            try:
                out.release()
            except Exception:
                pass
        self.path_info = None

    # ------------------------------------------------------------------ the main thread's rounds

    def tick(self) -> None:
        while True:
            try:
                self.emit(self.errors.get_nowait())
            except queue.Empty:
                break
        ring = self.ring
        if ring is None or self.out is None:
            return
        for kind, src in ring.take_events():
            if kind == "finished":
                self._finished(src)
            elif src is not self.current:
                self.current = src
                self.held = src.start
                self._emit_track(src)
        if ring.drained and not self.paused and self.state in ("playing", "loading"):
            self._drained()
            return
        if self.state == "loading" and not self.buffering:
            self._state("playing")
        if self.state == "playing":
            self._emit_position()
        if self.paused and self.paused_since and time.monotonic() - self.paused_since > RELEASE_AFTER_PAUSE:
            self.cmd_release()
        if self.underruns != self._underrun_seen:
            self._underrun_seen = self.underruns
            now = time.monotonic()
            if now - self._underrun_noted > UNDERRUN_NOTE_EVERY and self.state == "playing":
                self._underrun_noted = now
                self.emit({"type": "warning", "message": "The sound card ran out of audio for a moment. The file "
                                                         "may be on a slow drive or network share."})
        if self.state in ("playing", "loading") and not self.paused and not self.out.stream.active:
            self._close_output()
            self._state("stopped")
            self.emit({"type": "error", "message": "The sound output stopped. Is the device still connected?",
                       "kind": "device", "track": self.current.uid if self.current else None})

    def _drained(self) -> None:
        last = self.current
        with self.lock:
            nxt, self.next_track = self.next_track, None
        if nxt is not None:
            self._start(nxt, 0.0, drain=True)
            return
        self._stop_feeder()
        self._close_output(drain=True)
        self.current = None
        self.held = 0.0
        self.emit({"type": "ended", "track": last.uid if last else None})
        self._state("stopped", track=last.uid if last else None)

    def _finished(self, src: Source) -> None:
        if src.reported or src.md5 is None:
            return
        src.reported = True
        if not src.complete or src.read != src.written:
            return
        ok = src.md5.hexdigest() == src.info.flac_md5
        if not ok:
            message = "The samples sent to the device didn't match the FLAC's checksum"
        elif src.dropouts:
            message = (f"Every sample sent to the device matched the FLAC's checksum, but the sound card ran out of "
                       f"audio {src.dropouts} time{'s' if src.dropouts != 1 else ''} while playing it (short silences)")
        else:
            message = "Every sample sent to the device matched the FLAC's checksum"
        self.emit({"type": "verified", "track": src.uid, "ok": ok, "dropouts": src.dropouts, "message": message})

    # ------------------------------------------------------------------ events

    def _position(self) -> float:
        if self.released or self.ring is None or self.current is None:
            return self.held
        src, played = self.ring.position()
        if src is None or src is not self.current:
            return self.current.start if self.current else 0.0
        fmt = self.out.fmt if self.out is not None else None
        if fmt is None:
            return self.held
        lat = getattr(self.out.stream, "latency", 0.0) or 0.0
        if isinstance(lat, (tuple, list)):
            lat = lat[0]
        secs = played / fmt.frame_bytes / fmt.rate - (0.0 if self.paused else float(lat))
        return src.start + max(0.0, secs)

    def _duration(self) -> float | None:
        c = self.current
        if c is None:
            return None
        return c.info.duration or c.track.duration

    def _emit_position(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_position < POSITION_EVERY:
            return
        self._last_position = now
        self.emit({"type": "position", "track": self.current.uid if self.current else None,
                   "position": round(self._position(), 3), "duration": self._duration()})

    def _emit_track(self, src: Source) -> None:
        self.emit({"type": "track", "track": src.uid, "source": src.info.label, "duration": self._duration(),
                   "position": src.start})

    def _state(self, state: str, track: str | None = None, position: float | None = None,
               duration: float | None = None) -> None:
        self.state = state
        same = track is None or (self.current is not None and self.current.uid == track)
        if position is None:
            position = self._position() if same else 0.0
        if duration is None and same:
            duration = self._duration()
        self.emit({"type": "state", "state": state, "track": track or (self.current.uid if self.current else None),
                   "position": round(position, 3), "duration": duration, "released": self.released})

    def shutdown(self) -> None:
        self._stop_feeder()
        self._close_output()


def _same_file_key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _kill(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass


def _plain(e: Exception) -> str:
    s = str(e).strip()
    if isinstance(e, tools.ToolError):
        s = s.replace("FFmpeg failed: ", "")
    return s or type(e).__name__


# --------------------------------------------------------------------------- the process


def main() -> int:
    # A windowed (no console) build may start with sys.stdin/stdout set to None even though the app gave it pipes.
    out = sys.stdout.buffer if sys.stdout is not None else os.fdopen(1, "wb")
    inp = sys.stdin.buffer if sys.stdin is not None else os.fdopen(0, "rb")
    out_lock = threading.Lock()

    def emit(event: dict) -> None:
        line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
        with out_lock:
            try:
                out.write(line)
                out.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass

    commands: queue.Queue = queue.Queue()

    def read_commands():
        for raw in iter(inp.readline, b""):
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                emit({"type": "error", "message": "The audio engine got a command it couldn't read."})
                continue
            if isinstance(msg, dict):
                commands.put(msg)
        commands.put({"cmd": "quit"})     # the app went away: stop playing and let go of the device

    threading.Thread(target=read_commands, name="tonearm-commands", daemon=True).start()
    engine = Engine(emit)
    emit({"type": "ready", "pid": os.getpid()})
    try:
        while True:
            try:
                msg = commands.get(timeout=0.05)
            except queue.Empty:
                msg = None
            if msg is not None and not engine.handle(msg):
                break
            try:
                engine.tick()
            except Exception as e:
                import traceback
                traceback.print_exc()
                emit({"type": "error", "message": f"{type(e).__name__}: {e}", "kind": "engine"})
    finally:
        engine.shutdown()
    return 0


__all__ = ["Engine", "Ring", "Source", "main", "probe_source"]
