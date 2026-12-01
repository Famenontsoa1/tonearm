from pathlib import Path

import pytest

from tonearm import filename as F, organize as O, tags as T


def test_filename_patterns():
    p = Path("/music/Daft Punk/Discovery/03 - Digital Love.flac")
    assert F.parse(p, "{track} - {title}") == {"tracknumber": "3", "title": "Digital Love"}
    assert F.parse(p, "{artist}/{album}/{track} - {title}") == {
        "artist": "Daft Punk", "album": "Discovery", "tracknumber": "3", "title": "Digital Love"}
    assert F.parse(Path("01_-_Some_Artist_-_Some_Song.mp3"), "{track} - {artist} - {title}") == {
        "tracknumber": "1", "artist": "Some Artist", "title": "Some Song"}
    assert F.parse(Path("Intro.mp3"), "{track} - {title}") is None
    with pytest.raises(ValueError):
        F.compile_pattern("{nope}")


def test_guess_pattern():
    files = [Path("01 - Band - One.mp3"), Path("02 - Band - Two.mp3")]
    assert F.guess_pattern(files) == "{track} - {artist} - {title}"


def test_render_templates():
    vals = {"title": "Song: Part 1/2", "artist": "AC/DC", "album": "Album", "albumartist": "", "track": "7",
            "tracktotal": "", "disc": "", "disctotal": "", "year": "", "date": "", "genre": "", "composer": "",
            "label": "", "format": "FLAC", "filename": "orig"}
    out = O.render_path(O.DEFAULT_TEMPLATE, {**vals, "albumartist": vals["artist"]})
    assert out == "AC_DC/Album/07 - Song_ Part 1_2"      # '/' in a value never makes a folder
    assert O.render_path("[{disc}-][{track:02} ]{title}", vals) == "07 Song_ Part 1_2"
    assert O.render_path("{albumartist}/{title}", {**vals, "artist": ""}) == "Unknown Artist/Song_ Part 1_2"
    assert O.sanitize_component("CON") == "CON_" and O.sanitize_component("name. ") == "name"


def test_rename_organize_and_undo(media, copy, tmp_path):
    a = copy(media["flac16"], "track1.flac", "inbox")
    b = copy(media["flac16"], "track2.flac", "inbox")
    T.update_tags(a, {"title": "One", "artist": "Band", "album": "Rec", "date": "2020", "tracknumber": "1"})
    T.update_tags(b, {"title": "One", "artist": "Band", "album": "Rec", "date": "2020", "tracknumber": "1"})
    lib = tmp_path / "Library"
    plan = O.plan_renames([a, b], O.DEFAULT_TEMPLATE, lib)
    assert [str(p.dst.relative_to(lib)) for p in plan] == ["Band/Rec (2020)/01 - One.flac",
                                                           "Band/Rec (2020)/01 - One (2).flac"]
    log = O.apply_renames(plan)
    assert all(p.dst.exists() for p in plan) and not (tmp_path / "inbox").exists()
    assert not O.undo(log)
    assert a.exists() and b.exists() and not (lib / "Band").exists()


def test_rename_in_place_unchanged_and_case_only(media, copy):
    f = copy(media["flac16"], "01 - one.flac", "x")
    T.update_tags(f, {"title": "One", "tracknumber": "1"})
    plan = O.plan_renames([f], O.FILENAME_TEMPLATE)
    assert plan[0].dst.name == "01 - One.flac"
    O.apply_renames(plan)
    assert (f.parent / "01 - One.flac").exists()
    again = O.plan_renames([f.parent / "01 - One.flac"], O.FILENAME_TEMPLATE)
    assert again[0].status == "unchanged"
