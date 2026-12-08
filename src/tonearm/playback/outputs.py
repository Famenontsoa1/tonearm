"""Sound devices: listing them, picking a sample format they take, opening a stream, and saying in plain words what
happens to the sound on the way.

PortAudio (through the sounddevice package) does the talking. Each system has its own way to bit-perfect output:

- Windows: WASAPI in exclusive mode, with an explicit sample format so nothing is converted behind our back.
- macOS: Core Audio, switched to the file's sample rate and refusing to open when a conversion would be needed;
  hog mode keeps other apps out (see macos.py).
- Linux: an ALSA hardware device (hw:), which the system mixer can't touch.

There is also a "null" output that plays nowhere, as fast as asked, and can keep what it was given: tests use it,
and so does a computer without a sound card.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import asdict, dataclass

SYSTEM = {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "the system")

# Which PortAudio host API to use on each system, best first.
HOSTS = {"win32": ["Windows WASAPI"], "darwin": ["Core Audio"]}.get(
    sys.platform, ["ALSA", "JACK Audio Connection Kit", "OSS"])

DTYPE_BYTES = {"int16": 2, "int24": 3, "int32": 4, "float32": 4}
DTYPE_FFMPEG = {"int16": "s16le", "int24": "s24le", "int32": "s32le", "float32": "f32le"}
DTYPE_WORDS = {"int16": "16-bit", "int24": "24-bit", "int32": "32-bit", "float32": "32-bit float"}


class PlaybackUnavailable(RuntimeError):
    """PortAudio or the sounddevice package is missing."""


class CantPlay(RuntimeError):
    """This file can't be played this way on this device (the message says why, in plain words)."""


def sounddevice():
    try:
        import sounddevice as sd
    except ImportError:
        raise PlaybackUnavailable('Playback needs the sounddevice package. Install it with: pip install sounddevice')
    except OSError:
        raise PlaybackUnavailable("Playback needs PortAudio, which isn't installed. On Debian or Ubuntu: "
                                  "sudo apt install libportaudio2. On Fedora: sudo dnf install portaudio.")
    return sd


def khz(rate: int | float | None) -> str:
    return f"{rate / 1000:g} kHz" if rate else ""


# --------------------------------------------------------------------------- formats


@dataclass(frozen=True)
class StreamFormat:
    rate: int
    channels: int
    dtype: str                     # int16 | int24 | int32 | float32
    dop: bool = False              # DSD over PCM: each sample carries 16 DSD bits under a marker byte

    @property
    def frame_bytes(self) -> int:
        return DTYPE_BYTES[self.dtype] * self.channels

    @property
    def ffmpeg(self) -> tuple[str, str]:
        """(codec, raw format) for FFmpeg's output."""
        f = DTYPE_FFMPEG[self.dtype]
        return "pcm_" + f, f

    def compatible(self, other: "StreamFormat | None") -> bool:
        return other is not None and ((self.rate, self.channels, self.dtype, self.dop)
                                      == (other.rate, other.channels, other.dtype, other.dop))


@dataclass
class SourceInfo:
    """What the file holds (from ffprobe)."""

    codec: str
    rate: int
    channels: int
    bits: int | None = None
    is_float: bool = False
    lossless: bool = False
    audio_index: int = 0
    duration: float | None = None
    layout: str | None = None
    name: str = ""                 # FLAC, MP3...
    bitrate: int | None = None
    flac_md5: str | None = None    # from the FLAC header, when it has one
    # DSD (DSF, DFF, SACD): `rate` is then the PCM rate it's played at (or the DoP rate), dsd_rate the DSD rate.
    dsd_rate: int = 0
    dst: bool = False              # DST-compressed: only decodes to PCM
    dop: bool = False              # going out as DoP
    alt_rates: tuple = ()          # other PCM rates that will do when the device can't take `rate` (bit-perfect)

    @property
    def dsd(self) -> bool:
        return bool(self.dsd_rate)

    @property
    def rates(self) -> tuple:
        return (self.rate, *self.alt_rates)

    @property
    def label(self) -> str:
        """'FLAC 24-bit / 96 kHz', 'MP3 320 kbps / 44.1 kHz', 'SACD DSD64'."""
        if self.dsd:
            from .dsd import dsd_name
            return " ".join(x for x in (self.name, dsd_name(self.dsd_rate) + (", DST" if self.dst else "")) if x)
        if self.lossless:
            depth = f"{self.bits}-bit{' float' if self.is_float else ''}" if self.bits else ""
            body = " / ".join(x for x in (depth, khz(self.rate)) if x)
        else:
            body = " / ".join(x for x in (f"{round(self.bitrate / 1000)} kbps" if self.bitrate else "",
                                          khz(self.rate)) if x)
        return " ".join(x for x in (self.name, body) if x)

    @property
    def exact_ints(self) -> bool:
        """Decoding gives exact integer samples (lossless PCM, FLAC, ALAC...), so bit-perfect has a firm meaning."""
        return self.lossless and not self.is_float


def candidates(info: SourceInfo, bitperfect: bool) -> list[str]:
    """Sample formats to try, best first. In bit-perfect mode only ones that hold every sample exactly: a 16-bit file
    can go out as 24 or 32 bits (zeros below), never the other way round. DoP needs 24 bits (or 32, with zeros
    below)."""
    if info.dop:
        return ["int24", "int32"]
    if not bitperfect:
        return ["float32"]
    if info.exact_ints:
        bits = info.bits or 16
        if bits <= 16:
            return ["int16", "int24", "int32"]
        if bits <= 24:
            return ["int24", "int32"]
        return ["int32"]
    # Lossy files and float PCM decode to floating point: send that as it is when the device takes it.
    return ["float32", "int32", "int24"]


def channel_plan(info: SourceInfo, device_channels: int, bitperfect: bool) -> tuple[int, list[str], str]:
    """(channels to send, FFmpeg filter arguments, note for people)."""
    n = max(1, info.channels or 2)
    if info.dop:
        # DoP can't be mixed: every channel goes out as it is (mono as an exact copy on both sides).
        if n > device_channels:
            raise CantPlay(f"This recording has {n} channels and the device has {device_channels}, so it can't go "
                           "out as DoP. Turn DoP off to hear it converted and mixed down.")
        return (2 if n == 1 and device_channels >= 2 else n), [], ""
    if n == 1 and device_channels >= 2:
        # Mono on both speakers: an exact copy of the one channel (FFmpeg's pan does a pure channel mapping here).
        return 2, ["-af", "pan=stereo|c0=c0|c1=c0"], ""
    if n <= device_channels:
        return n, [], ""
    if bitperfect:
        raise CantPlay(f"This file has {n} channels and the device has {device_channels}, so it can't be played "
                       "bit-perfect here. Turn off bit-perfect mode to hear it mixed down.")
    out = max(2, min(device_channels, 2))
    from_words = {6: "5.1", 8: "7.1"}.get(n, f"{n} channels")
    return out, ["-ac", str(out)], f"Mixed down from {from_words} to {'stereo' if out == 2 else f'{out} channels'}"


# --------------------------------------------------------------------------- devices


@dataclass
class Device:
    id: str                        # "Core Audio: Topping E30": what settings remember
    name: str
    host: str
    index: int                     # PortAudio's number for it (changes when PortAudio restarts)
    channels: int
    rate: int                      # the sample rate the device runs at now
    default: bool = False
    hardware: bool = True          # Linux: an ALSA hw: device, which bit-perfect playback needs

    def to_json(self) -> dict:
        d = asdict(self)
        d.pop("index")
        return d


NULL_DEVICE = Device("Test output", "Test output", "Tonearm", -1, 8, 48000, True, True)


def backend_name() -> str:
    return os.environ.get("TONEARM_AUDIO_OUTPUT", "portaudio").strip().lower() or "portaudio"


def list_devices(refresh: bool = False) -> list[Device]:
    """Output devices on the system's preferred host API (WASAPI, Core Audio, ALSA), default first."""
    if backend_name() == "null":
        return [NULL_DEVICE]
    sd = sounddevice()
    if refresh:
        # PortAudio only sees devices that were there when it started: restart it to find a DAC plugged in later.
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            pass
    apis = sd.query_hostapis()
    names = [a["name"] for a in apis]
    host = next((h for h in HOSTS if h in names), names[0] if names else None)
    if host is None:
        return []
    api = apis[names.index(host)]
    out = []
    for i in api["devices"]:
        d = sd.query_devices(i)
        if d["max_output_channels"] <= 0:
            continue
        name = d["name"]
        hardware = "(hw:" in name if host == "ALSA" else True
        out.append(Device(f"{host}: {name}", name, host, i, int(d["max_output_channels"]),
                          int(d["default_samplerate"] or 0), i == api["default_output_device"], hardware))
    out.sort(key=lambda d: not d.default)
    return out


def find_device(device_id: str | None, refresh: bool = False) -> tuple[Device, bool]:
    """(device, found): the one asked for, or the default when it's empty or gone."""
    devices = list_devices(refresh)
    if not devices:
        raise CantPlay("No sound output was found. Connect speakers, headphones or a DAC and try again.")
    if device_id:
        for d in devices:
            if d.id == device_id:
                return d, True
        if not refresh:
            return find_device(device_id, refresh=True)
        return devices[0], False
    return devices[0], True


# --------------------------------------------------------------------------- streams


class NullStream:
    """Plays nowhere, `speed` times faster than real time (0 = as fast as it can, which outruns the decoder), and keeps
    what it was given in `capture` when that is a file path. Stands in for a sound card in tests."""

    def __init__(self, fmt: StreamFormat, callback, finished=None, speed: float = 1.0, capture: str | None = None,
                 blocksize: int = 1024):
        self.fmt, self.callback, self.finished = fmt, callback, finished
        self.speed, self.blocksize = speed, blocksize
        self.latency = 0.0
        self._capture = open(capture, "ab") if capture else None
        self._run = threading.Event()
        self._quit = False
        self._thread = threading.Thread(target=self._loop, name="tonearm-null-output", daemon=True)
        self._thread.start()

    @property
    def active(self) -> bool:
        return self._run.is_set()

    def _loop(self) -> None:
        buf = bytearray(self.blocksize * self.fmt.frame_bytes)
        mv = memoryview(buf)
        t0, frames = time.monotonic(), 0
        while not self._quit:
            if not self._run.wait(0.05):
                t0, frames = time.monotonic(), 0
                continue
            self.callback(mv, self.blocksize, None, None)
            if self._capture is not None:
                self._capture.write(buf)
            frames += self.blocksize
            if self.speed > 0:
                due = t0 + frames / self.fmt.rate / self.speed
                wait = due - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
            else:
                time.sleep(0)

    def start(self) -> None:
        self._run.set()

    def stop(self) -> None:
        self._run.clear()

    abort = stop

    def close(self) -> None:
        self._run.clear()
        self._quit = True
        self._thread.join(timeout=2)
        if self._capture is not None:
            self._capture.close()
            self._capture = None


@dataclass
class Opened:
    stream: object
    fmt: StreamFormat
    device: Device
    exclusive: bool
    device_rate: int | None        # the rate the device itself runs at (shared mode may differ from fmt.rate)
    notes: list[str]
    release: object = None         # called after the stream closes (gives back hog mode, restores the rate)


def _extra(sd, host: str, bitperfect: bool):
    if host == "Windows WASAPI":
        if bitperfect:
            return sd.WasapiSettings(exclusive=True, explicit_sample_format=True)
        return sd.WasapiSettings(auto_convert=True)
    if host == "Core Audio" and bitperfect:
        return sd.CoreAudioSettings(change_device_parameters=True, fail_if_conversion_required=True)
    return None


def open_stream(device: Device, info: SourceInfo, callback, *, bitperfect: bool, finished=None,
                null_options: dict | None = None) -> tuple[Opened, list[str]]:
    """Open an output for this source. Returns the stream and the FFmpeg filter arguments the decoder needs.
    Raises CantPlay with the reason when the device can't take it (in bit-perfect mode: as it is)."""
    channels, filters, note = channel_plan(info, device.channels, bitperfect)
    notes = [note] if note else []
    rate = info.rate or 44100
    if device.index < 0:                                  # the null output
        dtype = candidates(info, bitperfect)[0]
        fmt = StreamFormat(rate, channels, dtype, info.dop)
        opts = dict(null_options or {})
        stream = NullStream(fmt, callback, finished, speed=float(opts.get("speed", 1.0)),
                            capture=opts.get("capture"))
        return Opened(stream, fmt, device, bitperfect, rate, notes), filters

    sd = sounddevice()
    if bitperfect and device.host == "ALSA" and not device.hardware:
        raise CantPlay(f"Bit-perfect playback needs a hardware output, and “{device.name}” goes through the system "
                       "mixer. Pick a device with hw: in its name in Settings, Playback.")
    extra = _extra(sd, device.host, bitperfect)

    mac_dev = mac_rate0 = None
    hogged = False
    if bitperfect and device.host == "Core Audio":
        from . import macos
        mac_dev = macos.find_device(device.name)
        if mac_dev is not None:
            ok = macos.supports_rate(mac_dev, rate)
            if ok is False:
                raise CantPlay(f"{device.name} can't play {khz(rate)}, so this file can't be played bit-perfect on "
                               "it. Turn off bit-perfect mode to hear it converted by macOS.")
            mac_rate0 = macos.nominal_rate(mac_dev)
            hogged = macos.take(mac_dev)

    def give_back():
        if mac_dev is None:
            return
        from . import macos
        if hogged:
            macos.release(mac_dev)
        if mac_rate0 and macos.nominal_rate(mac_dev) != mac_rate0:
            macos.set_nominal_rate(mac_dev, mac_rate0)     # leave the device as we found it

    errors = []
    try:
        for dtype in candidates(info, bitperfect):
            fmt = StreamFormat(rate, channels, dtype, info.dop)
            try:
                sd.check_output_settings(device=device.index, channels=channels, dtype=dtype, samplerate=rate,
                                         extra_settings=extra)
                stream = sd.RawOutputStream(samplerate=rate, blocksize=0, device=device.index, channels=channels,
                                            dtype=dtype, latency="high", extra_settings=extra, callback=callback,
                                            finished_callback=finished, dither_off=True)
            except Exception as e:  # PortAudioError, ValueError: this format doesn't work, try the next
                errors.append(f"{DTYPE_WORDS[dtype]}: {e}")
                continue
            exclusive = bitperfect and (device.host in ("Windows WASAPI", "ALSA") or hogged)
            device_rate = rate if bitperfect else device.rate
            if mac_dev is not None:
                from . import macos
                now = macos.nominal_rate(mac_dev)
                if now and now != rate:
                    stream.close()
                    raise CantPlay(f"macOS didn't switch {device.name} to {khz(rate)} (it stays at {khz(now)}), so "
                                   "this file can't be played bit-perfect on it.")
            elif not bitperfect and device.host == "Core Audio":
                from . import macos
                d = macos.find_device(device.name)
                device_rate = (macos.nominal_rate(d) if d is not None else None) or device.rate
            if bitperfect and dtype != candidates(info, bitperfect)[0] and not info.dop:
                if info.exact_ints:
                    notes.append(f"Sent as {DTYPE_WORDS[dtype]} (the device doesn't take {info.bits}-bit); every "
                                 "sample is unchanged, with zeros below")
                else:
                    notes.append(f"Decoded to {DTYPE_WORDS[dtype]} for this device")
            if bitperfect and device.host == "Core Audio" and info.exact_ints and (info.bits or 16) > 24:
                notes.append("macOS carries samples as 32-bit float, which holds 24 bits exactly: the lowest bits of "
                             "this 32-bit file are rounded")
            return Opened(stream, fmt, device, exclusive, device_rate, notes, give_back), filters
    except CantPlay:
        give_back()
        raise
    give_back()
    raise CantPlay(_refusal(device, info, rate, bitperfect, errors))


def _refusal(device: Device, info: SourceInfo, rate: int, bitperfect: bool, errors: list[str]) -> str:
    joined = " ".join(errors).lower()
    busy = any(w in joined for w in ("busy", "in use", "unanticipated host error", "-9985", "-9999"))
    if busy and bitperfect:
        return (f"{device.name} is in use by another app, so Tonearm can't have it to itself. Close the other app "
                "or turn off bit-perfect mode.")
    if "sample rate" in joined or "samplerate" in joined:
        what = f"play {khz(rate)}"
    else:
        what = f"take {info.bits}-bit audio" if info.bits else "take this format"
    if bitperfect:
        return (f"{device.name} can't {what}, so this file can't be played bit-perfect on it. Turn off bit-perfect "
                f"mode to hear it converted by {SYSTEM}.")
    return f"{device.name} can't {what}. ({'; '.join(errors)[:300]})"


# --------------------------------------------------------------------------- words


def describe(info: SourceInfo, opened: Opened, *, bitperfect: bool, volume: float) -> dict:
    """What happens to the sound, for the player's signal path line and its menu."""
    fmt, dev = opened.fmt, opened.device
    notes = list(opened.notes)
    if info.dsd:
        level, title, detail = _describe_dsd(info, opened, bitperfect, notes)
        if not bitperfect and volume < 0.999:
            notes.insert(0, "Volume is turned down in Tonearm")
    elif bitperfect:
        level = "ok"
        excl = ", exclusive" if opened.exclusive else ""
        if info.exact_ints:
            title, detail = "Bit-perfect", f"{info.label} to {dev.name}{excl}, untouched"
        elif fmt.dtype == "float32":
            # A lossy file (or float PCM) has no integer samples to keep: what's sent untouched is the decoder's output.
            title, detail = "Bit-perfect", f"{info.label}, decoded and sent untouched to {dev.name}{excl}"
        else:
            title = "No resampling"
            detail = f"{info.label}, decoded to {DTYPE_WORDS[fmt.dtype]} for {dev.name}{excl}"
        if not opened.exclusive:
            notes.append("Other apps can still play sounds on this device at the same time, which mixes them in")
        notes.append("Volume is up to your DAC or amplifier")
    else:
        dr = opened.device_rate
        if dr and dr != fmt.rate:
            level = "warn"
            title = f"Resampled to {khz(dr)}"
            detail = f"{SYSTEM[:1].upper() + SYSTEM[1:]} converts {khz(fmt.rate)} for {dev.name}"
        else:
            level = "idle"
            title = "Shared output"
            detail = f"{info.label} to {dev.name}, mixed with other sounds"
        if volume < 0.999:
            notes.append("Volume is turned down in Tonearm")
        notes.append("Bit-perfect mode sends the samples untouched")
    return {"level": level, "title": title, "detail": detail, "notes": notes, "source": info.label,
            "device": dev.name, "device_id": dev.id, "host": dev.host, "rate": fmt.rate,
            "device_rate": opened.device_rate, "format": fmt.dtype, "channels": fmt.channels,
            "exclusive": opened.exclusive, "bitperfect": bitperfect, "dop": fmt.dop, "dsd": info.dsd}


def _describe_dsd(info: SourceInfo, opened: Opened, bitperfect: bool, notes: list[str]) -> tuple[str, str, str]:
    """(level, title, detail) for DSD, which reaches the device either untouched as DoP or converted to PCM.
    Adds what else is worth knowing to `notes`."""
    from .dsd import dsd_name
    fmt, dev = opened.fmt, opened.device
    excl = ", exclusive" if opened.exclusive else ""
    if fmt.dop:
        if not opened.exclusive:
            notes.append("Other apps can still play sounds on this device at the same time, which would break DoP")
        notes.append("Your DAC must understand DoP: one that doesn't plays it as noise. Turn DoP off if you hear hiss")
        notes.append("Volume is up to your DAC or amplifier")
        return ("ok", f"DoP, {dsd_name(info.dsd_rate)} untouched",
                f"{info.label} to {dev.name} as DoP{excl}: the DAC gets the DSD bits as they are")
    rate = khz(fmt.rate)
    title = f"DSD to PCM {rate}"                  # short enough for the player bar; the detail says the rest
    detail = f"{info.label} converted to {DTYPE_WORDS[fmt.dtype]} PCM at {rate} for {dev.name}{excl}"
    level = "idle"
    if bitperfect:
        if fmt.rate != info.rate:
            level = "warn"
            notes.append(f"{dev.name} can't take {khz(info.rate)}, so the DSD is converted to {rate} instead")
        if not opened.exclusive:
            notes.append("Other apps can still play sounds on this device at the same time, which mixes them in")
        notes.append("Volume is up to your DAC or amplifier")
        if not info.dst and not any("DoP" in n for n in notes):
            notes.append("A DAC that takes DoP can get the DSD untouched: turn on DoP in the output menu")
    else:
        dr = opened.device_rate
        if dr and dr != fmt.rate:
            level = "warn"
            title = f"Resampled to {khz(dr)}"
            detail += f"; {SYSTEM} then converts it to {khz(dr)}"
        else:
            detail += ", mixed with other sounds"
        notes.append("Bit-perfect mode with DoP sends the DSD untouched to a DAC that takes it")
    notes.append("The level is as converted: SACD's full level is about 6 dB below PCM's")
    return level, title, detail
