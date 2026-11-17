"use server";

import { revalidatePath } from "next/cache";
import { requireAdmin } from "@/lib/auth";
import { reviewCertificate } from "@/lib/certificates";
import { audit } from "@/lib/recruit";
import type { SkillLink } from "@/lib/skill-links";

// Reachable by a direct POST: it checks the admin itself, first, and leaves an audit row.

const STATUSES: SkillLink["status"][] = ["approved", "rejected"];      // an admin decides; "proposed" is the model's queue

/** An admin's decision on a certificate of the catalogue (lib/certificates.ts reviewCertificate). */
export async function reviewCertificateAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const id = String(form.get("id") ?? "");
  const status = String(form.get("status") ?? "") as SkillLink["status"];
  if (!id || !STATUSES.includes(status)) return;
  if (await reviewCertificate(id, status, me)) {
    await audit(me, `certificate.${status}`, id);
  }
  revalidatePath("/certificates");
}
