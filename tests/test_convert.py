import pytest

from tonearm import tags as T
from tonearm.convert import Blocked, ConvertOptions, convert_file, plan_batch, plan_convert
from tonearm.probe import probe
from tonearm.verify import compare_codec, pcm_md5


@pytest.mark.parametrize("target", ["flac", "alac", "wav", "aiff"])
@pytest.mark.parametrize("src", ["wav16", "wav24"])
def test_lossless_conversions_are_verified_bit_perfect(media, tmp_path, src, target):
    r = convert_file(media[src], ConvertOptions(target=target, out_dir=tmp_path, verify=True))
    assert r.bit_perfect and r.verified
    bits = probe(media[src]).primary.bits
    assert probe(r.dst).primary.bits == bits
    assert pcm_md5(r.dst, 0, compare_codec(bits)) == pcm_md5(media[src], 0, compare_codec(bits))


def test_chain_of_lossless_conversions_returns_identical_audio(media, tmp_path):
    a = convert_file(media["flac24"], ConvertOptions(target="alac", out_dir=tmp_path / "a")).dst
    b = convert_file(a, ConvertOptions(target="aiff", out_dir=tmp_path / "b")).dst
    c = convert_file(b, ConvertOptions(target="flac", out_dir=tmp_path / "c", quality="8")).dst
    assert pcm_md5(c, 0, "pcm_s24le") == pcm_md5(media["flac24"], 0, "pcm_s24le")


def test_32bit_integer_flac_is_bit_perfect_but_alac_is_flagged(media, tmp_path):
    r = convert_file(media["wav32"], ConvertOptions(target="flac", out_dir=tmp_path, verify=True))
    assert r.verified and probe(r.dst).primary.bits == 32
    plan = plan_convert(probe(media["wav32"]), ConvertOptions(target="alac"))
    assert not plan.bit_perfect and "24 bits" in plan.warnings[0]


def test_float_source_to_flac_is_not_called_bit_perfect(media, tmp_path):
    plan = plan_convert(probe(media["wavf32"]), ConvertOptions(target="flac"))
    assert not plan.bit_perfect and "float" in plan.warnings[0]
    r = convert_file(media["wavf32"], ConvertOptions(target="wav", out_dir=tmp_path, verify=True))
    assert r.verified    # float WAV -> float WAV keeps every bit


def test_lossy_targets_and_warnings(media, tmp_path):
    from tonearm.convert import missing_encoder
    for target in ("mp3", "aac", "opus", "vorbis"):
        if missing_encoder(target):          # e.g. Homebrew's ffmpeg has no libvorbis since 2026
            with pytest.raises(Blocked, match="built without"):
                convert_file(media["wav24"], ConvertOptions(target=target, out_dir=tmp_path))
            continue
        r = convert_file(media["wav24"], ConvertOptions(target=target, out_dir=tmp_path))
        st = probe(r.dst).primary
        assert not r.bit_perfect and st.sample_rate <= 48000
    plan = plan_convert(probe(media["mp3"]), ConvertOptions(target="aac"))
    assert any("lossy → lossy" in s for s in plan.short)


def test_strict_mode_blocks_anything_not_bit_perfect(media, tmp_path):
    with pytest.raises(Blocked):
        convert_file(media["wav16"], ConvertOptions(target="mp3", out_dir=tmp_path, strict=True))
    with pytest.raises(Blocked):
        convert_file(media["wav24"], ConvertOptions(target="flac", out_dir=tmp_path, strict=True, sample_rate=44100))
    assert convert_file(media["wav24"], ConvertOptions(target="flac", out_dir=tmp_path, strict=True)).verified is None


def test_tags_and_cover_follow_the_audio(media, copy, tmp_path):
    src = copy(media["flac16"])
    T.update_tags(src, {"title": "Song", "artist": "Band", "replaygain_track_gain": "-3.00 dB"},
                  pictures=[T.Picture.from_file(media["cover"])])
    from tonearm.convert import missing_encoder
    for target in ("mp3", "alac", "opus", "vorbis", "aiff"):
        if missing_encoder(target):
            continue
        r = convert_file(src, ConvertOptions(target=target, out_dir=tmp_path / target))
        ts = T.read_tags(r.dst)
        assert ts.first("title") == "Song" and ts.first("artist") == "Band" and len(ts.pictures) == 1, target
        if target == "opus":       # ReplayGain becomes R128 (Q7.8, -23 LUFS reference)
            assert ts.first("r128_track_gain") == str((-3 - 5) * 256) and not ts.first("replaygain_track_gain")
        else:
            assert ts.first("replaygain_track_gain") == "-3.00 dB"


def test_outputs_never_collide_or_overwrite_the_source(media, copy, tmp_path):
    a = copy(media["wav16"], "same.wav", "a")
    b = copy(media["wav16"], "same.wav", "b")
    out = tmp_path / "out"
    plans = plan_batch([a, b], ConvertOptions(target="flac", out_dir=out))
    assert [p.dst.name for p in plans] == ["same.flac", "same (1).flac"]
    flac = copy(media["flac16"], "x.flac", "c")
    plan = plan_convert(probe(flac), ConvertOptions(target="flac", conflict="overwrite"))
    assert plan.dst != flac and plan.dst.name == "x (1).flac"
    existing = out / "same.flac"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_bytes(b"x")
    assert plan_convert(probe(a), ConvertOptions(target="flac", out_dir=out, conflict="skip")).skip


def test_video_audio_converts(media, tmp_path):
    r = convert_file(media["clip"], ConvertOptions(target="flac", out_dir=tmp_path))
    info = probe(r.dst)
    assert not info.has_video and info.primary.codec == "flac"


def test_a_missing_encoder_is_refused_up_front(media, tmp_path, monkeypatch):
    import tonearm.convert as C
    monkeypatch.setattr(C, "ffmpeg_encoders", lambda: {"libmp3lame", "libopus", "aac", "flac"})
    assert C.missing_encoder("vorbis") and "libvorbis" in C.missing_encoder("vorbis")
    assert C.missing_encoder("mp3") is None and C.missing_encoder("flac") is None
    plan = plan_convert(probe(media["wav16"]), ConvertOptions(target="vorbis", out_dir=tmp_path))
    assert plan.blocked and "Ogg Vorbis" in plan.blocked
    with pytest.raises(Blocked, match="brew install ffmpeg-full"):
        convert_file(media["wav16"], ConvertOptions(target="vorbis", out_dir=tmp_path))
