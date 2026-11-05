"""Job postings and PFE books (core/offers.py, profile `offers`): the split's and the reading's checks without a
database, then a two-project book through the real pipeline (scan, text, split, one reading per offer, vectors,
stored) with a scripted model."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import uuid

import pytest

from core.llm.base import LLMResult
from core.offers import check_offer_split, lines_of, verify_offer
from core.schemas.offers import LineRange, OfferLLM, OfferSplitLLM, Requirement, SplitOffer
from tests.test_orchestrator_flow import app, wait_done  # noqa: F401  (fresh test DB, migrations applied)

BOOK = """ACME HealthTech
Qui sommes-nous ? Une startup de santé à Sfax.
Opportunités PFE : 01 ERP pharmaceutique (1 étudiant) · 02 Pipeline IA documentaire (2 étudiants)
Projet 01 : ERP pharmaceutique
PROFIL Software Engineer
Concevez un ERP modulaire en Django et React pour la traçabilité des lots.
Docker est un plus.
Projet 02 : Pipeline IA documentaire
PROFIL AI Engineer
Extraction de documents avec OCR et modèles vision-langage (VLM), sortie JSON structurée.
Comment postuler : forms.example/apply"""


def numbered(text: str) -> str:
    return "\n".join(f"L{i:03d}: {line}" for i, line in enumerate(text.split("\n"), 1))


def split_for_book() -> OfferSplitLLM:
    return OfferSplitLLM(organization="ACME HealthTech", context=[LineRange(first=1, last=2), LineRange(first=11, last=11)],
                         offers=[SplitOffer(ref="01", title="ERP pharmaceutique", ranges=[LineRange(first=4, last=7)]),
                                 SplitOffer(ref="02", title="Pipeline IA documentaire",
                                            ranges=[LineRange(first=8, last=10)])])


def test_split_checks_ranges_overlaps_and_titles():
    text = numbered(BOOK)
    assert check_offer_split(split_for_book(), text) == []
    bad = split_for_book()
    bad.offers[1].ranges = [LineRange(first=7, last=30)]          # overlaps 01's last line, goes past the end
    bad.offers[0].title = "ERP pharma"                             # not copied exactly
    errors = check_offer_split(bad, text)
    assert any("not inside the document" in e for e in errors)
    assert any("L7 is in both" in e for e in errors)
    assert any("ERP pharma”" in e or "ERP pharma" in e for e in errors)
    assert "L004: Projet 01" in lines_of(text, [LineRange(first=4, last=4), LineRange(first=4, last=5)])


def test_reading_keeps_only_what_the_document_says():
    offer = OfferLLM(title="ERP pharmaceutique", role="Software Engineer", contract="pfe",
                     requirements=[Requirement(skill="Django", kind="technology", level="must", quote="ERP modulaire en Django"),
                                   Requirement(skill="Docker", kind="technology", level="nice", quote="Docker est un plus"),
                                   Requirement(skill="Kubernetes", kind="technology", level="must", quote="orchestration Kubernetes"),
                                   Requirement(skill="django", kind="technology", level="nice", quote="en Django"),
                                   # The model says it's a feature of the product: a topic, not a requirement.
                                   Requirement(skill="traçabilité des lots", kind="feature", level="must",
                                               quote="traçabilité des lots")],
                     topics=["blockchain"],
                     summary="Build a modular ERP in Django and React for batch traceability.")
    kept, dropped = verify_offer(offer, BOOK)
    assert [(r.skill, r.level) for r in kept.requirements] == [("Django", "must"), ("Docker", "nice")]
    assert kept.topics == ["traçabilité des lots"]
    assert any("Kubernetes" in d for d in dropped) and any("blockchain" in d for d in dropped)
    assert not any("traçabilité" in d for d in dropped), "a feature kept as a topic is not a drop"


def _features_only() -> OfferLLM:
    """ELIXIA's e-commerce project (2026-11-01): a page of features and no technology, read as such."""
    return OfferLLM(title="ERP pharmaceutique", role="Software Engineer", contract="pfe",
                    requirements=[Requirement(skill="Django", kind="technology", level="must", quote="en Django"),
                                  *(Requirement(skill=s, kind="feature", level="must", quote=s)
                                    for s in ("ERP modulaire", "traçabilité des lots", "pharmaceutique"))],
                    summary="Build a modular pharmaceutical ERP in Django with batch traceability.")


def test_features_kept_as_topics_are_not_drops():
    kept, dropped = verify_offer(_features_only(), BOOK)
    assert [r.skill for r in kept.requirements] == ["Django"]
    assert kept.topics == ["ERP modulaire", "traçabilité des lots", "pharmaceutique"]
    assert dropped == []


async def test_features_kept_as_topics_are_not_asked_again():
    from core.handlers import Context
    from core.offers import handle_offer_extract
    from core.schemas.offers import OfferExtractInput

    class Once:
        model, context_tokens, calls = "fake-llm", 16384, 0

        async def structured(self, **_):
            self.calls += 1
            return LLMResult(value=_features_only(), input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)

    llm = Once()
    out = await handle_offer_extract(OfferExtractInput(title="ERP pharmaceutique", offer_text=numbered(BOOK)),
                                     Context(llm=llm))
    assert llm.calls == 1 and out.dropped == [] and out.attempts == 1


class BookLLM:
    """Answers the split with split_for_book() and each offer's reading from its own lines."""
    model = "fake-llm"
    context_tokens = 16384

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        self.calls.append(schema.__name__)
        if schema is OfferSplitLLM:
            value = split_for_book()
        else:
            own = user.split("This offer's lines:")[1]
            if "Pipeline IA" in own:
                value = OfferLLM(title="Pipeline IA documentaire", role="AI Engineer", contract="pfe", places=2,
                                 requirements=[Requirement(skill="OCR", kind="technology", level="must", quote="OCR"),
                                               Requirement(skill="vision-language models", kind="technology", level="must",
                                                           quote="modèles vision-langage (VLM)")],
                                 topics=["Extraction de documents"],
                                 summary="Build a document AI pipeline with OCR and VLMs that outputs structured JSON.")
            else:
                value = OfferLLM(title="ERP pharmaceutique", role="Software Engineer", contract="pfe", places=1,
                                 requirements=[Requirement(skill="Django", kind="technology", level="must", quote="en Django"),
                                               Requirement(skill="React", kind="technology", level="must", quote="et React"),
                                               Requirement(skill="Docker", kind="technology", level="nice", quote="Docker est un plus")],
                                 topics=["traçabilité des lots"],
                                 summary="Build a modular pharmaceutical ERP in Django and React with batch traceability.")
        return LLMResult(value=value, input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)


async def submit_text(app, text: str) -> uuid.UUID:
    job_id = uuid.uuid4()
    data = text.encode()
    key = f"quarantine/{job_id}.txt"
    await app.blobs.put(key, data)
    async with app.pool.acquire() as conn:
        await conn.execute("""INSERT INTO jobs(id, source, status, profile, priority, pipeline_version, source_sha256,
            blob_key, content_type, size_bytes, deadline_at) VALUES($1,'recruit','queued','offers',5,'test',$2,$3,
            'text/plain',$4,$5)""", job_id, hashlib.sha256(data).hexdigest(), key, len(data),
                           dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5))
    await app.advance(job_id)
    return job_id


async def test_a_pfe_book_becomes_its_offers(app):
    app.llm = BookLLM()
    job_id = await submit_text(app, BOOK)
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", (job["error_code"], job["error_detail"])
    rows = await app.pool.fetch("SELECT position, ref, title, organization, data, model, vec FROM offers "
                                "WHERE job_id=$1 ORDER BY position", job_id)
    assert [(r["position"], r["ref"], r["title"]) for r in rows] == [(1, "01", "ERP pharmaceutique"),
                                                                     (2, "02", "Pipeline IA documentaire")]
    assert rows[0]["organization"] == "ACME HealthTech" and rows[1]["data"]["places"] == 2
    assert [r["skill"] for r in rows[0]["data"]["requirements"]] == ["Django", "React", "Docker"]
    assert all(r["vec"] is not None and r["model"] == "fake-embed" for r in rows)
    # One split, one reading per offer; the text was scanned and moved like a CV, with its own extension.
    assert app.llm.calls.count("OfferSplitLLM") == 1 and app.llm.calls.count("OfferLLM") == 2
    assert await app.pool.fetchval("SELECT blob_key FROM jobs WHERE id=$1", job_id) == f"clean/{job_id}.txt"
    # A reading's context reached each offer: the organisation's lines, not the other project's.
    inp = await app.pool.fetchval("""SELECT p.input FROM tasks t JOIN task_payloads p ON p.task_id = t.id
        WHERE t.job_id=$1 AND t.type='offer_extract' AND t.segment_id='o02'""", job_id)
    assert "startup de santé" in inp["context_text"] and "ERP" not in inp["offer_text"]
    assert re.search(r"L010: Extraction", inp["offer_text"])


@pytest.mark.parametrize("data, ok", [(b"Senior dev\nPython", True), (b"\x00binary", False), ("é".encode("latin-1"), False)])
def test_pasted_text_is_plain_utf8(data, ok):
    from core.text.file_type import plain_text
    assert plain_text(data) is ok
