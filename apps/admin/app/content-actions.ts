"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { isOwner, requireAdmin } from "@/lib/auth";
import {
  CURRENT_EDITION,
  currentResumeJobs,
  deleteSponsor,
  deleteStudentRows,
  getSponsor,
  getStudent,
  LOGO_BACKGROUNDS,
  logoInUse,
  otherPartnerThisYear,
  resumeJobs,
  saveProfile,
  saveSetting,
  saveSponsor,
  setSponsorCurrent,
  TIERS,
  type LogoBackground,
  type SponsorInput,
  type Tier,
} from "@/lib/content";
import { DataUnavailable, outdatedJobs, reextractResume, reextractResumes } from "@/lib/data";
import { queueErase } from "@/lib/erase";
import { deleteLogo, logoKind, MAX_LOGO_BYTES, uploadLogo } from "@/lib/logos";
import { audit, dropRecruitSponsor, removeSponsorRecruiters, syncRecruitSponsor } from "@/lib/recruit";
import { sponsorPath } from "@/lib/paths";
import { refreshSite } from "@/lib/refresh-site";
import { ACADEMIC_STATUSES, ESTABLISHMENTS, OTHER_ESTABLISHMENT } from "@/lib/profile-options";

// Every action is reachable by a direct POST: each one checks the admin itself, first. Sponsors and settings are
// cached on the site for a day; after a change the site is asked to drop that cache (CONTENT_REVALIDATE_SECRET).

// logo_url, logo_background: the sponsor's logo once saved (an uploaded file's new path), for the form to show.
export type FormResult = { error?: string; ok?: string; logo_url?: string; logo_background?: LogoBackground };

const live = (refreshed: boolean) => (refreshed ? "It's live on the site." : "The site shows it within a day.");

function failure(err: unknown): string {
  const message = (err as Error).message ?? "";
  if (message.includes("sponsors_one_partner_per_edition"))
    return "That edition already has a partner: untick it there first.";
  if (message.includes("sponsors_one_current_partner"))
    return `Another former sponsor is already PYFAC ${CURRENT_EDITION}'s partner: change it there first.`;
  if (message.includes("sponsors_website_http")) return "The website must start with http:// or https://.";
  if (message.includes("logo_url_http")) return "Logos must be https:// URLs or /paths on the site.";
  if (message.includes("youtube_id_format")) return "That isn't a YouTube video id or link.";
  if (err instanceof DataUnavailable && message.includes("is not set")) return `Not set up yet: ${message}.`;
  return "The database did not answer. Try again in a moment.";
}

const text = (form: FormData, name: string, max: number): string | null => {
  const value = String(form.get(name) ?? "").trim();
  return value ? value.slice(0, max) : null;
};

/** A YouTube id from the id itself or a watch / youtu.be / embed / shorts link. */
function youtubeId(raw: string | null): string | null | false {
  if (!raw) return null;
  if (/^[A-Za-z0-9_-]{11}$/.test(raw)) return raw;
  const match = raw.match(/(?:v=|youtu\.be\/|embed\/|shorts\/)([A-Za-z0-9_-]{11})/);
  return match ? match[1] : false;
}

const URL_OR_PATH = /^(https?:\/\/\S+|\/[^/\s]\S*)$/;

export async function saveSponsorAction(_: FormResult, form: FormData): Promise<FormResult> {
  const me = await requireAdmin();
  const id = Number(form.get("id")) || undefined;
  const name = text(form, "name", 120);
  const edition = Number(form.get("edition"));
  const tier = String(form.get("tier")) as Tier;
  const website = text(form, "website", 300);
  const file = form.get("logo_file");
  const upload = file instanceof File && file.size > 0 ? file : null;
  const logo = text(form, "logo_url", 500);
  const background = String(form.get("logo_background")) as LogoBackground;
  const youtube = youtubeId(text(form, "partner_youtube_id", 200));
  if (!name) return { error: "Give the sponsor a name." };
  if (!Number.isInteger(edition) || edition < 1 || edition > 99) return { error: "The edition is a number, e.g. 12." };
  if (!TIERS.includes(tier)) return { error: "Choose a tier." };
  if (website && !/^https?:\/\/\S+$/.test(website))
    return { error: "The website must start with http:// or https://." };
  if (upload && upload.size > MAX_LOGO_BYTES) return { error: "The logo file is over 3 MB." };
  const bytes = upload ? Buffer.from(await upload.arrayBuffer()) : null;
  const kind = bytes ? logoKind(bytes) : null;
  if (bytes && !kind) return { error: "The logo must be a PNG, JPEG, WebP or SVG file." };
  if (!bytes && (!logo || !URL_OR_PATH.test(logo)))
    return { error: "Upload the logo, or give an https:// URL or a /path on the site." };
  if (!LOGO_BACKGROUNDS.includes(background)) return { error: "Choose the logo's tile." };
  if (youtube === false) return { error: "That isn't a YouTube video id or link." };
  // This year: a former edition's sponsor can also be one of this year's, or this year's partner. This year's own
  // sponsors are this year's already.
  const thisYear = edition < CURRENT_EDITION ? String(form.get("this_year") ?? "former") : "former";
  const input: SponsorInput = {
    edition,
    name,
    tier,
    website,
    logo_url: logo ?? "",
    logo_background: background,
    description: text(form, "description", 2000),
    display_order: Number(form.get("display_order")) || 0,
    published: form.get("published") === "on",
    is_partner: form.get("is_partner") === "on",
    is_current: thisYear === "current" || thisYear === "partner",
    is_current_partner: thisYear === "partner",
    partner_youtube_id: youtube,
    partner_headline: text(form, "partner_headline", 200),
    partner_intro: text(form, "partner_intro", 2000),
  };
  // This year's partner gets the site's partner card and /partner page, which need its headline and intro.
  const partnerPage = input.is_current_partner || (edition === CURRENT_EDITION && input.is_partner);
  if (partnerPage && input.published && (!input.partner_headline || !input.partner_intro)) {
    return { error: `PYFAC ${CURRENT_EDITION}'s partner needs a partner headline and intro for its page on the site.` };
  }
  let savedId: number;
  let previousLogo: string | null = null;
  try {
    if (partnerPage && input.published) {
      const other = await otherPartnerThisYear(id);
      if (other) return { error: `${other} is already PYFAC ${CURRENT_EDITION}'s partner: change it there first.` };
    }
    if (id) previousLogo = (await getSponsor(id))?.logo_url ?? null;
  } catch (err) {
    return { error: failure(err) };
  }
  // Stored last, once everything else is known to be fine, so a refused form leaves no file behind.
  if (bytes && kind) {
    try {
      input.logo_url = await uploadLogo(bytes, kind);
    } catch (err) {
      return { error: `The logo couldn't be stored: ${(err as Error).message}. Nothing was saved.` };
    }
  }
  try {
    savedId = await saveSponsor(input, id);
  } catch (err) {
    if (bytes) await deleteLogo(input.logo_url);
    return { error: failure(err) };
  }
  // The file it replaced, unless another sponsor shows it too.
  if (previousLogo && previousLogo !== input.logo_url && !(await logoInUse(previousLogo).catch(() => true))) {
    await deleteLogo(previousLogo);
  }
  await audit(me, "sponsor.save", String(savedId), { name, edition, tier, published: input.published });
  // Recruiting follows: its recruiters' pool takes the new tier; a sponsor no longer this year's recruits no more.
  let recruitError: string | undefined;
  try {
    await syncRecruitSponsor(savedId, name, tier);
    if (edition !== CURRENT_EDITION && !input.is_current) await endRecruiting(me, savedId, "sponsor.save");
  } catch {
    recruitError =
      "Saved, but recruiting didn't follow (its tier, or removing its recruiters): save again in a moment.";
  }
  const refreshed = await refreshSite();
  revalidatePath("/sponsors");
  revalidatePath(sponsorPath(savedId));
  revalidatePath("/recruiting");
  if (!id) redirect(`${sponsorPath(savedId)}?saved=${refreshed ? "live" : "soon"}`);
  return {
    ...(recruitError
      ? { error: recruitError }
      : { ok: `Saved. ${input.published ? live(refreshed) : "Not published: the site doesn't show it."}` }),
    logo_url: input.logo_url,
    logo_background: input.logo_background,
  };
}

/** The sponsor's recruiters lose access (it is no longer this year's), on record. Throws if the database doesn't answer. */
async function endRecruiting(me: string, id: number, because: string): Promise<void> {
  const gone = await removeSponsorRecruiters(id);
  if (gone.length) await audit(me, "recruit.remove_recruiters", String(id), { because, recruiters: gone });
}

/** The Content list's switch: a former edition's sponsor joins this year's sponsors, or goes back to former only. */
export async function setSponsorCurrentAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const id = Number(form.get("id"));
  const current = form.get("current") === "1";
  if (!Number.isInteger(id) || id <= 0) redirect("/sponsors");
  let changed = false;
  try {
    changed = await setSponsorCurrent(id, current);
  } catch {
    redirect("/sponsors?error=current");
  }
  if (!changed) redirect("/sponsors");
  await audit(me, "sponsor.current", String(id), { current });
  if (!current) {
    try {
      await endRecruiting(me, id, "sponsor.current");
    } catch {
      redirect("/sponsors?error=recruiters");
    }
  }
  await refreshSite();
  revalidatePath("/sponsors");
  revalidatePath("/recruiting");
}

/** The sponsor list's empty partner slot: the chosen sponsor's page opens with its form set as this year's partner,
 * to fill in the partner headline and intro and save (nothing changes until then). */
export async function choosePartnerAction(form: FormData): Promise<void> {
  await requireAdmin();
  const id = Number(form.get("id"));
  redirect(Number.isInteger(id) && id > 0 ? `${sponsorPath(id)}?partner=1#site` : `${sponsorPath("new")}?partner=1`);
}

export async function deleteSponsorAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const id = Number(form.get("id"));
  if (!Number.isInteger(id) || id <= 0) redirect("/sponsors");
  let logo: string | null = null;
  try {
    logo = await deleteSponsor(id);
  } catch {
    redirect(`${sponsorPath(id)}?error=delete`);
  }
  if (logo && !(await logoInUse(logo).catch(() => true))) await deleteLogo(logo);
  await audit(me, "sponsor.delete", String(id));
  // Its recruiting record and recruiters go too: they would otherwise keep signing in, with no sponsor left to list them.
  let recruitersKept = false;
  try {
    const gone = await dropRecruitSponsor(id);
    if (gone.length)
      await audit(me, "recruit.remove_recruiters", String(id), { because: "sponsor.delete", recruiters: gone });
  } catch {
    recruitersKept = true;
  }
  await refreshSite();
  revalidatePath("/sponsors");
  revalidatePath("/recruiting");
  redirect(recruitersKept ? "/sponsors?deleted=1&error=recruiters" : "/sponsors?deleted=1");
}

/** datetime-local in Tunis time (UTC+1, no DST) → the ISO string the site reads. */
function tunisIso(local: string | null): string | null | false {
  if (!local) return null;
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(local)) return false;
  return `${local}:00+01:00`;
}

export async function saveSettingsAction(_: FormResult, form: FormData): Promise<FormResult> {
  const me = await requireAdmin();
  const start = tunisIso(text(form, "event_start", 20));
  const end = tunisIso(text(form, "event_end", 20));
  if (start === false || end === false) return { error: "Enter the start and end as date and time." };
  if (start && end && Date.parse(end) <= Date.parse(start)) return { error: "The event must end after it starts." };
  try {
    await saveSetting("event_start", start ?? "");
    await saveSetting("event_end", end ?? "");
    await saveSetting("tagline", text(form, "tagline", 160) ?? "");
    await saveSetting("resume_skip", form.get("resume_skip") === "on" ? "on" : "");
  } catch (err) {
    return { error: failure(err) };
  }
  await audit(me, "settings.save", null);
  const refreshed = await refreshSite();
  revalidatePath("/content");
  return { ok: `Saved. ${live(refreshed)}` };
}

const STATUS_KEYS = new Set(ACADEMIC_STATUSES.map((s) => s.key));
const ESTABLISHMENT_KEYS = new Set(ESTABLISHMENTS.map((e) => e.key));

/** A github.com / linkedin.com link (scheme optional), null when empty, false when it's another site. */
function profileLink(raw: string | null, host: string): string | null | false {
  if (!raw) return null;
  try {
    const url = new URL(/^https?:\/\//i.test(raw) ? raw : `https://${raw}`);
    return url.hostname === host || url.hostname.endsWith(`.${host}`) ? url.toString() : false;
  } catch {
    return false;
  }
}

export async function saveProfileAction(_: FormResult, form: FormData): Promise<FormResult> {
  const me = await requireAdmin();
  const id = String(form.get("id") ?? "");
  const firstName = text(form, "first_name", 80);
  const lastName = text(form, "last_name", 80);
  const status = String(form.get("academic_status") ?? "");
  const establishment = String(form.get("establishment") ?? "");
  const other = establishment === OTHER_ESTABLISHMENT ? text(form, "establishment_other", 120) : null;
  const github = profileLink(text(form, "github_url", 200), "github.com");
  const linkedin = profileLink(text(form, "linkedin_url", 200), "linkedin.com");
  if (!id) return { error: "No student." };
  if (!firstName || !lastName) return { error: "Enter a first and last name." };
  if (!STATUS_KEYS.has(status)) return { error: "Choose an academic status." };
  if (!ESTABLISHMENT_KEYS.has(establishment)) return { error: "Choose a school or company." };
  if (establishment === OTHER_ESTABLISHMENT && !other) return { error: "Enter the name of the school." };
  if (github === false) return { error: "The GitHub link should be a github.com address." };
  if (linkedin === false) return { error: "The LinkedIn link should be a linkedin.com address." };
  try {
    await saveProfile(id, {
      first_name: firstName,
      last_name: lastName,
      academic_status: status,
      establishment,
      establishment_other: other,
      github_url: github,
      linkedin_url: linkedin,
    });
  } catch (err) {
    return { error: failure(err) };
  }
  await audit(me, "student.edit_profile", id);
  revalidatePath(`/students/${encodeURIComponent(id)}`);
  return { ok: "Saved. The student sees it on their dashboard now." };
}

/** A deletion request: resume_extractor erases the CV (and a kept one) first; the site's rows go only once every erase
 * is queued, as in pyfac/scripts/erase-resume.mjs. */
export async function deleteStudentAction(_: FormResult, form: FormData): Promise<FormResult> {
  const me = await requireAdmin();
  const id = String(form.get("id") ?? "");
  const everything = form.get("scope") === "everything";
  if (!id || form.get("confirm") !== "delete") return { error: "Type delete to confirm." };
  try {
    for (const job of await resumeJobs(id)) await queueErase(job);
    await deleteStudentRows(id, everything);
  } catch (err) {
    const message = (err as Error).message ?? "";
    return {
      error:
        err instanceof DataUnavailable && !message.startsWith("database")
          ? `Nothing was deleted: ${message}.`
          : "Nothing was deleted: the database did not answer.",
    };
  }
  await audit(me, everything ? "student.delete_account" : "student.delete_resume", id);
  revalidatePath("/students");
  redirect(everything ? "/students?deleted=account" : `/students/${encodeURIComponent(id)}?deleted=resume`);
}

/**
 * The owner's re-extraction of a student's current CV: read again from its stored file, from text extraction on,
 * skipping the "not a resume" gate. Only the owner (lib/auth.ts ownerEmail), checked here whatever the page showed.
 */
export async function reextractResumeAction(_: FormResult, form: FormData): Promise<FormResult> {
  const me = await requireAdmin();
  if (!isOwner(me)) return { error: "Only the owner can re-extract a resume." };
  const id = String(form.get("id") ?? "");
  const student = id ? await getStudent(id).catch(() => null) : null;
  const jobId = student?.resume?.job_id;
  if (!jobId) return { error: "This student has no resume." };
  // The job the page showed: if the student uploaded another file since, nothing is re-extracted by mistake.
  if (form.get("job_id") !== jobId) return { error: "The student's resume changed since this page loaded. Reload it." };
  try {
    const refused = await reextractResume(jobId, me);
    if (refused) return { error: `Not started: ${refused}.` };
  } catch (err) {
    console.error("[admin] re-extraction failed", err);
    return { error: "The extractor didn't answer. Try again in a minute (it may be starting)." };
  }
  await audit(me, "student.reextract", id, { job_id: jobId });
  revalidatePath(`/students/${encodeURIComponent(id)}`);
  return { ok: "Started. It takes a few minutes; the student's dashboard shows it as being reviewed until then." };
}

const SKIP_REASONS: Record<string, string> = {
  busy: "being read right now",
  no_clean_file: "never passed the virus scan",
  file_gone: "file no longer kept",
  not_found: "no longer in the extractor",
};

/**
 * The owner's "re-extract all": every student's current CV read again, behind new uploads, or (scope "outdated") only
 * those read with an older pipeline version than the extractor runs now. Only the owner, checked here; the
 * confirmation must name how many CVs the page showed, so a list that grew since isn't re-read unseen.
 */
export async function reextractAllAction(_: FormResult, form: FormData): Promise<FormResult> {
  const me = await requireAdmin();
  if (!isOwner(me)) return { error: "Only the owner can re-extract resumes." };
  const outdated = form.get("scope") === "outdated";
  let jobs: string[];
  try {
    jobs = await currentResumeJobs();
  } catch {
    return { error: "The site's database did not answer. Try again in a moment." };
  }
  if (outdated) {
    try {
      const old = await outdatedJobs(jobs);
      if (old === null)
        return { error: "The extractor hasn't reported its version yet. Try again once it has started." };
      jobs = old;
    } catch {
      return { error: "The extractor's database did not answer. Try again in a moment." };
    }
  }
  if (!jobs.length)
    return { error: outdated ? "Every resume is already read with the current version." : "No resumes to re-extract." };
  if (Number(form.get("expected")) !== jobs.length) {
    return {
      error: `There are now ${jobs.length} resumes, not ${form.get("expected")}. Reload the page and check again.`,
    };
  }
  try {
    const { started, skipped } = await reextractResumes(jobs, me);
    await audit(me, "student.reextract_all", null, { started, skipped, scope: outdated ? "outdated" : "all" });
    const rest = Object.entries(skipped)
      .map(([k, n]) => `${n} ${SKIP_REASONS[k] ?? k}`)
      .join(", ");
    return {
      ok: `Started ${started} of ${jobs.length}.${rest ? ` Not started: ${rest}.` : ""} They finish over the next minutes, after any new uploads.`,
    };
  } catch (err) {
    console.error("[admin] re-extract all failed", err);
    return { error: "The extractor didn't answer. Try again in a minute (it may be starting)." };
  }
}
