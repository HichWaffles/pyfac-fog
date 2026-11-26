// The building blocks of every page, after the admin app's (apps/admin/components/ui.tsx, Shell.tsx): glass panels,
// glowing status dots that always carry a word for screen readers, light figures in Space Grotesk.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
// The PYFAC 12 logo (pf12-white.svg), as the site's nav bar shows it; inlined into each page by the build.
import logo from "../assets/pf12-white.svg";

export type Tone = "ok" | "warn" | "bad" | "run" | "idle";
const TONE: Record<Tone, string> = {
  ok: "var(--ok)",
  warn: "var(--warn)",
  bad: "var(--bad)",
  run: "var(--run)",
  idle: "var(--idle)",
};
const TONE_WORD: Record<Tone, string> = { ok: "OK", warn: "Attention", bad: "Down", run: "Working", idle: "Idle" };

/** A status dot that never relies on colour alone: the word is there for screen readers, and shown when asked. */
export function Status({ tone, text, showWord = false }: { tone: Tone; text?: ReactNode; showWord?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2">
      <span
        aria-hidden
        className="h-2.5 w-2.5 shrink-0 rounded-full"
        style={{ background: TONE[tone], boxShadow: `0 0 10px ${TONE[tone]}` }}
      />
      <span className={showWord ? "" : "sr-only"}>{text ?? TONE_WORD[tone]}</span>
    </span>
  );
}

export function Panel({
  title,
  meta,
  children,
  className = "",
}: {
  title?: ReactNode;
  meta?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`glass glass-card min-w-0 rounded-2xl p-5 sm:p-6 ${className}`}>
      {title && (
        <div className="mb-5 flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-xl text-blue-50">{title}</h2>
          {meta && <div className="text-sm text-muted">{meta}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

export function Stat({ value, label, tone }: { value: ReactNode; label: ReactNode; tone?: Tone }) {
  return (
    <div className="min-w-0">
      <div className="tabular flex items-center gap-2.5 font-display text-4xl font-light text-white">
        {tone && <Status tone={tone} />}
        {value}
      </div>
      <div className="mt-1.5 text-sm text-blue-200/70">{label}</div>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="text-sm text-muted">{children}</p>;
}

const PILL: Record<string, Tone> = {
  succeeded: "ok",
  completed: "ok",
  dead: "bad",
  failed: "bad",
  timeout: "bad",
  invalid: "bad",
  cancelled: "idle",
  running: "run",
  leased: "run",
  active: "run",
  stalled: "warn",
  queued: "idle",
  ready: "idle",
  pending: "idle",
};
export function Pill({ status }: { status: string }) {
  const tone = PILL[status] || "idle";
  return (
    <span
      className="glass-soft whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium"
      style={tone === "idle" ? { color: "var(--muted)" } : { color: TONE[tone], borderColor: TONE[tone] + "55" }}
    >
      {status}
    </span>
  );
}

export function Notice({ tone = "warn", children }: { tone?: "warn" | "bad"; children: ReactNode }) {
  return (
    <div
      className={`mb-6 rounded-xl border px-5 py-3 text-sm ${tone === "bad" ? "border-red-300/25 bg-red-400/[0.06] text-red-100" : "border-amber-300/20 bg-amber-300/[0.05] text-amber-100"}`}
    >
      {children}
    </div>
  );
}

/** Every page: the glass nav bar (logo, which surface this is, the host's pages), then the page. */
export function Shell({
  area,
  current,
  wide = false,
  right,
  children,
}: {
  area: string;
  current?: string;
  wide?: boolean;
  right?: ReactNode;
  children: ReactNode;
}) {
  const pages = current
    ? [
        { href: "/", label: "Live" },
        { href: "/admin", label: "Orchestrator" },
      ]
    : [];
  return (
    <div className={`mx-auto px-4 pb-20 sm:px-6 ${wide ? "max-w-[96rem]" : "max-w-6xl"}`}>
      <header className="sticky top-3 z-40 pt-3 sm:top-4">
        <div
          className="glass glass-card flex min-h-14 flex-wrap items-center justify-between gap-3 rounded-2xl px-3 py-2 sm:px-4"
          style={{ backdropFilter: "blur(24px) saturate(160%)" }}
        >
          <div className="flex items-center gap-3">
            <img alt="PYFAC 12" className="h-7 w-auto" height={1094} src={logo} width={4999} />
            <span className="font-display text-lg font-light tracking-tight text-white">fog</span>
            <span className="eyebrow hidden sm:inline">{area}</span>
          </div>
          {pages.length > 0 && (
            <nav aria-label="Pages" className="flex flex-wrap gap-1">
              {pages.map((p) => (
                <a
                  key={p.href}
                  href={p.href}
                  aria-current={current === p.href ? "page" : undefined}
                  className={`inline-flex h-10 items-center rounded-lg px-3.5 text-sm transition-colors duration-200 ${current === p.href ? "bg-white/5 text-white" : "text-blue-100/75 hover:bg-white/5 hover:text-white"}`}
                >
                  {p.label}
                </a>
              ))}
            </nav>
          )}
          {right && <div className="hidden text-sm text-blue-100/75 lg:block">{right}</div>}
        </div>
      </header>
      <main className="pt-10">{children}</main>
    </div>
  );
}

/** A page title with its cyan meta line, as every PYFAC 12 section opens. */
export function Title({ children, meta, aside }: { children: ReactNode; meta?: ReactNode; aside?: ReactNode }) {
  return (
    <div className="mb-10 flex flex-wrap items-end justify-between gap-6">
      <div className="min-w-0">
        <h1 className="text-3xl text-blue-50 md:text-5xl">{children}</h1>
        {meta && <div className="eyebrow mt-3">{meta}</div>}
      </div>
      {aside}
    </div>
  );
}

/** "Refreshed 3 s ago", ticking. */
export function Refreshed({ at }: { at: number | null }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(id);
  }, []);
  if (!at) return <span>loading…</span>;
  return <span className="tabular">refreshed {Math.max(0, Math.round((Date.now() - at) / 1000))} s ago</span>;
}

/** Polls `load` every `ms` while the page is visible. */
export function usePoll<T>(load: () => Promise<T>, ms: number, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [at, setAt] = useState<number | null>(null);
  const busy = useRef(false);
  const run = useRef<() => void>(() => {});
  run.current = async () => {
    if (busy.current) return;
    busy.current = true;
    try {
      setData(await load());
      setError(null);
      setAt(Date.now());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      busy.current = false;
    }
  };
  useEffect(() => {
    run.current();
    const id = setInterval(() => {
      if (!document.hidden) run.current();
    }, ms);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return { data, error, at, refresh: () => run.current() };
}

export async function getJson<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, { cache: "no-store", ...init });
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json() as Promise<T>;
}

/** The drop zone and sample buttons that send a CV (the class page and the orchestrator page). */
/** "student_fr.pdf" → "student · French": the samples' names end with their language. */
const sampleTitle = (s: string) =>
  s
    .replace(/\.pdf$/, "")
    .replace(/_(fr|en)$/, (m) => (m === "_fr" ? " · French" : " · English"))
    .replace(/_/g, " ");

/** A sample CV, shown before it's sent: the PDF itself, then send it or not. */
function SamplePreview({ name, onSend, onClose }: { name: string; onSend: () => void; onClose: () => void }) {
  const close = useRef<HTMLButtonElement>(null);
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
  const url = `/api/samples/${encodeURIComponent(name)}`;
  // On <body>: inside a panel, its glass blur (backdrop-filter) would confine a fixed window to the panel.
  return createPortal(
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-[rgba(2,4,10,0.72)] p-3 backdrop-blur-sm sm:p-6"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="sample-title"
        onClick={(e) => e.stopPropagation()}
        className="glass glass-card flex h-[min(92vh,64rem)] w-full max-w-4xl flex-col overflow-hidden rounded-3xl"
      >
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.07] px-6 py-4">
          <div className="min-w-0">
            <div className="text-[11px] uppercase tracking-[0.22em] text-cyan-300/80">Sample CV · fictional</div>
            <h2 id="sample-title" className="mt-0.5 truncate text-2xl capitalize text-white">
              {sampleTitle(name)}
            </h2>
          </div>
          <div className="flex items-center gap-2">
            <a className="btn" href={url} target="_blank" rel="noreferrer">
              Open in a tab
            </a>
            <button ref={close} className="btn" onClick={onClose}>
              Cancel <kbd className="text-[10px] text-blue-300/60">Esc</kbd>
            </button>
            <button className="btn-primary" onClick={onSend}>
              Send this CV to the fleet
            </button>
          </div>
        </header>
        <iframe title={`${sampleTitle(name)}: the PDF`} src={url} className="min-h-0 w-full flex-1 bg-white" />
      </div>
    </div>,
    document.body,
  );
}

export function Dispatch({ onSent }: { onSent?: (id: string, name: string) => void }) {
  const [over, setOver] = useState(false);
  const [samples, setSamples] = useState<string[]>([]);
  const [msg, setMsg] = useState<ReactNode>(null);
  const [preview, setPreview] = useState<string | null>(null); // a sample on screen, before sending it
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    getJson<{ samples: string[] }>("/api/samples")
      .then((s) => setSamples(s.samples))
      .catch(() => {});
  }, []);

  async function send(name: string, body: BodyInit, url: string) {
    setMsg(`Sending ${name}…`);
    try {
      const r = await fetch(url, {
        method: "POST",
        body,
        headers: url === "/api/submit" ? { "X-Filename": name } : { "Content-Type": "application/json" },
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || r.statusText);
      setMsg(`${name} sent (job ${String(j.id).slice(0, 8)}).`);
      onSent?.(j.id, name);
    } catch (e) {
      setMsg(
        <span className="text-red-300">
          {name}: {(e as Error).message}
        </span>,
      );
    }
  }
  const files = (list: FileList | null) => {
    for (const f of Array.from(list || [])) send(f.name, f, "/api/submit");
  };

  return (
    <div>
      <button
        type="button"
        className={`w-full cursor-pointer rounded-xl border border-dashed px-5 py-7 text-center text-sm transition duration-200 ${over ? "border-sky-300/70 bg-sky-400/10 text-white shadow-[0_0_40px_-12px_rgba(59,130,246,0.7)]" : "border-blue-300/20 text-blue-200/70 hover:border-blue-300/40 hover:bg-white/[0.03] hover:text-blue-50"}`}
        onClick={() => input.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setOver(false);
          files(e.dataTransfer.files);
        }}
      >
        Drop a CV here (PDF or Word), or click to choose one
      </button>
      <input
        ref={input}
        type="file"
        accept=".pdf,.doc,.docx"
        hidden
        multiple
        onChange={(e) => {
          files(e.target.files);
          e.target.value = "";
        }}
      />
      {samples.length > 0 && (
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-xs uppercase tracking-[0.2em] text-cyan-300/80">Samples</span>
          {samples.map((s) => (
            <button key={s} type="button" className="btn" onClick={() => setPreview(s)} title="See it, then send it">
              {sampleTitle(s)}
            </button>
          ))}
        </div>
      )}
      <div className="mt-2 min-h-[1.25em] text-xs text-muted" aria-live="polite">
        {msg}
      </div>
      {preview && (
        <SamplePreview
          name={preview}
          onClose={() => setPreview(null)}
          onSend={() => {
            const s = preview;
            setPreview(null);
            send(s, JSON.stringify({ name: s }), "/api/sample");
          }}
        />
      )}
    </div>
  );
}

// Laptop colors: one per laptop for the session, the host neutral. Blues and cyans first (one hue family); other
// hues only once there are more laptops than blues can tell apart: then telling laptops apart is their job.
const PALETTE = [
  "#60a5fa",
  "#22d3ee",
  "#a5b4fc",
  "#2dd4bf",
  "#c4b5fd",
  "#fcd34d",
  "#fdba74",
  "#f9a8d4",
  "#bef264",
  "#f0abfc",
];
const colors: Record<string, string> = {};
export function colorOf(name?: string | null): string {
  if (!name || name === "host") return "rgb(148 163 184)";
  if (!(name in colors)) colors[name] = PALETTE[Object.keys(colors).length % PALETTE.length];
  return colors[name];
}
export const knownColors = () => ({ ...colors });
