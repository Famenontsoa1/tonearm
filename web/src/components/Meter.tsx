import { useEffect, useState } from "react";

/** 32 segments; lit ones glow in the accent. With no progress, a group of 6 sweeps across. */
export function Meter({ progress }: { progress: number | null }) {
  const [pos, setPos] = useState(0);
  useEffect(() => {
    if (progress != null) return;
    const t = window.setInterval(() => setPos((p) => (p + 1) % 38), 60);
    return () => window.clearInterval(t);
  }, [progress]);
  const lit = (i: number) => (progress != null ? i < Math.round(progress * 32) : i >= pos - 6 && i < pos);
  return (
    <div className="meter" role="progressbar" aria-valuemin={0} aria-valuemax={100}
      aria-valuenow={progress != null ? Math.round(progress * 100) : undefined}>
      {Array.from({ length: 32 }, (_, i) => <i key={i} className={lit(i) ? "on" : ""} />)}
    </div>
  );
}
