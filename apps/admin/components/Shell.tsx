import Link from "next/link";
import { signOut } from "@/lib/auth";

const PAGES = [
  { href: "/", label: "Queue & health" },
  { href: "/laptops", label: "Laptops" },
  { href: "/content", label: "Content" },
  { href: "/sponsors", label: "Sponsors" },
  { href: "/students", label: "Students" },
  { href: "/recruiting", label: "Recruiting" },
  { href: "/skill-links", label: "Skill links" },
  { href: "/certificates", label: "Certificates" },
  { href: "/ontology", label: "Ontology" },
  { href: "/api-keys", label: "API keys" },
  { href: "/admins", label: "Admins" },
];

/** Every signed-in page: the navigation, who is signed in, and the page itself (`wide`: a page that needs the room). */
export default function Shell({
  current,
  email,
  wide = false,
  children,
}: {
  current: string;
  email: string;
  wide?: boolean;
  children: React.ReactNode;
}) {
  async function leave() {
    "use server";
    await signOut({ redirectTo: "/signin" });
  }
  return (
    <div className={`mx-auto px-4 pb-16 sm:px-6 ${wide ? "max-w-[110rem]" : "max-w-6xl"}`}>
      <header className="flex flex-wrap items-center justify-between gap-4 py-6">
        <div className="flex items-baseline gap-3">
          <span className="text-xl font-medium text-blue-50" style={{ fontFamily: "var(--font-space-grotesk)" }}>
            PYFAC 12
          </span>
          <span className="text-sm uppercase tracking-[0.2em] text-cyan-300/80">Admin</span>
        </div>
        <nav aria-label="Admin" className="flex flex-wrap gap-1">
          {PAGES.map((p) => (
            <Link
              key={p.href}
              href={p.href}
              aria-current={current === p.href ? "page" : undefined}
              className={`rounded-lg px-3 py-2 text-sm transition-colors ${
                current === p.href ? "bg-white/10 text-blue-50" : "text-blue-200/70 hover:bg-white/5 hover:text-blue-50"
              }`}
            >
              {p.label}
            </Link>
          ))}
        </nav>
        <form action={leave} className="flex items-center gap-3 text-sm text-[var(--muted)]">
          <span className="max-w-[16rem] truncate" title={email}>
            {email}
          </span>
          <button
            type="submit"
            className="cursor-pointer rounded-lg border border-white/10 px-3 py-1.5 text-blue-100 hover:bg-white/5"
          >
            Sign out
          </button>
        </form>
      </header>
      <main>{children}</main>
    </div>
  );
}
