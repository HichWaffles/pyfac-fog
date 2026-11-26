"use client";

import {
  addDomainAction,
  addRecruiterAction,
  saveDescriptionAction,
  saveSeatCapAction,
  saveTierSharesAction,
} from "@/app/recruit-actions";
import { Field, inputClass, Result, Submit } from "@/components/fields";
import { useKeptForm } from "@/components/useKeptForm";

const TIERS = ["PLATINUM", "GOLD", "SILVER", "BRONZE"] as const;

export function TierSharesForm({ shares }: { shares: Partial<Record<(typeof TIERS)[number], number>> }) {
  const [state, onSubmit, pending] = useKeptForm(saveTierSharesAction, {});
  return (
    <form onSubmit={onSubmit} className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-4">
        {TIERS.map((tier) => (
          <Field
            hint={shares[tier] == null ? "Empty: sees nobody." : undefined}
            key={tier}
            label={tier.charAt(0) + tier.slice(1).toLowerCase()}
          >
            <span className="relative">
              <input
                className={`${inputClass} tabular pr-8`}
                defaultValue={shares[tier] ?? ""}
                inputMode="decimal"
                name={tier}
                placeholder="—"
              />
              <span
                aria-hidden
                className="pointer-events-none absolute inset-y-0 right-3 grid place-items-center text-blue-200/50"
              >
                %
              </span>
            </span>
          </Field>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-4">
        <Submit pending={pending} pendingText="Saving…">
          Save shares
        </Submit>
        <Result {...state} />
      </div>
    </form>
  );
}

export function DescriptionForm({
  sponsorId,
  description,
  tags,
}: {
  sponsorId: number;
  description: string;
  tags: string[];
}) {
  const [state, onSubmit, pending] = useKeptForm(saveDescriptionAction, {});
  return (
    <form onSubmit={onSubmit} className="space-y-4">
      <input name="sponsor_id" type="hidden" value={sponsorId} />
      <Field
        hint="Who this sponsor hires: fields, roles, technologies, level. Students closest to it make up the pool."
        label="Description"
        wide
      >
        <textarea
          className={`${inputClass} h-auto min-h-36 py-2.5 leading-6`}
          defaultValue={description}
          maxLength={4000}
          name="description"
          placeholder="e.g. Embedded systems and IoT: C/C++, microcontrollers, RTOS, PCB design; engineering students for PFE internships."
        />
      </Field>
      <Field
        hint="Up to 12, separated by commas. They count for 30 % of closeness: the share of them a student has."
        label="Key skills"
        wide
      >
        <input
          className={inputClass}
          defaultValue={tags.join(", ")}
          maxLength={800}
          name="skill_tags"
          placeholder="e.g. C++, embedded systems, RTOS, PCB design"
        />
      </Field>
      <div className="flex flex-wrap items-center gap-4">
        <Submit pending={pending} pendingText="Saving…">
          Save description
        </Submit>
        <Result {...state} />
      </div>
    </form>
  );
}

export function AddDomainForm({ sponsorId }: { sponsorId: number }) {
  const [state, onSubmit, pending] = useKeptForm(addDomainAction, {});
  return (
    <form onSubmit={onSubmit} className="space-y-4">
      <input name="sponsor_id" type="hidden" value={sponsorId} />
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
          Email domain
          <input
            autoComplete="off"
            className={inputClass}
            name="domain"
            placeholder="company.com"
            required
            spellCheck={false}
          />
        </label>
        <label className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
          Type it again
          <input
            autoComplete="off"
            className={inputClass}
            name="confirm"
            onPaste={(e) => e.preventDefault()}
            required
            spellCheck={false}
          />
        </label>
      </div>
      <label className="flex cursor-pointer items-start gap-2.5 text-sm text-blue-100">
        <input className="mt-0.5 h-4 w-4 accent-blue-400" name="any_address" type="checkbox" />
        <span>
          Also any verified address of the domain
          <span className="block text-xs text-blue-200/50">
            For companies not on Google Workspace (Microsoft 365). Weaker: a personal Google account made with a work
            address keeps working after its owner leaves the company.
          </span>
        </span>
      </label>
      <div className="flex flex-wrap items-center gap-4">
        <Submit pending={pending} pendingText="Adding…">
          Allow domain
        </Submit>
        <Result {...state} />
      </div>
    </form>
  );
}

export function SeatCapForm({ sponsorId, cap, seats }: { sponsorId: number; cap: number | null; seats: number }) {
  const [state, onSubmit, pending] = useKeptForm(saveSeatCapAction, {});
  return (
    <form onSubmit={onSubmit} className="flex flex-wrap items-end gap-3">
      <input name="sponsor_id" type="hidden" value={sponsorId} />
      <Field hint={`${seats} now. Empty: no cap. You can still add people by hand beyond it.`} label="Seat cap">
        <input
          className={`${inputClass} tabular w-28`}
          defaultValue={cap ?? ""}
          inputMode="numeric"
          name="seat_cap"
          placeholder="—"
        />
      </Field>
      <Submit pending={pending} pendingText="Saving…">
        Save cap
      </Submit>
      <div className="w-full">
        <Result {...state} />
      </div>
    </form>
  );
}

export function AddRecruiterForm({ sponsorId }: { sponsorId: number }) {
  const [state, onSubmit, pending] = useKeptForm(addRecruiterAction, {});
  return (
    <form onSubmit={onSubmit} className="flex flex-wrap items-end gap-3">
      <input name="sponsor_id" type="hidden" value={sponsorId} />
      <label className="flex min-w-[16rem] flex-1 flex-col gap-1.5 text-sm text-[var(--muted)]">
        Google email
        <input
          autoComplete="off"
          className={inputClass}
          name="email"
          placeholder="recruiter@company.com"
          required
          type="email"
        />
      </label>
      <Submit pending={pending} pendingText="Adding…">
        Add recruiter
      </Submit>
      <div className="w-full">
        <Result {...state} />
      </div>
    </form>
  );
}
