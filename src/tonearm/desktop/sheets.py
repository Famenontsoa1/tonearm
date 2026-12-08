"""Sheets: modal panels drawn inside the window over a dimmed backdrop."""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QEventLoop, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea,
                               QSizePolicy, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import filename as fnparse, formats, musicbrainz as MB, tags as tagmod
from ..library import forget_folder_images
from ..tools import find_tool, set_tool_path, tool_version
from . import theme
from .model import FileItem, codec_name, short_quality
from .widgets import (FlowLayout, FolderField, IconButton, Lamp, OptionButton, SegmentedControl, Switch, button,
                      clear_layout, count, hbox, label, repolish, vbox)


# =========================================================================== the overlay


class Overlay(QWidget):
    """A modal sheet inside the main window. show_sheet() returns at once; exec() waits for an answer."""

    finished = Signal(int)

    def __init__(self, main, max_width: int = 780):
        super().__init__(main)
        self.main = main
        self._loop: QEventLoop | None = None
        self._result = 0
        self._open = False
        self.setFocusPolicy(Qt.StrongFocus)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setAutoFillBackground(False)
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(24, 24, 24, 24)
        self.sheet = QFrame()
        self.sheet.setObjectName("sheet")
        self.sheet.setMaximumWidth(max_width)
        self.sheet.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.sheet, 100)
        row.addStretch(1)
        hl.addStretch(1)
        hl.addLayout(row)
        hl.addStretch(1)
        scroll.setWidget(holder)
        self._scroll = scroll
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        self.body = QVBoxLayout(self.sheet)
        self.body.setContentsMargins(28, 26, 28, 22)
        self.body.setSpacing(20)
        self.hide()

    # -- header / footer helpers
    def header(self, title: str, subtitle: str = "") -> None:
        row = QHBoxLayout()
        row.setSpacing(16)
        col = QVBoxLayout()
        col.setSpacing(6)
        self.title_label = QLabel(title)
        self.title_label.setFont(theme.font(34, 800, display=True))
        self.title_label.setWordWrap(True)
        self.subtitle_label = label(subtitle, "muted", wrap=True)
        col.addWidget(self.title_label)
        col.addWidget(self.subtitle_label)
        self.subtitle_label.setVisible(bool(subtitle))
        close = IconButton("close", "Close", 36, 16, color="#C9D2D1", filled=True)
        close.clicked.connect(self.reject)
        row.addLayout(col, 1)
        row.addWidget(close, 0, Qt.AlignTop)
        self.body.addLayout(row)

    def footer(self, message_widget: QWidget | None, buttons: list[QPushButton]) -> QWidget:
        bar = QWidget()
        bar.setObjectName("sheetfoot")
        bar.setStyleSheet("QWidget#sheetfoot { border-top: 1px solid #2A3135; }")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 18, 0, 0)
        lay.setSpacing(20)
        if message_widget is not None:
            lay.addWidget(message_widget, 1)
        else:
            lay.addStretch(1)
        bl = QHBoxLayout()
        bl.setSpacing(10)
        for b in buttons:
            b.setMinimumHeight(44)
            b.setStyleSheet("border-radius: 22px; padding: 0 20px;")
            bl.addWidget(b)
        lay.addLayout(bl)
        self.body.addWidget(bar)
        return bar

    # -- showing
    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(5, 7, 8, 189))
        p.end()

    def eventFilter(self, obj, e):
        if obj is self.main and e.type() == QEvent.Resize:
            self.setGeometry(self.main.rect())
        return False

    def show_sheet(self) -> None:
        self.setGeometry(self.main.rect())
        self.main.installEventFilter(self)
        self.main.overlay_opened(self)
        self._open = True
        self.show()
        self.raise_()
        QTimer.singleShot(0, self._focus_first)

    def _focus_first(self) -> None:
        for w in self.sheet.findChildren(QWidget):
            if w.isVisible() and w.isEnabled() and w.focusPolicy() & Qt.TabFocus and not isinstance(w, IconButton):
                w.setFocus(Qt.TabFocusReason)
                return
        self.setFocus()

    def exec(self) -> int:
        self.show_sheet()
        self._loop = QEventLoop(self)
        self._loop.exec()
        self._loop = None
        return self._result

    def done(self, result: int) -> None:
        if not self._open:
            return
        self._open = False
        self._result = result
        self.main.removeEventFilter(self)
        self.hide()
        self.main.overlay_closed(self)
        self.finished.emit(result)
        if self._loop is not None:
            self._loop.quit()
        self.deleteLater()

    def accept(self) -> None:
        self.done(1)

    def reject(self) -> None:
        self.done(0)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(e)


def ask(main, title: str, text: str, ok: str, cancel: str = "Cancel", danger: bool = False) -> bool:
    o = Overlay(main, 520)
    o.header(title, text)
    yes = button(ok, "primary")
    if danger:
        yes.setProperty("kind", "light")
    no = button(cancel)
    yes.clicked.connect(o.accept)
    no.clicked.connect(o.reject)
    o.footer(None, [no, yes])
    QTimer.singleShot(0, yes.setFocus)
    return bool(o.exec())


def ask3(main, title: str, text: str, yes: str, no: str, cancel: str = "Cancel") -> int:
    """1 = yes, 2 = no, 0 = cancel."""
    o = Overlay(main, 560)
    o.header(title, text)
    by, bn, bc = button(yes, "primary"), button(no), button(cancel)
    by.clicked.connect(lambda: o.done(1))
    bn.clicked.connect(lambda: o.done(2))
    bc.clicked.connect(o.reject)
    o.footer(None, [bc, bn, by])
    return o.exec()


def tell(main, title: str, text: str, ok: str = "OK") -> None:
    o = Overlay(main, 520)
    o.header(title, text)
    b = button(ok, "primary")
    b.clicked.connect(o.accept)
    o.footer(None, [b])
    o.exec()


def promise(text: str = "", color: str = theme.TEXT) -> tuple[QWidget, Lamp, QLabel]:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    lamp = Lamp("ok")
    lab = label(text, wrap=True)
    lab.setStyleSheet(f"color: {color}; font-weight: 700;")
    lay.addWidget(lamp, 0, Qt.AlignTop)
    lay.addWidget(lab, 1)
    lamp.setContentsMargins(0, 3, 0, 0)
    return w, lamp, lab


def field_label(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet("font-size: 13px; font-weight: 800; color: #C9D2D1;")
    return lab


# =========================================================================== Convert


FORMAT_WORDS = {
    "flac": ("FLAC", "Open and compact, plays almost everywhere"),
    "alac": ("ALAC", "Lossless for Apple Music and iPhone"),
    "wav": ("WAV", "Uncompressed, big files"),
    "aiff": ("AIFF", "Uncompressed, the Apple flavour"),
    "mp3": ("MP3", "Plays on anything with a speaker"),
    "aac": ("AAC", "Phones, cars and Apple devices"),
    "opus": ("Opus", "Best sound per megabyte"),
    "vorbis": ("Ogg Vorbis", "Open format, wide support"),
}


def _missing_encoder(key: str) -> str | None:
    try:
        from ..convert import missing_encoder
        return missing_encoder(key)
    except Exception:          # FFmpeg not found: the app already says so elsewhere
        return None


def pill_label(text: str) -> str:
    text = re.sub(r" \(~(.+?)\)", r", about \1", text)
    text = re.sub(r" \((.+?)\)", r", \1", text)
    return text.replace("CBR ", "")


class ConvertSheet(Overlay):
    RATES = [("Keep", None), ("44.1 kHz", 44100), ("48 kHz", 48000), ("96 kHz", 96000)]
    DEPTHS = [("Keep", None), ("16-bit", 16), ("24-bit", 24)]

    def __init__(self, main, items: list[FileItem], album=None):
        super().__init__(main, 800)
        s = main.settings
        self.items = [i for i in items if i.kind in ("audio", "video")]
        self.album = album
        n = len(self.items)
        word = "track" if all(i.kind == "audio" for i in self.items) else "file"
        self.word = word
        srcs = list(dict.fromkeys(short_quality(i).split(" ")[0] for i in self.items if i.qi))
        quals = list(dict.fromkeys((i.qi.quality_label() if i.qi else "") for i in self.items))
        now = f"{' and '.join(srcs[:3])}" + (f" {quals[0]}" if len(quals) == 1 and quals[0] else "")
        if album is not None:
            sub = f"{album.title} by {album.artist}, now {now}"
        else:
            sub = f"Now {now}" if now else ""
        self.header(f"Convert {count(n, word)}", sub)

        # formats
        fmts = QHBoxLayout()
        fmts.setSpacing(16)
        self.group = QButtonGroup(self)
        self.options: dict[str, OptionButton] = {}
        for title, keys in (("Lossless: identical sound", ("flac", "alac", "wav", "aiff")),
                            ("Lossy: smaller files", ("mp3", "aac", "opus", "vorbis"))):
            col = QVBoxLayout()
            col.setSpacing(6)
            col.addWidget(field_label(title))
            col.addSpacing(4)
            for k in keys:
                b = OptionButton(*FORMAT_WORDS[k])
                why = _missing_encoder(k)
                if why:
                    b.description = "Not in your FFmpeg"
                    b.setToolTip(why)
                    b.setEnabled(False)
                self.group.addButton(b)
                self.options[k] = b
                b.clicked.connect(lambda _=False, k=k: self._target(k))
                col.addWidget(b)
            fmts.addLayout(col, 1)
        self.body.addLayout(fmts)

        # quality pills
        self.q_row = QWidget()
        ql = QHBoxLayout(self.q_row)
        ql.setContentsMargins(0, 0, 0, 0)
        ql.setSpacing(12)
        self.q_title = field_label("Quality")
        ql.addWidget(self.q_title, 0, Qt.AlignTop)
        self.q_flow = FlowLayout(hspacing=8, vspacing=8)
        qw = QWidget()
        qw.setLayout(self.q_flow)
        ql.addWidget(qw, 1)
        self.q_group = QButtonGroup(self)
        self.body.addWidget(self.q_row)

        # sample rate / bit depth
        rb = QHBoxLayout()
        rb.setSpacing(28)
        self.rate = SegmentedControl(self.RATES, None)
        self.depth = SegmentedControl(self.DEPTHS, None)
        self.depth_box = QWidget()
        self.depth_box.setLayout(vbox(field_label("Bit depth"), self.depth, spacing=8))
        rate_box = QWidget()
        rate_box.setLayout(vbox(field_label("Sample rate"), self.rate, spacing=8))
        rb.addWidget(rate_box, 3)
        rb.addWidget(self.depth_box, 2)
        self.body.addLayout(rb)
        same = {i.qi.sample_rate for i in self.items if i.qi}
        if len(same) == 1 and next(iter(same)):
            self.rate.group.button(0).setText(f"Keep {formats.format_rate(next(iter(same)))}")
        self.rate.changed.connect(lambda _: self._update())
        self.depth.changed.connect(lambda _: self._update())

        # destination
        self.dest = SegmentedControl([("Next to the originals", "next"), ("A folder", "folder")],
                                     s.convert_dest if s.convert_dest in ("next", "folder") else "next")
        self.folder = FolderField(s.out_dir, "No folder chosen yet", "Save converted files in")
        self.dest_note = label("Each copy lands beside its original", "small")
        dest_row = QHBoxLayout()
        dest_row.setSpacing(16)
        dest_row.addWidget(self.dest, 1)
        dest_row.addWidget(self.dest_note, 1)
        dest_row.addWidget(self.folder, 1)
        self.body.addLayout(vbox(field_label("Save to"), dest_row, spacing=8))
        self.dest.changed.connect(lambda _: self._update())
        self.folder.changed.connect(lambda _: self._update())

        # switches
        sw = FlowLayout(hspacing=22, vspacing=6)
        self.strict = Switch("Bit-perfect only", s.strict)
        self.strict.setToolTip("Refuse anything that would change the audio: lossy formats, resampling, fewer bits.")
        self.verify = Switch("Check each file afterwards", s.verify)
        self.verify.setToolTip("Decode the new file and compare it with the original, sample by sample.")
        self.copy_tags = Switch("Copy tags and cover art", s.copy_tags)
        self.keep_tree = Switch("Keep sub-folders", s.keep_tree)
        self.keep_tree.setToolTip("Recreate the source folder structure inside the chosen folder.")
        for w in (self.strict, self.verify, self.copy_tags, self.keep_tree):
            sw.addWidget(w)
            w.toggled.connect(lambda _: self._update())
        swr = QWidget()
        swr.setLayout(sw)
        self.body.addWidget(swr)

        msg, self.lamp, self.msg = promise()
        self.go = button(f"Convert {count(n, word)}", "primary")
        self.go.clicked.connect(self.start)
        cancel = button("Cancel")
        cancel.clicked.connect(self.reject)
        self.footer(msg, [cancel, self.go])

        start = s.convert_target if s.convert_target in self.options else "flac"
        if not self.options[start].isEnabled():
            start = "flac"
        self.options[start].setChecked(True)
        self._target(start)

    def _target(self, key: str) -> None:
        self.key = key
        self.options[key].setChecked(True)
        t = formats.TARGETS[key]
        for b in self.q_group.buttons():
            self.q_group.removeButton(b)
        clear_layout(self.q_flow)
        saved = self.main.settings.convert_quality.get(key, t.default_quality)
        for q in t.qualities:
            b = button(pill_label(q.label), "chip")
            b.setCheckable(True)
            b.setStyleSheet("min-height: 32px; border-radius: 16px; padding: 0 12px; font-size: 13px;")
            b.setProperty("qkey", q.key)
            self.q_group.addButton(b)
            self.q_flow.addWidget(b)
            if q.key == saved:
                b.setChecked(True)
            b.clicked.connect(lambda _=False: self._update())
        if t.qualities and self.q_group.checkedButton() is None:
            self.q_group.buttons()[0].setChecked(True)
        self.q_title.setText("Compression" if t.lossless else "Quality")
        self.q_row.setVisible(bool(t.qualities))
        self.depth_box.setVisible(t.lossless)
        if not t.lossless:
            self.depth.set_value(None)
        self._update()

    def quality(self):
        b = self.q_group.checkedButton()
        return b.property("qkey") if b is not None else None

    def _update(self) -> None:
        t = formats.TARGETS[self.key]
        n = len(self.items)
        rate, depth = self.rate.value(), self.depth.value()
        strict, verify = self.strict.isChecked(), self.verify.isChecked()
        folder = self.dest.value() == "folder"
        self.folder.setVisible(folder)
        self.keep_tree.setVisible(folder)
        self.dest_note.setVisible(not folder)
        self.verify.setEnabled(t.lossless)
        resample = rate is not None and any(i.qi and i.qi.sample_rate and i.qi.sample_rate != rate for i in self.items)
        reduce = depth is not None and t.lossless and any(i.qi and (i.qi.bits or 0) > depth for i in self.items)
        lossy_src = [i for i in self.items if i.lossless is False]
        lossless_src = [i for i in self.items if i.lossless]
        label_ = FORMAT_WORDS[self.key][0]
        word = self.word
        blocked = False
        if not t.lossless:
            if strict:
                text, level, blocked = (f"{label_} is lossy, and “Bit-perfect only” is on, so nothing would be "
                                        "converted."), "warn", True
            else:
                orig = " and ".join(dict.fromkeys(codec_name(i) for i in self.items if i.format)) or "original"
                text = f"{count(n, 'lossy ' + label_ + ' copy', 'lossy ' + label_ + ' copies')}. Your {orig} originals stay untouched."
                if lossy_src:
                    k = len(lossy_src)
                    text += f" {k} {'is' if k == 1 else 'are'} lossy already: re-encoding loses a little more."
                level = "idle"
        elif resample or reduce:
            what = "Resampling" if resample else "Reducing the bit depth"
            if strict:
                text, level, blocked = (f"{what} changes the audio, and “Bit-perfect only” is on, so nothing would "
                                        "be converted."), "warn", True
            else:
                text, level = f"{count(n, 'changed copy', 'changed copies')}: {what.lower()} alters the samples. Your originals stay untouched.", "idle"
        elif lossy_src:
            k, m = len(lossless_src), len(lossy_src)
            if strict:
                text = (f"{count(k, word)} stay bit-perfect. " if k else "") + \
                       f"{m} {'is' if m == 1 else 'are'} lossy, and “Bit-perfect only” skips {'it' if m == 1 else 'them'}."
                level, blocked = ("warn", k == 0)
            else:
                text = (f"{count(k, word)} stay bit-perfect. " if k else "") + \
                       f"{m} {'is' if m == 1 else 'are'} lossy already, so {'its copy' if m == 1 else 'their copies'} won't sound better."
                level = "idle"
        else:
            every = f"All {n} {word}s" if n > 2 else ("Both " + word + "s" if n == 2 else f"The {word}")
            verb = "stays" if n == 1 else "stay"
            text = f"{every} {verb} bit-perfect" + (", and each one is checked against its original." if verify
                                                     else ".")
            level = "ok"
        if folder and not self.folder.path():
            blocked = True
        col = {"ok": theme.accent(), "warn": theme.AMBER, "idle": "#C9D2D1"}[level]
        self.msg.setText(text)
        self.msg.setStyleSheet(f"color: {col}; font-weight: 700;")
        self.lamp.set_level(level)
        self.go.setEnabled(not blocked and n > 0)

    def options_obj(self):
        from ..convert import ConvertOptions
        s = self.main.settings
        out = Path(self.folder.path()).expanduser() if self.dest.value() == "folder" and self.folder.path() else None
        mirror = None
        if out and self.keep_tree.isChecked() and self.items:
            mirror = Path(os.path.commonpath([str(i.path.parent) for i in self.items]))
        t = formats.TARGETS[self.key]
        return ConvertOptions(target=self.key, quality=self.quality(), out_dir=out, mirror_root=mirror,
                              sample_rate=self.rate.value(), bit_depth=self.depth.value() if t.lossless else None,
                              strict=self.strict.isChecked(), verify=self.verify.isChecked() and t.lossless,
                              conflict=s.conflict, copy_tags=self.copy_tags.isChecked(),
                              copy_pictures=self.copy_tags.isChecked(), id3_version=s.id3_version)

    def start(self) -> None:
        if not self.go.isEnabled():
            return
        opts = self.options_obj()
        s = self.main.settings
        s.convert_target = opts.target
        if opts.quality:
            s.convert_quality[opts.target] = opts.quality
        s.strict, s.copy_tags = opts.strict, self.copy_tags.isChecked()
        if formats.TARGETS[opts.target].lossless:
            s.verify = self.verify.isChecked()
        s.convert_dest = self.dest.value()
        s.keep_tree = self.keep_tree.isChecked()
        if self.folder.path():
            s.out_dir = self.folder.path()
        s.save()
        items, album = list(self.items), self.album
        self.accept()
        self.main.start_convert(items, opts, album=album)


# =========================================================================== Edit album details


class Field(QWidget):
    """Label above a text box; the label says when the value was edited."""

    edited = Signal()

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.title = title
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.lab = QLabel(title)
        self.lab.setProperty("role", "field")
        self.edit = QLineEdit()
        self.edit.setAccessibleName(title)
        self.edit.textEdited.connect(self._edited)
        lay.addWidget(self.lab)
        lay.addWidget(self.edit)
        self.dirty = False
        self.original = ""

    def load(self, values: list[str]) -> None:
        distinct = list(dict.fromkeys(values))
        self.dirty = False
        if len(distinct) == 1:
            self.original = distinct[0]
            self.edit.setText(distinct[0])
            self.edit.setPlaceholderText("")
        else:
            self.original = None
            self.edit.setText("")
            shown = [v for v in distinct if v][:3]
            more = "…" if len([v for v in distinct if v]) > 3 else ""
            self.edit.setPlaceholderText(f"Multiple values: {', '.join(shown)}{more}" if shown else "Multiple values")
        self._style()

    def set_value(self, value: str) -> None:
        if value == self.edit.text() and self.original is not None:
            return
        self.edit.setText(value)
        self._edited()

    def _edited(self, *_):
        self.dirty = self.edit.text() != (self.original or "") or self.original is None
        self._style()
        self.edited.emit()

    def _style(self) -> None:
        self.lab.setText(f"{self.title}, edited" if self.dirty else self.title)
        for w in (self.lab, self.edit):
            w.setProperty("dirty", "true" if self.dirty else "false")
            repolish(w)

    def value(self) -> str | None:
        return self.edit.text().strip() or None


class TrackRow(QWidget):
    edited = Signal()

    def __init__(self, item: FileItem, parent=None):
        super().__init__(parent)
        self.item = item
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.num = QLabel()
        self.num.setFixedWidth(34)
        self.num.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.num.setStyleSheet(f"color: {theme.TEXT3};")
        self.title = QLineEdit(item.tag("title"))
        self.artist = QLineEdit(item.tag("artist"))
        for e, name in ((self.title, "Title"), (self.artist, "Artist")):
            e.setProperty("compact", "true")
            e.setAccessibleName(f"{name} of {item.path.name}")
            e.textEdited.connect(self._edited)
        self.title.setPlaceholderText(item.path.stem)
        self.artist.setStyleSheet("color: #C9D2D1;")
        self.artist.setFixedWidth(210)
        lay.addWidget(self.num)
        lay.addWidget(self.title, 1)
        lay.addWidget(self.artist)
        self.orig = {"title": item.tag("title"), "artist": item.tag("artist")}
        self.number: tuple[str, str] | None = None
        self.show_number(item.tag("tracknumber").split("/")[0], dirty=False)

    def show_number(self, n: str, dirty: bool = True) -> None:
        self.num.setText(n or "·")
        self.num.setStyleSheet(f"color: {theme.accent() if dirty else theme.TEXT3}; font-weight: {800 if dirty else 400};")

    def _edited(self, *_):
        for e, k in ((self.title, "title"), (self.artist, "artist")):
            d = e.text() != self.orig[k]
            e.setProperty("dirty", "true" if d else "false")
            repolish(e)
        self.edited.emit()

    def set(self, key: str, value: str) -> None:
        e = self.title if key == "title" else self.artist
        if e.text() != value:
            e.setText(value)
            self._edited()

    def changes(self) -> dict:
        out = {}
        for e, k in ((self.title, "title"), (self.artist, "artist")):
            if e.text() != self.orig[k]:
                out[k] = e.text().strip() or None
        if self.number is not None:
            out["tracknumber"], out["tracktotal"] = self.number
        return out


class CoverBox(QWidget):
    """Big square cover in the details sheet, with a caption."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(260, 260)
        self.pm: QPixmap | None = None
        self.text = ""

    def set(self, pm: QPixmap | None, text: str = "") -> None:
        self.pm, self.text = pm, text
        self.update()

    def paintEvent(self, _):
        from PySide6.QtGui import QPainterPath
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 8, 8)
        p.setClipPath(path)
        if self.pm is not None and not self.pm.isNull():
            p.drawPixmap(self.rect(), self.pm)
        else:
            p.fillRect(self.rect(), QColor(theme.RAISED2))
            pen = p.pen()
            pen.setColor(QColor(theme.LINE2))
            pen.setStyle(Qt.DashLine)
            pen.setWidth(2)
            p.setPen(pen)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(18, 18, -18, -18), 6, 6)
            p.setPen(QColor(theme.TEXT2))
            p.setFont(theme.font(14, 700))
            p.drawText(self.rect(), Qt.AlignCenter, self.text or "No cover art")
        p.end()


class DetailsSheet(Overlay):
    ALBUM_FIELDS = [("album", "Album"), ("albumartist", "Album artist"), ("date", "Year"), ("genre", "Genre"),
                    ("discnumber", "Disc"), ("disctotal", "Number of discs"), ("composer", "Composer"),
                    ("comment", "Comment")]
    MAX_ROWS = 400

    def __init__(self, main, items: list[FileItem], album=None):
        super().__init__(main, 1060)
        self.items = [i for i in items if i.kind in ("audio", "video")]
        self.editable = [i for i in self.items if i.taggable]
        self.album = album
        n = len(self.items)
        whole = album is not None and n == len(album.items) and n > 1
        if n == 1:
            title, sub = "Edit details", f"{self.items[0].path.name}. Only tags are written; the audio isn’t touched."
        elif whole:
            title, sub = "Edit album details", f"{album.title}, {count(n, 'track')}. Album fields apply to every track."
        else:
            title, sub = f"Edit {count(n, 'track')}", "Fields here apply to every selected track."
        self.header(title, sub)
        self.cover_action: str | None = None
        self.new_cover: tagmod.Picture | None = None
        self.mb_matches: list = []
        self.mb_cover = False
        self.per_item: dict[int, dict] = {}

        body = QHBoxLayout()
        body.setSpacing(28)
        # left: cover + MusicBrainz
        left = QVBoxLayout()
        left.setSpacing(12)
        self.cover = CoverBox()
        self.cover_info = label("", "small", wrap=True)
        self.cover_info.setFixedWidth(260)
        b_choose = button("Choose image")
        b_choose.clicked.connect(self._choose_cover)
        self.b_remove = button("Remove")
        self.b_remove.clicked.connect(self._remove_cover)
        self.b_save = IconButton("export", "Save the image as a file", 38, 16)
        self.b_save.clicked.connect(self._save_cover)
        left.addWidget(self.cover)
        left.addWidget(self.cover_info)
        left.addLayout(hbox(b_choose, self.b_remove, self.b_save, spacing=8))
        self.mb = QFrame()
        self.mb.setObjectName("mbcard")
        self.mb.setFixedWidth(260)
        ml = QVBoxLayout(self.mb)
        ml.setContentsMargins(14, 14, 14, 14)
        ml.setSpacing(8)
        self.mb_title = QLabel()
        self.mb_title.setWordWrap(True)
        self.mb_text = label("", wrap=True)
        self.mb_text.setStyleSheet("font-size: 13px; color: #D5DCDB;")
        self.mb_go = button("Look up online", "primary")
        self.mb_go.setStyleSheet("min-height: 34px; border-radius: 17px; padding: 0 14px;")
        self.mb_go.clicked.connect(self._mb_clicked)
        self.mb_alt = button("", "ghost")
        self.mb_alt.setStyleSheet("min-height: 34px; border-radius: 17px; padding: 0 12px;")
        self.mb_alt.clicked.connect(self._mb_review)
        ml.addWidget(self.mb_title)
        ml.addWidget(self.mb_text)
        ml.addLayout(hbox(self.mb_go, self.mb_alt, None, spacing=8))
        left.addSpacing(6)
        left.addWidget(self.mb)
        left.addStretch(1)
        body.addLayout(left)

        # right: fields + tracks
        right = QVBoxLayout()
        right.setSpacing(18)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)
        self.fields: dict[str, Field] = {}
        for i, (key, title_) in enumerate(self.ALBUM_FIELDS):
            f = Field(title_)
            f.load([it.tag(key) for it in self.items])
            f.edited.connect(self._update)
            self.fields[key] = f
            grid.addWidget(f, i // 2, i % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        right.addLayout(grid)

        self.rows: list[TrackRow] = []
        if n <= self.MAX_ROWS:
            th = QHBoxLayout()
            th.setSpacing(8)
            h = label("Tracks" if n > 1 else "Track", "h3")
            h.setStyleSheet("font-size: 15px; font-weight: 800;")
            th.addWidget(h)
            th.addStretch(1)
            self.b_number = button(f"Number 1 to {n}", "chip")
            self.b_number.setStyleSheet("min-height: 32px; border-radius: 16px; font-size: 13px;")
            self.b_number.clicked.connect(self._number)
            self.b_names = button("Fill from file names", "chip")
            self.b_names.setStyleSheet("min-height: 32px; border-radius: 16px; font-size: 13px;")
            self.b_names.clicked.connect(self._from_names)
            th.addWidget(self.b_number)
            th.addWidget(self.b_names)
            self.b_number.setVisible(n > 1)
            right.addLayout(th)
            rows = QWidget()
            rl = QVBoxLayout(rows)
            rl.setContentsMargins(0, 0, 6, 0)
            rl.setSpacing(4)
            for it in self.items:
                r = TrackRow(it)
                r.edited.connect(self._update)
                r.setEnabled(it.taggable)
                self.rows.append(r)
                rl.addWidget(r)
            rl.addStretch(1)
            if n > 9:
                sc = QScrollArea()
                sc.setWidgetResizable(True)
                sc.setFrameShape(QFrame.NoFrame)
                sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                sc.viewport().setAutoFillBackground(False)
                rows.setAutoFillBackground(False)
                sc.setWidget(rows)
                sc.setFixedHeight(9 * 36)
                right.addWidget(sc)
            else:
                right.addWidget(rows)
        else:
            right.addWidget(label(f"Per-track titles can be edited for up to {self.MAX_ROWS} files at a time. "
                                  "Album fields above still apply to all of them.", "muted", wrap=True))
        right.addStretch(1)
        body.addLayout(right, 1)
        self.body.addLayout(body)

        self.state = label("", "muted", wrap=True)
        cancel = button("Cancel")
        cancel.clicked.connect(self.reject)
        self.save_btn = button("Save changes", "primary")
        self.save_btn.clicked.connect(self.save)
        self.footer(self.state, [cancel, self.save_btn])
        self._show_cover()
        self._mb_state("idle")
        self._update()

    # -- cover
    def _show_cover(self) -> None:
        if self.cover_action == "remove":
            self.cover.set(None, "Will be removed")
            self.cover_info.setText("The cover image will be removed from every file when you save.")
            self.b_remove.setEnabled(False)
            self.b_save.setEnabled(False)
            return
        if self.cover_action == "set" and self.new_cover is not None:
            pm = QPixmap()
            pm.loadFromData(self.new_cover.data)
            self.cover.set(pm)
            w, h = self.new_cover.size
            src = "from MusicBrainz" if self.mb_cover else "new image"
            self.cover_info.setText(f"{w} × {h} {self.new_cover.mime.split('/')[-1].upper()}, {src}. "
                                    "Saved with the other changes.")
            self.b_remove.setEnabled(True)
            self.b_save.setEnabled(False)
            return
        covers = {}
        for it in self.items:
            p = it.tags.front_cover() if it.tags else None
            covers[p.sha1 if p else None] = p
        self.b_save.setEnabled(False)
        if len(covers) > 1:
            self.cover.set(None, "Different images")
            have = sum(1 for k in covers if k)
            self.cover_info.setText(f"The files have {count(have, 'different image')}"
                                    + (", and some have none." if None in covers else "."))
            self.b_remove.setEnabled(True)
            return
        p = next(iter(covers.values())) if covers else None
        if p is None:
            self.cover.set(None)
            self.cover_info.setText("No cover art in these files.")
            self.b_remove.setEnabled(False)
        else:
            pm = QPixmap()
            pm.loadFromData(p.data)
            self.cover.set(pm)
            w, h = p.size
            same = f", same on all {len(self.items)} tracks" if len(self.items) > 1 else ""
            self.cover_info.setText(f"{w} × {h} {p.mime.split('/')[-1].upper()}, "
                                    f"{formats.format_size(getattr(p, 'length', 0) or len(p.data))}{same}")
            self.b_remove.setEnabled(True)
            self.b_save.setEnabled(True)

    def _choose_cover(self) -> None:
        start = self.main.settings.last_dir or str(Path.home())
        fn, _ = QFileDialog.getOpenFileName(self.main, "Choose a cover image", start, "Images (*.jpg *.jpeg *.png)")
        if not fn:
            return
        pic = tagmod.Picture.from_file(fn)
        if pic.mime not in ("image/jpeg", "image/png"):
            tell(self.main, "Use a JPEG or PNG image", "Other image formats don't show up in most players.")
            return
        self.new_cover, self.cover_action, self.mb_cover = pic, "set", False
        self._show_cover()
        self._update()

    def _remove_cover(self) -> None:
        self.new_cover, self.cover_action, self.mb_cover = None, "remove", False
        self._show_cover()
        self._update()

    def _save_cover(self) -> None:
        p = next((i.tags.front_cover() for i in self.items if i.tags and i.tags.front_cover()), None)
        if p is None:
            return
        start = str(self.items[0].path.parent / f"cover{p.ext}")
        fn, _ = QFileDialog.getSaveFileName(self.main, "Save cover image", start, f"Image (*{p.ext})")
        if fn:
            Path(fn).write_bytes(p.data)
            forget_folder_images([Path(fn).parent])
            self.main.log(f"Saved cover image to {fn}")

    # -- numbering and file names
    def _number(self) -> None:
        total = str(len(self.rows))
        for i, r in enumerate(self.rows, 1):
            r.number = (str(i), total)
            r.show_number(str(i))
        self._update()

    def _from_names(self) -> None:
        sheet = FilenameSheet(self.main, self.editable or self.items, apply_text="Fill in")
        if not sheet.exec() or not sheet.result_values:
            return
        values = sheet.result_values
        rows = {id(r.item): r for r in self.rows}
        album_keys = {k for k, _ in self.ALBUM_FIELDS}
        for it, vals in values.items():
            row = rows.get(id(it))
            for k, v in vals.items():
                if k in ("title", "artist") and row is not None:
                    row.set(k, v)
                elif k == "tracknumber" and row is not None:
                    row.number = (v, row.number[1] if row.number else (it.tag("tracktotal") or ""))
                    row.number = (v, row.number[1] or "")
                    row.show_number(v)
                elif k in album_keys or k not in ("title", "artist", "tracknumber"):
                    self.per_item.setdefault(id(it), {})[k] = v
        for key in album_keys:
            vals = {vals.get(key) for vals in values.values()}
            if len(vals) == 1 and None not in vals and len(values) == len(self.editable):
                self.fields[key].set_value(vals.pop())
                for d in self.per_item.values():
                    d.pop(key, None)
        self._update()

    # -- MusicBrainz
    def _mb_state(self, state: str, text: str = "") -> None:
        a = theme.accent()
        if state == "found":
            self.mb.setStyleSheet(f"QFrame#mbcard {{ border: 1px solid {theme.rgba(a, 0.45)}; "
                                  f"background: {theme.rgba(a, 0.12)}; border-radius: 12px; }}")
        else:
            self.mb.setStyleSheet("QFrame#mbcard { border: 1px solid #2A3135; background: #1D2226; "
                                  "border-radius: 12px; }")
        if state == "idle":
            self.mb_title.setText("<span style='font-weight:800'>MusicBrainz</span>")
            self.mb_text.setText(text or "Identify these tracks by their sound and fill in titles, album details "
                                         "and cover art from MusicBrainz.")
            self.mb_go.setText("Look up online")
            self.mb_go.setVisible(bool(self.editable))
            self.mb_alt.setVisible(False)
        elif state == "busy":
            self.mb_title.setText("<span style='font-weight:800'>Looking up…</span>")
            self.mb_text.setText(text)
            self.mb_go.setText("Stop")
            self.mb_alt.setVisible(False)
        elif state == "found":
            self.mb_title.setText(f"<span style='font-weight:800; color:{a}'>{text}</span>")
            self.mb_go.setText("Use these tags")
            self.mb_alt.setVisible(True)
        elif state == "none":
            self.mb_title.setText("<span style='font-weight:800'>No match on MusicBrainz</span>")
            self.mb_text.setText(text or "None of these tracks could be identified by their sound.")
            self.mb_go.setText("Try again")
            self.mb_alt.setVisible(False)
        self._mb = state

    def _mb_clicked(self) -> None:
        if self._mb == "busy":
            self.main.stop()
            return
        if self._mb == "found":
            self._use_matches([m for m in self.matches if m.proposed is not None], with_cover=True)
            return
        s = self.main.settings
        if not s.acoustid_app_key:
            if ask(self.main, "Online lookup needs a key",
                   "Identifying songs by their sound uses AcoustID, which needs a free application key (and from "
                   "1 January 2027 your personal user key too). Add them in Settings.", "Open Settings"):
                self.main.open_settings(tab=2)
            if not s.acoustid_app_key:
                return
        client = MB.Client(s.acoustid_app_key, s.acoustid_user_key, s.mb_contact)
        paths = [i.path for i in self.editable]
        self.client = client
        n = len(paths)
        self._mb_state("busy", f"{count(n, 'track')}. This takes about a second per track.")

        def run(ctx):
            client.cancel = ctx.cancel
            return MB.lookup(paths, client, ctx, with_cover=True, cover_size=s.cover_size)

        def fail(msg):
            self._mb_state("idle", f"The lookup stopped: {msg}")

        self.main.run_task(f"Looking up {count(n, 'track')} online", run, self._mb_found, on_fail=fail,
                           done_title="Lookup finished")

    def _mb_found(self, matches) -> None:
        if not self._open:
            return
        self.matches = matches
        found = [m for m in matches if m.proposed is not None]
        if not found:
            errs = [m.error for m in matches if m.error]
            self._mb_state("none", errs[0] if errs else "")
            return
        p = found[0].proposed
        score = round(100 * sum(m.score for m in found) / len(found))
        bits = [x for x in (p.get("releasecountry"), p.first("date")[:4], p.get("media"),
                            " ".join(x for x in (p.get("label"), p.get("catalognumber")) if x)) if x]
        rel = f"{p.get('album')}, {p.get('albumartist') or p.get('artist')}."
        if bits:
            rel += " " + ", ".join(bits) + "."
        rel += f" Matched by sound on {len(found)} of {len(matches)} tracks."
        self.mb_text.setText(rel)
        others = {(r.id) for m in found for _, r in m.alternatives() if r is not None}
        k = max(0, len(others) - 1)
        self.mb_alt.setText(f"{count(k, 'other release')}" if k else "Review matches")
        self._mb_state("found", f"Found on MusicBrainz, {score}%")

    def _mb_review(self) -> None:
        sheet = LookupSheet(self.main, self.matches)
        if not sheet.exec():
            return
        chosen = sheet.chosen()
        with_cover = sheet.with_cover.isChecked()
        client = self.client
        changed = [m for m, c in chosen if c]
        ms = [m for m, _ in chosen]
        if changed:
            def rebuild(ctx):
                for i, m in enumerate(changed):
                    ctx.check()
                    MB.build_proposal(client, m, with_cover=with_cover, cover_size=self.main.settings.cover_size)
                    ctx.progress((i + 1) / len(changed))
                return ms
            self.main.run_task("Fetching release details", rebuild, lambda r: self._use_matches(r, with_cover))
        else:
            self._use_matches(ms, with_cover)

    def _use_matches(self, matches, with_cover: bool = True) -> None:
        if not self._open or not matches:
            return
        by_path = {str(m.path): m for m in matches if m.proposed is not None}
        props = [m.proposed for m in by_path.values()]
        for key in ("album", "albumartist", "date", "genre", "discnumber", "disctotal", "composer"):
            vals = {p.get(key) for p in props}
            if len(vals) == 1:
                v = vals.pop()
                if v and v != (self.fields[key].original or ""):
                    self.fields[key].set_value(v)
        for r in self.rows:
            m = by_path.get(str(r.item.path))
            if m is None:
                continue
            p = m.proposed
            for k in ("title", "artist"):
                if p.get(k):
                    r.set(k, p.get(k))
            tn = p.first("tracknumber")
            if tn and tn != r.item.tag("tracknumber"):
                r.number = (tn, p.first("tracktotal"))
                r.show_number(tn)
        self.mb_matches = list(by_path.values())
        cover = next((m.cover for m in by_path.values() if m.cover is not None), None)
        if with_cover and cover is not None:
            self.new_cover, self.cover_action, self.mb_cover = cover, "set", True
            self._show_cover()
        self.mb_go.setText("Applied")
        self.mb_go.setEnabled(False)
        self._update()

    # -- saving
    def _album_changes(self) -> dict:
        return {k: f.value() for k, f in self.fields.items() if f.dirty}

    def _count_changes(self) -> int:
        n = len(self._album_changes())
        n += sum(len(r.changes()) for r in self.rows)
        n += sum(len(d) for d in self.per_item.values())
        n += 1 if self.cover_action else 0
        return n

    def _update(self) -> None:
        n = self._count_changes()
        files = len(self.editable)
        cant = len(self.items) - files
        if not files:
            text = "These files can't be tagged: their format doesn't support tags."
        elif n:
            text = f"{count(n, 'change')} for {count(files)}. Only tags are written; the audio isn’t touched."
        else:
            text = "Only tags are written; the audio isn’t touched."
        if cant and files:
            text += f" {count(cant)} can't be tagged and will be left alone."
        if self.mb_matches:
            text += " MusicBrainz IDs, label and catalog number are added too."
        self.state.setText(text)
        self.save_btn.setEnabled(bool(files) and (n > 0 or bool(self.mb_matches)))

    def save(self) -> None:
        common = self._album_changes()
        rows = {id(r.item): r for r in self.rows}
        mb = {str(m.path): m for m in self.mb_matches}
        action, pic = self.cover_action, self.new_cover
        plan = []
        for it in self.editable:
            ch = dict(common)
            ch.update(self.per_item.get(id(it), {}))
            r = rows.get(id(it))
            if r is not None:
                ch.update(r.changes())
            m = mb.get(str(it.path))
            if m is not None and m.proposed is not None:
                for k in MB.MB_WRITE_KEYS:
                    if k not in ch and k in m.proposed.values and k not in self.fields and k not in (
                            "title", "artist", "tracknumber", "tracktotal"):
                        ch[k] = list(m.proposed.values[k])
            if ch or action:
                plan.append((it, ch))
        self.accept()
        self.main.write_tags(plan, cover_action=action, cover=pic)


# =========================================================================== tags from file names


class FilenameSheet(Overlay):
    COLS = [("tracknumber", "Track"), ("artist", "Artist"), ("title", "Title"), ("album", "Album"),
            ("discnumber", "Disc"), ("date", "Year")]

    def __init__(self, main, items, apply_text: str = "Write tags"):
        super().__init__(main, 960)
        self.items = items
        self.settings = main.settings
        self.result_values: dict = {}
        self.header("Tags from file names", "Read titles, artists and numbers from the names of the files and "
                                            "their folders.")
        self.pattern = QComboBox()
        self.pattern.setEditable(True)
        for p in fnparse.PRESETS:
            self.pattern.addItem(p)
        guess = fnparse.guess_pattern([i.path for i in items])
        self.pattern.setCurrentText(guess or self.settings.filename_pattern)
        self.underscores = Switch("Treat _ as a space", True)
        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(field_label("Pattern"))
        top.addWidget(self.pattern, 1)
        top.addWidget(self.underscores)
        self.body.addLayout(top)
        self.body.addWidget(label("Fields: {track} {artist} {title} {album} {albumartist} {disc} {year} {genre} "
                                  "{ignore}. Use / to read folder names too, e.g. {artist}/{album}/{track} - {title}.",
                                  "small", wrap=True))
        self.preview = QTreeWidget()
        self.preview.setHeaderLabels(["File"] + [c[1] for c in self.COLS])
        self.preview.setRootIsDecorated(False)
        self.preview.setSelectionMode(QAbstractItemView.NoSelection)
        self.preview.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.preview.setMinimumHeight(280)
        self.body.addWidget(self.preview, 1)
        self.info = label("", "muted", wrap=True)
        cancel = button("Cancel")
        cancel.clicked.connect(self.reject)
        self.ok = button(apply_text, "primary")
        self.ok.clicked.connect(self._accept)
        self.footer(self.info, [cancel, self.ok])
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self.refresh)
        self.pattern.editTextChanged.connect(lambda _: self._timer.start())
        self.underscores.toggled.connect(lambda _: self._timer.start())
        self.refresh()

    def refresh(self) -> None:
        self.preview.clear()
        self.result_values = {}
        try:
            cp = fnparse.compile_pattern(self.pattern.currentText())
        except ValueError as e:
            self.info.setText(str(e))
            self.ok.setEnabled(False)
            return
        matched = 0
        for it in self.items:
            vals = fnparse.parse(it.path, cp, underscores_to_spaces=self.underscores.isChecked())
            row = QTreeWidgetItem(self.preview, [it.path.name] + [(vals or {}).get(k, "") for k, _ in self.COLS])
            if vals:
                matched += 1
                self.result_values[it] = vals
            else:
                row.setText(1, "no match")
                row.setForeground(1, QColor(theme.TEXT3))
        self.info.setText(f"{matched} of {len(self.items)} file names match. Only matching files change, and only "
                          "the fields in the pattern.")
        self.ok.setEnabled(matched > 0)

    def _accept(self) -> None:
        self.settings.filename_pattern = self.pattern.currentText()
        self.settings.save()
        self.accept()


# =========================================================================== review online matches


class LookupSheet(Overlay):
    def __init__(self, main, matches):
        super().__init__(main, 1100)
        self.matches = matches
        self.changed: set[int] = set()
        found = sum(1 for m in matches if m.proposed)
        self.header("Review matches", f"{found} of {len(matches)} files identified. Files from the same folder are "
                                      "matched to the same release when possible. Untick anything that looks wrong.")
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["File", "#", "Title", "Artist", "Album", "Match", "Release"])
        self.tree.setRootIsDecorated(False)
        self.tree.header().setStretchLastSection(True)
        for col, w in ((0, 210), (1, 34), (2, 170), (3, 140), (4, 180), (5, 60)):
            self.tree.setColumnWidth(col, w)
        self.tree.setMinimumHeight(320)
        self.rows, self.combos = [], []
        for idx, m in enumerate(matches):
            p = m.proposed
            row = QTreeWidgetItem(self.tree)
            row.setText(0, m.path.name)
            if p:
                row.setText(1, p.first("tracknumber"))
                row.setText(2, p.get("title"))
                row.setText(3, p.get("artist"))
                year = p.first("date")[:4]
                row.setText(4, p.get("album") + (f" ({year})" if year else ""))
                row.setText(5, f"{m.score:.0%}")
                row.setCheckState(0, Qt.Checked if m.score >= 0.5 else Qt.Unchecked)
            else:
                row.setText(2, m.error or "No match")
                row.setCheckState(0, Qt.Unchecked)
                row.setDisabled(True)
            self.rows.append(row)
            alts = m.alternatives()
            if p and len(alts) > 1:
                combo = QComboBox()
                current = 0
                for j, (c, r) in enumerate(alts[:40]):
                    combo.addItem((r.label() if r else c.title) + f", {c.score:.0%}", j)
                    if c is m.chosen and r is m.release:
                        current = j
                combo.setCurrentIndex(current)
                combo.currentIndexChanged.connect(lambda _j, idx=idx: self._pick(idx))
                self.tree.setItemWidget(row, 6, combo)
                self.combos.append(combo)
            else:
                row.setText(6, m.release.label() if m.release else "")
                self.combos.append(None)
        self.body.addWidget(self.tree, 1)
        self.with_cover = Switch("Use cover art from the Cover Art Archive", True)
        self.body.addWidget(self.with_cover)
        cancel = button("Cancel")
        cancel.clicked.connect(self.reject)
        ok = button("Use ticked matches", "primary")
        ok.clicked.connect(self.accept)
        self.footer(None, [cancel, ok])

    def _pick(self, idx: int) -> None:
        m = self.matches[idx]
        c, r = m.alternatives()[self.combos[idx].currentData()]
        MB.select(m, c, r)
        tmp = MB.tags_from_candidate(c, r)
        row = self.rows[idx]
        row.setText(1, tmp.first("tracknumber"))
        row.setText(2, tmp.get("title"))
        row.setText(3, tmp.get("artist"))
        row.setText(4, tmp.get("album"))
        row.setText(5, f"{c.score:.0%}")
        row.setCheckState(0, Qt.Checked)
        self.changed.add(idx)

    def chosen(self):
        return [(m, i in self.changed) for i, m in enumerate(self.matches)
                if m.proposed is not None and self.rows[i].checkState(0) == Qt.Checked]


# =========================================================================== settings


class SettingsSheet(Overlay):
    def __init__(self, main, start_tab: int = 0):
        super().__init__(main, 760)
        s = self.settings = main.settings
        self.header("Settings")
        tabs = QTabWidget()
        tabs.setDocumentMode(True)

        gen = QWidget()
        g = QGridLayout(gen)
        g.setContentsMargins(0, 16, 0, 0)
        g.setHorizontalSpacing(18)
        g.setVerticalSpacing(14)
        steps = [1, 2, 3, 4, 6, 8]
        self.jobs = SegmentedControl([(str(n), n) for n in steps], min(steps, key=lambda n: abs(n - s.jobs)))
        self.id3 = SegmentedControl([("ID3v2.3, works everywhere", 3), ("ID3v2.4, newer", 4)], s.id3_version)
        self.conflict = SegmentedControl([("Add a number", "rename"), ("Skip it", "skip"), ("Replace it", "overwrite")],
                                         s.conflict)
        self.accent = SegmentedControl([(theme.ACCENT_NAMES[k], k) for k in theme.ACCENTS], s.accent)
        self.remember = Switch("Remember added files next time", s.remember_library)
        rows = [("Files at the same time", self.jobs), ("Tags in MP3, WAV and AIFF", self.id3),
                ("When a new file's name is taken", self.conflict), ("Accent colour", self.accent)]
        for r, (name, w) in enumerate(rows):
            g.addWidget(field_label(name), r, 0)
            g.addWidget(w, r, 1, Qt.AlignLeft)
        g.addWidget(self.remember, len(rows), 1)
        g.addWidget(label("More files at once is faster on big batches but keeps the computer busier.", "small",
                          wrap=True), len(rows) + 1, 1)
        g.setRowStretch(len(rows) + 2, 1)
        g.setColumnStretch(1, 1)
        self.accent.changed.connect(lambda k: main.apply_accent(k))
        tabs.addTab(gen, "General")

        tools = QWidget()
        t = QGridLayout(tools)
        t.setContentsMargins(0, 16, 0, 0)
        t.setHorizontalSpacing(12)
        t.setVerticalSpacing(6)
        self.paths: dict[str, QLineEdit] = {}
        self.found: dict[str, QLabel] = {}
        for row, (name, attr, desc) in enumerate((("ffmpeg", "ffmpeg_path", "Converts and analyses audio (required)"),
                                                  ("ffprobe", "ffprobe_path", "Reads technical details (required)"),
                                                  ("fpcalc", "fpcalc_path", "Sound fingerprints for online lookup "
                                                                            "(optional when FFmpeg has Chromaprint)"))):
            e = QLineEdit(getattr(s, attr))
            e.setPlaceholderText("Find automatically")
            b = button("Choose…")
            b.clicked.connect(lambda _=False, e=e, n=name: self._pick(e, n))
            lab = label("", "small", wrap=True)
            self.paths[attr] = e
            self.found[name] = lab
            t.addWidget(field_label(name), row * 3, 0, 1, 3)
            t.addWidget(e, row * 3 + 1, 0, 1, 2)
            t.addWidget(b, row * 3 + 1, 2)
            t.addWidget(lab, row * 3 + 2, 0, 1, 3)
            lab.setToolTip(desc)
            e.editingFinished.connect(self._refresh_found)
        t.addWidget(label("On a Mac, install them with Homebrew: brew install ffmpeg chromaprint", "muted", wrap=True),
                    9, 0, 1, 3)
        t.setRowStretch(10, 1)
        t.setColumnStretch(0, 1)
        tabs.addTab(tools, "Tools")

        online = QWidget()
        o = QGridLayout(online)
        o.setContentsMargins(0, 16, 0, 0)
        o.setHorizontalSpacing(18)
        o.setVerticalSpacing(10)
        self.app_key = QLineEdit(s.acoustid_app_key)
        self.user_key = QLineEdit(s.acoustid_user_key)
        self.contact = QLineEdit(s.mb_contact)
        self.contact.setPlaceholderText("Your email or website")
        self.cover = SegmentedControl([("500 px", "500"), ("1200 px", "1200"), ("250 px", "250"),
                                       ("Original", "original")], s.cover_size)
        a1 = QLabel(f'<a style="color:{theme.accent()}" href="{MB.ACOUSTID_REGISTER_URL}">Register an application '
                    f'(free)</a>')
        a2 = QLabel(f'<a style="color:{theme.accent()}" href="{MB.ACOUSTID_USER_KEY_URL}">Get your user key</a>')
        for a in (a1, a2):
            a.setOpenExternalLinks(True)
        o.addWidget(field_label("AcoustID application key"), 0, 0)
        o.addWidget(self.app_key, 0, 1)
        o.addWidget(a1, 1, 1)
        o.addWidget(field_label("AcoustID user key"), 2, 0)
        o.addWidget(self.user_key, 2, 1)
        o.addWidget(a2, 3, 1)
        o.addWidget(label("From 1 January 2027 AcoustID needs both keys for every lookup. Sign in at acoustid.org "
                          "to see your user key.", "small", wrap=True), 4, 1)
        o.addWidget(field_label("Contact for MusicBrainz"), 5, 0)
        o.addWidget(self.contact, 5, 1)
        o.addWidget(label("MusicBrainz asks apps to say who is calling, in case something goes wrong.", "small",
                          wrap=True), 6, 1)
        o.addWidget(field_label("Downloaded cover size"), 7, 0)
        o.addWidget(self.cover, 7, 1, Qt.AlignLeft)
        o.setRowStretch(8, 1)
        o.setColumnStretch(1, 1)
        tabs.addTab(online, "Online lookup")

        play = QWidget()
        pg = QGridLayout(play)
        pg.setContentsMargins(0, 16, 0, 0)
        pg.setHorizontalSpacing(18)
        pg.setVerticalSpacing(10)
        self.device = QComboBox()
        self.device.setMinimumWidth(320)
        refresh = button("Look again")
        refresh.clicked.connect(main.playback.refresh_devices)
        self.bitperfect = Switch("Bit-perfect playback", s.play_bitperfect)
        self.dop = Switch("Send DSD as DoP", s.play_dop)
        pg.addWidget(field_label("Sound output"), 0, 0)
        pg.addLayout(hbox(self.device, refresh, None, spacing=10), 0, 1)
        self.device_note = label("", "small", wrap=True)
        pg.addWidget(self.device_note, 1, 1)
        pg.addWidget(self.bitperfect, 2, 1)
        pg.addWidget(label(BITPERFECT_WORDS, "small", wrap=True), 3, 1)
        pg.addWidget(self.dop, 4, 1)
        pg.addWidget(label(DOP_WORDS, "small", wrap=True), 5, 1)
        pg.setRowStretch(6, 1)
        pg.setColumnStretch(1, 1)
        tabs.addTab(play, "Playback")
        main.playback.devices_changed.connect(self._fill_devices)
        self._fill_devices()
        main.playback.player.request_devices()
        tabs.setCurrentIndex(start_tab)
        tabs.setMinimumHeight(380)
        self.body.addWidget(tabs, 1)
        cancel = button("Cancel")
        cancel.clicked.connect(self.reject)
        save = button("Save", "primary")
        save.clicked.connect(self.accept)
        self.footer(None, [cancel, save])
        self._accent0 = s.accent
        self._refresh_found()

    def _fill_devices(self) -> None:
        pb = self.main.playback
        want = self.device.currentData() if self.device.count() else self.settings.play_device
        self.device.blockSignals(True)
        self.device.clear()
        default = next((d["name"] for d in pb.devices if d.get("default")), "")
        self.device.addItem(f"System default ({default})" if default else "System default", "")
        for d in pb.devices:
            self.device.addItem(d["name"] + ("" if d.get("hardware", True) else " (through the system mixer)"),
                                d["id"])
        if want and self.device.findData(want) < 0:
            self.device.addItem(f"{want.split(': ', 1)[-1]} (not connected)", want)
        self.device.setCurrentIndex(max(0, self.device.findData(want)))
        self.device.blockSignals(False)
        note = pb.devices_error or ("" if pb.devices else "Looking for outputs…")
        self.device_note.setText(note)
        self.device_note.setVisible(bool(note))

    def _pick(self, edit: QLineEdit, name: str) -> None:
        fn, _ = QFileDialog.getOpenFileName(self.main, f"Locate {name}", "/opt/homebrew/bin")
        if fn:
            edit.setText(fn)
            self._refresh_found()

    def _refresh_found(self) -> None:
        for attr, name in (("ffmpeg_path", "ffmpeg"), ("ffprobe_path", "ffprobe"), ("fpcalc_path", "fpcalc")):
            set_tool_path(name, self.paths[attr].text().strip() or None)
            path = find_tool(name, required=False)
            ver = tool_version(name) if path else None
            self.found[name].setText(f"Using {path}" + (f", {ver.split(' Copyright')[0]}" if ver else "")
                                     if path else "Not found")

    def accept(self) -> None:
        s = self.settings
        s.jobs = int(self.jobs.value())
        s.id3_version = self.id3.value()
        s.conflict = self.conflict.value()
        s.accent = self.accent.value()
        s.remember_library = self.remember.isChecked()
        for attr, e in self.paths.items():
            setattr(s, attr, e.text().strip())
        s.acoustid_app_key = self.app_key.text().strip()
        s.acoustid_user_key = self.user_key.text().strip()
        s.mb_contact = self.contact.text().strip()
        s.cover_size = self.cover.value()
        s.apply_tool_paths()
        pb = self.main.playback
        if (self.device.currentData() or "") != s.play_device:
            pb.set_device(self.device.currentData() or "")
        if self.bitperfect.isChecked() != bool(s.play_bitperfect):
            pb.set_bitperfect(self.bitperfect.isChecked())
        if self.dop.isChecked() != bool(s.play_dop):
            pb.set_dop(self.dop.isChecked())
        s.save()
        super().accept()

    def reject(self) -> None:
        self.settings.apply_tool_paths()
        if self.settings.accent != self._accent0 or self.accent.value() != self._accent0:
            self.main.apply_accent(self._accent0)
        super().reject()


DOP_WORDS = ("DSD files and SACD discs are converted to 176.4 kHz PCM, which every device plays. With this on, in "
             "bit-perfect mode, they go to the DAC untouched as DoP instead. Only for DACs that take DoP: others "
             "play it as noise. DST-compressed discs are always converted.")

BITPERFECT_WORDS = {
    "darwin": "Tonearm takes the device for itself (other apps go quiet while it plays), switches it to each file's "
              "sample rate and sends the samples untouched. The volume is then up to your DAC or amplifier.",
    "win32": "Tonearm takes the device for itself in WASAPI exclusive mode (other apps go quiet while it plays), at "
             "each file's sample rate, and sends the samples untouched. The volume is then up to your DAC or "
             "amplifier.",
}.get(sys.platform, "Tonearm plays straight to the hardware device (pick one with hw: in its name), at each file's "
                    "sample rate, and sends the samples untouched. The volume is then up to your DAC or amplifier.")


# =========================================================================== log


class LogWindow(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Tonearm log")
        self.resize(760, 460)
        self.setObjectName("root")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)
        lay.addWidget(label("Log", "h2"))
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(5000)
        f = theme.font(12)
        f.setFamilies(["Menlo", "SF Mono", "Consolas", "DejaVu Sans Mono", "monospace"])
        self.text.setFont(f)
        lay.addWidget(self.text, 1)
        copy = button("Copy all")
        clear = button("Clear")
        copy.clicked.connect(self._copy)
        clear.clicked.connect(self.text.clear)
        lay.addLayout(hbox(None, copy, clear, spacing=10))
        QShortcut(QKeySequence.Close, self, self.close)

    def _copy(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self.text.toPlainText())

    def append(self, line: str) -> None:
        self.text.appendPlainText(time.strftime("%H:%M:%S  ") + line)
