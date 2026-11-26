"""Broader links ESCO is missing, proposed by a model and reviewed by another (migrations 0016, 0017).

ESCO's tree is coarse where IT is concerned: "optical character recognition software" sits under "software and
applications development and analysis" with Python and hundreds of others, and nothing says it is computer vision.
Matching (retrieval/skills.py) uses the tree two ways: a narrower skill implies the broader one (TensorFlow → machine
learning), and skills under the same specific parent are near each other. Where a skill's only parents are such
catch-all groups, both say nothing, so:

- the gaps: IT skills students list or offers ask for (Skill or Knowledge concepts in ESCO's ICT branch, ISCED-F 06,
  or the local IT vocabulary: spoken languages and soft skills are not asked about), whose every parent is a
  catch-all group (an ESCO education field, ISCED-F, or more than GENERIC_FANOUT children) or that have none, not
  asked about before;
- for each, CANDIDATES knowledge areas: those that list one of the skill's names among their own (ESCO lists "OCR"
  under computer vision too), then the nearest by the ontology's own vectors (concept_embeddings). ESCO Knowledge
  concepts, specific skill groups and the local IT vocabulary, not ESCO's activities ("digitise documents", "perform
  data analysis": what someone does, not what a skill is a kind of), minus the skill's narrower ones (a cycle) and
  those already proposed the other way round;
- the model picks which of them the skill is a kind or a part of, at most two, often none: for each, a reason, then
  whether it holds (having the skill always means having that one), so the decision comes after the thinking. Code
  keeps the picks that hold and are among the candidates, and stores them as proposed;
- `review`: a second, independent call judges each proposal as a classification (A in B, B in A, related or
  unrelated: a reversed link or a sibling the proposer slipped in is caught), seeing both skills and how many students
  list each and both, and answers which of the two is the narrower one (A, B or neither). An "A" is asked again with
  A and B swapped, and approves only if that answer is "B": a model contradicting itself rejects. Anything else
  rejects, with its reason. Only approved links count.
  An admin may still reject or approve a link on the admin app's Skill links page: the model only reviews links
  that are still proposed, so an admin's decision is final.
- `approve_waiting`, instead of the review when SKILL_LINKS_AUTO_APPROVE is on (the default since 2026-10-26): every
  proposal counts at once (reviewed_by 'auto'), except one whose opposite link already counts. An admin rejects the
  wrong ones afterwards.

`run` is both, one after the other. The model decides; code only bounds what it may pick and records it (README: the
model extracts, code validates). Its companion, orchestrator/groups.py, adds tools the ontology doesn't know and groups
of alike skills (what a skill can stand in for, not what it is a kind of); both feed skill_hierarchy (migration 0020).
orchestrator/implies.py adds what a skill needs without being a kind of it (React → JavaScript): not a pick here.
"""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel, Field

from core import prompts

log = logging.getLogger(__name__)

GENERIC_FANOUT = 40  # a parent with more children than this is a catch-all group, not a specific skill
FIELD_GROUPS = "http://data.europa.eu/esco/isced-f/%"  # ESCO's education fields: catch-alls whatever their size
CANDIDATES = 15
SKILL_KINDS = ("Skill", "Knowledge")


class BroaderPick(BaseModel):
    number: int = Field(..., ge=1, description="The candidate's number in the list")
    reason: str = Field(
        ...,
        min_length=5,
        max_length=200,
        description="Why the skill is or is not a kind or a part of it, in one short sentence",
    )
    holds: bool = Field(
        ...,
        description="True only if the skill is a kind or a part of this candidate; false for a "
        "sibling, a tool used alongside, a language it is built on or written in, "
        "or a different thing",
    )


class BroaderAnswer(BaseModel):
    broader: list[BroaderPick] = Field(
        default_factory=list,
        max_length=4,
        description="The candidates considered; usually none or one holds, never more than two",
    )


class ReviewVerdict(BaseModel):
    reason: str = Field(..., min_length=5, max_length=200, description="One short sentence, before the relation")
    narrower: Literal["A", "B", "neither"] = Field(..., description="Which skill is a kind or a part of the other")


# The IT skills students list or offers ask for, each with its uses (`used`, `ict`): what broader and implies links
# (orchestrator/implies.py) are asked about. ESCO's ICT branch (ISCED-F 06), and the local IT vocabulary.
IT_USED = """WITH used AS (
             SELECT concept_uri, count(DISTINCT job_id) AS uses FROM profile_skills WHERE concept_uri IS NOT NULL
             GROUP BY 1
             UNION ALL
             SELECT r->>'concept_uri', count(*) FROM offers, jsonb_array_elements(data->'requirements') r
             WHERE r->>'concept_uri' IS NOT NULL GROUP BY 1),
           fanout AS (SELECT object, count(*) AS n FROM concept_relations WHERE predicate = 'BROADER' GROUP BY 1),
           ict AS (                                       -- ESCO's ICT branch, and the local IT vocabulary
             WITH RECURSIVE up(uri, top, depth) AS (
               SELECT DISTINCT concept_uri, concept_uri, 0 FROM (SELECT concept_uri FROM used) x
               UNION SELECT r.object, up.top, up.depth + 1 FROM concept_relations r JOIN up ON r.subject = up.uri
               WHERE r.predicate = 'BROADER' AND up.depth < 8)
             SELECT DISTINCT top FROM up WHERE uri LIKE 'http://data.europa.eu/esco/isced-f/06%' OR uri LIKE 'custom:it:%')"""


async def gaps(conn, limit: int) -> list[dict]:
    """IT skills used by students or offers, without a specific parent, not asked about yet: most used first."""
    return [
        dict(r)
        for r in await conn.fetch(
            IT_USED
            + """
           SELECT u.concept_uri AS uri, sum(u.uses)::int AS uses,
                  (SELECT label FROM concept_labels WHERE concept_uri = u.concept_uri AND label_type = 'preferred'
                   ORDER BY language <> 'en' LIMIT 1) AS label
           FROM used u JOIN concepts c ON c.uri = u.concept_uri
           WHERE c.kind = ANY($1::text[]) AND u.concept_uri IN (SELECT top FROM ict)
             AND NOT EXISTS (SELECT 1 FROM broader_asked a WHERE a.concept_uri = u.concept_uri)
             AND NOT EXISTS (SELECT 1 FROM concept_relations r JOIN fanout f ON f.object = r.object
                             WHERE r.subject = u.concept_uri AND r.predicate = 'BROADER' AND f.n <= $2
                               AND r.object NOT LIKE $4)
             AND NOT EXISTS (SELECT 1 FROM broader_proposals p WHERE p.subject = u.concept_uri AND p.status = 'approved')
           GROUP BY u.concept_uri ORDER BY sum(u.uses) DESC, u.concept_uri LIMIT $3""",
            list(SKILL_KINDS),
            GENERIC_FANOUT,
            limit,
            FIELD_GROUPS,
        )
    ]


async def narrower(conn, uri: str) -> set[str]:
    """Every concept under `uri` (skill_hierarchy), to keep a proposal from making a cycle."""
    rows = await conn.fetch(
        """WITH RECURSIVE down(uri, depth) AS (SELECT $1::text, 0 UNION
             SELECT e.subject, d.depth + 1 FROM skill_hierarchy e JOIN down d ON e.object = d.uri WHERE d.depth < 6)
           SELECT uri FROM down""",
        uri,
    )
    return {r["uri"] for r in rows}


async def candidates(conn, uri: str, model: str) -> list[dict]:
    """The knowledge areas that share a name with `uri`, then the nearest by the ontology's vectors (module docstring),
    with their documents."""
    below = await narrower(conn, uri)
    below |= {
        r["subject"]
        for r in await conn.fetch(
            "SELECT subject FROM broader_proposals WHERE object = $1 AND status <> 'rejected'", uri
        )
    }
    # First the knowledge areas that carry one of the skill's names among their own ("OCR" is an alternative name of
    # computer vision in ESCO): ESCO's own hint at what the skill belongs to, which vectors may rank far.
    shared = await conn.fetch(
        """SELECT DISTINCT e.concept_uri AS uri, e.document FROM concept_labels mine
           JOIN concept_labels other ON other.normalized = mine.normalized AND other.concept_uri <> mine.concept_uri
           JOIN concepts c ON c.uri = other.concept_uri
           JOIN concept_embeddings e ON e.concept_uri = c.uri AND e.model = $2
           WHERE mine.concept_uri = $1 AND (c.kind IN ('Knowledge', 'SkillGroup') OR c.uri LIKE 'custom:it:%')""",
        uri,
        model,
    )
    rows = await conn.fetch(
        """WITH own AS (SELECT vec FROM concept_embeddings WHERE concept_uri = $1 AND model = $2),
                fanout AS (SELECT object, count(*) AS n FROM concept_relations WHERE predicate = 'BROADER' GROUP BY 1)
           SELECT e.concept_uri AS uri, e.document FROM own, concept_embeddings e JOIN concepts c ON c.uri = e.concept_uri
           LEFT JOIN fanout f ON f.object = c.uri
           WHERE e.model = $2
             AND (c.kind IN ('Knowledge', 'SkillGroup') OR c.uri LIKE 'custom:it:%')
             AND coalesce(f.n, 0) <= $3 AND c.uri NOT LIKE $5
           ORDER BY e.vec <=> own.vec LIMIT $4""",
        uri,
        model,
        GENERIC_FANOUT,
        CANDIDATES * 2,
        FIELD_GROUPS,
    )
    out: dict[str, dict] = {}
    for r in [*shared[:5], *rows]:
        if r["uri"] not in below and r["uri"] != uri:
            out.setdefault(r["uri"], dict(r))
    return list(out.values())[:CANDIDATES]


def user_message(skill: dict, document: str, options: list[dict]) -> str:
    lines = [f"{i}. {o['document']}" for i, o in enumerate(options, 1)]
    return f"The skill:\n{document or skill['label']}\n\nCandidates:\n" + "\n".join(lines)


async def propose(app, limit: int = 40) -> dict:
    """One run over at most `limit` gaps (module docstring). Returns how many skills were asked and links proposed."""
    if app.llm is None or app.embedder is None:
        return {"asked": 0, "proposed": 0, "error": "no model"}
    model = app.embedder.model_id
    system = prompts.system_prompt("broader", with_skills=False)
    asked = proposed = 0
    async with app.pool.acquire() as conn:
        todo = await gaps(conn, limit)
    for skill in todo:
        async with app.pool.acquire() as conn:
            options = await candidates(conn, skill["uri"], model)
            options = [o for o in options if o["uri"] != skill["uri"]]
            document = await conn.fetchval(
                "SELECT document FROM concept_embeddings WHERE concept_uri = $1 AND model = $2", skill["uri"], model
            )
        picks: list[BroaderPick] = []
        if options:
            try:
                result = await app.llm.structured(
                    system=system,
                    user=user_message(skill, document, options),
                    schema=BroaderAnswer,
                    max_output_tokens=400,
                )
                picks = result.value.broader
            except Exception:  # one skill's failure never stops the run
                log.exception("broader: no answer for %s", skill["uri"])
                continue
        held = [p for p in picks if p.holds and 1 <= p.number <= len(options)][:2]
        kept = {options[p.number - 1]["uri"]: p.reason for p in held}
        async with app.pool.acquire() as conn, conn.transaction():
            for obj, reason in kept.items():
                await conn.execute(
                    """INSERT INTO broader_proposals(subject, object, reason, model)
                                      VALUES($1, $2, $3, $4) ON CONFLICT DO NOTHING""",
                    skill["uri"],
                    obj,
                    reason,
                    app.llm.model,
                )
            await conn.execute(
                """INSERT INTO broader_asked(concept_uri, model, proposed) VALUES($1, $2, $3)
                                  ON CONFLICT (concept_uri) DO UPDATE SET model = $2, proposed = $3, asked_at = now()""",
                skill["uri"],
                app.llm.model,
                len(kept),
            )
        asked += 1
        proposed += len(kept)
    log.info("broader: %d skills asked, %d links proposed", asked, proposed)
    return {"asked": asked, "proposed": proposed}


async def review(app, limit: int = 100) -> dict:
    """The reviewer's verdict on each proposed link (module docstring). Returns how many were approved and rejected."""
    if app.llm is None:
        return {"approved": 0, "rejected": 0, "error": "no model"}
    system = prompts.system_prompt("broader_review", with_skills=False)
    model = app.embedder.model_id if app.embedder is not None else None
    approved = rejected = 0
    async with app.pool.acquire() as conn:
        todo = await conn.fetch(
            """SELECT p.subject, p.object, p.reason,
                      (SELECT document FROM concept_embeddings WHERE concept_uri = p.subject AND model = $2) AS a_doc,
                      (SELECT document FROM concept_embeddings WHERE concept_uri = p.object AND model = $2) AS b_doc,
                      v.subject_label, v.object_label,
                      (SELECT count(DISTINCT job_id) FROM profile_skills WHERE concept_uri = p.subject) AS n_a,
                      (SELECT count(DISTINCT job_id) FROM profile_skills WHERE concept_uri = p.object) AS n_b,
                      (SELECT count(DISTINCT a.job_id) FROM profile_skills a JOIN profile_skills b ON b.job_id = a.job_id
                       WHERE a.concept_uri = p.subject AND b.concept_uri = p.object) AS n_ab
               FROM broader_proposals p JOIN admin_broader_proposals v ON v.subject = p.subject AND v.object = p.object
               WHERE p.status = 'proposed' ORDER BY p.proposed_at LIMIT $1""",
            limit,
            model,
        )
    for p in todo:
        a = p["a_doc"] or p["subject_label"]
        b = p["b_doc"] or p["object_label"]

        def ask(x: str, y: str, nx: int, ny: int, both: int = p["n_ab"]) -> str:
            return f"A: {x}\n\nB: {y}\n\nStudents who list A: {nx}; B: {ny}; both: {both}."

        try:
            # Asked twice, the second time with A and B swapped: approved only when both answers say the same link.
            verdict = (
                await app.llm.structured(
                    system=system, user=ask(a, b, p["n_a"], p["n_b"]), schema=ReviewVerdict, max_output_tokens=300
                )
            ).value
            swapped = None
            if verdict.narrower == "A":
                swapped = (
                    await app.llm.structured(
                        system=system, user=ask(b, a, p["n_b"], p["n_a"]), schema=ReviewVerdict, max_output_tokens=300
                    )
                ).value
        except Exception:  # one link's failure never stops the review
            log.exception("broader review: no verdict for %s -> %s", p["subject"], p["object"])
            continue
        status = "approved" if swapped is not None and swapped.narrower == "B" else "rejected"
        reason = f"narrower: {verdict.narrower}. {verdict.reason}"
        if swapped is not None and status == "rejected":
            reason += f" Asked the other way round, narrower: {swapped.narrower}. {swapped.reason}"
        # Only a link still proposed: an admin who decided meanwhile keeps their decision.
        await app.pool.execute(
            """UPDATE broader_proposals SET status = $3, reviewed_by = $4, reviewed_at = now(), review_reason = $5
               WHERE subject = $1 AND object = $2 AND status = 'proposed'""",
            p["subject"],
            p["object"],
            status,
            f"model:{app.llm.model}",
            reason[:400],
        )
        approved += status == "approved"
        rejected += status == "rejected"
    log.info("broader review: %d approved, %d rejected", approved, rejected)
    return {"approved": approved, "rejected": rejected}


AUTO = "auto"  # reviewed_by of what approve_waiting approved


async def approve_waiting(app) -> dict:
    """Every link still proposed approved, oldest first; one whose opposite link counts already is rejected instead."""
    approved = rejected = 0
    for p in await app.pool.fetch(
        "SELECT subject, object FROM broader_proposals WHERE status = 'proposed' ORDER BY proposed_at"
    ):
        changed = await app.pool.execute(
            """UPDATE broader_proposals SET status = 'approved', reviewed_by = $3, reviewed_at = now(),
                      review_reason = 'Approved as proposed.'
               WHERE subject = $1 AND object = $2 AND status = 'proposed'
                 AND NOT EXISTS (SELECT 1 FROM broader_proposals r WHERE r.subject = $2 AND r.object = $1
                                 AND r.status = 'approved')""",
            p["subject"],
            p["object"],
            AUTO,
        )
        if changed.endswith(" 1"):
            approved += 1
            continue
        await app.pool.execute(
            """UPDATE broader_proposals SET status = 'rejected', reviewed_by = $3, reviewed_at = now(),
                      review_reason = 'The opposite link counts already.'
               WHERE subject = $1 AND object = $2 AND status = 'proposed'""",
            p["subject"],
            p["object"],
            AUTO,
        )
        rejected += 1
    log.info("broader: %d approved as proposed, %d rejected", approved, rejected)
    return {"approved": approved, "rejected": rejected}


async def run(app, limit: int = 40, *, auto: bool = True) -> dict:
    """Proposals for at most `limit` gaps, then every proposal still waiting approved (`auto`) or reviewed."""
    return {**await propose(app, limit), **await (approve_waiting(app) if auto else review(app))}
