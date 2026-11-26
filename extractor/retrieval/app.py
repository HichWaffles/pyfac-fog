"""pyfac-retrieval: the students a sponsor's recruiters may see, searched and downloaded (recruit.pyfac.com).

A recruiter is a Google email an admin added in the admin app, tied to one sponsor (migration 0011). They see a pool,
not everyone: the share of students their sponsor's tier allows (recruit_tiers.pool_percent), taken closest first to
the sponsor's description, a text only admins see. Closeness is the cosine between the description's vector and
each student's `candidate` vector (headline, summaries, strongest skills: core/merge.py candidate_embed_texts), with
the same embedding model; with skill tags (admins only too), closeness = 0.7 × that cosine + 0.3 × the share of tags
the student's skills cover (retrieval/skills.py). Nothing a recruiter receives says that a pool exists or how it was drawn: no scores, no
share, no description. New resumes join pools as they are reviewed: every candidate's vector and skills are held in
memory, and each sponsor's ranking. They are checked every 20 minutes (REFRESH_S) and reloaded only if a resume was
reviewed, replaced, re-extracted or relinked since; an erased resume (a student deleting theirs) leaves at once (one
tiny query per request). A sponsor's description, key skills or share apply at once. A few hundred students (PYFAC 11
had about 700) are a few MB.

Admins (admin_users, or ADMIN_EMAILS: the admin app's bootstrap emails) may sign in too, and see every student with
a reviewed resume, newest first, as a pool of 100 %.

Search, filters and "download all" only ever cover the pool. A search is read by the model once per wording
(retrieval/intent.py: must-have and nice-to-have skills, statuses, schools, locations, topics, names; cached for good),
then matched by code (retrieval/ranking.py): the reading selects, and Reciprocal Rank Fusion of skills, BM25 over the
profile, the profile's vector and its best entry's vector orders (SEARCH_ORDER). Every request is recorded in recruit_events (refused
ones too), which is also what the per-hour limits count.

  GET  /healthz
  For the recruit app (RECRUIT_SECRET, X-Recruiter-Email: the recruiter signed in with Google):
  GET  /internal/recruit/me                      who they are (403: not a recruiter, or no longer); ?signin=1 records it,
                                                 and with &hd= (Google's hosted domain) may first add them through
                                                 their sponsor's email domain (migration 0026)
  GET  /internal/recruit/students                the pool, searched (q, or a reading the recruiter edited) and filtered
                                                 (status, school, domain), paged; with how the search was read and
                                                 what each student has of it (retrieval/explain.py)
  GET  /internal/recruit/skills                  the pool's skills starting with what is typed (adding one to a search)
  GET  /internal/recruit/students/{job_id}       one student's profile, if in the pool (else 404); with must and
                                                 nice, what they have of them
  GET  /internal/recruit/students/{job_id}/file  their CV file, if in the pool
  GET  /internal/recruit/download                a zip of the whole pool's CVs and a students.csv
  POST /internal/recruit/offers                  a posting or PFE book to read into offers (a recruiter's: private)
  GET  /internal/recruit/offers                  their sponsor's books and offers
  PUT  /internal/recruit/offers/books/{id}/public  {"public": bool}: whether students see it (migration 0030)
  For the data API's POST /v1/match (MATCH_SECRET; the data API checks the team's key, logs and limits the call):
  POST /internal/match                           every student ranked against a query: first by how many of its
                                                 must-have skills they have (all of them first), then by 0.7 × the
                                                 query's cosine with their candidate vector + 0.3 × the share of the
                                                 query's skills (as the model read them) they have; read statuses,
                                                 schools and locations filter
  For the admin app (ADMIN_SECRET, X-Admin-Email):
  POST /internal/admin/sponsors/{id}/refresh     embeds the sponsor's description now (after it is saved)
  GET  /internal/admin/sponsors/{id}/pool        the pool's size and members, closest first, with their closeness
  GET  /internal/admin/sponsors/{id}/offers      the sponsor's PFE books and postings, with their offers
  POST /internal/admin/sponsors/{id}/offers      a PFE book uploaded for the sponsor (public unless public=false)
  PUT  /internal/admin/offers/books/{id}/public  {"public": bool}: whether students see it
  DELETE /internal/admin/offers/books/{id}       removes it
  For the data API's GET /v1/resumes/{job_id}/relevant (MATCH_SECRET too):
  GET  /internal/relevant/{job_id}               this edition's sponsors and every offer, closest first to one
                                                 student, scored as pools and offers rank students (with the score)
  POST /internal/relevant                        the same for a team's own resume (text read by the model, or JSON:
                                                 retrieval/custom.py)
  POST /internal/match/job                       every student ranked against a team's own posting (text read like
                                                 an offer, or JSON), as /internal/match ranks them
  POST /internal/similar                         how similar two things are: texts, resumes, postings, offers, sponsors
  For the site's dashboard, through the data API's /internal/site/books (MATCH_SECRET too; migration 0030):
  GET  /internal/books                           the public PFE books and their offers; ?student_id=: ranked for
                                                 that student's latest reviewed resume
  GET  /internal/books/{id}/file                 a public book's original file
"""

from __future__ import annotations

import asyncio
import csv
import datetime as dt
import hashlib
import hmac
import io
import json
import logging
import math
import re
import time
import unicodedata
import uuid
import zipfile
from collections import OrderedDict
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import asyncpg
import numpy as np
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from core.cleanup import ESTABLISHMENTS
from retrieval import certificates as cert_catalogue
from retrieval import domains as domain_tree
from retrieval import explain, ranking
from retrieval import skills as skill_links
from retrieval.custom import MAX_TEXT, CustomJob, CustomResume, Refused, TextReader
from retrieval.intent import (
    MAX_QUERY,
    Certified,
    Said,
    SearchIntent,
    SearchReader,
    Spoken,
    certificates_asked,
    normalize_query,
    said_in,
    spoken,
)
from retrieval.ranking import fold, phrase_in, search_words

log = logging.getLogger("retrieval")

EMAIL_RE = re.compile(r"^[^@\s]{1,200}@[^@\s]{1,100}$")
EXTENSIONS = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}
PAGE_SIZE = 24

# Per recruiter, per hour: (profiles opened, files read, downloads of the whole pool). A recruiter going through
# students opens a few dozen profiles an hour; the limits only stop a script or a stolen session emptying the pool.
LIMITS = {"profile": 300, "file": 120, "download_all": 3}

# How often the held candidates are checked for new, replaced or re-extracted resumes (erasures: at every request).
REFRESH_S = 20 * 60

SCHOOL_NAMES = {key: names for key, names in ESTABLISHMENTS}

# How long a search waits for its query's embedding (cached once made), used to order students who match equally well
# by how close their profile is to the query. Slower (a cold model): the search keeps the pool's order this time.
QUERY_VECTOR_WAIT_S = 4.0

# How a search orders the students it keeps (retrieval/ranking.py): "fused" (Reciprocal Rank Fusion of skills, BM25,
# the whole profile's vector and its best entry's) or "lexicographic" (skills, then topics, then names, then the
# profile's vector). Chosen by the relevance benchmark (bench/retrieval.py; bench/results/retrieval-relevance.md).
SEARCH_ORDER = "fused"

# The edition whose sponsors a student's relevant sponsors are drawn from (with former ones flagged is_current), as
# the site's CURRENT_EDITION (pyfac/lib/content/event.ts).
CURRENT_EDITION = 12


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def connect(dsn: str) -> asyncpg.Pool:
    from pgvector.asyncpg import register_vector

    async def init(conn: asyncpg.Connection) -> None:
        await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
        await register_vector(conn)

    return await asyncpg.create_pool(
        dsn, min_size=1, max_size=5, init=init, server_settings={"search_path": "resume_extractor,public"}
    )


@dataclass
class Sponsor:
    id: int
    name: str
    tier: str
    description: str
    vec: np.ndarray | None
    vec_model: str | None
    vec_sha256: str | None
    percent: float | None
    tags: tuple[str, ...] = ()
    admin: bool = False

    @property
    def record_id(self) -> int | None:
        return None if self.admin else self.id


@dataclass
class Student:
    """One student in a pool: their latest reviewed resume, and what they confirmed on the site."""

    job_id: uuid.UUID
    student_id: str
    completed_at: dt.datetime
    content_type: str
    blob_key: str
    profile: dict
    site: dict
    closeness: float
    cosine: float = 1.0
    cover: float = 0.0

    @property
    def contact(self) -> dict:
        return (self.profile.get("metadata") or {}).get("contact") or {}

    @property
    def name(self) -> str:
        own = " ".join(x for x in (self.site.get("first_name"), self.site.get("last_name")) if x)
        return own or self.contact.get("full_name") or self.site.get("account_name") or "Unnamed student"

    @property
    def last_name(self) -> str:
        return self.site.get("last_name") or self.contact.get("last_name") or self.name.split()[-1]

    @property
    def email(self) -> str | None:
        return self.contact.get("email") or self.site.get("account_email")

    @property
    def status(self) -> str | None:
        return self.site.get("academic_status") or (self.profile.get("metadata") or {}).get("academic_status")

    @property
    def year(self) -> str | None:
        """The year of the degree being studied, from the CV ("3"), as a filter's value; None when unknown, and for a
        student who says (on the site) they have graduated: their word over their CV's dates."""
        n = (self.profile.get("metadata") or {}).get("study_year")
        return str(n) if n and self.status != "graduate" else None

    @property
    def school(self) -> str | None:
        """The site's key for the school (pyfac/lib/profile/options.ts), the student's own or the CV's."""
        return self.site.get("establishment") or (self.profile.get("metadata") or {}).get("establishment")

    @property
    def school_name(self) -> str | None:
        """The school as written: the student's "Other" text, or the CV's institution."""
        return self.site.get("establishment_other") or (self.profile.get("metadata") or {}).get("institution")

    def places(self) -> str:
        """Where the student is, folded, for a location filter: the CV's location and the school (by name, and the
        site's names for the school's key, which carry the city: "École Nationale d'Ingénieurs de Sfax")."""
        loc = self.contact.get("location") or {}
        names = SCHOOL_NAMES.get(self.school or "", [])
        return fold(
            " | ".join(
                x
                for x in (
                    loc.get("city"),
                    loc.get("state_or_region"),
                    loc.get("country"),
                    loc.get("raw"),
                    self.school_name,
                    *names,
                )
                if x
            )
        )

    def skills(
        self,
        n: int | None = None,
        first: Callable[[dict], bool] | None = None,
        then: Callable[[dict], bool] | None = None,
    ) -> list[str]:
        """Their skills' names, strongest first; with `first`, the skills it picks (those a search asked for) before
        the others, then those `then` picks (near them), so a card's few show them."""
        ranked = sorted(
            self.profile.get("skills") or [],
            key=lambda s: (s.get("strength") or 0, s.get("evidence_count") or 0),
            reverse=True,
        )
        if first is not None or then is not None:
            ranked = sorted(ranked, key=lambda s: (not (first and first(s)), not (then and then(s))))  # stable
        return [s["name"] for s in ranked if s.get("name")][:n]

    def card(self, asked: Callable[[dict], bool] | None = None, near: Callable[[dict], bool] | None = None) -> dict:
        """What a list shows of a student: who they are (`summary`) and, with a search, the skills it asked for. `asked`: whether one of their skills is one a search asked for; those come
        first and are named in `asked_skills` (the site sets them in the accent), with no word on why. `near`: a skill
        near one asked (computer vision when OCR is asked) comes next, plain."""
        meta = self.profile.get("metadata") or {}
        location = self.contact.get("location") or {}
        return {
            "job_id": str(self.job_id),
            "name": self.name,
            "email": self.email,
            "headline": meta.get("headline"),
            # Who they are and their strongest skills, in a few lines (the extractor's profile summary, ≤ 60 words).
            "summary": (self.profile.get("summaries") or {}).get("profile"),
            "academic_status": self.status,
            "study_year": int(self.year) if self.year else None,
            "school": self.school,
            "school_name": self.school_name,
            "city": location.get("city"),
            "skills": self.skills(8, asked, near),
            **(
                {"asked_skills": [k["name"] for k in self.profile.get("skills") or [] if k.get("name") and asked(k)]}
                if asked
                else {}
            ),
            "languages": [
                {"language": lang.get("language"), "cefr": lang.get("cefr"), "proficiency": lang.get("proficiency")}
                for lang in self.profile.get("languages") or []
            ],
            "experiences": len(self.profile.get("experiences") or []),
            "projects": len(self.profile.get("projects") or []),
            "updated_at": self.completed_at.isoformat(),
        }

    def detail(self) -> dict:
        """The whole profile, minus what was never meant for an index: the pipeline's own bookkeeping."""
        keep = (
            "metadata",
            "experiences",
            "education",
            "projects",
            "certifications",
            "languages",
            "activities",
            "interests",
            "summaries",
        )
        profile = {k: self.profile.get(k) for k in keep}
        profile["skills"] = [
            {k: s.get(k) for k in ("name", "kind", "explicit", "years_estimated", "last_used", "aliases")}
            for s in sorted(
                self.profile.get("skills") or [],
                key=lambda s: (s.get("strength") or 0, s.get("evidence_count") or 0),
                reverse=True,
            )
        ]
        return {
            **self.card(),
            "site": {k: self.site.get(k) for k in ("github_url", "linkedin_url")},
            "has_file": self.content_type in EXTENSIONS,
            "profile": profile,
        }

    def search_fields(self) -> list[tuple[int, str]]:
        """(weight, folded text) of everything a recruiter may search by: who, what they know, where they studied
        and worked, what they did."""
        p, meta = self.profile, self.profile.get("metadata") or {}
        skills = p.get("skills") or []
        out = [
            (6, fold(self.name)),
            (2, fold(self.email)),
            (4, fold(meta.get("headline"))),
            (5, fold(" ".join(s.get("name", "") + " " + " ".join(s.get("aliases") or []) for s in skills))),
            (3, fold(" ".join(f"{self.school or ''} {self.school_name or ''}".split()))),
        ]
        for e in p.get("experiences") or []:
            out.append((3, fold(f"{e.get('title') or ''} {e.get('company') or ''}")))
            out.append((2, fold(" ".join(e.get("technologies") or []))))
            out.append((1, fold(" ".join((e.get("responsibilities") or []) + (e.get("achievements") or [])))))
        for e in p.get("education") or []:
            out.append(
                (3, fold(f"{e.get('degree') or ''} {e.get('field_of_study') or ''} {e.get('institution') or ''}"))
            )
        for e in p.get("projects") or []:
            out.append((2, fold(f"{e.get('name') or ''} {' '.join(e.get('technologies') or [])}")))
            out.append((1, fold(e.get("description"))))
        for e in (p.get("certifications") or []) + (p.get("activities") or []):
            out.append(
                (
                    2,
                    fold(
                        f"{e.get('name') or ''} {e.get('issuer') or e.get('organization') or ''} {e.get('role') or ''}"
                    ),
                )
            )
        out.append((2, fold(" ".join(lang.get("language") or "" for lang in p.get("languages") or []))))
        out.append((1, fold(" ".join(filter(None, [meta.get("summary"), *(p.get("summaries") or {}).values()])))))
        return [(w, t) for w, t in out if t.strip()]

    def found(self, words: list[str]) -> int:
        """How well the student matches the words of a search, each word found scoring its best field's weight."""
        fields = self.search_fields()
        score = 0
        for word in words:
            pattern = re.compile(rf"(?<![a-z0-9]){re.escape(word)}")
            score += max((w for w, text in fields if pattern.search(text)), default=0)
        return score

    def match(self, words: list[str]) -> int | None:
        """How well the student matches every word of a search (higher is better), or None when a word is missing."""
        fields = self.search_fields()
        score = 0
        for word in words:
            pattern = re.compile(rf"(?<![a-z0-9]){re.escape(word)}")
            hits = [w for w, text in fields if pattern.search(text)]
            if not hits:
                return None
            score += max(hits)
        return score


def as_array(vec) -> np.ndarray:
    """A vector from the database (pgvector's Vector, or a numpy array) as float32 numpy."""
    return np.asarray(vec.to_numpy() if hasattr(vec, "to_numpy") else vec, dtype=np.float32)


class MatchRequest(BaseModel):
    """What the data API forwards of a team's POST /v1/match."""

    query: str = Field(..., min_length=1, max_length=MAX_QUERY)
    limit: int = Field(20, ge=1, le=50)
    offset: int = Field(0, ge=0, le=5000)
    profiles: bool = Field(False, description="The key also has the `profiles` scope: include each profile")
    caller: str = Field("team", max_length=80, description="Whose budget an uncached reading counts against")


def exactly_one(model: BaseModel, fields: tuple[str, ...]) -> BaseModel:
    given = [f for f in fields if getattr(model, f) is not None]
    if len(given) != 1:
        raise ValueError(f"send exactly one of: {', '.join(fields)}")
    return model


class JobMatchRequest(BaseModel):
    """A team's own posting (the data API's POST /v1/match/job): as text, read like an offer, or as JSON."""

    text: str | None = Field(None, min_length=1, max_length=MAX_TEXT)
    job: CustomJob | None = None
    limit: int = Field(20, ge=1, le=50)
    offset: int = Field(0, ge=0, le=5000)
    profiles: bool = False
    caller: str = Field("team", max_length=80)

    @model_validator(mode="after")
    def _one(self):
        return exactly_one(self, ("text", "job"))


class ResumeRelevantRequest(BaseModel):
    """A team's own resume (the data API's POST /v1/relevant): as text, read by the model, or as JSON."""

    text: str | None = Field(None, min_length=1, max_length=MAX_TEXT)
    resume: CustomResume | None = None
    limit: int = Field(10, ge=1, le=50)
    caller: str = Field("team", max_length=80)

    @model_validator(mode="after")
    def _one(self):
        return exactly_one(self, ("text", "resume"))


SIDES = ("text", "resume", "job", "job_id", "offer_id", "sponsor_id")


class Side(BaseModel):
    """One of two things compared: a text (embedded as it is, not read), a resume or a posting as JSON, or a stored
    resume (job_id: the student's latest reviewed one), offer or sponsor."""

    text: str | None = Field(None, min_length=1, max_length=MAX_TEXT)
    resume: CustomResume | None = None
    job: CustomJob | None = None
    job_id: uuid.UUID | None = None
    offer_id: uuid.UUID | None = None
    sponsor_id: int | None = None

    @model_validator(mode="after")
    def _one(self):
        return exactly_one(self, SIDES)


class SimilarRequest(BaseModel):
    a: Side
    b: Side
    caller: str = Field("team", max_length=80)


class Visibility(BaseModel):
    """Whether students see a PFE book (migration 0030)."""

    public: bool


class OfferEdit(BaseModel):
    """A recruiter's corrections of what an offer asks for."""

    must: list[str] = Field(default_factory=list, max_length=8)
    nice: list[str] = Field(default_factory=list, max_length=8)
    topics: list[str] = Field(default_factory=list, max_length=6)


_VERSIONED = re.compile(r"^(?:(.*[A-Za-z])[\s-]+v?|([A-Za-z][A-Za-z.+#]{3,}))\d+(?:\.\d+)*$")


def unversioned(name: str) -> str:
    """A skill's name without its version, the same skill to look for: "Angular 16", "Angular17" and "Python3" are
    Angular and Python. Short names keep their digits ("ES6", "S3", "Web3", "EC2" are names of their own)."""
    m = _VERSIONED.match(name)
    return (m.group(1) or m.group(2)).strip() if m else name


def safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w .,'()-]+", "", unicodedata.normalize("NFKC", name)).strip(" .")
    return re.sub(r"\s+", " ", cleaned)[:80] or "student"


class _Sink(io.RawIOBase):
    """A write-only stream zipfile writes into, drained after each file: the zip goes out as it is made."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:
        self.chunks.append(bytes(b))
        return len(b)

    def drain(self) -> bytes:
        out, self.chunks = b"".join(self.chunks), []
        return out


def create_app(
    pool: asyncpg.Pool,
    blobs,
    embedder,
    *,
    llm=None,
    recruit_secret: str = "",
    admin_secret: str = "",
    match_secret: str = "",
    admin_emails: frozenset[str] = frozenset(),
    orchestrator_url: str = "",
    orchestrator_key: str = "",
) -> FastAPI:
    """`blobs`: the extractor's blob store (orchestrator/blobs.py), read only. `embedder`: the extractor's embedding
    model (orchestrator/models.py make_embedder), for sponsors' descriptions. A secret left empty turns its routes
    off (404). `admin_emails`: admins who are always admins (the admin app's ADMIN_BOOTSTRAP_EMAILS). `llm`: the model
    that reads searches (core/llm); None: searches run on the words as typed. `match_secret`: the data API's, for
    /internal/match."""
    admin_emails = frozenset(e.strip().lower() for e in admin_emails if e.strip())
    reader = SearchReader(pool, llm)
    texts = TextReader(pool, llm)

    async def linked(labels: tuple[str, ...]) -> list[skill_links.Linked]:
        """Labels linked to the ontology: held in memory by retrieval/skills.py, checked every minute for changes."""
        return await skill_links.link(pool, list(labels)) if labels else []

    async def refresh_loop() -> None:
        """Every REFRESH_S: the candidates reloaded if the resumes changed, so no recruiter's click pays for it."""
        while True:
            await asyncio.sleep(REFRESH_S)
            try:
                await candidates(check=True)
            except Exception:
                log.exception("could not refresh the candidates")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        refresher = asyncio.get_running_loop().create_task(refresh_loop())
        yield
        refresher.cancel()
        await pool.close()

    app = FastAPI(title="PYFAC retrieval", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def caller_secret(secret: str):
        async def check(request: Request) -> None:
            if not secret:
                raise HTTPException(404, "not found")
            auth = request.headers.get("authorization", "")
            given = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
            if not hmac.compare_digest(given.encode(), secret.encode()):
                raise HTTPException(401, "unknown caller")

        return check

    async def record(
        recruiter: str,
        sponsor_id: int | None,
        action: str,
        status: int,
        *,
        job_id: uuid.UUID | None = None,
        detail: dict | None = None,
    ) -> None:
        try:
            await pool.execute(
                """INSERT INTO recruit_events(recruiter, sponsor_id, action, job_id, status, detail)
                                  VALUES($1,$2,$3,$4,$5,$6)""",
                recruiter[:320],
                sponsor_id,
                action,
                job_id,
                status,
                detail or {},
            )
        except Exception:
            log.exception("could not record %s by %s", action, recruiter)

    async def within_limit(recruiter: str, action: str) -> bool:
        used = await pool.fetchval(
            """SELECT count(*) FROM recruit_events WHERE recruiter = $1 AND action = $2
                                      AND status = 200 AND at > now() - interval '1 hour'""",
            recruiter,
            action,
        )
        return used < LIMITS[action]

    async def load_sponsor(row) -> Sponsor:
        return Sponsor(
            row["sponsor_id"],
            row["name"],
            row["tier"],
            row["description"],
            row["description_vec"],
            row["vec_model"],
            row["vec_sha256"],
            row["pool_percent"],
            tuple(row["skill_tags"] or ()),
        )

    SPONSOR_SQL = """SELECT s.sponsor_id, s.name, s.tier, s.description, s.description_vec, s.vec_model, s.vec_sha256,
                            s.skill_tags, t.pool_percent
                     FROM recruit_sponsors s LEFT JOIN recruit_tiers t ON t.tier = s.tier"""

    def named(request: Request) -> str:
        email = request.headers.get("x-recruiter-email", "").strip().lower()
        if not EMAIL_RE.match(email):
            raise HTTPException(400, "X-Recruiter-Email is required")
        return email

    async def is_admin(email: str) -> bool:
        return email in admin_emails or bool(await pool.fetchval("SELECT 1 FROM admin_users WHERE email = $1", email))

    async def recruiter(request: Request, refused: str | None = None) -> tuple[str, Sponsor]:
        """The recruiter the recruit app names, still on the list (a removed one loses access at their next click), or
        an admin, who sees everyone. `refused`: why their email's domain did not let them join, for the record."""
        email = named(request)
        if await is_admin(email):
            return email, Sponsor(0, "PYFAC 12", "ADMIN", "", None, None, None, 100.0, admin=True)
        row = await pool.fetchrow(
            f"{SPONSOR_SQL} JOIN recruiters r ON r.sponsor_id = s.sponsor_id WHERE r.email = $1", email
        )
        if row is None:
            detail = {"path": request.url.path[:200]} | ({"reason": refused} if refused else {})
            await record(email, None, "denied", 403, detail=detail)
            raise HTTPException(403, "not a recruiter")
        return email, await load_sponsor(row)

    async def join_by_domain(email: str, hd: str) -> str | None:
        """At sign-in, someone not yet a recruiter whose email's domain a sponsor allows becomes one of its recruiters
        (migration 0026). Only with a Google Workspace account of exactly that domain (`hd`), unless the domain also
        takes plain verified addresses; never someone an admin removed, nor beyond the sponsor's seat cap. Returns why
        they were refused, or None (joined, or nothing to do)."""
        domain = email.rsplit("@", 1)[1]
        if await is_admin(email):
            return None
        async with pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """SELECT d.sponsor_id, d.workspace_only, s.seat_cap FROM recruit_domains d
                                         JOIN recruit_sponsors s ON s.sponsor_id = d.sponsor_id WHERE d.domain = $1""",
                domain,
            )
            if row is None or await conn.fetchval("SELECT 1 FROM recruiters WHERE email = $1", email):
                return None
            if row["workspace_only"] and hd != domain:
                return "not a Google Workspace account of the domain"
            if await conn.fetchval("SELECT 1 FROM recruit_blocked WHERE email = $1", email):
                return "removed by an admin"
            # One sign-in at a time per sponsor, so two at once can't both take the last seat.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('recruit_seats'), $1)", row["sponsor_id"])
            seats = await conn.fetchval("SELECT count(*) FROM recruiters WHERE sponsor_id = $1", row["sponsor_id"])
            if row["seat_cap"] is not None and seats >= row["seat_cap"]:
                return "the sponsor's seat cap is reached"
            await conn.execute(
                """INSERT INTO recruiters(email, sponsor_id, added_by, via_domain) VALUES($1, $2, $3, $4)
                                  ON CONFLICT (email) DO NOTHING""",
                email,
                row["sponsor_id"],
                f"domain {domain}",
                domain,
            )
        await record(email, row["sponsor_id"], "joined", 200, detail={"domain": domain, "workspace": hd == domain})
        return None

    async def sponsor_vector(sponsor: Sponsor) -> tuple[np.ndarray | None, str | None]:
        """The vector of the sponsor's description as it is now, embedded on first need. If the model can't be
        reached, the vector of the previous description serves until it can (the pool shifts a little late rather
        than recruiters seeing nobody)."""
        if not sponsor.description.strip():
            return None, None
        if (
            sponsor.vec is not None
            and sponsor.vec_sha256 == sha256(sponsor.description)
            and sponsor.vec_model == embedder.model_id
        ):
            return sponsor.vec, sponsor.vec_model
        try:
            [vector] = await embedder.embed([sponsor.description])
        except Exception as exc:
            log.exception("could not embed the description of sponsor %s", sponsor.id)
            if sponsor.vec is not None:
                return sponsor.vec, sponsor.vec_model
            raise HTTPException(503, "the search is not available right now, try again in a minute") from exc
        vec = np.array(vector, dtype=np.float32)
        await pool.execute(
            """UPDATE recruit_sponsors SET description_vec = $2, vec_model = $3, vec_sha256 = $4
                              WHERE sponsor_id = $1 AND description = $5""",
            sponsor.id,
            vec,
            embedder.model_id,
            sha256(sponsor.description),
            sponsor.description,
        )
        return vec, embedder.model_id

    warned = {"site": False}

    async def site_profiles(student_ids: list[str]) -> dict[str, dict]:
        """What the students confirmed on the site (same database, schema pyfac; column grants given by the
        orchestrator at start: orchestrator/admin.py STUDENT_RECRUIT_GRANTS). Empty in development."""
        if not student_ids:
            return {}
        try:
            rows = await pool.fetch(
                """SELECT u.id, u.email AS account_email, u.name AS account_name, p.first_name, p.last_name,
                          p.academic_status, p.establishment, p.establishment_other, p.github_url, p.linkedin_url
                   FROM pyfac.users u LEFT JOIN pyfac.attendee_profiles p ON p.user_id = u.id
                   WHERE u.id = ANY($1::text[])""",
                student_ids,
            )
        except (asyncpg.UndefinedTableError, asyncpg.InsufficientPrivilegeError, asyncpg.InvalidSchemaNameError) as exc:
            # Recruiters then see what the CVs say, without the students' own corrections: said once, not per request.
            if not warned["site"]:
                warned["site"] = True
                log.warning(
                    "cannot read the site's student tables (%s): profiles show the CVs only until the "
                    "orchestrator restarts and grants them again (STUDENT_RECRUIT_GRANTS)",
                    type(exc).__name__,
                )
            return {}
        warned["site"] = False
        return {r["id"]: dict(r) for r in rows}

    # Every candidate (each student's latest reviewed resume with a candidate vector), held until the fingerprint of
    # the set changes; and each sponsor's ranking of them, until that or the sponsor's settings change.
    FINGERPRINT_SQL = """SELECT count(*) || ':' || coalesce(md5(string_agg(
                             job_id::text || ':' || model || ':' || profile_at::text || ':' || coalesce(ontology_revision, 0),
                             ',' ORDER BY job_id)), '') FROM recruit_resumes"""
    hierarchy_held: dict = {"value": None, "version": None}

    async def hierarchy() -> domain_tree.Hierarchy:
        """The domain tree's hierarchy, loaded again when the ontology or the approved skill links change."""
        version = await skill_links.version(pool)
        if hierarchy_held["value"] is None or hierarchy_held["version"] != version:
            hierarchy_held.update(value=await domain_tree.load(pool), version=version)
        return hierarchy_held["value"]

    ERASED_SQL = "SELECT count(*) || ':' || coalesce(max(erased_at)::text, '') FROM erased_jobs"
    held: dict = {
        "fingerprint": None,
        "erased": None,
        "checked_at": 0.0,
        "rows": {},
        "rankings": {},
        "entries": {},
        "bm25": ranking.BM25({}),
        "credits": {},
    }

    async def entry_vectors(rows: dict) -> dict:
        """Each candidate's entry vectors (migration 0014) of their candidate vector's model, as unit rows."""
        try:
            found = await pool.fetch("SELECT job_id, model, vec FROM recruit_entry_vectors")
        except (asyncpg.UndefinedTableError, asyncpg.InsufficientPrivilegeError):
            log.warning("no recruit_entry_vectors (migration 0014): searches go without the best-entry channel")
            return {}
        grouped: dict = {}
        for e in found:
            row = rows.get(e["job_id"])
            if row is not None and e["model"] == row["model"]:
                grouped.setdefault(e["job_id"], []).append(as_array(e["vec"]))
        return {job: ranking.unit_rows(vs) for job, vs in grouped.items()}

    holding = asyncio.Lock()

    async def candidates(check: bool = False) -> dict:
        """The held candidates: loaded on first need; checked when `check`, when REFRESH_S has passed, or when a
        resume was erased since (always looked at); reloaded only if the resumes' fingerprint changed."""
        erased = await pool.fetchval(ERASED_SQL)
        due = (
            check
            or held["fingerprint"] is None
            or erased != held["erased"]
            or time.monotonic() - held["checked_at"] >= REFRESH_S
        )
        if not due:
            return held
        async with holding:
            fingerprint = await pool.fetchval(FINGERPRINT_SQL)
            if fingerprint != held["fingerprint"]:
                rows = await pool.fetch("""SELECT job_id, student_id, completed_at, content_type, blob_key, profile,
                                                  model, vec FROM recruit_resumes""")
                loaded = {
                    r["job_id"]: {**dict(r), "profile": r["profile"] or {}, "vec": as_array(r["vec"])} for r in rows
                }
                held.update(
                    fingerprint=fingerprint,
                    rankings={},
                    credits={},
                    rows=loaded,
                    entries=await entry_vectors(loaded),
                    bm25=ranking.BM25({j: ranking.profile_fields(r["profile"]) for j, r in loaded.items()}),
                )
                log.info(
                    "candidates loaded: %d, entry vectors for %d (fingerprint %s)",
                    len(rows),
                    len(held["entries"]),
                    fingerprint[:12],
                )
            held.update(erased=erased, checked_at=time.monotonic())
        return held

    def rank(
        rows: dict,
        vec: np.ndarray,
        model: str,
        tags: list,
        weights: list[float] | None = None,
        shown: list[dict] | None = None,
    ) -> list[tuple[float, float, float, uuid.UUID]]:
        """(closeness, cosine, cover, job id) of every candidate embedded by `model`, closest first. `shown`: per tag,
        each candidate's credit by meaning (a team's matching; never a pool's)."""
        mine = [r for r in rows.values() if r["model"] == model]
        if not mine:
            return []
        matrix = np.stack([r["vec"] for r in mine])
        cosines = matrix @ vec / (np.linalg.norm(matrix, axis=1) * (np.linalg.norm(vec) or 1.0) + 1e-12)
        ranked = []
        for r, cos in zip(mine, cosines.tolist()):
            meant = [c.get(r["job_id"], 0.0) for c in shown] if shown else None
            cover = skill_links.coverage(r["profile"].get("skills") or [], tags, weights, meant)
            ranked.append((skill_links.closeness(cos, cover, bool(tags)), cos, cover, r["job_id"]))
        ranked.sort(key=lambda t: (-t[0], str(t[3])))
        return ranked

    async def pool_of(sponsor: Sponsor) -> tuple[list[Student], int]:
        """(the pool, closest first; how many students it was drawn from). The share is of every student with a
        reviewed resume embedded by the sponsor's model, rounded up, so a tier with any share sees at least one.
        Admins: every student with a reviewed resume, vector or not, newest first."""
        if sponsor.admin:
            rows = await everyone()
            site = await site_profiles([r["student_id"] for r in rows])  # fresh: names and schools change
            students = [
                Student(
                    r["job_id"],
                    r["student_id"],
                    r["completed_at"],
                    r["content_type"],
                    r["blob_key"],
                    r["profile"] or {},
                    site.get(r["student_id"], {}),
                    1.0,
                )
                for r in rows
            ]
            return await certified(students), len(students)
        if not sponsor.percent:  # no share for the tier: nobody, and nothing to embed
            return [], 0
        vec, model = await sponsor_vector(sponsor)
        if vec is None:
            return [], 0
        held_now = await candidates()
        vec = as_array(vec)
        # The vector as used now, and the skill links its tags are matched through (an approval changes coverage).
        key = (
            sponsor.id,
            hashlib.sha1(vec.tobytes()).hexdigest(),
            model,
            sponsor.tags,
            await skill_links.version(pool) if sponsor.tags else None,
        )
        ranked = held_now["rankings"].get(key)
        if ranked is None:
            # With key skills, coverage can lift a student past a closer one: every candidate is ranked.
            ranked = rank(held_now["rows"], vec, model, await linked(sponsor.tags))
            held_now["rankings"][key] = ranked
        total = len(ranked)
        if not total:
            return [], 0
        size = min(total, math.ceil(total * sponsor.percent / 100 - 1e-9))
        chosen = ranked[:size]
        rows = {job: held_now["rows"][job] for *_, job in chosen if job in held_now["rows"]}
        site = await site_profiles([r["student_id"] for r in rows.values()])  # fresh: names and schools change
        return await certified(
            [
                Student(
                    r["job_id"],
                    r["student_id"],
                    r["completed_at"],
                    r["content_type"],
                    r["blob_key"],
                    r["profile"] or {},
                    site.get(r["student_id"], {}),
                    close,
                    cosine,
                    cover,
                )
                for close, cosine, cover, job in chosen
                if (r := rows.get(job)) is not None
            ]
        ), total

    async def certified(students: list[Student]) -> list[Student]:
        """The students, each profile with the skills its certificates attest (`certified_skills`: matched like the
        CV's own skills, never listed among them; retrieval/certificates.py), read from the catalogue as it is now."""
        held_certs = await cert_catalogue.catalogue(pool)
        for s in students:
            s.profile = {**s.profile, "certified_skills": held_certs.skills_of(s.profile)}
        return students

    # Admins' pool: every student's latest reviewed resume, vector or not. Held like the candidates, reloaded only
    # when a resume is reviewed, replaced or erased (its own fingerprint) or relinked (the candidates' fingerprint).
    EVERYONE_FINGERPRINT_SQL = """SELECT count(*) || ':' || coalesce(md5(string_agg(
                                      job_id::text || ':' || profile_at::text, ',' ORDER BY job_id)), '')
                                  FROM data_api_resumes WHERE student_id IS NOT NULL"""
    everyone_held: dict = {"key": None, "rows": []}

    async def everyone() -> list:
        held_now = await candidates()  # also notices erasures at once
        key = (await pool.fetchval(EVERYONE_FINGERPRINT_SQL), held_now["fingerprint"], held_now["erased"])
        if everyone_held["key"] != key:
            rows = await pool.fetch(
                """SELECT * FROM (SELECT DISTINCT ON (student_id) job_id, student_id, completed_at, content_type, blob_key,
                          profile FROM data_api_resumes WHERE student_id IS NOT NULL
                          ORDER BY student_id, completed_at DESC) latest
                   ORDER BY completed_at DESC, job_id"""
            )
            everyone_held.update(key=key, rows=[dict(r) for r in rows])
        return everyone_held["rows"]

    async def in_pool(sponsor: Sponsor, job_id: uuid.UUID) -> Student | None:
        students, _ = await pool_of(sponsor)
        return next((s for s in students if s.job_id == job_id), None)

    async def waited_vector(task: asyncio.Task | None) -> np.ndarray | None:
        """The query's embedding if it is there within QUERY_VECTOR_WAIT_S (kept for the next search otherwise)."""
        if task is None:
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(task), QUERY_VECTOR_WAIT_S)
        except Exception:  # slow or failed: without the vector channels this time
            return None

    async def query_relevance(vec: np.ndarray | None, students: list[Student]) -> dict[uuid.UUID, float]:
        """Each student's cosine with the query's embedding (their candidate vector): the whole profile's closeness
        to what is asked. Empty without the query's vector."""
        if vec is None:
            return {}
        rows = (await candidates())["rows"]
        out = {}
        norm = float(np.linalg.norm(vec)) or 1.0
        for st in students:
            row = rows.get(st.job_id)
            if row is not None and row["model"] == embedder.model_id:
                v = row["vec"]
                out[st.job_id] = float(v @ vec) / ((float(np.linalg.norm(v)) or 1.0) * norm)
        return out

    async def ontology_reading(q: str) -> SearchIntent | None:
        """A search read without the model (none configured, over budget, or too slow this time): the typed phrases
        of up to three words that are a skill's name in the ontology ("ml", "machine learning", "apprentissage
        automatique") become that skill, by its preferred name, longest first. So "ML" and "Machine Learning" find
        the same students with or without the model. A query that is only skill names makes them must-haves; in a
        sentence ("flutter devs for a delivery app, docker is a plus") code can't tell required from optional, so
        they only rank (nice-to-haves) and nobody is left out. The other words are left to the embedding. None when no
        phrase is a skill."""
        words = [w for w in re.split(r"[\s,;]+", q.strip()) if w][:12]
        spans = [(i, n, " ".join(words[i : i + n])) for n in (3, 2, 1) for i in range(len(words) - n + 1)]
        known = {x.label: x for x in await linked(tuple(dict.fromkeys(text for *_, text in spans))) if x.concepts}
        taken: set[int] = set()
        skills: list[str] = []
        said: list[Said] = []
        for i, n, text in spans:  # longest phrases first, each word used once
            if text in known and not taken & set(range(i, i + n)):
                taken |= set(range(i, i + n))
                link = known[text]
                name = next(iter(sorted(link.names.values())), text)
                if name not in skills:
                    skills.append(name)
                said.append(Said(item=name, words=text))
        if not skills:
            return None
        rest = [w for i, w in enumerate(words) if i not in taken and len(fold(w)) > 2]
        if len(rest) <= 1:  # "ML", "react docker", "python developers"
            return SearchIntent(must_have=skills[:8], said=said[:20])
        return SearchIntent(nice_to_have=skills[:8], said=said[:20])

    def has_skill(st: Student, w: skill_links.Linked) -> bool:
        return ranking.has_skill(st, w, skill_links)

    def asked_by(wanted: list) -> Callable[[dict], bool] | None:
        """Whether one skill of a student's is one of `wanted` (by concept or name), or None when nothing was asked."""
        return (lambda k: any(skill_links.has([k], w) for w in wanted)) if wanted else None

    def near_by(wanted: list) -> Callable[[dict], bool] | None:
        """Whether one skill of a student's is near one of `wanted` (retrieval/skills.py), or None."""
        return (lambda k: any(skill_links.near([k], w) for w in wanted)) if wanted else None

    async def instructed_vectors(texts: list[str], instruction: str) -> list[np.ndarray | None]:
        """Each text's embedding read as `instruction` says (a skill or a role asked: retrieval/ranking.py), kept
        like a query's. None for each when embedding fails: the search goes without meaning this time."""
        keys = [(embedder.model_id, instruction + normalize_query(x)) for x in texts]
        missing = list(dict.fromkeys(k for k in keys if k not in query_vectors))
        if missing:
            try:
                vectors = await asyncio.wait_for(embedder.embed([k[1] for k in missing]), QUERY_VECTOR_WAIT_S)
            except Exception:
                log.warning("could not embed %d skills or roles asked: searching without their meaning", len(missing))
                return [query_vectors.get(k) for k in keys]
            for k, v in zip(missing, vectors):
                query_vectors[k] = np.asarray(v, dtype=np.float32)
            while len(query_vectors) > 2000:
                query_vectors.popitem(last=False)
        return [query_vectors.get(k) for k in keys]

    async def by_meaning(students: list[Student], wanted: list) -> list[dict]:
        """Per skill asked, each student's credit for it by meaning (ranking.shown_credit), read against `students`;
        an empty dict for a skill that could not be embedded."""
        if not wanted or not students:
            return [{} for _ in wanted]
        entries = (await candidates())["entries"]
        keys = [s.job_id for s in students]
        vectors = await instructed_vectors([w.label for w in wanted], ranking.SKILL_INSTRUCTION)
        return [ranking.shown_credit(ranking.best_entry(entries, v, keys)) if v is not None else {} for v in vectors]

    async def role_closeness(students: list[Student], roles: list[str]) -> dict | None:
        """Each student's closeness to the roles asked: the sum, over roles, of their entry closest to it."""
        if not roles or not students:
            return None
        entries = (await candidates())["entries"]
        keys = [s.job_id for s in students]
        out: dict = {}
        for v in await instructed_vectors(roles, ranking.ROLE_INSTRUCTION):
            if v is not None:
                for k, c in ranking.best_entry(entries, v, keys).items():
                    out[k] = out.get(k, 0.0) + c
        return out or None

    async def search_by_intent(
        found: list[Student],
        intent: SearchIntent,
        q: str,
        vec: np.ndarray | None,
        recheck_as: str | None,
        members: list[Student] | None = None,
    ) -> tuple[list[Student], dict]:
        """The students matching a search as the model read it (retrieval/ranking.py), in SEARCH_ORDER: the reading
        settled against the whole pool (`members`, else `found`: never the filtered students, so ticking a filter
        never asks the model again; a must-have nobody has is shown back to the model once, as `recheck_as`'s
        budget, then searched as a topic), selected among `found`, and ordered. Also returns what the search should say and log:
        the settled reading, relaxed, the must-haves dropped, near names, the skills asked, each student's credit by
        meaning for each (`shown`, by label), and each student's rank in each fused channel (for the log)."""

        async def link(labels: list[str]) -> list:
            return await linked(tuple(labels))

        async def recheck(labels: list[str]):
            return await reader.recheck(q, intent, labels, recheck_as)

        intent, dropped = await ranking.settle(
            intent, members if members is not None else found, link, skill_links, recheck if recheck_as else None
        )
        must = await linked(tuple(intent.must_have))
        nice = await linked(tuple(intent.nice_to_have))
        shown = await by_meaning(found, [*must, *nice])
        rows, relaxed, notes = ranking.select(found, intent, must, nice, skill_links, shown)
        held_certs = await cert_catalogue.catalogue(pool)
        info = {
            "intent": intent,
            "relaxed": relaxed,
            "dropped": dropped,
            "near_names": bool(notes.get("near_names")),
            "with_all": sum(1 for row in rows if row[7] == len(must)) if must else None,
            "must": must,
            "nice": nice,
            "channels": {},
            "certificates": [(c, held_certs.asked(c.name)) for c in intent.certifications],
            "shown": {w.label: credits for w, credits in zip([*must, *nice], shown)},
        }
        dense = await query_relevance(vec, [row[5] for row in rows])
        if SEARCH_ORDER == "lexicographic":
            return ranking.lexicographic(rows, dense), info
        held_now = await candidates()
        keys = [row[5].job_id for row in rows]
        concept_names = lambda: [n for w in (*must, *nice) for n in w.names.values()]  # noqa: E731
        bm25 = held_now["bm25"].scores(ranking.query_terms(q, intent, concept_names), keys)
        entries = ranking.best_entry(held_now["entries"], vec, keys) if vec is not None else None
        roles = await role_closeness([row[5] for row in rows], intent.roles)
        languages = ranking.language_scores([row[5] for row in rows], intent.languages)
        certificates = ranking.certificate_scores(
            [row[5] for row in rows], info["certificates"], await cert_catalogue.catalogue(pool)
        )
        return ranking.fused(
            rows,
            skills_asked=bool(must or nice),
            bm25=bm25,
            dense=dense,
            entries=entries,
            roles=roles,
            languages=languages,
            certificates=certificates,
            languages_only=not (intent.skills or intent.topics or intent.names or intent.roles),
            explain=info["channels"],
        ), info

    async def by_words(found: list[Student], words: list[str], q: str, vec: np.ndarray | None) -> list[Student]:
        """A search without a reading (no model, over budget, or slow this time): every student stays (2026-10-26:
        "developer" as typed kept only the CVs with that very word), ordered by weighted Reciprocal Rank Fusion of the
        words found and where (`Student.found`, MUST_WEIGHT votes: they stand for the must-haves a reading would give),
        BM25, the profile's vector and its best entry. A student whose name is every word typed comes first: a name is
        who, not how close."""
        keys = [s.job_id for s in found]
        named = [s for s in found if set(words) <= set(search_words(s.name))]
        held_now = await candidates()
        channels = [
            ("words", ranking.MUST_WEIGHT, {s.job_id: float(s.found(words)) for s in found}),
            ("bm25", 1.0, held_now["bm25"].scores(ranking.query_terms(q, None), keys)),
        ]
        if vec is not None:
            channels += [
                ("dense", 1.0, await query_relevance(vec, found)),
                ("entries", 1.0, ranking.best_entry(held_now["entries"], vec, keys)),
            ]
        fused_score = ranking.weighted_rrf(channels, keys)
        first = {s.job_id for s in named}
        position = {k: i for i, k in enumerate(keys)}
        return sorted(found, key=lambda s: (s.job_id not in first, -fused_score.get(s.job_id, 0.0), position[s.job_id]))

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    # ── the recruit app ──

    recruit = [Depends(caller_secret(recruit_secret))]

    @app.get("/internal/recruit/me", dependencies=recruit)
    async def me(request: Request, signin: bool = False, hd: str = ""):
        refused = await join_by_domain(named(request), hd.strip().lower()) if signin else None
        email, sponsor = await recruiter(request, refused)
        if signin:
            if not sponsor.admin:
                await pool.execute("UPDATE recruiters SET last_seen_at = now() WHERE email = $1", email)
            await record(email, sponsor.record_id, "signin", 200)
        return {
            "email": email,
            "admin": sponsor.admin,
            "sponsor": None if sponsor.admin else {"id": sponsor.id, "name": sponsor.name},
        }

    def given_reading(
        must: list[str],
        nice: list[str],
        stress: list[str],
        topic: list[str],
        place: list[str],
        name: list[str],
        role: list[str],
        lang: list[str] = (),
        lang_nice: list[str] = (),
        cert: list[str] = (),
        cert_nice: list[str] = (),
    ) -> SearchIntent:
        """A reading the recruiter edited on the page (moved, removed or added skills, places, names, roles, languages,
        certificates), as the model's would be: no item twice, none longer than 60 characters, a skill never both
        required and optional, nor a language or certificate asked."""

        def clean(items: list[str], n: int, skip: set[str] = frozenset()) -> list[str]:
            return dedupe([x.strip()[:60] for x in items if x and x.strip()], skip)[:n]

        languages = spoken(
            [
                x
                for required, items in ((True, lang), (False, lang_nice))
                for text in items[:4]
                if (x := Spoken.from_sent(text[:60], required)) is not None
            ]
        )
        certifications = certificates_asked(
            [
                Certified(name=text[:60], plus=not required)
                for required, items in ((True, cert), (False, cert_nice))
                for text in items[:4]
                if text and text.strip()
            ]
        )
        speaks = {fold(x.language) for x in languages} | {fold(x.name) for x in certifications}
        must_have = clean(must, 8, speaks)
        nice_to_have = clean(nice, 8, {fold(x) for x in must_have} | speaks)
        asked = {fold(x) for x in [*must_have, *nice_to_have]}
        return SearchIntent(
            must_have=must_have,
            nice_to_have=nice_to_have,
            stressed=[x for x in clean(stress, 4) if fold(x) in asked],
            topics=clean(topic, 6),
            locations=clean(place, 4),
            names=clean(name, 4),
            roles=clean(role, 3),
            languages=languages,
            certifications=certifications,
        )

    def with_codes(intent: SearchIntent, students: list[Student]) -> SearchIntent:
        """Each language asked without its ISO code (one the recruiter typed) given the code the pool's CVs give that
        name, when they agree on one: "English" then also finds the CVs that say "Anglais"."""
        if all(x.code for x in intent.languages):
            return intent
        codes: dict[str, set[str]] = {}
        for s in students:
            for lang in s.profile.get("languages") or []:
                if lang.get("code") and lang.get("language"):
                    codes.setdefault(fold(lang["language"]), set()).add(lang["code"])
        return intent.model_copy(
            update={
                "languages": [
                    x
                    if x.code or len(found := codes.get(fold(x.language), set())) != 1
                    else x.model_copy(update={"code": next(iter(found))})
                    for x in intent.languages
                ]
            }
        )

    def reading_json(intent: SearchIntent, q: str, source: str, info: dict) -> dict:
        """The reading as the page shows it and sends it back (`q`: the search it belongs to). Statuses and schools are
        not in it: they are the sidebar's ticks."""
        exact = {c.name: a.exact for c, a in info.get("certificates") or []}
        return {
            "q": q,
            "source": source,
            "must": intent.must_have,
            "nice": intent.nice_to_have,
            "stressed": intent.stressed,
            "topics": intent.topics,
            "places": intent.locations,
            "names": intent.names,
            "roles": intent.roles,
            "said": [x.model_dump() for x in intent.said],
            "languages": [
                {"label": x.label, "sent": x.sent(), "required": x.required, **x.model_dump(exclude={"plus"})}
                for x in intent.languages
            ],
            # A certificate asked, and the certificate it names when the catalogue knows exactly one ("CCNA":
            # Cisco Certified Network Associate).
            "certifications": [
                {"name": x.name, "sent": x.sent(), "required": x.required, "certificate": exact.get(x.name)}
                for x in intent.certifications
            ],
            "dropped": info.get("dropped") or [],
            "relaxed": bool(info.get("relaxed")),
            "near_names": bool(info.get("near_names")),
        }

    @app.get("/internal/recruit/students", dependencies=recruit)
    async def students(
        request: Request,
        q: str = Query("", max_length=MAX_QUERY),
        status: list[str] = Query([]),
        school: list[str] = Query([]),
        year: list[str] = Query([]),
        skill: list[str] = Query([]),
        domain: list[str] = Query([]),
        rq: str | None = Query(None, max_length=MAX_QUERY),
        must: list[str] = Query([]),
        nice: list[str] = Query([]),
        stress: list[str] = Query([]),
        topic: list[str] = Query([]),
        place: list[str] = Query([]),
        name: list[str] = Query([]),
        role: list[str] = Query([]),
        lang: list[str] = Query([]),
        lang_nice: list[str] = Query([]),
        cert: list[str] = Query([]),
        cert_nice: list[str] = Query([]),
        page: int = Query(1, ge=1, le=1000),
    ):
        """The pool, searched and filtered. The search is read by the model (retrieval/intent.py), or, when the page
        sends a reading for the same words (`rq` = q, and must, nice, stress, topic, place, name, role, lang, lang_nice,
        cert, cert_nice),
        that reading as the recruiter edited it: no model call. Statuses and schools read in a search become ticks, beside the others.

        Facets are counted over the students every other filter keeps (a facet's own ticks aside, so ticking one
        school still shows how many the others have); domains are cut from ESCO where they tell this pool apart
        (retrieval/domains.py), and a student must be in every domain ticked. The order with no search is the pool's
        own: never shown as a score. Everything is counted within the pool: nothing says it is a selection."""
        email, sponsor = await recruiter(request)
        members, _ = await pool_of(sponsor)
        h = await hierarchy()
        in_domains = {s.job_id: h.of_student(s.profile.get("skills") or []) for s in members}

        # The query's embedding starts now, beside its reading, so neither waits for the other.
        vector_task = asyncio.ensure_future(query_vector(q)) if q.strip() else None
        if vector_task is not None:  # a failure after the search stopped waiting is collected, not left unretrieved
            vector_task.add_done_callback(lambda t: t.cancelled() or t.exception())
        if rq is not None and normalize_query(rq) == normalize_query(q):
            intent, source = (
                given_reading(must, nice, stress, topic, place, name, role, lang, lang_nice, cert, cert_nice),
                "edited",
            )
            # Where its words were read from: the reading kept for these words (no model call), else the ontology's.
            before = await reader.cached(q) or (await ontology_reading(q) if q.strip() else None)
            if before is not None:
                intent = intent.model_copy(update={"said": said_in(before.said, intent, q, [*status, *school])})
        else:
            intent, source = await reader.read(q, email) if q.strip() else (None, "none")
            if intent is None and q.strip():
                intent = await ontology_reading(q)
                source = "ontology" if intent else source
        if intent is not None and intent.topics and intent.skills:
            # A topic that is one of the skills by another name ("ML" beside "machine learning") is dropped.
            skill_concepts = {u for x in await linked(tuple(intent.skills)) for u in x.concepts}
            topics = await linked(tuple(intent.topics))
            intent = intent.model_copy(update={"topics": [t.label for t in topics if not t.concepts & skill_concepts]})
        if intent is not None:
            # What a search says the students study and where are ticks from now on: one set of filters, not two.
            status = list(dict.fromkeys([*status, *intent.statuses]))
            school = list(dict.fromkeys([*school, *intent.schools]))
            intent = with_codes(intent.model_copy(update={"statuses": [], "schools": []}), members)
        if intent is not None and intent.empty() and source != "edited":
            intent = None  # nothing read: the words as typed
        words = search_words(q) if intent is None else []

        wanted_skills = {fold(x) for x in skill if x}
        wanted_domains = {d for d in domain if d}
        places = intent.locations if intent else []
        names = intent.names if intent else []

        year = [y for y in dict.fromkeys(year) if y.isdigit()][:8]

        def kept(
            *, st=status, sc=school, yr=year, sk=wanted_skills, dm=wanted_domains, pl=places, nm=names
        ) -> list[Student]:
            """The pool's students these filters keep: ticks, then the reading's places and names. Skills asked and
            words typed never filter (they order)."""
            out = [
                s
                for s in members
                if (not st or s.status in st)
                and (not sc or s.school in sc)
                and (not yr or s.year in yr)
                and sk <= {fold(n) for n in s.skills()}
                and dm <= in_domains[s.job_id]
            ]
            if pl or nm:
                rows, _, _ = ranking.select(out, SearchIntent(locations=pl, names=nm), [], [], skill_links)
                out = [row[5] for row in rows]
            return out

        found = kept(pl=[], nm=[])  # the reading's own filters apply in the search below
        vec = await waited_vector(vector_task)
        info: dict = {}
        if intent is not None and not intent.empty():
            found, info = await search_by_intent(
                found, intent, q, vec, email if source in ("model", "memory", "database") else None, members
            )
            intent = info["intent"]
        elif intent is not None:  # every chip removed: the words' closeness only
            relevance = await query_relevance(vec, found)
            found = sorted(found, key=lambda s: -relevance.get(s.job_id, 0.0))
        elif words:
            found = await by_words(found, words, q, vec)
        start = (page - 1) * PAGE_SIZE
        shown = found[start : start + PAGE_SIZE]
        must_l, nice_l = info.get("must", []), info.get("nice", [])
        # A must-have nobody lists is said once above the list, not missed on every card.
        gone = {fold(x) for x in info.get("dropped") or []}
        card_nice = [w for w in nice_l if fold(w.label) not in gone]

        # Facets: each counted over what every other filter keeps.
        facets = {"status": {}, "school": {}, "year": {}, "skill": {}}
        for key, among, ticks in (
            ("status", kept(st=[]), status),
            ("school", kept(sc=[]), school),
            ("year", kept(yr=[]), year),
        ):
            facets[key] = dict.fromkeys(ticks, 0)  # a tick stays in view (to be unticked), even at 0
            for s in among:
                value = getattr(s, key)
                if value:
                    facets[key][value] = facets[key].get(value, 0) + 1
        for s in found:
            for n in set(s.skills()):
                facets["skill"][n] = facets["skill"].get(n, 0) + 1
        top_skills = sorted(facets["skill"].items(), key=lambda kv: (-kv[1], kv[0].casefold()))[:40]
        # The domains' tree is cut over the whole pool (it would reshape at every tick otherwise); its counts are of
        # the students every other filter keeps.
        among = [in_domains[s.job_id] for s in kept(dm=set())]

        def recount(node: dict) -> dict | None:
            """The node with its count among them, or None when it has none and nothing in it is ticked."""
            kids = [c for c in map(recount, node.get("children") or []) if c is not None]
            count = sum(1 for d in among if node["id"] in d)
            if not count and not kids and node["id"] not in wanted_domains:
                return None
            return {**node, "count": count, **({"children": kids} if "children" in node else {})}

        domains = [n for n in map(recount, domain_tree.tree(h, list(in_domains.values()))) if n is not None]

        # Who has each skill asked, among the students found: counted on its chip, and the must-haves' overlap is how
        # many have them all.
        having = {
            w.label: {s.job_id for s in found if ranking.has_skill(s, w, skill_links)} for w in [*must_l, *card_nice]
        }
        speaks = intent.languages if intent else []
        # Each language asked: who speaks it at the level asked (or over), on its chip too.
        having.update(
            {
                x.label: {s.job_id for s in found if ranking.language_match(s.profile, x)["state"] == "has"}
                for x in speaks
            }
        )
        # Each certificate asked: who holds it (one it names, not one near it), on its chip too.
        held_certs = await cert_catalogue.catalogue(pool)
        holds = info.get("certificates") or []
        having.update(
            {c.name: {s.job_id for s in found if held_certs.match(s.profile, a)["state"] == "has"} for c, a in holds}
        )
        with_all = len(set.intersection(*(having[w.label] for w in must_l))) if must_l else None

        # Relaxed (nobody has every must-have): how many would have all the others, each one made a plus instead.
        if_plus = []
        if info.get("relaxed") and len(must_l) > 1:
            for w in must_l:
                rest = [having[x.label] for x in must_l if x is not w]
                n = len(set.intersection(*rest)) if rest else 0
                if n:
                    if_plus.append({"skill": w.label, "count": n})
            if_plus.sort(key=lambda x: -x["count"])

        # Nobody: what one filter fewer would find.
        without = []
        if not found and members:
            options = [
                ("status", None, lambda: kept(st=[])) if status else None,
                ("school", None, lambda: kept(sc=[])) if school else None,
                ("year", None, lambda: kept(yr=[])) if year else None,
                *[("skill", x, lambda x=x: kept(sk=wanted_skills - {fold(x)})) for x in skill if x],
                *[("domain", d, lambda d=d: kept(dm=wanted_domains - {d})) for d in wanted_domains],
                *[("place", p, lambda p=p: kept(pl=[x for x in places if x != p])) for p in places],
                *[("name", n, lambda n=n: kept(nm=[x for x in names if x != n])) for n in names],
            ]
            for kind, value, count in filter(None, options):
                n = len(count())
                if n:
                    without.append(
                        {
                            "kind": kind,
                            "value": value,
                            "count": n,
                            **({"label": h.label(value)} if kind == "domain" else {}),
                        }
                    )
            without = sorted(without, key=lambda x: -x["count"])[:4]

        channels = info.get("channels") or {}
        await record(
            email,
            sponsor.record_id,
            "list",
            200,
            detail={
                "q": q[:MAX_QUERY],
                "status": status[:10],
                "school": school[:10],
                "year": year,
                "skill": skill[:10],
                "domain": domain[:10],
                "page": page,
                "count": len(found),
                "read": source,
                **({"intent": intent.model_dump()} if intent else {}),
                **({"dropped": info["dropped"]} if info.get("dropped") else {}),
                **{k: info[k] for k in ("with_all", "relaxed", "near_names") if info.get(k)},
                # Each shown student's rank in each channel, in order: what a learning-to-rank model would learn from.
                **({"channels": [channels.get(s.job_id, {}) for s in shown]} if channels else {}),
            },
        )

        # Recruiters see how their search was read and what each student has of it, or misses (the user's rule,
        # 2026-10-26, replacing "the order, never why"); never a score, nor anything about the pool's making.
        wanted = [*must_l, *nice_l]
        asked, near = asked_by(wanted), near_by(wanted)
        shown_by = info.get("shown") or {}
        return {
            "students": [
                {
                    **s.card(asked, near),
                    **(
                        {
                            "match": explain.matches(
                                s.profile,
                                must_l,
                                card_nice,
                                {k: v.get(s.job_id, 0.0) for k, v in shown_by.items()},
                                speaks,
                                [
                                    {**held_certs.match(s.profile, a), "level": "must" if c.required else "nice"}
                                    for c, a in holds
                                ],
                            )
                        }
                        if must_l or card_nice or speaks or holds
                        else {}
                    ),
                }
                for s in shown
            ],
            "count": len(found),
            "pool": len(members),
            "page": page,
            "page_size": PAGE_SIZE,
            "read": source,
            "reading": reading_json(intent, q, source, info) if intent is not None else None,
            "filters": {"status": status, "school": school, "year": year},
            "if_plus": if_plus,
            "without": without,
            "having": {label: len(ids) for label, ids in having.items()},
            "with_all": with_all,
            "highlight": [*intent.must_have, *intent.nice_to_have] if intent else [],
            "facets": {
                "status": facets["status"],
                "school": facets["school"],
                "year": facets["year"],
                "skill": dict(top_skills),
                "domain": domains,
                # names of ticked domains the tree may not show any more (the pool moved)
                "domain_labels": {d: h.label(d) for d in wanted_domains},
            },
        }

    @app.get("/internal/recruit/skills", dependencies=recruit)
    async def skill_suggestions(request: Request, prefix: str = Query("", max_length=60)):
        """Skills to add to a search as it is typed: the pool's own (a name or a CV spelling of it, a word of which
        starts with what is typed), most students first. Never a skill from outside the pool."""
        _, sponsor = await recruiter(request)
        typed = fold(prefix).strip()
        if len(typed) < 1:
            return {"skills": []}
        members, _ = await pool_of(sponsor)
        counts: dict[str, list] = {}  # folded name → [name as written, students, starts]
        for s in members:
            for k in s.profile.get("skills") or []:
                name = unversioned((k.get("name") or "").strip())
                spellings = [name, *(k.get("aliases") or [])]
                hits = [fold(x) for x in spellings if x and any(w.startswith(typed) for w in fold(x).split())]
                if not name or not hits:
                    continue
                entry = counts.setdefault(fold(name), [name, set(), False])
                entry[1].add(s.job_id)
                entry[2] = entry[2] or any(x.startswith(typed) for x in hits)
        ranked = sorted(counts.values(), key=lambda e: (not e[2], -len(e[1]), e[0].casefold()))
        return {"skills": [e[0] for e in ranked[:8]]}

    async def asked_skills(must: list[str], nice: list[str]) -> tuple[list, list]:
        must_l = await linked(tuple(dedupe([x.strip()[:60] for x in must if x.strip()])[:8]))
        nice_l = await linked(
            tuple(dedupe([x.strip()[:60] for x in nice if x.strip()], {fold(w.label) for w in must_l})[:8])
        )
        return must_l, nice_l

    @app.get("/internal/recruit/students/{job_id}", dependencies=recruit)
    async def student(
        request: Request,
        job_id: uuid.UUID,
        must: list[str] = Query([]),
        nice: list[str] = Query([]),
        cert: list[str] = Query([]),
        cert_nice: list[str] = Query([]),
    ):
        """One student's profile, each certificate with the catalogue's name and kind for it when it knows it; with
        the skills and certificates of the search it was opened from (must, nice, cert, cert_nice), what they have of
        them and where their CV shows it."""
        email, sponsor = await recruiter(request)
        if not await within_limit(email, "profile"):
            await record(email, sponsor.record_id, "profile", 429, job_id=job_id)
            raise HTTPException(429, "too many profiles opened in the last hour", headers={"Retry-After": "3600"})
        found = await in_pool(sponsor, job_id)
        await record(email, sponsor.record_id, "profile", 200 if found else 404, job_id=job_id)
        if found is None:
            raise HTTPException(404, "no such student")  # out of the pool and unknown look the same
        body = found.detail()
        held_certs = await cert_catalogue.catalogue(pool)
        body["profile"]["certifications"] = [
            {
                **c,
                **(
                    {"known": {"name": k.name, "short": k.short, "issuer": k.issuer, "kind": k.kind}}
                    if (k := held_certs.of(c)) is not None
                    else {}
                ),
            }
            for c in body["profile"].get("certifications") or []
        ]
        holds = certificates_asked(
            [
                Certified(name=x[:60], plus=not required)
                for required, items in ((True, cert), (False, cert_nice))
                for x in items[:4]
                if x and x.strip()
            ]
        )
        if must or nice or holds:
            must_l, nice_l = await asked_skills(must, nice)
            members, _ = await pool_of(sponsor)  # credit by meaning is read against the pool, as in the list
            shown = await by_meaning(members, [*must_l, *nice_l])
            body["match"] = explain.matches(
                found.profile,
                must_l,
                nice_l,
                {w.label: c.get(job_id, 0.0) for w, c in zip([*must_l, *nice_l], shown)},
                certificates=[
                    {
                        **held_certs.match(found.profile, held_certs.asked(c.name)),
                        "level": "must" if c.required else "nice",
                    }
                    for c in holds
                ],
            )
        return Response(
            json.dumps(body, ensure_ascii=False), media_type="application/json", headers={"Cache-Control": "no-store"}
        )

    @app.get("/internal/recruit/students/{job_id}/file", dependencies=recruit)
    async def student_file(request: Request, job_id: uuid.UUID):
        email, sponsor = await recruiter(request)
        if not await within_limit(email, "file"):
            await record(email, sponsor.record_id, "file", 429, job_id=job_id)
            raise HTTPException(429, "too many files read in the last hour", headers={"Retry-After": "3600"})
        found = await in_pool(sponsor, job_id)
        if found is None or found.content_type not in EXTENSIONS:
            await record(email, sponsor.record_id, "file", 404, job_id=job_id)
            raise HTTPException(404, "no such file")
        try:
            data = await blobs.get(found.blob_key)
        except Exception as exc:
            log.warning("file of %s not found (%s): %s", job_id, found.blob_key, exc)
            await record(email, sponsor.record_id, "file", 410, job_id=job_id)
            raise HTTPException(410, "the file is no longer kept") from exc
        await record(email, sponsor.record_id, "file", 200, job_id=job_id)
        filename = f"{safe_filename(found.name)}.{EXTENSIONS[found.content_type]}"
        return Response(
            data,
            media_type=found.content_type,
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{_quote(filename)}",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/internal/recruit/download", dependencies=recruit)
    async def download_all(request: Request):
        """Every CV in the pool, named after the student, and students.csv (one row each: who, where they study,
        their strongest skills, the file's name in the zip). Streamed as it is made."""
        email, sponsor = await recruiter(request)
        if not await within_limit(email, "download_all"):
            await record(email, sponsor.record_id, "download_all", 429)
            raise HTTPException(
                429, "the pool was downloaded too often in the last hour", headers={"Retry-After": "3600"}
            )
        members, _ = await pool_of(sponsor)
        if not members:
            await record(email, sponsor.record_id, "download_all", 404)
            raise HTTPException(404, "no students to download yet")
        await record(email, sponsor.record_id, "download_all", 200, detail={"students": len(members)})

        async def stream():
            sink = _Sink()
            used: set[str] = set()
            rows = []
            with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED) as z:  # PDFs and DOCX are compressed
                for s in sorted(members, key=lambda s: (fold(s.last_name), fold(s.name))):
                    filename = ""
                    if s.content_type in EXTENSIONS:
                        try:
                            data = await blobs.get(s.blob_key)
                        except Exception as exc:
                            log.warning("file of %s not found (%s): %s", s.job_id, s.blob_key, exc)
                        else:
                            base = safe_filename(s.name)
                            filename = f"{base}.{EXTENSIONS[s.content_type]}"
                            n = 2
                            while filename.casefold() in used:
                                filename = f"{base} ({n}).{EXTENSIONS[s.content_type]}"
                                n += 1
                            used.add(filename.casefold())
                            z.writestr(f"CVs/{filename}", data)
                            yield sink.drain()
                    card = s.card()
                    rows.append(
                        [
                            card["name"],
                            card["email"] or "",
                            card["academic_status"] or "",
                            card["study_year"] or "",
                            card["school_name"] or card["school"] or "",
                            card["headline"] or "",
                            ", ".join(s.skills(12)),
                            s.site.get("linkedin_url") or "",
                            s.site.get("github_url") or "",
                            f"CVs/{filename}" if filename else "",
                        ]
                    )
                table = io.StringIO()
                writer = csv.writer(table)
                writer.writerow(
                    [
                        "name",
                        "email",
                        "academic_status",
                        "study_year",
                        "school",
                        "headline",
                        "skills",
                        "linkedin",
                        "github",
                        "cv",
                    ]
                )
                writer.writerows(rows)
                z.writestr(
                    zipfile.ZipInfo("students.csv", date_time=dt.datetime.now().timetuple()[:6]),
                    "﻿" + table.getvalue(),
                    compress_type=zipfile.ZIP_DEFLATED,
                )  # BOM: Excel reads UTF-8
            yield sink.drain()

        day = dt.date.today().isoformat()
        filename = f"PYFAC 12 - {'all students' if sponsor.admin else safe_filename(sponsor.name)} - {day}.zip"
        return StreamingResponse(
            stream(),
            media_type="application/zip",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{_quote(filename)}",
                "Cache-Control": "no-store",
            },
        )

    # ── the data API's matching for other teams ──

    query_vectors: OrderedDict[tuple[str, str], np.ndarray] = OrderedDict()

    async def query_vector(q: str, size: int = MAX_QUERY) -> np.ndarray:
        """The embedding of the query's first `size` characters, kept (by its folded wording and the model) so a
        repeated query embeds once."""
        key = (embedder.model_id, normalize_query(q[:size]))
        if key in query_vectors:
            query_vectors.move_to_end(key)
            return query_vectors[key]
        try:
            [vector] = await embedder.embed([q[:size]])
        except Exception as exc:
            log.exception("could not embed a match query")
            raise HTTPException(503, "matching is not available right now, try again in a minute") from exc
        vec = np.asarray(vector, dtype=np.float32)
        query_vectors[key] = vec
        while len(query_vectors) > 2000:
            query_vectors.popitem(last=False)
        return vec

    @app.post("/internal/match", dependencies=[Depends(caller_secret(match_secret))])
    async def match(body: MatchRequest):
        """Every student with a reviewed resume embedded by the current model, ranked against the query; no pool, no
        model call per student. The query's words (names, companies, topics) weigh through its embedding, not as
        filters: a team's query is matched, not searched."""
        intent, source = await reader.read(body.query, body.caller)
        vec = await query_vector(body.query)
        must = await linked(tuple(intent.must_have)) if intent else []
        nice = await linked(tuple(intent.nice_to_have)) if intent else []
        places = [fold(x) for x in intent.locations] if intent else []

        def keep(s: Student) -> bool:
            if intent and intent.statuses and s.status not in intent.statuses:
                return False
            if intent and intent.schools and s.school not in intent.schools:
                return False
            return not places or any(phrase_in(x, s.places()) for x in places)

        ranked, met, credits = await ranked_students(vec, must, nice, keep)
        return {
            "understood": intent.model_dump() if intent else None,
            "read": source,
            **matched(ranked, must, nice, met, credits, body.offset, body.limit, body.profiles),
        }

    async def meaning_credits(labels: list[str]) -> list[dict]:
        """Per skill, every student's credit for it by meaning (ranking.shown_credit, by job id), read against every
        student embedded by the current model: a team's matching has no pool. Kept with the candidates (reset when
        they change); an empty dict for a skill that could not be embedded this time."""
        held_now = await candidates()
        kept = held_now["credits"]
        missing = [x for x in dict.fromkeys(labels) if x not in kept]
        entries = held_now["entries"]
        if missing and entries:  # no entry vectors yet: nothing to read a skill against
            keys = [j for j, r in held_now["rows"].items() if r["model"] == embedder.model_id]
            for label, v in zip(missing, await instructed_vectors(missing, ranking.SKILL_INSTRUCTION)):
                if v is not None:
                    kept[label] = ranking.shown_credit(ranking.best_entry(entries, v, keys))
            while len(kept) > 2000:
                kept.pop(next(iter(kept)))
        return [kept.get(x, {}) for x in labels]

    async def ranked_students(
        vec: np.ndarray, must: list, nice: list, keep: Callable[[Student], bool] = lambda s: True
    ) -> tuple[list[Student], dict, list]:
        """Every student with a reviewed resume embedded by the current model that `keep` keeps, by 0.7 × cosine +
        0.3 × the share of the skills asked for they have (must-haves 1, nice-to-haves ½; a skill not listed counts
        its credit by meaning). Must-haves are requirements: students listing all of them first, then fewer, whatever
        their closeness (a close profile without Firebase never outranks one with it); closeness orders students with
        as many. Also: must-haves met, by job; each skill's credits by meaning (`meaning_credits`)."""
        held_now = await candidates()
        wanted = [*must, *nice]
        weights = [1.0] * len(must) + [0.5] * len(nice)
        credits = await meaning_credits([w.label for w in wanted])
        rows = held_now["rows"]
        site = await site_profiles([r["student_id"] for r in rows.values()])
        ranked = []
        for close, cos, cover, job in rank(rows, vec, embedder.model_id, wanted, weights, credits):
            row = rows[job]
            s = Student(
                row["job_id"],
                row["student_id"],
                row["completed_at"],
                row["content_type"],
                row["blob_key"],
                row["profile"],
                site.get(row["student_id"], {}),
                close,
                cos,
                cover,
            )
            if keep(s):
                ranked.append(s)
        met = {s.job_id: sum(1 for w in must if ranking.has_skill(s, w, skill_links)) for s in ranked}
        ranked.sort(key=lambda s: -met[s.job_id])  # stable: closeness order kept within each count
        return ranked, met, credits

    def matched(
        ranked: list[Student], must: list, nice: list, met: dict, credits: list, offset: int, limit: int, profiles: bool
    ) -> dict:
        """A team's match besides its reading: how many students, how many of them list each skill asked and every
        must-have (all of them, not the page), and the page."""
        return {
            "count": len(ranked),
            "having": {w.label: sum(1 for s in ranked if ranking.has_skill(s, w, skill_links)) for w in [*must, *nice]},
            "with_all": sum(1 for s in ranked if met[s.job_id] == len(must)) if must else None,
            "results": results(ranked[offset : offset + limit], must, nice, met, credits, profiles),
        }

    def results(page: list[Student], must: list, nice: list, met: dict, credits: list, profiles: bool) -> list[dict]:
        wanted = [*must, *nice]
        return [
            {
                "job_id": str(s.job_id),
                "student_id": s.student_id,
                "score": round(s.closeness, 4),
                "matched_skills": [w.label for w in wanted if skill_links.has(s.profile.get("skills") or [], w)],
                "shown_skills": [
                    w.label
                    for w, c in zip(wanted, credits)
                    if c.get(s.job_id, 0.0) > 0 and not skill_links.has(s.profile.get("skills") or [], w)
                ],
                "must_have_met": f"{met[s.job_id]}/{len(must)}",
                **({"completed_at": s.completed_at.isoformat(), "profile": s.profile} if profiles else {}),
            }
            for s in page
        ]

    # ── offers: job postings and PFE books (core/offers.py in the orchestrator; migration 0015) ──
    # A book is read by the orchestrator (scan, text, split into offers, one reading each, vectors); this service
    # submits it, lists a sponsor's books and offers, keeps a recruiter's corrections, and ranks the sponsor's pool
    # against an offer with the same search as the search box (must-haves first, then the fused channels).

    OFFER_UPLOADS_PER_DAY = 20
    OFFER_MAX_BYTES = 50 * 1024 * 1024  # the orchestrator's offer_max_file_bytes

    def dedupe(items: list[str], skip: set[str] = frozenset()) -> list[str]:
        out: list[str] = []
        for x in items:
            key = fold(x).strip()
            if key and key not in skip and key not in {fold(y) for y in out}:
                out.append(x.strip())
        return out

    def offer_wants(row) -> dict:
        """What an offer asks for, as matched: the recruiter's corrections where they made some, else the reading.
        Either-or alternatives count as nice-to-haves (any one of them helps)."""
        data, edited = row["data"] or {}, row["edited"] or {}
        reqs = data.get("requirements") or []
        must = edited["must"] if "must" in edited else [r["skill"] for r in reqs if r.get("level") == "must"]
        nice = (
            edited["nice"]
            if "nice" in edited
            else (
                [r["skill"] for r in reqs if r.get("level") == "nice"]
                + [s for g in data.get("either_or") or [] for s in g.get("skills") or []]
            )
        )
        topics = edited["topics"] if "topics" in edited else list(data.get("topics") or [])
        must = dedupe(must)[:8]
        nice = dedupe(nice, {fold(x) for x in must})[:8]
        # What the reading stressed, among the skills still asked for (a recruiter's edit may have removed some).
        asked = {fold(x) for x in [*must, *nice]}
        stressed = dedupe([r["skill"] for r in reqs if r.get("stressed") and fold(r["skill"]) in asked])[:4]
        return {"must": must, "nice": nice, "topics": dedupe(topics)[:6], "stressed": stressed}

    def offer_text(row, wants: dict) -> str:
        """The offer as one text, for BM25 and its vector: the same kind of text as a candidate's."""
        data = row["data"] or {}
        parts = [
            row["title"],
            data.get("role") or "",
            data.get("summary") or "",
            "Skills: " + ", ".join(wants["must"] + wants["nice"]) if wants["must"] or wants["nice"] else "",
            "Topics: " + ", ".join(wants["topics"]) if wants["topics"] else "",
        ]
        return "\n".join(p for p in parts if p)

    def offer_card(row) -> dict:
        data = row["data"] or {}
        return {
            "id": str(row["id"]),
            "position": row["position"],
            "ref": row["ref"],
            "title": row["title"],
            "organization": row["organization"],
            **{
                k: data.get(k)
                for k in (
                    "role",
                    "contract",
                    "places",
                    "duration",
                    "location",
                    "remote",
                    "statuses",
                    "years_min",
                    "summary",
                    "topics",
                )
            },
            "requirements": [
                {k: r.get(k) for k in ("skill", "level", "quote", "concept_uri")}
                for r in data.get("requirements") or []
            ],
            "either_or": data.get("either_or") or [],
            "languages": data.get("languages") or [],
            "fields_of_study": data.get("fields_of_study") or [],
            "dropped": len(row["dropped"] or []),
            "edited": row["edited"] is not None,
            "wants": offer_wants(row),
        }

    def scope(sponsor: Sponsor) -> int | None:
        """Whose books a recruiter sees: their sponsor's (every recruiter of it); admins see every book."""
        return None if sponsor.admin else sponsor.id

    async def offer_row(sponsor: Sponsor, offer_id: uuid.UUID):
        row = await pool.fetchrow(
            """SELECT o.* FROM offers o JOIN recruit_offer_books b ON b.job_id = o.job_id
               WHERE o.id = $1 AND ($2::int IS NULL OR b.sponsor_id = $2)""",
            offer_id,
            scope(sponsor),
        )
        if row is None:
            raise HTTPException(404, "no such offer")
        return row

    async def submit_book(
        email: str,
        sponsor_id: int | None,
        record_id: int | None,
        file: UploadFile | None,
        text: str | None,
        name: str | None,
        public: bool,
    ) -> uuid.UUID:
        """A job posting or a PFE book (PDF or DOCX), or a posting pasted as text: sent to the orchestrator to be
        read into offers, and recorded as a book of `sponsor_id`'s (public: students see it once read)."""
        if not orchestrator_url:
            raise HTTPException(503, "reading postings is not set up")
        used = await pool.fetchval(
            """SELECT count(*) FROM recruit_events WHERE recruiter = $1 AND action = 'offer_upload'
                                      AND status = 200 AND at > now() - interval '1 day'""",
            email,
        )
        if used >= OFFER_UPLOADS_PER_DAY:
            await record(email, record_id, "offer_upload", 429)
            raise HTTPException(429, "too many documents today", headers={"Retry-After": "86400"})
        if file is not None and file.filename:
            data = await file.read(OFFER_MAX_BYTES + 1)
            if len(data) > OFFER_MAX_BYTES:
                raise HTTPException(413, "the file is larger than 50 MB")
            filename, content_type = file.filename[-200:], file.content_type or "application/octet-stream"
        elif text and text.strip():
            data = text.strip().encode("utf-8")
            filename, content_type = (name or "Pasted posting").strip()[:200] or "Pasted posting", "text/plain"
        else:
            raise HTTPException(400, "a file or a text is required")
        import httpx

        try:
            async with httpx.AsyncClient(
                timeout=120
            ) as http:  # the extractor may be scaled to zero: waking takes a while
                r = await http.post(
                    f"{orchestrator_url.rstrip('/')}/v1/jobs",
                    headers={"Authorization": f"Bearer {orchestrator_key}"},
                    files={"file": (filename, data, content_type)},
                    data={"profile": "offers", "source": "recruit", "priority": "6"},
                )
        except httpx.HTTPError as exc:
            log.warning("could not reach the orchestrator for an offer upload: %s", exc)
            raise HTTPException(503, "the reading service is not answering, try again in a minute") from exc
        if r.status_code in (400, 413):
            await record(email, record_id, "offer_upload", 400, detail={"name": filename})
            raise HTTPException(400, "not a PDF, a Word document or plain text")
        if r.status_code != 202:
            log.warning("orchestrator answered %s to an offer upload", r.status_code)
            raise HTTPException(503, "the reading service is not answering, try again in a minute")
        job_id = uuid.UUID(r.json()["job_id"])
        # The job exists now: its book is retried a little before giving up, so its offers aren't read for nobody.
        book_id = None
        for attempt in range(3):
            try:
                book_id = await pool.fetchval(
                    """INSERT INTO offer_books(job_id, sponsor_id, uploaded_by, filename, public, public_by, public_at)
                       VALUES($1,$2,$3,$4,$5,CASE WHEN $5 THEN $3 END,CASE WHEN $5 THEN now() END) RETURNING id""",
                    job_id,
                    sponsor_id,
                    email,
                    filename,
                    public,
                )
                break
            except (asyncpg.PostgresConnectionError, OSError, asyncpg.InterfaceError):
                await asyncio.sleep(0.5 * (attempt + 1))
        if book_id is None:
            log.error(
                "offer job %s (%s, by %s) has no book: its offers are read but listed for nobody",
                job_id,
                filename,
                email,
            )
            raise HTTPException(503, "the document could not be recorded, try again in a minute")
        await record(
            email,
            record_id,
            "offer_upload",
            200,
            detail={"book": str(book_id), "name": filename, "public": public, "sponsor": sponsor_id},
        )
        return book_id

    @app.post("/internal/recruit/offers", dependencies=recruit)
    async def upload_offers(
        request: Request,
        file: UploadFile | None = File(None),
        text: str | None = Form(None, max_length=40_000),
        name: str | None = Form(None, max_length=200),
    ):
        """A recruiter's document is private until made public (they may only want matches); an admin's is public.
        Its reading takes from seconds to a few minutes (the extractor may be waking up)."""
        email, sponsor = await recruiter(request)
        book_id = await submit_book(email, scope(sponsor), sponsor.record_id, file, text, name, public=sponsor.admin)
        return {"book_id": str(book_id)}

    def book_card(b, offers: list[dict]) -> dict:
        return {
            "id": str(b["id"]),
            "sponsor_id": b["sponsor_id"],
            "filename": b["filename"],
            "uploaded_by": b["uploaded_by"],
            "created_at": b["created_at"].isoformat(),
            "status": b["status"],
            "phase": b["phase"],
            "error": b["error_code"],
            "public": b["public"],
            "public_by": b["public_by"],
            "public_at": b["public_at"].isoformat() if b["public_at"] else None,
            "offers": offers,
        }

    async def books_of(sponsor_id: int | None) -> list[dict]:
        """A sponsor's documents (None: every one), newest first, with how their reading is going, and their offers."""
        books = await pool.fetch(
            """SELECT * FROM recruit_offer_books WHERE ($1::int IS NULL OR sponsor_id = $1)
                                    ORDER BY created_at DESC LIMIT 50""",
            sponsor_id,
        )
        rows = await pool.fetch(
            "SELECT * FROM offers WHERE job_id = ANY($1::uuid[]) ORDER BY position", [b["job_id"] for b in books]
        )
        by_job: dict = {}
        for r in rows:
            by_job.setdefault(r["job_id"], []).append(offer_card(r))
        return [book_card(b, by_job.get(b["job_id"], [])) for b in books]

    @app.get("/internal/recruit/offers", dependencies=recruit)
    async def list_offers(request: Request):
        """The sponsor's documents, newest first, with how their reading is going, and the offers read in each."""
        _, sponsor = await recruiter(request)
        return {"books": await books_of(scope(sponsor))}

    @app.get("/internal/recruit/offers/{offer_id}", dependencies=recruit)
    async def get_offer(request: Request, offer_id: uuid.UUID):
        _, sponsor = await recruiter(request)
        return offer_card(await offer_row(sponsor, offer_id))

    @app.put("/internal/recruit/offers/{offer_id}/wants", dependencies=recruit)
    async def edit_offer(request: Request, offer_id: uuid.UUID, body: OfferEdit):
        """A recruiter's corrections of what the offer asks for (the reading stays as it was, beside them)."""
        email, sponsor = await recruiter(request)
        await offer_row(sponsor, offer_id)
        clean = lambda xs: [x.strip()[:80] for x in xs if x.strip()]  # noqa: E731
        edited = {"must": clean(body.must), "nice": clean(body.nice), "topics": clean(body.topics)}
        await pool.execute(
            "UPDATE offers SET edited = $2, edited_by = $3, edited_at = now() WHERE id = $1", offer_id, edited, email
        )
        await record(email, sponsor.record_id, "offer_edit", 200, detail={"offer": str(offer_id), **edited})
        return offer_card(await offer_row(sponsor, offer_id))

    @app.delete("/internal/recruit/offers/{offer_id}/wants", dependencies=recruit)
    async def reset_offer(request: Request, offer_id: uuid.UUID):
        email, sponsor = await recruiter(request)
        await offer_row(sponsor, offer_id)
        await pool.execute(
            "UPDATE offers SET edited = NULL, edited_by = $2, edited_at = now() WHERE id = $1", offer_id, email
        )
        await record(email, sponsor.record_id, "offer_edit", 200, detail={"offer": str(offer_id), "reset": True})
        return offer_card(await offer_row(sponsor, offer_id))

    async def hide(book_id: uuid.UUID, email: str, sponsor_id: int | None) -> dict | None:
        """A read document is hidden (its offers and their corrections stay behind it); one not read yet is also erased
        by the orchestrator, so its reading stops instead of retrying and stalling for nobody. None: no such book (of
        `sponsor_id`'s, unless None)."""
        book = await pool.fetchrow(
            """SELECT job_id, status FROM recruit_offer_books
                                      WHERE id = $1 AND ($2::int IS NULL OR sponsor_id = $2)""",
            book_id,
            sponsor_id,
        )
        done = book and await pool.fetchval(
            """UPDATE offer_books SET hidden_at = now(), hidden_by = $2
                                               WHERE id = $1 AND hidden_at IS NULL RETURNING id""",
            book_id,
            email,
        )
        if not done:
            return None
        if book["status"] != "completed" and orchestrator_url:
            import httpx

            try:  # the book row goes with its job (ON DELETE CASCADE)
                async with httpx.AsyncClient(timeout=120) as http:
                    r = await http.delete(
                        f"{orchestrator_url.rstrip('/')}/v1/jobs/{book['job_id']}",
                        headers={"Authorization": f"Bearer {orchestrator_key}"},
                    )
                if r.status_code != 204:
                    log.warning("orchestrator answered %s to erasing offer job %s", r.status_code, book["job_id"])
            except httpx.HTTPError as exc:  # hidden all the same; the job stalls and an admin clears it
                log.warning("could not erase offer job %s: %s", book["job_id"], exc)
        return {"hidden": True}

    @app.delete("/internal/recruit/offers/books/{book_id}", dependencies=recruit)
    async def hide_book(request: Request, book_id: uuid.UUID):
        email, sponsor = await recruiter(request)
        if await hide(book_id, email, scope(sponsor)) is None:
            raise HTTPException(404, "no such document")
        await record(email, sponsor.record_id, "offer_hide", 200, detail={"book": str(book_id)})
        return {"hidden": True}

    async def set_public(book_id: uuid.UUID, public: bool, email: str, sponsor_id: int | None) -> bool:
        """Students see a public book (once read); a private one only its sponsor's recruiters and admins."""
        return bool(
            await pool.fetchval(
                """UPDATE offer_books SET public = $3, public_by = $4, public_at = now()
               WHERE id = $1 AND hidden_at IS NULL AND ($2::int IS NULL OR sponsor_id = $2) RETURNING id""",
                book_id,
                sponsor_id,
                public,
                email,
            )
        )

    @app.put("/internal/recruit/offers/books/{book_id}/public", dependencies=recruit)
    async def book_visibility(request: Request, book_id: uuid.UUID, body: Visibility):
        email, sponsor = await recruiter(request)
        if not await set_public(book_id, body.public, email, scope(sponsor)):
            raise HTTPException(404, "no such document")
        await record(
            email, sponsor.record_id, "offer_visibility", 200, detail={"book": str(book_id), "public": body.public}
        )
        return {"public": body.public}

    offer_vectors: OrderedDict = OrderedDict()

    async def offer_vector(row, text: str) -> np.ndarray | None:
        """The offer's vector: the orchestrator's, when made by this service's model and not corrected since; else
        made here once (kept by offer, model and text)."""
        if row["vec"] is not None and row["model"] == embedder.model_id and row["edited"] is None:
            return as_array(row["vec"])
        key = (str(row["id"]), embedder.model_id, sha256(text))
        if key not in offer_vectors:
            try:
                [vector] = await asyncio.wait_for(embedder.embed([text]), QUERY_VECTOR_WAIT_S * 2)
            except Exception:
                log.warning("could not embed offer %s: matching without its vector this time", row["id"])
                return None
            offer_vectors[key] = np.asarray(vector, dtype=np.float32)
            while len(offer_vectors) > 500:
                offer_vectors.popitem(last=False)
        return offer_vectors[key]

    @app.get("/internal/recruit/offers/{offer_id}/students", dependencies=recruit)
    async def match_offer(
        request: Request, offer_id: uuid.UUID, page: int = Query(1, ge=1, le=1000), year: list[str] = Query([])
    ):
        """The sponsor's pool ranked against an offer, as a search for it would be: its must-haves first (they rank,
        they don't filter), then skills, BM25 over the offer's text, the profile's vector and its best entry.

        `year`: the years of study kept ("3"), or `any`. A PFE offer keeps 3rd-year students unless the recruiter
        says otherwise (the user, 2026-11-02); students whose year their CV doesn't give stay, after the others."""
        email, sponsor = await recruiter(request)
        row = await offer_row(sponsor, offer_id)
        wants = offer_wants(row)
        preset = not year and (row["data"] or {}).get("contract") == "pfe"
        years = ["3"] if preset else [y for y in dict.fromkeys(year) if y.isdigit()][:8]
        intent = SearchIntent(
            must_have=wants["must"],
            nice_to_have=wants["nice"],
            topics=wants["topics"],
            stressed=wants.get("stressed", []),
        )
        members, _ = await pool_of(sponsor)
        text = offer_text(row, wants)
        vec = await offer_vector(row, text)
        info: dict = {}
        found = members
        if not intent.empty() or vec is not None:
            found, info = await search_by_intent(members, intent, text, vec, None)
        # Counted before the year filter, so every year can be offered with how many it has.
        year_counts = dict.fromkeys(years, 0)
        for s in found:
            if s.year:
                year_counts[s.year] = year_counts.get(s.year, 0) + 1
        unknown = sum(1 for s in found if not s.year)
        if years:  # the years kept first, in the offer's order; unknown after
            found = [s for s in found if s.year in years] + [s for s in found if not s.year]
        start = (page - 1) * PAGE_SIZE
        shown = found[start : start + PAGE_SIZE]
        channels = info.get("channels") or {}
        await record(
            email,
            sponsor.record_id,
            "offer_match",
            200,
            detail={
                "offer": str(offer_id),
                "page": page,
                "count": len(found),
                "year": years,
                **({"channels": [channels.get(s.job_id, {}) for s in shown]} if channels else {}),
            },
        )

        # As on the students page: what each student has of what the offer asks for, and where their CV shows it.
        must_l, nice_l = info.get("must", []), info.get("nice", [])
        wanted = [*must_l, *nice_l]
        asked, near = asked_by(wanted), near_by(wanted)
        shown_by = info.get("shown") or {}
        return {
            "offer": offer_card(row),
            "count": len(found),
            "students": [
                {
                    **s.card(asked, near),
                    **(
                        {
                            "match": explain.matches(
                                s.profile, must_l, nice_l, {k: v.get(s.job_id, 0.0) for k, v in shown_by.items()}
                            )
                        }
                        if wanted
                        else {}
                    ),
                }
                for s in shown
            ],
            "pool": len(members),
            "page": page,
            "page_size": PAGE_SIZE,
            "year": {"kept": years, "preset": preset, "counts": year_counts, "unknown": unknown},
        }

    # ── one student's most relevant sponsors and offers (the data API's GET /v1/resumes/{job_id}/relevant) ──
    # The reverse of a pool and of an offer's ranking, scored the same way: 0.7 × cosine + 0.3 × skills covered.

    CURRENT_SPONSORS_SQL = """SELECT s.sponsor_id, s.name, s.tier, s.description, s.description_vec, s.vec_model,
                                     s.vec_sha256, s.skill_tags, NULL::real AS pool_percent, c.logo_url, c.website
                              FROM recruit_sponsors s JOIN pyfac.sponsors c ON c.id = s.sponsor_id
                              WHERE c.published AND (c.edition = $1 OR c.is_current) AND s.description <> ''"""

    async def current_sponsors() -> list:
        """This edition's published sponsors that have a description (pyfac.sponsors: column grants given by the
        orchestrator at start, SPONSOR_RECRUIT_GRANTS). Without them (development): every described sponsor."""
        try:
            return await pool.fetch(CURRENT_SPONSORS_SQL, CURRENT_EDITION)
        except (asyncpg.UndefinedTableError, asyncpg.InsufficientPrivilegeError, asyncpg.InvalidSchemaNameError) as exc:
            if not warned.get("sponsors"):
                warned["sponsors"] = True
                log.warning(
                    "cannot read the site's sponsors (%s): relevance ranks every described sponsor, of any "
                    "edition, until the orchestrator restarts and grants them (SPONSOR_RECRUIT_GRANTS)",
                    type(exc).__name__,
                )
            return await pool.fetch(f"""SELECT *, NULL::text AS logo_url, NULL::text AS website FROM ({SPONSOR_SQL}
                                        WHERE s.description <> '') x""")

    def cosine(a: np.ndarray, b: np.ndarray) -> float:
        return float(a @ b / ((np.linalg.norm(a) * np.linalg.norm(b)) + 1e-12))

    @app.get("/internal/relevant/{job_id}", dependencies=[Depends(caller_secret(match_secret))])
    async def relevant(job_id: uuid.UUID, limit: int = Query(10, ge=1, le=50)):
        """The sponsors and the offers closest to one student's latest reviewed resume, closest first."""
        row = await resume_row(job_id)
        return {
            "job_id": str(job_id),
            "student_id": row["student_id"],
            **await relevant_to(row["vec"], row["model"], row["profile"].get("skills") or [], limit, job_id),
        }

    async def resume_row(job_id: uuid.UUID) -> dict:
        row = (await candidates())["rows"].get(job_id)
        if row is None:
            raise HTTPException(404, "no such resume: not reviewed, not the student's latest, or not embedded yet")
        return row

    async def score_offers(
        rows, vec: np.ndarray, vec_model: str, skills: list[dict], job_id: uuid.UUID | None = None
    ) -> list[dict]:
        """Offers (rows of offers with sponsor_id and sponsor_name), each scored for one resume: 0.7 × its text's
        cosine + 0.3 × the share of what it asks for that the resume has (must-haves 1, nice-to-haves ½; for a
        stored resume, `job_id`, a skill not listed counts its credit by meaning). Unsorted."""
        asking = []
        for o in rows:
            wants = offer_wants(o)
            asking.append((o, wants, await linked(tuple(wants["must"])), await linked(tuple(wants["nice"]))))
        # Every offer's skills by meaning at once: one embedding call for the ones not kept yet.
        labels = list(dict.fromkeys(w.label for *_, must, nice in asking for w in [*must, *nice]))
        meant = {x: c.get(job_id, 0.0) for x, c in zip(labels, await meaning_credits(labels))} if job_id else {}
        offers = []
        for o, wants, must, nice in asking:
            wanted = [*must, *nice]
            cover = skill_links.coverage(
                skills, wanted, [1.0] * len(must) + [0.5] * len(nice), [meant.get(w.label, 0.0) for w in wanted]
            )
            ovec = await offer_vector(o, offer_text(o, wants)) if vec_model == embedder.model_id else None
            # Without a vector to compare (a different model, or the model not answering), the skills alone.
            score = cover if ovec is None else skill_links.closeness(cosine(vec, ovec), cover, bool(wanted))
            data = o["data"] or {}
            offers.append(
                {
                    "offer_id": str(o["id"]),
                    "title": o["title"],
                    "organization": o["organization"],
                    "sponsor_id": o["sponsor_id"],
                    "sponsor": o["sponsor_name"],
                    "ref": o["ref"],
                    **{k: data.get(k) for k in ("role", "contract", "location", "remote", "duration", "summary")},
                    "score": round(score, 4),
                    "matched_skills": [w.label for w in wanted if skill_links.has(skills, w)],
                    "shown_skills": [
                        w.label for w in wanted if meant.get(w.label, 0.0) > 0 and not skill_links.has(skills, w)
                    ],
                    "must_have_met": f"{sum(1 for w in must if skill_links.has(skills, w))}/{len(must)}",
                }
            )
        return offers

    async def relevant_to(
        vec: np.ndarray, vec_model: str, skills: list[dict], limit: int, job_id: uuid.UUID | None = None
    ) -> dict:
        """This edition's sponsors and every offer, closest first to a resume (its candidate vector and skills). A
        sponsor: its description's cosine with the resume, and with key skills, 0.7 × that + 0.3 × the share of them
        the resume has (exactly the closeness its pool is drawn by: no credit by meaning). An offer: 0.7 × its text's
        cosine + 0.3 × the share of what it asks for that the resume has (must-haves 1, nice-to-haves ½; for a stored
        resume, `job_id`, a skill not listed counts its credit by meaning), as an offer ranks students, but scored
        rather than fused so offers compare with each other."""
        sponsors = []
        for s in await current_sponsors():
            sponsor = await load_sponsor(s)
            try:
                svec, model = await sponsor_vector(sponsor)
            except HTTPException:  # its description can't be embedded right now
                continue
            if svec is None or model != vec_model:
                continue
            tags = await linked(sponsor.tags)
            cover = skill_links.coverage(skills, tags)
            sponsors.append(
                {
                    "sponsor_id": sponsor.id,
                    "name": sponsor.name,
                    "tier": sponsor.tier,
                    "logo_url": s["logo_url"],
                    "website": s["website"],
                    "score": round(skill_links.closeness(cosine(vec, as_array(svec)), cover, bool(tags)), 4),
                    "matched_skills": [t.label for t in tags if skill_links.has(skills, t)],
                }
            )
        sponsors.sort(key=lambda x: (-x["score"], x["name"]))

        offers = await score_offers(
            await pool.fetch("""SELECT o.*, b.sponsor_id, s.name AS sponsor_name FROM offers o
                                     JOIN recruit_offer_books b ON b.job_id = o.job_id
                                     LEFT JOIN recruit_sponsors s ON s.sponsor_id = b.sponsor_id"""),
            vec,
            vec_model,
            skills,
            job_id,
        )
        offers.sort(key=lambda x: (-x["score"], x["title"]))
        return {"sponsors": sponsors[:limit], "offers": offers[:limit]}

    # ── the PFE books students see (the site's dashboard, through the data API: MATCH_SECRET; migration 0030) ──

    PUBLIC_BOOKS_SQL = """SELECT b.*, s.name AS sponsor_name FROM recruit_offer_books b
                          LEFT JOIN recruit_sponsors s ON s.sponsor_id = b.sponsor_id
                          WHERE b.public AND b.status = 'completed' AND b.offers > 0"""

    @app.get("/internal/books", dependencies=[Depends(caller_secret(match_secret))])
    async def public_books(student_id: str | None = Query(None, min_length=1, max_length=200)):
        """The public PFE books, one per document, with their offers. For a student with a reviewed resume
        (`student_id`, the site's id for them), each offer is scored as /internal/relevant scores it, a book's
        offers best first and the books by their best offer; else newest first, in the book's own order. Nothing
        about who uploaded a book or how a pool is drawn."""
        books = await pool.fetch(PUBLIC_BOOKS_SQL + " ORDER BY b.created_at DESC")
        rows = await pool.fetch(
            """SELECT o.*, b.sponsor_id, NULL::text AS sponsor_name FROM offers o
                                   JOIN recruit_offer_books b ON b.job_id = o.job_id
                                   WHERE b.job_id = ANY($1::uuid[]) ORDER BY o.position""",
            [b["job_id"] for b in books],
        )
        resume = None
        if student_id and rows:
            resume = next((r for r in (await candidates())["rows"].values() if r["student_id"] == student_id), None)
        scores = {}
        if resume is not None:
            scored = await score_offers(
                rows, resume["vec"], resume["model"], resume["profile"].get("skills") or [], resume["job_id"]
            )
            scores = {x["offer_id"]: x for x in scored}
        by_job: dict = {}
        for r in rows:
            card = offer_card(r)
            fit = scores.get(card["id"])
            by_job.setdefault(r["job_id"], []).append(
                {
                    **{
                        k: card[k]
                        for k in (
                            "id",
                            "position",
                            "ref",
                            "title",
                            "organization",
                            "role",
                            "contract",
                            "places",
                            "duration",
                            "location",
                            "remote",
                            "summary",
                            "topics",
                            "languages",
                        )
                    },
                    "must": card["wants"]["must"],
                    "nice": card["wants"]["nice"],
                    **({"score": fit["score"], "matched_skills": fit["matched_skills"]} if fit else {}),
                }
            )
        out = []
        for b in books:
            offers = by_job.get(b["job_id"], [])
            if resume is not None:
                offers.sort(key=lambda o: (-o.get("score", 0.0), o["position"]))
            out.append(
                {
                    "id": str(b["id"]),
                    "sponsor_id": b["sponsor_id"],
                    "sponsor": b["sponsor_name"],
                    "organization": next((o["organization"] for o in offers if o["organization"]), None),
                    "filename": b["filename"],
                    "has_file": b["content_type"] in EXTENSIONS,
                    "created_at": b["created_at"].isoformat(),
                    "offers": offers,
                }
            )
        if resume is not None:
            out.sort(key=lambda b: -max((o.get("score", 0.0) for o in b["offers"]), default=0.0))
        return {"ranked": resume is not None, "books": out}

    @app.get("/internal/books/{book_id}/file", dependencies=[Depends(caller_secret(match_secret))])
    async def public_book_file(book_id: uuid.UUID):
        """A public book's original file (PDF or Word), as uploaded and scanned."""
        b = await pool.fetchrow(PUBLIC_BOOKS_SQL + " AND b.id = $1", book_id)
        if b is None or b["content_type"] not in EXTENSIONS:
            raise HTTPException(404, "no such book")
        try:
            data = await blobs.get(b["blob_key"])
        except Exception as exc:
            log.warning("file of book %s not found (%s): %s", book_id, b["blob_key"], exc)
            raise HTTPException(410, "the file is no longer kept") from exc
        stem = safe_filename(b["filename"].rsplit(".", 1)[0] if "." in b["filename"] else b["filename"])
        filename = f"{stem}.{EXTENSIONS[b['content_type']]}"
        return Response(
            data,
            media_type=b["content_type"],
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + _quote(filename),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # ── a team's own posting or resume (retrieval/custom.py), and how similar two things are ──

    async def read(kind: str, text: str, caller: str):
        try:
            return await texts.read(kind, text, caller)
        except Refused as exc:
            raise HTTPException(
                exc.status, exc.detail, headers={"Retry-After": "3600"} if exc.status == 429 else None
            ) from exc

    async def custom_job(text: str | None, job: CustomJob | None, caller: str) -> tuple[dict, str]:
        """(an offer-like row, as offer_wants and offer_text take it; where its reading came from)."""
        if text is not None:
            offer, source = await read("offer", text, caller)
            return {"title": offer.title, "data": offer.model_dump(), "edited": None}, source
        return {
            "title": job.title,
            "data": {"summary": job.summary},
            "edited": {"must": job.must, "nice": job.nice, "topics": job.topics},
        }, "json"

    async def custom_resume(
        text: str | None, resume: CustomResume | None, caller: str
    ) -> tuple[list[dict], np.ndarray, dict, str]:
        """(its skills as a profile's, strongest first; its vector, of a text made as a candidate's is: headline,
        summary, skills; what was read; where the reading came from)."""
        if text is not None:
            gist, source = await read("resume", text, caller)
            headline, summary, names = gist.headline, gist.summary, [s.name for s in gist.skills]
        else:
            headline, summary, names, source = resume.headline, resume.summary, resume.skills, "json"
        names = dedupe(names)[:40]
        skills = [{"name": n, "strength": round(1 - i / (2 * len(names)), 3)} for i, n in enumerate(names)]
        embed_text = "\n".join(x for x in (headline, summary, "Skills: " + ", ".join(names) if names else "") if x)
        if not embed_text:
            raise HTTPException(422, "nothing to match: no headline, summary or skills")
        vec = await query_vector(embed_text, MAX_TEXT)
        return skills, vec, {"headline": headline, "summary": summary, "skills": names}, source

    @app.post("/internal/match/job", dependencies=[Depends(caller_secret(match_secret))])
    async def match_job(body: JobMatchRequest):
        """Every student ranked against a team's own posting, as an offer from a PFE book ranks them (what it asks
        for, read by the model from text or given as JSON), but across every student, scored like POST /v1/match."""
        row, source = await custom_job(body.text, body.job, body.caller)
        wants = offer_wants(row)
        vec = await query_vector(offer_text(row, wants), MAX_TEXT)
        must, nice = await linked(tuple(wants["must"])), await linked(tuple(wants["nice"]))
        ranked, met, credits = await ranked_students(vec, must, nice)
        data = row["data"]
        return {
            "understood": {"title": row["title"], **{k: data.get(k) for k in ("role", "contract", "summary")}, **wants},
            "read": source,
            **matched(ranked, must, nice, met, credits, body.offset, body.limit, body.profiles),
        }

    @app.post("/internal/relevant", dependencies=[Depends(caller_secret(match_secret))])
    async def relevant_custom(body: ResumeRelevantRequest):
        """The sponsors and the offers closest to a team's own resume, as for a stored one."""
        skills, vec, understood, source = await custom_resume(body.text, body.resume, body.caller)
        return {
            "understood": understood,
            "read": source,
            **await relevant_to(vec, embedder.model_id, skills, body.limit),
        }

    @dataclass
    class Thing:
        kind: str
        vec: np.ndarray
        model: str
        has: list[dict] | None = None  # a resume's skills
        job_id: uuid.UUID | None = None  # a stored resume's (its skills by meaning count)
        must: tuple = ()  # what a posting or a sponsor asks for (linked)
        nice: tuple = ()

    async def thing(side: Side, caller: str) -> Thing:
        if side.text is not None:
            return Thing("text", await query_vector(side.text, MAX_TEXT), embedder.model_id)
        if side.resume is not None:
            skills, vec, _, _ = await custom_resume(None, side.resume, caller)
            return Thing("resume", vec, embedder.model_id, has=skills)
        if side.job_id is not None:
            row = await resume_row(side.job_id)
            return Thing("resume", row["vec"], row["model"], has=row["profile"].get("skills") or [], job_id=side.job_id)
        if side.sponsor_id is not None:
            row = await pool.fetchrow(f"{SPONSOR_SQL} WHERE s.sponsor_id = $1", side.sponsor_id)
            sponsor = await load_sponsor(row) if row is not None else None
            vec, model = await sponsor_vector(sponsor) if sponsor is not None else (None, None)
            if vec is None:
                raise HTTPException(404, "no such sponsor, or none described")
            return Thing("sponsor", as_array(vec), model, must=tuple(await linked(sponsor.tags)))
        if side.offer_id is not None:
            row = await pool.fetchrow(
                """SELECT o.* FROM offers o JOIN recruit_offer_books b ON b.job_id = o.job_id
                                         WHERE o.id = $1""",
                side.offer_id,
            )
            if row is None:
                raise HTTPException(404, "no such offer")
        else:
            row, _ = await custom_job(None, side.job, caller)
        wants = offer_wants(row)
        text = offer_text(row, wants)
        vec = await offer_vector(row, text) if side.offer_id is not None else await query_vector(text, MAX_TEXT)
        if vec is None:
            raise HTTPException(503, "the offer could not be embedded right now, try again in a minute")
        return Thing(
            "offer" if side.offer_id is not None else "job",
            vec,
            embedder.model_id,
            must=tuple(await linked(tuple(wants["must"]))),
            nice=tuple(await linked(tuple(wants["nice"]))),
        )

    @app.post("/internal/similar", dependencies=[Depends(caller_secret(match_secret))])
    async def similar(body: SimilarRequest):
        """How similar two things are (0–1). Their vectors' cosine; when one is a resume and the other asks for
        skills (a posting, an offer, a sponsor's key skills), 0.7 × that + 0.3 × the share it asks for that the
        resume has (must-haves 1, nice-to-haves ½), as everywhere else; a stored resume's skill not listed counts its
        credit by meaning against a posting or an offer (not a sponsor: its pool's closeness). Two resumes: the skills
        they share, named."""
        a, b = await thing(body.a, body.caller), await thing(body.b, body.caller)
        if a.model != b.model:
            raise HTTPException(409, "these two were embedded by different models and can't be compared yet")
        cos = cosine(a.vec, b.vec)
        resume, asks = (a, b) if a.has is not None and (b.must or b.nice) else (b, a)
        cover, shared, shown = None, [], []
        if resume.has is not None and (asks.must or asks.nice):
            wanted = [*asks.must, *asks.nice]
            meant = [0.0] * len(wanted)
            if resume.job_id is not None and asks.kind != "sponsor":
                meant = [c.get(resume.job_id, 0.0) for c in await meaning_credits([w.label for w in wanted])]
            cover = skill_links.coverage(resume.has, wanted, [1.0] * len(asks.must) + [0.5] * len(asks.nice), meant)
            shared = [w.label for w in wanted if skill_links.has(resume.has, w)]
            shown = [w.label for w, m in zip(wanted, meant) if m > 0 and not skill_links.has(resume.has, w)]
        elif a.has is not None and b.has is not None:
            theirs = {fold(s.get("name") or "") for s in b.has}
            shared = dedupe([s["name"] for s in a.has if s.get("name") and fold(s["name"]) in theirs])
        score = cos if cover is None else skill_links.closeness(cos, cover, True)
        return {
            "score": round(score, 4),
            "cosine": round(cos, 4),
            "skill_cover": None if cover is None else round(cover, 4),
            "shared_skills": shared,
            "shown_skills": shown,
            "a": a.kind,
            "b": b.kind,
        }

    # ── the admin app ──

    admin = [Depends(caller_secret(admin_secret))]

    def admin_email(request: Request) -> str:
        email = request.headers.get("x-admin-email", "").strip().lower()
        if not EMAIL_RE.match(email):
            raise HTTPException(400, "X-Admin-Email is required")
        return email

    async def sponsor_by_id(sponsor_id: int) -> Sponsor:
        row = await pool.fetchrow(f"{SPONSOR_SQL} WHERE s.sponsor_id = $1", sponsor_id)
        if row is None:
            raise HTTPException(404, "no such sponsor")
        return await load_sponsor(row)

    @app.post("/internal/admin/sponsors/{sponsor_id}/refresh", dependencies=admin)
    async def refresh(request: Request, sponsor_id: int):
        admin_email(request)
        sponsor = await sponsor_by_id(sponsor_id)
        if not sponsor.description.strip():
            return {"embedded": False, "model": None}
        try:
            [vector] = await embedder.embed([sponsor.description])
        except Exception as exc:
            log.exception("could not embed the description of sponsor %s", sponsor_id)
            raise HTTPException(503, "the embedding model is not answering") from exc
        await pool.execute(
            """UPDATE recruit_sponsors SET description_vec = $2, vec_model = $3, vec_sha256 = $4
                              WHERE sponsor_id = $1 AND description = $5""",
            sponsor_id,
            np.array(vector, dtype=np.float32),
            embedder.model_id,
            sha256(sponsor.description),
            sponsor.description,
        )
        return {"embedded": True, "model": embedder.model_id}

    @app.get("/internal/admin/sponsors/{sponsor_id}/pool", dependencies=admin)
    async def admin_pool(request: Request, sponsor_id: int, limit: int = Query(200, ge=1, le=2000)):
        """For admins tuning a description: who the pool holds, closest first, with the closeness (0–1)."""
        admin_email(request)
        sponsor = await sponsor_by_id(sponsor_id)
        members, total = await pool_of(sponsor)
        return {
            "total": total,
            "percent": sponsor.percent,
            "size": len(members),
            "described": bool(sponsor.description.strip()),
            "tags": [t.to_json() for t in await linked(sponsor.tags)],
            "members": [
                {
                    "job_id": str(s.job_id),
                    "name": s.name,
                    "school": s.school_name or s.school,
                    "status": s.status,
                    "headline": (s.profile.get("metadata") or {}).get("headline"),
                    "closeness": round(s.closeness, 3),
                    "cosine": round(s.cosine, 3),
                    "cover": round(s.cover, 3),
                }
                for s in members[:limit]
            ],
        }

    # A sponsor's PFE books from the admin app: uploaded for that sponsor (public at once), listed, switched public or
    # private, removed. Recorded in recruit_events under the admin's email, with no sponsor (not in its activity).

    async def recruit_sponsor(sponsor_id: int) -> None:
        if not await pool.fetchval("SELECT 1 FROM recruit_sponsors WHERE sponsor_id = $1", sponsor_id):
            raise HTTPException(404, "no such sponsor")

    @app.get("/internal/admin/sponsors/{sponsor_id}/offers", dependencies=admin)
    async def admin_books(request: Request, sponsor_id: int):
        admin_email(request)
        return {"books": await books_of(sponsor_id)}

    @app.post("/internal/admin/sponsors/{sponsor_id}/offers", dependencies=admin)
    async def admin_upload(
        request: Request,
        sponsor_id: int,
        file: UploadFile | None = File(None),
        text: str | None = Form(None, max_length=40_000),
        name: str | None = Form(None, max_length=200),
        public: bool = Form(True),
    ):
        email = admin_email(request)
        await recruit_sponsor(sponsor_id)
        return {"book_id": str(await submit_book(email, sponsor_id, None, file, text, name, public))}

    @app.put("/internal/admin/offers/books/{book_id}/public", dependencies=admin)
    async def admin_visibility(request: Request, book_id: uuid.UUID, body: Visibility):
        email = admin_email(request)
        if not await set_public(book_id, body.public, email, None):
            raise HTTPException(404, "no such document")
        await record(email, None, "offer_visibility", 200, detail={"book": str(book_id), "public": body.public})
        return {"public": body.public}

    @app.delete("/internal/admin/offers/books/{book_id}", dependencies=admin)
    async def admin_hide(request: Request, book_id: uuid.UUID):
        email = admin_email(request)
        if await hide(book_id, email, None) is None:
            raise HTTPException(404, "no such document")
        await record(email, None, "offer_hide", 200, detail={"book": str(book_id)})
        return {"hidden": True}

    return app


def _quote(name: str) -> str:
    from urllib.parse import quote

    return quote(name, safe="")
