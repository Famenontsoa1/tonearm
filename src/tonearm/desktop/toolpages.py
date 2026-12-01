"""Tool pages: Quality check, Extract and split, Rename, Loudness."""

from __future__ import annotations

import tempfile
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import (QAbstractListModel, QModelIndex, QObject, QPointF, QRectF, QSize, Qt, QTimer,
                            Signal)
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QListView, QSizePolicy, QStyle, QStyledItemDelegate,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import formats, organize, tags as tagmod
from . import theme
from .model import ITEM_ROLE, AUTH_LEVEL, FileItem, db, needs_attention, short_quality
from .pages import Page, _elide
from .widgets import (ElideLabel, FolderField, Lamp, SegmentedControl, Switch, button, count, hbox, label,
                      paint_lamp, vbox)


class ToolPage(Page):
    """Title, a line saying what the tool works on, and the tool itself."""

    title = ""
    blurb = ""
    kinds: set[str] | None = None

    def __init__(self, main):
        super().__init__(main)
        self.scope: list[FileItem] = []
        self.scope_title = ""
        self.col = QVBoxLayout(self)
        self.col.setContentsMargins(32, 24, 32, 20)
        self.col.setSpacing(20)
        head = QHBoxLayout()
        head.setSpacing(16)
        tb = QVBoxLayout()
        tb.setSpacing(6)
        self.h1 = label(self.title, "h1")
        self.sub = label(self.blurb, "muted", wrap=True)
        tb.addWidget(self.h1)
        tb.addWidget(self.sub)
        head.addLayout(tb, 1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        head.addLayout(self.actions)
        self.col.addLayout(head)
        sc = QHBoxLayout()
        sc.setSpacing(8)
        sc.addWidget(label("Working on", "faint"))
        self.scope_label = ElideLabel("")
        self.scope_label.setStyleSheet("font-weight: 800;")
        self.scope_all = button("Use all files instead", "ghost")
        self.scope_all.setStyleSheet("min-height: 28px; border-radius: 14px; padding: 0 10px; font-size: 13px;"
                                     f"color: {theme.TEXT2};")
        self.scope_all.clicked.connect(self.use_all)
        sc.addWidget(self.scope_label, 1)
        sc.addWidget(self.scope_all)
        self.col.addLayout(sc)

    def set_scope(self, items: list[FileItem], title: str) -> None:
        if self.kinds:
            items = [i for i in items if i.kind in self.kinds]
        self.scope = list(items)
        self.scope_title = title
        everything = [i for i in self.main.model.items if not self.kinds or i.kind in self.kinds]
        is_all = len(self.scope) == len(everything)
        word = self.scope_word()
        self.scope_label.setText(f"{title}, {count(len(self.scope), word)}" if title and not is_all
                                 else f"All {count(len(self.scope), word)}" if self.scope else f"No {word}s yet")
        self.scope_all.setVisible(not is_all and bool(everything))
        self.scope_changed()

    def scope_word(self) -> str:
        return "file"

    def use_all(self) -> None:
        self.set_scope(list(self.main.model.items), "All files")

    def scope_changed(self) -> None:
        pass

    def context_items(self):
        return list(self.scope)

    def selected_items(self):
        return []

    def context_title(self) -> str:
        return self.scope_title


def card(title: str, text: str) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(20, 18, 20, 18)
    lay.setSpacing(10)
    t = label(title, "h3")
    d = label(text, "muted", wrap=True)
    lay.addWidget(t)
    lay.addWidget(d)
    return f, lay


def styled_tree(headers: list[str]) -> QTreeWidget:
    t = QTreeWidget()
    t.setHeaderLabels(headers)
    t.setRootIsDecorated(False)
    t.setUniformRowHeights(True)
    t.setSelectionMode(QAbstractItemView.NoSelection)
    t.setFrameShape(QFrame.NoFrame)
    t.setStyleSheet("QTreeView::item { height: 34px; }")
    return t


# =========================================================================== spectrograms


LUT_STOPS = [(0.00, "#06090A"), (0.16, "#10202F"), (0.34, "#1C4766"), (0.52, "#2A7A8C"), (0.70, "#46AAAF"),
             (0.84, "#8FE6D6"), (1.00, "#E8FFF8")]


def _lut():
    import numpy as np
    xs = np.array([s for s, _ in LUT_STOPS])
    cols = np.array([[QColor(c).red(), QColor(c).green(), QColor(c).blue()] for _, c in LUT_STOPS], dtype=float)
    t = np.linspace(0, 1, 256)
    return np.stack([np.interp(t, xs, cols[:, k]) for k in range(3)], axis=1).astype("uint8")


def recolor(png: Path) -> QImage:
    """FFmpeg's green spectrogram, re-coloured with Tonearm's palette."""
    import numpy as np
    img = QImage(str(png)).convertToFormat(QImage.Format_RGB32)
    w, h = img.width(), img.height()
    ptr = img.constBits()
    arr = np.frombuffer(ptr, dtype=np.uint8, count=img.sizeInBytes()).reshape(h, img.bytesPerLine() // 4, 4)[:, :w]
    lum = (0.30 * arr[..., 2] + 0.59 * arr[..., 1] + 0.11 * arr[..., 0])
    lum = np.clip(lum * (255.0 / max(1.0, float(np.percentile(lum, 99.7)))), 0, 255).astype("uint8")
    rgb = _lut()[lum]
    out = np.empty((h, w, 4), dtype=np.uint8)
    out[..., 0], out[..., 1], out[..., 2], out[..., 3] = rgb[..., 2], rgb[..., 1], rgb[..., 0], 255
    res = QImage(out.data, w, h, w * 4, QImage.Format_RGB32)
    return res.copy()


class Spectrograms(QObject):
    """Renders spectrograms in the background, one at a time.

    Keeps the last MAX_IMAGES drawn images (older ones are read back from their PNG when needed), and skips
    renders nobody is waiting for any more, so clicking quickly through a long list doesn't queue FFmpeg runs."""

    ready = Signal(str)
    failed = Signal(str, str)
    _done = Signal(str, str, object, str)        # key, path, image, png: back to the UI thread
    W, H = 1200, 520
    MAX_IMAGES = 12          # 1200 x 520 images, about 2.5 MB each
    WANTED = 3               # renders still worth doing: the last few files asked for

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=1)
        self._images: OrderedDict[str, QImage] = OrderedDict()
        self._pngs: dict[str, Path] = {}
        self._pending: set[str] = set()
        self._wanted: deque[str] = deque(maxlen=self.WANTED)
        self._dir = Path(tempfile.mkdtemp(prefix="tonearm-spectrograms-"))
        self._done.connect(self._store)

    def key(self, p: Path) -> str:
        try:
            st = p.stat()
            return f"{p}:{st.st_size}:{int(st.st_mtime)}"
        except OSError:
            return str(p)

    def image(self, p: Path) -> QImage | None:
        k = self.key(p)
        if k in self._images:
            self._images.move_to_end(k)
            return self._images[k]
        if k in self._wanted:
            self._wanted.remove(k)
        self._wanted.append(k)
        if k not in self._pending:
            self._pending.add(k)
            self._pool.submit(self._render, p, k)
        return None

    def png(self, p: Path) -> Path | None:
        return self._pngs.get(self.key(p))

    def _render(self, p: Path, k: str) -> None:
        from ..spectrum import spectrogram_png
        if k not in self._wanted:                    # the person has moved on: don't run FFmpeg for it
            self._pending.discard(k)
            return
        out = self._pngs.get(k) or self._dir / f"{abs(hash(k))}.png"
        try:
            if not out.exists():
                spectrogram_png(p, out, width=self.W, height=self.H, legend=False, color="green")
            self._done.emit(k, str(p), recolor(out), str(out))
        except Exception as e:  # missing ffmpeg, unreadable file...
            self._pending.discard(k)
            self.failed.emit(str(p), str(e))

    def _store(self, k: str, path: str, img, png: str) -> None:
        self._pending.discard(k)
        self._pngs[k] = Path(png)
        self._images[k] = img
        while len(self._images) > self.MAX_IMAGES:
            self._images.popitem(last=False)
        self.ready.emit(path)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


def nice_ticks(nyq: float) -> list[int]:
    step = 5000 if nyq <= 30000 else 10000 if nyq <= 60000 else 20000
    return list(range(0, int(nyq) + 1, step))


class SpectrogramView(QWidget):
    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.item: FileItem | None = None
        self.message = "Select a file below to see its spectrogram."
        self.setMinimumHeight(300)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        main.spectrograms.ready.connect(self._ready)
        main.spectrograms.failed.connect(self._failed)

    def set_item(self, it: FileItem | None) -> None:
        self.item = it
        self.message = "Select a file below to see its spectrogram." if it is None else "Drawing the spectrogram…"
        if it is not None:
            self.setAccessibleName(f"Spectrogram of {it.path.name}")
            self.main.spectrograms.image(it.path)
        self.update()

    def _ready(self, path: str) -> None:
        if self.item is not None and str(self.item.path) == path:
            self.update()

    def _failed(self, path: str, err: str) -> None:
        if self.item is not None and str(self.item.path) == path:
            self.message = f"Couldn't draw it: {err.splitlines()[0][:160]}"
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#0B0E10"))
        p.drawRoundedRect(QRectF(self.rect()), 12, 12)
        plot = QRectF(52, 16, self.width() - 68, self.height() - 52)
        img = self.main.spectrograms.image(self.item.path) if self.item is not None else None
        if img is None:
            p.setPen(QColor(theme.TEXT2))
            p.setFont(theme.font(14, 600))
            p.drawText(plot, Qt.AlignCenter | Qt.TextWordWrap, self.message)
            p.end()
            return
        clip = QPainterPath()
        clip.addRoundedRect(plot, 4, 4)
        p.save()
        p.setClipPath(clip)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(plot, img)
        p.restore()
        it = self.item
        sr = (it.qi.sample_rate if it.qi else 0) or 44100
        if it.qi and it.qi.codec == "dsd":
            sr //= 8            # read from the file, this is the DSD rate; FFmpeg decodes DSD to PCM at 1/8 of it
        nyq = sr / 2
        p.setFont(theme.font(11))
        p.setPen(QColor(theme.TEXT3))
        for f in nice_ticks(nyq):
            y = plot.bottom() - plot.height() * f / nyq
            text = "0 Hz" if f == 0 else f"{f // 1000}k"
            p.drawText(QRectF(0, y - 8, 46, 16), Qt.AlignRight | Qt.AlignVCenter, text)
        auth = it.checks.get("auth") or {}
        cut = auth.get("cutoff")
        if cut and auth.get("verdict") in ("suspect", "upsampled"):
            y = plot.bottom() - plot.height() * cut / nyq
            pen = QPen(QColor(theme.AMBER), 2)
            pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            txt = f"Hard ceiling at {cut / 1000:.1f} kHz"
            p.setFont(theme.font(12, 700))
            tw = QFontMetrics(p.font()).horizontalAdvance(txt) + 16
            pill = QRectF(plot.right() - tw - 10, max(plot.top() + 4, y - 30), tw, 24)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#3A2E1B"))
            p.drawRoundedRect(pill, 6, 6)
            p.setPen(QColor(theme.AMBER_TEXT))
            p.drawText(pill, Qt.AlignCenter, txt)
        p.setFont(theme.font(12))
        p.setPen(QColor(theme.TEXT3))
        cap = QRectF(plot.left(), plot.bottom() + 8, plot.width(), 18)
        left = f"{it.path.name}, {codec_name_long(it)}"
        right = f"0:00 to {formats.format_duration(it.duration)}" if it.duration else ""
        rw = QFontMetrics(p.font()).horizontalAdvance(right) + 12
        p.drawText(cap.adjusted(0, 0, -rw, 0), Qt.AlignLeft | Qt.AlignVCenter, _elide(p, left, cap.width() - rw))
        p.drawText(cap, Qt.AlignRight | Qt.AlignVCenter, right)
        p.end()


def codec_name_long(it: FileItem) -> str:
    from .model import codec_name
    if it.qi and it.qi.codec:
        return f"{codec_name(it)} {it.qi.quality_label()}"
    return it.format


# =========================================================================== quality check


VERDICT_KICKER = {"genuine": ("Looks genuine", "ok"), "suspect": ("Worth a look", "warn"),
                  "upsampled": ("Worth a look", "warn"), "padded": ("Worth a look", "warn"),
                  "lossy": ("Lossy file", "idle"), "inconclusive": ("Can't tell", "idle"),
                  "dsd": ("DSD file", "idle")}


def verdict_title(a: dict) -> str:
    v = a.get("verdict")
    cut = a.get("cutoff") or 0
    if v == "suspect":
        if a.get("rate") and not a.get("used_bits") and "Lossy file" in " ".join(a.get("messages", [])):
            return "Probably re-encoded from a lower bitrate"
        if cut and cut <= 17500:
            return "Probably made from an MP3"
        if cut and cut <= 19500:
            return "Probably made from an MP3 or AAC"
        return "Probably made from a lossy file"
    if v == "upsampled":
        return "Probably upsampled"
    if v == "padded":
        return f"Really {a.get('used_bits')}-bit" if a.get("used_bits") else "Padded with empty bits"
    if v == "genuine":
        return "Looks genuine"
    if v == "lossy":
        return "Nothing unusual"
    if v == "dsd":
        return "This check doesn't apply to DSD"
    return "Can't tell for sure"


def verdict_hint(a: dict) -> str:
    v = a.get("verdict")
    if v == "suspect":
        return "It’s a strong hint, not proof: some old recordings have little treble."
    if v == "upsampled":
        return "A higher sample rate made from a lower one adds size, not detail."
    if v == "padded":
        return "The extra bits are zeros: the file is bigger without sounding any different."
    if v == "lossy":
        return "Lossy files always lose some treble. This one looks as expected."
    if v == "dsd":
        return "It looks for lossy or upsampled sources in PCM audio. DSD’s noise shaping fills the high frequencies."
    if v == "inconclusive":
        return "Many recordings simply have little high-frequency sound."
    return "The sound fills the range this format can hold."


class VerdictCard(QFrame):
    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setObjectName("card")
        self.setMinimumWidth(320)
        self.setMaximumWidth(420)
        self.item: FileItem | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(12)
        kr = QHBoxLayout()
        kr.setSpacing(10)
        self.lamp = Lamp("idle")
        self.kicker = QLabel()
        kr.addWidget(self.lamp)
        kr.addWidget(self.kicker, 1)
        lay.addLayout(kr)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setFont(theme.font(28, 800, display=True))
        self.text = label("", wrap=True)
        self.text.setStyleSheet("color: #C9D2D1;")
        self.hint = label("", "muted", wrap=True)
        self.hint.setStyleSheet(f"color: {theme.TEXT2}; font-size: 13px;")
        self.integrity = label("", "muted", wrap=True)
        self.integrity.setStyleSheet(f"color: {theme.TEXT2}; font-size: 13px;")
        lay.addWidget(self.title)
        lay.addWidget(self.text)
        lay.addWidget(self.hint)
        lay.addWidget(self.integrity)
        lay.addStretch(1)
        self.btn_save = button("Save spectrogram")
        self.btn_save.clicked.connect(self._save)
        self.btn_reviewed = button("Mark as reviewed", "ghost")
        self.btn_reviewed.clicked.connect(lambda: main.mark_reviewed([self.item]) if self.item else None)
        lay.addLayout(hbox(self.btn_save, self.btn_reviewed, None, spacing=8))
        self.set_item(None)

    def set_item(self, it: FileItem | None) -> None:
        self.item = it
        if it is None:
            self.lamp.set_level("idle")
            self.kicker.setText("Nothing selected")
            self.kicker.setStyleSheet(f"color: {theme.TEXT2}; font-size: 13px; font-weight: 800;")
            self.title.setText("Is it really lossless?")
            self.text.setText("A quality check looks at each file’s sound for signs that it was made from an MP3, "
                              "upsampled, or padded with empty bits. It doesn’t change anything.")
            self.hint.setText("")
            self.integrity.setText("")
            self.btn_save.setVisible(False)
            self.btn_reviewed.setVisible(False)
            return
        a = it.checks.get("auth")
        integ = it.checks.get("integrity")
        reviewed = bool(it.checks.get("reviewed"))
        if a is None:
            k, lv = ("Not checked yet", "idle")
            self.title.setText(it.title)
            self.text.setText("Run a check to see whether this file is what it claims to be.")
            self.hint.setText("")
        else:
            k, lv = VERDICT_KICKER.get(a.get("verdict"), ("Checked", "idle"))
            if reviewed and lv == "warn":
                k, lv = "Reviewed", "idle"
            self.title.setText(verdict_title(a))
            self.text.setText(" ".join(a.get("messages", [])))
            self.hint.setText(verdict_hint(a))
        if integ is not None:
            ok = integ.get("ok")
            s = integ.get("summary", "")
            self.integrity.setText(("Integrity: " + s.replace("OK, ", "").replace("OK (", "").rstrip(")")) if ok
                                   else s.replace("FAILED: ", "Damaged: "))
            if not ok:
                k, lv = ("Damaged", "error") if not reviewed else ("Reviewed", "idle")
        else:
            self.integrity.setText("Integrity not verified yet: “Verify integrity” decodes every sample.")
        col = {"ok": theme.accent(), "warn": theme.AMBER, "error": theme.RED}.get(lv, theme.TEXT2)
        self.lamp.set_level(lv)
        self.kicker.setText(k)
        self.kicker.setStyleSheet(f"color: {col}; font-size: 13px; font-weight: 800;")
        self.btn_save.setVisible(True)
        self.btn_reviewed.setVisible(needs_attention(it))

    def _save(self) -> None:
        if self.item is None:
            return
        png = self.main.spectrograms.png(self.item.path)
        if png is None:
            self.main.notify("The spectrogram is still being drawn.", "warn")
            return
        start = str(self.item.path.with_suffix(".spectrogram.png"))
        fn, _ = QFileDialog.getSaveFileName(self.main, "Save spectrogram", start, "PNG image (*.png)")
        if fn:
            img = self.main.spectrograms.image(self.item.path)
            (img.save(fn, "PNG") if img is not None else Path(fn).write_bytes(png.read_bytes()))
            self.main.notify(f"Saved {Path(fn).name}.", "ok")


class ResultModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[FileItem] = []
        self._rows: dict[int, int] = {}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        it = self.items[index.row()]
        if role == Qt.DisplayRole:
            return f"{it.path.name}: {result_text(it)[0]}"
        if role == ITEM_ROLE:
            return it
        if role == Qt.ToolTipRole:
            return str(it.path)
        return None

    def set_items(self, items):
        self.beginResetModel()
        self.items = list(items)
        self._rows = {id(i): r for r, i in enumerate(self.items)}
        self.endResetModel()

    def changed(self, it):
        r = self._rows.get(id(it))
        if r is not None:
            self.dataChanged.emit(self.index(r), self.index(r))


def result_text(it: FileItem) -> tuple[str, str]:
    if it.level == "busy":
        return it.status or "Checking…", "busy"
    integ = it.checks.get("integrity")
    reviewed = bool(it.checks.get("reviewed"))
    if integ and not integ.get("ok"):
        return ("Reviewed: damaged" if reviewed else integ.get("summary", "Damaged")), "idle" if reviewed else "error"
    a = it.checks.get("auth")
    if a is None:
        return ("Not checked yet", "idle") if not integ else ("Decodes cleanly", "ok")
    v = a.get("verdict")
    cut = a.get("cutoff")
    if v == "suspect":
        txt = verdict_title(a) + (f", {cut / 1000:.1f} kHz" if cut else "")
    elif v == "upsampled":
        txt = "Probably upsampled" + (f", stops at {cut / 1000:.1f} kHz" if cut else "")
    elif v == "padded":
        txt = f"Padded: really {a.get('used_bits')}-bit" if a.get("used_bits") else "Padded"
    elif v == "genuine":
        txt = f"Looks genuine, reaches {cut / 1000:.1f} kHz" if cut else "Looks genuine"
    elif v == "lossy":
        txt = "Lossy file, nothing unusual"
    elif v == "dsd":
        txt = "DSD file, check doesn't apply"
    else:
        txt = "Can't tell: treble fades out early"
    lv = AUTH_LEVEL.get(v, "idle")
    if reviewed and lv == "warn":
        return "Reviewed: " + txt[0].lower() + txt[1:], "idle"
    return txt, lv


def result_columns(width: int) -> dict[str, tuple[float, float]]:
    pad = 12
    fmt, res = 150, 300
    name = max(140, width - 2 * pad - fmt - res)
    return {"file": (pad, name), "format": (pad + name, fmt), "result": (pad + name + fmt, res)}


class ResultDelegate(QStyledItemDelegate):
    ROW = 42

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.ROW + 2)

    def paint(self, p, option, index):
        it: FileItem = index.data(ITEM_ROLE)
        if it is None:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect.x(), option.rect.y(), option.rect.width(), self.ROW)
        if option.state & (QStyle.State_Selected | QStyle.State_MouseOver):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.RAISED2 if option.state & QStyle.State_Selected else "#1C2124"))
            p.drawRoundedRect(r, 8, 8)
        cols = result_columns(int(r.width()))
        x, w = cols["file"]
        rel = it.path.name
        album = it.tag("album")
        if album:
            rel = f"{album} / {it.path.name}"
        p.setFont(theme.font(14, 600))
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(r.x() + x, r.y(), w - 12, r.height()), Qt.AlignLeft | Qt.AlignVCenter, _elide(p, rel, w - 12))
        x, w = cols["format"]
        p.setFont(theme.font(14))
        p.setPen(QColor(theme.TEXT2))
        p.drawText(QRectF(r.x() + x, r.y(), w - 8, r.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   _elide(p, short_quality(it), w - 8))
        x, w = cols["result"]
        text, lv = result_text(it)
        paint_lamp(p, QPointF(r.x() + x + 4, r.center().y()), theme.level_color(lv), lv in ("ok", "warn", "busy"))
        p.setFont(theme.font(14, 700))
        p.setPen(QColor({"warn": theme.AMBER_TEXT, "error": theme.RED, "idle": theme.TEXT2}.get(lv, theme.TEXT)))
        p.drawText(QRectF(r.x() + x + 18, r.y(), w - 18, r.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   _elide(p, text, w - 18))
        p.restore()


class ResultHeader(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(32)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setFont(theme.font(12, 700))
        p.setPen(QColor(theme.TEXT3))
        for key, (x, w) in result_columns(self.width()).items():
            p.drawText(QRectF(x, 0, w, self.height()), Qt.AlignLeft | Qt.AlignVCenter,
                       {"file": "File", "format": "Format", "result": "Result"}[key])
        p.setPen(QColor(theme.LINE))
        p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        p.end()


class QualityPage(ToolPage):
    key = "quality"
    title = "Quality check"
    kinds = {"audio", "video"}

    def __init__(self, main):
        super().__init__(main)
        self.btn_verify = button("Verify integrity")
        self.btn_verify.setToolTip("Decode every sample and compare FLAC's built-in checksum.")
        self.btn_verify.clicked.connect(lambda: main.verify_integrity(self.scope, title=self.scope_title,
                                                                      to_page=False))
        self.btn_check = button("Check files", "light")
        self.btn_check.clicked.connect(lambda: main.check_quality(self.scope, title=self.scope_title, to_page=False))
        self.actions.addWidget(self.btn_verify)
        self.actions.addWidget(self.btn_check)
        mid = QHBoxLayout()
        mid.setSpacing(20)
        self.view = SpectrogramView(main)
        self.card = VerdictCard(main)
        mid.addWidget(self.view, 3)
        mid.addWidget(self.card, 2)
        self.col.addLayout(mid, 3)
        self.header = ResultHeader()
        self.list = QListView()
        self.model = ResultModel(self)
        self.list.setModel(self.model)
        self.list.setItemDelegate(ResultDelegate(self.list))
        self.list.setUniformItemSizes(True)
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.setMouseTracking(True)
        self.list.viewport().setAttribute(Qt.WA_Hover)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.selectionModel().currentChanged.connect(self._current)
        res = QVBoxLayout()
        res.setSpacing(4)
        res.addWidget(self.header)
        res.addWidget(self.list, 1)
        self.col.addLayout(res, 2)
        main.model.item_changed.connect(self._item_changed)
        main.model.items_loaded.connect(self._items_loaded)
        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(150)
        self._summary_timer.timeout.connect(self._summary)

    def scope_changed(self) -> None:
        order = {"warn": 0, "error": 0, "busy": 1, "idle": 2, "ok": 3}
        items = sorted(self.scope, key=lambda i: (order.get(result_text(i)[1], 2), i.tag("album").lower(),
                                                  (i.tags.track_int() or 0) if i.tags else 0, i.path.name.lower()))
        current = self.view.item
        self.model.set_items(items)
        pick = current if current in items else (items[0] if items else None)
        self.select(pick)
        self._summary()

    def select(self, it: FileItem | None) -> None:
        if it is None:
            self.view.set_item(None)
            self.card.set_item(None)
            return
        r = self.model._rows.get(id(it))
        if r is not None:
            self.list.setCurrentIndex(self.model.index(r))
        self._show(it)

    def _current(self, idx, _prev=None) -> None:
        if idx.isValid():
            self._show(self.model.items[idx.row()])

    def _show(self, it: FileItem) -> None:
        if self.view.item is not it:
            self.view.set_item(it)
        else:
            self.view.update()
        self.card.set_item(it)

    def _item_changed(self, it: FileItem) -> None:
        self.model.changed(it)
        if it is self.view.item:
            self.card.set_item(it)
            self.view.update()
        self._summary_timer.start()

    def _items_loaded(self, items: list[FileItem]) -> None:
        shown = [it for it in items if id(it) in self.model._rows]
        for it in shown:
            self._item_changed(it)

    def _summary(self) -> None:
        checked = [i for i in self.scope if i.checks.get("auth")]
        flagged = [i for i in self.scope if needs_attention(i)]
        n = len(self.scope)
        if not n:
            self.sub.setText("Add files first. A check looks for fake lossless files: lossy sound saved as FLAC "
                             "or WAV, upsampled files, and files padded with empty bits.")
        elif not checked:
            self.sub.setText("Not checked yet. A check looks for lossy sound saved as lossless, upsampled files "
                             "and padded bits. It changes nothing.")
        else:
            self.sub.setText(f"{count(len(checked))} checked, {len(flagged)} worth a look")
        self.btn_check.setText(("Check again" if checked and len(checked) == n else f"Check {count(n)}")
                               if n else "Check files")
        self.btn_check.setEnabled(bool(n))
        self.btn_verify.setEnabled(bool(n))


# =========================================================================== extract and split


class ExtractPage(ToolPage):
    key = "extract"
    title = "Extract and split"

    def __init__(self, main):
        super().__init__(main)
        s = main.settings
        self.sub.setText("Copy the sound out of videos, cut long files into tracks, and save cover art or track "
                         "lists. Nothing is re-encoded unless a format has to change.")
        self.dest = SegmentedControl([("Next to the originals", "next"), ("A folder", "folder")],
                                     "folder" if s.extract_to_folder else "next")
        self.folder = FolderField(s.out_dir, "Choose where new files go", "Save new files in")
        dl = QHBoxLayout()
        dl.setSpacing(16)
        dl.addWidget(label("Save to", "faint"))
        self.dest.setFixedWidth(380)
        dl.addWidget(self.dest)
        dl.addWidget(self.folder, 1)
        dl.addStretch(0)
        self.col.addLayout(dl)
        self.dest.changed.connect(lambda _: self._update())

        row = QHBoxLayout()
        row.setSpacing(16)
        c1, l1 = card("Audio from video", "Copies the sound track out of MP4, MKV, MOV and other videos exactly "
                                          "as it is: no re-encoding, no quality lost.")
        self.all_streams = Switch("Every audio track, not just the main one")
        self.always_mka = Switch("Always use .mka (VLC plays it, Apple Music doesn’t)")
        l1.addWidget(self.all_streams)
        l1.addWidget(self.always_mka)
        l1.addStretch(1)
        self.btn_extract = button("Extract audio", "primary")
        self.btn_extract.clicked.connect(self._extract)
        l1.addWidget(self.btn_extract, 0, Qt.AlignRight)

        c2, l2 = card("Split into tracks", "Uses a .cue sheet, one stored inside a FLAC, or chapters. Lossless "
                                           "files are cut sample-accurately and stay bit-perfect.")
        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(8)
        self.split_format = QComboBox()
        for text, v in (("Same as the source", "same"), ("FLAC", "flac"), ("ALAC", "alac"), ("WAV", "wav"),
                        ("AIFF", "aiff")):
            self.split_format.addItem(text, v)
        self.split_template = QComboBox()
        self.split_template.setEditable(True)
        for t in ("[{track:02} - ]{title}", "[{track:02}. ]{title}", "[{track:02} - ]{artist} - {title}"):
            self.split_template.addItem(t)
        from ..cue import CUE_ENCODINGS
        self.encoding = QComboBox()
        names = {"auto": "Detect automatically", "cp1252": "Western (Windows-1252)", "shift_jis": "Japanese (Shift-JIS)",
                 "gbk": "Chinese (GBK)", "big5": "Chinese (Big5)", "euc-kr": "Korean (EUC-KR)",
                 "cp1251": "Cyrillic (Windows-1251)", "iso-8859-2": "Central European"}
        for e in CUE_ENCODINGS:
            self.encoding.addItem(names.get(e, e.upper()), e)
        for r, (name, w) in enumerate((("Lossless format", self.split_format), ("Track names", self.split_template),
                                       ("Cue sheet text", self.encoding))):
            lab = label(name, "small")
            g.addWidget(lab, r, 0)
            g.addWidget(w, r, 1)
        g.setColumnStretch(1, 1)
        l2.addLayout(g)
        l2.addStretch(1)
        self.btn_split = button("Split", "primary")
        self.btn_split.clicked.connect(self._split)
        l2.addWidget(self.btn_split, 0, Qt.AlignRight)

        c3, l3 = card("Export", "Cover art becomes cover.jpg files. Track lists keep the tags and technical details "
                                "of every file.")
        self.per_folder = Switch("One image per album folder", True)
        l3.addWidget(self.per_folder)
        l3.addStretch(1)
        self.btn_covers = button("Save cover art")
        self.btn_covers.clicked.connect(lambda: main.export_covers(self.media(), self.out_dir(),
                                                                   self.per_folder.isChecked()))
        self.btn_csv = button("Export list as CSV…")
        self.btn_csv.clicked.connect(lambda: main.export_list(self.media(), "csv"))
        self.btn_json = button("Export list as JSON…")
        self.btn_json.clicked.connect(lambda: main.export_list(self.media(), "json"))
        for b in (self.btn_covers, self.btn_csv, self.btn_json):
            l3.addWidget(b)
        for c in (c1, c2, c3):
            c.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            row.addWidget(c, 1)
        self.col.addLayout(row, 1)

    def media(self) -> list[FileItem]:
        return [i for i in self.scope if i.kind in ("audio", "video")]

    def out_dir(self) -> Path | None:
        if self.dest.value() == "folder" and self.folder.path():
            return Path(self.folder.path()).expanduser()
        return None

    def _check_dest(self) -> bool:
        if self.dest.value() == "folder" and not self.folder.path():
            self.folder.choose()
            return bool(self.folder.path())
        s = self.main.settings
        s.extract_to_folder = self.dest.value() == "folder"
        if self.folder.path():
            s.out_dir = self.folder.path()
        return True

    def scope_changed(self) -> None:
        self._update()

    def _update(self) -> None:
        self.folder.setVisible(self.dest.value() == "folder")
        videos = [i for i in self.scope if i.kind == "video"]
        self.btn_extract.setText(f"Extract audio from {count(len(videos), 'video')}" if videos else "Extract audio")
        self.btn_extract.setEnabled(bool(videos))
        cues = [i for i in self.scope if i.kind == "cue"]
        splittable = cues or [i for i in self.scope if i.kind == "audio"]
        self.btn_split.setText(f"Split {count(len(cues), 'cue sheet')}" if cues else
                               (f"Split {count(len(splittable))}" if splittable else "Split"))
        self.btn_split.setEnabled(bool(splittable))
        media = self.media()
        for b in (self.btn_covers, self.btn_csv, self.btn_json):
            b.setEnabled(bool(media))

    def _extract(self) -> None:
        if not self._check_dest():
            return
        from ..extract import ExtractOptions
        videos = [i for i in self.scope if i.kind == "video"]
        opts = ExtractOptions(out_dir=self.out_dir(), streams="all" if self.all_streams.isChecked() else "default",
                              container="mka" if self.always_mka.isChecked() else "auto",
                              conflict=self.main.settings.conflict)
        self.main.extract_audio(videos, opts)

    def _split(self) -> None:
        if not self._check_dest():
            return
        cues = [i for i in self.scope if i.kind == "cue"]
        items = cues or [i for i in self.scope if i.kind in ("audio", "video")]
        self.main.split_items(items, out_dir=self.out_dir(), fmt=self.split_format.currentData(),
                              template=self.split_template.currentText().strip(),
                              encoding=self.encoding.currentData())


# =========================================================================== rename


class RenamePage(ToolPage):
    key = "rename"
    title = "Rename"
    kinds = {"audio", "video"}

    def __init__(self, main):
        super().__init__(main)
        s = main.settings
        self.sub.setText("Give files tidy names from their tags, or sort them into Artist / Album folders. "
                         "You can undo the last rename.")
        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.setVerticalSpacing(10)
        self.template = QComboBox()
        self.template.setEditable(True)
        for t in organize.TEMPLATE_PRESETS:
            self.template.addItem(t)
        if s.rename_template:
            self.template.setCurrentText(s.rename_template)
        self.mode = SegmentedControl([("Sort into a folder", "organize"), ("Rename where they are", "inplace")],
                                     "organize")
        self.dest = FolderField(s.out_dir, "Choose the folder to sort into", "Sort files into")
        self.copy = Switch("Copy instead of moving")
        self.cleanup = Switch("Remove folders left empty", True)
        g.addWidget(label("Pattern", "faint"), 0, 0)
        g.addWidget(self.template, 0, 1)
        g.addWidget(label("Fields: {artist} {albumartist} {album} {title} {track:02} {disc} {year} {genre} {format}. "
                          "Text in [ ] is left out when a field inside is empty. / makes folders.", "small",
                          wrap=True), 1, 1)
        g.addWidget(label("Where", "faint"), 2, 0)
        g.addLayout(hbox(self.mode, self.dest, spacing=16), 2, 1)
        g.addLayout(hbox(self.copy, self.cleanup, None, spacing=22), 3, 1)
        g.setColumnStretch(1, 1)
        self.col.addLayout(g)
        self.preview = styled_tree(["Now", "After"])
        self.preview.header().setSectionResizeMode(QHeaderView.Stretch)
        self.col.addWidget(self.preview, 1)
        self.summary = label("", "muted", wrap=True)
        self.btn_undo = button("Undo last rename")
        self.btn_undo.setEnabled(False)
        self.btn_undo.clicked.connect(self._undo)
        self.go = button("Rename", "primary")
        self.go.clicked.connect(self.apply)
        self.col.addLayout(hbox(self.summary, self.btn_undo, self.go, spacing=10))
        self.summary.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.last_log: Path | None = None
        self._plan = []
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh_preview)
        self.template.editTextChanged.connect(lambda _: self._timer.start())
        self.template.currentIndexChanged.connect(lambda _: self._timer.start())
        self.dest.changed.connect(lambda _: self._timer.start())
        self.mode.changed.connect(lambda _: self._timer.start())
        self.copy.toggled.connect(lambda _: self._timer.start())

    def scope_changed(self) -> None:
        self._timer.start()

    def showEvent(self, e):
        super().showEvent(e)
        self._timer.start()

    def _dest_root(self) -> Path | None:
        if self.mode.value() == "inplace":
            return None
        t = self.dest.path().strip()
        return Path(t).expanduser() if t else None

    def refresh_preview(self) -> None:
        self.dest.setVisible(self.mode.value() == "organize")
        self.copy.setVisible(self.mode.value() == "organize")
        if not self.isVisible():
            return
        items = self.scope
        self.preview.clear()
        if self.mode.value() == "organize" and not self.dest.path():
            self.summary.setText("Choose the folder to sort into, or rename the files where they are.")
            self._plan = []
            self.go.setText("Rename")
            self.go.setEnabled(False)
            return
        by_path = {str(i.path): i for i in items}

        def source(p):
            it = by_path.get(str(p))
            return (it.tags or tagmod.TagSet(), it.qi) if it else tagmod.read_file(p)

        try:
            plan = organize.plan_renames([i.path for i in items], self.template.currentText(), self._dest_root(),
                                         tag_source=source)
        except ValueError as e:
            self.summary.setText(str(e))
            self._plan = []
            self.go.setEnabled(False)
            return
        self._plan = plan
        root = self._dest_root()
        changes = 0
        for r in plan[:1000]:
            if r.status == "error":
                after = r.note
            elif r.status == "unchanged":
                after = "No change"
            else:
                changes += 1
                after = str(r.dst.relative_to(root)) if root else r.dst.name
            row = QTreeWidgetItem(self.preview, [r.src.name, after])
            if r.status != "ok":
                row.setForeground(1, QColor(theme.AMBER_TEXT if r.status == "error" else theme.TEXT3))
        if len(plan) > 1000:
            QTreeWidgetItem(self.preview, [f"… and {len(plan) - 1000} more", ""])
        verb = "copied" if self.copy.isChecked() and root else "moved" if root else "renamed"
        self.summary.setText(f"{count(changes)} will be {verb}." if changes else "Nothing to rename.")
        act = "Copy" if self.copy.isChecked() and root else "Move" if root else "Rename"
        self.go.setText(f"{act} {count(changes)}" if changes else "Rename")
        self.go.setEnabled(changes > 0)

    def apply(self) -> None:
        self.refresh_preview()
        plan = [r for r in self._plan if r.status == "ok"]
        if not plan:
            return
        copy = self.copy.isChecked() and self._dest_root() is not None
        s = self.main.settings
        s.rename_template = self.template.currentText()
        if self._dest_root():
            s.out_dir = str(self._dest_root())
        s.save()
        self.main.apply_renames(plan, copy, self.cleanup.isChecked(), self)

    def renamed(self, log: Path | None) -> None:
        self.last_log = log
        self.btn_undo.setEnabled(bool(log))
        self.refresh_preview()

    def _undo(self) -> None:
        if self.last_log:
            self.main.undo_renames(self.last_log, self)


# =========================================================================== loudness


class LoudnessPage(ToolPage):
    key = "loudness"
    title = "Loudness"
    kinds = {"audio"}

    def __init__(self, main):
        super().__init__(main)
        s = main.settings
        self.sub.setText("Measures how loud each track is (EBU R128) and writes ReplayGain tags, so players keep "
                         "the volume even. The audio itself never changes.")
        self.album_mode = SegmentedControl([("By album tag", "tags"), ("By folder", "folder"),
                                            ("No album gain", "none")], s.rg_album_mode)
        self.peak = SegmentedControl([("Sample peak", "sample"), ("True peak", "true")], s.rg_peak)
        self.write = Switch("Write ReplayGain tags", s.rg_write)
        opts = QHBoxLayout()
        opts.setSpacing(20)
        opts.addLayout(vbox(label("Albums", "faint"), self.album_mode, spacing=6))
        opts.addLayout(vbox(label("Peak", "faint"), self.peak, spacing=6))
        opts.addLayout(vbox(QLabel(""), self.write, spacing=6))
        opts.addStretch(1)
        self.col.addLayout(opts)
        self.table = styled_tree(["File", "Loudness", "Track gain", "Peak", "Album", "Album gain"])
        for c in (1, 2, 3, 5):
            self.table.headerItem().setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        self.table.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.header().setStretchLastSection(False)
        for c, w in ((1, 110), (2, 100), (3, 80), (4, 240), (5, 100)):
            self.table.setColumnWidth(c, w)
        self.col.addWidget(self.table, 1)
        self.note = label("", "muted", wrap=True)
        self.btn_clear = button("Remove ReplayGain tags")
        self.btn_clear.clicked.connect(lambda: main.clear_replaygain(self.scope))
        self.go = button("Measure loudness", "primary")
        self.go.clicked.connect(self.start)
        self.col.addLayout(hbox(self.note, self.btn_clear, self.go, spacing=10))
        self.note.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def scope_word(self) -> str:
        return "track"

    def scope_changed(self) -> None:
        n = len(self.scope)
        self.go.setText(f"Measure {count(n, 'track')}" if n else "Measure loudness")
        self.go.setEnabled(bool(n))
        self.btn_clear.setEnabled(any(i.taggable for i in self.scope))
        self.show_existing()

    def options(self):
        from .. import loudness as L
        s = self.main.settings
        s.rg_album_mode, s.rg_peak, s.rg_write = self.album_mode.value(), self.peak.value(), self.write.isChecked()
        return L.LoudnessOptions(album_mode=s.rg_album_mode, peak=s.rg_peak, write=s.rg_write,
                                 id3_version=s.id3_version)

    def start(self) -> None:
        self.main.measure_loudness(self.scope, title=self.scope_title, opts=self.options(), to_page=False)

    def show_existing(self) -> None:
        """Gains already stored in the files' tags (before anything is measured)."""
        self.table.clear()
        for it in self.scope[:2000]:
            lufs = it.extra.get("lufs")
            from .model import track_gain_db
            g = track_gain_db(it)
            ag = it.tags.first("replaygain_album_gain") if it.tags else ""
            row = QTreeWidgetItem(self.table, [it.path.name, (f"{lufs:.1f} LUFS".replace("-", "\u2212")
                                                              if lufs is not None else ""),
                                               db(g, 2), it.tags.first("replaygain_track_peak") if it.tags else "",
                                               it.tag("album"), ag.replace("-", "−")])
            for c in (1, 2, 3, 5):
                row.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        have = sum(1 for i in self.scope if i.tags and (i.tags.first("replaygain_track_gain")
                                                        or i.tags.first("r128_track_gain")))
        n = len(self.scope)
        self.note.setText(f"{have} of {count(n, 'track')} already have ReplayGain tags." if n else "")

    def show_results(self, results) -> None:
        self.table.clear()
        for r in results:
            row = QTreeWidgetItem(self.table, [
                r.path.name, f"{r.integrated:.1f} LUFS".replace("-", "−") if r.integrated is not None else "Silent",
                db(r.track_gain, 2), f"{r.peak:.4f}" if r.peak is not None else "", r.album or "",
                db(r.album_gain, 2)])
            for c in (1, 2, 3, 5):
                row.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
            if r.error:
                row.setForeground(0, QColor(theme.AMBER_TEXT))
                row.setToolTip(0, r.error)
