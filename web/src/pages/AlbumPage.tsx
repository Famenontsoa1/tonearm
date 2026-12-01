import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { bandFromImage, placeholderBand } from "../art";
import { Cover } from "../components/Cover";
import { Icon } from "../components/Icon";
import { db, duration } from "../format";
import type { Album } from "../types";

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

export function AlbumPage({ album, onBack }: { album: Album; onBack: () => void }) {
  const band = useBand(album);
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => setSelected(null), [album.id]);
  const kicker = [album.releaseType, album.year].filter(Boolean).join(", ");
  const audio = album.kind === "audio";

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
        <button className="round-action" aria-label="Convert this album" title="Convert this album">
          <Icon name="convert" size={26} stroke={2.4} />
        </button>
        <button className="btn"><Icon name="tag" size={16} />Edit album details</button>
        {audio && <button className="btn"><Icon name="bars" size={16} />Check quality</button>}
        {audio && <button className="btn"><Icon name="gauge" size={16} />Measure loudness</button>}
        <button className="icon-btn" aria-label="More actions" title="More actions"><Icon name="dots" size={20} /></button>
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
            {album.tracks.map((t) => (
              <tr key={t.id} className={t.level === "busy" ? "busy" : ""} aria-selected={selected === t.id}
                tabIndex={0} onClick={() => setSelected(t.id)}
                onKeyDown={(e) => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); setSelected(t.id); } }}>
                <td className="num">{t.number}</td>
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
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
