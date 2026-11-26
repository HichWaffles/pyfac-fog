"use client";

import { useActionState, useState } from "react";
import { createEnrollmentToken, type TokenResult } from "@/app/actions";

/** Creates a one-time enrollment token and shows it once, with what to do with it. */
export default function EnrollForm() {
  const [state, action, pending] = useActionState<TokenResult, FormData>(createEnrollmentToken, {});
  const [copied, setCopied] = useState(false);
  return (
    <div>
      <form action={action} className="flex flex-wrap items-end gap-3">
        <label className="flex min-w-[12rem] flex-1 flex-col gap-1.5 text-sm text-[var(--muted)]">
          Laptop name
          <input
            name="name"
            required
            maxLength={80}
            placeholder="e.g. nour-thinkpad-llm"
            className="h-10 rounded-lg border border-white/10 bg-black/30 px-3 text-blue-50 placeholder:text-blue-200/30"
          />
        </label>
        <label className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
          Trust
          <select
            name="tier"
            defaultValue="trusted"
            className="h-10 rounded-lg border border-white/10 bg-black/30 px-3 text-blue-50"
          >
            <option value="trusted">Trusted (team member)</option>
            <option value="standard">Standard (redacted inputs only)</option>
          </select>
        </label>
        <button
          type="submit"
          disabled={pending}
          className="h-10 cursor-pointer rounded-lg bg-white/10 px-4 text-sm text-blue-50 hover:bg-white/15 disabled:opacity-50"
        >
          {pending ? "Creating…" : "Create token"}
        </button>
      </form>
      {state.error && (
        <p role="alert" className="mt-3 text-sm text-rose-200">
          {state.error}
        </p>
      )}
      {state.token && (
        <div className="mt-4 rounded-xl border border-cyan-300/20 bg-cyan-300/5 p-4 text-sm">
          <p className="text-blue-50">
            Token for <strong className="font-medium">{state.name}</strong>, valid{" "}
            {Math.round((state.expiresInS ?? 0) / 60)} min, usable once. It is shown only now.
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <code className="break-all rounded-md bg-black/40 px-2 py-1 font-mono text-cyan-100">{state.token}</code>
            <button
              type="button"
              className="cursor-pointer rounded-md border border-white/10 px-2 py-1 text-blue-100 hover:bg-white/5"
              onClick={async () => {
                await navigator.clipboard.writeText(state.token!);
                setCopied(true);
              }}
            >
              {copied ? "Copied" : "Copy"}
            </button>
          </div>
          <p className="mt-3 text-[var(--muted)]">
            On the laptop, from the <code>pyfac-fog</code> folder:{" "}
            <code>.\join.ps1 -Orchestrator &lt;host&gt; -Name &lt;name&gt; -LlmToken &lt;token&gt;</code> (or{" "}
            <code>-EmbedToken</code>; <code>./join.sh</code> on macOS and Linux). It checks Docker, picks the workers
            and waits until the laptop is accepted.
          </p>
        </div>
      )}
    </div>
  );
}
