"use client";

import { saveSettingsAction } from "@/app/content-actions";
import { Check, Field, inputClass, Result, Submit } from "@/components/fields";
import { useKeptForm } from "@/components/useKeptForm";

/** The ISO time the site stores, as a datetime-local value in Tunis time (UTC+1). */
function local(iso?: string): string {
  if (!iso || Number.isNaN(Date.parse(iso))) return "";
  return new Date(Date.parse(iso) + 60 * 60 * 1000).toISOString().slice(0, 16);
}

export default function SettingsForm({
  values,
  defaults,
}: {
  values: { event_start?: string; event_end?: string; tagline?: string; resume_skip?: string };
  defaults: { start: string; end: string };
}) {
  const [state, onSubmit, pending] = useKeptForm(saveSettingsAction, {});
  return (
    <form onSubmit={onSubmit} className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-2">
        {/* What the site shows now: the saved time, else the site's own default (which the site falls back to). */}
        <Field
          hint={values.event_start ? "Tunis time." : "Tunis time. The site's default, not saved yet."}
          label="Starts"
        >
          <input
            className={inputClass}
            defaultValue={local(values.event_start ?? defaults.start)}
            name="event_start"
            type="datetime-local"
          />
        </Field>
        <Field hint={values.event_end ? "Tunis time." : "Tunis time. The site's default, not saved yet."} label="Ends">
          <input
            className={inputClass}
            defaultValue={local(values.event_end ?? defaults.end)}
            name="event_end"
            type="datetime-local"
          />
        </Field>
        <Field hint="Empty hides it." label="Tagline" wide>
          <input className={inputClass} defaultValue={values.tagline ?? ""} maxLength={160} name="tagline" />
        </Field>
      </div>
      <div>
        <Check
          defaultChecked={values.resume_skip === "on"}
          label="Students may skip the resume and fill in their profile by hand"
          name="resume_skip"
        />
        <p className="text-xs text-blue-200/45">
          Off by default. They confirm in a dialog, and can upload a resume later at any time.
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-4">
        <Submit pending={pending} pendingText="Saving…">
          Save event details
        </Submit>
        <Result {...state} />
      </div>
    </form>
  );
}
