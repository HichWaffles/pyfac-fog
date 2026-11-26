"""The job pipeline as the engine sees it (spec 01 §6): what to create next, inputs of tasks released by their
dependencies, and the internal (orchestrator-side) steps: scan, link_prepare, link_retrieve, finalize_skills,
persist. Everything else runs on a node (or on the orchestrator's local executor in single mode).

Phases: scan → ingest (file → text + split) → segment jobs (extract → embed.segment, each on its own) →
merge (node) → link_prepare → link_embed → link_retrieve → link_skills → finalize_skills → summarize ×3 and place →
embed.profile → persist."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

import asyncpg
import numpy as np

from core.cleanup import ESTABLISHMENT_KEYS, ESTABLISHMENTS, clean_fields
from core.cleanup import FIELDS as CLEANUP_FIELDS
from core.evidence import find_evidence, label_covers, normalize_label, spells_out, strip_line_numbers
from core.merge import (
    ACTIVITY_LABELS,
    Interval,
    Resolution,
    aggregate_skills,
    candidate_embed_texts,
    profile_digest,
    review_view,
    spoken_languages_out,
    summary_names,
)
from core.offers import lines_of, offer_embed_text, with_pages
from core.placement import apply_placements, carry_placements, place_input
from core.schemas.offers import OfferExtractInput, OfferExtractOutput, OfferSplitResult
from core.schemas.profile import CandidateProfile, ProfileReview, Summaries
from core.schemas.skills import LinkCandidate
from core.schemas.tasks import (
    ACTIVITY_MATTERS,
    ENTRY_EMBED_MATTERS,
    CleanupFields,
    CleanupInput,
    CleanupOutput,
    EmbedInput,
    EmbedItem,
    ExtractInput,
    IngestOutput,
    LinkCandidateDoc,
    LinkDecision,
    LinkMentionInput,
    MergeInput,
    OneShotLLM,
    PlaceOutput,
    ReviewInput,
    SplitLLM,
    SummarizeInput,
    SummarizeOutput,
)
from core.schemas.text import ExtractTextInput, SourceFile
from core.segmentation import batch_segments, build_segments, check_split
from core.text.active_content import docx_findings
from core.text.file_type import DOCX_MIME
from orchestrator import ontology
from orchestrator.clamav import ScanUnavailable, scan_bytes, wait_ready
from orchestrator.store import TERMINAL, NewTask, outputs, task_id

GATE_MIN_CONF = 0.80
# Part of every cached link decision's key: bump it when core/prompts/link_validation.md changes, so earlier decisions
# are judged again. v5 (2026-10-15): worked examples, after the judge accepted "Autonomy" → "perform manual work
# autonomously" and a student's name as skills at confidence ≥ 0.9.
VALIDATOR_VERSION = "equivalence-v5"
LINK_QUERY_CONTEXT = 160


class TaskFailure(Exception):
    """An internal step failed for a reason that must not be retried (e.g. malware)."""

    def __init__(self, code: str, detail: str = "", retry: bool = False):
        super().__init__(detail or code)
        self.code, self.detail, self.retry = code, detail or code, retry


@dataclass
class Fail:
    code: str
    detail: str


# ── Planning ───────────────────────────────────────────────────────────


def _by_type(tasks: list[asyncpg.Record]) -> dict[str, list[asyncpg.Record]]:
    out: dict[str, list] = {}
    for t in tasks:
        out.setdefault(
            t["type"].split(".")[0] if t["type"].startswith(("extract.", "summarize.")) else t["type"], []
        ).append(t)
    return out


def _done(group: list) -> bool:
    return bool(group) and all(t["status"] in TERMINAL for t in group)


def _ok(group: list) -> bool:
    return bool(group) and all(t["status"] == "succeeded" for t in group)


async def plan(
    app, conn: asyncpg.Connection, job: asyncpg.Record, tasks: list[asyncpg.Record]
) -> list[NewTask] | Fail | None:
    """Returns the tasks to create now, a job failure, or None (nothing to do yet)."""
    job_id = str(job["id"])
    by = _by_type(tasks)
    if job["profile"] == "relink":
        return await plan_relink(conn, job, by, app.settings.embed_model)
    if not tasks:
        return [NewTask(task_id(job_id, "scan"), "scan", "scan", "internal", {})]

    scan = by.get("scan", [])
    if _done(scan) and not _ok(scan):
        code = scan[0]["last_error"] or "scan_unavailable"
        return Fail(code.split(":")[0], code)
    if _ok(scan) and "ingest" not in by:
        return [ingest_task(app, job)]

    ingest = by.get("ingest", [])
    if _done(ingest) and not _ok(ingest):
        err = (ingest[0]["last_error"] or "text_extraction_failed").split(":")[0]
        return Fail(err if err in DOCUMENT_ERRORS else "text_extraction_failed", ingest[0]["last_error"] or err)

    if job["profile"] == "offers":
        return await plan_offers(app, conn, job, by) if _ok(ingest) else None

    split, text_ready = None, _ok(ingest)
    if text_ready and job["profile"] == "one_shot":
        # The single-LLM baseline (README §17): the whole numbered text in one call, no split, no segment jobs.
        if "one_shot" not in by:
            text = app.vault.decrypt(
                await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job["id"])
            )
            return [
                NewTask(
                    task_id(job_id, "one_shot"),
                    "one_shot",
                    "ingest",
                    "llm",
                    {"numbered_text": text},
                    requirements={"pii": True},
                    est_work_units=len(text) / 3.5,
                )
            ]
    elif text_ready:
        out = IngestOutput.model_validate((await outputs(conn, job_id, "ingest"))[0]["output"] | {"text": _EMPTY_TEXT})
        split = out.split
        line_count = await conn.fetchval("SELECT line_count FROM job_documents WHERE job_id=$1", job["id"])
        if split is not None and not check_split(split, line_count).ok:
            split = None  # never trust a node's split blindly
        if split is None:
            seg = by.get("segment", [])
            if not seg:
                text = app.vault.decrypt(
                    await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job["id"])
                )
                return [
                    NewTask(
                        task_id(job_id, "segment"),
                        "segment",
                        "ingest",
                        "llm",
                        {"numbered_text": text},
                        requirements={"pii": True},
                        est_work_units=len(text) / 3.5,
                    )
                ]
            if _done(seg) and not _ok(seg):
                if "one_shot" not in by:
                    text = app.vault.decrypt(
                        await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job["id"])
                    )
                    return [
                        NewTask(
                            task_id(job_id, "one_shot"),
                            "one_shot",
                            "ingest",
                            "llm",
                            {"numbered_text": text},
                            requirements={"pii": True},
                            est_work_units=len(text) / 3.5,
                        )
                    ]
            elif _ok(seg):
                split = SplitLLM.model_validate((await outputs(conn, job_id, "segment"))[0]["output"]["split"])
            else:
                return None

    one_shot = by.get("one_shot", [])
    if one_shot and _done(one_shot) and not _ok(one_shot):
        return Fail("extraction_failed", "split and one-shot extraction both failed")

    if split is not None:
        # A re-extraction the owner asked for in the admin app (skip_gate) goes on even when the gate says no.
        if split.document_type == "not_resume" and split.gate_confidence >= GATE_MIN_CONF and not job["skip_gate"]:
            return Fail("not_a_resume", split.gate_reason[:300])
        if "extract" not in by:
            text = app.vault.decrypt(
                await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job["id"])
            )
            return segment_jobs(job_id, split, text)

    if ("extract" in by or _ok(one_shot)) and "merge" not in by:
        phase_b = by.get("extract", []) + by.get("embed.segment", [])
        if _ok(one_shot) or _done(phase_b):
            if by.get("extract") and all(t["status"] != "succeeded" for t in by["extract"]):
                return Fail("extraction_failed", "every segment failed")
            return [await merge_task(app, conn, job)]

    merge = by.get("merge", [])
    if _done(merge) and not _ok(merge):
        return Fail("internal_error", merge[0]["last_error"] or "merge failed")
    if _ok(merge) and "link_prepare" not in by:
        return [NewTask(task_id(job_id, "link_prepare"), "link_prepare", "finalize", "internal", {})]
    linking = await _plan_linking(conn, job_id, by, "link_prepare", app.settings.embed_model)
    if linking is not None:
        return linking

    fin = by.get("finalize_skills", [])
    if _done(fin) and not _ok(fin):
        return Fail("internal_error", fin[0]["last_error"] or "finalize failed")
    if _ok(fin) and "summarize" not in by:
        profile = CandidateProfile.model_validate(
            (await outputs(conn, job_id, "finalize_skills"))[0]["output"]["profile"]
        )
        new = [
            NewTask(
                task_id(job_id, f"summarize.{k}"),
                f"summarize.{k}",
                "finalize",
                "llm",
                SummarizeInput(kind=k, digest=profile_digest(profile, k), names=summary_names(profile, k)).model_dump(),
                est_work_units=900,
            )
            for k in ("experience", "activity", "profile")
        ]
        if place := await place_task(app, conn, job, profile):
            new.append(place)
        return new

    if _done(by.get("summarize", [])) and "embed.profile" not in by:
        items = await profile_embed_items(conn, job_id)
        new = [
            NewTask(
                task_id(job_id, "embed.profile"),
                "embed.profile",
                "finalize",
                "embed",
                EmbedInput(items=items).model_dump(),
                est_work_units=max(1, len(items)),
            )
        ]
        if app.settings.review_profiles:
            new.append(await review_task(app, conn, job))
        return new

    emb = by.get("embed.profile", [])
    if _done(emb) and not _ok(emb):
        return Fail("embedding_failed", emb[0]["last_error"] or "embedding failed")
    review = by.get("review", [])
    # The last model step: contact and school fields tidied (core/cleanup.py). A failed cleanup is no failure: the
    # profile is stored with the code layer's cleaning only.
    cleanup = by.get("cleanup", [])
    place = by.get("place", [])
    if (
        _ok(emb)
        and (not review or _done(review))
        and (not place or _done(place))
        and not cleanup
        and "persist" not in by
    ):
        return [await cleanup_task(conn, job)]
    if _ok(emb) and "persist" not in by and (not review or _done(review)) and _done(cleanup):
        return [NewTask(task_id(job_id, "persist"), "persist", "finalize", "internal", {})]
    per = by.get("persist", [])
    if _done(per) and not _ok(per):
        return Fail("internal_error", per[0]["last_error"] or "persist failed")
    return None


async def _plan_linking(
    conn: asyncpg.Connection, job_id: str, by: dict, prepare_type: str, embed_model: str
) -> list[NewTask] | Fail | None:
    """link_embed → link_retrieve → link_skills → finalize_skills, after `prepare_type` (link_prepare for CV
    jobs, relink_prepare for relink jobs) produced the exact matches and the queries (spec 01 §6.5)."""
    prepare = by.get(prepare_type, [])
    if _done(prepare) and not _ok(prepare):
        return Fail("internal_error", prepare[0]["last_error"] or f"{prepare_type} failed")
    if _ok(prepare) and "link_embed" not in by and "finalize_skills" not in by:
        merged = await merged_output(conn, job_id)
        if merged["queries"]:
            return [
                NewTask(
                    task_id(job_id, "link_embed"),
                    "link_embed",
                    "finalize",
                    "embed",
                    EmbedInput(
                        items=[
                            EmbedItem(id=q["key"], text=ontology.query_text(embed_model, q["query"]))
                            for q in merged["queries"]
                        ]
                    ).model_dump(),
                    est_work_units=len(merged["queries"]),
                )
            ]
        return [NewTask(task_id(job_id, "finalize_skills"), "finalize_skills", "finalize", "internal", {})]

    link_embed = by.get("link_embed", [])
    if _done(link_embed) and "link_retrieve" not in by and "finalize_skills" not in by:
        if _ok(link_embed):
            return [NewTask(task_id(job_id, "link_retrieve"), "link_retrieve", "finalize", "internal", {})]
        return [NewTask(task_id(job_id, "finalize_skills"), "finalize_skills", "finalize", "internal", {})]

    retrieve = by.get("link_retrieve", [])
    if _done(retrieve) and "link_skills" not in by and "finalize_skills" not in by:
        batches = (await outputs(conn, job_id, "link_retrieve"))[0]["output"]["batches"] if _ok(retrieve) else []
        if batches:
            return [
                NewTask(
                    task_id(job_id, "link_skills", chunk=i),
                    "link_skills",
                    "finalize",
                    "llm",
                    b,
                    est_work_units=sum(len(m["context"]) for m in b["mentions"]) / 3.5 + 900,
                )
                for i, b in enumerate(batches)
            ]
        return [NewTask(task_id(job_id, "finalize_skills"), "finalize_skills", "finalize", "internal", {})]

    if _done(by.get("link_skills", [])) and "finalize_skills" not in by:
        return [NewTask(task_id(job_id, "finalize_skills"), "finalize_skills", "finalize", "internal", {})]
    return None


async def plan_relink(
    conn: asyncpg.Connection, job: asyncpg.Record, by: dict, embed_model: str
) -> list[NewTask] | Fail | None:
    """A relink job (spec 01 §6.6): relink_prepare → the linking chain → embed.relink (renamed skills only) →
    relink_apply. No file, no OCR, no split, no extraction."""
    job_id = str(job["id"])
    if not by:
        return [NewTask(task_id(job_id, "relink_prepare"), "relink_prepare", "finalize", "internal", {})]
    linking = await _plan_linking(conn, job_id, by, "relink_prepare", embed_model)
    if linking is not None:
        return linking
    fin = by.get("finalize_skills", [])
    if _done(fin) and not _ok(fin):
        return Fail("internal_error", fin[0]["last_error"] or "finalize failed")
    apply = [NewTask(task_id(job_id, "relink_apply"), "relink_apply", "finalize", "internal", {})]
    if _ok(fin) and "embed.relink" not in by and "relink_apply" not in by:
        items = await relink_embed_items(conn, job)
        if items:
            return [
                NewTask(
                    task_id(job_id, "embed.relink"),
                    "embed.relink",
                    "finalize",
                    "embed",
                    EmbedInput(items=items).model_dump(),
                    est_work_units=len(items),
                )
            ]
        return apply
    if _done(by.get("embed.relink", [])) and "relink_apply" not in by:
        return apply
    done = by.get("relink_apply", [])
    if _done(done) and not _ok(done):
        return Fail("internal_error", done[0]["last_error"] or "relink_apply failed")
    return None


DOCUMENT_ERRORS = {
    "corrupt_document",
    "encrypted_document",
    "active_content",
    "too_many_pages",
    "document_too_long",
    "empty_document",
}
# The only failures a student hears about: the document itself is the problem (not a CV, malicious, unreadable), or
# its file is gone so only a new upload can help. Every other failure is ours: the job is retried, never failed
# (runtime.py: _system_failure).
STUDENT_FAILURES = DOCUMENT_ERRORS | {"not_a_resume", "malware_detected", "upload_missing"}
_EMPTY_TEXT = {
    "source_sha256": "0" * 64,
    "format": "pdf",
    "numbered_text": "L001: -",
    "line_count": 1,
    "pages": [],
    "status": "success",
    "ocr_used": False,
}


def ingest_limits(settings, profile: str) -> tuple[int, int]:
    """(max pages, max lines) a document of this profile may have: the ingest task is given them and its output is
    checked against them, so the two cannot disagree."""
    if profile == "offers":  # a PFE book runs longer than a CV
        return max(settings.max_pages, settings.offer_max_pages), max(settings.max_lines, settings.offer_max_lines)
    return settings.max_pages, settings.max_lines


def max_file_bytes(settings, profile: str) -> int:
    return (
        max(settings.max_file_bytes, settings.offer_max_file_bytes) if profile == "offers" else settings.max_file_bytes
    )


def job_deadline_s(settings, profile: str) -> int:
    """A job's safety-net deadline: a PFE book of many projects takes longer than any CV."""
    return max(settings.job_deadline_s, settings.offer_deadline_s) if profile == "offers" else settings.job_deadline_s


def ingest_task(app, job: asyncpg.Record) -> NewTask:
    s = app.settings
    inp = ExtractTextInput(
        source=SourceFile(
            path="FetchSource",
            content_type=job["content_type"],
            size_bytes=job["size_bytes"],
            sha256=job["source_sha256"],
        ),
        ocr_languages=[l for l in s.ocr_languages.split(",") if l],
    )
    inp.limits.max_pages, inp.limits.max_lines = ingest_limits(s, job["profile"])
    inp.split = job["profile"] not in ("one_shot", "offers")
    pii = job["profile"] != "offers"
    return NewTask(
        task_id(str(job["id"]), "ingest"),
        "ingest",
        "ingest",
        "document",
        inp.model_dump(),
        requirements={"pii": pii, "content_type": job["content_type"]},
        est_work_units=job["size_bytes"] / 1_048_576,
    )


async def plan_offers(app, conn: asyncpg.Connection, job: asyncpg.Record, by: dict) -> list[NewTask] | Fail | None:
    """A job posting or PFE book (profile `offers`, core/offers.py): split into offers, one reading per offer, their
    vectors, stored. No personal data: any node may take every step."""
    job_id = str(job["id"])
    split_tasks = by.get("offer_split", [])
    if not split_tasks:
        text = app.vault.decrypt(await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job["id"]))
        ingested = IngestOutput.model_validate(
            (await outputs(conn, job_id, "ingest"))[0]["output"] | {"text": _EMPTY_TEXT}
        )
        pages = [(p.page_number, p.first_line, p.last_line) for p in (ingested.text.pages or [])]
        return [
            NewTask(
                task_id(job_id, "offer_split"),
                "offer_split",
                "ingest",
                "llm",
                {"numbered_text": with_pages(text, pages) if len(pages) > 1 else text},
                requirements={"pii": False},
                est_work_units=len(text) / 3.5,
            )
        ]
    if _done(split_tasks) and not _ok(split_tasks):
        return Fail("extraction_failed", split_tasks[0]["last_error"] or "the document could not be split into offers")
    if not _ok(split_tasks):
        return None
    if "offer_extract" not in by:
        text = app.vault.decrypt(await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job["id"]))
        split = OfferSplitResult.model_validate((await outputs(conn, job_id, "offer_split"))[0]["output"]).split
        context = lines_of(text, split.context)
        tasks = []
        for i, offer in enumerate(split.offers, 1):
            own = lines_of(text, offer.ranges)
            inp = OfferExtractInput(
                ref=offer.ref, title=offer.title, organization=split.organization, context_text=context, offer_text=own
            )
            tasks.append(
                NewTask(
                    task_id(job_id, "offer_extract", f"o{i:02d}"),
                    "offer_extract",
                    "extract",
                    "llm",
                    inp.model_dump(),
                    segment_id=f"o{i:02d}",
                    requirements={"pii": False},
                    est_work_units=(len(context) + len(own)) / 3.5,
                )
            )
        return tasks
    extracts = by["offer_extract"]
    if not _done(extracts):
        return None
    if not any(t["status"] == "succeeded" for t in extracts):
        return Fail("extraction_failed", "no offer could be read")
    if "embed.offer" not in by:
        items = [
            EmbedItem(id=r["segment_id"], text=offer_embed_text(OfferExtractOutput.model_validate(r["output"]).offer))
            for r in await outputs(conn, job_id, "offer_extract")
            if r["status"] == "succeeded"
        ]
        return [
            NewTask(
                task_id(job_id, "embed.offer"),
                "embed.offer",
                "finalize",
                "embed",
                EmbedInput(items=items).model_dump(),
                est_work_units=max(1, len(items)),
            )
        ]
    if _done(by["embed.offer"]) and "offer_persist" not in by:
        # Stored even without vectors (embedding failed): the recruiting site embeds an offer itself then.
        return [NewTask(task_id(job_id, "offer_persist"), "offer_persist", "finalize", "internal", {})]
    persist = by.get("offer_persist", [])
    if _done(persist) and not _ok(persist):
        return Fail("internal_error", persist[0]["last_error"] or "storing the offers failed")
    return None


async def run_offer_persist(app, conn: asyncpg.Connection, job: asyncpg.Record) -> dict:
    """The offers read in a document, stored (migration 0015): each requirement linked to the ontology by exact
    label (as a search's skills are), the vector of its text, what code dropped from its reading."""
    job_id = str(job["id"])
    split = OfferSplitResult.model_validate((await outputs(conn, job_id, "offer_split"))[0]["output"]).split
    vectors, model = {}, None
    for r in await outputs(conn, job_id, "embed.offer"):
        if r["status"] == "succeeded":
            model = r["output"]["model"]
            vectors = r["output"]["vectors"]
    await conn.execute("DELETE FROM offers WHERE job_id=$1", job["id"])
    stored = 0
    for r in await outputs(conn, job_id, "offer_extract"):
        if r["status"] != "succeeded":
            continue
        out = OfferExtractOutput.model_validate(r["output"])
        offer = out.offer
        keys = [normalize_label(x.skill) for x in offer.requirements]
        exact = await ontology.exact_lookup(conn, keys) if keys else {}
        # A label that is only an alternative of several concepts takes the one it spells out, as recruiting's search
        # does (retrieval/skills.py): "OCR" is OCR software, not computer vision.
        maybe = sorted({u for h in exact.values() if h.status != "resolved" for u in h.candidates})
        preferred: dict[str, list[str]] = defaultdict(list)
        for row in (
            await conn.fetch(
                "SELECT concept_uri, normalized FROM concept_labels WHERE label_type = 'preferred' "
                "AND concept_uri = ANY($1::text[])",
                maybe,
            )
            if maybe
            else []
        ):
            preferred[row["concept_uri"]].append(row["normalized"])
        data = offer.model_dump(mode="json")
        for req, key in zip(data["requirements"], keys):
            hit = exact.get(key)
            if hit is not None and hit.status == "resolved":
                req["concept_uri"] = hit.concept_uri
                continue
            named = [u for u in (hit.candidates if hit else []) if spells_out(key, preferred.get(u, ()))]
            req["concept_uri"] = named[0] if len(named) == 1 else None
        vec = vectors.get(r["segment_id"])
        await conn.execute(
            """INSERT INTO offers(job_id, position, ref, title, organization, data, dropped, model, vec)
               VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
            job["id"],
            int(r["segment_id"][1:]),
            r["input"].get("ref") if r["input"] else None,
            offer.title,
            split.organization,
            data,
            out.dropped[:40],
            model if vec is not None else None,
            np.array(vec, dtype=np.float32) if vec is not None else None,
        )
        stored += 1
    return {"offers": stored, "organization": split.organization}


def segment_jobs(job_id: str, split: SplitLLM, text: str) -> list[NewTask]:
    """Phase B: one segment job per section/entry; small sections batched. An entry segment (job, degree, project,
    certification, activity) on its own gets a follow-up embed.segment step that waits for its extraction
    (dependency_mode 'succeeded'); batched ones, and extra entries found inside a segment, are embedded with the
    profile (profile_embed_items)."""
    segments = build_segments(split, text)
    new: list[NewTask] = []
    for group in batch_segments(segments):
        sid = group[0].segment_id
        ttype = "extract.batch" if len(group) > 1 else f"extract.{group[0].matter}"
        ext_id = task_id(job_id, ttype, sid)
        inp = ExtractInput(segments=group, cv_language=split.cv_language)
        new.append(
            NewTask(
                ext_id,
                ttype,
                "segments",
                "llm",
                inp.model_dump(),
                segment_id=sid,
                est_work_units=sum(len(s.numbered_text) for s in group) / 3.5 + 700,
            )
        )
        if len(group) == 1 and group[0].matter in ENTRY_EMBED_MATTERS:
            new.append(
                NewTask(
                    task_id(job_id, "embed.segment", sid),
                    "embed.segment",
                    "segments",
                    "embed",
                    None,
                    segment_id=sid,
                    depends_on=[ext_id],
                    est_work_units=1,
                )
            )
    return new


async def build_released_input(conn: asyncpg.Connection, task: asyncpg.Record) -> dict | None:
    """Inputs of tasks created before their dependencies finished (embed.segment)."""
    if task["type"] == "embed.segment":
        dep = await conn.fetchval("SELECT output FROM task_payloads WHERE task_id=$1", task["depends_on"][0])
        seg = (dep or {}).get("segments", [{}])[0]
        return EmbedInput(items=[EmbedItem(id=task["segment_id"], text=segment_embed_text(seg))]).model_dump()
    return None


def segment_embed_text(seg: dict) -> str:
    """An entry's vector text: its names and its own words (bullets, description, highlights), never the raw CV."""
    d, matter = seg.get("data") or {}, seg.get("matter")
    if matter == "experience":
        parts = (
            [" at ".join(x for x in (d.get("title"), d.get("company")) if x)]
            + (d.get("achievements") or [])
            + (d.get("responsibilities") or [])
        )
    elif matter == "education":
        parts = [" ".join(x for x in (d.get("degree"), d.get("field_of_study")) if x), d.get("institution") or ""] + (
            d.get("highlights") or []
        )
    elif matter == "certifications":
        parts = [" — ".join(x for x in (c.get("name"), c.get("issuer")) if x) for c in d.get("certifications", [])]
    elif matter in ACTIVITY_MATTERS:
        who = ", ".join(x for x in (d.get("role"), d.get("name"), d.get("organization")) if x)
        parts = [f"{ACTIVITY_LABELS.get(d.get('kind'), 'Activity')}: {who}", d.get("description") or ""] + (
            d.get("highlights") or []
        )
    else:
        parts = [d.get("name") or "", d.get("description") or ""] + (d.get("technologies") or [])
    return "\n".join(p for p in parts if p)[:2000] or "(empty)"


# ── Internal steps ─────────────────────────────────────────────────────


async def run_scan(app, conn: asyncpg.Connection, job: asyncpg.Record) -> dict:
    data = await app.blobs.get(job["blob_key"])
    if job["content_type"] == DOCX_MIME and (findings := docx_findings(data)):
        await app.blobs.delete(job["blob_key"])
        code = "corrupt_document" if findings in (["zip_bomb"], ["corrupt_container"]) else "active_content"
        raise TaskFailure(code, f"{code}: {', '.join(findings)}")
    if app.settings.scan_mode == "clamd":
        await wait_ready(app.settings.clamd_host, app.settings.clamd_port, app.settings.clamd_wait_s)
        try:
            result = await scan_bytes(data, app.settings.clamd_host, app.settings.clamd_port)
        except ScanUnavailable as exc:
            raise TaskFailure("scan_unavailable", str(exc), retry=True) from exc
        if not result.clean:
            await app.blobs.delete(job["blob_key"])
            raise TaskFailure("malware_detected", f"malware_detected: {result.signature}")
    extension = {DOCX_MIME: "docx", "text/plain": "txt"}.get(job["content_type"], "pdf")
    clean_key = f"clean/{job['id']}.{extension}"
    await app.blobs.move(job["blob_key"], clean_key)
    await conn.execute("UPDATE jobs SET blob_key=$2, updated_at=now() WHERE id=$1", job["id"], clean_key)
    return {"scanned": app.settings.scan_mode, "blob_key": clean_key}


async def _split_and_text(app, conn, job_id: str) -> tuple[SplitLLM | None, str, OneShotLLM | None]:
    text = app.vault.decrypt(await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job_id))
    ing = (await outputs(conn, job_id, "ingest"))[0]["output"]
    if ing.get("split") and check_split(SplitLLM.model_validate(ing["split"]), text.count("\n") + 1).ok:
        return SplitLLM.model_validate(ing["split"]), text, None
    seg = [r for r in await outputs(conn, job_id, "segment") if r["status"] == "succeeded"]
    if seg:
        return SplitLLM.model_validate(seg[0]["output"]["split"]), text, None
    one = [r for r in await outputs(conn, job_id, "one_shot") if r["status"] == "succeeded"]
    return None, text, OneShotLLM.model_validate(one[0]["output"]) if one else None


async def merge_task(app, conn: asyncpg.Connection, job: asyncpg.Record) -> NewTask:
    """Merge runs on a node like any other step: it gets every segment result (or the one_shot result) and
    returns one profile. No model call, so any node can take it."""
    job_id = str(job["id"])
    split, text, one = await _split_and_text(app, conn, job_id)
    extracted = (
        []
        if one is not None
        else [
            s
            for r in await outputs(conn, job_id, prefix="extract.")
            if r["status"] == "succeeded"
            for s in r["output"]["segments"]
        ]
    )
    inp = MergeInput(
        job_id=job_id,
        pipeline_version=job["pipeline_version"],
        source_sha256=job["source_sha256"],
        numbered_text=text,
        today=date.today().isoformat(),
        warnings=list(job["warnings"]),
        split=split if one is None else None,
        extracted=extracted,
        one_shot=one,
    )
    return NewTask(
        task_id(job_id, "merge"),
        "merge",
        "finalize",
        "compute",
        inp.model_dump(mode="json"),
        requirements={"pii": True},
        est_work_units=max(1, len(extracted)),
    )


async def merged_output(conn: asyncpg.Connection, job_id: str) -> dict:
    """The node's merge output plus the orchestrator's link_prepare output (exact matches and queries); for a
    relink job, relink_prepare's output, which has the same shape."""
    relink = [r["output"] for r in await outputs(conn, job_id, "relink_prepare") if r["status"] == "succeeded"]
    if relink:
        return relink[0]
    merged = (await outputs(conn, job_id, "merge"))[0]["output"]
    prepared = [r["output"] for r in await outputs(conn, job_id, "link_prepare") if r["status"] == "succeeded"]
    return merged | (prepared[0] if prepared else {})


async def run_link_prepare(app, conn: asyncpg.Connection, job: asyncpg.Record) -> dict:
    """Exact ontology matches for every mention, and a retrieval query for the rest (spec 01 §6.5). Needs the
    ontology tables, so it stays on the orchestrator."""
    job_id = str(job["id"])
    merged = (await outputs(conn, job_id, "merge"))[0]["output"]
    profile = CandidateProfile.model_validate(merged["profile"])
    if profile.job_id != job_id or profile.source_sha256 != job["source_sha256"]:
        raise TaskFailure("internal_error", "merge output belongs to another job")
    text = app.vault.decrypt(await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job["id"]))
    plain = strip_line_numbers(text)

    def context(first) -> str:
        span = find_evidence(plain, first.evidence)
        return (
            plain[max(0, span.start - LINK_QUERY_CONTEXT) : span.end + LINK_QUERY_CONTEXT] if span else first.evidence
        )

    return await _link_queries(conn, profile, context)


async def _link_queries(conn: asyncpg.Connection, profile: CandidateProfile, context_of) -> dict:
    mentions = [m for s in profile.skills for m in s.mentions]
    keys = sorted({normalize_label(m.surface_form) for m in mentions})
    exact = await ontology.exact_lookup(conn, keys)
    queries = []
    for key in keys:
        res = exact[key]
        if res.status == "resolved":
            continue
        group = [m for m in mentions if normalize_label(m.surface_form) == key]
        first = group[0]
        if len(key) <= 3 and first.kind != "technology":
            continue
        context = context_of(first)
        queries.append(
            {
                "key": key,
                "mention": first.surface_form,
                "kind": first.kind,
                "context": context,
                "query": f"Skill: {first.surface_form}\nCV context: {context}",
                "exact_candidates": res.candidates,
                "exact_status": res.status,
            }
        )
    return {"exact": {k: vars(v) for k, v in exact.items()}, "queries": queries}


async def run_relink_prepare(app, conn: asyncpg.Connection, job: asyncpg.Record) -> dict:
    """The stored profile's mentions against the current ontology. Query contexts come from the profile's
    link_state, so they match the original ones (and hit the decision cache) even after the raw text is purged."""
    row = await conn.fetchrow("SELECT profile, link_state FROM profiles WHERE job_id=$1", job["relink_of"])
    if row is None:
        raise TaskFailure("not_found", "the profile was erased")
    profile = CandidateProfile.model_validate(row["profile"])
    state = row["link_state"] or {}
    contexts = state.get("contexts", {})
    out = await _link_queries(conn, profile, lambda m: contexts.get(normalize_label(m.surface_form), m.evidence))
    return out | {
        "profile": row["profile"],
        "segment_dates": state.get("segment_dates", {}),
        "today": state.get("today", date.today().isoformat()),
    }


async def relink_embed_items(conn: asyncpg.Connection, job: asyncpg.Record) -> list[EmbedItem]:
    """Skill vectors exist only for unlinked skills: those still unlinked after relinking that have none yet. The
    candidate and skills vectors use the CV's words and the computed years, which relinking doesn't change."""
    fin = CandidateProfile.model_validate(
        (await outputs(conn, str(job["id"]), "finalize_skills"))[0]["output"]["profile"]
    )
    have = {
        r["ref"]
        for r in await conn.fetch("SELECT ref FROM embeddings WHERE job_id=$1 AND kind='skill'", job["relink_of"])
    }
    state = await conn.fetchval("SELECT link_state FROM profiles WHERE job_id=$1", job["relink_of"]) or {}
    return [
        item
        for item in unlinked_skill_items(fin.skills, state.get("contexts", {}))
        if item.id.split(":", 1)[1] not in have
    ]


async def run_relink_apply(app, conn: asyncpg.Connection, job: asyncpg.Record) -> dict:
    """One transaction: the new skills replace the old ones; mentions, experiences and summaries are untouched."""
    job_id, target = str(job["id"]), job["relink_of"]
    linked = CandidateProfile.model_validate((await outputs(conn, job_id, "finalize_skills"))[0]["output"]["profile"])
    row = await conn.fetchrow("SELECT profile, ontology_revision FROM profiles WHERE job_id=$1 FOR UPDATE", target)
    if row is None:
        raise TaskFailure("not_found", "the profile was erased")
    profile = CandidateProfile.model_validate(row["profile"])
    before = {s.name: s.concept_uri for s in profile.skills}
    carry_placements(profile.skills, linked.skills)
    profile.skills, profile.ontology_revision = linked.skills, linked.ontology_revision
    profile.linking_incomplete = linked.linking_incomplete
    await conn.execute(
        "UPDATE profiles SET profile=$2, ontology_revision=$3 WHERE job_id=$1",
        target,
        profile.model_dump(mode="json"),
        profile.ontology_revision,
    )
    await conn.execute("DELETE FROM profile_skills WHERE job_id=$1", target)
    await conn.executemany(
        """INSERT INTO profile_skills(job_id, name, kind, concept_uri, link_status, link_method, explicit,
               years_estimated, last_used, strength, confidence) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
           ON CONFLICT DO NOTHING""",
        [
            (
                target,
                s.name,
                s.kind,
                s.concept_uri,
                s.link_status,
                s.link_method,
                s.explicit,
                s.years_estimated,
                s.last_used,
                s.strength,
                s.confidence,
            )
            for s in profile.skills
        ],
    )
    names = [s.name for s in profile.skills if s.link_status != "resolved"]  # only unlinked skills keep a vector
    await conn.execute(
        "DELETE FROM embeddings WHERE job_id=$1 AND kind='skill' AND NOT (ref = ANY($2::text[]))", target, names
    )
    added = 0
    for r in await outputs(conn, job_id, "embed.relink"):
        if r["status"] == "succeeded":
            await conn.executemany(
                "INSERT INTO embeddings(job_id, kind, ref, model, vec) VALUES($1,'skill',$2,$3,$4)",
                [
                    (target, k.split(":", 1)[1], r["output"]["model"], np.array(v, dtype=np.float32))
                    for k, v in r["output"]["vectors"].items()
                ],
            )
            added += len(r["output"]["vectors"])
    after = {s.name: s.concept_uri for s in profile.skills}
    return {
        "profile_job": str(target),
        "from_revision": row["ontology_revision"],
        "to_revision": profile.ontology_revision,
        "skills": len(after),
        "changed": sum(1 for k, v in after.items() if before.get(k, "∅") != v)
        + sum(1 for k in before if k not in after),
        "embedded": added,
    }


def _cache_key(payload: dict) -> str:
    return hashlib.sha256(
        (VALIDATOR_VERSION + json.dumps(payload, sort_keys=True, ensure_ascii=False)).encode()
    ).hexdigest()


async def run_link_retrieve(app, conn: asyncpg.Connection, job: asyncpg.Record) -> dict:
    """Retrieval (pgvector top-k) + exact candidates + the technology identity rule. Mentions with a cached
    decision for the same candidate set are not validated again (spec 01 §6.5)."""
    job_id = str(job["id"])
    merged = await merged_output(conn, job_id)
    vectors = (await outputs(conn, job_id, "link_embed"))[0]["output"]["vectors"]
    tech_names = await ontology.technology_names(conn)
    model = app.settings.embed_model
    pending: list[dict] = []
    cached: dict[str, dict] = {}
    for q in merged["queries"]:
        found = (await ontology.retrieve(conn, [vectors[q["key"]]], model, app.settings.link_top_k))[0]
        uris = [r["concept_uri"] for r in found]
        uris += [u for u in q["exact_candidates"] if u not in uris]
        if q["kind"] == "technology":
            # A named tool may only link to a concept carrying its own name or a curated alias.
            identity = tech_names.get(ontology.technology_fingerprint(q["mention"]), set())
            uris = [u for u in uris if u in identity] + sorted(identity - set(uris))
        docs = await ontology.documents_for(conn, uris, model)
        candidates = [u for u in uris if u in docs][:6]
        if not candidates:
            continue
        payload = {"mention": q["mention"], "kind": q["kind"], "context": q["context"], "candidates": candidates}
        hit = await conn.fetchval("SELECT decision FROM link_decisions WHERE cache_key=$1", _cache_key(payload))
        if hit:
            cached[q["key"]] = {"decision": hit, "candidates": candidates}
        else:
            pending.append(
                LinkMentionInput(
                    key=q["key"],
                    mention=q["mention"],
                    kind=q["kind"],
                    context=q["context"],
                    candidates=[LinkCandidateDoc(concept_uri=u, document=docs[u]) for u in candidates],
                ).model_dump()
            )
    return {"batches": link_batches(pending, app.settings.link_batch, app.settings.link_batch_tokens), "cached": cached}


def link_batches(pending: list[dict], max_mentions: int, budget_tokens: int) -> list[dict]:
    """Groups link_skills mentions by estimated prompt size, not just count. Six candidate descriptions make a
    mention ≈ 1 000 tokens, and a prompt over the node's smallest context bucket makes Ollama reload the model with
    a bigger context, which on a 4 GB GPU spills to the CPU (one 8-mention batch took 231 s; benchmark 2026-10-13)."""
    from core.handlers import LINK_OUTPUT_TOKENS_PER_MENTION
    from core.prompts import link_prompt

    base = len(link_prompt()) / 3.8 + 128 + 200
    batches: list[dict] = []
    current, used = [], base
    for m in pending:
        cost = len(json.dumps(m, ensure_ascii=False)) / 3.8 + LINK_OUTPUT_TOKENS_PER_MENTION
        if current and (len(current) >= max_mentions or used + cost > budget_tokens):
            batches.append({"mentions": current})
            current, used = [], base
        current.append(m)
        used += cost
    if current:
        batches.append({"mentions": current})
    return batches


async def run_finalize_skills(app, conn: asyncpg.Connection, job: asyncpg.Record) -> dict:
    """Applies link decisions (equivalent ≥ LINK_MIN_CONF, URI among the offered candidates) and re-aggregates
    the mentions into canonical skills. Related or broader concepts never become skills."""
    job_id = str(job["id"])
    merged = await merged_output(conn, job_id)
    decided: dict[str, tuple[LinkDecision, list[str]]] = {}
    incomplete = any(r["status"] != "succeeded" for r in await outputs(conn, job_id, "link_embed"))
    retrieved = [r for r in await outputs(conn, job_id, "link_retrieve") if r["status"] == "succeeded"]
    for r in retrieved:
        for key, c in r["output"]["cached"].items():
            decided[key] = (LinkDecision.model_validate(c["decision"]), c["candidates"])
    for r in await outputs(conn, job_id, "link_skills"):
        if r["status"] != "succeeded":
            incomplete = True
            continue
        for m in r["input"]["mentions"]:
            key = m["key"]
            if key not in r["output"]["decisions"]:
                continue
            decision = LinkDecision.model_validate(r["output"]["decisions"][key])
            candidates = [c["concept_uri"] for c in m["candidates"]]
            decided[key] = (decision, candidates)
            payload = {"mention": m["mention"], "kind": m["kind"], "context": m["context"], "candidates": candidates}
            await conn.execute(
                """INSERT INTO link_decisions(cache_key, decision, model) VALUES($1,$2,$3)
                                  ON CONFLICT DO NOTHING""",
                _cache_key(payload),
                decision.model_dump(),
                r["output"].get("model", "?"),
            )

    resolutions: dict[str, Resolution] = {}
    for key, e in merged["exact"].items():
        if e["status"] == "resolved":
            resolutions[key] = Resolution(
                concept_uri=e["concept_uri"],
                preferred_label=None,
                status="resolved",
                method=e["method"],
                confidence=e["confidence"],
            )
    queries = {q["key"]: q for q in merged["queries"]}
    concept_labels = defaultdict(list)
    for row in await conn.fetch(
        """SELECT concept_uri, label FROM concept_labels WHERE concept_uri = ANY($1::text[])
            AND label_type IN ('preferred', 'alternative')""",
        [d.concept_uri for d, _ in decided.values() if d.concept_uri],
    ):
        concept_labels[row["concept_uri"]].append(row["label"])
    for key, (d, allowed) in decided.items():
        q = queries.get(key, {})
        covered = q.get("kind") != "competency" or label_covers(
            q.get("mention", key), concept_labels.get(d.concept_uri, [])
        )
        if (
            d.judgement == "equivalent"
            and d.concept_uri in allowed
            and d.confidence >= app.settings.link_min_conf
            and covered
        ):
            exact_status = merged["exact"].get(key, {}).get("status")
            resolutions[key] = Resolution(
                concept_uri=d.concept_uri,
                preferred_label=None,
                status="resolved",
                method="semantic_validated" if exact_status == "unresolved" else "exact_alias_validated",
                confidence=d.confidence,
            )
        else:
            resolutions[key] = Resolution(
                concept_uri=None,
                preferred_label=None,
                status="ambiguous" if d.judgement == "ambiguous" else "unresolved",
                method="semantic_review",
                confidence=0.0,
                candidates=[
                    LinkCandidate(concept_uri=u, judgement=d.judgement if u == d.concept_uri else None) for u in allowed
                ],
            )
    labels = await ontology.preferred_labels(conn, [r.concept_uri for r in resolutions.values() if r.concept_uri])
    for r in resolutions.values():
        if r.concept_uri:
            r.preferred_label = labels.get(r.concept_uri)

    profile = CandidateProfile.model_validate(merged["profile"])
    mentions = [m for s in profile.skills for m in s.mentions]
    intervals = {k: Interval(*v) for k, v in merged["segment_dates"].items()}
    skills = aggregate_skills(mentions, intervals, date.fromisoformat(merged["today"]), resolutions)
    spoken = await ontology.spoken_language_concepts(conn, [s.concept_uri for s in skills if s.concept_uri])
    profile.skills, profile.languages = spoken_languages_out(skills, spoken, profile.languages)
    profile.ontology_revision = await conn.fetchval("SELECT max(id) FROM ontology_revisions")
    profile.linking_incomplete = incomplete
    keys = {normalize_label(m.surface_form) for m in mentions}
    return {
        "profile": profile.model_dump(mode="json"),
        "linking": {
            "distinct_mentions": len(keys),
            "resolved_exact": sum(1 for k in keys if merged["exact"].get(k, {}).get("status") == "resolved"),
            "resolved_validated": sum(
                1 for r in resolutions.values() if r.method in ("semantic_validated", "exact_alias_validated")
            ),
            "validated_now": sum(len(r["input"]["mentions"]) for r in await outputs(conn, job_id, "link_skills")),
            "from_cache": sum(len(r["output"]["cached"]) for r in retrieved),
            "skills": len(profile.skills),
            "skills_linked": sum(1 for s in profile.skills if s.concept_uri),
        },
    }


# Candidate-level vectors (merge.candidate_embed_texts), stored with kind = the id and an empty ref.
CANDIDATE_VECTORS = ("candidate", "skills")


async def profile_embed_items(conn: asyncpg.Connection, job_id: str) -> list[EmbedItem]:
    """What is embedded for search once the profile is final:
    - `candidate` and `skills`: built from the summaries and the skills with their computed years and recency;
    - each summary;
    - each unlinked skill with its CV context (a linked skill is found by its ESCO concept: it needs no vector,
      and a bare label's vector was the same for every candidate);
    - each entry (job, degree, project, certification, activity) its segment step did not embed."""
    profile = CandidateProfile.model_validate((await outputs(conn, job_id, "finalize_skills"))[0]["output"]["profile"])
    summaries = Summaries()
    for r in await outputs(conn, job_id, prefix="summarize."):
        if r["status"] == "succeeded" and r["output"]["text"]:
            setattr(summaries, r["output"]["kind"], r["output"]["text"])
    items = [EmbedItem(id=f"summary.{kind}", text=text) for kind, text in summaries.model_dump().items() if text]
    items += [EmbedItem(id=key, text=text) for key, text in candidate_embed_texts(profile, summaries).items()]
    contexts = {q["key"]: q["context"] for q in (await merged_output(conn, job_id)).get("queries", [])}
    items += unlinked_skill_items(profile.skills, contexts)
    done = {r["segment_id"] for r in await outputs(conn, job_id, "embed.segment") if r["status"] == "succeeded"}
    for r in await outputs(conn, job_id, prefix="extract."):
        if r["status"] != "succeeded":
            continue
        for seg in r["output"]["segments"]:
            if seg["matter"] in ENTRY_EMBED_MATTERS and seg["segment_id"] not in done and seg.get("data"):
                items.append(EmbedItem(id=f"segment:{seg['segment_id']}", text=segment_embed_text(seg)))
    return items


def unlinked_skill_items(skills, contexts: dict[str, str]) -> list[EmbedItem]:
    """A vector for each skill not linked to the ontology, from the CV's word for it and where it appeared, so a
    search can still find "Odoo" or a niche tool by meaning. Stored as kind 'skill', ref = the skill's name."""
    out = []
    for s in skills:
        if s.link_status == "resolved":
            continue
        surface = s.mentions[0].surface_form if s.mentions else s.name
        context = contexts.get(normalize_label(surface)) or (s.mentions[0].evidence if s.mentions else "")
        text = f"Skill: {surface}" + (f"\nCV context: {context}" if context else "")
        out.append(EmbedItem(id=f"skill:{s.name}", text=text))
    return out


async def review_task(app, conn: asyncpg.Connection, job: asyncpg.Record) -> NewTask:
    """The profile (with its summaries) and the CV, for a node to check (prompt: core/prompts/review.md)."""
    job_id = str(job["id"])
    profile = CandidateProfile.model_validate((await outputs(conn, job_id, "finalize_skills"))[0]["output"]["profile"])
    for r in await outputs(conn, job_id, prefix="summarize."):
        if r["status"] == "succeeded":
            out = SummarizeOutput.model_validate(r["output"])
            setattr(profile.summaries, out.kind, out.text)
    text = app.vault.decrypt(await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job["id"]))
    inp = ReviewInput(numbered_text=text, profile_view=review_view(profile), as_of=date.today().isoformat())
    return NewTask(
        task_id(job_id, "review"),
        "review",
        "finalize",
        "llm",
        inp.model_dump(),
        requirements={"pii": True},
        est_work_units=(len(text) + len(inp.profile_view)) / 3.5 + 1000,
    )


async def place_task(app, conn: asyncpg.Connection, job: asyncpg.Record, profile: CandidateProfile) -> NewTask | None:
    """The technologies the CV only lists and its jobs and projects, for a node to place (core/placement.py,
    prompt place.md); None when there is nothing to place."""
    job_id = str(job["id"])
    data = {
        seg["segment_id"]: seg.get("data") or {}
        for r in await outputs(conn, job_id, prefix="extract.")
        if r["status"] == "succeeded"
        for seg in r["output"]["segments"]
    }
    text = app.vault.decrypt(await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job["id"]))
    alike = await ontology.alike_names(conn, [s.concept_uri for s in profile.skills if s.concept_uri])
    inp = place_input(profile.skills, profile.provenance, text, data, alike)
    if inp is None:
        return None
    return NewTask(
        task_id(job_id, "place"),
        "place",
        "finalize",
        "llm",
        inp.model_dump(),
        requirements={"pii": True},
        est_work_units=sum(len(e.text) for e in inp.entries) / 3.5 + 90 * len(inp.skills) + 600,
    )


def _cleanup_source(profile: CandidateProfile) -> dict[str, str | None]:
    contact, meta = profile.metadata.contact, profile.metadata
    return {f: getattr(meta if f == "institution" else contact, f) for f in CLEANUP_FIELDS}


async def cleanup_task(conn: asyncpg.Connection, job: asyncpg.Record) -> NewTask:
    """The profile's contact and school fields, for the model to tidy (core/cleanup.py, prompt cleanup.md)."""
    job_id = str(job["id"])
    profile = CandidateProfile.model_validate((await outputs(conn, job_id, "finalize_skills"))[0]["output"]["profile"])
    inp = CleanupInput(
        fields=CleanupFields(**_cleanup_source(profile)),
        cv_language=profile.metadata.cv_language,
        establishments=ESTABLISHMENTS,
    )
    return NewTask(
        task_id(job_id, "cleanup"),
        "cleanup",
        "finalize",
        "llm",
        inp.model_dump(),
        requirements={"pii": True},
        est_work_units=900,
    )


def apply_cleanup(profile: CandidateProfile, output: dict | None) -> None:
    """The cleaned fields onto the profile: the model's (already checked against the CV by the handler), else the
    code layer's own cleaning, so stray icons never reach the stored profile."""
    original = _cleanup_source(profile)
    if output:
        out = CleanupOutput.model_validate(output)
        fields, school = out.fields.model_dump(), out.establishment
    else:
        fields, school = clean_fields(original), None
    contact = profile.metadata.contact
    for f in CLEANUP_FIELDS:
        if f == "institution":
            profile.metadata.institution = fields[f]
        elif f == "full_name":
            contact.full_name = fields[f] or contact.full_name  # required: kept as extracted if nothing is left
        else:
            setattr(contact, f, fields[f])
    profile.metadata.establishment = school if school in ESTABLISHMENT_KEYS else None


async def run_persist(app, conn: asyncpg.Connection, job: asyncpg.Record) -> dict:
    job_id = str(job["id"])
    profile = CandidateProfile.model_validate((await outputs(conn, job_id, "finalize_skills"))[0]["output"]["profile"])
    cleaned = await outputs(conn, job_id, "cleanup")
    if cleaned and cleaned[0]["status"] != "succeeded":
        profile.warnings.append("cleanup_failed")
    apply_cleanup(profile, cleaned[0]["output"] if cleaned and cleaned[0]["status"] == "succeeded" else None)
    for r in await outputs(conn, job_id, "place"):
        if r["status"] == "succeeded":
            apply_placements(profile.skills, PlaceOutput.model_validate(r["output"]))
        else:
            profile.warnings.append("place_failed")
    summaries = Summaries()
    for r in await outputs(conn, job_id, prefix="summarize."):
        if r["status"] == "succeeded":
            out = SummarizeOutput.model_validate(r["output"])
            setattr(summaries, out.kind, out.text)
        else:
            profile.warnings.append(f"summary_failed: {r['type']}")
    profile.summaries = summaries
    for r in await outputs(conn, job_id, "review"):
        if r["status"] == "succeeded":
            profile.review = ProfileReview.model_validate(r["output"])
            profile.review_required = profile.review_required or profile.review.verdict == "major"
        else:
            profile.warnings.append("review_failed")
    vectors: dict[str, list[float]] = {}
    model = app.settings.embed_model
    for r in await outputs(conn, job_id, "embed.segment") + await outputs(conn, job_id, "embed.profile"):
        if r["status"] == "succeeded":
            model = r["output"]["model"]
            for k, v in r["output"]["vectors"].items():
                vectors[k if ":" in k or k.startswith("summary.") or k in CANDIDATE_VECTORS else f"segment:{k}"] = v
    await conn.execute("DELETE FROM profiles WHERE job_id=$1", job["id"])
    await conn.execute("DELETE FROM profile_skills WHERE job_id=$1", job["id"])
    await conn.execute("DELETE FROM skill_mentions WHERE job_id=$1", job["id"])
    await conn.execute("DELETE FROM embeddings WHERE job_id=$1", job["id"])
    merged = await merged_output(conn, job_id)
    link_state = {
        "segment_dates": merged["segment_dates"],
        "today": merged["today"],
        "contexts": {q["key"]: q["context"] for q in merged["queries"]},
    }
    await conn.execute(
        "INSERT INTO profiles(job_id, profile, ontology_revision, link_state) VALUES($1,$2,$3,$4)",
        job["id"],
        profile.model_dump(mode="json"),
        profile.ontology_revision,
        link_state,
    )
    await conn.executemany(
        """INSERT INTO profile_skills(job_id, name, kind, concept_uri, link_status, link_method, explicit,
               years_estimated, last_used, strength, confidence) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
           ON CONFLICT DO NOTHING""",
        [
            (
                job["id"],
                s.name,
                s.kind,
                s.concept_uri,
                s.link_status,
                s.link_method,
                s.explicit,
                s.years_estimated,
                s.last_used,
                s.strength,
                s.confidence,
            )
            for s in profile.skills
        ],
    )
    await conn.executemany(
        """INSERT INTO skill_mentions(job_id, surface_form, normalized, kind, evidence, explicit, confidence,
               source_stage, segment_id) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
        [
            (
                job["id"],
                m.surface_form,
                normalize_label(m.surface_form),
                m.kind,
                m.evidence,
                m.explicit,
                m.confidence,
                m.source_stage or "?",
                m.source_ref.segment_id if m.source_ref else None,
            )
            for s in profile.skills
            for m in s.mentions
        ],
    )
    await conn.executemany(
        "INSERT INTO embeddings(job_id, kind, ref, model, vec) VALUES($1,$2,$3,$4,$5)",
        [
            (
                job["id"],
                k.split(":")[0] if ":" in k else k,
                k.split(":", 1)[1] if ":" in k else "",
                model,
                np.array(v, dtype=np.float32),
            )
            for k, v in vectors.items()
        ],
    )
    return {"skills": len(profile.skills), "embeddings": len(vectors)}
