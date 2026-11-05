"""Job postings and PFE books: one document, one or more offers (core/offers.py, prompts offer_split.md and
offer_extract.md). The model reads; code checks every requirement's quote against the document and every line range
against its length, and drops what it can't find.

A PFE book is the hard case: pages about the company and how to apply (context, shared by every project), an overview
listing the projects (sometimes the only place that says how many students a project takes), then a page per project.
The split gives each project every range where it is described, so its extraction sees all of it, and the context
once.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from core.schemas.metadata import AcademicStatus

Contract = Literal["pfe", "internship", "job", "apprenticeship", "freelance", "other"]


class LineRange(BaseModel):
    first: int = Field(..., ge=1, description="First line number (Lnnn) of the range")
    last: int = Field(..., ge=1, description="Last line number of the range, inclusive")


class SplitOffer(BaseModel):
    ref: str | None = Field(None, max_length=20, description="The offer's number or code as written (\"01\", \"PFE-3\")")
    title: str = Field(..., min_length=1, max_length=200, description="The offer's title, exactly as written")
    ranges: list[LineRange] = Field(..., min_length=1, max_length=8,
                                    description="Every range of lines that describes this offer (its own page or "
                                                "section, and any overview line that is about it)")


class OfferSplitLLM(BaseModel):
    """Which lines are about the organisation (context for every offer) and which are each offer."""
    organization: str | None = Field(None, max_length=200, description="The company or organisation offering, as written")
    context: list[LineRange] = Field(default_factory=list, max_length=40,
                                     description="Lines about the organisation, the programme, how to apply: true of every offer")
    offers: list[SplitOffer] = Field(..., min_length=1, max_length=300)


class Requirement(BaseModel):
    skill: str = Field(..., min_length=1, max_length=80,
                       description="The skill, technology or competency, by its usual name (\"OCR\", \"React\", \"UX research\")")
    kind: Literal["technology", "technique", "domain", "feature"] = Field(
        ..., description="technology: a language, framework, tool or product a candidate uses; technique: a method or "
                         "competency they practise; domain: a sector or field the work is in; feature: a part of the "
                         "product to build. Domains and features are what the work is about, not what a candidate has")
    level: Literal["must", "nice"] = Field(..., description="must: the offer needs it; nice: marked as a plus or optional")
    stressed: bool = Field(False, description="True if the offer stresses it as one of the most important "
                                              "(\"solid command of\", \"essential\", \"maîtrise\"); usually false")
    quote: str = Field(..., min_length=1, max_length=200, description="The words of the document that ask for it, copied exactly")


class EitherOr(BaseModel):
    skills: list[str] = Field(..., min_length=2, max_length=5, description="Alternatives, any one is enough (\"Java\", \"C#\")")
    quote: str = Field(..., min_length=1, max_length=200)


class Quoted(BaseModel):
    value: str = Field(..., min_length=1, max_length=120)
    quote: str = Field(..., min_length=1, max_length=200)


class OfferLLM(BaseModel):
    """One offer, read from its lines and the organisation's context."""
    title: str = Field(..., min_length=1, max_length=200, description="As written")
    role: str | None = Field(None, max_length=100, description="The profile sought, as written (\"Software Engineer\", \"AI Engineer\")")
    contract: Contract | None = Field(None, description="pfe for a final-year project (PFE, projet de fin d'études)")
    places: int | None = Field(None, ge=1, le=100, description="How many students or hires, if said")
    duration: str | None = Field(None, max_length=60, description="As written (\"4 à 6 mois\")")
    location: str | None = Field(None, max_length=120, description="Where the work is, as written; null if not said")
    remote: bool | None = Field(None, description="True if remote or hybrid is said")
    statuses: list[AcademicStatus] = Field(default_factory=list, max_length=3,
                                           description="What the candidates study or are, only if said")
    fields_of_study: list[Quoted] = Field(default_factory=list, max_length=4,
                                          description="Required studies (\"génie logiciel\", \"data science\"), only if said")
    years_min: float | None = Field(None, ge=0, le=20, description="Minimum years of experience, only if said")
    languages: list[Quoted] = Field(default_factory=list, max_length=4,
                                    description="Spoken languages required, with the level as written in value (\"English B2\")")
    requirements: list[Requirement] = Field(default_factory=list, max_length=20)
    either_or: list[EitherOr] = Field(default_factory=list, max_length=5)
    topics: list[str] = Field(default_factory=list, max_length=8,
                              description="What the work is about: domains, kinds of product (\"traçabilité des lots\", "
                                          "\"e-commerce B2B\"), as written")
    summary: str = Field(..., min_length=20, max_length=600,
                         description="Two or three sentences: what the student will build or do, and with what")


# ── tasks ────────────────────────────────────────────────────────────────

class OfferSplitInput(BaseModel):
    numbered_text: str


class OfferSplitResult(BaseModel):
    split: OfferSplitLLM
    attempts: int = 1


class OfferExtractInput(BaseModel):
    ref: str | None = None
    title: str
    organization: str | None = None
    context_text: str = Field("", description="The context lines, numbered")
    offer_text: str = Field(..., description="The offer's lines, numbered")


class OfferExtractOutput(BaseModel):
    offer: OfferLLM
    dropped: list[str] = Field(default_factory=list, description="What code removed: unquoted requirements and the like")
    attempts: int = 1
