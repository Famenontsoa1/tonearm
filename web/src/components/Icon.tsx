// Line icons in the style of desktop/icons.py: round caps, 1.8 px strokes on a 24 px box.
import type { ReactNode } from "react";

const PATHS: Record<string, string> = {
  albums: "M4 4h16v16H4z M12 12m-3.2 0a3.2 3.2 0 1 0 6.4 0a3.2 3.2 0 1 0 -6.4 0",
  files: "M4 7h16 M4 12h16 M4 17h10",
  video: "M3 7h13v10H3z M16 10.5l5-3v9l-5-3",
  cue: "M9 6h11 M9 12h11 M9 18h11 M4 6h.01 M4 12h.01 M4 18h.01",
  alert: "M12 3.5l9.5 16.5h-19z M12 10v4.5 M12 17.6v.01",
  convert: "M20 11a8 8 0 0 0-14.6-4.5L4 8 M4 4v4h4 M4 13a8 8 0 0 0 14.6 4.5L20 16 M20 20v-4h-4",
  tag: "M3 12V4h8l10 10-7 7z M7.5 7.5h.01",
  bars: "M5 20v-6 M9.5 20V9 M14 20V5 M18.5 20v-9",
  scissors: "M6 6m-3 0a3 3 0 1 0 6 0a3 3 0 1 0 -6 0 M6 18m-3 0a3 3 0 1 0 6 0a3 3 0 1 0 -6 0 M8.2 7.8L20 18 M8.2 16.2L20 6",
  pencil: "M4 20l1-5L16 4l4 4L9 19z",
  gauge: "M4 17a8 8 0 0 1 16 0 M12 17l3.5-5",
  search: "M10.5 10.5m-6.5 0a6.5 6.5 0 1 0 13 0a6.5 6.5 0 1 0 -13 0 M15.5 15.5L20 20",
  sliders: "M4 7h9 M17 7h3 M4 17h3 M11 17h9 M15 5v4 M9 15v4",
  plus: "M12 5v14 M5 12h14",
  image: "M4 5h16v14H4z M4 16l5-5 4 4 2-2 5 5 M15 9h.01",
  chevron: "M7 10l5 5 5-5",
  back: "M15 5l-7 7 7 7",
  dots: "M6 12h.01 M12 12h.01 M18 12h.01",
  check: "M5 12.5l4.5 4.5L19 7.5",
  list: "M9 7h11 M9 12h11 M9 17h11 M4.5 7h.01 M4.5 12h.01 M4.5 17h.01",
  panel: "M4 5h16v14H4z M15 5v14",
  shuffle: "M3 7h3.5c4.5 0 6.5 10 11 10H21 M3 17h3.5c1.7 0 3-1.4 4-3.2 M13.5 10.2c1-1.8 2.3-3.2 4-3.2H21 M18.5 4.5L21 7l-2.5 2.5 M18.5 14.5L21 17l-2.5 2.5",
  repeat: "M4 11.5V10a3.5 3.5 0 0 1 3.5-3.5H20 M17 3.5l3 3-3 3 M20 12.5V14a3.5 3.5 0 0 1-3.5 3.5H4 M7 20.5l-3-3 3-3",
  playing: "M5 18v-5 M9.5 18V8 M14 18v-7 M18.5 18V5",
  close: "M6 6l12 12 M18 6L6 18",
  trash: "M4 7h16 M9 7V4h6v3 M6 7l1 13h10l1-13",
};

// Icons with filled parts (the same shapes as desktop/icons.py).
const SHAPES: Record<string, ReactNode> = {
  play: <path d="M8 5.6v12.8a1 1 0 0 0 1.53.85l10.2-6.4a1 1 0 0 0 0-1.7L9.53 4.75A1 1 0 0 0 8 5.6z" fill="currentColor" strokeWidth={1} />,
  pause: <><rect x="6.5" y="5" width="3.8" height="14" rx="1.2" fill="currentColor" stroke="none" />
    <rect x="13.7" y="5" width="3.8" height="14" rx="1.2" fill="currentColor" stroke="none" /></>,
  next: <><path d="M5.5 6.3v11.4a.9.9 0 0 0 1.4.75l8.3-5.7a.9.9 0 0 0 0-1.5L6.9 5.55a.9.9 0 0 0-1.4.75z" fill="currentColor" stroke="none" />
    <path d="M18.5 5.5v13" /></>,
  prev: <><path d="M18.5 6.3v11.4a.9.9 0 0 1-1.4.75l-8.3-5.7a.9.9 0 0 1 0-1.5l8.3-5.7a.9.9 0 0 1 1.4.75z" fill="currentColor" stroke="none" />
    <path d="M5.5 5.5v13" /></>,
  repeat1: <><path d={PATHS.repeat} /><path d="M11 10.6l1.6-1.1v5" strokeWidth={1.6} /></>,
  volume: <><path d="M4 9.5v5h3.4l4.6 4V5.5l-4.6 4z" fill="currentColor" strokeWidth={1} />
    <path d="M15.5 9a4.2 4.2 0 0 1 0 6 M18.2 6.3a8 8 0 0 1 0 11.4" /></>,
  mute: <><path d="M4 9.5v5h3.4l4.6 4V5.5l-4.6 4z" fill="currentColor" strokeWidth={1} />
    <path d="M16 10l4.5 4.5 M20.5 10L16 14.5" /></>,
  queue: <><path d="M4 6h13 M4 11h13 M4 16h6" />
    <path d="M14 14.2v6.1a.6.6 0 0 0 .9.5l4.7-3a.6.6 0 0 0 0-1l-4.7-3a.6.6 0 0 0-.9.4z" fill="currentColor" stroke="none" /></>,
};

export function Icon({ name, size = 18, stroke = 1.8 }: { name: string; size?: number; stroke?: number }) {
  return (
    <svg className="i" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth={name === "dots" ? 3 : stroke} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {SHAPES[name] ?? <path d={PATHS[name] ?? ""} />}
    </svg>
  );
}

/** The tonearm mark next to the name (GUESS: drawn by eye from the screenshot; assets/tonearm.png is the app icon). */
export function Logo() {
  return (
    <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
      <circle cx="12" cy="14" r="10" fill="#0A0D0F" stroke="#3A4246" strokeWidth="1.4" />
      <circle cx="12" cy="14" r="3" fill="#5FD3BC" />
      <path d="M22 3 L16 14 L13 15" fill="none" stroke="#E9EEED" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}
