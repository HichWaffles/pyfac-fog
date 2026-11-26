import { removeAdmin } from "@/app/actions";
import AddAdminForm from "@/components/AddAdminForm";
import ConfirmButton from "@/components/ConfirmButton";
import Shell from "@/components/Shell";
import LogView from "@/components/LogView";
import { Empty, Panel } from "@/components/ui";
import { bootstrapEmails, isOwner, ownerEmail, requireAdmin } from "@/lib/auth";
import { admins as listAdmins, type AdminUser } from "@/lib/data";
import { parseFilter, readLogOrError } from "@/lib/logs";

export const dynamic = "force-dynamic";

export default async function Admins({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const email = await requireAdmin();
  const filter = parseFilter(await searchParams);
  const fixed = bootstrapEmails();
  const owner = isOwner(email);
  let admins: AdminUser[] = [];
  let error: string | null = null;
  const reading = readLogOrError("admin", filter);
  try {
    admins = await listAdmins();
  } catch (e) {
    error = (e as Error).message;
  }
  const log = await reading;
  return (
    <Shell current="/admins" email={email}>
      <h1 className="mb-6 text-3xl font-light text-blue-50">Admins</h1>
      <div className="space-y-6">
        {owner ? (
          <Panel title="Add an admin" meta="they sign in with this Google account">
            <AddAdminForm />
          </Panel>
        ) : (
          <p className="text-sm text-[var(--muted)]">
            Only the owner{ownerEmail() ? ` (${ownerEmail()})` : ""} adds and removes admins. Recruiters are managed on
            the Recruiting page.
          </p>
        )}
        <Panel title="Who can sign in" meta={error ?? `${admins.length + fixed.length} people`}>
          <ul className="divide-y divide-white/5 text-sm">
            {fixed.map((e) => (
              <li key={e} className="flex items-center justify-between gap-4 py-2.5">
                <span className="text-blue-50">{e}</span>
                <span className="text-[var(--muted)]">always (ADMIN_BOOTSTRAP_EMAILS)</span>
              </li>
            ))}
            {admins
              .filter((a) => !fixed.includes(a.email))
              .map((a) => (
                <li key={a.email} className="flex flex-wrap items-center justify-between gap-4 py-2.5">
                  <div>
                    <span className="text-blue-50">{a.email}</span>
                    <div className="text-xs text-[var(--muted)]">
                      added by {a.added_by} · {new Date(a.added_at).toLocaleDateString("en-GB")}
                    </div>
                  </div>
                  {a.email === email ? (
                    <span className="text-[var(--muted)]">you</span>
                  ) : !owner ? null : (
                    <form action={removeAdmin}>
                      <input type="hidden" name="email" value={a.email} />
                      <ConfirmButton question={`Remove ${a.email}? They lose access at their next page load.`}>
                        Remove
                      </ConfirmButton>
                    </form>
                  )}
                </li>
              ))}
          </ul>
          {fixed.length === 0 && admins.length === 0 && (
            <Empty>Nobody yet: set ADMIN_BOOTSTRAP_EMAILS to sign in the first time.</Empty>
          )}
        </Panel>
        <LogView error={log.error} filter={filter} page={log.page} path="/admins" source="admin" title="Activity" />
      </div>
    </Shell>
  );
}
