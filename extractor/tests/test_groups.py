"""Tools the ontology doesn't know and groups of alike skills (orchestrator/groups.py, migration 0020), on the local IT
vocabulary the test database imports (data/ontology/it_skills.json: Firebase in two groups, backend-as-a-service and
web hosting and deployment, with Supabase in the first and Vercel in the second)."""

from __future__ import annotations

import json
from pathlib import Path

from retrieval import skills

from core.llm.base import LLMResult
from orchestrator import groups
from orchestrator.ontology import import_custom
from tests.test_retrieval import add_student, profile, unit

BAAS, HOST = "custom:group:backend-as-a-service", "custom:group:web-hosting-deployment"
FLY = "custom:tool:fly-io"


async def uses(app, student: str, names: dict[str, str | None]) -> None:
    """A student whose CV lists `names` (name → the concept it links to, or None: linked to nothing)."""
    job = await add_student(app, student, profile(student.title() + " Person", skills=list(names)), unit(1))
    for name, uri in names.items():
        await app.pool.execute(
            """INSERT INTO profile_skills(job_id, name, kind, concept_uri, link_status, link_method,
                                  explicit, confidence) VALUES($1, $2, 'technology', $3, $4, 'test', true, 1)""",
            job,
            name,
            uri,
            "resolved" if uri else "unresolved",
        )


def answer(value) -> LLMResult:
    return LLMResult(value=value, input_tokens=1, output_tokens=1, model="fake-llm", duration_ms=1)


class GroupsLLM:
    """Fly.io is a new tool and hosts web apps; React gets a new group, front-end frameworks, which Angular joins; Docker
    gets "container tools", which the reviewer finds too broad; "deploying apps" is not a tool."""

    model = "fake-llm"
    context_tokens = 16384

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        self.asked.append(f"{schema.__name__}: {user}")
        if schema is groups.ToolAnswer:
            if "fly.io" in user.splitlines()[0].lower():
                return answer(
                    groups.ToolAnswer(
                        reason="A hosting platform.",
                        verdict="new_tool",
                        label_en="Fly.io",
                        label_fr="Fly.io",
                        aliases=["Fly"],
                        description="Platform for deploying and running applications close to users.",
                    )
                )
            return answer(groups.ToolAnswer(reason="An activity, not a tool.", verdict="not_a_tool"))
        if schema is groups.ToolReview:
            return answer(groups.ToolReview(reason="A real platform.", approve=True))
        if schema is groups.GroupAnswer:
            skill, listed = user.split("Groups:\n")
            options = listed.splitlines()

            def number(text: str) -> int:
                return next(i for i, line in enumerate(options, 1) if text in line)

            if "Fly.io" in skill:
                return answer(
                    groups.GroupAnswer(
                        joins=[
                            groups.GroupJoin(number=number("web hosting"), reason="Hosts web apps.", alike=True),
                            groups.GroupJoin(
                                number=number("backend-as-a-service"), reason="Not a backend.", alike=False
                            ),
                        ]
                    )
                )
            if "Angular" in skill and "front-end frameworks" in listed:
                return answer(
                    groups.GroupAnswer(
                        joins=[
                            groups.GroupJoin(
                                number=number("front-end frameworks"), reason="Builds web UIs.", alike=True
                            )
                        ]
                    )
                )
            new = {
                "React": (
                    "front-end frameworks",
                    "frameworks front-end",
                    "Libraries for building web user interfaces.",
                ),
                "Docker": ("container tools", "outils de conteneurs", "Anything to do with containers."),
            }
            for name, (en, fr, what) in new.items():
                if name in skill:
                    return answer(
                        groups.GroupAnswer(
                            new_group=groups.NewGroup(
                                reason="They do the same job.",
                                label_en=en,
                                label_fr=fr,
                                description=what,
                                examples=["X", "Y"],
                            )
                        )
                    )
            return answer(groups.GroupAnswer())
        if schema is groups.GroupVerdict:
            verdict = "too_broad" if "container tools" in user.splitlines()[0] else "keep"
            return answer(groups.GroupVerdict(reason="Judged.", verdict=verdict))
        if schema is groups.MemberVerdict:
            return answer(groups.MemberVerdict(reason="Does the same job.", verdict="member"))
        raise AssertionError(schema)


async def test_the_vocabulary_groups_alike_platforms_whatever_the_order(app, tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "CHECK_S", 0)
    edges = {
        (r["subject"], r["object"])
        for r in await app.pool.fetch(
            "SELECT subject, object FROM concept_relations WHERE object LIKE 'custom:group:%'"
        )
    }
    assert {
        ("custom:it:firebase", BAAS),
        ("custom:it:firebase", HOST),
        ("custom:it:supabase", BAAS),
        ("custom:it:vercel", HOST),
    } <= edges
    supabase, vercel = await skills.link(app.pool, ["Supabase", "Vercel"])
    # Supabase and Firebase are both backend-as-a-service: near. Vercel only shares Firebase's other group: not near.
    assert skills.near([{"name": "Firebase", "concept_uri": "custom:it:firebase"}], supabase)
    assert not skills.near([{"name": "Vercel", "concept_uri": "custom:it:vercel"}], supabase)
    assert skills.near([{"name": "Netlify", "concept_uri": "custom:it:netlify"}], vercel)
    (baas,) = await skills.link(app.pool, ["BaaS"])  # a member has the group
    assert skills.has([{"name": "Supabase", "concept_uri": "custom:it:supabase"}], baas)

    # A child listed before its parent still gets its link.
    path = tmp_path / "local.json"
    path.write_text(
        json.dumps(
            {
                "concepts": [
                    {
                        "uri": "custom:it:child",
                        "kind": "Skill",
                        "labels": {"en": "Child"},
                        "broader": ["custom:group:parent"],
                    },
                    {"uri": "custom:group:parent", "kind": "Knowledge", "labels": {"en": "Parents"}},
                ]
            }
        ),
        encoding="utf-8",
    )
    await import_custom(app.pool, Path(path))
    assert await app.pool.fetchval("""SELECT 1 FROM concept_relations WHERE subject = 'custom:it:child'
                                      AND predicate = 'BROADER' AND object = 'custom:group:parent'""")


async def test_new_tools_and_groups_are_proposed_reviewed_and_count(app, monkeypatch):
    monkeypatch.setattr(skills, "CHECK_S", 0)
    await uses(
        app, "ana", {"Fly.io": None, "deploying apps": None, "React": "custom:it:react", "Docker": "custom:it:docker"}
    )
    await uses(
        app,
        "ben",
        {
            "fly.io": None,
            "deploying apps": None,
            "React": "custom:it:react",
            "Angular": "custom:it:angular",
            "Firebase": "custom:it:firebase",
            "Solo tool": None,
        },
    )
    app.llm = GroupsLLM()
    result = await groups.run(app, limit=20, auto=False)
    assert result == {
        "tools_asked": 2,
        "tools_proposed": 1,
        "tools_approved": 1,
        "tools_rejected": 0,
        "groups_asked": 4,
        "groups_made": 2,
        "members_proposed": 4,
        "groups_kept": 1,
        "groups_rejected": 1,
        "members_approved": 3,
        "members_rejected": 0,
    }
    # Fly.io (two students) and "deploying apps" were asked; "Solo tool" (one student) was not. Firebase, already in
    # two groups, wasn't asked about groups.
    asked = "\n".join(app.llm.asked)
    assert "Solo tool" not in asked and "The skill:\nFirebase" not in asked
    assert set(await app.pool.fetchval("SELECT array_agg(outcome ORDER BY key) FROM tools_asked")) == {
        "new_tool",
        "not_a_tool",
    }

    # The approved tool is a concept, named as students wrote it: a CV's unlinked "fly.io" has it.
    tool = await app.pool.fetchrow("SELECT status, written, reviewed_by FROM tool_proposals WHERE uri = $1", FLY)
    assert tool["status"] == "approved" and tool["reviewed_by"] == "model:fake-llm"
    (fly,) = await skills.link(app.pool, ["Fly"])
    assert fly.concepts == {FLY} and skills.has([{"name": "fly.io"}], fly)
    # It joined web hosting (not backend-as-a-service): near Vercel.
    (vercel,) = await skills.link(app.pool, ["Vercel"])
    assert skills.near([{"name": "Fly.io", "concept_uri": FLY}], vercel)

    # React made "front-end frameworks", kept, and Angular joined it in the same run: near each other.
    front = "custom:group:front-end-frameworks"
    assert await app.pool.fetchval("SELECT status FROM skill_groups WHERE uri = $1", front) == "approved"
    (react,) = await skills.link(app.pool, ["React"])
    assert skills.near([{"name": "Angular", "concept_uri": "custom:it:angular"}], react)
    # Docker's "container tools" was too broad: its membership never counts, nor is it reviewed.
    boxes = await app.pool.fetchrow(
        "SELECT status, review_reason FROM skill_groups WHERE uri = 'custom:group:container-tools'"
    )
    assert boxes["status"] == "rejected" and boxes["review_reason"].startswith("too_broad.")
    assert await app.pool.fetchval("SELECT status FROM group_members WHERE subject = 'custom:it:docker'") == "proposed"
    assert not await app.pool.fetchval(
        "SELECT 1 FROM skill_hierarchy WHERE subject = 'custom:it:docker' " "AND object LIKE 'custom:group:%'"
    )

    # A second run asks nobody again.
    again = await groups.run(app, limit=20, auto=False)
    assert again["tools_asked"] == 0 and again["groups_asked"] == 0

    # An admin's decisions are final and count at once: Angular out of the group, Fly.io withdrawn.
    await app.pool.execute("""UPDATE group_members SET status = 'rejected', reviewed_by = 'admin@example.com',
                              reviewed_at = now() WHERE subject = 'custom:it:angular'""")
    await app.pool.execute(
        """UPDATE tool_proposals SET status = 'rejected', reviewed_by = 'admin@example.com',
                              reviewed_at = now() WHERE uri = $1""",
        FLY,
    )
    await groups.review_groups(app)
    assert (
        await app.pool.fetchval("SELECT reviewed_by FROM group_members WHERE subject = 'custom:it:angular'")
        == "admin@example.com"
    )
    (react, fly) = await skills.link(app.pool, ["React", "Fly"])
    assert not skills.near([{"name": "Angular", "concept_uri": "custom:it:angular"}], react)
    assert fly.concepts == frozenset() and not skills.has([{"name": "fly.io"}], fly)


async def test_auto_approval_needs_no_second_call(app, monkeypatch):
    monkeypatch.setattr(skills, "CHECK_S", 0)
    await uses(app, "ana", {"Fly.io": None, "Docker": "custom:it:docker"})
    await uses(app, "ben", {"fly.io": None, "Docker": "custom:it:docker"})
    app.llm = GroupsLLM()
    result = await groups.run(app, limit=20)
    assert result["tools_approved"] == 1 and result["groups_kept"] == 1 and result["members_approved"] == 2
    assert not any(a.startswith(("ToolReview", "GroupVerdict", "MemberVerdict")) for a in app.llm.asked)
    assert await app.pool.fetchval("SELECT reviewed_by FROM tool_proposals WHERE uri = $1", FLY) == "auto"
    # Even "container tools", which the reviewer would have found too broad: an admin rejects it if it's wrong.
    assert await app.pool.fetchval(
        "SELECT 1 FROM skill_hierarchy WHERE subject = 'custom:it:docker' "
        "AND object = 'custom:group:container-tools'"
    )
