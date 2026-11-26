import "server-only";

// A CV's file and its extracted profile, for the student page's preview: from pyfac-data-api, the only app that may
// read CV files. The admin app has no storage read role; it asks with its own secret (ADMIN_FILES_SECRET), naming the
// admin who asks, and the data API records every read and limits how many it serves an hour
// (resume_extractor/data_api/app.py, /internal/admin/*).
//   DATA_API_URL             the data API's address (its Container Apps address, so the request carries the origin
//                            secret itself: DATA_API_ORIGIN_SECRET, separate from ORIGIN_SECRET, the app's own lock)
//   ADMIN_FILES_SECRET       unset: previews are off

export const FILE_TYPES: Record<string, "pdf" | "docx"> = {
  "application/pdf": "pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
};

export type Fetched<T> = { status: "ok"; value: T } | { status: "missing" | "limited" | "unavailable" };

export function previewsEnabled(): boolean {
  return Boolean(process.env.DATA_API_URL && process.env.ADMIN_FILES_SECRET);
}

async function call(path: string, jobId: string, adminEmail: string): Promise<Fetched<Response>> {
  const base = process.env.DATA_API_URL;
  const secret = process.env.ADMIN_FILES_SECRET;
  if (!base || !secret) return { status: "unavailable" };
  const url = new URL(path, base);
  url.searchParams.set("job_id", jobId);
  const headers: Record<string, string> = { Authorization: `Bearer ${secret}`, "X-Admin-Email": adminEmail };
  const origin = process.env.DATA_API_ORIGIN_SECRET || process.env.ORIGIN_SECRET;
  if (origin) headers["X-Origin-Secret"] = origin;
  let res: Response;
  try {
    res = await fetch(url, { headers, cache: "no-store", signal: AbortSignal.timeout(30_000) });
  } catch (err) {
    console.error(`[admin] data API unreachable for ${path}`, err);
    return { status: "unavailable" };
  }
  if (res.status === 404 || res.status === 410) return { status: "missing" };
  if (res.status === 429) return { status: "limited" };
  if (!res.ok) {
    console.error(`[admin] data API answered ${res.status} for ${path}`);
    return { status: "unavailable" };
  }
  return { status: "ok", value: res };
}

/** The CV's original file (PDF or DOCX only). */
export async function fetchResumeFile(
  jobId: string,
  adminEmail: string,
): Promise<Fetched<{ body: ArrayBuffer; contentType: string }>> {
  const res = await call("/internal/admin/file", jobId, adminEmail);
  if (res.status !== "ok") return res;
  const contentType = (res.value.headers.get("content-type") ?? "").split(";")[0].trim();
  if (!FILE_TYPES[contentType]) return { status: "unavailable" };
  return { status: "ok", value: { body: await res.value.arrayBuffer(), contentType } };
}

/** The reviewed CV's structured profile, as resume_extractor stored it (only once the review finished). */
export async function fetchResumeProfile(jobId: string, adminEmail: string): Promise<Fetched<unknown>> {
  const res = await call("/internal/admin/profile", jobId, adminEmail);
  if (res.status !== "ok") return res;
  return { status: "ok", value: ((await res.value.json()) as { profile: unknown }).profile };
}
