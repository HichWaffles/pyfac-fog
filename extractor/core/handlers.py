"""Stage handlers: the work of every dispatched task. The same code runs on laptop nodes and in the
orchestrator's local executor (README §2). A handler only sees its input and a Context (LLM, embedder,
source reader); it never knows where it runs."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, create_model

from core import prompts
from core.cleanup import accept_cleanup, clean_fields, establishment_for
from core.evidence import find_evidence, normalize_label, strip_line_numbers
from core.llm.base import Embedder, InvalidOutput, LLMClient, LLMError, OutputTruncated
from core.merge import dated_lines, dates_in, is_only_a_date, parse_date, place_of, written_year
from core.placement import check_placements, place_user_message
from core.schemas.activity import Activity
from core.schemas.certification import Certification
from core.schemas.education import Education
from core.schemas.experience import Experience, Project
from core.schemas.language import SpokenLanguage
from core.schemas.skills import SkillMention, SourceRef
from core.schemas.tasks import (
    ACTIVITY_MATTERS,
    ActivitiesLLM,
    ActivityLLM,
    CertificationsLLM,
    CleanupFields,
    CleanupInput,
    CleanupOutput,
    EducationLLM,
    EducationsLLM,
    EmbedInput,
    EmbedOutput,
    ExperienceLLM,
    ExperiencesLLM,
    ExtractedSegment,
    ExtractInput,
    ExtractOutput,
    HeaderLLM,
    IngestOutput,
    ItemsLLM,
    LanguagesLLM,
    LineLabelsLLM,
    LinkDecision,
    LinkInput,
    LinkOutput,
    LLMSkill,
    MergeInput,
    MergeOutput,
    OneShotInput,
    OneShotLLM,
    PlaceInput,
    PlaceLLM,
    PlaceOutput,
    ProjectLLM,
    ProjectsLLM,
    ReviewInput,
    ReviewLLM,
    Segment,
    SegmentInput,
    SkillsLLM,
    SplitLabelsLLM,
    SplitLLM,
    SplitResult,
    StatementLLM,
    SummarizeInput,
    SummarizeOutput,
    SummaryLLM,
)
from core.schemas.text import ExtractTextInput
from core.segmentation import check_labels, check_split, split_from_labels
from core.text.extract import extract_document


class SourceReader(Protocol):
    async def read(self) -> bytes: ...


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 0
    model: str = ""

    def add(self, result) -> None:
        self.input_tokens += result.input_tokens
        self.output_tokens += result.output_tokens
        self.llm_calls += 1
        self.model = result.model


@dataclass
class Context:
    llm: LLMClient | None = None
    embedder: Embedder | None = None
    source: SourceReader | None = None
    usage: Usage = field(default_factory=Usage)


async def _structured(ctx: Context, system: str, user: str, schema, max_tokens: int, retries: int = 1):
    """One structured call, retried once on unparseable or truncated output (with more room)."""
    last: LLMError | None = None
    for attempt in range(retries + 1):
        try:
            result = await ctx.llm.structured(
                system=system, user=user, schema=schema, max_output_tokens=max_tokens * (2 if attempt else 1)
            )
            ctx.usage.add(result)
            return result.value
        except (InvalidOutput, OutputTruncated) as exc:
            last = exc
    raise last


# ── Evidence: everything kept must be literally in the source ──────────


def to_mentions(
    skills: list[LLMSkill],
    source: str,
    *,
    stage: str,
    segment: Segment | None,
    explicit: bool = True,
    confidence: float = 0.9,
) -> tuple[list[SkillMention], int]:
    """Keeps a mention only if its evidence quote is literally in `source` and, for explicit mentions,
    the skill name itself is too ("C" never matches "C++"). Returns (kept, dropped)."""
    kept: list[SkillMention] = []
    seen: set[str] = set()
    dropped = 0
    for skill in skills:
        name = skill.name.strip()
        if not name or name.casefold() in seen:
            continue
        evidence = getattr(skill, "evidence", "")  # list items carry none: the name is the evidence
        span = find_evidence(source, evidence) if evidence.strip() else None
        if explicit:
            named = find_evidence(source, name)
            if not named:
                dropped += 1
                continue
            span = span or named
        if span is None:
            dropped += 1
            continue
        seen.add(name.casefold())
        kept.append(
            SkillMention(
                surface_form=name,
                kind=skill.kind,
                evidence=span.quote,
                explicit=explicit,
                confidence=confidence,
                source_stage=stage,
                source_ref=SourceRef(segment_id=segment.segment_id, lines=(segment.start_line, segment.end_line))
                if segment
                else None,
            )
        )
    return kept, dropped


def _verbatim(items: list[str], source: str) -> tuple[list[str], int]:
    kept = []
    for item in items:
        span = find_evidence(source, item) if item and item.strip() else None
        if span:
            kept.append(span.quote)
    return kept, len([i for i in items if i and i.strip()]) - len(kept)


# ── ingest and segment (phase A) ────────────────────────────────────────

SPLIT_RETRIES = 2
SPLIT_WINDOW = 80  # lines per labelling call: keeps each call in the fast 4k context bucket
LABEL_TOKENS_PER_LINE = 26  # measured ≈ 24 output tokens per {"n": …, "t": …} item


async def _label_window(
    ctx: Context, system: str, lines: list[str], first: int, schema_cls, before: str | None, retries: int
) -> tuple[BaseModel, int]:
    count = len(lines)
    schema = schema_cls.for_lines(first, count)
    intro = (
        f"Label lines {first} to {first + count - 1} only. The line before them was labelled `{before}`.\n\n"
        if before
        else ""
    )
    feedback = ""
    for attempt in range(1, retries + 2):
        user = (
            intro
            + "\n".join(lines)
            + (f"\n\nYour previous answer was rejected: {feedback}. Fix it." if feedback else "")
        )
        value = await _structured(ctx, system, user, schema, max_tokens=300 + LABEL_TOKENS_PER_LINE * count)
        errors = check_labels(value.labels, first, count)
        if not errors:
            return value, attempt
        feedback = "; ".join(errors)
    raise InvalidOutput(
        f"labels for lines {first}-{first + count - 1} rejected after {retries + 1} attempts: {feedback}"
    )


async def split_text(numbered_text: str, line_count: int, ctx: Context, retries: int = SPLIT_RETRIES) -> SplitResult:
    """The split: the model labels every line (in windows of SPLIT_WINDOW lines for long CVs), each window checked
    and retried with feedback; code turns the labels into sections, which are checked again."""
    system = prompts.system_prompt("segment", with_skills=False)
    lines = numbered_text.split("\n")
    head, attempts, labels = None, 1, []
    for start in range(0, len(lines), SPLIT_WINDOW):
        window = lines[start : start + SPLIT_WINDOW]
        schema_cls = SplitLabelsLLM if head is None else LineLabelsLLM
        value, used = await _label_window(
            ctx, system, window, start + 1, schema_cls, labels[-1].t if labels else None, retries
        )
        head = head or value
        labels += value.labels
        attempts = max(attempts, used)
    split = split_from_labels(head, labels)
    check = check_split(split, line_count)
    if not check.ok:
        raise InvalidOutput(f"sections from labels rejected: {'; '.join(check.errors[:5])}")
    return SplitResult(split=split, attempts=attempts)


async def handle_segment(inp: SegmentInput, ctx: Context) -> SplitResult:
    return await split_text(inp.numbered_text, inp.numbered_text.count("\n") + 1, ctx)


async def handle_ingest(inp: ExtractTextInput, ctx: Context) -> IngestOutput:
    """File → numbered text (CPU, off the event loop) → LLM split with self-check (spec 01 §6.2)."""
    data = await ctx.source.read()
    text = await asyncio.to_thread(
        extract_document,
        data,
        inp.source.content_type,
        max_pages=inp.limits.max_pages,
        max_lines=inp.limits.max_lines,
        max_line_chars=inp.limits.max_line_chars,
        ocr_mode=inp.ocr_mode,
        ocr_languages=inp.ocr_languages,
        ocr_dpi=inp.ocr_dpi,
        reject_active_content=inp.reject_active_content,
    )
    if not inp.split:
        return IngestOutput(text=text, split=None, split_attempts=0)
    try:
        result = await split_text(text.numbered_text, text.line_count, ctx)
        return IngestOutput(text=text, split=result.split, split_attempts=result.attempts)
    except LLMError as exc:
        # Keep the OCR work: the orchestrator retries only the split elsewhere.
        return IngestOutput(text=text, split=None, split_error=f"{exc.code}: {exc}", split_attempts=SPLIT_RETRIES + 1)


# ── extract (phase B) ──────────────────────────────────────────────────

_SCHEMAS = {
    "experience": ExperiencesLLM,
    "education": EducationsLLM,
    "projects": ProjectsLLM,
    "skills": SkillsLLM,
    "summary": StatementLLM,
    "header": HeaderLLM,
    "languages": LanguagesLLM,
    "certifications": CertificationsLLM,
    **{matter: ActivitiesLLM for matter in ACTIVITY_MATTERS},
    "interests": ItemsLLM,
    "other": ItemsLLM,
}


# English names for the ISO codes the model picks from (LanguageLLM.code): a lookup, not a judgement.
_ISO_NAMES = {
    "ar": "Arabic",
    "fr": "French",
    "en": "English",
    "de": "German",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "tr": "Turkish",
    "ru": "Russian",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "hi": "Hindi",
    "ur": "Urdu",
    "fa": "Persian",
    "he": "Hebrew",
    "el": "Greek",
    "pl": "Polish",
    "ro": "Romanian",
    "sv": "Swedish",
    "no": "Norwegian",
    "da": "Danish",
    "fi": "Finnish",
    "cs": "Czech",
    "hu": "Hungarian",
    "uk": "Ukrainian",
    "ber": "Berber",
    "sw": "Swahili",
    "ms": "Malay",
    "id": "Indonesian",
    "vi": "Vietnamese",
    "th": "Thai",
}


def _language_name(lang) -> str:
    """The name as written when it is already English ("Arabic"); otherwise the English name of the ISO code the
    model picked ("Arabe" + ar). The code never overrides an English name: the model once tagged Arabic, French and
    English all `en` (golden run, 2026-10-13); core/quality.py reports name/code disagreements."""
    written = lang.language.strip()
    if written.casefold() in {n.casefold() for n in _ISO_NAMES.values()}:
        return written[0].upper() + written[1:]
    return _ISO_NAMES.get(lang.code or "", written)


def _written(value: str | None, source: str) -> str | None:
    """The value as the lines write it, or None when they don't."""
    return value.strip() if value and value.strip() and find_evidence(source, value.strip()) else None


def _cefr(level: str | None) -> str | None:
    """A level written as a CEFR grade ("C1", "niveau B2") that the model left out of `cefr`."""
    m = re.search(r"\b([ABC][12])\b", (level or "").upper())
    return m.group(1) if m else None


def _spoken(lang) -> SpokenLanguage:
    """A level on the common scale needs a written level to stand on: none is kept for a language listed bare."""
    return SpokenLanguage(
        language=_language_name(lang),
        code=lang.code,
        raw=lang.level,
        proficiency=lang.proficiency if lang.level and lang.level.strip() else None,
        cefr=lang.cefr or _cefr(lang.level),
    )


_NAMES = {
    ExperienceLLM: ("company", "title"),
    EducationLLM: ("institution", "degree"),
    ProjectLLM: ("name",),
    ActivityLLM: ("name", "organization", "role"),
}
# Values checked for a broken copy (and retried once with feedback): the names, and a verbatim description.
_COPIED = {**_NAMES, ProjectLLM: ("name", "description"), ActivityLLM: ("name", "organization", "role", "description")}


def _literal_names(value: BaseModel, source: str) -> tuple[BaseModel, int]:
    """A company, title, school, degree or project name the entry's own lines don't contain is rejected (null), like
    any quote: a 4B model filled "null", "N/A" or a well-known school when a part had none (golden run, 2026-10-13)."""
    rejected, update = 0, {}
    location = getattr(value, "location", None)
    places = {normalize_label(p) for p in (getattr(location, "city", None), getattr(location, "country", None)) if p}
    for attr in _NAMES.get(type(value), ()):
        name = (getattr(value, attr) or "").strip()
        # Nor a date or the entry's own place given as a name: "Juin-Août 2023" as a company, "Sfax" as a job title
        # (Tunisian run, 2026-10-15). Literal comparisons only.
        if name and (not find_evidence(source, name) or is_only_a_date(name) or normalize_label(name) in places):
            update[attr] = None
            rejected += 1
        elif not name:
            update[attr] = None
    # One line copied into two fields ("Baccalauréat @ Baccalauréat", a club role as title and company): the second
    # field is not that value (Tunisian run, 2026-10-15).
    for first, second in (("degree", "institution"), ("title", "company")):
        a, b = getattr(value, first, None), getattr(value, second, None)
        if a and b and update.get(first, a) and update.get(second, b) and normalize_label(a) == normalize_label(b):
            update[second] = None
            rejected += 1
    return value.model_copy(update=update), rejected


def _miscopied(value: BaseModel, source: str) -> list[str]:
    """The names an answer gives that the part's lines don't contain as written, e.g. 'institution "…"'."""
    field = _ENTRY_LISTS.get(type(value))
    out = []
    for entry in getattr(value, field) if field else [value]:
        for attr in _COPIED.get(type(entry), ()):
            name = (getattr(entry, attr) or "").strip()
            if name and not find_evidence(source, name):
                out.append(f'{attr} "{name}"')
    return out


def _is_heading_only(value: BaseModel, source: str) -> bool:
    """A one-line part whose only "entry" repeats that line: the line is the part's heading (the split labelled a
    lone "STAGES" heading as projects and the model made a project of it, golden run 2026-10-15)."""
    lines = [l for l in source.splitlines() if l.strip()]
    if len(lines) != 1:
        return False
    named = any(
        getattr(value, f, None)
        for f in ("company", "title", "institution", "degree", "name", "organization", "role", "start_date", "end_date")
    )
    told = [
        t
        for t in [
            getattr(value, "description", None),
            *getattr(value, "highlights", []),
            *(b.text for b in getattr(value, "bullets", [])),
        ]
        if t
    ]
    return not named and all(t.strip().casefold() == lines[0].strip().casefold() for t in told)


def _is_empty_entry(value: BaseModel) -> bool:
    """Nothing verifiable survived: no name, no bullets or highlights. Dates alone don't make an entry: told that a
    part held more dated lines than items, qwen3:4b sometimes added items holding only a date (2026-10-15)."""
    fields = ("company", "title", "institution", "degree", "name", "organization", "role", "description")
    return (
        not any(getattr(value, f, None) for f in fields)
        and not getattr(value, "bullets", None)
        and not getattr(value, "highlights", None)
    )


def _blanks_as_null(value: BaseModel) -> BaseModel:
    """A blank string written for "none" (`"field_of_study": ""`) is stored as null: one empty value for an index."""
    fields = type(value).model_fields
    blank = {k: None for k, v in value if isinstance(v, str) and not v.strip() and fields[k].default is None}
    return value.model_copy(update=blank) if blank else value


def convert_segment(seg: Segment, value: BaseModel) -> ExtractedSegment:
    """LLM object → typed profile data, keeping only what is literally in the segment."""
    source = strip_line_numbers(seg.numbered_text)
    value, rejected_names = _literal_names(_blanks_as_null(value), source)
    stage = f"extract.{seg.matter}"
    mentions, dropped = to_mentions(getattr(value, "skills", []), source, stage=stage, segment=seg)
    if isinstance(value, StatementLLM):
        # The model's own answer, made consistent: a "skill" inside what it wrote down as who the candidate is or what
        # they seek is that, not a skill. Literal containment only; the model made the call.
        about = normalize_label(f"{value.who or ''} | {value.seeking or ''}")
        kept = [m for m in mentions if normalize_label(m.surface_form) not in about]
        dropped, mentions = dropped + len(mentions) - len(kept), kept
    dropped_items = 0
    data: dict = {}
    if isinstance(value, ExperienceLLM):
        # Filed by the model's own `measured_result` flag; code only checks each bullet is in the text.
        achievements, d2 = _verbatim([b.text for b in value.bullets if b.measured_result], source)
        responsibilities, d1 = _verbatim([b.text for b in value.bullets if not b.measured_result], source)
        dropped_items = d1 + d2
        data = Experience(
            company=value.company,
            title=value.title,
            employment_type=value.employment_type,
            location=place_of(value.location, source),
            start_date=value.start_date,
            end_date=value.end_date,
            is_current=value.is_current,
            responsibilities=responsibilities,
            achievements=achievements,
            technologies=[m.surface_form for m in mentions if m.kind == "technology"],
        ).model_dump()
    elif isinstance(value, EducationLLM):
        highlights, dropped_items = _verbatim(value.highlights, source)
        data = Education(
            institution=value.institution,
            degree=value.degree,
            degree_level=value.degree_level,
            field_of_study=value.field_of_study,
            start_date=value.start_date,
            end_date=value.end_date,
            grade=value.grade,
            study_year=value.study_year if written_year(value.study_year, source) else None,
            highlights=highlights,
        ).model_dump()
    elif isinstance(value, ProjectLLM):
        technologies = [t for t in value.technologies if find_evidence(source, t)]
        dropped_items = len(value.technologies) - len(technologies)
        data = Project(
            name=value.name,
            role=value.role,
            description=value.description,
            start_date=value.start_date,
            end_date=value.end_date,
            technologies=technologies,
            url=value.url,
        ).model_dump()
    elif isinstance(value, ActivityLLM):
        # The kind comes from the section the split put it in; the fields are the model's, checked like any entry's.
        highlights, dropped_items = _verbatim(value.highlights, source)
        data = Activity(
            kind=ACTIVITY_MATTERS[seg.matter],
            name=value.name,
            organization=value.organization,
            role=value.role,
            start_date=value.start_date,
            end_date=value.end_date,
            is_current=value.is_current,
            description=value.description,
            highlights=highlights,
        ).model_dump()
    elif isinstance(value, HeaderLLM):

        def literal(text: str | None) -> str | None:
            span = find_evidence(source, text) if text and text.strip() else None
            return span.quote if span else None

        data = {
            "headline": literal(value.headline),
            "first_name": literal(value.first_name),
            "last_name": literal(value.last_name),
        }
    elif isinstance(value, LanguagesLLM):
        data = {"languages": [_spoken(l).model_dump() for l in value.languages]}
    elif isinstance(value, SkillsLLM) and value.languages:
        # Spoken languages listed among the skills, each checked against the lines like any name.
        found = [l for l in value.languages if l.language.strip() and find_evidence(source, l.language.strip())]
        dropped_items = len(value.languages) - len(found)
        data = {"languages": [_spoken(l).model_dump() for l in found]}
    elif isinstance(value, CertificationsLLM):
        # A credential's number and link only as the lines write them: a recruiter clicks through to verify it.
        data = {
            "certifications": [
                Certification(
                    name=c.name,
                    issuer=c.issuer,
                    issue_date=c.date,
                    credential_id=_written(c.credential_id, source),
                    credential_url=_written(c.credential_url, source),
                ).model_dump()
                for c in value.certifications
                if find_evidence(source, c.name)
            ]
        }
        dropped_items = len(value.certifications) - len(data["certifications"])
    elif isinstance(value, ItemsLLM):
        items, dropped_items = _verbatim(value.items, source)
        data = {"items": items}
    return ExtractedSegment(
        segment_id=seg.segment_id,
        matter=seg.matter,
        data=data,
        skill_mentions=mentions,
        dropped_mentions=dropped,
        dropped_items=dropped_items + rejected_names,
    )


async def extract_segment(seg: Segment, cv_language: str, ctx: Context) -> ExtractedSegment:
    schema = _SCHEMAS[seg.matter]
    # Each segment type has its own prompt (core/prompts/extract/<matter>.md); consecutive calls of the same type
    # still share Ollama's processed prefix.
    system = prompts.extract_prompt(seg.matter)
    user = f"CV language: {cv_language}. Section title: {seg.title or 'untitled'}.\n\n{seg.numbered_text}"
    value = await _structured(ctx, system, user, schema, max_tokens=1536)
    # Self-check: a part with more dated lines than returned entries lost one (qwen3:4b returned one of two degrees
    # listed back to back, and merged a preparatory cycle into the engineering degree after it). One retry naming
    # the dated lines, without saying whether dates open or close an entry (CVs do both); the larger answer wins.
    dated = dated_lines(seg.numbered_text) if seg.matter in ("experience", "education") else []
    if len(dated) > _entry_count(value):
        hint = (
            f"\n\nThis part holds {len(dated)} separately dated entries (dates on lines "
            f"{', '.join(f'L{n:03d}' for n in dated)}). Return one item for EACH of them, each with its own "
            "first_line, name and dates; never merge two of them into one item."
        )
        retry = await _structured(ctx, system, user + hint, schema, max_tokens=1536)
        if _entry_count(retry) > _entry_count(value):
            value, user = retry, user + hint
    # Copy check: qwen3:4b sometimes breaks a name while copying it ("École Nationale d'Ing: Tunis" for "… d'Ingénieurs
    # de Tunis", "Dataly: SARL" for "Datalyse SARL": the model's own top token, not the grammar). The literal check
    # would then drop the name. One retry that quotes the miscopied values back; the answer with fewer wins.
    source = strip_line_numbers(seg.numbered_text)
    wrong = _miscopied(value, source)
    if wrong:
        hint = (
            f"\n\nIn your previous answer these values are not written this way in the lines: {'; '.join(wrong)}. "
            "Copy each one character for character from the lines, or give null if the lines do not name it."
        )
        retry = await _structured(ctx, system, user + hint, schema, max_tokens=1536)
        if _entry_count(retry) >= _entry_count(value) and len(_miscopied(retry, source)) < len(wrong):
            value = retry
    # Placement check: each entry's names must lie within its own lines (from its first_line to the next entry's).
    # qwen3:4b paired each degree with the previous entry's school and dates on a degree / school / dates layout,
    # because it gave the date lines as first lines (Tunisian run, 2026-10-15). One retry naming the misplaced values.
    misplaced = _misplaced(seg, value)
    if misplaced:
        hint = (
            f"\n\nIn your previous answer these values are not within the lines of their own item: "
            f"{'; '.join(misplaced)}. Each item's first_line must be the line where that item begins, and the "
            "item's name, place and dates all lie between it and the next item's first_line. Dates may come "
            "before or after the names: keep each date with the names it belongs to."
        )
        retry = await _structured(ctx, system, user + hint, schema, max_tokens=1536)
        if _entry_count(retry) >= _entry_count(value) and len(_misplaced(seg, retry)) < len(misplaced):
            value = retry
    # Nameless check: a role or degree with bullets or dates but no name at all. qwen3:4b left out the role line of
    # club roles laid out role / dates / description, so their bullets had no title or company (Tunisian run,
    # 2026-10-15). One retry naming those items; the answer with fewer nameless items wins.
    nameless = _nameless(value)
    if nameless:
        hint = (
            f"\n\nIn your previous answer the items starting at {', '.join(f'L{n:03d}' for n in nameless)} have "
            "no name at all. The line just before or after an item's dates usually names it (the role and the "
            "company, or the degree and the school): copy those names as written."
        )
        retry = await _structured(ctx, system, user + hint, schema, max_tokens=1536)
        if _entry_count(retry) >= _entry_count(value) and len(_nameless(retry)) < len(nameless):
            value = retry
    return convert_entries(seg, value)


def _nameless(value: BaseModel) -> list[int]:
    """first_lines of the experience or education items that carry bullets, highlights or dates but no name field."""
    field = _ENTRY_LISTS.get(type(value))
    if type(value) not in (ExperiencesLLM, EducationsLLM):
        return []
    out = []
    for entry in getattr(value, field):
        named = any((getattr(entry, attr) or "").strip() for attr in _NAMES.get(type(entry), ()))
        content = (
            getattr(entry, "bullets", None)
            or getattr(entry, "highlights", None)
            or getattr(entry, "start_date", None)
            or getattr(entry, "end_date", None)
        )
        if not named and content and entry.first_line:
            out.append(entry.first_line)
    return out


def _misplaced(seg: Segment, value: BaseModel) -> list[str]:
    """Names an entry gives that are in the part but not within that entry's own lines (by the model's first_lines),
    e.g. 'degree "CYCLE PRÉPARATOIRE" (item starting L041)'. Empty when the first_lines can't be used at all."""
    field = _ENTRY_LISTS.get(type(value))
    entries = getattr(value, field) if field else []
    if len(entries) < 2:
        return []
    slices = _entry_slices(seg, entries)
    if not slices:
        return []
    lines = seg.numbered_text.split("\n")
    whole = strip_line_numbers(seg.numbered_text)
    out = []
    for entry, (a, b) in zip(entries, slices):
        own = strip_line_numbers("\n".join(lines[a : b + 1]))
        for attr in _NAMES.get(type(entry), ()):
            name = (getattr(entry, attr) or "").strip()
            if name and find_evidence(whole, name) and not find_evidence(own, name):
                out.append(f'{attr} "{name}" (item starting L{entry.first_line:03d})')
    return out


_ENTRY_LISTS = {
    ExperiencesLLM: "experiences",
    EducationsLLM: "education",
    ProjectsLLM: "projects",
    ActivitiesLLM: "activities",
}


def _line_numbers(numbered_text: str) -> list[int]:
    return [int(m.group(1)) for line in numbered_text.split("\n") if (m := re.match(r"L(\d+):", line))]


def _as_ranges(numbers: list[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for n in numbers:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def _entry_slices(seg: Segment, entries: list[BaseModel]) -> list[tuple[int, int]] | None:
    """Each entry's own lines, from the `first_line` the model gave for it to the line before the next entry (by
    position in the part, so a part spread over several places works). None when the model's line numbers aren't
    distinct lines of this part: then every entry is checked against the whole part."""
    numbers = _line_numbers(seg.numbered_text)
    firsts = [getattr(e, "first_line", None) for e in entries]
    if None in firsts or len(set(firsts)) != len(firsts) or any(f not in numbers for f in firsts):
        return None
    order = sorted(range(len(entries)), key=lambda i: numbers.index(firsts[i]))
    slices: list[tuple[int, int]] = [(0, 0)] * len(entries)
    for pos, i in enumerate(order):
        first = 0 if pos == 0 else numbers.index(firsts[i])
        last = numbers.index(firsts[order[pos + 1]]) - 1 if pos + 1 < len(order) else len(numbers) - 1
        slices[i] = (first, last)
    return slices


def convert_entries(seg: Segment, value: BaseModel) -> list[ExtractedSegment]:
    """One ExtractedSegment per entry, each over its own lines. The first keeps the segment's id; the others get
    seg_N.2, seg_N.3 … so each job, degree or project has its own dates and its own skills."""
    field = _ENTRY_LISTS.get(type(value))
    if field is None:
        return [convert_segment(seg, value)]
    source = strip_line_numbers(seg.numbered_text)
    entries = [
        e
        for e in getattr(value, field)
        if not _is_empty_entry(_literal_names(e, source)[0]) and not _is_heading_only(e, source)
    ]
    if not entries:
        return [
            ExtractedSegment(
                segment_id=seg.segment_id,
                matter=seg.matter,
                data={},
                skill_mentions=[],
                dropped_mentions=0,
                dropped_items=0,
            )
        ]
    slices = _entry_slices(seg, entries) if len(entries) > 1 else None
    lines = seg.numbered_text.split("\n")
    out = []
    for i, entry in enumerate(entries):
        sub = seg if i == 0 else seg.model_copy(update={"segment_id": f"{seg.segment_id}.{i + 1}"})
        ranges = None
        if slices:
            a, b = slices[i]
            ranges = _as_ranges(_line_numbers("\n".join(lines[a : b + 1])))
            sub = sub.model_copy(
                update={
                    "start_line": ranges[0][0],
                    "end_line": ranges[-1][1],
                    "numbered_text": "\n".join(lines[a : b + 1]),
                    "ranges": ranges if len(ranges) > 1 else [],
                }
            )
        converted = convert_segment(sub, entry)
        converted.ranges = ranges
        out.append(converted)
    return out


def _entry_count(value: BaseModel) -> int:
    field = _ENTRY_LISTS.get(type(value))
    return len(getattr(value, field)) if field else 1


async def handle_extract(inp: ExtractInput, ctx: Context) -> ExtractOutput:
    # Batched small segments run one after another on the same node: the model is already loaded.
    out: list[ExtractedSegment] = []
    for seg in inp.segments:
        out.extend(await extract_segment(seg, inp.cv_language, ctx))
    return ExtractOutput(segments=out)


# ── summarize, embed (phase C and segment embeddings) ───────────────────


def copies_input(text: str, source: str, share: float = 0.8) -> bool:
    """True when the summary is mostly a contiguous copy of its input (the activity summary came back as the
    digest's "Project: …" line). Measured as the share of the summary's 5-word runs found in the input."""

    def words(s: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", s.casefold())

    got, src = words(text), words(source)
    if len(got) < 5:
        return bool(got) and " ".join(got) in " ".join(src)
    runs = {tuple(src[i : i + 5]) for i in range(len(src) - 4)}
    shingles = [tuple(got[i : i + 5]) for i in range(len(got) - 4)]
    return sum(s in runs for s in shingles) / len(shingles) >= share


def echoes_instructions(text: str, instructions: str, run: int = 6) -> bool:
    """True when `text` repeats `run` consecutive words of the instructions: the model returned its brief, not a
    summary. Six words never happen by chance between a brief and a summary of a CV."""

    def words(s: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", s.casefold())

    brief = words(instructions)
    shingles = {tuple(brief[i : i + run]) for i in range(len(brief) - run + 1)}
    got = words(text)
    return any(tuple(got[i : i + run]) in shingles for i in range(len(got) - run + 1))


async def handle_summarize(inp: SummarizeInput, ctx: Context) -> SummarizeOutput:
    system = prompts.system_prompt("summarize", with_skills=False, brief=prompts.SUMMARY_RULES[inp.kind])
    user = f"Profile digest:\n{inp.digest}"
    best: tuple[int, SummaryLLM] | None = None
    for _ in range(2):
        value = await _structured(ctx, system, user, SummaryLLM, max_tokens=600)
        if copies_input(value.text, inp.digest):
            user = (
                f"Profile digest:\n{inp.digest}\n\nYour previous answer copied the digest. Write full "
                "sentences in your own words."
            )
            continue
        if echoes_instructions(value.text, system):
            user = (
                f"Profile digest:\n{inp.digest}\n\nYour previous answer repeated the instructions. "
                "Write the summary of this candidate itself."
            )
            continue
        # A name broken while copying ("Dataly: SARL" for "Datalyse SARL") or left out: asked once more, quoting it.
        missing = [n for n in inp.names if not find_evidence(value.text, n)]
        if best is None or len(missing) < best[0]:
            best = (len(missing), value)
        if not missing:
            break
        user = (
            f"Profile digest:\n{inp.digest}\n\nYour previous answer does not write these names as the digest "
            f"does: {'; '.join(missing)}. Name each of them character for character."
        )
    if best is None:
        raise InvalidOutput("the summary repeated its instructions or copied its input twice")
    value = best[1]
    mentions, _ = to_mentions(
        value.skills, inp.digest, stage=f"summarize.{inp.kind}", segment=None, explicit=False, confidence=0.6
    )
    return SummarizeOutput(kind=inp.kind, text=value.text.strip(), skill_mentions=mentions)


async def handle_embed(inp: EmbedInput, ctx: Context) -> EmbedOutput:
    vectors = await ctx.embedder.embed([item.text for item in inp.items])
    return EmbedOutput(
        model=ctx.embedder.model_id,
        dim=ctx.embedder.dim,
        vectors={item.id: vec for item, vec in zip(inp.items, vectors)},
    )


# ── link_skills (phase C) ───────────────────────────────────────────────


def _decision_model(candidates: list[str]) -> type[BaseModel]:
    uri = Literal[tuple(candidates)] if candidates else Literal["none"]  # type: ignore[valid-type]
    return create_model(
        "Decision",
        __config__=ConfigDict(extra="forbid"),
        concept_uri=(uri | None, ...),
        judgement=(Literal["equivalent", "broader", "related", "none", "ambiguous"], ...),
        confidence=(float, Field(..., ge=0, le=1)),
        reason=(str, ...),
    )


LINK_OUTPUT_TOKENS_PER_MENTION = 220


async def handle_link(inp: LinkInput, ctx: Context) -> LinkOutput:
    """The model may only pick a URI from each mention's own candidates: the schema is generated per call."""
    fields = {
        f"m{i}": (_decision_model([c.concept_uri for c in m.candidates]), ...) for i, m in enumerate(inp.mentions)
    }
    schema = create_model("LinkDecisions", __config__=ConfigDict(extra="forbid"), **fields)
    payload = {
        f"m{i}": {
            "mention": m.mention,
            "kind": m.kind,
            "cv_context": m.context,
            "candidates": [c.model_dump() for c in m.candidates],
        }
        for i, m in enumerate(inp.mentions)
    }
    import json

    value = await _structured(
        ctx,
        prompts.link_prompt(),
        json.dumps(payload, ensure_ascii=False),
        schema,
        max_tokens=LINK_OUTPUT_TOKENS_PER_MENTION * len(inp.mentions) + 200,
    )
    decisions = {}
    for i, m in enumerate(inp.mentions):
        d = getattr(value, f"m{i}")
        decisions[m.key] = LinkDecision(
            concept_uri=d.concept_uri if d.concept_uri != "none" else None,
            judgement=d.judgement,
            confidence=d.confidence,
            reason=d.reason,
        )
    return LinkOutput(decisions=decisions)


# ── one_shot: the single-LLM baseline and fallback ──────────────────────


async def handle_one_shot(inp: OneShotInput, ctx: Context) -> OneShotLLM:
    return await _structured(ctx, prompts.system_prompt("one_shot"), inp.numbered_text, OneShotLLM, max_tokens=6000)


# ── merge: deterministic, any node can run it ─────────────────────────────


def one_shot_as_segments(one: OneShotLLM, text: str) -> tuple[SplitLLM, list[Segment], list[ExtractedSegment]]:
    """The one-shot baseline produces the same profile shape: each item becomes a pseudo-segment over the
    whole text (evidence is still checked literally against the CV)."""
    lines = text.count("\n") + 1
    split = SplitLLM(
        document_type=one.document_type,
        gate_confidence=one.gate_confidence,
        gate_reason=one.gate_reason,
        contact=one.contact,
        headline=one.headline,
        cv_language=one.cv_language,
        sections=[],
    )
    segs, extracted = [], []

    def add(matter, value):
        seg = Segment(
            segment_id=f"seg_{len(segs) + 1}", matter=matter, start_line=1, end_line=lines, numbered_text=text
        )
        segs.append(seg)
        extracted.append(convert_segment(seg, value))

    for e in one.experiences:
        add("experience", e)
    for e in one.education:
        add("education", e)
    for p in one.projects:
        add("projects", p)
    add("skills", SkillsLLM.model_construct(skills=one.skills))  # keeps the one-shot evidence quotes
    if one.languages:
        add("languages", LanguagesLLM(languages=one.languages))
    if one.certifications:
        add("certifications", CertificationsLLM(certifications=one.certifications))
    return split, segs, extracted


async def handle_merge(inp: MergeInput, ctx: Context) -> MergeOutput:
    from datetime import date

    from core.merge import build_profile, segment_intervals
    from core.segmentation import build_segments

    if inp.one_shot is not None:
        split, segments, extracted = one_shot_as_segments(inp.one_shot, inp.numbered_text)
    elif inp.split is not None:
        split, extracted = inp.split, inp.extracted
        segments = build_segments(split, inp.numbered_text)
    else:
        raise InvalidOutput("merge needs a split or a one_shot result")
    today = date.fromisoformat(inp.today)
    profile = build_profile(
        job_id=inp.job_id,
        pipeline_version=inp.pipeline_version,
        source_sha256=inp.source_sha256,
        split=split,
        segments=segments,
        extracted=extracted,
        split_mentions=[],
        warnings=list(inp.warnings),
        today=today,
    )
    intervals = segment_intervals(segments, extracted, today)
    return MergeOutput(
        profile=profile.model_dump(mode="json"),
        split=split,
        segment_dates={k: [iv.start, iv.end] for k, iv in intervals.items()},
        today=inp.today,
    )


# ── review: the profile checked against the CV by a model (LLM over code for quality judgements) ─────


async def handle_review(inp: ReviewInput, ctx: Context) -> ReviewLLM:
    system = prompts.system_prompt("review", with_skills=False)
    today = f"Today's date: {inp.as_of}.\n\n" if inp.as_of else ""
    user = f"{today}CV:\n{inp.numbered_text}\n\nExtracted profile:\n{inp.profile_view}"
    value = await _structured(ctx, system, user, ReviewLLM, max_tokens=1500)
    lines = set(_line_numbers(inp.numbered_text))
    issues = [
        i if i.line is None or i.line in lines else i.model_copy(update={"line": None})
        for i in value.issues
        if _shows_a_difference(i, inp)
    ]
    # A verdict with no verifiable issue behind it is not kept: qwen3:4b reported "major" with 8 issues that each
    # quoted the CV and the profile saying the same thing (golden run, 2026-10-14).
    return ReviewLLM(issues=issues, verdict=value.verdict if issues else "ok")


def _shows_a_difference(issue, inp: ReviewInput) -> bool:
    """An issue is kept when its quotes are real (the CV words in the CV, the value in the profile) and differ: the
    same text on both sides, or the same dates written two ways ('Jun 2020' and '2020-06'), is no problem."""
    cv, value = issue.cv_text.strip(), issue.profile_value.strip()
    if not cv and not value:
        return False
    lines = strip_line_numbers(inp.numbered_text)
    if cv and not find_evidence(lines, cv):
        return False
    if value and not find_evidence(inp.profile_view, value):
        return False
    # A "missing" entry the profile has, or an "invented" value the CV contains, is no problem: qwen3:4b reported
    # HTML, CSS and JavaScript missing from a profile that listed all three (Tunisian run, 2026-10-15).
    if issue.kind == "missing_entry" and any(len(t) > 1 and find_evidence(inp.profile_view, t) for t in (cv, value)):
        return False
    if issue.kind == "invented_value" and value and find_evidence(lines, value):
        return False
    if cv and value:
        if normalize_label(cv) == normalize_label(value) or normalize_label(value) in normalize_label(cv):
            return False
        written = {parse_date(value)[0]} - {None} or dates_in(value)  # '2020-06' as a whole, or each date
        if written and written <= dates_in(cv):
            return False
    return True


# ── cleanup: contact and school fields tidied before the profile is stored (core/cleanup.py) ─────────


def _cleanup_model(keys: list[str]) -> type[BaseModel]:
    school = Literal[tuple(keys)] if keys else Literal["none"]  # type: ignore[valid-type]
    return create_model("CleanupLLM", __base__=CleanupFields, establishment=(school | None, None))


async def handle_cleanup(inp: CleanupInput, ctx: Context) -> CleanupOutput:
    """The model tidies the fields and picks the school; code keeps only answers that say what the CV says."""
    original = inp.fields.model_dump()
    cleaned = clean_fields(original)
    keys = [key for key, _ in inp.establishments]
    schools = "\n".join(f"- {key}: {'; '.join(names)}" for key, names in inp.establishments) or "(none)"
    system = prompts.system_prompt("cleanup", with_skills=False, schools=schools)
    language = f"CV language: {inp.cv_language}.\n\n" if inp.cv_language else ""
    user = f"{language}Fields:\n{json.dumps(original, ensure_ascii=False, indent=1)}"
    value = await _structured(ctx, system, user, _cleanup_model(keys), max_tokens=700)
    proposed = value.model_dump()
    fields, changed = accept_cleanup(original, cleaned, proposed)
    school = proposed.get("establishment")
    school = school if school in keys else establishment_for(fields["institution"])
    return CleanupOutput(fields=CleanupFields(**fields), establishment=school, changed=changed)


# ── place: where a listed-only technology was likely used (core/placement.py, advice for the student) ─────


async def handle_place(inp: PlaceInput, ctx: Context) -> PlaceOutput:
    """The model says which job or project each technology fits; code keeps only quotes found in that entry."""
    system = prompts.system_prompt("place", with_skills=False)
    value = await _structured(ctx, system, place_user_message(inp), PlaceLLM, max_tokens=120 + 90 * len(inp.skills))
    return check_placements(value, inp)
