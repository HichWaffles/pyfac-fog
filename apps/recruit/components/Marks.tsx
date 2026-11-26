"use client";

import { createContext, useContext, useState } from "react";

// How the search was read, drawn on the words typed: each part of the reading underlines the words it was read from
// (the service's `said`, checked to be in the search), in its chip's tone. A chip hovered or focused lights its words.
// Shown only while the box holds the words that were read: they would point at the wrong letters once edited.

export type Tone = "must" | "plus" | "other";
export type Mark = { item: string; words: string; tone: Tone };

export const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();

/** As the service's normalize_query: case, accents, spacing and edge punctuation don't make it other words. */
export const sameWords = (a: string, b: string) => {
  const n = (s: string) =>
    fold(s)
      .replace(/\s+/g, " ")
      .replace(/^[\s.,;:!?"']+|[\s.,;:!?"']+$/g, "");
  return n(a) === n(b);
};

const Lit = createContext<{ lit: string | null; light: (item: string | null) => void }>({ lit: null, light: () => {} });

export function MarksProvider({ children }: { children: React.ReactNode }) {
  const [lit, light] = useState<string | null>(null);
  return <Lit.Provider value={{ lit, light }}>{children}</Lit.Provider>;
}

export const useMarks = () => useContext(Lit);

const RANK: Record<Tone, number> = { must: 3, plus: 2, other: 1 };

/** Each character's tone (the strongest mark over it) and whether a lit item covers it. The words are found case and
 * accents aside, as whole words, with any spacing or commas between them. */
function paint(text: string, marks: Mark[], lit: string | null): { tone: Tone | null; lit: boolean }[] {
  let folded = "";
  const at: number[] = [];
  for (let i = 0; i < text.length; i++) {
    const f = fold(text[i]);
    folded += f;
    for (let k = 0; k < f.length; k++) at.push(i);
  }
  const out = Array.from(text, () => ({ tone: null as Tone | null, lit: false }));
  for (const m of marks) {
    const tokens = fold(m.words)
      .split(/[\s,;]+/)
      .filter(Boolean)
      .map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    if (!tokens.length) continue;
    const re = new RegExp(`(?<![\\p{L}\\p{N}])${tokens.join("[\\s,;]+")}(?![\\p{L}\\p{N}])`, "gu");
    const on = lit !== null && fold(m.item) === fold(lit);
    for (const found of folded.matchAll(re)) {
      const start = at[found.index],
        end = at[found.index + found[0].length - 1];
      for (let i = start; i <= end; i++) {
        const c = out[i];
        if (c.tone === null || RANK[m.tone] > RANK[c.tone]) c.tone = m.tone;
        c.lit ||= on;
      }
    }
  }
  return out;
}

const TONE: Record<Tone, string> = {
  must: "underline decoration-[var(--accent)] decoration-2 underline-offset-[5px]",
  plus: "underline decoration-[var(--accent)] decoration-dotted decoration-2 underline-offset-[5px]",
  other: "underline decoration-[var(--ink-3)]/60 decoration-1 underline-offset-[5px]",
};

/** The marks, drawn behind a text area with the same box, font and wrapping: its own text is transparent, so only the
 * underlines and lit backgrounds show through the text area's. */
export function MarksLayer({
  text,
  marks,
  className,
  scrollTop,
  width,
}: {
  text: string;
  marks: Mark[];
  className: string;
  scrollTop: number;
  width?: number;
}) {
  const { lit } = useMarks();
  const painted = paint(text, marks, lit);
  const runs: { text: string; tone: Tone | null; lit: boolean }[] = [];
  painted.forEach((c, i) => {
    const last = runs[runs.length - 1];
    if (last && last.tone === c.tone && last.lit === c.lit) last.text += text[i];
    else runs.push({ text: text[i], tone: c.tone, lit: c.lit });
  });
  return (
    // `width`: the text area's own, without its scroll bar, so the lines wrap where its lines do.
    <div
      aria-hidden
      className={`pointer-events-none absolute inset-y-0 left-0 overflow-hidden whitespace-pre-wrap break-words text-transparent ${className}`}
      style={{ width: width ?? "100%" }}
    >
      <div style={{ transform: `translateY(${-scrollTop}px)` }}>
        {runs.map((r, i) =>
          r.tone === null ? (
            <span key={i}>{r.text}</span>
          ) : (
            // lit: a tint that reaches past the letters by a shadow, not padding (padding would move the words)
            <span
              className={`${TONE[r.tone]} ${r.lit ? "rounded-[3px] bg-accent/20 shadow-[0_0_0_3px_rgb(29_78_216/0.2)]" : ""}`}
              key={i}
            >
              {r.text}
            </span>
          ),
        )}
        {/* a last line break still takes a line, as in the text area */}
        {"​"}
      </div>
    </div>
  );
}
