"""Skill ontology: ESCO 1.2.1 CSV import, local IT vocabulary, embedding index, and the linking lookups
(spec 01 §5.1, §6.5). Parsing rules are ported from talent-matcher modules/phase3/esco.py and custom.py."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import asyncpg
import numpy as np

from core.evidence import normalize_label
from core.llm.base import Embedder

SKILL_KINDS = ("Skill", "Knowledge", "Competence")
QUERY_INSTRUCTION = "Instruct: Retrieve the ESCO skill or technology that means the same as this CV skill.\nQuery: "
DOCUMENT_VERSION = "esco-bilingual-v1"


def query_text(model: str, name: str) -> str:
    """A CV skill as embedded to retrieve its concept: with QUERY_INSTRUCTION for a Qwen3 embedder, trained to read
    it, bare for any other. text-embedding-3-large reads the prefix as words: recall@5 of students' skill names went
    from 0.75 with it to 0.95 without (bench/embed_eval.py, 2026-10-28)."""
    return (QUERY_INSTRUCTION if "qwen" in model.lower() else "") + name


# ESCO's "language skills and knowledge" group: the human languages ("English", Knowledge) and using them
# ("understand spoken Arabic", Skill). Programming languages are under ICT, not here.
LANGUAGE_PILLAR = "http://data.europa.eu/esco/skill/e35a5936-091d-4e87-bafe-f264e55bd656"


def _values(value: str | None) -> list[str]:
    return [p.strip() for p in re.split(r"\r?\n|\s*\|\s*", value or "") if p.strip()]


def _uris(value: str | None) -> list[str]:
    return [p.strip() for p in re.split(r"[,\n|]", value or "") if p.strip()]


def _kind(row: dict) -> str:
    t = row.get("conceptType", "")
    if t == "KnowledgeSkillCompetence":
        return "Knowledge" if row.get("skillType") == "knowledge" else "Skill"
    return {"Occupation": "Occupation", "SkillGroup": "SkillGroup", "ISCOGroup": "ISCOGroup"}.get(t, "Skill")


def _csv_rows(archive: zipfile.ZipFile, name: str):
    csv.field_size_limit(16 * 1024 * 1024)
    with archive.open(name) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as text:
        yield from csv.DictReader(text)


async def _new_revision(conn: asyncpg.Connection, sources: list[dict]) -> int:
    return await conn.fetchval("INSERT INTO ontology_revisions(sources) VALUES($1) RETURNING id", sources)


async def import_esco(pool: asyncpg.Pool, zip_path: Path) -> dict:
    """Imports one ESCO CSV ZIP (one language). Skips it if its SHA-256 is unchanged."""
    zip_path = Path(zip_path).resolve()
    digest = sha256(zip_path.read_bytes()).hexdigest()
    with zipfile.ZipFile(zip_path) as archive:
        files = {Path(n).name: n for n in archive.namelist() if n.lower().endswith(".csv")}
        languages = sorted({m.group(1) for n in files if (m := re.fullmatch(r"skills_([a-z]{2})\.csv", n))})
        if len(languages) != 1:
            raise ValueError(f"{zip_path.name}: expected one skills_LANG.csv, found {languages}")
        lang = languages[0]
        source_id = f"esco:{lang}"
        async with pool.acquire() as conn:
            if await conn.fetchval("SELECT sha256 FROM ontology_sources WHERE id=$1", source_id) == digest:
                return {"source": source_id, "status": "unchanged"}

        concepts: dict[str, tuple[str, str]] = {}  # uri → (namespace, kind)
        labels: list[tuple] = []
        descriptions: dict[str, str] = {}
        relations: set[tuple[str, str, str]] = set()

        def concept(uri: str, kind: str) -> None:
            ns = "esco" if "/esco/" in uri else "external"
            if uri not in concepts or concepts[uri][1] in ("Reference",):
                concepts[uri] = (ns, kind)

        for stem in ("skills", "occupations", "skillGroups"):
            name = f"{stem}_{lang}.csv"
            if name not in files:
                continue
            for row in _csv_rows(archive, files[name]):
                uri = row.get("conceptUri")
                if not uri:
                    continue
                concept(uri, _kind(row))
                if pref := (row.get("preferredLabel") or "").strip():
                    labels.append((uri, lang, pref, "preferred", normalize_label(pref), source_id))
                for key, label_type in (("altLabels", "alternative"), ("hiddenLabels", "hidden")):
                    for label in _values(row.get(key)):
                        labels.append((uri, lang, label, label_type, normalize_label(label), source_id))
                if row.get("description"):
                    descriptions[uri] = row["description"]
                for parent in _uris(row.get("broaderConceptUri")):
                    concept(parent, "SkillGroup")
                    relations.add((uri, "BROADER", parent))
        for stem, (a, b, pred) in {
            "skillSkillRelations": ("originalSkillUri", "relatedSkillUri", "RELATED_{}"),
            "occupationSkillRelations": ("occupationUri", "skillUri", "REQUIRES_{}"),
            "broaderRelationsSkillPillar": ("conceptUri", "broaderUri", "BROADER"),
        }.items():
            name = f"{stem}_{lang}.csv"
            if name not in files:
                continue
            for row in _csv_rows(archive, files[name]):
                s, o = row.get(a), row.get(b)
                if not s or not o:
                    continue
                concept(s, "Occupation" if stem == "occupationSkillRelations" else "Skill")
                concept(o, "SkillGroup" if pred == "BROADER" else "Skill")
                relations.add((s, pred.format((row.get("relationType") or "").upper()), o))

    async with pool.acquire() as conn, conn.transaction():
        revision = await _new_revision(
            conn, [{"file": zip_path.name, "sha256": digest, "language": lang, "kind": "esco"}]
        )
        await conn.execute(
            "CREATE TEMP TABLE c_in (uri text, namespace text, kind text) ON COMMIT DROP;"
            "CREATE TEMP TABLE l_in (concept_uri text, language text, label text, label_type text,"
            " normalized text, source_id text) ON COMMIT DROP;"
            "CREATE TEMP TABLE r_in (subject text, predicate text, object text) ON COMMIT DROP;"
        )
        await conn.copy_records_to_table("c_in", records=[(u, ns, k) for u, (ns, k) in concepts.items()])
        await conn.execute(
            """INSERT INTO concepts(uri, namespace, kind, revision_id)
            SELECT DISTINCT ON (uri) uri, namespace, kind, $1 FROM c_in
            ON CONFLICT (uri) DO UPDATE SET kind = EXCLUDED.kind, revision_id = EXCLUDED.revision_id
            WHERE concepts.namespace <> 'custom'""",
            revision,
        )
        await conn.executemany(
            "UPDATE concepts SET description = description || jsonb_build_object($2::text, $3::text) WHERE uri=$1",
            [(u, lang, d) for u, d in descriptions.items()],
        )
        await conn.execute("DELETE FROM concept_labels WHERE source_id=$1", source_id)
        await conn.copy_records_to_table("l_in", records=labels)
        await conn.execute("INSERT INTO concept_labels SELECT * FROM l_in ON CONFLICT DO NOTHING")
        await conn.copy_records_to_table("r_in", records=list(relations))
        await conn.execute("INSERT INTO concept_relations SELECT * FROM r_in ON CONFLICT DO NOTHING")
        await conn.execute(
            """INSERT INTO ontology_sources(id, path, sha256, language) VALUES($1,$2,$3,$4)
            ON CONFLICT (id) DO UPDATE SET path=EXCLUDED.path, sha256=EXCLUDED.sha256, imported_at=now()""",
            source_id,
            str(zip_path),
            digest,
            lang,
        )
    return {
        "source": source_id,
        "status": "imported",
        "revision": revision,
        "concepts": len(concepts),
        "labels": len(labels),
        "relations": len(relations),
        "descriptions": len(descriptions),
    }


async def import_custom(pool: asyncpg.Pool, path: Path) -> dict:
    """Local vocabulary (custom: ids). It can never overwrite official ESCO concepts."""
    path = Path(path).resolve()
    raw = path.read_bytes()
    data = json.loads(raw)
    digest = sha256(raw).hexdigest()
    source_id = f"custom:{path.name}"
    async with pool.acquire() as conn:
        if await conn.fetchval("SELECT sha256 FROM ontology_sources WHERE id=$1", source_id) == digest:
            return {"source": source_id, "status": "unchanged"}
    async with pool.acquire() as conn, conn.transaction():
        revision = await _new_revision(conn, [{"file": path.name, "sha256": digest, "kind": "custom"}])
        await conn.execute("DELETE FROM concept_labels WHERE source_id=$1", source_id)
        await conn.execute("DELETE FROM alias_bindings WHERE source_id=$1", source_id)
        # The local concepts' place in the hierarchy (their `broader` ESCO parents), replaced as a whole.
        await conn.execute(
            "DELETE FROM concept_relations WHERE predicate='BROADER' AND subject = ANY($1::text[])",
            [c["uri"] for c in data.get("concepts", [])],
        )
        parents_skipped: list[str] = []
        for c in data.get("concepts", []):
            uri = c["uri"]
            if not uri.startswith("custom:"):
                raise ValueError(f"local concept ids must start with custom: ({uri})")
            kind = c.get("kind", "Skill")
            if kind not in SKILL_KINDS:
                raise ValueError(f"custom concept kind must be one of {SKILL_KINDS}")
            await conn.execute(
                """INSERT INTO concepts(uri, namespace, kind, description, revision_id)
                VALUES($1,'custom',$2,$3,$4) ON CONFLICT (uri) DO UPDATE SET kind=EXCLUDED.kind,
                description=EXCLUDED.description, revision_id=EXCLUDED.revision_id""",
                uri,
                kind,
                {"en": c.get("description", "")},
                revision,
            )
            rows = [
                (uri, lang, label, "preferred", normalize_label(label), source_id)
                for lang, label in c.get("labels", {}).items()
            ]
            rows += [
                (uri, lang, alias, "alternative", normalize_label(alias), source_id)
                for lang, aliases in c.get("aliases", {}).items()
                for alias in aliases
            ]
            await conn.executemany("INSERT INTO concept_labels VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING", rows)
        # Every concept first, then the links: a local group (custom:group:…) is the parent of other local concepts,
        # wherever it sits in the file.
        for c in data.get("concepts", []):
            uri = c["uri"]
            for parent in c.get("broader", []):
                if not await conn.fetchval("SELECT 1 FROM concepts WHERE uri=$1", parent):
                    parents_skipped.append(f"{uri} → {parent}")  # ESCO not imported (yet)
                    continue
                await conn.execute(
                    "INSERT INTO concept_relations(subject, predicate, object) VALUES($1,'BROADER',$2) "
                    "ON CONFLICT DO NOTHING",
                    uri,
                    parent,
                )
        skipped: list[str] = []
        for alias in data.get("aliases", []):
            uri = alias.get("concept_uri")
            if not uri:
                hits = await conn.fetch(
                    """SELECT DISTINCT l.concept_uri FROM concept_labels l JOIN concepts c
                    ON c.uri=l.concept_uri WHERE l.normalized=$1 AND l.label_type='preferred'
                    AND c.kind = ANY($2::text[])""",
                    normalize_label(alias["concept_label"]),
                    list(SKILL_KINDS),
                )
                if len(hits) != 1:
                    raise ValueError(f"alias target missing or ambiguous: {alias['concept_label']}")
                uri = hits[0]["concept_uri"]
            elif not await conn.fetchval("SELECT 1 FROM concepts WHERE uri=$1", uri):
                # An alias of an ESCO concept, with ESCO not imported (yet): skipped, and the file not recorded as
                # imported in full, so the next import (after ESCO's) adds it instead of finding the file unchanged.
                skipped.append(alias["label"])
                continue
            await conn.execute(
                "INSERT INTO alias_bindings VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING",
                normalize_label(alias["label"]),
                alias["label"],
                uri,
                source_id,
            )
        recorded = f"partial:{digest}" if skipped or parents_skipped else digest
        await conn.execute(
            """INSERT INTO ontology_sources(id, path, sha256, language) VALUES($1,$2,$3,'custom')
            ON CONFLICT (id) DO UPDATE SET sha256=EXCLUDED.sha256, imported_at=now()""",
            source_id,
            str(path),
            recorded,
        )
    return {
        "source": source_id,
        "status": "imported",
        "revision": revision,
        "concepts": len(data.get("concepts", [])),
        "alias_bindings": len(data.get("aliases", [])) - len(skipped),
        "broader": sum(len(c.get("broader", [])) for c in data.get("concepts", [])) - len(parents_skipped),
        **({"aliases_skipped": skipped} if skipped else {}),
        **({"broader_skipped": len(parents_skipped)} if parents_skipped else {}),
    }


async def concept_documents(conn: asyncpg.Connection) -> dict[str, str]:
    """Text embedded per skill concept: en/fr preferred labels, ≤ 8 aliases, descriptions (talent-matcher format)."""
    rows = await conn.fetch(
        """SELECT l.concept_uri, l.language, l.label, l.label_type FROM concept_labels l
        JOIN concepts c ON c.uri = l.concept_uri WHERE c.kind = ANY($1::text[]) AND l.language IN ('en','fr')
        AND l.label_type IN ('preferred','alternative') ORDER BY l.concept_uri, l.label_type, l.label""",
        list(SKILL_KINDS),
    )
    entries: dict[str, dict] = {}
    for r in rows:
        e = entries.setdefault(r["concept_uri"], {"preferred": {}, "aliases": []})
        if r["label_type"] == "preferred":
            e["preferred"][r["language"]] = r["label"]
        elif len(e["aliases"]) < 8:
            e["aliases"].append(r["label"])
    for r in await conn.fetch("SELECT concept_uri, label FROM alias_bindings ORDER BY concept_uri, label"):
        e = entries.get(r["concept_uri"])
        if e and r["label"] not in e["aliases"] and len(e["aliases"]) < 8:
            e["aliases"].append(r["label"])
    descriptions = {
        r["uri"]: r["description"]
        for r in await conn.fetch(
            "SELECT uri, description FROM concepts WHERE kind = ANY($1::text[])", list(SKILL_KINDS)
        )
    }
    documents = {}
    for uri, e in entries.items():
        if not e["preferred"]:
            continue
        title = " / ".join(e["preferred"].get(lang, "") for lang in ("en", "fr")).strip(" /")
        desc = descriptions.get(uri) or {}
        documents[uri] = (
            title
            + "\nAliases: "
            + ", ".join(e["aliases"])[:200]
            + "\n"
            + (desc.get("en") or "")[:400]
            + "\n"
            + (desc.get("fr") or "")[:200]
        ).strip()
    return documents


async def build_index(pool: asyncpg.Pool, embedder: Embedder, *, batch_size: int = 64, progress=None) -> dict:
    """Embeds every skill concept; unchanged documents are skipped and each batch is saved (resumable)."""
    async with pool.acquire() as conn:
        documents = await concept_documents(conn)
        existing = {
            r["concept_uri"]: r["doc_sha256"]
            for r in await conn.fetch(
                "SELECT concept_uri, doc_sha256 FROM concept_embeddings WHERE model=$1", embedder.model_id
            )
        }
    pending = [(u, d, sha256((DOCUMENT_VERSION + d).encode()).hexdigest()) for u, d in documents.items()]
    pending = [p for p in pending if existing.get(p[0]) != p[2]]
    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        vectors = await embedder.embed([d for _, d, _ in batch])
        async with pool.acquire() as conn:
            await conn.executemany(
                """INSERT INTO concept_embeddings(concept_uri, model, doc_sha256, document, vec)
                VALUES($1,$2,$3,$4,$5) ON CONFLICT (concept_uri, model) DO UPDATE
                SET doc_sha256=EXCLUDED.doc_sha256, document=EXCLUDED.document, vec=EXCLUDED.vec""",
                [(u, embedder.model_id, h, d, np.array(v, dtype=np.float32)) for (u, d, h), v in zip(batch, vectors)],
            )
        if progress:
            progress(min(start + batch_size, len(pending)), len(pending))
    async with pool.acquire() as conn:
        obsolete = await conn.execute(
            "DELETE FROM concept_embeddings WHERE model=$1 AND NOT (concept_uri = ANY($2::text[]))",
            embedder.model_id,
            list(documents),
        )
    return {
        "concepts": len(documents),
        "embedded": len(pending),
        "reused": len(documents) - len(pending),
        "removed": obsolete,
    }


async def index_status(pool: asyncpg.Pool, model: str) -> dict:
    async with pool.acquire() as conn:
        revision = await conn.fetchval("SELECT max(id) FROM ontology_revisions")
        skill_concepts = await conn.fetchval(
            "SELECT count(*) FROM concepts WHERE kind = ANY($1::text[])", list(SKILL_KINDS)
        )
        indexed = await conn.fetchval("SELECT count(*) FROM concept_embeddings WHERE model=$1", model)
    return {
        "revision": revision,
        "skill_concepts": skill_concepts,
        "indexed": indexed,
        "ready": bool(revision) and indexed > 0 and indexed >= skill_concepts * 0.98,
    }


# ── Linking lookups (spec 01 §6.5) ─────────────────────────────────────


@dataclass
class ExactResult:
    status: str  # resolved | needs_validation | ambiguous | unresolved
    concept_uri: str | None
    method: str
    confidence: float
    candidates: list[str]


async def exact_lookup(conn: asyncpg.Connection, normalized: list[str]) -> dict[str, ExactResult]:
    """Exact label precedence: unique ESCO preferred > unique local preferred > reviewed local alias >
    ESCO alternative/hidden (needs validation) > collisions (ambiguous) > nothing."""
    rows = await conn.fetch(
        """
        SELECT l.normalized AS key, l.concept_uri, l.label_type, c.namespace FROM concept_labels l
        JOIN concepts c ON c.uri = l.concept_uri
        WHERE l.normalized = ANY($1::text[]) AND c.kind = ANY($2::text[])
        UNION ALL
        SELECT a.normalized, a.concept_uri, 'local_alias', c.namespace FROM alias_bindings a
        JOIN concepts c ON c.uri = a.concept_uri WHERE a.normalized = ANY($1::text[])""",
        normalized,
        list(SKILL_KINDS),
    )
    by_key: dict[str, list] = {}
    for r in rows:
        by_key.setdefault(r["key"], []).append(r)
    out = {}
    for key in normalized:
        hits = by_key.get(key, [])
        esco_pref = {r["concept_uri"] for r in hits if r["namespace"] == "esco" and r["label_type"] == "preferred"}
        local_pref = {r["concept_uri"] for r in hits if r["namespace"] == "custom" and r["label_type"] == "preferred"}
        alias = {r["concept_uri"] for r in hits if r["label_type"] == "local_alias"}
        other = {r["concept_uri"] for r in hits if r["label_type"] in ("alternative", "hidden")}
        if len(esco_pref) == 1:
            out[key] = ExactResult("resolved", next(iter(esco_pref)), "preferred_label", 1.0, [])
        elif len(local_pref) == 1:
            out[key] = ExactResult("resolved", next(iter(local_pref)), "preferred_label", 1.0, [])
        elif len(alias) == 1:
            out[key] = ExactResult("resolved", next(iter(alias)), "local_alias", 0.95, [])
        elif len(esco_pref | local_pref | alias | other) == 1:
            out[key] = ExactResult("needs_validation", None, "alternative_label", 0.0, list(other))
        elif hits:
            out[key] = ExactResult(
                "ambiguous", None, "exact_collision", 0.0, sorted(esco_pref | local_pref | alias | other)
            )
        else:
            out[key] = ExactResult("unresolved", None, "no_match", 0.0, [])
    return out


async def retrieve(conn: asyncpg.Connection, vectors: list[list[float]], model: str, k: int = 5) -> list[list[dict]]:
    out = []
    for v in vectors:
        rows = await conn.fetch(
            """SELECT concept_uri, document, 1 - (vec <=> $1) AS similarity
            FROM concept_embeddings WHERE model = $2 ORDER BY vec <=> $1 LIMIT $3""",
            np.array(v, dtype=np.float32),
            model,
            k,
        )
        out.append([dict(r) for r in rows])
    return out


async def documents_for(conn: asyncpg.Connection, uris: list[str], model: str) -> dict[str, str]:
    rows = await conn.fetch(
        "SELECT concept_uri, document FROM concept_embeddings WHERE model=$1 AND concept_uri = ANY($2::text[])",
        model,
        uris,
    )
    return {r["concept_uri"]: r["document"] for r in rows}


def technology_fingerprint(value: str) -> str:
    value = re.sub(r"\s*\((?:computer programming|programmation informatique)\)\s*$", "", normalize_label(value))
    return re.sub(r"[\s._-]+", "", value)


async def technology_names(conn: asyncpg.Connection) -> dict[str, set[str]]:
    """fingerprint → concept uris whose preferred label (or any custom label) has that fingerprint."""
    rows = await conn.fetch(
        """SELECT l.label, l.concept_uri FROM concept_labels l JOIN concepts c ON c.uri = l.concept_uri
        WHERE l.language IN ('en','fr') AND c.kind = ANY($1::text[])
        AND (l.label_type = 'preferred' OR c.namespace = 'custom')""",
        list(SKILL_KINDS),
    )
    names: dict[str, set[str]] = {}
    for r in rows:
        names.setdefault(technology_fingerprint(r["label"]), set()).add(r["concept_uri"])
    return names


async def spoken_language_concepts(conn: asyncpg.Connection, uris: list[str]) -> dict[str, str]:
    """Those of `uris` that ESCO files under its language group (BROADER links up to LANGUAGE_PILLAR), with their
    kind: "Knowledge" for a language itself, "Skill" for a use of one."""
    rows = await conn.fetch(
        """WITH RECURSIVE up(start, uri, depth) AS (
            SELECT u, u, 0 FROM unnest($1::text[]) AS u
            UNION SELECT up.start, r.object, up.depth + 1 FROM concept_relations r JOIN up ON r.subject = up.uri
            WHERE r.predicate = 'BROADER' AND up.depth < 8)
        SELECT DISTINCT up.start, c.kind FROM up JOIN concepts c ON c.uri = up.start WHERE up.uri = $2""",
        uris,
        LANGUAGE_PILLAR,
    )
    return {r["start"]: r["kind"] for r in rows}


async def preferred_labels(conn: asyncpg.Connection, uris: list[str]) -> dict[str, str]:
    rows = await conn.fetch(
        """SELECT DISTINCT ON (concept_uri) concept_uri, label FROM concept_labels
        WHERE concept_uri = ANY($1::text[]) AND label_type='preferred' ORDER BY concept_uri, (language='en') DESC""",
        uris,
    )
    return {r["concept_uri"]: r["label"] for r in rows}


async def alike_names(conn: asyncpg.Connection, uris: list[str]) -> dict[str, list[str]]:
    """Each concept → the names (preferred and other) of the other members of its groups of alike skills
    (custom:group:…, orchestrator/groups.py): what does the same job (Firebase and Supabase). Not ESCO's parents:
    "web programming" holds HTML, Angular and Django, which a project uses together."""
    rows = await conn.fetch(
        """SELECT DISTINCT h.subject AS uri, l.label FROM skill_hierarchy h
        JOIN skill_hierarchy s ON s.object = h.object AND s.subject <> h.subject
        JOIN concept_labels l ON l.concept_uri = s.subject AND l.label_type IN ('preferred', 'alternative')
        WHERE h.subject = ANY($1::text[]) AND h.object LIKE 'custom:group:%'""",
        uris,
    )
    out: dict[str, list[str]] = {}
    for r in rows:
        out.setdefault(r["uri"], []).append(r["label"])
    return out
