"""Implies links in matching (retrieval/skills.py) and the model's proposals (orchestrator/implies.py, migration 0022),
on a small made-up tree:

    ICT (ESCO's branch) ── programming ── JavaScript
                        └─ front-end frameworks ── React, Angular
    Next.js, Node.js (no parent)

React is built on JavaScript and Next.js on React: implies links, not "is a kind of".
"""

from __future__ import annotations

import numpy as np
from retrieval import explain, skills

from core.llm.base import LLMResult
from orchestrator import implies
from tests.test_retrieval import add_student, profile, unit

PROG, JS, FE, REACT, ANGULAR, NEXT, NODE = (
    f"test:{x}" for x in ("prog", "js", "fe", "react", "angular", "next", "node")
)
ICT = "http://data.europa.eu/esco/isced-f/06"
LABELS = {
    PROG: "computer programming",
    JS: "JavaScript",
    FE: "front-end frameworks",
    REACT: "React",
    ANGULAR: "Angular",
    NEXT: "Next.js",
    NODE: "Node.js",
}
DOCS = {
    REACT: "React: a JavaScript library for building user interfaces.",
    NEXT: "Next.js: a React framework for web apps.",
    NODE: "Node.js: a JavaScript runtime for servers.",
}


async def tree(app) -> None:
    async with app.pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO concepts(uri, namespace, kind) VALUES($1, 'esco', 'SkillGroup') ON CONFLICT DO NOTHING", ICT
        )
        for uri, label in LABELS.items():
            await conn.execute(
                "INSERT INTO concepts(uri, namespace, kind) VALUES($1, 'external', $2)",
                uri,
                "Knowledge" if uri in (PROG, JS) else "Skill",
            )
            await conn.execute(
                """INSERT INTO concept_labels(concept_uri, language, label, label_type, normalized, source_id)
                                  VALUES($1, 'en', $2, 'preferred', lower($2), 'test')""",
                uri,
                label,
            )
        edges = [(PROG, ICT), (JS, PROG), (FE, ICT), (REACT, FE), (ANGULAR, FE), (NEXT, ICT), (NODE, ICT)]
        await conn.executemany("INSERT INTO concept_relations VALUES($1, 'BROADER', $2)", edges)


async def link(app, subject: str, obj: str, status: str = "approved", by: str | None = None) -> None:
    await app.pool.execute(
        """INSERT INTO implies_proposals(subject, object, status, reason, model, reviewed_by)
                              VALUES($1, $2, $3, 'test', 'test', $4)
                              ON CONFLICT (subject, object) DO UPDATE SET status = $3, reviewed_by = $4""",
        subject,
        obj,
        status,
        by,
    )


def skill(uri: str, strength: float | None = None) -> dict:
    return {"name": LABELS[uri], "concept_uri": uri, "strength": strength}


async def test_an_implying_skill_counts_as_having_it_and_makes_nothing_near(app, monkeypatch):
    monkeypatch.setattr(skills, "CHECK_S", 0)  # every link checks for changes (held a minute otherwise)
    await tree(app)
    await link(app, REACT, JS)
    await link(app, NEXT, REACT)
    js, prog, react = await skills.link(app.pool, ["JavaScript", "computer programming", "React"])
    # Asked for JavaScript: React has it, and Next.js through React; by concept or by name.
    assert {REACT, NEXT} <= js.implied
    assert skills.has([skill(REACT)], js) and skills.has([skill(NEXT)], js)
    assert skills.has([{"name": "react"}], js)  # unlinked, by its preferred name
    assert not skills.has([skill(ANGULAR)], js) and not skills.has([skill(NODE)], js)
    # The same as having it: React's own strength, nothing taken off; coverage full.
    assert skills.strength([skill(REACT, 0.8)], js) == 0.8
    assert skills.coverage([skill(REACT)], [js]) == 1.0
    # Followed with "is a kind of": React is JavaScript, which is computer programming.
    assert REACT in prog.implied and skills.has([skill(NEXT)], prog)
    # Not the other way round: JavaScript isn't React. And nothing near through it: Angular is near React only as a
    # sibling (both front-end frameworks), Node.js not at all.
    assert not skills.has([skill(JS)], react)
    assert not skills.near([skill(NODE)], react) and skills.near([skill(ANGULAR)], react)
    assert NODE not in js.near and ANGULAR not in js.near

    # The recruiter sees which skill of the CV it was.
    row = explain.skill_match({"skills": [skill(REACT)]}, js, "must")
    assert row["state"] == "has" and row["as"] == "React"

    # Rejected, it counts for nothing (Next.js loses JavaScript too: its chain went through React).
    await link(app, REACT, JS, "rejected", "admin@example.com")
    (js,) = await skills.link(app.pool, ["JavaScript"])
    assert not skills.has([skill(REACT)], js) and not skills.has([skill(NEXT)], js)


class PickLLM:
    """Picks the candidate named JavaScript; the reviewer says yes only to React → JavaScript."""

    model = "fake-llm"
    context_tokens = 16384

    def __init__(self) -> None:
        self.users: list[str] = []

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        if schema is implies.ImpliesVerdict:
            a, b = user.split("\n\nB: ")
            value = implies.ImpliesVerdict(reason="Built on it.", implies="React" in a and "JavaScript" in b)
            return LLMResult(value=value, input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)
        self.users.append(user)
        options = user.split("Candidates:\n")[1].splitlines()
        picks = [
            implies.ImpliesPick(number=i, reason="Built on JavaScript.", holds=True)
            for i, line in enumerate(options, 1)
            if line.startswith(f"{i}. JavaScript")
        ]
        picks.append(implies.ImpliesPick(number=len(options), reason="Often together, not needed.", holds=False))
        value = implies.ImpliesAnswer(implies=picks)
        return LLMResult(value=value, input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)


async def used(app, uris: list[str]) -> None:
    """A student who lists each skill, and every skill's vector (React, Node.js and JavaScript close together)."""
    model = app.embedder.model_id
    vectors = {
        JS: unit(1),
        REACT: unit(1, 0.4),
        NODE: unit(1, 0.5),
        ANGULAR: unit(0.6, 1),
        NEXT: unit(0.8, 0.6),
        PROG: unit(0, 0, 1),
        FE: unit(0, 1),
    }
    async with app.pool.acquire() as conn:
        for uri, vec in vectors.items():
            await conn.execute(
                """INSERT INTO concept_embeddings(concept_uri, model, doc_sha256, document, vec)
                                  VALUES($1, $2, '', $3, $4)""",
                uri,
                model,
                DOCS.get(uri, LABELS[uri]),
                np.array(vec, dtype=np.float32),
            )
    job = await add_student(app, "google:web", profile("Web Person", skills=[LABELS[u] for u in uris]), unit(1))
    for u in uris:
        await app.pool.execute(
            """INSERT INTO profile_skills(job_id, name, kind, concept_uri, link_status, link_method,
                                  explicit, confidence) VALUES($1, $2, 'technology', $3, 'resolved', 'test', true, 1)""",
            job,
            LABELS[u],
            u,
        )


async def test_the_model_proposes_what_a_skill_implies_and_auto_approval_counts_it(app, monkeypatch):
    monkeypatch.setattr(skills, "CHECK_S", 0)
    await tree(app)
    await used(app, [REACT, NODE, JS])
    app.llm = PickLLM()
    result = await implies.run(app, limit=10)
    # Each IT skill in use is asked once. React and Node.js imply JavaScript; JavaScript, asked too, implies nothing.
    assert result["asked"] == 3 and result["approved"] == 2
    react_ask = next(u for u in app.llm.users if u.startswith("The skill:\nReact"))
    assert react_ask.split("Candidates:\n")[1].startswith("1. JavaScript")  # named in React's description: first
    assert "1. React" not in react_ask.split("Candidates:")[1]
    rows = {(r["subject"], r["object"]): r for r in await app.pool.fetch("SELECT * FROM implies_proposals")}
    assert set(rows) == {(REACT, JS), (NODE, JS)}
    assert rows[(REACT, JS)]["reviewed_by"] == "auto" and rows[(REACT, JS)]["reason"] == "Built on JavaScript."
    (js,) = await skills.link(app.pool, ["JavaScript"])
    assert skills.has([skill(REACT)], js)
    assert await implies.propose(app, limit=10) == {"asked": 0, "proposed": 0}  # nobody asked twice


async def test_a_second_call_reviews_and_an_admins_decision_is_final(app):
    await tree(app)
    await link(app, REACT, JS, "proposed")
    await link(app, NODE, JS, "proposed")
    await link(app, ANGULAR, JS, "rejected", "admin@example.com")
    app.llm = PickLLM()
    assert await implies.review(app) == {"approved": 1, "rejected": 1}
    rows = {(r["subject"], r["object"]): r for r in await app.pool.fetch("SELECT * FROM implies_proposals")}
    assert rows[(REACT, JS)]["status"] == "approved" and rows[(REACT, JS)]["reviewed_by"] == "model:fake-llm"
    assert rows[(NODE, JS)]["status"] == "rejected"
    assert rows[(ANGULAR, JS)]["reviewed_by"] == "admin@example.com"


async def test_auto_approval_rejects_a_link_whose_opposite_counts(app):
    await tree(app)
    await link(app, REACT, JS)
    await link(app, JS, REACT, "proposed")
    assert await implies.approve_waiting(app) == {"approved": 0, "rejected": 1}
    status = await app.pool.fetchval("SELECT status FROM implies_proposals WHERE subject = $1", JS)
    assert status == "rejected"


async def test_what_a_skill_implies_or_is_implied_by_is_never_a_candidate(app):
    await tree(app)
    await used(app, [REACT, NODE, JS])
    await link(app, NEXT, REACT)
    await link(app, REACT, JS, "proposed")
    async with app.pool.acquire() as conn:
        uris = {c["uri"] for c in await implies.candidates(conn, JS, "JavaScript", app.embedder.model_id)}
    assert REACT not in uris and NEXT not in uris and NODE in uris
