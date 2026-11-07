// A job as a graph of its tasks, and a timeline of where each attempt ran.
//
// The pipeline inserts each phase's tasks in one transaction, so tasks with the same created_at form a wave, started
// when the previous wave finished. Within a wave, depends_on gives the explicit edges (an extraction, then its
// section's search vector). Columns are waves and the depth inside a wave; each wave's last tasks connect to the next
// wave's first ones (through one junction when both are many).
import { useEffect, useRef, useState } from "react";
import { dur, ts } from "../lib/format";
import { colorOf } from "../lib/ui";
import type { Attempt, Graph, Task } from "../types";

type Placed = Task & { col: number; x: number; y: number };
interface Wave { key: string; tasks: Placed[]; col: number; sinks: Placed[]; sources: Placed[] }

function layout(tasks: Task[]) {
  const byId: Record<string, Placed> = {};
  const waves: Wave[] = [];
  for (const t of tasks) {
    const p = { ...t, col: 0, x: 0, y: 0 } as Placed;
    byId[t.id] = p;
    let w = waves.find((w) => w.key === t.created_at);
    if (!w) { w = { key: t.created_at, tasks: [], col: 0, sinks: [], sources: [] }; waves.push(w); }
    w.tasks.push(p);
  }
  waves.sort((a, b) => (ts(a.key) || 0) - (ts(b.key) || 0));
  let col = 0;
  for (const w of waves) {
    const inWave = new Set(w.tasks.map((t) => t.id));
    const depth: Record<string, number> = {};
    const d = (t: Placed): number => depth[t.id] ??= Math.max(0, ...t.depends_on.filter((x) => inWave.has(x)).map((x) => d(byId[x]) + 1));
    const max = Math.max(...w.tasks.map(d));
    w.tasks.forEach((t) => { t.col = col + depth[t.id]; });
    w.col = col;
    col += max + 1;
    const needed = new Set(w.tasks.flatMap((t) => t.depends_on));
    w.sinks = w.tasks.filter((t) => !needed.has(t.id));
    w.sources = w.tasks.filter((t) => !t.depends_on.some((x) => byId[x]));
  }
  return { waves, cols: col, byId };
}

export function lastAttempt(t: Task): Attempt | undefined {
  const a = t.attempts || [];
  return a.find((x) => x.outcome === "succeeded") || a.find((x) => x.outcome === "active") || a[a.length - 1];
}

const W = 184, H = 46, GX = 56, GY = 10, PX = 16, PY = 32;
const STROKE: Record<string, { stroke: string; dash?: string; width: number; march?: boolean }> = {
  succeeded: { stroke: "rgba(147,197,253,0.22)", width: 1.2 },
  running: { stroke: "var(--run)", dash: "6 3", width: 2.2, march: true }, leased: { stroke: "var(--run)", dash: "6 3", width: 2.2, march: true },
  ready: { stroke: "rgb(148 163 184)", dash: "3 3", width: 1.2 }, pending: { stroke: "rgb(148 163 184)", dash: "3 3", width: 1.2 },
  dead: { stroke: "var(--bad)", width: 2 }, cancelled: { stroke: "rgba(147,197,253,0.15)", width: 1 },
};

export function JobGraph({ graph, picked, onPick }: { graph: Graph; picked: string | null; onPick: (id: string) => void }) {
  const tasks = graph.tasks;
  if (!tasks.length) return <p className="p-4 text-sm text-muted">No task yet: the CV is waiting for its virus scan.</p>;
  const { waves, cols, byId } = layout(tasks);
  const perCol: Record<number, Placed[]> = {};
  Object.values(byId).forEach((t) => (perCol[t.col] ||= []).push(t));
  const rows = Math.max(...Object.values(perCol).map((c) => c.length));
  for (const [c, list] of Object.entries(perCol)) {
    const top = PY + ((rows - list.length) * (H + GY)) / 2;
    list.sort((a, b) => (a.segment_id || "").localeCompare(b.segment_id || "") || a.type.localeCompare(b.type));
    list.forEach((t, i) => { t.x = PX + Number(c) * (W + GX); t.y = top + i * (H + GY); });
  }
  const width = PX * 2 + cols * (W + GX) - GX, height = PY + rows * (H + GY) + 12;
  const curve = (x1: number, y1: number, x2: number, y2: number) => { const m = (x1 + x2) / 2; return `M${x1},${y1} C${m},${y1} ${m},${y2} ${x2},${y2}`; };
  const out = (t: Placed) => [t.x + W, t.y + H / 2] as const, into = (t: Placed) => [t.x, t.y + H / 2] as const;
  const edges: JSX.Element[] = [];
  waves.forEach((w, wi) => {
    if (wi > 0) {
      const prev = waves[wi - 1];
      if (prev.sinks.length > 1 && w.sources.length > 1) {
        const jx = PX + w.col * (W + GX) - GX / 2, jy = PY + (rows * (H + GY)) / 2 - GY / 2;
        prev.sinks.forEach((a) => edges.push(<path key={`j${a.id}`} d={curve(...out(a), jx, jy)} className="fill-none" stroke="rgb(148 163 184)" strokeOpacity={0.4} />));
        w.sources.forEach((b) => edges.push(<path key={`k${b.id}`} d={curve(jx, jy, ...into(b))} className="fill-none" stroke="rgb(148 163 184)" strokeOpacity={0.4} />));
        edges.push(<circle key={`c${wi}`} cx={jx} cy={jy} r={3} fill="rgb(148 163 184)" />);
      } else {
        prev.sinks.forEach((a) => w.sources.forEach((b) => edges.push(<path key={`${a.id}-${b.id}`} d={curve(...out(a), ...into(b))} className="fill-none" stroke="rgb(148 163 184)" strokeOpacity={0.4} />)));
      }
    }
    w.tasks.forEach((t) => t.depends_on.forEach((d) => {
      if (byId[d]) edges.push(<path key={`e${d}-${t.id}`} d={curve(...out(byId[d]), ...into(t))} className="fill-none" stroke="#bfdbfe" strokeOpacity={0.8} strokeWidth={1.4} markerEnd="url(#arrow)" />);
    }));
  });
  return (
    <svg width={width} height={height} role="img" aria-label="The job's tasks, phase by phase">
      <defs><marker id="arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#bfdbfe" /></marker></defs>
      {waves.map((w) => <text key={w.key} x={PX + w.col * (W + GX)} y={18} fontSize={11} letterSpacing="0.12em" fill="rgb(103 232 249 / 0.8)">{w.tasks[0].phase.toUpperCase()}</text>)}
      {edges}
      {Object.values(byId).map((t) => {
        const a = lastAttempt(t), who = a?.laptop || null, n = t.attempts.length;
        const ms = a?.duration_ms ?? (a?.outcome === "active" ? graph.now * 1000 - (ts(a.assigned_at) || 0) : null);
        const name = t.type + (t.segment_id ? ` · ${t.segment_id.replace("seg_", "§")}` : "");
        const second = t.status === "succeeded" ? `${who || "-"} · ${dur(ms)}` : t.status === "running" || t.status === "leased" ? `${who || "?"} · running ${dur(ms)}`
          : t.status === "dead" ? `dead · ${t.last_error || ""}` : t.status;
        const st = STROKE[t.status] || STROKE.pending, sel = picked === t.id;
        return (
          <g key={t.id} transform={`translate(${t.x},${t.y})`} className="cursor-pointer" onClick={() => onPick(t.id)} opacity={t.status === "cancelled" ? 0.5 : 1}>
            <title>{`${t.type} (${t.kind}) · ${t.status}${who ? ` on ${who}` : ""}${n > 1 ? ` · ${n} attempts` : ""}`}</title>
            <rect width={W} height={H} rx={9} fill={sel ? "rgba(56,189,248,0.12)" : "rgba(255,255,255,0.05)"}
              stroke={sel ? "#7dd3fc" : st.stroke} strokeWidth={sel ? 2.2 : st.width} strokeDasharray={sel ? undefined : st.dash} className={st.march && !sel ? "marching" : ""} />
            <rect width={5} height={H} rx={2} fill={colorOf(who)} />
            <text x={13} y={19} fontSize={12} fontWeight={600} fill="#e6edf7">{name.length > 25 ? name.slice(0, 24) + "…" : name}</text>
            <text x={13} y={35} fontSize={11} fill="rgb(191 219 254 / 0.62)">{second.length > 31 ? second.slice(0, 30) + "…" : second}</text>
            {n > 1 && <text x={W - 8} y={19} fontSize={11} textAnchor="end" fill="#fbbf24">×{n}</text>}
          </g>
        );
      })}
    </svg>
  );
}

export function Timeline({ graph, onPick }: { graph: Graph; onPick: (id: string) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(900);
  useEffect(() => {
    const el = box.current; if (!el) return;
    const ro = new ResizeObserver(() => setWidth(Math.max(640, el.clientWidth - 2)));
    ro.observe(el); return () => ro.disconnect();
  }, []);
  const start = ts(graph.job.created_at) || 0, now = graph.now * 1000;
  const attempts = graph.tasks.flatMap((t) => t.attempts.map((a) => ({ ...a, type: t.type, seg: t.segment_id, task: t.id, s0: ts(a.assigned_at) || start, s1: ts(a.finished_at) || now })));
  if (!attempts.length) return <div ref={box}><p className="p-4 text-sm text-muted">Nothing has run yet.</p></div>;
  const end = Math.max(ts(graph.job.completed_at) || 0, ...attempts.map((a) => a.s1));
  const lanes = [...new Set(attempts.map((a) => a.laptop || "?"))].sort((a, b) => Number(a === "host") - Number(b === "host") || a.localeCompare(b));
  const L = 132, R = 20, LH = 28, top = 24;
  const x = (t: number) => L + ((t - start) / Math.max(1, end - start)) * (width - L - R);
  const span = (end - start) / 1000, step = [5, 10, 15, 30, 60, 120, 300, 600, 1800].find((s) => span / s <= 10) || 3600;
  // A laptop runs several attempts at once: overlapping bars stack thinly inside its lane.
  const slots: Record<number, number[]> = {};
  const placed = attempts.sort((p, q) => p.s0 - q.s0).map((a) => {
    const lane = lanes.indexOf(a.laptop || "?"), busy = (slots[lane] ||= []);
    let slot = busy.findIndex((e) => e <= a.s0); if (slot < 0) { slot = busy.length; busy.push(0); }
    busy[slot] = a.s1;
    return { ...a, lane, slot };
  });
  const ticks: number[] = []; for (let s = 0; s <= span; s += step) ticks.push(s);
  return (
    <div ref={box}>
      <svg width={width} height={top + lanes.length * LH + 8} role="img" aria-label="Where each attempt ran, over time">
        {ticks.map((s) => (
          <g key={s}>
            <line x1={x(start + s * 1000)} x2={x(start + s * 1000)} y1={top - 6} y2={top + lanes.length * LH} stroke="rgba(147,197,253,0.10)" />
            <text x={x(start + s * 1000)} y={13} fontSize={10} textAnchor="middle" fill="rgb(191 219 254 / 0.5)">{s < 60 ? `${s} s` : s % 60 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : `${s / 60} min`}</text>
          </g>
        ))}
        {lanes.map((l, i) => <text key={l} x={8} y={top + i * LH + 18} fontSize={12} fill="#e6edf7">{l}</text>)}
        {placed.map((a, i) => {
          const n = Math.max(1, slots[a.lane].length), h = (LH - 6) / n, y = top + a.lane * LH + 3 + a.slot * h;
          const failed = !["succeeded", "active"].includes(a.outcome), w = Math.max(2, x(a.s1) - x(a.s0));
          return (
            <g key={i} className="cursor-pointer" onClick={() => onPick(a.task)}>
              <title>{`${a.type}${a.seg ? " " + a.seg : ""} · ${a.laptop} · ${a.outcome} · ${dur(a.duration_ms ?? a.s1 - a.s0)}${a.error_code ? " · " + a.error_code : ""}`}</title>
              <rect x={x(a.s0)} y={y} width={w} height={Math.max(3, h - 1)} rx={3} fill={colorOf(a.laptop)}
                opacity={failed ? 0.35 : a.outcome === "active" ? 0.6 : 0.9} stroke={failed ? "var(--bad)" : undefined} strokeWidth={failed ? 1.5 : undefined} />
              {w > 70 && h > 12 && <text x={x(a.s0) + 5} y={y + h / 2 + 3.5} fontSize={10} fill="#02040a">{a.type.slice(0, Math.floor(w / 6))}</text>}
            </g>
          );
        })}
      </svg>
    </div>
  );
}
