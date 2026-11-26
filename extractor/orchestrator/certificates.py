"""The certificates catalogue (migration 0025): every certificate students hold, once, whatever its spelling.

CVs write one certificate many ways: "MS900 certificate", "MS-900 : Fondamentaux Microsoft 365", "Attestation /
Microsoft 365 Fundamentals" and "Al-900 MICROSOFT 365 FUNDAMENTALS" are all Microsoft 365 Fundamentals (dev CVs,
2026-10-28). And under "Certifications" CVs also put fragments of lines, clubs, the baccalauréat and spoken languages.
A recruiter asking for MS-900 must find all four students and none of the rest.

- The seed (data/ontology/certificates.json): what the Tunisian CVs hold and what students in Tunisia commonly take,
  loaded as approved, its skills linked to the ontology by exact label. `load_seed` runs first in every run; it adds
  what is missing and never touches what an admin decided.
- Every certificate name students wrote, normalised, settled once (certificate_names). A name that is one of a
  certificate's own names (its name, short name or aliases) is that certificate, with no model call. Every other one,
  most written first, goes to the model with the CANDIDATES nearest certificates of the catalogue (by the embedder's
  vectors when there is one, and shared words): the same as one of them, a new one (its official name, issuer, kind,
  other names, one sentence and the skills it attests, at most six), or not a certificate. Code keeps a `same` only
  among the candidates and when the words the model copied from the name to say which it is are the name's and the
  certificate's own (not only its issuer's, nor "certificate" or "introduction"), makes a new one only if its name is no certificate's yet (else it is that one), links its
  skills by exact label (as an offer's requirements are), and stores it as proposed.
- `approve_waiting` (SKILL_LINKS_AUTO_APPROVE, the default): every proposed certificate counts at once. Off, `review`:
  a second, independent call approves or rejects each one. An admin may reject or approve one; the model never touches
  a certificate an admin decided.

Runs as the last step of a skill-links run (orchestrator/skill_links.py); `python -m orchestrator.cli certificates`
runs it now (the backfill over every profile). Recruiting reads the catalogue (retrieval/certificates.py) with no CV
read again. The model decides; code bounds what it may pick and records it (README: the model extracts, code
validates).
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

from core import prompts
from core.evidence import find_evidence, normalize_label, spells_out
from orchestrator import ontology
from orchestrator.broader import AUTO

log = logging.getLogger(__name__)

SEED = Path(__file__).resolve().parent.parent / "data" / "ontology" / "certificates.json"
CANDIDATES = 8
PREFIX = "cert:"
KINDS = ("exam", "course", "language", "licence")


class CertificateAnswer(BaseModel):
    reason: str = Field(..., min_length=5, max_length=200, description="One short sentence, before the verdict")
    verdict: Literal["same", "new", "not_a_certificate"]
    same_number: int | None = Field(None, description="With `same`: the listed certificate's number")
    same_words: str = Field(
        "",
        max_length=80,
        description="With `same`: the words of the name that say which "
        "certificate it is (its code or title), copied",
    )
    name: str = Field("", max_length=120, description="With `new`: its official name in English")
    short: str = Field("", max_length=30, description="With `new`: its usual short name or exam code, if any")
    issuer: str = Field("", max_length=80, description="With `new`: who grants it, by its usual full name")
    issuer_short: str = Field("", max_length=30, description="With `new`: the issuer's short name, if any")
    kind: Literal["exam", "course", "language", "licence"] | None = Field(None, description="With `new`")
    aliases: list[str] = Field(default_factory=list, max_length=5, description="Other names it commonly goes by")
    description: str = Field("", max_length=200, description="With `new`: one neutral sentence of what it certifies")
    skills: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="With `new`: the skills it attests, by their usual names; none for a language test",
    )


class CertificateReview(BaseModel):
    reason: str = Field(..., min_length=5, max_length=200, description="One short sentence, before the decision")
    approve: bool


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalize_label(name)).strip("-")[:80]


def names_of(cert: dict) -> list[str]:
    """A certificate's own names: its name, short name and aliases."""
    return [x for x in [cert.get("name"), cert.get("short"), *(cert.get("aliases") or [])] if x and x.strip()]


async def link_skills(conn, labels: list[str]) -> list[tuple[str, str | None]]:
    """(label, concept) of each skill a certificate attests: the concept its label names (a preferred label, a reviewed
    alias, or another name it spells out, as an offer's requirements are linked), else None (matched by name only)."""
    labels = list(dict.fromkeys(x.strip()[:60] for x in labels if x and x.strip()))
    keys = [normalize_label(x) for x in labels]
    exact = await ontology.exact_lookup(conn, keys) if keys else {}
    maybe = sorted({u for h in exact.values() if h.status != "resolved" for u in h.candidates})
    preferred: dict[str, list[str]] = {}
    for row in (
        await conn.fetch(
            "SELECT concept_uri, normalized FROM concept_labels WHERE label_type = 'preferred' "
            "AND concept_uri = ANY($1::text[])",
            maybe,
        )
        if maybe
        else []
    ):
        preferred.setdefault(row["concept_uri"], []).append(row["normalized"])
    out = []
    for label, key in zip(labels, keys):
        hit = exact.get(key)
        if hit is not None and hit.status == "resolved":
            out.append((label, hit.concept_uri))
            continue
        named = [u for u in (hit.candidates if hit else []) if spells_out(key, preferred.get(u, ()))]
        out.append((label, named[0] if len(named) == 1 else None))
    return out


async def _store(conn, cert: dict, *, status: str, reason: str, model: str, reviewed_by: str | None) -> None:
    """A certificate, its skills, and its own names as settled names of it."""
    await conn.execute(
        """INSERT INTO certificates(id, name, short, issuer, issuer_short, kind, description, aliases, status, reason,
                                    model, reviewed_by, reviewed_at, review_reason)
           VALUES($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, CASE WHEN $12::text IS NULL THEN NULL ELSE now() END,
                  CASE WHEN $12::text IS NULL THEN NULL ELSE $10 END)
           ON CONFLICT (id) DO NOTHING""",
        cert["id"],
        cert["name"].strip(),
        (cert.get("short") or "").strip() or None,
        cert["issuer"].strip(),
        (cert.get("issuer_short") or "").strip() or None,
        cert["kind"],
        cert["description"].strip(),
        [a.strip() for a in cert.get("aliases") or [] if a.strip()],
        status,
        reason,
        model,
        reviewed_by,
    )
    await conn.executemany(
        "INSERT INTO certificate_skills(certificate, label, concept_uri) VALUES($1, $2, $3) ON CONFLICT DO NOTHING",
        [(cert["id"], label, uri) for label, uri in await link_skills(conn, cert.get("skills") or [])],
    )
    outcome = "seed" if model == "seed" else "alias"
    await conn.executemany(
        """INSERT INTO certificate_names(key, written, certificate, outcome, model) VALUES($1, $2, $3, $4, $5)
           ON CONFLICT (key) DO NOTHING""",
        [(normalize_label(n), n, cert["id"], outcome, model) for n in names_of(cert) if normalize_label(n)],
    )


async def load_seed(pool, path: Path = SEED) -> int:
    """The seed's certificates not in the catalogue yet, approved (module docstring). Returns how many it added."""
    data = json.loads(path.read_text(encoding="utf-8"))
    added = 0
    async with pool.acquire() as conn, conn.transaction():
        have = {r["id"] for r in await conn.fetch("SELECT id FROM certificates")}
        for cert in data["certificates"]:
            if cert["id"] in have:
                continue
            await _store(conn, cert, status="approved", reason="Seed.", model="seed", reviewed_by="seed")
            added += 1
    if added:
        log.info("certificates: %d added from the seed", added)
    return added


async def unsettled(conn, limit: int) -> list[dict]:
    """Certificate names students wrote that no certificate_names row settles, most students first: each with how it
    was written and the issuers given."""
    rows = await conn.fetch(
        """SELECT c->>'name' AS name, c->>'issuer' AS issuer, p.job_id::text AS who
           FROM profiles p, jsonb_array_elements(coalesce(p.profile->'certifications', '[]'::jsonb)) c
           WHERE coalesce(c->>'name', '') <> ''"""
    )
    names: dict[str, dict] = {}
    for r in rows:
        key = normalize_label(r["name"])
        if not key:
            continue
        e = names.setdefault(key, {"key": key, "written": [], "issuers": [], "who": set()})
        if r["name"] not in e["written"]:
            e["written"].append(r["name"])
        if r["issuer"] and r["issuer"] not in e["issuers"]:
            e["issuers"].append(r["issuer"])
        e["who"].add(r["who"])
    settled = {
        r["key"] for r in await conn.fetch("SELECT key FROM certificate_names WHERE key = ANY($1::text[])", list(names))
    }
    todo = sorted((e for k, e in names.items() if k not in settled), key=lambda e: (-len(e["who"]), e["key"]))
    return [
        {"key": e["key"], "written": e["written"][:5], "issuers": e["issuers"][:3], "students": len(e["who"])}
        for e in todo[:limit]
    ]


GENERIC = frozenset(
    """certified certification certificate certificat certifie attestation formation training course
cours badge workshop introduction intro to of the and de des du la le en in for with fundamentals fondamentaux basics""".split()
)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", normalize_label(text)) if len(w) > 1}


def names_it(words: str, written: list[str], cert: dict) -> bool:
    """Whether the words the model gave for a `same` are the student's (in one of the spellings) and name the
    certificate: one of them, not a generic one, is a word of its own names (not only of its issuer)."""
    copied = words.strip()
    if not copied or not any(find_evidence(w, copied) for w in written):
        return False
    return bool((_words(copied) - GENERIC) & (_words(" ".join(names_of(cert))) - GENERIC))


class Catalogue:
    """The catalogue's certificates during one run (proposed and approved ones), with their vectors once embedded, so
    the nearest ones can be offered to the model. A certificate the run adds joins it at once."""

    def __init__(self, app, rows: list[dict]):
        self.app, self.rows, self.vectors = app, rows, {}

    @staticmethod
    def text(cert: dict) -> str:
        return " — ".join(x for x in (cert["name"], cert.get("short"), cert["issuer"]) if x)

    async def embed(self, certs: list[dict]) -> None:
        if self.app.embedder is None or not certs:
            return
        try:
            vectors = await self.app.embedder.embed([self.text(c) for c in certs])
        except Exception:  # without vectors: shared words only
            log.exception("certificates: no vectors for the catalogue")
            return
        for c, v in zip(certs, vectors):
            v = np.asarray(v, dtype=np.float32)
            self.vectors[c["id"]] = v / (np.linalg.norm(v) or 1.0)

    def add(self, cert: dict) -> None:
        self.rows.append(cert)

    async def nearest(self, written: list[str], issuers: list[str]) -> list[dict]:
        """The CANDIDATES certificates nearest a name: cosine of their vectors (when there are some) plus the share of
        the name's words they have."""
        words = _words(" ".join(written + issuers))
        cosine: dict[str, float] = {}
        if self.vectors and self.app.embedder is not None:
            try:
                (q,) = await self.app.embedder.embed([" — ".join([written[0], *issuers[:1]])])
                q = np.asarray(q, dtype=np.float32)
                q = q / (np.linalg.norm(q) or 1.0)
                cosine = {k: float(v @ q) for k, v in self.vectors.items()}
            except Exception:
                log.exception("certificates: no vector for %s", written[0])

        def score(c: dict) -> float:
            theirs = _words(" ".join([*names_of(c), c["issuer"], c.get("issuer_short") or ""]))
            return cosine.get(c["id"], 0.0) + (len(words & theirs) / len(words) if words else 0.0)

        return sorted(self.rows, key=score, reverse=True)[:CANDIDATES]


def user_message(name: dict, options: list[dict]) -> str:
    lines = [
        f"{i}. {c['name']}"
        + (f" ({c['short']})" if c.get("short") else "")
        + f" — {c['issuer']}, {c['kind']}"
        + (f"; also: {', '.join(c['aliases'][:4])}" if c.get("aliases") else "")
        for i, c in enumerate(options, 1)
    ]
    return (
        f"The name: {name['written'][0]}\nSpellings seen: {', '.join(name['written'])}\n"
        f"Issuers given: {', '.join(name['issuers']) or '(none)'}\nWritten by {name['students']} students.\n\n"
        "Nearest certificates in the catalogue:\n" + ("\n".join(lines) or "(none)")
    )


async def propose(app, limit: int = 40) -> dict:
    """Settles at most `limit` names students wrote (module docstring). Returns what it did."""
    out = {"names": 0, "aliases": 0, "same": 0, "new": 0, "not_a_certificate": 0}
    async with app.pool.acquire() as conn:
        todo = await unsettled(conn, limit)
        rows = [
            dict(r)
            for r in await conn.fetch(
                """SELECT id, name, short, issuer, issuer_short, kind, aliases FROM certificates
               WHERE status <> 'rejected' ORDER BY id"""
            )
        ]
    if not todo:
        return out
    by_name = {normalize_label(n): c["id"] for c in rows for n in names_of(c)}
    catalogue = Catalogue(app, rows)
    embedded = False
    system = prompts.system_prompt("certificates", with_skills=False)
    for name in todo:
        out["names"] += 1
        known = next((by_name[normalize_label(w)] for w in name["written"] if normalize_label(w) in by_name), None)
        if known is not None:  # one of a certificate's own names: no model call
            await app.pool.execute(
                """INSERT INTO certificate_names(key, written, issuer, certificate, outcome)
                   VALUES($1, $2, $3, $4, 'alias') ON CONFLICT (key) DO NOTHING""",
                name["key"],
                name["written"][0],
                (name["issuers"] or [None])[0],
                known,
            )
            out["aliases"] += 1
            continue
        if app.llm is None:
            out["error"] = "no model"
            break
        if not embedded:
            await catalogue.embed(catalogue.rows)
            embedded = True
        options = await catalogue.nearest(name["written"], name["issuers"])
        try:
            answer = (
                await app.llm.structured(
                    system=system, user=user_message(name, options), schema=CertificateAnswer, max_output_tokens=600
                )
            ).value
        except Exception:  # one name's failure never stops the run
            log.exception("certificates: no answer for %s", name["key"])
            continue
        outcome, cert_id = answer.verdict, None
        if outcome == "same":
            picked = (
                options[answer.same_number - 1]
                if answer.same_number and 1 <= answer.same_number <= len(options)
                else None
            )
            if picked is not None and names_it(answer.same_words, name["written"], picked):
                cert_id = picked["id"]
            else:  # outside the list, or no words of its own: nothing to trust
                outcome = "not_a_certificate"
        elif outcome == "new":
            cert_id = PREFIX + slug(answer.name)
            taken = by_name.get(normalize_label(answer.name)) or by_name.get(normalize_label(answer.short or ""))
            if taken or any(c["id"] == cert_id for c in catalogue.rows):
                cert_id, outcome = taken or cert_id, "same"
            elif (
                not (answer.name.strip() and answer.issuer.strip() and answer.kind and answer.description.strip())
                or cert_id == PREFIX
            ):
                cert_id, outcome = None, "not_a_certificate"
        async with app.pool.acquire() as conn, conn.transaction():
            if outcome == "new":
                cert = {
                    "id": cert_id,
                    "name": answer.name,
                    "short": answer.short,
                    "issuer": answer.issuer,
                    "issuer_short": answer.issuer_short,
                    "kind": answer.kind,
                    "description": answer.description,
                    "aliases": answer.aliases,
                    "skills": [] if answer.kind == "language" else answer.skills,
                }
                await _store(conn, cert, status="proposed", reason=answer.reason, model=app.llm.model, reviewed_by=None)
                catalogue.add(cert)
                await catalogue.embed([cert])
                by_name.update({normalize_label(n): cert_id for n in names_of(cert)})
            await conn.execute(
                """INSERT INTO certificate_names(key, written, issuer, certificate, outcome, reason, model)
                   VALUES($1, $2, $3, $4, $5, $6, $7)
                   ON CONFLICT (key) DO UPDATE SET certificate = $4, outcome = $5, reason = $6, model = $7,
                                                   asked_at = now()""",
                name["key"],
                name["written"][0],
                (name["issuers"] or [None])[0],
                cert_id,
                outcome,
                answer.reason[:400],
                app.llm.model,
            )
        out[outcome] += 1
    log.info("certificates: %s", out)
    return out


async def approve_waiting(app) -> dict:
    """Every certificate still proposed approved, as proposed."""
    done = await app.pool.execute(
        """UPDATE certificates SET status = 'approved', reviewed_by = $1, reviewed_at = now(),
                  review_reason = 'Approved as proposed.' WHERE status = 'proposed'""",
        AUTO,
    )
    return {"approved": int(done.split()[-1])}


async def review(app, limit: int = 100) -> dict:
    """The reviewer's verdict on each proposed certificate (module docstring)."""
    if app.llm is None:
        return {"approved": 0, "rejected": 0, "error": "no model"}
    system = prompts.system_prompt("certificates_review", with_skills=False)
    approved = rejected = 0
    for c in await app.pool.fetch(
        """SELECT * FROM admin_certificates WHERE status = 'proposed' ORDER BY proposed_at LIMIT $1""", limit
    ):
        user = (
            f"Proposed: {c['name']}" + (f" ({c['short']})" if c["short"] else "") + f"\nIssuer: {c['issuer']}\n"
            f"Kind: {c['kind']}\nDescription: {c['description']}\nSkills: {', '.join(c['skills']) or '(none)'}\n"
            f"As students wrote it: {', '.join(c['written'] or [])}"
        )
        try:
            verdict = (
                await app.llm.structured(system=system, user=user, schema=CertificateReview, max_output_tokens=300)
            ).value
        except Exception:  # one certificate's failure never stops the review
            log.exception("certificates review: no verdict for %s", c["id"])
            continue
        status = "approved" if verdict.approve else "rejected"
        await app.pool.execute(
            """UPDATE certificates SET status = $2, reviewed_by = $3, reviewed_at = now(), review_reason = $4
               WHERE id = $1 AND status = 'proposed'""",
            c["id"],
            status,
            f"model:{app.llm.model}",
            verdict.reason[:400],
        )
        approved += status == "approved"
        rejected += status == "rejected"
    return {"approved": approved, "rejected": rejected}


async def run(app, limit: int = 40, *, auto: bool = True) -> dict:
    """The seed, then at most `limit` names settled, then every proposal approved (`auto`) or reviewed."""
    seeded = await load_seed(app.pool)
    return {"seeded": seeded, **await propose(app, limit), **await (approve_waiting(app) if auto else review(app))}
