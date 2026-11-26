import type { LogEntry, LogSource } from "@/lib/logs";

// Log rows as people read them: what was done, and where its subject is in the admin app.

const ADMIN: Record<string, string> = {
  "admin.signin": "signed in",
  "admin.signin_refused": "was refused at sign-in",
  "admin.add": "added the admin",
  "admin.add_refused": "was refused adding an admin",
  "admin.remove": "removed the admin",
  "admin.remove_refused": "was refused removing an admin",
  "api_key.create": "made an API key for",
  "api_key.revoke": "revoked the API key",
  "laptop.enrollment_token": "made an enrollment token for",
  "laptop.revoke": "revoked the laptop",
  "laptop.enrolled": "enrolled",
  "sponsor.save": "saved the sponsor",
  "sponsor.current": "changed this year's status of sponsor",
  "sponsor.delete": "deleted the sponsor",
  "settings.save": "saved the site settings",
  "student.edit_profile": "edited the profile of",
  "student.delete_account": "deleted the account of",
  "student.delete_resume": "deleted the resume of",
  "student.reextract": "re-extracted the CV of",
  "student.reextract_all": "re-extracted every CV",
  "recruit.tier_shares": "changed the tiers' pool shares",
  "recruit.description": "rewrote the recruiting description of sponsor",
  "recruit.add_recruiter": "added the recruiter",
  "recruit.remove_recruiter": "removed the recruiter",
  "recruit.remove_recruiters": "removed the recruiters of sponsor",
  "recruit.add_domain": "allowed the domain",
  "recruit.remove_domain": "removed the domain",
  "recruit.seat_cap": "changed the seat cap of sponsor",
  "recruit.unblock": "unblocked",
  "log.export": "exported the log",
};

const RECRUIT: Record<string, string> = {
  signin: "signed in",
  joined: "joined through their domain",
  list: "searched",
  profile: "opened a profile",
  file: "downloaded a CV",
  download_all: "downloaded every CV",
  denied: "was refused",
  offer_upload: "sent an offer document",
  offer_match: "matched students to an offer",
  offer_edit: "corrected an offer",
  offer_hide: "removed an offer document",
};

/** The action alone, for the filter's list. */
export function actionLabel(source: LogSource, action: string): string {
  if (source === "api") return action;
  if (source === "recruit") return RECRUIT[action] ?? action;
  if (ADMIN[action]) return ADMIN[action];
  // certificate.accepted, skill_link.rejected…: the subject, then what became of it.
  const [what, how] = action.split(".");
  return how ? `${what.replaceAll("_", " ")}: ${how.replaceAll("_", " ")}` : action.replaceAll("_", " ");
}

/** What happened, as a sentence after the person's name. */
export function describe(source: LogSource, e: LogEntry): string {
  if (source === "recruit") {
    if (e.action === "list") {
      const q = String(e.detail.q ?? "");
      return `searched${q ? ` “${q}”` : ""} (${e.detail.count ?? 0} found)`;
    }
    if (e.action === "download_all") return `downloaded every CV (${e.detail.students ?? "?"})`;
    return actionLabel(source, e.action);
  }
  return actionLabel(source, e.action);
}

/** Where the subject of a row is in the admin app, if anywhere. */
export function targetHref(source: LogSource, e: LogEntry): string | null {
  if (!e.target) return null;
  if (source === "admin" && e.action.startsWith("student.") && e.action !== "student.reextract_all") {
    return `/students/${encodeURIComponent(e.target)}`;
  }
  if (
    source === "admin" &&
    /^(sponsor\.|recruit\.(description|seat_cap|remove_recruiters))/.test(e.action) &&
    /^\d+$/.test(e.target)
  ) {
    return `/sponsors/${e.target}`;
  }
  return null;
}

/** A sponsor named in the row: its own column (recruiters) or its detail (admin actions on recruiters and domains). */
export function sponsorOf(e: LogEntry): number | null {
  if (e.sponsor_id != null) return e.sponsor_id;
  const id = Number(e.detail?.sponsor_id);
  return Number.isInteger(id) && id > 0 ? id : null;
}

const TZ = "Africa/Tunis";
export const dayKey = (at: Date | string) => new Date(at).toLocaleDateString("en-CA", { timeZone: TZ });
export const timeOf = (at: Date | string) =>
  new Date(at).toLocaleTimeString("en-GB", { timeZone: TZ, hour: "2-digit", minute: "2-digit", second: "2-digit" });
export const stamp = (at: Date | string) =>
  new Date(at).toLocaleString("en-GB", { timeZone: TZ, dateStyle: "short", timeStyle: "medium" });

/** "Today", "Yesterday", or "Tue 27 Oct 2026", for a Tunis day (YYYY-MM-DD). */
export function dayLabel(key: string): string {
  const today = dayKey(new Date());
  const yesterday = dayKey(new Date(Date.now() - 86_400_000));
  if (key === today) return "Today";
  if (key === yesterday) return "Yesterday";
  return new Date(`${key}T12:00:00Z`).toLocaleDateString("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}
