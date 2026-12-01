import os
import time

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
