"use client";

import { useState } from "react";
import { saveSponsorAction, type FormResult } from "@/app/content-actions";
import { Check, Field, inputClass, Result, Submit } from "@/components/fields";
import LogoField from "@/components/LogoField";
import { useKeptForm } from "@/components/useKeptForm";
import type { Sponsor } from "@/lib/content";

const TIERS = ["PLATINUM", "GOLD", "SILVER", "BRONZE"];

const THIS_YEAR = [
  { value: "former", label: "Former sponsor only" },
  { value: "current", label: "Also a sponsor this year" },
  { value: "partner", label: "This year's partner" },
] as const;

/**
 * Create (no sponsor) or edit a sponsor. A former edition's sponsor can also be one of this year's (it keeps its
 * edition) or this year's partner. The partner fields (the site's partner card and /partner page) only show for a partner.
 */
export default function SponsorForm({
  sponsor,
  currentEdition,
  siteUrl,
  initial,
  makePartner = false,
}: {
  sponsor: Sponsor | null;
  currentEdition: number;
  siteUrl: string;
  initial?: FormResult;
  /** Opened from the sponsor list's empty partner slot: the form starts as this year's partner, to be saved. */
  makePartner?: boolean;
}) {
  const [state, onSubmit, pending] = useKeptForm(saveSponsorAction, initial ?? {});
  const startEdition = sponsor?.edition ?? currentEdition;
  const [partner, setPartner] = useState(sponsor?.is_partner || (makePartner && startEdition === currentEdition));
  const [edition, setEdition] = useState(startEdition);
  const [thisYear, setThisYear] = useState(
    sponsor?.is_current_partner || (makePartner && startEdition < currentEdition)
      ? "partner"
      : sponsor?.is_current
        ? "current"
        : "former",
  );
  const former = edition < currentEdition;
  // Its partner fields fill this year's partner card and page: for this year's own partner, or a former one chosen as it.
  const partnerPage = (former && thisYear === "partner") || (edition === currentEdition && partner);
  const s = sponsor;
  return (
    <form onSubmit={onSubmit} className="space-y-5">
      {s && <input name="id" type="hidden" value={s.id} />}
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Name">
          <input className={inputClass} defaultValue={s?.name} maxLength={120} name="name" required />
        </Field>
        <div className="grid grid-cols-2 gap-4">
          <Field label="Edition">
            <input
              className={inputClass}
              defaultValue={s?.edition ?? currentEdition}
              max={99}
              min={1}
              name="edition"
              onChange={(e) => setEdition(Number(e.target.value) || currentEdition)}
              required
              type="number"
            />
          </Field>
          <Field label="Tier">
            <select className={inputClass} defaultValue={s?.tier ?? (makePartner ? "PLATINUM" : "GOLD")} name="tier">
              {TIERS.map((t) => (
                <option key={t} value={t}>
                  {t.charAt(0) + t.slice(1).toLowerCase()}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <LogoField
          background={state.logo_background ?? s?.logo_background ?? "light"}
          key={state.logo_url ?? s?.logo_url ?? ""}
          siteUrl={siteUrl}
          url={state.logo_url ?? s?.logo_url ?? ""}
        />
        <Field label="Website (optional)">
          <input
            className={inputClass}
            defaultValue={s?.website ?? ""}
            name="website"
            placeholder="https://"
            type="url"
          />
        </Field>
        <Field label="Order within the tier" hint="Lower comes first.">
          <input className={inputClass} defaultValue={s?.display_order ?? 0} name="display_order" type="number" />
        </Field>
        <Field label="Description (optional)" wide>
          <textarea
            className={`${inputClass} h-24 py-2`}
            defaultValue={s?.description ?? ""}
            maxLength={2000}
            name="description"
          />
        </Field>
      </div>
      <div className="flex flex-wrap gap-x-8">
        <Check defaultChecked={s?.published ?? false} label="Published (shown on the site)" name="published" />
        <label className="inline-flex min-h-10 cursor-pointer items-center gap-2.5 text-sm text-blue-100">
          <input
            checked={partner}
            className="h-4 w-4 accent-blue-400"
            name="is_partner"
            onChange={(e) => setPartner(e.target.checked)}
            type="checkbox"
          />
          Partner of its edition (one per edition)
        </label>
      </div>
      {former && (
        <fieldset className="rounded-xl border border-white/5 p-4">
          <legend className="px-1 text-sm text-[var(--muted)]">PYFAC {currentEdition}</legend>
          <div className="flex flex-wrap gap-x-8">
            {THIS_YEAR.map((option) => (
              <label
                className="inline-flex min-h-10 cursor-pointer items-center gap-2.5 text-sm text-blue-100"
                key={option.value}
              >
                <input
                  checked={thisYear === option.value}
                  className="h-4 w-4 accent-blue-400"
                  name="this_year"
                  onChange={() => setThisYear(option.value)}
                  type="radio"
                  value={option.value}
                />
                {option.label}
              </label>
            ))}
          </div>
          <p className="mt-1 text-xs text-blue-200/45">
            {thisYear === "former"
              ? `Shown on the site only until PYFAC ${currentEdition} has sponsors.`
              : `Shown with PYFAC ${currentEdition}'s sponsors, and still listed as a PYFAC ${edition} sponsor.`}
          </p>
        </fieldset>
      )}
      {/* Hidden rather than removed when it isn't a partner, so its partner text is kept (and sent) on save. */}
      <div
        className={`${partner || partnerPage ? "grid" : "hidden"} gap-4 rounded-xl border border-white/5 p-4 sm:grid-cols-2`}
      >
        <p className="text-sm text-blue-100 sm:col-span-2">
          {partnerPage
            ? `Partner page: the site's partner card and pyfac.com/partner. Headline and intro are needed to publish it.`
            : `Partner page: only shown for PYFAC ${currentEdition}'s partner.`}
        </p>
        <Field label="Partner video (optional)" hint="A YouTube link or id.">
          <input className={inputClass} defaultValue={s?.partner_youtube_id ?? ""} name="partner_youtube_id" />
        </Field>
        <Field label="Partner headline">
          <input
            className={inputClass}
            defaultValue={s?.partner_headline ?? ""}
            maxLength={200}
            name="partner_headline"
          />
        </Field>
        <Field label="Partner intro" hint="Blank lines start new paragraphs." wide>
          <textarea
            className={`${inputClass} h-24 py-2`}
            defaultValue={s?.partner_intro ?? ""}
            maxLength={2000}
            name="partner_intro"
          />
        </Field>
      </div>
      <div className="flex flex-wrap items-center gap-4">
        <Submit pending={pending} pendingText="Saving…">
          {s ? "Save sponsor" : "Add sponsor"}
        </Submit>
        <Result {...state} />
      </div>
    </form>
  );
}
