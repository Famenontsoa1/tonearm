"""The file list as a Qt table model (the library logic itself lives in tonearm.library)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QTimer, Signal

from .. import formats
from ..library import (AUTH_LEVEL, SHORT_CODECS, WARN_VERDICTS, ChecksCache, FileItem, Loader, auth_to_dict,
                       channels_word, codec_name, db, integrity_to_dict, item_issue, kind_of, load_item, long_quality,
                       needs_attention, quality_kind, rate_short, short_quality, status_from_checks, track_gain_db)
from .widgets import LEVEL_ROLE

SORT_ROLE = Qt.UserRole + 2
ITEM_ROLE = Qt.UserRole + 3

__all__ = ["AUTH_LEVEL", "SHORT_CODECS", "WARN_VERDICTS", "ChecksCache", "FileItem", "auth_to_dict", "channels_word",
           "codec_name", "db", "integrity_to_dict", "item_issue", "kind_of", "load_item", "long_quality",
           "needs_attention", "quality_kind", "rate_short", "short_quality", "status_from_checks", "track_gain_db",
           "SORT_ROLE", "ITEM_ROLE", "FileModel", "FileFilterProxy"]


# --------------------------------------------------------------------------- the table model


class FileModel(QAbstractTableModel):
    COLUMNS = [("Name", "name"), ("Artist", "artist"), ("Album", "album"), ("Quality", "quality"),
               ("Length", "length"), ("Status", "status")]
    STATUS_COL = 5

    items_loaded = Signal(list)       # files whose tags and details were just read, a batch at a time
    item_changed = Signal(object)
    _wake = Signal()                  # loading thread -> UI thread: files are waiting to be shown

    # Loaded files reach the window in batches, at most this often: one queued signal per file kept the UI thread
    # waiting for the GIL thousands of times while a big library loaded.
    BATCH_MS = 150

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[FileItem] = []
        self._index: dict[str, FileItem] = {}
        self._rows: dict[int, int] = {}
        self._order = 0
        self.cache = ChecksCache()
        self._loader = Loader(self._loaded, self.cache)
        self._done: list[FileItem] = []
        self._done_lock = threading.Lock()
        self._woken = False
        self._last_flush = 0.0
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.timeout.connect(self._flush)
        self._wake.connect(self._on_wake)

    # -- Qt API
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation != Qt.Horizontal:
            return None
        if role == Qt.DisplayRole:
            return self.COLUMNS[section][0]
        if role == Qt.TextAlignmentRole:
            return int((Qt.AlignRight if self.COLUMNS[section][1] == "length" else Qt.AlignLeft) | Qt.AlignVCenter)
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        it = self.items[index.row()]
        key = self.COLUMNS[index.column()][1]
        if role == Qt.DisplayRole:
            return self._display(it, key)
        if role == ITEM_ROLE:
            return it
        if role == SORT_ROLE:
            if key == "length":
                return it.duration or 0.0
            if key == "album":
                t = it.tags
                return (it.tag("album").lower(), (t.disc_int() or 0) * 1000 + (t.track_int() or 0) if t else 0)
            return (self._display(it, key) or "").lower()
        if role == LEVEL_ROLE and key == "status":
            return it.level
        if role == Qt.ToolTipRole:
            if key == "name":
                return str(it.path)
            if key == "status" and it.status:
                return f"{it.status}\n{it.detail}" if it.detail else it.status
        if role == Qt.TextAlignmentRole:
            return int((Qt.AlignRight if key == "length" else Qt.AlignLeft) | Qt.AlignVCenter)
        if role == Qt.ForegroundRole and key in ("artist", "album", "quality", "length"):
            from PySide6.QtGui import QColor
            from . import theme
            return QColor(theme.TEXT2)
        return None

    def _display(self, it: FileItem, key: str) -> str:
        if key == "name":
            return it.path.name
        if key == "quality":
            return short_quality(it) if it.loaded else "…"
        if key == "length":
            return formats.format_duration(it.duration)
        if key == "status":
            return it.status
        return it.tag(key)

    # -- items
    def add_paths(self, paths: list[Path]) -> list[FileItem]:
        new = []
        for p in paths:
            p = Path(p)
            k = kind_of(p)
            key = str(p.absolute())
            if k is None or key in self._index:
                continue
            self._order += 1
            it = FileItem(p, k, order=self._order)
            self._index[key] = it
            new.append(it)
        if not new:
            return []
        first = len(self.items)
        self.beginInsertRows(QModelIndex(), first, first + len(new) - 1)
        self.items.extend(new)
        self._reindex()
        self.endInsertRows()
        self._loader.submit(new)
        return new

    def _reindex(self) -> None:
        self._rows = {id(it): i for i, it in enumerate(self.items)}

    def _loaded(self, it: FileItem) -> None:
        """Loading thread: queue the file for the next batch; wake the UI thread once per batch."""
        with self._done_lock:
            self._done.append(it)
            if self._woken:
                return
            self._woken = True
        self._wake.emit()

    def _on_wake(self) -> None:
        # the first file after a quiet spell shows at once; while files keep coming, a batch every BATCH_MS
        wait = self.BATCH_MS - (time.monotonic() - self._last_flush) * 1000
        self._flush_timer.start(max(0, int(wait)))

    def _flush(self) -> None:
        with self._done_lock:
            batch, self._done = self._done, []
            self._woken = False
        self._last_flush = time.monotonic()
        if not batch:
            return
        rows = sorted(r for r in map(self.row_of, batch) if r >= 0)
        last = self.columnCount() - 1
        start = prev = None
        for r in rows + [None]:                   # one dataChanged per run of neighbouring rows
            if start is not None and r != prev + 1:
                self.dataChanged.emit(self.index(start, 0), self.index(prev, last))
                start = None
            if start is None:
                start = r
            prev = r
        self.items_loaded.emit(batch)

    def reload(self, items: list[FileItem]) -> None:
        for it in items:
            it.loaded = False
        self._loader.submit(items)

    def find(self, path) -> FileItem | None:
        return self._index.get(str(Path(path).absolute()))

    def row_of(self, it: FileItem) -> int:
        return self._rows.get(id(it), -1)

    def refresh(self, it: FileItem) -> None:
        row = self.row_of(it)
        if row >= 0:
            self.dataChanged.emit(self.index(row, 0), self.index(row, self.columnCount() - 1))
        self.item_changed.emit(it)

    def set_status(self, it: FileItem, text: str, level: str, detail: str = "") -> None:
        it.status, it.level, it.detail = text, level, detail
        row = self.row_of(it)
        if row >= 0:
            idx = self.index(row, self.STATUS_COL)
            self.dataChanged.emit(idx, idx)
        self.item_changed.emit(it)

    def set_checks(self, it: FileItem, **checks) -> None:
        it.checks.update(checks)
        self.cache.put(it)

    def move_item(self, it: FileItem, new_path: Path) -> None:
        self._index.pop(str(it.path.absolute()), None)
        it.path = Path(new_path)
        self._index[str(it.path.absolute())] = it
        self.refresh(it)

    def remove(self, items: list[FileItem]) -> None:
        gone = {id(i) for i in items}
        if not gone:
            return
        self.beginResetModel()
        self.items = [i for i in self.items if id(i) not in gone]
        for it in items:
            self._index.pop(str(it.path.absolute()), None)
        self._reindex()
        self.endResetModel()

    def clear(self) -> None:
        self.beginResetModel()
        self.items.clear()
        self._index.clear()
        self._rows.clear()
        self.endResetModel()

    def shutdown(self) -> None:
        self._loader.shutdown()
        self._flush_timer.stop()
        self.cache.save()


class FileFilterProxy(QSortFilterProxyModel):
    """Kind filter + 'needs attention' + free-text search."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSortRole(SORT_ROLE)
        self.kinds: set[str] | None = None
        self.attention = False
        self.query = ""

    def set_filter(self, kinds=None, attention=None, query=None) -> None:
        def change():
            if kinds is not None:
                self.kinds = kinds or None
            if attention is not None:
                self.attention = attention
            if query is not None:
                self.query = query.strip().lower()
        self.refilter(change)

    def refilter(self, change=None) -> None:
        """Re-run the filter (Qt 6.10 replaced invalidateFilter with begin/endFilterChange)."""
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            if change:
                change()
            self.endFilterChange()
        else:
            if change:
                change()
            self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        it: FileItem = self.sourceModel().items[row]
        if self.kinds and it.kind not in self.kinds:
            return False
        if self.attention and not needs_attention(it):
            return False
        if self.query:
            hay = " ".join((it.path.name, it.tag("title"), it.tag("artist"), it.tag("album"),
                            it.tag("albumartist"))).lower()
            return all(w in hay for w in self.query.split())
        return True
