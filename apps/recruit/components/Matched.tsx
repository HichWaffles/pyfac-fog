import type { CertificateMatch, Evidence, LanguageMatch, Match, SkillMatch } from "@/lib/retrieval";

// What a student has of a search's skills, in the list and on their page: had, near (a skill next to
// it, never counted as having it), related (not listed, but what their CV says is close to it in meaning) or
// missing; and the CV's own entries that show a skill had. Spoken languages asked: at the level asked, under it, with
// no level stated, or missing. Certificates asked: held, near (a course of it) or missing. A skill only a certificate
// attests is had "certified". Nothing here is a model's words or a score.

const KIND: Record<Evidence["kind"], string> = { job: "job", project: "project", activity: "activity" };

/** "2025-06" → "2025"; a current entry → "now". */
export function when(e: Evidence): string | null {
  if (e.current) return "now";
  return (e.end ?? e.start)?.slice(0, 4) ?? null;
}

const Check = () => (
  <svg
    aria-hidden
    fill="none"
    height="12"
    stroke="currentColor"
    strokeLinecap="round"
    strokeLinejoin="round"
    strokeWidth="3"
    viewBox="0 0 24 24"
    width="12"
  >
    <path d="m5 12 5 5 9-10" />
  </svg>
);

/** One skill asked, as a small mark: solid when had, dashed when only near or related, struck through when missing. */
export function SkillMark({ m }: { m: SkillMatch }) {
  if (m.state === "has") {
    return (
      <span className="inline-flex items-center gap-1 rounded-md bg-accent-soft px-2 py-0.5 font-semibold text-accent">
        <Check />
        {m.skill}
        {m.as && <span className="font-normal text-ink-2">({m.as})</span>}
        {m.via && (
          <span className="font-normal text-ink-2" title={`Attested by ${m.via}`}>
            <span className="sr-only">: attested by {m.via}</span>
            <span aria-hidden>(certified)</span>
          </span>
        )}
      </span>
    );
  }
  if (m.state === "near") {
    return (
      <span className="inline-flex items-center gap-1 rounded-md border border-dashed border-[var(--rule-strong)] px-2 py-0.5 text-ink-2">
        <span className="sr-only">Not {m.skill}, but near it: </span>
        <span aria-hidden>{m.skill}:</span> has {m.as}
      </span>
    );
  }
  if (m.state === "related") {
    return (
      <span className="inline-flex items-center gap-1 rounded-md border border-dashed border-[var(--rule-strong)] px-2 py-0.5 text-ink-2">
        <span className="sr-only">Not listed as {m.skill}, but their CV shows related work: </span>
        <span aria-hidden>{m.skill}:</span> related work
      </span>
    );
  }
  return (
    <span className="inline-flex items-center rounded-md px-2 py-0.5 text-ink-3">
      <span className="sr-only">Missing: </span>
      <span className="line-through decoration-1">{m.skill}</span>
    </span>
  );
}

/** A spoken language asked, as a small mark: solid when spoken at the level asked (their own level beside it when the
 * CV gives another), dashed when under it or with no level stated, struck through when missing. */
export function LanguageMark({ m }: { m: LanguageMatch }) {
  if (m.state === "has") {
    return (
      <span className="inline-flex items-center gap-1 rounded-md bg-accent-soft px-2 py-0.5 font-semibold text-accent">
        <Check />
        {m.label}
        {m.as && !m.label.endsWith(m.as) && <span className="font-normal text-ink-2">({m.as})</span>}
      </span>
    );
  }
  if (m.state === "below" || m.state === "unstated") {
    return (
      <span className="inline-flex items-center gap-1 rounded-md border border-dashed border-[var(--rule-strong)] px-2 py-0.5 text-ink-2">
        <span className="sr-only">Not {m.label}: </span>
        <span aria-hidden>{m.label}:</span> {m.state === "below" ? `has ${m.as}` : "level not stated"}
      </span>
    );
  }
  return (
    <span className="inline-flex items-center rounded-md px-2 py-0.5 text-ink-3">
      <span className="sr-only">Missing: </span>
      <span className="line-through decoration-1">{m.label}</span>
    </span>
  );
}

/** A certificate asked, as a small mark: solid when held (theirs as their CV writes it beside it when it reads
 * otherwise), dashed when they hold one near it (a course of its curriculum), struck through when missing. */
export function CertificateMark({ m }: { m: CertificateMatch }) {
  if (m.state === "has") {
    return (
      <span
        className="inline-flex items-center gap-1 rounded-md bg-accent-soft px-2 py-0.5 font-semibold text-accent"
        title={m.as}
      >
        <Check />
        {m.certificate}
        {m.as && !m.as.toLowerCase().includes(m.certificate.toLowerCase()) && (
          <span className="max-w-48 truncate font-normal text-ink-2">({m.as})</span>
        )}
      </span>
    );
  }
  if (m.state === "near") {
    return (
      <span
        className="inline-flex items-center gap-1 rounded-md border border-dashed border-[var(--rule-strong)] px-2 py-0.5 text-ink-2"
        title={m.as}
      >
        <span className="sr-only">Not {m.certificate}, but near it: </span>
        <span aria-hidden>{m.certificate}:</span> <span className="max-w-48 truncate">has {m.as}</span>
      </span>
    );
  }
  return (
    <span className="inline-flex items-center rounded-md px-2 py-0.5 text-ink-3">
      <span className="sr-only">Missing: </span>
      <span className="line-through decoration-1">{m.certificate}</span>
    </span>
  );
}

/** "Has 2 of 3 must-haves · 1 of 2 pluses", then a mark per skill asked, must-haves first, then per language and
 * certificate asked. */
export default function Matched({ match }: { match: Match }) {
  const counts = [
    match.must > 0 && `${match.must_had} of ${match.must} must-have${match.must === 1 ? "" : "s"}`,
    match.nice > 0 && `${match.nice_had} of ${match.nice} plus${match.nice === 1 ? "" : "es"}`,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="mt-3">
      {counts && <p className="mb-1.5 text-sm font-semibold text-ink">Has {counts}</p>}
      <ul className="flex flex-wrap gap-1.5 text-sm">
        {match.skills.map((m) => (
          <li key={`${m.level}:${m.skill}`}>
            <SkillMark m={m} />
          </li>
        ))}
        {(match.languages ?? []).map((m) => (
          <li key={`language:${m.label}`}>
            <LanguageMark m={m} />
          </li>
        ))}
        {(match.certificates ?? []).map((m) => (
          <li key={`certificate:${m.certificate}`}>
            <CertificateMark m={m} />
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Where the CV shows the skills had: one entry per skill, the newest, must-haves first, at most `max` lines. */
export function Shown({ match, max = 3 }: { match: Match; max?: number }) {
  const lines = match.skills.filter((m) => m.state === "has" && m.evidence?.length).slice(0, max);
  if (!lines.length) return null;
  return (
    <ul className="mt-2 space-y-0.5 text-sm leading-6 text-ink-2">
      {lines.map((m) => {
        const e = m.evidence![0];
        return (
          <li className="truncate" key={m.skill}>
            <span className="font-semibold text-ink">{m.skill}</span>
            <span className="text-ink-3"> · {[KIND[e.kind], when(e)].filter(Boolean).join(", ")} · </span>
            {e.title}
          </li>
        );
      })}
    </ul>
  );
}
