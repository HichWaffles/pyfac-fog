import "server-only";
import { Pool } from "pg";
import { DataUnavailable } from "@/lib/data";

// The site's own data. Content (Neon, CONTENT_DATABASE_URL, the site's connection string): sponsors and event
// settings, which the site shows to everyone. Students (STUDENT_DATABASE_URL, the `pyfac` schema in the data & AI
// account's Postgres; until that is set, the content database where they started): accounts, profiles, resume rows.
// Without a connection string the matching pages say so; the rest of the admin app is unaffected.

const pools = new Map<string, Pool>();
function pool(name: "CONTENT_DATABASE_URL" | "STUDENT_DATABASE_URL"): Pool {
  // Students only ever in STUDENT_DATABASE_URL: never Neon, where these tables started (personal data stays off it).
  const url = process.env[name];
  if (!url) throw new DataUnavailable(`${name} is not set`);
  let p = pools.get(url);
  if (!p) {
    // node-postgres doesn't take Neon's channel_binding parameter; TLS (sslmode=require) still applies.
    p = new Pool({
      connectionString: url.replace(/([?&])channel_binding=[^&]*&?/, "$1").replace(/[?&]$/, ""),
      max: 3,
      idleTimeoutMillis: 30_000,
      connectionTimeoutMillis: 10_000,
    });
    pools.set(url, p);
  }
  return p;
}

async function run<T>(
  db: "CONTENT_DATABASE_URL" | "STUDENT_DATABASE_URL",
  sql: string,
  params: unknown[],
): Promise<T[]> {
  try {
    return (await pool(db).query(sql, params)).rows as T[];
  } catch (err) {
    if (err instanceof DataUnavailable) throw err;
    throw new DataUnavailable(`database: ${(err as Error).message}`);
  }
}

/** Sponsors and settings. */
const q = <T>(sql: string, params: unknown[] = []) => run<T>("CONTENT_DATABASE_URL", sql, params);
/** Students. */
const sq = <T>(sql: string, params: unknown[] = []) => run<T>("STUDENT_DATABASE_URL", sql, params);

// ── Sponsors ─────────────────────────────────────────────────────────

export const TIERS = ["PLATINUM", "GOLD", "SILVER", "BRONZE"] as const;
export type Tier = (typeof TIERS)[number];

/** This year's edition (pyfac/lib/content/event.ts: keep in sync). */
export const CURRENT_EDITION = 12;

/**
 * is_current: a former edition's sponsor that is also one of this year's (it keeps its edition, so it stays a former
 * sponsor too). is_current_partner: such a sponsor that is this year's partner; its partner fields then fill the site's
 * partner card and /partner page. Both are always false for this year's own sponsors.
 */
export type Sponsor = {
  id: number;
  edition: number;
  name: string;
  tier: Tier;
  website: string | null;
  logo_url: string;
  logo_background: LogoBackground;
  description: string | null;
  display_order: number;
  published: boolean;
  is_partner: boolean;
  is_current: boolean;
  is_current_partner: boolean;
  partner_youtube_id: string | null;
  partner_headline: string | null;
  partner_intro: string | null;
};

export type SponsorInput = Omit<Sponsor, "id">;

/** The tile behind a logo on the site: light for dark or colourful logos, dark (the site's glass) for light ones. */
export const LOGO_BACKGROUNDS = ["light", "dark"] as const;
export type LogoBackground = (typeof LOGO_BACKGROUNDS)[number];

const SPONSOR_COLUMNS = `id, edition, name, tier, website, logo_url, logo_background, description, display_order, published,
  is_partner, is_current, is_current_partner, partner_youtube_id, partner_headline, partner_intro`;

export async function listSponsors(): Promise<Sponsor[]> {
  return q<Sponsor>(`SELECT ${SPONSOR_COLUMNS} FROM pyfac.sponsors ORDER BY edition DESC, tier, display_order, name`);
}

export async function getSponsor(id: number): Promise<Sponsor | null> {
  return (await q<Sponsor>(`SELECT ${SPONSOR_COLUMNS} FROM pyfac.sponsors WHERE id = $1`, [id]))[0] ?? null;
}

const SPONSOR_FIELDS = [
  "edition",
  "name",
  "tier",
  "website",
  "logo_url",
  "logo_background",
  "description",
  "display_order",
  "published",
  "is_partner",
  "is_current",
  "is_current_partner",
  "partner_youtube_id",
  "partner_headline",
  "partner_intro",
] as const;

/** Inserts (no id) or updates a sponsor. The database's own checks (URLs, YouTube id, one partner per edition) apply. */
export async function saveSponsor(input: SponsorInput, id?: number): Promise<number> {
  const values = SPONSOR_FIELDS.map((f) => input[f]);
  if (id) {
    const sets = SPONSOR_FIELDS.map((f, i) => `${f} = $${i + 1}`).join(", ");
    await q(`UPDATE pyfac.sponsors SET ${sets} WHERE id = $${SPONSOR_FIELDS.length + 1}`, [...values, id]);
    return id;
  }
  const placeholders = SPONSOR_FIELDS.map((_, i) => `$${i + 1}`).join(", ");
  const [row] = await q<{ id: number }>(
    `INSERT INTO pyfac.sponsors (${SPONSOR_FIELDS.join(", ")}) VALUES (${placeholders}) RETURNING id`,
    values,
  );
  return row.id;
}

/** The name of this year's published partner other than `exceptId` (one of this year's, or a former one marked so). */
export async function otherPartnerThisYear(exceptId?: number): Promise<string | null> {
  const [row] = await q<{ name: string }>(
    `SELECT name FROM pyfac.sponsors WHERE published AND id IS DISTINCT FROM $2
       AND ((edition = $1 AND is_partner) OR (edition < $1 AND is_current_partner)) LIMIT 1`,
    [CURRENT_EDITION, exceptId ?? null],
  );
  return row?.name ?? null;
}

/** The list's quick switch: a former edition's sponsor joins this year's lineup, or leaves it (and stops being its partner). */
export async function setSponsorCurrent(id: number, current: boolean): Promise<boolean> {
  const rows = await q<{ id: number }>(
    `UPDATE pyfac.sponsors SET is_current = $2, is_current_partner = is_current_partner AND $2
       WHERE id = $1 AND edition < $3 RETURNING id`,
    [id, current, CURRENT_EDITION],
  );
  return rows.length > 0;
}

/** Deletes a sponsor; returns its logo URL (null when there was no such sponsor). */
export async function deleteSponsor(id: number): Promise<string | null> {
  const [row] = await q<{ logo_url: string }>(`DELETE FROM pyfac.sponsors WHERE id = $1 RETURNING logo_url`, [id]);
  return row?.logo_url ?? null;
}

/** Whether any sponsor still shows this logo (a sponsor added again for a later edition can share its file). */
export async function logoInUse(url: string): Promise<boolean> {
  return (await q(`SELECT 1 FROM pyfac.sponsors WHERE logo_url = $1 LIMIT 1`, [url])).length > 0;
}

// ── Event settings (pyfac.site_settings; the site falls back to its defaults for a missing key) ──

// resume_skip: "on" lets students skip the resume and fill in their profile by hand (off by default: no row).
export const SETTING_KEYS = ["event_start", "event_end", "tagline", "resume_skip"] as const;
export type SettingKey = (typeof SETTING_KEYS)[number];

export async function getSettings(): Promise<Partial<Record<SettingKey, string>>> {
  const rows = await q<{ key: string; value: string }>(`SELECT key, value FROM pyfac.site_settings`);
  return Object.fromEntries(
    rows.filter((r) => (SETTING_KEYS as readonly string[]).includes(r.key)).map((r) => [r.key, r.value]),
  );
}

/** An empty value removes the row, so the site uses its default again. */
export async function saveSetting(key: SettingKey, value: string): Promise<void> {
  if (!value) {
    await q(`DELETE FROM pyfac.site_settings WHERE key = $1`, [key]);
  } else {
    await q(
      `INSERT INTO pyfac.site_settings (key, value) VALUES ($1, $2)
             ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value`,
      [key, value],
    );
  }
}

// ── Students ─────────────────────────────────────────────────────────

export type StudentRow = {
  // name: as on their profile (what the dashboard and sponsors show), else their Google account's.
  id: string;
  email: string | null;
  name: string | null;
  last_sign_in_at: string | null;
  resume_status: string | null;
  resume_filename: string | null;
  updated_at: string | null;
  // "confirmed" (the student saved it), "resume" (filled from their CV only), or null (none).
  profile_state: "confirmed" | "resume" | null;
};

/** Everyone the site knows: accounts, plus resume or profile rows without one (e.g. from before stable ids). */
export async function listStudents(search: string, limit = 200): Promise<StudentRow[]> {
  return sq<StudentRow>(
    `WITH ids AS (SELECT id FROM pyfac.users UNION SELECT user_id FROM pyfac.resumes UNION SELECT user_id FROM pyfac.attendee_profiles)
     SELECT ids.id, COALESCE(u.email, r.email) AS email, COALESCE(NULLIF(trim(COALESCE(p.first_name, '') || ' ' || COALESCE(p.last_name, '')), ''), u.name) AS name,
            u.last_sign_in_at, r.status AS resume_status, r.filename AS resume_filename,
            CASE WHEN p.confirmed_at IS NOT NULL THEN 'confirmed' WHEN p.user_id IS NOT NULL THEN 'resume' END AS profile_state,
            GREATEST(u.last_sign_in_at, r.updated_at, p.updated_at) AS updated_at
     FROM ids
     LEFT JOIN pyfac.users u ON u.id = ids.id
     LEFT JOIN pyfac.resumes r ON r.user_id = ids.id
     LEFT JOIN pyfac.attendee_profiles p ON p.user_id = ids.id
     WHERE $1 = '' OR COALESCE(u.email, r.email, '') ILIKE '%' || $1 || '%' OR COALESCE(u.name, '') ILIKE '%' || $1 || '%'
        OR (COALESCE(p.first_name, '') || ' ' || COALESCE(p.last_name, '')) ILIKE '%' || $1 || '%' OR ids.id = $1
     ORDER BY updated_at DESC NULLS LAST
     LIMIT $2`,
    [search.trim(), limit],
  );
}

export type Kept = { jobId: string; filename: string } | null;

export type Student = {
  id: string;
  account: { email: string; name: string | null; created_at: string; last_sign_in_at: string } | null;
  resume: {
    email: string | null;
    job_id: string | null;
    filename: string | null;
    size_bytes: number | null;
    status: string | null;
    error_code: string | null;
    status_at: string | null;
    updated_at: string;
    extracted: Record<string, string | null> | null;
    kept: Kept;
    replacement_failure: { filename: string; errorCode: string | null } | null;
  } | null;
  profile: ProfileState | null;
  uploads: { last_day: number; total: number };
};

// Filled from the student's CV once it's reviewed, then corrected and confirmed by them (pyfac/lib/profile/repo.ts).
export type Profile = {
  first_name: string | null;
  last_name: string | null;
  academic_status: string | null;
  establishment: string | null;
  establishment_other: string | null;
  github_url: string | null;
  linkedin_url: string | null;
};
export type ProfileState = Profile & {
  confirmed_at: string | null;
  filled_from_resume_at: string | null;
  resume_skipped_at: string | null;
  edited_fields: string[];
};

export async function getStudent(id: string): Promise<Student | null> {
  const [account] = await sq<NonNullable<Student["account"]>>(
    `SELECT email, name, created_at, last_sign_in_at FROM pyfac.users WHERE id = $1`,
    [id],
  );
  const [resume] = await sq<NonNullable<Student["resume"]>>(
    `SELECT email, job_id, filename, size_bytes, status, error_code, status_at, updated_at, extracted, kept,
            replacement_failure FROM pyfac.resumes WHERE user_id = $1`,
    [id],
  );
  const [profile] = await sq<ProfileState>(
    `SELECT first_name, last_name, academic_status, establishment, establishment_other, github_url, linkedin_url,
            confirmed_at, filled_from_resume_at, resume_skipped_at, edited_fields
     FROM pyfac.attendee_profiles WHERE user_id = $1`,
    [id],
  );
  const [uploads] = await sq<{ last_day: number; total: number }>(
    `SELECT count(*) FILTER (WHERE uploaded_at > now() - interval '24 hours')::int AS last_day, count(*)::int AS total
     FROM pyfac.resume_uploads WHERE user_id = $1`,
    [id],
  );
  if (!account && !resume && !profile) return null;
  return { id, account: account ?? null, resume: resume ?? null, profile: profile ?? null, uploads };
}

/**
 * The same row the student's own "Save" writes (pyfac/lib/profile/repo.ts). Every field the admin changes joins
 * edited_fields, so a later CV never undoes the correction; the student's confirmation is left as it is.
 */
export async function saveProfile(id: string, p: Profile): Promise<void> {
  const given = (
    [
      ["firstName", p.first_name],
      ["lastName", p.last_name],
      ["academicStatus", p.academic_status],
      ["establishment", p.establishment],
      ["githubUrl", p.github_url],
      ["linkedinUrl", p.linkedin_url],
    ] as const
  )
    .filter(([, value]) => value)
    .map(([field]) => field);
  await sq(
    `INSERT INTO pyfac.attendee_profiles AS p (user_id, first_name, last_name, academic_status, establishment,
       establishment_other, github_url, linkedin_url, edited_fields) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::text[])
     ON CONFLICT (user_id) DO UPDATE SET first_name = EXCLUDED.first_name, last_name = EXCLUDED.last_name,
       academic_status = EXCLUDED.academic_status, establishment = EXCLUDED.establishment,
       establishment_other = EXCLUDED.establishment_other, github_url = EXCLUDED.github_url,
       linkedin_url = EXCLUDED.linkedin_url, updated_at = now(),
       edited_fields = ARRAY(SELECT DISTINCT unnest(p.edited_fields || array_remove(ARRAY[
         CASE WHEN p.first_name IS DISTINCT FROM EXCLUDED.first_name THEN 'firstName' END,
         CASE WHEN p.last_name IS DISTINCT FROM EXCLUDED.last_name THEN 'lastName' END,
         CASE WHEN p.academic_status IS DISTINCT FROM EXCLUDED.academic_status THEN 'academicStatus' END,
         CASE WHEN p.establishment IS DISTINCT FROM EXCLUDED.establishment
                OR p.establishment_other IS DISTINCT FROM EXCLUDED.establishment_other THEN 'establishment' END,
         CASE WHEN p.github_url IS DISTINCT FROM EXCLUDED.github_url THEN 'githubUrl' END,
         CASE WHEN p.linkedin_url IS DISTINCT FROM EXCLUDED.linkedin_url THEN 'linkedinUrl' END]::text[], NULL)))`,
    [
      id,
      p.first_name,
      p.last_name,
      p.academic_status,
      p.establishment,
      p.establishment_other,
      p.github_url,
      p.linkedin_url,
      given,
    ],
  );
}

/** The jobs resume_extractor must erase before a student's resume row goes: the CV and, mid-replacement, the kept one. */
export async function resumeJobs(id: string): Promise<string[]> {
  const [row] = await sq<{ job_id: string | null; kept: Kept }>(
    `SELECT job_id, kept FROM pyfac.resumes WHERE user_id = $1`,
    [id],
  );
  return row ? [row.job_id, row.kept?.jobId].filter((j): j is string => Boolean(j)) : [];
}

/** Each student's current CV (not a reviewed one kept behind a replacement): what "re-extract all" reads again. */
export async function currentResumeJobs(): Promise<string[]> {
  const rows = await sq<{ job_id: string }>(
    `SELECT job_id FROM pyfac.resumes WHERE job_id IS NOT NULL ORDER BY updated_at`,
  );
  return rows.map((r) => r.job_id);
}

/** Deletes the site's rows once every erase is queued: the resume, or (`everything`) the whole account. */
export async function deleteStudentRows(id: string, everything: boolean): Promise<void> {
  await sq(`DELETE FROM pyfac.resumes WHERE user_id = $1`, [id]);
  if (everything) {
    await sq(`DELETE FROM pyfac.attendee_profiles WHERE user_id = $1`, [id]);
    await sq(`DELETE FROM pyfac.resume_uploads WHERE user_id = $1`, [id]);
    await sq(`DELETE FROM pyfac.users WHERE id = $1`, [id]);
  }
}
