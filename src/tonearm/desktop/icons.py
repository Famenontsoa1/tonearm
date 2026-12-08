"""Line icons (24×24 stroke SVGs), rendered crisply at any size with QtSvg."""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# {c} is replaced by the colour (for filled shapes)
PATHS = {
    "files": '<path d="M4 6h16M4 12h16M4 18h11"/>',
    "album": '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="12" cy="12" r="4"/>',
    "video": '<rect x="3" y="6" width="13" height="12" rx="2"/><path d="M16 10l5-3v10l-5-3"/>',
    "cue": '<path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/>',
    "alert": '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17h.01"/>',
    "convert": '<path d="M4 10a8 8 0 0 1 14-4l2 2M20 14a8 8 0 0 1-14 4l-2-2"/><path d="M20 4v4h-4M4 20v-4h4"/>',
    "tag": '<path d="M3 12V4h8l9 9-8 8z"/><circle cx="7.5" cy="8.5" r="1.5"/>',
    "scissors": '<circle cx="6" cy="7" r="3"/><circle cx="6" cy="17" r="3"/><path d="M8.5 8.5L20 19M8.5 15.5L20 5"/>',
    "pencil": '<path d="M4 20h4L19 9l-4-4L4 16z"/>',
    "gauge": '<path d="M5.1 19.8A9 9 0 1 1 18.9 19.8"/><path d="M12 14l4-4.5"/>',
    "bars": '<path d="M4 20V11M9 20V4M14 20v-8M19 20V8"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
    "sliders": '<path d="M4 7h10M18 7h2M4 17h4M12 17h8"/><circle cx="16" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="M8 12l3 3 5-6"/>',
    "tick": '<path d="M5 12l5 5 9-10"/>',
    "dots": '<circle cx="5" cy="12" r="1.8" fill="{c}" stroke="none"/><circle cx="12" cy="12" r="1.8" fill="{c}" stroke="none"/>'
            '<circle cx="19" cy="12" r="1.8" fill="{c}" stroke="none"/>',
    "back": '<path d="M15 5l-7 7 7 7"/>',
    "close": '<path d="M6 6l12 12M18 6L6 18"/>',
    "list": '<path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2" fill="{c}" stroke="none"/>',
    "chevron": '<path d="M6 9l6 6 6-6"/>',
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "image": '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="M21 16l-5-5-9 9"/>',
    "trash": '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
    "shield": '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/><path d="M8.5 12l2.5 2.5 4.5-5"/>',
    "panel": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
    "export": '<path d="M12 3v12M7 8l5-5 5 5"/><path d="M5 14v5a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-5"/>',
    "wave": '<path d="M3 12h2l2-6 3 12 3-9 2 5 2-2h4"/>',
    # playback
    "play": '<path d="M8 5.6v12.8a1 1 0 0 0 1.53.85l10.2-6.4a1 1 0 0 0 0-1.7L9.53 4.75A1 1 0 0 0 8 5.6z" '
            'fill="{c}" stroke="{c}" stroke-width="1"/>',
    "pause": '<rect x="6.5" y="5" width="3.8" height="14" rx="1.2" fill="{c}" stroke="none"/>'
             '<rect x="13.7" y="5" width="3.8" height="14" rx="1.2" fill="{c}" stroke="none"/>',
    "next": '<path d="M5.5 6.3v11.4a.9.9 0 0 0 1.4.75l8.3-5.7a.9.9 0 0 0 0-1.5L6.9 5.55a.9.9 0 0 0-1.4.75z" '
            'fill="{c}" stroke="none"/><path d="M18.5 5.5v13"/>',
    "prev": '<path d="M18.5 6.3v11.4a.9.9 0 0 1-1.4.75l-8.3-5.7a.9.9 0 0 1 0-1.5l8.3-5.7a.9.9 0 0 1 1.4.75z" '
            'fill="{c}" stroke="none"/><path d="M5.5 5.5v13"/>',
    "shuffle": '<path d="M3 7h3.5c4.5 0 6.5 10 11 10H21M3 17h3.5c1.7 0 3-1.4 4-3.2M13.5 10.2c1-1.8 2.3-3.2 4-3.2H21"/>'
               '<path d="M18.5 4.5L21 7l-2.5 2.5M18.5 14.5L21 17l-2.5 2.5"/>',
    "repeat": '<path d="M4 11.5V10a3.5 3.5 0 0 1 3.5-3.5H20"/><path d="M17 3.5l3 3-3 3"/>'
              '<path d="M20 12.5V14a3.5 3.5 0 0 1-3.5 3.5H4"/><path d="M7 20.5l-3-3 3-3"/>',
    "repeat1": '<path d="M4 11.5V10a3.5 3.5 0 0 1 3.5-3.5H20"/><path d="M17 3.5l3 3-3 3"/>'
               '<path d="M20 12.5V14a3.5 3.5 0 0 1-3.5 3.5H4"/><path d="M7 20.5l-3-3 3-3"/>'
               '<path d="M11 10.6l1.6-1.1v5" stroke-width="1.6"/>',
    "volume": '<path d="M4 9.5v5h3.4l4.6 4V5.5l-4.6 4z" fill="{c}" stroke="{c}" stroke-width="1"/>'
              '<path d="M15.5 9a4.2 4.2 0 0 1 0 6M18.2 6.3a8 8 0 0 1 0 11.4"/>',
    "mute": '<path d="M4 9.5v5h3.4l4.6 4V5.5l-4.6 4z" fill="{c}" stroke="{c}" stroke-width="1"/>'
            '<path d="M16 10l4.5 4.5M20.5 10L16 14.5"/>',
    "queue": '<path d="M4 6h13M4 11h13M4 16h6"/><path d="M14 14.2v6.1a.6.6 0 0 0 .9.5l4.7-3a.6.6 0 0 0 0-1l-4.7-3a.6.6 0 '
             '0 0-.9.4z" fill="{c}" stroke="none"/>',
    "speaker": '<rect x="5.5" y="3" width="13" height="18" rx="2.5"/><circle cx="12" cy="14" r="3.4"/>'
               '<path d="M12 7.2h.01"/>',
    "playing": '<path d="M5 18v-5M9.5 18V8M14 18v-7M18.5 18V5"/>',
}

_cache: dict[tuple, QPixmap] = {}


def svg_bytes(name: str, color: str, stroke: float = 1.8) -> bytes:
    body = PATHS[name].replace("{c}", color)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
            f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{body}</svg>').encode()


def pixmap(name: str, color: str, size: int = 18, stroke: float = 1.8, scale: float = 2.0) -> QPixmap:
    key = (name, color, size, stroke, scale)
    pm = _cache.get(key)
    if pm is None:
        px = int(size * scale)
        pm = QPixmap(px, px)
        pm.fill(Qt.transparent)
        r = QSvgRenderer(QByteArray(svg_bytes(name, color, stroke)))
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        r.render(p, QRectF(0, 0, px, px))
        p.end()
        pm.setDevicePixelRatio(scale)
        _cache[key] = pm
    return pm


def icon(name: str, color: str, size: int = 18, stroke: float = 1.8, active: str | None = None) -> QIcon:
    ic = QIcon()
    ic.addPixmap(pixmap(name, color, size, stroke), QIcon.Normal, QIcon.Off)
    ic.addPixmap(pixmap(name, active or color, size, stroke), QIcon.Normal, QIcon.On)
    ic.addPixmap(pixmap(name, "#5F6B6B", size, stroke), QIcon.Disabled, QIcon.Off)
    return ic


def paint(p: QPainter, name: str, color: str, rect: QRectF, stroke: float = 1.8) -> None:
    QSvgRenderer(QByteArray(svg_bytes(name, color, stroke))).render(p, rect)
