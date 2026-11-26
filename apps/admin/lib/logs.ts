import "server-only";
import { q } from "@/lib/data";

// The admin app's logs, each read as the same rows so one view filters, pages and exports them all
// (components/LogView.tsx, app/api/logs/[source]/route.ts):
//   admin   — admin_events: sign-ins and every change of access, settings and content (lib/recruit.ts `audit`)
//   recruit — recruit_events: what recruiters did on recruit.pyfac.com (retrieval/app.py)
//   api     — api_key_uses: every Data API request, per key (data_api/app.py)
//   laptop  — node_events (the laptops' own history) and the admins' laptop.* actions
// Days are Tunis days: a "from" of 2026-10-29 starts at midnight in Tunis.

export type LogSource = "admin" | "recruit" | "api" | "laptop";
export const LOG_SOURCES: LogSource[] = ["admin", "recruit", "api", "laptop"];

export type LogEntry = {
  id: string;
  at: Date | string;
  who: string;
  action: string;
  target: string | null;
  status: number | null;
  refused: boolean;
  sponsor_id: number | null;
  detail: Record<string, unknown>;
};

export type LogFilter = {
  q: string;
  who: string;
  action: string;
  sponsor: number | null;
  from: string;
  to: string;
  refused: boolean;
  page: number;
  size: number;
};

export type LogPage = {
  rows: LogEntry[];
  total: number;
  page: number;
  /** Every action and person in the whole log, with how often, for the filter's lists. */
  actions: { value: string; n: number }[];
  people: { value: string; n: number }[];
};

export const PAGE_SIZES = [25, 50, 100, 200];
export const EXPORT_CAP = 50_000;

const UUID = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";

const BASE: Record<LogSource, string> = {
  admin: `SELECT id::text AS id, at, actor AS who, action, target, NULL::int AS status,
                 right(action, 8) = '_refused' AS refused, NULL::int AS sponsor_id, detail
          FROM admin_events`,
  recruit: `SELECT id::text AS id, at, recruiter AS who, action, job_id::text AS target, status::int AS status,
                   (action = 'denied' OR status >= 400) AS refused, sponsor_id, detail
            FROM recruit_events`,
  // The action is the endpoint (ids replaced by {id}), so requests to one endpoint filter together.
  api: `SELECT u.id::text AS id, u.at, k.name || ' · pfk_' || k.prefix AS who,
               u.method || ' ' || regexp_replace(u.path, '${UUID}', '{id}', 'g') AS action, u.path AS target,
               u.status::int AS status, u.status >= 400 AS refused, NULL::int AS sponsor_id,
               jsonb_strip_nulls(jsonb_build_object('job_id', u.job_id)) AS detail
        FROM api_key_uses u JOIN api_keys k ON k.id = u.key_id`,
  laptop: `SELECT 'n' || e.id AS id, e.at, e.actor AS who, 'laptop.' || e.kind AS action,
                  coalesce(n.display_name, e.node_id::text) AS target, NULL::int AS status, false AS refused,
                  NULL::int AS sponsor_id, e.detail
           FROM node_events e LEFT JOIN admin_nodes n ON n.id = e.node_id
           UNION ALL
           SELECT 'a' || a.id, a.at, a.actor, a.action, coalesce(n.display_name, a.target), NULL::int,
                  right(a.action, 8) = '_refused', NULL::int, a.detail
           FROM admin_events a LEFT JOIN admin_nodes n ON n.id::text = a.target
           WHERE a.action LIKE 'laptop.%'`,
};

const one = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v) ?? "";
const isDay = (v: string) => /^\d{4}-\d{2}-\d{2}$/.test(v) && !Number.isNaN(Date.parse(v));

/** The filter in a page's query string; anything malformed is left out rather than refused. */
export function parseFilter(params: Record<string, string | string[] | undefined>): LogFilter {
  const sponsor = Number(one(params.sponsor));
  const size = Number(one(params.size));
  const page = Number(one(params.page));
  return {
    q: one(params.q).trim().slice(0, 200),
    who: one(params.who).trim().slice(0, 320),
    action: one(params.action).trim().slice(0, 200),
    sponsor: Number.isInteger(sponsor) && sponsor > 0 ? sponsor : null,
    from: isDay(one(params.from)) ? one(params.from) : "",
    to: isDay(one(params.to)) ? one(params.to) : "",
    refused: one(params.refused) === "1",
    page: Number.isInteger(page) && page > 1 ? page : 1,
    size: PAGE_SIZES.includes(size) ? size : 50,
  };
}

/** The query string for a filter, with defaults left out; `change` sets or clears (null) some of it. */
export function filterQuery(
  f: LogFilter,
  change: Partial<Record<keyof LogFilter, string | number | boolean | null>> = {},
): string {
  const all: Record<string, string | number | boolean | null> = { ...f, ...change };
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(all)) {
    if (v === null || v === "" || v === false) continue;
    if ((k === "page" && v === 1) || (k === "size" && v === 50)) continue;
    p.set(k, v === true ? "1" : String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

function where(f: LogFilter): { sql: string; params: unknown[] } {
  const params: unknown[] = [];
  const and: string[] = [];
  const arg = (v: unknown) => `$${params.push(v)}`;
  if (f.q) {
    const like = arg(`%${f.q.replace(/[\\%_]/g, (c) => `\\${c}`)}%`);
    and.push(
      `(l.who ILIKE ${like} OR l.action ILIKE ${like} OR l.target ILIKE ${like} OR l.detail::text ILIKE ${like})`,
    );
  }
  if (f.who) and.push(`l.who = ${arg(f.who)}`);
  if (f.action.startsWith("!")) and.push(`l.action <> ${arg(f.action.slice(1))}`);
  else if (f.action) and.push(`l.action = ${arg(f.action)}`);
  if (f.sponsor !== null) and.push(`l.sponsor_id = ${arg(f.sponsor)}`);
  if (f.from) and.push(`l.at >= (${arg(f.from)}::date)::timestamp AT TIME ZONE 'Africa/Tunis'`);
  if (f.to) and.push(`l.at < (${arg(f.to)}::date + 1)::timestamp AT TIME ZONE 'Africa/Tunis'`);
  if (f.refused) and.push("l.refused");
  return { sql: and.length ? `WHERE ${and.join(" AND ")}` : "", params };
}

export async function readLog(source: LogSource, f: LogFilter): Promise<LogPage> {
  const from = `(${BASE[source]}) AS l`;
  const w = where(f);
  const rowsOf = (page: number) =>
    q<LogEntry>(
      `SELECT * FROM ${from} ${w.sql} ORDER BY l.at DESC, l.id DESC LIMIT ${f.size} OFFSET ${(page - 1) * f.size}`,
      w.params,
    );
  const [first, [{ total }], actions, people] = await Promise.all([
    rowsOf(f.page),
    q<{ total: number }>(`SELECT count(*)::int AS total FROM ${from} ${w.sql}`, w.params),
    q<{ value: string; n: number }>(`SELECT l.action AS value, count(*)::int AS n FROM ${from} GROUP BY 1 ORDER BY 1`),
    q<{ value: string; n: number }>(
      `SELECT l.who AS value, count(*)::int AS n FROM ${from} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 300`,
    ),
  ]);
  // A page past the end (rows gone since the link was made): the last one, said as such by `page`.
  const pages = Math.max(1, Math.ceil(total / f.size));
  const rows = f.page > pages ? await rowsOf(pages) : first;
  return { rows, total, page: Math.min(f.page, pages), actions, people };
}

/** For a page that shows other things too: a log that can't be read is said in its panel, not as the page's error. */
export const readLogOrError = (
  source: LogSource,
  f: LogFilter,
): Promise<{ page: LogPage | null; error: string | null }> =>
  readLog(source, f).then(
    (page) => ({ page, error: null }),
    (e: Error) => ({ page: null, error: e.message }),
  );

/** Everything the filter matches, newest first, up to EXPORT_CAP rows (the page is ignored). */
export const exportLog = (source: LogSource, f: LogFilter) => {
  const w = where(f);
  return q<LogEntry>(
    `SELECT * FROM (${BASE[source]}) AS l ${w.sql} ORDER BY l.at DESC, l.id DESC LIMIT ${EXPORT_CAP}`,
    w.params,
  );
};
