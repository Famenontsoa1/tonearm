// Playback in the browser: one <audio> element, a queue, and the words for what happens to the sound.
//
// The browser plays the file as it is when it says it can (canPlayType); otherwise, or when it tries and fails,
// the server sends the audio as FLAC made as it plays (GET /api/items/{id}/stream?start=s). Browsers can't
// play bit-perfect: they hand the sound to the system's mixer. The player bar says so.

import { useSyncExternalStore } from "react";
import type { Album, Track } from "./types";

export type Repeat = "off" | "all" | "one";
export type PlayState = "stopped" | "loading" | "playing" | "paused";
/** How the current track gets to the browser: the file as it is, or FLAC made by the server as it plays. */
export type Route = "file" | "flac";

export interface Item { track: Track; album: Album }
export interface Entry extends Item { uid: string }
export interface Notice { text: string; level: "info" | "warn" | "error"; id: number }

const REPEATS: Repeat[] = ["off", "all", "one"];
let uids = 0;
const entry = (x: Item): Entry => ({ track: x.track, album: x.album, uid: `q${++uids}` });

/** The same rules as tonearm/playback/queue.py, so the desktop app and the browser behave alike. */
export class PlayQueue {
  entries: Entry[] = [];
  /** The entry playing (or paused, or about to play); -1 for none. */
  index = -1;
  repeat: Repeat = "off";
  shuffle = false;
  private unshuffled: Entry[] = [];

  constructor(private random: () => number = Math.random) {}

  get length(): number { return this.entries.length; }
  get current(): Entry | null { return this.entries[this.index] ?? null; }
  find(uid: string): number { return this.entries.findIndex((e) => e.uid === uid); }

  /** What plays after the current entry: `auto` when it ends by itself (repeat one plays it again), else Next. */
  following(auto = true): number | null {
    const n = this.entries.length;
    if (n === 0) return null;
    if (this.index < 0) return 0;
    if (auto && this.repeat === "one") return this.index;
    if (this.index + 1 < n) return this.index + 1;
    return this.repeat === "off" ? null : 0;
  }

  preceding(): number | null {
    if (!this.entries.length) return null;
    if (this.index > 0) return this.index - 1;
    return this.repeat !== "off" ? this.entries.length - 1 : this.index === 0 ? 0 : null;
  }

  get upcoming(): Entry[] { return this.index >= 0 ? this.entries.slice(this.index + 1) : [...this.entries]; }

  replace(items: Item[], start = 0): Entry | null {
    this.entries = items.map(entry);
    this.index = this.entries.length ? Math.min(Math.max(start, 0), this.entries.length - 1) : -1;
    this.unshuffled = [...this.entries];
    if (this.shuffle) this.shuffleUpcoming();
    return this.current;
  }

  add(items: Item[]): Entry[] {
    const added = items.map(entry);
    this.entries.push(...added);
    this.unshuffled.push(...added);
    return added;
  }

  addNext(items: Item[]): Entry[] {
    const added = items.map(entry);
    const at = this.index >= 0 ? this.index + 1 : 0;
    this.entries.splice(at, 0, ...added);
    const cur = this.current;
    const k = cur ? this.unshuffled.indexOf(cur) : -1;
    this.unshuffled.splice(k >= 0 ? k + 1 : 0, 0, ...added);
    return added;
  }

  /** Take entries out; removing the one playing moves `index` to the entry after it. */
  remove(uidList: string[]): void {
    const gone = new Set(uidList);
    const cur = this.current;
    const keep = this.entries.filter((e) => !gone.has(e.uid));
    if (cur && gone.has(cur.uid)) {
      const after = this.entries.slice(this.index + 1).find((e) => !gone.has(e.uid));
      this.index = after ? keep.indexOf(after) : -1;
    } else {
      this.index = cur ? keep.indexOf(cur) : -1;
    }
    this.entries = keep;
    this.unshuffled = this.unshuffled.filter((e) => !gone.has(e.uid));
  }

  move(uid: string, to: number): void {
    const i = this.find(uid);
    if (i < 0) return;
    const cur = this.current;
    const [e] = this.entries.splice(i, 1);
    this.entries.splice(Math.max(0, Math.min(to, this.entries.length)), 0, e);
    this.index = cur ? this.entries.indexOf(cur) : -1;
  }

  clear(): void {
    this.entries = [];
    this.unshuffled = [];
    this.index = -1;
  }

  jump(index: number | null): Entry | null {
    if (index == null || index < 0 || index >= this.entries.length) return null;
    this.index = index;
    return this.current;
  }

  cycleRepeat(): Repeat {
    this.repeat = REPEATS[(REPEATS.indexOf(this.repeat) + 1) % REPEATS.length];
    return this.repeat;
  }

  setShuffle(on: boolean): void {
    if (on === this.shuffle) return;
    this.shuffle = on;
    if (on) {
      this.unshuffled = [...this.entries];
      this.shuffleUpcoming();
      return;
    }
    // Back to the order they were added in, from the current entry on.
    const cur = this.current;
    const known = new Set(this.unshuffled);
    const order = [...this.unshuffled.filter((e) => this.entries.includes(e)), ...this.entries.filter((e) => !known.has(e))];
    if (cur) {
      const played = this.entries.slice(0, this.index);
      const rest = order.filter((e) => e !== cur && !played.includes(e));
      this.entries = [...played, cur, ...rest];
      this.index = played.length;
    } else {
      this.entries = order;
    }
  }

  private shuffleUpcoming(): void {
    const head = this.index >= 0 ? this.entries.slice(0, this.index + 1) : [];
    const tail = this.entries.slice(head.length);
    for (let i = tail.length - 1; i > 0; i--) {
      const j = Math.floor(this.random() * (i + 1));
      [tail[i], tail[j]] = [tail[j], tail[i]];
    }
    this.entries = [...head, ...tail];
  }
}

function count(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function load<T>(key: string, ok: (v: unknown) => v is T, fallback: T): T {
  try {
    const raw = localStorage.getItem(`tonearm.${key}`);
    if (raw != null) {
      const v: unknown = JSON.parse(raw);
      if (ok(v)) return v;
    }
  } catch { /* storage blocked or bad value */ }
  return fallback;
}

function save(key: string, value: unknown): void {
  try { localStorage.setItem(`tonearm.${key}`, JSON.stringify(value)); } catch { /* storage blocked */ }
}

const isNumber = (v: unknown): v is number => typeof v === "number" && v >= 0 && v <= 1;
const isBool = (v: unknown): v is boolean => typeof v === "boolean";
const isRepeat = (v: unknown): v is Repeat => REPEATS.includes(v as Repeat);

/** Plays the queue. Components follow it with usePlayer() (any change) or usePosition() (the clock). */
export class Player {
  readonly queue = new PlayQueue();
  state: PlayState = "stopped";
  /** Seconds into the current track. */
  position = 0;
  /** Seconds; from the library, or from the file once the browser has read it. */
  duration = 0;
  volume = load("volume", isNumber, 0.8);
  muted = false;
  route: Route | null = null;
  /** What went wrong with the current track, shown under its title. */
  error = "";
  notice: Notice | null = null;
  /** Set when there's no server (the demo library): nothing can be played. */
  demo = false;

  private el: HTMLAudioElement | null = null;
  /** Where the FLAC stream began: the audio element counts from 0 again. */
  private offset = 0;
  private fails = 0;
  private version = 0;
  private tick = 0;
  private listeners = new Set<() => void>();
  private tickers = new Set<() => void>();
  private noticeTimer = 0;
  private lastSessionUpdate = 0;

  constructor() {
    this.queue.repeat = load("repeat", isRepeat, "off");
    this.queue.shuffle = load("shuffle", isBool, false);
  }

  // ---------------------------------------------------------------- following changes

  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };
  subscribeTick = (fn: () => void) => { this.tickers.add(fn); return () => { this.tickers.delete(fn); }; };
  getVersion = () => this.version;
  getTick = () => this.tick;

  private changed(): void {
    this.version++;
    this.listeners.forEach((fn) => fn());
    this.moved();
  }

  private moved(): void {
    this.tick++;
    this.tickers.forEach((fn) => fn());
  }

  get active(): boolean { return this.queue.length > 0; }
  get current(): Entry | null { return this.queue.current; }
  get playing(): boolean { return this.state === "playing" || this.state === "loading"; }

  notify(text: string, level: Notice["level"] = "info"): void {
    this.notice = { text, level, id: (this.notice?.id ?? 0) + 1 };
    window.clearTimeout(this.noticeTimer);
    this.noticeTimer = window.setTimeout(() => { this.notice = null; this.changed(); }, level === "info" ? 4000 : 7000);
    this.changed();
  }

  // ---------------------------------------------------------------- what people ask for

  /** Splits what can be played from what can't, and says why some were left out. */
  private playable(items: Item[]): Item[] {
    if (this.demo) {
      this.notify("Playing needs Tonearm's server: this is the demo library. Start it with “tonearm web”.", "warn");
      return [];
    }
    const ok: Item[] = [];
    const left: Map<string, number> = new Map();
    for (const it of items) {
      const why = it.track.play?.unplayable;
      if (why) left.set(why, (left.get(why) ?? 0) + 1);
      else ok.push(it);
    }
    if (left.size) {
      const parts = [...left].map(([why, n]) => (ok.length ? `${why} (${count(n, "file")} left out)` : why));
      this.notify(`${parts.join(". ")}.`, "warn");
    }
    return ok;
  }

  /** Play these in order (the queue becomes them), from `start` when given. */
  play(items: Item[], start?: Track): void {
    const no = start?.play?.unplayable;
    if (no && !this.demo) {
      this.notify(`${no}. ${start?.play?.why ?? ""}`.trim(), "warn");
      return;
    }
    const ok = this.playable(items);
    if (!ok.length) return;
    let i = start ? Math.max(0, ok.findIndex((x) => x.track.id === start.id)) : 0;
    if (this.queue.shuffle && !start) i = Math.floor(Math.random() * ok.length);
    this.queue.replace(ok, i);
    this.fails = 0;
    this.load(0);
  }

  playNext(items: Item[]): void {
    const ok = this.playable(items);
    if (!ok.length) return;
    if (!this.active) { this.play(ok); return; }
    this.queue.addNext(ok);
    this.notify(`${count(ok.length, "track")} will play next.`);
  }

  add(items: Item[]): void {
    const ok = this.playable(items);
    if (!ok.length) return;
    if (!this.active) { this.play(ok); return; }
    this.queue.add(ok);
    this.notify(`Added ${count(ok.length, "track")} to the queue.`);
  }

  toggle(): void {
    if (!this.queue.current) {
      if (this.active) { this.queue.jump(0); this.load(0); }
      return;
    }
    const a = this.audio();
    if (this.playing) {
      a.pause();
      this.state = "paused";
      this.changed();
    } else if (this.state === "paused" && a.currentSrc) {
      this.state = "loading";
      a.play().catch((e) => this.refused(e));
      this.changed();
    } else {
      this.load(this.state === "paused" ? this.position : 0);
    }
  }

  next(): void {
    const i = this.queue.following(false);
    if (i == null) return;
    this.queue.jump(i);
    this.load(0);
  }

  previous(): void {
    if (this.position > 3 && this.state !== "stopped") { this.seek(0); return; }
    const i = this.queue.preceding();
    if (i == null) { this.seek(0); return; }
    this.queue.jump(i);
    this.load(0);
  }

  seek(position: number): void {
    if (!this.queue.current) return;
    const to = Math.max(0, this.duration ? Math.min(position, this.duration - 0.05) : position);
    this.position = to;
    if (this.state === "stopped") this.load(to);
    else if (this.route === "flac") this.load(to, this.state === "paused", "flac");    // a new stream from there
    else {
      this.audio().currentTime = to;
      this.moved();
    }
    this.sessionPosition(true);
  }

  stop(): void {
    const a = this.el;
    if (a) { a.pause(); a.removeAttribute("src"); a.load(); }
    this.state = "stopped";
    this.position = 0;
    this.changed();
    this.updateSession();
  }

  jump(uid: string): void {
    const i = this.queue.find(uid);
    if (i < 0) return;
    this.queue.jump(i);
    this.fails = 0;
    this.load(0);
  }

  remove(uidList: string[]): void {
    const cur = this.queue.current;
    this.queue.remove(uidList);
    if (cur && this.queue.current !== cur) {
      if (this.queue.current && this.state !== "stopped") this.load(0);
      else this.stop();
    }
    this.changed();
  }

  move(uid: string, to: number): void {
    this.queue.move(uid, to);
    this.changed();
  }

  /** Moves these right after the one playing. */
  moveNext(uidList: string[]): void {
    let to = this.queue.index + 1;
    for (const uid of uidList) {
      const i = this.queue.find(uid);
      if (i < 0 || i === this.queue.index) continue;
      const target = i < to ? to - 1 : to;
      this.queue.move(uid, target);
      to = target + 1;
    }
    this.changed();
  }

  clear(): void {
    this.stop();
    this.queue.clear();
    this.error = "";
    this.route = null;
    this.changed();
  }

  setVolume(v: number): void {
    this.volume = Math.max(0, Math.min(1, v));
    this.muted = false;
    save("volume", this.volume);
    this.applyVolume();
    this.changed();
  }

  toggleMute(): void {
    this.muted = !this.muted || this.volume <= 0.001;
    if (!this.muted && this.volume <= 0.001) this.volume = 0.5;
    this.applyVolume();
    this.changed();
  }

  cycleRepeat(): void {
    save("repeat", this.queue.cycleRepeat());
    this.changed();
  }

  setShuffle(on: boolean): void {
    this.queue.setShuffle(on);
    save("shuffle", on);
    this.changed();
  }

  // ---------------------------------------------------------------- the audio element

  private audio(): HTMLAudioElement {
    if (this.el) return this.el;
    const a = new Audio();
    a.preload = "auto";
    a.addEventListener("playing", () => { this.state = "playing"; this.fails = 0; this.changed(); this.updateSession(); });
    a.addEventListener("waiting", () => { if (this.state === "playing") { this.state = "loading"; this.changed(); } });
    a.addEventListener("pause", () => {
      // The browser can pause by itself (headphones unplugged, another tab took the audio).
      if (a.paused && !a.ended && this.playing) { this.state = "paused"; this.changed(); this.updateSession(); }
    });
    a.addEventListener("timeupdate", () => {
      if (!a.currentSrc) return;
      this.position = this.offset + a.currentTime;
      this.moved();
      this.sessionPosition(false);
    });
    a.addEventListener("durationchange", () => {
      if (this.route === "file" && Number.isFinite(a.duration) && a.duration > 0) {
        this.duration = a.duration;
        this.moved();
      }
    });
    a.addEventListener("ended", () => this.ended());
    a.addEventListener("error", () => { if (a.getAttribute("src")) void this.failed(); });
    this.el = a;
    this.applyVolume();
    this.mediaKeys();
    return a;
  }

  private applyVolume(): void {
    // The same curve as the desktop app's shared mode, so the slider feels even.
    if (this.el) this.el.volume = this.muted ? 0 : this.volume ** 3;
  }

  private url(t: Track, route: Route, start: number): string {
    const base = `/api/items/${encodeURIComponent(t.id)}`;
    if (route === "file") return `${base}/audio${start > 0 ? `#t=${start.toFixed(3)}` : ""}`;
    return `${base}/stream${start > 0 ? `?start=${start.toFixed(3)}` : ""}`;
  }

  /** Starts the current entry `start` seconds in. */
  private load(start: number, paused = false, route?: Route): void {
    const e = this.queue.current;
    if (!e) return;
    const a = this.audio();
    const mime = e.track.play?.mime;
    this.route = route ?? (mime && a.canPlayType(mime) ? "file" : "flac");
    this.offset = this.route === "flac" ? start : 0;
    this.error = "";
    this.position = start;
    this.duration = e.track.duration || 0;
    a.src = this.url(e.track, this.route, start);
    this.state = paused ? "paused" : "loading";
    if (!paused) a.play().catch((err) => this.refused(err));
    this.changed();
    this.updateSession();
  }

  private refused(err: unknown): void {
    const name = err instanceof DOMException ? err.name : "";
    if (name === "AbortError") return;           // a newer track or seek took over
    if (name === "NotAllowedError") {
      this.state = "paused";
      this.notify("The browser wants a click before it plays sound. Press play.", "warn");
      return;
    }
    // Errors with the file itself arrive as the element's "error" event.
  }

  private ended(): void {
    const i = this.queue.following(true);
    if (i == null) {
      this.state = "stopped";
      this.position = 0;
      this.changed();
      this.updateSession();
      return;
    }
    this.queue.jump(i);
    this.load(0);
  }

  /** The browser couldn't play it: try FLAC made on the fly, then skip to the next file. */
  private async failed(): Promise<void> {
    const e = this.queue.current;
    if (!e) return;
    const at = this.position;
    if (this.route === "file") {
      this.load(at, this.state === "paused", "flac");
      return;
    }
    // Ask the server why (missing file, can't be played): its errors come as JSON.
    let msg = `Your browser couldn't play ${e.track.title}.`;
    try {
      const r = await fetch(`/api/items/${encodeURIComponent(e.track.id)}/audio`, { headers: { Range: "bytes=0-0" } });
      if (!r.ok) {
        const body = (await r.json()) as { error?: string };
        if (body.error) msg = body.error;
      }
    } catch { /* the server went away */
      msg = "Tonearm's server isn't answering. Check that “tonearm web” is still running.";
    }
    if (this.queue.current !== e) return;        // something else started meanwhile
    this.error = msg;
    this.fails++;
    const nxt = this.queue.following(false);
    if (nxt != null && nxt !== this.queue.index && this.fails < this.queue.length) {
      this.notify(msg, "warn");
      this.queue.jump(nxt);
      this.load(0);
      return;
    }
    this.el?.removeAttribute("src");
    this.state = "stopped";
    this.notify(msg, "error");
  }

  // ---------------------------------------------------------------- media keys and the system's now playing

  private mediaKeys(): void {
    if (!("mediaSession" in navigator)) return;
    const ms = navigator.mediaSession;
    const on = (action: MediaSessionAction, fn: MediaSessionActionHandler) => {
      try { ms.setActionHandler(action, fn); } catch { /* not supported here */ }
    };
    on("play", () => { if (!this.playing) this.toggle(); });
    on("pause", () => { if (this.playing) this.toggle(); });
    on("stop", () => this.stop());
    on("previoustrack", () => this.previous());
    on("nexttrack", () => this.next());
    on("seekto", (d) => { if (d.seekTime != null) this.seek(d.seekTime); });
    on("seekbackward", (d) => this.seek(this.position - (d.seekOffset ?? 10)));
    on("seekforward", (d) => this.seek(this.position + (d.seekOffset ?? 10)));
  }

  private updateSession(): void {
    if (!("mediaSession" in navigator)) return;
    const ms = navigator.mediaSession;
    const e = this.queue.current;
    ms.playbackState = !e || this.state === "stopped" ? "none" : this.playing ? "playing" : "paused";
    if (!e) { ms.metadata = null; return; }
    if (ms.metadata?.title !== e.track.title || ms.metadata?.album !== e.album.title) {
      ms.metadata = new MediaMetadata({
        title: e.track.title, artist: e.track.artist, album: e.album.title,
        artwork: e.album.cover ? [{ src: e.album.cover, sizes: "720x720" }] : [],
      });
    }
    this.sessionPosition(true);
  }

  private sessionPosition(now: boolean): void {
    if (!("mediaSession" in navigator) || !this.duration) return;
    const t = Date.now();
    if (!now && t - this.lastSessionUpdate < 1000) return;
    this.lastSessionUpdate = t;
    try {
      navigator.mediaSession.setPositionState({
        duration: this.duration, playbackRate: 1, position: Math.min(this.position, this.duration),
      });
    } catch { /* bad numbers for a moment while loading */ }
  }
}

export const player = new Player();

/** Re-renders on every change except the clock. */
export function usePlayer(): Player {
  useSyncExternalStore(player.subscribe, player.getVersion);
  return player;
}

/** Re-renders as the position moves too. */
export function usePosition(): Player {
  useSyncExternalStore(player.subscribeTick, player.getTick);
  return player;
}

/** The words for what happens to the sound on its way: the player bar's path button. */
export function pathWords(e: Entry, route: Route | null): { title: string; lines: string[] } {
  const stream = e.track.play?.stream ?? "Tonearm sends it as FLAC, made as it plays";
  const what = e.track.quality ? `this ${e.track.quality} file` : "this file";
  const first = route !== "flac" ? `Your browser gets ${what} as it is and decodes it itself.`
    : e.album.kind === "video" ? `This is a video, so your browser gets only its sound. ${stream}.`
      : `Your browser can't play ${what} as it is. ${stream}.`;
  return {
    title: "Played by your browser",
    lines: [
      first,
      "Then your system mixes it with other sounds and may resample it, so it isn't bit-perfect. There can be a short gap between tracks.",
      "For bit-perfect, gapless playback, use the desktop app.",
    ],
  };
}
