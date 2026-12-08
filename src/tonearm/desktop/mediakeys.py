"""The Mac's play/pause, next and previous keys (F7, F8, F9, headphone buttons, Control Center).

macOS doesn't send these keys to the app in front as key presses: it sends them to the app that says it is playing,
through MediaPlayer's remote commands, and launches Music when no app says so. This registers Tonearm for those
commands and keeps the Now Playing entry (title, artist, album, time) up to date while something plays.

It talks to the Objective-C runtime with ctypes, so it needs no extra package. Elsewhere than macOS it does nothing.
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import c_bool, c_char_p, c_double, c_long, c_ulong, c_void_p

from PySide6.QtCore import QObject, QTimer

_MEDIAPLAYER = "/System/Library/Frameworks/MediaPlayer.framework/MediaPlayer"

# MPNowPlayingPlaybackState
_STATE = {"playing": 1, "loading": 1, "paused": 2, "stopped": 3}
# MPRemoteCommandHandlerStatus
_OK, _NOTHING_TO_PLAY = 0, 110

_COMMANDS = (("playCommand", "play"), ("pauseCommand", "pause"), ("togglePlayPauseCommand", "toggle"),
             ("stopCommand", "stop"), ("nextTrackCommand", "next"), ("previousTrackCommand", "previous"),
             ("changePlaybackPositionCommand", "position"))

_current: "MediaKeys | None" = None        # the instance the commands go to
_runtime: "_Runtime | None" = None


class _Runtime:
    """Just enough of the Objective-C runtime: classes, selectors, typed message sends."""

    def __init__(self):
        self.objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
        self.mp = ctypes.cdll.LoadLibrary(_MEDIAPLAYER)
        o = self.objc
        o.objc_getClass.restype, o.objc_getClass.argtypes = c_void_p, [c_char_p]
        o.sel_registerName.restype, o.sel_registerName.argtypes = c_void_p, [c_char_p]
        o.objc_allocateClassPair.restype = c_void_p
        o.objc_allocateClassPair.argtypes = [c_void_p, c_char_p, ctypes.c_size_t]
        o.objc_registerClassPair.argtypes = [c_void_p]
        o.class_addMethod.restype, o.class_addMethod.argtypes = c_bool, [c_void_p, c_void_p, c_void_p, c_char_p]
        o.objc_autoreleasePoolPush.restype = c_void_p
        o.objc_autoreleasePoolPop.argtypes = [c_void_p]
        self._send_addr = ctypes.cast(o.objc_msgSend, c_void_p).value
        self._sends: dict = {}
        self._imps: list = []             # ctypes callbacks must outlive the class that uses them
        self.target = self._make_target()

    def cls(self, name: str) -> int:
        return self.objc.objc_getClass(name.encode())

    def sel(self, name: str) -> int:
        return self.objc.sel_registerName(name.encode())

    def send(self, restype, obj, selector: str, *args, argtypes=()):
        key = (restype, tuple(argtypes))
        f = self._sends.get(key)
        if f is None:
            f = self._sends[key] = ctypes.CFUNCTYPE(restype, c_void_p, c_void_p, *argtypes)(self._send_addr)
        return f(obj, self.sel(selector), *args)

    def const(self, name: str) -> int:
        return c_void_p.in_dll(self.mp, name).value

    def string(self, text: str) -> int:
        return self.send(c_void_p, self.cls("NSString"), "stringWithUTF8String:", text.encode("utf-8"),
                         argtypes=(c_char_p,))

    def number(self, value: float) -> int:
        return self.send(c_void_p, self.cls("NSNumber"), "numberWithDouble:", float(value), argtypes=(c_double,))

    def _make_target(self) -> int:
        """An NSObject subclass whose methods hand each command to the current MediaKeys."""
        name = b"TonearmRemoteCommandTarget"
        cls = self.objc.objc_getClass(name)
        if not cls:
            cls = self.objc.objc_allocateClassPair(self.cls("NSObject"), name, 0)
            handler = ctypes.CFUNCTYPE(c_long, c_void_p, c_void_p, c_void_p)
            for _, command in _COMMANDS:
                imp = handler(lambda _self, _cmd, event, c=command: _dispatch(c, event))
                self._imps.append(imp)
                self.objc.class_addMethod(cls, self.sel(command + ":"), ctypes.cast(imp, c_void_p), b"q@:@")
            self.objc.objc_registerClassPair(cls)
        obj = self.send(c_void_p, cls, "alloc")
        return self.send(c_void_p, obj, "init")


def _dispatch(command: str, event) -> int:
    m = _current
    if m is None:
        return _NOTHING_TO_PLAY
    try:
        return m._command(command, event)
    except Exception:                  # an exception must not cross back into Objective-C
        return _NOTHING_TO_PLAY


def available() -> bool:
    """On a Mac, on a real screen: tests (offscreen) must not take over the media keys of the Mac they run on."""
    from PySide6.QtGui import QGuiApplication
    return sys.platform == "darwin" and QGuiApplication.platformName() != "offscreen"


class MediaKeys(QObject):
    """Connects a PlayerController to the Mac's media keys and Now Playing."""

    def __init__(self, playback, parent=None, enabled: bool | None = None):
        super().__init__(parent)
        global _current, _runtime
        self.pb = playback
        self.rt = None
        if not (available() if enabled is None else enabled and sys.platform == "darwin"):
            return
        try:
            _runtime = _runtime or _Runtime()
        except OSError:
            return
        self.rt = _runtime
        center = self.rt.send(c_void_p, self.rt.cls("MPRemoteCommandCenter"), "sharedCommandCenter")
        for prop, command in _COMMANDS:
            cmd = self.rt.send(c_void_p, center, prop)
            self.rt.send(None, cmd, "addTarget:action:", self.rt.target, self.rt.sel(command + ":"),
                         argtypes=(c_void_p, c_void_p))
            self.rt.send(None, cmd, "setEnabled:", True, argtypes=(c_bool,))
        _current = self
        self._at = (0.0, 0.0)                  # (position, monotonic time) last told, to notice seeks
        playback.changed.connect(self.update)
        playback.playing_item.connect(lambda *_: self.update())
        playback.position_changed.connect(self._position)
        self.update()

    # ------------------------------------------------------------- commands

    def _command(self, command: str, event) -> int:
        pb = self.pb
        if command == "position":
            if pb.current is None:
                return _NOTHING_TO_PLAY
            t = self.rt.send(c_double, event, "positionTime")
            QTimer.singleShot(0, lambda: pb.seek(max(0.0, t)))
            return _OK
        if not pb.active:
            return _NOTHING_TO_PLAY
        if command == "play":
            act = (lambda: None) if pb.playing else pb.toggle
        elif command == "pause":
            act = pb.toggle if pb.playing else (lambda: None)
        else:
            act = {"toggle": pb.toggle, "stop": pb.stop, "next": pb.next, "previous": pb.previous}[command]
        QTimer.singleShot(0, act)             # not inside the Objective-C call
        return _OK

    # ---------------------------------------------------------- now playing

    def _position(self, position: float, _duration) -> None:
        pos, when = self._at
        expected = pos + (time.monotonic() - when if self.pb.state == "playing" else 0.0)
        if abs(position - expected) > 1.5:     # a seek: macOS works the rest out from the rate
            self.update()

    def update(self) -> None:
        if self.rt is None:
            return
        pb, rt = self.pb, self.rt
        item = pb.current
        pool = rt.objc.objc_autoreleasePoolPush()
        try:
            center = rt.send(c_void_p, rt.cls("MPNowPlayingInfoCenter"), "defaultCenter")
            if item is None or (pb.state == "stopped" and not pb.active):
                rt.send(None, center, "setNowPlayingInfo:", None, argtypes=(c_void_p,))
                rt.send(None, center, "setPlaybackState:", _STATE["stopped"], argtypes=(c_ulong,))
                return
            info = rt.send(c_void_p, rt.cls("NSMutableDictionary"), "dictionary")

            def put(key: str, value) -> None:
                rt.send(None, info, "setObject:forKey:", value, rt.const(key), argtypes=(c_void_p, c_void_p))

            put("MPMediaItemPropertyTitle", rt.string(item.title))
            if item.artist:
                put("MPMediaItemPropertyArtist", rt.string(item.artist))
            if item.tag("album"):
                put("MPMediaItemPropertyAlbumTitle", rt.string(item.tag("album")))
            duration = pb.duration or item.duration
            if duration:
                put("MPMediaItemPropertyPlaybackDuration", rt.number(duration))
            put("MPNowPlayingInfoPropertyElapsedPlaybackTime", rt.number(pb.position))
            put("MPNowPlayingInfoPropertyPlaybackRate", rt.number(1.0 if pb.state == "playing" else 0.0))
            rt.send(None, center, "setNowPlayingInfo:", info, argtypes=(c_void_p,))
            rt.send(None, center, "setPlaybackState:", _STATE.get(pb.state, 3), argtypes=(c_ulong,))
            self._at = (pb.position, time.monotonic())
        finally:
            rt.objc.objc_autoreleasePoolPop(pool)

    def close(self) -> None:
        global _current
        if _current is self:
            _current = None
        if self.rt is not None:
            pool = self.rt.objc.objc_autoreleasePoolPush()
            try:
                center = self.rt.send(c_void_p, self.rt.cls("MPNowPlayingInfoCenter"), "defaultCenter")
                self.rt.send(None, center, "setNowPlayingInfo:", None, argtypes=(c_void_p,))
                self.rt.send(None, center, "setPlaybackState:", _STATE["stopped"], argtypes=(c_ulong,))
            finally:
                self.rt.objc.objc_autoreleasePoolPop(pool)
