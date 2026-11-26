import Link from "next/link";
import { notFound } from "next/navigation";
import { deleteSponsorAction } from "@/app/content-actions";
import ConfirmButton from "@/components/ConfirmButton";
import Shell from "@/components/Shell";
import SponsorBooks from "@/components/SponsorBooks";
import SponsorChips, { isThisYear, type SponsorFacts } from "@/components/SponsorChips";
import SponsorForm from "@/components/SponsorForm";
import SponsorLogo from "@/components/SponsorLogo";
import SponsorRecruiting from "@/components/SponsorRecruiting";
import { Empty, Panel } from "@/components/ui";
import { requireAdmin } from "@/lib/auth";
import { bookCounts } from "@/lib/books";
import { CURRENT_EDITION, getSponsor, type Sponsor } from "@/lib/content";
import { recruiters, recruitSponsors } from "@/lib/recruit";

export const dynamic = "force-dynamic";

const tierName = (tier: string) => tier.charAt(0) + tier.slice(1).toLowerCase();

/** Its recruiting and books at a glance, for the header; empty when the extractor's database is down. */
async function factsOf(id: number): Promise<SponsorFacts> {
  try {
    const [records, people, counts] = await Promise.all([recruitSponsors(), recruiters(), bookCounts()]);
    return {
      described: Boolean(records.find((r) => r.sponsor_id === id)?.description?.trim()),
      recruiters: people.filter((p) => p.sponsor_id === id).length,
      books: counts.get(id),
    };
  } catch {
    return {};
  }
}

/**
 * One page per sponsor (2026-11-13): how it shows on the site, its recruiting (this year's sponsors) and its PFE
 * books, then deleting it. /sponsors/new adds one (?partner=1: as this year's partner, from the list's empty slot).
 */
export default async function SponsorPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ saved?: string; error?: string; book?: string; partner?: string }>;
}) {
  const email = await requireAdmin();
  const [{ id }, { saved, error: actionError, book, partner }] = await Promise.all([params, searchParams]);
  const isNew = id === "new";
  if (!isNew && !/^\d+$/.test(id)) notFound();
  let sponsor: Sponsor | null = null;
  let error: string | null = null;
  if (!isNew) {
    try {
      sponsor = await getSponsor(Number(id));
    } catch (e) {
      error = (e as Error).message;
    }
    if (!sponsor && !error) notFound();
  }
  const makePartner = partner === "1";
  const initial = saved
    ? {
        ok: `Added. ${saved === "live" ? "It's live on the site if published." : "If published, the site shows it within a day."}`,
      }
    : actionError
      ? { error: "The sponsor couldn't be deleted. Try again in a moment." }
      : undefined;
  const thisYear = sponsor ? isThisYear(sponsor) : false;
  const facts = sponsor && thisYear ? await factsOf(sponsor.id) : {};
  const siteUrl = (process.env.SITE_URL || "https://pyfac.com").replace(/\/$/, "");

  return (
    <Shell current="/sponsors" email={email}>
      <p className="mb-3 text-sm">
        <Link className="text-blue-200/70 hover:text-white" href="/sponsors">
          ← Sponsors
        </Link>
      </p>
      {sponsor ? (
        <header className="mb-6 flex flex-wrap items-center gap-4">
          <SponsorLogo size="lg" sponsor={sponsor} />
          <div className="min-w-0">
            <h1 className="text-3xl font-light text-blue-50">{sponsor.name}</h1>
            <p className="mb-2 text-sm text-[var(--muted)]">
              {tierName(sponsor.tier)} · PYFAC {sponsor.edition}
              {sponsor.edition < CURRENT_EDITION &&
                (sponsor.is_current ? ` · also a PYFAC ${CURRENT_EDITION} sponsor` : " · former sponsor only")}
            </p>
            <SponsorChips facts={facts} sponsor={sponsor} />
          </div>
        </header>
      ) : (
        <h1 className="mb-6 text-3xl font-light text-blue-50">
          {makePartner ? `Add PYFAC ${CURRENT_EDITION}'s partner` : "Add a sponsor"}
        </h1>
      )}

      {error ? (
        <Panel title="Not available" meta={error}>
          <Empty>The site&rsquo;s database can&rsquo;t be reached right now.</Empty>
        </Panel>
      ) : (
        <>
          {sponsor && (
            <nav
              aria-label="On this page"
              className="sticky top-2 z-10 mb-6 flex flex-wrap gap-1 rounded-xl border border-white/5 bg-[#02040a]/80 p-1 text-sm backdrop-blur"
            >
              {[
                ["#site", "On the site"],
                ...(thisYear
                  ? [
                      ["#recruiting", "Recruiting"],
                      ["#books", "PFE books"],
                    ]
                  : []),
                ["#delete", "Delete"],
              ].map(([href, label]) => (
                <a
                  className="rounded-lg px-3 py-1.5 text-blue-200/80 hover:bg-white/5 hover:text-white"
                  href={href}
                  key={href}
                >
                  {label}
                </a>
              ))}
            </nav>
          )}
          <div className="space-y-6">
            <div className="scroll-mt-16" id="site">
              <Panel meta="logo, tier and what the site shows" title={isNew ? "New sponsor" : "On the site"}>
                {makePartner && (
                  <p className="mb-4 text-sm text-cyan-100">
                    {sponsor ? "Set as this year's partner below: " : ""}the partner gets its own card on the home page
                    and a page at pyfac.com/partner. Fill in the partner headline and intro, then save.
                  </p>
                )}
                <SponsorForm
                  currentEdition={CURRENT_EDITION}
                  initial={initial}
                  makePartner={makePartner}
                  siteUrl={siteUrl}
                  sponsor={sponsor}
                />
              </Panel>
            </div>

            {sponsor && thisYear && (
              <>
                <section className="scroll-mt-16 space-y-6" id="recruiting">
                  <h2 className="pt-2 text-sm uppercase tracking-[0.2em] text-cyan-300/80">Recruiting</h2>
                  <SponsorRecruiting email={email} sponsor={sponsor} />
                </section>
                <div className="scroll-mt-16" id="books">
                  <SponsorBooks email={email} note={book} sponsor={sponsor} />
                </div>
              </>
            )}
            {sponsor && !thisYear && (
              <Panel title="Recruiting and PFE books">
                <Empty>
                  Only PYFAC {CURRENT_EDITION}&rsquo;s sponsors recruit and have PFE books. Choose &ldquo;Also a sponsor
                  this year&rdquo; above and save to set them up.
                </Empty>
              </Panel>
            )}

            {sponsor && (
              <div className="scroll-mt-16" id="delete">
                <Panel title="Delete" meta="removes it from the site and the database">
                  <form action={deleteSponsorAction}>
                    <input name="id" type="hidden" value={sponsor.id} />
                    <ConfirmButton
                      question={`Delete ${sponsor.name}? Its recruiters lose access too. To only hide it, untick Published instead.`}
                    >
                      Delete sponsor
                    </ConfirmButton>
                  </form>
                </Panel>
              </div>
            )}
          </div>
        </>
      )}
    </Shell>
  );
}
