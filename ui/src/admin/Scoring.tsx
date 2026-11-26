// How the orchestrator picks a laptop for each task (orchestrator/qos.py): who may take it at all, then a score per
// candidate, the formula written out with each factor in words, the weights by kind of step (live from the
// orchestrator), and the scheduler's latest real decision worked through.
import { useEffect, useState, type ReactNode } from "react";
import { clock, dur } from "../lib/format";
import { colorOf, Empty, getJson, Panel } from "../lib/ui";
import type { Decision, Scoring as ScoringT } from "../types";

const LETTERS = ["R", "S", "L", "A", "N", "Q", "F", "C", "D"] as const;
type Letter = (typeof LETTERS)[number];

const FACTOR: Record<Letter, { name: string; plain: string; formula: string }> = {
  R: {
    name: "Reliability",
    plain:
      "How often this laptop's tasks of this kind succeed. Old results count less: half of their weight after a day. A kind it never ran leans on its record over all kinds.",
    formula: "(successes + 3 · R_laptop) / (successes + failures + 3)",
  },
  S: {
    name: "Speed",
    plain:
      "How fast it should finish, next to the fastest candidate. Measured from its past tasks; a new laptop starts from what its hardware suggests (never above the fleet), worth 3 measured tasks.",
    formula: "d_fastest / d_this   with   d = overhead + work / throughput",
  },
  L: {
    name: "Load",
    plain: "How free it is: its own tasks running, and how busy its owner keeps it.",
    formula: "(1 − running / slots) · (1 − ½ · CPU use)",
  },
  A: {
    name: "Availability",
    plain:
      "Whether it stays reachable: heartbeats that arrived, how steadily, and how rarely it dropped off with work in hand.",
    formula: "arrived / due · (1 − jitter) · (1 − ½ · drop rate)",
  },
  N: { name: "Network", plain: "How close it is: the round trip of a ping.", formula: "1 / (1 + RTT / 100 ms)" },
  Q: {
    name: "Quality",
    plain: "How good its answers are: valid the first time, backed by the CV's own lines, agreeing with others.",
    formula: "0.4 · valid first time + 0.3 · agreement + 0.3 · backed by the CV",
  },
  F: {
    name: "Fit",
    plain: "Whether its model can be held to the answer's exact shape.",
    formula: "1, or 0.8 without structured output",
  },
  C: { name: "Cost", plain: "Spare the battery of a laptop that is unplugged.", formula: "1, or 0.5 on battery" },
  D: {
    name: "Locality",
    plain: "Kept for later (same place as the data); the same for every laptop today.",
    formula: "1",
  },
};

const CLASS: Record<string, string> = {
  document: "reading the file",
  segment: "splitting the CV",
  extract: "extracting a section",
  link: "linking skills",
  summarize: "summaries, review, cleanup, placing",
  embed: "search vectors",
  merge: "merging the profile",
};

function heat(w: number) {
  return {
    background: `rgba(56,189,248,${Math.min(0.55, w * 1.6)})`,
    color: w >= 0.2 ? "#fff" : "rgb(191 219 254 / 0.85)",
  };
}

// The seven rules a laptop must pass to be scored at all: each is one term of the eligible set in the formula.
function rules(s: ScoringT): { term: ReactNode; name: string; plain: string }[] {
  return [
    { term: <>¬paused(L)</>, name: "Not paused", plain: "by its owner (its page, or fog pause), and not stopping" },
    { term: <>free(L) &gt; 0</>, name: "A free slot", plain: "fewer tasks running than it accepts at once" },
    {
      term: <>type(t) ∈ runs(L)</>,
      name: "Runs this kind of step",
      plain:
        "with the right model build: another build of the embedding model, or an unvalidated quantisation of the LLM, rules it out of those steps",
    },
    {
      term: <>¬cooling(L, type(t))</>,
      name: "Not cooling down",
      plain: "2 failures in a row on a kind of step: none of it for 30 s, then 1, 2, 4… minutes, up to 30",
    },
    {
      term: <>L ∉ tried(t)</>,
      name: "Not tried on this task",
      plain: "a task that failed on a laptop goes to another one",
    },
    {
      term: <>CV(t) ⇒ trusted(L)</>,
      name: "Trusted, for CV text",
      plain: "only laptops from a trusted invite see a CV's content",
    },
    {
      term: <>plugged(L) ∨ battery(L) ≥ {s.min_battery} %</>,
      name: "Charged enough",
      plain: `unplugged and below ${s.min_battery} % battery: no work`,
    },
  ];
}

function Formula({ s }: { s: ScoringT }) {
  const r = rules(s);
  const n = (i: number) => <sup className="ml-0.5 text-[11px] font-medium text-cyan-300">{i + 1}</sup>;
  return (
    <div className="rounded-2xl border border-cyan-300/15 bg-black/30 px-5 py-6">
      <div className="space-y-5 text-center font-display font-light text-white">
        <div className="text-xl md:text-3xl">
          laptop(t) = <span className="text-cyan-200">argmax</span>
          <sub className="text-sm text-cyan-200/80">L ∈ E(t)</sub> score(L, t)
        </div>
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-center gap-x-1.5 gap-y-2 text-base md:text-xl">
          <span>
            E(t) = {"{"} L <span className="text-blue-200/70">|</span>
          </span>
          {r.map((x, i) => (
            <span key={i} className="inline-flex items-center gap-1.5">
              <span className="whitespace-nowrap rounded-md bg-white/[0.06] px-1.5 py-0.5">
                {x.term}
                {n(i)}
              </span>
              {i < r.length - 1 && <span className="text-cyan-200">∧</span>}
            </span>
          ))}
          <span>{"}"}</span>
        </div>
        <div className="text-xl md:text-3xl">
          score(L, t) = <span className="text-cyan-200">Σ</span>
          <sub className="text-sm text-cyan-200/80">k</sub> w<sub className="text-sm">k</sub>(kind of t) · f
          <sub className="text-sm">k</sub>(L, t)
          <span className="text-blue-200/80"> + explore + affinity − penalty</span>
        </div>
      </div>
      <p className="mx-auto mt-4 max-w-3xl text-center text-[15px] leading-relaxed text-blue-100/80">
        Only the laptops in E(t), those passing all seven rules, are scored; the highest score takes task t. If none
        passes, the task waits. The nine factors f<sub>k</sub> are each between 0 and 1, and the weights w<sub>k</sub>{" "}
        say how much each matters for this kind of step: they add up to 1.
      </p>
      <ol className="mt-5 grid gap-x-6 gap-y-2 border-t border-white/[0.07] pt-4 text-sm sm:grid-cols-2">
        {r.map((x, i) => (
          <li key={i} className="flex gap-2.5">
            <span className="w-4 shrink-0 text-right font-medium text-cyan-300">{i + 1}</span>
            <span>
              <b className="font-medium text-blue-50">{x.name}</b> <span className="text-blue-200/75">{x.plain}</span>
            </span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function Factors({ s }: { s: ScoringT }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr>
            <th className="w-10" />
            <th>Factor</th>
            <th>What it measures</th>
            <th>Formula</th>
          </tr>
        </thead>
        <tbody>
          {LETTERS.map((k) => (
            <tr key={k}>
              <td className="font-display text-xl font-light text-cyan-200">{k}</td>
              <td className="whitespace-nowrap font-medium text-blue-50">{FACTOR[k].name}</td>
              <td className="max-w-xl text-blue-100/80">{FACTOR[k].plain}</td>
              <td className="font-mono text-xs text-blue-100">{FACTOR[k].formula}</td>
            </tr>
          ))}
          <tr>
            <td className="font-display text-base text-cyan-200">+</td>
            <td className="font-medium text-blue-50">Explore</td>
            <td className="text-blue-100/80">
              A head start for laptops with little history on this kind of step, so new ones get tried.
            </td>
            <td className="font-mono text-xs text-blue-100">
              {s.explore_c} · √( ln(1 + tasks of this kind) / (1 + this laptop's) )
            </td>
          </tr>
          <tr>
            <td className="font-display text-base text-cyan-200">+</td>
            <td className="font-medium text-blue-50">Affinity</td>
            <td className="text-blue-100/80">It ran the step before this one, for the same section of the CV.</td>
            <td className="font-mono text-xs text-blue-100">+{s.affinity_bonus}</td>
          </tr>
          <tr>
            <td className="font-display text-base text-cyan-200">−</td>
            <td className="font-medium text-blue-50">Penalty</td>
            <td className="text-blue-100/80">Its last tasks of this kind failed, within the past hour.</td>
            <td className="font-mono text-xs text-blue-100">min(0.6, 0.15 · failures in a row)</td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}

/** The factors a kind of step weighs most, in words: "reliability, load and quality weigh most (0.20 each)". */
function most(w: Record<string, number>): string {
  const top = Math.max(...Object.values(w));
  const names = LETTERS.filter((k) => w[k] === top).map((k) => FACTOR[k].name.toLowerCase());
  const list = names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : names[0];
  return `${list} weigh${names.length > 1 ? "" : "s"} most (${top.toFixed(2)}${names.length > 1 ? " each" : ""})`;
}

function Weights({ s }: { s: ScoringT }) {
  const steps: Record<string, string[]> = {};
  for (const [t, c] of Object.entries(s.classes)) (steps[c] ||= []).push(t);
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr>
            <th>Kind of step</th>
            {LETTERS.map((k) => (
              <th key={k} className="text-center" title={FACTOR[k].name}>
                {k}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="tabular">
          {Object.entries(s.weights).map(([cls, w]) => (
            <tr key={cls}>
              <td>
                <span className="font-medium text-blue-50">{CLASS[cls] || cls}</span>
                <span className="small font-mono">{(steps[cls] || []).join(", ")}</span>
              </td>
              {LETTERS.map((k) => (
                <td key={k} className="text-center">
                  <span className="inline-block min-w-[3rem] rounded-md px-2 py-1" style={heat(w[k] ?? 0)}>
                    {(w[k] ?? 0).toFixed(2)}
                  </span>
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-3 text-sm text-blue-200/70">
        Read a row:{" "}
        {(["extract", "embed"] as const)
          .filter((c) => s.weights[c])
          .map((c) => `for ${CLASS[c]}, ${most(s.weights[c])}`)
          .join("; ")}
        .
      </p>
    </div>
  );
}

function Worked({ s, decisions }: { s: ScoringT; decisions: Decision[] }) {
  const d =
    [...decisions].reverse().find((x) => !x.hedge_of && x.ranked.length && x.ranked[0].R != null) ||
    [...decisions].reverse()[0];
  if (!d) return <Empty>No decision yet: send a CV, then the scheduler's latest choice is worked through here.</Empty>;
  const top = d.ranked[0];
  const cls =
    s.classes[d.type] ||
    (d.type.startsWith("extract")
      ? "extract"
      : d.type.startsWith("summarize")
        ? "summarize"
        : d.type.startsWith("embed") || d.type === "link_embed"
          ? "embed"
          : "");
  const w = s.weights[cls] || {};
  const rows = LETTERS.map((k) => ({ k, f: Number(top[k] ?? 0), w: w[k] ?? 0 })).filter((r) => r.w > 0);
  const base = rows.reduce((a, r) => a + r.f * r.w, 0);
  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_20rem]">
      <div>
        <p className="mb-3 text-[15px] text-blue-100/85">
          At {clock(d.at * 1000)}, a <b className="font-medium text-white">{d.type}</b> task ({CLASS[cls] || cls}) went
          to{" "}
          <b className="font-medium" style={{ color: colorOf(d.chosen_name) }}>
            {d.chosen_name}
          </b>
          , expected to take {dur(top.expected_ms)}:
        </p>
        <table className="w-full text-sm">
          <thead>
            <tr>
              <th>Factor</th>
              <th className="text-right">Value f</th>
              <th className="text-right">Weight w</th>
              <th className="text-right">w · f</th>
              <th className="w-1/3" />
            </tr>
          </thead>
          <tbody className="tabular">
            {rows.map((r) => (
              <tr key={r.k}>
                <td>
                  <span className="font-display text-cyan-200">{r.k}</span>{" "}
                  <span className="text-blue-100/80">{FACTOR[r.k].name}</span>
                </td>
                <td className="text-right">{r.f.toFixed(3)}</td>
                <td className="text-right">{r.w.toFixed(2)}</td>
                <td className="text-right text-white">{(r.f * r.w).toFixed(3)}</td>
                <td>
                  <div className="h-1.5 rounded-full bg-white/10">
                    <i
                      className="statbar block h-full rounded-full"
                      style={{ width: `${Math.min(100, r.f * r.w * 300)}%` }}
                    />
                  </div>
                </td>
              </tr>
            ))}
            <tr className="border-t border-white/10">
              <td className="text-blue-50">Weighted sum</td>
              <td />
              <td />
              <td className="text-right text-white">{base.toFixed(3)}</td>
              <td />
            </tr>
            <tr>
              <td className="text-blue-100/80">+ explore</td>
              <td />
              <td />
              <td className="text-right">{(top.explore ?? 0).toFixed(3)}</td>
              <td />
            </tr>
            <tr>
              <td className="text-blue-100/80">+ affinity</td>
              <td />
              <td />
              <td className="text-right">{(top.affinity ?? 0).toFixed(3)}</td>
              <td />
            </tr>
            <tr>
              <td className="text-blue-100/80">− penalty</td>
              <td />
              <td />
              <td className="text-right">{(top.penalty ?? 0).toFixed(3)}</td>
              <td />
            </tr>
            <tr className="border-t border-white/10">
              <td className="font-medium text-white">Score</td>
              <td />
              <td />
              <td className="text-right font-display text-xl text-white">{top.score.toFixed(3)}</td>
              <td />
            </tr>
          </tbody>
        </table>
      </div>
      <div>
        <h3 className="mb-2 text-base text-blue-50">Against the others</h3>
        <ol className="space-y-2">
          {d.ranked.map((r, i) => (
            <li
              key={r.node}
              className="flex items-center justify-between gap-3 rounded-xl border border-white/[0.07] bg-white/[0.025] px-3 py-2"
            >
              <span className="truncate">
                <span className="mr-2 text-blue-300/50">{i + 1}</span>
                <span style={{ color: colorOf(r.name) }}>{r.name}</span>
              </span>
              <span className="tabular font-display text-blue-50">{r.score.toFixed(3)}</span>
            </li>
          ))}
        </ol>
        {d.ranked.length < 2 && (
          <p className="mt-2 text-sm text-blue-200/70">It was the only laptop that could take it.</p>
        )}
      </div>
    </div>
  );
}

export function ScoringTab({ decisions }: { decisions: Decision[] }) {
  const [s, setS] = useState<ScoringT | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    getJson<ScoringT>("/api/admin/scoring")
      .then(setS)
      .catch((e: Error) => setError(e.message));
  }, []);
  if (error)
    return (
      <Panel title="How a laptop is chosen">
        <Empty>The orchestrator doesn't answer: {error}</Empty>
      </Panel>
    );
  if (!s)
    return (
      <Panel title="How a laptop is chosen">
        <Empty>Loading…</Empty>
      </Panel>
    );
  return (
    <div className="space-y-6">
      <Panel title="How a laptop is chosen" meta="orchestrator/qos.py">
        <Formula s={s} />
      </Panel>
      <Panel title="The factors">
        <Factors s={s} />
      </Panel>
      <Panel title="The weights, by kind of step" meta="each row adds up to 1">
        <Weights s={s} />
      </Panel>
      <Panel title="The latest decision, worked through" meta="from the scheduler, live">
        <Worked s={s} decisions={decisions} />
      </Panel>
      <Panel title="After the choice">
        <ul className="space-y-2 text-[15px] text-blue-100/85">
          <li>
            A task that runs much longer than its laptop usually takes ({s.hedge_types.join(", ")}; never before{" "}
            {s.hedge_min_s} s) gets a second copy on another laptop; the first answer wins.
          </li>
          <li>A task that fails goes to another laptop, up to {s.max_attempts} times.</li>
          <li>Every result updates the laptop's numbers: the next choice already knows how this one went.</li>
        </ul>
      </Panel>
    </div>
  );
}
