import { notFound } from "next/navigation";
import type { ReactNode } from "react";
import BackLink from "@/components/BackLink";
import Matched, { when } from "@/components/Matched";
import Shell from "@/components/Shell";
import SkillGraph, { type GraphEntry } from "@/components/SkillGraph";
import {
  buttonPrimary,
  DownloadIcon,
  GitHubIcon,
  GlobeIcon,
  LinkedInIcon,
  MailIcon,
  OpenIcon,
  Section,
} from "@/components/ui";
import { requireRecruiter } from "@/lib/auth";
import { month, period, schoolLabel, statusLabel, yearLabel } from "@/lib/labels";
import { student, type Match } from "@/lib/retrieval";

export const dynamic = "force-dynamic";

const ACTIVITY: Record<string, string> = {
  association: "Club",
  volunteering: "Volunteering",
  competition: "Competition",
  award: "Award",
  training: "Training",
  publication: "Publication",
};

/** A dated entry: the dates in the gutter, then what, where, and the details. `shows`: the skills of the search it was
 * opened from that this entry names (marked in the accent, and the "For your search" panel links here by `id`). */
function Entry({
  id,
  title,
  meta,
  when,
  shows,
  children,
}: {
  id?: string;
  title: ReactNode;
  meta?: ReactNode;
  when?: string | null;
  shows?: string[];
  children?: ReactNode;
}) {
  return (
    <li
      className="grid scroll-mt-28 gap-x-6 gap-y-1 border-t border-rule py-4 first:border-t-0 first:pt-0 last:pb-0 sm:grid-cols-[8rem_minmax(0,1fr)]"
      id={id}
    >
      <p className="num pt-0.5 text-sm text-ink-3">{when ?? ""}</p>
      <div className={`min-w-0 ${shows?.length ? "border-l-2 border-[var(--accent)] pl-3" : ""}`}>
        <h3 className="text-[1.0625rem] font-semibold leading-snug text-ink">{title}</h3>
        {meta && <p className="mt-0.5 text-[0.9375rem] text-ink-2">{meta}</p>}
        {shows && shows.length > 0 && (
          <p className="mt-1 text-sm font-semibold text-accent">Shows {shows.join(", ")}</p>
        )}
        {children}
      </div>
    </li>
  );
}

const ANCHOR = { job: "x", project: "p", activity: "a" } as const;
const CERT_KIND = { exam: "exam", course: "course", language: "language test", licence: "licence" } as const;

/** Each skill of the search the profile was opened from: what the student has of it, for how long, and the entries
 * below that show it (links to them). */
function ForSearch({ match }: { match: Match }) {
  return (
    <Section i={1} title="For your search">
      <Matched match={match} />
      <ul className="mt-4 space-y-3 border-t border-rule pt-4 text-[0.9375rem] leading-relaxed">
        {match.skills.map((m) => (
          <li key={`${m.level}:${m.skill}`}>
            <span className="font-semibold text-ink">{m.skill}</span>
            <span className="text-ink-3"> · {m.level === "must" ? "must-have" : "a plus"}</span>
            {m.state === "has" ? (
              <>
                <span className="text-ink-2">
                  {m.as && <> · listed as {m.as}</>}
                  {m.via && <> · attested by {m.via}</>}
                  {m.years ? (
                    <>
                      {" "}
                      · about {m.years} {m.years === 1 ? "year" : "years"}
                    </>
                  ) : null}
                  {m.last_used && <> · last used {month(m.last_used)}</>}
                </span>
                {m.evidence && m.evidence.length > 0 ? (
                  <span className="block text-ink-2">
                    In{" "}
                    {m.evidence.map((e, i) => (
                      <span key={`${e.kind}${e.index}`}>
                        {i > 0 && ", "}
                        <a
                          className="text-ink underline decoration-[var(--rule-strong)] underline-offset-4 hover:decoration-[var(--accent)]"
                          href={`#${ANCHOR[e.kind]}${e.index}`}
                        >
                          {e.title}
                        </a>
                        {when(e) && <span className="text-ink-3"> ({when(e)})</span>}
                      </span>
                    ))}
                  </span>
                ) : (
                  <span className="block text-ink-3">Listed in their skills; no job or project names it.</span>
                )}
              </>
            ) : m.state === "near" ? (
              <span className="block text-ink-2">Not in the CV, but {m.as}, which is near it, is.</span>
            ) : m.state === "related" ? (
              <span className="block text-ink-2">
                Not listed as a skill, but what their CV describes is close to it.
              </span>
            ) : (
              <span className="block text-ink-3">Not in the CV.</span>
            )}
          </li>
        ))}
      </ul>
    </Section>
  );
}

const Bullets = ({ items }: { items?: string[] }) =>
  items?.length ? (
    <ul className="mt-2 space-y-1.5 text-[0.9375rem] leading-relaxed text-ink-2">
      {items.map((b, i) => (
        <li
          className="relative pl-4 before:absolute before:left-0 before:top-[0.65em] before:h-1.5 before:w-1.5 before:rounded-full before:bg-[var(--rule-strong)]"
          key={i}
        >
          {b}
        </li>
      ))}
    </ul>
  ) : null;

/** Technologies as a quiet line of text, not badges. */
const Stack = ({ items }: { items?: string[] }) =>
  items?.length ? <p className="mt-2 text-sm leading-relaxed text-ink-3">{items.join(" · ")}</p> : null;

function safeUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  const full = /^https?:\/\//i.test(url) ? url : `https://${url}`;
  try {
    const parsed = new URL(full);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

const shortUrl = (url: string) => url.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "");
const link =
  "text-ink underline decoration-[var(--rule-strong)] underline-offset-4 transition-colors hover:decoration-[var(--accent)]";

const many = (v: string | string[] | undefined) => (Array.isArray(v) ? v : v ? [v] : []).filter(Boolean).slice(0, 8);

export default async function StudentPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{
    must?: string | string[];
    nice?: string | string[];
    cert?: string | string[];
    cert_nice?: string | string[];
  }>;
}) {
  const who = await requireRecruiter();
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/i.test(id)) notFound();
  const search = await searchParams;
  const s = await student(who.email, id, {
    must: many(search.must),
    nice: many(search.nice),
    cert: many(search.cert),
    certNice: many(search.cert_nice),
  });
  if (s === null) notFound();
  if (s === "limited") {
    return (
      <Shell who={who}>
        <p className="glass-quiet mt-10 rounded-2xl px-6 py-16 text-center text-lg text-ink-2">
          You have opened a lot of profiles in the last hour. Try again a little later.
        </p>
      </Shell>
    );
  }
  const p = s.profile;
  const contact = p.metadata.contact ?? {};
  const links = (
    [
      ["GitHub", s.site.github_url ?? contact.github_url, GitHubIcon],
      ["LinkedIn", s.site.linkedin_url ?? contact.linkedin_url, LinkedInIcon],
      ["Portfolio", contact.portfolio_url, GlobeIcon],
    ] as const
  )
    .map(([label, url, Icon]) => ({ label, url: safeUrl(url), Icon }))
    .filter((x): x is typeof x & { url: string } => Boolean(x.url));
  const school = schoolLabel(s.school, s.school_name);
  const skills = p.skills.filter((k) => k.explicit);
  const facts = [statusLabel(s.academic_status), yearLabel(s.study_year), school, s.city].filter(Boolean).join(" · ");
  // The search's skills each entry shows: "x0" (the first job) → ["Flutter", "Firebase"].
  const shows: Record<string, string[]> = {};
  for (const m of s.match?.skills ?? []) {
    for (const e of m.evidence ?? []) (shows[`${ANCHOR[e.kind]}${e.index}`] ??= []).push(m.skill);
  }
  // The graph's left side: every job, project and activity, with what it says (to find the skills it names).
  const entries: GraphEntry[] = [
    ...p.experiences.map((e, i) => ({
      id: `x${i}`,
      kind: "Job",
      title: [e.title, e.company].filter(Boolean).join(" · ") || "Role",
      when: period(e.start_date, e.end_date, e.is_current),
      techs: e.technologies ?? [],
      text: [...(e.responsibilities ?? []), ...(e.achievements ?? [])].join(" "),
    })),
    ...p.projects.map((e, i) => ({
      id: `p${i}`,
      kind: "Project",
      title: e.name ?? "Project",
      when: period(e.start_date, e.end_date),
      techs: e.technologies ?? [],
      text: [e.role, e.description].filter(Boolean).join(" "),
    })),
    ...p.activities.map((e, i) => ({
      id: `a${i}`,
      kind: ACTIVITY[e.kind] ?? "Activity",
      title: e.name ?? e.organization ?? "Activity",
      when: period(e.start_date, e.end_date, e.is_current),
      techs: [],
      text: [e.role, e.organization, e.description].filter(Boolean).join(" "),
    })),
  ];

  return (
    <Shell who={who}>
      <div className="pt-5">
        <BackLink />
      </div>

      {/* The header carries what a recruiter acts on first: the CV and their public profiles, then how to reach them. */}
      <header className="glass rise mt-2 rounded-2xl p-5 sm:p-7" style={{ ["--i" as string]: 0 }}>
        <div className="flex flex-wrap items-start justify-between gap-5">
          <div className="min-w-0 flex-1">
            {facts && <p className="caption">{facts}</p>}
            <h1 className="display mt-2 text-3xl font-semibold leading-tight text-ink sm:text-4xl">{s.name}</h1>
            {s.headline && <p className="mt-2 max-w-3xl text-lg text-ink-2">{s.headline}</p>}
          </div>
          {(links.length > 0 || s.has_file) && (
            <div className="flex flex-wrap items-center gap-2">
              {/* Their public profiles, one tap each: the mark says where, the arrow that it opens a new tab. */}
              {links.map(({ label, url, Icon }) => (
                <a
                  aria-label={`${label}: ${shortUrl(url)} (opens in a new tab)`}
                  className="glass group inline-flex h-11 items-center gap-1.5 rounded-xl px-3.5 text-ink transition-transform duration-300 hover:-translate-y-px"
                  href={url}
                  key={label}
                  rel="noopener noreferrer nofollow"
                  target="_blank"
                  title={shortUrl(url)}
                >
                  <Icon height="20" width="20" />
                  <OpenIcon className="text-ink-3 transition-colors group-hover:text-accent" height="14" width="14" />
                </a>
              ))}
              {s.has_file && (
                <a className={buttonPrimary} download href={`/api/students/${s.job_id}/file?download=1`}>
                  <DownloadIcon /> Download CV
                </a>
              )}
            </div>
          )}
        </div>
        {(s.email || contact.phone) && (
          <ul className="mt-5 flex flex-wrap gap-x-7 gap-y-2 border-t border-rule pt-4 text-[0.9375rem]">
            {s.email && (
              <li>
                <a className={`inline-flex items-center gap-2 ${link}`} href={`mailto:${s.email}`}>
                  <MailIcon className="text-accent" />
                  {s.email}
                </a>
              </li>
            )}
            {contact.phone && <li className="num text-ink-2">{contact.phone}</li>}
          </ul>
        )}
        {p.summaries.profile && (
          <p className="mt-5 max-w-4xl border-t border-rule pt-4 text-[1.0625rem] leading-relaxed text-ink">
            {p.summaries.profile}
          </p>
        )}
      </header>

      <div className="grid gap-6 pt-6 lg:grid-cols-[minmax(0,1fr)_19rem]">
        <div className="min-w-0 space-y-6">
          {s.match && s.match.skills.length + (s.match.certificates?.length ?? 0) > 0 && <ForSearch match={s.match} />}

          {p.experiences.length > 0 && (
            <Section aside={p.experiences.length} i={1} title="Experience">
              <ul>
                {p.experiences.map((e, i) => (
                  <Entry
                    id={`x${i}`}
                    key={i}
                    meta={[e.company, e.location?.city ?? e.location?.raw].filter(Boolean).join(" · ")}
                    shows={shows[`x${i}`]}
                    title={e.title ?? e.company ?? "Role"}
                    when={period(e.start_date, e.end_date, e.is_current)}
                  >
                    <Bullets items={[...(e.responsibilities ?? []), ...(e.achievements ?? [])]} />
                    <Stack items={e.technologies} />
                  </Entry>
                ))}
              </ul>
            </Section>
          )}

          {p.projects.length > 0 && (
            <Section aside={p.projects.length} i={2} title="Projects">
              <ul>
                {p.projects.map((e, i) => {
                  const url = safeUrl(e.url);
                  return (
                    <Entry
                      id={`p${i}`}
                      key={i}
                      meta={e.role}
                      shows={shows[`p${i}`]}
                      when={period(e.start_date, e.end_date)}
                      title={
                        url ? (
                          <a className={link} href={url} rel="noopener noreferrer nofollow" target="_blank">
                            {e.name ?? "Project"}
                          </a>
                        ) : (
                          (e.name ?? "Project")
                        )
                      }
                    >
                      {e.description && (
                        <p className="mt-2 text-[0.9375rem] leading-relaxed text-ink-2">{e.description}</p>
                      )}
                      <Stack items={e.technologies} />
                    </Entry>
                  );
                })}
              </ul>
            </Section>
          )}

          {p.education.length > 0 && (
            <Section i={3} title="Education">
              <ul>
                {p.education.map((e, i) => (
                  <Entry
                    key={i}
                    meta={[e.field_of_study, e.grade].filter(Boolean).join(" · ")}
                    title={[e.degree, e.institution].filter(Boolean).join(", ") || "Studies"}
                    when={period(e.start_date, e.end_date)}
                  />
                ))}
              </ul>
            </Section>
          )}

          {skills.length > 0 && (
            <Section aside={skills.length} i={4} title="Skills, and where they were used">
              <SkillGraph
                entries={entries}
                skills={skills.map((k) => ({ name: k.name, aliases: k.aliases ?? [], years: k.years_estimated }))}
              />
            </Section>
          )}

          {p.activities.length > 0 && (
            <Section i={5} title="Activities">
              <ul>
                {p.activities.map((e, i) => (
                  <Entry
                    id={`a${i}`}
                    key={i}
                    meta={[ACTIVITY[e.kind] ?? e.kind, e.role, e.organization].filter(Boolean).join(" · ")}
                    shows={shows[`a${i}`]}
                    title={e.name ?? e.organization ?? ACTIVITY[e.kind] ?? "Activity"}
                    when={period(e.start_date, e.end_date, e.is_current)}
                  >
                    {e.description && (
                      <p className="mt-2 text-[0.9375rem] leading-relaxed text-ink-2">{e.description}</p>
                    )}
                  </Entry>
                ))}
              </ul>
            </Section>
          )}
        </div>

        <aside className="space-y-6 lg:sticky lg:top-24 lg:self-start">
          {p.languages.length > 0 && (
            <Section i={1} title="Languages">
              <ul className="space-y-1.5">
                {p.languages.map((l) => (
                  <li className="flex items-baseline justify-between gap-3 text-[0.9375rem] text-ink" key={l.language}>
                    <span>{l.language}</span>
                    <span className="num text-sm text-ink-3">{l.cefr ?? l.proficiency ?? l.raw ?? ""}</span>
                  </li>
                ))}
              </ul>
            </Section>
          )}

          {p.certifications.length > 0 && (
            <Section i={2} title="Certifications">
              <ul className="space-y-3">
                {p.certifications.map((c, i) => {
                  const url = safeUrl(c.credential_url);
                  // The catalogue's name when the CV writes it otherwise ("MS900 certificate": Microsoft 365 Fundamentals).
                  const known =
                    c.known && c.known.name.toLowerCase() !== c.name.toLowerCase()
                      ? [c.known.name, c.known.short].filter(Boolean).join(", ")
                      : null;
                  return (
                    <li className="text-[0.9375rem] text-ink" key={i}>
                      {c.name}
                      {known && <span className="block text-sm text-ink-2">{known}</span>}
                      {(c.issuer || c.issue_date || c.known) && (
                        <span className="block text-sm text-ink-3">
                          {[c.issuer ?? c.known?.issuer, c.issue_date, c.known && CERT_KIND[c.known.kind]]
                            .filter(Boolean)
                            .join(" · ")}
                        </span>
                      )}
                      {url && (
                        <a
                          className="text-sm font-semibold text-accent hover:underline"
                          href={url}
                          rel="noopener noreferrer"
                          target="_blank"
                        >
                          Verify{c.credential_id ? ` ${c.credential_id}` : ""} <span aria-hidden>↗</span>
                        </a>
                      )}
                    </li>
                  );
                })}
              </ul>
            </Section>
          )}
        </aside>
      </div>
    </Shell>
  );
}
