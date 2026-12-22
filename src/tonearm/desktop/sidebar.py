"""Left column: brand, search, library and tools navigation, recent albums, adding files."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
                               QScrollArea, QVBoxLayout, QWidget)

from . import brand, icons, theme
from .widgets import IconButton, NavButton, button, discard, label

LIBRARY_NAV = [("albums", "Albums", "album"), ("files", "All files", "files"), ("videos", "Videos", "video"),
               ("cues", "Cue sheets", "cue"), ("attention", "Needs attention", "alert")]
TOOLS_NAV = [("convert", "Convert", "convert"), ("tags", "Tags", "tag"), ("quality", "Quality check", "bars"),
             ("extract", "Extract and split", "scissors"), ("rename", "Rename", "pencil"),
             ("loudness", "Loudness", "gauge")]
SHEET_TOOLS = {"convert", "tags"}          # these open a sheet instead of a page


class RecentAlbum(QAbstractButton):
    HEIGHT = 42

    def __init__(self, album, covers, parent=None):
        super().__init__(parent)
        self.album, self.covers = album, covers
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(self.HEIGHT)
        self.setAccessibleName(f"{album.title} by {album.artist}")
        self.setToolTip(f"{album.title}\n{album.artist}")

    def sizeHint(self) -> QSize:
        return QSize(200, 42)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.underMouse() or self.hasFocus():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#1E2428"))
            p.drawRoundedRect(QRectF(self.rect()), 8, 8)
        cover = QRectF(10, 6, 30, 30)
        path = QPainterPath()
        path.addRoundedRect(cover, 4, 4)
        p.save()
        p.setClipPath(path)
        p.drawPixmap(cover.toRect(), self.covers.pixmap(self.album, 30))
        p.restore()
        x = 52
        w = self.width() - x - 8
        p.setFont(theme.font(14, 600))
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(x, 3, w, 20), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(p.font()).elidedText(self.album.title, Qt.ElideRight, w))
        p.setFont(theme.font(12, 400))
        p.setPen(QColor(theme.TEXT3))
        p.drawText(QRectF(x, 21, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(p.font()).elidedText(self.album.artist, Qt.ElideRight, w))
        p.end()

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)


class Sidebar(QFrame):
    navigate = Signal(str)
    search_changed = Signal(str)
    settings_clicked = Signal()
    add_files = Signal()
    add_folder = Signal()
    open_album = Signal(object)

    def __init__(self, covers, parent=None):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setFixedWidth(236)
        self.covers = covers
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 18, 12, 14)
        outer.setSpacing(14)

        # brand
        top = QHBoxLayout()
        top.setContentsMargins(8, 0, 0, 0)
        top.setSpacing(10)
        self.mark = QLabel()
        self.mark.setPixmap(brand.mark_pixmap(28))
        name = QLabel("Tonearm")
        name.setFont(theme.font(21, 800, display=True))
        self.btn_settings = IconButton("sliders", "Settings", 32, 18)
        self.btn_settings.clicked.connect(self.settings_clicked)
        top.addWidget(self.mark)
        top.addWidget(name)
        top.addStretch(1)
        top.addWidget(self.btn_settings)
        outer.addLayout(top)

        # search
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Search your files")
        self.search.setAccessibleName("Search your files")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", theme.TEXT2, 17), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self.search_changed)
        outer.addWidget(self.search)

        # navigation (scrolls on short windows)
        nav = QWidget()
        col = QVBoxLayout(nav)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(14)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, NavButton] = {}
        for title, entries in (("Library", LIBRARY_NAV), ("Tools", TOOLS_NAV)):
            sec = QVBoxLayout()
            sec.setSpacing(2)
            head = label(title, "faint")
            head.setContentsMargins(10, 0, 0, 4)
            sec.addWidget(head)
            for key, text, icon_name in entries:
                b = NavButton(text, icon_name)
                b.setFixedHeight(36)
                if key in SHEET_TOOLS:
                    b.setCheckable(False)
                else:
                    self.group.addButton(b)
                b.clicked.connect(lambda _=False, k=key: self.navigate.emit(k))
                self.buttons[key] = b
                sec.addWidget(b)
            col.addLayout(sec)
        self.recent_box = QVBoxLayout()
        self.recent_box.setSpacing(2)
        self.recent_head = label("Recent albums", "faint")
        self.recent_head.setContentsMargins(10, 0, 0, 4)
        self.recent_box.addWidget(self.recent_head)
        col.addLayout(self.recent_box)
        col.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(nav)
        outer.addWidget(scroll, 1)
        self.nav, self.scroll = nav, scroll
        self._recent_widgets: list[RecentAlbum] = []
        self.set_recent([])

        # adding
        self.btn_add = button("Add files or folders", icon_name="plus")
        self.btn_add.setFixedHeight(42)
        self.btn_add.setStyleSheet("border-radius: 21px;")
        menu = QMenu(self.btn_add)
        a1 = QAction("Add files…", menu)
        a2 = QAction("Add a folder…", menu)
        a1.triggered.connect(self.add_files)
        a2.triggered.connect(self.add_folder)
        menu.addAction(a1)
        menu.addAction(a2)
        self.add_menu = menu
        self.btn_add.clicked.connect(self._show_add_menu)
        outer.addWidget(self.btn_add)

    def _show_add_menu(self) -> None:
        pos = self.btn_add.mapToGlobal(QPoint(0, 0))
        pos.setY(pos.y() - self.add_menu.sizeHint().height() - 4)
        self.add_menu.exec(pos)

    def set_current(self, key: str | None) -> None:
        b = self.buttons.get(key or "")
        if b is not None and b.isCheckable():
            b.setChecked(True)
        else:
            self.group.setExclusive(False)
            for x in self.group.buttons():
                x.setChecked(False)
            self.group.setExclusive(True)

    def set_counts(self, counts: dict[str, int]) -> None:
        for key, n in counts.items():
            b = self.buttons.get(key)
            if b is not None:
                b.set_count(str(n) if n else "", "warn" if key == "attention" and n else "")

    def set_recent(self, albums: list) -> None:
        for w in self._recent_widgets:
            discard(w)
        self._recent_widgets = []
        for a in albums[:3]:
            w = RecentAlbum(a, self.covers)
            w.clicked.connect(lambda _=False, a=a: self.open_album.emit(a))
            self.recent_box.addWidget(w)
            self._recent_widgets.append(w)
        self._fit_recent()
        QTimer.singleShot(0, self._fit_recent)       # again once the layout has placed the new rows

    def _fit_recent(self) -> None:
        """Show only the recent albums that fit below the tools, and the heading only above at least one.

        On a short window they would sit under the fold, where the Mac's hidden scroll bars give no hint of
        them: the heading looked like it had nothing under it."""
        last = self.buttons[TOOLS_NAV[-1][0]]
        top = last.mapTo(self.nav, QPoint(0, last.height())).y() + 14      # 14: the spacing between sections
        room = self.scroll.viewport().height() - top - self.recent_head.sizeHint().height()
        row = RecentAlbum.HEIGHT + self.recent_box.spacing()
        fits = max(0, min(len(self._recent_widgets), (room + self.recent_box.spacing()) // row))
        for i, w in enumerate(self._recent_widgets):
            w.setVisible(i < fits)
        self.recent_head.setVisible(fits > 0)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self._fit_recent)

    def refresh_brand(self) -> None:
        self.mark.setPixmap(brand.mark_pixmap(28))
        for w in self._recent_widgets:
            w.update()
