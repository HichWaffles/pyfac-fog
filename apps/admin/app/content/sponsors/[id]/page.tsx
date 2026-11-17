import { redirect } from "next/navigation";
import { sponsorPath } from "@/lib/paths";

// Sponsors moved to their own section, one page per sponsor (2026-11-13): old links land there.
export default async function OldSponsorPage({ params }: { params: Promise<{ id: string }> }) {
  redirect(sponsorPath((await params).id));
}
