import type { CSSProperties, ReactNode } from "react";

// The site's glass panel (pyfac/components/pyfac/PyfacEffects.tsx `glass`), kept quieter for a data screen.
export function glass(alpha = 0.04, blur = 14): CSSProperties {
  return {
    background: `linear-gradient(135deg, rgba(255,255,255,${alpha + 0.03}), rgba(255,255,255,${alpha * 0.4}))`,
    border: "1px solid rgba(147,197,253,0.12)",
    backdropFilter: `blur(${blur}px) saturate(150%)`,
    WebkitBackdropFilter: `blur(${blur}px) saturate(150%)`,
    boxShadow: "inset 0 1px 0 rgba(255,255,255,0.06), 0 20px 40px -24px rgba(0,0,0,0.6)",
  };
}

export function Panel({
  title,
  meta,
  children,
  className = "",
}: {
  title: string;
  meta?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`rounded-2xl p-5 sm:p-6 ${className}`} style={glass()}>
      <div className="mb-4 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-lg font-medium text-blue-50">{title}</h2>
        {meta && <div className="text-sm text-[var(--muted)]">{meta}</div>}
      </div>
      {children}
    </section>
  );
}

export type Tone = "ok" | "warn" | "bad" | "idle";

const TONE: Record<Tone, string> = {
  ok: "var(--ok)",
  warn: "var(--warn)",
  bad: "var(--bad)",
  idle: "rgb(148 163 184)",
};
const TONE_WORD: Record<Tone, string> = { ok: "OK", warn: "Attention", bad: "Down", idle: "Idle" };

/** A status dot that never relies on colour alone: the word is always there for screen readers, and shown when asked. */
export function Status({ tone, text, showWord = false }: { tone: Tone; text?: string; showWord?: boolean }) {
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

export function Stat({ value, label, tone }: { value: ReactNode; label: string; tone?: Tone }) {
  return (
    <div className="min-w-0">
      <div
        className="tabular flex items-center gap-2 text-3xl font-light text-blue-50"
        style={{ fontFamily: "var(--font-space-grotesk)" }}
      >
        {tone && <Status tone={tone} />}
        {value}
      </div>
      <div className="mt-1 text-sm text-[var(--muted)]">{label}</div>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="text-sm text-[var(--muted)]">{children}</p>;
}
