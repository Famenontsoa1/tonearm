import { useEffect, useRef, useState, type CSSProperties } from "react";
import { duration } from "../format";
import { pathWords, player, usePlayer, usePosition, type Repeat } from "../player";
import { Cover } from "./Cover";
import { Icon } from "./Icon";

/** m:ss, counting whole seconds that have passed. */
export const clock = (s: number) => duration(Math.floor(Math.max(0, s)));

const REPEAT_WORDS: Record<Repeat, string> = {
  off: "Repeat: off", all: "Repeat: the whole queue", one: "Repeat: this track",
};

/** Closes a popup on a click outside it or Escape. */
export function useDismiss(open: boolean, close: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  const closer = useRef(close);
  closer.current = close;
  useEffect(() => {
    if (!open) return;
    const down = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) closer.current(); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") closer.current(); };
    document.addEventListener("mousedown", down);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", down); document.removeEventListener("keydown", esc); };
  }, [open]);
  return ref;
}

function SeekBar() {
  const p = usePosition();
  const [drag, setDrag] = useState<number | null>(null);
  const ref = useRef<HTMLInputElement>(null);
  const d = p.duration;
  const value = Math.min(drag ?? p.position, d || 0);
  // Seek when the value is let go (the "change" event), not on every step of a drag: in the browser a seek in
  // FLAC made on the fly starts a new stream.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const done = () => { player.seek(Number(el.value)); setDrag(null); };
    el.addEventListener("change", done);
    return () => el.removeEventListener("change", done);
  }, []);
  return (
    <div className="seek">
      <span className="time r">{clock(value)}</span>
      <input ref={ref} type="range" className="slider" min={0} max={d || 1} step="any" value={value} disabled={!d}
        aria-label="Position" aria-valuetext={`${clock(value)} of ${clock(d)}`}
        style={{ "--fill": `${d ? (value / d) * 100 : 0}%` } as CSSProperties}
        onChange={(e) => setDrag(Number(e.target.value))} />
      <span className="time">{d ? clock(d) : "–:––"}</span>
    </div>
  );
}

function PathButton() {
  const p = usePlayer();
  const [open, setOpen] = useState(false);
  const ref = useDismiss(open, () => setOpen(false));
  const e = p.current;
  const words = e ? pathWords(e, p.route) : null;
  return (
    <div className="path" ref={ref}>
      <button className="path-btn" aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(!open)}
        title="What happens to the sound on its way to you">
        <span className="lamp idle" /><span className="ellipsis">Browser</span><Icon name="chevron" size={14} />
      </button>
      {open && words && (
        <div className="popover" role="dialog" aria-label={words.title}>
          <div className="pop-title">{words.title}</div>
          {words.lines.map((l) => <p key={l}>{l}</p>)}
        </div>
      )}
    </div>
  );
}

function Volume() {
  const p = usePlayer();
  const v = p.muted ? 0 : p.volume;
  const silent = v <= 0.001;
  return (
    <div className="volume">
      <button className="icon-btn sm" onClick={() => player.toggleMute()} aria-label={silent ? "Unmute" : "Mute"}
        title={silent ? "Unmute" : "Mute"}>
        <Icon name={silent ? "mute" : "volume"} size={16} />
      </button>
      <input type="range" className="slider" min={0} max={100} value={Math.round(v * 100)} aria-label="Volume"
        style={{ "--fill": `${v * 100}%` } as CSSProperties}
        onChange={(e) => player.setVolume(Number(e.target.value) / 100)} />
    </div>
  );
}

interface Props { queueOpen: boolean; onToggleQueue: () => void; onOpenAlbum: (albumId: string) => void }

/** Now playing, the transport, where the sound goes, the volume and the queue button (desktop/player.py PlayerBar). */
export function PlayerBar({ queueOpen, onToggleQueue, onOpenAlbum }: Props) {
  const p = usePlayer();
  const q = p.queue;
  const e = p.current;
  if (!p.active || !e) return null;
  const playing = p.playing;
  const who = [e.track.artist, e.album.title].filter(Boolean).join(" · ");
  return (
    <section className="panel playerbar" aria-label="Player">
      <div className="np">
        <button className="np-cover" onClick={() => onOpenAlbum(e.album.id)} title="Show the album"
          aria-label={`Show the album ${e.album.title}`}>
          <Cover album={e.album} />
        </button>
        <div className="np-words">
          <div className="np-title ellipsis" title={e.track.title}>{e.track.title}</div>
          <div className="np-who ellipsis">{who}</div>
          {p.error && <div className="np-note ellipsis" title={p.error}>{p.error}</div>}
        </div>
      </div>

      <div className="transport-col">
        <div className="transport">
          <button className={`icon-btn sm${q.shuffle ? " on" : ""}`} aria-pressed={q.shuffle} aria-label="Shuffle"
            title={q.shuffle ? "Shuffle: on" : "Shuffle: off"} onClick={() => player.setShuffle(!q.shuffle)}>
            <Icon name="shuffle" size={16} />
          </button>
          <button className="icon-btn strong" aria-label="Previous track" title="Previous track"
            onClick={() => player.previous()}>
            <Icon name="prev" size={18} />
          </button>
          <button className="round-action small" aria-label={playing ? "Pause" : "Play"} title={playing ? "Pause" : "Play"}
            onClick={() => player.toggle()}>
            <Icon name={playing ? "pause" : "play"} size={18} />
          </button>
          <button className="icon-btn strong" aria-label="Next track" title="Next track"
            disabled={q.following(false) == null} onClick={() => player.next()}>
            <Icon name="next" size={18} />
          </button>
          <button className={`icon-btn sm${q.repeat !== "off" ? " on" : ""}`} aria-label={REPEAT_WORDS[q.repeat]}
            title={REPEAT_WORDS[q.repeat]} onClick={() => player.cycleRepeat()}>
            <Icon name={q.repeat === "one" ? "repeat1" : "repeat"} size={16} />
          </button>
        </div>
        <SeekBar />
      </div>

      <div className="player-end">
        <PathButton />
        <Volume />
        <button className={`icon-btn${queueOpen ? " on" : ""}`} aria-pressed={queueOpen}
          aria-label={queueOpen ? "Hide the queue" : "Show the queue"} title={queueOpen ? "Hide the queue" : "Show the queue"}
          onClick={onToggleQueue}>
          <Icon name="queue" size={18} />
        </button>
      </div>
    </section>
  );
}

/** Messages from the player ("Added 3 tracks to the queue."), above the bottom bars for a few seconds. */
export function Toast() {
  const p = usePlayer();
  const n = p.notice;
  return (
    <div className="toast-zone" aria-live="polite">
      {n && <div key={n.id} className={`toast ${n.level}`} role={n.level === "error" ? "alert" : "status"}>{n.text}</div>}
    </div>
  );
}
