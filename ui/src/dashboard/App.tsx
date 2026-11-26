// The class page for the projector: the code and join command, the laptops with their scores, and the CVs with
// which laptop did each step.
import { createRoot } from "react-dom/client";
import "../styles.css";
import { dur, embedOnly, machine, modelText, plural, stepLabel, ts } from "../lib/format";
import { Dispatch, Empty, getJson, Notice, Panel, Shell, Stat, Status, Title, usePoll, type Tone } from "../lib/ui";
import type { ClassJob, ClassState, LiveNode } from "../types";

function laptopState(n: LiveNode): [Tone, string, string] {
  if (n.status === "revoked") return ["bad", "revoked", ""];
  if (n.outdated)
    return [
      "bad",
      "outdated",
      `release ${n.release ? n.release.slice(0, 7) : "local build"}: updating, no work until then`,
    ];
  if (n.excluded) return ["bad", "gets no work", n.excluded];
  if (n.status === "offline") return ["bad", "not reachable", ""];
  if (n.status === "suspect") return ["warn", "not answering", ""];
  if (n.paused) return ["warn", "paused", n.active ? `finishing ${n.active}` : "by its owner"];
  const b = n.battery;
  if (b && !b.charging && b.level < 30) return ["warn", "low battery", `${Math.round(b.level)} %, unplugged: no work`];
  if (n.active) return ["run", `working (${n.active})`, ""];
  return ["ok", "waiting", ""];
}

function Laptops({ nodes }: { nodes: LiveNode[] }) {
  const shown = nodes
    .filter((n) => n.status !== "revoked")
    .sort(
      (a, b) =>
        Number(a.status !== "active") - Number(b.status !== "active") || (a.name || "").localeCompare(b.name || ""),
    );
  if (!shown.length) return <Empty>No laptops yet.</Empty>;
  return (
    <>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr>
              <th>Laptop</th>
              <th>Now</th>
              <th>Model · machine</th>
              <th>Reliability</th>
              <th>Speed</th>
            </tr>
          </thead>
          <tbody className="tabular">
            {shown.map((n) => {
              const [tone, word, detail] = laptopState(n);
              const s = n.scores || {};
              const problems = (s.flags || [])
                .filter((f) => f !== "slower_than_hardware")
                .map(
                  (f) =>
                    (({ drops_off: "drops off mid-task", fails_often: "fails often" }) as Record<string, string>)[f] ||
                    f,
                );
              const slow = (s.flags || []).includes("slower_than_hardware");
              const rel =
                problems.join(", ") || (s.success_rate != null ? `${Math.round(s.success_rate * 100)} % succeed` : "");
              const speed =
                s.performance == null
                  ? s.measured_tasks
                    ? "alone on its model"
                    : "no tasks yet"
                  : slow
                    ? `${Math.round((s.vs_hardware || 0) * 100)} % of its hardware`
                    : `${s.relative_speed}× typical`;
              return (
                <tr key={n.id}>
                  <td>
                    <span className="font-medium text-blue-50">{n.name || n.id.slice(0, 8)}</span>
                    <span className="small">{embedOnly(n.task_types) ? "Search vectors" : "CV reader"}</span>
                  </td>
                  <td>
                    <Status tone={tone} text={word} showWord />
                    {detail && <span className="small">{detail}</span>}
                  </td>
                  <td>
                    <span className="font-mono text-xs text-blue-100">{modelText(n.model)}</span>
                    <span className="small">{machine(n.hardware)}</span>
                  </td>
                  <td>
                    <span className="font-display text-xl font-light text-blue-50">{s.reliability ?? "—"}</span>
                    <span className={`small ${problems.length ? "!text-amber-200" : ""}`}>{rel}</span>
                  </td>
                  <td>
                    <span className="font-display text-xl font-light text-blue-50">{s.performance ?? "—"}</span>
                    <span className={`small ${slow ? "!text-amber-200" : ""}`}>{speed}</span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}

function Job({ j }: { j: ClassJob }) {
  const steps = j.steps || [];
  const done = steps.filter((s) => s.status === "succeeded").length;
  const status =
    j.status === "completed"
      ? `done in ${dur((ts(j.completed_at) || 0) - (ts(j.started_at) || 0))}`
      : j.status === "failed"
        ? "failed"
        : j.status === "queued"
          ? "waiting for a laptop"
          : `${j.phase || j.status} · ${done}/${steps.length} steps`;
  const r = j.summary;
  return (
    <div className="border-t border-white/5 py-3 first:border-0">
      <div className="flex items-baseline justify-between gap-3">
        <span className="break-all font-medium text-blue-50">{j.file}</span>
        <span className="tabular whitespace-nowrap text-xs text-muted">{status}</span>
      </div>
      {j.error && (
        <div className="mt-1 text-sm text-red-300">
          {j.error.code}: {j.error.detail}
        </div>
      )}
      {steps.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1">
          {steps.map((s, i) => (
            <span
              key={i}
              title={`${s.type} ${s.status}`}
              className={`rounded-md border-l-[3px] bg-white/[0.04] px-2 py-0.5 text-xs text-blue-200/75 ${s.status === "running" || s.status === "leased" ? "breathing border-sky-400" : s.status === "dead" ? "border-red-400" : s.status === "succeeded" ? "border-cyan-300/60" : "border-slate-500/50"}`}
            >
              {stepLabel(s.type)}
              {s.laptop && <b className="ml-1 font-medium text-white">{s.laptop}</b>}
              {s.ms ? ` ${dur(s.ms)}` : ""}
            </span>
          ))}
        </div>
      )}
      {r && (
        <details className="mt-2 text-sm">
          <summary>
            What was read: {plural(r.skills.length, "skill", "skills")}, {plural(r.experience.length, "job", "jobs")},{" "}
            {plural(r.education.length, "school", "schools")}
          </summary>
          {r.summary && <p className="mt-2 text-blue-100/80">{r.summary}</p>}
          {r.experience.length > 0 && (
            <div className="mt-1 text-blue-100/80">
              {r.experience.map((e, i) => (
                <div key={i}>{e}</div>
              ))}
            </div>
          )}
          <div className="mt-2 flex flex-wrap gap-1">
            {r.skills.map((s, i) => (
              <span
                key={i}
                title={s.linked ? "linked to ESCO" : "not linked"}
                className={`rounded-full border px-2 py-px text-xs ${s.linked ? "border-emerald-300/50 text-emerald-100" : "border-white/10 text-blue-100/80"}`}
              >
                {s.name}
              </span>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}

function App() {
  const { data: s, error, refresh } = usePoll(() => getJson<ClassState>("/api/state"), 2000);
  const nodes = s?.nodes || [],
    jobs = s?.jobs || [];
  const live = nodes.filter((n) => n.status === "active");
  const readers = live.filter((n) => !embedOnly(n.task_types)).length;
  const running = jobs.filter((j) => !["completed", "failed", "cancelled"].includes(j.status)).length;
  const meta = !s
    ? "starting"
    : s.error
      ? "the orchestrator isn't answering"
      : !live.length
        ? "waiting for laptops"
        : `${plural(live.length, "laptop worker", "laptop workers")} · ${readers} reading CVs · ${live.length - readers} making search vectors`;
  return (
    <Shell area="Live run" current="/" wide>
      {error && <Notice tone="bad">The dashboard server stopped. Run the host script again.</Notice>}
      {s?.error && <Notice tone="bad">{s.error}. Is it running? (host.ps1 status)</Notice>}
      <Title
        meta={meta}
        aside={
          <div className="glass glass-card rounded-2xl px-6 py-4">
            <div className="eyebrow">{s?.invites_only ? "Joining" : "Join code"}</div>
            {s?.invites_only ? (
              <>
                <div className="mt-1 font-display text-3xl font-light text-white">By invite</div>
              </>
            ) : (
              <>
                <div
                  className="tabular font-display text-5xl font-light tracking-[0.12em] text-white"
                  style={{ textShadow: "0 0 24px rgba(56,189,248,.45)" }}
                >
                  {s?.code || "····"}
                </div>
                <div className="mt-2 space-y-0.5 font-mono text-sm text-blue-100/85">
                  <div>
                    .\join.ps1 -Class {s?.host_ip} -Code {s?.code} -Name &lt;you&gt;
                  </div>
                  <div>
                    ./join.sh --class {s?.host_ip} --code {s?.code} --name &lt;you&gt;
                  </div>
                </div>
              </>
            )}
          </div>
        }
      >
        PYFAC fog
      </Title>
      <div className="mb-8 grid grid-cols-2 gap-6 px-1 sm:grid-cols-4">
        <Stat value={live.length} label="Laptop workers connected" tone={live.length ? "ok" : "idle"} />
        <Stat value={readers} label="Reading CVs" />
        <Stat value={running} label="CVs in progress" />
        <Stat value={jobs.length - running} label="CVs finished" />
      </div>
      <div className="grid items-start gap-6 lg:grid-cols-[1.55fr_1fr]">
        <Panel title="Laptops" meta={nodes.length ? `${live.length} connected` : undefined}>
          <Laptops nodes={nodes} />
        </Panel>
        <Panel
          title="CVs"
          meta={jobs.length ? `${running} in progress · ${jobs.length - running} finished` : undefined}
        >
          <Dispatch onSent={refresh} />
          {jobs.length ? jobs.map((j) => <Job key={j.id} j={j} />) : <Empty>No CVs yet.</Empty>}
        </Panel>
      </div>
    </Shell>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
