import { demoJob, demoLibrary } from "./demo";
import type { Album, JobState, Level, Library, PlayInfo, Quality, Suggestion, Track } from "./types";

export interface LoadResult {
  library: Library;
  job: JobState | null;
  /** True when the server couldn't be reached and the demo library is shown instead. */
  demo: boolean;
}

// ---- what src/tonearm/server/state.py sends (Library.snapshot) ----

interface RawItem {
  id: string; name: string; kind: "audio" | "video" | "cue"; order: number;
  title: string; artist: string; track: number | null; disc: number | null;
  quality_short: string; quality_kind: string; duration: number | null; size: number | null;
  track_gain: number | null; status: string; level: string; issue: string | null; play?: PlayInfo;
  /** Set on the tracks of an SACD disc image: the disc's own item ID. Albums list these tracks, not the disc. */
  part_of?: string | null;
}
interface RawAlbum {
  id: string; title: string; artist: string; kind: "audio" | "video"; year: string; order: number;
  quality: string; badge: string; quality_text: string; summary: string; size: number | null;
  album_gain: number | null; splittable: boolean; items: string[]; cues: string[];
  cover?: string | null; release_kind?: string; art?: { seed: number; colors: string[] };
}
interface RawSnapshot {
  items: RawItem[];
  albums: RawAlbum[];
  suggestions: { key: string; title: string; text: string; albums: string[]; items: string[] }[];
}

function toTrack(it: RawItem, multiDisc: boolean): Track {
  const n = it.track ? (multiDisc && it.disc ? `${it.disc}-${it.track}` : String(it.track)) : "";
  return {
    id: it.id, number: n, title: it.title, artist: it.artist || it.name, quality: it.quality_short ?? "",
    hires: it.quality_kind === "hires", gainDb: it.track_gain, duration: it.duration ?? 0,
    status: it.status ?? "", level: (it.level ?? "") as Level, attention: !!it.issue, play: it.play,
  };
}

/** Turns the server's snapshot into the shape the pages use. */
export function fromSnapshot(raw: RawSnapshot): Library {
  const byId = new Map(raw.items.map((i) => [i.id, i]));
  const albums: Album[] = raw.albums.map((a) => {
    const items = a.items.map((id) => byId.get(id)).filter((i): i is RawItem => !!i);
    const multiDisc = new Set(items.map((i) => i.disc ?? 1)).size > 1;
    const cueTracks = a.cues.length ? "Its cue sheet lists the tracks" : "It has a cue sheet inside";
    return {
      id: a.id, title: a.title, artist: a.artist, kind: a.kind, year: a.year,
      releaseType: a.release_kind ?? (a.kind === "video" ? "Video" : "Album"),
      quality: (a.quality ?? "") as Quality, badge: a.badge, qualityText: a.quality_text,
      albumGainDb: a.album_gain, summary: a.summary,
      // Covers are at most 360 px on screen (the desktop's CoverCache.SIZE); x2 for sharp screens.
      cover: a.cover ? `${a.cover}${a.cover.includes("?") ? "&" : "?"}size=720` : null,
      artSeed: a.art?.seed,
      order: a.order, tracks: items.map((i) => toTrack(i, multiDisc)),
      splitText: a.splittable ? `This album is one long file. ${cueTracks}: split it into separate files, bit-perfect.` : undefined,
    };
  });
  const suggestions: Suggestion[] = raw.suggestions.map((s) => ({ key: s.key, title: s.title, text: s.text, albumIds: s.albums }));
  const media = raw.items.filter((i) => i.kind !== "cue" && !i.part_of);
  return {
    albums, suggestions,
    counts: {
      files: media.length,
      videos: raw.items.filter((i) => i.kind === "video").length,
      cueSheets: raw.items.filter((i) => i.kind === "cue").length,
      attention: raw.items.filter((i) => i.issue).length,
    },
    size: media.reduce((n, i) => n + (i.size ?? 0), 0),
  };
}

/** GET /api/library, or the demo library when there's no server. */
export async function loadLibrary(): Promise<LoadResult> {
  try {
    const res = await fetch("/api/library", { headers: { Accept: "application/json" } });
    const type = res.headers.get("content-type") ?? "";
    if (res.ok && type.includes("application/json")) {
      return { library: fromSnapshot((await res.json()) as RawSnapshot), job: null, demo: false };
    }
  } catch {
    // no server: fall through to the demo
  }
  return { library: demoLibrary, job: demoJob, demo: true };
}
