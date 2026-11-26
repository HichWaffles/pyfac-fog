"use client";

import { useActionState } from "react";
import { addAdmin, type AdminResult } from "@/app/actions";

export default function AddAdminForm() {
  const [state, action, pending] = useActionState<AdminResult, FormData>(addAdmin, {});
  return (
    <form action={action} className="flex flex-wrap items-end gap-3">
      <label className="flex min-w-[16rem] flex-1 flex-col gap-1.5 text-sm text-[var(--muted)]">
        Google email
        <input
          name="email"
          type="email"
          required
          autoComplete="off"
          placeholder="name@gmail.com"
          className="h-10 rounded-lg border border-white/10 bg-black/30 px-3 text-blue-50 placeholder:text-blue-200/30"
        />
      </label>
      <button
        type="submit"
        disabled={pending}
        className="h-10 cursor-pointer rounded-lg bg-white/10 px-4 text-sm text-blue-50 hover:bg-white/15 disabled:opacity-50"
      >
        {pending ? "Adding…" : "Add admin"}
      </button>
      <p aria-live="polite" className="w-full text-sm">
        {state.error && <span className="text-rose-200">{state.error}</span>}
        {state.added && <span className="text-emerald-200">{state.added} can sign in now.</span>}
      </p>
    </form>
  );
}
