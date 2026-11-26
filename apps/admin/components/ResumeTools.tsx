"use client";

import { useState } from "react";

const linkClass =
  "cursor-pointer rounded-md px-2.5 py-1 text-sm text-blue-100 underline decoration-blue-300/40 underline-offset-4 hover:text-white";

/**
 * The student's CV file and what was read from it, each loaded only when an admin asks (every read is recorded by
 * pyfac-data-api): a PDF shown in the page, a DOCX downloaded, the extracted profile as JSON.
 */
export default function ResumeTools({ id, isPdf, canPreview }: { id: string; isPdf: boolean; canPreview: boolean }) {
  const base = `/api/students/${encodeURIComponent(id)}`;
  const [preview, setPreview] = useState(false);
  const [extracted, setExtracted] = useState<{ state: "idle" | "loading" | "shown" | "error"; text?: string }>({
    state: "idle",
  });
  const [copied, setCopied] = useState(false);

  if (!canPreview) {
    return (
      <p className="text-sm text-[var(--muted)]">
        Previews are off: the admin app needs DATA_API_URL and ADMIN_FILES_SECRET.
      </p>
    );
  }

  const showExtracted = async () => {
    if (extracted.state === "shown") return setExtracted({ state: "idle" });
    setExtracted({ state: "loading" });
    const res = await fetch(`${base}/extracted`, { cache: "no-store" }).catch(() => null);
    const body = await res?.json().catch(() => null);
    if (!res?.ok) return setExtracted({ state: "error", text: body?.error ?? "Couldn't load the extracted data." });
    setExtracted({ state: "shown", text: JSON.stringify(body.profile, null, 2) });
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-1">
        {isPdf && (
          <button aria-expanded={preview} className={linkClass} onClick={() => setPreview((p) => !p)} type="button">
            {preview ? "Hide preview" : "Show preview"}
          </button>
        )}
        {isPdf && (
          <a className={linkClass} href={base + "/resume"} rel="noopener noreferrer" target="_blank">
            Open in a new tab
          </a>
        )}
        <a className={linkClass} href={`${base}/resume?download=1`}>
          Download
        </a>
        <button
          aria-expanded={extracted.state === "shown"}
          className={linkClass}
          disabled={extracted.state === "loading"}
          onClick={showExtracted}
          type="button"
        >
          {extracted.state === "loading"
            ? "Loading…"
            : extracted.state === "shown"
              ? "Hide extracted data"
              : "Show extracted data (JSON)"}
        </button>
      </div>
      {preview && (
        <iframe
          className="h-[75vh] w-full rounded-lg border border-white/10 bg-white"
          src={base + "/resume"}
          title="Resume preview"
        />
      )}
      {extracted.state === "error" && (
        <p className="text-sm text-rose-200" role="alert">
          {extracted.text}
        </p>
      )}
      {extracted.state === "shown" && (
        <div className="relative">
          <button
            className={`${linkClass} absolute right-2 top-2 bg-black/40`}
            type="button"
            onClick={() =>
              navigator.clipboard.writeText(extracted.text ?? "").then(
                () => setCopied(true),
                () => setCopied(false),
              )
            }
          >
            {copied ? "Copied" : "Copy"}
          </button>
          <pre className="max-h-[60vh] overflow-auto rounded-lg border border-white/10 bg-black/40 p-4 text-xs leading-5 text-blue-100">
            {extracted.text}
          </pre>
        </div>
      )}
    </div>
  );
}
