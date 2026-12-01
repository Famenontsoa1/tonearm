"""Cover art for albums: decoded off the UI thread, generated artwork when there's none, header colours.

The albums themselves are built by tonearm.library."""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QBuffer, QIODevice, QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPixmap

from ..library import PALETTES, Album, Suggestion, _seed, group_albums, placeholder_colors, suggestions

__all__ = ["Album", "Suggestion", "group_albums", "suggestions", "placeholder_colors", "paint_placeholder",
           "band_color", "CoverCache"]


def paint_placeholder(p: QPainter, rect: QRectF, key) -> None:
    """Generated artwork for albums without a cover: a sun, a block and a horizon line."""
    seed = _seed(key)
    bg, fg, fg2 = PALETTES[seed % len(PALETTES)]
    variant = (seed >> 4) % 3
    w = rect.width() / 100.0
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(rect.topLeft())
    p.fillRect(QRectF(0, 0, rect.width(), rect.height()), QColor(bg))
    cx, cy, r = 30 + (seed >> 8) % 45, 25 + (seed >> 12) % 45, 14 + (seed >> 16) % 22
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(fg))
    p.drawEllipse(QPointF(cx * w, cy * w), r * w, r * w)
    rx, ry, rw, rh = ((10, 58, 30, 34), (54, 12, 34, 76), (8, 70, 84, 8))[variant]
    p.setBrush(QColor(fg2))
    p.drawRect(QRectF(rx * w, ry * w, rw * w, rh * w))
    c = QColor(fg)
    c.setAlphaF(0.6)
    p.setBrush(c)
    p.drawRect(QRectF(8 * w, (88 if variant == 2 else 84) * w, 84 * w, 2 * w))
    p.restore()


def band_color(img: QImage | None, key) -> QColor:
    """A dark tint of the cover's dominant colour, for the album header (white text stays readable)."""
    if img is None or img.isNull():
        base = QColor(placeholder_colors(key)[0])
        h, s, _, _ = base.getHsvF()
        out = QColor()
        out.setHsvF(max(h, 0.0), min(max(s, 0.2), 0.5), 0.24)
        return out
    small = img.scaled(16, 16, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    buckets: dict[int, list] = {}
    for y in range(small.height()):
        for x in range(small.width()):
            c = small.pixelColor(x, y)
            h, sat, val, _ = c.getHsvF()
            if val < 0.10 or sat < 0.14 or h < 0:
                continue
            b = int(h * 12) % 12
            e = buckets.setdefault(b, [0.0, 0.0, 0.0, 0.0])
            e[0] += 1
            e[1] += h
            e[2] += sat
            e[3] += val
    out = QColor()
    if not buckets:
        out.setHsvF(0.55, 0.08, 0.20)                  # a neutral graphite for grey covers
        return out
    n, hs, ss, _ = max(buckets.values(), key=lambda e: e[0])
    out.setHsvF(hs / n, min(max(ss / n, 0.22), 0.5), 0.24)
    return out


class CoverCache(QObject):
    """Decodes cover art off the UI thread; emits `ready` with the album key.

    Keeps the most recently used covers only (MAX_IMAGES decoded images, MAX_PIXMAPS drawn tiles), so scrolling
    through a big library doesn't keep every cover in memory; a cover that was let go is decoded again."""

    ready = Signal(object)
    SIZE = 360
    MAX_IMAGES = 150         # 360 px images, about 0.5 MB each
    MAX_PIXMAPS = 300        # grid tiles at 2x, about 0.35 MB each

    def __init__(self, parent=None):
        super().__init__(parent)
        self._images: OrderedDict[tuple, QImage | None] = OrderedDict()
        self._pending: set[tuple] = set()
        self._pix: OrderedDict[tuple, QPixmap] = OrderedDict()
        self._pool = ThreadPoolExecutor(max_workers=2)
        self.ready.connect(self._store)

    def _source(self, album: Album):
        if "source" in album.memo:
            return album.memo["source"]
        src = None
        pic = album.front_cover()
        if pic is not None:
            # The picture itself is read in the decoder thread (library items keep no image bytes).
            src = ("pic", pic, getattr(pic, "key", None) or pic.sha1)
        else:
            f = album.folder_image()
            if f is not None:
                try:
                    st = f.stat()
                    src = ("file", str(f), f"{f}:{st.st_size}:{int(st.st_mtime)}")
                except OSError:
                    src = None
        album.memo["source"] = src
        return src

    def cover_id(self, album: Album):
        src = self._source(album)
        return src[2] if src else None

    def image(self, album: Album) -> QImage | None:
        """The decoded cover, None while loading or when there is none (see has_cover)."""
        src = self._source(album)
        if src is None:
            return None
        cid = src[2]
        if cid in self._images:
            self._images.move_to_end(cid)
            return self._images[cid]
        if cid not in self._pending:
            self._pending.add(cid)
            self._pool.submit(self._decode, src)
        return None

    def _decode(self, src):
        # QImageReader decodes straight to the size kept here (JPEG decodes at 1/2, 1/4... size): about 3x faster
        # than decoding full size and scaling, and other threads keep running meanwhile. QImage.loadFromData held
        # the GIL for the whole decode, so the window stuttered while a screenful of covers came in.
        kind, payload, cid = src
        buf = None
        if kind == "file":
            reader = QImageReader(payload)
        else:
            buf = QBuffer()
            buf.setData(payload.data if kind == "pic" else payload)
            buf.open(QIODevice.ReadOnly)
            reader = QImageReader(buf)
        size = reader.size()
        if size.isValid() and (size.width() > self.SIZE or size.height() > self.SIZE):
            reader.setScaledSize(size.scaled(self.SIZE, self.SIZE, Qt.KeepAspectRatioByExpanding))
        img = reader.read()
        if not img.isNull():
            img = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self.ready.emit((cid, img if not img.isNull() else None))

    def _store(self, payload):
        cid, img = payload
        self._pending.discard(cid)
        self._images[cid] = img
        while len(self._images) > self.MAX_IMAGES:
            self._images.popitem(last=False)

    def pixmap(self, album: Album, size: int, dpr: float = 2.0) -> QPixmap:
        """Cover (or generated artwork) at size×size logical pixels."""
        cid = self.cover_id(album)
        img = self.image(album) if cid else None
        key = (cid if img is not None else ("gen", album.key), size, dpr)
        pm = self._pix.get(key)
        if pm is not None:
            self._pix.move_to_end(key)
            return pm
        px = int(size * dpr)
        pm = QPixmap(px, px)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        if img is not None:
            scaled = img.scaled(px, px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            p.drawImage(QPointF((px - scaled.width()) / 2, (px - scaled.height()) / 2), scaled)
        elif cid is not None:                       # still decoding: a quiet tile, not fake art
            p.fillRect(QRectF(0, 0, px, px), QColor("#22282C"))
        else:
            paint_placeholder(p, QRectF(0, 0, px, px), album.key)
        p.end()
        pm.setDevicePixelRatio(dpr)
        if img is not None or cid is None:
            self._pix[key] = pm
            while len(self._pix) > self.MAX_PIXMAPS:
                self._pix.popitem(last=False)
        return pm

    def band(self, album: Album) -> QColor:
        cid = self.cover_id(album)
        img = self.image(album) if cid else None
        return band_color(img, album.key)

    def forget(self) -> None:
        self._pix.clear()

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
