import { ACADEMIC_STATUSES, ESTABLISHMENTS } from "@/lib/profile-options";

const STATUS = new Map(ACADEMIC_STATUSES.map((s) => [s.key, s.label]));
const SCHOOL = new Map(ESTABLISHMENTS.map((s) => [s.key, s.label]));

export const statusLabel = (key: string | null | undefined) => (key ? (STATUS.get(key) ?? key) : null);

/** "3" → "3rd year". */
export function yearLabel(year: string | number | null | undefined): string | null {
  const n = Number(year);
  if (!year || !Number.isInteger(n) || n < 1) return null;
  const suffix =
    n % 10 === 1 && n % 100 !== 11
      ? "st"
      : n % 10 === 2 && n % 100 !== 12
        ? "nd"
        : n % 10 === 3 && n % 100 !== 13
          ? "rd"
          : "th";
  return `${n}${suffix} year`;
}

/** The school as the site names it; "Other" (and unknown keys) as the student or the CV wrote it. */
export function schoolLabel(key: string | null | undefined, written?: string | null): string | null {
  if (key && key !== "other" && SCHOOL.has(key)) return SCHOOL.get(key)!;
  return written || (key ? (SCHOOL.get(key) ?? key) : null);
}

/** "2024-03" → "Mar 2024", "2024" → "2024". */
export function month(value: string | null | undefined): string | null {
  if (!value) return null;
  const [y, m] = value.split("-");
  if (!m) return y;
  return new Date(Number(y), Number(m) - 1, 1).toLocaleDateString("en-GB", { month: "short", year: "numeric" });
}

export function period(start?: string | null, end?: string | null, current?: boolean): string | null {
  const from = month(start);
  const to = current ? "now" : month(end);
  if (from && to) return from === to ? from : `${from} – ${to}`;
  return from ?? to;
}
