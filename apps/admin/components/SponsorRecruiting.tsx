import { removeDomainAction, removeRecruiterAction, unblockAction } from "@/app/recruit-actions";
import ConfirmButton from "@/components/ConfirmButton";
import { AddDomainForm, AddRecruiterForm, DescriptionForm, SeatCapForm } from "@/components/RecruitForms";
import { Empty, Panel } from "@/components/ui";
import type { Sponsor } from "@/lib/content";
import { ACADEMIC_STATUSES } from "@/lib/profile-options";
import {
  blockedRecruiters,
  poolPreview,
  recruitDomains,
  recruiters,
  recruitSponsors,
  retrievalEnabled,
  tierShares,
} from "@/lib/recruit";

const STATUS = new Map(ACADEMIC_STATUSES.map((s) => [s.key, s.label]));
const when = (iso: string) =>
  new Date(iso).toLocaleString("en-GB", { dateStyle: "short", timeStyle: "short", timeZone: "Africa/Tunis" });

/**
 * A sponsor's recruiting, on its page: what it looks for (admins only), its recruiters, the email domains they join
 * through and the seat cap, and a preview of its pool. Only for this year's sponsors.
 */
export default async function SponsorRecruiting({ sponsor, email }: { sponsor: Sponsor; email: string }) {
  const id = sponsor.id;
  let loaded;
  try {
    loaded = await Promise.all([
      recruitSponsors(),
      recruiters(),
      tierShares(),
      recruitDomains(),
      blockedRecruiters(id),
    ]);
  } catch (e) {
    return (
      <Panel meta={(e as Error).message} title="Recruiting">
        <Empty>The extractor&rsquo;s database can&rsquo;t be reached right now.</Empty>
      </Panel>
    );
  }
  const [records, people, shares, domains, blocked] = loaded;
  const record = records.find((r) => r.sponsor_id === id);
  const mine = people.filter((p) => p.sponsor_id === id);
  const myDomains = domains.filter((d) => d.sponsor_id === id);
  const share = shares.find((s) => s.tier === sponsor.tier)?.pool_percent;
  const pool = record && retrievalEnabled() ? await poolPreview(id, email) : null;
  return (
    <>
      <Panel meta="admins only: never shown to the sponsor" title="What they look for">
        <DescriptionForm description={record?.description ?? ""} sponsorId={id} tags={record?.skill_tags ?? []} />
        {pool && pool.tags.length > 0 && (
          <ul
            aria-label="How the key skills are matched"
            className="mt-5 flex flex-wrap gap-2 border-t border-white/5 pt-4 text-sm"
          >
            {pool.tags.map((t) => (
              <li
                className={`rounded-md px-2.5 py-1 ${t.concepts.length ? "bg-emerald-300/10 text-emerald-100" : "bg-amber-300/10 text-amber-100"}`}
                key={t.label}
                title={
                  t.concepts.length ? t.concepts.map((c) => `${c.label ?? c.uri}\n${c.uri}`).join("\n\n") : undefined
                }
              >
                {t.label}
                <span className="ml-1.5 text-xs opacity-70">
                  {t.concepts.length
                    ? `→ ${t.concepts.map((c) => c.label ?? "concept").join(" / ")}`
                    : "not in ESCO: matched by name"}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel meta="they sign in with Google, with exactly this email" title="Recruiters">
        <AddRecruiterForm sponsorId={id} />
        {mine.length > 0 && (
          <ul className="mt-5 divide-y divide-white/5 border-t border-white/5 text-sm">
            {mine.map((p) => (
              <li className="flex flex-wrap items-center justify-between gap-4 py-2.5" key={p.email}>
                <div>
                  <span className="text-blue-50">{p.email}</span>
                  <div className="text-xs text-[var(--muted)]">
                    {p.via_domain ? `joined through @${p.via_domain} ${when(p.added_at)}` : `added by ${p.added_by}`}
                    {" · "}
                    {p.last_seen_at ? `last signed in ${when(p.last_seen_at)}` : "never signed in"}
                  </div>
                </div>
                <form action={removeRecruiterAction}>
                  <input name="email" type="hidden" value={p.email} />
                  <input name="sponsor_id" type="hidden" value={id} />
                  <ConfirmButton
                    question={
                      p.via_domain
                        ? `Remove ${p.email}? They lose access at their next click and can't join through @${p.via_domain} again unless you add them.`
                        : `Remove ${p.email}? They lose access at their next click.`
                    }
                  >
                    Remove
                  </ConfirmButton>
                </form>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel meta="whoever signs in from one joins at their first sign-in" title="Email domains">
        {myDomains.length > 0 && (
          <ul className="mb-5 divide-y divide-white/5 border-b border-white/5 text-sm">
            {myDomains.map((d) => (
              <li className="flex flex-wrap items-center justify-between gap-4 py-2.5" key={d.domain}>
                <div>
                  <span className="text-blue-50">@{d.domain}</span>
                  <span
                    className={`ml-2 rounded-md px-2 py-0.5 text-xs ${d.workspace_only ? "bg-emerald-300/10 text-emerald-100" : "bg-amber-300/10 text-amber-100"}`}
                  >
                    {d.workspace_only ? "Google Workspace accounts" : "any verified address"}
                  </span>
                  <div className="text-xs text-[var(--muted)]">
                    added by {d.added_by} · {mine.filter((p) => p.via_domain === d.domain).length} joined through it
                  </div>
                </div>
                <form action={removeDomainAction}>
                  <input name="domain" type="hidden" value={d.domain} />
                  <input name="sponsor_id" type="hidden" value={id} />
                  <ConfirmButton
                    question={`Remove @${d.domain}? Nobody joins through it anymore, and those who did lose access at their next click.`}
                  >
                    Remove
                  </ConfirmButton>
                </form>
              </li>
            ))}
          </ul>
        )}
        <AddDomainForm sponsorId={id} />
        <div className="mt-5 border-t border-white/5 pt-4">
          <SeatCapForm cap={record ? record.seat_cap : 10} seats={mine.length} sponsorId={id} />
        </div>
        {blocked.length > 0 && (
          <div className="mt-5 border-t border-white/5 pt-4">
            <h3 className="mb-1 text-sm text-blue-100">Removed, can&rsquo;t join through a domain</h3>
            <ul className="divide-y divide-white/5 text-sm">
              {blocked.map((b) => (
                <li className="flex flex-wrap items-center justify-between gap-4 py-2" key={b.email}>
                  <div>
                    <span className="text-blue-50">{b.email}</span>
                    <div className="text-xs text-[var(--muted)]">
                      by {b.blocked_by} · {when(b.blocked_at)}
                    </div>
                  </div>
                  <form action={unblockAction}>
                    <input name="email" type="hidden" value={b.email} />
                    <input name="sponsor_id" type="hidden" value={id} />
                    <ConfirmButton question={`Let ${b.email} join through the domain again?`}>Unblock</ConfirmButton>
                  </form>
                </li>
              ))}
            </ul>
          </div>
        )}
      </Panel>

      <Panel meta={pool ? `${pool.size} of ${pool.total} students` : undefined} title="Their pool, closest first">
        {!retrievalEnabled() ? (
          <Empty>The preview needs RETRIEVAL_URL and RETRIEVAL_ADMIN_SECRET.</Empty>
        ) : !record?.description ? (
          <Empty>Write a description first.</Empty>
        ) : !pool ? (
          <Empty>The retrieval service did not answer. Reload in a moment.</Empty>
        ) : pool.size === 0 ? (
          <Empty>{share == null ? "Set a share for this tier." : "No students with a reviewed resume yet."}</Empty>
        ) : (
          <details className="group">
            <summary className="cursor-pointer list-none text-sm text-blue-100 underline decoration-blue-300/40 underline-offset-4 hover:text-white">
              <span className="group-open:hidden">Show the {pool.size} students</span>
              <span className="hidden group-open:inline">Hide them</span>
            </summary>
            <ol className="mt-3 divide-y divide-white/5 text-sm">
              {pool.members.map((m, i) => (
                <li className="grid grid-cols-[2.5rem_1fr_auto] items-baseline gap-3 py-2" key={m.job_id}>
                  <span className="tabular text-[var(--muted)]">{i + 1}</span>
                  <span className="min-w-0">
                    <span className="text-blue-50">{m.name}</span>
                    <span className="block truncate text-xs text-[var(--muted)]">
                      {[m.headline, m.school, m.status && (STATUS.get(m.status) ?? m.status)]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </span>
                  <span
                    className="tabular text-right text-xs text-blue-200/70"
                    title={
                      pool.tags.length
                        ? "0.7 × description cosine + 0.3 × share of key skills"
                        : "Cosine similarity to the description"
                    }
                  >
                    {m.closeness.toFixed(2)}
                    {pool.tags.length > 0 && (
                      <span className="block text-[11px] text-blue-200/45">
                        {m.cosine.toFixed(2)} · {Math.round(m.cover * 100)} % skills
                      </span>
                    )}
                  </span>
                </li>
              ))}
            </ol>
          </details>
        )}
      </Panel>
    </>
  );
}
