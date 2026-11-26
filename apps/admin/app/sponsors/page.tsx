import Link from "next/link";
import { choosePartnerAction, setSponsorCurrentAction } from "@/app/content-actions";
import Shell from "@/components/Shell";
import SponsorChips, { isThisYear, type SponsorFacts } from "@/components/SponsorChips";
import SponsorLogo from "@/components/SponsorLogo";
import { Empty, Panel } from "@/components/ui";
import { inputClass } from "@/components/fields";
import { requireAdmin } from "@/lib/auth";
import { bookCounts } from "@/lib/books";
import { CURRENT_EDITION, listSponsors, type Sponsor } from "@/lib/content";
import { sponsorPath } from "@/lib/paths";
import { recruiters, recruitSponsors } from "@/lib/recruit";

export const dynamic = "force-dynamic";

const tierName = (tier: string) => tier.charAt(0) + tier.slice(1).toLowerCase();

const button =
  "inline-flex h-10 cursor-pointer items-center rounded-lg bg-white/10 px-4 text-sm text-blue-50 hover:bg-white/15";

/** One sponsor: its logo, name and tier, and what's done or missing; the whole row opens its page. */
function Row({ sponsor: s, facts, children }: { sponsor: Sponsor; facts: SponsorFacts; children?: React.ReactNode }) {
  return (
    <li className="relative flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl px-3 py-3 transition-colors hover:bg-white/[0.04]">
      <SponsorLogo sponsor={s} />
      <div className="min-w-0 flex-1">
        <Link
          className="text-blue-50 after:absolute after:inset-0 after:rounded-xl hover:underline"
          href={sponsorPath(s.id)}
        >
          {s.name}
        </Link>
        <span className="ml-2 text-xs text-[var(--muted)]">
          {tierName(s.tier)}
          {s.edition < CURRENT_EDITION ? ` · from PYFAC ${s.edition}` : ""}
        </span>
        <div className="mt-1.5">
          <SponsorChips facts={facts} sponsor={s} />
        </div>
      </div>
      {/* Above the row's link, so it stays clickable. */}
      {children && <div className="relative z-10">{children}</div>}
    </li>
  );
}

/** This year's partner, or a slot that says there is none yet and offers both ways to fill it. */
function PartnerSlot({
  partner,
  facts,
  candidates,
}: {
  partner: Sponsor | null;
  facts: SponsorFacts;
  candidates: Sponsor[];
}) {
  if (partner) {
    return (
      <div className="mb-5 rounded-2xl border border-cyan-300/20 bg-cyan-300/[0.03] p-2">
        <p className="px-3 pt-2 text-xs uppercase tracking-[0.2em] text-cyan-300/80">Partner</p>
        <ul>
          <Row facts={facts} sponsor={partner} />
        </ul>
        {!partner.published && (
          <p className="px-3 pb-2 text-sm text-amber-100">
            Not published: the site shows no partner card or page until it is.
          </p>
        )}
      </div>
    );
  }
  return (
    <div className="mb-5 rounded-2xl border border-dashed border-cyan-300/25 p-5">
      <p className="text-xs uppercase tracking-[0.2em] text-cyan-300/80">Partner</p>
      <p className="mt-1 text-blue-50">No partner yet</p>
      <p className="mt-1 max-w-2xl text-sm text-[var(--muted)]">
        The site shows no partner card or Partner page until one is chosen and published.
      </p>
      <div className="mt-4 flex flex-wrap items-end gap-3">
        {candidates.length > 0 && (
          <form action={choosePartnerAction} className="flex flex-wrap items-end gap-2">
            <label className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
              One of this year&rsquo;s sponsors
              <select className={`${inputClass} w-56`} name="id">
                {candidates.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
            </label>
            <button className={button} type="submit">
              Make it the partner
            </button>
          </form>
        )}
        {candidates.length > 0 && <span className="pb-2.5 text-sm text-[var(--muted)]">or</span>}
        <Link className={button} href={`${sponsorPath("new")}?partner=1`}>
          Add the partner
        </Link>
      </div>
    </div>
  );
}

/** A former sponsor's quick switch: one of this year's sponsors too, or former only. */
function CurrentSwitch({ sponsor: s }: { sponsor: Sponsor }) {
  if (s.is_current_partner) return null;
  return (
    <form action={setSponsorCurrentAction}>
      <input name="id" type="hidden" value={s.id} />
      <input name="current" type="hidden" value={s.is_current ? "0" : "1"} />
      <button
        aria-label={`${s.is_current ? `Not a PYFAC ${CURRENT_EDITION} sponsor` : `Make a PYFAC ${CURRENT_EDITION} sponsor`}: ${s.name}`}
        className="cursor-pointer rounded-md px-2 py-1 text-xs text-blue-100 underline decoration-blue-300/40 underline-offset-4 hover:text-white"
        type="submit"
      >
        {s.is_current ? "Former only" : `Also PYFAC ${CURRENT_EDITION}`}
      </button>
    </form>
  );
}

export default async function Sponsors({
  searchParams,
}: {
  searchParams: Promise<{ deleted?: string; error?: string }>;
}) {
  const email = await requireAdmin();
  const { deleted, error: actionError } = await searchParams;
  let sponsors: Sponsor[] = [];
  let error: string | null = null;
  try {
    sponsors = await listSponsors();
  } catch (e) {
    error = (e as Error).message;
  }
  // Recruiting and books come from the extractor's database: without it the list still works, without those chips.
  const facts = new Map<number, SponsorFacts>();
  let recruitingDown = false;
  try {
    const [records, people, counts] = await Promise.all([recruitSponsors(), recruiters(), bookCounts()]);
    for (const s of sponsors) {
      facts.set(s.id, {
        described: Boolean(records.find((r) => r.sponsor_id === s.id)?.description?.trim()),
        recruiters: people.filter((p) => p.sponsor_id === s.id).length,
        books: counts.get(s.id),
      });
    }
  } catch {
    recruitingDown = true;
  }
  const factsOf = (s: Sponsor) => facts.get(s.id) ?? {};

  const thisYear = sponsors.filter(isThisYear);
  const partner = thisYear.find((s) => (s.edition === CURRENT_EDITION && s.is_partner) || s.is_current_partner) ?? null;
  const lineup = thisYear.filter((s) => s !== partner);
  const formerEditions = [...new Set(sponsors.filter((s) => s.edition < CURRENT_EDITION).map((s) => s.edition))];

  return (
    <Shell current="/sponsors" email={email}>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-light text-blue-50">Sponsors</h1>
          <p className="mt-1 max-w-2xl text-sm text-[var(--muted)]">
            Each sponsor&rsquo;s page holds how it shows on the site, its recruiting and its PFE books.
          </p>
        </div>
        <Link className={button} href={sponsorPath("new")}>
          Add a sponsor
        </Link>
      </div>
      {deleted && <p className="mb-4 text-sm text-emerald-200">Sponsor deleted.</p>}
      {actionError === "current" && (
        <p className="mb-4 text-sm text-rose-200">That change didn&rsquo;t save. Try again in a moment.</p>
      )}
      {actionError === "recruiters" && (
        <p className="mb-4 text-sm text-rose-200">
          Its recruiters couldn&rsquo;t be removed (the extractor&rsquo;s database didn&rsquo;t answer): they can still
          sign in to the recruiting site. Remove them on Recruiting, or try again in a moment.
        </p>
      )}
      {error ? (
        <Panel title="Not available" meta={error}>
          <Empty>
            The site&rsquo;s database can&rsquo;t be reached from the admin app
            {error.includes("not set") ? " yet: it needs CONTENT_DATABASE_URL" : ""}.
          </Empty>
        </Panel>
      ) : (
        <div className="space-y-6">
          <Panel
            meta={`${thisYear.length} ${thisYear.length === 1 ? "sponsor" : "sponsors"}`}
            title={`PYFAC ${CURRENT_EDITION}`}
          >
            {recruitingDown && (
              <p className="mb-4 text-sm text-amber-100">
                The extractor&rsquo;s database didn&rsquo;t answer: recruiting and PFE books aren&rsquo;t shown.
              </p>
            )}
            <PartnerSlot candidates={lineup} facts={partner ? factsOf(partner) : {}} partner={partner} />
            {lineup.length === 0 ? (
              <Empty>
                No PYFAC {CURRENT_EDITION} sponsors yet: until there is one, the site shows PYFAC{" "}
                {formerEditions[0] ?? CURRENT_EDITION - 1}&rsquo;s as former sponsors. Add one, or mark a former sponsor
                &ldquo;Also PYFAC {CURRENT_EDITION}&rdquo; below.
              </Empty>
            ) : (
              <ul className="-mx-3">
                {lineup.map((s) => (
                  <Row facts={factsOf(s)} key={s.id} sponsor={s}>
                    {s.edition < CURRENT_EDITION && <CurrentSwitch sponsor={s} />}
                  </Row>
                ))}
              </ul>
            )}
          </Panel>

          {formerEditions.map((edition) => {
            const former = sponsors.filter((s) => s.edition === edition);
            return (
              <Panel
                key={edition}
                meta={`${former.length} ${former.length === 1 ? "sponsor" : "sponsors"} · shown as former sponsors`}
                title={`PYFAC ${edition}`}
              >
                <ul className="-mx-3">
                  {former.map((s) => (
                    <Row facts={{}} key={s.id} sponsor={s}>
                      <CurrentSwitch sponsor={s} />
                    </Row>
                  ))}
                </ul>
              </Panel>
            );
          })}
        </div>
      )}
    </Shell>
  );
}
