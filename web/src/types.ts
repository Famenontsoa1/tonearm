// What the browser expects from `GET /api/library`.
//
// GUESS: the server (src/tonearm/server/) isn't written yet. These shapes follow
// docs/architecture.md and the fields the desktop app reads from library.Album / FileItem,
// with the words already worked out on the server (quality badges, summaries, statuses),
// so both apps say exactly the same things. Change them here when the real API lands.

/** library.Album.quality */
export type Quality = "hires" | "lossless" | "lossy" | "mixed" | "";
/** Status lamp level, as FileItem.level in the desktop app. */
export type Level = "ok" | "busy" | "warn" | "error" | "idle" | "";

export interface Track {
  id: string;
  /** "3", or "2-3" on multi-disc albums. */
  number: string;
  title: string;
  /** Track artist, or the file name when there is none. */
  artist: string;
  /** library.short_quality: "FLAC 16/44.1", "MP3 320". */
  quality: string;
  hires: boolean;
  /** Track gain in dB (ReplayGain or measured), null when unknown. */
  gainDb: number | null;
  /** Seconds. */
  duration: number;
  status: string;
  level: Level;
  attention: boolean;
  /** How the browser can play it (server/state.py play_info). Missing in the demo library. */
  play?: PlayInfo;
}

export interface PlayInfo {
  /** MIME type of the file as it is, for canPlayType; null when only FLAC made on the fly will do. */
  mime: string | null;
  /** "Dolby audio can't be played yet", or null when it can be played. */
  unplayable: string | null;
  /** Why not, in a sentence. */
  why: string | null;
  /** What sending it as FLAC made on the fly does to the sound. */
  stream: string;
}

export interface Album {
  id: string;
  title: string;
  artist: string;
  kind: "audio" | "video";
  year: string;
  /** "Album", "Live album", "EP", "Single", "Compilation", "Video". */
  releaseType: string;
  quality: Quality;
  /** Card badge, library.Album.badge(): "16/44.1", "Hi-Res 24/96", "MP3 320". */
  badge: string;
  /** Header chip, library.Album.quality_text(): "Lossless 16-bit / 44.1 kHz". */
  qualityText: string;
  albumGainDb: number | null;
  /** library.Album.summary(): "8 tracks, 5 min, 14.3 MB". */
  summary: string;
  /** URL of the cover (GET /api/albums/{id}/cover), or null for generated artwork. */
  cover: string | null;
  /** Seed for generated artwork (the desktop's library._seed), so both apps draw the same picture. */
  artSeed?: number;
  /** Higher = added more recently (library.Album.order). */
  order: number;
  /** Set when the album is one long file with a cue sheet. */
  splitText?: string;
  tracks: Track[];
}

export interface Suggestion {
  /** fake | damaged | unreadable | nocover | noreplaygain | split */
  key: string;
  title: string;
  text: string;
  albumIds: string[];
}

export interface Library {
  albums: Album[];
  suggestions: Suggestion[];
  counts: { files: number; videos: number; cueSheets: number; attention: number };
  /** Bytes across all files. */
  size: number;
}

export interface JobState {
  title: string;
  detail: string;
  summary: string;
  level: Level;
  /** 0..1, or null when there's no progress to report (the meter sweeps). */
  progress: number | null;
}
