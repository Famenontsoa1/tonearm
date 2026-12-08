"""What Tonearm knows about codecs, file types and conversion targets."""

from __future__ import annotations

from dataclasses import dataclass, field

AUDIO_EXTENSIONS = {
    ".flac", ".wav", ".wave", ".w64", ".rf64", ".aif", ".aiff", ".aifc", ".caf",
    ".m4a", ".m4b", ".alac", ".mp3", ".mp2", ".ogg", ".oga", ".opus", ".spx",
    ".wv", ".ape", ".tta", ".tak", ".wma", ".dsf", ".dff", ".mka", ".ac3", ".eac3",
    ".dts", ".thd", ".aac", ".mpc", ".amr",
}
VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".wmv", ".flv", ".ts", ".m2ts",
    ".mts", ".vob", ".3gp", ".mpg", ".mpeg", ".ogv",
}
CUE_EXTENSIONS = {".cue"}
SACD_EXTENSIONS = {".iso"}        # only SACD disc images among them (tonearm.sacd.is_sacd says which)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
MEDIA_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS

_LOSSY_PCM = {"pcm_alaw", "pcm_mulaw", "pcm_vidc"}
LOSSLESS_CODECS = {
    "flac", "alac", "wavpack", "ape", "tta", "tak", "mlp", "truehd", "wmalossless",
    "shorten", "mp4als", "ralf", "s302m",
}
DSD_CODECS = {"dsd_lsbf", "dsd_msbf", "dsd_lsbf_planar", "dsd_msbf_planar", "dst"}   # dst: compressed DFF

CODEC_NAMES = {
    "flac": "FLAC", "alac": "ALAC", "mp3": "MP3", "mp2": "MP2", "aac": "AAC", "opus": "Opus",
    "vorbis": "Vorbis", "wavpack": "WavPack", "ape": "Monkey's Audio", "tta": "TTA", "tak": "TAK",
    "wmav1": "WMA", "wmav2": "WMA", "wmapro": "WMA Pro", "wmalossless": "WMA Lossless",
    "ac3": "AC-3", "eac3": "E-AC-3", "dts": "DTS", "truehd": "TrueHD", "mlp": "MLP",
    "musepack7": "Musepack", "musepack8": "Musepack", "speex": "Speex", "amr_nb": "AMR",
}


def codec_display(codec: str | None, profile: str | None = None) -> str:
    if not codec:
        return "?"
    if codec.startswith("pcm_"):
        return "PCM float" if codec.startswith("pcm_f") else "PCM"
    if codec in DSD_CODECS:
        return "DSD"
    if codec == "dts" and profile and "MA" in profile:
        return "DTS-HD MA"
    return CODEC_NAMES.get(codec, codec.upper())


def is_dsd(codec: str | None) -> bool:
    return bool(codec) and codec in DSD_CODECS


def is_lossless_codec(codec: str | None, profile: str | None = None) -> bool:
    """True when decoding gives back exactly what was encoded (PCM, FLAC, ALAC, ...)."""
    if not codec:
        return False
    if codec.startswith("pcm_"):
        return codec not in _LOSSY_PCM
    if codec in LOSSLESS_CODECS:
        return True
    if codec == "dts" and profile and "MA" in profile:  # DTS-HD Master Audio
        return True
    return False


def pcm_bits_from_codec(codec: str) -> tuple[int | None, bool]:
    """(bits, is_float) for a pcm_* codec name such as pcm_s24le or pcm_f32be."""
    if not codec.startswith("pcm_"):
        return None, False
    body = codec[4:]
    is_float = body.startswith("f")
    digits = "".join(ch for ch in body if ch.isdigit())
    return (int(digits) if digits else None), is_float


def bits_from_sample_fmt(fmt: str | None) -> tuple[int | None, bool]:
    if not fmt:
        return None, False
    base = fmt.rstrip("p")
    return {
        "u8": (8, False), "s16": (16, False), "s32": (32, False), "s64": (64, False),
        "flt": (32, True), "dbl": (64, True),
    }.get(base, (None, False))


# --------------------------------------------------------------------------- targets


@dataclass(frozen=True)
class Quality:
    key: str
    label: str
    args: tuple[str, ...]


@dataclass(frozen=True)
class Target:
    key: str
    label: str
    ext: str
    lossless: bool
    qualities: tuple[Quality, ...] = ()
    default_quality: str | None = None
    description: str = ""

    def quality(self, key: str | None) -> Quality | None:
        if not self.qualities:
            return None
        key = key or self.default_quality
        for q in self.qualities:
            if q.key == key:
                return q
        return self.qualities[0]


TARGETS: dict[str, Target] = {
    "flac": Target("flac", "FLAC", ".flac", True, (
        Quality("5", "Level 5 (default)", ("-compression_level", "5")),
        Quality("8", "Level 8 (smallest files)", ("-compression_level", "8")),
        Quality("0", "Level 0 (fastest)", ("-compression_level", "0")),
    ), "5", "Lossless, open, compact. Plays almost everywhere."),
    "alac": Target("alac", "ALAC (Apple Lossless)", ".m4a", True, (), None,
                   "Lossless for Apple Music / iPhone / iTunes."),
    "wav": Target("wav", "WAV", ".wav", True, (), None, "Uncompressed PCM. Big files, limited tag support."),
    "aiff": Target("aiff", "AIFF", ".aiff", True, (), None, "Uncompressed PCM, Apple flavour."),
    "mp3": Target("mp3", "MP3", ".mp3", False, (
        Quality("v0", "VBR V0 (~245 kbps)", ("-q:a", "0")),
        Quality("v2", "VBR V2 (~190 kbps)", ("-q:a", "2")),
        Quality("320", "CBR 320 kbps", ("-b:a", "320k")),
        Quality("256", "CBR 256 kbps", ("-b:a", "256k")),
        Quality("192", "CBR 192 kbps", ("-b:a", "192k")),
        Quality("128", "CBR 128 kbps", ("-b:a", "128k")),
    ), "v0", "Lossy. Universal compatibility."),
    "aac": Target("aac", "AAC", ".m4a", False, (
        Quality("256", "256 kbps", ("-b:a", "256k")),
        Quality("192", "192 kbps", ("-b:a", "192k")),
        Quality("128", "128 kbps", ("-b:a", "128k")),
    ), "256", "Lossy. Apple devices, most phones and cars."),
    "opus": Target("opus", "Opus", ".opus", False, (
        Quality("192", "192 kbps", ("-b:a", "192k", "-vbr", "on")),
        Quality("160", "160 kbps", ("-b:a", "160k", "-vbr", "on")),
        Quality("128", "128 kbps", ("-b:a", "128k", "-vbr", "on")),
        Quality("96", "96 kbps", ("-b:a", "96k", "-vbr", "on")),
    ), "160", "Lossy. Best quality per kbps; not supported by older hardware."),
    "vorbis": Target("vorbis", "Ogg Vorbis", ".ogg", False, (
        Quality("q8", "Quality 8 (~256 kbps)", ("-q:a", "8")),
        Quality("q6", "Quality 6 (~192 kbps)", ("-q:a", "6")),
        Quality("q5", "Quality 5 (~160 kbps)", ("-q:a", "5")),
    ), "q6", "Lossy, open format."),
}

LOSSLESS_TARGETS = [k for k, t in TARGETS.items() if t.lossless]
LOSSY_TARGETS = [k for k, t in TARGETS.items() if not t.lossless]

# Containers used when extracting an audio stream without re-encoding.
COPY_CONTAINERS = {
    "aac": ".m4a", "alac": ".m4a", "mp3": ".mp3", "mp2": ".mp2", "opus": ".opus", "vorbis": ".ogg",
    "flac": ".flac", "ac3": ".ac3", "eac3": ".eac3", "dts": ".dts", "truehd": ".thd", "mlp": ".mlp",
    "wmav1": ".wma", "wmav2": ".wma", "wmapro": ".wma", "wmalossless": ".wma", "wavpack": ".wv",
    "amr_nb": ".amr", "amr_wb": ".amr",
}


def wav_codec(bits: int | None, is_float: bool, big_endian: bool = False) -> str:
    """PCM codec name that stores `bits` exactly (WAV is little-endian, AIFF big-endian)."""
    e = "be" if big_endian else "le"
    if is_float:
        return f"pcm_f64{e}" if bits == 64 else f"pcm_f32{e}"
    if bits is None or bits <= 0:
        return f"pcm_s16{e}"
    if bits <= 8:
        return "pcm_s8" if big_endian else "pcm_u8"
    if bits <= 16:
        return f"pcm_s16{e}"
    if bits <= 24:
        return f"pcm_s24{e}"
    return f"pcm_s32{e}"


@dataclass
class FileKind:
    is_audio: bool = False
    is_video: bool = False
    is_cue: bool = False
    extra: dict = field(default_factory=dict)


def classify_extension(suffix: str) -> FileKind:
    s = suffix.lower()
    return FileKind(is_audio=s in AUDIO_EXTENSIONS, is_video=s in VIDEO_EXTENSIONS, is_cue=s in CUE_EXTENSIONS)


def format_rate(sr: int | None) -> str:
    if not sr:
        return ""
    khz = sr / 1000
    return f"{khz:g} kHz"


def format_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def format_size(n: int | None) -> str:
    if n is None:
        return ""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"
