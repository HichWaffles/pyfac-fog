"use client";

import { deleteStudentAction } from "@/app/content-actions";
import { inputClass, Result } from "@/components/fields";
import { useKeptForm } from "@/components/useKeptForm";

/** Carrying out a deletion request (emailed to the team, see the site's "Your data" page). Typing "delete" confirms. */
export default function DeleteStudentForm({ id, hasResume }: { id: string; hasResume: boolean }) {
  const [state, onSubmit, pending] = useKeptForm(deleteStudentAction, {});
  return (
    <form onSubmit={onSubmit} className="space-y-4">
      <input name="id" type="hidden" value={id} />
      <fieldset className="space-y-2">
        <legend className="mb-1 text-sm text-[var(--muted)]">What to delete</legend>
        {hasResume && (
          <label className="flex min-h-10 cursor-pointer items-center gap-2.5 text-sm text-blue-100">
            <input className="accent-rose-300" defaultChecked name="scope" type="radio" value="resume" />
            The resume and everything read from it
          </label>
        )}
        <label className="flex min-h-10 cursor-pointer items-center gap-2.5 text-sm text-blue-100">
          <input className="accent-rose-300" defaultChecked={!hasResume} name="scope" type="radio" value="everything" />
          Everything: resume, profile, upload log and account
        </label>
      </fieldset>
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
          Type delete to confirm
          <input autoComplete="off" className={`${inputClass} w-48`} name="confirm" pattern="delete" required />
        </label>
        <button
          className="h-10 cursor-pointer rounded-lg border border-rose-300/25 px-4 text-sm text-rose-100 hover:bg-rose-300/10 disabled:opacity-50"
          disabled={pending}
          type="submit"
        >
          {pending ? "Deleting…" : "Delete"}
        </button>
      </div>
      <Result {...state} />
    </form>
  );
}
