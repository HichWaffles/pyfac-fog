import { requireAdmin } from "@/lib/auth";
import { describe, stamp } from "@/lib/log-format";
import { exportLog, filterQuery, LOG_SOURCES, parseFilter, type LogSource } from "@/lib/logs";
import { audit } from "@/lib/recruit";

// GET /api/logs/<admin|recruit|api|laptop>?<the page's filters> — the rows the filter matches as CSV, newest first
// (up to EXPORT_CAP). Admins only, never cached; each export leaves an audit row with its filter.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

// A cell a spreadsheet would read as a formula is prefixed with ' (CSV injection).
function cell(v: unknown): string {
  let s = v === null || v === undefined ? "" : typeof v === "string" ? v : JSON.stringify(v);
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
  return /[",\n\r]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s;
}

export async function GET(request: Request, { params }: { params: Promise<{ source: string }> }) {
  const email = await requireAdmin();
  const source = (await params).source as LogSource;
  if (!LOG_SOURCES.includes(source)) return new Response("No such log.", { status: 404 });
  const filter = parseFilter(Object.fromEntries(new URL(request.url).searchParams));
  let rows;
  try {
    rows = await exportLog(source, filter);
  } catch {
    return new Response("The database can't be reached right now.", {
      status: 503,
      headers: { "Cache-Control": "no-store" },
    });
  }
  await audit(email, "log.export", source, {
    filter: filterQuery(filter, { page: null, size: null }) || null,
    rows: rows.length,
  });

  const head = ["at_utc", "at_tunis", "who", "action", "what", "target", "status", "refused", "sponsor_id", "detail"];
  const lines = [head.join(",")];
  for (const e of rows) {
    lines.push(
      [
        new Date(e.at).toISOString(),
        stamp(e.at),
        e.who,
        e.action,
        describe(source, e),
        e.target,
        e.status,
        e.refused ? "yes" : "",
        e.sponsor_id,
        Object.keys(e.detail ?? {}).length ? e.detail : null,
      ]
        .map(cell)
        .join(","),
    );
  }
  const day = new Date().toISOString().slice(0, 10);
  return new Response(`﻿${lines.join("\r\n")}\r\n`, {
    headers: {
      "Content-Type": "text/csv; charset=utf-8",
      "Content-Disposition": `attachment; filename="pyfac-${source}-log-${day}.csv"`,
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}
