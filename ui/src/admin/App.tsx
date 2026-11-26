// The orchestrator's view: what needs attention, health, the queue, every laptop in full, the scheduler's decisions,
// every job, dispatch, and the selected job as a graph of its tasks with a timeline of where each attempt ran.
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "../styles.css";
import { ago, clock, dur, machine, modelText, ts } from "../lib/format";
import {
  colorOf,
  Dispatch,
  Empty,
  getJson,
  knownColors,
  Notice,
  Panel,
  Pill,
  Refreshed,
  Shell,
  Stat,
  Status,
  usePoll,
  type Tone,
} from "../lib/ui";
import type { AdminState, Graph, LiveNode, Task } from "../types";
import { JobGraph } from "./flow";
import { Timeline } from "./graph";
import { StepModal } from "./StepModal";
import { RequestsTab } from "./Requests";
import { ScoringTab } from "./Scoring";
import { TopologyTab } from "./Topology";

const TABS = [
  ["overview", "Overview"],
  ["topology", "Topology"],
  ["requests", "Requests"],
  ["scoring", "How a laptop is chosen"],
] as const;
type TabId = (typeof TABS)[number][0];

const LABEL: Record<string, string> = { clamav: "ClamAV (virus scan)", database: "Database", ontology: "Skill index" };
const label = (k: string) => LABEL[k] || k;
// The host runs no model in fog mode: its own LLM and embedding checks don't matter, the laptops' models do.
const hostModelCheck = (s: AdminState, k: string) =>
  s.overview?.mode === "fog" && ["llm", "embeddings", "ollama"].includes(k);

function problems(s: AdminState): string[] {
  const o = s.overview,
    out: string[] = [];
  if (!o) return out;
  for (const [k, c] of Object.entries(o.health || {}))
    if (!hostModelCheck(s, k) && !c.ok) out.push(`${label(k)}: ${c.detail || "not OK"}`);
  const live = (s.nodes || []).filter((n) => n.status === "active");
  if (o.workers_available === false) out.push("No laptop can run tasks: deadlines are paused until one connects.");
  if (live.length && live.every((n) => (n.task_types || []).every((t) => t.startsWith("embed") || t === "link_embed")))
    out.push("No CV reader is connected (only search-vector workers): CVs wait at the reading step.");
  const by = o.jobs.by_status;
  if (by.stalled) out.push(`${by.stalled} stalled job(s): fix the cause, then Retry in the jobs table.`);
  if ((o.jobs.oldest_queued_s || 0) > 300) out.push(`A CV has waited ${ago(o.jobs.oldest_queued_s)} to start.`);
  for (const n of s.nodes || []) {
    if (n.outdated)
      out.push(
        `${n.name} runs release ${short(n.release)}, the host ${short(o.release)}: no work until its updater brings it along (or on it: fog update).`,
      );
    else if (n.excluded) out.push(`${n.name}: gets no work (${n.excluded}).`);
    if (n.status === "suspect") out.push(`${n.name}: not answering (missed heartbeats or failing).`);
  }
  for (const f of o.jobs.failures_7d || []) if (!f.student) out.push(`${f.n} job(s) failed on our side: ${f.code}.`);
  return out;
}

/** A release (commit) as people read it: its first 7 characters; none = a local build. */
const short = (r?: string | null) => (r ? r.slice(0, 7) : "local build");

function nodeTone(n: LiveNode): [Tone, string] {
  if (n.status === "revoked") return ["bad", "revoked"];
  if (n.status !== "active") return ["warn", n.status];
  if (n.outdated) return ["bad", "outdated"];
  if (n.paused) return ["warn", "paused"];
  return n.active ? ["run", `working (${n.active}/${n.max_concurrency})`] : ["ok", "waiting"];
}

function Laptops({ s, onChange }: { s: AdminState; onChange: () => void }) {
  const nodes = s.nodes || [];
  const seen = Object.fromEntries((s.overview?.nodes || []).map((n) => [n.id, n]));
  if (!nodes.length) return <Empty>No laptops.</Empty>;
  async function revoke(n: LiveNode) {
    if (
      !confirm(
        `Revoke ${n.name}? It is disconnected now and can't come back with its identity: it would need a new invite. Its running tasks go to other laptops.`,
      )
    )
      return;
    await fetch(`/api/admin/nodes/${n.id}/revoke`, { method: "POST" });
    onChange();
  }
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr>
            <th>Laptop</th>
            <th>State</th>
            <th>Model · machine</th>
            <th>Load</th>
            <th>Reliability</th>
            <th>Speed</th>
            <th>By task type</th>
            <th />
          </tr>
        </thead>
        <tbody className="tabular">
          {nodes.map((n) => {
            const sc = n.scores || {},
              o = seen[n.id];
            const [tone, word] = nodeTone(n);
            const b = n.battery;
            return (
              <tr key={n.id}>
                <td>
                  <span className="border-l-4 pl-2 font-medium text-blue-50" style={{ borderColor: colorOf(n.name) }}>
                    {n.name}
                  </span>
                  <span className="small mt-1">
                    {n.tier} · {(n.task_types || []).join(", ")}
                  </span>
                  <span className="small">
                    agent {o?.agent_version || "?"} · seen {ago(o?.last_seen_s)} ago
                  </span>
                  <span className={`small font-mono ${n.outdated ? "!text-red-300" : ""}`}>
                    release {short(n.release)}
                    {n.outdated ? " (outdated)" : ""}
                  </span>
                </td>
                <td>
                  <Status tone={tone} text={word} showWord />
                  {b && (
                    <span className="small">
                      {Math.min(100, Math.round(b.level))} % {b.charging ? "charging" : "on battery"}
                    </span>
                  )}
                  <span className="small">RTT {n.rtt_ms ?? "-"} ms</span>
                </td>
                <td>
                  <span className="font-mono text-xs text-blue-100">{modelText(n.model)}</span>
                  {n.model && typeof n.model === "object" && (
                    <span className="small">
                      {[n.model.parameters, n.model.digest && `build ${n.model.digest.slice(0, 12)}`]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  )}
                  <span className="small">{machine(n.hardware, true)}</span>
                  {n.excluded && !n.outdated && <span className="small !text-red-300">no work: {n.excluded}</span>}
                </td>
                <td>{n.util != null ? `${Math.round(n.util * 100)} %` : "-"}</td>
                <td>
                  <span className="font-display text-xl font-light text-blue-50">{sc.reliability ?? "—"}</span>
                  {sc.success_rate != null && (
                    <span className="small">
                      {Math.round(sc.success_rate * 100)} % succeed · online {Math.round((sc.availability ?? 0) * 100)}{" "}
                      %
                    </span>
                  )}
                </td>
                <td>
                  <span className="font-display text-xl font-light text-blue-50">{sc.performance ?? "—"}</span>
                  <span className="small">
                    {sc.performance == null
                      ? `${sc.measured_tasks || 0} measured tasks`
                      : sc.relative_speed != null
                        ? `×${sc.relative_speed} the fleet`
                        : ""}
                  </span>
                  {(sc.flags || []).map((f) => (
                    <span key={f} className="small !text-amber-200">
                      {f.replace(/_/g, " ")}
                    </span>
                  ))}
                </td>
                <td>
                  {Object.keys(n.stats || {}).length ? (
                    <details>
                      <summary>{Object.keys(n.stats).length} types</summary>
                      <table className="mt-1 text-xs">
                        <thead>
                          <tr>
                            <th>type</th>
                            <th>tasks</th>
                            <th>ok</th>
                            <th>fails in a row</th>
                          </tr>
                        </thead>
                        <tbody>
                          {Object.entries(n.stats).map(([t, x]) => (
                            <tr key={t}>
                              <td>{t}</td>
                              <td>{x.assignments}</td>
                              <td>{Math.round(x.reliability * 100)} %</td>
                              <td>
                                {x.consecutive_failures}
                                {x.cooldown ? " · cooling down" : ""}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </details>
                  ) : (
                    "-"
                  )}
                </td>
                <td>
                  {n.status !== "revoked" && (
                    <button className="btn-danger" onClick={() => revoke(n)}>
                      Revoke
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Invite() {
  const [name, setName] = useState("");
  const [msg, setMsg] = useState<React.ReactNode>(null);
  const valid = /^[A-Za-z0-9][A-Za-z0-9-]{0,40}$/.test(name);
  async function make(e: React.FormEvent) {
    e.preventDefault();
    if (!valid) return;
    setMsg(null);
    try {
      const r = await fetch("/api/invite", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      if (!r.ok) throw new Error((await r.json()).error || r.statusText);
      const url = URL.createObjectURL(await r.blob());
      const a = Object.assign(document.createElement("a"), { href: url, download: `${name}.invite` });
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setMsg(
        <>
          Saved <b className="font-medium text-white">{name}.invite</b>. Valid 24 h, one use.
        </>,
      );
      setName("");
    } catch (err) {
      setMsg(
        <span className="text-red-200" role="alert">
          {(err as Error).message}
        </span>,
      );
    }
  }
  return (
    <form onSubmit={make}>
      <div className="flex flex-wrap gap-2">
        <label className="sr-only" htmlFor="invite-name">
          Their name
        </label>
        <input
          id="invite-name"
          value={name}
          onChange={(e) => setName(e.target.value.trim())}
          placeholder="name"
          autoComplete="off"
          className="glass-soft h-11 min-w-0 flex-1 rounded-lg border-blue-300/20 px-3 text-base text-blue-50 placeholder:text-blue-200/40"
        />
        <button className="btn-primary" disabled={!valid}>
          Create
        </button>
      </div>
      <div className="mt-3 min-h-[1.25em] text-sm text-blue-200/75" aria-live="polite">
        {msg}
      </div>
    </form>
  );
}

function TaskDetail({ t, graph }: { t: Task; graph: Graph }) {
  const deps = t.depends_on.map((d) => graph.tasks.find((x) => x.id === d)?.type || d.slice(0, 8)).join(", ");
  return (
    <div className="mt-6">
      <h3 className="mb-3 text-base font-medium text-blue-50">
        {t.type}
        {t.segment_id && ` · ${t.segment_id}`}{" "}
        <span className="text-sm font-normal text-muted">
          {t.kind} task, phase {t.phase}
        </span>
      </h3>
      <dl className="mb-4 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted">Status</dt>
        <dd>
          <Pill status={t.status} />
        </dd>
        <dt className="text-muted">Waits for</dt>
        <dd>
          {deps || "the previous phase"}
          {t.dependency_mode === "finished" ? " (finished, success or not)" : ""}
        </dd>
        <dt className="text-muted">Ready</dt>
        <dd className="tabular">{clock(ts(t.ready_at))}</dd>
        <dt className="text-muted">Started · finished</dt>
        <dd className="tabular">
          {clock(ts(t.first_started_at))} · {clock(ts(t.finished_at))}
        </dd>
        <dt className="text-muted">Attempts</dt>
        <dd>
          {t.fog_attempts} on laptops, {t.local_attempts} on the host · priority {t.priority}
        </dd>
        {t.last_error && (
          <>
            <dt className="text-muted">Last error</dt>
            <dd className="text-red-300">{t.last_error}</dd>
          </>
        )}
      </dl>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr>
              <th>Laptop</th>
              <th>Why</th>
              <th>Outcome</th>
              <th>Assigned</th>
              <th>Took</th>
              <th>Model</th>
              <th>Tokens in · out</th>
              <th>Error</th>
            </tr>
          </thead>
          <tbody className="tabular">
            {t.attempts.length ? (
              t.attempts.map((a, i) => (
                <tr key={i}>
                  <td>
                    <span className="font-medium" style={{ color: colorOf(a.laptop) }}>
                      {a.laptop || "-"}
                    </span>
                    <span className="small">{a.executor}</span>
                  </td>
                  <td>{a.purpose}</td>
                  <td>
                    <Pill status={a.outcome} />
                  </td>
                  <td>{clock(ts(a.assigned_at))}</td>
                  <td>{dur(a.duration_ms)}</td>
                  <td className="font-mono text-xs">{a.model || "-"}</td>
                  <td>
                    {a.input_tokens ?? "-"} · {a.output_tokens ?? "-"}
                    {a.llm_calls ? <span className="small">{a.llm_calls} calls</span> : null}
                  </td>
                  <td className="text-red-300">{a.error_code}</td>
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={8} className="text-muted">
                  Not handed out yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function JobView({ id }: { id: string }) {
  const [picked, setPicked] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null); // the step whose input and output are on screen
  const choose = (step: string) => {
    setPicked(step);
    setOpen(step);
  };
  const [graph, setGraph] = useState<Graph | null>(null);
  const [gone, setGone] = useState(false);
  useEffect(() => {
    let stop = false,
      timer: ReturnType<typeof setTimeout>;
    setGraph(null);
    setPicked(null);
    setOpen(null);
    setGone(false);
    const load = async () => {
      try {
        const r = await fetch(`/api/admin/jobs/${encodeURIComponent(id)}/graph`, { cache: "no-store" });
        if (r.status === 404) {
          setGone(true);
          return;
        }
        const g: Graph = await r.json();
        if (stop) return;
        setGraph(g);
        if (["queued", "running"].includes(g.job.status)) timer = setTimeout(load, 2000);
      } catch {
        timer = setTimeout(load, 4000);
      }
    };
    load();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [id]);
  if (gone)
    return (
      <Panel title="Job graph">
        <Empty>Job erased.</Empty>
      </Panel>
    );
  if (!graph)
    return (
      <Panel title="Job graph">
        <Empty>Loading…</Empty>
      </Panel>
    );
  graph.tasks.forEach((t) => t.attempts.forEach((a) => colorOf(a.laptop)));
  const j = graph.job,
    task = graph.tasks.find((t) => t.id === picked),
    opened = graph.tasks.find((t) => t.id === open);
  return (
    <Panel
      title={
        <>
          Job graph <span className="ml-2 text-sm font-normal text-muted">{j.file || j.id.slice(0, 8)}</span>
        </>
      }
      meta={
        <span className="inline-flex items-center gap-2">
          <Pill status={j.status} />
          {j.phase}
          {j.error_code && <span className="text-red-300">{j.error_code}</span>}
        </span>
      }
    >
      <p className="mb-2 text-sm text-blue-200/75">Click a step to see what it was given and what it gave back.</p>
      <div className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        {Object.entries(knownColors()).map(([n, c]) => (
          <span key={n} className="inline-flex items-center gap-1.5">
            <i className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: c }} />
            {n}
          </span>
        ))}
        <span className="inline-flex items-center gap-1.5">
          <i className="inline-block h-2.5 w-2.5 rounded-sm bg-slate-400" />
          host
        </span>
      </div>
      <div className="overflow-hidden rounded-xl border border-blue-300/10 bg-black/25">
        <JobGraph graph={graph} picked={picked} onPick={choose} />
      </div>
      <h3 className="mb-2 mt-6 flex justify-between text-base font-medium text-blue-50">Timeline</h3>
      <div className="overflow-x-auto rounded-xl border border-white/10 bg-black/20">
        <Timeline graph={graph} onPick={choose} />
      </div>
      {task && <TaskDetail t={task} graph={graph} />}
      {opened && <StepModal task={opened} graph={graph} onClose={() => setOpen(null)} onPick={choose} />}
    </Panel>
  );
}

function App() {
  const { data: s, error, at, refresh } = usePoll(() => getJson<AdminState>("/api/admin/state"), 3000);
  const [tab, setTab] = useState<TabId>(() => {
    try {
      const t = new URLSearchParams(location.search).get("tab");
      return (TABS.some(([k]) => k === t) ? t : "overview") as TabId;
    } catch {
      return "overview";
    }
  });
  const go = (t: TabId) => {
    setTab(t);
    try {
      const u = new URL(location.href);
      u.searchParams.set("tab", t);
      history.replaceState(null, "", u.toString());
    } catch {
      /* sandboxed */
    }
  };
  const [selected, setSelected] = useState<string | null>(() => {
    try {
      return decodeURIComponent(location.hash.slice(1)) || null;
    } catch {
      return null;
    }
  });
  const pick = (id: string) => {
    setSelected(id);
    try {
      history.replaceState(null, "", "#" + encodeURIComponent(id));
    } catch {
      /* sandboxed */
    }
    document.getElementById("graph")?.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  const jobs = s?.jobs || [];
  useEffect(() => {
    if (!selected && jobs.length) setSelected(jobs[0].id);
  }, [selected, jobs]);
  (s?.nodes || []).forEach((n) => colorOf(n.name));
  const issues = s ? problems(s) : [];
  const o = s?.overview,
    by = o?.jobs.by_status || {};
  const live = (s?.nodes || []).filter((n) => n.status === "active").length;
  const waiting = (o?.tasks || [])
    .filter((t) => ["ready", "pending"].includes(t.status))
    .reduce((a, t) => a + t.count, 0);
  const types = [...new Set((o?.tasks || []).map((t) => t.type))];

  return (
    <Shell
      area="Orchestrator"
      current="/admin"
      wide
      right={
        <span className="text-sm text-muted">
          {s?.invites_only ? "joining by invite only" : s?.code ? `join code ${s.code}` : ""}
        </span>
      }
    >
      {error && <Notice tone="bad">The dashboard server doesn't answer ({error}).</Notice>}
      {(s?.errors || []).length > 0 && <Notice tone="bad">{s!.errors!.join(" · ")}</Notice>}
      <nav
        className="mb-6 flex flex-wrap gap-1 rounded-xl border border-white/10 bg-black/20 p-1"
        aria-label="Orchestrator view"
      >
        {TABS.map(([k, label]) => (
          <button
            key={k}
            onClick={() => go(k)}
            aria-current={tab === k ? "page" : undefined}
            className={`rounded-lg px-4 py-2 text-sm font-medium transition-colors ${tab === k ? "bg-white/10 text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]" : "text-blue-200/75 hover:bg-white/5 hover:text-white"}`}
          >
            {label}
          </button>
        ))}
      </nav>
      {tab === "topology" && <TopologyTab nodes={s?.nodes || []} />}
      {tab === "requests" && <RequestsTab />}
      {tab === "scoring" && <ScoringTab decisions={s?.decisions || []} />}
      {tab === "overview" && (
        <>
          <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
            <h1 className="text-3xl text-blue-50 md:text-5xl">
              <span className="inline-flex items-center gap-3">
                <Status tone={!s ? "idle" : issues.length ? "warn" : "ok"} />
                {!s
                  ? "Loading…"
                  : issues.length
                    ? `${issues.length} ${issues.length > 1 ? "things need" : "thing needs"} attention`
                    : "Everything is working"}
              </span>
            </h1>
            <div className="text-sm text-muted">
              <Refreshed at={at} />
              {o ? ` · ${o.mode} mode · ${o.pipeline_version} · release ${short(o.release)}` : ""}
            </div>
          </div>
          {issues.length > 0 && (
            <ul className="mb-6 space-y-1 rounded-xl border border-amber-300/20 bg-amber-300/5 px-5 py-3 text-sm text-amber-100">
              {issues.map((i) => (
                <li key={i}>{i}</li>
              ))}
            </ul>
          )}

          <div className="grid grid-cols-2 gap-6 px-1 py-2 sm:grid-cols-4 lg:grid-cols-7">
            <Stat value={live} label={`Laptop workers · ${(s?.nodes || []).length} seen`} tone={live ? "ok" : "idle"} />
            <Stat value={by.queued ?? 0} label={`Queued · oldest ${ago(o?.jobs.oldest_queued_s)}`} />
            <Stat value={by.running ?? 0} label={`Running · oldest ${ago(o?.jobs.oldest_running_s)}`} />
            <Stat value={by.stalled ?? 0} label="Stalled" tone={(by.stalled ?? 0) > 0 ? "warn" : undefined} />
            <Stat
              value={o?.jobs.last_24h.completed ?? 0}
              label={`Done in 24 h · median ${o?.jobs.last_24h.median_minutes ?? "—"} min`}
            />
            <Stat value={o?.jobs.last_24h.failed ?? 0} label="Failed in 24 h" />
            <Stat value={waiting} label="Tasks waiting" />
          </div>

          <div className="mt-8 grid gap-6 lg:grid-cols-3">
            <Panel title="Health">
              <ul className="divide-y divide-white/5">
                {Object.entries(o?.health || {})
                  .filter(([k]) => !hostModelCheck(s!, k))
                  .map(([k, c]) => (
                    <li key={k} className="flex items-start justify-between gap-4 py-2.5">
                      <div className="flex min-w-0 items-start gap-3">
                        <span className="mt-1.5">
                          <Status tone={c.ok ? "ok" : "bad"} />
                        </span>
                        <div className="min-w-0">
                          <div className="text-blue-50">{label(k)}</div>
                          <div className="truncate text-sm text-muted">
                            {[c.model, c.revision != null ? `revision ${c.revision}` : null, c.ok ? null : c.detail]
                              .filter(Boolean)
                              .join(" · ") || "OK"}
                          </div>
                        </div>
                      </div>
                      {c.ms != null && <span className="tabular shrink-0 text-sm text-muted">{c.ms} ms</span>}
                    </li>
                  ))}
              </ul>
            </Panel>
            <Panel title="Work in progress">
              {types.length === 0 ? (
                <Empty>Idle.</Empty>
              ) : (
                <table className="w-full text-sm">
                  <thead>
                    <tr>
                      <th>Task</th>
                      <th>Waiting</th>
                      <th>Running</th>
                      <th>Oldest</th>
                    </tr>
                  </thead>
                  <tbody className="tabular">
                    {types.map((type) => {
                      const rows = (o?.tasks || []).filter((t) => t.type === type);
                      const count = (st: string[]) =>
                        rows.filter((r) => st.includes(r.status)).reduce((a, r) => a + r.count, 0);
                      return (
                        <tr key={type}>
                          <td className="text-blue-50">{type}</td>
                          <td>{count(["pending", "ready"])}</td>
                          <td>{count(["leased", "running"])}</td>
                          <td>{ago(Math.max(...rows.map((r) => r.oldest_s ?? 0)))}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </Panel>
            <Panel title="Dispatch a CV">
              <Dispatch
                onSent={(id) => {
                  refresh();
                  pick(id);
                }}
              />
            </Panel>
          </div>

          <div id="graph" className="mt-6 scroll-mt-4">
            {selected ? (
              <JobView id={selected} />
            ) : (
              <Panel title="Job graph">
                <Empty>No jobs.</Empty>
              </Panel>
            )}
          </div>

          <div className="mt-6">
            <Panel title="Jobs" meta={`${jobs.length} latest`}>
              {!jobs.length ? (
                <Empty>No jobs.</Empty>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr>
                        <th>CV</th>
                        <th>Status</th>
                        <th>Progress</th>
                        <th>Sent</th>
                        <th>Took</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody className="tabular">
                      {jobs.map((j) => {
                        const c = ts(j.created_at),
                          e = ts(j.completed_at) || (["queued", "running"].includes(j.status) ? Date.now() : null);
                        const pct = j.tasks ? Math.round((100 * j.done) / j.tasks) : 0;
                        return (
                          <tr
                            key={j.id}
                            onClick={() => pick(j.id)}
                            className={`cursor-pointer hover:bg-white/5 ${j.id === selected ? "bg-white/[0.06]" : ""}`}
                          >
                            <td>
                              <span className="font-medium text-blue-50">{j.file || "CV"}</span>
                              <span className="small font-mono">
                                {j.id.slice(0, 8)} · {j.source}
                              </span>
                            </td>
                            <td>
                              <Pill status={j.status} />
                              <span className="small">{j.phase}</span>
                              {j.error_code && <span className="small !text-red-300">{j.error_code}</span>}
                            </td>
                            <td>
                              {j.done}/{j.tasks} tasks{j.running ? ` · ${j.running} running` : ""}
                              {j.dead ? <span className="text-red-300"> · {j.dead} dead</span> : null}
                              <div className="mt-1.5 h-1.5 min-w-[60px] overflow-hidden rounded-full bg-white/10">
                                <i className="statbar block h-full rounded-full" style={{ width: `${pct}%` }} />
                              </div>
                            </td>
                            <td>{clock(c)}</td>
                            <td>{c && e ? dur(e - c) : "-"}</td>
                            <td>
                              {j.status === "stalled" && (
                                <button
                                  className="btn"
                                  onClick={async (ev) => {
                                    ev.stopPropagation();
                                    const r = await fetch(`/api/admin/jobs/${j.id}/retry`, { method: "POST" });
                                    if (!r.ok) alert("Retry refused");
                                    refresh();
                                  }}
                                >
                                  Retry
                                </button>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </Panel>
          </div>

          <div className="mt-6 grid gap-6 xl:grid-cols-[1fr_24rem]">
            <Panel title="Laptops" meta={`${live} connected`}>
              {s ? <Laptops s={s} onChange={refresh} /> : <Empty>Loading…</Empty>}
            </Panel>
            <Panel title="Invite">{<Invite />}</Panel>
          </div>

          <div className="mt-6">
            <Panel title="Scheduler decisions">
              {!(s?.decisions || []).length ? (
                <Empty>None yet.</Empty>
              ) : (
                <div className="max-h-[420px] overflow-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr>
                        <th>When</th>
                        <th>Task</th>
                        <th>Chosen</th>
                        <th>Score</th>
                        <th>Runners-up</th>
                      </tr>
                    </thead>
                    <tbody className="tabular">
                      {[...(s?.decisions || [])].reverse().map((d, i) => {
                        const top = d.ranked[0];
                        return (
                          <tr key={i}>
                            <td>{clock(d.at * 1000)}</td>
                            <td>
                              {d.type}
                              {d.hedge_of && (
                                <span className="ml-1">
                                  <Pill status="hedge" />
                                </span>
                              )}
                            </td>
                            <td className="font-medium" style={{ color: colorOf(d.chosen_name) }}>
                              {d.chosen_name}
                            </td>
                            <td title={`base ${top?.base}`}>
                              {top?.score ?? "-"}
                              <span className="small">expects {dur(top?.expected_ms)}</span>
                            </td>
                            <td className="text-muted">
                              {d.ranked
                                .slice(1)
                                .map((r) => `${r.name} ${r.score}`)
                                .join(", ") || "—"}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </Panel>
          </div>
        </>
      )}
    </Shell>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
