// Line icons in the style of desktop/icons.py: round caps, 1.8 px strokes on a 24 px box.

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
};

export function Icon({ name, size = 18, stroke = 1.8 }: { name: string; size?: number; stroke?: number }) {
  return (
    <svg className="i" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth={name === "dots" ? 3 : stroke} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={PATHS[name] ?? ""} />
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
