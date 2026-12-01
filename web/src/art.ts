// Album artwork: generated art for albums without a cover, and the header band colour.
// Ports of desktop/albums.py (paint_placeholder, band_color) and library.PALETTES.

export const PALETTES: [string, string, string][] = [
  ["#22304D", "#F2C879", "#0F1626"], ["#3B2F4F", "#E58FB0", "#251C33"], ["#1F3B36", "#9FD9C2", "#12261F"],
  ["#2E2A26", "#F08A5D", "#1B1916"], ["#34402A", "#D8E39A", "#202919"], ["#3F3A2E", "#F4EBD0", "#2A261E"],
  ["#1E2433", "#7FA7FF", "#131827"], ["#2B2F3A", "#E8B04B", "#1A1D25"], ["#1C2A2E", "#6FD0C9", "#10191C"],
  ["#2A1F33", "#C79BFF", "#1A1321"],
];

/** 32-bit seed from the album id.
 * Fallback only: the server sends the desktop's seed (md5 of repr(album.key)) as album.art.seed. */
export function seed(key: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < key.length; i++) {
    h ^= key.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

export function placeholderColors(key: string, s = seed(key)): [string, string, string] {
  return PALETTES[s % PALETTES.length];
}

/** Generated artwork as an SVG string on a 100×100 box: a sun, a block and a horizon line. */
export function placeholderSvg(key: string, s = seed(key)): string {
  const [bg, fg, fg2] = PALETTES[s % PALETTES.length];
  const variant = (s >>> 4) % 3;
  const cx = 30 + ((s >>> 8) % 45), cy = 25 + ((s >>> 12) % 45), r = 14 + ((s >>> 16) % 22);
  const [rx, ry, rw, rh] = ([[10, 58, 30, 34], [54, 12, 34, 76], [8, 70, 84, 8]] as const)[variant];
  const ly = variant === 2 ? 88 : 84;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" preserveAspectRatio="xMidYMid slice">` +
    `<rect width="100" height="100" fill="${bg}"/><circle cx="${cx}" cy="${cy}" r="${r}" fill="${fg}"/>` +
    `<rect x="${rx}" y="${ry}" width="${rw}" height="${rh}" fill="${fg2}"/>` +
    `<rect x="8" y="${ly}" width="84" height="2" fill="${fg}" fill-opacity="0.6"/></svg>`;
}

export function svgUrl(svg: string): string {
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

// ---- header band ----

function hexToRgb(hex: string): [number, number, number] {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function rgbToHsv(r: number, g: number, b: number): [number, number, number] {
  r /= 255; g /= 255; b /= 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
  let h = -1;
  if (d) {
    if (max === r) h = ((g - b) / d) % 6;
    else if (max === g) h = (b - r) / d + 2;
    else h = (r - g) / d + 4;
    h = (h * 60 + 360) % 360 / 360;
  }
  return [h, max ? d / max : 0, max];
}

function hsvToCss(h: number, s: number, v: number): string {
  const i = Math.floor(h * 6), f = h * 6 - i;
  const p = v * (1 - s), q = v * (1 - f * s), t = v * (1 - (1 - f) * s);
  const [r, g, b] = [[v, t, p], [q, v, p], [p, v, t], [p, q, v], [t, p, v], [v, p, q]][((i % 6) + 6) % 6];
  return `rgb(${Math.round(r * 255)}, ${Math.round(g * 255)}, ${Math.round(b * 255)})`;
}

const clamp = (x: number, lo: number, hi: number) => Math.min(Math.max(x, lo), hi);

/** Band colour for an album without a cover: a dark tint of its generated art. */
export function placeholderBand(key: string, artSeed?: number): string {
  const [h, s] = rgbToHsv(...hexToRgb(placeholderColors(key, artSeed ?? seed(key))[0]));
  return hsvToCss(Math.max(h, 0), clamp(s, 0.2, 0.5), 0.24);
}

/** Band colour from a cover: the dominant hue at value 0.24, saturation 0.22–0.5 (docs/design.md). */
export function bandFromImage(img: HTMLImageElement): string {
  const c = document.createElement("canvas");
  c.width = c.height = 16;
  const ctx = c.getContext("2d");
  if (!ctx) return hsvToCss(0.55, 0.08, 0.2);
  ctx.drawImage(img, 0, 0, 16, 16);
  const px = ctx.getImageData(0, 0, 16, 16).data;
  const buckets = new Map<number, [number, number, number]>();
  for (let i = 0; i < px.length; i += 4) {
    const [h, s, v] = rgbToHsv(px[i], px[i + 1], px[i + 2]);
    if (v < 0.1 || s < 0.14 || h < 0) continue;
    const b = Math.floor(h * 12) % 12;
    const e = buckets.get(b) ?? [0, 0, 0];
    e[0] += 1; e[1] += h; e[2] += s;
    buckets.set(b, e);
  }
  if (!buckets.size) return hsvToCss(0.55, 0.08, 0.2); // a neutral graphite for grey covers
  const [n, hs, ss] = [...buckets.values()].reduce((a, b) => (b[0] > a[0] ? b : a));
  return hsvToCss(hs / n, clamp(ss / n, 0.22, 0.5), 0.24);
}
