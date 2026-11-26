import "server-only";
import { q } from "@/lib/data";

// A sponsor's PFE books (and job postings), through pyfac-retrieval (RETRIEVAL_URL, RETRIEVAL_ADMIN_SECRET), which
// sends them to the orchestrator to be read into offers (migration 0015) and keeps whether students see them
// (migration 0030). The user's rule: a book an admin uploads is public at once; one a recruiter uploads on the
// recruiting site is private until they, or an admin, make it public. Students see public books on the site's
// dashboard, with the offers that fit their resume first and the original file to download.

export type BookOffer = {
  id: string;
  ref: string | null;
  title: string;
  role: string | null;
  contract: string | null;
  places: number | null;
  duration: string | null;
  wants: { must: string[]; nice: string[] };
};

export type Book = {
  id: string;
  sponsor_id: number | null;
  filename: string;
  uploaded_by: string;
  created_at: string;
  status: "queued" | "running" | "completed" | "failed" | "stalled" | string;
  error: string | null;
  public: boolean;
  public_by: string | null;
  public_at: string | null;
  offers: BookOffer[];
};

export const MAX_BOOK_BYTES = 50 * 1024 * 1024; // as pyfac-retrieval's OFFER_MAX_BYTES

export const booksEnabled = () => Boolean(process.env.RETRIEVAL_URL && process.env.RETRIEVAL_ADMIN_SECRET);

async function call(path: string, adminEmail: string, init: RequestInit = {}): Promise<Response | null> {
  const base = process.env.RETRIEVAL_URL;
  const secret = process.env.RETRIEVAL_ADMIN_SECRET;
  if (!base || !secret) return null;
  try {
    return await fetch(new URL(path, base), {
      ...init,
      cache: "no-store",
      signal: AbortSignal.timeout(130_000),
      headers: { ...init.headers, Authorization: `Bearer ${secret}`, "X-Admin-Email": adminEmail },
    });
  } catch (err) {
    console.error(`[admin] retrieval unreachable for ${path}`, err);
    return null;
  }
}

/** The sponsor's books, newest first; null when the retrieval service doesn't answer (or isn't set up). */
export async function sponsorBooks(sponsorId: number, adminEmail: string): Promise<Book[] | null> {
  const res = await call(`/internal/admin/sponsors/${sponsorId}/offers`, adminEmail);
  return res?.ok ? ((await res.json()) as { books: Book[] }).books : null;
}

export type UploadOutcome = "sent" | "type" | "too_large" | "limit" | "unavailable";

/** A file (or pasted text) sent to be read as a book of the sponsor's; `isPublic`: students see it once read. */
export async function uploadBook(sponsorId: number, adminEmail: string, body: FormData): Promise<UploadOutcome> {
  const res = await call(`/internal/admin/sponsors/${sponsorId}/offers`, adminEmail, { method: "POST", body });
  if (res?.ok) return "sent";
  if (!res) return "unavailable";
  return res.status === 400 ? "type" : res.status === 413 ? "too_large" : res.status === 429 ? "limit" : "unavailable";
}

export async function setBookPublic(bookId: string, isPublic: boolean, adminEmail: string): Promise<boolean> {
  const res = await call(`/internal/admin/offers/books/${encodeURIComponent(bookId)}/public`, adminEmail, {
    method: "PUT",
    body: JSON.stringify({ public: isPublic }),
    headers: { "Content-Type": "application/json" },
  });
  return Boolean(res?.ok);
}

export async function removeBook(bookId: string, adminEmail: string): Promise<boolean> {
  const res = await call(`/internal/admin/offers/books/${encodeURIComponent(bookId)}`, adminEmail, {
    method: "DELETE",
  });
  return Boolean(res?.ok);
}

/** Per sponsor: how many books it has, and how many of them are public (the extractor's database, migration 0030). */
export async function bookCounts(): Promise<Map<number, { books: number; public: number }>> {
  const rows = await q<{ sponsor_id: number; books: number; public: number }>(
    `SELECT sponsor_id, count(*)::int AS books, count(*) FILTER (WHERE public)::int AS public
     FROM recruit_offer_books WHERE sponsor_id IS NOT NULL GROUP BY sponsor_id`,
  );
  return new Map(rows.map((r) => [r.sponsor_id, { books: r.books, public: r.public }]));
}
