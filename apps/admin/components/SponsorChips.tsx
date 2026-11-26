import Chip from "@/components/Chip";
import { CURRENT_EDITION, type Sponsor } from "@/lib/content";

export type SponsorFacts = {
  /** Its recruiting description is written (it sees nobody without one). Undefined: the extractor's database is down. */
  described?: boolean;
  recruiters?: number;
  books?: { books: number; public: number };
};

/** Whether a sponsor is one of this year's (its own edition, or a former one made current). */
export const isThisYear = (s: Sponsor) => s.edition === CURRENT_EDITION || s.is_current;

/** What's done and what's missing for a sponsor, at a glance: the site, then (this year's) recruiting and PFE books. */
export default function SponsorChips({ sponsor: s, facts }: { sponsor: Sponsor; facts: SponsorFacts }) {
  const partner = (s.edition === CURRENT_EDITION && s.is_partner) || s.is_current_partner;
  const books = facts.books ?? { books: 0, public: 0 };
  return (
    <span className="flex flex-wrap gap-1.5">
      {partner && <Chip tone="ok">Partner</Chip>}
      {s.published ? <Chip tone="ok">On the site</Chip> : <Chip tone="warn">Hidden from the site</Chip>}
      {isThisYear(s) && facts.described !== undefined && (
        <>
          {facts.described ? (
            <Chip tone="ok">Described</Chip>
          ) : (
            <Chip tone="warn">No description: sees no students</Chip>
          )}
          <Chip tone={facts.recruiters ? "ok" : "idle"}>
            {facts.recruiters
              ? `${facts.recruiters} ${facts.recruiters === 1 ? "recruiter" : "recruiters"}`
              : "No recruiters"}
          </Chip>
          {books.books === 0 ? (
            <Chip>No PFE book</Chip>
          ) : books.public > 0 ? (
            <Chip tone="ok">
              {books.books} {books.books === 1 ? "PFE book" : "PFE books"} ·{" "}
              {books.public === books.books ? "public" : `${books.public} public`}
            </Chip>
          ) : (
            <Chip tone="warn">
              {books.books} {books.books === 1 ? "PFE book" : "PFE books"} · private
            </Chip>
          )}
        </>
      )}
    </span>
  );
}
