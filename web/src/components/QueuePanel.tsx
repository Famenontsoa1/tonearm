import { useEffect, useRef, useState } from "react";
import { count } from "../format";
import { player, usePlayer } from "../player";
import { Icon } from "./Icon";
import { clock } from "./PlayerBar";

/** The queue beside the page: what's playing, what comes next and what has played (desktop/player.py QueuePanel). */
export function QueuePanel({ onClose }: { onClose: () => void }) {
  const p = usePlayer();
  const q = p.queue;
  const [selected, setSelected] = useState<string | null>(null);
  const [dragging, setDragging] = useState<string | null>(null);
  const [dropAt, setDropAt] = useState<number | null>(null);
  const list = useRef<HTMLOListElement>(null);
  const nowUid = q.current?.uid;
  useEffect(() => {
    list.current?.querySelector('[data-now="true"]')?.scrollIntoView({ block: "nearest" });
  }, [nowUid]);

  const left = q.upcoming.reduce((n, e) => n + (e.track.duration || 0), 0);
  const words: string[] = [];
  if (q.length) words.push(count(q.length, "track"));
  if (q.upcoming.length && left) words.push(`${clock(left)} still to come`);
  if (q.shuffle) words.push("shuffled");
  if (q.repeat !== "off") words.push(q.repeat === "all" ? "repeating the queue" : "repeating one track");

  const drop = () => {
    if (dragging && dropAt != null) {
      const from = q.find(dragging);
      if (from >= 0) player.move(dragging, dropAt > from ? dropAt - 1 : dropAt);
    }
    setDragging(null);
    setDropAt(null);
  };

  return (
    <aside className="panel queue" aria-label="Queue">
      <div className="queue-head">
        <h2>Queue</h2>
        <button className="icon-btn sm" disabled={!q.length} aria-label="Clear the queue" title="Clear the queue"
          onClick={() => player.clear()}>
          <Icon name="trash" size={16} />
        </button>
        <button className="icon-btn sm" aria-label="Close the queue" title="Close the queue" onClick={onClose}>
          <Icon name="close" size={16} />
        </button>
      </div>
      {words.length > 0 && <div className="queue-sum">{words.join(", ")}</div>}
      {q.length === 0 ? (
        <p className="muted queue-empty">Nothing in the queue. Play an album or a track, or add some with “Add to queue”.</p>
      ) : (
        <ol className="queue-list" ref={list} onDragLeave={(e) => { if (e.currentTarget === e.target) setDropAt(null); }}>
          {q.entries.map((e, i) => {
            const now = i === q.index;
            const past = q.index >= 0 && i < q.index;
            const who = [e.track.artist, e.album.title].filter(Boolean).join(" · ");
            const cls = ["qrow", now ? "now" : "", past ? "past" : "", dragging === e.uid ? "dragging" : "",
              dropAt === i ? "drop-before" : "", dropAt === i + 1 && i === q.length - 1 ? "drop-after" : ""];
            return (
              <li key={e.uid} className={cls.filter(Boolean).join(" ")} data-now={now} tabIndex={0}
                aria-selected={selected === e.uid} aria-current={now ? "true" : undefined} draggable
                onClick={() => setSelected(e.uid)} onDoubleClick={() => player.jump(e.uid)}
                onKeyDown={(ev) => {
                  if (ev.key === "Enter") { ev.preventDefault(); player.jump(e.uid); }
                  else if (ev.key === "Delete" || ev.key === "Backspace") { ev.preventDefault(); player.remove([e.uid]); }
                }}
                onDragStart={(ev) => {
                  setDragging(e.uid);
                  ev.dataTransfer.effectAllowed = "move";
                  ev.dataTransfer.setData("text/plain", e.track.title);
                }}
                onDragOver={(ev) => {
                  if (!dragging) return;
                  ev.preventDefault();
                  const r = ev.currentTarget.getBoundingClientRect();
                  setDropAt(ev.clientY < r.top + r.height / 2 ? i : i + 1);
                }}
                onDrop={(ev) => { ev.preventDefault(); drop(); }}
                onDragEnd={() => { setDragging(null); setDropAt(null); }}>
                <span className="qnum">
                  {now ? <Icon name={p.playing ? "playing" : "pause"} size={16} stroke={2.2} />
                    : <span className="n">{i + 1}</span>}
                  {!now && (
                    <button className="qplay" aria-label={`Play ${e.track.title}`} title="Play"
                      onClick={(ev) => { ev.stopPropagation(); player.jump(e.uid); }}>
                      <Icon name="play" size={14} />
                    </button>
                  )}
                </span>
                <span className="qwords">
                  <span className="qt ellipsis">{e.track.title}</span>
                  <span className="qa ellipsis">{who}</span>
                </span>
                <span className="qdur">{e.track.duration ? clock(e.track.duration) : ""}</span>
                <button className="qremove" aria-label={`Remove ${e.track.title} from the queue`} title="Remove from the queue"
                  onClick={(ev) => { ev.stopPropagation(); player.remove([e.uid]); }}>
                  <Icon name="close" size={14} />
                </button>
              </li>
            );
          })}
        </ol>
      )}
    </aside>
  );
}
