"""FROZEN, optional (PLAN.md): no new features; to be deleted once our own matching ships. TalentMatch is an
inspiration, not a dependency; our CandidateProfile is the contract.

Export in TalentMatch's format (README §13): our result as TalentMatch's Phase 1 document + Phase 2 profile JSON, so
its phase 3 (graph) and phases 5–6 (matching, evaluation) run unchanged on what the laptops extracted.

Contract with talent-matcher modules/phase3/graph.py: every evidence span must satisfy
full_text[start:end] == quote, so all quotes are located in `full_text` with the literal matcher."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from core.evidence import find_evidence, strip_line_numbers

PREDICATES = {
    "Skill": "HAS_SKILL",
    "Project": "HAS_PROJECT",
    "Education": "HAS_EDUCATION",
    "Experience": "HAS_EXPERIENCE",
    "Certification": "HAS_CERTIFICATION",
    "Language": "SPEAKS_LANGUAGE",
    "Interest": "HAS_INTEREST",
}


def _span(full_text: str, quote: str) -> dict | None:
    span = find_evidence(full_text, quote) if quote and quote.strip() else None
    return {"quote": span.quote, "start": span.start, "end": span.end} if span else None


def build_export(
    *, job: dict, profile: dict, numbered_text: str, ingest_out: dict, extract_outputs: list[dict], model: str
) -> dict:
    full_text = strip_line_numbers(numbered_text)
    lines = full_text.split("\n")
    doc_id = job["source_sha256"]
    gate = profile["gate"]
    pages = []
    for p in ingest_out["text"]["pages"]:
        a, b = p.get("first_line"), p.get("last_line")
        pages.append(
            {
                "page_number": p["page_number"],
                "text": "\n".join(lines[a - 1 : b]) if a else "",
                "extraction_method": p["extraction_method"],
                "ocr_confidence": p.get("ocr_confidence"),
                "regions": [],
                "warnings": p.get("warnings", []),
                "needs_ocr": p.get("needs_ocr", False),
                "blank": p["extraction_method"] == "blank",
            }
        )
    accepted = gate["document_type"] == "resume" and gate["confidence"] >= 0.8
    phase1 = {
        "document_id": doc_id,
        "filename": f"{job['id']}.{'docx' if 'word' in job['content_type'] else 'pdf'}",
        "format": "docx" if "word" in job["content_type"] else "pdf",
        "file_size_bytes": job["size_bytes"],
        "sha256": doc_id,
        "processed_at_utc": datetime.now(UTC).isoformat(),
        "page_count": ingest_out["text"].get("page_count"),
        "pages": pages,
        "full_text": full_text,
        "status": "success",
        "warnings": ingest_out["text"].get("warnings", []),
        "resume_verification": {
            "document_type": gate["document_type"],
            "confidence": gate["confidence"],
            "reason": gate["reason"],
            "signals": gate.get("signals", []),
            "status": "accepted" if accepted else "review_required",
            "method": "resume_extractor",
        },
    }

    candidate = f"candidate:{doc_id}"
    contact = profile["metadata"]["contact"]
    entities = [
        {
            "id": candidate,
            "type": "Candidate",
            "label": contact.get("full_name") or phase1["filename"],
            "attributes": {},
            "evidence": [],
        }
    ]
    relations: list[dict] = []
    fields = {"name": None, "email": None, "phone": None}
    for key, value in (
        ("name", contact.get("full_name")),
        ("email", contact.get("email")),
        ("phone", contact.get("phone")),
    ):
        ev = _span(full_text, value or "")
        if ev:
            fields[key] = ev["quote"]
            entities[0]["attributes"][key] = ev["quote"]
            entities[0]["evidence"].append(ev)
    lists = {
        k: [] for k in ("skills", "projects", "education", "experience", "certifications", "languages", "interests")
    }
    language_levels: dict[str, str] = {}

    def add(
        type_: str, label: str, quote: str, attributes: dict | None = None, parent: str | None = None
    ) -> str | None:
        ev = _span(full_text, quote) or _span(full_text, label)
        if not ev or not find_evidence(ev["quote"], label):
            return None
        identity = f"{doc_id}:{type_}:{label.casefold()}" + (
            f":{ev['start']}" if type_ in ("Project", "Education", "Experience", "Certification") else ""
        )
        ident = f"{type_.lower()}:{hashlib.sha256(identity.encode()).hexdigest()[:20]}"
        if not any(e["id"] == ident for e in entities):
            entities.append(
                {
                    "id": ident,
                    "type": type_,
                    "label": ev["quote"] if type_ == "Skill" else label,
                    "attributes": attributes or {},
                    "evidence": [ev],
                }
            )
        relations.append(
            {
                "subject": parent or candidate,
                "predicate": "USES_TECHNOLOGY" if parent else PREDICATES[type_],
                "object": ident,
                "evidence": [ev],
            }
        )
        return ident

    for out in extract_outputs:
        for seg in out["segments"]:
            d = seg["data"]
            seg_text = seg.get("_text", "")
            if seg["matter"] == "experience" and d:
                label = d.get("title") or d.get("company")
                if label and add("Experience", label, seg_text):
                    lists["experience"].append(label)
            elif seg["matter"] == "education" and d:
                label = d.get("degree") or d.get("institution")
                if label and add("Education", label, seg_text):
                    lists["education"].append(label)
            elif seg["matter"] == "projects" and d:
                pid = add("Project", d["name"], seg_text) if d.get("name") else None  # nameless: nothing to anchor
                if pid:
                    lists["projects"].append(d["name"])
                    for tech in d.get("technologies", []):
                        if find_evidence(seg_text, tech):
                            add("Skill", tech, tech, {"category": "technology"}, parent=pid)
            elif seg["matter"] == "certifications":
                for c in d.get("certifications", []):
                    if add("Certification", c["name"], c["name"]):
                        lists["certifications"].append(c["name"])
            elif seg["matter"] == "languages":
                # TalentMatch labels must be literal: use the language as written in the CV. A language we only
                # know by its English name (e.g. "French" for "Français") has no literal label and is skipped.
                for lang in d.get("languages", []):
                    label = next(
                        (w for w in (lang["language"], lang.get("raw")) if w and find_evidence(seg_text, w)), None
                    )
                    if label and add("Language", label, label, {"level": lang["raw"]} if lang.get("raw") else {}):
                        lists["languages"].append(label)
                        if lang.get("raw"):
                            language_levels[label] = lang["raw"]
            elif seg["matter"] == "interests":
                for item in d.get("items", []):
                    if add("Interest", item, item):
                        lists["interests"].append(item)

    for skill in profile["skills"]:
        quote = next(
            (m["evidence"] for m in skill["mentions"] if find_evidence(full_text, m["evidence"])), skill["name"]
        )
        label = next(
            (m["surface_form"] for m in skill["mentions"] if find_evidence(quote, m["surface_form"])), skill["name"]
        )
        attrs = {
            "category": skill["kind"],
            "concept_uri": skill.get("concept_uri"),
            "link_status": skill["link_status"],
            "link_method": skill["link_method"],
        }
        if add("Skill", label, quote, attrs) and label not in lists["skills"]:
            lists["skills"].append(label)

    phase2 = {
        "document_id": doc_id,
        "filename": phase1["filename"],
        "extraction_method": f"resume_extractor:{model}",
        **fields,
        **lists,
        "language_levels": language_levels,
        "extraction_diagnostics": {
            "pipeline_version": profile["pipeline_version"],
            "ontology_revision": profile.get("ontology_revision"),
            "esco_links": sum(1 for s in profile["skills"] if s.get("concept_uri")),
        },
        "entities": entities,
        "relations": relations,
        "warnings": profile.get("warnings", [])
        + ["Extracted by resume_extractor (fog); ESCO links included in skill attributes"],
    }
    return {"phase1": phase1, "phase2": phase2}


async def talentmatch_export(app, conn, job_id) -> dict:
    job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1", job_id)
    profile = await conn.fetchval("SELECT profile FROM profiles WHERE job_id=$1", job_id)
    text_enc = await conn.fetchval("SELECT text_enc FROM job_documents WHERE job_id=$1", job_id)
    if not (job and profile and text_enc):
        raise LookupError("job not completed, or its source text was purged by retention")
    numbered = app.vault.decrypt(text_enc)
    rows = await conn.fetch(
        """SELECT t.type, p.output FROM tasks t JOIN task_payloads p ON p.task_id=t.id
        WHERE t.job_id=$1 AND t.status='succeeded' AND (t.type='ingest' OR t.type LIKE 'extract.%')""",
        job_id,
    )
    ingest = next(r["output"] for r in rows if r["type"] == "ingest")
    lines = numbered.split("\n")
    extracts = []
    seg_ranges = {k: v.get("ranges") or [v["lines"]] for k, v in (profile.get("provenance") or {}).items()}
    for r in rows:
        if r["type"].startswith("extract."):
            out = r["output"]
            for seg in out["segments"]:
                ranges = seg_ranges.get(seg["segment_id"], [])
                seg["_text"] = strip_line_numbers("\n".join(l for a, b in ranges for l in lines[a - 1 : b]))
            extracts.append(out)
    model = (
        await conn.fetchval(
            """SELECT a.model FROM task_attempts a JOIN tasks t ON t.id=a.task_id
        WHERE t.job_id=$1 AND a.model IS NOT NULL LIMIT 1""",
            job_id,
        )
        or "unknown"
    )
    return build_export(
        job=dict(job), profile=profile, numbered_text=numbered, ingest_out=ingest, extract_outputs=extracts, model=model
    )
