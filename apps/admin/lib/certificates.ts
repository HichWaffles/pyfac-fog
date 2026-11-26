import "server-only";
import { q } from "@/lib/data";
import type { SkillLink } from "@/lib/skill-links";

// The certificates catalogue (migrations 0025, 0027; resume_extractor/orchestrator/certificates.py): every certificate
// students hold, once, whatever its spelling, with its kind and the skills it attests. Started from a reviewed seed; the
// model settles every other name students write (the same as a listed certificate, a new one, or not a certificate), and
// what it proposes counts at once. An admin may reject or approve a certificate here, final: recruiting stops counting a
// rejected one within a minute (its holders, its skills).

export type Certificate = {
  id: string;
  name: string;
  short: string | null;
  issuer: string;
  issuer_short: string | null;
  kind: "exam" | "course" | "language" | "licence";
  description: string;
  aliases: string[];
  status: SkillLink["status"];
  reason: string;
  model: string;
  proposed_at: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_reason: string | null;
  skills: string[];
  /** How students wrote it, where the model settled their spelling (not the seed's own names). */
  written: string[];
};

/** A name students wrote that the model found not to be a certificate (a fragment, a club, a degree, a language). */
export type NotACertificate = {
  written: string;
  issuer: string | null;
  reason: string | null;
  model: string | null;
  asked_at: string;
};

export async function listCertificates(): Promise<Certificate[]> {
  const [certs, names] = await Promise.all([
    q<Omit<Certificate, "written">>(
      `SELECT id, name, short, issuer, issuer_short, kind, description, aliases, status, reason, model, proposed_at,
              reviewed_by, reviewed_at, review_reason, skills
       FROM admin_certificates
       ORDER BY status <> 'proposed', model = 'seed', name`,
    ),
    q<{ certificate: string; written: string }>(
      `SELECT certificate, written FROM certificate_names
       WHERE certificate IS NOT NULL AND outcome IN ('same', 'new') ORDER BY written`,
    ),
  ]);
  const written = new Map<string, string[]>();
  for (const n of names) written.set(n.certificate, [...(written.get(n.certificate) ?? []), n.written]);
  return certs.map((c) => ({ ...c, written: written.get(c.id) ?? [] }));
}

export async function listNotCertificates(): Promise<NotACertificate[]> {
  return q<NotACertificate>(
    `SELECT written, issuer, reason, model, asked_at FROM certificate_names
     WHERE outcome = 'not_a_certificate' ORDER BY asked_at DESC, written`,
  );
}

/** An admin's decision on a certificate, final (the model only reviews certificates still proposed). Returns whether it
 * changed. */
export async function reviewCertificate(id: string, status: SkillLink["status"], by: string): Promise<boolean> {
  const rows = await q<{ id: string }>(
    `UPDATE certificates SET status = $2, reviewed_by = $3, reviewed_at = now(), review_reason = NULL
     WHERE id = $1 RETURNING id`,
    [id, status, by],
  );
  return rows.length > 0;
}
