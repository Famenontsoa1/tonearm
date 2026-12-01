"""The Tonearm mark: a record with the arm resting on it."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient

from . import theme


def paint_mark(p: QPainter, rect: QRectF, accent: str | None = None) -> None:
    """The small sidebar logo (28-unit grid from the design), scaled into rect."""
    accent = accent or theme.accent()
    s = rect.width() / 28.0
    p.save()
    p.translate(rect.topLeft())
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("#3A4246"), max(1.0, s)))
    p.setBrush(QColor("#0B0E10"))
    p.drawEllipse(QPointF(12 * s, 15 * s), 10 * s, 10 * s)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(accent))
    p.drawEllipse(QPointF(12 * s, 15 * s), 3.5 * s, 3.5 * s)
    pen = QPen(QColor("#D7DEE2"), 2 * s)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.drawLine(QPointF(24 * s, 3 * s), QPointF(15.5 * s, 17 * s))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#8A959B"))
    p.drawEllipse(QPointF(24 * s, 3.5 * s), 2.5 * s, 2.5 * s)
    p.restore()


def mark_pixmap(size: int = 28, scale: float = 2.0) -> QPixmap:
    pm = QPixmap(int(size * scale), int(size * scale))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    paint_mark(p, QRectF(0, 0, size * scale, size * scale))
    p.end()
    pm.setDevicePixelRatio(scale)
    return pm


def draw_icon(size: int, accent: str = theme.ACCENTS["teal"]) -> QPixmap:
    """Dock / window icon: the record on a graphite tile."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 512.0
    tile = QRectF(24 * s, 24 * s, 464 * s, 464 * s)
    g = QLinearGradient(tile.topLeft(), tile.bottomLeft())
    g.setColorAt(0, QColor("#232A2E"))
    g.setColorAt(1, QColor("#101416"))
    p.setPen(QPen(QColor("#3A4246"), max(1.0, 3 * s)))
    p.setBrush(g)
    p.drawRoundedRect(tile, 104 * s, 104 * s)
    c, r = QPointF(226 * s, 282 * s), 168 * s
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#07090A"))
    p.drawEllipse(c, r, r)
    if size >= 64:
        p.setPen(QPen(QColor("#1C2326"), max(1.0, 2 * s)))
        p.setBrush(Qt.NoBrush)
        for k in range(6):
            rr = r * (0.48 + k * 0.085)
            p.drawEllipse(c, rr, rr)
    p.setPen(Qt.NoPen)
    lab = QRadialGradient(c, 62 * s)
    lab.setColorAt(0, QColor(accent).lighter(135))
    lab.setColorAt(1, QColor(accent))
    p.setBrush(lab)
    p.drawEllipse(c, 60 * s, 60 * s)
    p.setBrush(QColor("#07090A"))
    p.drawEllipse(c, 8 * s, 8 * s)
    pivot, tip = QPointF(404 * s, 118 * s), QPointF(286 * s, 330 * s)
    pen = QPen(QColor("#D7DEE2"), 22 * s)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.drawLine(pivot, tip)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#D7DEE2"))
    p.save()
    p.translate(tip)
    p.rotate(-30)
    p.drawRoundedRect(QRectF(-22 * s, -14 * s, 44 * s, 52 * s), 8 * s, 8 * s)
    p.restore()
    p.setBrush(QColor("#8A959B"))
    p.drawEllipse(pivot, 38 * s, 38 * s)
    p.setBrush(QColor("#5F6B6B"))
    p.drawEllipse(pivot, 14 * s, 14 * s)
    p.end()
    return pm


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 32, 64, 128, 256, 512):
        icon.addPixmap(draw_icon(size))
    return icon
