"""Implies links: having one skill means having another, without being a kind of it (migration 0022). The third of the
model's skill links, beside orchestrator/broader.py (what a skill is a kind of) and groups.py (what it can stand in
for).

React is not a kind of JavaScript, nor alike it, yet nobody writes React without JavaScript. The same holds of what a
framework is built on (Next.js → React, Spring → Java), what a tool is programmed in (Flutter → Dart, Unity → C#,
pandas → Python), the language a system speaks (PostgreSQL → SQL), a superset (TypeScript → JavaScript) and an
extension (Excel VBA → Excel). Matching (retrieval/skills.py) counts such a link exactly as a narrower skill: asked for
JavaScript, a student who lists React has it, at React's strength. It makes nothing near: React and Node.js both
imply JavaScript without being alike. The form ("built on", "written in") is only the model's reason: it scores the
same.

- the skills: IT skills students list or offers ask for (orchestrator/broader.py IT_USED) and approved tools, not
  asked about before, most used first;
- for each, CANDIDATES other IT skills in use: those whose English name its description says, then the nearest by the
  ontology's own vectors, minus what it already implies and what implies it (a cycle);
- the model picks what having the skill necessarily means having, at most two, usually none: for each, a reason, then
  whether it holds. The test is "can someone have the skill without it?": Docker does not imply Linux, Jupyter does
  not imply Python (it runs R too). A field or a kind ("programming", "web development") is not a pick: that is a
  broader link. Code keeps the picks that hold and are among the candidates, and stores them as proposed;
- `approve_waiting` (SKILL_LINKS_AUTO_APPROVE, the default): every proposal counts at once, except one whose opposite
  counts already. Off, `review`: a second, independent call answers whether having A means having B, and approves only
  a yes. An admin may reject, approve or add one by hand on the Skill links page; the model never touches a link an
  admin decided.

The model decides; code only bounds what it may pick and records it (README: the model extracts, code validates).
"""

from __future__ import annotations

import logging
import re

from pydantic import BaseModel, Field

from core import prompts
from orchestrator.broader import AUTO, IT_USED, SKILL_KINDS

log = logging.getLogger(__name__)

CANDIDATES = 12
NAMED = 5  # candidates first taken from the names a skill's description says


class ImpliesPick(BaseModel):
    number: int = Field(..., ge=1, description="The candidate's number in the list")
    reason: str = Field(
        ...,
        min_length=5,
        max_length=200,
        description="Why having the skill does or does not mean having it, in one short sentence",
    )
    holds: bool = Field(
        ...,
        description="True only if nobody can have the skill without this candidate; false for a "
        "tool often used alongside, a sibling, a field or a kind",
    )


class ImpliesAnswer(BaseModel):
    implies: list[ImpliesPick] = Field(
        default_factory=list,
        max_length=4,
        description="The candidates considered; usually none or one holds, never more than two",
    )


class ImpliesVerdict(BaseModel):
    reason: str = Field(..., min_length=5, max_length=200, description="One short sentence, before the answer")
    implies: bool = Field(..., description="True only if nobody can have A without having B")


async def todo(conn, limit: int) -> list[dict]:
    """IT skills used by students or offers, and approved tools, not asked about yet: most used first."""
    return [
        dict(r)
        for r in await conn.fetch(
            IT_USED
            + """
           SELECT u.concept_uri AS uri, sum(u.uses)::int AS uses,
                  (SELECT label FROM concept_labels WHERE concept_uri = u.concept_uri AND label_type = 'preferred'
                   ORDER BY language <> 'en' LIMIT 1) AS label
           FROM used u JOIN concepts c ON c.uri = u.concept_uri
           WHERE c.kind = ANY($1::text[])
             AND (u.concept_uri IN (SELECT top FROM ict) OR u.concept_uri LIKE 'custom:tool:%')
             AND NOT EXISTS (SELECT 1 FROM implies_asked a WHERE a.concept_uri = u.concept_uri)
           GROUP BY u.concept_uri ORDER BY sum(u.uses) DESC, u.concept_uri LIMIT $2""",
            list(SKILL_KINDS),
            limit,
        )
    ]


async def linked(conn, uri: str) -> set[str]:
    """What `uri` already implies and what implies it, through implies links not rejected: never a candidate."""
    rows = await conn.fetch(
        """WITH RECURSIVE up(uri, depth) AS (SELECT $1::text, 0 UNION
             SELECT p.object, u.depth + 1 FROM implies_proposals p JOIN up u ON p.subject = u.uri
             WHERE p.status <> 'rejected' AND u.depth < 6),
           down(uri, depth) AS (SELECT $1::text, 0 UNION
             SELECT p.subject, d.depth + 1 FROM implies_proposals p JOIN down d ON p.object = d.uri
             WHERE p.status <> 'rejected' AND d.depth < 6)
           SELECT uri FROM up UNION SELECT uri FROM down""",
        uri,
    )
    return {r["uri"] for r in rows}


async def candidates(conn, uri: str, document: str, model: str) -> list[dict]:
    """The IT skills in use whose name the skill's description says, then the nearest by the ontology's vectors (module
    docstring), with their documents."""
    skip = await linked(conn, uri)
    pool = (
        IT_USED
        + """, inuse AS (SELECT DISTINCT u.concept_uri AS uri FROM used u JOIN concepts c ON c.uri = u.concept_uri
                                    WHERE c.kind = ANY($3::text[])
                                      AND (u.concept_uri IN (SELECT top FROM ict) OR u.concept_uri LIKE 'custom:tool:%'))"""
    )
    named = []
    if document:
        rows = await conn.fetch(
            pool
            + """
               SELECT DISTINCT ON (i.uri) i.uri, l.label, e.document FROM inuse i
               JOIN concept_labels l ON l.concept_uri = i.uri AND l.label_type = 'preferred' AND l.language = 'en'
               JOIN concept_embeddings e ON e.concept_uri = i.uri AND e.model = $2
               WHERE i.uri <> $1""",
            uri,
            model,
            list(SKILL_KINDS),
        )
        text = document.lower()
        named = [
            r
            for r in rows
            if len(r["label"]) > 1 and re.search(rf"(?<![\w+#.]){re.escape(r['label'].lower())}(?![\w+#])", text)
        ]
        named.sort(key=lambda r: -len(r["label"]))  # "JavaScript" before "Java"
    nearest = await conn.fetch(
        pool
        + """
           SELECT i.uri, e.document FROM inuse i
           JOIN concept_embeddings e ON e.concept_uri = i.uri AND e.model = $2,
           (SELECT vec FROM concept_embeddings WHERE concept_uri = $1 AND model = $2) own
           WHERE i.uri <> $1 ORDER BY e.vec <=> own.vec LIMIT $4""",
        uri,
        model,
        list(SKILL_KINDS),
        CANDIDATES * 2,
    )
    out: dict[str, dict] = {}
    for r in [*named[:NAMED], *nearest]:
        if r["uri"] not in skip:
            out.setdefault(r["uri"], {"uri": r["uri"], "document": r["document"]})
    return list(out.values())[:CANDIDATES]


def user_message(skill: dict, document: str, options: list[dict]) -> str:
    lines = [f"{i}. {o['document']}" for i, o in enumerate(options, 1)]
    return f"The skill:\n{document or skill['label']}\n\nCandidates:\n" + "\n".join(lines)


async def propose(app, limit: int = 40) -> dict:
    """One run over at most `limit` skills (module docstring). Returns how many were asked and links proposed."""
    if app.llm is None or app.embedder is None:
        return {"asked": 0, "proposed": 0, "error": "no model"}
    model = app.embedder.model_id
    system = prompts.system_prompt("implies", with_skills=False)
    asked = proposed = 0
    async with app.pool.acquire() as conn:
        skills = await todo(conn, limit)
    for skill in skills:
        async with app.pool.acquire() as conn:
            document = await conn.fetchval(
                "SELECT document FROM concept_embeddings WHERE concept_uri = $1 AND model = $2", skill["uri"], model
            )
            options = await candidates(conn, skill["uri"], document or "", model)
        picks: list[ImpliesPick] = []
        if options:
            try:
                result = await app.llm.structured(
                    system=system,
                    user=user_message(skill, document, options),
                    schema=ImpliesAnswer,
                    max_output_tokens=400,
                )
                picks = result.value.implies
            except Exception:  # one skill's failure never stops the run
                log.exception("implies: no answer for %s", skill["uri"])
                continue
        held = [p for p in picks if p.holds and 1 <= p.number <= len(options)][:2]
        kept = {options[p.number - 1]["uri"]: p.reason for p in held}
        async with app.pool.acquire() as conn, conn.transaction():
            for obj, reason in kept.items():
                await conn.execute(
                    """INSERT INTO implies_proposals(subject, object, reason, model)
                                      VALUES($1, $2, $3, $4) ON CONFLICT DO NOTHING""",
                    skill["uri"],
                    obj,
                    reason,
                    app.llm.model,
                )
            await conn.execute(
                """INSERT INTO implies_asked(concept_uri, model, proposed) VALUES($1, $2, $3)
                                  ON CONFLICT (concept_uri) DO UPDATE SET model = $2, proposed = $3, asked_at = now()""",
                skill["uri"],
                app.llm.model,
                len(kept),
            )
        asked += 1
        proposed += len(kept)
    log.info("implies: %d skills asked, %d links proposed", asked, proposed)
    return {"asked": asked, "proposed": proposed}


async def review(app, limit: int = 100) -> dict:
    """The reviewer's verdict on each proposed link (module docstring). Returns how many were approved and rejected."""
    if app.llm is None:
        return {"approved": 0, "rejected": 0, "error": "no model"}
    system = prompts.system_prompt("implies_review", with_skills=False)
    model = app.embedder.model_id if app.embedder is not None else None
    approved = rejected = 0
    rows = await app.pool.fetch(
        """SELECT p.subject, p.object, v.subject_label, v.object_label,
                  (SELECT document FROM concept_embeddings WHERE concept_uri = p.subject AND model = $2) AS a_doc,
                  (SELECT document FROM concept_embeddings WHERE concept_uri = p.object AND model = $2) AS b_doc
           FROM implies_proposals p JOIN admin_implies_proposals v ON v.subject = p.subject AND v.object = p.object
           WHERE p.status = 'proposed' ORDER BY p.proposed_at LIMIT $1""",
        limit,
        model,
    )
    for p in rows:
        user = f"A: {p['a_doc'] or p['subject_label']}\n\nB: {p['b_doc'] or p['object_label']}"
        try:
            verdict = (
                await app.llm.structured(system=system, user=user, schema=ImpliesVerdict, max_output_tokens=300)
            ).value
        except Exception:  # one link's failure never stops the review
            log.exception("implies review: no verdict for %s -> %s", p["subject"], p["object"])
            continue
        status = "approved" if verdict.implies else "rejected"
        # Only a link still proposed: an admin who decided meanwhile keeps their decision.
        await app.pool.execute(
            """UPDATE implies_proposals SET status = $3, reviewed_by = $4, reviewed_at = now(), review_reason = $5
               WHERE subject = $1 AND object = $2 AND status = 'proposed'""",
            p["subject"],
            p["object"],
            status,
            f"model:{app.llm.model}",
            verdict.reason[:400],
        )
        approved += status == "approved"
        rejected += status == "rejected"
    log.info("implies review: %d approved, %d rejected", approved, rejected)
    return {"approved": approved, "rejected": rejected}


async def approve_waiting(app) -> dict:
    """Every link still proposed approved, oldest first; one whose opposite link counts already is rejected instead."""
    approved = rejected = 0
    for p in await app.pool.fetch(
        "SELECT subject, object FROM implies_proposals WHERE status = 'proposed' ORDER BY proposed_at"
    ):
        changed = await app.pool.execute(
            """UPDATE implies_proposals SET status = 'approved', reviewed_by = $3, reviewed_at = now(),
                      review_reason = 'Approved as proposed.'
               WHERE subject = $1 AND object = $2 AND status = 'proposed'
                 AND NOT EXISTS (SELECT 1 FROM implies_proposals r WHERE r.subject = $2 AND r.object = $1
                                 AND r.status = 'approved')""",
            p["subject"],
            p["object"],
            AUTO,
        )
        if changed.endswith(" 1"):
            approved += 1
            continue
        await app.pool.execute(
            """UPDATE implies_proposals SET status = 'rejected', reviewed_by = $3, reviewed_at = now(),
                      review_reason = 'The opposite link counts already.'
               WHERE subject = $1 AND object = $2 AND status = 'proposed'""",
            p["subject"],
            p["object"],
            AUTO,
        )
        rejected += 1
    log.info("implies: %d approved as proposed, %d rejected", approved, rejected)
    return {"approved": approved, "rejected": rejected}


async def run(app, limit: int = 40, *, auto: bool = True) -> dict:
    """Proposals for at most `limit` skills, then every proposal still waiting approved (`auto`) or reviewed."""
    return {**await propose(app, limit), **await (approve_waiting(app) if auto else review(app))}
