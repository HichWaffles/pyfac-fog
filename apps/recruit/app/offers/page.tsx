import Link from "next/link";
import Refresh from "@/components/Refresh";
import Shell from "@/components/Shell";
import UploadProgress from "@/components/UploadProgress";
import { buttonPrimary, buttonQuiet, ChevronIcon } from "@/components/ui";
import { requireRecruiter } from "@/lib/auth";
import { books as listBooks, type Book, type Offer } from "@/lib/retrieval";

export const dynamic = "force-dynamic";

const ERRORS: Record<string, string> = {
  empty: "Choose a file or paste a posting.",
  type: "That isn't a PDF, a Word document or plain text.",
  too_large: "The file is larger than 50 MB.",
  too_long: "The pasted text is longer than 40,000 characters.",
  limit: "You've sent a lot of documents today. Try again tomorrow.",
  unavailable: "The reading service isn't answering. Try again in a minute.",
  unreadable: "The upload didn't come through. Try again.",
  remove: "That document couldn't be removed.",
  visibility: "That change didn't save. Try again in a moment.",
};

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

function OfferRow({ o, i }: { o: Offer; i: number }) {
  const facts = [
    o.role,
    o.contract && CONTRACT[o.contract],
    o.places && `${o.places} ${o.places === 1 ? "place" : "places"}`,
    o.duration,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className="rise" style={{ ["--i" as string]: i + 2 }}>
      <Link
        className="row-link grid gap-1 rounded-xl px-4 py-3 md:grid-cols-[minmax(0,1fr)_auto] md:items-center md:gap-6"
        href={`/offers/${o.id}`}
      >
        <div className="min-w-0">
          <p className="font-semibold text-ink">
            {o.ref && <span className="num mr-2 text-ink-3">{o.ref}</span>}
            <span className="row-name">{o.title}</span>
          </p>
          {facts && <p className="text-sm text-ink-3">{facts}</p>}
          {o.wants.must.length > 0 && (
            <p className="mt-1 text-sm text-ink-2">
              <span className="text-ink-3">Needs </span>
              {o.wants.must.join(" · ")}
              {o.edited && <span className="text-ink-3"> (edited)</span>}
            </p>
          )}
        </div>
        <span className="inline-flex items-center gap-1 text-sm font-semibold text-accent">
          Matching students <ChevronIcon className="row-go" />
        </span>
      </Link>
    </li>
  );
}

/** Public or private, in words and shape (a dashed outline for private), never by colour alone. */
function Visibility({ b }: { b: Book }) {
  return b.public ? (
    <span className="inline-flex items-center gap-1.5 rounded-md bg-accent-soft px-2 py-0.5 text-xs font-semibold text-accent">
      <svg aria-hidden fill="none" height="12" stroke="currentColor" strokeWidth="2" viewBox="0 0 24 24" width="12">
        <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z" />
        <circle cx="12" cy="12" r="3" />
      </svg>
      Public · students see it
    </span>
  ) : (
    <span className="inline-flex items-center gap-1.5 rounded-md border border-dashed border-[var(--rule-strong)] px-2 py-0.5 text-xs font-semibold text-ink-2">
      <svg aria-hidden fill="none" height="12" stroke="currentColor" strokeWidth="2" viewBox="0 0 24 24" width="12">
        <rect height="10" rx="2" width="16" x="4" y="11" />
        <path d="M8 11V7a4 4 0 0 1 8 0v4" />
      </svg>
      Private · students don&apos;t see it
    </span>
  );
}

function BookCard({ b, i }: { b: Book; i: number }) {
  const reading = b.status === "queued" || b.status === "running";
  const when = new Date(b.created_at).toLocaleString("en-GB", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Africa/Tunis",
  });
  const organization = b.offers.find((o) => o.organization)?.organization;
  return (
    <section className="glass rise rounded-2xl p-4 sm:p-5" style={{ ["--i" as string]: i + 1 }}>
      <div className="flex flex-wrap items-start justify-between gap-3 px-1">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="display truncate text-lg font-semibold text-ink">{organization ?? b.filename}</h2>
            <Visibility b={b} />
          </div>
          <p className="text-sm text-ink-3">
            {organization ? `${b.filename} · ` : ""}
            {when} · {b.uploaded_by}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1">
          <form action={`/api/offers/books/${b.id}/public`} method="post">
            <input name="public" type="hidden" value={b.public ? "0" : "1"} />
            <button
              className="cursor-pointer rounded-lg px-2.5 py-1.5 text-sm font-semibold text-accent hover:bg-accent-soft"
              title={
                b.public
                  ? "Students stop seeing it on their dashboard"
                  : "Students see it on their PYFAC dashboard, with the offers that fit their resume first"
              }
              type="submit"
            >
              {b.public ? "Make private" : "Show to students"}
            </button>
          </form>
          <form action={`/api/offers/books/${b.id}/hide`} method="post">
            <button
              className="cursor-pointer rounded-lg px-2.5 py-1.5 text-sm font-medium text-ink-3 hover:bg-accent-soft hover:text-ink"
              type="submit"
            >
              Remove
            </button>
          </form>
        </div>
      </div>
      {reading ? (
        <p aria-live="polite" className="mt-3 px-1 text-sm text-ink-2">
          Reading it… Offers appear here in a minute or two (longer if the reader was asleep).
        </p>
      ) : b.status === "completed" && b.offers.length === 0 ? (
        <p className="mt-3 px-1 text-sm text-ink-2">
          No offer was found in it. If it holds one, paste the offer&apos;s text instead.
        </p>
      ) : b.status === "completed" ? (
        <ul className="mt-2 divide-y divide-[var(--rule)]">
          {b.offers.map((o, j) => (
            <OfferRow i={j} key={o.id} o={o} />
          ))}
        </ul>
      ) : (
        <p className="mt-3 px-1 text-sm text-ink-2">
          {b.status === "stalled"
            ? "Its reading stopped part-way. Remove it and send it again."
            : (b.error && FAILED[b.error]) || "It couldn't be read."}
        </p>
      )}
    </section>
  );
}

export default async function Offers({
  searchParams,
}: {
  searchParams: Promise<{ error?: string; sent?: string; removed?: string; made?: string }>;
}) {
  const who = await requireRecruiter();
  const { error, sent, removed, made } = await searchParams;
  const all = await listBooks(who.email);
  const reading = all.some((b) => b.status === "queued" || b.status === "running");
  return (
    <Shell who={who}>
      {reading && <Refresh />}
      <div className="rise pb-6 pt-10" style={{ ["--i" as string]: 0 }}>
        <p className="caption">Offers</p>
        <h1 className="display mt-2 text-4xl font-semibold leading-tight text-ink">Match students to your offers</h1>
        <p className="mt-2 max-w-2xl text-ink-2">
          Upload a job posting or a PFE book: each project in it becomes an offer, with the skills it asks for. Then see
          the students who fit it best.{" "}
          {who.sponsor ? (
            <>
              A document stays private until you choose &ldquo;Show to students&rdquo;: then students find it on their
              PYFAC dashboard, with the offers that fit them first.
            </>
          ) : (
            <>
              As an admin, what you upload is shown to students at once (on their PYFAC dashboard); make it private to
              keep it here only.
            </>
          )}
        </p>
      </div>

      <form
        action="/api/offers"
        className="glass rise grid gap-4 rounded-2xl p-5 sm:p-6 md:grid-cols-2"
        encType="multipart/form-data"
        id="offer-upload"
        method="post"
        style={{ ["--i" as string]: 1 }}
      >
        <label className="flex flex-col gap-2 text-sm font-semibold text-ink">
          A file (PDF or Word, up to 50 MB)
          <input
            accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            className="rounded-xl border border-[var(--rule-strong)] bg-paper p-2.5 text-sm font-normal text-ink-2 file:mr-3 file:rounded-lg file:border-0 file:bg-accent-soft file:px-3 file:py-1.5 file:font-semibold file:text-accent"
            name="file"
            type="file"
          />
          <span className="font-normal text-ink-3">A PFE book with several projects is read as several offers.</span>
        </label>
        <div className="flex flex-col gap-2 text-sm font-semibold text-ink">
          <label className="flex flex-col gap-2" htmlFor="text">
            Or paste a posting
          </label>
          <textarea
            className="min-h-28 rounded-xl border border-[var(--rule-strong)] bg-paper p-3 font-normal text-ink placeholder:text-ink-3"
            id="text"
            maxLength={40000}
            name="text"
            placeholder="Stage PFE — Développeur Flutter. Nous cherchons…"
          />
          <input
            className="h-10 rounded-xl border border-[var(--rule-strong)] bg-paper px-3 font-normal text-ink placeholder:text-ink-3"
            aria-label="Name for the pasted posting"
            maxLength={200}
            name="name"
            placeholder="A name for it (optional)"
          />
        </div>
        <UploadProgress formId="offer-upload" />
        <div className="flex flex-wrap items-center gap-4 md:col-span-2">
          <button className={`${buttonPrimary} cursor-pointer`} type="submit">
            Read it
          </button>
          <p aria-live="polite" className="text-sm">
            {error && <span className="text-[#b42318]">{ERRORS[error] ?? "Something went wrong. Try again."}</span>}
            {sent && (
              <span className="text-ink-2">
                Sent. It&apos;s being read: its offers appear below
                {who.sponsor ? ", private until you show it to students" : ""}.
              </span>
            )}
            {removed && <span className="text-ink-2">Removed.</span>}
            {made === "public" && <span className="text-ink-2">Public: students see it on their PYFAC dashboard.</span>}
            {made === "private" && <span className="text-ink-2">Private: students no longer see it.</span>}
          </p>
        </div>
      </form>

      <div className="mt-8 space-y-4">
        {all.length === 0 ? (
          <p className="glass-quiet rounded-2xl p-6 text-center text-ink-2">No documents yet.</p>
        ) : (
          all.map((b, i) => <BookCard b={b} i={i} key={b.id} />)
        )}
      </div>
      <p className="mt-8">
        <Link className={buttonQuiet} href="/">
          Back to all students
        </Link>
      </p>
    </Shell>
  );
}
