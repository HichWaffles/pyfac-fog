"""Tools the ontology doesn't know, and groups of alike skills, proposed by a model and reviewed by another
(migration 0020). The companion of orchestrator/broader.py, which says what a skill is a kind of; this says what it can
stand in for.

ESCO and the local IT vocabulary miss two things recruiting needs:

- **Tools.** "Vercel" links to nothing, so a search for it finds students only by the exact name, and nothing can be
  near it. The names students (and offers) write that link to nothing, used at least MIN_USES times and not asked
  about before, most used first: the model sees each with its spellings, its counts and the ontology's nearest
  concepts, and answers whether it is a new named technology (then its English and French names, other spellings and
  one sentence of what it is), one the ontology knows under another name, or not a tool at all (an activity, a generic
  word, a typo). Code keeps a new tool only if its name links to nothing either, adds every spelling students used to
  its names, and stores it as proposed. `review_tools`: a second, independent call approves or rejects each one.
  Approval adds a custom:tool:… concept and its names to the ontology (the migration's trigger, so an admin's
  approval on the Skill links page does the same), and a CV skill of that name then matches it by name
  (retrieval/skills.py), with no CV read again.

- **Groups of alike skills.** Skills that do the same job, so one can stand in for another: Firebase, Supabase and
  Appwrite are backend-as-a-service platforms; Vercel and Netlify host and deploy web apps. A group is a local concept
  (custom:group:…) and its members are its children, so matching makes them near each other with no code of its own
  (skills under the same specific parent are near). Not "similar to" links between pairs: a skill can be in two
  groups (Firebase hosts web apps too) without its two sets of peers being near each other. The IT skills students or
  offers use, and approved tools, not yet in a group nor asked about before: the model sees the skill and the
  CANDIDATES nearest groups (by the ontology's vectors), each with some members, and picks the groups it belongs to
  (at most two; for each a reason, then whether it holds), or, when none fits, proposes one new group (its names and
  what its members do). Code bounds the picks, makes a new group's concept at once (so the next skill of the run can
  join it, and its vector can rank it) and stores group and membership as proposed. `review_groups`, a second call:
  each new group first (kept, too broad, a duplicate of an existing group, whose members then join that one instead,
  or not a group at all), then each membership of a group that counts. A member counts in matching once both are
  approved (skill_hierarchy); an admin may overrule either on the Skill links page, and the model never touches a
  decision an admin made.

With SKILL_LINKS_AUTO_APPROVE on (the default since 2026-10-26) there is no second call: `approve_tools` and
`approve_groups` approve every proposal as it is made (reviewed_by 'auto'), and an admin rejects the wrong ones.

`run`: tools, their review, the new concepts embedded, then groups and their review. The model decides; code only
bounds what it may pick and records it (README: the model extracts, code validates).
"""

from __future__ import annotations

import logging
import re
from hashlib import sha256
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

from core import prompts
from core.evidence import normalize_label
from orchestrator import ontology
from orchestrator.broader import AUTO, FIELD_GROUPS

log = logging.getLogger(__name__)

MIN_USES = 2  # a name written by fewer students and offers is not worth a concept yet
NEIGHBOURS = 5  # the ontology's nearest concepts shown with a name the model is asked about
CANDIDATES = 12  # groups shown to the model for one skill
MEMBERS_SHOWN = 6
SKILL_KINDS = ("Skill", "Knowledge")
GROUP_PREFIX = "custom:group:"
TOOL_PREFIX = "custom:tool:"


# ── the model's answers ────────────────────────────────────────────────


class ToolAnswer(BaseModel):
    reason: str = Field(..., min_length=5, max_length=200, description="One short sentence, before the verdict")
    verdict: Literal["new_tool", "known", "not_a_tool"]
    known_number: int | None = Field(None, description="With `known`: the number of the concept it already is")
    label_en: str = Field("", max_length=60, description="With `new_tool`: its usual name")
    label_fr: str = Field("", max_length=60, description="With `new_tool`: its name in French, usually the same")
    aliases: list[str] = Field(default_factory=list, max_length=5, description="Other common spellings")
    description: str = Field("", max_length=200, description="With `new_tool`: one neutral sentence of what it is")


class ToolReview(BaseModel):
    reason: str = Field(..., min_length=5, max_length=200, description="One short sentence, before the decision")
    approve: bool


class GroupJoin(BaseModel):
    number: int = Field(..., ge=1, description="The group's number in the list")
    reason: str = Field(..., min_length=5, max_length=200, description="Why the skill does or doesn't do the same job")
    alike: bool = Field(..., description="True only if the skill could stand in for the group's members")


class NewGroup(BaseModel):
    reason: str = Field(..., min_length=5, max_length=200, description="Why these skills are alike")
    label_en: str = Field(..., min_length=3, max_length=60, description="Plural and specific: 'relational databases'")
    label_fr: str = Field(..., min_length=3, max_length=80)
    description: str = Field(..., min_length=10, max_length=200, description="One sentence: what its members do")
    examples: list[str] = Field(default_factory=list, max_length=4, description="Two or three other members")


class GroupAnswer(BaseModel):
    joins: list[GroupJoin] = Field(
        default_factory=list,
        max_length=4,
        description="The groups considered; usually none or one holds, never more than two",
    )
    new_group: NewGroup | None = Field(None, description="Only when no listed group fits")


class GroupVerdict(BaseModel):
    reason: str = Field(..., min_length=5, max_length=200, description="One short sentence, before the verdict")
    verdict: Literal["keep", "too_broad", "duplicate", "not_a_group"]
    duplicate_of: int | None = Field(None, description="With `duplicate`: the existing group's number")


class MemberVerdict(BaseModel):
    reason: str = Field(..., min_length=5, max_length=200, description="One short sentence, before the verdict")
    verdict: Literal["member", "not_member"]


def slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalize_label(label)).strip("-")[:60]


# ── tools ──────────────────────────────────────────────────────────────


async def unlinked(conn, limit: int) -> list[dict]:
    """Names students and offers write that link to nothing, used at least MIN_USES times, not asked about before and
    still unknown to the ontology by any of its labels: most used first. Each with how it was written."""
    names: dict[str, dict] = {}
    rows = [
        *await conn.fetch("""SELECT name, array_agg(DISTINCT job_id::text) AS who FROM profile_skills
                                 WHERE concept_uri IS NULL AND kind = 'technology' GROUP BY name"""),
        *await conn.fetch("""SELECT r->>'skill' AS name, array_agg(DISTINCT 'offer:' || o.id::text) AS who
                                 FROM offers o, jsonb_array_elements(o.data->'requirements') r
                                 WHERE r->>'concept_uri' IS NULL AND coalesce(r->>'skill', '') <> '' GROUP BY 1"""),
    ]
    for r in rows:
        key = normalize_label(r["name"])
        if not key:
            continue
        e = names.setdefault(key, {"key": key, "written": [], "who": set()})
        if r["name"] not in e["written"]:
            e["written"].append(r["name"])
        e["who"] |= set(r["who"])
    asked = {
        r["key"]
        for r in await conn.fetch(
            """SELECT key FROM tools_asked WHERE key = ANY($1::text[])
           UNION SELECT key FROM tool_proposals WHERE key = ANY($1::text[])""",
            list(names),
        )
    }
    todo = [e for k, e in names.items() if len(e["who"]) >= MIN_USES and k not in asked]
    known = await ontology.exact_lookup(conn, [e["key"] for e in todo])
    todo = [e for e in todo if known[e["key"]].status == "unresolved"]
    todo.sort(key=lambda e: (-len(e["who"]), e["key"]))
    return [
        {
            "key": e["key"],
            "written": e["written"][:5],
            "uses": len(e["who"]),
            "students": sum(1 for w in e["who"] if not w.startswith("offer:")),
        }
        for e in todo[:limit]
    ]


async def neighbours(app, conn, name: str) -> list[dict]:
    """The ontology's nearest concepts to a name, by its vectors (none without an embedder)."""
    if app.embedder is None:
        return []
    try:
        (vec,) = await app.embedder.embed([ontology.query_text(app.embedder.model_id, name)])
    except Exception:
        log.exception("tools: no vector for %s", name)
        return []
    (found,) = await ontology.retrieve(conn, [vec], app.embedder.model_id, NEIGHBOURS)
    return found


def tool_labels(answer: ToolAnswer, written: list[str]) -> list[dict]:
    """What approval adds: its English and French names, then its other spellings and every one students used."""
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()

    def add(language: str, label: str, label_type: str) -> None:
        label = label.strip()[:60]
        key = (language, label_type, normalize_label(label))
        if label and key[2] and key not in seen:
            seen.add(key)
            out.append({"language": language, "label": label, "label_type": label_type, "normalized": key[2]})

    add("en", answer.label_en, "preferred")
    add("fr", answer.label_fr or answer.label_en, "preferred")
    preferred = normalize_label(answer.label_en)
    for alias in [*answer.aliases, *written]:
        if normalize_label(alias) != preferred:
            add("en", alias, "alternative")
    return out


async def propose_tools(app, limit: int = 40) -> dict:
    """One run over at most `limit` unlinked names (module docstring)."""
    if app.llm is None:
        return {"tools_asked": 0, "tools_proposed": 0, "error": "no model"}
    system = prompts.system_prompt("tools", with_skills=False)
    asked = proposed = 0
    async with app.pool.acquire() as conn:
        todo = await unlinked(conn, limit)
    for name in todo:
        async with app.pool.acquire() as conn:
            near = await neighbours(app, conn, name["written"][0])
        lines = [f"{i}. {n['document']}" for i, n in enumerate(near, 1)]
        user = (
            f"The name: {name['written'][0]}\nSpellings seen: {', '.join(name['written'])}\n"
            f"Used by {name['students']} students and {name['uses'] - name['students']} job offers.\n\n"
            "Nearest concepts in the taxonomy:\n" + ("\n".join(lines) or "(none)")
        )
        try:
            answer = (
                await app.llm.structured(system=system, user=user, schema=ToolAnswer, max_output_tokens=400)
            ).value
        except Exception:  # one name's failure never stops the run
            log.exception("tools: no answer for %s", name["key"])
            continue
        outcome = answer.verdict
        uri = TOOL_PREFIX + slug(answer.label_en) if answer.label_en else None
        async with app.pool.acquire() as conn, conn.transaction():
            if outcome == "new_tool":
                taken = (
                    not uri
                    or uri == TOOL_PREFIX
                    or await conn.fetchval(
                        "SELECT 1 FROM concepts WHERE uri = $1 UNION SELECT 1 FROM tool_proposals WHERE uri = $1", uri
                    )
                )
                # The name the model gives may be one the ontology knows ("PostgreSQL" for "postgress"): not new.
                if not taken:
                    hit = await ontology.exact_lookup(conn, [normalize_label(answer.label_en)])
                    taken = next(iter(hit.values())).status != "unresolved"
                if taken or not answer.description:
                    outcome = "known"
                else:
                    await conn.execute(
                        """INSERT INTO tool_proposals(key, uri, label, labels, description, written, uses, reason, model)
                           VALUES($1, $2, $3, $4, $5, $6, $7, $8, $9)""",
                        name["key"],
                        uri,
                        answer.label_en.strip(),
                        tool_labels(answer, name["written"]),
                        answer.description.strip(),
                        name["written"],
                        name["uses"],
                        answer.reason,
                        app.llm.model,
                    )
                    proposed += 1
            await conn.execute(
                """INSERT INTO tools_asked(key, model, outcome) VALUES($1, $2, $3)
                                  ON CONFLICT (key) DO UPDATE SET model = $2, outcome = $3, asked_at = now()""",
                name["key"],
                app.llm.model,
                outcome,
            )
        asked += 1
    log.info("tools: %d names asked, %d tools proposed", asked, proposed)
    return {"tools_asked": asked, "tools_proposed": proposed}


async def review_tools(app, limit: int = 100) -> dict:
    """The reviewer's verdict on each proposed tool. Approval adds it to the ontology (the migration's trigger)."""
    if app.llm is None:
        return {"tools_approved": 0, "tools_rejected": 0, "error": "no model"}
    system = prompts.system_prompt("tools_review", with_skills=False)
    approved = rejected = 0
    todo = await app.pool.fetch(
        "SELECT * FROM tool_proposals WHERE status = 'proposed' ORDER BY proposed_at LIMIT $1", limit
    )
    for t in todo:
        names = [x["label"] for x in t["labels"] if x["label_type"] == "alternative"]
        user = (
            f"Proposed name: {t['label']}\nOther spellings: {', '.join(names) or '(none)'}\n"
            f"Description: {t['description']}\nAs students and offers wrote it: {', '.join(t['written'])}\n"
            f"Used by {t['uses']} students and offers."
        )
        try:
            verdict = (
                await app.llm.structured(system=system, user=user, schema=ToolReview, max_output_tokens=300)
            ).value
        except Exception:  # one tool's failure never stops the review
            log.exception("tools review: no verdict for %s", t["key"])
            continue
        status = "approved" if verdict.approve else "rejected"
        await app.pool.execute(
            """UPDATE tool_proposals SET status = $2, reviewed_by = $3, reviewed_at = now(), review_reason = $4
               WHERE key = $1 AND status = 'proposed'""",
            t["key"],
            status,
            f"model:{app.llm.model}",
            verdict.reason[:400],
        )
        approved += status == "approved"
        rejected += status == "rejected"
    log.info("tools review: %d approved, %d rejected", approved, rejected)
    return {"tools_approved": approved, "tools_rejected": rejected}


# ── groups ─────────────────────────────────────────────────────────────


async def ungrouped(conn, limit: int) -> list[dict]:
    """IT skills students or offers use (ESCO's ICT branch, the local IT vocabulary) and approved tools, in no group
    that counts and not asked about yet: most used first."""
    return [
        dict(r)
        for r in await conn.fetch(
            """WITH used AS (
             SELECT concept_uri, count(DISTINCT job_id) AS uses FROM profile_skills WHERE concept_uri IS NOT NULL
             GROUP BY 1
             UNION ALL
             SELECT r->>'concept_uri', count(*) FROM offers, jsonb_array_elements(data->'requirements') r
             WHERE r->>'concept_uri' IS NOT NULL GROUP BY 1
             UNION ALL
             SELECT uri, uses FROM tool_proposals WHERE status = 'approved'),
           it AS (
             WITH RECURSIVE up(uri, top, depth) AS (
               SELECT DISTINCT concept_uri, concept_uri, 0 FROM used
               UNION SELECT r.object, up.top, up.depth + 1 FROM concept_relations r JOIN up ON r.subject = up.uri
               WHERE r.predicate = 'BROADER' AND up.depth < 8)
             SELECT DISTINCT top FROM up
             WHERE uri LIKE 'http://data.europa.eu/esco/isced-f/06%' OR uri LIKE 'custom:it:%' OR uri LIKE $4)
           SELECT u.concept_uri AS uri, sum(u.uses)::int AS uses,
                  (SELECT label FROM concept_labels WHERE concept_uri = u.concept_uri AND label_type = 'preferred'
                   ORDER BY language <> 'en' LIMIT 1) AS label
           FROM used u JOIN concepts c ON c.uri = u.concept_uri
           WHERE c.kind = ANY($1::text[]) AND u.concept_uri IN (SELECT top FROM it) AND u.concept_uri NOT LIKE $2
             AND NOT EXISTS (SELECT 1 FROM groups_asked a WHERE a.concept_uri = u.concept_uri)
             AND NOT EXISTS (SELECT 1 FROM skill_hierarchy h WHERE h.subject = u.concept_uri AND h.object LIKE $2)
           GROUP BY u.concept_uri ORDER BY sum(u.uses) DESC, u.concept_uri LIMIT $3""",
            list(SKILL_KINDS),
            GROUP_PREFIX + "%",
            limit,
            TOOL_PREFIX + "%",
        )
    ]


async def members(conn, groups: list[str]) -> dict[str, list[str]]:
    """Some members of each group (those that count, then those proposed), by their English names."""
    rows = await conn.fetch(
        """SELECT m.object AS grp, (SELECT label FROM concept_labels WHERE concept_uri = m.subject
                  AND label_type = 'preferred' ORDER BY language <> 'en' LIMIT 1) AS label
           FROM (SELECT subject, object, 0 AS rank FROM skill_hierarchy WHERE object = ANY($1::text[])
                 UNION SELECT subject, group_uri, 1 FROM group_members
                 WHERE group_uri = ANY($1::text[]) AND status = 'proposed') m
           ORDER BY m.rank, 2""",
        groups,
    )
    out: dict[str, list[str]] = {}
    for r in rows:
        if r["label"] and len(out.setdefault(r["grp"], [])) < MEMBERS_SHOWN and r["label"] not in out[r["grp"]]:
            out[r["grp"]].append(r["label"])
    return out


async def group_options(conn, uri: str | None, model: str | None, vec=None, *, limit: int = CANDIDATES) -> list[dict]:
    """The groups that count or wait for review (not rejected), nearest to `uri`'s vector (or `vec`) first, without
    the groups `uri` is in or proposed for already. Each with its name, description and some members."""
    rows = await conn.fetch(
        """SELECT c.uri, c.description->>'en' AS description,
                  (SELECT label FROM concept_labels WHERE concept_uri = c.uri AND label_type = 'preferred'
                   ORDER BY language <> 'en' LIMIT 1) AS label,
                  e.vec <=> coalesce($4, (SELECT vec FROM concept_embeddings WHERE concept_uri = $1 AND model = $2))
                    AS distance
           FROM concepts c LEFT JOIN concept_embeddings e ON e.concept_uri = c.uri AND e.model = $2
           WHERE c.uri LIKE $3
             AND NOT EXISTS (SELECT 1 FROM skill_groups g WHERE g.uri = c.uri AND g.status = 'rejected')
             AND NOT EXISTS (SELECT 1 FROM skill_hierarchy h WHERE h.subject = $1 AND h.object = c.uri)
             AND NOT EXISTS (SELECT 1 FROM group_members m WHERE m.subject = $1 AND m.group_uri = c.uri)
             AND c.uri IS DISTINCT FROM $1
           ORDER BY distance NULLS LAST, label LIMIT $5""",
        uri,
        model,
        GROUP_PREFIX + "%",
        None if vec is None else np.array(vec, dtype=np.float32),
        limit,
    )
    shown = await members(conn, [r["uri"] for r in rows])
    return [{**dict(r), "members": shown.get(r["uri"], [])} for r in rows]


def group_line(i: int, g: dict) -> str:
    return f"{i}. {g['label'] or g['uri']}: {g['description'] or ''}" + (
        f" Members: {', '.join(g['members'])}." if g["members"] else ""
    )


async def make_group(app, conn, new: NewGroup, subject: str) -> str:
    """A proposed group's concept, made at once (module docstring): its names, what its members do, and the parents
    `subject` has (ESCO's catch-all groups, typically), so that a group of cloud services stays under cloud technologies.
    Embedded when an embedder is there, so later skills rank it."""
    uri = GROUP_PREFIX + slug(new.label_en)
    description = new.description.strip()
    await conn.execute(
        """INSERT INTO concepts(uri, namespace, kind, description) VALUES($1, 'custom', 'Knowledge', $2)""",
        uri,
        {"en": description},
    )
    await conn.executemany(
        """INSERT INTO concept_labels(concept_uri, language, label, label_type, normalized, source_id)
           VALUES($1, $2, $3, 'preferred', $4, 'model:groups') ON CONFLICT DO NOTHING""",
        [
            (uri, lang, label.strip(), normalize_label(label))
            for lang, label in (("en", new.label_en), ("fr", new.label_fr))
        ],
    )
    await conn.execute(
        """INSERT INTO concept_relations(subject, predicate, object)
           SELECT $1, 'BROADER', object FROM concept_relations WHERE subject = $2 AND predicate = 'BROADER'
             AND object NOT LIKE $3 AND object NOT LIKE $4 LIMIT 2
           ON CONFLICT DO NOTHING""",
        uri,
        subject,
        GROUP_PREFIX + "%",
        FIELD_GROUPS,
    )
    reason = new.reason + (f" Examples: {', '.join(new.examples)}." if new.examples else "")
    await conn.execute(
        "INSERT INTO skill_groups(uri, reason, model) VALUES($1, $2, $3)", uri, reason[:400], app.llm.model
    )
    if app.embedder is not None:
        document = f"{new.label_en.strip()} / {new.label_fr.strip()}\nAliases: \n{description}"
        try:
            (vec,) = await app.embedder.embed([document])
            await conn.execute(
                """INSERT INTO concept_embeddings(concept_uri, model, doc_sha256, document, vec)
                                  VALUES($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING""",
                uri,
                app.embedder.model_id,
                sha256((ontology.DOCUMENT_VERSION + document).encode()).hexdigest(),
                document,
                np.array(vec, dtype=np.float32),
            )
        except Exception:  # embedded by the next index build instead
            log.exception("groups: no vector for %s", uri)
    return uri


async def propose_groups(app, limit: int = 40) -> dict:
    """One run over at most `limit` skills in no group (module docstring)."""
    if app.llm is None:
        return {"groups_asked": 0, "groups_made": 0, "members_proposed": 0, "error": "no model"}
    model = app.embedder.model_id if app.embedder is not None else None
    system = prompts.system_prompt("groups", with_skills=False)
    asked = made = proposed = 0
    async with app.pool.acquire() as conn:
        todo = await ungrouped(conn, limit)
    for skill in todo:
        async with app.pool.acquire() as conn:
            options = await group_options(conn, skill["uri"], model)
            document = (
                await conn.fetchval(
                    "SELECT document FROM concept_embeddings WHERE concept_uri = $1 AND model = $2", skill["uri"], model
                )
                if model
                else None
            )
            if not document:
                desc = await conn.fetchval("SELECT description->>'en' FROM concepts WHERE uri = $1", skill["uri"])
                document = "\n".join(x for x in (skill["label"], desc) if x)
        user = f"The skill:\n{document or skill['uri']}\n\nGroups:\n" + (
            "\n".join(group_line(i, g) for i, g in enumerate(options, 1)) or "(none yet)"
        )
        try:
            answer = (
                await app.llm.structured(system=system, user=user, schema=GroupAnswer, max_output_tokens=600)
            ).value
        except Exception:  # one skill's failure never stops the run
            log.exception("groups: no answer for %s", skill["uri"])
            continue
        held = [j for j in answer.joins if j.alike and 1 <= j.number <= len(options)][:2]
        kept = {options[j.number - 1]["uri"]: j.reason for j in held}
        async with app.pool.acquire() as conn, conn.transaction():
            new = answer.new_group
            if new is not None and len(kept) < 2 and slug(new.label_en):
                uri = GROUP_PREFIX + slug(new.label_en)
                exists = await conn.fetchrow(
                    "SELECT c.uri, g.status FROM concepts c LEFT JOIN skill_groups g ON g.uri = c.uri WHERE c.uri = $1",
                    uri,
                )
                if exists is None:
                    uri = await make_group(app, conn, new, skill["uri"])
                    made += 1
                if exists is None or exists["status"] != "rejected":  # the same name again: joining it
                    kept.setdefault(uri, new.reason)
            for group_uri, reason in kept.items():
                await conn.execute(
                    """INSERT INTO group_members(subject, group_uri, reason, model) VALUES($1, $2, $3, $4)
                                      ON CONFLICT DO NOTHING""",
                    skill["uri"],
                    group_uri,
                    reason,
                    app.llm.model,
                )
            await conn.execute(
                """INSERT INTO groups_asked(concept_uri, model, proposed) VALUES($1, $2, $3)
                                  ON CONFLICT (concept_uri) DO UPDATE SET model = $2, proposed = $3, asked_at = now()""",
                skill["uri"],
                app.llm.model,
                len(kept),
            )
        asked += 1
        proposed += len(kept)
    log.info("groups: %d skills asked, %d groups made, %d memberships proposed", asked, made, proposed)
    return {"groups_asked": asked, "groups_made": made, "members_proposed": proposed}


async def review_groups(app, limit: int = 100) -> dict:
    """The reviewer's verdicts: new groups first, then memberships of groups that count (module docstring)."""
    if app.llm is None:
        return {
            "groups_kept": 0,
            "groups_rejected": 0,
            "members_approved": 0,
            "members_rejected": 0,
            "error": "no model",
        }
    system = prompts.system_prompt("groups_review", with_skills=False)
    model = app.embedder.model_id if app.embedder is not None else None
    by = f"model:{app.llm.model}"
    out = {"groups_kept": 0, "groups_rejected": 0, "members_approved": 0, "members_rejected": 0}
    for g in await app.pool.fetch(
        "SELECT * FROM admin_skill_groups WHERE status = 'proposed' ORDER BY proposed_at LIMIT $1", limit
    ):
        async with app.pool.acquire() as conn:
            others = await group_options(conn, g["uri"], model, limit=6)
            others = [o for o in others if o["uri"] != g["uri"]]
            first = await conn.fetchval(
                """SELECT (SELECT label FROM concept_labels WHERE concept_uri = m.subject
                                                   AND label_type = 'preferred' ORDER BY language <> 'en' LIMIT 1)
                                           FROM group_members m WHERE m.group_uri = $1 ORDER BY m.proposed_at LIMIT 1""",
                g["uri"],
            )
        user = (
            f"A new group: {g['label']}\nDescription: {g['description']}\nProposed for: {first or '?'}\n"
            f"Why: {g['reason']}\n\nExisting groups:\n"
            + ("\n".join(group_line(i, o) for i, o in enumerate(others, 1)) or "(none)")
        )
        try:
            verdict = (
                await app.llm.structured(system=system, user=user, schema=GroupVerdict, max_output_tokens=300)
            ).value
        except Exception:  # one group's failure never stops the review
            log.exception("groups review: no verdict for %s", g["uri"])
            continue
        status = "approved" if verdict.verdict == "keep" else "rejected"
        reason = f"{verdict.verdict}. {verdict.reason}"
        twin = (
            others[verdict.duplicate_of - 1]["uri"]
            if verdict.verdict == "duplicate" and verdict.duplicate_of and 1 <= verdict.duplicate_of <= len(others)
            else None
        )
        async with app.pool.acquire() as conn, conn.transaction():
            changed = await conn.execute(
                """UPDATE skill_groups SET status = $2, reviewed_by = $3, reviewed_at = now(), review_reason = $4
                   WHERE uri = $1 AND status = 'proposed'""",
                g["uri"],
                status,
                by,
                reason[:400],
            )
            if twin and changed.endswith(" 1"):
                # A duplicate: its members are proposed for the group it duplicates instead, and reviewed below.
                await conn.execute(
                    """INSERT INTO group_members(subject, group_uri, reason, model)
                       SELECT subject, $2, reason, model FROM group_members WHERE group_uri = $1 AND status = 'proposed'
                         AND subject <> $2
                       ON CONFLICT DO NOTHING""",
                    g["uri"],
                    twin,
                )
        out["groups_kept" if status == "approved" else "groups_rejected"] += 1

    todo = await app.pool.fetch(
        """SELECT m.subject, m.group_uri, m.subject_label, m.group_label,
                  (SELECT document FROM concept_embeddings WHERE concept_uri = m.subject AND model = $2) AS doc,
                  (SELECT description->>'en' FROM concepts WHERE uri = m.group_uri) AS group_description
           FROM admin_group_members m WHERE m.status = 'proposed' AND m.group_status = 'approved'
           ORDER BY m.proposed_at LIMIT $1""",
        limit,
        model,
    )
    for m in todo:
        async with app.pool.acquire() as conn:
            peers = [
                x for x in (await members(conn, [m["group_uri"]])).get(m["group_uri"], []) if x != m["subject_label"]
            ]
        user = (
            f"A member: {m['doc'] or m['subject_label']}\n\nThe group: {m['group_label']}: {m['group_description']}\n"
            f"Its other members: {', '.join(peers) or '(none yet)'}"
        )
        try:
            verdict = (
                await app.llm.structured(system=system, user=user, schema=MemberVerdict, max_output_tokens=300)
            ).value
        except Exception:  # one membership's failure never stops the review
            log.exception("groups review: no verdict for %s in %s", m["subject"], m["group_uri"])
            continue
        status = "approved" if verdict.verdict == "member" else "rejected"
        await app.pool.execute(
            """UPDATE group_members SET status = $3, reviewed_by = $4, reviewed_at = now(), review_reason = $5
               WHERE subject = $1 AND group_uri = $2 AND status = 'proposed'""",
            m["subject"],
            m["group_uri"],
            status,
            by,
            verdict.reason[:400],
        )
        out["members_approved" if status == "approved" else "members_rejected"] += 1
    log.info("groups review: %s", out)
    return out


async def approve_tools(app) -> dict:
    """Every tool still proposed approved (SKILL_LINKS_AUTO_APPROVE): the trigger adds each to the ontology."""
    done = await app.pool.execute(
        """UPDATE tool_proposals SET status = 'approved', reviewed_by = $1, reviewed_at = now(),
                  review_reason = 'Approved as proposed.' WHERE status = 'proposed'""",
        AUTO,
    )
    return {"tools_approved": int(done.split()[-1]), "tools_rejected": 0}


async def approve_groups(app) -> dict:
    """Every group and membership still proposed approved (SKILL_LINKS_AUTO_APPROVE)."""
    out = {}
    for key, table in (("groups_kept", "skill_groups"), ("members_approved", "group_members")):
        done = await app.pool.execute(
            f"""UPDATE {table} SET status = 'approved', reviewed_by = $1, reviewed_at = now(),
                   review_reason = 'Approved as proposed.' WHERE status = 'proposed'""",
            AUTO,
        )
        out[key] = int(done.split()[-1])
    return {**out, "groups_rejected": 0, "members_rejected": 0}


async def run(app, limit: int = 40, *, auto: bool = True) -> dict:
    """New tools, approved (`auto`) or reviewed, the new concepts embedded, then groups, approved or reviewed."""
    result = {**await propose_tools(app, limit), **await (approve_tools(app) if auto else review_tools(app))}
    if app.embedder is not None and result.get("tools_approved"):
        try:
            await ontology.build_index(app.pool, app.embedder)
        except Exception:  # groups still run; the tools are embedded next time
            log.exception("groups: index build failed")
    return {**result, **await propose_groups(app, limit), **await (approve_groups(app) if auto else review_groups(app))}
