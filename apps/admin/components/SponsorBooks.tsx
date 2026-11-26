import { removeBookAction, setBookPublicAction } from "@/app/books-actions";
import AutoRefresh from "@/components/AutoRefresh";
import BookUploadForm from "@/components/BookUploadForm";
import ConfirmButton from "@/components/ConfirmButton";
import { Empty, Panel } from "@/components/ui";
import { booksEnabled, sponsorBooks, type Book } from "@/lib/books";
import type { Sponsor } from "@/lib/content";

const when = (iso: string) =>
  new Date(iso).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "Africa/Tunis" });

const CONTRACT: Record<string, string> = {
  pfe: "PFE",
  internship: "Internship",
  job: "Job",
  apprenticeship: "Apprenticeship",
  freelance: "Freelance",
  other: "Other",
};

const FAILED: Record<string, string> = {
  extraction_failed: "No offer could be read in it.",
  malware_detected: "It was refused by the virus scan.",
  active_content: "It contains active content (scripts) and was refused.",
  empty_document: "No readable text was found in it.",
  document_too_long: "It's too long to read.",
};

/** What came back from an upload, a switch or a removal (?book=…). */
export const BOOK_NOTES: Record<string, { ok?: string; error?: string }> = {
  sent: { ok: "Sent. It's being read: its offers appear here in a minute or two." },
  public: { ok: "Public: students see it on their dashboard." },
  private: { ok: "Private: students no longer see it." },
  removed: { ok: "Removed." },
  empty: { error: "Choose a file or paste a posting." },
  type: { error: "That isn't a PDF, a Word document or plain text." },
  too_large: { error: "The file is larger than 50 MB." },
  too_long: { error: "The pasted text is longer than 40,000 characters." },
  limit: { error: "You've sent a lot of documents today. Try again tomorrow." },
  not_this_year: { error: "Only this year's sponsors have PFE books." },
  unreadable: { error: "The upload didn't come through. Try again." },
  unavailable: { error: "The reading service isn't answering. Try again in a minute." },
  switch_failed: { error: "That change didn't save. Try again in a moment." },
  remove_failed: { error: "It couldn't be removed. Try again in a moment." },
};

/** Public or private, said in words and shape, never by colour alone. */
function Visibility({ book }: { book: Book }) {
  return book.public ? (
    <span className="inline-flex items-center gap-1.5 rounded-md bg-emerald-300/10 px-2 py-0.5 text-xs text-emerald-100">
      <EyeIcon /> Public · students see it
    </span>
  ) : (
    <span className="inline-flex items-center gap-1.5 rounded-md border border-dashed border-amber-200/40 px-2 py-0.5 text-xs text-amber-100">
      <LockIcon /> Private · students don&rsquo;t see it
    </span>
  );
}

function BookRow({ book, sponsorId }: { book: Book; sponsorId: number }) {
  const reading = book.status === "queued" || book.status === "running";
  const switched =
    book.public_by && book.public_at && book.public_by !== book.uploaded_by
      ? ` · made ${book.public ? "public" : "private"} by ${book.public_by}`
      : "";
  return (
    <li className={`rounded-xl p-4 ${book.public ? "bg-white/[0.03]" : "border border-dashed border-white/10"}`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="truncate text-blue-50">{book.filename}</span>
            <Visibility book={book} />
          </div>
          <p className="mt-0.5 text-xs text-[var(--muted)]">
            {when(book.created_at)} · {book.uploaded_by}
            {switched}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <form action={setBookPublicAction}>
            <input name="sponsor_id" type="hidden" value={sponsorId} />
            <input name="book_id" type="hidden" value={book.id} />
            <input name="public" type="hidden" value={book.public ? "0" : "1"} />
            <button
              className="cursor-pointer rounded-md px-2.5 py-1 text-sm text-blue-100 underline decoration-blue-300/40 underline-offset-4 hover:text-white"
              type="submit"
            >
              {book.public ? "Make private" : "Make public"}
            </button>
          </form>
          <form action={removeBookAction}>
            <input name="sponsor_id" type="hidden" value={sponsorId} />
            <input name="book_id" type="hidden" value={book.id} />
            <ConfirmButton question={`Remove ${book.filename}? Students and recruiters stop seeing it.`}>
              Remove
            </ConfirmButton>
          </form>
        </div>
      </div>
      {reading ? (
        <p aria-live="polite" className="mt-3 text-sm text-blue-100">
          Reading it… its offers appear here in a minute or two.
        </p>
      ) : book.status === "completed" && book.offers.length === 0 ? (
        <p className="mt-3 text-sm text-amber-100">
          No offer was found in it, so students don&rsquo;t see it. If it holds one, paste the offer&rsquo;s text
          instead.
        </p>
      ) : book.status === "completed" ? (
        <ul className="mt-3 divide-y divide-white/5 text-sm">
          {book.offers.map((o) => {
            const facts = [
              o.role,
              o.contract && CONTRACT[o.contract],
              o.places && `${o.places} ${o.places === 1 ? "place" : "places"}`,
              o.duration,
            ]
              .filter(Boolean)
              .join(" · ");
            return (
              <li className="py-2" key={o.id}>
                <span className="text-blue-50">
                  {o.ref && <span className="tabular mr-2 text-[var(--muted)]">{o.ref}</span>}
                  {o.title}
                </span>
                {facts && <span className="block text-xs text-[var(--muted)]">{facts}</span>}
                {o.wants.must.length > 0 && (
                  <span className="block text-xs text-blue-200/70">Needs {o.wants.must.join(" · ")}</span>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="mt-3 text-sm text-rose-200">
          {book.status === "stalled"
            ? "Its reading stopped part-way. Remove it and upload it again."
            : (book.error && FAILED[book.error]) || "It couldn't be read."}
        </p>
      )}
    </li>
  );
}

/**
 * The sponsor's PFE books: upload one (public by default), see each one's offers, switch it public or private, remove
 * it. A recruiter's own uploads on the recruiting site show here too, private until made public.
 */
export default async function SponsorBooks({
  sponsor,
  email,
  note,
}: {
  sponsor: Sponsor;
  email: string;
  note?: string;
}) {
  const result = note ? BOOK_NOTES[note] : undefined;
  if (!booksEnabled()) {
    return (
      <Panel title="PFE books">
        <Empty>PFE books need RETRIEVAL_URL and RETRIEVAL_ADMIN_SECRET.</Empty>
      </Panel>
    );
  }
  const books = await sponsorBooks(sponsor.id, email);
  const reading = books?.some((b) => b.status === "queued" || b.status === "running") ?? false;
  const shown = books?.filter((b) => b.public && b.status === "completed" && b.offers.length > 0).length ?? 0;
  return (
    <Panel
      meta={
        reading ? (
          <AutoRefresh generatedAt={new Date().toISOString()} seconds={15} />
        ) : books ? (
          shown ? (
            `${shown} shown to students`
          ) : (
            "none shown to students yet"
          )
        ) : undefined
      }
      title="PFE books"
    >
      {result && (
        <p aria-live="polite" className={`mb-4 text-sm ${result.error ? "text-rose-200" : "text-emerald-200"}`}>
          {result.error ?? result.ok}
        </p>
      )}
      <BookUploadForm sponsorId={sponsor.id} sponsorName={sponsor.name} />
      <div className="mt-6 border-t border-white/5 pt-5">
        {books === null ? (
          <Empty>The retrieval service did not answer. Reload in a moment.</Empty>
        ) : books.length === 0 ? (
          <Empty>
            No PFE book yet. The first public one shows on students&rsquo; dashboards as soon as it&rsquo;s read.
          </Empty>
        ) : (
          <ul className="space-y-3">
            {books.map((b) => (
              <BookRow book={b} key={b.id} sponsorId={sponsor.id} />
            ))}
          </ul>
        )}
      </div>
    </Panel>
  );
}

function EyeIcon() {
  return (
    <svg aria-hidden fill="none" height="12" stroke="currentColor" strokeWidth="2" viewBox="0 0 24 24" width="12">
      <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  );
}

function LockIcon() {
  return (
    <svg aria-hidden fill="none" height="12" stroke="currentColor" strokeWidth="2" viewBox="0 0 24 24" width="12">
      <rect height="10" rx="2" width="16" x="4" y="11" />
      <path d="M8 11V7a4 4 0 0 1 8 0v4" />
    </svg>
  );
}
