import type { ReactNode } from "react";

export type ChipTone = "ok" | "warn" | "idle";

const TONES: Record<ChipTone, string> = {
  ok: "bg-emerald-300/10 text-emerald-100",
  warn: "bg-amber-300/10 text-amber-100",
  idle: "bg-white/[0.05] text-blue-200/70",
};

/** A short status in words (never colour alone): Published, No description, 2 recruiters… */
export default function Chip({ tone = "idle", children }: { tone?: ChipTone; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md px-2 py-0.5 text-xs ${TONES[tone]}`}>
      {children}
    </span>
  );
}
