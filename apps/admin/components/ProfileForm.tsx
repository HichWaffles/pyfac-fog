"use client";

import { useState } from "react";
import { saveProfileAction } from "@/app/content-actions";
import { Field, inputClass, Result, Submit } from "@/components/fields";
import { useKeptForm } from "@/components/useKeptForm";
import type { ProfileState } from "@/lib/content";
import { ACADEMIC_STATUSES, ESTABLISHMENTS, OTHER_ESTABLISHMENT } from "@/lib/profile-options";

/**
 * The student's profile card, editable: the same fields and rules as on their dashboard. A field the student (or an
 * admin) set by hand says so: a new CV never refills it. Saving here marks the fields changed as set by hand.
 */
export default function ProfileForm({ id, profile }: { id: string; profile: ProfileState | null }) {
  const [state, onSubmit, pending] = useKeptForm(saveProfileAction, {});
  const [establishment, setEstablishment] = useState(profile?.establishment ?? "");
  const edited = new Set(profile?.edited_fields ?? []);
  const hint = (field: string) =>
    !profile
      ? undefined
      : edited.has(field)
        ? "Set by hand: kept when a CV is read again."
        : profile.filled_from_resume_at
          ? "From the resume: updated when a new CV is read."
          : undefined;
  return (
    <form onSubmit={onSubmit} className="space-y-5">
      <input name="id" type="hidden" value={id} />
      <div className="grid gap-4 sm:grid-cols-2">
        <Field hint={hint("firstName")} label="First name">
          <input
            className={inputClass}
            defaultValue={profile?.first_name ?? ""}
            maxLength={80}
            name="first_name"
            required
          />
        </Field>
        <Field hint={hint("lastName")} label="Last name">
          <input
            className={inputClass}
            defaultValue={profile?.last_name ?? ""}
            maxLength={80}
            name="last_name"
            required
          />
        </Field>
        <Field hint={hint("academicStatus")} label="Academic status">
          <select className={inputClass} defaultValue={profile?.academic_status ?? ""} name="academic_status" required>
            <option disabled value="">
              Choose…
            </option>
            {ACADEMIC_STATUSES.map((s) => (
              <option key={s.key} value={s.key}>
                {s.label}
              </option>
            ))}
          </select>
        </Field>
        <Field hint={hint("establishment")} label="School or company">
          <select
            className={inputClass}
            name="establishment"
            onChange={(e) => setEstablishment(e.target.value)}
            required
            value={establishment}
          >
            <option disabled value="">
              Choose…
            </option>
            {ESTABLISHMENTS.map((e) => (
              <option key={e.key} value={e.key}>
                {e.label}
              </option>
            ))}
          </select>
        </Field>
        {establishment === OTHER_ESTABLISHMENT && (
          <Field label="School name" wide>
            <input
              className={inputClass}
              defaultValue={profile?.establishment_other ?? ""}
              maxLength={120}
              name="establishment_other"
              required
            />
          </Field>
        )}
        <Field hint={hint("githubUrl")} label="GitHub (optional)">
          <input
            className={inputClass}
            defaultValue={profile?.github_url ?? ""}
            name="github_url"
            placeholder="github.com/…"
          />
        </Field>
        <Field hint={hint("linkedinUrl")} label="LinkedIn (optional)">
          <input
            className={inputClass}
            defaultValue={profile?.linkedin_url ?? ""}
            name="linkedin_url"
            placeholder="linkedin.com/in/…"
          />
        </Field>
      </div>
      <div className="flex flex-wrap items-center gap-4">
        <Submit pending={pending} pendingText="Saving…">
          {profile ? "Save profile" : "Create profile"}
        </Submit>
        <Result {...state} />
      </div>
    </form>
  );
}
