import Link from "next/link";
import SettingsForm from "@/components/SettingsForm";
import Shell from "@/components/Shell";
import { Empty, Panel } from "@/components/ui";
import { requireAdmin } from "@/lib/auth";
import { getSettings } from "@/lib/content";

export const dynamic = "force-dynamic";

// The site's defaults when a setting is empty (pyfac/lib/content/event.ts: keep in sync).
const DEFAULTS = { start: "2026-11-28T08:00:00+01:00", end: "2026-11-28T18:00:00+01:00" };

/** The event's details on the site. Sponsors have their own section (one page each, with recruiting and PFE books). */
export default async function Content() {
  const email = await requireAdmin();
  let settings: Awaited<ReturnType<typeof getSettings>> = {};
  let error: string | null = null;
  try {
    settings = await getSettings();
  } catch (e) {
    error = (e as Error).message;
  }

  return (
    <Shell current="/content" email={email}>
      <h1 className="mb-6 text-3xl font-light text-blue-50">Content</h1>
      {error ? (
        <Panel title="Not available" meta={error}>
          <Empty>
            The site&rsquo;s database can&rsquo;t be reached from the admin app
            {error.includes("not set") ? " yet: it needs CONTENT_DATABASE_URL" : ""}.
          </Empty>
        </Panel>
      ) : (
        <div className="space-y-6">
          <Panel title="Event details" meta="date, times and tagline on the site">
            <SettingsForm defaults={DEFAULTS} values={settings} />
          </Panel>
          <p className="text-sm text-[var(--muted)]">
            Sponsors, the partner and PFE books are on{" "}
            <Link
              className="text-blue-100 underline decoration-blue-300/40 underline-offset-4 hover:text-white"
              href="/sponsors"
            >
              Sponsors
            </Link>
            .
          </p>
        </div>
      )}
    </Shell>
  );
}
