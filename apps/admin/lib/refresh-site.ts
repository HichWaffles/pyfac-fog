import "server-only";

/** Asks the site to drop its content and PFE book caches (pyfac/app/api/revalidate, CONTENT_REVALIDATE_SECRET), so
 * the next visitor sees a change at once instead of within a day (content) or 5 minutes (books). False: not set up,
 * or the site didn't answer. */
export async function refreshSite(): Promise<boolean> {
  const secret = process.env.CONTENT_REVALIDATE_SECRET;
  if (!secret) return false;
  const site = (process.env.SITE_URL || "https://pyfac.com").replace(/\/$/, "");
  try {
    const res = await fetch(`${site}/api/revalidate`, {
      method: "POST",
      headers: { Authorization: `Bearer ${secret}` },
      cache: "no-store",
      signal: AbortSignal.timeout(8_000),
    });
    return res.ok;
  } catch {
    return false;
  }
}
