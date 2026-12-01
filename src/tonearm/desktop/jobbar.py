"""Bottom bar: what's running, how far along it is, and what happened last."""

from __future__ import annotations

import time

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from . import icons, theme
from .widgets import ElideLabel, IconButton, SegmentMeter, button


class Thumb(QWidget):
    """48 px tile: the album being worked on, or a status icon."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(48, 48)
        self.pm = None
        self.icon_name, self.color = "check", theme.accent()

    def set_cover(self, pm) -> None:
        self.pm = pm
        self.update()

    def set_icon(self, name: str, color: str) -> None:
        self.pm, self.icon_name, self.color = None, name, color
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 4, 4)
        p.setClipPath(path)
        if self.pm is not None:
            p.drawPixmap(self.rect(), self.pm)
        else:
            p.fillRect(self.rect(), QColor(theme.PANEL))
            p.drawPixmap(QPoint(13, 13), icons.pixmap(self.icon_name, self.color, 22, 2.2))
        p.end()


class JobBar(QFrame):
    stop_clicked = Signal()
    log_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("jobbar")
        self.setStyleSheet(f"QFrame#jobbar {{ background: {theme.GLASS}; border-top: 1px solid {theme.GLASS_EDGE}; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(20, 12, 20, 12)
        lay.setSpacing(28)

        left = QHBoxLayout()

        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(12)
        self.thumb = Thumb()
        words = QVBoxLayout()
        words.setSpacing(0)
        self.title = ElideLabel("Ready")
        self.title.setFont(theme.font(14, 800))
        self.sub = ElideLabel("Drop files anywhere to add them")
        self.sub.setFont(theme.font(13))
        words.addStretch(1)
        words.addWidget(self.title)
        words.addWidget(self.sub)
        words.addStretch(1)
        left.addWidget(self.thumb)
        left.addLayout(words, 1)
        lw = QWidget()
        lw.setLayout(left)
        lw.setMinimumWidth(240)
        lay.addWidget(lw, 3)

        mid = QVBoxLayout()

        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(8)
        mid.addStretch(1)
        self.meter = SegmentMeter()
        self.meter.setAccessibleName("Progress")
        mid.addWidget(self.meter)
        cap = QHBoxLayout()
        cap.setSpacing(12)
        self.caption = ElideLabel("")
        self.caption.setFont(theme.font(12))
        self.eta = ElideLabel("")
        self.eta.setFont(theme.font(12))
        self.eta.setAlignment(Qt.AlignRight)
        self.eta.setMinimumWidth(130)
        self.eta.setMaximumWidth(170)
        cap.addWidget(self.caption, 1)
        cap.addWidget(self.eta)
        mid.addLayout(cap)
        mid.addStretch(1)
        mw = QWidget()
        mw.setLayout(mid)
        lay.addWidget(mw, 5)

        right = QHBoxLayout()

        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(10)
        right.addStretch(1)
        self.btn_log = IconButton("list", "Show log", 40, 18)
        self.btn_log.clicked.connect(self.log_clicked)
        self.btn_stop = button("Stop", icon_name="stop")
        self.btn_stop.clicked.connect(self.stop_clicked)
        self.btn_stop.setVisible(False)
        right.addWidget(self.btn_log)
        right.addWidget(self.btn_stop)
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(150)
        lay.addWidget(rw, 2)

        self._started = 0.0
        self._fraction = 0.0
        self._last_summary = ""
        self._running = False
        self._sweep = 0
        self._anim = QTimer(self)
        self._anim.setInterval(60)
        self._anim.timeout.connect(self._tick)
        self._flash = QTimer(self)
        self._flash.setSingleShot(True)
        self._flash.setInterval(7000)
        self._flash.timeout.connect(self._restore_caption)
        self._set_colors("ok")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    # -- appearance
    def _set_colors(self, level: str) -> None:
        col = {"ok": theme.accent(), "warn": theme.AMBER, "error": theme.RED, "busy": theme.accent(),
               "idle": theme.TEXT}.get(level, theme.accent())
        self.title.setStyleSheet(f"color: {col};")
        self.sub.setStyleSheet(f"color: {theme.TEXT2};")
        self.caption.setStyleSheet(f"color: {theme.TEXT2};")
        self.eta.setStyleSheet(f"color: {theme.TEXT2};")

    def _tick(self) -> None:
        self._sweep = (self._sweep + 1) % (SegmentMeter.SEGMENTS + 6)
        self.meter.set_window(self._sweep - 6, 6)
        self._update_eta()

    # -- states
    def start(self, title: str, cover=None) -> None:
        self._running = True
        self._started = time.monotonic()
        self._fraction = 0.0
        self._flash.stop()
        self.title.setText(title)
        self.sub.setText("Getting ready…")
        self.caption.setText("")
        self.eta.setText("")
        self._set_colors("busy")
        if cover is not None:
            self.thumb.set_cover(cover)
        else:
            self.thumb.set_icon("wave", theme.accent())
        self.btn_stop.setVisible(True)
        self.btn_stop.setEnabled(True)
        self.meter.set_value(0.0)
        self._anim.start()

    def set_progress(self, fraction: float) -> None:
        self._fraction = max(0.0, min(1.0, fraction))
        if self._anim.isActive() and fraction > 0:
            self._anim.stop()
            self.meter.set_window(None, 0)
        self.meter.set_value(self._fraction)
        self._update_eta()

    def set_current(self, text: str) -> None:
        self.sub.setText(text)

    def set_caption(self, text: str) -> None:
        self.caption.setText(text)

    def stopping(self) -> None:
        self.sub.setText("Stopping after the current step…")
        self.btn_stop.setEnabled(False)

    def _update_eta(self) -> None:
        if not self._running:
            return
        el = time.monotonic() - self._started
        f = self._fraction
        if f <= 0.03 or el < 4:
            self.eta.setText("")
            return
        left = el * (1 - f) / f
        if left < 45:
            txt = "Less than a minute left"
        elif left < 90:
            txt = "About 1 min left"
        elif left < 3600:
            txt = f"About {round(left / 60)} min left"
        else:
            txt = f"About {left / 3600:.1f} h left"
        self.eta.setText(txt)

    def finish(self, title: str, sub: str, summary: str, level: str = "ok", cover=None) -> None:
        self._running = False
        self._anim.stop()
        self.meter.set_window(None, 0)
        self.meter.set_value(1.0 if level in ("ok", "warn") else self._fraction)
        self.btn_stop.setVisible(False)
        self.title.setText(title)
        self.sub.setText(sub)
        self.caption.setText(summary)
        self._last_summary = summary
        self.eta.setText("")
        self._set_colors(level)
        icon = {"ok": "check", "warn": "alert", "error": "alert"}.get(level, "check")
        self.thumb.set_icon(icon, theme.level_color(level) if level != "ok" else theme.accent())

    def idle(self) -> None:
        self._running = False
        self._anim.stop()
        self.meter.set_window(None, 0)
        self.meter.set_value(None)
        self.btn_stop.setVisible(False)
        self.title.setText("Ready")
        self.sub.setText("Drop files anywhere to add them")
        self.caption.setText(self._last_summary)
        self._set_colors("ok")
        self.thumb.set_icon("check", theme.accent())

    def flash(self, message: str, level: str = "") -> None:
        """A short note in the caption line; the last job's summary comes back after a few seconds."""
        if self._running:
            return
        self.caption.setText(message)
        col = {"warn": theme.AMBER_TEXT, "error": theme.RED}.get(level, theme.TEXT)
        self.caption.setStyleSheet(f"color: {col};")
        self._flash.start()

    def _restore_caption(self) -> None:
        if not self._running:
            self.caption.setText(self._last_summary)
            self.caption.setStyleSheet(f"color: {theme.TEXT2};")

    @property
    def running(self) -> bool:
        return self._running
