"use client";

/** The retrieval service didn't answer (or anything else went wrong): try again, never "no access". */
export default function Failed({ reset }: { error: Error; reset: () => void }) {
  return (
    <main className="grid min-h-dvh place-items-center px-4 py-16">
      <div className="glass w-full max-w-md rounded-3xl p-8 text-center sm:p-10">
        <h1 className="display text-2xl font-semibold text-ink">Something didn&apos;t load</h1>
        <p className="mt-2 text-ink-2">Try again in a moment.</p>
        <button
          className="mt-6 inline-flex h-11 cursor-pointer items-center rounded-xl bg-accent px-5 font-semibold text-white hover:bg-[var(--accent-hover)]"
          onClick={reset}
          type="button"
        >
          Try again
        </button>
      </div>
    </main>
  );
}
