"""Proving that audio is intact: decoded-PCM checksums, FLAC MD5 checks, decode-error scans."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .tools import CancelToken, ToolError, find_tool, run_capture


def compare_codec(bits: int | None, is_float: bool = False) -> str:
    """PCM codec used to fingerprint decoded audio at a given precision."""
    if is_float:
        return "pcm_f64le" if bits == 64 else "pcm_f32le"
    if not bits or bits <= 16:
        return "pcm_s16le"
    if bits <= 24:
        return "pcm_s24le"
    return "pcm_s32le"


def pcm_md5(path: str | Path, audio_index: int = 0, codec: str = "pcm_s16le", *,
            cancel: CancelToken | None = None, with_errors: bool = False):
    """MD5 of the decoded audio samples (container, tags and cover art are ignored)."""
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error", "-i", str(path),
           "-map", f"0:a:{audio_index}", "-c:a", codec, "-f", "md5", "-"]
    out, err = run_capture(cmd, cancel=cancel, with_stderr=True)
    text = out.decode("ascii", "replace").strip()
    digest = text.split("=", 1)[1] if "=" in text else text
    if with_errors:
        return digest, [l for l in err.splitlines() if l.strip()]
    return digest


@dataclass
class IntegrityResult:
    path: Path
    ok: bool
    errors: list[str] = field(default_factory=list)
    flac_md5: str = "n/a"          # "match", "MISMATCH", "not stored", "not checked", "n/a"
    pcm_md5: str | None = None

    def summary(self) -> str:
        if not self.ok:
            first = self.errors[0] if self.errors else "unknown error"
            return f"FAILED: {first}"
        if self.flac_md5 == "match":
            return "OK, FLAC checksum matches"
        if self.flac_md5 == "not stored":
            return "OK (decodes cleanly; this FLAC has no stored checksum)"
        return "OK (decodes cleanly)"


def check_integrity(path: str | Path, *, cancel: CancelToken | None = None) -> IntegrityResult:
    """Decode every sample. For FLAC also compare against the MD5 stored by the encoder."""
    path = Path(path)
    stored_md5 = None
    bits = None
    is_flac = path.suffix.lower() == ".flac"
    if is_flac:
        try:
            from mutagen.flac import FLAC
            fi = FLAC(str(path)).info
            stored_md5 = fi.md5_signature
            bits = fi.bits_per_sample
        except Exception as e:
            return IntegrityResult(path, False, [f"Not a valid FLAC file: {e}"])
    codec = {8: "pcm_s8", 16: "pcm_s16le", 24: "pcm_s24le", 32: "pcm_s32le"}.get(bits or 16, "pcm_s16le")
    try:
        digest, errors = pcm_md5(path, 0, codec, cancel=cancel, with_errors=True)
    except ToolError as e:
        return IntegrityResult(path, False, [str(e)])
    res = IntegrityResult(path, not errors, errors, pcm_md5=digest)
    if is_flac:
        if not stored_md5:
            res.flac_md5 = "not stored"
        elif bits not in (8, 16, 24, 32):
            res.flac_md5 = "not checked"
        elif f"{stored_md5:032x}" == digest:
            res.flac_md5 = "match"
        else:
            res.flac_md5 = "MISMATCH"
            res.ok = False
            res.errors.insert(0, "Decoded audio does not match the checksum stored in the FLAC file.")
    return res
