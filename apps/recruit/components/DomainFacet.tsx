"use client";

import { useState } from "react";
import type { DomainNode } from "@/lib/retrieval";

// The skills filter as domains (cut from ESCO where they tell this pool apart: resume_extractor/retrieval/domains.py).
// Each domain is a tick, its count, and a button opening its sub-domains and skills, which can be ticked too. A
// student must be in every domain ticked. The largest SHOWN show; the rest fold behind "N more". Ticked ones always
// stay in view, ticked children keep their domain open, and a ticked domain the pool no longer shows is listed first
// so it can be unticked.

const SHOWN = 8;

function Tick({ id, label, count, chosen }: { id: string; label: string; count?: number; chosen: boolean }) {
  return (
    <label className="flex min-h-9 min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-lg px-1.5 py-1 text-[0.9375rem] text-ink-2 transition-colors hover:bg-accent-soft/60 hover:text-ink">
      <input className="tick" defaultChecked={chosen} name="domain" type="checkbox" value={id} />
      <span className="min-w-0 flex-1 leading-snug">{label}</span>
      {count != null && <span className="num text-sm text-ink-3">{count}</span>}
    </label>
  );
}

function Domain({ node, chosen }: { node: DomainNode; chosen: Set<string> }) {
  const [open, setOpen] = useState(node.children.some((c) => chosen.has(c.id)));
  return (
    <li>
      <div className="flex items-center gap-1">
        <Tick chosen={chosen.has(node.id)} count={node.count} id={node.id} label={node.label} />
        {node.children.length > 0 && (
          <button
            aria-expanded={open}
            aria-label={`${open ? "Hide" : "Show"} what ${node.label} covers`}
            className="grid h-9 w-9 shrink-0 cursor-pointer place-items-center rounded-lg text-ink-3 transition-colors hover:bg-accent-soft/60 hover:text-ink"
            onClick={() => setOpen((o) => !o)}
            type="button"
          >
            <svg
              aria-hidden
              className={`transition-transform duration-300 ${open ? "rotate-90" : ""}`}
              fill="none"
              height="16"
              stroke="currentColor"
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth="2"
              viewBox="0 0 24 24"
              width="16"
            >
              <path d="m9 6 6 6-6 6" />
            </svg>
          </button>
        )}
      </div>
      {open && (
        <ul className="mb-1 ml-4 border-l border-rule pl-2">
          {node.children.map((c) => (
            <li key={c.id}>
              <Tick chosen={chosen.has(c.id)} count={c.count} id={c.id} label={c.label} />
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

export default function DomainFacet({
  domains,
  chosen,
  labels,
}: {
  domains: DomainNode[];
  chosen: string[];
  labels: Record<string, string>;
}) {
  const picked = new Set(chosen);
  const inTree = new Set(domains.flatMap((d) => [d.id, ...d.children.map((c) => c.id)]));
  const gone = chosen.filter((id) => !inTree.has(id));
  const keep = (d: DomainNode) => picked.has(d.id) || d.children.some((c) => picked.has(c.id));
  const first = domains.filter((d, i) => i < SHOWN || keep(d));
  const rest = domains.filter((d) => !first.includes(d));
  if (!domains.length && !gone.length) return null;
  return (
    <fieldset className="min-w-0">
      <legend className="caption mb-2 px-1.5">Domains</legend>
      <ul>
        {gone.map((id) => (
          <li key={id}>
            <Tick chosen id={id} label={labels[id] ?? id} />
          </li>
        ))}
        {first.map((d) => (
          <Domain chosen={picked} key={d.id} node={d} />
        ))}
      </ul>
      {rest.length > 0 && (
        <details className="mt-1">
          <summary className="cursor-pointer rounded-lg px-1.5 py-1.5 text-sm font-medium text-accent hover:bg-accent-soft/60">
            {rest.length} more
          </summary>
          <ul className="pt-1">
            {rest.map((d) => (
              <Domain chosen={picked} key={d.id} node={d} />
            ))}
          </ul>
        </details>
      )}
    </fieldset>
  );
}
