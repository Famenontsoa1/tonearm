import json

from conftest import packets_md5, pcm

from tonearm import tags as T
from tonearm.cue import decode_bytes, load_cue
from tonearm.extract import ExtractOptions, export_covers, export_table, extract_audio
from tonearm.probe import probe
from tonearm.split import SplitOptions, split_file


def test_cue_parsing_encoding_pregap_and_file_resolution(media, copy):
    cue = copy(media["cue"])
    copy(media["album"], "album.flac")          # the .cue says album.wav; only a FLAC exists
    from tonearm.cue import resolve_audio_file
    sheet = load_cue(cue)
    assert sheet.performer == "Café Trio" and sheet.title == "Live à Paris"
    assert [t.title for t in sheet.tracks] == ["Ouverture", "Blües for Renée", "Finale"]
    t2 = sheet.tracks[1]
    assert (t2.index0, t2.index1, t2.performer, t2.isrc) == (6 * 75 + 50, 7 * 75 + 13, "Guest", "FRZ039900212")
    assert resolve_audio_file(sheet, "album.wav").name == "album.flac"


def test_decode_cjk_and_bom():
    assert "東京" in decode_bytes('TITLE "東京"'.encode("shift_jis") + b"\n" + "アーティスト".encode("shift_jis"))
    assert decode_bytes("﻿TITLE x".encode("utf-8")).startswith("TITLE")


def test_cue_split_is_sample_accurate_and_bit_identical(media, copy, tmp_path):
    cue = copy(media["cue"])
    copy(media["album"])
    r = split_file(cue, SplitOptions(out_dir=tmp_path / "tracks"))
    assert r.bit_perfect and r.verified and len(r.outputs) == 3
    assert [p.name for p in r.outputs] == ["01 - Ouverture.wav", "02 - Blües for Renée.wav", "03 - Finale.wav"]
    joined = b"".join(pcm(p) for p in r.outputs)
    assert joined == pcm(media["album"])
    first = len(pcm(r.outputs[0])) // 4
    assert first == (7 * 75 + 13) * 588                 # gap appended to the previous track
    ts = T.read_tags(r.outputs[1])
    assert (ts.first("title"), ts.first("artist"), ts.first("albumartist"), ts.first("album"), ts.first("tracknumber"),
            ts.first("tracktotal"), ts.first("date"), ts.first("genre"), ts.first("isrc")) == \
           ("Blües for Renée", "Guest", "Café Trio", "Live à Paris", "2", "3", "1999", "Jazz", "FRZ039900212")
    assert not ts.first("comment")                      # EAC's own comment is dropped


def test_embedded_cuesheet_hires_split(media, copy, tmp_path):
    f = copy(media["flac24"])
    T.update_tags(f, {"cuesheet": 'FILE "x.flac" WAVE\n TRACK 01 AUDIO\n  TITLE "A"\n  INDEX 01 00:00:00\n'
                                   ' TRACK 02 AUDIO\n  TITLE "B"\n  INDEX 01 00:02:10\n', "album": "Hi"})
    r = split_file(f, SplitOptions(out_dir=tmp_path / "t", lossless_format="flac"))
    assert r.verified and [probe(p).primary.bits for p in r.outputs] == [24, 24]
    assert b"".join(pcm(p, "pcm_s24le") for p in r.outputs) == pcm(f, "pcm_s24le")
    assert T.read_tags(r.outputs[0]).first("album") == "Hi"


def test_chapter_splits(media, tmp_path):
    r = split_file(media["chap_alac"], SplitOptions(out_dir=tmp_path / "a"))
    assert r.verified and [probe(p).primary.codec for p in r.outputs] == ["alac"] * 3
    assert [T.read_tags(p).first("title") for p in r.outputs] == ["Intro", "Middle", "End"]
    lossy = split_file(media["chap_aac"], SplitOptions(out_dir=tmp_path / "b"))
    assert not lossy.bit_perfect and [p.suffix for p in lossy.outputs] == [".m4a"] * 3
    durs = [probe(p).duration for p in lossy.outputs]
    assert abs(durs[0] - 4) < 0.1 and abs(durs[1] - 5) < 0.1


def test_extract_audio_copies_streams_without_reencoding(media, tmp_path):
    outs = extract_audio(media["clip"], ExtractOptions(out_dir=tmp_path))
    assert [p.name for p in outs] == ["clip.m4a"] and packets_md5(outs[0]) == packets_md5(media["clip"])
    assert T.read_tags(outs[0]).first("title") == "Clip"
    outs = extract_audio(media["movie"], ExtractOptions(out_dir=tmp_path, streams="all"))
    assert [p.name for p in outs] == ["movie.track1-eng.opus", "movie.track2-fra.ac3", "movie.track3.flac"]
    for i, p in enumerate(outs):
        assert packets_md5(p) == packets_md5(media["movie"], i)
    wav = extract_audio(media["cam"], ExtractOptions(out_dir=tmp_path))[0]
    assert wav.suffix == ".wav" and pcm(wav) == pcm(media["cam"])   # big-endian PCM -> same samples


def test_cover_and_table_export(media, copy, tmp_path):
    a = copy(media["flac16"], "1.flac", "album")
    b = copy(media["flac16"], "2.flac", "album")
    pic = T.Picture.from_file(media["cover"])
    for f in (a, b):
        T.update_tags(f, {"title": f.stem}, pictures=[pic])
    res = export_covers([a, b])
    assert [p.name for p in res.written] == ["cover.jpg"] and res.written[0].read_bytes() == pic.data
    csv_path = export_table([a, b], tmp_path / "list.csv")
    assert "title" in csv_path.read_text(encoding="utf-8-sig").splitlines()[0]
    data = json.loads(export_table([a], tmp_path / "list.json").read_text())
    assert data[0]["tags"]["title"] == ["1"] and data[0]["pictures"][0]["width"] == 80
