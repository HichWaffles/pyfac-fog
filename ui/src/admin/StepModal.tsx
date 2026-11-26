// One step of a job, opened from the job graph or the timeline: what the step does in a sentence, where it ran, and
// what it was given and gave back, side by side. Each side reads like the thing it is (CV text as numbered lines, a
// vector as a strip of numbers, a record as labelled fields), with the exact JSON a click away.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { clock, dur, taskLabel, ts } from "../lib/format";
import { colorOf, Pill } from "../lib/ui";
import type { Graph, Task } from "../types";
import { lastAttempt } from "./flow";

type Payload = {
  id: string;
  type: string;
  kind: string;
  status: string;
  kept: boolean;
  input: unknown;
  output: unknown;
};

const WHAT: Record<string, string> = {
  scan: "Checks the uploaded file for viruses (ClamAV) before anything opens it.",
  ingest:
    "Turns the file into numbered lines of text (reading scanned pages with OCR) and proposes where each section of the CV starts and ends.",
  segment: "Asks the model where each section of the CV begins and ends, because the first split didn't check out.",
  one_shot: "Reads the whole CV in a single model call: the fallback when splitting it into sections fails.",
  "extract.batch": "Reads several small sections together in one model call and fills in their fields.",
  "embed.segment":
    "Turns one entry of the CV into a vector, a list of numbers, so a search can find it by meaning rather than by exact words.",
  merge: "Puts every section's results together into one profile, and lists the skills that still need linking.",
  link_prepare:
    "Matches each skill to the ESCO skills catalogue by its exact name. Skills without an exact match go on to the search.",
  link_embed: "Turns each skill without an exact match into a vector, to search ESCO by meaning.",
  link_retrieve: "Finds the ESCO skills closest in meaning to each of those vectors: the candidates.",
  link_skills:
    "The model reads each skill in its CV context and picks the right ESCO skill among the candidates, or none.",
  finalize_skills: "Settles every skill: which ESCO skill it is, for how many years and how recently the CV shows it.",
  place: "Places each skill under the jobs and projects where the CV shows it was used.",
  review: "A second model call checks the profile against the CV and lists anything missing or invented.",
  "embed.profile":
    "Turns the summaries, the skills and the entries into vectors, so recruiters' searches can find this profile.",
  cleanup: "Tidies the contact details and the school's name, checked against what the CV actually says.",
  persist: "Saves the final profile and its vectors, and tells the site the CV is ready.",
};

const TITLE: Record<string, string> = {
  scan: "checking the file for viruses",
  link_prepare: "matching skills by their exact name",
  link_retrieve: "finding ESCO candidates",
  finalize_skills: "settling the skills",
  persist: "saving the profile",
  "embed.segment": "making a search vector for one entry",
  "embed.profile": "making the profile's search vectors",
  "extract.batch": "extracting several small sections",
};

export function whatItDoes(type: string): string {
  if (WHAT[type]) return WHAT[type];
  if (type.startsWith("extract."))
    return `Reads one section of the CV (${type.slice(8).replace(/_/g, " ")}) with the model and fills in its fields: names, dates, places, the skills it mentions and the line each comes from.`;
  if (type.startsWith("summarize."))
    return `Writes the ${type.slice(10).replace(/_/g, " ")} summary from the profile, in a few plain sentences.`;
  if (type.startsWith("embed."))
    return "Turns text into vectors, lists of numbers, so a search can find it by meaning.";
  return "A step of the pipeline.";
}

// ── reading a value ─────────────────────────────────────────────────────────────────────────────────────────────
const NUMBERED = /^L\d{2,4}: /m;
const human = (k: string) =>
  k
    .replace(/_/g, " ")
    .replace(/\bid\b/g, "id")
    .replace(/^./, (c) => c.toUpperCase());
const isBlock = (v: unknown): boolean =>
  (typeof v === "string" && (v.length > 160 || (NUMBERED.test(v) && v.includes("\n")))) ||
  (Array.isArray(v) && v.some((x) => x !== null && typeof x === "object")) ||
  (v !== null && typeof v === "object" && !Array.isArray(v) && Object.keys(v as object).length > 0);
const isVector = (v: unknown): v is number[] =>
  Array.isArray(v) && v.length >= 16 && v.every((x) => typeof x === "number");

function CvText({ text }: { text: string }) {
  const lines = text.split("\n");
  const [all, setAll] = useState(lines.length <= 80);
  const shown = all ? lines : lines.slice(0, 60);
  return (
    <div className="overflow-hidden rounded-lg border border-white/10 bg-black/30">
      <div className="border-b border-white/5 px-3 py-1.5 text-[11px] uppercase tracking-[0.18em] text-cyan-300/70">
        CV text · {lines.length} lines
      </div>
      <ol className="max-h-[22rem] overflow-auto py-1 font-mono text-[12px] leading-5">
        {shown.map((line, i) => {
          const m = line.match(/^(L\d+): ?(.*)$/);
          return (
            <li key={i} className="flex gap-3 px-3 hover:bg-white/[0.03]">
              <span className="w-10 shrink-0 select-none text-right text-blue-300/40">{m ? m[1] : ""}</span>
              <span className="whitespace-pre-wrap break-words text-blue-50/90">{m ? m[2] : line}</span>
            </li>
          );
        })}
      </ol>
      {!all && (
        <button
          className="w-full border-t border-white/5 py-1.5 text-xs text-cyan-200/80 hover:bg-white/5"
          onClick={() => setAll(true)}
        >
          Show all {lines.length} lines
        </button>
      )}
    </div>
  );
}

function VectorStrip({ v }: { v: number[] }) {
  const max = Math.max(...v.map(Math.abs)) || 1;
  const shown = v.slice(0, 96);
  return (
    <div className="rounded-lg border border-white/10 bg-black/30 px-3 py-2">
      <div className="mb-1.5 text-xs text-blue-200/80">
        A vector of <b className="font-medium text-white">{v.length} numbers</b>: its meaning, as a point in space
      </div>
      <div className="flex h-8 items-center gap-px" aria-hidden>
        {shown.map((x, i) => (
          <i
            key={i}
            className="block w-[3px] rounded-sm"
            style={{
              height: `${Math.max(6, (Math.abs(x) / max) * 100)}%`,
              background: x >= 0 ? "rgba(125,211,252,0.85)" : "rgba(244,114,182,0.75)",
            }}
          />
        ))}
      </div>
      <div className="mt-1 font-mono text-[11px] text-blue-300/60">
        [
        {v
          .slice(0, 4)
          .map((x) => x.toFixed(3))
          .join(", ")}
        , …]
      </div>
    </div>
  );
}

function LongText({ text }: { text: string }) {
  const [all, setAll] = useState(text.length <= 600);
  return (
    <div>
      <p className="whitespace-pre-wrap break-words text-blue-50/90">{all ? text : text.slice(0, 500) + "…"}</p>
      {!all && (
        <button className="mt-1 text-xs text-cyan-200/80 hover:underline" onClick={() => setAll(true)}>
          Show all ({text.length} characters)
        </button>
      )}
    </div>
  );
}

// What an item of a list is called, to head it: a skill's name, a job's title, an entry's school, …
const NAMING = [
  "name",
  "title",
  "surface_form",
  "concept",
  "label",
  "degree",
  "company",
  "institution",
  "matter",
  "kind",
  "id",
  "key",
  "segment_id",
];
function headline(x: unknown): string | null {
  if (!x || typeof x !== "object" || Array.isArray(x)) return null;
  const o = x as Record<string, unknown>;
  const parts = NAMING.map((k) => o[k]).filter((v) => typeof v === "string" && v.trim()) as string[];
  return parts.length ? parts.slice(0, 2).join(" · ") : null;
}

function ListOf({ items, depth }: { items: unknown[]; depth: number }) {
  const [all, setAll] = useState(items.length <= 8);
  const shown = all ? items : items.slice(0, 6);
  const simple = items.every((x) => x === null || ["string", "number", "boolean"].includes(typeof x));
  if (simple && items.every((x) => typeof x !== "string" || (x as string).length < 60)) {
    return (
      <div className="flex flex-wrap gap-1.5">
        {shown.map((x, i) => (
          <span
            key={i}
            className="rounded-full border border-blue-300/15 bg-white/[0.04] px-2 py-0.5 text-xs text-blue-50/90"
          >
            {String(x)}
          </span>
        ))}
        {!all && (
          <button className="text-xs text-cyan-200/80 hover:underline" onClick={() => setAll(true)}>
            +{items.length - shown.length} more
          </button>
        )}
      </div>
    );
  }
  return (
    <ol className="space-y-2">
      {shown.map((x, i) => (
        <li key={i} className="rounded-lg border border-white/[0.07] bg-white/[0.025] px-3 py-2">
          <div className="mb-1 flex items-baseline gap-2">
            <span className="text-[10px] uppercase tracking-[0.18em] text-blue-300/50">
              {i + 1} of {items.length}
            </span>
            {headline(x) && <span className="truncate text-sm font-medium text-blue-50">{headline(x)}</span>}
          </div>
          <Readable v={x} depth={depth + 1} />
        </li>
      ))}
      {!all && (
        <li>
          <button className="text-xs text-cyan-200/80 hover:underline" onClick={() => setAll(true)}>
            Show the other {items.length - shown.length}
          </button>
        </li>
      )}
    </ol>
  );
}

/** A value as someone reads it, not as a machine stores it. */
export function Readable({ v, depth = 0 }: { v: unknown; depth?: number }): ReactNode {
  if (v === null || v === undefined || v === "") return <span className="text-muted">nothing</span>;
  if (typeof v === "boolean") return <span className="text-blue-50">{v ? "yes" : "no"}</span>;
  if (typeof v === "number")
    return <span className="tabular text-blue-50">{Number.isInteger(v) ? v : v.toFixed(3)}</span>;
  if (typeof v === "string") {
    if (NUMBERED.test(v) && v.includes("\n")) return <CvText text={v} />;
    return v.length > 160 ? <LongText text={v} /> : <span className="break-words text-blue-50/90">{v}</span>;
  }
  if (isVector(v)) return <VectorStrip v={v} />;
  if (Array.isArray(v)) return v.length ? <ListOf items={v} depth={depth} /> : <span className="text-muted">none</span>;
  const entries = Object.entries(v as Record<string, unknown>).filter(
    ([, x]) => !(Array.isArray(x) && x.length === 0) && x !== null && x !== "",
  );
  if (!entries.length) return <span className="text-muted">nothing</span>;
  // Short values sit beside their label; big ones (CV text, records, lists of records) get the full width under it.
  const rows = (
    <dl className="grid grid-cols-[minmax(6rem,max-content)_1fr] gap-x-4 gap-y-2 text-sm">
      {entries.map(([k, x]) =>
        isBlock(x) ? (
          <div key={k} className="col-span-2 mt-1">
            <dt className="mb-1.5 text-[11px] uppercase tracking-[0.16em] text-blue-200/60">{human(k)}</dt>
            <dd className="min-w-0 border-l border-white/[0.08] pl-3">
              <Readable v={x} depth={depth + 1} />
            </dd>
          </div>
        ) : (
          <div key={k} className="contents">
            <dt className="pt-0.5 text-blue-200/60">{human(k)}</dt>
            <dd className="min-w-0">
              <Readable v={x} depth={depth + 1} />
            </dd>
          </div>
        ),
      )}
    </dl>
  );
  if (depth >= 5)
    return (
      <details>
        <summary className="cursor-pointer text-xs text-cyan-200/80">Details ({entries.length} fields)</summary>
        <div className="mt-2">{rows}</div>
      </details>
    );
  return rows;
}

function Side({ title, value, empty }: { title: string; value: unknown; empty: ReactNode }) {
  const [raw, setRaw] = useState(false);
  const has =
    value !== null &&
    value !== undefined &&
    !(typeof value === "object" && !Array.isArray(value) && !Object.keys(value as object).length);
  return (
    <section className="flex min-h-0 min-w-0 flex-col rounded-2xl border border-white/10 bg-black/20">
      <header className="flex items-center justify-between gap-3 border-b border-white/[0.07] px-4 py-2.5">
        <h3 className="text-lg text-blue-50">{title}</h3>
        {has && (
          <div
            className="inline-flex rounded-lg border border-white/10 p-0.5 text-xs"
            role="group"
            aria-label={`${title}: how to show it`}
          >
            {(["Readable", "JSON"] as const).map((m) => (
              <button
                key={m}
                className={`rounded-md px-2.5 py-1 ${(m === "JSON") === raw ? "bg-white/10 text-white" : "text-blue-200/70 hover:text-white"}`}
                aria-pressed={(m === "JSON") === raw}
                onClick={() => setRaw(m === "JSON")}
              >
                {m}
              </button>
            ))}
          </div>
        )}
      </header>
      <div className="min-h-0 flex-1 overflow-auto p-4">
        {!has ? (
          <p className="text-sm text-muted">{empty}</p>
        ) : raw ? (
          <pre className="whitespace-pre-wrap break-all font-mono text-[11.5px] leading-5 text-blue-100/90">
            {JSON.stringify(value, null, 2)}
          </pre>
        ) : (
          <Readable v={value} />
        )}
      </div>
    </section>
  );
}

export function StepModal({
  task,
  graph,
  onClose,
  onPick,
}: {
  task: Task;
  graph: Graph;
  onClose: () => void;
  onPick: (id: string) => void;
}) {
  const [p, setP] = useState<Payload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const close = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    let stop = false;
    setP(null);
    setError(null);
    fetch(`/api/admin/tasks/${encodeURIComponent(task.id)}/payload`, { cache: "no-store" })
      .then(async (r) => {
        if (!r.ok) throw new Error((await r.json()).error || r.statusText);
        return r.json();
      })
      .then((x: Payload) => {
        if (!stop) setP(x);
      })
      .catch((e: Error) => {
        if (!stop) setError(e.message);
      });
    return () => {
      stop = true;
    };
  }, [task.id, task.status]);
  // Once per opening: the graph re-renders every 2 s while the job runs, and that mustn't move the focus again.
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    close.current?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeRef.current();
    };
    document.addEventListener("keydown", key);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", key);
      document.body.style.overflow = overflow;
      prev?.focus?.();
    };
  }, []);

  const a = lastAttempt(task);
  const who = a?.laptop || null;
  const onHost = task.kind === "internal";
  // What this step reads: the steps it depends on, else the wave of steps just before it (the pipeline starts each
  // wave when the previous one is done).
  const explicit = task.depends_on.map((d) => graph.tasks.find((t) => t.id === d)).filter(Boolean) as Task[];
  const earlier = graph.tasks.filter((t) => (ts(t.created_at) || 0) < (ts(task.created_at) || 0));
  const lastWave = Math.max(0, ...earlier.map((t) => ts(t.created_at) || 0));
  const before = explicit.length ? explicit : earlier.filter((t) => (ts(t.created_at) || 0) === lastWave);
  const said = TITLE[task.type] || taskLabel(task.type);
  const title =
    said.charAt(0).toUpperCase() +
    said.slice(1) +
    (task.segment_id ? ` · ${task.segment_id.replace("seg_", "section ")}` : "");
  const inputEmpty = onHost ? (
    <>
      The host ran this step itself. It doesn't receive an input: it reads what the earlier steps saved
      {before.length ? ":" : "."}
      {before.length > 0 && (
        <span className="mt-2 flex flex-wrap gap-1.5">
          {before.map((b) => (
            <button key={b.id} className="btn !h-7 !px-2.5 !text-xs" onClick={() => onPick(b.id)}>
              {b.type}
            </button>
          ))}
        </span>
      )}
    </>
  ) : task.status === "pending" ? (
    "Not given yet: this step waits for the one before it."
  ) : (
    "Nothing kept (the raw data of a CV is purged after 30 days)."
  );
  const outputEmpty = ["pending", "ready", "leased", "running"].includes(task.status)
    ? "Not finished yet."
    : task.status === "dead"
      ? `No result: the step failed${task.last_error ? ` (${task.last_error})` : ""}.`
      : "Nothing kept.";

  // On <body>: inside a panel, its glass blur (backdrop-filter) would confine a fixed window to the panel.
  return createPortal(
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-[rgba(2,4,10,0.72)] p-3 backdrop-blur-sm sm:p-6"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="step-title"
        onClick={(e) => e.stopPropagation()}
        className="glass glass-card flex h-[min(92vh,64rem)] w-full max-w-7xl flex-col overflow-hidden rounded-3xl"
      >
        <header className="flex items-start justify-between gap-4 border-b border-white/[0.07] px-6 py-5">
          <div className="min-w-0">
            <div className="text-[11px] uppercase tracking-[0.22em] text-cyan-300/80">
              {task.phase} · {onHost ? "on the host" : "on a laptop"}
            </div>
            <h2 id="step-title" className="mt-1 flex flex-wrap items-baseline gap-x-3 text-2xl text-white md:text-3xl">
              {title}
              <span className="font-mono text-sm text-blue-300/60">{task.type}</span>
            </h2>
            <p className="mt-2 max-w-3xl text-[15px] leading-relaxed text-blue-100/85">{whatItDoes(task.type)}</p>
            <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1.5 text-sm text-blue-200/80">
              <Pill status={task.status} />
              {who && (
                <span className="inline-flex items-center gap-2">
                  <i className="h-2.5 w-2.5 rounded-sm" style={{ background: colorOf(who) }} />
                  ran on <b className="font-medium text-white">{who}</b>
                </span>
              )}
              {a?.duration_ms != null && (
                <span>
                  took <b className="font-medium text-white">{dur(a.duration_ms)}</b>
                </span>
              )}
              {a?.model && <span className="font-mono text-xs">{a.model}</span>}
              {a?.input_tokens != null && (
                <span className="tabular">
                  {a.input_tokens} tokens in · {a.output_tokens ?? "-"} out
                </span>
              )}
              {task.attempts.length > 1 && <span className="text-amber-200">{task.attempts.length} attempts</span>}
              {task.first_started_at && <span className="tabular text-muted">{clock(ts(task.first_started_at))}</span>}
            </div>
          </div>
          <button ref={close} className="btn shrink-0" onClick={onClose} aria-label="Close">
            Close <kbd className="text-[10px] text-blue-300/60">Esc</kbd>
          </button>
        </header>
        <div className="grid min-h-0 flex-1 gap-4 overflow-auto p-4 md:grid-cols-[1fr_auto_1fr] md:overflow-hidden md:p-5">
          {error ? (
            <p className="text-sm text-red-200 md:col-span-3" role="alert">
              Couldn't load this step: {error}
            </p>
          ) : !p ? (
            <p className="text-sm text-muted md:col-span-3">Loading…</p>
          ) : (
            <>
              <Side title="Input" value={p.input} empty={inputEmpty} />
              <div className="hidden items-center text-2xl text-cyan-300/50 md:flex" aria-hidden>
                →
              </div>
              <Side title="Output" value={p.output} empty={outputEmpty} />
            </>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}
