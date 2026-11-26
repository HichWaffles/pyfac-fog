"use client";

import { addImpliesAction } from "@/app/skill-links-actions";
import { inputClass, Result, Submit } from "@/components/fields";
import { useKeptForm } from "@/components/useKeptForm";

/** An admin's own implies link: "React" implies "JavaScript", by the skills' names in the ontology. */
export default function AddImpliesForm() {
  const [state, onSubmit, pending] = useKeptForm(addImpliesAction, {});
  return (
    <form className="flex flex-wrap items-end gap-3" onSubmit={onSubmit}>
      <label className="flex min-w-[10rem] flex-1 flex-col gap-1.5 text-sm text-[var(--muted)]">
        Having
        <input autoComplete="off" className={inputClass} name="subject" placeholder="React" required />
      </label>
      <label className="flex min-w-[10rem] flex-1 flex-col gap-1.5 text-sm text-[var(--muted)]">
        means having
        <input autoComplete="off" className={inputClass} name="object" placeholder="JavaScript" required />
      </label>
      <label className="flex min-w-[14rem] flex-[2] flex-col gap-1.5 text-sm text-[var(--muted)]">
        Why (optional)
        <input
          autoComplete="off"
          className={inputClass}
          maxLength={200}
          name="reason"
          placeholder="React is built on JavaScript."
        />
      </label>
      <Submit pending={pending} pendingText="Adding…">
        Add link
      </Submit>
      <div className="w-full">
        <Result {...state} />
      </div>
    </form>
  );
}
