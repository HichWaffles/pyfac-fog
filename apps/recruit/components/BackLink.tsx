"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { BackIcon } from "@/components/ui";

/** Back to the list as the recruiter left it (search, filters, page), not a fresh one; "/" when they came from
 * elsewhere (a shared link). */
export default function BackLink() {
  const router = useRouter();
  return (
    <Link
      className="inline-flex min-h-11 items-center gap-1.5 text-[0.9375rem] text-ink-2 hover:text-ink"
      href="/"
      onClick={(e) => {
        if (document.referrer.startsWith(window.location.origin) && window.history.length > 1) {
          e.preventDefault();
          router.back();
        }
      }}
    >
      <BackIcon /> All students
    </Link>
  );
}
