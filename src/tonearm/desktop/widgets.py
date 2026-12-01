"""Building blocks of the Tonearm interface."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QApplication, QButtonGroup, QFrame, QGraphicsDropShadowEffect,
                               QHBoxLayout, QLabel, QLayout, QPushButton, QScrollArea, QSizePolicy, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QVBoxLayout, QWidget)

from . import icons, theme

LEVEL_ROLE = Qt.UserRole + 1


# --------------------------------------------------------------------------- small helpers


def label(text: str = "", role: str | None = None, wrap: bool = False, selectable: bool = False) -> QLabel:
    lab = QLabel(text)
    if role:
        lab.setProperty("role", role)
    lab.setWordWrap(wrap)
    if selectable:
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lab


def panel(name: str = "panel") -> QFrame:
    f = QFrame()
    f.setObjectName(name)
    return f


def rule() -> QFrame:
    f = QFrame()
    f.setObjectName("rule")
    f.setFixedHeight(1)
    return f


def button(text: str, kind: str | None = None, icon_name: str | None = None, tone: str | None = None,
           icon_color: str | None = None) -> QPushButton:
    b = QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    if tone:
        b.setProperty("tone", tone)
    if icon_name:
        color = icon_color or (theme.ON_ACCENT if kind == "primary" else theme.BG if kind == "light" else theme.TEXT)
        b.setIcon(icons.icon(icon_name, color, 16, 2.0))
        b.setIconSize(QSize(16, 16))
    b.setCursor(Qt.PointingHandCursor)
    b.setFocusPolicy(Qt.TabFocus)              # a click doesn't leave a focus ring behind
    return b


def discard(w: QWidget | None) -> None:
    """Remove a widget right away (deleteLater alone leaves it on screen until the event loop runs)."""
    if w is None:
        return
    w.hide()
    w.setParent(None)
    w.deleteLater()


def clear_layout(lay) -> None:
    while lay.count():
        it = lay.takeAt(0)
        if it.widget() is not None:
            discard(it.widget())


def repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


def shadow(w: QWidget, blur: int = 36, dy: int = 14, alpha: int = 115) -> None:
    eff = QGraphicsDropShadowEffect(w)
    eff.setBlurRadius(blur)
    eff.setOffset(0, dy)
    eff.setColor(QColor(0, 0, 0, alpha))
    w.setGraphicsEffect(eff)


def paint_lamp(p: QPainter, center: QPointF, color: str, glow: bool = True, radius: float = 4.0) -> None:
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    if glow:
        p.setBrush(theme.qcolor(color, 0.22))
        p.drawEllipse(center, radius + 3, radius + 3)
    p.setBrush(QColor(color))
    p.drawEllipse(center, radius, radius)
    p.restore()


# --------------------------------------------------------------------------- buttons


class KeyFocus:
    """Remembers whether focus arrived from the keyboard, so focus rings show only then."""

    _kbd = False

    def focusInEvent(self, e):
        self._kbd = e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(e)
        self.update()

    def focusOutEvent(self, e):
        self._kbd = False
        super().focusOutEvent(e)
        self.update()

    def ring(self) -> bool:
        return self.hasFocus() and self._kbd


class IconButton(KeyFocus, QAbstractButton):
    """Round, borderless icon button with a hover disc."""

    def __init__(self, icon_name: str, tooltip: str, size: int = 40, icon_size: int = 18,
                 color: str = theme.TEXT2, filled: bool = False, parent=None):
        super().__init__(parent)
        self.icon_name, self._size, self._icon_size, self._color = icon_name, size, icon_size, color
        self.filled = filled
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.filled or (self.isEnabled() and (self.underMouse() or self.isDown() or self.isChecked())):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#2C3439" if self.filled and self.underMouse() else theme.RAISED2))
            p.drawEllipse(self.rect().adjusted(1, 1, -1, -1))
        if self.ring():
            p.setPen(QPen(QColor("#8FE6D6"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(self.rect().adjusted(2, 2, -2, -2))
        color = (theme.WHITE if self.underMouse() else self._color) if self.isEnabled() else theme.IDLE
        s = self._icon_size
        p.drawPixmap(QPoint((self.width() - s) // 2, (self.height() - s) // 2),
                     icons.pixmap(self.icon_name, color, s))
        p.end()

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)


class RoundAction(KeyFocus, QAbstractButton):
    """The big round accent button (the album's main action); `filled=False` draws a quieter outlined one."""

    def __init__(self, icon_name: str, tooltip: str, size: int = 56, parent=None, filled: bool = True):
        super().__init__(parent)
        self.icon_name = icon_name
        self.filled = filled
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)

    def set_icon(self, name: str, tooltip: str | None = None) -> None:
        self.icon_name = name
        if tooltip:
            self.setToolTip(tooltip)
            self.setAccessibleName(tooltip)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.underMouse() and self.isEnabled():
            r = r.adjusted(-0.5, -0.5, 0.5, 0.5)
        if self.filled:
            c = QColor(theme.accent() if self.isEnabled() else "#2C3439")
            if self.isDown():
                c = c.darker(112)
            elif self.underMouse():
                c = c.lighter(108)
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawEllipse(r)
            icon_color = theme.ON_ACCENT if self.isEnabled() else theme.IDLE
        else:
            p.setPen(QPen(QColor(theme.LINE2), 1.2))
            p.setBrush(QColor(theme.RAISED2) if self.underMouse() and self.isEnabled() else Qt.NoBrush)
            p.drawEllipse(r.adjusted(0.6, 0.6, -0.6, -0.6))
            icon_color = (theme.WHITE if self.underMouse() else theme.TEXT) if self.isEnabled() else theme.IDLE
        if self.ring():
            p.setPen(QPen(QColor(theme.WHITE if self.filled else "#8FE6D6"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(r.adjusted(3, 3, -3, -3))
        s = int(self.width() * (0.46 if self.filled else 0.4))
        p.drawPixmap(QPoint((self.width() - s) // 2, (self.height() - s) // 2),
                     icons.pixmap(self.icon_name, icon_color, s, 2.2))
        p.end()

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)


class NavButton(QPushButton):
    """Sidebar entry: icon, label and an optional count on the right."""

    def __init__(self, text: str, icon_name: str, count: str = "", count_tone: str = "", parent=None):
        super().__init__("  " + text, parent)
        self.setProperty("kind", "nav")
        self.setFocusPolicy(Qt.TabFocus)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setIcon(icons.icon(icon_name, "#C9D2D1", 18, 1.8, active=theme.WHITE))
        self.setIconSize(QSize(18, 18))
        self.count, self.count_tone = count, count_tone

    def set_count(self, count: str, tone: str = "") -> None:
        self.count, self.count_tone = count, tone
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.count:
            return
        p = QPainter(self)
        f = theme.font(12, 800 if self.count_tone == "warn" else 600)
        p.setFont(f)
        p.setPen(QColor(theme.AMBER if self.count_tone == "warn" else (theme.TEXT2 if self.isChecked() else theme.TEXT3)))
        p.drawText(self.rect().adjusted(0, 0, -10, 0), Qt.AlignVCenter | Qt.AlignRight, self.count)
        p.end()


class OptionButton(KeyFocus, QAbstractButton):
    """A radio-style choice with a title and a one-line description."""

    def __init__(self, title: str, description: str, parent=None):
        super().__init__(parent)
        self.title, self.description = title, description
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(f"{title}: {description}")
        self.setMinimumHeight(54)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(300, 54)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        a = theme.accent()
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        on = self.isChecked()
        p.setPen(QPen(QColor(a if on else ("#3A4246" if self.underMouse() else "#2A3135")), 1))
        p.setBrush(theme.qcolor(a, 0.10) if on else QColor(theme.RAISED))
        p.drawRoundedRect(r, 10, 10)
        cy = self.height() / 2
        p.setPen(QPen(QColor(a if on else theme.IDLE), 2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(23, cy), 8, 8)
        if on:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(a))
            p.drawEllipse(QPointF(23, cy), 4, 4)
        x = 46
        p.setPen(QColor(theme.TEXT if self.isEnabled() else theme.IDLE))
        p.setFont(theme.font(14, 800))
        p.drawText(QRectF(x, cy - 19, self.width() - x - 10, 20), Qt.AlignLeft | Qt.AlignVCenter, self.title)
        p.setPen(QColor(theme.TEXT2 if self.isEnabled() else theme.IDLE))
        p.setFont(theme.font(12, 400))
        fm = QFontMetrics(p.font())
        p.drawText(QRectF(x, cy + 1, self.width() - x - 10, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(self.description, Qt.ElideRight, self.width() - x - 10))
        if self.ring():
            p.setPen(QPen(QColor("#8FE6D6"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(2, 2, -2, -2), 8, 8)
        p.end()

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)


class Switch(KeyFocus, QAbstractButton):
    """On/off switch with its label."""

    def __init__(self, text: str, checked: bool = False, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(text)
        self.setMinimumHeight(40)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(theme.font(14, 700))
        return QSize(48 + fm.horizontalAdvance(self.text()) + 4, 40)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on = self.isChecked()
        cy = self.height() / 2
        track = QRectF(0, cy - 11, 38, 22)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.accent() if on else theme.LINE2))
        p.drawRoundedRect(track, 11, 11)
        p.setBrush(QColor(theme.WHITE))
        p.drawEllipse(QPointF(track.right() - 11 if on else track.left() + 11, cy), 8, 8)
        if self.ring():
            p.setPen(QPen(QColor("#8FE6D6"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(track.adjusted(-3, -3, 3, 3), 14, 14)
        p.setPen(QColor(theme.TEXT if self.isEnabled() else theme.IDLE))
        p.setFont(theme.font(14, 700))
        p.drawText(QRectF(48, 0, self.width() - 48, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text())
        p.end()


class SegmentedControl(QFrame):
    changed = Signal(object)

    def __init__(self, options: list[tuple[str, object]], value=None, parent=None):
        super().__init__(parent)
        self.setObjectName("segments")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.values = []
        for i, (text, v) in enumerate(options):
            b = QPushButton(text)
            b.setProperty("kind", "seg")
            b.setFocusPolicy(Qt.TabFocus)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.group.addButton(b, i)
            lay.addWidget(b, 1)
            self.values.append(v)
        self.set_value(value if value in self.values else self.values[0])
        self.group.idClicked.connect(lambda i: self.changed.emit(self.values[i]))

    def value(self):
        i = self.group.checkedId()
        return self.values[i] if i >= 0 else None

    def set_value(self, v) -> None:
        if v in self.values:
            self.group.button(self.values.index(v)).setChecked(True)


class ChipLabel(QWidget):
    """Rounded tag: outline, accent (with a tick), warn or neutral."""

    def __init__(self, text: str, tone: str = "outline", icon_name: str | None = None, parent=None):
        super().__init__(parent)
        self.text, self.tone, self.icon_name = text, tone, icon_name
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def set(self, text: str, tone: str | None = None) -> None:
        self.text = text
        if tone:
            self.tone = tone
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(theme.font(12, 700))
        return QSize(fm.horizontalAdvance(self.text) + 22 + (20 if self.icon_name else 0), 26)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        a = theme.accent()
        fg = {"outline": "#E3E9F3", "accent": a, "warn": theme.AMBER_TEXT, "neutral": "#C9D2D1"}[self.tone]
        if self.tone == "outline":
            p.setPen(QPen(QColor("#4A5872"), 1))
            p.setBrush(Qt.NoBrush)
        elif self.tone == "accent":
            p.setPen(Qt.NoPen)
            p.setBrush(theme.qcolor(a, 0.16))
        elif self.tone == "warn":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#3A2E1B"))
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#22282C"))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        x = 11
        if self.icon_name:
            p.drawPixmap(QPoint(x - 1, (self.height() - 14) // 2), icons.pixmap(self.icon_name, fg, 14, 2.2))
            x += 20
        p.setPen(QColor(fg))
        p.setFont(theme.font(12, 700))
        p.drawText(QRectF(x, 0, self.width() - x, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text)
        p.end()


class Lamp(QWidget):
    def __init__(self, level: str = "idle", parent=None):
        super().__init__(parent)
        self.level = level
        self.setFixedSize(14, 14)

    def set_level(self, level: str) -> None:
        self.level = level
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        paint_lamp(p, QPointF(7, 7), theme.level_color(self.level), self.level in ("ok", "busy", "warn"))
        p.end()


class SegmentMeter(QWidget):
    """Progress as a lit row of segments, like a receiver's level meter."""

    SEGMENTS = 32

    def __init__(self, parent=None):
        super().__init__(parent)
        self._value: float | None = None
        self._window: tuple[int, int] | None = None
        self.setMinimumSize(QSize(160, 10))
        self.setFixedHeight(10)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_value(self, value: float | None) -> None:
        self._value = None if value is None else max(0.0, min(1.0, value))
        pct = "" if self._value is None else f"{round(self._value * 100)} percent"
        self.setAccessibleDescription(pct)
        self.update()

    def set_window(self, start: int | None, length: int) -> None:
        """Light a moving group of segments while the length of the work is unknown."""
        self._window = None if start is None else (start, length)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        n, gap = self.SEGMENTS, 3.0
        w = (self.width() - gap * (n - 1)) / n
        if self._window is not None:
            a, length = self._window
            lit_set = set(range(a, a + length))
        else:
            lit = round((self._value or 0.0) * n) if self._value is not None else 0
            lit_set = set(range(lit))
        acc = QColor(theme.accent())
        for i in range(n):
            r = QRectF(i * (w + gap), 0, w, self.height())
            p.setPen(Qt.NoPen)
            if i in lit_set:
                glow = QColor(acc)
                glow.setAlpha(70)
                p.setBrush(glow)
                p.drawRoundedRect(r.adjusted(-1, -1, 1, 1), 2.5, 2.5)
                p.setBrush(acc)
            else:
                p.setBrush(QColor(theme.METER_OFF))
            p.drawRoundedRect(r, 2, 2)
        p.end()


# --------------------------------------------------------------------------- cover art


class CoverView(QWidget):
    """Square cover art with rounded corners (a real image or a generated one)."""

    def __init__(self, size: int = 184, radius: int = 6, with_shadow: bool = True, parent=None):
        super().__init__(parent)
        self._pm: QPixmap | None = None
        self.radius = radius
        self.setFixedSize(size, size)
        if with_shadow:
            shadow(self)

    def set_pixmap(self, pm: QPixmap | None) -> None:
        self._pm = pm
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), self.radius, self.radius)
        p.setClipPath(path)
        if self._pm and not self._pm.isNull():
            p.drawPixmap(self.rect(), self._pm)
        else:
            p.fillRect(self.rect(), QColor(theme.RAISED2))
        p.end()


# --------------------------------------------------------------------------- containers


class ClickCard(QFrame):
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self._hover = False

    def enterEvent(self, e):
        self.setStyleSheet(f"QFrame#card {{ background: {theme.RAISED2}; }}")
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.setStyleSheet("")
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(e)


class Shelf(QScrollArea):
    """A horizontally scrolling row of cards."""

    def __init__(self, height: int = 72, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.setFixedHeight(height + 14)
        inner = QWidget()
        self.row = QHBoxLayout(inner)
        self.row.setContentsMargins(0, 0, 0, 4)
        self.row.setSpacing(12)
        self.row.addStretch(1)
        self.setWidget(inner)

    def clear(self) -> None:
        while self.row.count() > 1:
            it = self.row.takeAt(0)
            if it.widget():
                discard(it.widget())

    def add(self, w: QWidget) -> None:
        self.row.insertWidget(self.row.count() - 1, w)


class FlowLayout(QLayout):
    """Lays children out left to right, wrapping to new lines (chips, button rows)."""

    def __init__(self, parent=None, hspacing: int = 8, vspacing: int = 8):
        super().__init__(parent)
        self._items = []
        self._h, self._v = hspacing, vspacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do(self, rect, test):
        x, y, line = rect.x(), rect.y(), 0
        for it in self._items:
            if it.widget() and not it.widget().isVisible() and not test:
                pass
            hint = it.sizeHint()
            nx = x + hint.width() + self._h
            if nx - self._h > rect.right() + 1 and line > 0:
                x, y = rect.x(), y + line + self._v
                nx, line = x + hint.width() + self._h, 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x, line = nx, max(line, hint.height())
        return y + line - rect.y()


class StatusDelegate(QStyledItemDelegate):
    """Status cell: indicator lamp + text."""

    def paint(self, painter: QPainter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""
        st = opt.widget.style() if opt.widget else QApplication.style()
        st.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        level = index.data(LEVEL_ROLE) or ""
        r = opt.rect
        x = r.left() + 10
        if level:
            paint_lamp(painter, QPointF(x + 4, r.center().y() + 0.5), theme.level_color(level),
                       level in ("ok", "busy", "warn"))
            x += 18
        painter.save()
        painter.setFont(theme.font(14, 600))
        painter.setPen(QColor(theme.TEXT if level not in ("idle", "") else theme.TEXT2))
        tr = QRect(x, r.top(), r.right() - x - 4, r.height())
        painter.drawText(tr, Qt.AlignVCenter | Qt.AlignLeft,
                         painter.fontMetrics().elidedText(text, Qt.ElideRight, tr.width()))
        painter.restore()


class EmptyState(QWidget):
    def __init__(self, title: str, text: str, action: QPushButton | None = None, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 48, 0, 48)
        lay.setSpacing(10)
        self.t = t = label(title)
        t.setFont(theme.font(28, 800, display=True))
        t.setAlignment(Qt.AlignCenter)
        self.s = s = label(text, "muted", wrap=True)
        s.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        s.setFixedWidth(460)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(s)
        row.addStretch(1)
        lay.addWidget(t)
        lay.addLayout(row)
        if action:
            lay.addSpacing(8)
            lay.addWidget(action, 0, Qt.AlignHCenter)
        lay.addStretch(1)

    def set_text(self, title: str, text: str) -> None:
        self.t.setText(title)
        self.s.setText(text)


class ElideLabel(QLabel):
    """One line of text, elided with … when it doesn't fit (full text in the tooltip)."""

    def __init__(self, text: str = "", role: str | None = None, parent=None):
        super().__init__(text, parent)
        if role:
            self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(10)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text if len(text) > 30 else "")
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self.palette().color(self.foregroundRole()))
        r = self.contentsRect()
        p.drawText(r, int(self.alignment()) | Qt.AlignVCenter,
                   self.fontMetrics().elidedText(self.text(), Qt.ElideRight, r.width()))
        p.end()


class FitTitle(QWidget):
    """A display title that shrinks (down to a minimum size) to stay on one line, then elides."""

    def __init__(self, max_px: int = 74, min_px: int = 34, color: str = theme.WHITE, parent=None):
        super().__init__(parent)
        self._text = ""
        self.max_px, self.min_px, self.color = max_px, min_px, color
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(int(max_px * 1.08))

    def setText(self, text: str) -> None:
        self._text = text
        self.setAccessibleName(text)
        self.setToolTip(text)
        self.update()

    def text(self) -> str:
        return self._text

    def _font(self):
        w = max(50, self.width())
        px = self.max_px
        while px > self.min_px:
            if QFontMetrics(theme.font(px, 800, display=True)).horizontalAdvance(self._text) <= w:
                break
            px -= 2
        return theme.font(px, 800, display=True)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        f = self._font()
        p.setFont(f)
        p.setPen(QColor(self.color))
        fm = QFontMetrics(f)
        text = fm.elidedText(self._text, Qt.ElideRight, self.width())
        p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignBottom, text)
        p.end()


class FolderField(QWidget):
    """Shows a chosen folder in readable form with a Choose… button."""

    changed = Signal(str)

    def __init__(self, path: str = "", placeholder: str = "No folder chosen", title: str = "Choose a folder",
                 parent=None):
        super().__init__(parent)
        self._path = path
        self._title = title
        self._placeholder = placeholder
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.label = ElideLabel("", "small")
        self.button = button("Choose…")
        self.button.setFixedHeight(34)
        self.button.setStyleSheet("min-height: 34px; border-radius: 17px;")
        lay.addWidget(self.label, 1)
        lay.addWidget(self.button)
        self.button.clicked.connect(self.choose)
        self._show()

    @staticmethod
    def pretty(path: str) -> str:
        from pathlib import Path
        if not path:
            return ""
        p = Path(path).expanduser()
        try:
            rel = p.relative_to(Path.home())
            parts = rel.parts
        except ValueError:
            parts = p.parts[1:] if p.is_absolute() else p.parts
        if len(parts) > 4:
            parts = ("…",) + tuple(parts[-3:])
        return " / ".join(parts) if parts else str(p)

    def _show(self):
        self.label.setText(self.pretty(self._path) if self._path else self._placeholder)
        self.label.setToolTip(self._path)

    def path(self) -> str:
        return self._path

    def set_path(self, path: str) -> None:
        self._path = path or ""
        self._show()
        self.changed.emit(self._path)

    def choose(self) -> None:
        from pathlib import Path
        from PySide6.QtWidgets import QFileDialog
        d = QFileDialog.getExistingDirectory(self.window(), self._title, self._path or str(Path.home() / "Music"))
        if d:
            self.set_path(d)


def vbox(*widgets, spacing: int = 8, margins=(0, 0, 0, 0)) -> QVBoxLayout:
    lay = QVBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for w in widgets:
        if isinstance(w, int):
            lay.addSpacing(w)
        elif isinstance(w, QLayout):
            lay.addLayout(w)
        elif w is None:
            lay.addStretch(1)
        else:
            lay.addWidget(w)
    return lay


def hbox(*widgets, spacing: int = 8, margins=(0, 0, 0, 0)) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for w in widgets:
        if isinstance(w, int):
            lay.addSpacing(w)
        elif isinstance(w, QLayout):
            lay.addLayout(w)
        elif w is None:
            lay.addStretch(1)
        else:
            lay.addWidget(w)
    return lay


def count(n: int, word: str = "file", plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"
