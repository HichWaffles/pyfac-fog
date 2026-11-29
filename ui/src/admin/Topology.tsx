// Who talks to whom: the host's services (one Docker network on the host laptop), the browsers that reach them, and
// each laptop in the fleet with its workers and its own model server. Every line is a channel, labelled with what
// it carries, its protocol and port; a laptop's session line moves while it runs tasks. Click a line or a box to
// read what it is.
import {
  Background,
  BackgroundVariant,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { memo, useMemo, useState, type ReactNode } from "react";
import { modelText, releaseText, versionText } from "../lib/format";
import { colorOf, Panel } from "../lib/ui";
import type { LiveNode } from "../types";

type BoxData = {
  title: string;
  sub?: string;
  ports?: string[];
  tone?: "host" | "laptop" | "outside" | "store";
  color?: string;
  dim?: boolean;
};
type ZoneData = { label: string; w: number; h: number; color?: string };

const Box = memo(function Box({ data }: NodeProps<Node<BoxData, "box">>) {
  const border =
    data.color ||
    (data.tone === "outside"
      ? "rgba(148,163,184,0.35)"
      : data.tone === "store"
        ? "rgba(167,139,250,0.45)"
        : "rgba(125,211,252,0.45)");
  return (
    <div
      className="w-[230px] rounded-xl px-3 py-2.5 text-left"
      style={{
        background: "linear-gradient(135deg, rgba(255,255,255,0.09), rgba(255,255,255,0.025))",
        border: `1px solid ${border}`,
        opacity: data.dim ? 0.55 : 1,
        backdropFilter: "blur(12px)",
      }}
    >
      {/* A connection point on each side, both ways: every line names the sides it joins, so none loops round a box. */}
      <Handle id="l" type="target" position={Position.Left} className="!h-1.5 !w-1.5 !border-0 !bg-blue-300/50" />
      <Handle id="lo" type="source" position={Position.Left} className="!h-1.5 !w-1.5 !border-0 !bg-blue-300/50" />
      <Handle id="r" type="source" position={Position.Right} className="!h-1.5 !w-1.5 !border-0 !bg-blue-300/50" />
      <Handle id="ri" type="target" position={Position.Right} className="!h-1.5 !w-1.5 !border-0 !bg-blue-300/50" />
      <Handle id="t" type="target" position={Position.Top} className="!h-1.5 !w-1.5 !border-0 !bg-blue-300/50" />
      <Handle id="b" type="source" position={Position.Bottom} className="!h-1.5 !w-1.5 !border-0 !bg-blue-300/50" />
      <div className="font-display text-[13px] font-medium text-white">{data.title}</div>
      {data.sub && <div className="truncate text-[11px] text-blue-200/70">{data.sub}</div>}
      {data.ports && (
        <div className="mt-1.5 flex flex-wrap gap-1">
          {data.ports.map((p) => (
            <span key={p} className="rounded bg-white/[0.06] px-1.5 font-mono text-[10px] text-cyan-200/90">
              {p}
            </span>
          ))}
        </div>
      )}
    </div>
  );
});

const Zone = memo(function Zone({ data }: NodeProps<Node<ZoneData, "zone">>) {
  return (
    <div
      className="rounded-2xl"
      style={{
        width: data.w,
        height: data.h,
        border: `1px dashed ${data.color || "rgba(125,211,252,0.28)"}`,
        background: "rgba(8,20,48,0.35)",
      }}
    >
      <div
        className="px-3 pt-2 text-[10px] uppercase tracking-[0.22em]"
        style={{ color: data.color || "rgb(103 232 249 / 0.75)" }}
      >
        {data.label}
      </div>
    </div>
  );
});
const nodeTypes = { box: Box, zone: Zone };

/** What each channel is, for the card under the diagram. */
const ABOUT: Record<string, { title: string; text: ReactNode }> = {
  browser: {
    title: "Your browser → the dashboard",
    text: "HTTP on 127.0.0.1:7901, published on this laptop only: the dashboard on the projector and this orchestrator view. Nothing on the network reaches it.",
  },
  desk: {
    title: "Classmates → the join desk",
    text: "HTTP on port 7900, the only port the class network sees besides the orchestrator's: the join page, the kit to download, and joining with a class code when it's allowed. Invites are files handed over in person, so no secret crosses the Wi-Fi.",
  },
  api: {
    title: "Dashboard → orchestrator API",
    text: "HTTP on 8080, inside the host's Docker network only, with the API key: sending a CV, the state of laptops and jobs, the scheduler's decisions, this request log.",
  },
  db: {
    title: "Dashboard → database (read only)",
    text: "SQL on 5432, inside the host: the job graph and each step's input and output, read only.",
  },
  orchdb: {
    title: "Orchestrator → database",
    text: "SQL on 5432, inside the host: jobs, tasks and their attempts, each step's input and output, the CV text (encrypted), profiles, the laptops' identities and scores, the skill ontology.",
  },
  clam: {
    title: "Orchestrator → ClamAV",
    text: "clamd on 3310, inside the host: every file is scanned for viruses before anything opens it.",
  },
  session: {
    title: "Laptop worker ⇄ orchestrator: the session",
    text: "gRPC on 8443 with mutual TLS: both sides prove who they are with certificates from the fog's own CA. One long-lived two-way stream per worker. Down: tasks (Assign, signed by the orchestrator), cancels, pings. Up: acknowledgements, results (signed by the laptop's key), failures, heartbeats every 10 s with free slots, battery and load. See it live in Requests.",
  },
  enroll: {
    title: "Laptop → enrollment (once)",
    text: "gRPC on 8444 with server TLS: a new worker sends its one-time token from the invite and a certificate request; the key never leaves the laptop. It comes back with its certificate and joins the session port.",
  },
  update: {
    title: "GitHub → the updaters: new releases",
    text: "HTTPS to GitHub's registry (GHCR), every two minutes or so: every push to main is tested, built and tagged stable. The host's updater swaps the dashboard, then the orchestrator, which first finishes the steps it runs (laptops keep theirs and deliver them when it's back). Each laptop has its own updater, which follows the host rather than GitHub: every 30 s it asks the join desk (/api/fleet) which worker the orchestrator expects, then pauses a worker, waits for its tasks, swaps it for that one and resumes it. Laptop images change only when the laptops' code does; a laptop on another worker version than the host expects gets no work until then (Overview shows each one's version).",
  },
  ollama: {
    title: "Worker → its model server",
    text: "HTTP on 11434, inside the laptop: the worker asks its own Ollama (qwen3 4B to read CVs, qwen3-embedding to make vectors). Models never run on the host.",
  },
};

function laptopsOf(nodes: LiveNode[]) {
  const by = new Map<string, LiveNode[]>();
  for (const n of nodes.filter((x) => x.status !== "revoked")) {
    const key = n.name.replace(/-(llm|embed)$/, "");
    by.set(key, [...(by.get(key) || []), n]);
  }
  return [...by.entries()];
}

function build(nodes: LiveNode[]) {
  const N: Node[] = [],
    E: Edge[] = [];
  const edge = (
    id: string,
    source: string,
    target: string,
    label: string,
    opts: Partial<Edge> & { color?: string; dashed?: boolean; both?: boolean } = {},
  ) => {
    const color = opts.color || "rgba(191,219,254,0.7)";
    E.push({
      id,
      source,
      target,
      label,
      animated: opts.animated,
      sourceHandle: opts.sourceHandle || "r",
      targetHandle: opts.targetHandle || "l",
      labelStyle: { fill: "rgb(219 234 254)", fontSize: 11 },
      labelBgStyle: { fill: "rgba(6,18,49,0.9)" },
      labelBgPadding: [6, 3],
      labelBgBorderRadius: 6,
      style: { stroke: color, strokeWidth: 1.6, strokeDasharray: opts.dashed ? "5 5" : undefined },
      markerEnd: { type: MarkerType.ArrowClosed, color, width: 14, height: 14 },
      markerStart: opts.both ? { type: MarkerType.ArrowClosed, color, width: 14, height: 14 } : undefined,
      data: { about: id.split(":")[0] },
    });
  };
  // outside the host
  N.push({
    id: "you",
    type: "box",
    position: { x: 0, y: 40 },
    data: { title: "Your browser", sub: "dashboard, orchestrator view", tone: "outside" },
  });
  N.push({
    id: "class",
    type: "box",
    position: { x: 0, y: 250 },
    data: { title: "Classmates' browsers", sub: "join page, kit, class code", tone: "outside" },
  });
  // the host
  N.push({
    id: "host",
    type: "zone",
    position: { x: 300, y: 0 },
    data: { label: "Host laptop · Docker network", w: 560, h: 640 },
    zIndex: -1,
    selectable: false,
  });
  N.push({
    id: "ghcr",
    type: "box",
    position: { x: 0, y: 520 },
    data: { title: "GitHub registry (GHCR)", sub: "every push to main, tagged stable", tone: "outside" },
  });
  N.push({
    id: "upd",
    type: "box",
    position: { x: 320, y: 520 },
    data: {
      title: "Updater",
      sub: "swaps the dashboard, then the orchestrator",
      ports: ["Docker engine"],
      tone: "host",
    },
  });
  edge("update", "ghcr", "upd", "HTTPS · pulls stable", { dashed: true, color: "rgba(148,163,184,0.55)" });
  N.push({
    id: "dash",
    type: "box",
    position: { x: 320, y: 40 },
    data: {
      title: "Dashboard server",
      sub: "pages, join desk, invites, accounts",
      ports: [":7901 (127.0.0.1)", ":7900 (network)"],
      tone: "host",
    },
  });
  N.push({
    id: "orch",
    type: "box",
    position: { x: 610, y: 150 },
    data: {
      title: "Orchestrator",
      sub: "pipeline, scheduler, gateway",
      ports: [":8080 API", ":8443 sessions", ":8444 enroll"],
      tone: "host",
    },
  });
  N.push({
    id: "pg",
    type: "box",
    position: { x: 320, y: 360 },
    data: { title: "Postgres + pgvector", sub: "class database (pyfac_class)", ports: [":5432"], tone: "store" },
  });
  N.push({
    id: "clam",
    type: "box",
    position: { x: 610, y: 400 },
    data: { title: "ClamAV", sub: "virus scan", ports: [":3310"], tone: "store" },
  });
  edge("browser", "you", "dash", "HTTP · :7901");
  edge("desk", "class", "dash", "HTTP · :7900");
  edge("api", "dash", "orch", "HTTP · :8080 · API key");
  edge("db", "dash", "pg", "SQL · read only", { sourceHandle: "b", targetHandle: "t" });
  edge("orchdb", "orch", "pg", "SQL · :5432", { sourceHandle: "lo", targetHandle: "ri" });
  edge("clam", "orch", "clam", "clamd · :3310", { sourceHandle: "b", targetHandle: "t" });
  // the fleet
  const laptops = laptopsOf(nodes);
  let y = 0;
  const X = 980;
  if (!laptops.length) {
    N.push({
      id: "none",
      type: "box",
      position: { x: X + 20, y: 150 },
      data: { title: "No laptop yet", sub: "invite one: Overview → Invite", tone: "laptop", dim: true },
    });
  }
  laptops.forEach(([name, workers]) => {
    const color = colorOf(workers[0].name);
    const h = 40 + workers.length * 170;
    N.push({
      id: `lap:${name}`,
      type: "zone",
      position: { x: X, y },
      data: { label: `${name}'s laptop`, w: 560, h, color },
      zIndex: -1,
      selectable: false,
    });
    workers.forEach((w, i) => {
      const wy = y + 40 + i * 170;
      const role = (w.task_types || []).every((t) => t.startsWith("embed") || t === "link_embed")
        ? "search vectors"
        : "reads CVs";
      const live = w.status === "active";
      const release = w.outdated
        ? `outdated worker ${versionText(w.worker_version)}`
        : `release ${releaseText(w.release)}`;
      N.push({
        id: `w:${w.id}`,
        type: "box",
        position: { x: X + 20, y: wy },
        data: {
          title: w.name,
          sub: `${role} · ${live ? (w.outdated ? "outdated, no work" : w.paused ? "paused" : w.active ? `working (${w.active})` : "waiting") : w.status}`,
          ports: [":7800 its page (127.0.0.1)", release],
          tone: "laptop",
          color,
          dim: !live,
        },
      });
      N.push({
        id: `o:${w.id}`,
        type: "box",
        position: { x: X + 310, y: wy },
        data: {
          title: "Ollama",
          sub: modelText(w.model) || "its model",
          ports: [":11434 (on the laptop)"],
          tone: "laptop",
          color,
          dim: !live,
        },
      });
      edge(
        `session:${w.id}`,
        "orch",
        `w:${w.id}`,
        `gRPC · mTLS · :8443${w.rtt_ms != null && live ? ` · ${Math.round(w.rtt_ms)} ms` : ""}`,
        { color: live ? color : "rgba(148,163,184,0.35)", animated: live && w.active > 0, both: true },
      );
      edge(`ollama:${w.id}`, `w:${w.id}`, `o:${w.id}`, "HTTP · :11434", { color });
    });
    y += h + 30;
  });
  // Joining happens once per worker, before its session: one line for it, from a laptop that's joining.
  N.push({
    id: "joining",
    type: "box",
    position: { x: X + 20, y: Math.max(y, 260) },
    data: {
      title: "A laptop joining",
      sub: "its invite's one-time token",
      ports: [":8444 enrollment"],
      tone: "outside",
      dim: true,
    },
  });
  edge("enroll", "joining", "orch", "TLS · :8444 · once", {
    dashed: true,
    color: "rgba(148,163,184,0.55)",
    sourceHandle: "lo",
    targetHandle: "t",
  });
  return { nodes: N, edges: E, height: Math.max(680, Math.max(y, 260) + 120) };
}

export function TopologyTab({ nodes }: { nodes: LiveNode[] }) {
  const { nodes: N, edges: E, height } = useMemo(() => build(nodes), [nodes]);
  const [about, setAbout] = useState<string>("session");
  const a = ABOUT[about];
  return (
    <div className="space-y-6">
      <Panel title="Topology" meta="click a line to read what it carries">
        <div
          className="pyfac-flow overflow-hidden rounded-xl border border-blue-300/10 bg-black/25"
          style={{ height: Math.min(760, height) }}
        >
          <ReactFlow
            nodes={N}
            edges={E}
            nodeTypes={nodeTypes}
            colorMode="dark"
            fitView
            fitViewOptions={{ padding: 0.06 }}
            nodesDraggable={false}
            nodesConnectable={false}
            elementsSelectable={false}
            panOnScroll
            minZoom={0.3}
            maxZoom={1.5}
            onEdgeClick={(_, e) => setAbout((e.data as { about: string }).about)}
            proOptions={{ hideAttribution: false }}
          >
            <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="rgba(147,197,253,0.18)" />
          </ReactFlow>
        </div>
        <div className="mt-4 flex flex-wrap gap-2">
          {Object.entries(ABOUT).map(([k, v]) => (
            <button
              key={k}
              className={`btn !h-8 !text-xs ${about === k ? "!border-cyan-300/50 !bg-white/10" : ""}`}
              onClick={() => setAbout(k)}
            >
              {v.title.split(":")[0]}
            </button>
          ))}
        </div>
        {a && (
          <div className="mt-4 rounded-xl border border-cyan-300/15 bg-black/25 px-5 py-4">
            <h3 className="text-lg text-white">{a.title}</h3>
            <p className="mt-1 max-w-4xl text-[15px] leading-relaxed text-blue-100/85">{a.text}</p>
          </div>
        )}
      </Panel>
    </div>
  );
}
