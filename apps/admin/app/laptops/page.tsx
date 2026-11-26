import { revokeLaptop } from "@/app/actions";
import ConfirmButton from "@/components/ConfirmButton";
import EnrollForm from "@/components/EnrollForm";
import LogView from "@/components/LogView";
import Shell from "@/components/Shell";
import { Empty, Panel, Status, type Tone } from "@/components/ui";
import { requireAdmin } from "@/lib/auth";
import { parseFilter, readLogOrError } from "@/lib/logs";
import { duration } from "@/lib/format";
import { overview, type Node } from "@/lib/data";

export const dynamic = "force-dynamic";

function role(n: Node): string {
  const t = n.task_types;
  const embeds = t.some((x) => x === "link_embed" || x.startsWith("embed"));
  const llm = t.some((x) => !(x === "link_embed" || x.startsWith("embed")));
  return llm && embeds ? "LLM + embeddings" : embeds ? "Embeddings" : llm ? "LLM" : "—";
}

function machine(n: Node): string {
  const h = n.hardware;
  if (!h) return "";
  const gpu = h.gpu?.vram_mb
    ? `${h.gpu.name || "GPU"} ${Math.round(h.gpu.vram_mb / 1024)} GB`
    : h.gpu?.vendor === "apple"
      ? "Apple GPU"
      : "no GPU";
  return [gpu, h.cpu_cores && `${h.cpu_cores} cores`, h.ram_mb && `${Math.round(h.ram_mb / 1024)} GB RAM`]
    .filter(Boolean)
    .join(" · ");
}

const FLAG: Record<string, string> = {
  drops_off: "often drops off mid-task",
  fails_often: "fails often",
};

function pct(x: number): string {
  return `${Math.round(x * 100)} %`;
}

function Score({ value, detail, warn = false }: { value: number | null | undefined; detail: string; warn?: boolean }) {
  return (
    <div>
      <span className="text-blue-50">{value ?? "—"}</span>
      <div className="text-xs" style={{ color: warn ? "var(--warn)" : "var(--muted)" }}>
        {detail}
      </div>
    </div>
  );
}

function Reliability({ n }: { n: Node }) {
  const s = n.scores;
  if (!s) return <Score value={null} detail="no record yet" />;
  const problems = s.flags.filter((f) => f in FLAG).map((f) => FLAG[f]);
  return (
    <Score
      value={s.reliability}
      warn={problems.length > 0}
      detail={problems.join(", ") || `${pct(s.success_rate)} of tasks succeed · online ${pct(s.availability)}`}
    />
  );
}

function Speed({ n }: { n: Node }) {
  const s = n.scores;
  if (s?.performance == null) {
    return (
      <Score value={null} detail={s?.measured_tasks ? "no other laptop on its model yet" : "no measured tasks yet"} />
    );
  }
  const slow = s.flags.includes("slower_than_hardware");
  const hw = s.vs_hardware == null ? "" : `${pct(s.vs_hardware)} of what its hardware should do`;
  return (
    <Score
      value={s.performance}
      warn={slow}
      detail={slow ? hw : [`${s.relative_speed}× typical`, hw].filter(Boolean).join(" · ")}
    />
  );
}

function tone(n: Node): Tone {
  if (n.status === "revoked") return "idle";
  if (n.connected && n.status === "active") return "ok";
  return n.connected ? "warn" : "bad";
}

export default async function Laptops({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const email = await requireAdmin();
  const filter = parseFilter(await searchParams);
  const reading = readLogOrError("laptop", filter);
  let nodes: Node[] = [];
  let error: string | null = null;
  try {
    nodes = (await overview()).nodes;
  } catch (e) {
    error = (e as Error).message;
  }
  const log = await reading;
  return (
    <Shell current="/laptops" email={email}>
      <h1 className="mb-6 text-3xl font-light text-blue-50">Laptops</h1>
      <div className="space-y-6">
        <Panel title="Add a laptop" meta="one token per worker container">
          <EnrollForm />
        </Panel>
        <Panel
          title="Enrolled"
          meta={error ?? `${nodes.filter((n) => n.connected).length} of ${nodes.length} connected`}
        >
          {nodes.length === 0 ? (
            <Empty>No laptop enrolled yet.</Empty>
          ) : (
            <div className="overflow-x-auto">
              <p className="mb-3 text-xs text-[var(--muted)]">
                Reliability: tasks that succeed and time online, out of 100. Speed: 50 is the fleet&apos;s typical speed
                on the same model, ±25 for each doubling. Both weigh the last few days most, and both steer which laptop
                gets each task.
              </p>
              <table className="w-full min-w-[56rem] text-sm">
                <thead className="text-left text-[var(--muted)]">
                  <tr>
                    <th className="py-1.5 font-normal">Name</th>
                    <th className="font-normal">Role</th>
                    <th className="font-normal">Status</th>
                    <th className="font-normal">Reliability</th>
                    <th className="font-normal">Speed</th>
                    <th className="font-normal">Last seen</th>
                    <th className="font-normal">Power</th>
                    <th />
                  </tr>
                </thead>
                <tbody className="tabular divide-y divide-white/5">
                  {nodes.map((n) => (
                    <tr key={n.id}>
                      <td className="py-2.5 text-blue-50">
                        {n.name}
                        <div className="text-xs text-[var(--muted)]">
                          {n.tier} · agent {n.agent_version || "—"}
                        </div>
                      </td>
                      <td>
                        {role(n)}
                        <div className="text-xs text-[var(--muted)]">
                          {[
                            n.model?.model && [n.model.model, n.model.quantization].filter(Boolean).join(" "),
                            machine(n),
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </div>
                      </td>
                      <td>
                        <Status
                          tone={tone(n)}
                          text={n.connected ? n.status : n.status === "revoked" ? "revoked" : "not connected"}
                          showWord
                        />
                      </td>
                      <td>
                        <Reliability n={n} />
                      </td>
                      <td>
                        <Speed n={n} />
                      </td>
                      <td>
                        {n.connected ? "now" : n.last_seen_s == null ? "never" : `${duration(n.last_seen_s)} ago`}
                      </td>
                      <td>{n.power ?? "—"}</td>
                      <td className="text-right">
                        {n.status !== "revoked" && (
                          <form action={revokeLaptop}>
                            <input type="hidden" name="id" value={n.id} />
                            <ConfirmButton
                              question={`Revoke ${n.name}? It disconnects now and must be enrolled again with a new token.`}
                            >
                              Revoke
                            </ConfirmButton>
                          </form>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
        <LogView error={log.error} filter={filter} page={log.page} path="/laptops" source="laptop" title="History" />
      </div>
    </Shell>
  );
}
