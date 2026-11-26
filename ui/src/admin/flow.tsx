// A job as a graph of its tasks, drawn with React Flow (@xyflow/react) and laid out by dagre, left to right.
//
// The pipeline inserts each phase's tasks in one transaction, so tasks with the same created_at form a wave, started
// when the previous wave finished. Edges: depends_on inside a wave (an extraction, then its section's search vector),
// and each wave's last tasks to the next wave's first ones, through a junction when both are many (else 8 × 11 lines).
import dagre from "@dagrejs/dagre";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { memo, useMemo } from "react";
import { dur, ts } from "../lib/format";
import { colorOf } from "../lib/ui";
import type { Attempt, Graph, Task } from "../types";

export function lastAttempt(t: Task): Attempt | undefined {
  const a = t.attempts || [];
  return a.find((x) => x.outcome === "succeeded") || a.find((x) => x.outcome === "active") || a[a.length - 1];
}

type TaskData = { task: Task; who: string | null; ms: number | null; picked: boolean };
type TaskNodeT = Node<TaskData, "task">;
type JunctionT = Node<Record<string, never>, "junction">;

const STATUS: Record<string, { ring: string; word: string; glow?: string }> = {
  succeeded: { ring: "rgba(147,197,253,0.16)", word: "done" },
  running: { ring: "#38bdf8", word: "running", glow: "0 0 24px -4px rgba(56,189,248,0.65)" },
  leased: { ring: "#38bdf8", word: "starting", glow: "0 0 24px -4px rgba(56,189,248,0.5)" },
  ready: { ring: "rgba(148,163,184,0.45)", word: "waiting for a laptop" },
  pending: { ring: "rgba(148,163,184,0.3)", word: "waiting" },
  dead: { ring: "#f87171", word: "dead", glow: "0 0 20px -6px rgba(248,113,113,0.7)" },
  cancelled: { ring: "rgba(148,163,184,0.2)", word: "cancelled" },
};
const W = 216,
  H = 70;

const TaskNode = memo(function TaskNode({ data }: NodeProps<TaskNodeT>) {
  const { task: t, who, ms, picked } = data;
  const st = STATUS[t.status] || STATUS.pending;
  const n = t.attempts.length;
  const name = t.type + (t.segment_id ? ` · ${t.segment_id.replace("seg_", "§")}` : "");
  const running = t.status === "running" || t.status === "leased";
  return (
    <div
      className="relative flex h-[70px] w-[216px] cursor-pointer overflow-hidden rounded-xl text-left transition-shadow duration-200"
      title={`${t.type} (${t.kind}) · ${t.status}${who ? ` on ${who}` : ""}${n > 1 ? ` · ${n} attempts` : ""}`}
      style={{
        background: picked
          ? "linear-gradient(135deg, rgba(56,189,248,0.20), rgba(37,99,235,0.10))"
          : "linear-gradient(135deg, rgba(255,255,255,0.09), rgba(255,255,255,0.025))",
        border: `1px solid ${picked ? "#7dd3fc" : st.ring}`,
        boxShadow: [st.glow, "inset 0 1px 0 rgba(255,255,255,0.07)"].filter(Boolean).join(", "),
        opacity: t.status === "cancelled" ? 0.5 : 1,
        backdropFilter: "blur(12px)",
      }}
    >
      <Handle type="target" position={Position.Left} className="!h-1.5 !w-1.5 !border-0 !bg-blue-300/50" />
      <span className="w-1 shrink-0" style={{ background: colorOf(who) }} />
      <div className="min-w-0 flex-1 px-3 py-2">
        <div className="flex items-center justify-between gap-2">
          <span className="truncate text-[10px] uppercase tracking-[0.22em] text-cyan-300/80">{t.phase}</span>
          {n > 1 && (
            <span className="shrink-0 rounded-full bg-amber-300/15 px-1.5 text-[10px] font-medium text-amber-200">
              ×{n}
            </span>
          )}
        </div>
        <div className="truncate font-display text-[13px] font-medium text-white">{name}</div>
        <div className="flex items-center gap-1.5 truncate text-[11px] text-blue-200/70">
          {running && <span className="breathing h-1.5 w-1.5 shrink-0 rounded-full bg-sky-400" />}
          <span className="truncate">
            {t.status === "succeeded"
              ? `${who || "-"} · ${dur(ms)}`
              : running
                ? `${who || "?"} · ${dur(ms)}`
                : t.status === "dead"
                  ? `dead${t.last_error ? ` · ${t.last_error}` : ""}`
                  : st.word}
          </span>
        </div>
      </div>
      <Handle type="source" position={Position.Right} className="!h-1.5 !w-1.5 !border-0 !bg-blue-300/50" />
    </div>
  );
});

const Junction = memo(function Junction() {
  return (
    <div className="h-2 w-2 rounded-full bg-blue-300/50 shadow-[0_0_10px_rgba(147,197,253,0.6)]">
      <Handle
        type="target"
        position={Position.Left}
        className="!left-0 !h-px !w-px !min-w-0 !border-0 !bg-transparent"
      />
      <Handle
        type="source"
        position={Position.Right}
        className="!right-0 !h-px !w-px !min-w-0 !border-0 !bg-transparent"
      />
    </div>
  );
});
const nodeTypes = { task: TaskNode, junction: Junction };

function build(
  graph: Graph,
  picked: string | null,
): { nodes: (TaskNodeT | JunctionT)[]; edges: Edge[]; height: number } {
  const tasks = graph.tasks,
    byId = Object.fromEntries(tasks.map((t) => [t.id, t]));
  const waves: Task[][] = [];
  const keys: string[] = [];
  for (const t of tasks) {
    let i = keys.indexOf(t.created_at);
    if (i < 0) {
      keys.push(t.created_at);
      waves.push([]);
      i = keys.length - 1;
    }
    waves[i].push(t);
  }
  const order = keys
    .map((k, i) => [ts(k) || 0, i] as const)
    .sort((a, b) => a[0] - b[0])
    .map(([, i]) => waves[i]);

  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "LR", nodesep: 12, ranksep: 44, marginx: 8, marginy: 8 });
  g.setDefaultEdgeLabel(() => ({}));
  tasks.forEach((t) => g.setNode(t.id, { width: W, height: H }));
  const edges: Edge[] = [];
  const running = (id: string) => ["running", "leased"].includes(byId[id]?.status);
  const link = (a: string, b: string, explicit: boolean) => {
    g.setEdge(a, b);
    edges.push({
      id: `${a}>${b}`,
      source: a,
      target: b,
      animated: running(b),
      style: explicit
        ? { stroke: "#bfdbfe", strokeWidth: 1.6, opacity: 0.85 }
        : { stroke: "rgb(147 197 253)", strokeWidth: 1.2, opacity: 0.35 },
      markerEnd: explicit ? { type: MarkerType.ArrowClosed, color: "#bfdbfe", width: 16, height: 16 } : undefined,
    });
  };
  order.forEach((w, wi) => {
    const ids = new Set(w.map((t) => t.id));
    w.forEach((t) => t.depends_on.filter((d) => byId[d]).forEach((d) => link(d, t.id, true)));
    if (wi === 0) return;
    const prev = order[wi - 1];
    const needed = new Set(prev.flatMap((t) => t.depends_on));
    const sinks = prev.filter((t) => !needed.has(t.id)).map((t) => t.id);
    const sources = w.filter((t) => !t.depends_on.some((d) => ids.has(d) || byId[d])).map((t) => t.id);
    if (sinks.length > 1 && sources.length > 1) {
      const j = `j${wi}`;
      g.setNode(j, { width: 8, height: 8 });
      sinks.forEach((a) => link(a, j, false));
      sources.forEach((b) => link(j, b, false));
    } else sinks.forEach((a) => sources.forEach((b) => link(a, b, false)));
  });
  dagre.layout(g);

  const nodes: (TaskNodeT | JunctionT)[] = g.nodes().map((id) => {
    const p = g.node(id);
    if (id.startsWith("j") && !byId[id])
      return {
        id,
        type: "junction",
        position: { x: p.x - 4, y: p.y - 4 },
        data: {},
        draggable: false,
        selectable: false,
      } as JunctionT;
    const t = byId[id],
      a = lastAttempt(t);
    const ms = a?.duration_ms ?? (a?.outcome === "active" ? graph.now * 1000 - (ts(a.assigned_at) || 0) : null);
    return {
      id,
      type: "task",
      position: { x: p.x - W / 2, y: p.y - H / 2 },
      draggable: false,
      data: { task: t, who: a?.laptop || null, ms, picked: picked === id },
    } as TaskNodeT;
  });
  // Junction edges carry the motion when the wave after them runs.
  edges.forEach((e) => {
    if (e.source.startsWith("j") && running(e.target)) e.animated = true;
  });
  edges.forEach((e) => {
    if (e.target.startsWith("j") && edges.some((f) => f.source === e.target && f.animated)) e.animated = true;
  });
  return { nodes, edges, height: (g.graph().height || 300) + 32 };
}

export function JobGraph({
  graph,
  picked,
  onPick,
}: {
  graph: Graph;
  picked: string | null;
  onPick: (id: string) => void;
}) {
  const { nodes, edges, height } = useMemo(() => build(graph, picked), [graph, picked]);
  if (!graph.tasks.length)
    return <p className="p-4 text-sm text-blue-200/70">No task yet: the CV is waiting for its virus scan.</p>;
  // A job is a long chain: open at a readable size on its first step (pan, or the fit button for the whole of it),
  // rather than shrinking twenty steps into a line of dots.
  const zoom = 0.9,
    box = Math.min(620, Math.max(260, height * zoom + 24));
  return (
    <div className="pyfac-flow" style={{ height: box }}>
      <ReactFlow
        key={graph.job.id}
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        colorMode="dark"
        defaultViewport={{ x: 12, y: Math.max(8, (box - height * zoom) / 2), zoom }}
        minZoom={0.2}
        maxZoom={1.6}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        panOnScroll
        onNodeClick={(_, n) => {
          if (n.type === "task") onPick(n.id);
        }}
        proOptions={{ hideAttribution: false }}
      >
        <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="rgba(147,197,253,0.18)" />
        <Controls showInteractive={false} position="bottom-left" />
        <MiniMap
          pannable
          zoomable
          position="bottom-right"
          maskColor="rgba(2,4,10,0.65)"
          bgColor="rgba(6,18,49,0.6)"
          nodeColor={(n) => (n.type === "task" ? colorOf((n.data as TaskData).who) : "rgba(147,197,253,0.5)")}
          nodeBorderRadius={6}
        />
      </ReactFlow>
    </div>
  );
}
