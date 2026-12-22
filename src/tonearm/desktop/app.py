"""Main window and entry point of the desktop app."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QDesktopServices, QKeySequence, QPainter
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QFileDialog, QHBoxLayout, QMainWindow, QMenu,
                               QStackedWidget, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__
from ..formats import CUE_EXTENSIONS, MEDIA_EXTENSIONS
from ..jobs import Job, Skipped
from ..library import forget_folder_images, is_sacd_item
from ..scan import expand
from ..settings import Settings
from ..tools import INSTALL_HINTS, find_tool
from . import theme
from .albums import Album, CoverCache, group_albums, suggestions
from .brand import app_icon
from .inspector import Inspector
from .mediakeys import MediaKeys
from .jobbar import JobBar
from .model import FileItem, FileModel, auth_to_dict, integrity_to_dict, needs_attention, status_from_checks
from .pages import AlbumPage, FilesPage, LibraryPage
from .player import PlayerBar, PlayerController, QueuePanel
from .sheets import FORMAT_WORDS, ConvertSheet, DetailsSheet, FilenameSheet, LogWindow, SettingsSheet, ask, tell
from .sidebar import Sidebar
from .toolpages import ExtractPage, LoudnessPage, QualityPage, RenamePage, Spectrograms
from .widgets import count
from .workers import BatchThread, TaskThread

BROWSE_PAGES = ("albums", "album", "files", "videos", "cues", "attention")


def _raise(exc: BaseException):
    """Job body for files rejected while planning (reported like any other failure)."""
    raise exc


class DropHint(QWidget):
    """Shown while files are dragged over the window."""

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(5, 7, 8, 200))
        r = self.rect().adjusted(24, 24, -24, -24)
        pen = p.pen()
        pen.setColor(QColor(theme.accent()))
        pen.setWidth(2)
        pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        p.drawRoundedRect(r, 18, 18)
        p.setPen(QColor(theme.TEXT))
        p.setFont(theme.font(34, 800, display=True))
        p.drawText(r.adjusted(0, -20, 0, -20), Qt.AlignCenter, "Drop to add")
        p.setFont(theme.font(14))
        p.setPen(QColor(theme.TEXT2))
        p.drawText(r.adjusted(0, 50, 0, 50), Qt.AlignCenter, "Audio, video, cue sheets, or whole folders")
        p.end()


class MainWindow(QMainWindow):
    scanned = Signal(object, object)          # paths found, the paths the user gave

    def __init__(self):
        super().__init__()
        self.settings = Settings.load()
        theme.set_accent(self.settings.accent)
        self.is_mac = sys.platform == "darwin"
        self.busy = False
        self._thread = None
        self._queue: list = []
        self._overlays: list = []
        self.albums: list[Album] = []
        self._by_key: dict = {}
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        self.setAcceptDrops(True)

        self.model = FileModel(self)
        self.covers = CoverCache(self)
        self.spectrograms = Spectrograms(self)
        self.log_window = LogWindow(self)
        self.playback = PlayerController(self)
        self.media_keys = MediaKeys(self.playback, self)     # the Mac's play/pause, next and previous keys

        root = QWidget()
        root.setObjectName("root")
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(8, 8, 8, 8)
        top.setSpacing(8)
        self.sidebar = Sidebar(self.covers)
        self.stack = QStackedWidget()
        self.inspector = Inspector(self)
        self.queue_panel = QueuePanel(self.playback)
        self.queue_panel.setVisible(False)
        top.addWidget(self.sidebar)
        top.addWidget(self.stack, 1)
        top.addWidget(self.inspector)
        top.addWidget(self.queue_panel)
        v.addLayout(top, 1)
        self.player_bar = PlayerBar(self.playback, self)
        pb = QHBoxLayout()
        pb.setContentsMargins(8, 0, 8, 8)
        pb.addWidget(self.player_bar)
        v.addLayout(pb)
        self.jobbar = JobBar()
        v.addWidget(self.jobbar)
        self.setCentralWidget(root)
        self.root = root

        self.library = LibraryPage(self)
        self.album_page = AlbumPage(self)
        self.files = FilesPage(self)
        self.quality = QualityPage(self)
        self.extract = ExtractPage(self)
        self.rename = RenamePage(self)
        self.loudness = LoudnessPage(self)
        self.tools = {"quality": self.quality, "extract": self.extract, "rename": self.rename,
                      "loudness": self.loudness}
        for p in (self.library, self.album_page, self.files, *self.tools.values()):
            self.stack.addWidget(p)
        self.browse = self.library
        self.page_key = "albums"

        self.sidebar.navigate.connect(self.navigate)
        self.sidebar.search_changed.connect(self._search)
        self.sidebar.settings_clicked.connect(lambda: self.open_settings())
        self.sidebar.add_files.connect(self.add_files_dialog)
        self.sidebar.add_folder.connect(self.add_folder_dialog)
        self.sidebar.open_album.connect(self.open_album)
        self.sidebar.search.setAcceptDrops(False)
        self.inspector.close_clicked.connect(lambda: self.set_inspector_visible(False))
        self.jobbar.stop_clicked.connect(self.stop)
        self.jobbar.log_clicked.connect(self.show_log)
        self.scanned.connect(self._scanned)
        self.player_bar.queue_toggled.connect(self.set_queue_visible)
        self.player_bar.open_current.connect(self._open_playing_album)
        self.queue_panel.close_clicked.connect(lambda: self.set_queue_visible(False))
        self.playback.changed.connect(self._playback_changed)
        self.playback.queue_changed.connect(self._playback_changed)

        self._regroup_timer = QTimer(self)
        self._regroup_timer.setSingleShot(True)
        self._regroup_timer.timeout.connect(self._regroup)
        self._regroup_cost = 0.0
        self._soft_timer = QTimer(self)
        self._soft_timer.setSingleShot(True)
        self._soft_timer.setInterval(400)
        self._soft_timer.timeout.connect(self._soft_refresh)
        self._sel_timer = QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(50)
        self._sel_timer.timeout.connect(self._update_inspector)
        self.model.items_loaded.connect(lambda *_: self._schedule_regroup())
        for sig in (self.model.rowsInserted, self.model.rowsRemoved, self.model.modelReset):
            sig.connect(lambda *_: self._schedule_regroup())
        self.model.item_changed.connect(lambda *_: None if self._soft_timer.isActive() else self._soft_timer.start())

        self.drop_hint = DropHint(self)
        self.drop_hint.hide()
        self._build_menus()
        self.setMinimumSize(1040, 660)
        if self.settings.window_geometry:
            self.restoreGeometry(QByteArray.fromBase64(self.settings.window_geometry.encode()))
        else:
            scr = QApplication.primaryScreen()
            avail = scr.availableGeometry() if scr else None
            if avail and avail.width() >= 1480 and avail.height() >= 940:
                self.resize(1440, 900)
            else:
                self.resize(1280, 800)
        self.show_page("albums")
        self.set_inspector_visible(self.settings.show_details)
        self._regroup()
        self.library.grid.setFocus()
        QTimer.singleShot(0, self.check_tools)
        QTimer.singleShot(0, self._restore_library)

    # ===================================================================== menus

    def _build_menus(self) -> None:
        mb = self.menuBar()

        def act(menu, text, slot, shortcut=None, role=None):
            a = QAction(text, self)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            if role is not None:
                a.setMenuRole(role)
            a.triggered.connect(slot)
            menu.addAction(a)
            return a

        m = mb.addMenu("File")
        act(m, "Add files…", self.add_files_dialog, QKeySequence.Open)
        act(m, "Add a folder…", self.add_folder_dialog, "Ctrl+Shift+O")
        m.addSeparator()
        self.act_remove = act(m, "Remove selected from Tonearm", self.remove_selected)
        self.act_remove.setShortcuts([QKeySequence.Delete, QKeySequence(Qt.Key_Backspace)])
        act(m, "Remove everything from Tonearm…", self.clear_all)
        m.addSeparator()
        act(m, "Settings…", lambda: self.open_settings(), QKeySequence.Preferences, QAction.PreferencesRole)
        act(m, "Quit", self.close, QKeySequence.Quit, QAction.QuitRole)

        e = mb.addMenu("Edit")
        act(e, "Select all", self._select_all, QKeySequence.SelectAll)
        act(e, "Select none", self._select_none, "Ctrl+Shift+A")
        act(e, "Find", lambda: (self.sidebar.search.setFocus(), self.sidebar.search.selectAll()), QKeySequence.Find)

        a = mb.addMenu("Actions")
        act(a, "Convert…", lambda: self.navigate("convert"), "Ctrl+E")
        act(a, "Edit details…", lambda: self.navigate("tags"), "Ctrl+I")
        act(a, "Check quality", lambda: self.check_quality(self.target_items(), self.context_title()), "Ctrl+K")
        act(a, "Measure loudness", lambda: self.measure_loudness(self.target_items(), self.context_title()))
        act(a, "Tags from file names…", self._from_filenames)

        pm = mb.addMenu("Playback")
        self.act_play = act(pm, "Play", self._play_pause_key, "Space")
        act(pm, "Next track", self.playback.next, "Ctrl+Right")
        act(pm, "Previous track", self.playback.previous, "Ctrl+Left")
        act(pm, "Stop", self.playback.stop)
        pm.addSeparator()
        act(pm, "Volume up", lambda: self.playback.nudge_volume(0.1), "Ctrl+Up")
        act(pm, "Volume down", lambda: self.playback.nudge_volume(-0.1), "Ctrl+Down")
        pm.addSeparator()
        self.act_bitperfect = act(pm, "Bit-perfect playback", lambda c: self.playback.set_bitperfect(c))
        self.act_bitperfect.setCheckable(True)
        self.act_bitperfect.setChecked(self.playback.bitperfect)
        self.act_shuffle = act(pm, "Shuffle", lambda c: self.playback.set_shuffle(c))
        self.act_shuffle.setCheckable(True)
        rm = pm.addMenu("Repeat")
        self.repeat_acts = {}
        for mode, text in (("off", "Off"), ("all", "The whole queue"), ("one", "This track")):
            a_ = act(rm, text, lambda _=False, m=mode: self.playback.set_repeat(m))
            a_.setCheckable(True)
            self.repeat_acts[mode] = a_
        pm.addSeparator()
        self.act_queue = act(pm, "Queue", lambda c: self.set_queue_visible(c), "Ctrl+Alt+U")
        self.act_queue.setCheckable(True)

        vm = mb.addMenu("View")
        act(vm, "Albums", lambda: self.show_page("albums"), "Ctrl+1")
        act(vm, "All files", lambda: self.show_page("files"), "Ctrl+2")
        act(vm, "Needs attention", lambda: self.show_page("attention"), "Ctrl+3")
        act(vm, "Quality check", lambda: self.show_tool("quality"), "Ctrl+4")
        vm.addSeparator()
        self.act_details = act(vm, "Details panel", lambda c: self.set_inspector_visible(c), "Ctrl+Alt+I")
        self.act_details.setCheckable(True)
        act(vm, "Log", self.show_log, "Ctrl+L")

        h = mb.addMenu("Help")
        act(h, f"About {APP_NAME}", self._about, None, QAction.AboutRole)

    def _about(self) -> None:
        tell(self, f"{APP_NAME} {__version__}",
             "Convert, tag, extract, split, rename and check audio files without changing the audio itself. "
             "Lossless conversions are verified bit-perfect. Uses FFmpeg, Mutagen, AcoustID and MusicBrainz. "
             "Fonts: Bricolage Grotesque and Manrope (SIL Open Font License).")

    def _select_all(self) -> None:
        page = self.stack.currentWidget()
        if page is self.album_page:
            self.album_page.tracks.selectAll()
        elif page is self.files:
            self.files.table.selectAll()
        elif page is self.library:
            self.library.grid.selectAll()

    def _select_none(self) -> None:
        for v in (self.album_page.tracks, self.files.table, self.library.grid):
            v.clearSelection()

    # ===================================================================== navigation

    def navigate(self, key: str) -> None:
        if self._overlays:
            return
        if key == "convert":
            items = self.target_items({"audio", "video"})
            self.open_convert(items, album=self._context_album())
        elif key == "tags":
            page = self.stack.currentWidget()
            items = [i for i in self.selected_items() if i.kind != "cue"]
            if page is self.album_page and not items:
                items = list(self.album_page.album.items) if self.album_page.album else []
            if not items:
                self.notify("Open an album or select some files to edit their tags.", "warn")
                self.sidebar.set_current(self.page_key)
                return
            self.open_details(items, album=self._context_album())
        elif key in self.tools:
            self.show_tool(key)
        else:
            self.show_page(key)

    def _context_album(self) -> Album | None:
        if self.browse is self.album_page and self.album_page.album is not None:
            return self.album_page.album
        if self.browse is self.library:
            sel = self.library.grid.selected_albums()
            if len(sel) == 1:
                return sel[0]
        return None

    def show_page(self, key: str) -> None:
        if key in ("files", "videos", "cues", "attention"):
            self.files.set_mode(key)
            page = self.files
        elif key == "album":
            page = self.album_page
        elif key in self.tools:
            page = self.tools[key]
        else:
            key, page = "albums", self.library
        self.stack.setCurrentWidget(page)
        self.page_key = key
        if key in BROWSE_PAGES:
            self.browse = page
        self.sidebar.set_current(key if key != "album" else None)
        self._apply_inspector()
        page.on_show()

    def show_tool(self, key: str, items: list[FileItem] | None = None, title: str | None = None) -> None:
        page = self.tools[key]
        if items is None:
            items, title = self.target_items(), self.context_title()
        verb = {"quality": "check", "extract": "split", "rename": "rename", "loudness": "measure"}.get(key, "work on")
        page.set_scope(self.without_sacd(items, verb), title or "")
        self.show_page(key)

    def open_album(self, album: Album) -> None:
        album = self._by_key.get(album.key, album)
        self.album_page.set_album(album, keep_selection=False)
        self.album_page.scroll.verticalScrollBar().setValue(0)
        self.show_page("album")
        k = repr(album.key)
        rec = [k] + [x for x in self.settings.recent_albums if x != k]
        self.settings.recent_albums = rec[:8]
        self._update_recent()

    def reveal_item(self, it: FileItem) -> None:
        """Open the album a file belongs to and select it there."""
        for a in self.albums:
            if it in a.items or it in a.cues:
                self.open_album(a)
                if it in a.items:
                    self.album_page.tracks.select_items([it])
                return
        self.show_page("files")
        self.files.select_items([it])

    def open_suggestion(self, sug) -> None:
        if sug.key == "fake":
            self.show_tool("quality", sug.items, sug.title)
        elif sug.key in ("damaged", "unreadable"):
            self.show_page("attention")
        else:
            self.library.set_special(sug)
            self.show_page("albums")

    def _search(self, text: str) -> None:
        if self.stack.currentWidget() not in (self.library, self.files):
            self.show_page("albums")
        self.library.set_query(text)
        self.files.set_query(text)

    def _update_recent(self) -> None:
        by = {repr(a.key): a for a in self.albums}
        self.sidebar.set_recent([by[k] for k in self.settings.recent_albums if k in by][:3])

    # ===================================================================== selection and context

    def selected_items(self) -> list[FileItem]:
        return self.browse.selected_items()

    def without_sacd(self, items: list[FileItem], verb: str) -> list[FileItem]:
        """These items without SACD disc images and their tracks, which only playback reads for now. Says so when
        some were left out."""
        ok = [i for i in items if not is_sacd_item(i)]
        if len(ok) < len(items):
            self.notify(f"Tonearm plays SACD disc images, but can't {verb} them yet.", "warn")
        return ok

    def target_items(self, kinds: set[str] | None = None) -> list[FileItem]:
        """What actions apply to: the selection in the current view, or everything shown there."""
        items = self.browse.context_items()
        return [i for i in items if kinds is None or i.kind in kinds]

    def context_title(self) -> str:
        return self.browse.context_title()

    def selection_changed(self, page) -> None:
        if page is self.stack.currentWidget():
            self._sel_timer.start()

    def context_changed(self) -> None:
        pass

    def set_inspector_visible(self, visible: bool) -> None:
        self.settings.show_details = bool(visible)
        self.act_details.setChecked(bool(visible))
        self._apply_inspector()

    def set_queue_visible(self, visible: bool) -> None:
        visible = bool(visible) and self.playback.active
        self.queue_panel.setVisible(visible)
        for w in (self.player_bar.btn_queue, self.act_queue):
            w.blockSignals(True)
            w.setChecked(visible)
            w.blockSignals(False)
        self._apply_inspector()

    def _open_playing_album(self) -> None:
        it = self.playback.current
        if it is not None:
            self.reveal_item(it)

    def album_of(self, item) -> Album | None:
        for a in self.albums:
            if any(i is item for i in a.items):
                return a
        return None

    def _play_pause_key(self) -> None:
        """Space plays and pauses, except where it means something else: a focused button or list box."""
        w = QApplication.focusWidget()
        if isinstance(w, QAbstractButton) and w.isVisible() and w is not self.player_bar.btn_play:
            w.click()
            return
        if isinstance(w, QComboBox) and w.isVisible():
            w.showPopup()
            return
        self.playback.toggle()

    def _playback_changed(self) -> None:
        pb = self.playback
        self.act_play.setText("Pause" if pb.playing else "Play")
        self.act_bitperfect.setChecked(pb.bitperfect)
        self.act_shuffle.setChecked(pb.queue.shuffle)
        for mode, a in self.repeat_acts.items():
            a.setChecked(pb.queue.repeat == mode)
        if not pb.active and self.queue_panel.isVisible():
            self.set_queue_visible(False)

    def _apply_inspector(self) -> None:
        page = self.stack.currentWidget()
        show = self.settings.show_details and page in (self.album_page, self.files) and not self.queue_panel.isVisible()
        self.inspector.setVisible(show)
        self.album_page.btn_panel.setVisible(not self.settings.show_details)
        if show:
            self._update_inspector()

    def _update_inspector(self) -> None:
        if not self.inspector.isVisible():
            return
        page = self.stack.currentWidget()
        if page in (self.album_page, self.files):
            self.inspector.show_items(page.selected_items())

    # ===================================================================== albums

    def _schedule_regroup(self) -> None:
        # A rebuild holds the window for as long as it takes, and while a big library loads they come one after
        # another: wait at least 3x as long as the last one took, so they never take over the window.
        if not self._regroup_timer.isActive():
            self._regroup_timer.start(max(250, int(self._regroup_cost * 3000)))

    def _regroup(self) -> None:
        t0 = time.perf_counter()
        try:
            self._rebuild_albums()
        finally:
            self._regroup_cost = time.perf_counter() - t0

    def _rebuild_albums(self) -> None:
        self.albums = group_albums(self.model.items)
        self._by_key = {a.key: a for a in self.albums}
        self.library.set_albums(self.albums)
        cur = self.album_page.album
        if cur is not None:
            new = self._by_key.get(cur.key)
            if new is None and cur.items:
                new = next((a for a in self.albums if cur.items[0] in a.items), None)
            if new is not None:
                self.album_page.set_album(new)
            elif self.stack.currentWidget() is self.album_page:
                self.album_page.album = None
                self.show_page("albums")
        self.files.refresh()
        self._update_recent()
        self._soft_refresh()

    def _soft_refresh(self) -> None:
        items = self.model.items
        self.sidebar.set_counts({
            "albums": len(self.albums), "files": len(items),
            "videos": sum(1 for i in items if i.kind == "video"),
            "cues": sum(1 for i in items if i.kind == "cue"),
            "attention": sum(1 for i in items if needs_attention(i))})
        self.library.set_suggestions(suggestions(self.albums, items))
        self.library.grid.viewport().update()
        if self.files.mode == "attention":
            self.files.refresh()
        if self.album_page.album is not None:
            self.album_page._chips(self.album_page.album)
        self._update_inspector()

    # ===================================================================== adding and removing

    def add_paths(self, paths, remember: bool = True) -> None:
        paths = [str(p) for p in paths]
        if not paths:
            return
        p0 = Path(paths[0])
        self.settings.last_dir = str(p0 if p0.is_dir() else p0.parent)

        def scan():
            try:
                found = expand(paths, cue=True, sacd=True)
            except Exception:
                found = []
            self.scanned.emit(found, paths if remember else None)

        threading.Thread(target=scan, daemon=True).start()

    def _scanned(self, found, given) -> None:
        excluded = set(self.settings.library_excluded)
        if given is None:
            found = [f for f in found if str(f) not in excluded]
        else:
            forget_folder_images({os.path.dirname(str(f)) for f in found})    # added again: look for cover.jpg again
            self._schedule_regroup()
        new = self.model.add_paths(found)
        if given is not None:
            if self.settings.remember_library:
                lib = list(self.settings.library)
                for p in given:
                    if p not in lib:
                        lib.append(p)
                self.settings.library = lib
                gone = {str(f) for f in found}
                self.settings.library_excluded = [x for x in self.settings.library_excluded if x not in gone]
            if new:
                self.notify(f"Added {count(len(new))}.")
            else:
                self.notify("No new audio, video or cue files there.", "warn")

    def _restore_library(self) -> None:
        if self.settings.remember_library and self.settings.library:
            roots = [p for p in self.settings.library if Path(p).exists()]
            if roots:
                self.add_paths(roots, remember=False)

    def add_dialog(self) -> None:
        m = QMenu(self)
        m.addAction("Add files…", self.add_files_dialog)
        m.addAction("Add a folder…", self.add_folder_dialog)
        m.exec(QCursor.pos())

    def add_files_dialog(self) -> None:
        patterns = " ".join(f"*{e}" for e in sorted(MEDIA_EXTENSIONS | CUE_EXTENSIONS))
        files, _ = QFileDialog.getOpenFileNames(self, "Add files", self.settings.last_dir or str(Path.home() / "Music"),
                                                f"Audio, video and cue files ({patterns});;All files (*)")
        if files:
            self.add_paths(files)

    def add_folder_dialog(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Add a folder", self.settings.last_dir or str(Path.home() / "Music"))
        if d:
            self.add_paths([d])

    def remove_items(self, items: list[FileItem]) -> None:
        if self.busy:
            self.notify("Wait for the current job to finish before removing files.", "warn")
            return
        items = list(dict.fromkeys(items))
        if not items:
            return
        self.model.remove(items)
        lib = set(self.settings.library)
        removed = {str(i.path) for i in items}
        self.settings.library = [p for p in self.settings.library if p not in removed]
        excl = set(self.settings.library_excluded)
        for p in removed:
            if p not in lib:
                excl.add(p)
        self.settings.library_excluded = sorted(excl)
        self.notify(f"Removed {count(len(items))} from Tonearm. The files are still on disk.")

    def remove_selected(self) -> None:
        if self._overlays or self.sidebar.search.hasFocus():
            return
        items = self.selected_items()
        if items:
            self.remove_items(items)

    def clear_all(self) -> None:
        if self.busy or not self.model.items:
            return
        if ask(self, "Remove everything from Tonearm?", "Your files stay where they are on disk; Tonearm just "
                                                        "forgets them.", "Remove everything", danger=True):
            self.model.clear()
            self.settings.library, self.settings.library_excluded = [], []
            self.album_page.album = None
            self.show_page("albums")

    def reveal(self, path) -> None:
        if path is None:
            return
        path = Path(path)
        target = path if path.is_dir() else path.parent
        if self.is_mac and path.exists():
            import subprocess
            subprocess.Popen(["open", "-R", str(path)])
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    # -- drag and drop
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and not self._overlays:
            e.acceptProposedAction()
            self.drop_hint.setGeometry(self.rect())
            self.drop_hint.show()
            self.drop_hint.raise_()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self.drop_hint.hide()

    def dropEvent(self, e):
        self.drop_hint.hide()
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            e.acceptProposedAction()
            self.add_paths(paths)

    # ===================================================================== messages

    def log(self, message: str) -> None:
        for line in str(message).rstrip().splitlines():
            self.log_window.append(line)

    def notify(self, message: str, level: str = "") -> None:
        self.log(message)
        self.jobbar.flash(message, level)

    def show_log(self) -> None:
        self.log_window.show()
        self.log_window.raise_()
        self.log_window.activateWindow()

    def open_settings(self, tab: int = 0) -> None:
        sheet = SettingsSheet(self, tab)
        sheet.exec()
        self.playback.apply_tool_paths()

    def apply_accent(self, key: str) -> None:
        app = QApplication.instance()
        theme.refresh(app, key)
        self.sidebar.refresh_brand()
        self.jobbar._set_colors("ok")
        self.covers.forget()
        for w in self.findChildren(QWidget):
            w.update()

    def check_tools(self) -> None:
        missing = [n for n in ("ffmpeg", "ffprobe") if not find_tool(n, required=False)]
        if missing:
            self.notify(f"{' and '.join(missing)} not found. {INSTALL_HINTS['ffmpeg']}", "error")
            if ask(self, "FFmpeg is needed",
                   f"{APP_NAME} uses FFmpeg for everything that touches audio, and it isn't installed (or can't be "
                   f"found). {INSTALL_HINTS['ffmpeg']} If it's installed somewhere unusual, set its location in "
                   "Settings, Tools.", "Open Settings", "Later"):
                self.open_settings(tab=1)

    # -- overlays
    def overlay_opened(self, o) -> None:
        self._overlays.append(o)
        self.root.setEnabled(False)

    def overlay_closed(self, o) -> None:
        if o in self._overlays:
            self._overlays.remove(o)
        if not self._overlays:
            self.root.setEnabled(True)

    # ===================================================================== running work

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.act_remove.setEnabled(not busy)

    def _start_or_queue(self, starter, title: str) -> None:
        if self.busy:
            self._queue.append(starter)
            self.notify(f"{title} will start when the current job finishes.")
            self.log(f"Queued: {title}")
            return
        starter()

    def _next_in_queue(self) -> None:
        if self._queue and not self.busy:
            starter = self._queue.pop(0)
            QTimer.singleShot(0, starter)

    def run_batch(self, title: str, prepare, describe, on_finished=None, *, done_title: str | None = None,
                  working: str = "Working…", summarize=None, cover=None, action=None, writes=None) -> None:
        """Run file jobs in parallel. describe(result, item) returns (status, level[, detail]). `writes`: the files
        the jobs change, which the player lets go of while they run."""
        self._start_or_queue(lambda: self._run_batch(title, prepare, describe, on_finished, done_title, working,
                                                     summarize, cover, action, writes), title)

    def _run_batch(self, title, prepare, describe, on_finished, done_title, working, summarize, cover, action,
                   writes=None):
        self._set_busy(True)
        if writes:
            self.playback.hold(writes)
        th = BatchThread(prepare, self.settings.jobs, self)
        self._thread = th
        t0 = time.monotonic()
        st = {"pairs": [], "finished": 0, "ok": 0, "failed": 0, "skipped": 0, "stopped": 0, "verified": 0,
              "current": None, "results": []}
        self.jobbar.start(title, cover)

        def caption():
            n, f = len(st["pairs"]), st["finished"]
            text = f"{f} of {n} done"
            v = st["verified"]
            if v and v == f:
                text += ", verified bit-perfect" if f == 1 else (", both verified bit-perfect" if f == 2
                                                                  else ", all verified bit-perfect")
            if st["failed"]:
                text += f", {st['failed']} failed"
            if st["skipped"]:
                text += f", {st['skipped']} skipped"
            self.jobbar.set_caption(text)

        def prepared(pairs):
            st["pairs"] = pairs
            for it, _ in pairs:
                self.model.set_status(it, "Waiting", "idle")
            caption()
            if not pairs:
                self.notify("Nothing to do.", "warn")

        def started(i):
            it = st["pairs"][i][0]
            st["current"] = i
            self.model.set_status(it, working, "busy")
            self.jobbar.set_current(it.path.name)

        def progress(i, f):
            it = st["pairs"][i][0]
            self.model.set_status(it, f"{working.rstrip('…')}, {int(f * 100)}%", "busy")
            if st["current"] == i:
                self.jobbar.set_current(f"{it.path.name}, {int(f * 100)}%")

        def done(i, res):
            it = st["pairs"][i][0]
            st["finished"] += 1
            if res.cancelled:
                st["stopped"] += 1
                self.model.set_status(it, "Stopped", "idle")
            elif res.skipped:
                st["skipped"] += 1
                self.model.set_status(it, f"Skipped: {res.error}", "warn")
            elif res.ok:
                st["ok"] += 1
                try:
                    out = describe(res, it)
                except Exception as e:  # never let a status message break the batch
                    out = (f"Done ({e})", "ok")
                if out[0] == "Verified bit-perfect":
                    st["verified"] += 1
                st["results"].append((it, out))
                self.model.set_status(it, *out)
            else:
                st["failed"] += 1
                self.model.set_status(it, f"Failed: {res.error}", "error", res.error or "")
                self.log(f"{it.path.name}: {res.error}")
            caption()

        def failed(msg):
            st["failed"] += 1
            self.notify(f"{title} failed: {msg}", "error")

        def finished():
            self._set_busy(False)
            self._thread = None
            th.deleteLater()
            n = len(st["pairs"])
            secs = time.monotonic() - t0
            level = "error" if st["failed"] else ("warn" if st["skipped"] or st["stopped"] else "ok")
            if summarize is not None and n:
                try:
                    summary = summarize(st)
                except Exception as e:
                    summary = str(e)
            else:
                parts = [f"{st['ok']} done"]
                for k, w in (("skipped", "skipped"), ("failed", "failed"), ("stopped", "stopped")):
                    if st[k]:
                        parts.append(f"{st[k]} {w}")
                summary = ", ".join(parts)
            if n or st["failed"]:
                self.jobbar.finish(done_title or f"{title} finished", f"{count(n)} in {_duration(secs)}", summary,
                                   level)
                self.log(f"{done_title or title}: {summary}")
            else:
                self.jobbar.idle()
            self.model.cache.save()
            if on_finished and not th.cancel.cancelled:
                on_finished()
            if writes:
                self.playback.unhold()
            self._next_in_queue()

        th.prepared.connect(prepared)
        th.job_started.connect(started)
        th.job_progress.connect(progress)
        th.job_log.connect(lambda i, m: self.log(m))
        th.job_done.connect(done)
        th.overall.connect(self.jobbar.set_progress)
        th.failed.connect(failed)
        th.log.connect(self.log)
        th.finished.connect(finished)
        th.start()

    def run_task(self, title: str, fn, on_success, on_fail=None, *, done_title: str | None = None,
                 writes=None) -> None:
        self._start_or_queue(lambda: self._run_task(title, fn, on_success, on_fail, done_title, writes), title)

    def _run_task(self, title, fn, on_success, on_fail, done_title, writes=None):
        self._set_busy(True)
        if writes:
            self.playback.hold(writes)
        th = TaskThread(fn, self)
        self._thread = th
        result: dict = {}
        t0 = time.monotonic()
        self.jobbar.start(title)
        th.progress.connect(self.jobbar.set_progress)
        th.log.connect(self.log)
        th.succeeded.connect(lambda v: result.update(ok=v))
        th.failed.connect(lambda m: result.update(err=m))

        def finished():
            self._set_busy(False)
            self._thread = None
            th.deleteLater()
            if "ok" in result:
                self.jobbar.finish(done_title or f"{title}: done", f"In {_duration(time.monotonic() - t0)}", "", "ok")
                try:
                    on_success(result["ok"])
                except Exception as e:
                    import traceback
                    self.log(traceback.format_exc())
                    self.notify(f"{title}: {e}", "error")
            else:
                msg = result.get("err", "Stopped.")
                stopped = msg == "Stopped."
                self.jobbar.finish(f"{title}: stopped" if stopped else f"{title}: failed", msg, "",
                                   "warn" if stopped else "error")
                self.log(f"{title}: {msg}")
                if on_fail:
                    on_fail(msg)
            if writes:
                self.playback.unhold()
            self._next_in_queue()

        th.finished.connect(finished)
        th.start()

    def stop(self) -> None:
        dropped = len(self._queue)
        self._queue.clear()
        if self._thread is not None:
            self._thread.stop()
            self.jobbar.stopping()
        if dropped:
            self.log(f"Cancelled {count(dropped, 'queued job')}.")

    # ===================================================================== actions

    def open_convert(self, items: list[FileItem], album: Album | None = None):
        items = [i for i in items if i.kind in ("audio", "video")]
        n = len(items)
        items = self.without_sacd(items, "convert")
        if n and not items:
            return None
        if not items:
            self.notify("Add or select some audio or video files to convert.", "warn")
            return None
        sheet = ConvertSheet(self, items, album)
        sheet.show_sheet()
        return sheet

    def start_convert(self, items: list[FileItem], opts, album: Album | None = None) -> None:
        name = FORMAT_WORDS[opts.target][0]

        def prepare(cancel, log):
            from ..convert import Blocked, convert_file, plan_batch
            plans = plan_batch([i.path for i in items], opts, cancel)
            pairs = []
            for it, plan in zip(items, plans):
                if isinstance(plan, Exception):
                    pairs.append((it, Job(it.path.name, lambda ctx, e=plan: _raise(e), it.path)))
                elif plan.blocked:
                    pairs.append((it, Job(it.path.name, lambda ctx, m=plan.blocked: _raise(Blocked(m)), it.path)))
                elif plan.skip:
                    pairs.append((it, Job(it.path.name, lambda ctx, m=plan.skip: _raise(Skipped(m)), it.path)))
                else:
                    pairs.append((it, Job(it.path.name, lambda ctx, it=it, plan=plan:
                                          convert_file(it.path, opts, ctx, plan=plan), it.path)))
            return pairs

        outputs: list[Path] = []

        def describe(res, it):
            r = res.value
            outputs.append(r.dst)
            detail = f"Saved as {r.dst}" + "".join(f"\n• {w}" for w in r.warnings)
            if r.verified:
                return "Verified bit-perfect", "ok", detail
            if r.bit_perfect:
                return "Bit-perfect", "ok", detail
            if r.short:
                return f"Converted ({', '.join(r.short)})", "warn", detail
            return ("Converted, lossy copy" if r.lossy_output else "Converted"), "ok", detail

        word = "track" if all(i.kind == "audio" for i in items) else "file"

        def summarize(st):
            ok = st["ok"]
            text = f"{count(ok, word)} converted to {name}"
            if st["verified"] and st["verified"] == ok:
                text += ", all verified bit-perfect" if ok > 2 else (", both verified bit-perfect" if ok == 2
                                                                     else ", verified bit-perfect")
            for k in ("skipped", "failed", "stopped"):
                if st[k]:
                    text += f", {st[k]} {k}"
            return text

        def finished():
            if outputs:
                folder = outputs[0].parent
                self.log(f"New files are in {folder}")

        cover = self.covers.pixmap(album, 48) if album is not None else None
        self.run_batch(f"Converting to {name}", prepare, describe, finished, done_title="Conversion finished",
                       working="Converting…", summarize=summarize, cover=cover)

    def open_details(self, items: list[FileItem], album: Album | None = None):
        items = [i for i in items if i.kind in ("audio", "video")]
        n = len(items)
        items = self.without_sacd(items, "edit the details of")
        if n and not items:
            return None
        if not items:
            self.notify("Select some audio files to edit their tags.", "warn")
            return None
        if album is None:
            for a in self.albums:
                if set(map(id, a.items)) == set(map(id, items)):
                    album = a
                    break
        sheet = DetailsSheet(self, items, album)
        sheet.show_sheet()
        return sheet

    def write_tags(self, plan: list[tuple[FileItem, dict]], cover_action: str | None = None, cover=None) -> None:
        from .. import tags as tagmod
        if not plan:
            return
        id3v = self.settings.id3_version
        items = [it for it, _ in plan]

        def apply(path, changes):
            pictures = None
            if cover_action == "set" and cover is not None:
                ts = tagmod.read_tags(path)
                pictures = [cover] + [p for p in ts.pictures if p.type != 3]
            elif cover_action == "remove":
                ts = tagmod.read_tags(path)
                pictures = [p for p in ts.pictures if p.type != 3]
            return tagmod.update_tags(path, changes, pictures=pictures, id3_version=id3v)

        def prepare(cancel, log):
            return [(it, Job(it.path.name, lambda ctx, it=it, ch=ch: apply(it.path, ch), it.path)) for it, ch in plan]

        self.run_batch("Saving tags", prepare, lambda res, it: ("Tags saved" if res.value else "Tags unchanged", "ok"),
                       lambda: self.model.reload(items), done_title="Tags saved", working="Saving…",
                       summarize=lambda st: f"Tags written to {count(st['ok'])}"
                       + (f", {st['failed']} failed" if st["failed"] else ""), writes=[it.path for it in items])

    def _from_filenames(self) -> None:
        items = [i for i in self.target_items({"audio", "video"}) if i.taggable]
        if not items:
            self.notify("Select some files whose names hold their tags.", "warn")
            return
        sheet = FilenameSheet(self, items)
        if sheet.exec() and sheet.result_values:
            vals = sheet.result_values
            self.write_tags([(it, vals[it]) for it in items if it in vals])

    # -- checks
    def check_quality(self, items: list[FileItem], title: str = "", to_page: bool = True) -> None:
        from ..spectrum import analyze_authenticity
        media = [i for i in items if i.kind in ("audio", "video")]
        n = len(media)
        media = self.without_sacd(media, "check")
        if n and not media:
            return
        if not media:
            self.notify("Nothing to check here.", "warn")
            return
        if to_page:
            self.show_tool("quality", media, title)

        def prepare(cancel, log):
            return [(it, Job(it.path.name, lambda ctx, it=it: analyze_authenticity(it.path, cancel=ctx.cancel),
                             it.path)) for it in media]

        def describe(res, it):
            a = res.value
            if a.verdict not in ("suspect", "upsampled", "padded"):
                it.checks.pop("reviewed", None)       # nothing left to review
            self.model.set_checks(it, auth=auth_to_dict(a))
            status_from_checks(it)
            return it.status, it.level, it.detail

        def summarize(st):
            res = [it.checks.get("auth", {}).get("verdict") for it, _ in st["results"]]
            gen = res.count("genuine")
            lossy = res.count("lossy")
            dsd = res.count("dsd")
            flag = sum(1 for v in res if v in ("suspect", "upsampled", "padded"))
            other = len(res) - gen - lossy - dsd - flag
            parts = []
            if gen:
                parts.append(f"{gen} look{'s' if gen == 1 else ''} genuine")
            if lossy:
                parts.append(f"{lossy} lossy as expected")
            if dsd:
                parts.append(f"{dsd} DSD (check doesn't apply)")
            if other:
                parts.append(f"{other} can't tell")
            parts.append(f"{flag} worth a look")
            if st["failed"]:
                parts.append(f"{st['failed']} failed")
            return ", ".join(parts)

        self.run_batch("Checking quality", prepare, describe, done_title="Quality check finished",
                       working="Checking…", summarize=summarize)

    def verify_integrity(self, items: list[FileItem], title: str = "", to_page: bool = True) -> None:
        from ..verify import check_integrity
        media = self.without_sacd([i for i in items if i.kind in ("audio", "video")], "check")
        if not media:
            return
        if to_page:
            self.show_tool("quality", media, title)

        def prepare(cancel, log):
            return [(it, Job(it.path.name, lambda ctx, it=it: check_integrity(it.path, cancel=ctx.cancel), it.path))
                    for it in media]

        def describe(res, it):
            r = res.value
            self.model.set_checks(it, integrity=integrity_to_dict(r))
            return r.summary(), "ok" if r.ok else "error"

        def summarize(st):
            bad = sum(1 for it, _ in st["results"] if not it.checks.get("integrity", {}).get("ok", True))
            good = len(st["results"]) - bad
            return f"{good} decode cleanly" + (f", {bad} damaged" if bad else "") + \
                (f", {st['failed']} couldn't be read" if st["failed"] else "")

        self.run_batch("Verifying integrity", prepare, describe, done_title="Integrity check finished",
                       working="Verifying…", summarize=summarize)

    def mark_reviewed(self, items: list[FileItem]) -> None:
        n = 0
        for it in items:
            if it is None or not needs_attention(it):
                continue
            self.model.set_checks(it, reviewed=True)
            status_from_checks(it)
            self.model.set_status(it, it.status, it.level, it.detail)
            n += 1
        self.model.cache.save()
        if n:
            self.notify(f"Marked {count(n)} as reviewed.")
        self._soft_refresh()

    def show_spectrogram(self, it: FileItem) -> None:
        ctx = [i for i in self.target_items({"audio", "video"})]
        if it not in ctx:
            ctx = [it]
        self.show_tool("quality", ctx, self.context_title() if len(ctx) > 1 else it.title)
        self.quality.select(it)

    # -- loudness
    def measure_loudness(self, items: list[FileItem], title: str = "", opts=None, to_page: bool = False) -> None:
        from .. import loudness as L
        items = [i for i in items if i.kind == "audio"]
        n = len(items)
        items = self.without_sacd(items, "measure")
        if n and not items:
            return
        if not items:
            self.notify("Loudness works on audio files.", "warn")
            return
        if opts is None:
            s = self.settings
            opts = L.LoudnessOptions(album_mode=s.rg_album_mode, peak=s.rg_peak, write=s.rg_write,
                                     id3_version=s.id3_version)
        if self.stack.currentWidget() is not self.loudness:
            self.loudness.set_scope(items, title)     # so the Loudness page shows these results
        if to_page:
            self.show_page("loudness")
        measured: dict = {}

        def prepare(cancel, log):
            def job(ctx, it):
                m = L.measure(it.path, cancel=ctx.cancel, on_progress=ctx.progress, duration=it.duration)
                measured[id(it)] = m
                return m
            return [(it, Job(it.path.name, lambda ctx, it=it: job(ctx, it), it.path)) for it in items]

        def describe(res, it):
            m = res.value
            it.extra["lufs"] = m.integrated
            return (f"{m.integrated:.1f} LUFS".replace("-", "−") if m.integrated is not None else "Silent"), "busy"

        def finished():
            ms = [measured[id(i)] for i in items if id(i) in measured]
            if not ms:
                return

            def write(ctx):
                results = L.compute(ms, opts)
                if opts.write:
                    for r in results:
                        try:
                            L.write_result(r, opts.id3_version)
                        except Exception as e:
                            r.error = str(e)
                return results

            def show(results):
                by_path = {str(i.path): i for i in items}
                for r in results:
                    it = by_path.get(str(r.path))
                    if it is None:
                        continue
                    if r.error:
                        self.model.set_status(it, r.error, "warn")
                    else:
                        from .model import db
                        self.model.set_status(it, "ReplayGain written" if opts.write else "Measured", "ok",
                                              f"Track gain {db(r.track_gain)}")
                if opts.write:
                    self.model.reload(items)
                self.loudness.show_results(results)
                ok = sum(1 for r in results if not r.error)
                self.jobbar.finish("Loudness finished", f"{count(len(results), 'track')}",
                                   f"ReplayGain written to {count(ok, 'track')}" if opts.write
                                   else f"Measured {count(ok, 'track')}", "ok" if ok == len(results) else "warn")

            self.run_task("Writing ReplayGain tags" if opts.write else "Working out album loudness", write, show,
                          done_title="Loudness finished", writes=[i.path for i in items] if opts.write else None)

        self.run_batch("Measuring loudness", prepare, describe, finished, done_title="Loudness measured",
                       working="Measuring…")

    def clear_replaygain(self, items: list[FileItem]) -> None:
        from .. import loudness as L
        items = [i for i in items if i.taggable and i.kind == "audio"]
        if not items:
            return
        if not ask(self, "Remove ReplayGain tags?", f"This removes the loudness tags from {count(len(items))}. "
                                                    "The audio isn't touched.", "Remove tags"):
            return
        id3v = self.settings.id3_version

        def prepare(cancel, log):
            return [(it, Job(it.path.name, lambda ctx, it=it: L.clear_replaygain(it.path, id3v), it.path))
                    for it in items]

        self.run_batch("Removing ReplayGain tags", prepare,
                       lambda res, it: ("ReplayGain removed" if res.value else "No ReplayGain tags", "ok"),
                       lambda: self.model.reload(items), done_title="ReplayGain tags removed", working="Removing…",
                       writes=[it.path for it in items])

    # -- extract, split, export
    def extract_audio(self, videos: list[FileItem], opts) -> None:
        from ..extract import extract_audio
        if not videos:
            return
        outputs: list[Path] = []

        def prepare(cancel, log):
            return [(it, Job(it.path.name, lambda ctx, it=it: extract_audio(it.path, opts, ctx), it.path))
                    for it in videos]

        def describe(res, it):
            outputs.extend(res.value)
            return "Extracted: " + ", ".join(p.name for p in res.value), "ok"

        self.run_batch("Extracting audio", prepare, describe, lambda: self._offer_outputs(outputs),
                       done_title="Audio extracted", working="Extracting…",
                       summarize=lambda st: f"{count(len(outputs), 'new file')} from {count(st['ok'], 'video')}")

    def split_album(self, album: Album | None) -> None:
        if album is None:
            return
        self.split_items(album.cues or album.items)

    def split_items(self, items: list[FileItem], out_dir: Path | None = None, fmt: str = "same",
                    template: str = "", encoding: str = "auto") -> None:
        from .. import organize
        from ..split import SplitOptions, can_split, split_file
        items = self.without_sacd(items, "split")
        if not items:
            return
        opts = SplitOptions(out_dir=out_dir, lossless_format=fmt, template=template or organize.FILENAME_TEMPLATE,
                            id3_version=self.settings.id3_version, cue_encoding=encoding,
                            conflict=self.settings.conflict)
        outputs: list[Path] = []

        def prepare(cancel, log):
            pairs = []
            for it in items:
                if it.kind != "cue" and not can_split(it.path):
                    pairs.append((it, Job(it.path.name, lambda ctx: _raise(Skipped("no cue sheet or chapters")),
                                          it.path)))
                else:
                    pairs.append((it, Job(it.path.name, lambda ctx, it=it: split_file(it.path, opts, ctx), it.path)))
            return pairs

        def describe(res, it):
            r = res.value
            outputs.extend(r.outputs)
            if r.verified:
                return f"Split into {count(len(r.outputs), 'track')}, verified bit-perfect", "ok"
            return f"Split into {count(len(r.outputs), 'track')}" + (f" ({r.notes[0]})" if r.notes else ""), \
                "ok" if r.bit_perfect else "warn"

        self.run_batch("Splitting into tracks", prepare, describe, lambda: self._offer_outputs(outputs),
                       done_title="Split finished", working="Splitting…",
                       summarize=lambda st: f"{count(len(outputs), 'new track')}"
                       + (f", {st['skipped']} skipped" if st["skipped"] else "")
                       + (f", {st['failed']} failed" if st["failed"] else ""))

    def _offer_outputs(self, outputs: list[Path]) -> None:
        if not outputs:
            return
        folder = outputs[0].parent
        self.log(f"New files are in {folder}")
        if ask(self, f"Add the {count(len(outputs), 'new file')} to Tonearm?",
               f"They were saved in {folder}.", "Add them", "Not now"):
            self.add_paths([str(p) for p in outputs])

    def export_covers(self, items: list[FileItem], out_dir: Path | None = None, per_folder: bool = True) -> None:
        from ..extract import export_covers
        media = [i for i in items if i.kind in ("audio", "video")]
        if not media:
            return
        paths = [i.path for i in media]

        def done(r):
            msg = f"Saved {count(len(r.written), 'image')}"
            if r.without_art:
                msg += f"; {count(len(r.without_art))} had no cover art"
            if r.skipped_existing:
                msg += f"; {len(r.skipped_existing)} kept because a different image already exists"
            self.notify(msg + ".", "ok" if r.written else "warn")
            for p in r.written:
                self.log(f"Saved {p}")
            forget_folder_images(Path(p).parent for p in r.written)
            self._schedule_regroup()

        self.run_task("Saving cover art", lambda ctx: export_covers(paths, out_dir=out_dir, per_folder=per_folder),
                      done, done_title="Cover art saved")

    def export_list(self, items: list[FileItem], fmt: str = "csv") -> None:
        from ..extract import export_table
        media = [i for i in items if i.kind in ("audio", "video")]
        if not media:
            return
        start = str(Path(self.settings.last_dir or Path.home()) / f"tonearm-export.{fmt}")
        fn, _ = QFileDialog.getSaveFileName(self, f"Export list as {fmt.upper()}", start, f"{fmt.upper()} (*.{fmt})")
        if not fn:
            return
        paths = [i.path for i in media]
        self.run_task(f"Exporting {fmt.upper()}", lambda ctx: export_table(paths, fn, fmt),
                      lambda p: self.notify(f"Exported {count(len(paths))} to {Path(p).name}.", "ok"),
                      done_title="List exported")

    # -- rename
    def apply_renames(self, plan, copy: bool, cleanup: bool, page) -> None:
        from .. import organize
        items = {str(i.path): i for i in self.model.items}
        state = {}

        def run(ctx):
            state["log"] = organize.apply_renames(plan, copy=copy, remove_empty_dirs=cleanup)
            return plan

        def done(result):
            for r in result:
                it = items.get(str(r.src))
                if it and r.note == "moved":
                    self.model.move_item(it, r.dst)
                    self.model.set_status(it, f"Moved to {r.dst.name}", "ok")
                elif it and r.note == "copied":
                    self.model.set_status(it, f"Copied to {r.dst}", "ok")
            self._remember_moves({str(r.src): str(r.dst) for r in result if r.note == "moved"})
            forget_folder_images()
            page.renamed(state.get("log"))
            self.notify(f"{count(len(result))} {'copied' if copy else 'renamed'}.", "ok")
            self._schedule_regroup()

        self.run_task("Renaming", run, done, done_title="Renamed",
                      writes=None if copy else [r.src for r in plan])

    def undo_renames(self, log: Path, page) -> None:
        from .. import organize
        entries = json.loads(Path(log).read_text(encoding="utf-8"))
        by_dst = {e["dst"]: e["src"] for e in entries}

        def done(problems):
            moved = {}
            for it in list(self.model.items):
                src = by_dst.get(str(it.path))
                if src and Path(src).exists():
                    moved[str(it.path)] = src
                    self.model.move_item(it, Path(src))
                    self.model.set_status(it, "Name restored", "ok")
            self._remember_moves(moved)
            forget_folder_images()
            page.renamed(None)
            self.notify("Undo finished." if not problems else f"Undo finished with {count(len(problems), 'problem')}.",
                        "ok" if not problems else "warn")
            for p in problems:
                self.log(p)
            self._schedule_regroup()

        self.run_task("Undoing rename", lambda ctx: organize.undo(log), done, done_title="Rename undone",
                      writes=list(by_dst))

    def _remember_moves(self, moves: dict[str, str]) -> None:
        """Keep the remembered library pointing at files that were moved."""
        if not moves or not self.settings.remember_library:
            return
        lib = list(self.settings.library)
        folders = [Path(p) for p in lib if Path(p).is_dir()]
        for src, dst in moves.items():
            if src in lib:                                   # a file the user added on its own
                lib[lib.index(src)] = dst
            elif not any(Path(dst).is_relative_to(f) for f in folders):
                lib.append(dst)                              # moved outside every remembered folder
        self.settings.library = list(dict.fromkeys(lib))

    # ===================================================================== closing

    def closeEvent(self, e):
        if self.busy:
            if not ask(self, "Stop and quit?", "A job is still running. Stop it and quit?", "Stop and quit"):
                e.ignore()
                return
            self.stop()
            if self._thread is not None:
                self._thread.wait(5000)
        self.settings.window_geometry = bytes(self.saveGeometry().toBase64()).decode()
        self.settings.save()
        self.media_keys.close()
        self.playback.shutdown()
        self.model.shutdown()
        self.covers.shutdown()
        self.spectrograms.shutdown()
        self.log_window.close()
        super().closeEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.drop_hint.isVisible():
            self.drop_hint.setGeometry(self.rect())


def _duration(secs: float) -> str:
    if secs < 60:
        return f"{max(1, round(secs))} second{'s' if round(secs) != 1 else ''}"
    m = round(secs / 60)
    return f"{m} minute{'s' if m != 1 else ''}" if m < 60 else f"{secs / 3600:.1f} hours"


class _OpenFiles(QObject):
    """macOS 'Open With…' / dropping files on the Dock icon."""

    def __init__(self, window: MainWindow):
        super().__init__()
        self.window = window

    def eventFilter(self, obj, event):
        if event.type() == QEvent.FileOpen:
            self.window.add_paths([event.file()])
            return True
        return False


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    QApplication.setApplicationName(APP_NAME)
    QApplication.setOrganizationName(APP_NAME)
    app = QApplication(argv)
    app.setWindowIcon(app_icon())
    s = Settings.load()
    theme.apply(app, s.accent)
    w = MainWindow()
    opener = _OpenFiles(w)
    app.installEventFilter(opener)
    w.show()
    if len(argv) > 1:
        w.add_paths(argv[1:])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
