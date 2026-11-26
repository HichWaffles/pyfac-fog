"""End-to-end orchestrator flow against the dev Postgres, with a fake model (no GPU needed):
submit → scan → ingest (text + split) → segment jobs → merge → link → summarize → embed → persist.

Uses its own database (resume_extractor_test, or TEST_DB_NAME: two test runs at once each need their own),
recreated per run. Marked `postgres`."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import os
import re
import uuid
from pathlib import Path

import asyncpg
import pymupdf
import pytest

from core.llm.base import LLMResult
from core.schemas.tasks import (
    ExperienceLLM,
    ExperiencesLLM,
    LLMBullet,
    LLMContact,
    LLMListedSkill,
    LLMSkill,
    PlaceLLM,
    PlacementLLM,
    SkillsLLM,
    SummaryLLM,
)
from orchestrator.db import create_pool
from orchestrator.ontology import LANGUAGE_PILLAR, build_index, import_custom, spoken_language_concepts
from orchestrator.runtime import App
from orchestrator.settings import Settings

pytestmark = pytest.mark.postgres
ADMIN_DSN = "postgresql://resume:resume@127.0.0.1:55432/postgres"
TEST_DB = os.environ.get("TEST_DB_NAME", "resume_extractor_test")
assert TEST_DB.replace("_", "").isalnum(), "TEST_DB_NAME: letters, digits and _ only"
TEST_DSN = f"postgresql://resume:resume@127.0.0.1:55432/{TEST_DB}"
TECH = ["Python", "Docker", "FastAPI", "PostgreSQL"]


class FakeLLM:
    model = "fake-llm"
    context_tokens = 16384

    def __init__(self):
        self.calls = []
        self.document_type = "resume"  # what the split's gate says ("not_resume" refuses the CV)

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        self.calls.append(schema.__name__)
        lines = re.findall(r"^L(\d+): (.*)$", user, re.M)
        if schema.__name__ == "SplitLabelsLLM":
            idx = {text.strip().lower(): int(n) for n, text in lines}
            exp, skills = idx["experience"], idx["skills"]

            def label(n: int) -> str:
                return (
                    "contact"
                    if n < exp
                    else "experience_start"
                    if n == exp + 1
                    else "experience"
                    if n < skills
                    else "skills"
                )

            value = schema(
                document_type=self.document_type,
                gate_confidence=0.95,
                gate_reason="cv",
                contact=LLMContact(full_name="Jane Doe"),
                cv_language="en",
                labels=[{"n": int(n), "t": label(int(n))} for n, _ in lines],
            )
        elif schema is ExperiencesLLM:
            value = ExperiencesLLM(
                experiences=[
                    ExperienceLLM(
                        company="Acme",
                        title="Backend developer",
                        start_date="2021",
                        end_date="2023",
                        bullets=[LLMBullet(text="Built services with FastAPI and PostgreSQL", measured_result=False)],
                        skills=[LLMSkill(name=t, kind="technology", evidence=t) for t in TECH if t in user],
                    )
                ]
            )
        elif schema is SkillsLLM:
            value = SkillsLLM(skills=[LLMListedSkill(name=t, kind="technology") for t in TECH if t in user])
        elif schema.__name__ == "OneShotLLM":
            value = schema(
                document_type="resume",
                gate_confidence=0.95,
                gate_reason="cv",
                contact=LLMContact(full_name="Jane Doe"),
                cv_language="en",
                experiences=[
                    ExperienceLLM(company="Acme", title="Backend developer", start_date="2021", end_date="2023")
                ],
                skills=[LLMSkill(name=t, kind="technology", evidence=t) for t in TECH if t in user],
            )
        elif schema.__name__ == "ReviewLLM":
            value = schema(
                verdict="minor",
                issues=[
                    {
                        "kind": "not_a_skill",
                        "where": "skills",
                        "line": 3,
                        "profile_value": "Acme",
                        "detail": "A company, not a skill.",
                    }
                ],
            )
        elif schema.__name__ == "HeaderLLM":
            value = schema(first_name="Jane", last_name="Doe") if "Jane Doe" in user else schema()
        elif schema is SummaryLLM:
            value = SummaryLLM(text="A backend developer.")
        elif schema is PlaceLLM:
            listed = re.findall(r"^(\d+)\. (.*)$", user, re.M)
            value = PlaceLLM(
                placements=[
                    PlacementLLM(
                        skill=int(n), reasoning="Services ship in containers.", entries=[1], evidence=["Built services"]
                    )
                    for n, t in listed
                    if t == "Docker"
                ]
            )
        elif schema.__name__ == "LinkDecisions":
            fields = {}
            for name, f in schema.model_fields.items():
                choices = f.annotation.model_fields["concept_uri"].annotation.__args__[0].__args__
                fields[name] = {
                    "concept_uri": choices[0],
                    "judgement": "equivalent",
                    "confidence": 0.95,
                    "reason": "same",
                }
            value = schema.model_validate(fields)
        else:
            value = schema.model_validate({})
        return LLMResult(value=value, input_tokens=10, output_tokens=5, model=self.model, duration_ms=1)


class FakeEmbedder:
    model_id = "fake-embed"
    dim = 256

    async def embed(self, texts):
        out = []
        for t in texts:
            seed = int(hashlib.sha256(t.encode()).hexdigest()[:8], 16)
            v = [((seed >> (i % 24)) & 7) - 3.5 + (i % 5) for i in range(256)]
            n = sum(x * x for x in v) ** 0.5
            out.append([x / n for x in v])
        return out


def cv_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(
        [
            "Jane Doe",
            "Experience",
            "Backend developer at Acme 2021 - 2023",
            "Built services with FastAPI and PostgreSQL",
            "Skills",
            "Python, Docker, FastAPI",
        ]
    ):
        page.insert_text((72, 72 + 20 * i), line)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
async def app(tmp_path):
    admin = await asyncpg.connect(ADMIN_DSN)
    await admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    await admin.execute(f"CREATE DATABASE {TEST_DB}")
    await admin.close()
    pool = await create_pool(TEST_DSN)
    await import_custom(pool, Path("data/ontology/it_skills.json"))
    embedder = FakeEmbedder()
    await build_index(pool, embedder)
    settings = Settings(
        mode="single",
        database_url=TEST_DSN,
        blob_dir=str(tmp_path / "blobs"),
        scan_mode="off",
        embed_model="fake-embed",
        local_concurrency=2,
        sched_tick_ms=50,
    )
    app = App(settings, pool, llm=FakeLLM(), embedder=embedder)
    await app.start()
    yield app
    await app.stop()
    await pool.close()


async def submit(app: App, data: bytes, profile: str = "staged") -> uuid.UUID:
    job_id = uuid.uuid4()
    key = f"quarantine/{job_id}.pdf"
    await app.blobs.put(key, data)
    async with app.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO jobs(id, source, status, profile, priority, pipeline_version, source_sha256,
            blob_key, content_type, size_bytes, deadline_at) VALUES($1,'api','queued',$6,5,'test',$2,$3,'application/pdf',$4,$5)""",
            job_id,
            hashlib.sha256(data).hexdigest(),
            key,
            len(data),
            dt.datetime.now(dt.UTC) + dt.timedelta(minutes=5),
            profile,
        )
    await app.advance(job_id)
    return job_id


async def wait_done(app: App, job_id, timeout=60):
    for _ in range(timeout * 10):
        async with app.pool.acquire() as conn:
            job = await conn.fetchrow("SELECT status, error_code, error_detail, phase FROM jobs WHERE id=$1", job_id)
        if job["status"] in ("completed", "failed", "stalled"):
            return job
        await asyncio.sleep(0.1)
    raise AssertionError(f"job stuck in {job['phase']}")


async def test_single_mode_end_to_end(app):
    job_id = await submit(app, cv_pdf())
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", (job["error_code"], job["error_detail"])
    async with app.pool.acquire() as conn:
        profile = (await conn.fetchrow("SELECT profile FROM profiles WHERE job_id=$1", job_id))["profile"]
        types = [
            r["type"] for r in await conn.fetch("SELECT type FROM tasks WHERE job_id=$1 ORDER BY created_at", job_id)
        ]
        mentions = await conn.fetchval("SELECT count(*) FROM skill_mentions WHERE job_id=$1", job_id)
        vectors = await conn.fetchval("SELECT count(*) FROM embeddings WHERE job_id=$1", job_id)
        blob = await conn.fetchval("SELECT blob_key FROM jobs WHERE id=$1", job_id)
    assert blob.startswith("clean/")
    for t in (
        "scan",
        "ingest",
        "extract.experience",
        "embed.segment",
        "merge",
        "link_prepare",
        "finalize_skills",
        "summarize.experience",
        "embed.profile",
        "persist",
    ):
        assert t in types, t
    assert profile["experiences"][0]["company"] == "Acme" and profile["experiences"][0]["start_date"] == "2021"
    names = {s["name"]: s for s in profile["skills"]}
    assert {"Docker", "FastAPI"} <= set(names)
    assert (
        names["FastAPI"]["concept_uri"] == "custom:it:fastapi" and names["FastAPI"]["link_method"] == "preferred_label"
    )
    assert names["FastAPI"]["evidence_count"] >= 2  # experience + skills section
    assert mentions >= 4 and vectors >= 3
    assert profile["summaries"]["experience"] == "A backend developer."
    # Docker and Python are only listed: the model placed Docker in the job, with a quote from it; Python fits nothing.
    assert "place" in types
    assert [(p["fit"], p["evidence"]) for p in names["Docker"]["placements"]] == [("plausible", "Built services")]
    assert names["Python"]["placements"] == [] and names["FastAPI"]["placements"] == []


async def test_malicious_docx_fails_in_scan(app):
    import io
    import zipfile

    from docx import Document

    buf = io.BytesIO()
    Document().save(buf)
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        dst.writestr("word/vbaProject.bin", b"\x00")
    job_id = uuid.uuid4()
    await app.blobs.put(f"quarantine/{job_id}.docx", out.getvalue())
    async with app.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO jobs(id, source, status, priority, pipeline_version, source_sha256, blob_key,
            content_type, size_bytes, deadline_at) VALUES($1,'api','queued',5,'test','x',$2,$3,1,$4)""",
            job_id,
            f"quarantine/{job_id}.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            dt.datetime.now(dt.UTC) + dt.timedelta(minutes=5),
        )
    await app.advance(job_id)
    job = await wait_done(app, job_id)
    assert job["status"] == "failed" and job["error_code"] == "active_content"


async def test_relink_updates_skills_without_reextracting(app):
    """An ontology update relinks stored mentions (spec 01 §6.6): no OCR, split or extraction, cached decisions
    reused, and the profile stamped with the new revision. Only unlinked skills have a vector (with their CV
    context), so a skill the relink links loses its vector; the candidate and skills vectors stay."""
    job_id = await submit(app, cv_pdf())
    assert (await wait_done(app, job_id))["status"] == "completed"
    async with app.pool.acquire() as conn:
        kinds = {r["kind"] for r in await conn.fetch("SELECT DISTINCT kind FROM embeddings WHERE job_id=$1", job_id)}
        assert {"candidate", "skills", "segment"} <= kinds, kinds
        # Pretend the profile was linked against an older ontology that didn't know Docker.
        stored = await conn.fetchval("SELECT profile FROM profiles WHERE job_id=$1", job_id)
        for s in stored["skills"]:
            if s["name"] == "Docker":
                s.update(name="docker (unlinked)", concept_uri=None, link_status="unresolved", link_method="no_match")
        await conn.execute("UPDATE profiles SET profile=$2, ontology_revision=NULL WHERE job_id=$1", job_id, stored)
        assert not await conn.fetchval(
            "SELECT count(*) FROM embeddings WHERE job_id=$1 AND kind='skill' AND ref='Docker'", job_id
        ), "a linked skill is found by its concept: it has no vector"
        await conn.execute(
            """INSERT INTO embeddings(job_id, kind, ref, model, vec) SELECT job_id, 'skill', 'docker (unlinked)',
            model, vec FROM embeddings WHERE job_id=$1 LIMIT 1""",
            job_id,
        )
        mentions = await conn.fetchval("SELECT count(*) FROM skill_mentions WHERE job_id=$1", job_id)
        revision = await conn.fetchval("SELECT max(id) FROM ontology_revisions")
    calls = len(app.llm.calls)

    assert await app.schedule_relinks() == 1
    assert await app.schedule_relinks() == 0, "one relink at a time per profile"
    async with app.pool.acquire() as conn:
        relink_id = await conn.fetchval("SELECT id FROM jobs WHERE relink_of=$1", job_id)
    assert (await wait_done(app, relink_id))["status"] == "completed"

    async with app.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT profile, ontology_revision FROM profiles WHERE job_id=$1", job_id)
        types = {r["type"] for r in await conn.fetch("SELECT type FROM tasks WHERE job_id=$1", relink_id)}
        skill_vectors = {
            r["ref"] for r in await conn.fetch("SELECT ref FROM embeddings WHERE job_id=$1 AND kind='skill'", job_id)
        }
        linked = await conn.fetchval("SELECT concept_uri FROM profile_skills WHERE job_id=$1 AND name='Docker'", job_id)
        assert await conn.fetchval("SELECT count(*) FROM skill_mentions WHERE job_id=$1", job_id) == mentions
    names = {s["name"]: s for s in row["profile"]["skills"]}
    assert row["ontology_revision"] == revision
    assert names["Docker"]["concept_uri"] and linked == names["Docker"]["concept_uri"]
    assert "docker (unlinked)" not in names and "docker (unlinked)" not in skill_vectors
    assert "Docker" not in skill_vectors, "linked now: found by its concept, so no vector"
    assert row["profile"]["experiences"][0]["company"] == "Acme", "everything but the skills is untouched"
    assert not types & {"scan", "ingest", "segment", "merge", "summarize.profile"}
    assert {"relink_prepare", "finalize_skills", "relink_apply"} <= types  # embed.relink only if a skill stays unlinked
    assert not {"SplitLabelsLLM", "ExperiencesLLM", "SkillsLLM", "SummaryLLM"} & set(app.llm.calls[calls:])
    assert await app.schedule_relinks() == 0, "the profile is on the current revision now"


async def test_retention_purges_raw_data_but_keeps_the_profile(app):
    app.settings.keep_source_files = False  # the file goes too (KEEP_SOURCE_FILES off)
    job_id = await submit(app, cv_pdf())
    assert (await wait_done(app, job_id))["status"] == "completed"
    async with app.pool.acquire() as conn:
        blob = await conn.fetchval("SELECT blob_key FROM jobs WHERE id=$1", job_id)
    assert await app.blobs.exists(blob)
    assert (await app.purge_raw())["jobs"] == 0, "nothing is old enough yet"
    later = dt.datetime.now(dt.UTC) + dt.timedelta(days=app.settings.raw_retention_days + 1)
    stats = await app.purge_raw(now=later)
    assert stats["jobs"] == 1 and stats["payloads"] > 0
    async with app.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM job_documents WHERE job_id=$1", job_id) == 0
        assert (
            await conn.fetchval(
                """SELECT count(*) FROM task_payloads p JOIN tasks t ON t.id=p.task_id
            WHERE t.job_id=$1""",
                job_id,
            )
            == 0
        )
        assert await conn.fetchval("SELECT profile FROM profiles WHERE job_id=$1", job_id)
        assert await conn.fetchval("SELECT count(*) FROM skill_mentions WHERE job_id=$1", job_id) > 0
        assert (await conn.fetchval("SELECT link_state FROM profiles WHERE job_id=$1", job_id))[
            "segment_dates"
        ] is not None
    assert not await app.blobs.exists(blob)
    assert (await app.purge_raw(now=later))["jobs"] == 0, "purged once"


async def test_the_source_file_is_kept_indefinitely_unless_the_student_erases_it(app):
    """KEEP_SOURCE_FILES (the default): the retention purge removes the text and task data, never the CV file; the
    student's own deletion still removes it."""
    assert app.settings.keep_source_files
    job_id = await submit(app, cv_pdf())
    assert (await wait_done(app, job_id))["status"] == "completed"
    async with app.pool.acquire() as conn:
        blob = await conn.fetchval("SELECT blob_key FROM jobs WHERE id=$1", job_id)
    years_later = dt.datetime.now(dt.UTC) + dt.timedelta(days=3650)
    assert (await app.purge_raw(now=years_later))["jobs"] == 1
    async with app.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM job_documents WHERE job_id=$1", job_id) == 0
    assert await app.blobs.exists(blob), "the original file is still there ten years on"
    await app.erase_job(job_id)
    assert not await app.blobs.exists(blob), "the student's deletion removes it"


async def test_one_shot_profile_skips_split_and_segment_jobs(app):
    """profile=one_shot is the single-LLM baseline: ingest without the split, one call, then the same finalize."""
    job_id = await submit(app, cv_pdf(), profile="one_shot")
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", (job["error_code"], job["error_detail"])
    async with app.pool.acquire() as conn:
        types = {r["type"] for r in await conn.fetch("SELECT type FROM tasks WHERE job_id=$1", job_id)}
        ingest = await conn.fetchval(
            """SELECT p.output FROM task_payloads p JOIN tasks t ON t.id=p.task_id
            WHERE t.job_id=$1 AND t.type='ingest'""",
            job_id,
        )
        profile = await conn.fetchval("SELECT profile FROM profiles WHERE job_id=$1", job_id)
    assert "one_shot" in types and not any(t.startswith(("extract.", "segment", "embed.segment")) for t in types)
    assert ingest["split"] is None and ingest["split_attempts"] == 0
    assert profile["experiences"][0]["company"] == "Acme"
    assert {"Docker", "FastAPI"} <= {s["name"] for s in profile["skills"]}


async def test_a_job_that_cannot_be_planned_stalls_alone(app):
    """Stored state the planner can't read (a bug, or data from an older pipeline version) parks that job only, for a
    person: it is our failure, so it is not failed and the student is not told."""
    job_id = await submit(app, cv_pdf())
    assert (await wait_done(app, job_id))["status"] == "completed"
    other = await submit(app, cv_pdf())
    async with app.pool.acquire() as conn:
        await conn.execute("UPDATE jobs SET status='running' WHERE id=$1", job_id)
        await conn.execute(
            """UPDATE task_payloads SET output = '{"split": "not a split"}'::jsonb WHERE task_id IN
            (SELECT id FROM tasks WHERE job_id=$1 AND type='ingest')""",
            job_id,
        )
    await app.advance(job_id)  # must not raise
    async with app.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT status, error_code, error_detail FROM jobs WHERE id=$1", job_id)
    assert (
        row["status"] == "stalled"
        and row["error_code"] == "internal_error"
        and "planning failed" in row["error_detail"]
    )
    assert (await wait_done(app, other))["status"] == "completed", "other jobs carry on"


async def test_review_runs_as_a_task_and_lands_on_the_profile(app):
    """With REVIEW_PROFILES on, an LLM review task (a node task like the others) checks the profile against the CV
    after the summaries; persist stores its verdict and findings on the profile."""
    app.settings.review_profiles = True
    try:
        job_id = await submit(app, cv_pdf())
        assert (await wait_done(app, job_id))["status"] == "completed"
    finally:
        app.settings.review_profiles = False
    async with app.pool.acquire() as conn:
        types = {r["type"] for r in await conn.fetch("SELECT type FROM tasks WHERE job_id=$1", job_id)}
        profile = await conn.fetchval("SELECT profile FROM profiles WHERE job_id=$1", job_id)
    assert "review" in types
    assert profile["review"]["verdict"] == "minor" and profile["review"]["issues"][0]["kind"] == "not_a_skill"
    assert profile["review_required"] is False, "only a major verdict asks for a human look"


class _FlakyEmbedder:
    """Fails the profile embedding (the batch holding the candidate's skills line) `failures` times."""

    def __init__(self, inner, failures):
        self.inner, self.model_id, self.dim, self.left = inner, inner.model_id, inner.dim, failures

    async def embed(self, texts):
        if self.left and any(t.startswith("Skills:") for t in texts):
            self.left -= 1
            raise RuntimeError("embedding service unavailable")
        return await self.inner.embed(texts)


async def test_a_failure_on_our_side_is_retried_never_failed(app):
    """Only a problem with the document fails a job. Here the embedding step dies (both local attempts): the job is
    retried after a wait and completes; it was never `failed`, so the student was never told anything."""
    app.settings.system_retry_base_s = 1
    app.embedder = _FlakyEmbedder(app.embedder, failures=2)
    job_id = await submit(app, cv_pdf())
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", job
    async with app.pool.acquire() as conn:
        assert await conn.fetchval("SELECT system_retries FROM jobs WHERE id=$1", job_id) == 1


async def test_an_attempt_left_by_another_orchestrator_runs_again(app, monkeypatch):
    """A revision swap overlaps two orchestrators: the old one can start a step after the new one's startup recovery,
    then stop mid-step. Its attempt stays 'active' with no process running it; the lease loop hands the step back
    (without using up a retry) and the job completes, instead of hanging until its deadline."""
    import orchestrator.runtime as runtime

    hung, real = asyncio.Event(), runtime.run_task

    async def first_call_dies(*args, **kwargs):
        if not hung.is_set():
            hung.set()
            await asyncio.Event().wait()  # the other orchestrator, stopped mid-step
        return await real(*args, **kwargs)

    monkeypatch.setattr(runtime, "run_task", first_call_dies)
    job_id = await submit(app, cv_pdf())
    await asyncio.wait_for(hung.wait(), 30)
    async with app.pool.acquire() as conn:
        [orphan] = await conn.fetch(
            """SELECT a.id, t.local_attempts FROM task_attempts a JOIN tasks t ON t.id = a.task_id
            WHERE t.job_id = $1 AND a.outcome = 'active' AND a.executor = 'local'""",
            job_id,
        )
        await conn.execute(
            "UPDATE task_attempts SET assigned_at = now() - interval '1 minute' WHERE id = $1", orphan["id"]
        )
    app._mine.discard(str(orphan["id"]))  # not this process's
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", job
    async with app.pool.acquire() as conn:
        assert (
            await conn.fetchval("SELECT error_code FROM task_attempts WHERE id=$1", orphan["id"])
            == "orchestrator_restart"
        )
        assert await conn.fetchval("SELECT system_retries FROM jobs WHERE id=$1", job_id) == 0


async def test_repeated_failures_on_our_side_stall_the_job_until_a_person_retries_it(app):
    app.settings.system_retry_base_s, app.settings.job_system_retries = 1, 1
    flaky = app.embedder = _FlakyEmbedder(app.embedder, failures=99)
    job_id = await submit(app, cv_pdf())
    job = await wait_done(app, job_id)
    assert job["status"] == "stalled" and job["error_code"] == "embedding_failed", job
    flaky.left = 0  # the cause is fixed
    assert await app.retry_job(job_id)
    assert (await wait_done(app, job_id))["status"] == "completed"
    assert not await app.retry_job(job_id), "only a stalled job can be retried"


async def test_deadlines_neither_count_nor_fire_while_no_worker_is_connected(app):
    """Fog mode with no laptop online: a CV waiting for one is not late."""
    app.settings.mode = "fog"
    try:
        job_id = await submit(app, cv_pdf())
        async with app.pool.acquire() as conn:
            await conn.execute("UPDATE jobs SET deadline_at = now() - interval '1 minute' WHERE id=$1", job_id)
            before = await conn.fetchval("SELECT deadline_at FROM jobs WHERE id=$1", job_id)
        await asyncio.sleep(5)
        async with app.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT status, deadline_at, system_retries FROM jobs WHERE id=$1", job_id)
        assert row["status"] in ("queued", "running") and row["system_retries"] == 0
        assert row["deadline_at"] > before, "the wait without workers is added to the deadline"
    finally:
        app.settings.mode = "single"


async def test_quarantine_orphans_are_listed_and_deleted_only_on_request(app):
    """The site wrote a file but its queue message never went out: nothing points at it. A manual command finds it,
    only while the queue is empty, and leaves files that a job uses or that are still fresh."""
    import os
    import time as _time

    from orchestrator.maintenance import quarantine_orphans

    job_id = await submit(app, cv_pdf())
    async with app.pool.acquire() as conn:
        await conn.execute("UPDATE jobs SET status='stalled' WHERE id=$1", job_id)  # holds on to its file
        used = await conn.fetchval("SELECT blob_key FROM jobs WHERE id=$1", job_id)
    if not used.startswith("quarantine/"):
        await app.blobs.put(f"quarantine/{job_id}.pdf", b"%PDF-1.4")
        async with app.pool.acquire() as conn:
            await conn.execute("UPDATE jobs SET blob_key=$2 WHERE id=$1", job_id, f"quarantine/{job_id}.pdf")
        used = f"quarantine/{job_id}.pdf"
    old, fresh = f"quarantine/{uuid.uuid4()}.pdf", f"quarantine/{uuid.uuid4()}.pdf"
    for key in (old, fresh):
        await app.blobs.put(key, b"%PDF-1.4")
    two_hours_ago = _time.time() - 7200
    os.utime(app.blobs._path(old), (two_hours_ago, two_hours_ago))
    os.utime(app.blobs._path(used), (two_hours_ago, two_hours_ago))

    busy = await quarantine_orphans(app.pool, app.blobs, queued_messages=3, older_than_s=3600, delete=True)
    assert "skipped" in busy and await app.blobs.exists(old)
    listed = await quarantine_orphans(app.pool, app.blobs, queued_messages=0, older_than_s=3600, delete=False)
    assert listed["orphans"] == [old] and listed["deleted"] == 0 and await app.blobs.exists(old)
    done = await quarantine_orphans(app.pool, app.blobs, queued_messages=0, older_than_s=3600, delete=True)
    assert done["deleted"] == 1 and not await app.blobs.exists(old)
    assert await app.blobs.exists(used) and await app.blobs.exists(fresh)


async def test_admin_overview_and_allowlist(app):
    """The admin app's two needs: one overview call (counts and health, no CV content) and the email allowlist."""
    import httpx

    from orchestrator.api import build_api

    job_id = await submit(app, cv_pdf())
    await wait_done(app, job_id)
    api = build_api(app)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://admin") as client:
        o = (await client.get("/admin/overview")).json()
        assert o["jobs"]["by_status"].get("completed") == 1 and o["mode"] == "single"
        assert set(o["health"]) >= {"database", "llm", "embeddings", "clamav", "ontology"}
        assert o["health"]["database"]["ok"] and o["health"]["clamav"]["ok"] is False, "scanning is off in tests"
        assert "Jane" not in str(o), "no CV content in the overview"
        assert (await client.get("/admin/admins/check", params={"email": "Admin@Example.com"})).json() == {
            "allowed": False
        }
        assert (
            await client.post("/admin/admins", data={"email": " Admin@Example.com ", "added_by": "boot@x.org"})
        ).status_code == 201
        assert (await client.get("/admin/admins/check", params={"email": "admin@example.com"})).json() == {
            "allowed": True
        }
        assert [a["email"] for a in (await client.get("/admin/admins")).json()] == ["admin@example.com"]
        assert (await client.post("/admin/admins", data={"email": "not-an-email", "added_by": "x"})).status_code == 422
        assert (await client.delete("/admin/admins/admin@example.com")).status_code == 200
        assert (await client.delete("/admin/admins/admin@example.com")).status_code == 404


async def test_admin_app_reads_views_as_a_role_that_cannot_see_cv_data(app):
    """The admin app connects as pyfac_admin: the status views, the health snapshot and the allowlist; never profiles,
    task data or job documents. The orchestrator records its health without being asked (the admin app never wakes it)."""
    from orchestrator.admin import ensure_admin_role, record_health

    job_id = await submit(app, cv_pdf())
    await wait_done(app, job_id)
    await record_health(app, dt.datetime.now(dt.UTC))
    password = "ab" * 20
    await ensure_admin_role(app.pool, password)
    with pytest.raises(ValueError):
        await ensure_admin_role(app.pool, "not hex; DROP ROLE x")
    dsn = TEST_DSN.replace("://resume:resume@", f"://pyfac_admin:{password}@")
    conn = await asyncpg.connect(dsn, server_settings={"search_path": "resume_extractor,public"})
    try:
        counts = {r["status"]: r["n"] for r in await conn.fetch("SELECT status, n FROM admin_job_counts")}
        assert counts.get("completed") == 1
        snap = await conn.fetchrow(
            "SELECT mode, checks, student_failure_codes FROM health_snapshots WHERE id='orchestrator'"
        )
        assert snap["mode"] == "single" and "not_a_resume" in snap["student_failure_codes"]
        assert (
            await conn.fetchval("SELECT jsonb_typeof(checks) FROM health_snapshots") == "object"
        ), "stored as an object"
        assert await conn.fetchval("SELECT checks -> 'database' ->> 'ok' FROM health_snapshots") == "true"
        await conn.execute("INSERT INTO admin_users(email, added_by) VALUES('a@example.com', 'test')")
        assert await conn.fetchval("SELECT count(*) FROM admin_users") == 1
        assert await conn.fetchval("SELECT pipeline_version FROM admin_job_versions WHERE job_id=$1", job_id) == "test"
        for table in ("profiles", "task_payloads", "jobs", "tasks"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.fetch(f"SELECT * FROM {table} LIMIT 1")
    finally:
        await conn.close()


async def test_owner_reextraction_skips_the_gate_and_keeps_the_scan(app):
    """POST /admin/jobs/{id}/reextract (runtime.reextract_job): a CV refused as "not a resume" is read again from its
    stored file and finishes, the scan is not run again, and a CV being read or never scanned is refused."""
    app.llm.document_type = "not_resume"
    job_id = await submit(app, cv_pdf())
    job = await wait_done(app, job_id)
    assert (job["status"], job["error_code"]) == ("failed", "not_a_resume")
    async with app.pool.acquire() as conn:
        scanned_at = await conn.fetchval("SELECT finished_at FROM tasks WHERE job_id=$1 AND type='scan'", job_id)

    assert await app.reextract_job(job_id, "owner@example.com") is None
    assert await app.reextract_job(job_id, "owner@example.com") in ("busy", None), "running: refused, or already done"
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", (job["error_code"], job["error_detail"])
    async with app.pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT skip_gate, error_code, completed_at, pipeline_version FROM jobs WHERE id=$1", job_id
        )
        scans = await conn.fetch("SELECT finished_at FROM tasks WHERE job_id=$1 AND type='scan'", job_id)
        types = {r["type"] for r in await conn.fetch("SELECT type FROM tasks WHERE job_id=$1", job_id)}
        profile = await conn.fetchval("SELECT profile FROM profiles WHERE job_id=$1", job_id)
    assert row["skip_gate"] and row["error_code"] is None and row["completed_at"] is not None
    assert row["pipeline_version"] == app.settings.pipeline_version, "stamped with the version that read it again"
    assert [s["finished_at"] for s in scans] == [scanned_at], "the scan is kept, not run again"
    assert "cleanup" in types and profile["metadata"]["contact"]["full_name"] == "Jane Doe"

    unscanned = uuid.uuid4()
    async with app.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO jobs(id, source, status, pipeline_version, source_sha256, blob_key, content_type,
            size_bytes, deadline_at) VALUES($1,'api','failed','test',$2,$3,'application/pdf',1,now())""",
            unscanned,
            "0" * 64,
            f"quarantine/{unscanned}.pdf",
        )
    assert await app.reextract_job(unscanned, "owner@example.com") == "no_clean_file"
    assert await app.reextract_job(uuid.uuid4(), "owner@example.com") == "not_found"


async def test_owner_batch_reextraction_runs_behind_new_uploads(app):
    """runtime.reextract_jobs (POST /admin/jobs/reextract): every CV given, at batch priority with a deadline that grows
    with its place in the batch; unknown ids are counted, not fatal."""
    from orchestrator.runtime import REEXTRACT_BATCH_PRIORITY, REEXTRACT_BATCH_SPACING_S

    first, second = await submit(app, cv_pdf()), await submit(app, cv_pdf())
    assert (await wait_done(app, first))["status"] == (await wait_done(app, second))["status"] == "completed"
    counts = await app.reextract_jobs([first, second, first, uuid.uuid4()], "owner@example.com")
    assert counts == {"started": 2, "not_found": 1}, "a repeated id counts once"
    async with app.pool.acquire() as conn:
        rows = {
            r["id"]: r
            for r in await conn.fetch(
                "SELECT id, priority, deadline_at - now() AS left FROM jobs WHERE id = ANY($1::uuid[])", [first, second]
            )
        }
    assert rows[first]["priority"] == rows[second]["priority"] == REEXTRACT_BATCH_PRIORITY
    gap = (rows[second]["left"] - rows[first]["left"]).total_seconds()
    assert REEXTRACT_BATCH_SPACING_S - 30 < gap < REEXTRACT_BATCH_SPACING_S + 30, "the later one has more time"
    for job in (first, second):
        assert (await wait_done(app, job))["status"] == "completed"


async def test_clamav_still_loading_after_a_wake_is_starting_not_down(app, monkeypatch):
    """ClamAV starts with the extractor (at every wake) and loads its signatures for ~15 s: a failed ping in the first
    minutes is recorded as starting (the admin app shows it amber, not as a problem); later it is a failure."""
    import orchestrator.admin as admin

    async def fake_health(_app):
        return {"database": {"ok": True}, "clamav": {"ok": False, "detail": "no PONG (starting, or down)"}}

    monkeypatch.setattr(admin, "health", fake_health)
    monkeypatch.setattr(app.settings, "scan_mode", "clamd")
    now = dt.datetime.now(dt.UTC)
    fresh = await admin.record_health(app, now - dt.timedelta(seconds=20))
    assert fresh["clamav"]["starting"] is True and "starting" in fresh["clamav"]["detail"]
    async with app.pool.acquire() as conn:
        stored = await conn.fetchval("SELECT checks FROM health_snapshots WHERE id='orchestrator'")
    assert stored["clamav"]["starting"] is True, "what the admin app reads"
    late = await admin.record_health(app, now - dt.timedelta(seconds=admin.CLAMAV_STARTUP_S + 60))
    assert "starting" not in late["clamav"] and late["clamav"]["ok"] is False, "minutes after a wake: down"


async def test_spoken_language_concepts_are_those_under_esco_languages(app):
    """English (a language) and "write Arabic" (a use of one) sit under ESCO's language group; Python does not."""
    esco = "http://data.europa.eu/esco/skill/"
    async with app.pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO concepts(uri, namespace, kind) VALUES($1, 'esco', $2)",
            [
                (LANGUAGE_PILLAR, "SkillGroup"),
                (f"{esco}languages", "SkillGroup"),
                (f"{esco}en", "Knowledge"),
                (f"{esco}write-ar", "Skill"),
                (f"{esco}py", "Knowledge"),
            ],
        )
        await conn.executemany(
            "INSERT INTO concept_relations(subject, predicate, object) VALUES($1, 'BROADER', $2)",
            [
                (f"{esco}languages", LANGUAGE_PILLAR),
                (f"{esco}en", f"{esco}languages"),
                (f"{esco}write-ar", LANGUAGE_PILLAR),
            ],
        )
        found = await spoken_language_concepts(conn, [f"{esco}en", f"{esco}write-ar", f"{esco}py"])
    assert found == {f"{esco}en": "Knowledge", f"{esco}write-ar": "Skill"}


async def test_alike_skills_are_the_other_members_of_a_group(app):
    """orchestrator.ontology.alike_names, the place step's third guard: Firebase and Supabase are both
    backend-as-a-service platforms (a group of the local vocabulary); the group itself is not one of them, and a
    skill in no group has none."""
    from orchestrator.ontology import alike_names

    async with app.pool.acquire() as conn:
        names = await alike_names(conn, ["custom:it:firebase", "custom:it:fastapi"])
    assert "Supabase" in names["custom:it:firebase"]
    assert not any("backend-as-a-service" in n for n in names["custom:it:firebase"])
    assert "custom:it:fastapi" not in names
