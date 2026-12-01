// Demo library shown while there is no server to talk to (`npm run dev` on its own).
// Mirrors scripts/make_demo_library.py and docs/screenshot-albums.png. Not real data.

import { PALETTES, svgUrl } from "./art";
import type { Album, JobState, Library, Track } from "./types";

/** The covers make_demo_library.py draws, as SVG (800×800, three layouts). */
function demoCover(palette: [string, string, string], variant: number): string {
  const [bg, fg, fg2] = palette;
  let body = "";
  if (variant === 0) {
    body += `<circle cx="600" cy="290" r="160" fill="${fg}"/>`;
    for (const [x, w, h] of [[80, 150, 260], [250, 110, 190], [380, 80, 130]]) {
      body += `<rect x="${x}" y="${600 - h}" width="${w}" height="${h}" fill="${fg2}"/>`;
    }
    for (const y of [640, 680, 720]) body += `<rect x="80" y="${y - 3}" width="640" height="6" fill="${fg}"/>`;
  } else if (variant === 1) {
    body += `<circle cx="320" cy="500" r="200" fill="${fg}"/><rect x="430" y="90" width="270" height="610" fill="${fg2}"/>`;
  } else {
    body += `<circle cx="450" cy="330" r="190" fill="${fg}"/><rect x="60" y="560" width="680" height="60" fill="${fg2}"/>` +
      `<rect x="60" y="680" width="680" height="10" fill="${fg}"/>`;
  }
  return svgUrl(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 800"><rect width="800" height="800" fill="${bg}"/>${body}</svg>`);
}

let tid = 0;
function tracks(artist: string, quality: string, hires: boolean, list: (string | [string, string])[], gains: number[],
  lengths: number[], status = "Looks genuine", level: Track["level"] = "ok"): Track[] {
  return list.map((t, i) => {
    const [title, who] = typeof t === "string" ? [t, artist] : t;
    return {
      id: `t${++tid}`, number: String(i + 1), title, artist: who, quality, hires,
      gainDb: gains[i % gains.length], duration: lengths[i % lengths.length], status, level, attention: false,
    };
  });
}

const live = tracks("Café Trio", "FLAC 16/44.1", false,
  ["Ouverture", ["Blues pour Renée", "Café Trio, Guest Artist"], "Rue des Martyrs", "Minuit au Sunset", "Valse lente",
    "Pluie d’été", "Quai Saint-Bernard", "Finale"],
  [-2.7, -2.8, -2.6, -2.8, -2.5, -2.5, -5.2, -2.8], [33, 36, 39, 30, 33, 36, 39, 30]);

const paper = tracks("Odile and the Kites", "FLAC 24/48", true, ["Folded", "Updraft", "Kite Lines"],
  [-6.1, -5.8, -6.4], [21, 24, 27]);
paper[2] = { ...paper[2], status: "Really 16-bit, padded to 24", level: "warn", attention: true };

const downloads = tracks("", "FLAC 16/44.1", false, ["untitled", "suspicious"], [-4.2, -3.9], [182, 207]);
downloads[0] = { ...downloads[0], artist: "untitled.flac" };
downloads[1] = { ...downloads[1], artist: "suspicious.flac", status: "Stops at 16.6 kHz: probably from an MP3",
  level: "warn", attention: true };

const albums: Album[] = [
  {
    id: "concert-at-the-lake", title: "Concert at the Lake", artist: "Video, 1 file", kind: "video", year: "",
    releaseType: "Video", quality: "lossy", badge: "AAC 135", qualityText: "Lossy AAC 135 kbps", albumGainDb: null,
    summary: "1 file, 4 min, 9.8 MB", cover: null, order: 9,
    tracks: tracks("Lakeside Ensemble", "AAC 135", false, ["Concert at the Lake"], [-7.0], [244], "Not checked yet", "idle"),
  },
  {
    id: "night-transit", title: "Night Transit", artist: "The Low Hours", kind: "audio", year: "2016",
    releaseType: "Album", quality: "lossy", badge: "MP3 320", qualityText: "Lossy MP3 320 kbps", albumGainDb: -8.4,
    summary: "4 tracks, 2 min, 5.2 MB", cover: demoCover(PALETTES[3], 0), order: 8,
    tracks: tracks("The Low Hours", "MP3 320", false, ["Last Train", "Lamplight", "Platform Nine", "Terminus"],
      [-8.1, -8.6, -8.3, -8.5], [33, 36, 39, 30], "Lossy, as expected"),
  },
  {
    id: "paper-planes", title: "Paper Planes", artist: "Odile and the Kites", kind: "audio", year: "2020",
    releaseType: "Album", quality: "hires", badge: "Hi-Res 24/48", qualityText: "Hi-Res 24-bit / 48 kHz",
    albumGainDb: -6.1, summary: "3 tracks, 1 min, 7.9 MB", cover: demoCover(PALETTES[5], 1), order: 7, tracks: paper,
  },
  {
    id: "signal-and-noise", title: "Signal and Noise", artist: "Northern Lines", kind: "audio", year: "2021",
    releaseType: "Album", quality: "hires", badge: "Hi-Res 24/96", qualityText: "Hi-Res 24-bit / 96 kHz",
    albumGainDb: null, summary: "4 tracks, 1 min, 11.6 MB", cover: demoCover(PALETTES[1], 1), order: 6,
    tracks: tracks("Northern Lines", "FLAC 24/96", true, ["Static Fields", "Carrier Wave", "Sideband", "Quiet Hour"],
      [-9.2, -9.0, -9.4, -8.8], [17, 20, 23, 14]),
  },
  {
    id: "tidewater", title: "Tidewater", artist: "Mira Okafor", kind: "audio", year: "2018", releaseType: "Album",
    quality: "lossless", badge: "16/44.1", qualityText: "Lossless 16-bit / 44.1 kHz", albumGainDb: null,
    summary: "5 tracks, 2 min, 6.4 MB", cover: null, order: 5,
    tracks: tracks("Mira Okafor", "FLAC 16/44.1", false, ["Low Water", "Salt Road", "The Pier at Dusk", "Undertow",
      "High Water"], [-4.4, -4.1, -4.6, -4.0, -4.3], [27, 30, 33, 24, 27]),
  },
  {
    id: "slow-orbit", title: "Slow Orbit", artist: "Kaito Mori", kind: "audio", year: "2019", releaseType: "Album",
    quality: "lossy", badge: "AAC 220", qualityText: "Lossy AAC 220 kbps", albumGainDb: null,
    summary: "3 tracks, 2 min, 2.9 MB", cover: demoCover(PALETTES[6], 2), order: 4,
    tracks: tracks("Kaito Mori", "AAC 220", false, ["Perigee", "Apogee", "Drift"], [-3.1, -3.3, -2.9], [33, 36, 39],
      "Lossy, as expected"),
  },
  {
    id: "downloads", title: "Downloads", artist: "Unknown", kind: "audio", year: "", releaseType: "Album",
    quality: "lossless", badge: "16/44.1", qualityText: "Lossless 16-bit / 44.1 kHz", albumGainDb: null,
    summary: "2 tracks, 6 min, 3.1 MB", cover: null, order: 3, tracks: downloads,
  },
  {
    id: "copper-rain", title: "Copper Rain", artist: "Delta Fold", kind: "audio", year: "2015", releaseType: "Album",
    quality: "lossless", badge: "16/44.1", qualityText: "Lossless 16-bit / 44.1 kHz", albumGainDb: null,
    summary: "1 track, 3 min, 2.3 MB", cover: null, order: 2,
    splitText: "This album is one long file. Its cue sheet lists 6 tracks: split it into separate files, bit-perfect.",
    tracks: tracks("Delta Fold", "FLAC 16/44.1", false, ["Copper Rain"], [-5.0], [186], "Can't tell", "idle"),
  },
  {
    id: "live-a-paris", title: "Live à Paris", artist: "Café Trio", kind: "audio", year: "1999",
    releaseType: "Live album", quality: "lossless", badge: "16/44.1", qualityText: "Lossless 16-bit / 44.1 kHz",
    albumGainDb: -3.1, summary: "8 tracks, 5 min, 14.3 MB", cover: demoCover(PALETTES[0], 0), order: 1, tracks: live,
  },
];

export const demoLibrary: Library = {
  albums,
  suggestions: [
    { key: "fake", title: "2 files worth a second look", text: "suspicious.flac stops at 16.6 kHz",
      albumIds: ["downloads", "paper-planes"] },
    { key: "nocover", title: "2 albums have no cover art", text: "Look them up on MusicBrainz",
      albumIds: ["tidewater", "copper-rain"] },
    { key: "noreplaygain", title: "7 albums without ReplayGain", text: "Players may jump in volume",
      albumIds: ["concert-at-the-lake", "signal-and-noise", "tidewater", "slow-orbit", "downloads", "copper-rain",
        "paper-planes"] },
    { key: "split", title: "1 album is a single file", text: "A cue sheet can split it into tracks",
      albumIds: ["copper-rain"] },
  ],
  counts: { files: 31, videos: 1, cueSheets: 1, attention: 2 },
  size: 62_390_272,
};

export const demoJob: JobState = {
  title: "Quality check finished",
  detail: "30 files in 7 seconds",
  summary: "19 look genuine, 8 lossy as expected, 1 can't tell, 2 worth a look",
  level: "ok",
  progress: 1,
};
