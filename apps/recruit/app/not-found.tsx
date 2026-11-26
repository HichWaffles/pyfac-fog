import Link from "next/link";

/** A student, offer or page that isn't there, or isn't one this recruiter sees: the same answer for both. */
export default function NotFound() {
  return (
    <main className="grid min-h-dvh place-items-center px-4 py-16">
      <div className="glass w-full max-w-md rounded-3xl p-8 text-center sm:p-10">
        <h1 className="display text-2xl font-semibold text-ink">Nothing here</h1>
        <p className="mt-2 text-ink-2">This page doesn&apos;t exist, or is no longer available.</p>
        <Link
          className="mt-6 inline-flex h-11 items-center rounded-xl bg-accent px-5 font-semibold text-white hover:bg-[var(--accent-hover)]"
          href="/"
        >
          Back to the students
        </Link>
      </div>
    </main>
  );
}
