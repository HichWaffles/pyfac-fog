"use client";

import { useState } from "react";
import { inputClass } from "@/components/fields";

/**
 * A PFE book for one sponsor: a file (PDF or Word) or a pasted posting, sent as a plain form post to
 * /api/sponsors/<id>/books (a server action's body is capped at 2 MB). Public by default: students see it once read.
 */
export default function BookUploadForm({ sponsorId, sponsorName }: { sponsorId: number; sponsorName: string }) {
  const [sending, setSending] = useState(false);
  const [isPublic, setPublic] = useState(true);
  return (
    <form
      action={`/api/sponsors/${sponsorId}/books`}
      className="grid gap-4 md:grid-cols-2"
      encType="multipart/form-data"
      method="post"
      onSubmit={() => setSending(true)}
    >
      <label className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
        A file (PDF or Word, up to 50 MB)
        <input
          accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
          className="rounded-lg border border-white/10 bg-black/30 p-2 text-sm text-blue-100 file:mr-3 file:cursor-pointer file:rounded-md file:border-0 file:bg-white/10 file:px-3 file:py-1.5 file:text-blue-50"
          name="file"
          type="file"
        />
        <span className="text-xs text-blue-200/45">A book with several projects is read as several offers.</span>
      </label>
      <div className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
        <label className="flex flex-col gap-1.5" htmlFor={`book-text-${sponsorId}`}>
          Or paste a posting
        </label>
        <textarea
          className={`${inputClass} h-24 py-2`}
          id={`book-text-${sponsorId}`}
          maxLength={40000}
          name="text"
          placeholder="Stage PFE — Développeur Flutter. Nous cherchons…"
        />
        <input
          aria-label="Name for the pasted posting"
          className={inputClass}
          maxLength={200}
          name="name"
          placeholder="A name for it (optional)"
        />
      </div>
      <div className="flex flex-col gap-3 md:col-span-2">
        <label className="inline-flex min-h-10 cursor-pointer items-center gap-2.5 text-sm text-blue-100">
          <input
            checked={isPublic}
            className="h-4 w-4 accent-blue-400"
            name="public"
            onChange={(e) => setPublic(e.target.checked)}
            type="checkbox"
          />
          Public: students see it on their dashboard once it&rsquo;s read
        </label>
        {!isPublic && (
          <p className="text-xs text-amber-200/80">
            Private: only {sponsorName}&rsquo;s recruiters and admins see it. You can make it public later.
          </p>
        )}
        <div>
          <button
            className="h-10 cursor-pointer rounded-lg bg-white/10 px-4 text-sm text-blue-50 hover:bg-white/15 disabled:opacity-50"
            disabled={sending}
            type="submit"
          >
            {sending ? "Sending…" : "Upload the book"}
          </button>
        </div>
      </div>
    </form>
  );
}
