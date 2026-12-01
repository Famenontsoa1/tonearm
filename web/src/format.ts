/** Numbers the way the desktop app writes them: a real minus sign, one decimal. */
export function db(v: number | null): string {
  if (v == null) return "";
  const s = Math.abs(v).toFixed(1);
  return `${v < 0 ? "−" : v > 0 ? "+" : ""}${s} dB`;
}

export function duration(sec: number): string {
  const s = Math.round(sec);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}` : `${m}:${String(r).padStart(2, "0")}`;
}

export function size(bytes: number): string {
  // formats.format_size: 1024-based, one decimal.
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = bytes, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return i === 0 ? `${v.toFixed(0)} B` : `${v.toFixed(1)} ${units[i]}`;
}

export function count(n: number, word = "file"): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}
