import Link from "next/link";
import { removeRecruiterAction } from "@/app/recruit-actions";
import ConfirmButton from "@/components/ConfirmButton";
import LogView from "@/components/LogView";
import { TierSharesForm } from "@/components/RecruitForms";
import Shell from "@/components/Shell";
import { Panel } from "@/components/ui";
import { requireAdmin } from "@/lib/auth";
import { sponsorPath } from "@/lib/paths";
import { CURRENT_EDITION, listSponsors, TIERS, type Sponsor } from "@/lib/content";
import { parseFilter, readLogOrError } from "@/lib/logs";
import { recruiters, recruitSponsors, tierShares, type Recruiter, type RecruitSponsor } from "@/lib/recruit";

export const dynamic = "force-dynamic";

export default async function Recruiting({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const email = await requireAdmin();
  const filter = parseFilter(await searchParams);
  let sponsors: Sponsor[] = [];
  let records: RecruitSponsor[] = [];
  let people: Recruiter[] = [];
  let shares: Partial<Record<(typeof TIERS)[number], number>> = {};
  let error: string | null = null;
  const reading = readLogOrError("recruit", filter);
  try {
    const [all, r, p, t] = await Promise.all([listSponsors(), recruitSponsors(), recruiters(), tierShares()]);
    sponsors = all.filter((s) => s.edition === CURRENT_EDITION || s.is_current);
    [records, people] = [r, p];
    shares = Object.fromEntries(t.map((x) => [x.tier, x.pool_percent]));
  } catch (e) {
    error = (e as Error).message;
  }
  const log = await reading;
  const names = new Map(records.map((r) => [r.sponsor_id, r.name]));
  // Recruiters of a sponsor this page no longer lists (deleted, or not this year's): normally removed with it, listed
  // here when that failed, so they can always be removed.
  const listed = new Set(sponsors.map((s) => s.id));
  const leftover = error ? [] : people.filter((p) => !listed.has(p.sponsor_id));
  return (
    <Shell current="/recruiting" email={email}>
      <h1 className="mb-2 text-3xl font-light text-blue-50">Recruiting</h1>
      <p className="mb-6 max-w-3xl text-sm leading-6 text-[var(--muted)]">
        Recruiters sign in to the recruiting site with Google and see a share of the students: the ones closest to their
        sponsor&apos;s description. Neither the share nor the description is ever shown to the sponsor.
      </p>
      {error && <p className="mb-6 text-sm text-rose-200">{error}</p>}
      <div className="space-y-6">
        <Panel meta="of every student with a reviewed resume" title="Share of students per tier">
          <TierSharesForm shares={shares} />
        </Panel>

        <p className="text-sm text-[var(--muted)]">
          Each sponsor&rsquo;s description, recruiters and email domains are on its page in{" "}
          <Link
            className="text-blue-100 underline decoration-blue-300/40 underline-offset-4 hover:text-white"
            href="/sponsors"
          >
            Sponsors
          </Link>
          {sponsors.length > 0 && (
            <>
              :{" "}
              {sponsors.map((s, i) => (
                <span key={s.id}>
                  {i > 0 && ", "}
                  <Link className="text-blue-100 hover:text-white" href={`${sponsorPath(s.id)}#recruiting`}>
                    {s.name}
                  </Link>
                </span>
              ))}
            </>
          )}
          .
        </p>

        {leftover.length > 0 && (
          <Panel
            meta="their sponsor was deleted or is no longer this year's: they can still sign in"
            title="Recruiters left over"
          >
            <ul className="divide-y divide-white/5 text-sm">
              {leftover.map((p) => (
                <li className="flex flex-wrap items-center justify-between gap-4 py-3" key={p.email}>
                  <span>
                    <span className="text-blue-50">{p.email}</span>
                    <span className="text-[var(--muted)]">
                      {" "}
                      ({names.get(p.sponsor_id) ?? `sponsor ${p.sponsor_id}`})
                    </span>
                  </span>
                  <form action={removeRecruiterAction}>
                    <input name="email" type="hidden" value={p.email} />
                    <input name="sponsor_id" type="hidden" value={p.sponsor_id} />
                    <ConfirmButton question={`Remove ${p.email}? They lose access at their next click.`}>
                      Remove
                    </ConfirmButton>
                  </form>
                </li>
              ))}
            </ul>
          </Panel>
        )}

        <LogView
          error={log.error}
          filter={filter}
          page={log.page}
          path="/recruiting"
          source="recruit"
          sponsors={names}
          title="Recruiter activity"
        />
      </div>
    </Shell>
  );
}
