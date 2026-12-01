
import pytest

from tonearm import tags as T
from tonearm.probe import probe

FIELDS = {"title": "Héllo Wörld", "artist": "Artist A", "album": "Album X", "albumartist": "Various",
          "tracknumber": "3", "tracktotal": "12", "discnumber": "1", "disctotal": "2", "date": "2004-09-06",
          "genre": "Rock", "comment": "a comment", "isrc": "USRC17607839", "bpm": "120", "compilation": "1",
          "musicbrainz_recordingid": "11111111-2222-3333-4444-555555555555",
          "musicbrainz_albumid": "aaaaaaaa-2222-3333-4444-555555555555", "replaygain_track_gain": "-6.50 dB"}


def test_probe_detects_depth_rate_and_losslessness(media):
    cases = {"wav16": (16, 44100, True), "wav24": (24, 96000, True), "flac24": (24, 96000, True),
             "wav32": (32, 48000, True), "mp3": (None, 44100, False), "opus": (None, 48000, False)}
    for name, (bits, rate, lossless) in cases.items():
        st = probe(media[name]).primary
        assert (st.bits, st.sample_rate, st.lossless) == (bits, rate, lossless), name
    f32 = probe(media["wavf32"]).primary
    assert f32.is_float and f32.bits == 32 and f32.lossless


def test_probe_video_streams_and_chapters(media):
    info = probe(media["movie"])
    assert info.has_video and [s.codec for s in info.audio] == ["opus", "ac3", "flac"]
    assert info.audio[0].bit_rate is None or info.audio[0].bit_rate < 300_000   # not the whole file's bitrate
    assert len(probe(media["chap_alac"]).chapters) == 3


@pytest.mark.parametrize("src,ext", [("wav16", "mp3"), ("wav16", "flac"), ("wav16", "m4a"), ("wav16", "opus"),
                                     ("wav16", "ogg"), ("wav16", "wav"), ("wav16", "aiff"), ("wav16", "wv"),
                                     ("wav16", "wma")])
def test_tag_round_trip_every_format(media, tmp_path, src, ext):
    import subprocess
    from conftest import FFMPEG
    from tonearm.tools import ffmpeg_encoders
    codec = {"mp3": "libmp3lame", "flac": "flac", "m4a": "alac", "opus": "libopus", "ogg": "libvorbis",
             "wav": "pcm_s16le", "aiff": "pcm_s16be", "wv": "wavpack", "wma": "wmav2"}[ext]
    if codec not in ffmpeg_encoders():
        pytest.skip(f"this FFmpeg has no {codec} encoder")
    f = tmp_path / f"t.{ext}"
    subprocess.run([FFMPEG, "-loglevel", "error", "-y", "-i", str(media[src]), "-t", "1", "-c:a", codec,
                    "-map_metadata", "-1", str(f)], check=True)
    ts = T.read_tags(f)
    for k, v in FIELDS.items():
        ts.set(k, v)
    ts.set("my custom", "zzz")
    cover = T.Picture.from_file(media["cover"])
    back = T.Picture(media["back"].read_bytes(), "", 4, "back")
    ts.pictures = [cover] if ext == "m4a" else [cover, back]
    assert T.write_tags(f, ts)
    got = T.read_tags(f)
    for k, v in FIELDS.items():
        assert got.first(k) == v, (ext, k)
    assert got.extra.get("MY CUSTOM") == ["zzz"]
    assert T.pictures_signature(got.pictures) == T.pictures_signature(ts.pictures)
    assert not T.write_tags(f, got), "rewriting identical tags must be a no-op"


def test_update_tags_deletes_and_keeps_others(media, copy):
    f = copy(media["flac16"])
    T.update_tags(f, {"title": "A", "artist": "B", "album": "C"})
    T.update_tags(f, {"artist": None})
    ts = T.read_tags(f)
    assert ts.first("title") == "A" and ts.first("album") == "C" and not ts.first("artist")


def test_id3_versions(media, copy):
    f = copy(media["mp3"])
    T.update_tags(f, {"artist": ["A", "B"], "date": "2001-02-03"}, id3_version=4)
    assert T.read_tags(f).getlist("artist") == ["A", "B"]
    T.update_tags(f, {"title": "x"}, id3_version=3)
    from mutagen.id3 import ID3
    assert ID3(str(f)).version[:2] == (2, 3)
    assert T.read_tags(f).first("date").startswith("2001")


def test_image_size_and_mime(media):
    p = T.Picture.from_file(media["cover"])
    assert p.mime == "image/jpeg" and p.size == (80, 60)
    q = T.Picture.from_file(media["back"])
    assert q.mime == "image/png" and q.size == (64, 48)


def test_unsupported_container_reads_via_ffprobe_but_refuses_writes(media):
    ts = T.read_tags(media["clip"])
    assert ts.first("title") == "Clip"
    with pytest.raises(T.TagWriteUnsupported):
        T.write_tags(media["movie"], T.TagSet())


def test_library_loads_videos_and_cue_sheets(media):
    from tonearm.library import FileItem, load_item
    video = load_item(FileItem(media["clip"], "video"))
    assert video.has_video and not video.status.startswith("Can't read"), video.status
    cue = load_item(FileItem(media["cue"], "cue"))
    assert cue.tracks == 3 and cue.cue_audio == media["album"], cue.status


def test_library_keeps_cover_references_not_bytes(media, copy):
    from tonearm.library import FileItem, load_item
    f = copy(media["flac16"])
    front, back = T.Picture.from_file(media["cover"]), T.Picture.from_file(media["back"], type=4)
    T.update_tags(f, {"album": "A"}, pictures=[front, back])
    it = load_item(FileItem(f, "audio"))
    ref = it.tags.front_cover()
    assert isinstance(ref, T.PictureRef) and "data" not in T.PictureRef.__slots__
    assert (ref.length, ref.size, ref.mime, ref.type) == (len(front.data), front.size, front.mime, 3)
    assert ref.data == front.data and ref.sha1 == front.sha1 and ref.ext == ".jpg"
    assert [p.type for p in it.tags.pictures] == [3, 4] and it.tags.pictures[1].data == back.data


def test_library_reads_each_file_once(media, monkeypatch):
    import tonearm.probe as P
    from tonearm.library import FileItem, load_item
    opens, probes = [], []
    real_open, real_probe = T._open, P.probe
    monkeypatch.setattr(T, "_open", lambda p: opens.append(p) or real_open(p))
    monkeypatch.setattr(P, "probe", lambda p, *a, **k: probes.append(p) or real_probe(p, *a, **k))
    it = load_item(FileItem(media["flac16"], "audio"))
    assert it.taggable and it.format == "FLAC" and (len(opens), len(probes)) == (1, 0)
    opens.clear()
    mkv = load_item(FileItem(media["movie"], "video"))       # mutagen can't read MKV: one ffprobe run does it all
    assert not mkv.taggable and mkv.has_video and (len(opens), len(probes)) == (1, 1), mkv.status


def test_loader_reads_tags_on_one_thread_and_waits_for_ffprobe_on_others(media):
    import threading
    from tonearm import library as L
    from tonearm.library import FileItem, Loader, needs_ffprobe
    L.forget_folder_images()
    files = [FileItem(media[k], "audio") for k in ("flac16", "flac24", "mp3", "opus", "aac", "wav16")]
    files += [FileItem(media[k], "video") for k in ("clip", "movie", "cam")]
    assert [needs_ffprobe(i) for i in files].count(True) == 3
    seen, lock, finished = {}, threading.Lock(), threading.Event()

    def done(it):
        with lock:
            seen[it.path.name] = threading.current_thread().name
            if len(seen) == len(files):
                finished.set()
    loader = Loader(done)
    loader.submit(files)
    assert finished.wait(30)
    loader.shutdown()
    assert all(i.loaded and not i.status.startswith("Can't read") for i in files)
    tag_threads = {seen[i.path.name] for i in files if not needs_ffprobe(i)}
    assert len(tag_threads) == 1 and tag_threads.pop().startswith("tonearm-load")
    assert all(seen[i.path.name].startswith("tonearm-probe") for i in files if needs_ffprobe(i))
    assert L._FOLDER_IMG.get(str(media["flac16"].parent)) == media["cover"]   # looked up while loading, not later


def test_album_rebuilds_remember_folder_images(media, copy, tmp_path, monkeypatch):
    import os
    from tonearm import library as L
    f = copy(media["flac16"], folder="Album")
    T.update_tags(f, {"album": "A", "albumartist": "B"})
    items = [L.load_item(L.FileItem(f, "audio"))]
    listed = []
    real = os.scandir
    monkeypatch.setattr(L.os, "scandir", lambda p: listed.append(p) or real(p))
    L.forget_folder_images()
    assert not L.group_albums(items)[0].has_cover and len(listed) == 1
    (tmp_path / "Album" / "cover.jpg").write_bytes(media["cover"].read_bytes())
    albums = L.group_albums(items)
    L.suggestions(albums, items)
    assert not albums[0].has_cover and len(listed) == 1        # rebuilding the albums doesn't list folders again
    L.forget_folder_images([tmp_path / "Album" / "CD1"])        # a folder inside it: the ones above are forgotten too
    assert L.group_albums(items)[0].has_cover and len(listed) == 2
