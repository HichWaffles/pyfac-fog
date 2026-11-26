// What comes into the orchestrator and goes out of it, live (extractor/orchestrator/traffic.py): API calls, laptops
// enrolling and renewing their certificates, and every message of every laptop session, both ways. Metadata only:
// who, what, which task, how big, how long, how it ended. Never a CV's content.
import { useEffect, useMemo, useRef, useState } from "react";
import { dur } from "../lib/format";
import { colorOf, Empty, Panel } from "../lib/ui";
import type { TrafficEvent } from "../types";

const CHANNEL: Record<string, string> = {
  http: "API (HTTP)",
  session: "Laptop session (gRPC)",
  enroll: "Enrollment",
  renew: "Certificate renewal",
  source: "File download",
};
const MEANS: Record<string, string> = {
  Assign: "a task handed to the laptop",
  Ack: "the laptop started it",
  Result: "the laptop's answer",
  Fail: "the laptop couldn't do it",
  Cancel: "stop that task",
  Heartbeat: "I'm here: free slots, battery, load",
  Ping: "how far are you?",
  Pong: "this far",
  Hello: "a worker connects",
  Welcome: "accepted",
  Drain: "finish, take nothing new",
  "Session ended": "the worker disconnected",
  Enroll: "a new worker asks to join",
  Certificate: "its identity, signed",
  Renew: "a new certificate",
  FetchSource: "the scanned file of a task",
};

function time(at: number) {
  const d = new Date(at * 1000);
  return d.toLocaleTimeString([], { hour12: false }) + "." + String(d.getMilliseconds()).padStart(3, "0");
}
function size(b: number | null) {
  return b == null
    ? ""
    : b < 1024
      ? `${b} B`
      : b < 1024 * 1024
        ? `${(b / 1024).toFixed(1)} KB`
        : `${(b / 1024 / 1024).toFixed(1)} MB`;
}

export function RequestsTab() {
  const [events, setEvents] = useState<TrafficEvent[]>([]);
  const [live, setLive] = useState(true);
  const [routine, setRoutine] = useState(false);
  const [channel, setChannel] = useState<string>("all");
  const [peer, setPeer] = useState<string>("all");
  const [error, setError] = useState<string | null>(null);
  const seq = useRef(0);
  useEffect(() => {
    if (!live) return;
    let stop = false,
      timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const r = await fetch(`/api/admin/traffic?after=${seq.current}`, { cache: "no-store" });
        const x: { seq: number; events: TrafficEvent[]; error?: string } = await r.json();
        if (!r.ok) throw new Error(x.error || r.statusText);
        if (stop) return;
        if (x.seq < seq.current) setEvents([]); // the orchestrator restarted: its log too
        seq.current = x.seq;
        if (x.events.length) setEvents((old) => [...old, ...x.events].slice(-2000));
        setError(null);
      } catch (e) {
        if (!stop) setError((e as Error).message);
      }
      if (!stop) timer = setTimeout(load, document.hidden ? 5000 : 1500);
    };
    load();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [live]);

  const peers = useMemo(() => [...new Set(events.map((e) => e.peer))].sort(), [events]);
  const shown = useMemo(
    () =>
      events
        .filter(
          (e) =>
            (routine || !e.routine) &&
            (channel === "all" || e.channel === channel) &&
            (peer === "all" || e.peer === peer),
        )
        .slice(-400)
        .reverse(),
    [events, routine, channel, peer],
  );
  const minute = events.filter((e) => e.at > Date.now() / 1000 - 60);
  const ins = minute.filter((e) => e.dir === "in").length,
    outs = minute.length - ins;

  return (
    <Panel
      title="Requests"
      meta={
        <span>
          last minute: <b className="font-medium text-white">{ins}</b> in ·{" "}
          <b className="font-medium text-white">{outs}</b> out
        </span>
      }
    >
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <button
          className={`btn ${live ? "!border-emerald-300/40" : ""}`}
          onClick={() => setLive(!live)}
          aria-pressed={live}
        >
          <span className={`h-2 w-2 rounded-full ${live ? "breathing bg-emerald-400" : "bg-slate-500"}`} />
          {live ? "Live" : "Frozen: click to follow again"}
        </button>
        <select
          className="glass-soft h-9 rounded-lg px-2 text-sm text-blue-50"
          value={channel}
          onChange={(e) => setChannel(e.target.value)}
          aria-label="Channel"
        >
          <option value="all">Every channel</option>
          {Object.entries(CHANNEL).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
        <select
          className="glass-soft h-9 rounded-lg px-2 text-sm text-blue-50"
          value={peer}
          onChange={(e) => setPeer(e.target.value)}
          aria-label="Who"
        >
          <option value="all">Everyone</option>
          {peers.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>
        <label className="ml-1 inline-flex cursor-pointer items-center gap-2 text-sm text-blue-200/80">
          <input
            type="checkbox"
            checked={routine}
            onChange={(e) => setRoutine(e.target.checked)}
            className="accent-cyan-400"
          />
          Show the routine (heartbeats, pings, the dashboard's polling)
        </label>
      </div>
      {error && (
        <p className="mb-3 text-sm text-red-200" role="alert">
          The orchestrator doesn't answer: {error}
        </p>
      )}
      {!shown.length ? (
        <Empty>
          {events.length ? "Nothing with these filters yet." : "Nothing yet: send a CV, or connect a laptop."}
        </Empty>
      ) : (
        <div className="max-h-[70vh] overflow-auto rounded-xl border border-white/10">
          <table className="w-full text-sm">
            <thead className="sticky top-0 z-10 bg-[rgba(6,18,49,0.95)]">
              <tr>
                <th>Time</th>
                <th>Direction</th>
                <th>Channel</th>
                <th>What</th>
                <th>Result</th>
                <th className="text-right">Size</th>
                <th className="text-right">Took</th>
              </tr>
            </thead>
            <tbody className="tabular">
              {shown.map((e) => {
                const who = (
                  <span className="font-medium" style={{ color: e.channel === "http" ? undefined : colorOf(e.peer) }}>
                    {e.peer}
                  </span>
                );
                const orch = <span className="text-blue-200/70">orchestrator</span>;
                const bad = typeof e.status === "number" ? e.status >= 400 : e.what === "Fail";
                return (
                  <tr key={e.seq} className={e.routine ? "opacity-60" : ""}>
                    <td className="whitespace-nowrap font-mono text-xs text-blue-200/70">{time(e.at)}</td>
                    <td className="whitespace-nowrap">
                      <span
                        className={`mr-2 inline-block w-7 rounded text-center text-[10px] font-semibold ${e.dir === "in" ? "bg-cyan-400/15 text-cyan-200" : "bg-violet-400/15 text-violet-200"}`}
                      >
                        {e.dir === "in" ? "IN" : "OUT"}
                      </span>
                      {e.dir === "in" ? (
                        <>
                          {who} → {orch}
                        </>
                      ) : (
                        <>
                          {orch} → {who}
                        </>
                      )}
                    </td>
                    <td className="whitespace-nowrap text-blue-200/80">{CHANNEL[e.channel] || e.channel}</td>
                    <td>
                      <span className="font-medium text-blue-50">{e.what}</span>
                      {e.task && (
                        <span className="ml-2 rounded-full border border-blue-300/15 px-2 py-0.5 font-mono text-[11px] text-blue-100">
                          {e.task}
                        </span>
                      )}
                      <span className="small">{[MEANS[e.what], e.detail].filter(Boolean).join(" · ")}</span>
                    </td>
                    <td className={bad ? "text-red-300" : "text-blue-100/80"}>{e.status ?? ""}</td>
                    <td className="text-right text-blue-200/70">{size(e.bytes)}</td>
                    <td className="text-right text-blue-200/70">{e.ms != null ? dur(e.ms) : ""}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <p className="mt-3 text-xs text-blue-200/60">
        Who, what and when only: never a CV's content or a task's data. The orchestrator keeps the latest 4,000 in
        memory; a restart starts over.
      </p>
    </Panel>
  );
}
