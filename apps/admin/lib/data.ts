import "server-only";
import { createHash, randomBytes, randomUUID } from "node:crypto";
import { Pool } from "pg";

// What the admin app shows, read straight from the extractor's database as the pyfac_admin role (status views, the
// health snapshot, the allowlist: never CV content), and the queue depth from Azure Storage. Opening the app never
// wakes the scaled-to-zero extractor, and it still works when the extractor is down.
// (resume_extractor/orchestrator/migrations/0008_admin_views.sql)

// `starting`: not ready yet, in the minutes after the extractor woke (ClamAV loading its signatures): not a problem.
export type Check = {
  ok: boolean;
  starting?: boolean;
  ms?: number;
  detail?: string | null;
  model?: string;
  backend?: string;
  revision?: number;
};

export type Node = {
  id: string;
  name: string;
  tier: string;
  status: string;
  connected: boolean;
  agent_version: string;
  task_types: string[];
  power: string | null;
  last_seen_s: number | null;
  enrolled_at: string;
  scores: NodeScores | null;
  scored_s: number | null;
  hardware: NodeHardware | null;
  model: NodeModel | null;
};

/** Written by the orchestrator every 30 s (resume_extractor/orchestrator/qos.py, node_scores). */
export type NodeScores = {
  reliability: number; // 0–100: task success (70 %) and presence (30 %)
  performance: number | null; // 0–100: 50 = the fleet's typical speed on the same model, ±25 per doubling
  success_rate: number;
  availability: number;
  drop_rate: number;
  relative_speed: number | null; // × the typical speed
  vs_hardware: number | null; // measured speed ÷ what its declared hardware should give
  measured_tasks: number;
  flags: ("slower_than_hardware" | "drops_off" | "fails_often")[];
};
export type NodeHardware = {
  gpu?: { vendor?: string; name?: string; vram_mb?: number };
  cpu_cores?: number;
  ram_mb?: number;
  os?: string;
};
export type NodeModel = { model?: string; quantization?: string };

export type Extractor = {
  state: "awake" | "asleep" | "never reported";
  recorded_s: number | null; // seconds since its last health snapshot
  mode: string | null;
  pipeline_version: string | null;
  workers_available: boolean | null;
};

export type Overview = {
  generated_at: string;
  extractor: Extractor;
  jobs: {
    by_status: Record<string, number>;
    oldest_queued_s: number | null;
    oldest_running_s: number | null;
    relinks_active: number;
    /** Job postings and PFE books being read (recruiting): not in the CV figures. */
    offers_active: number;
    last_24h: { completed: number; failed: number; last_hour: number; median_minutes: number | null };
    failures_7d: { code: string; n: number; student: boolean }[];
  };
  tasks: { type: string; status: string; count: number; oldest_s: number | null }[];
  inbox: { queued: number | null; poison: number | null };
  webhooks: { pending: number; oldest_s: number | null; max_attempts: number | null };
  nodes: Node[];
  health: Record<string, Check>; // as of the extractor's last snapshot
};

export type StalledJob = {
  id: string;
  source: string;
  phase: string | null;
  error_code: string | null;
  system_retries: number;
  created_at: string;
  updated_at: string;
};

export type AdminUser = { email: string; added_by: string; added_at: string };

export class DataUnavailable extends Error {}

let pool: Pool | null = null;
function db(): Pool {
  if (!process.env.ADMIN_DATABASE_URL) throw new DataUnavailable("ADMIN_DATABASE_URL is not set");
  pool ??= new Pool({
    connectionString: process.env.ADMIN_DATABASE_URL,
    max: 3,
    idleTimeoutMillis: 30_000,
    connectionTimeoutMillis: 10_000,
    options: "-c search_path=resume_extractor,public",
  });
  return pool;
}

/** A query as pyfac_admin. */
export async function q<T>(sql: string, params: unknown[] = []): Promise<T[]> {
  try {
    return (await db().query(sql, params)).rows as T[];
  } catch (err) {
    if (err instanceof DataUnavailable) throw err;
    throw new DataUnavailable(`database: ${(err as Error).message}`);
  }
}

const age = (ts: Date | string | null | undefined) =>
  ts ? Math.max(0, Math.round((Date.now() - new Date(ts).getTime()) / 1000)) : null;

async function queueCounts(): Promise<{ queued: number | null; poison: number | null }> {
  const account = process.env.AZURE_STORAGE_ACCOUNT;
  if (!account) return { queued: null, poison: null }; // no queue (local development)
  const [{ QueueClient }, { DefaultAzureCredential }] = await Promise.all([
    import("@azure/storage-queue"),
    import("@azure/identity"),
  ]);
  const credential = new DefaultAzureCredential(); // the admin app's managed identity, read-only
  const count = async (name: string) => {
    try {
      const props = await new QueueClient(
        `https://${account}.queue.core.windows.net/${name}`,
        credential,
      ).getProperties();
      return props.approximateMessagesCount ?? 0;
    } catch {
      return null;
    }
  };
  const [queued, poison] = await Promise.all([count("resume-submissions"), count("resume-submissions-poison")]);
  return { queued, poison };
}

export async function overview(): Promise<Overview> {
  const [counts, ages, day, failures, tasks, hooks, nodes, snaps, inbox] = await Promise.all([
    q<{ status: string; n: number }>("SELECT status, n FROM admin_job_counts"),
    q<{ oldest_queued: Date | null; oldest_running: Date | null; relinks_active: number; offers_active?: number }>(
      "SELECT * FROM admin_job_ages",
    ),
    q<{ completed: number; failed: number; last_hour: number; median_s: number | null }>(
      "SELECT * FROM admin_last_24h",
    ),
    q<{ code: string; n: number }>("SELECT code, n FROM admin_failures_7d ORDER BY n DESC"),
    q<{ type: string; status: string; n: number; oldest: Date | null }>(
      "SELECT * FROM admin_tasks ORDER BY type, status",
    ),
    q<{ pending: number; oldest: Date | null; max_attempts: number | null }>("SELECT * FROM admin_webhooks"),
    q<{
      id: string;
      display_name: string;
      trust_tier: string;
      status: string;
      agent_version: string;
      task_types: string[];
      power: string | null;
      last_seen_at: Date | null;
      enrolled_at: Date;
      connected: boolean;
      scores: NodeScores | null;
      scored_at: Date | null;
      hardware: NodeHardware | null;
      model: NodeModel | null;
    }>("SELECT * FROM admin_nodes ORDER BY status = 'revoked', display_name"),
    q<{
      mode: string;
      pipeline_version: string;
      workers_available: boolean;
      checks: Record<string, Check>;
      student_failure_codes: string[];
      recorded_at: Date;
    }>(
      "SELECT mode, pipeline_version, workers_available, checks, student_failure_codes, recorded_at FROM health_snapshots WHERE id = 'orchestrator'",
    ),
    queueCounts(),
  ]);
  const snap = snaps[0];
  const recorded = age(snap?.recorded_at);
  const student = new Set(snap?.student_failure_codes ?? []);
  const a = ages[0];
  const d = day[0];
  return {
    generated_at: new Date().toISOString(),
    extractor: {
      // Snapshots come every minute while it runs: older than ~3 minutes, it is asleep (or down: see the queue).
      state: !snap ? "never reported" : recorded != null && recorded < 180 ? "awake" : "asleep",
      recorded_s: recorded,
      mode: snap?.mode ?? null,
      pipeline_version: snap?.pipeline_version ?? null,
      workers_available: snap?.workers_available ?? null,
    },
    jobs: {
      by_status: Object.fromEntries(counts.map((c) => [c.status, c.n])),
      oldest_queued_s: age(a?.oldest_queued),
      oldest_running_s: age(a?.oldest_running),
      relinks_active: a?.relinks_active ?? 0,
      offers_active: a?.offers_active ?? 0,
      last_24h: {
        completed: d?.completed ?? 0,
        failed: d?.failed ?? 0,
        last_hour: d?.last_hour ?? 0,
        median_minutes: d?.median_s ? Math.round((d.median_s / 60) * 10) / 10 : null,
      },
      failures_7d: failures.map((f) => ({ ...f, student: student.has(f.code) })),
    },
    tasks: tasks.map((t) => ({ type: t.type, status: t.status, count: t.n, oldest_s: age(t.oldest) })),
    inbox,
    webhooks: {
      pending: hooks[0]?.pending ?? 0,
      oldest_s: age(hooks[0]?.oldest),
      max_attempts: hooks[0]?.max_attempts ?? null,
    },
    nodes: nodes.map((n) => ({
      id: n.id,
      name: n.display_name,
      tier: n.trust_tier,
      status: n.status,
      connected: n.connected,
      agent_version: n.agent_version,
      task_types: n.task_types ?? [],
      power: n.power,
      last_seen_s: age(n.last_seen_at),
      enrolled_at: new Date(n.enrolled_at).toISOString(),
      scores: n.scores ?? null,
      scored_s: age(n.scored_at ?? null),
      hardware: n.hardware ?? null,
      model: n.model ?? null,
    })),
    health: snap?.checks ?? {},
  };
}

export const stalled = () =>
  q<StalledJob>("SELECT id, source, phase, error_code, system_retries, created_at, updated_at FROM admin_stalled");

export async function isAdmin(email: string): Promise<boolean> {
  return (
    (await q<{ ok: number }>("SELECT 1 AS ok FROM admin_users WHERE email = $1", [email.trim().toLowerCase()])).length >
    0
  );
}

export const admins = () => q<AdminUser>("SELECT email, added_by, added_at FROM admin_users ORDER BY email");

export async function addAdmin(email: string, addedBy: string): Promise<void> {
  await q("INSERT INTO admin_users(email, added_by) VALUES($1, $2) ON CONFLICT (email) DO NOTHING", [
    email.trim().toLowerCase(),
    addedBy.slice(0, 254),
  ]);
}

export async function removeAdmin(email: string): Promise<void> {
  await q("DELETE FROM admin_users WHERE email = $1", [email.trim().toLowerCase()]);
}

/** A one-time enrollment token for a laptop worker: only its hash is stored (as the orchestrator does). */
export async function createEnrollmentToken(
  displayName: string,
  trustTier: string,
  createdBy: string,
  ttlSeconds = 3600,
): Promise<{ token: string; expiresInS: number }> {
  const token = randomBytes(24).toString("base64url");
  await q(
    `INSERT INTO enrollment_tokens(id, token_hash, trust_tier, region, display_name, created_by, expires_at)
           VALUES($1, $2, $3, 'tn', $4, $5, now() + make_interval(secs => $6))`,
    [randomUUID(), createHash("sha256").update(token).digest(), trustTier, displayName, createdBy, ttlSeconds],
  );
  return { token, expiresInS: ttlSeconds };
}

/** Revoking a connected laptop needs the live process (it drops the session): the one call that wakes the extractor. */
export async function revokeNode(nodeId: string): Promise<void> {
  const base = process.env.ORCHESTRATOR_URL;
  if (!base) throw new DataUnavailable("ORCHESTRATOR_URL is not set");
  const res = await fetch(new URL(`/admin/nodes/${encodeURIComponent(nodeId)}/revoke`, base), {
    method: "POST",
    cache: "no-store",
    signal: AbortSignal.timeout(60_000),
    headers: { Authorization: `Bearer ${process.env.ORCHESTRATOR_API_KEY ?? ""}` },
  });
  if (!res.ok) throw new DataUnavailable(`orchestrator answered ${res.status}`);
}

/** The owner's re-extraction: the CV read again from its stored file, the "not a resume" gate skipped. Wakes the
 * extractor (it does the work). Returns the orchestrator's refusal, or null once it started. */
export async function reextractResume(jobId: string, requestedBy: string): Promise<string | null> {
  const base = process.env.ORCHESTRATOR_URL;
  if (!base) throw new DataUnavailable("ORCHESTRATOR_URL is not set");
  const res = await fetch(new URL(`/admin/jobs/${encodeURIComponent(jobId)}/reextract`, base), {
    method: "POST",
    cache: "no-store",
    signal: AbortSignal.timeout(120_000),
    headers: { Authorization: `Bearer ${process.env.ORCHESTRATOR_API_KEY ?? ""}` },
    body: new URLSearchParams({ requested_by: requestedBy }),
  });
  if (res.ok) return null;
  if ([404, 409, 410].includes(res.status)) {
    return ((await res.json().catch(() => null)) as { detail?: string } | null)?.detail ?? `refused (${res.status})`;
  }
  throw new DataUnavailable(`orchestrator answered ${res.status}`);
}

/** Those of `jobIds` read with an older pipeline version than the extractor runs now (its health snapshot), or null
 * when it never reported one. A job the extractor no longer has is left out. */
export async function outdatedJobs(jobIds: string[]): Promise<string[] | null> {
  const [snap] = await q<{ pipeline_version: string }>(
    "SELECT pipeline_version FROM health_snapshots WHERE id = 'orchestrator'",
  );
  if (!snap) return null;
  const rows = await q<{ job_id: string }>(
    "SELECT job_id::text FROM admin_job_versions WHERE job_id = ANY($1::uuid[]) AND pipeline_version <> $2",
    [jobIds, snap.pipeline_version],
  );
  const old = new Set(rows.map((r) => r.job_id));
  return jobIds.filter((id) => old.has(id));
}

/** The owner's "re-extract all": every given CV read again, behind new uploads. Returns how many started and why the
 * others didn't (e.g. busy: being read already). */
export async function reextractResumes(
  jobIds: string[],
  requestedBy: string,
): Promise<{ started: number; skipped: Record<string, number> }> {
  const base = process.env.ORCHESTRATOR_URL;
  if (!base) throw new DataUnavailable("ORCHESTRATOR_URL is not set");
  const res = await fetch(new URL("/admin/jobs/reextract", base), {
    method: "POST",
    cache: "no-store",
    signal: AbortSignal.timeout(170_000),
    headers: { Authorization: `Bearer ${process.env.ORCHESTRATOR_API_KEY ?? ""}`, "Content-Type": "application/json" },
    body: JSON.stringify({ job_ids: jobIds, requested_by: requestedBy }),
  });
  if (!res.ok) throw new DataUnavailable(`orchestrator answered ${res.status}`);
  return res.json();
}

/** The admin login only works once the extractor has started once (it sets the role's password then). With scale to
 * zero that may not have happened yet: a request to it wakes it. */
export async function wakeExtractor(): Promise<void> {
  const base = process.env.ORCHESTRATOR_URL;
  if (!base) return;
  try {
    await fetch(new URL("/healthz", base), { cache: "no-store", signal: AbortSignal.timeout(5_000) });
  } catch {
    // starting up takes longer than this: the request has already woken it
  }
}

// ── pyfac-data-api keys (migration 0009): made and revoked here, as pyfac_admin ──

export type ApiKey = {
  id: string;
  prefix: string;
  name: string;
  scopes: string[];
  created_by: string;
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  revoked_by: string | null;
  last_used_at: string | null;
  uses_7d: number;
};

export const API_KEY_SCOPES = ["profiles", "files", "match", "relevant", "similar"] as const;

export async function listApiKeys(): Promise<ApiKey[]> {
  return q<ApiKey>(
    `SELECT k.id, k.prefix, k.name, k.scopes, k.created_by, k.created_at, k.expires_at, k.revoked_at, k.revoked_by,
            k.last_used_at,
            (SELECT count(*)::int FROM api_key_uses u WHERE u.key_id = k.id AND u.at > now() - interval '7 days') AS uses_7d
     FROM api_keys k
     ORDER BY (k.revoked_at IS NOT NULL OR k.expires_at <= now()), k.created_at DESC`,
  );
}

/** A new key: pfk_<8 hex>_<32 url-safe>. Only its SHA-256 is stored; the key itself is returned once, to be shown. */
export async function createApiKey(name: string, scopes: string[], months: number, createdBy: string): Promise<string> {
  const prefix = randomBytes(4).toString("hex");
  const key = `pfk_${prefix}_${randomBytes(24).toString("base64url")}`;
  await q(
    `INSERT INTO api_keys(prefix, secret_hash, name, scopes, created_by, expires_at)
           VALUES($1, $2, $3, $4, $5, now() + make_interval(months => $6))`,
    [prefix, createHash("sha256").update(key).digest("hex"), name, scopes, createdBy, months],
  );
  return key;
}

export async function revokeApiKey(id: string, by: string): Promise<void> {
  await q(`UPDATE api_keys SET revoked_at = now(), revoked_by = $2 WHERE id = $1 AND revoked_at IS NULL`, [id, by]);
}
