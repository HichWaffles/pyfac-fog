import type { ReactNode } from "react";

// Form pieces shared by the content forms, in the look of the existing "Add admin" form.
export const inputClass =
  "h-10 w-full rounded-lg border border-white/10 bg-black/30 px-3 text-blue-50 placeholder:text-blue-200/30";

export function Field({
  label,
  hint,
  children,
  wide = false,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
  wide?: boolean;
}) {
  return (
    <label className={`flex flex-col gap-1.5 text-sm text-[var(--muted)] ${wide ? "sm:col-span-2" : ""}`}>
      {label}
      {children}
      {hint && <span className="text-xs text-blue-200/45">{hint}</span>}
    </label>
  );
}

export function Check({ name, label, defaultChecked }: { name: string; label: string; defaultChecked: boolean }) {
  return (
    <label className="inline-flex min-h-10 cursor-pointer items-center gap-2.5 text-sm text-blue-100">
      <input className="h-4 w-4 accent-blue-400" defaultChecked={defaultChecked} name={name} type="checkbox" />
      {label}
    </label>
  );
}

export function Submit({
  pending,
  children,
  pendingText,
}: {
  pending: boolean;
  children: ReactNode;
  pendingText: string;
}) {
  return (
    <button
      className="h-10 cursor-pointer rounded-lg bg-white/10 px-4 text-sm text-blue-50 hover:bg-white/15 disabled:opacity-50"
      disabled={pending}
      type="submit"
    >
      {pending ? pendingText : children}
    </button>
  );
}

export function Result({ error, ok }: { error?: string; ok?: string }) {
  return (
    <p aria-live="polite" className="text-sm">
      {error && <span className="text-rose-200">{error}</span>}
      {ok && <span className="text-emerald-200">{ok}</span>}
    </p>
  );
}
