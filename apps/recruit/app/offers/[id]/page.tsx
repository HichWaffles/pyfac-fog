import Link from "next/link";
import { notFound } from "next/navigation";
import AutoSubmit from "@/components/AutoSubmit";
import Shell from "@/components/Shell";
import StudentCard from "@/components/StudentCard";
import { buttonPrimary, buttonQuiet } from "@/components/ui";
import { requireRecruiter } from "@/lib/auth";
import { yearLabel } from "@/lib/labels";
import { matchOffer, type Offer, type OfferMatch } from "@/lib/retrieval";

export const dynamic = "force-dynamic";

const CONTRACT: Record<string, string> = {
  pfe: "PFE",
  internship: "Internship",
  job: "Job",
  apprenticeship: "Apprenticeship",
  freelance: "Freelance",
  other: "Other",
};
const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();

/** What the offer asks for, each skill with the document's words for it on hover: what was read, not guessed. */
function Asks({ o }: { o: Offer }) {
  const quote = (skill: string) => o.requirements.find((r) => fold(r.skill) === fold(skill))?.quote;
  const chips = (items: string[], strong: boolean) =>
    items.map((k) => (
      <span
        className={`rounded-lg px-2.5 py-1 text-sm ${strong ? "bg-accent-soft font-semibold text-accent" : "border border-[var(--rule-strong)] text-ink-2"}`}
        key={k}
        title={quote(k) ? `“${quote(k)}”` : undefined}
      >
        {k}
      </span>
    ));
  return (
    <dl className="grid gap-3 text-sm">
      {o.wants.must.length > 0 && (
        <div>
          <dt className="caption mb-1.5">Needs</dt>
          <dd className="flex flex-wrap gap-1.5">{chips(o.wants.must, true)}</dd>
        </div>
      )}
      {o.wants.nice.length > 0 && (
        <div>
          <dt className="caption mb-1.5">A plus</dt>
          <dd className="flex flex-wrap gap-1.5">{chips(o.wants.nice, false)}</dd>
        </div>
      )}
      {o.wants.topics.length > 0 && (
        <div>
          <dt className="caption mb-1.5">About</dt>
          <dd className="text-ink-2">{o.wants.topics.join(" · ")}</dd>
        </div>
      )}
      {o.languages.length > 0 && (
        <div>
          <dt className="caption mb-1.5">Languages</dt>
          <dd className="text-ink-2">{o.languages.map((l) => l.value).join(" · ")}</dd>
        </div>
      )}
    </dl>
  );
}

/** Which years of study the ranking keeps: a tick per year, with how many of the students ranked are in it. `any` is
 * always sent, so unticking every year shows every year (rather than a PFE offer's 3rd year again). */
function Years({ id, year }: { id: string; year: NonNullable<OfferMatch["year"]> }) {
  const keys = Object.keys(year.counts).sort((a, b) => Number(a) - Number(b));
  if (!keys.length) return null;
  return (
    <form action={`/offers/${id}`} className="flex flex-wrap items-center gap-x-1 gap-y-2" id="years" method="get">
      <AutoSubmit formId="years" />
      <input name="year" type="hidden" value="any" />
      <span className="caption mr-2">Year</span>
      {keys.map((k) => (
        <label
          className="flex min-h-9 cursor-pointer items-center gap-2 rounded-lg px-2 py-1 text-[0.9375rem] text-ink-2 transition-colors hover:bg-accent-soft/60 hover:text-ink"
          key={k}
        >
          <input className="tick" defaultChecked={year.kept.includes(k)} name="year" type="checkbox" value={k} />
          {yearLabel(k)} <span className="num text-sm text-ink-3">{year.counts[k]}</span>
        </label>
      ))}
      <noscript>
        <button className={`${buttonQuiet} cursor-pointer`} type="submit">
          Apply
        </button>
      </noscript>
    </form>
  );
}

export default async function OfferPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ page?: string; saved?: string; error?: string; edit?: string; year?: string | string[] }>;
}) {
  const who = await requireRecruiter();
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/i.test(id)) notFound();
  const { page: pageParam, saved, error, edit, year: yearParam } = await searchParams;
  const page = Math.max(1, Math.min(1000, Number(pageParam) || 1));
  const years = (Array.isArray(yearParam) ? yearParam : yearParam ? [yearParam] : []).slice(0, 9);
  const data = await matchOffer(who.email, id, page, years);
  if (!data) notFound();
  const pageHref = (n: number) =>
    `/offers/${id}?${new URLSearchParams([["page", String(n)], ...years.map((y) => ["year", y])])}`;
  const o = data.offer;
  const pages = Math.max(1, Math.ceil(data.count / data.page_size));
  const wanted = new Set([...o.wants.must, ...o.wants.nice].map(fold));
  const facts = [
    o.role,
    o.contract && CONTRACT[o.contract],
    o.places && `${o.places} ${o.places === 1 ? "place" : "places"}`,
    o.duration,
    o.location,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <Shell who={who}>
      <p className="pt-8">
        <Link className="text-sm font-semibold text-accent" href="/offers">
          ← All offers
        </Link>
      </p>
      <div className="mt-4 grid gap-6 lg:grid-cols-[minmax(0,1fr)_22rem]">
        <section className="glass rise rounded-2xl p-5 sm:p-6" style={{ ["--i" as string]: 0 }}>
          <p className="caption">
            {[o.organization, o.ref && `Offer ${o.ref}`].filter(Boolean).join(" · ") || "Offer"}
          </p>
          <h1 className="display mt-2 text-3xl font-semibold leading-tight text-ink">{o.title}</h1>
          {facts && <p className="mt-1 text-ink-3">{facts}</p>}
          {o.summary && <p className="mt-4 max-w-prose leading-7 text-ink-2">{o.summary}</p>}
        </section>
        <section className="glass rise rounded-2xl p-5 sm:p-6" style={{ ["--i" as string]: 1 }}>
          <div className="mb-3 flex items-baseline justify-between gap-3">
            <h2 className="caption">What it asks for</h2>
            {!edit && (
              <Link className="text-sm font-semibold text-accent" href={`/offers/${o.id}?edit=1`}>
                Edit
              </Link>
            )}
          </div>
          {edit ? (
            <form action={`/api/offers/${o.id}/wants`} className="grid gap-3 text-sm" method="post">
              {(
                [
                  ["must", "Needs (all count first)", o.wants.must],
                  ["nice", "A plus", o.wants.nice],
                  ["topics", "About", o.wants.topics],
                ] as const
              ).map(([name, label, value]) => (
                <label className="grid gap-1 font-semibold text-ink" key={name}>
                  {label}
                  <input
                    className="h-10 rounded-xl border border-[var(--rule-strong)] bg-paper px-3 font-normal text-ink"
                    defaultValue={value.join(", ")}
                    name={name}
                    placeholder="Comma-separated"
                  />
                </label>
              ))}
              <div className="flex flex-wrap gap-2">
                <button className={`${buttonPrimary} cursor-pointer`} type="submit">
                  Save
                </button>
                {o.edited && (
                  <button className={`${buttonQuiet} cursor-pointer`} name="reset" type="submit" value="1">
                    Back to the document
                  </button>
                )}
                <Link className={buttonQuiet} href={`/offers/${o.id}`}>
                  Cancel
                </Link>
              </div>
            </form>
          ) : (
            <>
              <Asks o={o} />
              {o.edited && (
                <p className="mt-3 text-sm text-ink-3">Edited by your team. The document&apos;s own reading is kept.</p>
              )}
              {saved && <p className="mt-3 text-sm text-ink-2">Saved: the students below follow it.</p>}
              {error && <p className="mt-3 text-sm text-[#b42318]">That couldn&apos;t be saved. Try again.</p>}
            </>
          )}
        </section>
      </div>

      <div className="rise mt-8 flex flex-wrap items-baseline justify-between gap-3" style={{ ["--i" as string]: 2 }}>
        <h2 className="display text-2xl font-semibold text-ink">
          Best fits <span className="font-normal text-ink-3">among your {data.pool} students</span>
        </h2>
        {data.year && <Years id={o.id} year={data.year} />}
      </div>
      {data.year && data.year.kept.length > 0 && (
        <p className="rise mt-2 text-sm text-ink-3" style={{ ["--i" as string]: 2 }}>
          {data.year.preset ? "A PFE: " : ""}
          {data.year.kept.map((k) => yearLabel(k)?.replace(" year", "-year")).join(", ")} students
          {data.year.unknown > 0 && `, then ${data.year.unknown} whose CV doesn't give a year`}.
        </p>
      )}
      <ul className="mt-4 grid gap-3">
        {data.students.map((s, i) => (
          <StudentCard ask={o.wants} i={i} key={s.job_id} s={s} wanted={wanted} />
        ))}
      </ul>
      {pages > 1 && (
        <nav aria-label="Pages" className="mt-6 flex items-center justify-center gap-3 text-sm">
          {page > 1 ? (
            <Link className="rounded-lg px-3 py-2 font-semibold text-accent" href={pageHref(page - 1)}>
              ← Previous
            </Link>
          ) : (
            <span className="px-3 py-2 text-ink-3">← Previous</span>
          )}
          <span className="num text-ink-3">
            {page} / {pages}
          </span>
          {page < pages ? (
            <Link className="rounded-lg px-3 py-2 font-semibold text-accent" href={pageHref(page + 1)}>
              Next →
            </Link>
          ) : (
            <span className="px-3 py-2 text-ink-3">Next →</span>
          )}
        </nav>
      )}
    </Shell>
  );
}
