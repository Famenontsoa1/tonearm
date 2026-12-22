import os
import time
from pathlib import Path

import pytest

from tonearm.cli import main


def test_cli_end_to_end(media, copy, tmp_path, capsys):
    src = copy(media["wav24"], folder="in")
    assert main(["doctor"]) in (0, 1)
    assert main(["info", str(src)]) == 0
    assert "24-bit / 96 kHz" in capsys.readouterr().out
    assert main(["convert", str(src), "--to", "flac", "-o", str(tmp_path / "out")]) == 0
    assert "verified bit-perfect" in capsys.readouterr().out
    assert main(["convert", str(src), "--to", "mp3", "--strict", "-o", str(tmp_path / "out")]) == 1
    assert main(["verify", str(tmp_path / "out")]) == 0
    assert main(["tags", "set", str(tmp_path / "out"), "--title", "T", "--artist", "A"]) == 0
    assert main(["rename", str(tmp_path / "out"), "--dest", str(tmp_path / "lib"), "--dry-run"]) == 0
    assert "A/Unknown Album/T.flac" in capsys.readouterr().out


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        pytest.skip("PySide6 not installed")
    app = QApplication.instance() or QApplication([])
    from tonearm.desktop import theme
    theme.apply(app, "teal")
    return app


@pytest.fixture
def window(qapp):
    from tonearm.desktop.app import MainWindow
    w = MainWindow()
    w.show()

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            qapp.processEvents()
            time.sleep(0.02)

    def wait_loaded(n, limit=20):
        end = time.time() + limit
        while time.time() < end and (len(w.model.items) < n or not all(i.loaded for i in w.model.items)):
            pump(0.05)
        pump(0.4)                     # let albums regroup

    def wait_idle(limit=90):
        end = time.time() + limit
        pump(0.2)
        while (w.busy or w._queue) and time.time() < end:
            pump(0.05)
        pump(0.2)

    w.pump, w.wait_loaded, w.wait_idle = pump, wait_loaded, wait_idle
    yield w
    w.close()


def test_cli_check_carries_on_past_damaged_files(media, copy, tmp_path, capsys):
    from conftest import write_dsf
    broken = tmp_path / "in" / "01 broken.flac"
    broken.parent.mkdir()
    broken.write_bytes(os.urandom(5000))
    copy(media["flac16"], "02 good.flac", folder="in")
    write_dsf(tmp_path / "in" / "03 dsd.dsf")
    assert main(["check", str(tmp_path / "in")]) == 1
    out = capsys.readouterr().out
    assert "ERR  01 broken.flac: Can't" in out
    assert "02 good.flac:" in out and "DSD  03 dsd.dsf: DSD64 file." in out
    assert "1 file couldn't be checked." in out


def test_cover_cache_reads_embedded_covers_from_the_file(qapp, media, copy):
    from tonearm import tags as T
    from tonearm.desktop.albums import CoverCache
    from tonearm.library import FileItem, group_albums, load_item
    f = copy(media["flac16"])
    T.update_tags(f, {"album": "A", "albumartist": "B"}, pictures=[T.Picture.from_file(media["cover"])])
    album = group_albums([load_item(FileItem(f, "audio"))])[0]
    cc = CoverCache()
    end = time.time() + 5
    while cc.image(album) is None and time.time() < end:
        qapp.processEvents()
        time.sleep(0.02)
    img = cc.image(album)
    cc.shutdown()
    assert img is not None and (img.width(), img.height()) == (80, 60)


def test_cover_cache_keeps_big_covers_at_display_size(qapp, media, copy, tmp_path):
    from PySide6.QtGui import QColor, QImage
    from tonearm import tags as T
    from tonearm.desktop.albums import CoverCache
    from tonearm.library import FileItem, group_albums, load_item
    big = QImage(1200, 800, QImage.Format_RGB32)
    big.fill(QColor("teal"))
    assert big.save(str(tmp_path / "big.jpg"), "JPEG")
    f = copy(media["flac16"], folder="A")
    T.update_tags(f, {"album": "A", "albumartist": "B"}, pictures=[T.Picture.from_file(tmp_path / "big.jpg")])
    g = copy(media["flac16"], folder="B")
    T.update_tags(g, {"album": "B", "albumartist": "B"})
    big.save(str(tmp_path / "B" / "cover.png"), "PNG")
    albums = group_albums([load_item(FileItem(f, "audio")), load_item(FileItem(g, "audio"))])
    cc = CoverCache()
    end = time.time() + 5
    while any(cc.image(a) is None for a in albums) and time.time() < end:
        qapp.processEvents()
        time.sleep(0.02)
    sizes = [(cc.image(a).width(), cc.image(a).height()) for a in albums]
    cc.shutdown()
    assert sizes == [(540, 360), (540, 360)]            # fills a 360 px square, aspect ratio kept


def test_cover_and_spectrogram_caches_stay_bounded(qapp, monkeypatch):
    from PySide6.QtGui import QImage
    from tonearm.desktop.albums import CoverCache
    from tonearm.desktop.toolpages import Spectrograms
    monkeypatch.setattr(CoverCache, "MAX_IMAGES", 5)
    cc = CoverCache()
    for i in range(20):
        cc._store(((i,), QImage(4, 4, QImage.Format_ARGB32)))
    assert list(cc._images) == [(i,) for i in range(15, 20)]
    cc.shutdown()
    sp = Spectrograms()
    runs = []
    monkeypatch.setattr("tonearm.spectrum.spectrogram_png", lambda *a, **k: runs.append(a))
    sp._pending.add("old")
    sp._render(Path("old.flac"), "old")          # nobody has asked for it lately: no FFmpeg run
    assert runs == [] and "old" not in sp._pending
    sp.shutdown()


def test_gui_shows_loaded_files_in_batches(window, media, copy, tmp_path):
    w = window
    batches = []
    w.model.items_loaded.connect(lambda items: batches.append(len(items)))
    for n in range(12):
        copy(media["flac16"], name=f"{n:02d}.flac", folder="lib")
    w.add_paths([str(tmp_path / "lib")])
    w.wait_loaded(12)
    assert sum(batches) == 12 and len(batches) <= 3            # not one hand-over per file
    assert all(i.format == "FLAC" for i in w.model.items) and len(w.albums) == 1
    w.model.reload(w.model.items[:2])
    w.wait_loaded(12)
    assert batches[-1] == 2


def test_gui_looks_for_a_new_cover_when_a_folder_is_added_again(window, media, copy, tmp_path):
    from tonearm import tags as T
    w = window
    f = copy(media["flac16"], folder="Album")
    T.update_tags(f, {"album": "A", "albumartist": "B"})
    w.add_paths([str(tmp_path / "Album")])
    w.wait_loaded(1)
    assert not w.albums[0].has_cover
    (tmp_path / "Album" / "cover.jpg").write_bytes(media["cover"].read_bytes())
    w.add_paths([str(tmp_path / "Album")])
    w.pump(0.8)
    assert len(w.model.items) == 1 and w.albums[0].has_cover


def test_gui_converts_files(window, media, copy, tmp_path):
    w = window
    a = copy(media["wav24"], folder="lib")
    b = copy(media["mp3"], folder="lib")
    w.add_paths([str(tmp_path / "lib")])
    w.wait_loaded(2)
    assert sorted(i.format for i in w.model.items) == ["MP3", "WAV"]
    sheet = w.open_convert(w.model.items)
    assert sheet is not None and sheet.go.isEnabled()
    sheet._target("flac")
    sheet.dest.set_value("folder")
    sheet.folder.set_path(str(tmp_path / "out"))
    sheet._update()
    assert "lossy already" in sheet.msg.text()          # the promise line warns about the MP3
    sheet.start()
    w.wait_idle()
    statuses = {i.path.name: (i.level, i.status) for i in w.model.items}
    assert statuses[a.name] == ("ok", "Verified bit-perfect")
    assert statuses[b.name][0] == "warn" and "lossy source" in statuses[b.name][1]
    assert (tmp_path / "out" / f"{a.stem}.flac").exists()
    assert "Conversion finished" in w.jobbar.title.text()


def test_gui_convert_sheet_blocks_lossy_in_strict_mode(window, media, copy, tmp_path):
    w = window
    copy(media["flac16"], folder="lib")
    w.add_paths([str(tmp_path / "lib")])
    w.wait_loaded(1)
    sheet = w.open_convert(w.model.items)
    sheet._target("flac")
    assert "stays bit-perfect" in sheet.msg.text() and sheet.go.isEnabled()
    sheet.strict.setChecked(True)
    sheet._target("mp3")
    assert not sheet.go.isEnabled() and "nothing would be converted" in sheet.msg.text()
    sheet.reject()
    assert not w._overlays


def test_gui_groups_albums_and_edits_details(window, media, copy, tmp_path):
    from tonearm import tags as T
    w = window
    paths = [copy(media["flac16"], name=f"{n:02d} - Song {n}.flac", folder="Artist/Record") for n in (1, 2, 3)]
    for n, p in enumerate(paths, 1):
        T.update_tags(p, {"album": "Record", "albumartist": "Artist", "artist": "Artist", "title": f"Song {n}",
                          "tracknumber": str(n)})
    copy(media["mp3"], folder="Loose")
    w.add_paths([str(tmp_path / "Artist"), str(tmp_path / "Loose")])
    w.wait_loaded(4)
    albums = {a.title: a for a in w.albums}
    assert set(albums) == {"Record", "Loose"}
    rec = albums["Record"]
    assert [i.title for i in rec.items] == ["Song 1", "Song 2", "Song 3"] and rec.badge() == "16/44.1"
    w.open_album(rec)
    assert w.album_page.title.text() == "Record" and w.album_page.tracks.model_.rowCount() == 3
    sheet = w.open_details(rec.items, album=rec)
    sheet.fields["genre"].edit.setText("Jazz")
    sheet.fields["genre"]._edited()
    sheet.rows[1].set("title", "Second Song")
    sheet._number()
    sheet.save()
    w.wait_idle()
    w.pump(0.6)
    ts = T.read_tags(paths[1])
    assert ts.get("genre") == "Jazz" and ts.get("title") == "Second Song"
    assert ts.first("tracknumber") == "2" and ts.first("tracktotal") == "3"
    assert T.read_tags(paths[0]).get("genre") == "Jazz"
    # the album page follows the album after the files are re-read
    assert w.album_page.album is not None and w.album_page.album.title == "Record"


def test_gui_quality_check_and_library_persistence(window, media, copy, tmp_path):
    w = window
    copy(media["flac16"], folder="lib")
    copy(media["mp3"], folder="lib")
    w.add_paths([str(tmp_path / "lib")])
    w.wait_loaded(2)
    w.check_quality(list(w.model.items), "lib")
    w.wait_idle()
    assert w.stack.currentWidget() is w.quality
    verdicts = {i.path.suffix: i.checks.get("auth", {}).get("verdict") for i in w.model.items}
    assert verdicts[".mp3"] == "lossy" and verdicts[".flac"] in ("genuine", "inconclusive")
    assert "checked" in w.quality.sub.text()
    w.close()
    # the folder is remembered, and so are the check results
    from tonearm.desktop.app import MainWindow
    w2 = MainWindow()
    try:
        end = time.time() + 20
        while time.time() < end and (len(w2.model.items) < 2 or not all(i.loaded for i in w2.model.items)):
            w.pump(0.05)
        assert len(w2.model.items) == 2
        assert all(i.checks.get("auth") for i in w2.model.items)
    finally:
        w2.close()


def test_album_grouping_rules():
    from pathlib import Path as P
    from tonearm import tags as T
    from tonearm.library import FileItem, group_albums

    def item(path, **tags):
        ts = T.TagSet()
        for k, v in tags.items():
            ts.set(k, v)
        it = FileItem(P(path), "audio", tags=ts, loaded=True)
        return it

    items = [
        item("/m/A/1.flac", album="X", albumartist="Various Artists", artist="One", tracknumber="2"),
        item("/m/A/2.flac", album="X", albumartist="Various Artists", artist="Two", tracknumber="1"),
        item("/m/B/1.flac", album="X", albumartist="Various Artists", artist="Three", tracknumber="3"),
        item("/m/C/1.mp3", album="Y", artist="Solo"),
        item("/m/D/1.mp3", album="Y", artist="Solo"),
        item("/m/E/untagged.wav"),
    ]
    albums = {(a.title, str(a.folder)): a for a in group_albums(items)}
    x = next(a for a in albums.values() if a.title == "X")
    assert len(x.items) == 3 and x.artist == "Various Artists"       # album artist joins folders
    assert [i.path.name for i in x.items][:2] == ["2.flac", "1.flac"]  # ordered by track number
    ys = [a for a in albums.values() if a.title == "Y"]
    assert len(ys) == 2                                               # no album artist: one per folder
    e = next(a for a in albums.values() if a.title == "E")
    assert e.artist == "Unknown artist"


def test_gui_greys_out_formats_ffmpeg_cannot_make(window, media, copy, tmp_path, monkeypatch):
    import tonearm.convert as C
    monkeypatch.setattr(C, "ffmpeg_encoders", lambda: {"libmp3lame", "libopus", "aac", "flac", "alac"})
    w = window
    copy(media["flac16"], folder="lib")
    w.add_paths([str(tmp_path / "lib")])
    w.wait_loaded(1)
    w.settings.convert_target = "vorbis"           # last used, but no longer available
    sheet = w.open_convert(w.model.items)
    assert not sheet.options["vorbis"].isEnabled() and "libvorbis" in sheet.options["vorbis"].toolTip()
    assert sheet.options["mp3"].isEnabled() and sheet.key == "flac"
    sheet.reject()


def test_packaged_app_prefers_its_own_ffmpeg(tmp_path, monkeypatch):
    """A packaged Tonearm uses the FFmpeg it ships with (in `bin` next to its data), unless Settings names another."""
    import sys

    from tonearm import tools

    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    shipped = tmp_path / "bin" / exe
    shipped.parent.mkdir()
    shipped.write_bytes(b"")
    shipped.chmod(0o755)
    chosen = tmp_path / ("chosen-" + exe)
    chosen.write_bytes(b"")
    chosen.chmod(0o755)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(tools, "_cache", {})
    monkeypatch.setattr(tools, "_overrides", {})
    assert tools.find_tool("ffmpeg") == str(shipped)
    tools.set_tool_path("ffmpeg", str(chosen))
    assert tools.find_tool("ffmpeg") == str(chosen)


def test_command_line_runs_the_audio_engine_when_asked(monkeypatch):
    """The packaged command line starts its playback process by running itself again with the service flag."""
    import tonearm.playback.engine as engine
    from tonearm.playback import AUDIO_SERVICE_FLAG

    monkeypatch.setattr(engine, "main", lambda: 7)
    assert main([AUDIO_SERVICE_FLAG]) == 7


def _mouse(view, kind, pos, button, buttons):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    vp = view.viewport()
    QApplication.sendEvent(vp, QMouseEvent(kind, QPointF(pos), QPointF(vp.mapToGlobal(pos)), button, buttons,
                                           Qt.NoModifier))
    QApplication.processEvents()


def test_album_grid_click_that_moves_a_little_opens_and_never_selects(qapp):
    from PySide6.QtCore import QEvent, QPoint, Qt
    from PySide6.QtWidgets import QAbstractItemView
    from tonearm.desktop.albums import CoverCache
    from tonearm.desktop.pages import AlbumGrid
    from tonearm.library import Album
    grid = AlbumGrid(CoverCache())
    grid.resize(900, 600)
    grid.set_albums([Album(key=(i,), title=f"A{i}", artist="X", kind="audio") for i in range(8)])
    grid.show()
    qapp.processEvents()
    opened = []
    grid.open_album.connect(lambda a: opened.append(a.title))
    c0 = grid.visualRect(grid.model_.index(0)).center()
    c1 = grid.visualRect(grid.model_.index(1)).center()
    L, none = Qt.LeftButton, Qt.NoButton
    # a click where the pointer slips a few pixels (a trackpad) opens the album, selects nothing,
    # and leaves no box selection behind to follow the pointer afterwards
    _mouse(grid, QEvent.MouseButtonPress, c0, L, L)
    _mouse(grid, QEvent.MouseMove, c0 + QPoint(4, 3), none, L)
    _mouse(grid, QEvent.MouseButtonRelease, c0 + QPoint(4, 3), L, none)
    assert opened == ["A0"]
    assert grid.state() == QAbstractItemView.NoState
    _mouse(grid, QEvent.MouseMove, c1, none, none)
    assert grid.selected_albums() == [] and grid.state() == QAbstractItemView.NoState
    # dragging from a card neither selects nor opens
    _mouse(grid, QEvent.MouseButtonPress, c0, L, L)
    _mouse(grid, QEvent.MouseMove, c1, none, L)
    _mouse(grid, QEvent.MouseButtonRelease, c1, L, none)
    assert grid.selected_albums() == [] and opened == ["A0"]
    # a box drawn from empty space still selects, from where it started
    corner = QPoint(grid.viewport().width() - 3, 3)
    _mouse(grid, QEvent.MouseButtonPress, corner, L, L)
    _mouse(grid, QEvent.MouseMove, c1, none, L)
    _mouse(grid, QEvent.MouseButtonRelease, c1, L, none)
    assert "A0" not in [a.title for a in grid.selected_albums()]
    assert "A1" in [a.title for a in grid.selected_albums()]
    grid.close()


def test_sidebar_shows_only_the_recent_albums_that_fit(qapp):
    from tonearm.desktop.albums import CoverCache
    from tonearm.desktop.sidebar import Sidebar
    from tonearm.library import Album
    bar = Sidebar(CoverCache())
    bar.set_recent([Album(key=(i,), title=f"A{i}", artist="X", kind="audio") for i in range(3)])

    def shown(height):
        bar.resize(236, height)
        bar.show()
        for _ in range(5):
            qapp.processEvents()
        bar._fit_recent()
        return bar.recent_head.isVisible(), sum(w.isVisible() for w in bar._recent_widgets)

    seen = [shown(h) for h in range(600, 1001, 10)]
    assert seen[0] == (False, 0) and seen[-1] == (True, 3)
    assert all(head == (n > 0) for head, n in seen)        # never a heading with nothing under it
    counts = [n for _, n in seen]
    assert counts == sorted(counts) and {1, 2} <= set(counts)
    bar.close()
