"""User settings, stored as JSON in the platform's usual config folder."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import tools


def config_dir() -> Path:
    override = os.environ.get("TONEARM_CONFIG_DIR")
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Tonearm"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "Tonearm"
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "tonearm"


def _default_jobs() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2))


@dataclass
class Settings:
    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    fpcalc_path: str = ""
    jobs: int = field(default_factory=_default_jobs)
    id3_version: int = 3
    strict: bool = False
    verify: bool = True
    acoustid_app_key: str = ""
    acoustid_user_key: str = ""
    mb_contact: str = ""
    cover_size: str = "500"
    rename_template: str = ""
    filename_pattern: str = "{track} - {title}"
    convert_target: str = "flac"
    convert_quality: dict = field(default_factory=dict)
    convert_dest: str = "next"             # next | folder
    keep_tree: bool = False
    copy_tags: bool = True
    conflict: str = "rename"               # when an output name is taken: rename | skip | overwrite
    extract_to_folder: bool = False
    rg_album_mode: str = "tags"
    rg_peak: str = "sample"
    rg_write: bool = True
    last_dir: str = ""
    out_dir: str = ""
    window_geometry: str = ""
    accent: str = "teal"
    album_sort: str = "recent"
    show_details: bool = True
    remember_library: bool = True
    library: list = field(default_factory=list)        # folders and files added by the user
    library_excluded: list = field(default_factory=list)   # files removed from inside those folders
    recent_albums: list = field(default_factory=list)
    play_device: str = ""                  # an output's id ("Core Audio: Topping E30"); "" for the system's default
    play_bitperfect: bool = False
    play_dop: bool = False                 # DSD as DoP (DSD over PCM) in bit-perfect mode, for DACs that take it
    play_volume: float = 0.8
    play_repeat: str = "off"               # off | all | one
    play_shuffle: bool = False

    @classmethod
    def path(cls) -> Path:
        return config_dir() / "settings.json"

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            data = json.loads(cls.path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        known = {f.name for f in fields(cls)}
        for k, v in data.items():
            if k in known:
                setattr(s, k, v)
        s.apply_tool_paths()
        return s

    def save(self) -> None:
        p = self.path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)

    def apply_tool_paths(self) -> None:
        tools.set_tool_path("ffmpeg", self.ffmpeg_path or None)
        tools.set_tool_path("ffprobe", self.ffprobe_path or None)
        tools.set_tool_path("fpcalc", self.fpcalc_path or None)
