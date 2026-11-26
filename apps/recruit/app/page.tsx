import Form from "next/form";
import Link from "next/link";
import AutoSubmit from "@/components/AutoSubmit";
import DomainFacet from "@/components/DomainFacet";
import { Results, SearchButton } from "@/components/FormPending";
import { type Mark, MarksProvider } from "@/components/Marks";
import QueryBox from "@/components/QueryBox";
import ReadingChips from "@/components/ReadingChips";
import Shell from "@/components/Shell";
import StudentCard from "@/components/StudentCard";
import { buttonPrimary, DownloadIcon, FilterIcon, SearchIcon } from "@/components/ui";
import { requireRecruiter } from "@/lib/auth";
import { schoolLabel, statusLabel, yearLabel } from "@/lib/labels";
import { MAX_QUERY, students, type Page, type Reading } from "@/lib/retrieval";

export const dynamic = "force-dynamic";

type Many = string | string[];
type Search = {
  q?: string;
  status?: Many;
  school?: Many;
  year?: Many;
  skill?: Many;
  domain?: Many;
  page?: string;
  // A reading the recruiter edited, for the words in rq (components/ReadingChips.tsx)
  rq?: string;
  must?: Many;
  nice?: Many;
  stress?: Many;
  topic?: Many;
  place?: Many;
  name?: Many;
  role?: Many;
  lang?: Many;
  lang_nice?: Many;
  cert?: Many;
  cert_nice?: Many;
};

const READING = [
  "must",
  "nice",
  "stress",
  "topic",
  "place",
  "name",
  "role",
  "lang",
  "lang_nice",
  "cert",
  "cert_nice",
] as const;

const list = (v: string | string[] | undefined) => (Array.isArray(v) ? v : v ? [v] : []).filter(Boolean).slice(0, 20);
const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();
const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** The search as a query string, with `change` applied. rq is kept even empty: a reading of no words (chips only). */
function href(search: Search, change: Partial<Record<keyof Search, Many | null>>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries({ ...search, ...change })) {
    if (value == null) continue;
    for (const v of Array.isArray(value) ? value : [value]) if (v || key === "rq") params.append(key, v);
  }
  const query = params.toString();
  return query ? `/?${query}` : "/";
}

/** The search as it stands (the reading in effect, the ticks in effect) with `change` applied: what the relaxed line's
 * and the empty list's links lead to. */
function steer(search: Search, data: Page, change: Partial<Record<keyof Search, Many | null>>): string {
  const r: Reading | null = data.reading;
  return href(
    {
      q: search.q,
      skill: search.skill,
      domain: search.domain,
      status: data.filters.status,
      school: data.filters.school,
      year: data.filters.year ?? [],
      ...(r
        ? {
            rq: r.q,
            must: r.must,
            nice: r.nice,
            stress: r.stressed,
            topic: r.topics,
            place: r.places,
            name: r.names,
            role: r.roles ?? [],
            lang: (r.languages ?? []).filter((x) => x.required).map((x) => x.sent),
            lang_nice: (r.languages ?? []).filter((x) => !x.required).map((x) => x.sent),
            cert: (r.certifications ?? []).filter((x) => x.required).map((x) => x.sent),
            cert_nice: (r.certifications ?? []).filter((x) => !x.required).map((x) => x.sent),
          }
        : {}),
    },
    change,
  );
}

const quoted = (s: string) => `\u201c${s}\u201d`;

/** Nobody found: a link per filter that, left out, would find someone. */
function Without({ search, data }: { search: Search; data: Page }) {
  const r = data.reading;
  const q = search.q ?? "";
  const drop = (items: string[] | undefined, x: string | null) => (items ?? []).filter((y) => y !== x);
  const option = (w: Page["without"][number]): { what: string; to: string } => {
    switch (w.kind) {
      case "status":
        return { what: "the studies filter", to: steer(search, data, { status: null }) };
      case "school":
        return { what: "the school filter", to: steer(search, data, { school: null }) };
      case "year":
        return { what: "the year filter", to: steer(search, data, { year: null }) };
      case "skill":
        return { what: quoted(w.value ?? ""), to: steer(search, data, { skill: drop(list(search.skill), w.value) }) };
      case "domain":
        return {
          what: quoted(w.label ?? w.value ?? ""),
          to: steer(search, data, { domain: drop(list(search.domain), w.value) }),
        };
      case "place":
        return { what: quoted(w.value ?? ""), to: steer(search, data, { place: drop(r?.places, w.value) }) };
      case "name":
        return { what: quoted(w.value ?? ""), to: steer(search, data, { name: drop(r?.names, w.value) }) };
      case "word": {
        // The words as typed, without that one: read afresh (no reading was in effect).
        const rest = q
          .split(/[\s,;]+/)
          .filter((x) => x && fold(x) !== w.value)
          .join(" ");
        return {
          what: `the word ${quoted(w.value ?? "")}`,
          to: href(
            {
              q: rest,
              status: data.filters.status,
              school: data.filters.school,
              year: data.filters.year ?? [],
              skill: search.skill,
              domain: search.domain,
            },
            {},
          ),
        };
      }
    }
  };
  return (
    <div className="glass-quiet rounded-2xl px-6 py-12 text-center">
      <p className="text-lg text-ink-2">Nobody matches all of that.</p>
      {data.without.length > 0 && (
        <ul className="mt-4 flex flex-wrap justify-center gap-2">
          {data.without.map((w) => {
            const { what, to } = option(w);
            return (
              <li key={`${w.kind}:${w.value}`}>
                <Link
                  className="glass inline-flex min-h-10 items-center gap-2 rounded-xl px-3.5 py-2 text-[0.9375rem] text-ink transition-transform duration-300 hover:-translate-y-px"
                  href={to}
                >
                  Without {what}
                  <span className="num font-semibold text-accent">{plural(w.count, "student", "students")}</span>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** Nobody has every must-have: the order says who has the most, and each must-have made a plus says what it frees. */
function Relaxed({ search, data }: { search: Search; data: Page }) {
  const r = data.reading!;
  return (
    <div className="glass-quiet mb-3 rounded-2xl px-4 py-3 text-[0.9375rem] leading-7 text-ink-2">
      No one has {r.must.length === 2 ? "both" : `all ${r.must.length}`} must-haves, so those with the most come first.
      {data.if_plus.length > 0 && (
        <span className="ml-1 inline-flex flex-wrap gap-x-3 gap-y-1">
          {data.if_plus.map((x) => (
            <Link
              className="font-semibold text-accent hover:underline"
              key={x.skill}
              href={steer(search, data, {
                must: r.must.filter((k) => k !== x.skill),
                nice: [...r.nice, x.skill],
                page: null,
              })}
            >
              Make {x.skill} a plus: {x.count} {x.count === 1 ? "has" : "have"} the rest
            </Link>
          ))}
        </span>
      )}
    </div>
  );
}

/** One group of filters: a tick per value, with how many students in the list have it. The most common first; past
 * SHOWN, the rest fold away (chosen ones always stay in view). */
function Facet({
  name,
  title,
  counts,
  chosen,
  label,
  inOrder,
}: {
  name: string;
  title: string;
  counts: Record<string, number>;
  chosen: string[];
  label: (key: string) => string;
  /** Values that have an order of their own (years): kept in it rather than most common first. */
  inOrder?: boolean;
}) {
  const keys = Object.keys(counts).sort(inOrder ? (a, b) => Number(a) - Number(b) : (a, b) => counts[b] - counts[a]);
  if (!keys.length) return null;
  const SHOWN = 8;
  const first = keys.filter((k, i) => i < SHOWN || chosen.includes(k));
  const rest = keys.filter((k) => !first.includes(k));
  const option = (key: string) => (
    <label
      className="flex min-h-9 cursor-pointer items-center gap-3 rounded-lg px-1.5 py-1 text-[0.9375rem] text-ink-2 transition-colors hover:bg-accent-soft/60 hover:text-ink"
      key={key}
    >
      <input className="tick" defaultChecked={chosen.includes(key)} name={name} type="checkbox" value={key} />
      <span className="min-w-0 flex-1 leading-snug">{label(key)}</span>
      <span className="num text-sm text-ink-3">{counts[key]}</span>
    </label>
  );
  return (
    <fieldset className="min-w-0">
      <legend className="caption mb-2 px-1.5">{title}</legend>
      {first.map(option)}
      {rest.length > 0 && (
        <details className="mt-1">
          <summary className="cursor-pointer rounded-lg px-1.5 py-1.5 text-sm font-medium text-accent hover:bg-accent-soft/60">
            {rest.length} more
          </summary>
          <div className="pt-1">{rest.map(option)}</div>
        </details>
      )}
    </fieldset>
  );
}

export default async function Students({ searchParams }: { searchParams: Promise<Search> }) {
  const who = await requireRecruiter();
  const search = await searchParams;
  const q = (search.q ?? "").slice(0, MAX_QUERY);
  // `skill` stays for links made before domains (a ticked skill still filters); the sidebar ticks domains.
  const chosen = {
    status: list(search.status),
    school: list(search.school),
    year: list(search.year),
    skill: list(search.skill),
    domain: list(search.domain),
  };
  const page = Math.max(1, Math.min(1000, Number(search.page) || 1));
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  for (const [key, values] of Object.entries(chosen)) for (const v of values) params.append(key, v);
  if (search.rq !== undefined) {
    params.set("rq", search.rq.slice(0, MAX_QUERY));
    for (const key of READING) for (const v of list(search[key])) params.append(key, v);
  }
  params.set("page", String(page));
  const data: Page = await students(who.email, params);
  // What a search said they study and where is ticked too.
  const ticked = { status: data.filters.status, school: data.filters.school, year: data.filters.year ?? [] };
  const filters =
    ticked.status.length + ticked.school.length + ticked.year.length + chosen.skill.length + chosen.domain.length;
  const r = data.reading;
  const filtered = Boolean(
    q ||
      filters ||
      (r &&
        r.must.length +
          r.nice.length +
          r.places.length +
          r.names.length +
          (r.roles?.length ?? 0) +
          (r.languages?.length ?? 0) +
          (r.certifications?.length ?? 0)),
  );
  const pages = Math.max(1, Math.ceil(data.count / data.page_size));
  const wanted = new Set([...chosen.skill, ...(data.highlight ?? [])].map(fold));
  const ask = {
    must: r?.must ?? [],
    nice: r?.nice ?? [],
    cert: (r?.certifications ?? []).filter((x) => x.required).map((x) => x.name),
    certNice: (r?.certifications ?? []).filter((x) => !x.required).map((x) => x.name),
  };
  const first = (page - 1) * data.page_size + 1;
  // The words each part of the reading came from, in its chip's tone; a part since removed (or a tick since unticked)
  // marks nothing.
  const isIn = (items: string[] | undefined, x: string) => (items ?? []).some((y) => fold(y) === fold(x));
  const marks: Mark[] = (r?.said ?? []).flatMap(({ item, words }): Mark[] => {
    if (!r) return [];
    if (isIn(r.must, item)) return [{ item, words, tone: "must" }];
    const spoken = (r.languages ?? []).find((x) => fold(x.language) === fold(item));
    if (spoken) return [{ item, words, tone: spoken.required ? "must" : "plus" }];
    const certified = (r.certifications ?? []).find((x) => fold(x.name) === fold(item));
    if (certified) return [{ item, words, tone: certified.required ? "must" : "plus" }];
    if (isIn(r.nice, item) && !isIn(r.dropped, item)) return [{ item, words, tone: "plus" }];
    const other = [r.nice, r.topics, r.places, r.names, r.roles, data.filters.status, data.filters.school];
    return other.some((items) => isIn(items, item)) ? [{ item, words, tone: "other" }] : [];
  });

  return (
    <Shell who={who}>
      {/* next/form: a search navigates in place (no full reload), and its pending state shows below. */}
      <Form action="/" className="contents" id="filters">
        <AutoSubmit formId="filters" />

        <div
          className="rise flex flex-wrap items-end justify-between gap-5 pb-6 pt-10"
          style={{ ["--i" as string]: 0 }}
        >
          <div>
            <p className="caption">Students who shared their resume</p>
            <h1 className="display mt-2 text-5xl font-semibold leading-none text-ink">
              <span className="num">{data.pool}</span> <span className="font-normal text-ink-2">students</span>
            </h1>
          </div>
          {data.pool > 0 && (
            // A plain link: the browser downloads the zip as it streams, without holding it in the page.
            <a className={buttonPrimary} download href="/api/download">
              <DownloadIcon /> Download all {data.pool} CVs
            </a>
          )}
        </div>

        <div className="glass rise relative z-20 rounded-2xl p-4 sm:p-5" style={{ ["--i" as string]: 1 }}>
          <MarksProvider>
            <div className="flex items-start gap-3">
              <SearchIcon className="mt-1.5 shrink-0 text-accent" />
              <QueryBox defaultValue={q} marks={marks} max={MAX_QUERY} read={r?.q} />
              <SearchButton />
            </div>
            <ReadingChips formId="filters" having={data.having} key={JSON.stringify([q, r])} q={q} reading={r} />
          </MarksProvider>
        </div>

        <div className="grid gap-x-8 pt-6 lg:grid-cols-[17.5rem_minmax(0,1fr)]">
          {/* Filters: a glass sidebar on wide screens, folded behind a button on phones (pure CSS: works without
              JavaScript, and the ticks apply at once with it). */}
          <div>
            <input className="peer sr-only" id="show-filters" type="checkbox" />
            <label
              className={`glass mb-4 inline-flex h-11 cursor-pointer items-center gap-2 rounded-xl px-4 text-[0.9375rem] font-semibold text-ink peer-focus-visible:outline-2 peer-focus-visible:outline-[var(--accent)] lg:hidden`}
              htmlFor="show-filters"
            >
              <FilterIcon className="text-accent" /> Filters{filters ? ` (${filters})` : ""}
            </label>
            <aside
              aria-label="Filters"
              className="glass-quiet hidden space-y-5 rounded-2xl p-3 peer-checked:block lg:sticky lg:top-24 lg:block lg:self-start"
            >
              {/* Keyed by the ticks: a search can tick some itself, and an uncontrolled tick keeps its old state. */}
              <Facet
                chosen={ticked.status}
                counts={data.facets.status}
                key={`status:${ticked.status.join()}`}
                label={(k) => statusLabel(k) ?? k}
                name="status"
                title="Studying"
              />
              <Facet
                chosen={ticked.year}
                counts={data.facets.year ?? {}}
                key={`year:${ticked.year.join()}`}
                inOrder
                label={(k) => yearLabel(k) ?? k}
                name="year"
                title="Year"
              />
              <Facet
                chosen={ticked.school}
                counts={data.facets.school}
                key={`school:${ticked.school.join()}`}
                label={(k) => schoolLabel(k) ?? k}
                name="school"
                title="School"
              />
              <DomainFacet
                chosen={chosen.domain}
                domains={data.facets.domain ?? []}
                labels={data.facets.domain_labels ?? {}}
              />
              {chosen.skill.map((k) => (
                <input key={k} name="skill" type="hidden" value={k} />
              ))}
              {filtered && (
                <Link
                  className="block rounded-lg px-1.5 py-1.5 text-sm font-medium text-accent hover:bg-accent-soft/60"
                  href="/"
                >
                  Clear the search and filters
                </Link>
              )}
            </aside>
          </div>

          <section aria-label="Students" className="min-w-0">
            <p className="caption mb-3 px-1 text-ink-3">
              {filtered ? plural(data.count, "match", "matches") : "Everyone"}
              {/* Relaxed says it above the list instead (nobody has them all). */}
              {data.with_all != null &&
                !r?.relaxed &&
                data.count > 0 &&
                ` · ${data.with_all === data.count ? "all" : data.with_all} ${data.with_all === 1 && data.with_all !== data.count ? "has" : "have"} ${r && r.must.length > 1 ? "every must-have" : "the must-have"}`}
              {data.count > data.page_size && ` · ${first}–${Math.min(data.count, first + data.page_size - 1)}`}
            </p>
            <Results>
              {r?.relaxed && data.students.length > 0 && <Relaxed data={data} search={search} />}
              {data.students.length === 0 ? (
                data.pool === 0 ? (
                  <p className="glass-quiet rounded-2xl px-6 py-16 text-center text-lg text-ink-2">
                    No resumes yet. They appear here once reviewed.
                  </p>
                ) : (
                  <Without data={data} search={search} />
                )
              ) : (
                <ul className="space-y-3">
                  {data.students.map((s, i) => (
                    <StudentCard ask={ask} i={i} key={s.job_id} s={s} wanted={wanted} />
                  ))}
                </ul>
              )}

              {pages > 1 && (
                <nav aria-label="Pages" className="flex items-center justify-between gap-3 pt-6 text-[0.9375rem]">
                  {page > 1 ? (
                    <Link
                      className="glass rounded-xl px-4 py-2.5 font-semibold text-ink"
                      href={href(search, { page: String(page - 1) })}
                    >
                      Previous page
                    </Link>
                  ) : (
                    <span />
                  )}
                  <span className="num text-sm text-ink-3">
                    Page {page} of {pages}
                  </span>
                  {page < pages ? (
                    <Link
                      className="glass rounded-xl px-4 py-2.5 font-semibold text-ink"
                      href={href(search, { page: String(page + 1) })}
                    >
                      Next page
                    </Link>
                  ) : (
                    <span />
                  )}
                </nav>
              )}
            </Results>
          </section>
        </div>
      </Form>
    </Shell>
  );
}
