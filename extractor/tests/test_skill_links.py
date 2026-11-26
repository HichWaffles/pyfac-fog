"""Skills' hierarchy in matching (retrieval/skills.py) and the model's broader links for ESCO's gaps
(orchestrator/broader.py, migration 0016), on a small made-up tree:

    ICT (ESCO's branch) ── catch-all group G (more than GENERIC_FANOUT children)
    ├── computer vision ── image segmentation
    ├── OCR software          (the model proposes: a kind of computer vision)
    └── React
"""

from __future__ import annotations

import numpy as np
from retrieval import skills

from core.llm.base import LLMResult
from orchestrator import broader
from tests.test_retrieval import add_student, profile, unit

G, CV, SEG, OCR, REACT = (f"test:{x}" for x in ("group", "cv", "segmentation", "ocr", "react"))
ICT = "http://data.europa.eu/esco/isced-f/06"  # ESCO's ICT branch: the only skills the model is asked about
LABELS = {G: "catch-all group", CV: "computer vision", SEG: "image segmentation", OCR: "OCR software", REACT: "React"}


async def tree(app) -> None:
    filler = [f"test:filler{i}" for i in range(skills.GENERIC_FANOUT + 1)]
    async with app.pool.acquire() as conn:
        kinds = {G: "SkillGroup", CV: "Knowledge"}
        for uri in [*LABELS, *filler]:
            await conn.execute(
                "INSERT INTO concepts(uri, namespace, kind) VALUES($1, 'external', $2)", uri, kinds.get(uri, "Skill")
            )
        for uri, label in LABELS.items():
            await conn.execute(
                """INSERT INTO concept_labels(concept_uri, language, label, label_type, normalized, source_id)
                                  VALUES($1, 'en', $2, 'preferred', lower($2), 'test')""",
                uri,
                label,
            )
        await conn.execute(
            "INSERT INTO concepts(uri, namespace, kind) VALUES($1, 'esco', 'SkillGroup') ON CONFLICT DO NOTHING", ICT
        )
        edges = [(G, ICT), (CV, G), (OCR, G), (REACT, G), (SEG, CV), *((f, G) for f in filler)]
        await conn.executemany("INSERT INTO concept_relations VALUES($1, 'BROADER', $2)", edges)


async def approve(app, subject: str, obj: str, status: str = "approved") -> None:
    await app.pool.execute(
        """INSERT INTO broader_proposals(subject, object, status, reason, model)
                              VALUES($1, $2, $3, 'test', 'test') ON CONFLICT (subject, object) DO UPDATE SET status = $3""",
        subject,
        obj,
        status,
    )


def skill(uri: str) -> dict:
    return {"name": LABELS[uri], "concept_uri": uri}


async def test_narrower_implies_broader_and_siblings_are_near(app, monkeypatch):
    monkeypatch.setattr(skills, "CHECK_S", 0)  # every link checks for changes (held a minute otherwise)
    await tree(app)
    await approve(app, OCR, CV)
    cv, ocr = await skills.link(app.pool, ["computer vision", "OCR software"])
    # Asked for computer vision: OCR (an approved link) and image segmentation (ESCO's) are kinds of it.
    assert {OCR, SEG} <= cv.implied
    assert skills.has([skill(OCR)], cv) and skills.has([skill(SEG)], cv)
    assert skills.has([{"name": "Image Segmentation"}], cv)  # unlinked, by its preferred name
    assert not skills.has([skill(REACT)], cv)
    # Asked for OCR: computer vision (its parent) and image segmentation (a sibling) are near, never had; React,
    # under the catch-all group only, is neither.
    assert {CV, SEG} <= ocr.near and REACT not in ocr.near
    assert skills.near([skill(CV)], ocr) and not skills.has([skill(CV)], ocr)
    assert skills.near([skill(SEG)], ocr)
    assert not skills.near([skill(REACT)], ocr) and not skills.near([skill(OCR)], ocr)  # having it isn't near

    # Rejected, the link counts for nothing.
    await approve(app, OCR, CV, "rejected")
    cv, ocr = await skills.link(app.pool, ["computer vision", "OCR software"])
    assert OCR not in cv.implied and not skills.has([skill(OCR)], cv)
    assert not skills.near([skill(SEG)], ocr)


class PickLLM:
    """Picks the candidate whose document names computer vision."""

    model = "fake-llm"
    context_tokens = 16384

    def __init__(self) -> None:
        self.users: list[str] = []
        self.reviews: list[str] = []

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        if schema is broader.ReviewVerdict:  # the reviewer: OCR in computer vision, anything else related
            self.reviews.append(user)
            a_part, b_part = user.split("B:")[0], user.split("B:")[1]
            narrower = (
                "A"
                if "computer vision" in b_part and "OCR" in a_part
                else "B"
                if "computer vision" in a_part and "OCR" in b_part
                else "A"
                if "image segmentation" in b_part  # says yes, then contradicts itself
                else "neither"
            )
            value = broader.ReviewVerdict(reason="Reading text in images is vision.", narrower=narrower)
            return LLMResult(value=value, input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)
        self.users.append(user)
        options = user.split("Candidates:\n")[1].splitlines()
        number = next(i for i, line in enumerate(options, 1) if "computer vision" in line)
        value = broader.BroaderAnswer(
            broader=[
                broader.BroaderPick(number=number, reason="OCR reads images: vision.", holds=True),
                # considered and turned down: never stored
                broader.BroaderPick(number=1, reason="Not a kind of it.", holds=False),
            ]
        )
        return LLMResult(value=value, input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)


async def test_the_model_proposes_links_for_skills_without_a_specific_parent(app):
    await tree(app)
    model = app.embedder.model_id
    vectors = {OCR: unit(1), CV: unit(1, 0.3), SEG: unit(1, 0.6), REACT: unit(0, 1), G: unit(0, 0, 1)}
    async with app.pool.acquire() as conn:
        for uri, vec in vectors.items():
            await conn.execute(
                """INSERT INTO concept_embeddings(concept_uri, model, doc_sha256, document, vec)
                                  VALUES($1, $2, '', $3, $4)""",
                uri,
                model,
                LABELS[uri],
                np.array(vec, dtype=np.float32),
            )
    job = await add_student(app, "google:ocr", profile("Ocr Person", skills=["OCR software"]), unit(1))
    await app.pool.execute(
        """INSERT INTO profile_skills(job_id, name, kind, concept_uri, link_status, link_method, explicit,
                              confidence) VALUES($1, 'OCR software', 'technology', $2, 'resolved', 'test', true, 1)""",
        job,
        OCR,
    )
    app.llm = PickLLM()
    assert await broader.propose(app, limit=10) == {"asked": 1, "proposed": 1}
    # Only OCR was asked: used by a student, its only parent a catch-all group. Its candidates are the nearest
    # concepts, itself left out.
    assert len(app.llm.users) == 1 and "computer vision" in app.llm.users[0]
    assert "1. OCR software" not in app.llm.users[0].split("Candidates:")[1]
    row = await app.pool.fetchrow(
        "SELECT status, reason, model FROM broader_proposals WHERE subject = $1 AND object = $2", OCR, CV
    )
    assert dict(row) == {"status": "proposed", "reason": "OCR reads images: vision.", "model": "fake-llm"}
    # Proposed is not approved: matching doesn't use it yet. A second run asks nobody again.
    (cv,) = await skills.link(app.pool, ["computer vision"])
    assert OCR not in cv.implied
    assert await broader.propose(app, limit=10) == {"asked": 0, "proposed": 0}


async def test_a_second_call_reviews_and_an_admins_decision_is_final(app):
    await tree(app)
    model = app.embedder.model_id
    async with app.pool.acquire() as conn:
        for uri, vec in {OCR: unit(1), CV: unit(1, 0.3), REACT: unit(0, 1)}.items():
            await conn.execute(
                """INSERT INTO concept_embeddings(concept_uri, model, doc_sha256, document, vec)
                                  VALUES($1, $2, '', $3, $4)""",
                uri,
                model,
                LABELS[uri],
                np.array(vec, dtype=np.float32),
            )
    job = await add_student(app, "google:ocr", profile("Ocr Person", skills=["OCR software"]), unit(1))
    await app.pool.execute(
        """INSERT INTO profile_skills(job_id, name, kind, concept_uri, link_status, link_method, explicit,
                              confidence) VALUES($1, 'OCR software', 'technology', $2, 'resolved', 'test', true, 1)""",
        job,
        OCR,
    )
    # An admin already decided one link (rejected): the reviewer leaves it alone. Another waits for review.
    await app.pool.execute(
        """INSERT INTO broader_proposals(subject, object, reason, model, status, reviewed_by)
                              VALUES($1, $2, 'x', 'm', 'rejected', 'admin@example.com'),
                                    ($2, $3, 'y', 'm', 'proposed', NULL)""",
        REACT,
        G,
        SEG,
    )
    app.llm = PickLLM()
    result = await broader.run(app, limit=10, auto=False)
    assert result == {"asked": 1, "proposed": 1, "approved": 1, "rejected": 1}
    rows = {(r["subject"], r["object"]): r for r in await app.pool.fetch("SELECT * FROM broader_proposals")}
    ocr_cv = rows[(OCR, CV)]
    assert ocr_cv["status"] == "approved" and ocr_cv["reviewed_by"] == "model:fake-llm"
    assert ocr_cv["review_reason"].startswith("narrower: A.")
    assert any("Students who list A: 1; B: 0; both: 0." in r for r in app.llm.reviews)  # the counts, a hint
    assert rows[(G, SEG)]["status"] == "rejected"  # yes one way, not "the other way round": no
    assert "other way round" in rows[(G, SEG)]["review_reason"]
    assert rows[(REACT, G)]["reviewed_by"] == "admin@example.com"  # untouched
    # Approved by the reviewer, it counts in matching at once.
    (cv,) = await skills.link(app.pool, ["computer vision"])
    assert OCR in cv.implied


async def test_proposals_count_at_once_when_auto_approved(app, monkeypatch):
    """SKILL_LINKS_AUTO_APPROVE: what waits is approved, except a link whose opposite counts; an admin's stays."""
    monkeypatch.setattr(skills, "CHECK_S", 0)
    await tree(app)
    await app.pool.execute(
        """INSERT INTO broader_proposals(subject, object, reason, model, status, reviewed_by, proposed_at)
                              VALUES($1, $2, 'a', 'm', 'proposed', NULL, now() - interval '2 minutes'),
                                    ($2, $1, 'b', 'm', 'proposed', NULL, now() - interval '1 minute'),
                                    ($3, $4, 'c', 'm', 'rejected', 'admin@example.com', now())""",
        OCR,
        CV,
        REACT,
        G,
    )
    assert await broader.approve_waiting(app) == {"approved": 1, "rejected": 1}
    rows = {(r["subject"], r["object"]): r for r in await app.pool.fetch("SELECT * FROM broader_proposals")}
    assert rows[(OCR, CV)]["status"] == "approved" and rows[(OCR, CV)]["reviewed_by"] == "auto"
    assert rows[(CV, OCR)]["status"] == "rejected"
    assert rows[(REACT, G)]["reviewed_by"] == "admin@example.com"
    (cv,) = await skills.link(app.pool, ["computer vision"])
    assert OCR in cv.implied


async def test_an_example_listed_as_another_name_is_matched_by_name_only(app):
    """ESCO lists examples as a concept's other names ("Kotlin" of computer programming): not the concept itself, or
    every skill under it would imply Kotlin."""
    await tree(app)
    await app.pool.execute(
        """INSERT INTO concept_labels(concept_uri, language, label, label_type, normalized, source_id)
                              VALUES($1, 'en', 'Halide', 'alternative', 'halide', 'test')""",
        CV,
    )
    (halide,) = await skills.link(app.pool, ["Halide"])
    assert halide.concepts == frozenset() and not halide.implied
    assert not skills.has([skill(SEG)], halide)  # under computer vision, not Halide
    assert skills.has([{"name": "computer vision", "concept_uri": CV, "aliases": ["Halide"]}], halide)  # by name
