"use client";

import { useEffect, useId, useRef, useState } from "react";
import { useMarks } from "@/components/Marks";
import type { Reading } from "@/lib/retrieval";

// How the search was read, as chips the recruiter can steer: a must-have tapped becomes a plus and back, × removes
// anything, and any part can be added by hand: a must-have, a plus (the pool's own skills are suggested as it is
// typed), a role, a topic, a place, a spoken language ("English C1") or a certificate ("AWS", "CCNA"); a language or
// a certificate tapped is required or a plus. Every change
// searches again with
// the reading as edited, sent as hidden fields beside the words it belongs to (rq): the service then asks no model.
// New words in the box are read afresh (rq no longer matches them).

type State = {
  must: string[];
  nice: string[];
  stressed: string[];
  topics: string[];
  places: string[];
  names: string[];
  roles: string[];
  /** Spoken languages asked, as sent back ("en:English C1"): required, and a plus. */
  langs: string[];
  langsNice: string[];
  /** Certificates asked ("AWS", "CCNA"): required, and a plus. */
  certs: string[];
  certsNice: string[];
};

const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase().trim();
const without = (items: string[], x: string) => items.filter((y) => fold(y) !== fold(x));
const has = (items: string[], x: string) => items.some((y) => fold(y) === fold(x));
/** A language as sent, as its chip names it: without its code ("English C1"). */
const shown = (sent: string) => sent.replace(/^[a-z]{2,3}:/, "");
/** The language alone, without its level: what its words in the box are marked by (the service's Spoken.from_sent). */
const languageOf = (sent: string) =>
  shown(sent)
    .replace(/[\s,]*\(?\b(A1|A2|B1|B2|C1|C2|native|fluent|professional|conversational|basic)\b\)?$/i, "")
    .trim() || shown(sent);
const withoutLang = (items: string[], x: string) => items.filter((y) => fold(languageOf(y)) !== fold(languageOf(x)));

const X = () => (
  <svg
    aria-hidden
    fill="none"
    height="14"
    stroke="currentColor"
    strokeLinecap="round"
    strokeWidth="2"
    viewBox="0 0 24 24"
    width="14"
  >
    <path d="M7 7l10 10M17 7 7 17" />
  </svg>
);

/** A part of the reading. `count`: how many of the students found have it (a skill as searched; none for one just
 * added, until the search runs again). `from`: the words it was read from, when they aren't its name ("k8s"). Hovered
 * or focused, it lights its words in the box (components/Marks.tsx). */
function Chip({
  label,
  lights = label,
  strong,
  count,
  from = [],
  onToggle,
  toggleLabel,
  onRemove,
}: {
  label: string;
  lights?: string;
  strong?: boolean;
  count?: number;
  from?: string[];
  onToggle?: () => void;
  toggleLabel?: string;
  onRemove: () => void;
}) {
  const { light } = useMarks();
  const tone = strong
    ? "bg-accent-soft font-semibold text-accent"
    : onToggle
      ? "border border-[var(--rule-strong)] bg-white/60 text-ink"
      : "border border-rule bg-white/40 text-ink-2";
  const read = from.length ? `Read from “${from.join("”, “")}”. ` : "";
  const had = `${read}${count === undefined ? "" : `${count} ${count === 1 ? "has" : "have"} it. `}`;
  const n = count !== undefined && (
    <span aria-hidden className={`num ml-1.5 text-xs font-normal ${strong ? "text-accent/75" : "text-ink-3"}`}>
      {count}
    </span>
  );
  return (
    <span
      className={`inline-flex min-h-8 items-center rounded-lg text-sm ${tone}`}
      onBlur={() => light(null)}
      onFocus={() => light(lights)}
      onMouseEnter={() => light(lights)}
      onMouseLeave={() => light(null)}
    >
      {onToggle ? (
        <button
          aria-label={`${had}${toggleLabel}`}
          className="cursor-pointer rounded-l-lg py-1 pl-2.5 pr-1 hover:underline hover:decoration-1 hover:underline-offset-4"
          onClick={onToggle}
          title={`${had}${toggleLabel}`}
          type="button"
        >
          {label}
          {n}
        </button>
      ) : (
        <span className="py-1 pl-2.5 pr-1" title={read || undefined}>
          {read && <span className="sr-only">{read}</span>}
          {label}
          {n}
        </span>
      )}
      <button
        aria-label={`Remove ${label}`}
        className="grid h-8 w-7 cursor-pointer place-items-center rounded-r-lg opacity-55 transition-opacity hover:opacity-100"
        onClick={onRemove}
        title="Remove"
        type="button"
      >
        <X />
      </button>
    </span>
  );
}

function Group({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <span className="caption mr-1">{label}</span>
      {children}
    </div>
  );
}

type Kind = "must" | "nice" | "role" | "topic" | "place" | "language" | "certificate";

const KINDS: { kind: Kind; label: string; placeholder: string }[] = [
  { kind: "must", label: "Must have", placeholder: "+ Add a skill" },
  { kind: "nice", label: "A plus", placeholder: "+ Add a skill" },
  { kind: "role", label: "Role", placeholder: "+ Add a role" },
  { kind: "topic", label: "About", placeholder: "+ Add a topic" },
  { kind: "place", label: "In", placeholder: "+ Add a place" },
  { kind: "language", label: "Speaks", placeholder: "+ English C1" },
  { kind: "certificate", label: "Certified", placeholder: "+ AWS, CCNA" },
];

/** A part to add, of the kind picked beside it: what is typed, or, for a skill, one of the pool's skills starting with
 * it. No `name`s: neither is ever sent itself. */
function AddPart({ onAdd }: { onAdd: (kind: Kind, value: string) => void }) {
  const [kind, setKind] = useState<Kind>("must");
  const [text, setText] = useState("");
  const [items, setItems] = useState<string[]>([]);
  const [active, setActive] = useState(-1);
  const [open, setOpen] = useState(false);
  const list = useId();

  const skill = kind === "must" || kind === "nice";

  useEffect(() => {
    const typed = text.trim();
    if (!typed || !skill) return;
    const ctl = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const res = await fetch(`/api/skills?prefix=${encodeURIComponent(typed)}`, { signal: ctl.signal });
        if (res.ok) {
          setItems(((await res.json()) as { skills: string[] }).skills);
          setActive(-1);
        }
      } catch {
        // aborted, or the service is away: the skill can still be added as typed
      }
    }, 150);
    return () => {
      clearTimeout(timer);
      ctl.abort();
    };
  }, [text, skill]);

  const pick = (value: string) => {
    if (value.trim()) onAdd(kind, value.trim().slice(0, 60));
    setText("");
    setOpen(false);
  };
  const options = text.trim() && skill ? items : []; // what an emptied box last found is not offered
  const { placeholder } = KINDS.find((k) => k.kind === kind)!;
  const shown = open && options.length > 0;

  return (
    <div className="relative flex h-8 items-stretch rounded-lg border border-dashed border-[var(--rule-strong)] bg-white/50 focus-within:border-solid focus-within:border-[var(--accent)]">
      <label className="sr-only" htmlFor={`${list}-kind`}>
        What to add
      </label>
      <select
        className="cursor-pointer rounded-l-lg border-r border-rule bg-transparent pl-2 pr-1 text-sm font-semibold text-ink-2 outline-none focus-visible:text-accent"
        id={`${list}-kind`}
        value={kind}
        onChange={(e) => {
          setKind(e.target.value as Kind);
          setItems([]);
        }}
      >
        {KINDS.map((k) => (
          <option key={k.kind} value={k.kind}>
            {k.label}
          </option>
        ))}
      </select>
      <label className="sr-only" htmlFor={`${list}-input`}>
        {placeholder.replace("+ ", "")} to the search
      </label>
      <input
        aria-activedescendant={shown && active >= 0 ? `${list}-${active}` : undefined}
        aria-autocomplete="list"
        aria-controls={list}
        aria-expanded={shown}
        autoComplete="off"
        className="w-36 rounded-r-lg bg-transparent px-2.5 text-sm text-ink outline-none placeholder:text-ink-3"
        id={`${list}-input`}
        maxLength={60}
        placeholder={placeholder}
        role="combobox"
        value={text}
        onBlur={() => setTimeout(() => setOpen(false), 120)}
        onChange={(e) => {
          setText(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" && options.length) {
            e.preventDefault();
            setOpen(true);
            setActive((a) => (a + 1) % options.length);
          } else if (e.key === "ArrowUp" && options.length) {
            e.preventDefault();
            setActive((a) => (a <= 0 ? options.length - 1 : a - 1));
          } else if (e.key === "Enter") {
            e.preventDefault();
            pick(shown && active >= 0 ? options[active] : text);
          } else if (e.key === "Escape") setOpen(false);
        }}
      />
      {shown && (
        <ul
          className="glass absolute left-0 top-9 z-20 max-h-64 w-56 overflow-auto rounded-xl p-1 text-sm shadow-lg"
          id={list}
          role="listbox"
        >
          {options.map((k, i) => (
            <li
              aria-selected={i === active}
              className={`cursor-pointer rounded-lg px-2.5 py-1.5 ${i === active ? "bg-accent-soft text-accent" : "text-ink"}`}
              id={`${list}-${i}`}
              key={k}
              role="option"
              onMouseDown={(e) => {
                e.preventDefault();
                pick(k);
              }}
            >
              {k}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function ReadingChips({
  reading,
  q,
  formId,
  having = {},
}: {
  reading: Reading | null;
  q: string;
  formId: string;
  having?: Record<string, number>;
}) {
  const dropped = reading?.dropped ?? [];
  const counted = Object.fromEntries(Object.entries(having).map(([k, n]) => [fold(k), n]));
  const count = (k: string): number | undefined => counted[fold(k)];
  const from = (k: string): string[] => [
    ...new Set(
      (reading?.said ?? []).filter((x) => fold(x.item) === fold(k) && fold(x.words) !== fold(k)).map((x) => x.words),
    ),
  ];
  // A language's words are found by its name ("English"), and are not news when they are its label ("English C1").
  const fromLang = (sent: string): string[] => from(languageOf(sent)).filter((w) => fold(w) !== fold(shown(sent)));
  const [state, setState] = useState<State>({
    must: reading?.must ?? [],
    nice: reading?.nice ?? [],
    stressed: reading?.stressed ?? [],
    topics: reading?.topics ?? [],
    places: reading?.places ?? [],
    names: reading?.names ?? [],
    roles: reading?.roles ?? [],
    langs: (reading?.languages ?? []).filter((x) => x.required).map((x) => x.sent),
    langsNice: (reading?.languages ?? []).filter((x) => !x.required).map((x) => x.sent),
    certs: (reading?.certifications ?? []).filter((x) => x.required).map((x) => x.sent),
    certsNice: (reading?.certifications ?? []).filter((x) => !x.required).map((x) => x.sent),
  });
  // The certificate a chip's name stands for, when the catalogue knows exactly one ("CCNA": Cisco Certified Network
  // Associate): said on hover.
  const named = (k: string) =>
    (reading?.certifications ?? []).find((x) => fold(x.name) === fold(k))?.certificate ?? null;
  // Sent once there is a reading to send: the words as typed (no reading) stay a word search until a chip changes.
  const [send, setSend] = useState(reading !== null);
  const pending = useRef(false);

  useEffect(() => {
    if (!pending.current) return;
    pending.current = false;
    (document.getElementById(formId) as HTMLFormElement | null)?.requestSubmit();
  }, [state, send, formId]);

  const change = (next: Partial<State>) => {
    pending.current = true;
    setSend(true);
    setState((s) => ({ ...s, ...next }));
  };
  const backToWords = () => {
    pending.current = true;
    setSend(false);
    setState((s) => ({ ...s }));
  };

  const s = state;
  const plus = s.nice.filter((k) => !has(dropped, k));
  const topics = s.topics.filter((k) => !has(dropped, k));
  const fields: [string, string[]][] = [
    ["must", s.must],
    ["nice", s.nice],
    ["stress", s.stressed],
    ["topic", s.topics],
    ["place", s.places],
    ["name", s.names],
    ["role", s.roles],
    ["lang", s.langs],
    ["lang_nice", s.langsNice],
    ["cert", s.certs],
    ["cert_nice", s.certsNice],
  ];
  const words = reading === null && q.trim() !== "";

  return (
    <div className="mt-4 border-t border-rule pt-4">
      {send && (
        <>
          <input name="rq" type="hidden" value={reading?.q ?? q} />
          {fields.flatMap(([name, values]) =>
            values.map((v) => <input key={`${name}:${v}`} name={name} type="hidden" value={v} />),
          )}
        </>
      )}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-2.5">
        {s.must.length > 0 && (
          <Group label="Must have">
            {s.must.map((k) => (
              <Chip
                count={count(k)}
                from={from(k)}
                key={k}
                label={k}
                strong
                toggleLabel={`${k} is a must-have. Make it a plus`}
                onRemove={() => change({ must: without(s.must, k) })}
                onToggle={() => change({ must: without(s.must, k), nice: [...s.nice, k] })}
              />
            ))}
          </Group>
        )}
        {s.roles.length > 0 && (
          <Group label="Role">
            {s.roles.map((k) => (
              <Chip from={from(k)} key={k} label={k} onRemove={() => change({ roles: without(s.roles, k) })} />
            ))}
          </Group>
        )}
        {plus.length > 0 && (
          <Group label="A plus">
            {plus.map((k) => (
              <Chip
                count={count(k)}
                from={from(k)}
                key={k}
                label={k}
                toggleLabel={`${k} is a plus. Make it a must-have`}
                onRemove={() => change({ nice: without(s.nice, k) })}
                onToggle={() => change({ nice: without(s.nice, k), must: [...s.must, k].slice(0, 8) })}
              />
            ))}
          </Group>
        )}
        {s.langs.length + s.langsNice.length > 0 && (
          <Group label="Speaks">
            {s.langs.map((k) => (
              <Chip
                count={count(shown(k))}
                from={fromLang(k)}
                key={k}
                label={shown(k)}
                lights={languageOf(k)}
                strong
                toggleLabel={`${shown(k)} is required. Make it a plus`}
                onRemove={() => change({ langs: without(s.langs, k) })}
                onToggle={() => change({ langs: without(s.langs, k), langsNice: [...s.langsNice, k] })}
              />
            ))}
            {s.langsNice.map((k) => (
              <Chip
                count={count(shown(k))}
                from={fromLang(k)}
                key={k}
                label={shown(k)}
                lights={languageOf(k)}
                toggleLabel={`${shown(k)} is a plus. Make it required`}
                onRemove={() => change({ langsNice: without(s.langsNice, k) })}
                onToggle={() => change({ langsNice: without(s.langsNice, k), langs: [...s.langs, k] })}
              />
            ))}
          </Group>
        )}
        {s.certs.length + s.certsNice.length > 0 && (
          <Group label="Certified">
            {s.certs.map((k) => (
              <Chip
                count={count(k)}
                from={from(k)}
                key={k}
                label={k}
                strong
                toggleLabel={`${named(k) ? `${named(k)}. ` : ""}${k} is required. Make it a plus`}
                onRemove={() => change({ certs: without(s.certs, k) })}
                onToggle={() => change({ certs: without(s.certs, k), certsNice: [...s.certsNice, k] })}
              />
            ))}
            {s.certsNice.map((k) => (
              <Chip
                count={count(k)}
                from={from(k)}
                key={k}
                label={k}
                toggleLabel={`${named(k) ? `${named(k)}. ` : ""}${k} is a plus. Make it required`}
                onRemove={() => change({ certsNice: without(s.certsNice, k) })}
                onToggle={() => change({ certsNice: without(s.certsNice, k), certs: [...s.certs, k] })}
              />
            ))}
          </Group>
        )}
        {topics.length > 0 && (
          <Group label="About">
            {topics.map((k) => (
              <Chip from={from(k)} key={k} label={k} onRemove={() => change({ topics: without(s.topics, k) })} />
            ))}
          </Group>
        )}
        {s.places.length > 0 && (
          <Group label="In">
            {s.places.map((k) => (
              <Chip from={from(k)} key={k} label={k} onRemove={() => change({ places: without(s.places, k) })} />
            ))}
          </Group>
        )}
        {s.names.length > 0 && (
          <Group label="Named">
            {s.names.map((k) => (
              <Chip from={from(k)} key={k} label={k} onRemove={() => change({ names: without(s.names, k) })} />
            ))}
          </Group>
        )}
        <AddPart
          onAdd={(kind, k) => {
            // A skill added where it already is changes nothing; added as the other kind, it moves.
            if (kind === "must" && !has(s.must, k))
              change({ must: [...s.must, k].slice(0, 8), nice: without(s.nice, k) });
            else if (kind === "nice" && !has(s.nice, k))
              change({ nice: [...s.nice, k].slice(0, 8), must: without(s.must, k) });
            else if (kind === "role" && !has(s.roles, k)) change({ roles: [...s.roles, k].slice(0, 3) });
            else if (kind === "topic" && !has(s.topics, k)) change({ topics: [...s.topics, k].slice(0, 6) });
            else if (kind === "place" && !has(s.places, k)) change({ places: [...s.places, k].slice(0, 4) });
            // A language added again, at another level, replaces the one asked (required stays required).
            else if (kind === "language" && !has(s.langs, k) && !has(s.langsNice, k)) {
              const plus = s.langsNice.some((y) => fold(languageOf(y)) === fold(languageOf(k)));
              const langs = withoutLang(s.langs, k),
                langsNice = withoutLang(s.langsNice, k);
              change(
                plus
                  ? { langs, langsNice: [...langsNice, k].slice(0, 4) }
                  : { langs: [...langs, k].slice(0, 4), langsNice },
              );
            } else if (kind === "certificate" && !has(s.certs, k) && !has(s.certsNice, k))
              change({ certs: [...s.certs, k].slice(0, 4) });
          }}
        />
      </div>

      {dropped.length > 0 && (
        <p className="mt-3 text-sm leading-6 text-ink-2">
          No student lists{" "}
          {dropped.map((k, i) => (
            <span key={k}>
              {i > 0 && (i === dropped.length - 1 ? " or " : ", ")}
              <strong className="font-semibold text-ink">{k}</strong>
            </span>
          ))}{" "}
          as a skill, so the words are looked for in what they did instead.{" "}
          <button
            className="cursor-pointer font-semibold text-accent hover:underline"
            type="button"
            onClick={() =>
              change({ nice: s.nice.filter((k) => !has(dropped, k)), topics: s.topics.filter((k) => !has(dropped, k)) })
            }
          >
            Leave {dropped.length === 1 ? "it" : "them"} out
          </button>
        </p>
      )}
      <p className="mt-3 text-sm text-ink-3">
        {words
          ? "Ranked by your words as typed and by what they mean; nobody is left out. Add a skill to rank by it."
          : s.must.length + s.nice.length > 0
            ? `${Object.keys(having).length ? "Beside each skill, how many of the matches have it. " : ""}Tap a skill to move it between must-have and a plus.`
            : reading
              ? "Add a skill, a topic, a place, a language or a certificate to steer the search."
              : "Add a skill to find who has it."}
        {reading?.source === "edited" && q.trim() !== "" && (
          <>
            {" "}
            <button
              className="cursor-pointer font-semibold text-accent hover:underline"
              onClick={backToWords}
              type="button"
            >
              Read my words again
            </button>
          </>
        )}
      </p>
    </div>
  );
}
