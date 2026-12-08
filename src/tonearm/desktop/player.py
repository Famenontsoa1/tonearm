"""The desktop player: what the app asks the audio engine to play, the bar at the bottom of the window, and the queue.

The sound is made in a process of its own (tonearm.playback): this file sends it commands and shows what it reports,
so a busy window can't make the music stutter, and the player always says what happens to the sound on the way.
"""

from __future__ import annotations

import json

from PySide6.QtCore import (QAbstractListModel, QItemSelectionModel, QMimeData, QModelIndex, QObject, QPoint, QPointF,
                            QRectF, QSize, Qt, Signal)
from PySide6.QtGui import QAction, QActionGroup, QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListView, QMenu,
                               QSizePolicy, QSlider, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget, QWidgetAction)

from .. import formats
from ..library import expand_sacd
from ..playback import Track, item_unplayable, make_track
from ..playback.client import Player
from ..playback.queue import PlayQueue
from . import icons, theme
from .widgets import ElideLabel, IconButton, KeyFocus, RoundAction, count, label, paint_lamp

QUEUE_MIME = "application/x-tonearm-queue"


def clock(secs) -> str:
    if secs is None:
        return "–:––"
    secs = max(0, int(secs))
    h, m, s = secs // 3600, secs % 3600 // 60, secs % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# =========================================================================== the controller


class PlayerController(QObject):
    """Owns the play queue and the audio process; the bar, the queue panel and the pages listen to its signals."""

    changed = Signal()                       # play state, current track, signal path, errors
    position_changed = Signal(float, object)   # seconds, duration
    queue_changed = Signal()
    playing_item = Signal(object)            # the FileItem now playing, or None
    devices_changed = Signal()
    _engine_event = Signal(object)

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        s = main.settings
        self.queue = PlayQueue()
        self.queue.set_repeat(s.play_repeat)
        self.queue.shuffle = bool(s.play_shuffle)
        self.state = "stopped"               # stopped | loading | playing | paused
        self.position = 0.0
        self.duration: float | None = None
        self.output: dict | None = None      # the engine's description of the signal path
        self.verified: dict | None = None    # the last checksum check
        self.devices: list[dict] = []
        self.devices_error = ""
        self.error = ""
        self._fails = 0
        self._failed: set[str] = set()       # queued files the engine couldn't play while another one was playing
        self._holds = 0
        self._held: dict | None = None
        self._engine_event.connect(self._on_event)       # events come from a reader thread: queued to this one
        self.player = Player(self._engine_event.emit)
        self.player.configure(device=s.play_device, bitperfect=bool(s.play_bitperfect), volume=float(s.play_volume),
                              dop=bool(s.play_dop))
        self.apply_tool_paths()

    # ------------------------------------------------------------------ reading

    @property
    def current(self):
        e = self.queue.current
        return e.item if e is not None else None

    @property
    def active(self) -> bool:
        return len(self.queue) > 0

    @property
    def playing(self) -> bool:
        return self.state in ("playing", "loading")

    @property
    def bitperfect(self) -> bool:
        return bool(self.main.settings.play_bitperfect)

    @property
    def dop(self) -> bool:
        return bool(self.main.settings.play_dop)

    @property
    def volume(self) -> float:
        return float(self.main.settings.play_volume)

    def _track(self, entry) -> Track:
        return make_track(entry.item, entry.uid)

    def _following(self) -> Track | None:
        i = self.queue.following(auto=True)
        return self._track(self.queue.entries[i]) if i is not None else None

    @staticmethod
    def playable(items) -> tuple[list, dict[str, int]]:
        """(items Tonearm can play, {reason: how many} for the others). An SACD disc image becomes its tracks."""
        ok, left_out = [], {}
        for it in expand_sacd(items):
            if it.kind not in ("audio", "video"):
                continue
            why = item_unplayable(it)
            if why:
                left_out[why[0]] = left_out.get(why[0], 0) + 1
            else:
                ok.append(it)
        return ok, left_out

    def _say_left_out(self, left_out: dict[str, int], played: int) -> None:
        if not left_out:
            return
        parts = [f"{reason} ({count(n)} left out)" if played else reason for reason, n in left_out.items()]
        self.main.notify(". ".join(parts) + ".", "warn")

    # ------------------------------------------------------------------ what people ask for

    def play(self, items, start_item=None) -> None:
        """Play these in order (the queue becomes them), from `start_item` when given."""
        ok, left_out = self.playable(items)
        self._say_left_out(left_out, len(ok))
        if not ok:
            return
        start = next((i for i, it in enumerate(ok) if it is start_item), 0)
        if self.queue.shuffle and start_item is None:
            start = self.queue._rng.randrange(len(ok))
        self.queue.replace(ok, start)
        self._fails = 0
        self._play_current()
        self.queue_changed.emit()

    def play_next(self, items) -> None:
        ok, left_out = self.playable(items)
        self._say_left_out(left_out, len(ok))
        if not ok:
            return
        if not self.active:
            self.play(ok)
            return
        self.queue.add_next(ok)
        self._queue_edited()
        self.main.notify(f"{count(len(ok), 'track')} will play next.")

    def add(self, items) -> None:
        ok, left_out = self.playable(items)
        self._say_left_out(left_out, len(ok))
        if not ok:
            return
        if not self.active:
            self.play(ok)
            return
        self.queue.add(ok)
        self._queue_edited()
        self.main.notify(f"Added {count(len(ok), 'track')} to the queue.")

    def toggle(self) -> None:
        if self.queue.current is None:
            if self.active:
                self.queue.jump(0)
                self._play_current()
            return
        if self.state in ("playing", "loading"):
            self.player.pause()
            self.state = "paused"
            self.changed.emit()
        elif self.state == "paused":
            self.player.resume()
            self.state = "playing"
            self.changed.emit()
        else:
            self._play_current()

    def next(self) -> None:
        i = self.queue.following(auto=False)
        if i is None:
            return
        self.queue.jump(i)
        self._play_current()
        self.queue_changed.emit()

    def previous(self) -> None:
        if self.position > 3 and self.state in ("playing", "paused"):
            self.seek(0.0)
            return
        i = self.queue.preceding()
        if i is None:
            self.seek(0.0)
            return
        self.queue.jump(i)
        self._play_current()
        self.queue_changed.emit()

    def seek(self, position: float) -> None:
        if self.queue.current is None:
            return
        self.position = max(0.0, position)
        if self.state == "stopped":
            self._play_current(start=self.position)
        else:
            self.player.seek(self.position)
        self.position_changed.emit(self.position, self.duration)

    def stop(self) -> None:
        self.player.stop()
        self.state, self.position = "stopped", 0.0
        self.changed.emit()
        self.position_changed.emit(0.0, self.duration)

    def jump(self, uid: str) -> None:
        i = self.queue.find(uid)
        if i >= 0:
            self.queue.jump(i)
            self._play_current()
            self.queue_changed.emit()

    def remove(self, uids) -> None:
        cur = self.queue.current
        self.queue.remove(uids)
        if cur is not None and self.queue.current is not cur:
            if self.queue.current is not None and self.state != "stopped":
                self._play_current()
            else:
                self.stop()
                self.playing_item.emit(self.current)
        self._queue_edited()

    def move(self, uid: str, to: int) -> None:
        self.queue.move(uid, to)
        self._queue_edited()

    def clear(self) -> None:
        self.stop()
        self.queue.clear()
        self.output = self.verified = None
        self.error = ""
        self.playing_item.emit(None)
        self.queue_changed.emit()
        self.changed.emit()

    def set_volume(self, value: float) -> None:
        value = max(0.0, min(1.0, float(value)))
        self.main.settings.play_volume = value
        self.player.set_volume(value)
        self.changed.emit()

    def nudge_volume(self, step: float) -> None:
        if not self.bitperfect:
            self.set_volume(self.volume + step)

    def set_bitperfect(self, on: bool) -> None:
        self.main.settings.play_bitperfect = bool(on)
        self.player.configure(bitperfect=bool(on))
        self.changed.emit()

    def set_dop(self, on: bool) -> None:
        self.main.settings.play_dop = bool(on)
        self.player.configure(dop=bool(on))
        self.changed.emit()

    def set_device(self, device_id: str) -> None:
        self.main.settings.play_device = device_id or ""
        self.player.configure(device=device_id or "")
        self.changed.emit()

    def refresh_devices(self) -> None:
        self.player.request_devices(refresh=True)

    def set_repeat(self, mode: str) -> None:
        self.queue.set_repeat(mode)
        self.main.settings.play_repeat = self.queue.repeat
        self._queue_edited()

    def cycle_repeat(self) -> None:
        self.set_repeat({"off": "all", "all": "one", "one": "off"}[self.queue.repeat])

    def set_shuffle(self, on: bool) -> None:
        self.queue.set_shuffle(on)
        self.main.settings.play_shuffle = self.queue.shuffle
        self._queue_edited()

    def apply_tool_paths(self) -> None:
        s = self.main.settings
        self.player.configure(ffmpeg=s.ffmpeg_path or "", ffprobe=s.ffprobe_path or "")

    # -- around Tonearm's own writes
    def hold(self, paths) -> None:
        """Tonearm is about to write to these files: if one of them is playing, let go of it (and the device)."""
        self._holds += 1
        if self._held is not None or self.queue.current is None or self.state == "stopped":
            return
        self._held = self.player.release([str(p) for p in paths])

    def unhold(self) -> None:
        """The writes are done: carry on where playback was, from the file's new name if it was renamed."""
        self._holds = max(0, self._holds - 1)
        if self._holds or self._held is None:
            return
        held, self._held = self._held, None
        if self.queue.current is not None:
            self._play_current(start=float(held.get("position") or 0.0), paused=not held.get("was_playing"),
                               announce=False)

    def shutdown(self) -> None:
        self.player.close()

    # ------------------------------------------------------------------ talking to the engine

    def _play_current(self, start: float = 0.0, paused: bool = False, announce: bool = True) -> None:
        e = self.queue.current
        if e is None:
            return
        if not self.player.running:
            self.player.request_devices()     # for the output menu (this starts the audio process)
        if announce:
            self.error = ""
            self.verified = None
        self.position, self.duration = start, e.item.duration
        self.state = "paused" if paused else "loading"
        self.player.play(self._track(e), next=self._following(), start=start, paused=paused)
        self.playing_item.emit(e.item)
        self.changed.emit()
        self.position_changed.emit(self.position, self.duration)

    def _queue_edited(self) -> None:
        if self.queue.current is not None and self.state != "stopped":
            self.player.set_next(self._following())
        self.queue_changed.emit()

    def _name(self, uid) -> str:
        i = self.queue.find(uid) if uid else -1
        return self.queue.entries[i].item.path.name if i >= 0 else "this file"

    def _on_event(self, ev: dict) -> None:
        kind = ev.get("type")
        cur = self.queue.current
        mine = cur is not None and ev.get("track") == cur.uid
        if kind == "position":
            if mine:
                self.position = float(ev.get("position") or 0.0)
                self.duration = ev.get("duration") or self.duration
                self.position_changed.emit(self.position, self.duration)
        elif kind == "state":
            if mine or (ev.get("state") == "stopped" and not ev.get("track")):
                self.state = ev.get("state", "stopped")
                if mine:
                    self.position = float(ev.get("position") or 0.0)
                    self.duration = ev.get("duration") or self.duration
                self.changed.emit()
                self.position_changed.emit(self.position, self.duration)
        elif kind == "track":
            uid = ev.get("track")
            if not mine:
                i = self.queue.find(uid)
                if i < 0:                    # it left the queue after the engine had started on it
                    self.next()
                    return
                self.queue.jump(i)
                self.playing_item.emit(self.queue.current.item)
                self.queue_changed.emit()
            self._fails = 0
            self.error = ""
            self.position = float(ev.get("position") or 0.0)
            self.duration = ev.get("duration") or self.duration
            self.player.set_next(self._following())
            self.changed.emit()
        elif kind == "output":
            self.output = {k: v for k, v in ev.items() if k != "type"}
            self.changed.emit()
        elif kind == "verified":
            self.verified = ev
            self.main.log(f"{self._name(ev.get('track'))}: {ev.get('message', '')}.")
            self.changed.emit()
        elif kind == "ended":
            uid = ev.get("track")
            if not mine and uid not in self._failed:
                return
            if uid in self._failed:
                self._failed.discard(uid)
                i = self.queue.find(uid)
                if i >= 0:
                    self.queue.jump(i)
                    nxt = self.queue.following(auto=False)
                    if nxt is not None:
                        self.queue.jump(nxt)
                        self._play_current()
                        self.queue_changed.emit()
                        return
            self.state, self.position = "stopped", 0.0
            self.changed.emit()
            self.position_changed.emit(0.0, self.duration)
        elif kind == "error":
            self._on_error(ev)
        elif kind == "warning":
            self.main.notify(ev.get("message", ""), "warn")
            self.main.log(f"Playback: {ev.get('message', '')}")
        elif kind == "devices":
            self.devices = list(ev.get("devices") or [])
            self.devices_error = ev.get("error") or ""
            self.devices_changed.emit()

    def _on_error(self, ev: dict) -> None:
        msg, kind, uid = ev.get("message", ""), ev.get("kind"), ev.get("track")
        self.main.log(f"Playback: {msg}" + (f" ({ev['detail']})" if ev.get("detail") else ""))
        cur = self.queue.current
        if kind in ("cantplay", "decode") and uid and self.queue.find(uid) >= 0:
            if cur is not None and uid != cur.uid and self.state in ("playing", "loading", "paused"):
                self._failed.add(uid)        # the next file, found broken while this one plays: skip it later
                self.main.notify(msg, "warn")
                return
            self.error = msg
            self._fails += 1
            self.queue.jump(self.queue.find(uid))
            nxt = self.queue.following(auto=False)
            if nxt is not None and nxt != self.queue.index and self._fails < len(self.queue):
                self.main.notify(msg, "warn")
                self.queue.jump(nxt)
                self._play_current(announce=False)
                self.queue_changed.emit()
                return
            self.state = "stopped"
            self.main.notify(msg, "error")
        else:
            self.error = msg
            if kind in ("engine", "unavailable", "device", "cantplay", "decode"):
                self.state = "stopped"
            self.main.notify(msg, "error")
        self.changed.emit()


# =========================================================================== the bar


class SeekBar(QWidget):
    """A thin line with the played part lit; click or drag to move."""

    seek = Signal(float)                     # fraction, when the mouse lets go

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(18)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName("Position in the track")
        self.fraction = 0.0
        self._drag: float | None = None

    def set_fraction(self, f: float) -> None:
        if self._drag is None:
            self.fraction = max(0.0, min(1.0, f))
            self.update()

    def _frac(self, x: float) -> float:
        return max(0.0, min(1.0, (x - 6) / max(1, self.width() - 12)))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy = self.height() / 2
        track = QRectF(6, cy - 2, self.width() - 12, 4)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#2A3236"))
        p.drawRoundedRect(track, 2, 2)
        f = self._drag if self._drag is not None else self.fraction
        if self.isEnabled() and f > 0:
            p.setBrush(QColor(theme.accent()))
            p.drawRoundedRect(QRectF(track.x(), track.y(), track.width() * f, 4), 2, 2)
        if self.isEnabled() and (self.underMouse() or self._drag is not None):
            p.setBrush(QColor(theme.WHITE))
            p.drawEllipse(QPointF(track.x() + track.width() * f, cy), 6, 6)
        p.end()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.isEnabled():
            self._drag = self._frac(e.position().x())
            self.update()

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self._drag = self._frac(e.position().x())
        self.update()

    def mouseReleaseEvent(self, e):
        if self._drag is not None and e.button() == Qt.LeftButton:
            f, self._drag = self._frac(e.position().x()), None
            self.fraction = f
            self.update()
            self.seek.emit(f)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)


class CoverThumb(QWidget):
    clicked = Signal()

    def __init__(self, size: int = 48, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.pm = None
        self.setCursor(Qt.PointingHandCursor)

    def set_pixmap(self, pm) -> None:
        self.pm = pm
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 5, 5)
        p.setClipPath(path)
        if self.pm is not None:
            p.drawPixmap(self.rect(), self.pm)
        else:
            p.fillRect(self.rect(), QColor(theme.RAISED2))
            s = self.width() // 2
            p.drawPixmap(QPoint((self.width() - s) // 2, (self.height() - s) // 2), icons.pixmap("album", theme.IDLE, s))
        p.end()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


class PathButton(KeyFocus, QAbstractButton):
    """The signal path in two words, with its lamp: Bit-perfect, Shared output, Resampled to 48 kHz."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.level, self.title = "idle", "Shared output"
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(34)
        self.setAccessibleName("Sound output")

    def set_path(self, level: str, title: str, tip: str) -> None:
        self.level, self.title = level, title
        self.setToolTip(tip)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(theme.font(13, 700))
        return QSize(fm.horizontalAdvance(self.title) + 54, 34)

    def minimumSizeHint(self) -> QSize:
        return QSize(60, 34)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.underMouse() or self.isDown():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.RAISED2))
            p.drawRoundedRect(r, 8, 8)
        if self.ring():
            p.setPen(QPen(QColor("#8FE6D6"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 7, 7)
        paint_lamp(p, QPointF(14, self.height() / 2), theme.level_color(self.level), self.level in ("ok", "warn"))
        p.setFont(theme.font(13, 700))
        col = {"ok": theme.accent(), "warn": theme.AMBER_TEXT}.get(self.level, theme.TEXT2)
        p.setPen(QColor(col))
        text_r = QRectF(28, 0, self.width() - 48, self.height())
        p.drawText(text_r, Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.title, Qt.ElideRight, int(text_r.width())))
        p.drawPixmap(QPoint(self.width() - 20, (self.height() - 12) // 2), icons.pixmap("chevron", theme.TEXT3, 12))
        p.end()

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)


SLIDER_STYLE = f"""
QSlider {{ min-height: 20px; }}
QSlider::groove:horizontal {{ height: 4px; background: #2A3236; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {{accent}}; border-radius: 2px; }}
QSlider::sub-page:horizontal:disabled {{ background: #3A4246; }}
QSlider::handle:horizontal {{ background: {theme.WHITE}; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }}
QSlider::handle:horizontal:disabled {{ background: #5F6B6B; }}
"""


class PlayerBar(QFrame):
    """Now playing, the transport, where the sound goes, the volume and the queue button."""

    queue_toggled = Signal(bool)
    open_current = Signal()

    def __init__(self, ctl: PlayerController, main, parent=None):
        super().__init__(parent)
        self.ctl, self.main = ctl, main
        self.setObjectName("panel")
        self.setFixedHeight(84)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 16, 8)
        lay.setSpacing(20)

        # now playing
        left = QHBoxLayout()
        left.setSpacing(12)
        self.cover = CoverThumb(52)
        self.cover.setToolTip("Show the album")
        self.cover.clicked.connect(self.open_current)
        words = QVBoxLayout()
        words.setSpacing(1)
        self.title = ElideLabel("")
        self.title.setFont(theme.font(14, 800))
        self.title.setStyleSheet(f"color: {theme.WHITE};")
        self.who = ElideLabel("")
        self.who.setFont(theme.font(12))
        self.who.setStyleSheet(f"color: {theme.TEXT2};")
        self.note = ElideLabel("")
        self.note.setFont(theme.font(12, 600))
        words.addStretch(1)
        words.addWidget(self.title)
        words.addWidget(self.who)
        words.addWidget(self.note)
        words.addStretch(1)
        left.addWidget(self.cover)
        left.addLayout(words, 1)
        lw = QWidget()
        lw.setLayout(left)
        lw.setMinimumWidth(200)
        lay.addWidget(lw, 3)

        # transport and position
        mid = QVBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_shuffle = IconButton("shuffle", "Shuffle", 32, 16)
        self.btn_shuffle.setCheckable(True)
        self.btn_shuffle.clicked.connect(lambda: ctl.set_shuffle(not ctl.queue.shuffle))
        self.btn_prev = IconButton("prev", "Previous track", 36, 18, color=theme.TEXT)
        self.btn_prev.clicked.connect(ctl.previous)
        self.btn_play = RoundAction("play", "Play", 40)
        self.btn_play.clicked.connect(ctl.toggle)
        self.btn_next = IconButton("next", "Next track", 36, 18, color=theme.TEXT)
        self.btn_next.clicked.connect(ctl.next)
        self.btn_repeat = IconButton("repeat", "Repeat: off", 32, 16)
        self.btn_repeat.setCheckable(True)
        self.btn_repeat.clicked.connect(ctl.cycle_repeat)
        row.addStretch(1)
        for b in (self.btn_shuffle, self.btn_prev, self.btn_play, self.btn_next, self.btn_repeat):
            row.addWidget(b)
        row.addStretch(1)
        mid.addLayout(row)
        pos = QHBoxLayout()
        pos.setSpacing(8)
        self.elapsed = QLabel("0:00")
        self.total = QLabel("–:––")
        for lab in (self.elapsed, self.total):
            lab.setFont(theme.font(12, 600))
            lab.setStyleSheet(f"color: {theme.TEXT3};")
            lab.setMinimumWidth(44)
        self.elapsed.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.seekbar = SeekBar()
        self.seekbar.seek.connect(self._seek)
        pos.addWidget(self.elapsed)
        pos.addWidget(self.seekbar, 1)
        pos.addWidget(self.total)
        mid.addLayout(pos)
        mw = QWidget()
        mw.setLayout(mid)
        mw.setMinimumWidth(300)
        lay.addWidget(mw, 5)

        # output, volume, queue
        right = QHBoxLayout()
        right.setSpacing(6)
        right.addStretch(1)
        self.path_btn = PathButton()
        self.path_btn.clicked.connect(self._output_menu)
        self.btn_vol = IconButton("volume", "Mute", 32, 16)
        self.btn_vol.clicked.connect(self._mute)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setFixedWidth(92)
        self.vol.setCursor(Qt.PointingHandCursor)
        self.vol.setAccessibleName("Volume")
        self.vol.valueChanged.connect(lambda v: ctl.set_volume(v / 100))
        self.btn_queue = IconButton("queue", "Show queue", 36, 18)
        self.btn_queue.setCheckable(True)
        self.btn_queue.toggled.connect(self.queue_toggled)
        right.addWidget(self.path_btn)
        right.addSpacing(4)
        right.addWidget(self.btn_vol)
        right.addWidget(self.vol)
        right.addSpacing(4)
        right.addWidget(self.btn_queue)
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(250)
        lay.addWidget(rw, 3)

        self._unmuted = 0.8
        self._pixmap_item = None
        ctl.changed.connect(self.refresh)
        ctl.position_changed.connect(self._position)
        ctl.queue_changed.connect(self.refresh)
        main.covers.ready.connect(lambda *_: self._refresh_cover(force=True))
        self.refresh()

    # -- showing state
    def refresh(self) -> None:
        ctl = self.ctl
        it = ctl.current
        self.setVisible(ctl.active)
        if it is not None:
            self.title.setText(it.title)
            who = " · ".join(x for x in (it.artist, it.tag("album")) if x)
            self.who.setText(who or it.path.parent.name)
        playing = ctl.state in ("playing", "loading")
        self.btn_play.set_icon("pause" if playing else "play", "Pause" if playing else "Play")
        q = ctl.queue
        self.btn_prev.setEnabled(it is not None)
        self.btn_next.setEnabled(q.following(auto=False) is not None)
        self.btn_shuffle.setChecked(q.shuffle)
        self.btn_shuffle.setToolTip("Shuffle: on" if q.shuffle else "Shuffle: off")
        self.btn_repeat.setChecked(q.repeat != "off")
        self.btn_repeat.icon_name = "repeat1" if q.repeat == "one" else "repeat"
        self.btn_repeat.setToolTip({"off": "Repeat: off", "all": "Repeat: the whole queue",
                                    "one": "Repeat: this track"}[q.repeat])
        for b in (self.btn_shuffle, self.btn_repeat):
            b._color = theme.accent() if b.isChecked() else theme.TEXT2
            b.update()
        self._refresh_path()
        self._refresh_volume()
        self._refresh_cover()
        self._position(ctl.position, ctl.duration)

    def _refresh_path(self) -> None:
        ctl = self.ctl
        out = ctl.output
        if ctl.error:
            self.note.setText(ctl.error)
            self.note.setStyleSheet(f"color: {theme.AMBER_TEXT};")
            self.note.setVisible(True)
        else:
            self.note.setVisible(False)
        if out is None:
            title = "Bit-perfect" if ctl.bitperfect else "Shared output"
            self.path_btn.set_path("idle", title, "Where the sound goes and what happens to it on the way")
            return
        tip = out.get("detail", "") + "".join(f"\n• {n}" for n in out.get("notes") or [])
        v = ctl.verified
        if v is not None:
            tip += f"\n\nLast track: {v.get('message', '')}."
        self.path_btn.set_path(out.get("level", "idle"), out.get("title", ""), tip)

    def _refresh_volume(self) -> None:
        ctl = self.ctl
        bp = ctl.bitperfect
        self.vol.blockSignals(True)
        self.vol.setValue(100 if bp else int(round(ctl.volume * 100)))
        self.vol.blockSignals(False)
        self.vol.setEnabled(not bp)
        self.btn_vol.setEnabled(not bp)
        tip = "In bit-perfect mode the volume is up to your DAC or amplifier" if bp else "Volume"
        self.vol.setToolTip(tip)
        self.btn_vol.icon_name = "mute" if (not bp and ctl.volume <= 0.001) else "volume"
        self.btn_vol.setToolTip(tip if bp else ("Unmute" if ctl.volume <= 0.001 else "Mute"))
        self.btn_vol.update()
        self.vol.setStyleSheet(SLIDER_STYLE.replace("{accent}", theme.accent()))

    def _refresh_cover(self, force: bool = False) -> None:
        it = self.ctl.current
        if it is None:
            self.cover.set_pixmap(None)
            self._pixmap_item = None
            return
        if it is self._pixmap_item and not force:
            return
        self._pixmap_item = it
        album = self.main.album_of(it)
        self.cover.set_pixmap(self.main.covers.pixmap(album, 52) if album is not None else None)

    def _position(self, pos: float, duration) -> None:
        self.elapsed.setText(clock(pos))
        self.total.setText(clock(duration))
        self.seekbar.setEnabled(bool(duration))
        self.seekbar.set_fraction(pos / duration if duration else 0.0)

    # -- actions
    def _seek(self, fraction: float) -> None:
        d = self.ctl.duration
        if d:
            self.ctl.seek(fraction * d)

    def _mute(self) -> None:
        ctl = self.ctl
        if ctl.volume > 0.001:
            self._unmuted = ctl.volume
            ctl.set_volume(0.0)
        else:
            ctl.set_volume(self._unmuted or 0.8)

    def _output_menu(self) -> None:
        menu = output_menu(self.ctl, self)
        menu.exec(self.path_btn.mapToGlobal(QPoint(0, -menu.sizeHint().height() - 6)))


def _note(menu: QMenu, text: str, color: str = theme.TEXT2, bold: bool = False, width: int = 340) -> None:
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setFixedWidth(width)
    lab.setFont(theme.font(13 if bold else 12, 800 if bold else 400))
    lab.setStyleSheet(f"color: {color}; padding: 2px 12px;")
    act = QWidgetAction(menu)
    act.setDefaultWidget(lab)
    act.setEnabled(False)
    menu.addAction(act)


def output_menu(ctl: PlayerController, parent) -> QMenu:
    """What happens to the sound now, the bit-perfect switch and the list of outputs."""
    m = QMenu(parent)
    out = ctl.output
    if out is not None:
        col = {"ok": theme.accent(), "warn": theme.AMBER_TEXT}.get(out.get("level"), theme.TEXT)
        _note(m, out.get("title", ""), col, bold=True)
        _note(m, out.get("detail", ""), theme.TEXT)
        for n in out.get("notes") or []:
            _note(m, n)
        if ctl.verified is not None:
            v = ctl.verified
            _note(m, f"Last track: {v.get('message', '')}.", theme.accent() if v.get("ok") else theme.AMBER_TEXT)
    else:
        _note(m, "Bit-perfect playback" if ctl.bitperfect else "Shared output", theme.TEXT, bold=True)
        _note(m, "Tonearm takes the device for itself, switches it to each file's sample rate and sends the samples "
                 "untouched. The volume is then up to your DAC or amplifier." if ctl.bitperfect else
                 "Tonearm plays like any app: the system mixes it with other sounds and may convert the sample rate.")
    m.addSeparator()
    bp = QAction("Bit-perfect playback", m)
    bp.setCheckable(True)
    bp.setChecked(ctl.bitperfect)
    bp.toggled.connect(ctl.set_bitperfect)
    m.addAction(bp)
    dop = QAction("Send DSD as DoP", m)
    dop.setCheckable(True)
    dop.setChecked(ctl.dop)
    dop.setEnabled(ctl.bitperfect)
    dop.setToolTip("In bit-perfect mode, DSD goes to the DAC untouched as DoP. Only for DACs that take DoP.")
    dop.toggled.connect(ctl.set_dop)
    m.addAction(dop)
    if ctl.bitperfect:
        _note(m, "For DACs that take DoP: others play it as noise. Off, DSD is converted to 176.4 kHz PCM.")
    m.addSeparator()
    _note(m, "Output", theme.TEXT3, bold=False)
    group = QActionGroup(m)
    group.setExclusive(True)
    chosen = ctl.main.settings.play_device
    default_name = next((d["name"] for d in ctl.devices if d.get("default")), "")
    a = QAction(f"System default ({default_name})" if default_name else "System default", m)
    a.setCheckable(True)
    a.setChecked(not chosen)
    a.triggered.connect(lambda: ctl.set_device(""))
    group.addAction(a)
    m.addAction(a)
    seen = False
    for d in ctl.devices:
        words = d["name"] + ("" if d.get("hardware", True) else " (through the system mixer)")
        a = QAction(words, m)
        a.setCheckable(True)
        a.setChecked(d["id"] == chosen)
        seen = seen or d["id"] == chosen
        a.triggered.connect(lambda _=False, i=d["id"]: ctl.set_device(i))
        group.addAction(a)
        m.addAction(a)
    if chosen and not seen and ctl.devices:
        a = QAction(f"{chosen.split(': ', 1)[-1]} (not connected)", m)
        a.setCheckable(True)
        a.setChecked(True)
        a.setEnabled(False)
        m.addAction(a)
    if ctl.devices_error:
        _note(m, ctl.devices_error, theme.AMBER_TEXT)
    elif not ctl.devices:
        _note(m, "Looking for outputs…", theme.TEXT3)
    m.addSeparator()
    m.addAction("Look for outputs again", ctl.refresh_devices)
    ctl.player.request_devices()
    return m


# =========================================================================== the queue


class QueueModel(QAbstractListModel):
    def __init__(self, ctl: PlayerController, parent=None):
        super().__init__(parent)
        self.ctl = ctl

    @property
    def entries(self):
        return self.ctl.queue.entries

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.entries)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self.entries):
            return None
        e = self.entries[index.row()]
        if role == Qt.DisplayRole:
            return e.item.title
        if role == Qt.UserRole:
            return e
        if role == Qt.ToolTipRole:
            return str(e.item.path)
        return None

    def flags(self, index):
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled
        return f if index.isValid() else Qt.ItemIsDropEnabled

    def supportedDropActions(self):
        return Qt.MoveAction

    def mimeTypes(self):
        return [QUEUE_MIME]

    def mimeData(self, indexes):
        md = QMimeData()
        uids = [self.entries[i.row()].uid for i in sorted(indexes, key=lambda i: i.row())]
        md.setData(QUEUE_MIME, json.dumps(uids).encode())
        return md

    def dropMimeData(self, data, action, row, column, parent):
        if not data.hasFormat(QUEUE_MIME):
            return False
        uids = json.loads(bytes(data.data(QUEUE_MIME)).decode())
        to = row if row >= 0 else (parent.row() if parent.isValid() else len(self.entries))
        for uid in uids:
            i = self.ctl.queue.find(uid)
            if i < 0:
                continue
            target = to - 1 if i < to else to
            self.ctl.queue.move(uid, target)
            to = target + 1
        self.ctl._queue_edited()
        return False                          # the move is done: nothing for the view to remove

    def reset(self) -> None:
        self.beginResetModel()
        self.endResetModel()


class QueueDelegate(QStyledItemDelegate):
    ROW = 50

    def __init__(self, ctl: PlayerController, parent=None):
        super().__init__(parent)
        self.ctl = ctl

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.ROW + 2)

    def paint(self, p: QPainter, option, index):
        e = index.data(Qt.UserRole)
        if e is None:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect.x(), option.rect.y(), option.rect.width(), self.ROW)
        selected = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        if selected or hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.RAISED2 if selected else "#1C2124"))
            p.drawRoundedRect(r, 8, 8)
        q = self.ctl.queue
        row = index.row()
        now = row == q.index
        past = q.index >= 0 and row < q.index
        num = QRectF(r.x() + 4, r.y(), 30, r.height())
        if now:
            name = "playing" if self.ctl.playing else "pause"
            s = 16
            p.drawPixmap(QPointF(num.center().x() - s / 2, num.center().y() - s / 2).toPoint(),
                         icons.pixmap(name, theme.accent(), s, 2.2))
        elif hover:
            p.drawPixmap(QPointF(num.center().x() - 7, num.center().y() - 7).toPoint(),
                         icons.pixmap("play", theme.TEXT, 14))
        else:
            p.setFont(theme.font(12, 600))
            p.setPen(QColor(theme.TEXT3))
            p.drawText(num, Qt.AlignCenter, str(row + 1))
        it = e.item
        dur = formats.format_duration(it.duration) if it.duration else ""
        p.setFont(theme.font(12, 500))
        dw = QFontMetrics(p.font()).horizontalAdvance(dur) + 4 if dur else 0
        x = num.right() + 8
        w = r.right() - 10 - dw - x - 8
        p.setFont(theme.font(13, 700))
        p.setPen(QColor(theme.accent() if now else (theme.TEXT3 if past else theme.WHITE)))
        p.drawText(QRectF(x, r.y() + 6, w, 20), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(it.title, Qt.ElideRight, int(w)))
        p.setFont(theme.font(12))
        p.setPen(QColor(theme.TEXT3 if past else theme.TEXT2))
        who = " · ".join(x for x in (it.artist, it.tag("album")) if x) or it.path.parent.name
        p.drawText(QRectF(x, r.y() + 25, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(who, Qt.ElideRight, int(w)))
        if dur:
            p.setFont(theme.font(12, 500))
            p.setPen(QColor(theme.TEXT3))
            p.drawText(QRectF(r.right() - 10 - dw, r.y(), dw, r.height()), Qt.AlignRight | Qt.AlignVCenter, dur)
        p.restore()


class QueueList(QListView):
    play_uid = Signal(str)
    remove_uids = Signal(list)

    def __init__(self, model: QueueModel, delegate: QueueDelegate, parent=None):
        super().__init__(parent)
        self.setModel(model)
        self.setItemDelegate(delegate)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setUniformItemSizes(True)
        self.setStyleSheet("QListView { background: transparent; }")
        self.doubleClicked.connect(lambda idx: self.play_uid.emit(idx.data(Qt.UserRole).uid))

    def selected_uids(self) -> list[str]:
        return [i.data(Qt.UserRole).uid for i in sorted(self.selectedIndexes(), key=lambda i: i.row())]

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.selectedIndexes():
            self.remove_uids.emit(self.selected_uids())
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and self.currentIndex().isValid():
            self.play_uid.emit(self.currentIndex().data(Qt.UserRole).uid)
            return
        super().keyPressEvent(e)


class QueuePanel(QFrame):
    """The queue, in the place of the details panel: what's playing, what comes next, and what has played."""

    close_clicked = Signal()

    def __init__(self, ctl: PlayerController, parent=None):
        super().__init__(parent)
        self.ctl = ctl
        self.setObjectName("panel")
        self.setFixedWidth(312)
        col = QVBoxLayout(self)
        col.setContentsMargins(16, 18, 12, 12)
        col.setSpacing(10)
        head = QHBoxLayout()
        title = label("Queue")
        title.setStyleSheet(f"color: {theme.TEXT2}; font-weight: 700;")
        self.btn_clear = IconButton("trash", "Clear the queue", 32, 16)
        self.btn_clear.clicked.connect(ctl.clear)
        close = IconButton("close", "Close the queue", 32, 16)
        close.clicked.connect(self.close_clicked)
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(self.btn_clear)
        head.addWidget(close)
        col.addLayout(head)
        self.summary = label("", "small")
        col.addWidget(self.summary)
        self.model = QueueModel(ctl, self)
        self.list = QueueList(self.model, QueueDelegate(ctl, self))
        self.list.play_uid.connect(ctl.jump)
        self.list.remove_uids.connect(ctl.remove)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        col.addWidget(self.list, 1)
        self.empty = label("Nothing in the queue. Play an album or a track, or add some with “Add to queue”.",
                           "muted", wrap=True)
        col.addWidget(self.empty)
        col.addStretch(0)
        ctl.queue_changed.connect(self.refresh)
        ctl.changed.connect(self.list.viewport().update)
        self.refresh()

    def refresh(self) -> None:
        self.model.reset()
        q = self.ctl.queue
        n = len(q)
        self.empty.setVisible(n == 0)
        self.list.setVisible(n > 0)
        self.btn_clear.setEnabled(n > 0)
        left = sum(e.item.duration or 0 for e in q.upcoming)
        words = [count(n, "track")] if n else []
        if q.upcoming and left:
            words.append(f"{clock(left)} still to come")
        if q.shuffle:
            words.append("shuffled")
        if q.repeat != "off":
            words.append("repeating the queue" if q.repeat == "all" else "repeating one track")
        self.summary.setText(", ".join(words))
        if q.index >= 0:
            self.list.scrollTo(self.model.index(q.index), QAbstractItemView.PositionAtTop)

    def _menu(self, pos) -> None:
        idx = self.list.indexAt(pos)
        if not idx.isValid():
            return
        if not self.list.selectionModel().isSelected(idx):
            self.list.clearSelection()
            self.list.selectionModel().select(idx, QItemSelectionModel.Select)
        uids = self.list.selected_uids()
        m = QMenu(self)
        m.addAction("Play", lambda: self.ctl.jump(uids[0]))
        m.addAction("Play next", lambda: self._play_next(uids))
        m.addSeparator()
        m.addAction("Remove from the queue", lambda: self.ctl.remove(uids))
        m.exec(self.list.viewport().mapToGlobal(pos))

    def _play_next(self, uids: list[str]) -> None:
        q = self.ctl.queue
        to = q.index + 1
        for uid in uids:
            i = q.find(uid)
            if i < 0 or i == q.index:
                continue
            target = to - 1 if i < to else to
            q.move(uid, target)
            to = target + 1
        self.ctl._queue_edited()
