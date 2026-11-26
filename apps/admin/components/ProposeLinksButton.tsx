"use client";

import { useActionState } from "react";
import { proposeSkillLinksAction } from "@/app/skill-links-actions";
import { Result, Submit } from "@/components/fields";

/** Asks the extractor for a run: new tools and groups of alike skills, then links for at most 40 skills ESCO files only
 * under catch-all groups, each approved as proposed (SKILL_LINKS_AUTO_APPROVE). */
export default function ProposeLinksButton() {
  const [state, action, pending] = useActionState(proposeSkillLinksAction, {});
  return (
    <form action={action} className="flex flex-wrap items-center gap-3">
      <Submit pending={pending} pendingText="Asking…">
        Find new links
      </Submit>
      <Result {...state} />
    </form>
  );
}
