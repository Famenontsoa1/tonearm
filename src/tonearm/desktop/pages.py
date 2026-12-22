"""Browsing: the album grid, an album's own page, and flat file lists."""

from __future__ import annotations

import math

from PySide6.QtCore import (QAbstractListModel, QItemSelectionModel, QModelIndex, QPoint, QPointF, QRect, QRectF,
                            QSize, Qt, QTimer, Signal)
from PySide6.QtGui import QAction, QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
                               QLabel, QListView, QMenu, QPushButton, QScrollArea, QSizePolicy, QStyle,
                               QStyledItemDelegate, QTableView, QVBoxLayout, QWidget)

from .. import formats
from ..library import expand_sacd, is_sacd_item
from . import icons, theme
from .albums import Album
from .model import (ITEM_ROLE, FileFilterProxy, FileItem, db, needs_attention, quality_kind, short_quality,
                    track_gain_db)
from .widgets import (ChipLabel, ClickCard, CoverView, ElideLabel, EmptyState, FitTitle, FlowLayout, IconButton,
                      RoundAction, Shelf, StatusDelegate, button, clear_layout, count, label, paint_lamp)

ALBUM_ROLE = Qt.UserRole + 10


def add_play_actions(menu: QMenu, main, items) -> None:
    """Play, Play next and Add to queue for these files."""
    menu.addAction("Play", lambda: main.playback.play(items))
    menu.addAction("Play next", lambda: main.playback.play_next(items))
    menu.addAction("Add to queue", lambda: main.playback.add(items))


def _elide(p: QPainter, text: str, width: float) -> str:
    return QFontMetrics(p.font()).elidedText(text, Qt.ElideRight, int(max(0, width)))


class PageScroll(QScrollArea):
    """Transparent page scroller (the page paints its own rounded panel)."""

    def __init__(self, content: QWidget, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)
        self.setWidget(content)


class Page(QWidget):
    """Base for the pages in the main column: a rounded graphite panel."""

    key = ""

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setAttribute(Qt.WA_StyledBackground, False)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.PANEL))
        p.drawRoundedRect(QRectF(self.rect()), 12, 12)
        p.end()

    # -- what actions apply to
    def selected_items(self) -> list[FileItem]:
        return []

    def context_items(self) -> list[FileItem]:
        return []

    def context_title(self) -> str:
        return ""

    def on_show(self) -> None:
        pass


# =========================================================================== album grid


class AlbumModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.albums: list[Album] = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.albums)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        a = self.albums[index.row()]
        if role == Qt.DisplayRole:
            return f"{a.title}, {a.artist}"
        if role == ALBUM_ROLE:
            return a
        if role == Qt.ToolTipRole:
            return f"{a.title}\n{a.artist}\n{a.summary()}"
        return None

    def set_albums(self, albums: list[Album]) -> None:
        self.beginResetModel()
        self.albums = list(albums)
        self.endResetModel()


BADGE_TONES = {"hires": None, "lossless": ("#56626A", "#D5DCDB"), "mixed": ("#56626A", "#D5DCDB"),
               "lossy": ("#7A5B2C", "#F0B45A"), "": ("#3A4246", "#A3AEAD")}


class AlbumDelegate(QStyledItemDelegate):
    HGAP, VGAP = 16, 18

    def __init__(self, view, covers):
        super().__init__(view)
        self.view, self.covers = view, covers

    def sizeHint(self, option, index):
        return self.view.gridSize()

    def card_rect(self, cell: QRect) -> QRectF:
        return QRectF(cell.x(), cell.y(), cell.width() - self.HGAP, cell.height() - self.VGAP)

    def cover_rect(self, cell: QRect) -> QRectF:
        c = self.card_rect(cell)
        side = c.width() - 20
        return QRectF(c.x() + 10, c.y() + 10, side, side)

    def button_rect(self, cell: QRect) -> QRectF:
        cv = self.cover_rect(cell)
        return QRectF(cv.right() - 52, cv.bottom() - 52, 44, 44)

    def paint(self, p: QPainter, option, index):
        a: Album = index.data(ALBUM_ROLE)
        if a is None:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        hover = bool(option.state & QStyle.State_MouseOver)
        selected = bool(option.state & QStyle.State_Selected)
        card = self.card_rect(option.rect)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.RAISED2 if hover or selected else "#1B2024"))
        p.drawRoundedRect(card, 10, 10)
        if selected:
            p.setPen(QPen(QColor(theme.accent()), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(card.adjusted(1, 1, -1, -1), 9, 9)
        cv = self.cover_rect(option.rect)
        path = QPainterPath()
        path.addRoundedRect(cv, 6, 6)
        p.save()
        p.setClipPath(path)
        p.drawPixmap(cv.toRect(), self.covers.pixmap(a, int(cv.width())))
        p.restore()
        if any(needs_attention(i) for i in a.items):
            c = QPointF(cv.right() - 10, cv.top() + 10)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawEllipse(c, 8, 8)
            p.setBrush(QColor(theme.AMBER))
            p.drawEllipse(c, 5, 5)
        if selected:
            c = QPointF(cv.left() + 16, cv.top() + 16)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.accent()))
            p.drawEllipse(c, 11, 11)
            p.drawPixmap(QPointF(c.x() - 8, c.y() - 8).toPoint(), icons.pixmap("tick", theme.ON_ACCENT, 16, 2.6))
        if hover and not selected:
            b = self.button_rect(option.rect)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 110))
            p.drawEllipse(b.adjusted(-2, 2, 2, 6))
            down = getattr(self.view, "_press_on_button", False)
            col = QColor(theme.accent())
            p.setBrush(col.darker(112) if down else col)
            p.drawEllipse(b)
            p.drawPixmap(QPointF(b.center().x() - 10, b.center().y() - 10).toPoint(),
                         icons.pixmap("play", theme.ON_ACCENT, 20, 2.4))
        # text
        x, w = card.x() + 10, card.width() - 20
        y = cv.bottom() + 8
        p.setPen(QColor(theme.TEXT))
        p.setFont(theme.font(14, 700))
        p.drawText(QRectF(x, y, w, 20), Qt.AlignLeft | Qt.AlignVCenter, _elide(p, a.title, w))
        y += 26
        badge = a.badge()
        bx = x
        if badge:
            tone = BADGE_TONES.get(a.quality) or (theme.accent(), theme.accent())
            p.setFont(theme.font(11, 800))
            bw = QFontMetrics(p.font()).horizontalAdvance(badge) + 12
            br = QRectF(x, y, bw, 18)
            p.setPen(QPen(QColor(tone[0]), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(br.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
            p.setPen(QColor(tone[1]))
            p.drawText(br, Qt.AlignCenter, badge)
            bx = br.right() + 6
        p.setFont(theme.font(12))
        p.setPen(QColor(theme.TEXT2))
        p.drawText(QRectF(bx, y, x + w - bx, 18), Qt.AlignLeft | Qt.AlignVCenter, _elide(p, a.artist, x + w - bx))
        if option.state & QStyle.State_HasFocus and self.view.hasFocus() and self.view.property("kbd"):
            p.setPen(QPen(QColor("#8FE6D6"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(card.adjusted(-1, -1, 1, 1), 11, 11)
        p.restore()


class AlbumGrid(QListView):
    open_album = Signal(object)
    play_album = Signal(object)
    selection_changed = Signal()
    MIN_CARD = 150

    def __init__(self, covers, parent=None):
        super().__init__(parent)
        self.model_ = AlbumModel(self)
        self.setModel(self.model_)
        self.delegate = AlbumDelegate(self, covers)
        self.setItemDelegate(self.delegate)
        self.setViewMode(QListView.IconMode)
        self.setMovement(QListView.Static)
        self.setResizeMode(QListView.Adjust)
        self.setWrapping(True)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover)
        self.setDragEnabled(False)
        self.setAcceptDrops(False)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._press = None               # the card a plain click started on: this view handles that gesture
        self._press_on_button = False
        self.selectionModel().selectionChanged.connect(lambda *_: self.selection_changed.emit())
        covers.ready.connect(lambda *_: self.viewport().update())
        self.relayout()

    def set_albums(self, albums: list[Album]) -> None:
        keep = {a.key for a in self.selected_albums()}
        self.model_.set_albums(albums)
        for row, a in enumerate(albums):
            if a.key in keep:
                self.selectionModel().select(self.model_.index(row), QItemSelectionModel.Select)
        self.relayout()

    def selected_albums(self) -> list[Album]:
        rows = sorted(i.row() for i in self.selectionModel().selectedIndexes())
        return [self.model_.albums[r] for r in rows if r < len(self.model_.albums)]

    def relayout(self) -> None:
        width = max(200, self.width())
        hg, vg = AlbumDelegate.HGAP, AlbumDelegate.VGAP
        cols = max(1, (width + hg) // (self.MIN_CARD + hg))
        cell_w = (width - 2) // cols                # QListView wraps a row that fills the width exactly
        card_w = cell_w - hg
        cell_h = card_w - 20 + 74 + vg
        self.setGridSize(QSize(cell_w, cell_h))
        rows = math.ceil(len(self.model_.albums) / cols) if self.model_.albums else 0
        self.setFixedHeight(max(1, rows * cell_h))
        self.doItemsLayout()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self.relayout)

    def _on_button(self, pos: QPoint) -> QModelIndex | None:
        idx = self.indexAt(pos)
        if idx.isValid() and self.delegate.button_rect(self.visualRect(idx)).contains(QPointF(pos)):
            return idx
        return None

    def mousePressEvent(self, e):
        self.setProperty("kbd", False)
        idx = self.indexAt(e.position().toPoint())
        self._press = None
        self._press_on_button = False
        mods = e.modifiers() & (Qt.ControlModifier | Qt.MetaModifier | Qt.ShiftModifier)
        if e.button() == Qt.LeftButton and not mods and idx.isValid():
            self._press = idx
            self._press_on_button = self._on_button(e.position().toPoint()) is not None
            self.setFocus(Qt.MouseFocusReason)
            self.selectionModel().setCurrentIndex(idx, QItemSelectionModel.NoUpdate)
            self.viewport().update()
            return                       # a plain click opens; it doesn't select
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        # Qt never saw a plain press on a card, so letting it see the moves would start a box selection
        # from a stale corner (the view's top left) that no release ever ends: the box then follows the
        # pointer and selects albums. Moving during a click on a card does nothing; hover needs no moves.
        if self._press is not None:
            if not e.buttons() & Qt.LeftButton:
                self._press = None
                self._press_on_button = False
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        pos = e.position().toPoint()
        press, self._press = self._press, None
        on_button, self._press_on_button = self._press_on_button, False
        if press is None:
            super().mouseReleaseEvent(e)
            return
        self.viewport().update()
        if e.button() == Qt.LeftButton and self.indexAt(pos) == press:
            a = self.model_.albums[press.row()]
            if on_button and self._on_button(pos) is not None:
                self.play_album.emit(a)
            else:
                self.open_album.emit(a)

    def keyPressEvent(self, e):
        self.setProperty("kbd", True)
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and self.currentIndex().isValid():
            self.open_album.emit(self.model_.albums[self.currentIndex().row()])
            return
        if e.key() == Qt.Key_Escape:
            self.clearSelection()
            return
        super().keyPressEvent(e)


# -- "Worth a look" cards

def _suggestion_icon(key: str) -> tuple[str, str, str]:
    return {"fake": ("bars", "#3A2E1B", theme.AMBER), "damaged": ("alert", "#3A2E1B", theme.AMBER),
            "unreadable": ("alert", "#3A2E1B", theme.AMBER), "nocover": ("image", theme.RAISED2, "#C9D2D1"),
            "noreplaygain": ("gauge", theme.RAISED2, "#C9D2D1"),
            "split": ("scissors", theme.RAISED2, "#C9D2D1")}.get(key, ("alert", theme.RAISED2, "#C9D2D1"))


class SuggestionCard(ClickCard):
    def __init__(self, sug, parent=None):
        super().__init__(parent)
        self.sug = sug
        self.setFixedSize(300, 64)
        self.setAccessibleName(f"{sug.title}. {sug.text}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(14)
        icon = QLabel()
        icon.setFixedSize(40, 40)
        name, bg, fg = _suggestion_icon(sug.key)
        icon.setStyleSheet(f"background: {bg}; border-radius: 8px;")
        icon.setPixmap(icons.pixmap(name, fg, 22, 2.2))
        icon.setAlignment(Qt.AlignCenter)
        words = QVBoxLayout()
        words.setSpacing(0)
        t = ElideLabel(sug.title)
        t.setFont(theme.font(14, 700))
        s = ElideLabel(sug.text, "small")
        words.addWidget(t)
        words.addWidget(s)
        lay.addWidget(icon)
        lay.addLayout(words, 1)


class LibraryPage(Page):
    key = "albums"
    FILTERS = [("all", "All"), ("hires", "Hi-Res"), ("lossless", "Lossless"), ("lossy", "Lossy"),
               ("attention", "Needs attention")]
    SORTS = [("recent", "Recently added"), ("title", "Album title"), ("artist", "Artist"), ("year", "Year"),
             ("quality", "Quality")]

    def __init__(self, main):
        super().__init__(main)
        self.albums: list[Album] = []
        self.query = ""
        self.filter = "all"
        self.special = None                 # a "worth a look" filter: Suggestion
        self.sort = main.settings.album_sort if main.settings.album_sort in dict(self.SORTS) else "recent"

        content = QWidget()
        col = QVBoxLayout(content)
        col.setContentsMargins(32, 24, 32, 24)
        col.setSpacing(22)

        self.head = QGridLayout()
        self.head.setHorizontalSpacing(16)
        self.head.setVerticalSpacing(12)
        tb = QVBoxLayout()
        tb.setContentsMargins(0, 0, 0, 0)
        tb.setSpacing(6)
        self.h1 = label("Albums", "h1")
        self.sub = label("", "muted")
        tb.addWidget(self.h1)
        tb.addWidget(self.sub)
        self.title_block = QWidget()
        self.title_block.setLayout(tb)
        chips = QHBoxLayout()
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(8)
        self.chip_group = QButtonGroup(self)
        self.chips: dict[str, QPushButton] = {}
        for key, text in self.FILTERS:
            b = button(text, "chip", tone="warn" if key == "attention" else None)
            b.setCheckable(True)
            self.chip_group.addButton(b)
            self.chips[key] = b
            chips.addWidget(b)
            b.clicked.connect(lambda _=False, k=key: self.set_filter(k))
        self.chips["all"].setChecked(True)
        self.special_chip = button("", "chip", icon_name="close", icon_color=theme.BG)
        self.special_chip.setLayoutDirection(Qt.RightToLeft)
        self.special_chip.setCheckable(True)
        self.special_chip.setChecked(True)
        self.special_chip.setVisible(False)
        self.special_chip.clicked.connect(lambda: self.set_special(None))
        chips.addWidget(self.special_chip)
        sep = QFrame()
        sep.setFixedSize(1, 22)
        sep.setStyleSheet("background: #2F363B;")
        chips.addSpacing(4)
        chips.addWidget(sep)
        chips.addSpacing(4)
        self.sort_btn = button(dict(self.SORTS)[self.sort], "ghost", icon_name="chevron", icon_color="#C9D2D1")
        self.sort_btn.setLayoutDirection(Qt.RightToLeft)
        self.sort_btn.setStyleSheet("color: #C9D2D1; border-radius: 8px; min-height: 34px; padding: 0 12px;")
        menu = QMenu(self.sort_btn)
        for key, text in self.SORTS:
            act = QAction(text, menu)
            act.triggered.connect(lambda _=False, k=key: self.set_sort(k))
            menu.addAction(act)
        self.sort_btn.setMenu(menu)
        chips.addWidget(self.sort_btn)
        self.chip_block = QWidget()
        self.chip_block.setLayout(chips)
        self._place_head(wide=True)
        col.addLayout(self.head)

        self.look_box = QVBoxLayout()

        self.look_box.setContentsMargins(0, 0, 0, 0)
        self.look_box.setSpacing(10)
        self.look_title = label("Worth a look", "h3")
        self.shelf = Shelf(64)
        self.look_box.addWidget(self.look_title)
        self.look_box.addWidget(self.shelf)
        self.look_widget = QWidget()
        self.look_widget.setLayout(self.look_box)
        col.addWidget(self.look_widget)

        self.grid = AlbumGrid(main.covers)
        self.grid.open_album.connect(main.open_album)
        self.grid.play_album.connect(lambda a: main.playback.play(a.items))
        self.grid.selection_changed.connect(main.context_changed)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._grid_menu)
        col.addWidget(self.grid)
        add = button("Add files or folders", "primary", icon_name="plus")
        add.clicked.connect(main.add_dialog)
        self.empty = EmptyState("Your albums will show up here",
                                "Add files or folders, or drop them anywhere in this window. Tonearm never changes "
                                "your originals: new files go next to them or into a folder you pick.", add)
        self.nomatch = EmptyState("No albums match", "Try another filter or clear the search.")
        col.addWidget(self.empty)
        col.addWidget(self.nomatch)
        col.addStretch(1)
        self.scroll = PageScroll(content)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.scroll)

    def _place_head(self, wide: bool) -> None:
        self.head.removeWidget(self.title_block)
        self.head.removeWidget(self.chip_block)
        self.head.addWidget(self.title_block, 0, 0, Qt.AlignLeft | Qt.AlignBottom)
        if wide:
            self.head.addWidget(self.chip_block, 0, 1, Qt.AlignRight | Qt.AlignBottom)
        else:
            self.head.addWidget(self.chip_block, 1, 0, Qt.AlignLeft)
        self._wide = wide

    def resizeEvent(self, e):
        super().resizeEvent(e)
        wide = self.width() > 1020
        if wide != getattr(self, "_wide", True):
            self._place_head(wide)

    # -- state
    def set_filter(self, key: str) -> None:
        self.filter = key
        self.chips[key].setChecked(True)
        self.refresh()
        self.main.context_changed()

    def set_special(self, sug) -> None:
        self.special = sug
        self.special_chip.setVisible(sug is not None)
        if sug is not None:
            self.special_chip.setText({"nocover": "No cover art", "noreplaygain": "No ReplayGain",
                                       "split": "Single-file albums"}.get(sug.key, sug.title))
            self.special_chip.setChecked(True)
            self.chip_group.setExclusive(False)
            for b in self.chips.values():
                b.setChecked(False)
            self.chip_group.setExclusive(True)
            self.filter = "all"
        else:
            self.chips[self.filter].setChecked(True)
        self.refresh()
        self.main.context_changed()

    def set_sort(self, key: str) -> None:
        self.sort = key
        self.sort_btn.setText(dict(self.SORTS)[key])
        self.main.settings.album_sort = key
        self.refresh()

    def set_query(self, q: str) -> None:
        self.query = q.strip().lower()
        self.refresh()

    def set_albums(self, albums: list[Album]) -> None:
        self.albums = [a for a in albums]
        if self.special is not None:
            keys = {a.key for a in self.special.albums}
            self.special.albums = [a for a in albums if a.key in keys]
        self.refresh()

    def visible_albums(self) -> list[Album]:
        out = self.albums
        if self.special is not None:
            keys = {a.key for a in self.special.albums}
            out = [a for a in out if a.key in keys]
        f = self.filter
        if f == "hires":
            out = [a for a in out if a.quality == "hires"]
        elif f == "lossless":
            out = [a for a in out if a.quality in ("hires", "lossless")]
        elif f == "lossy":
            out = [a for a in out if a.quality in ("lossy", "mixed")]
        elif f == "attention":
            out = [a for a in out if any(needs_attention(i) for i in a.items)]
        if self.query:
            words = self.query.split()
            out = [a for a in out if all(w in a.search_text() for w in words)]
        rank = {"hires": 0, "lossless": 1, "mixed": 2, "lossy": 3, "": 4}
        keyf = {"recent": lambda a: -a.order, "title": lambda a: a.title.lower(),
                "artist": lambda a: (a.artist.lower(), a.year, a.title.lower()),
                "year": lambda a: (-(int(a.year) if a.year else 0), a.title.lower()),
                "quality": lambda a: (rank.get(a.quality, 4), a.title.lower())}[self.sort]
        return sorted(out, key=keyf)

    def refresh(self) -> None:
        vis = self.visible_albums()
        self.grid.set_albums(vis)
        files = len(self.main.model.items)
        size = sum(i.size for i in self.main.model.items)
        n = len(self.albums)
        if not files:
            self.sub.setText("Nothing added yet")
        else:
            parts = [count(n, "album"), count(files)]
            if size:
                parts.append(formats.format_size(size))
            self.sub.setText(", ".join(parts))
        has = bool(self.albums)
        self.empty.setVisible(not files)
        self.nomatch.setVisible(bool(files) and not vis and has)
        self.grid.setVisible(bool(vis))
        self.chip_block.setVisible(has)

    def set_suggestions(self, sugs) -> None:
        self.shelf.clear()
        for s in sugs:
            card = SuggestionCard(s)
            card.clicked.connect(lambda s=s: self.main.open_suggestion(s))
            self.shelf.add(card)
        self.look_widget.setVisible(bool(sugs))

    def _grid_menu(self, pos) -> None:
        idx = self.grid.indexAt(pos)
        if not idx.isValid():
            return
        a = self.grid.model_.albums[idx.row()]
        sel = self.grid.selected_albums()
        albums = sel if a in sel else [a]
        items = [i for al in albums for i in al.items]
        m = QMenu(self)
        what = albums[0].title if len(albums) == 1 else count(len(albums), "album")
        m.addAction(f"Open {albums[0].title}" if len(albums) == 1 else "Open", lambda: self.main.open_album(a))
        m.addSeparator()
        add_play_actions(m, self.main, items)
        m.addSeparator()
        m.addAction("Convert…", lambda: self.main.open_convert(items, album=albums[0] if len(albums) == 1 else None))
        m.addAction("Edit details…", lambda: self.main.open_details(items, album=albums[0] if len(albums) == 1 else None))
        m.addAction("Check quality", lambda: self.main.check_quality(items, title=what))
        m.addAction("Measure loudness", lambda: self.main.measure_loudness(items, title=what))
        m.addSeparator()
        m.addAction("Show in Finder" if self.main.is_mac else "Show folder", lambda: self.main.reveal(albums[0].folder))
        m.addAction("Remove from Tonearm", lambda: self.main.remove_items(items + [c for al in albums for c in al.cues]))
        m.exec(self.grid.viewport().mapToGlobal(pos))

    # -- context
    def selected_items(self):
        return [i for a in self.grid.selected_albums() for i in a.items]

    def context_items(self):
        albums = self.grid.selected_albums() or self.visible_albums()
        out = []
        for a in albums:
            out.extend(a.items)
            out.extend(a.cues)
        return out

    def context_title(self) -> str:
        sel = self.grid.selected_albums()
        if sel:
            return sel[0].title if len(sel) == 1 else count(len(sel), "selected album")
        if self.special is not None:
            return self.special_chip.text()
        return {"all": "All albums", "hires": "Hi-Res albums", "lossless": "Lossless albums",
                "lossy": "Lossy albums", "attention": "Albums that need attention"}[self.filter]


# =========================================================================== album page


class TrackModel(QAbstractListModel):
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
            return f"{it.title}, {it.status}" if it.status else it.title
        if role == ITEM_ROLE:
            return it
        if role == Qt.ToolTipRole:
            tip = str(it.path)
            if it.status:
                tip += f"\n{it.status}" + (f"\n{it.detail}" if it.detail else "")
            return tip
        return None

    def set_items(self, items: list[FileItem]) -> None:
        self.beginResetModel()
        self.items = list(items)
        self._rows = {id(it): r for r, it in enumerate(self.items)}
        self.endResetModel()

    def changed(self, it: FileItem) -> None:
        r = self._rows.get(id(it))
        if r is not None:
            idx = self.index(r)
            self.dataChanged.emit(idx, idx)

    def changed_many(self, items: list[FileItem]) -> None:
        rows = [r for r in (self._rows.get(id(it)) for it in items) if r is not None]
        if rows:
            self.dataChanged.emit(self.index(min(rows)), self.index(max(rows)))


def track_columns(width: int) -> dict[str, tuple[float, float]]:
    """x, width of each column of the track list."""
    pad = 8
    cols = [("n", 40), ("title", 0), ("quality", 150), ("gain", 84), ("length", 64), ("status", 210)]
    if width < 760:
        cols = [c for c in cols if c[0] != "gain"]
    if width < 620:
        cols = [c for c in cols if c[0] != "quality"]
    fixed = sum(w for _, w in cols)
    flex = max(120, width - 2 * pad - fixed)
    out, x = {}, pad
    for key, w in cols:
        w = w or flex
        out[key] = (x, w)
        x += w
    return out


class TrackDelegate(QStyledItemDelegate):
    ROW = 46
    GAP = 2
    player = None                         # the PlayerController, to mark the track that's playing

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.ROW + self.GAP)

    def paint(self, p: QPainter, option, index):
        it: FileItem = index.data(ITEM_ROLE)
        if it is None:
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
        w = option.widget
        if option.state & QStyle.State_HasFocus and w is not None and w.hasFocus() and w.property("kbd"):
            p.setPen(QPen(QColor("#8FE6D6"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 7, 7)
        cols = track_columns(int(r.width()))
        y, h = r.y(), r.height()

        def cell(key):
            x, w = cols[key]
            return QRectF(r.x() + x, y, w, h)

        n = it.tags.track_int() if it.tags else None
        disc = it.tags.disc_int() if it.tags else None
        dt = it.tags.first("disctotal") if it.tags else ""
        num = (f"{disc}-{n}" if disc and dt and dt != "1" else str(n)) if n else ""
        player = self.player
        now = player is not None and player.current is it
        nc = cell("n").adjusted(0, 0, -14, 0)
        if now or hover:
            name = ("playing" if player.playing else "pause") if now else "play"
            s = 16
            p.drawPixmap(QPointF(nc.right() - s, nc.center().y() - s / 2).toPoint(),
                         icons.pixmap(name, theme.accent() if now else theme.TEXT, s, 2.2))
        else:
            p.setFont(theme.font(14, 500))
            p.setPen(QColor(theme.TEXT3))
            p.drawText(nc, Qt.AlignRight | Qt.AlignVCenter, num)

        c = cell("title")
        busy = it.level == "busy"
        p.setFont(theme.font(14, 700))
        p.setPen(QColor(theme.accent() if busy or now else theme.WHITE))
        p.drawText(QRectF(c.x(), y + 4, c.width() - 12, 20), Qt.AlignLeft | Qt.AlignVCenter,
                   _elide(p, it.title, c.width() - 12))
        p.setFont(theme.font(12))
        p.setPen(QColor(theme.TEXT2))
        who = it.artist or it.path.name
        p.drawText(QRectF(c.x(), y + 23, c.width() - 12, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   _elide(p, who, c.width() - 12))

        if "quality" in cols:
            c = cell("quality")
            q = short_quality(it) if it.loaded else "…"
            if q:
                p.setFont(theme.font(12, 700))
                tw = QFontMetrics(p.font()).horizontalAdvance(q) + 16
                chip = QRectF(c.x(), y + (h - 22) / 2, min(tw, c.width() - 8), 22)
                p.setPen(Qt.NoPen)
                hires = quality_kind(it) == "hires"
                p.setBrush(theme.qcolor(theme.accent(), 0.14) if hires else QColor("#22282C"))
                p.drawRoundedRect(chip, 6, 6)
                p.setPen(QColor(theme.accent() if hires else "#C9D2D1"))
                p.drawText(chip, Qt.AlignCenter, _elide(p, q, chip.width() - 8))
        if "gain" in cols:
            p.setFont(theme.font(14, 500))
            p.setPen(QColor(theme.TEXT2))
            p.drawText(cell("gain").adjusted(0, 0, -16, 0), Qt.AlignRight | Qt.AlignVCenter, db(track_gain_db(it)))
        p.setFont(theme.font(14, 500))
        p.setPen(QColor(theme.TEXT2))
        p.drawText(cell("length"), Qt.AlignRight | Qt.AlignVCenter, formats.format_duration(it.duration))

        c = cell("status")
        level = it.level
        if level or it.status:
            x = c.x() + 24
            paint_lamp(p, QPointF(x + 4, y + h / 2), theme.level_color(level or "idle"), level in ("ok", "busy", "warn"))
            p.setFont(theme.font(14, 600))
            col = {"idle": theme.TEXT2, "": theme.TEXT2, "warn": theme.AMBER_TEXT, "error": theme.RED}.get(level, theme.TEXT)
            p.setPen(QColor(col))
            p.drawText(QRectF(x + 18, y, c.right() - x - 18, h), Qt.AlignLeft | Qt.AlignVCenter,
                       _elide(p, it.status, c.right() - x - 18))
        p.restore()


class TrackHeader(QWidget):
    TITLES = {"n": "#", "title": "Title", "quality": "Quality", "gain": "Gain", "length": "Length", "status": "Status"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(34)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setFont(theme.font(12, 700))
        p.setPen(QColor(theme.TEXT3))
        for key, (x, w) in track_columns(self.width()).items():
            r = QRectF(x, 0, w, self.height())
            if key == "n":
                p.drawText(r.adjusted(0, 0, -14, 0), Qt.AlignRight | Qt.AlignVCenter, "#")
            elif key == "gain":
                p.drawText(r.adjusted(0, 0, -16, 0), Qt.AlignRight | Qt.AlignVCenter, "Gain")
            elif key == "length":
                p.drawText(r, Qt.AlignRight | Qt.AlignVCenter, "Length")
            elif key == "status":
                p.drawText(r.adjusted(24, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, "Status")
            else:
                p.drawText(r, Qt.AlignLeft | Qt.AlignVCenter, self.TITLES[key])
        p.setPen(QColor(theme.LINE))
        p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        p.end()


class TrackList(QListView):
    activated_item = Signal(object)
    play_requested = Signal(object)
    menu_requested = Signal(QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model_ = TrackModel(self)
        self.setModel(self.model_)
        self.delegate = TrackDelegate(self)
        self.setItemDelegate(self.delegate)
        self._press_play = None
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover)
        self.setAcceptDrops(False)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu_requested)
        self.doubleClicked.connect(lambda idx: self.activated_item.emit(idx.data(ITEM_ROLE)))

    def set_items(self, items: list[FileItem]) -> None:
        self.model_.set_items(items)
        self.setFixedHeight(max(1, len(items) * (TrackDelegate.ROW + TrackDelegate.GAP)))

    def _on_play_button(self, pos: QPoint):
        """The row whose play button (in the number column) is under `pos`, if any."""
        idx = self.indexAt(pos)
        if not idx.isValid():
            return None
        x, w = track_columns(self.viewport().width())["n"]
        return idx if x <= pos.x() <= x + w else None

    def mousePressEvent(self, e):
        self.setProperty("kbd", False)
        mods = e.modifiers() & (Qt.ControlModifier | Qt.MetaModifier | Qt.ShiftModifier)
        if e.button() == Qt.LeftButton and not mods:
            self._press_play = self._on_play_button(e.position().toPoint())
            if self._press_play is not None:
                return                     # the play button doesn't change the selection
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._press_play is not None:   # Qt didn't see that press: a drag would select from a stale row
            if not e.buttons() & Qt.LeftButton:
                self._press_play = None
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        idx, self._press_play = self._press_play, None
        if idx is not None:
            if e.button() == Qt.LeftButton and self._on_play_button(e.position().toPoint()) == idx:
                self.play_requested.emit(self.model_.items[idx.row()])
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        if self._on_play_button(e.position().toPoint()) is not None:
            return                         # a quick second click on play isn't a request for details
        super().mouseDoubleClickEvent(e)

    def keyPressEvent(self, e):
        self.setProperty("kbd", True)
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and self.currentIndex().isValid():
            self.activated_item.emit(self.model_.items[self.currentIndex().row()])
            return
        super().keyPressEvent(e)

    def selected(self) -> list[FileItem]:
        rows = sorted(i.row() for i in self.selectionModel().selectedIndexes())
        return [self.model_.items[r] for r in rows]

    def select_items(self, items: list[FileItem]) -> None:
        self.clearSelection()
        want = {id(i) for i in items}
        first = None
        for r, it in enumerate(self.model_.items):
            if id(it) in want:
                idx = self.model_.index(r)
                self.selectionModel().select(idx, QItemSelectionModel.Select)
                first = first or idx
        if first is not None:
            self.setCurrentIndex(first)


class AlbumContent(QWidget):
    """Scrolling content of the album page; paints the coloured header band."""

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self.page = page
        self.band = QColor("#1C2639")
        self.band_bottom = 260

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        vis = self.visibleRegion().boundingRect()
        scroll = self.page.scroll.verticalScrollBar().value()
        panel = QRectF(0, scroll, self.width(), self.page.scroll.viewport().height())
        clip = QPainterPath()
        clip.addRoundedRect(panel, 12, 12)
        p.setClipPath(clip)
        band = QRectF(0, 0, self.width(), self.band_bottom)
        p.fillRect(band.intersected(QRectF(vis)), self.band)
        p.end()


class AlbumPage(Page):
    key = "album"

    def __init__(self, main):
        super().__init__(main)
        self.album: Album | None = None
        self.content = AlbumContent(self)
        col = QVBoxLayout(self.content)
        col.setContentsMargins(0, 0, 0, 16)
        col.setSpacing(0)

        # header band
        self.header = QWidget()
        hl = QVBoxLayout(self.header)
        hl.setContentsMargins(32, 18, 32, 26)
        hl.setSpacing(16)
        self.back = button("Albums", "link", icon_name="back", icon_color="#C3CCD9")
        self.back.clicked.connect(lambda: main.show_page("albums"))
        hl.addWidget(self.back, 0, Qt.AlignLeft)
        row = QHBoxLayout()
        row.setSpacing(28)
        self.cover = CoverView(184, 6)
        row.addWidget(self.cover, 0, Qt.AlignBottom)
        info = QVBoxLayout()
        info.setSpacing(10)
        info.addStretch(1)
        self.kicker = label("", None)
        self.kicker.setStyleSheet("color: #C3CCD9; font-size: 13px;")
        self.title = FitTitle(74, 34)
        self.byline = QLabel()
        self.byline.setStyleSheet("color: #C3CCD9;")
        self.byline.setTextFormat(Qt.RichText)
        self.chip_row = FlowLayout(hspacing=8, vspacing=8)
        chips = QWidget()
        chips.setLayout(self.chip_row)
        info.addWidget(self.kicker)
        info.addWidget(self.title)
        info.addWidget(self.byline)
        info.addWidget(chips)
        row.addLayout(info, 1)
        hl.addLayout(row)
        col.addWidget(self.header)

        # actions
        act = QHBoxLayout()
        act.setContentsMargins(32, 18, 32, 18)
        act.setSpacing(12)
        self.btn_play = RoundAction("play", "Play this album")
        self.btn_play.clicked.connect(self._play)
        self.btn_convert = RoundAction("convert", "Convert this album", filled=False)
        self.btn_convert.clicked.connect(lambda: main.open_convert(self.context_items_audio(), album=self.album))
        self.btn_edit = button("Edit album details", icon_name="tag")
        self.btn_edit.clicked.connect(lambda: main.open_details(self.context_items_audio(), album=self.album))
        self.btn_check = button("Check quality", icon_name="bars")
        self.btn_check.clicked.connect(lambda: main.check_quality(self.context_items_audio(), title=self.album.title))
        self.btn_loud = button("Measure loudness", icon_name="gauge")
        self.btn_loud.clicked.connect(lambda: main.measure_loudness(self.context_items_audio(), title=self.album.title))
        self.btn_more = IconButton("dots", "More actions", 40, 20)
        self.btn_more.clicked.connect(self._more_menu)
        self.btn_panel = IconButton("panel", "Show details panel", 40, 18)
        self.btn_panel.clicked.connect(lambda: main.set_inspector_visible(True))
        for w in (self.btn_play, self.btn_convert, self.btn_edit, self.btn_check, self.btn_loud, self.btn_more):
            act.addWidget(w)
        act.addStretch(1)
        act.addWidget(self.btn_panel)
        col.addLayout(act)

        # split banner
        self.banner = QFrame()
        self.banner.setObjectName("card")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(16, 12, 12, 12)
        bl.setSpacing(14)
        self.banner_text = label("", "muted", wrap=True)
        self.btn_split = button("Split into tracks", icon_name="scissors")
        self.btn_split.clicked.connect(lambda: main.split_album(self.album))
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(self.btn_split)
        bw = QHBoxLayout()
        bw.setContentsMargins(32, 0, 32, 14)
        bw.addWidget(self.banner)
        col.addLayout(bw)

        # tracks
        tl = QVBoxLayout()
        tl.setContentsMargins(24, 0, 24, 0)
        tl.setSpacing(6)
        self.track_head = TrackHeader()
        self.tracks = TrackList()
        self.tracks.selectionModel().selectionChanged.connect(lambda *_: main.selection_changed(self))
        self.tracks.selectionModel().currentChanged.connect(self._ensure_visible)
        self.tracks.activated_item.connect(lambda it: main.open_details([it]))
        self.tracks.play_requested.connect(lambda it: main.playback.play(self.album.items if self.album else [it], it))
        self.rows: list[FileItem] = []           # what the track list shows: the album's files, a disc image's tracks
        self.tracks.menu_requested.connect(self._track_menu)
        self.tracks.delegate.player = main.playback
        main.playback.playing_item.connect(lambda *_: self._playing_changed())
        main.playback.changed.connect(self._playing_changed)
        tl.addWidget(self.track_head)
        tl.addWidget(self.tracks)
        col.addLayout(tl)
        col.addStretch(1)

        self.scroll = PageScroll(self.content)
        self.scroll.verticalScrollBar().valueChanged.connect(lambda *_: self.content.update())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.scroll)
        main.model.item_changed.connect(self.tracks.model_.changed)
        main.model.items_loaded.connect(self.tracks.model_.changed_many)
        main.covers.ready.connect(lambda *_: self._refresh_cover())

    def _ensure_visible(self, idx, _prev=None) -> None:
        if idx.isValid():
            r = self.tracks.visualRect(idx)
            top = self.tracks.mapTo(self.content, r.topLeft())
            self.scroll.ensureVisible(top.x(), top.y() + r.height() // 2, 0, r.height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        small = self.height() < 640
        self.cover.setFixedSize(132 if small else 184, 132 if small else 184)
        QTimer.singleShot(0, self._update_band)

    def _update_band(self) -> None:
        self.content.band_bottom = self.header.geometry().bottom() + 1
        self.content.update()

    # -- content
    def set_album(self, album: Album, keep_selection: bool = True) -> None:
        same = self.album is not None and album is not None and self.album.key == album.key
        prev = self.tracks.selected() if (same and keep_selection) else []
        self.album = album
        if album is None:
            return
        self._refresh_cover()
        rt = " ".join(album.items[0].tag("releasetype").lower().split("; ")) if album.items else ""
        kind = "Video" if album.kind == "video" else (
            "Live album" if "live" in rt else "Compilation" if "compilation" in rt else
            "EP" if " ep" in f" {rt}" else "Single" if "single" in rt else "Album")
        self.kicker.setText(", ".join(x for x in (kind, album.year) if x))
        self.title.setText(album.title)
        self.byline.setText(f"<b style='color:#FFFFFF'>{_esc(album.artist)}</b>, {_esc(album.summary())}")
        self._chips(album)
        self.rows = expand_sacd(album.items)
        self.tracks.set_items(self.rows)
        if prev:
            self.tracks.select_items(prev)
        if album.splittable:
            if album.cues:
                n = album.cues[0].tracks or 0
                self.banner_text.setText(f"This album is one long file. Its cue sheet lists {count(n, 'track')}: "
                                         "split it into separate files, bit-perfect.")
            else:
                self.banner_text.setText("This album is one long file with a cue sheet inside. Split it into "
                                         "separate tracks, bit-perfect.")
        self.banner.setVisible(album.splittable)
        self.btn_loud.setVisible(album.kind == "audio")
        self.btn_edit.setText("Edit album details" if len(album.items) > 1 else "Edit details")
        sacd_only = all(is_sacd_item(i) for i in album.items)
        for b in (self.btn_convert, self.btn_edit, self.btn_check, self.btn_loud):
            b.setVisible(not sacd_only and (b is not self.btn_loud or album.kind == "audio"))
        self._playing_changed()
        self.back.setText("Albums")
        QTimer.singleShot(0, self._update_band)

    def _refresh_cover(self) -> None:
        if self.album is None:
            return
        self.cover.set_pixmap(self.main.covers.pixmap(self.album, 184))
        self.content.band = self.main.covers.band(self.album)
        self.content.update()

    def _chips(self, album: Album) -> None:
        clear_layout(self.chip_row)
        chips = []
        if album.quality_text():
            chips.append(ChipLabel(album.quality_text(), "outline"))
        cs = album.checks_summary()
        if cs:
            chips.append(ChipLabel(cs[0], "accent" if cs[1] == "ok" else "warn", "check" if cs[1] == "ok" else "alert"))
        flagged = sum(1 for i in album.items if needs_attention(i))
        if flagged:
            chips.append(ChipLabel(f"{count(flagged)} worth a look", "warn", "alert"))
        g = album.album_gain()
        if g is not None:
            chips.append(ChipLabel(f"Album gain {db(g)}", "outline"))
        if album.kind == "audio" and album.loaded and not album.has_cover:
            chips.append(ChipLabel("No cover art", "warn"))
        for c in chips:
            self.chip_row.addWidget(c)

    def refresh(self) -> None:
        if self.album is not None:
            self.set_album(self.album)

    # -- playing
    def _album_playing(self) -> bool:
        cur = self.main.playback.current
        return self.album is not None and cur is not None and any(i is cur for i in self.rows)

    def _play(self) -> None:
        if self.album is None:
            return
        pb = self.main.playback
        if self._album_playing() and pb.state != "stopped":
            pb.toggle()
        else:
            sel = self.tracks.selected()
            pb.play(self.album.items, sel[0] if len(sel) == 1 else None)

    def _playing_changed(self) -> None:
        pb = self.main.playback
        mine = self._album_playing() and pb.playing
        self.btn_play.set_icon("pause" if mine else "play", "Pause" if mine else "Play this album")
        self.tracks.viewport().update()

    # -- menus
    def _more_menu(self) -> None:
        a = self.album
        if a is None:
            return
        m = QMenu(self)
        items = self.context_items_audio()
        if a.splittable:
            m.addAction("Split into tracks", lambda: self.main.split_album(a))
        m.addAction("Rename and organize…", lambda: self.main.show_tool("rename", items, a.title))
        m.addAction("Verify integrity", lambda: self.main.verify_integrity(items, title=a.title))
        m.addAction("Remove ReplayGain tags", lambda: self.main.clear_replaygain(items))
        m.addSeparator()
        m.addAction("Save cover art", lambda: self.main.export_covers(items))
        m.addAction("Export track list…", lambda: self.main.export_list(items))
        m.addSeparator()
        m.addAction("Show in Finder" if self.main.is_mac else "Show folder", lambda: self.main.reveal(a.folder))
        m.addAction("Remove from Tonearm", lambda: self.main.remove_items(a.items + a.cues))
        m.exec(self.btn_more.mapToGlobal(QPoint(0, self.btn_more.height() + 4)))

    def _track_menu(self, pos: QPoint) -> None:
        idx = self.tracks.indexAt(pos)
        if not idx.isValid():
            return
        if not self.tracks.selectionModel().isSelected(idx):
            self.tracks.select_items([self.tracks.model_.items[idx.row()]])
        items = self.tracks.selected()
        m = QMenu(self)
        if len(items) == 1 and self.album is not None:
            m.addAction("Play", lambda: self.main.playback.play(self.album.items, items[0]))
            m.addAction("Play next", lambda: self.main.playback.play_next(items))
            m.addAction("Add to queue", lambda: self.main.playback.add(items))
        else:
            add_play_actions(m, self.main, items)
        m.addSeparator()
        m.addAction("Edit tags…", lambda: self.main.open_details(items, album=self.album))
        m.addAction("Convert…", lambda: self.main.open_convert(items, album=self.album))
        m.addAction("Check quality", lambda: self.main.check_quality(items, title=count(len(items), "track")))
        if len(items) == 1:
            m.addAction("Show spectrogram", lambda: self.main.show_spectrogram(items[0]))
        m.addSeparator()
        m.addAction("Show in Finder" if self.main.is_mac else "Show folder", lambda: self.main.reveal(items[0].path))
        m.addAction("Remove from Tonearm", lambda: self.main.remove_items(items))
        m.exec(self.tracks.viewport().mapToGlobal(pos))

    # -- context
    def selected_items(self):
        return self.tracks.selected()

    def context_items_audio(self) -> list[FileItem]:
        if self.album is None:
            return []
        return self.tracks.selected() or list(self.album.items)

    def context_items(self):
        if self.album is None:
            return []
        sel = self.tracks.selected()
        return sel or list(self.album.items) + list(self.album.cues)

    def context_title(self) -> str:
        if self.album is None:
            return ""
        sel = self.tracks.selected()
        if sel and len(sel) < len(self.album.items):
            return f"{count(len(sel), 'track')} from {self.album.title}"
        return self.album.title


def _esc(s: str) -> str:
    import html
    return html.escape(s or "")


# =========================================================================== flat file lists


class FilesTable(QTableView):
    menu_requested = Signal(QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setShowGrid(False)
        self.setSortingEnabled(True)
        self.setWordWrap(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setMouseTracking(True)
        self.setAcceptDrops(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(42)
        self.horizontalHeader().setHighlightSections(False)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu_requested)


class FilesPage(Page):
    key = "files"
    MODES = {
        "files": ("All files", None, False, "Nothing added yet",
                  "Add files or folders, or drop them anywhere in this window."),
        "videos": ("Videos", {"video"}, False, "No videos",
                   "Add MP4, MKV, MOV or other video files to copy their sound out without re-encoding."),
        "cues": ("Cue sheets", {"cue"}, False, "No cue sheets",
                 "Cue sheets describe the tracks inside one long album file. Add one with its audio to split it."),
        "attention": ("Needs attention", None, True, "Nothing needs attention",
                      "Files show up here when a check finds a problem: fake lossless, damage, or files that "
                      "couldn't be read. Run a quality check from any album."),
    }

    def __init__(self, main):
        super().__init__(main)
        self.mode = "files"
        self.proxy = FileFilterProxy(self)
        self.proxy.setSourceModel(main.model)
        col = QVBoxLayout(self)
        col.setContentsMargins(32, 24, 24, 16)
        col.setSpacing(18)
        head = QHBoxLayout()
        tb = QVBoxLayout()
        tb.setSpacing(6)
        self.h1 = label("All files", "h1")
        self.sub = label("", "muted")
        tb.addWidget(self.h1)
        tb.addWidget(self.sub)
        head.addLayout(tb, 1)
        self.btn_reviewed = button("Mark all as reviewed")
        self.btn_reviewed.clicked.connect(lambda: main.mark_reviewed(self.context_items()))
        head.addWidget(self.btn_reviewed, 0, Qt.AlignBottom)
        col.addLayout(head)
        self.table = FilesTable()
        self.table.setModel(self.proxy)
        self.table.setItemDelegateForColumn(main.model.STATUS_COL, StatusDelegate(self.table))
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Fixed)
        hh.setStretchLastSection(False)
        self.table.sortByColumn(-1, Qt.AscendingOrder)
        self.table.selectionModel().selectionChanged.connect(lambda *_: main.selection_changed(self))
        self.table.doubleClicked.connect(self._open)
        self.table.menu_requested.connect(self._menu)
        col.addWidget(self.table, 1)
        self.empty = EmptyState("", "")
        col.addWidget(self.empty, 1)
        for sig in (main.model.rowsInserted, main.model.rowsRemoved, main.model.modelReset):
            sig.connect(lambda *_: QTimer.singleShot(0, self.update_counts))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._columns()

    def _columns(self) -> None:
        """Name gets the most room; artist and album share the rest of what's flexible."""
        w = self.table.viewport().width() or self.table.width()
        fixed = {3: 120, 4: 64, 5: 250}
        flex = max(300, w - sum(fixed.values()))
        widths = {0: int(flex * 0.44), 1: int(flex * 0.26), 2: flex - int(flex * 0.44) - int(flex * 0.26), **fixed}
        for c, cw in widths.items():
            self.table.setColumnWidth(c, cw)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.key = mode
        title, kinds, attention, *_ = self.MODES[mode]
        self.h1.setText(title)
        self.proxy.set_filter(kinds=kinds or set(), attention=attention)
        self.btn_reviewed.setVisible(attention)
        self.update_counts()

    def set_query(self, q: str) -> None:
        self.proxy.set_filter(query=q)
        self.update_counts()

    def update_counts(self) -> None:
        n = self.proxy.rowCount()
        title, kinds, attention, etitle, etext = self.MODES[self.mode]
        if attention:
            self.sub.setText(f"{count(n)} need{'s' if n == 1 else ''} a look" if n else "All clear")
            self.btn_reviewed.setVisible(n > 0)
        else:
            word = {"videos": "video", "cues": "cue sheet"}.get(self.mode, "file")
            self.sub.setText(count(n, word))
        empty = n == 0
        if empty:
            q = self.proxy.query
            self.empty.set_text("No matches" if q else etitle, "Nothing matches your search." if q else etext)
        self.empty.setVisible(empty)
        self.table.setVisible(not empty)
        QTimer.singleShot(0, self._columns)

    def refresh(self) -> None:
        if self.proxy.kinds or self.proxy.attention or self.proxy.query:
            self.proxy.refilter()       # with no filter every row shows anyway: refiltering 10,000 rows took 0.2 s
        self.update_counts()

    def _item(self, proxy_index) -> FileItem:
        return self.main.model.items[self.proxy.mapToSource(proxy_index).row()]

    def _open(self, idx) -> None:
        it = self._item(idx)
        self.main.reveal_item(it)

    def _menu(self, pos) -> None:
        idx = self.table.indexAt(pos)
        if not idx.isValid():
            return
        items = self.selected_items() or [self._item(idx)]
        m = QMenu(self)
        media = [i for i in items if i.kind != "cue"]
        if media:
            add_play_actions(m, self.main, media)
            m.addSeparator()
            m.addAction("Open album", lambda: self.main.reveal_item(media[0]))
            m.addAction("Edit tags…", lambda: self.main.open_details(media))
            m.addAction("Convert…", lambda: self.main.open_convert(media))
            m.addAction("Check quality", lambda: self.main.check_quality(media, title=count(len(media))))
            if len(media) == 1:
                m.addAction("Show spectrogram", lambda: self.main.show_spectrogram(media[0]))
        cues = [i for i in items if i.kind == "cue"]
        if cues:
            m.addAction("Split into tracks", lambda: self.main.split_items(cues))
        if any(needs_attention(i) for i in items):
            m.addAction("Mark as reviewed", lambda: self.main.mark_reviewed(items))
        m.addSeparator()
        m.addAction("Show in Finder" if self.main.is_mac else "Show folder", lambda: self.main.reveal(items[0].path))
        m.addAction("Remove from Tonearm", lambda: self.main.remove_items(items))
        m.exec(self.table.viewport().mapToGlobal(pos))

    def select_items(self, items: list[FileItem]) -> None:
        self.table.clearSelection()
        want = {id(i) for i in items}
        sm = self.table.selectionModel()
        for r in range(self.proxy.rowCount()):
            idx = self.proxy.index(r, 0)
            if id(self._item(idx)) in want:
                sm.select(idx, QItemSelectionModel.Select | QItemSelectionModel.Rows)

    # -- context
    def selected_items(self):
        rows = sorted(self.table.selectionModel().selectedRows(), key=lambda i: i.row())
        return [self._item(i) for i in rows]

    def context_items(self):
        sel = self.selected_items()
        if sel:
            return sel
        return [self._item(self.proxy.index(r, 0)) for r in range(self.proxy.rowCount())]

    def context_title(self) -> str:
        sel = self.selected_items()
        if sel:
            return sel[0].path.name if len(sel) == 1 else count(len(sel), "selected file")
        return {"files": "All files", "videos": "All videos", "cues": "All cue sheets",
                "attention": "Files that need attention"}[self.mode]
