// Where each attempt of a job ran: one lane per laptop, one bar per attempt, over time. (The graph: flow.tsx.)
import { useEffect, useRef, useState } from "react";
import { dur, ts } from "../lib/format";
import { colorOf } from "../lib/ui";
import type { Graph } from "../types";

export function Timeline({ graph, onPick }: { graph: Graph; onPick: (id: string) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(900);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(Math.max(640, el.clientWidth - 2)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const start = ts(graph.job.created_at) || 0,
    now = graph.now * 1000;
  const attempts = graph.tasks.flatMap((t) =>
    t.attempts.map((a) => ({
      ...a,
      type: t.type,
      seg: t.segment_id,
      task: t.id,
      s0: ts(a.assigned_at) || start,
      s1: ts(a.finished_at) || now,
    })),
  );
  if (!attempts.length)
    return (
      <div ref={box}>
        <p className="p-4 text-sm text-muted">Nothing has run yet.</p>
      </div>
    );
  const end = Math.max(ts(graph.job.completed_at) || 0, ...attempts.map((a) => a.s1));
  const lanes = [...new Set(attempts.map((a) => a.laptop || "?"))].sort(
    (a, b) => Number(a === "host") - Number(b === "host") || a.localeCompare(b),
  );
  const L = 132,
    R = 20,
    LH = 28,
    top = 24;
  const x = (t: number) => L + ((t - start) / Math.max(1, end - start)) * (width - L - R);
  const span = (end - start) / 1000,
    step = [5, 10, 15, 30, 60, 120, 300, 600, 1800].find((s) => span / s <= 10) || 3600;
  // A laptop runs several attempts at once: overlapping bars stack thinly inside its lane.
  const slots: Record<number, number[]> = {};
  const placed = attempts
    .sort((p, q) => p.s0 - q.s0)
    .map((a) => {
      const lane = lanes.indexOf(a.laptop || "?"),
        busy = (slots[lane] ||= []);
      let slot = busy.findIndex((e) => e <= a.s0);
      if (slot < 0) {
        slot = busy.length;
        busy.push(0);
      }
      busy[slot] = a.s1;
      return { ...a, lane, slot };
    });
  const ticks: number[] = [];
  for (let s = 0; s <= span; s += step) ticks.push(s);
  return (
    <div ref={box}>
      <svg width={width} height={top + lanes.length * LH + 8} role="img" aria-label="Where each attempt ran, over time">
        {ticks.map((s) => (
          <g key={s}>
            <line
              x1={x(start + s * 1000)}
              x2={x(start + s * 1000)}
              y1={top - 6}
              y2={top + lanes.length * LH}
              stroke="rgba(147,197,253,0.10)"
            />
            <text x={x(start + s * 1000)} y={13} fontSize={10} textAnchor="middle" fill="rgb(191 219 254 / 0.5)">
              {s < 60
                ? `${s} s`
                : s % 60
                  ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`
                  : `${s / 60} min`}
            </text>
          </g>
        ))}
        {lanes.map((l, i) => (
          <text key={l} x={8} y={top + i * LH + 18} fontSize={12} fill="#e6edf7">
            {l}
          </text>
        ))}
        {placed.map((a, i) => {
          const n = Math.max(1, slots[a.lane].length),
            h = (LH - 6) / n,
            y = top + a.lane * LH + 3 + a.slot * h;
          const failed = !["succeeded", "active"].includes(a.outcome),
            w = Math.max(2, x(a.s1) - x(a.s0));
          return (
            <g key={i} className="cursor-pointer" onClick={() => onPick(a.task)}>
              <title>{`${a.type}${a.seg ? " " + a.seg : ""} · ${a.laptop} · ${a.outcome} · ${dur(a.duration_ms ?? a.s1 - a.s0)}${a.error_code ? " · " + a.error_code : ""}`}</title>
              <rect
                x={x(a.s0)}
                y={y}
                width={w}
                height={Math.max(3, h - 1)}
                rx={3}
                fill={colorOf(a.laptop)}
                opacity={failed ? 0.35 : a.outcome === "active" ? 0.6 : 0.9}
                stroke={failed ? "var(--bad)" : undefined}
                strokeWidth={failed ? 1.5 : undefined}
              />
              {w > 70 && h > 12 && (
                <text x={x(a.s0) + 5} y={y + h / 2 + 3.5} fontSize={10} fill="#02040a">
                  {a.type.slice(0, Math.floor(w / 6))}
                </text>
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}
