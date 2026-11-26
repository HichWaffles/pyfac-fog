// The orchestrator's view: four tabs over one polled state (GET /api/admin/state, every 3 s).
import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "../styles.css";
import { colorOf, getJson, Notice, Shell, usePoll } from "../lib/ui";
import type { AdminState } from "../types";
import { OverviewTab } from "./Overview";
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
      {tab === "overview" && <OverviewTab s={s ?? null} at={at} refresh={refresh} selected={selected} pick={pick} />}
    </Shell>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
