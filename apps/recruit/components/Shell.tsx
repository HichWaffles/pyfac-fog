import Link from "next/link";
import { signOut } from "@/lib/auth";
import type { Me } from "@/lib/retrieval";

/** Every signed-in page: the site's glass bar (who is signed in, for which sponsor), then the page. */
export default function Shell({ who, children }: { who: Me; children: React.ReactNode }) {
  async function leave() {
    "use server";
    await signOut({ redirectTo: "/signin" });
  }
  return (
    <>
      <div className="sticky top-0 z-20 px-3 pt-3 sm:px-6">
        <header className="glass mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-x-6 gap-y-2 rounded-2xl px-4 py-3 sm:px-5">
          <Link className="flex items-center gap-2.5" href="/">
            {/* eslint-disable-next-line @next/next/no-img-element -- a static SVG: nothing for next/image to optimise */}
            <img alt="PYFAC 12" className="h-6 w-auto" height={960} src="/brand/pf12-black-short.svg" width={4999} />
            <span className="caption">Talent</span>
          </Link>
          <nav aria-label="Sections" className="flex items-center gap-1 text-sm font-semibold">
            <Link
              className="rounded-lg px-2.5 py-1.5 text-ink-2 transition-colors hover:bg-accent-soft hover:text-ink"
              href="/"
            >
              Students
            </Link>
            <Link
              className="rounded-lg px-2.5 py-1.5 text-ink-2 transition-colors hover:bg-accent-soft hover:text-ink"
              href="/offers"
            >
              Offers
            </Link>
          </nav>
          <form action={leave} className="flex min-w-0 items-center gap-4 text-sm">
            <span className="min-w-0 truncate text-ink-3" title={who.email}>
              <span className="font-semibold text-ink">{who.sponsor ? who.sponsor.name : "Admin"}</span> · {who.email}
            </span>
            <button
              className="shrink-0 cursor-pointer rounded-lg px-2.5 py-1.5 font-medium text-ink-2 transition-colors hover:bg-accent-soft hover:text-ink"
              type="submit"
            >
              Sign out
            </button>
          </form>
        </header>
      </div>
      <main className="mx-auto max-w-7xl px-4 pb-20 sm:px-8">{children}</main>
    </>
  );
}
