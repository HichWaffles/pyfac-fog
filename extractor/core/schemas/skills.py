"""Skills are gathered at every stage as `SkillMention`s, then merged into canonical `Skill`s.

See README §5 (Skill harvesting at every step).
"""

from typing import Literal

from pydantic import BaseModel, Field

SourceStage = Literal[
    "segment",
    "one_shot",
    "extract.header",
    "extract.summary",
    "extract.experience",
    "extract.education",
    "extract.projects",
    "extract.skills",
    "extract.certifications",
    "extract.languages",
    "extract.awards",
    "extract.volunteering",
    "extract.publications",
    "extract.associations",
    "extract.training",
    "extract.competitions",
    "extract.interests",
    "extract.other",
    "summarize.experience",
    "summarize.activity",
    "summarize.profile",
    "check.stated",
]


class SourceRef(BaseModel):
    """Where in the CV a mention was observed."""

    segment_id: str | None = None
    entry_index: int | None = Field(None, description="Index of the entry within the section, for split sections")
    lines: tuple[int, int] | None = Field(None, description="Inclusive line range in the numbered CV text")


class SkillMention(BaseModel):
    """One observation of a skill, emitted by an LLM task alongside its main output."""

    surface_form: str = Field(..., description="The skill exactly as written, e.g. 'k8s'")
    kind: Literal["technology", "competency"] = Field(
        ...,
        description="technology = one named language/tool/library/product; competency = an activity or knowledge area",
    )
    evidence: str = Field(
        ...,
        description="Short verbatim quote from the input that shows the skill (for inferred skills: the sentence it was inferred from)",
    )
    explicit: bool = Field(..., description="True if the skill is named in the text, False if only implied")
    proficiency_hint: str | None = Field(None, description="Stated level, if any, e.g. 'advanced', '5/5'")
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="A fixed value by source, not a model estimate: 0.9 for a "
        "mention named in the CV text, 0.6 for one a summary inferred from described work",
    )

    # Filled in by the orchestrator, not by the LLM.
    source_stage: SourceStage | None = None
    source_ref: SourceRef | None = None


LinkStatus = Literal["resolved", "ambiguous", "unresolved"]
LinkMethod = Literal[
    "preferred_label",
    "alternative_label",
    "hidden_label",
    "local_alias",  # exact, deterministic
    "exact_alias_validated",
    "semantic_validated",  # LLM-validated
    "exact_collision",
    "semantic_review",
    "no_match",  # not resolved
]


class LinkCandidate(BaseModel):
    concept_uri: str
    similarity: float | None = None
    judgement: Literal["equivalent", "broader", "related", "none", "ambiguous"] | None = None


class Placement(BaseModel):
    """Where a technology the CV only lists was likely used: advice for the student, never evidence. A placement
    adds no years, strength or recency (only a mention does). Output of `place`, checked against the entry's text."""

    segment_id: str
    entry: str = Field(..., description="The entry's own words for itself, e.g. its first line")
    fit: Literal["plausible", "stated"] = Field(
        ..., description="plausible = the entry's text suggests it; stated = the quote names the skill itself"
    )
    evidence: str = Field(..., description="Short verbatim quote from the entry that suggests it")
    reason: str = ""


class Skill(BaseModel):
    """Canonical skill in the final profile. Linking fields come from `link_skills`; numbers are computed at merge."""

    name: str = Field(..., description="Concept preferred label if resolved, else the most frequent surface form")
    kind: Literal["technology", "competency"]
    aliases: list[str] = Field(default_factory=list, description="Surface forms merged into this skill")

    concept_uri: str | None = Field(
        None,
        description="ESCO URI (http://data.europa.eu/esco/skill/…) or local 'custom:it:…' id; null unless resolved",
    )
    link_status: LinkStatus = "unresolved"
    link_method: LinkMethod = "no_match"
    link_confidence: float = Field(0.0, ge=0.0, le=1.0, description="Model estimate, not a calibrated probability")
    link_candidates: list[LinkCandidate] = Field(
        default_factory=list,
        description="Kept for review when ambiguous/unresolved; related concepts never become skills",
    )

    explicit: bool = Field(..., description="Named somewhere in the CV, rather than only inferred")
    evidence_count: int = 0
    sources: list[SourceStage] = Field(default_factory=list)
    first_used: str | None = Field(None, description="YYYY-MM, from the dated entries that mention it")
    last_used: str | None = Field(None, description="YYYY-MM, from the dated entries that mention it")
    years_estimated: float | None = Field(None, description="Union of the date ranges of entries mentioning it")
    recency: float | None = Field(None, ge=0.0, le=1.0, description="1.0 = used in a current role, decays with time")
    strength: float | None = Field(
        None, ge=0.0, le=1.0, description="Combined weight from evidence, duration and recency"
    )
    confidence: float = Field(..., ge=0.0, le=1.0)
    mentions: list[SkillMention] = Field(default_factory=list)
    placements: list[Placement] = Field(
        default_factory=list, description="Only for a listed technology no entry shows: where it was likely used"
    )
