import "server-only";
import { q } from "@/lib/data";
import type { Tier } from "@/lib/content";

// Recruiting (recruit.pyfac.com), in the extractor's database as pyfac_admin (migration 0011): the share of students
// each sponsor tier sees, each sponsor's description (admins only: the sponsor never sees it, nor that a pool exists),
// the recruiters allowed to sign in, and what they did. The pool itself is drawn by pyfac-retrieval, which this app
// asks for a preview and to embed a description once saved:
//   RETRIEVAL_URL            its internal address (Container Apps, internal ingress)
//   RETRIEVAL_ADMIN_SECRET   its ADMIN_SECRET; unset: no preview (the rest works)

export type TierShare = { tier: Tier; pool_percent: number; updated_by: string; updated_at: string };

export type RecruitSponsor = {
  sponsor_id: number;
  name: string;
  tier: Tier;
  description: string;
  skill_tags: string[];
  embedded: boolean;
  /** How many recruiters before domain sign-ins are refused; null: no cap. */
  seat_cap: number | null;
  updated_by: string;
  updated_at: string;
};

/** `via_domain`: the email domain they joined through at sign-in; null when an admin added them. */
export type Recruiter = {
  email: string;
  sponsor_id: number;
  added_by: string;
  added_at: string;
  last_seen_at: string | null;
  via_domain: string | null;
};

/** `workspace_only`: only Google Workspace accounts of the domain join (migration 0026), else any verified address. */
export type RecruitDomain = {
  domain: string;
  sponsor_id: number;
  workspace_only: boolean;
  added_by: string;
  added_at: string;
};

export type Blocked = { email: string; sponsor_id: number | null; blocked_by: string; blocked_at: string };

export const tierShares = () => q<TierShare>("SELECT tier, pool_percent, updated_by, updated_at FROM recruit_tiers");

/** `percent` null: the tier sees nobody. */
export async function setTierShare(tier: Tier, percent: number | null, by: string): Promise<void> {
  if (percent === null) {
    await q("DELETE FROM recruit_tiers WHERE tier = $1", [tier]);
    return;
  }
  await q(
    `INSERT INTO recruit_tiers(tier, pool_percent, updated_by) VALUES($1, $2, $3)
           ON CONFLICT (tier) DO UPDATE SET pool_percent = $2, updated_by = $3, updated_at = now()`,
    [tier, percent, by],
  );
}

export const recruitSponsors = () =>
  q<RecruitSponsor>(
    `SELECT sponsor_id, name, tier, description, skill_tags,
          (vec_sha256 IS NOT NULL AND vec_sha256 = encode(sha256(convert_to(description, 'UTF8')), 'hex')) AS embedded,
          seat_cap, updated_by, updated_at
   FROM recruit_sponsors ORDER BY name`,
  );

/** The sponsor's recruiting record, made on first use; its name and tier are copied from the content database. */
export async function saveRecruitSponsor(
  id: number,
  name: string,
  tier: Tier,
  description: string | null,
  by: string,
): Promise<void> {
  await q(
    `INSERT INTO recruit_sponsors(sponsor_id, name, tier, description, updated_by) VALUES($1, $2, $3, coalesce($4, ''), $5)
           ON CONFLICT (sponsor_id) DO UPDATE SET name = $2, tier = $3, description = coalesce($4, recruit_sponsors.description),
             updated_by = $5, updated_at = now()`,
    [id, name.slice(0, 200), tier, description, by],
  );
}

/** The skills that weigh in its pool (0.3 of closeness: retrieval/skills.py), as written; the record must exist. */
export async function saveSkillTags(id: number, tags: string[], by: string): Promise<void> {
  await q("UPDATE recruit_sponsors SET skill_tags = $2, updated_by = $3, updated_at = now() WHERE sponsor_id = $1", [
    id,
    tags,
    by,
  ]);
}

/** After a sponsor is saved on the Content page: its name and tier follow, if it recruits. */
export async function syncRecruitSponsor(id: number, name: string, tier: Tier): Promise<void> {
  await q("UPDATE recruit_sponsors SET name = $2, tier = $3 WHERE sponsor_id = $1 AND (name <> $2 OR tier <> $3)", [
    id,
    name.slice(0, 200),
    tier,
  ]);
}

/** A sponsor deleted on the Content page: its recruiting record goes, and its recruiters with it (ON DELETE CASCADE).
 * Returns the recruiters who lost access. */
export async function dropRecruitSponsor(id: number): Promise<string[]> {
  const gone = await q<{ email: string }>("SELECT email FROM recruiters WHERE sponsor_id = $1", [id]);
  await q("DELETE FROM recruit_sponsors WHERE sponsor_id = $1", [id]);
  return gone.map((r) => r.email);
}

/** A sponsor no longer this year's (back to former, or saved under a past edition): its recruiters lose access, and
 * its email domains go so nobody joins through them. The description and key skills stay, should it recruit again.
 * Returns who lost access. */
export async function removeSponsorRecruiters(id: number): Promise<string[]> {
  await q("DELETE FROM recruit_domains WHERE sponsor_id = $1", [id]);
  return (await q<{ email: string }>("DELETE FROM recruiters WHERE sponsor_id = $1 RETURNING email", [id])).map(
    (r) => r.email,
  );
}

export const recruiters = () =>
  q<Recruiter>("SELECT email, sponsor_id, added_by, added_at, last_seen_at, via_domain FROM recruiters ORDER BY email");

/** Returns the sponsor the email already belongs to, if another one (an email recruits for one sponsor only). Adding
 * someone by hand lifts a block. */
export async function addRecruiter(email: string, sponsorId: number, by: string): Promise<number | null> {
  const existing = await q<{ sponsor_id: number }>("SELECT sponsor_id FROM recruiters WHERE email = $1", [email]);
  if (existing[0]) return existing[0].sponsor_id === sponsorId ? null : existing[0].sponsor_id;
  await q("INSERT INTO recruiters(email, sponsor_id, added_by) VALUES($1, $2, $3)", [email, sponsorId, by]);
  await q("DELETE FROM recruit_blocked WHERE email = $1", [email]);
  return null;
}

/** Someone who joined through a domain is blocked too, else the domain lets them back in at their next sign-in.
 * Returns whether they were a recruiter. */
export async function removeRecruiter(email: string, by: string): Promise<boolean> {
  const gone = await q<{ sponsor_id: number; via_domain: string | null }>(
    "DELETE FROM recruiters WHERE email = $1 RETURNING sponsor_id, via_domain",
    [email],
  );
  if (gone[0]?.via_domain) {
    await q(
      `INSERT INTO recruit_blocked(email, sponsor_id, blocked_by) VALUES($1, $2, $3)
             ON CONFLICT (email) DO UPDATE SET sponsor_id = $2, blocked_by = $3, blocked_at = now()`,
      [email, gone[0].sponsor_id, by],
    );
  }
  return gone.length > 0;
}

export const recruitDomains = () =>
  q<RecruitDomain>(
    "SELECT domain, sponsor_id, workspace_only, added_by, added_at FROM recruit_domains ORDER BY domain",
  );

export const blockedRecruiters = (sponsorId: number) =>
  q<Blocked>(
    "SELECT email, sponsor_id, blocked_by, blocked_at FROM recruit_blocked WHERE sponsor_id = $1 ORDER BY email",
    [sponsorId],
  );

export async function unblock(email: string): Promise<boolean> {
  return (
    (await q<{ email: string }>("DELETE FROM recruit_blocked WHERE email = $1 RETURNING email", [email])).length > 0
  );
}

/** Returns the sponsor the domain already belongs to, if another one (a domain is one sponsor's). */
export async function addDomain(
  domain: string,
  sponsorId: number,
  workspaceOnly: boolean,
  by: string,
): Promise<number | null> {
  const existing = await q<{ sponsor_id: number }>("SELECT sponsor_id FROM recruit_domains WHERE domain = $1", [
    domain,
  ]);
  if (existing[0] && existing[0].sponsor_id !== sponsorId) return existing[0].sponsor_id;
  await q(
    `INSERT INTO recruit_domains(domain, sponsor_id, workspace_only, added_by) VALUES($1, $2, $3, $4)
           ON CONFLICT (domain) DO UPDATE SET workspace_only = $3, added_by = $4, added_at = now()`,
    [domain, sponsorId, workspaceOnly, by],
  );
  return null;
}

/** The domain goes, and so do the recruiters who joined through it. Returns who lost access. */
export async function removeDomain(domain: string, sponsorId: number): Promise<string[]> {
  await q("DELETE FROM recruit_domains WHERE domain = $1 AND sponsor_id = $2", [domain, sponsorId]);
  return (
    await q<{ email: string }>("DELETE FROM recruiters WHERE via_domain = $1 AND sponsor_id = $2 RETURNING email", [
      domain,
      sponsorId,
    ])
  ).map((r) => r.email);
}

/** `cap` null: no cap. The record must exist. */
export async function setSeatCap(sponsorId: number, cap: number | null, by: string): Promise<void> {
  await q("UPDATE recruit_sponsors SET seat_cap = $2, updated_by = $3, updated_at = now() WHERE sponsor_id = $1", [
    sponsorId,
    cap,
    by,
  ]);
}

// ── The admin app's own audit trail ──

/** Who changed access or settings. Never throws: an audit row that can't be written is logged instead. */
export async function audit(
  actor: string,
  action: string,
  target: string | null,
  detail: Record<string, unknown> = {},
): Promise<void> {
  console.log(`[admin] ${actor} ${action}${target ? ` ${target}` : ""} ${JSON.stringify(detail)}`);
  try {
    await q("INSERT INTO admin_events(actor, action, target, detail) VALUES($1, $2, $3, $4)", [
      actor.slice(0, 320),
      action.slice(0, 60),
      target?.slice(0, 320) ?? null,
      JSON.stringify(detail),
    ]);
  } catch (err) {
    console.error(`[admin] audit row not written (${action} by ${actor})`, err);
  }
}

// ── pyfac-retrieval ──

export type PoolPreview = {
  total: number;
  percent: number | null;
  size: number;
  described: boolean;
  tags: { label: string; concepts: { uri: string; label: string | null }[] }[];
  members: {
    job_id: string;
    name: string;
    school: string | null;
    status: string | null;
    headline: string | null;
    closeness: number;
    cosine: number;
    cover: number;
  }[];
};

async function retrieval(path: string, adminEmail: string, method: "GET" | "POST" = "GET"): Promise<Response | null> {
  const base = process.env.RETRIEVAL_URL;
  const secret = process.env.RETRIEVAL_ADMIN_SECRET;
  if (!base || !secret) return null;
  try {
    return await fetch(new URL(path, base), {
      method,
      cache: "no-store",
      signal: AbortSignal.timeout(30_000),
      headers: { Authorization: `Bearer ${secret}`, "X-Admin-Email": adminEmail },
    });
  } catch (err) {
    console.error(`[admin] retrieval unreachable for ${path}`, err);
    return null;
  }
}

export const retrievalEnabled = () => Boolean(process.env.RETRIEVAL_URL && process.env.RETRIEVAL_ADMIN_SECRET);

/** Embeds the saved description now, so the first recruiter doesn't wait for it. False: it happens at their first visit. */
export async function refreshDescription(sponsorId: number, adminEmail: string): Promise<boolean> {
  const res = await retrieval(`/internal/admin/sponsors/${sponsorId}/refresh`, adminEmail, "POST");
  return Boolean(res?.ok);
}

export async function poolPreview(sponsorId: number, adminEmail: string): Promise<PoolPreview | null> {
  const res = await retrieval(`/internal/admin/sponsors/${sponsorId}/pool?limit=500`, adminEmail);
  return res?.ok ? ((await res.json()) as PoolPreview) : null;
}
