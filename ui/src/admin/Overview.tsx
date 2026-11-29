// The overview tab: what needs attention, the numbers, health, work in progress, dispatch, the selected job's graph,
// every job, the laptops, and the scheduler's decisions.
import { ago, clock, dur, releaseText, ts, versionText } from "../lib/format";
import { colorOf, Dispatch, Empty, Panel, Pill, Refreshed, Stat, Status } from "../lib/ui";
import type { AdminState } from "../types";
import { Invite } from "./Invite";
import { JobView } from "./JobView";
import { Laptops } from "./Laptops";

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
        `${n.name} runs worker ${versionText(n.worker_version)}, the host expects ${versionText(o.worker_version)}: no work until its updater brings it along (or on that laptop: fog update).`,
      );
    else if (n.excluded) out.push(`${n.name}: gets no work (${n.excluded}).`);
    if (n.status === "suspect") out.push(`${n.name}: not answering (missed heartbeats or failing).`);
  }
  for (const f of o.jobs.failures_7d || []) if (!f.student) out.push(`${f.n} job(s) failed on our side: ${f.code}.`);
  return out;
}

interface Props {
  s: AdminState | null;
  at: number | null;
  refresh: () => void;
  selected: string | null;
  pick: (id: string) => void;
}

export function OverviewTab({ s, at, refresh, selected, pick }: Props) {
  const issues = s ? problems(s) : [];
  const o = s?.overview,
    by = o?.jobs.by_status || {};
  const jobs = s?.jobs || [];
  const live = (s?.nodes || []).filter((n) => n.status === "active").length;
  const waiting = (o?.tasks || [])
    .filter((t) => ["ready", "pending"].includes(t.status))
    .reduce((a, t) => a + t.count, 0);
  const types = [...new Set((o?.tasks || []).map((t) => t.type))];
  return (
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
          {o ? ` · ${o.mode} mode · ${o.pipeline_version} · release ${releaseText(o.release)}` : ""}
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
  );
}
