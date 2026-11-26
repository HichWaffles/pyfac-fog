import Link from "next/link";
import AutoRefresh from "@/components/AutoRefresh";
import Shell from "@/components/Shell";
import { Empty, Panel, Stat, Status } from "@/components/ui";
import { requireAdmin } from "@/lib/auth";
import { duration, label } from "@/lib/format";
import {
  overview as readOverview,
  stalled as readStalled,
  wakeExtractor,
  type Overview,
  type StalledJob,
} from "@/lib/data";

export const dynamic = "force-dynamic";

// Work is waiting when jobs are queued or running, or the submission queue holds messages.
function waiting(o: Overview): boolean {
  return (o.jobs.by_status.queued ?? 0) + (o.jobs.by_status.running ?? 0) + (o.inbox.queued ?? 0) > 0;
}

function problems(o: Overview): string[] {
  const out: string[] = [];
  // Asleep is normal when there is nothing to do; asleep with work waiting for over 5 minutes means it did not wake.
  if (o.extractor.state !== "awake" && waiting(o) && (o.extractor.recorded_s ?? Infinity) > 300) {
    out.push(
      "CVs are waiting but the extractor has not reported for over 5 minutes: it may not be starting (check its logs).",
    );
  }
  if (o.extractor.state === "awake") {
    // A check still starting (ClamAV loads its signatures for ~15 s after each wake) is not a problem.
    out.push(
      ...Object.entries(o.health)
        .filter(([, c]) => !c.ok && !c.starting)
        .map(([name, c]) => `${label(name)}: ${c.detail ?? "not OK"}`),
    );
  }
  if (o.extractor.workers_available === false)
    out.push("No worker can run tasks (fog mode with no laptop connected): deadlines are paused.");
  if ((o.jobs.by_status.stalled ?? 0) > 0) out.push(`${o.jobs.by_status.stalled} stalled job(s) wait for a person.`);
  if ((o.inbox.poison ?? 0) > 0) out.push(`${o.inbox.poison} unreadable submission(s) in the poison queue.`);
  if (o.webhooks.pending > 0 && (o.webhooks.oldest_s ?? 0) > 600)
    out.push("Status webhooks to the site are backing up.");
  return out;
}

export default async function Home() {
  const email = await requireAdmin();
  let overview: Overview | null = null;
  let stalled: StalledJob[] = [];
  let error: string | null = null;
  try {
    [overview, stalled] = await Promise.all([readOverview(), readStalled()]);
  } catch (e) {
    error = (e as Error).message;
  }

  if (!overview) {
    // First visit after deploying: the extractor sets the admin login's password when it first starts.
    const firstStart = (error ?? "").includes("password authentication failed");
    if (firstStart) await wakeExtractor();
    return (
      <Shell current="/" email={email}>
        <Panel title={firstStart ? "Setting up the admin login" : "The database is not answering"}>
          <p className="text-blue-100/80">
            {firstStart
              ? "The extractor has not started yet since it was deployed; it sets this app's database login when it does. It is starting now: reload in a minute."
              : error}
          </p>
          <p className="mt-2 text-sm text-[var(--muted)]">CVs keep waiting in the queue; nothing is lost meanwhile.</p>
        </Panel>
      </Shell>
    );
  }

  const o = overview;
  const issues = problems(o);
  const jobs = o.jobs.by_status;
  const connected = o.nodes.filter((n) => n.connected).length;
  const tasks = [...new Set(o.tasks.map((t) => t.type))];

  return (
    <Shell current="/" email={email}>
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-3xl font-light text-blue-50">
          <span className="inline-flex items-center gap-3">
            <Status tone={issues.length ? "warn" : "ok"} />
            {issues.length
              ? `${issues.length} thing${issues.length > 1 ? "s" : ""} need attention`
              : "Everything is working"}
          </span>
        </h1>
        <div className="text-sm text-[var(--muted)]">
          <AutoRefresh generatedAt={o.generated_at} />
          {o.extractor.mode ? ` · ${o.extractor.mode} mode · ${o.extractor.pipeline_version}` : ""}
        </div>
      </div>

      {issues.length > 0 && (
        <ul className="mb-6 space-y-1 rounded-xl border border-amber-300/20 bg-amber-300/5 px-5 py-3 text-sm text-amber-100">
          {issues.map((i) => (
            <li key={i}>{i}</li>
          ))}
        </ul>
      )}

      <div className="grid grid-cols-2 gap-6 rounded-2xl px-1 py-2 sm:grid-cols-3 lg:grid-cols-5">
        <Stat value={jobs.queued ?? 0} label={`Queued · oldest ${duration(o.jobs.oldest_queued_s)}`} />
        <Stat value={jobs.running ?? 0} label={`Running · oldest ${duration(o.jobs.oldest_running_s)}`} />
        <Stat
          value={jobs.stalled ?? 0}
          label="Stalled (need a person)"
          tone={(jobs.stalled ?? 0) > 0 ? "warn" : undefined}
        />
        <Stat
          value={o.jobs.last_24h.completed}
          label={`Done in 24 h · median ${o.jobs.last_24h.median_minutes ?? "—"} min`}
        />
        <Stat value={o.jobs.last_24h.failed} label="Failed in 24 h" />
      </div>

      <div className="mt-8 grid gap-6 lg:grid-cols-2">
        <Panel
          title="Health"
          meta={
            o.extractor.state === "never reported"
              ? "the extractor has not reported yet"
              : o.extractor.state === "awake"
                ? `extractor awake · checked ${duration(o.extractor.recorded_s)} ago`
                : `extractor asleep · its last check, ${duration(o.extractor.recorded_s)} ago`
          }
        >
          <ul className="divide-y divide-white/5">
            {Object.entries(o.health).map(([name, c]) => (
              <li key={name} className="flex items-start justify-between gap-4 py-2.5">
                <div className="flex min-w-0 items-start gap-3">
                  <span className="mt-1.5">
                    <Status tone={o.extractor.state !== "awake" ? "idle" : c.ok ? "ok" : c.starting ? "warn" : "bad"} />
                  </span>
                  <div className="min-w-0">
                    <div className="text-blue-50">{label(name)}</div>
                    <div className="truncate text-sm text-[var(--muted)]">
                      {[
                        c.model,
                        c.backend,
                        c.revision != null ? `revision ${c.revision}` : null,
                        c.ok ? null : c.detail,
                      ]
                        .filter(Boolean)
                        .join(" · ") || (c.ok ? "OK" : "not OK")}
                    </div>
                  </div>
                </div>
                {c.ms != null && <span className="tabular shrink-0 text-sm text-[var(--muted)]">{c.ms} ms</span>}
              </li>
            ))}
          </ul>
        </Panel>

        <Panel
          title="Work in progress"
          meta={
            [
              o.jobs.relinks_active ? `${o.jobs.relinks_active} relink job(s) active` : "",
              o.jobs.offers_active ? `${o.jobs.offers_active} offer document(s) being read` : "",
            ]
              .filter(Boolean)
              .join(" · ") || undefined
          }
        >
          {tasks.length === 0 ? (
            <Empty>No task is waiting or running.</Empty>
          ) : (
            <table className="w-full text-sm">
              <thead className="text-left text-[var(--muted)]">
                <tr>
                  <th className="py-1.5 font-normal">Task</th>
                  <th className="font-normal">Waiting</th>
                  <th className="font-normal">Running</th>
                  <th className="font-normal">Oldest</th>
                </tr>
              </thead>
              <tbody className="tabular divide-y divide-white/5">
                {tasks.map((type) => {
                  const rows = o.tasks.filter((t) => t.type === type);
                  const count = (s: string[]) =>
                    rows.filter((r) => s.includes(r.status)).reduce((a, r) => a + r.count, 0);
                  const oldest = Math.max(...rows.map((r) => r.oldest_s ?? 0));
                  return (
                    <tr key={type}>
                      <td className="py-2 text-blue-50">{label(type)}</td>
                      <td>{count(["pending", "ready"])}</td>
                      <td>{count(["leased", "running"])}</td>
                      <td>{duration(oldest)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </Panel>

        <Panel title="Intake">
          <dl className="grid grid-cols-3 gap-4">
            <Stat
              value={o.inbox.queued ?? "—"}
              label={o.inbox.queued == null ? "Submission queue (not readable here)" : "In the submission queue"}
            />
            <Stat
              value={o.inbox.poison ?? "—"}
              label="Unreadable (poison)"
              tone={(o.inbox.poison ?? 0) > 0 ? "warn" : undefined}
            />
            <Stat value={o.webhooks.pending} label={`Webhooks to send · oldest ${duration(o.webhooks.oldest_s)}`} />
          </dl>
        </Panel>

        <Panel
          title="Laptops"
          meta={
            <Link href="/laptops" className="underline decoration-blue-300/40 underline-offset-4 hover:text-blue-50">
              Manage
            </Link>
          }
        >
          {o.nodes.length === 0 ? (
            <Empty>
              No laptop enrolled{o.extractor.mode === "single" ? " (single mode: the extractor runs every task)" : ""}.
            </Empty>
          ) : (
            <p className="text-blue-100/80">
              <span className="tabular text-2xl font-light text-blue-50">{connected}</span> of {o.nodes.length}{" "}
              connected
            </p>
          )}
        </Panel>

        <Panel title="Failures in the last 7 days" meta="by cause">
          {o.jobs.failures_7d.length === 0 ? (
            <Empty>None.</Empty>
          ) : (
            <ul className="divide-y divide-white/5 text-sm">
              {o.jobs.failures_7d.map((f) => (
                <li key={f.code} className="flex items-center justify-between py-2">
                  <span className="text-blue-50">{f.code}</span>
                  <span className="flex items-center gap-3 text-[var(--muted)]">
                    {f.student ? "the document (student told)" : "ours (retried)"}
                    <span className="tabular w-8 text-right text-blue-50">{f.n}</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Panel>

        <Panel title="Stalled jobs" meta="parked after repeated failures on our side">
          {stalled.length === 0 ? (
            <Empty>None. A stalled job resumes with POST /admin/jobs/&lt;id&gt;/retry once its cause is fixed.</Empty>
          ) : (
            <table className="w-full text-sm">
              <thead className="text-left text-[var(--muted)]">
                <tr>
                  <th className="py-1.5 font-normal">Job</th>
                  <th className="font-normal">Phase</th>
                  <th className="font-normal">Cause</th>
                  <th className="font-normal">Retries</th>
                </tr>
              </thead>
              <tbody className="tabular divide-y divide-white/5">
                {stalled.map((j) => (
                  <tr key={j.id}>
                    <td className="py-2 font-mono text-blue-50" title={j.id}>
                      {j.id.slice(0, 8)}
                    </td>
                    <td>{j.phase ?? "—"}</td>
                    <td>{j.error_code ?? "—"}</td>
                    <td>{j.system_retries}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Panel>
      </div>
    </Shell>
  );
}
