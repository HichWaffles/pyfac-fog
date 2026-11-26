"use client";

import { useActionState, useState } from "react";
import { createApiKeyAction, type KeyResult } from "@/app/actions";
import { Field, inputClass, Result, Submit } from "@/components/fields";

/** Makes a data API key and shows it once (only its hash is kept). The form clears after each key. */
export default function ApiKeyForm() {
  const [state, action, pending] = useActionState<KeyResult, FormData>(createApiKeyAction, {});
  const [copied, setCopied] = useState(false);
  return (
    <div className="space-y-5">
      <form action={action} className="space-y-5" onSubmit={() => setCopied(false)}>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field hint="A team or person, and what for." label="Who it's for">
            <input
              className={inputClass}
              maxLength={120}
              name="name"
              placeholder="Innovation team, matching prototype"
              required
            />
          </Field>
          <Field hint="It stops working on its own after this." label="Lifetime">
            <select className={inputClass} defaultValue="6" name="months">
              <option value="1">1 month</option>
              <option value="3">3 months</option>
              <option value="6">6 months</option>
              <option value="12">12 months</option>
            </select>
          </Field>
        </div>
        <fieldset className="grid gap-3 sm:grid-cols-2">
          <legend className="mb-1 text-sm text-[var(--muted)]">What it may read</legend>
          <label className="flex cursor-pointer items-start gap-2.5 text-sm text-blue-100">
            <input className="mt-0.5 h-4 w-4 accent-blue-400" defaultChecked name="scope_profiles" type="checkbox" />
            <span>
              Structured resumes (JSON)
              <span className="block text-xs text-blue-200/50">
                List every student&rsquo;s latest resume, search them by name or email, read one.
              </span>
            </span>
          </label>
          <label className="flex cursor-pointer items-start gap-2.5 text-sm text-blue-100">
            <input className="mt-0.5 h-4 w-4 accent-blue-400" name="scope_files" type="checkbox" />
            <span>
              Original files (PDF / DOCX)
              <span className="block text-xs text-blue-200/50">Download the file a student uploaded.</span>
            </span>
          </label>
          <label className="flex cursor-pointer items-start gap-2.5 text-sm text-blue-100">
            <input className="mt-0.5 h-4 w-4 accent-blue-400" name="scope_match" type="checkbox" />
            <span>
              Matching
              <span className="block text-xs text-blue-200/50">
                Rank every student against a query in plain language (POST /v1/match) or a posting of your own (POST
                /v1/match/job). With structured resumes too, each result comes with its profile.
              </span>
            </span>
          </label>
          <label className="flex cursor-pointer items-start gap-2.5 text-sm text-blue-100">
            <input className="mt-0.5 h-4 w-4 accent-blue-400" name="scope_relevant" type="checkbox" />
            <span>
              Relevance
              <span className="block text-xs text-blue-200/50">
                A student&rsquo;s closest sponsors and offers, with scores (GET /v1/resumes/{"{job_id}"}/relevant), or a
                resume of your own&rsquo;s (POST /v1/relevant).
              </span>
            </span>
          </label>
          <label className="flex cursor-pointer items-start gap-2.5 text-sm text-blue-100">
            <input className="mt-0.5 h-4 w-4 accent-blue-400" name="scope_similar" type="checkbox" />
            <span>
              Similarity
              <span className="block text-xs text-blue-200/50">
                How similar two things are: texts, resumes, postings, offers or sponsors (POST /v1/similar).
              </span>
            </span>
          </label>
        </fieldset>
        <div className="flex flex-wrap items-center gap-4">
          <Submit pending={pending} pendingText="Creating…">
            Create key
          </Submit>
          <Result error={state.error} />
        </div>
      </form>
      {state.key && (
        <div className="rounded-xl border border-emerald-300/20 bg-emerald-300/5 p-4" role="status">
          <p className="text-sm text-emerald-100">
            Key for {state.name}, valid {state.months} month{state.months === 1 ? "" : "s"}. Copy it now: it won&rsquo;t
            be shown again.
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <code className="min-w-0 break-all rounded-lg bg-black/40 px-3 py-2 text-sm text-blue-50">{state.key}</code>
            <button
              className="h-10 cursor-pointer rounded-lg bg-white/10 px-4 text-sm text-blue-50 hover:bg-white/15"
              type="button"
              onClick={() => navigator.clipboard.writeText(state.key!).then(() => setCopied(true))}
            >
              {copied ? "Copied" : "Copy"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
