import { useEffect, useMemo, useRef, useState } from "react";
import { Cover } from "../components/Cover";
import { Icon } from "../components/Icon";
import { count, size } from "../format";
import { player } from "../player";
import type { Album, Library, Suggestion } from "../types";

const FILTERS = [
  ["all", "All"], ["hires", "Hi-Res"], ["lossless", "Lossless"], ["lossy", "Lossy"], ["attention", "Needs attention"],
] as const;
const SORTS = [
  ["recent", "Recently added"], ["title", "Album title"], ["artist", "Artist"], ["year", "Year"], ["quality", "Quality"],
] as const;
type FilterKey = (typeof FILTERS)[number][0];
type SortKey = (typeof SORTS)[number][0];
const SPECIAL_NAMES: Record<string, string> = {
  nocover: "No cover art", noreplaygain: "No ReplayGain", split: "Single-file albums",
};
const SUGGESTION_ICONS: Record<string, [string, boolean]> = {
  fake: ["bars", true], damaged: ["alert", true], unreadable: ["alert", true],
  nocover: ["image", false], noreplaygain: ["gauge", false], split: ["scissors", false],
};

export const needsAttention = (a: Album) => a.tracks.some((t) => t.attention);

function readSort(): SortKey {
  try {
    const s = localStorage.getItem("tonearm.albumSort");
    if (s && SORTS.some(([k]) => k === s)) return s as SortKey;
  } catch { /* storage blocked */ }
  return "recent";
}

/** Same rules as LibraryPage.visible_albums in the desktop app. */
function visible(albums: Album[], filter: FilterKey, special: Suggestion | null, query: string, sort: SortKey) {
  let out = albums;
  if (special) out = out.filter((a) => special.albumIds.includes(a.id));
  if (filter === "hires") out = out.filter((a) => a.quality === "hires");
  else if (filter === "lossless") out = out.filter((a) => a.quality === "hires" || a.quality === "lossless");
  else if (filter === "lossy") out = out.filter((a) => a.quality === "lossy" || a.quality === "mixed");
  else if (filter === "attention") out = out.filter(needsAttention);
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length) {
    out = out.filter((a) => {
      const text = [a.title, a.artist, a.year, ...a.tracks.flatMap((t) => [t.title, t.artist])].join(" ").toLowerCase();
      return words.every((w) => text.includes(w));
    });
  }
  const rank: Record<string, number> = { hires: 0, lossless: 1, mixed: 2, lossy: 3, "": 4 };
  const by = (f: (a: Album) => string | number) => (x: Album, y: Album) => {
    const a = f(x), b = f(y);
    return a < b ? -1 : a > b ? 1 : 0;
  };
  const cmp = {
    recent: by((a) => -a.order),
    title: by((a) => a.title.toLowerCase()),
    artist: (x: Album, y: Album) => by((a) => a.artist.toLowerCase())(x, y) || by((a) => a.year)(x, y) || by((a) => a.title.toLowerCase())(x, y),
    year: (x: Album, y: Album) => by((a) => -(parseInt(a.year) || 0))(x, y) || by((a) => a.title.toLowerCase())(x, y),
    quality: (x: Album, y: Album) => by((a) => rank[a.quality] ?? 4)(x, y) || by((a) => a.title.toLowerCase())(x, y),
  }[sort];
  return [...out].sort(cmp);
}

function SortMenu({ sort, onSort }: { sort: SortKey; onSort: (k: SortKey) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [open]);
  return (
    <div className="sort" ref={ref}>
      <button className="sort-btn" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>
        {SORTS.find(([k]) => k === sort)![1]}<Icon name="chevron" size={16} />
      </button>
      {open && (
        <div className="menu" role="menu">
          {SORTS.map(([k, label]) => (
            <button key={k} role="menuitemradio" aria-checked={k === sort} onClick={() => { onSort(k); setOpen(false); }}>
              {label}{k === sort ? <Icon name="check" size={16} /> : null}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function AlbumCard({ album, onOpen }: { album: Album; onOpen: () => void }) {
  return (
    <div className="card" onClick={onOpen}>
      <div className="cover-wrap">
        <Cover album={album} />
        {needsAttention(album) && <span className="dot" title="Needs attention" />}
        <button className="quick" aria-label={`Play ${album.title}`} title="Play this album"
          onClick={(e) => { e.stopPropagation(); player.play(album.tracks.map((track) => ({ track, album }))); }}>
          <Icon name="play" size={20} />
        </button>
      </div>
      {/* The title is the card's link, so keyboard users can open albums too. */}
      <a className="title ellipsis" href={`#/album/${album.id}`} onClick={(e) => e.stopPropagation()}>{album.title}</a>
      <div className="meta">
        {album.badge && <span className={`badge ${album.quality || "none"}`}>{album.badge}</span>}
        <span className="ellipsis">{album.artist}</span>
      </div>
    </div>
  );
}

interface Props { library: Library; query: string; onOpen: (a: Album) => void }

export function AlbumsPage({ library, query, onOpen }: Props) {
  const [filter, setFilter] = useState<FilterKey>("all");
  const [special, setSpecial] = useState<Suggestion | null>(null);
  const [sort, setSortState] = useState<SortKey>(readSort);
  const setSort = (k: SortKey) => {
    setSortState(k);
    try { localStorage.setItem("tonearm.albumSort", k); } catch { /* storage blocked */ }
  };
  const shown = useMemo(() => visible(library.albums, filter, special, query, sort),
    [library.albums, filter, special, query, sort]);
  const files = library.counts.files;
  const sub = files ? [count(library.albums.length, "album"), count(files), library.size ? size(library.size) : ""]
    .filter(Boolean).join(", ") : "Nothing added yet";

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1 className="h1">Albums</h1>
          <div className="sub muted">{sub}</div>
        </div>
        {library.albums.length > 0 && (
          <div className="filters" role="group" aria-label="Show">
            {FILTERS.map(([k, label]) => (
              <button key={k} className={`chip${k === "attention" ? " warn" : ""}`}
                aria-pressed={!special && filter === k}
                onClick={() => { setSpecial(null); setFilter(k); }}>{label}</button>
            ))}
            {special && (
              <button className="chip" aria-pressed="true" onClick={() => setSpecial(null)}
                title="Show all albums again">
                {SPECIAL_NAMES[special.key] ?? special.title} ×
              </button>
            )}
            <span className="sep" />
            <SortMenu sort={sort} onSort={setSort} />
          </div>
        )}
      </header>

      {library.suggestions.length > 0 && (
        <section>
          <h2 className="h3">Worth a look</h2>
          <div className="shelf">
            {library.suggestions.map((s) => {
              const [icon, warn] = SUGGESTION_ICONS[s.key] ?? ["alert", false];
              return (
                <button key={s.key} className="sug" onClick={() => { setFilter("all"); setSpecial(s); }}>
                  <span className={`ico${warn ? " warn" : ""}`}><Icon name={icon} size={22} stroke={2.2} /></span>
                  <span className="ellipsis">
                    <div className="t ellipsis">{s.title}</div>
                    <div className="s ellipsis">{s.text}</div>
                  </span>
                </button>
              );
            })}
          </div>
        </section>
      )}

      {!files ? (
        <div className="empty">
          <h2>Your albums will show up here</h2>
          <p>Add files or folders. Tonearm never changes your originals: new files go next to them or into a folder you pick.</p>
          <button className="btn primary"><Icon name="plus" size={16} />Add files or folders</button>
        </div>
      ) : shown.length === 0 ? (
        <div className="empty"><h2>No albums match</h2><p>Try another filter or clear the search.</p></div>
      ) : (
        <div className="grid">
          {shown.map((a) => <AlbumCard key={a.id} album={a} onOpen={() => onOpen(a)} />)}
        </div>
      )}
    </div>
  );
}
