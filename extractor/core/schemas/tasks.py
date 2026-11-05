"""Task inputs/outputs and the schemas the LLM must fill (spec 01 §6).

`*LLM` models are what the model returns (kept flat and small: a 4B model follows simple shapes far more
reliably). Handlers convert them into the typed profile models in this package.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator
from pydantic.json_schema import SkipJsonSchema

from .education import DegreeLevel
from .experience import EmploymentType
from .metadata import CountryCode, Seniority
from .profile import ReviewIssue
from .skills import Placement, SkillMention
from .text import ExtractTextOutput

Matter = Literal[
    "header", "summary", "experience", "education", "skills", "projects", "certifications",
    "languages", "awards", "volunteering", "publications", "associations", "training", "competitions", "interests",
    "other", "page_furniture", "personal", "references",
]
SPLIT_ENTRY_MATTERS = ("experience", "education", "projects")
BATCHABLE_MATTERS = ("languages", "certifications", "awards", "volunteering", "publications", "associations",
                     "training", "competitions", "interests")
# Sections extracted as activity entries (core.schemas.activity), and the kind each one gets.
ACTIVITY_MATTERS = {"associations": "association", "volunteering": "volunteering", "competitions": "competition",
                    "awards": "award", "training": "training", "publications": "publication"}
# Labelled by the split but never extracted: page furniture is noise; personal details (age, nationality, marital
# status) must not reach an index that is searched to match people, and references are other people's data.
NOT_EXTRACTED = ("page_furniture", "personal", "references")
# Entries that get their own vector, so a search can find "AWS certified" or "led a student club".
ENTRY_EMBED_MATTERS = ("experience", "education", "projects", "certifications", *ACTIVITY_MATTERS)


# ── What the LLM returns ────────────────────────────────────────────────

class LLMSkill(BaseModel):
    name: str = Field(..., max_length=80, description="The skill exactly as written in the text")
    kind: Literal["technology", "competency"]
    evidence: str = Field("", max_length=160,
                          description="Empty if the skill just appears in a list; otherwise at most 12 consecutive "
                                      "words copied from the text that show it")


class LLMSection(BaseModel):
    """Where a section starts. It ends just before the next section starts (code derives the ranges), so a
    small model only has to find headings, and every line belongs to exactly one section."""
    matter: Matter
    title: str = Field("", max_length=120, description="Section heading as written, or empty")
    start_line: int = Field(..., description="Line number of the section's first line (usually its heading)")
    continues: bool = Field(False, description="True when this section continues an earlier section of the same "
                                                "matter (after a page break, or when the CV comes back to the topic)")
    entry_starts: list[int] = Field(default_factory=list,
                                    description="experience/education/projects only: the first line of each job, "
                                                "degree or project inside this section")


def _require(*names: str):
    """Make fields required in the JSON schema the model is constrained by, while Python keeps their defaults:
    the model must then write e.g. `skills` for every job (possibly empty) instead of silently leaving it out."""
    def extra(schema: dict) -> None:
        schema["required"] = sorted(set(schema.get("required", [])) | set(names))
    return extra


class LLMPlace(BaseModel):
    """A place as the CV writes it, split into its parts by the model; each part copied verbatim, or null."""
    city: str | None = None
    region: str | None = None
    country: str | None = None
    country_code: CountryCode | None = None
    # Not in the model's schema: a location stored as one string by an older pipeline version, kept as written.
    raw: SkipJsonSchema[str | None] = None


class LLMContact(BaseModel):
    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: LLMPlace | None = None
    links: list[str] = Field(default_factory=list)

    @field_validator("location", mode="before")
    @classmethod
    def _legacy_location(cls, value):
        return {"raw": value} if isinstance(value, str) else value


class SplitLLM(BaseModel):
    document_type: Literal["resume", "not_resume", "uncertain"]
    gate_confidence: float = Field(..., ge=0, le=1)
    gate_reason: str = Field(..., max_length=200)
    contact: LLMContact
    headline: str | None = None
    cv_language: str = Field(..., description="ISO 639-1 code of the CV's main language, e.g. en or fr")
    seniority: Seniority | None = None
    sections: list[LLMSection]
    labels: list[str] = Field(default_factory=list,
                              description="The model's per-line labels the sections were derived from (provenance)")


LineLabelValue = Literal[
    "contact", "summary", "experience", "experience_start", "education", "education_start", "projects",
    "projects_start", "skills", "certifications", "languages", "associations", "volunteering", "competitions",
    "awards", "training", "publications", "interests", "other", "personal", "references", "page_furniture",
]


class LineLabel(BaseModel):
    n: int = Field(..., description="The line number")
    t: LineLabelValue


def _exact_labels(model: type[BaseModel], first: int, count: int) -> type[BaseModel]:
    """The same model with exactly `count` labels (the grammar then can't skip or add a line)."""
    return create_model(model.__name__, __base__=model,
                        labels=(list[LineLabel], Field(..., min_length=count, max_length=count,
                                                       description=f"Lines {first} to {first + count - 1}, one item each")))


class SplitLabelsLLM(BaseModel):
    """What the split model returns for the first window: the document check, the contact block and one label per
    line. Code turns labels into sections (core/segmentation.py, split_from_labels). Labelling every line is a
    classification a 4B model does reliably; asking it for section start lines gave off-by-one starts and, with
    more rules, a section per line (2026-10-13)."""
    document_type: Literal["resume", "not_resume", "uncertain"]
    gate_confidence: float = Field(..., ge=0, le=1)
    gate_reason: str = Field(..., max_length=200)
    contact: LLMContact
    headline: str | None = None
    cv_language: str = Field(..., description="ISO 639-1 code of the CV's main language, e.g. en or fr")
    seniority: Seniority | None = None
    labels: list[LineLabel]

    @classmethod
    def for_lines(cls, first: int, count: int) -> type[BaseModel]:
        return _exact_labels(cls, first, count)


class LineLabelsLLM(BaseModel):
    """Labels for a later window of a long CV."""
    labels: list[LineLabel]

    @classmethod
    def for_lines(cls, first: int, count: int) -> type[BaseModel]:
        return _exact_labels(cls, first, count)


class LLMBullet(BaseModel):
    text: str = Field(..., description="The bullet, verbatim")
    measured_result: bool = Field(..., description="True if the bullet states a measured result: a number, a "
                                                   "percentage, a count of users or a before/after")


class ExperienceLLM(BaseModel):
    """Bullets are one list, each marked by the model: routing them into two lists was too hard for a 4B model
    (it put every bullet under responsibilities, golden run 2026-10-13)."""
    model_config = ConfigDict(json_schema_extra=_require("skills", "bullets", "first_line", "company", "title"))
    first_line: int | None = Field(None, description="Line number where this role starts")
    company: str | None = Field(None, description="As written, or null if these lines don't name it")
    title: str | None = Field(None, description="As written, or null if these lines don't name it")
    employment_type: EmploymentType | None = None
    location: LLMPlace | None = None
    start_date: str | None = Field(None, description="As written, e.g. 06/2024, 2023, Jan 2022")
    end_date: str | None = Field(None, description="As written; 'present' if ongoing")
    is_current: bool = False
    bullets: list[LLMBullet] = Field(default_factory=list, description="Every bullet of this role, in order")
    skills: list[LLMSkill] = Field(default_factory=list, max_length=25)


class EducationLLM(BaseModel):
    model_config = ConfigDict(json_schema_extra=_require("skills", "first_line", "institution"))
    first_line: int | None = Field(None, description="Line number where this degree or programme starts")
    institution: str | None = Field(None, description="As written, or null if these lines don't name it")
    degree_level: DegreeLevel | None = None
    degree: str | None = None
    field_of_study: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    grade: str | None = None
    study_year: int | None = Field(None, ge=1, le=8)
    highlights: list[str] = Field(default_factory=list, max_length=10)
    skills: list[LLMSkill] = Field(default_factory=list, max_length=15)


class ProjectLLM(BaseModel):
    model_config = ConfigDict(json_schema_extra=_require("skills", "first_line", "name"))
    first_line: int | None = Field(None, description="Line number where this project starts")
    name: str | None = Field(None, description="As written, or null if these lines don't name it")
    role: str | None = None
    description: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    technologies: list[str] = Field(default_factory=list)
    url: str | None = None
    skills: list[LLMSkill] = Field(default_factory=list, max_length=20)


class ActivityLLM(BaseModel):
    """One club, cause, competition, award, course or publication. What each field means for each kind is in its
    prompt (core/prompts/extract/<matter>.md)."""
    model_config = ConfigDict(json_schema_extra=_require("skills", "first_line", "name"))
    first_line: int | None = Field(None, description="Line number where this item starts")
    name: str | None = Field(None, description="As written, or null if these lines don't name it")
    organization: str | None = None
    role: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    is_current: bool = False
    description: str | None = None
    highlights: list[str] = Field(default_factory=list, max_length=10)
    skills: list[LLMSkill] = Field(default_factory=list, max_length=15)


class LLMListedSkill(BaseModel):
    """A skill in a skills list: the name is its own evidence, so no quote is asked for (half the output tokens;
    a 40-item list with quotes overflowed 1 536 tokens and timed out on a shared laptop GPU)."""
    name: str = Field(..., max_length=80, description="The skill exactly as written in the list")
    kind: Literal["technology", "competency"]


class ExperiencesLLM(BaseModel):
    """An experience part: one item per job. The split may miss where a job starts, so a part can hold several."""
    experiences: list[ExperienceLLM] = Field(..., max_length=10)


class EducationsLLM(BaseModel):
    """An education part: one item per degree or programme."""
    education: list[EducationLLM] = Field(..., max_length=10)


class ProjectsLLM(BaseModel):
    """A projects part: one item per project."""
    projects: list[ProjectLLM] = Field(..., max_length=10)


class ActivitiesLLM(BaseModel):
    """An activities part (clubs, volunteering, competitions, awards, training, publications): one item each."""
    activities: list[ActivityLLM] = Field(..., max_length=12)


class SkillsLLM(BaseModel):
    """A skills section: every listed skill, up to 40, and the spoken languages it lists (many student CVs put
    "Langues: Français, Anglais" under their skills; a real CV lost its five languages that way, 2026-10-15)."""
    skills: list[LLMListedSkill] = Field(..., max_length=40)
    languages: list[LanguageLLM] = Field(default_factory=list, max_length=10)


class HeaderLLM(BaseModel):
    """The CV header: the candidate's first and last name, the headline, and only the skills it names."""
    first_name: str | None = Field(None, max_length=80)
    last_name: str | None = Field(None, max_length=80)
    headline: str | None = Field(None, max_length=120, description="The candidate's current title or tagline as written, "
                                                                   "without the place, e.g. 'Full-stack developer'; or null")
    skills: list[LLMSkill] = Field(default_factory=list, max_length=10)


class BriefSkillsLLM(BaseModel):
    """Header or summary: only the skills it names, up to 10."""
    skills: list[LLMSkill] = Field(default_factory=list, max_length=10)


class StatementLLM(BaseModel):
    """The candidate's own profile or objective statement. It mostly says who they are and what they want: the model
    writes those down first, so neither ends up as a skill (qwen3:4b listed "stage de fin d'études" and
    "Étudiante en troisième année en Génie Logiciel" as skills, Tunisian run, 2026-10-20)."""
    who: str | None = Field(None, max_length=240, description="Who the candidate says they are: status, year, "
                                                              "programme or degree, as written; or null")
    seeking: str | None = Field(None, max_length=240, description="What they are looking for (an internship, a PFE, a "
                                                                  "job, an alternance), as written; or null")
    skills: list[LLMSkill] = Field(default_factory=list, max_length=10,
                                   description="Only technologies and competencies the statement names")


IsoLanguage = Literal["ar", "fr", "en", "de", "es", "it", "pt", "nl", "tr", "ru", "zh", "ja", "ko", "hi", "ur", "fa", "he",
                      "el", "pl", "ro", "sv", "no", "da", "fi", "cs", "hu", "uk", "ber", "sw", "ms", "id", "vi", "th"]


class LanguageLLM(BaseModel):
    language: str = Field(..., description="Language name as written, e.g. Français, Arabe, English")
    code: IsoLanguage | None = Field(None, description="The ISO 639 code of THIS language (not of the CV): ar for "
                                                       "Arabic or Arabe, fr for French or Français, en for English")
    level: str | None = Field(None, description="Level as written, e.g. natif, B2, fluent")
    proficiency: Literal["native", "fluent", "professional", "conversational", "basic"] | None = Field(
        None, description="The written level on one scale, whatever the CV's language; null when no level is written")
    cefr: Literal["A1", "A2", "B1", "B2", "C1", "C2"] | None = None


class LanguagesLLM(BaseModel):
    languages: list[LanguageLLM]


SkillsLLM.model_rebuild()


class CertificationLLM(BaseModel):
    name: str
    issuer: str | None = None
    date: str | None = None
    credential_id: str | None = Field(None, description="The credential or licence number, as written, if shown")
    credential_url: str | None = Field(None, description="The verification link, as written, if shown")


class CertificationsLLM(BaseModel):
    certifications: list[CertificationLLM] = Field(..., max_length=15)
    skills: list[LLMSkill] = Field(default_factory=list, max_length=15)


class ItemsLLM(BaseModel):
    items: list[str] = Field(..., max_length=20,
                             description="One short verbatim item per award, activity, publication or interest")
    skills: list[LLMSkill] = Field(default_factory=list, max_length=10)


class SummaryLLM(BaseModel):
    text: str
    skills: list[LLMSkill] = Field(default_factory=list, max_length=5,
                                   description="Skills implied by the described work (not named)")


class OneShotLLM(BaseModel):
    """The whole CV in one call: the single-LLM baseline (README §2, §17)."""
    document_type: Literal["resume", "not_resume", "uncertain"]
    gate_confidence: float = Field(..., ge=0, le=1)
    gate_reason: str = Field(..., max_length=200)
    contact: LLMContact
    headline: str | None = None
    cv_language: str
    experiences: list[ExperienceLLM] = Field(default_factory=list)
    education: list[EducationLLM] = Field(default_factory=list)
    projects: list[ProjectLLM] = Field(default_factory=list)
    certifications: list[CertificationLLM] = Field(default_factory=list)
    languages: list[LanguageLLM] = Field(default_factory=list)
    skills: list[LLMSkill] = Field(default_factory=list)


# ── Task inputs and outputs (what travels to and from nodes) ────────────

class Segment(BaseModel):
    segment_id: str
    matter: Matter
    title: str = ""
    start_line: int
    end_line: int
    numbered_text: str = Field(..., description="The segment's lines, with their L-prefixes")
    ranges: list[list[int]] = Field(default_factory=list,
                                    description="[first, last] line ranges when the segment is spread over several "
                                                "places in the CV; empty means [[start_line, end_line]]")

    def spans(self) -> list[list[int]]:
        return self.ranges or [[self.start_line, self.end_line]]


class SplitResult(BaseModel):
    split: SplitLLM
    attempts: int = 1


class IngestOutput(BaseModel):
    text: ExtractTextOutput
    split: SplitLLM | None = None
    split_error: str | None = None
    split_attempts: int = 0


class SegmentInput(BaseModel):
    numbered_text: str


class ExtractInput(BaseModel):
    segments: list[Segment] = Field(..., description="One segment, or several small ones batched (extract.batch)")
    cv_language: str = "en"


class ExtractedSegment(BaseModel):
    segment_id: str
    matter: Matter
    data: dict = Field(default_factory=dict, description="The matter's typed object(s), JSON")
    skill_mentions: list[SkillMention] = Field(default_factory=list)
    dropped_mentions: int = Field(0, description="Mentions rejected by the evidence check")
    dropped_items: int = Field(0, description="Quoted items (bullets) not found verbatim in the segment")
    ranges: list[list[int]] | None = Field(None, description="This entry's own line ranges when its part held several")


class ExtractOutput(BaseModel):
    segments: list[ExtractedSegment]


class EmbedItem(BaseModel):
    id: str
    text: str


class EmbedInput(BaseModel):
    items: list[EmbedItem]


class EmbedOutput(BaseModel):
    model: str
    dim: int
    vectors: dict[str, list[float]]


class SummarizeInput(BaseModel):
    kind: Literal["experience", "activity", "profile"]
    digest: str = Field(..., description="Structured profile digest; never the raw CV")
    names: list[str] = Field(default_factory=list,
                             description="Names the summary must write as the digest does (the employers)")


class SummarizeOutput(BaseModel):
    kind: Literal["experience", "activity", "profile"]
    text: str
    skill_mentions: list[SkillMention] = Field(default_factory=list)


class LinkCandidateDoc(BaseModel):
    concept_uri: str
    document: str


class LinkMentionInput(BaseModel):
    key: str
    mention: str
    kind: Literal["technology", "competency"]
    context: str
    candidates: list[LinkCandidateDoc]


class LinkInput(BaseModel):
    mentions: list[LinkMentionInput]


class LinkDecision(BaseModel):
    concept_uri: str | None
    judgement: Literal["equivalent", "broader", "related", "none", "ambiguous"]
    confidence: float = Field(..., ge=0, le=1)
    reason: str


class LinkOutput(BaseModel):
    decisions: dict[str, LinkDecision]


class OneShotInput(BaseModel):
    numbered_text: str


# ── merge: every segment result → one profile (a node task, no model call) ──

class MergeInput(BaseModel):
    job_id: str
    pipeline_version: str
    source_sha256: str
    numbered_text: str
    today: str                                       # ISO date: the job's reference date for durations
    warnings: list[str] = Field(default_factory=list)
    split: SplitLLM | None = None                    # absent when the job fell back to one_shot
    extracted: list[ExtractedSegment] = Field(default_factory=list)
    one_shot: OneShotLLM | None = None


class MergeOutput(BaseModel):
    profile: dict                                    # CandidateProfile, validated by the orchestrator
    split: SplitLLM
    segment_dates: dict[str, list[int]]              # segment_id → [start, end] month indexes
    today: str


# ── review: an LLM checks the extracted profile against the CV (a node task like any other) ──

class ReviewInput(BaseModel):
    numbered_text: str
    as_of: str = Field("", description="Today's date (YYYY-MM-DD): entries marked current run until then")
    profile_view: str = Field(..., description="Compact JSON of the extracted profile (core.merge.review_view)")


class ReviewLLM(BaseModel):
    issues: list[ReviewIssue] = Field(default_factory=list, max_length=8)
    verdict: Literal["ok", "minor", "major"]


# ── cleanup: the contact and school fields tidied, the school mapped to the pyfac site's list (core/cleanup.py) ──

class CleanupFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    email: str | None = None
    phone: str | None = None
    linkedin_url: str | None = None
    github_url: str | None = None
    institution: str | None = None


class CleanupInput(BaseModel):
    fields: CleanupFields = Field(..., description="The profile's values, as extracted from the CV")
    cv_language: str = ""
    establishments: list[tuple[str, list[str]]] = Field(
        default_factory=list, description="The site's schools: key and the ways it is written (core.cleanup)")


class CleanupLLM(CleanupFields):
    """What the model returns: each field tidied (null when the CV has none), and the school's key or null."""
    establishment: str | None = Field(None, description="One of the given school keys, or null")


class CleanupOutput(BaseModel):
    fields: CleanupFields
    establishment: str | None = None
    changed: list[str] = Field(default_factory=list, description="The fields the model's answer changed")


# ── place: where a technology the CV only lists was likely used (core/placement.py, advice for the student) ──

class PlaceEntry(BaseModel):
    segment_id: str
    matter: Literal["experience", "projects"]
    label: str = Field(..., description="The entry's own words for itself (its name, title or first line)")
    text: str = Field(..., description="The entry's lines in the CV, without line numbers")
    names: list[str] = Field(default_factory=list, description="A job's employer and title, as extracted")


class PlaceInput(BaseModel):
    skills: list[str] = Field(..., description="Technologies the CV lists but no entry names, as written")
    entries: list[PlaceEntry]
    alike: dict[str, list[str]] = Field(default_factory=dict,
                                        description="skill as written → names of the skills that do the same job")


class PlacementLLM(BaseModel):
    skill: int = Field(..., description="The skill's number in the list")
    reasoning: str = Field(..., max_length=300, description="One sentence, before the answer")
    entries: list[int] = Field(default_factory=list, max_length=2,
                               description="Numbers of the entries it was likely used in; empty when none fits")
    evidence: list[str] = Field(default_factory=list, max_length=2,
                                description="One short verbatim quote per entry, from that entry's text")


class PlaceLLM(BaseModel):
    placements: list[PlacementLLM] = Field(default_factory=list)


class PlaceOutput(BaseModel):
    placements: dict[str, list[Placement]] = Field(default_factory=dict, description="skill as written → placements")
    dropped: int = Field(0, description="Placements whose entry or quote did not check out")
    guarded: dict[str, int] = Field(default_factory=dict, description="Placements a guard dropped, by guard")
