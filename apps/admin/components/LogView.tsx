import Link from "next/link";
import { inputClass } from "@/components/fields";
import { Empty, Panel } from "@/components/ui";
import { actionLabel, dayKey, dayLabel, describe, sponsorOf, stamp, targetHref, timeOf } from "@/lib/log-format";
import {
  EXPORT_CAP,
  filterQuery,
  PAGE_SIZES,
  type LogEntry,
  type LogFilter,
  type LogPage,
  type LogSource,
} from "@/lib/logs";

// One log on its page: filters in the query string (so a filtered view can be bookmarked or sent), the rows by Tunis
// day, each opening on its detail, pages, and the filtered rows as CSV (app/api/logs/[source]/route.ts).

const WHO: Record<LogSource, string> = { admin: "Admin", recruit: "Recruiter", api: "Key", laptop: "By" };

const SEARCH_HINT: Record<LogSource, string> = {
  admin: "Email, action, target or detail",
  recruit: "Email, search words, detail",
  api: "Key, path or job id",
  laptop: "Laptop, admin or detail",
};

const n = (x: number) => x.toLocaleString("en-GB");

function value(v: unknown): string {
  if (typeof v === "string") return v;
  if (Array.isArray(v) && v.every((x) => typeof x === "string")) return v.join(", ");
  return JSON.stringify(v);
}

export default function LogView({
  source,
  path,
  title,
  filter,
  page,
  error,
  sponsors = new Map(),
}: {
  source: LogSource;
  path: string;
  title: string;
  filter: LogFilter;
  page: LogPage | null;
  error: string | null;
  sponsors?: Map<number, string>;
}) {
  const f = page ? { ...filter, page: page.page } : filter;
  const href = (change: Parameters<typeof filterQuery>[1]) => `${path}${filterQuery(f, { page: null, ...change })}#log`;
  const filtered = Boolean(f.q || f.who || f.action || f.sponsor !== null || f.from || f.to || f.refused);
  const pages = page ? Math.max(1, Math.ceil(page.total / f.size)) : 1;
  const first = page && page.total ? (f.page - 1) * f.size + 1 : 0;
  const last = page ? Math.min(page.total, f.page * f.size) : 0;

  const people = page?.people ?? [];
  const actions = page?.actions ?? [];
  const groups: [string, LogEntry[]][] = [];
  for (const e of page?.rows ?? []) {
    const day = dayKey(e.at);
    if (groups.at(-1)?.[0] === day) groups.at(-1)![1].push(e);
    else groups.push([day, [e]]);
  }

  const meta =
    error ??
    (page ? (
      <span className="tabular">
        {page.total ? `${n(first)}–${n(last)} of ${n(page.total)}` : "none"}
        {filtered ? " matching" : ""}
        {page.total > 0 && (
          <>
            {" · "}
            <a
              className="text-cyan-200 hover:underline"
              download
              href={`/api/logs/${source}${filterQuery(f, { page: null, size: null })}`}
            >
              Export CSV{page.total > EXPORT_CAP ? ` (newest ${n(EXPORT_CAP)})` : ""}
            </a>
          </>
        )}
      </span>
    ) : null);

  return (
    <div className="scroll-mt-6" id="log">
      <Panel meta={meta} title={title}>
        <form action={`${path}#log`} className="mb-5 flex flex-wrap gap-3" role="search">
          <label className="flex min-w-0 grow-[2] basis-64 flex-col gap-1.5 text-sm text-[var(--muted)]">
            Search
            <input className={inputClass} defaultValue={f.q} name="q" placeholder={SEARCH_HINT[source]} type="search" />
          </label>
          <label className="flex min-w-0 grow basis-40 flex-col gap-1.5 text-sm text-[var(--muted)]">
            {WHO[source]}
            <select className={inputClass} defaultValue={f.who} name="who">
              <option value="">Anyone</option>
              {f.who && !people.some((p) => p.value === f.who) && <option value={f.who}>{f.who}</option>}
              {people.map((p) => (
                <option key={p.value} value={p.value}>
                  {p.value} ({n(p.n)})
                </option>
              ))}
            </select>
          </label>
          <label className="flex min-w-0 grow basis-40 flex-col gap-1.5 text-sm text-[var(--muted)]">
            {source === "api" ? "Endpoint" : "Action"}
            <select className={inputClass} defaultValue={f.action} name="action">
              <option value="">Everything</option>
              {source === "recruit" && actions.some((a) => a.value === "list") && (
                <option value="!list">Everything but searches</option>
              )}
              {f.action && !f.action.startsWith("!") && !actions.some((a) => a.value === f.action) && (
                <option value={f.action}>{f.action}</option>
              )}
              {actions.map((a) => (
                <option key={a.value} value={a.value}>
                  {actionLabel(source, a.value)} ({n(a.n)})
                </option>
              ))}
            </select>
          </label>
          {source === "recruit" && (
            <label className="flex min-w-0 grow basis-36 flex-col gap-1.5 text-sm text-[var(--muted)]">
              Sponsor
              <select className={inputClass} defaultValue={f.sponsor ?? ""} name="sponsor">
                <option value="">Any</option>
                {[...sponsors]
                  .sort((a, b) => a[1].localeCompare(b[1]))
                  .map(([id, name]) => (
                    <option key={id} value={id}>
                      {name}
                    </option>
                  ))}
              </select>
            </label>
          )}
          <fieldset className="flex min-w-0 grow basis-72 flex-col text-sm text-[var(--muted)]">
            <legend className="mb-1.5">Dates (Tunis)</legend>
            <span className="flex items-center gap-2">
              <input
                aria-label="From"
                className={inputClass}
                defaultValue={f.from}
                max={f.to || undefined}
                name="from"
                type="date"
              />
              <span aria-hidden>–</span>
              <input
                aria-label="To"
                className={inputClass}
                defaultValue={f.to}
                min={f.from || undefined}
                name="to"
                type="date"
              />
            </span>
          </fieldset>
          <div className="flex w-full flex-wrap items-end gap-x-4 gap-y-2">
            {source !== "laptop" && (
              <label className="inline-flex h-10 cursor-pointer items-center gap-2.5 text-sm text-blue-100">
                <input
                  className="h-4 w-4 accent-blue-400"
                  defaultChecked={f.refused}
                  name="refused"
                  type="checkbox"
                  value="1"
                />
                Refused only
              </label>
            )}
            <label className="inline-flex h-10 items-center gap-2 text-sm text-[var(--muted)]">
              Per page
              <select
                className="h-10 rounded-lg border border-white/10 bg-black/30 px-2 text-blue-50"
                defaultValue={f.size}
                name="size"
              >
                {PAGE_SIZES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </label>
            <span className="ml-auto flex items-center gap-3">
              {filtered && (
                <Link className="text-sm text-blue-200/70 hover:text-blue-50" href={`${path}#log`}>
                  Clear filters
                </Link>
              )}
              <button
                className="h-10 cursor-pointer rounded-lg bg-white/10 px-4 text-sm text-blue-50 hover:bg-white/15"
                type="submit"
              >
                Filter
              </button>
            </span>
          </div>
        </form>

        {error ? (
          <Empty>
            {error.includes("does not exist") || error.includes("permission denied")
              ? "This log isn't readable yet: the extractor sets it up on its next start."
              : "The database can't be reached right now."}
          </Empty>
        ) : !page || page.total === 0 ? (
          <Empty>
            {filtered ? (
              <>
                Nothing matches these filters.{" "}
                <Link className="text-cyan-200 hover:underline" href={`${path}#log`}>
                  Clear them
                </Link>
                .
              </>
            ) : (
              "Nothing recorded yet."
            )}
          </Empty>
        ) : (
          <ol className="space-y-5">
            {groups.map(([day, rows]) => (
              <li key={day}>
                <h3 className="mb-1 flex items-baseline gap-2 border-b border-white/10 pb-1.5 text-xs uppercase tracking-[0.14em] text-cyan-200/80">
                  {dayLabel(day)}
                  <span className="tabular normal-case tracking-normal text-[var(--muted)]">{rows.length}</span>
                </h3>
                <ul className="divide-y divide-white/5 text-sm">
                  {rows.map((e) => (
                    <Row e={e} href={href} key={e.id} source={source} sponsors={sponsors} />
                  ))}
                </ul>
              </li>
            ))}
          </ol>
        )}

        {page && pages > 1 && (
          <nav
            aria-label="Pages"
            className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-white/10 pt-4 text-sm"
          >
            <span className="tabular text-[var(--muted)]">
              Page {n(f.page)} of {n(pages)}
            </span>
            <span className="flex gap-1">
              <PageLink href={href({ page: 1 })} off={f.page <= 1}>
                « First
              </PageLink>
              <PageLink href={href({ page: f.page - 1 })} off={f.page <= 1}>
                ‹ Newer
              </PageLink>
              <PageLink href={href({ page: f.page + 1 })} off={f.page >= pages}>
                Older ›
              </PageLink>
              <PageLink href={href({ page: pages })} off={f.page >= pages}>
                Oldest »
              </PageLink>
            </span>
          </nav>
        )}
      </Panel>
    </div>
  );
}

function PageLink({ href, off, children }: { href: string; off: boolean; children: React.ReactNode }) {
  const cls = "rounded-lg px-3 py-2";
  return off ? (
    <span aria-disabled className={`${cls} text-blue-200/30`}>
      {children}
    </span>
  ) : (
    <Link className={`${cls} bg-white/5 text-blue-100 hover:bg-white/10 hover:text-blue-50`} href={href}>
      {children}
    </Link>
  );
}

function Row({
  e,
  source,
  sponsors,
  href,
}: {
  e: LogEntry;
  source: LogSource;
  sponsors: Map<number, string>;
  href: (change: Parameters<typeof filterQuery>[1]) => string;
}) {
  const sponsor = sponsorOf(e);
  const link = targetHref(source, e);
  // The target is said in the sentence for admin actions and laptops; a recruiter's job id and an API path go in the detail.
  const inline = (source === "admin" || source === "laptop") && e.target;
  const extra: [string, string][] = [];
  if (e.target && !inline) extra.push([source === "api" ? "path" : "job_id", e.target]);
  for (const [k, v] of Object.entries(e.detail ?? {}))
    if (v !== null && v !== "" && !(source === "recruit" && k === "q")) extra.push([k, value(v)]);
  const outcome =
    e.status !== null && (source === "api" || e.status !== 200) ? (
      <span
        className={`tabular rounded px-1.5 py-0.5 text-xs ${e.refused ? "bg-rose-400/15 text-rose-200" : "bg-white/5 text-blue-100/80"}`}
      >
        {e.status}
      </span>
    ) : e.refused ? (
      <span className="rounded bg-rose-400/15 px-1.5 py-0.5 text-xs text-rose-200">refused</span>
    ) : null;

  const line = (
    <div className="grid grid-cols-[4.5rem_minmax(0,1fr)_auto] items-baseline gap-x-3 gap-y-0.5 py-2 sm:grid-cols-[4.5rem_minmax(0,15rem)_minmax(0,1fr)_auto_1rem]">
      <time className="tabular text-xs text-[var(--muted)]" dateTime={new Date(e.at).toISOString()} title={stamp(e.at)}>
        {timeOf(e.at)}
      </time>
      <span className="min-w-0 truncate">
        <Link className="text-blue-50 hover:underline" href={href({ who: e.who })} title={`Only ${e.who}`}>
          {e.who}
        </Link>
        {sponsor !== null && (
          <Link
            className="text-[var(--muted)] hover:text-blue-100"
            href={source === "recruit" ? href({ sponsor }) : `/sponsors/${sponsor}`}
          >
            {" · "}
            {sponsors.get(sponsor) ?? `sponsor ${sponsor}`}
          </Link>
        )}
      </span>
      <span className="col-span-full min-w-0 break-words pl-[5.25rem] sm:col-span-1 sm:pl-0 max-sm:order-last">
        <span
          className={`${e.refused ? "text-rose-200" : "text-blue-100"} ${source === "api" ? "font-mono text-xs" : ""}`}
        >
          {describe(source, e)}
        </span>
        {inline &&
          (link ? (
            <>
              {" "}
              <Link className="text-cyan-200/90 hover:underline" href={link}>
                {e.target}
              </Link>
            </>
          ) : (
            <span className="text-[var(--muted)]"> {e.target}</span>
          ))}
      </span>
      <span className="justify-self-end">{outcome}</span>
      <span aria-hidden className="hidden text-blue-200/40 transition-transform group-open:rotate-90 sm:block">
        {extra.length ? "›" : ""}
      </span>
    </div>
  );

  if (!extra.length) return <li>{line}</li>;
  return (
    <li>
      <details className="group">
        <summary className="cursor-pointer list-none rounded-md hover:bg-white/[0.03] [&::-webkit-details-marker]:hidden">
          {line}
        </summary>
        <div className="mb-3 ml-0 rounded-lg bg-black/25 p-3 text-xs sm:ml-[5.25rem]">
          <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[9rem_1fr]">
            {extra.map(([k, v]) => (
              <div className="contents" key={k}>
                <dt className="text-[var(--muted)]">{k.replaceAll("_", " ")}</dt>
                <dd className="min-w-0 break-all font-mono text-blue-100">{v}</dd>
              </div>
            ))}
          </dl>
          <div className="mt-2 flex flex-wrap gap-x-4 text-[var(--muted)]">
            <span className="tabular">{stamp(e.at)}</span>
            <Link className="text-cyan-200/90 hover:underline" href={href({ action: e.action })}>
              Only “{actionLabel(source, e.action)}”
            </Link>
          </div>
        </div>
      </details>
    </li>
  );
}
