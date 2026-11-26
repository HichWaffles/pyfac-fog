"use client";

import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";

// The student's skills as a graph: their jobs, projects and activities on the left, their skills on the right, a line
// wherever a skill is named in an entry (its technologies, title or text). Hovering, focusing or tapping a node lights
// up what it connects to. No durations: the graph shows where, not how long. Lines are SVG paths between the nodes' measured
// positions; the nodes are ordinary HTML buttons, so text wraps and keyboard users can walk the graph.

export type GraphEntry = {
  id: string;
  kind: string;
  title: string;
  when: string | null;
  techs: string[];
  text: string;
};
export type GraphSkill = { name: string; aliases: string[]; years: number | null };

const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase().trim();
const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** A skill's names as a CV writes them: its own, without an ESCO qualifier ("Java (computer programming)" → "java"),
 * and its aliases. */
function forms(skill: GraphSkill): string[] {
  const names = [skill.name, skill.name.replace(/\s*\(.*\)\s*$/, ""), ...skill.aliases];
  return [...new Set(names.map(fold).filter(Boolean))];
}

/** Whether `entry` names the skill: as one of its technologies, or as a whole word of its text (3 letters or more, so
 * "C" or "R" only count when listed as a technology). */
function names(entry: GraphEntry, skillForms: string[]): boolean {
  const techs = new Set(entry.techs.map(fold));
  const text = fold(`${entry.title} ${entry.text}`);
  return skillForms.some(
    (f) =>
      techs.has(f) ||
      (f.length >= 3 && new RegExp(`(^|[^\\p{L}\\p{N}+#.])${escape(f)}($|[^\\p{L}\\p{N}+#])`, "u").test(text)),
  );
}

type Focus = { side: "entry" | "skill"; id: string } | null;

export default function SkillGraph({ entries, skills }: { entries: GraphEntry[]; skills: GraphSkill[] }) {
  const { edges, linked, unlinked } = useMemo(() => {
    const edges: [string, string][] = [];
    for (const s of skills) {
      const f = forms(s);
      for (const e of entries) if (names(e, f)) edges.push([e.id, s.name]);
    }
    // Skills ordered by the mean position of their entries (fewer crossing lines), then by years.
    const order = new Map(entries.map((e, i) => [e.id, i]));
    const at = (name: string) => {
      const idx = edges.filter(([, s]) => s === name).map(([e]) => order.get(e) ?? 0);
      return idx.reduce((a, b) => a + b, 0) / idx.length;
    };
    const tied = new Set(edges.map(([, s]) => s));
    const linked = skills
      .filter((s) => tied.has(s.name))
      .sort((a, b) => at(a.name) - at(b.name) || (b.years ?? 0) - (a.years ?? 0))
      .slice(0, 30); // years: order only
    return { edges, linked, unlinked: skills.filter((s) => !tied.has(s.name)) };
  }, [entries, skills]);
  const used = new Set(edges.map(([e]) => e));
  const shownEntries = entries.filter((e) => used.has(e.id));

  const box = useRef<HTMLDivElement>(null);
  const nodes = useRef(new Map<string, HTMLElement>());
  const [paths, setPaths] = useState<{ key: string; entry: string; skill: string; d: string }[]>([]);
  const [focus, setFocus] = useState<Focus>(null);
  const [pinned, setPinned] = useState<Focus>(null);
  const active = focus ?? pinned;

  const measure = useCallback(() => {
    const root = box.current?.getBoundingClientRect();
    if (!root) return;
    setPaths(
      edges.flatMap(([entry, skill]) => {
        const a = nodes.current.get(`e:${entry}`)?.getBoundingClientRect();
        const b = nodes.current.get(`s:${skill}`)?.querySelector("[data-dot]")?.getBoundingClientRect();
        if (!a || !b) return [];
        const x1 = a.right - root.left,
          y1 = a.top + a.height / 2 - root.top;
        const x2 = b.left + b.width / 2 - root.left,
          y2 = b.top + b.height / 2 - root.top;
        const dx = Math.max(24, (x2 - x1) * 0.55);
        return [
          { key: `${entry}→${skill}`, entry, skill, d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}` },
        ];
      }),
    );
  }, [edges]);

  useLayoutEffect(() => {
    measure();
    const observer = new ResizeObserver(measure);
    if (box.current) observer.observe(box.current);
    return () => observer.disconnect();
  }, [measure]);

  if (!edges.length) return null;

  const lit = (side: "entry" | "skill", id: string) => {
    if (!active) return null;
    if (active.side === side) return active.id === id;
    return edges.some(([e, s]) => (side === "entry" ? e === id && s === active.id : s === id && e === active.id));
  };
  const edgeLit = (entry: string, skill: string) =>
    !active ? null : active.side === "entry" ? active.id === entry : active.id === skill;
  const handlers = (f: NonNullable<Focus>) => ({
    onMouseEnter: () => setFocus(f),
    onMouseLeave: () => setFocus(null),
    onFocus: () => setFocus(f),
    onBlur: () => setFocus(null),
    onClick: () => setPinned((p) => (p && p.side === f.side && p.id === f.id ? null : f)),
    "aria-pressed": Boolean(pinned && pinned.side === f.side && pinned.id === f.id),
  });
  const tone = (state: boolean | null) =>
    state === null
      ? ""
      : state
        ? "ring-2 ring-[var(--accent)]/40 !border-[var(--accent)]/40 bg-accent-soft/70"
        : "opacity-35";

  return (
    <div>
      <p className="mb-4 text-sm text-ink-3">
        Where each skill was used. Hover or tap a job or a skill to follow its lines.
      </p>
      <div
        className="relative grid grid-cols-[minmax(0,1fr)_minmax(2rem,6rem)_minmax(0,0.85fr)] items-center"
        ref={box}
      >
        <svg aria-hidden className="pointer-events-none absolute inset-0 h-full w-full overflow-visible">
          {paths.map((p) => {
            const state = edgeLit(p.entry, p.skill);
            return (
              <path
                d={p.d}
                fill="none"
                key={p.key}
                stroke={state ? "var(--accent)" : "rgb(37 99 235 / 0.22)"}
                strokeWidth={state ? 2 : 1.25}
                style={{
                  opacity: state === false ? 0.12 : 1,
                  transition: "opacity 300ms var(--ease), stroke 300ms var(--ease)",
                }}
              />
            );
          })}
        </svg>

        <ul className="relative z-10 flex flex-col gap-2.5">
          {shownEntries.map((e) => (
            <li key={e.id}>
              <button
                className={`w-full cursor-pointer rounded-xl border border-[var(--rule)] bg-white/75 px-3 py-2.5 text-left transition-[opacity,background-color] duration-300 hover:bg-white ${tone(lit("entry", e.id))}`}
                ref={(el) => {
                  if (el) nodes.current.set(`e:${e.id}`, el);
                  else nodes.current.delete(`e:${e.id}`);
                }}
                type="button"
                {...handlers({ side: "entry", id: e.id })}
              >
                <span className="caption block">
                  {e.kind}
                  {e.when ? ` · ${e.when}` : ""}
                </span>
                <span className="mt-0.5 line-clamp-2 block text-[0.9375rem] font-semibold leading-snug text-ink">
                  {e.title}
                </span>
              </button>
            </li>
          ))}
        </ul>

        <span />

        <ul className="relative z-10 flex flex-col gap-1.5">
          {linked.map((s) => {
            return (
              <li key={s.name}>
                <button
                  className={`flex w-full cursor-pointer items-center gap-2.5 rounded-lg px-1.5 py-1 text-left transition-[opacity,background-color] duration-300 ${tone(lit("skill", s.name))}`}
                  ref={(el) => {
                    if (el) nodes.current.set(`s:${s.name}`, el);
                    else nodes.current.delete(`s:${s.name}`);
                  }}
                  type="button"
                  {...handlers({ side: "skill", id: s.name })}
                >
                  <span className="grid w-[18px] shrink-0 place-items-center">
                    <span
                      className="h-2.5 w-2.5 rounded-full bg-accent shadow-[0_0_0_3px_rgb(255_255_255/0.9)]"
                      data-dot
                    />
                  </span>
                  <span className="min-w-0 truncate text-[0.9375rem] text-ink">
                    {s.name.replace(/\s*\(.*\)\s*$/, "")}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      </div>
      {unlinked.length > 0 && (
        <p className="mt-5 border-t border-rule pt-3 text-sm leading-6 text-ink-2">
          <span className="caption mr-2">Listed, not tied to a job or project</span>{" "}
          {unlinked.map((s) => s.name.replace(/\s*\(.*\)\s*$/, "")).join(" · ")}
        </p>
      )}
    </div>
  );
}
