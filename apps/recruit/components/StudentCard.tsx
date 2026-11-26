import Link from "next/link";
import Matched, { Shown } from "@/components/Matched";
import { ChevronIcon } from "@/components/ui";
import { schoolLabel, statusLabel, yearLabel } from "@/lib/labels";
import type { Ask, Card } from "@/lib/retrieval";

const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();
const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** The student page, opened with the search's skills and certificates (it then shows what they have of them, and
 * where). */
export function profileHref(id: string, ask?: Ask): string {
  const params = new URLSearchParams();
  for (const k of ask?.must ?? []) params.append("must", k);
  for (const k of ask?.nice ?? []) params.append("nice", k);
  for (const k of ask?.cert ?? []) params.append("cert", k);
  for (const k of ask?.certNice ?? []) params.append("cert_nice", k);
  const query = params.toString();
  return `/students/${id}${query ? `?${query}` : ""}`;
}

/** A student card, the width of the list: what they study and where, their name, and who they are in a few lines (the
 * profile summary, else the CV's headline). With a search that asks for skills: what they have of each, near or
 * missing, and the CV's entries that show it. Where they live and the size of their record sit at the side (at the
 * foot on phones). The whole card opens the profile (the name's link covers it). */
export default function StudentCard({ s, i, wanted, ask }: { s: Card; i: number; wanted: Set<string>; ask?: Ask }) {
  const school = schoolLabel(s.school, s.school_name);
  // The service names the skills asked for by concept ("Java (computer programming)" is "Java"); the words searched
  // still count for a skill it didn't link.
  const asked = new Set([...(s.asked_skills ?? []), ...wanted].map(fold));
  const matched = s.skills.filter((k) => asked.has(fold(k)));
  const about = s.summary || s.headline;
  const record = [
    s.experiences && plural(s.experiences, "role", "roles"),
    s.projects && plural(s.projects, "project", "projects"),
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className="rise" style={{ ["--i" as string]: i + 2 }}>
      <div className="glass row-link relative grid gap-4 rounded-2xl p-5 md:grid-cols-[minmax(0,1fr)_13rem] md:gap-6 md:p-6">
        <div className="min-w-0">
          <p className="caption">
            {[statusLabel(s.academic_status), yearLabel(s.study_year), school].filter(Boolean).join(" · ") || "Student"}
          </p>
          <h2 className="display mt-1.5 text-xl font-semibold leading-snug text-ink">
            <Link
              className="row-name outline-none after:absolute after:inset-0 after:rounded-2xl after:content-[''] focus-visible:after:outline-2 focus-visible:after:outline-[var(--accent)]"
              href={profileHref(s.job_id, ask)}
            >
              {s.name || "Student"}
            </Link>
          </h2>
          {about && (
            <p
              className={`mt-2 text-[0.9375rem] leading-7 text-ink-2 ${s.match ? "line-clamp-2" : "line-clamp-3"}`}
              title={about}
            >
              {about}
            </p>
          )}
          {s.match ? (
            <>
              <Matched match={s.match} />
              <Shown match={s.match} />
            </>
          ) : (
            matched.length > 0 && (
              <p className="mt-2 text-sm font-semibold leading-6 text-accent">{matched.join(" · ")}</p>
            )
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3 border-t border-rule pt-3 text-sm md:flex-col md:flex-nowrap md:items-stretch md:justify-center md:border-l md:border-t-0 md:pl-6 md:pt-0">
          <p className="num min-w-0 flex-1 truncate text-ink-3 md:flex-none">
            {[s.city, record].filter(Boolean).join(" · ")}
          </p>
          <span aria-hidden className="inline-flex shrink-0 items-center gap-1 font-semibold text-accent">
            <span className="hidden md:inline">View profile</span>
            <ChevronIcon className="row-go" />
          </span>
        </div>
      </div>
    </li>
  );
}
