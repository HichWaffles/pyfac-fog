// Every laptop worker in full: state, model and machine, load, scores, per-task-type statistics, and Revoke.
import { ago, machine, modelText, releaseText, versionText } from "../lib/format";
import { colorOf, Empty, Status, type Tone } from "../lib/ui";
import type { AdminState, LiveNode } from "../types";

const pct = (fraction: number) => Math.round(fraction * 100);

function nodeTone(n: LiveNode): [Tone, string] {
  if (n.status === "revoked") return ["bad", "revoked"];
  if (n.status !== "active") return ["warn", n.status];
  if (n.outdated) return ["bad", "outdated"];
  if (n.paused) return ["warn", "paused"];
  return n.active ? ["run", `working (${n.active}/${n.max_concurrency})`] : ["ok", "waiting"];
}

export function Laptops({ s, onChange }: { s: AdminState; onChange: () => void }) {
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
                    release {releaseText(n.release)} · worker {versionText(n.worker_version)}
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
                <td>{n.util != null ? `${pct(n.util)} %` : "-"}</td>
                <td>
                  <span className="font-display text-xl font-light text-blue-50">{sc.reliability ?? "—"}</span>
                  {sc.success_rate != null && (
                    <span className="small">
                      {`${pct(sc.success_rate)} % succeed · online ${pct(sc.availability ?? 0)} %`}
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
                              <td>{pct(x.reliability)} %</td>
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
