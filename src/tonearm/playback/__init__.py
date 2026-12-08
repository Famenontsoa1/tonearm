"""Playback: a player that never changes the sound behind your back.

The audio runs in a process of its own (`engine.py`, started by `Player` in `client.py`), so a busy window, a big
library loading or a quality check can't make it stutter. FFmpeg decodes; PortAudio (through the sounddevice
package) talks to the sound card.

Two ways to play, and the player always says which one is in use:

- **Shared** (the default): like any app. The system mixes Tonearm with other sounds and converts the sample rate
  when the device runs at another one; Tonearm's volume slider works.
- **Bit-perfect**: the samples reach the device untouched. Tonearm takes the device for itself where the system
  allows it (WASAPI exclusive mode on Windows, hog mode on macOS, a hardware device on Linux), switches it to the
  file's sample rate, and leaves the volume to the DAC or amplifier. A file the device can't take as it is isn't
  played in this mode: the player says why instead of converting it quietly.

DSD (DSF and DFF files, SACD disc images) is converted to PCM on the fly (176.4 kHz), or, in bit-perfect mode with DoP
turned on, sent to the DAC untouched as DoP (see dsd.py). Dolby and DTS files aren't played yet: they need decoding or
passthrough, which come later. Nothing here imports Qt.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields

# Raised by the command line or an app to start the audio process from a frozen (PyInstaller) build, where
# `python -m tonearm.playback` isn't available: the app runs itself again with this argument.
AUDIO_SERVICE_FLAG = "--tonearm-audio-service"

DOLBY_CODECS = {"ac3", "eac3", "truehd", "mlp", "ac4"}
DTS_CODECS = {"dts"}


@dataclass
class Track:
    """One entry to play. `uid` is the caller's name for it: events about this entry carry it back."""

    uid: str
    path: str
    title: str = ""
    artist: str = ""
    album: str = ""
    duration: float | None = None
    sacd_track: int = 0                # a track of an SACD disc image (`path`): its number, 1 and up
    sacd_area: str = ""                # stereo | multichannel ("": the stereo one, if the disc has it)

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> "Track":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


def unplayable_reason(codec: str | None, profile: str | None = None, kind: str = "audio") -> tuple[str, str] | None:
    """(short reason, longer explanation) when Tonearm can't play this yet; None when it can (or may: unknown files
    are handed to FFmpeg, which says what's wrong)."""
    if kind == "cue":
        return ("Cue sheets play through their album file",
                "Play the album: its one long file holds the tracks this cue sheet describes.")
    c = (codec or "").lower()
    if c in DOLBY_CODECS:
        return ("Dolby audio can't be played yet",
                "Dolby Digital, Dolby Digital Plus and TrueHD need decoding or passthrough to an amplifier, which come "
                "in a later version.")
    if c in DTS_CODECS:
        return ("DTS audio can't be played yet",
                "DTS needs decoding or passthrough to an amplifier, which come in a later version.")
    return None


def item_unplayable(item) -> tuple[str, str] | None:
    """unplayable_reason for a library.FileItem."""
    if item.kind == "cue":
        return unplayable_reason(None, kind="cue")
    qi = item.qi
    if item.loaded and qi is None and item.level == "warn" and "No audio" in (item.status or ""):
        return "No audio to play", "This file has no audio track."
    return unplayable_reason(qi.codec if qi else None)


def make_track(item, uid: str) -> Track:
    """A Track for a library.FileItem (or one of the tracks library.sacd_tracks() gives for a disc image)."""
    return Track(uid=uid, path=str(item.path), title=item.title, artist=item.artist,
                 album=item.tag("album"), duration=item.duration, sacd_track=int(item.extra.get("sacd_track") or 0),
                 sacd_area=item.extra.get("sacd_area") or "")


def __getattr__(name):
    # Player pulls in subprocess and threading; import it when it's asked for.
    if name == "Player":
        from .client import Player
        return Player
    raise AttributeError(name)
