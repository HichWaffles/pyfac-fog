import { redirect } from "next/navigation";
import { sponsorPath } from "@/lib/paths";

// A sponsor's recruiting moved to its own page, with its site details and PFE books (2026-11-13): old links land there.
export default async function OldSponsorRecruiting({ params }: { params: Promise<{ id: string }> }) {
  redirect(`${sponsorPath((await params).id)}#recruiting`);
}
