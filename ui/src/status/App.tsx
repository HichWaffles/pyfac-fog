// The laptop's own page: what each of its workers is doing, and one Pause / Resume for all of them. Served by each
// worker (127.0.0.1:7801, 7802) and by the laptop's status-ui container (127.0.0.1:7800); it reads every worker's
// /status on this laptop (the workers allow localhost pages to, see pyfac_fog/control.py).
import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import "../styles.css";
import { releaseText, secs, taskLabel, versionText } from "../lib/format";
import { Empty, Panel, Shell, Stat, Status, Title, type Tone } from "../lib/ui";
import type { WorkerStatus } from "../types";

const ROLE: Record<string, string> = { llm: "CV reader", embed: "Search vectors" };
interface Worker {
  port: number;
  ok: boolean;
  data?: WorkerStatus;
}

function describe(w: Worker): [Tone, string, string] {
  if (!w.ok || !w.data) return ["bad", "Not running", "Start it with: fog start"];
  const s = w.data,
    run = s.running;
  if (s.state === "refused")
    return [
      "bad",
      "The orchestrator refused this worker",
      `Its invite was already used, or it was revoked. Ask the host for a new invite, then run fog leave and join again. ${s.last_error || ""}`,
    ];
  if (s.state === "expired")
    return [
      "bad",
      "This laptop's certificate expired",
      s.last_error ||
        "It was offline more than a day. Ask the host for a new invite, then run fog leave and join again.",
    ];
  if (s.state === "stopping") return ["warn", "Stopping", ""];
  if (s.state === "pulling_models")
    return ["warn", "Downloading the model", "First start only; this takes a few minutes."];
  if (s.state === "enrolling" || s.state === "starting") return ["warn", "Joining the fleet", ""];
  if (s.state === "connecting" || s.state === "reconnecting")
    return [
      "bad",
      "Can't reach the orchestrator, retrying",
      `${s.orchestrator || ""}${s.last_error ? " · " + s.last_error : ""}`,
    ];
  if (s.paused) {
    const who = s.paused_by === "orchestrator" ? "Paused by the host" : "Paused";
    return [
      "warn",
      run.length ? `${who}, finishing ${run.length} task${run.length > 1 ? "s" : ""}` : who,
      s.paused_by === "orchestrator"
        ? "It resumes when the host lets it, or when you press Resume."
        : "It takes no new work until you resume.",
    ];
  }
  const b = s.battery;
  if (b && !b.charging && b.level < s.min_battery)
    return [
      "warn",
      "Connected, but on low battery",
      `At ${b.level} % and unplugged, the fleet sends it no work (below ${s.min_battery} %). Plug it in.`,
    ];
  if (run.length)
    return ["run", "Working: " + run.map((r) => `${taskLabel(r.type)} (${secs(r.seconds)})`).join(", "), ""];
  return ["ok", "Connected, waiting for work", ""];
}

function App() {
  const host = location.hostname;
  const own = Number(location.port) || 7801;
  // The status-ui container (7800) has no worker of its own: it looks at the usual worker ports.
  const ports = useRef<number[]>(own === 7801 || own === 7802 ? [own] : [7801, 7802]);
  const [workers, setWorkers] = useState<Worker[]>([]);
  const [busy, setBusy] = useState(false);

  async function load() {
    const ws = await Promise.all(
      ports.current.map(async (port): Promise<Worker> => {
        try {
          const r = await fetch(`http://${host}:${port}/status`, { cache: "no-store" });
          return { port, ok: r.ok, data: await r.json() };
        } catch {
          return { port, ok: false };
        }
      }),
    );
    const peers = ws.find((w) => w.ok && w.data?.peers?.length)?.data?.peers;
    if (peers && peers.join() !== ports.current.join()) {
      ports.current = peers;
      return load();
    }
    setWorkers(ws);
  }
  useEffect(() => {
    load();
    const id = setInterval(() => {
      if (!document.hidden) load();
    }, 2000);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const live = workers.filter((w) => w.ok && w.data);
  const paused = live.length > 0 && live.every((w) => w.data!.paused);
  const working = live.some((w) => w.data!.running.length && !w.data!.paused);
  const name = live[0]?.data?.name.replace(/-(llm|embed)$/, "") || "This laptop";
  const done = live.reduce((a, w) => a + (w.data!.done || 0), 0),
    failed = live.reduce((a, w) => a + (w.data!.failed || 0), 0);
  async function toggle() {
    setBusy(true);
    await Promise.all(
      live.map((w) =>
        fetch(`http://${host}:${w.port}/${paused ? "resume" : "pause"}`, {
          method: "POST",
          headers: { "X-Fog": "1" },
        }).catch(() => null),
      ),
    );
    await load();
    setBusy(false);
  }
  const v = live[0]?.data;

  return (
    <Shell area="This laptop">
      <Title
        meta={
          !workers.length
            ? "looking for this laptop's workers"
            : !live.length
              ? "no worker is running"
              : paused
                ? "paused · no new work"
                : working
                  ? "helping read CVs"
                  : "in the fleet · waiting for work"
        }
        aside={
          <button
            className={paused ? "btn-primary" : "btn"}
            disabled={!live.length || busy || live.some((w) => w.data!.state === "stopping")}
            onClick={toggle}
          >
            {paused ? "Resume" : "Pause"}
          </button>
        }
      >
        {name}
      </Title>
      {live.length > 0 && (
        <div className="mb-10 grid grid-cols-2 gap-6 px-1 sm:grid-cols-4">
          <Stat
            value={live.length}
            label={live.length > 1 ? "Workers" : "Worker"}
            tone={paused ? "warn" : working ? "run" : "ok"}
          />
          <Stat value={live.reduce((a, w) => a + w.data!.running.length, 0)} label="Running now" />
          <Stat value={done} label="Tasks done" />
          <Stat value={failed} label="Failed" tone={failed ? "warn" : undefined} />
        </div>
      )}
      <div className="grid gap-6 md:grid-cols-2">
        {!workers.length && (
          <Panel>
            <Empty>Looking for workers…</Empty>
          </Panel>
        )}
        {workers.map((w) => {
          const [tone, head, detail] = describe(w);
          const s = w.data;
          const model = s
            ? (s.model || s.embed_model || "") +
              (s.build?.quantization && !(s.model || "").toLowerCase().includes(s.build.quantization.toLowerCase())
                ? " " + s.build.quantization
                : "")
            : "";
          return (
            <Panel
              key={w.port}
              title={ROLE[s?.role || ""] || "Worker"}
              meta={
                <span className="font-mono text-xs">
                  {model}
                  {model ? " · " : ""}port {w.port}
                </span>
              }
            >
              <div className="flex items-start gap-3 text-lg font-light text-white">
                <span className="mt-2">
                  <Status tone={tone} />
                </span>
                <span className={tone === "run" ? "" : ""}>{head}</span>
              </div>
              {detail && <p className="ml-[22px] mt-1 text-sm text-blue-200/70">{detail}</p>}
              {s && (
                <dl className="mt-5 flex flex-wrap gap-x-6 gap-y-2 border-t border-blue-300/10 pt-4 text-sm">
                  {[
                    ["Done", s.done],
                    ["Failed", s.failed],
                    s.connected_seconds != null && ["Connected for", secs(s.connected_seconds)],
                    s.battery && [
                      "Battery",
                      `${Math.round(s.battery.level)} %${s.battery.charging ? ", charging" : ""}`,
                    ],
                    s.cert_expires_in_h != null && [
                      "Certificate renews in",
                      secs(Math.round(s.cert_expires_in_h * 3600)),
                    ],
                    ["Release", releaseText(s.release)],
                    ["Worker", versionText(s.worker_version)],
                  ]
                    .filter(Boolean)
                    .map((f) => {
                      const [k, val] = f as [string, string | number];
                      return (
                        <div key={k}>
                          <dt className="inline text-blue-200/65">{k} </dt>
                          <dd className="tabular inline font-medium text-white">{val}</dd>
                        </div>
                      );
                    })}
                </dl>
              )}
              {s?.recent && s.recent.length > 0 && (
                <details className="mt-4">
                  <summary>{s.recent.length > 1 ? `Last ${s.recent.length} tasks` : "Last task"}</summary>
                  <table className="mt-2 w-full text-sm">
                    <tbody className="tabular">
                      {s.recent.map((r, i) => (
                        <tr key={i}>
                          <td className="text-blue-50">{taskLabel(r.type)}</td>
                          <td
                            className={
                              r.outcome === "failed"
                                ? "text-red-200"
                                : r.outcome === "handed back"
                                  ? "text-amber-200"
                                  : "text-blue-200/70"
                            }
                          >
                            {r.outcome}
                          </td>
                          <td className="text-right text-blue-200/70">{secs(r.seconds)}</td>
                          <td className="text-right text-blue-200/55">{secs(r.ago_seconds)} ago</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </details>
              )}
            </Panel>
          );
        })}
      </div>
      {v && (
        <footer className="mt-10 text-sm text-blue-200/55">
          Orchestrator {v.orchestrator} · agent {v.agent_version} · fog {v.fog_version}
        </footer>
      )}
    </Shell>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
