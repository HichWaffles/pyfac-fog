"use client";

import { useRef, useState } from "react";
import { reextractAllAction } from "@/app/content-actions";
import { inputClass, Result, Submit } from "@/components/fields";
import { useKeptForm } from "@/components/useKeptForm";

/**
 * The owner's "re-extract all", behind a dialog that asks for the number of resumes to be typed: a deliberate step for
 * something that touches every student, and a check that the list hasn't grown since the page loaded. `outdated`: how
 * many were read with an older pipeline version than the extractor runs now (null: unknown), offered first.
 */
export default function ReextractAllButton({ count, outdated }: { count: number; outdated: number | null }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [typed, setTyped] = useState("");
  const [scope, setScope] = useState<"outdated" | "all">(outdated ? "outdated" : "all");
  const [state, onSubmit, pending] = useKeptForm(reextractAllAction, {});
  const chosen = scope === "outdated" && outdated !== null ? outdated : count;
  // A CV takes a few minutes; four run at a time on the extractor's model slots.
  const minutes = Math.max(5, Math.ceil(chosen * 1.5));
  return (
    <>
      <button
        className="cursor-pointer rounded-lg border border-amber-300/25 px-3 py-2 text-sm text-amber-100 hover:bg-amber-300/10 disabled:opacity-50"
        disabled={count === 0}
        onClick={() => dialog.current?.showModal()}
        type="button"
      >
        Re-extract…
      </button>
      <dialog
        aria-labelledby="reextract-all-title"
        className="m-auto w-[min(34rem,calc(100vw-2rem))] rounded-2xl border border-white/10 bg-[#071022] p-6 text-blue-50 backdrop:bg-black/60"
        ref={dialog}
      >
        <h2 className="text-xl font-light" id="reextract-all-title">
          Re-extract {chosen} resume{chosen === 1 ? "" : "s"}?
        </h2>
        <ul className="mt-4 list-disc space-y-2 pl-5 text-sm text-blue-100/85">
          <li>
            Each chosen student&rsquo;s current resume is read again from its stored file, with the latest pipeline and
            the final cleanup. The &ldquo;not a resume&rdquo; check is skipped.
          </li>
          <li>
            It takes roughly {minutes} minutes. New uploads go first; the batch uses the rest of the OpenAI quota
            meanwhile, so avoid it during the event.
          </li>
          <li>
            Each student&rsquo;s dashboard shows their resume as being reviewed until theirs is done. Saved profiles
            aren&rsquo;t touched.
          </li>
          <li>A resume whose new reading fails shows as refused to its student.</li>
        </ul>
        <form className="mt-6 space-y-4" onSubmit={onSubmit}>
          {outdated !== null && (
            <fieldset className="space-y-1">
              <legend className="mb-1 text-sm text-[var(--muted)]">Which resumes</legend>
              <label className="flex min-h-10 cursor-pointer items-center gap-2.5 text-sm text-blue-100">
                <input
                  checked={scope === "outdated"}
                  className="h-4 w-4 accent-amber-300"
                  disabled={outdated === 0}
                  name="scope"
                  onChange={() => {
                    setScope("outdated");
                    setTyped("");
                  }}
                  type="radio"
                  value="outdated"
                />
                {outdated === 0 ? "None was read with an older version" : `The ${outdated} read with an older version`}
              </label>
              <label className="flex min-h-10 cursor-pointer items-center gap-2.5 text-sm text-blue-100">
                <input
                  checked={scope === "all"}
                  className="h-4 w-4 accent-amber-300"
                  name="scope"
                  onChange={() => {
                    setScope("all");
                    setTyped("");
                  }}
                  type="radio"
                  value="all"
                />
                All {count}
              </label>
            </fieldset>
          )}
          <label className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
            Type {chosen} to confirm
            <input
              autoComplete="off"
              className={inputClass}
              inputMode="numeric"
              name="expected"
              onChange={(e) => setTyped(e.target.value.trim())}
              value={typed}
            />
          </label>
          <div className="flex flex-wrap items-center justify-end gap-3">
            <button
              autoFocus
              className="h-10 cursor-pointer rounded-lg px-4 text-sm text-blue-100 hover:bg-white/5"
              onClick={() => dialog.current?.close()}
              type="button"
            >
              {state.ok ? "Close" : "Cancel"}
            </button>
            {!state.ok &&
              (typed === String(chosen) ? (
                <Submit pending={pending} pendingText="Starting…">
                  Re-extract
                </Submit>
              ) : (
                <button className="h-10 rounded-lg bg-white/5 px-4 text-sm text-blue-200/50" disabled type="button">
                  Re-extract
                </button>
              ))}
          </div>
          <Result {...state} />
        </form>
      </dialog>
    </>
  );
}
