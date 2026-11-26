"use client";

import { useRef } from "react";
import { reextractResumeAction } from "@/app/content-actions";
import { Result, Submit } from "@/components/fields";
import { useKeptForm } from "@/components/useKeptForm";

/**
 * The owner's re-extraction, behind a confirmation dialog. Shown to the owner only; the action checks again.
 */
export default function ReextractButton({
  id,
  jobId,
  filename,
}: {
  id: string;
  jobId: string;
  filename: string | null;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [state, onSubmit, pending] = useKeptForm(reextractResumeAction, {});
  return (
    <>
      <button
        className="cursor-pointer rounded-md border border-amber-300/25 px-2.5 py-1 text-sm text-amber-100 hover:bg-amber-300/10"
        onClick={() => dialog.current?.showModal()}
        type="button"
      >
        Re-extract…
      </button>
      <dialog
        aria-labelledby="reextract-title"
        className="m-auto w-[min(32rem,calc(100vw-2rem))] rounded-2xl border border-white/10 bg-[#071022] p-6 text-blue-50 backdrop:bg-black/60"
        ref={dialog}
      >
        <h2 className="text-xl font-light" id="reextract-title">
          Re-extract this resume?
        </h2>
        <ul className="mt-4 list-disc space-y-2 pl-5 text-sm text-blue-100/85">
          <li>
            {filename ?? "The file"} is read again from the stored file, with the latest pipeline and the final cleanup.
          </li>
          <li>
            The &ldquo;not a resume&rdquo; check is skipped. The virus scan is not run again (same file, already clean).
          </li>
          <li>
            The student&rsquo;s dashboard shows it as being reviewed for a few minutes. Their saved profile isn&rsquo;t
            touched.
          </li>
          <li>If the new reading fails, the student sees it as refused.</li>
        </ul>
        <form className="mt-6 space-y-4" onSubmit={onSubmit}>
          <input name="id" type="hidden" value={id} />
          <input name="job_id" type="hidden" value={jobId} />
          <div className="flex flex-wrap items-center justify-end gap-3">
            <button
              autoFocus
              className="h-10 cursor-pointer rounded-lg px-4 text-sm text-blue-100 hover:bg-white/5"
              onClick={() => dialog.current?.close()}
              type="button"
            >
              {state.ok ? "Close" : "Cancel"}
            </button>
            {!state.ok && (
              <Submit pending={pending} pendingText="Starting…">
                Re-extract
              </Submit>
            )}
          </div>
          <Result {...state} />
        </form>
      </dialog>
    </>
  );
}
