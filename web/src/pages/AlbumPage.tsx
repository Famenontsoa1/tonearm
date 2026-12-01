import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { bandFromImage, placeholderBand } from "../art";
import { Cover } from "../components/Cover";
import { Icon } from "../components/Icon";
import { useDismiss } from "../components/PlayerBar";
import { db, duration } from "../format";
import { player, usePlayer, type Item } from "../player";
import type { Album, Track } from "../types";

/** Bricolage 74 px, shrinking to fit one line, never under 34 px. */
function FitTitle({ text }: { text: string }) {
  const ref = useRef<HTMLHeadingElement>(null);
  const [px, setPx] = useState(74);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const fit = () => {
      el.style.fontSize = "74px";
      const ratio = el.clientWidth / Math.max(1, el.scrollWidth);
      setPx(ratio >= 1 ? 74 : Math.max(34, Math.floor(74 * ratio)));
    };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el.parentElement ?? el);
    document.fonts?.ready.then(fit);
    return () => ro.disconnect();
  }, [text]);
  return <h1 ref={ref} className="album-title" style={{ fontSize: px, textOverflow: "ellipsis" }} title={text}>{text}</h1>;
}

function useBand(album: Album): string {
  const [band, setBand] = useState(() => placeholderBand(album.id, album.artSeed));
  useEffect(() => {
    if (!album.cover) { setBand(placeholderBand(album.id, album.artSeed)); return; }
    const img = new Image();
    img.onload = () => setBand(bandFromImage(img));
    img.src = album.cover;
  }, [album.id, album.cover, album.artSeed]);
  return band;
}

/** Play next and Add to queue, for the album or the selected track. */
function MoreMenu({ items, label }: { items: Item[]; label: string }) {
  const [open, setOpen] = useState(false);
  const ref = useDismiss(open, () => setOpen(false));
  const pick = (fn: () => void) => () => { setOpen(false); fn(); };
  return (
    <div className="sort" ref={ref}>
      <button className="icon-btn" aria-label="More actions" title="More actions" aria-haspopup="menu" aria-expanded={open}
        onClick={() => setOpen(!open)}>
        <Icon name="dots" size={20} />
      </button>
      {open && (
        <div className="menu left" role="menu" aria-label={label}>
          <button role="menuitem" onClick={pick(() => player.playNext(items))}>Play {label} next</button>
          <button role="menuitem" onClick={pick(() => player.add(items))}>Add {label} to the queue</button>
        </div>
      )}
    </div>
  );
}

/** The "#" cell: the track number, or what's playing; a play button on hover. */
function NumberCell({ track, now, playing, onPlay }: { track: Track; now: boolean; playing: boolean; onPlay: () => void }) {
  const no = track.play?.unplayable;
  const label = now ? (playing ? "Pause" : "Play") : no ? no : `Play ${track.title}`;
  return (
    <span className="num-wrap">
      {now ? <span className="now-icon"><Icon name={playing ? "playing" : "pause"} size={16} stroke={2.2} /></span>
        : <span className="n">{track.number}</span>}
      <button className="rowplay" aria-label={label} title={no ? `${no}. ${track.play?.why ?? ""}` : label}
        aria-disabled={!!no || undefined} tabIndex={-1}
        onClick={(e) => { e.stopPropagation(); onPlay(); }}>
        <Icon name={now && playing ? "pause" : "play"} size={14} />
      </button>
    </span>
  );
}

export function AlbumPage({ album, onBack }: { album: Album; onBack: () => void }) {
  const band = useBand(album);
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => setSelected(null), [album.id]);
  const p = usePlayer();
  const kicker = [album.releaseType, album.year].filter(Boolean).join(", ");
  const audio = album.kind === "audio";
  const items: Item[] = album.tracks.map((track) => ({ track, album }));
  const cur = p.current;
  const albumPlaying = cur?.album.id === album.id && album.tracks.some((t) => t.id === cur.track.id);
  const mine = albumPlaying && p.playing;
  const selectedTrack = album.tracks.find((t) => t.id === selected);
  const playAlbum = () => {
    if (albumPlaying && p.state !== "stopped") player.toggle();
    else player.play(items, selectedTrack);
  };
  const playTrack = (t: Track) => {
    if (cur?.track.id === t.id && cur.album.id === album.id && p.state !== "stopped") player.toggle();
    else player.play(items, t);
  };
  const scope = selectedTrack ? "this track" : "this album";
  const scopeItems = selectedTrack ? items.filter((x) => x.track === selectedTrack) : items;

  return (
    <div>
      <header className="album-head" style={{ background: band }}>
        <button className="back" onClick={onBack}><Icon name="back" size={16} />Albums</button>
        <div className="album-row">
          <Cover album={album} />
          <div className="album-info">
            {kicker && <div className="kicker">{kicker}</div>}
            <FitTitle text={album.title} />
            <div className="byline"><b>{album.artist}</b>, {album.summary}</div>
            <div className="chip-row">
              {album.qualityText && <span className="fact">{album.qualityText}</span>}
              {album.albumGainDb != null && <span className="fact">Album gain {db(album.albumGainDb)}</span>}
            </div>
          </div>
        </div>
      </header>

      <div className="actions">
        <button className="round-action" aria-label={mine ? "Pause" : "Play this album"} title={mine ? "Pause" : "Play this album"}
          onClick={playAlbum}>
          <Icon name={mine ? "pause" : "play"} size={24} />
        </button>
        <button className="round-action outline" aria-label="Convert this album" title="Convert this album">
          <Icon name="convert" size={24} stroke={2.2} />
        </button>
        <button className="btn"><Icon name="tag" size={16} />Edit album details</button>
        {audio && <button className="btn"><Icon name="bars" size={16} />Check quality</button>}
        {/* The last button and the menu wrap together, so the menu is never alone on a line. */}
        <span className="keep">
          {audio && <button className="btn"><Icon name="gauge" size={16} />Measure loudness</button>}
          <MoreMenu items={scopeItems} label={scope} />
        </span>
      </div>

      {album.splitText && (
        <div className="banner">
          <span className="muted" style={{ flex: 1 }}>{album.splitText}</span>
          <button className="btn"><Icon name="scissors" size={16} />Split into tracks</button>
        </div>
      )}

      <div className="tracks">
        <table>
          <colgroup>
            <col style={{ width: 48 }} /><col />
            <col className="col-quality" style={{ width: 150 }} /><col className="col-gain" style={{ width: 84 }} />
            <col style={{ width: 64 }} /><col style={{ width: 210 }} />
          </colgroup>
          <thead>
            <tr>
              <th className="num">#</th><th>Title</th><th className="col-quality">Quality</th>
              <th className="r col-gain">Gain</th><th className="r" style={{ paddingRight: 0 }}>Length</th>
              <th className="status">Status</th>
            </tr>
          </thead>
          <tbody>
            {album.tracks.map((t) => {
              const now = albumPlaying && cur?.track.id === t.id;
              return (
              <tr key={t.id} className={[t.level === "busy" ? "busy" : "", now ? "now" : ""].filter(Boolean).join(" ")}
                aria-selected={selected === t.id} aria-current={now ? "true" : undefined}
                tabIndex={0} onClick={() => setSelected(t.id)} onDoubleClick={() => playTrack(t)}
                onKeyDown={(e) => {
                  if (e.key === " ") { e.preventDefault(); setSelected(t.id); }
                  else if (e.key === "Enter") { e.preventDefault(); setSelected(t.id); playTrack(t); }
                }}>
                <td className="num"><NumberCell track={t} now={now} playing={p.playing} onPlay={() => playTrack(t)} /></td>
                <td>
                  <div className="tt ellipsis">{t.title}</div>
                  <div className="ta ellipsis">{t.artist}</div>
                </td>
                <td className="col-quality">{t.quality && <span className={`qchip ellipsis${t.hires ? " hires" : ""}`}>{t.quality}</span>}</td>
                <td className="r col-gain">{db(t.gainDb)}</td>
                <td className="r" style={{ paddingRight: 0 }}>{duration(t.duration)}</td>
                <td className="status">
                  {(t.status || t.level) && (
                    <span className={`status-cell ${t.level || "idle"}`}>
                      <span className={`lamp ${t.level || "idle"}`} /><span className="ellipsis">{t.status}</span>
                    </span>
                  )}
                </td>
              </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
