// One job as a graph of its steps, a timeline of where each attempt ran, and the selected step in detail.
import { useEffect, useState } from "react";
import { clock, dur, ts } from "../lib/format";
import { colorOf, Empty, knownColors, Panel, Pill } from "../lib/ui";
import type { Graph, Task } from "../types";
import { JobGraph } from "./flow";
import { Timeline } from "./graph";
import { StepModal } from "./StepModal";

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

export function JobView({ id }: { id: string }) {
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
