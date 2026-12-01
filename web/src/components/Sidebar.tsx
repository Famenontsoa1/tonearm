import type { Album, Library } from "../types";
import { Cover } from "./Cover";
import { Icon, Logo } from "./Icon";

interface Props {
  library: Library;
  current: string;
  recent: Album[];
  query: string;
  onQuery: (q: string) => void;
  onNavigate: (path: string) => void;
}

export function Sidebar({ library, current, recent, query, onQuery, onNavigate }: Props) {
  const c = library.counts;
  const libraryLinks = [
    { key: "albums", icon: "albums", label: "Albums", count: library.albums.length },
    { key: "files", icon: "files", label: "All files", count: c.files },
    { key: "videos", icon: "video", label: "Videos", count: c.videos },
    { key: "cues", icon: "cue", label: "Cue sheets", count: c.cueSheets },
    { key: "attention", icon: "alert", label: "Needs attention", count: c.attention, warn: true },
  ];
  const tools = [
    { key: "convert", icon: "convert", label: "Convert" },
    { key: "tags", icon: "tag", label: "Tags" },
    { key: "quality", icon: "bars", label: "Quality check" },
    { key: "extract", icon: "scissors", label: "Extract and split" },
    { key: "rename", icon: "pencil", label: "Rename" },
    { key: "loudness", icon: "gauge", label: "Loudness" },
  ];
  return (
    <aside className="panel sidebar">
      <div className="brand">
        <Logo />
        <span className="brand-name">Tonearm</span>
        <button className="icon-btn" aria-label="Settings" title="Settings"><Icon name="sliders" /></button>
      </div>
      <label className="search">
        <Icon name="search" size={16} />
        <span className="sr-only">Search your files</span>
        <input type="search" placeholder="Search your files" value={query} onChange={(e) => onQuery(e.target.value)} />
      </label>
      <nav className="nav" aria-label="Tonearm">
        <div className="nav-section">
          <div className="nav-head">Library</div>
          {libraryLinks.map((l) => (
            <button key={l.key} className="nav-btn" aria-current={current === l.key ? "page" : undefined}
              onClick={() => onNavigate(l.key === "albums" ? "/" : `/${l.key}`)}>
              <Icon name={l.icon} />
              <span className="label">{l.label}</span>
              {l.count ? <span className={`count${l.warn ? " warn" : ""}`}>{l.count}</span> : null}
            </button>
          ))}
        </div>
        <div className="nav-section">
          <div className="nav-head">Tools</div>
          {tools.map((t) => (
            <button key={t.key} className="nav-btn" aria-current={current === t.key ? "page" : undefined}
              onClick={() => onNavigate(`/${t.key}`)}>
              <Icon name={t.icon} />
              <span className="label">{t.label}</span>
            </button>
          ))}
        </div>
        {recent.length > 0 && (
          <div className="nav-section">
            <div className="nav-head">Recent albums</div>
            {recent.map((a) => (
              <button key={a.id} className="recent" onClick={() => onNavigate(`/album/${a.id}`)}>
                <Cover album={a} className="cover" />
                <span className="ellipsis">
                  <div className="t ellipsis">{a.title}</div>
                  <div className="s ellipsis">{a.artist}</div>
                </span>
              </button>
            ))}
          </div>
        )}
      </nav>
      <button className="add-btn"><Icon name="plus" size={16} />Add files or folders</button>
    </aside>
  );
}
