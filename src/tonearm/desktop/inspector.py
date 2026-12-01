"""Right column: details of the selected track(s)."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from .. import formats
from . import theme
from .model import (FileItem, channels_word, codec_name, db, needs_attention, quality_kind, short_quality,
                    track_gain_db)
from .widgets import ElideLabel, FolderField, IconButton, Lamp, button, clear_layout, count, label


class ReachBar(QWidget):
    """How far up the spectrum the sound reaches, against what the format can hold."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(16)
        self.fraction, self.level = 0.0, "ok"

    def set(self, fraction: float, level: str) -> None:
        self.fraction, self.level = max(0.0, min(1.0, fraction)), level
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0, 4, self.width(), 8)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.METER_OFF))
        p.drawRoundedRect(r, 4, 4)
        col = QColor(theme.level_color(self.level))
        p.setBrush(col)
        p.drawRoundedRect(QRectF(r.x(), r.y(), r.width() * self.fraction, r.height()), 4, 4)
        p.setPen(QPen(QColor(theme.TEXT3), 1))
        p.drawLine(int(r.right()) - 1, 1, int(r.right()) - 1, 15)
        p.end()


class CheckRow(QWidget):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.lamp = Lamp("idle")
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = label(title)
        self.title.setStyleSheet("font-weight: 700;")
        self.text = label("", "muted", wrap=True)
        self.bar = ReachBar()
        self.bar.setVisible(False)
        col.addWidget(self.title)
        col.addWidget(self.text)
        col.addWidget(self.bar)
        lay.addWidget(self.lamp, 0, Qt.AlignTop)
        lay.addLayout(col, 1)
        self.lamp.setContentsMargins(0, 4, 0, 0)

    def set(self, text: str, level: str, reach: float | None = None) -> None:
        self.text.setText(text)
        self.lamp.set_level(level)
        self.bar.setVisible(reach is not None)
        if reach is not None:
            self.bar.set(reach, level if level in ("ok", "warn") else "idle")


def integrity_text(it: FileItem) -> tuple[str, str]:
    r = it.checks.get("integrity")
    if not r:
        return "Not checked yet", "idle"
    s = r.get("summary", "")
    if r.get("ok"):
        s = s.replace("OK, ", "").replace("OK (", "").rstrip(")")
        return s[:1].upper() + s[1:], "ok"
    return s.replace("FAILED: ", "Damaged: "), "error"


def auth_text(it: FileItem) -> tuple[str, str, float | None]:
    a = it.checks.get("auth")
    if not a:
        return "Not checked yet", "idle", None
    level = {"genuine": "ok", "suspect": "warn", "upsampled": "warn", "padded": "warn"}.get(a.get("verdict"), "idle")
    if it.checks.get("reviewed") and level == "warn":
        level = "idle"
    msg = (a.get("messages") or [a.get("short", "")])[0]
    reach = None
    if a.get("cutoff") and a.get("rate"):
        reach = a["cutoff"] / (a["rate"] / 2)
    return msg, level, reach


def loudness_text(it: FileItem) -> tuple[str, str]:
    lufs = it.extra.get("lufs")
    g = track_gain_db(it)
    if lufs is not None and g is not None:
        return f"{lufs:.1f} LUFS, track gain {db(g)}".replace("-", "−"), "ok"
    if g is not None:
        return f"Track gain {db(g)}", "ok"
    if lufs is not None:
        return f"{lufs:.1f} LUFS, no ReplayGain tags yet".replace("-", "−"), "idle"
    return "No ReplayGain tags", "idle"


class Inspector(QFrame):
    close_clicked = Signal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setObjectName("panel")
        self.setFixedWidth(312)
        self.items: list[FileItem] = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        content = QWidget()
        col = QVBoxLayout(content)
        col.setContentsMargins(20, 20, 20, 20)
        col.setSpacing(18)

        head = QHBoxLayout()
        self.heading = label("Selected track")
        self.heading.setStyleSheet(f"color: {theme.TEXT2}; font-weight: 700;")
        close = IconButton("close", "Close details panel", 32, 16)
        close.clicked.connect(self.close_clicked)
        head.addWidget(self.heading)
        head.addStretch(1)
        head.addWidget(close)
        col.addLayout(head)

        self.body = QWidget()
        b = QVBoxLayout(self.body)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(18)
        tt = QVBoxLayout()
        tt.setSpacing(6)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setFont(theme.font(26, 800, display=True))
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.who = label("", "muted", wrap=True)
        tt.addWidget(self.title)
        tt.addWidget(self.who)
        b.addLayout(tt)

        self.card = QFrame()
        self.card.setObjectName("card")
        self.card.setStyleSheet("QFrame#card { border-radius: 10px; }")
        cl = QVBoxLayout(self.card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(2)
        self.card_label = label("Audio", "faint")
        self.big = QLabel()
        self.big.setFont(theme.font(26, 700, display=True))
        self.tech = label("", "muted", wrap=True)
        cl.addWidget(self.card_label)
        cl.addWidget(self.big)
        cl.addWidget(self.tech)
        b.addWidget(self.card)

        checks = QVBoxLayout()
        checks.setSpacing(12)
        self.row_integrity = CheckRow("Integrity")
        self.row_auth = CheckRow("Authenticity")
        self.row_loud = CheckRow("Loudness")
        for r in (self.row_integrity, self.row_auth, self.row_loud):
            checks.addWidget(r)
        b.addLayout(checks)

        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(8)
        self.grid.setColumnMinimumWidth(0, 100)
        self.grid.setColumnStretch(1, 1)
        b.addLayout(self.grid)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_edit = button("Edit tags", "light")
        self.btn_edit.clicked.connect(lambda: main.open_details(self.items))
        self.btn_spec = button("Show spectrogram")
        self.btn_spec.clicked.connect(lambda: main.show_spectrogram(self.items[0]) if self.items else None)
        btns.addWidget(self.btn_edit)
        btns.addWidget(self.btn_spec)
        btns.addStretch(1)
        b.addLayout(btns)
        col.addWidget(self.body)

        self.hint = label("Select a track to see its sound, its checks and all of its tags.", "muted", wrap=True)
        col.addWidget(self.hint)
        col.addStretch(1)

        self.foot = QWidget()
        fl = QVBoxLayout(self.foot)
        fl.setContentsMargins(0, 14, 0, 0)
        fl.setSpacing(2)
        self.foot.setStyleSheet(f"border-top: 1px solid {theme.LINE};")
        self.fname = ElideLabel("")
        self.fname.setStyleSheet("color: #C9D2D1; font-weight: 600; font-size: 12px; border: 0;")
        self.fpath = label("", "small", wrap=True)
        self.fpath.setStyleSheet(f"color: {theme.TEXT3}; font-size: 12px; border: 0;")
        self.fpath.setTextInteractionFlags(Qt.TextSelectableByMouse)
        fl.addWidget(self.fname)
        fl.addWidget(self.fpath)
        col.addWidget(self.foot)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        self.show_items([])

    def _rows(self, rows: list[tuple[str, str]]) -> None:
        clear_layout(self.grid)
        for r, (k, v) in enumerate(rows):
            a = QLabel(k)
            a.setStyleSheet(f"color: {theme.TEXT3}; font-size: 13px;")
            bv = QLabel(v)
            bv.setWordWrap(True)
            bv.setStyleSheet("font-size: 13px;")
            bv.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.grid.addWidget(a, r, 0, Qt.AlignTop)
            self.grid.addWidget(bv, r, 1)

    def show_items(self, items: list[FileItem]) -> None:
        self.items = [i for i in items if i.kind != "cue"]
        cues = [i for i in items if i.kind == "cue"]
        if not self.items:
            self.body.setVisible(False)
            self.foot.setVisible(bool(cues))
            self.heading.setText("Selected track")
            self.hint.setVisible(True)
            if cues:
                c = cues[0]
                self.hint.setText(f"{c.path.name}: a cue sheet with {count(c.tracks or 0, 'track')}. "
                                  "Split it into separate files from Extract and split.")
                self.fname.setText(c.path.name)
                self.fpath.setText(FolderField.pretty(str(c.path.parent)))
            else:
                self.hint.setText("Select a track to see its sound, its checks and all of its tags.")
            return
        self.hint.setVisible(False)
        self.body.setVisible(True)
        self.foot.setVisible(True)
        if len(self.items) == 1:
            self._single(self.items[0])
        else:
            self._many(self.items)

    def refresh(self) -> None:
        if self.items:
            self.show_items(self.items)

    def _single(self, it: FileItem) -> None:
        self.heading.setText("Selected video" if it.kind == "video" else "Selected track")
        self.title.setText(it.title)
        self.who.setText(it.artist or "No artist tag")
        qi = it.qi
        self.card_label.setText("Audio" + (" track" if it.kind == "video" else ""))
        if qi and qi.codec:
            if qi.lossless or qi.codec == "dsd":
                self.big.setText(qi.quality_label())
            else:
                self.big.setText(f"{round(qi.bitrate / 1000)} kbps" if qi.bitrate else codec_name(it))
            kind = "lossless" if qi.lossless else "lossy"
            parts = [codec_name(it), kind, channels_word(qi.channels)]
            if qi.bitrate and qi.lossless:
                parts.append(f"{round(qi.bitrate / 1000)} kbps")
            if not qi.lossless and qi.sample_rate:
                parts.append(formats.format_rate(qi.sample_rate))
            parts.append(formats.format_duration(it.duration))
            self.tech.setText(", ".join(p for p in parts if p))
        else:
            self.big.setText(it.format or "Unknown")
            self.tech.setText(it.status or "")
        t, lv = integrity_text(it)
        self.row_integrity.set(t, lv)
        t, lv, reach = auth_text(it)
        self.row_auth.set(t, lv, reach)
        t, lv = loudness_text(it)
        self.row_loud.set(t, lv)
        self.row_loud.setVisible(it.kind == "audio")
        tags = it.tags
        rows = []
        if tags:
            for key, name in (("album", "Album"), ("albumartist", "Album artist"), ("date", "Date"),
                              ("genre", "Genre"), ("composer", "Composer"), ("isrc", "ISRC"), ("label", "Label")):
                v = tags.get(key)
                if v:
                    rows.append((name, v[:120]))
            tn, tt = tags.first("tracknumber"), tags.first("tracktotal")
            if tn:
                rows.insert(1, ("Track", f"{tn} of {tt}" if tt else tn))
            if tags.get("musicbrainz_recordingid") or tags.get("musicbrainz_trackid"):
                rows.append(("MusicBrainz", "Linked"))
            p = tags.front_cover()
            rows.append(("Cover", f"{p.size[0]} × {p.size[1]} {p.mime.split('/')[-1].upper()}" if p else "None"))
        if not it.taggable and it.kind != "cue":
            rows.append(("Tags", "Not supported in this format"))
        self._rows(rows)
        self.btn_edit.setEnabled(it.taggable)
        self.btn_edit.setText("Edit tags")
        self.btn_spec.setVisible(True)
        self.fname.setText(it.path.name)
        self.fpath.setText(f"{FolderField.pretty(str(it.path.parent))}, {formats.format_size(it.size)}")
        self.fpath.setToolTip(str(it.path))

    def _many(self, items: list[FileItem]) -> None:
        n = len(items)
        self.heading.setText("Selected tracks")
        self.title.setText(count(n, "track"))
        albums = list(dict.fromkeys(i.tag("album") for i in items if i.tag("album")))
        self.who.setText(albums[0] if len(albums) == 1 else (count(len(albums), "album") if albums else ""))
        q = {short_quality(i, with_codec=False) for i in items if i.qi}
        kinds = {quality_kind(i) for i in items}
        self.card_label.setText("Audio")
        if len(q) == 1:
            it0 = items[0]
            self.big.setText(it0.qi.quality_label() if it0.qi and it0.qi.lossless else (q.pop() + " kbps"))
        else:
            self.big.setText("Mixed")
        total = sum(i.duration or 0 for i in items)
        size = sum(i.size for i in items)
        fmts = list(dict.fromkeys(codec_name(i) for i in items if i.format))
        kind = "lossless" if kinds <= {"hires", "lossless"} else "lossy" if kinds == {"lossy"} else "mixed"
        self.tech.setText(", ".join(x for x in (" and ".join(fmts[:3]), kind, formats.format_duration(total),
                                                formats.format_size(size)) if x))
        checked = [i for i in items if i.checks.get("integrity")]
        bad = [i for i in checked if not i.checks["integrity"].get("ok")]
        if not checked:
            self.row_integrity.set("Not checked yet", "idle")
        elif bad:
            self.row_integrity.set(f"{count(len(bad))} damaged", "error")
        else:
            self.row_integrity.set(f"{len(checked)} of {n} checked, all decode cleanly", "ok")
        auth = [i for i in items if i.checks.get("auth")]
        flagged = [i for i in items if needs_attention(i)]
        if not auth:
            self.row_auth.set("Not checked yet", "idle")
        elif flagged:
            self.row_auth.set(f"{count(len(flagged))} worth a look", "warn")
        else:
            gen = sum(1 for i in auth if i.checks["auth"].get("verdict") == "genuine")
            self.row_auth.set(f"{len(auth)} of {n} checked, {gen} look genuine", "ok" if gen else "idle")
        gains = [track_gain_db(i) for i in items]
        have = [g for g in gains if g is not None]
        if have:
            self.row_loud.set(f"ReplayGain on {len(have)} of {n}, from {db(min(have))} to {db(max(have))}",
                              "ok" if len(have) == n else "idle")
        else:
            self.row_loud.set("No ReplayGain tags", "idle")
        self.row_loud.setVisible(True)
        self._rows([])
        editable = [i for i in items if i.taggable]
        self.btn_edit.setEnabled(bool(editable))
        self.btn_edit.setText(f"Edit {count(len(editable), 'track')}")
        self.btn_spec.setVisible(False)
        folders = {i.path.parent for i in items}
        self.fname.setText(count(n))
        self.fpath.setText(FolderField.pretty(str(next(iter(folders)))) if len(folders) == 1
                           else count(len(folders), "folder"))
