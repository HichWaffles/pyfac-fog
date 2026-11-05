"""The final output: one CandidateProfile per CV (README §6.1)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .activity import Activity
from .certification import Certification
from .education import Education
from .experience import Experience, Project
from .language import SpokenLanguage
from .metadata import DocumentMetadata, ResumeGate
from .skills import Skill


class Summaries(BaseModel):
    experience: str = ""
    activity: str = ""
    profile: str = ""


class ReviewIssue(BaseModel):
    kind: Literal["missing_entry", "invented_value", "wrong_value", "not_a_skill", "unfaithful_summary", "other"]
    where: str = Field(..., max_length=120, description="Place in the profile, e.g. experiences[1].achievements")
    line: int | None = Field(None, description="CV line the issue concerns")
    cv_text: str = Field("", max_length=240, description="The CV words concerned, verbatim; empty for an invented value")
    profile_value: str = Field("", max_length=240,
                               description="The profile value concerned, verbatim; empty for a missing entry")
    detail: str = Field(..., max_length=240)


class ProfileReview(BaseModel):
    """An LLM's check of the extracted profile against the CV (the `review` task). For indexing: `major` means the
    profile should not be trusted without a human look (`review_required`)."""
    verdict: Literal["ok", "minor", "major"]
    issues: list[ReviewIssue] = Field(default_factory=list)


class FailedSegment(BaseModel):
    segment_id: str
    matter: str
    lines: tuple[int, int]
    reason: str


class CandidateProfile(BaseModel):
    job_id: str
    pipeline_version: str
    schema_version: str = "2"          # 2: awards, volunteering and publications became `activities` entries
    source_sha256: str
    ontology_revision: int | None = None

    gate: ResumeGate
    review_required: bool = False
    review: ProfileReview | None = Field(None, description="LLM review of this profile against the CV, when enabled")
    metadata: DocumentMetadata

    experiences: list[Experience] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
    languages: list[SpokenLanguage] = Field(default_factory=list)
    activities: list[Activity] = Field(default_factory=list,
                                       description="Clubs, volunteering, competitions, awards, training, publications")
    interests: list[str] = Field(default_factory=list)
    other: list[str] = Field(default_factory=list)

    skills: list[Skill] = Field(default_factory=list)
    summaries: Summaries = Field(default_factory=Summaries)

    failed_segments: list[FailedSegment] = Field(default_factory=list)
    linking_incomplete: bool = False
    warnings: list[str] = Field(default_factory=list)
    provenance: dict[str, dict] = Field(default_factory=dict,
                                        description="segment_id → {task_id, node_id, lines}")
