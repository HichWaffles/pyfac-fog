"use server";
import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { requireAdmin } from "@/lib/auth";
import { removeBook, setBookPublic } from "@/lib/books";
import { sponsorPath } from "@/lib/paths";
import { audit } from "@/lib/recruit";
import { refreshSite } from "@/lib/refresh-site";

// A sponsor's PFE books on its page (uploads go through /api/sponsors/<id>/books). Each action checks the admin first.

const back = (sponsorId: number, outcome: string) => redirect(`${sponsorPath(sponsorId)}?book=${outcome}#books`);

/** Public: students see it on the site's dashboard. Private: only the sponsor's recruiters and admins. */
export async function setBookPublicAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const sponsorId = Number(form.get("sponsor_id"));
  const bookId = String(form.get("book_id") ?? "");
  const isPublic = form.get("public") === "1";
  if (!Number.isInteger(sponsorId) || sponsorId <= 0 || !bookId) redirect("/sponsors");
  if (!(await setBookPublic(bookId, isPublic, me))) back(sponsorId, "switch_failed");
  await audit(me, isPublic ? "book.public" : "book.private", bookId, { sponsor: sponsorId });
  await refreshSite();
  revalidatePath(sponsorPath(sponsorId));
  revalidatePath("/sponsors");
  back(sponsorId, isPublic ? "public" : "private");
}

export async function removeBookAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const sponsorId = Number(form.get("sponsor_id"));
  const bookId = String(form.get("book_id") ?? "");
  if (!Number.isInteger(sponsorId) || sponsorId <= 0 || !bookId) redirect("/sponsors");
  if (!(await removeBook(bookId, me))) back(sponsorId, "remove_failed");
  await audit(me, "book.remove", bookId, { sponsor: sponsorId });
  await refreshSite();
  revalidatePath(sponsorPath(sponsorId));
  revalidatePath("/sponsors");
  back(sponsorId, "removed");
}
