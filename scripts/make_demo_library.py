"""Build a small demo library for screenshots and manual testing.

    python scripts/make_demo_library.py /tmp/tonearm-demo

Creates tagged albums with cover art in several formats, plus a few files with problems for the quality check:
an MP3 saved as FLAC, an upsampled hi-res track, 16-bit audio padded to 24 bits, a video and a single-file
album with a cue sheet. Needs FFmpeg and Pillow.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

FF = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]

ALBUMS = [
    # folder, album, artist, year, genre, fmt, rate, bits, seconds, palette, tracks
    ("Café Trio/Live à Paris", "Live à Paris", "Café Trio", "1999", "Jazz", "flac", 44100, 16, 30,
     ("#22304D", "#F2C879", "#0F1626"),
     ["Ouverture", ("Blues pour Renée", "Café Trio, Guest Artist"), "Rue des Martyrs", "Minuit au Sunset",
      "Valse lente", "Pluie d’été", "Quai Saint-Bernard", "Finale"]),
    ("Northern Lines/Signal and Noise", "Signal and Noise", "Northern Lines", "2021", "Electronic", "flac", 96000,
     24, 14, ("#3B2F4F", "#E58FB0", "#251C33"), ["Static Fields", "Carrier Wave", "Sideband", "Quiet Hour"]),
    ("Mira Okafor/Tidewater", "Tidewater", "Mira Okafor", "2018", "Folk", "flac", 44100, 16, 24, None,
     ["Low Water", "Salt Road", "The Pier at Dusk", "Undertow", "High Water"]),
    ("The Low Hours/Night Transit", "Night Transit", "The Low Hours", "2016", "Indie", "mp3", 44100, 16, 30,
     ("#2E2A26", "#F08A5D", "#1B1916"), ["Last Train", "Lamplight", "Platform Nine", "Terminus"]),
    ("Odile and the Kites/Paper Planes", "Paper Planes", "Odile and the Kites", "2020", "Pop", "flac", 48000, 24,
     18, ("#3F3A2E", "#F4EBD0", "#2A261E"), ["Folded", "Updraft", "Kite Lines"]),
    ("Kaito Mori/Slow Orbit", "Slow Orbit", "Kaito Mori", "2019", "Ambient", "aac", 44100, 16, 30,
     ("#1E2433", "#7FA7FF", "#131827"), ["Perigee", "Apogee", "Drift"]),
]


def cover(path: Path, palette, variant: int) -> None:
    bg, fg, fg2 = palette
    im = Image.new("RGB", (800, 800), bg)
    d = ImageDraw.Draw(im)
    if variant == 0:
        d.ellipse((440, 130, 760, 450), fill=fg)
        for x, w, h in ((80, 150, 260), (250, 110, 190), (380, 80, 130)):
            d.rectangle((x, 600 - h, x + w, 600), fill=fg2)
        for y in (640, 680, 720):
            d.line((80, y, 720, y), fill=fg, width=6)
    elif variant == 1:
        d.ellipse((120, 300, 520, 700), fill=fg)
        d.rectangle((430, 90, 700, 700), fill=fg2)
    else:
        d.ellipse((260, 140, 640, 520), fill=fg)
        d.rectangle((60, 560, 740, 620), fill=fg2)
        d.rectangle((60, 680, 740, 690), fill=fg)
    im.save(path, "JPEG", quality=88)


def tone(seed: int, rate: int, seconds: float, out: Path, codec_args: list[str], lowpass: int | None = None,
         pad16: bool = False) -> None:
    f1, f2, f3 = 110 * (1 + seed % 5), 165 * (1 + seed % 3), 220 + 37 * seed
    expr = (f"0.18*sin(2*PI*{f1}*t)*(0.6+0.4*sin(2*PI*0.5*t))+0.12*sin(2*PI*{f2}*t)+0.08*sin(2*PI*{f3}*t)")
    chain = f"aevalsrc='{expr}|{expr}':s={rate}:d={seconds}[a];anoisesrc=d={seconds}:c=pink:r={rate}:a=0.06[n];" \
            f"[a][n]amix=inputs=2:normalize=0"
    if lowpass:
        chain += f",lowpass=f={lowpass}:poles=2,lowpass=f={lowpass}:poles=2,lowpass=f={lowpass}:poles=2"
    chain += "[o]"
    if pad16:
        tmp = out.with_suffix(".tmp.wav")
        subprocess.run(FF + ["-filter_complex", chain, "-map", "[o]", "-c:a", "pcm_s16le", str(tmp)], check=True)
        subprocess.run(FF + ["-i", str(tmp), "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
                             str(out)], check=True)
        tmp.unlink()
        return
    subprocess.run(FF + ["-filter_complex", chain, "-map", "[o]", *codec_args, str(out)], check=True)


def tag(path: Path, **fields) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from tonearm import tags as T
    pics = fields.pop("pictures", None)
    T.update_tags(path, {k: v for k, v in fields.items() if v is not None}, pictures=pics)


def main(root: Path) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from tonearm import tags as T
    root.mkdir(parents=True, exist_ok=True)
    seed = 0
    for i, (folder, album, artist, year, genre, fmt, rate, bits, secs, pal, tracks) in enumerate(ALBUMS):
        d = root / folder
        d.mkdir(parents=True, exist_ok=True)
        pic = None
        if pal:
            cp = d / "cover.jpg"
            cover(cp, pal, i % 3)
            pic = T.Picture.from_file(cp)
            cp.unlink()
        for n, t in enumerate(tracks, 1):
            seed += 1
            title, who = (t if isinstance(t, tuple) else (t, artist))
            ext = {"flac": ".flac", "mp3": ".mp3", "aac": ".m4a"}[fmt]
            out = d / f"{n:02d} - {title}{ext}"
            if fmt == "flac":
                args = ["-c:a", "flac"] + (["-sample_fmt", "s32", "-bits_per_raw_sample", "24"] if bits == 24 else
                                           ["-sample_fmt", "s16"])
            elif fmt == "mp3":
                args = ["-c:a", "libmp3lame", "-b:a", "320k"]
            else:
                args = ["-c:a", "aac", "-b:a", "256k"]
            lowpass = 20000 if (album == "Signal and Noise" and n == 1) else None
            pad = album == "Paper Planes" and n == 3
            tone(seed, rate, secs + 3 * (n % 4), out, args, lowpass=lowpass, pad16=pad)
            tag(out, title=title, artist=who, album=album, albumartist=artist, date=year, genre=genre,
                tracknumber=str(n), tracktotal=str(len(tracks)), releasetype="album; live" if "Live" in album else None,
                pictures=[pic] if pic else None)

    # an MP3 saved as FLAC
    dl = root / "Downloads"
    dl.mkdir(exist_ok=True)
    mp3 = dl / "tmp.mp3"
    tone(99, 44100, 32, mp3, ["-c:a", "libmp3lame", "-b:a", "128k"])
    subprocess.run(FF + ["-i", str(mp3), "-c:a", "flac", "-sample_fmt", "s16", str(dl / "suspicious.flac")], check=True)
    mp3.unlink()
    tag(dl / "suspicious.flac", title="Suspicious", artist="Unknown")

    # a single-file album with a cue sheet
    cr = root / "Delta Fold/Copper Rain"
    cr.mkdir(parents=True, exist_ok=True)
    tone(7, 44100, 96, cr / "Copper Rain.flac", ["-c:a", "flac", "-sample_fmt", "s16"])
    cover(cr / "cover.jpg", ("#2B2F3A", "#E8B04B", "#1A1D25"), 2)
    names = ["Rust", "Patina", "Verdigris", "Conductor", "Ground", "Copper Rain"]
    lines = ['PERFORMER "Delta Fold"', 'TITLE "Copper Rain"', 'REM DATE 2017', 'FILE "Copper Rain.flac" WAVE']
    for n, name in enumerate(names, 1):
        mm, ss = divmod((n - 1) * 16, 60)
        lines += [f"  TRACK {n:02d} AUDIO", f'    TITLE "{name}"', '    PERFORMER "Delta Fold"',
                  f"    INDEX 01 {mm:02d}:{ss:02d}:00"]
    (cr / "Copper Rain.cue").write_text("\n".join(lines) + "\n", encoding="utf-8")
    tag(cr / "Copper Rain.flac", album="Copper Rain", albumartist="Delta Fold", artist="Delta Fold", date="2017")

    # a video
    v = root / "Videos"
    v.mkdir(exist_ok=True)
    subprocess.run(FF + ["-f", "lavfi", "-i", "testsrc2=s=640x360:d=12:r=25", "-f", "lavfi", "-i",
                         "sine=frequency=330:d=12", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                         "-c:a", "aac", "-b:a", "160k", "-shortest", str(v / "Concert at the Lake.mp4")], check=True)
    print(f"Demo library ready in {root}")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/tonearm-demo"))
