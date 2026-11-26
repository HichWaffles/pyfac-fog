"""The certificates catalogue as recruiting reads it (migration 0025, orchestrator/certificates.py): which certificate
each one a student lists is, whatever its spelling, what a search's certificate asks for, and the skills a
certificate attests.

- A student's certificate is the catalogue's when its name, normalised, is one the catalogue settled (certificate_names)
  and the certificate is approved. Nothing is written back to a profile: a certificate approved or rejected counts
  within a minute (CHECK_S), with no CV read again.
- A certificate asked ("AWS certified", "CCNA", "AZ-900") is, in this order: the certificates of which it is the name,
  short name or another name ("CCNA" is Cisco Certified Network Associate, nothing else); else every certificate of the
  issuer it names ("AWS" is every AWS certificate); else every certificate whose names have all its words ("Azure" is
  AZ-900, AI-900, AZ-104…). The words "certified", "certification", "certificate" say nothing and are left out. With an
  exact name, the certificates that have all its words without being it are `near` ("CCNA: Introduction to Networks",
  a Networking Academy course, for CCNA): a partial credit, never having it. A student's certificate the catalogue
  doesn't know is matched by its own words, so nothing a student wrote is lost while it waits for a run.
- The skills a certificate attests count as the student's skills in matching (retrieval/ranking.py `matchable`), at a
  strength by its kind (STRENGTH): under a skill a CV shows in work, a course under an exam, a language test none.
  They are never listed among the student's own skills.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field

import asyncpg

from core.evidence import normalize_label
from retrieval.ranking import fold

CHECK_S = 60
# A certificate's skills' strength (0–1, as core/merge.py's): match credit 0.5 + 0.5 × strength (retrieval/ranking.py).
# A skill listed once with no dates is near 0.13, one used in a recent year-long job near 0.6.
STRENGTH = {"exam": 0.4, "licence": 0.4, "course": 0.15, "language": 0.0}
NEAR_CREDIT = 0.5
EMPTY = frozenset(
    "certified certification certifications certificate certificates certifie certifiee certificat "
    "certificats certifications exam examen attestation".split()
)


def words(text: str | None) -> frozenset[str]:
    return frozenset(w for w in re.findall(r"[a-z0-9+#]+", fold(text)) if w not in EMPTY)


@dataclass
class Certificate:
    id: str
    name: str
    short: str | None
    issuer: str
    issuer_short: str | None
    kind: str
    aliases: list[str]
    skills: list[tuple[str, str | None]] = field(default_factory=list)

    @property
    def names(self) -> list[str]:
        return [x for x in (self.name, self.short, *self.aliases) if x]

    @property
    def words(self) -> frozenset[str]:
        return frozenset().union(*(words(x) for x in (*self.names, self.issuer, self.issuer_short)))


@dataclass
class Asked:
    """A certificate a search asks for: the certificates that are it, and those near it."""

    label: str
    words: frozenset[str]
    certs: frozenset[str]
    near: frozenset[str]
    exact: str | None = None  # the certificate's name when the label names exactly one

    def to_json(self) -> dict:
        return {"label": self.label, "certificate": self.exact}


@dataclass
class Held:
    pool: object = None
    version: tuple = ()
    checked: float = 0.0
    certs: dict[str, Certificate] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)  # normalised name written → certificate id
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def of(self, entry: dict) -> Certificate | None:
        """The catalogue's certificate a student's entry is (approved only), or None."""
        cert_id = self.names.get(normalize_label(entry.get("name") or ""))
        return self.certs.get(cert_id) if cert_id else None

    def skills_of(self, profile: dict) -> list[dict]:
        """The skills a profile's certificates attest, as skills matching reads them: name, concept and the strength
        of the certificate's kind; each skill once, from the strongest certificate."""
        out: dict[str, dict] = {}
        for entry in profile.get("certifications") or []:
            cert = self.of(entry)
            if cert is None or not STRENGTH.get(cert.kind):
                continue
            for label, uri in cert.skills:
                key = uri or normalize_label(label)
                if key not in out or out[key]["strength"] < STRENGTH[cert.kind]:
                    out[key] = {
                        "name": label,
                        "concept_uri": uri,
                        "strength": STRENGTH[cert.kind],
                        "certificate": cert.name,
                    }
        return list(out.values())

    def asked(self, label: str) -> Asked:
        """What a certificate asked for is (module docstring)."""
        key, wanted = normalize_label(label), words(label)
        live = self.certs.values()
        exact = [c for c in live if key in {normalize_label(n) for n in c.names}]
        if exact:
            ids = {c.id for c in exact}
            near = {c.id for c in live if c.id not in ids and wanted and wanted <= c.words}
            return Asked(label, wanted, frozenset(ids), frozenset(near), exact[0].name if len(exact) == 1 else None)
        issuer = {c.id for c in live if key in {normalize_label(c.issuer), normalize_label(c.issuer_short or "")}}
        if issuer:
            return Asked(label, wanted, frozenset(issuer), frozenset())
        return Asked(label, wanted, frozenset(c.id for c in live if wanted and wanted <= c.words), frozenset())

    def match(self, profile: dict, ask: Asked) -> dict:
        """One certificate asked, for one student: has it (a certificate of theirs is one it names, or, unknown to
        the catalogue, has all its words), near it, or missing; as which of theirs (its name as written, date and
        verification link); and its credit."""
        best, state = None, "missing"
        for entry in profile.get("certifications") or []:
            cert = self.of(entry)
            if cert is not None:
                if cert.id in ask.certs:
                    best, state = entry, "has"
                    break
                if cert.id in ask.near and state == "missing":
                    best, state = entry, "near"
            elif ask.words and ask.words <= words(f"{entry.get('name') or ''} {entry.get('issuer') or ''}"):
                best, state = entry, "has"
                break
        out: dict = {
            "certificate": ask.label,
            "state": state,
            "credit": 1.0 if state == "has" else NEAR_CREDIT if state == "near" else 0.0,
        }
        if best is not None:
            out["as"] = best.get("name")
            for k in ("issue_date", "credential_url"):
                if best.get(k):
                    out[k] = best[k]
        return out


_held: dict[int, Held] = {}


def forget() -> None:
    _held.clear()


async def catalogue(pool: asyncpg.Pool) -> Held:
    """This pool's catalogue, checked at most every CHECK_S seconds and loaded again only when it changed."""
    held = _held.get(id(pool))
    if held is None or held.pool is not pool:
        held = _held[id(pool)] = Held(pool=pool)
    if held.version and time.monotonic() - held.checked < CHECK_S:
        return held
    async with held.lock:
        if held.version and time.monotonic() - held.checked < CHECK_S:
            return held
        try:
            row = await pool.fetchrow(
                """SELECT (SELECT count(*) FROM certificates WHERE status = 'approved') AS approved,
                      (SELECT max(coalesce(reviewed_at, proposed_at)) FROM certificates) AS changed,
                      (SELECT count(*) FROM certificate_names) AS names,
                      (SELECT max(asked_at) FROM certificate_names) AS asked"""
            )
        except asyncpg.UndefinedTableError:  # the extractor hasn't migrated yet: no catalogue
            held.version, held.checked = ("none",), time.monotonic()
            return held
        version = tuple(row.values())
        if version != held.version:
            certs = {
                r["id"]: Certificate(
                    r["id"], r["name"], r["short"], r["issuer"], r["issuer_short"], r["kind"], list(r["aliases"] or [])
                )
                for r in await pool.fetch("""SELECT id, name, short, issuer, issuer_short, kind, aliases
                                                  FROM certificates WHERE status = 'approved'""")
            }
            for r in await pool.fetch("SELECT certificate, label, concept_uri FROM certificate_skills ORDER BY label"):
                if r["certificate"] in certs:
                    certs[r["certificate"]].skills.append((r["label"], r["concept_uri"]))
            names = {
                r["key"]: r["certificate"]
                for r in await pool.fetch(
                    "SELECT key, certificate FROM certificate_names WHERE certificate IS NOT NULL"
                )
            }
            for c in certs.values():  # a certificate's own names, settled or not
                for n in c.names:
                    names.setdefault(normalize_label(n), c.id)
            held.certs, held.names, held.version = certs, names, version
        held.checked = time.monotonic()
    return held
