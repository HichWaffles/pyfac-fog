"""Deterministic assembly of a CandidateProfile (spec 01 §6.4) and per-skill facts the LLM must not guess:
first/last use, years of use, recency, strength. Runs on the orchestrator's internal executor."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date

from core.evidence import find_evidence, normalize_label, strip_line_numbers
from core.placement import stated_mentions
from core.schemas.activity import Activity
from core.schemas.certification import Certification
from core.schemas.education import Education
from core.schemas.experience import Experience, Project
from core.schemas.language import SpokenLanguage
from core.schemas.metadata import ContactInfo, DocumentMetadata, Location, ResumeGate
from core.schemas.profile import CandidateProfile, FailedSegment, Summaries
from core.schemas.skills import LinkCandidate, Skill, SkillMention
from core.schemas.tasks import ACTIVITY_MATTERS, ExtractedSegment, Segment, SplitLLM

GATE_MIN_CONF = 0.80

_MONTHS = {
    "jan": 1,
    "janv": 1,
    "january": 1,
    "janvier": 1,
    "feb": 2,
    "fev": 2,
    "fév": 2,
    "february": 2,
    "février": 2,
    "fevrier": 2,
    "févr": 2,
    "fevr": 2,
    "mar": 3,
    "mars": 3,
    "march": 3,
    "apr": 4,
    "avr": 4,
    "april": 4,
    "avril": 4,
    "may": 5,
    "mai": 5,
    "jun": 6,
    "june": 6,
    "juin": 6,
    "jul": 7,
    "july": 7,
    "juil": 7,
    "juillet": 7,
    "aug": 8,
    "august": 8,
    "aout": 8,
    "août": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "septembre": 9,
    "oct": 10,
    "october": 10,
    "octobre": 10,
    "nov": 11,
    "november": 11,
    "novembre": 11,
    "dec": 12,
    "déc": 12,
    "december": 12,
    "décembre": 12,
    "decembre": 12,
}
_PRESENT = re.compile(
    r"\b(present|current|now|ongoing|today|pr[ée]sent|aujourd'?hui|actuel(le)?|en cours|"
    r"maintenant|à ce jour|a ce jour)\b",
    re.IGNORECASE,
)


# A date range as CVs write it: "Sep 2022 – Present", "2019 - 2022", "02/2021 – 07/2021", "janv. 2023 – aujourd'hui".
_DATE_TOKEN = r"(?:\d{1,2}[/.-])?(?:[A-Za-zéèûôàç]{3,10}\.?\s+)?(?:19|20)\d{2}"
# The two dates are joined by a dash or a word: "03/2019 to 06/2021", "2019 à 2021", "de 2019 au 2021".
DATE_RANGE = re.compile(
    rf"({_DATE_TOKEN})\s*(?:[–—-]|\s(?:to|until|à|a|au|jusqu'?à)\s)\s*({_DATE_TOKEN}|present|current|now|today|aujourd'?hui|"
    rf"présent|en cours|actuel(?:le)?)",
    re.IGNORECASE,
)


def dates_in(text: str) -> set[str]:
    """Every date written in `text`, parsed: 'Jun 2020 – Sep 2020' → {'2020-06', '2020-09'}."""
    return {d for m in re.finditer(_DATE_TOKEN, text, re.IGNORECASE) if (d := parse_date(m.group(0))[0])}


def date_range_lines(numbered_text: str) -> list[int]:
    """Line numbers (from the L-prefixes) of the lines that hold a date range: where entries usually start."""
    out = []
    for line in numbered_text.split("\n"):
        if DATE_RANGE.search(line) and (m := re.match(r"L(\d+):", line)):
            out.append(int(m.group(1)))
    return out


_DATE_WORDS = {
    "to",
    "à",
    "a",
    "au",
    "de",
    "du",
    "from",
    "until",
    "jusqu",
    "jusqu'à",
    "depuis",
    "since",
    "et",
    "and",
    "le",
    "en",
    "in",
}


def is_only_a_date(text: str | None) -> bool:
    """ "Juin-Août 2023", "2022 - 2024", "Sep 2021 – Présent": a year with only month names, "present" words and
    connectors around it. "Stage 2023" is not (a word that is not a month)."""
    t = (text or "").strip().lower()
    if not re.search(r"(?:19|20)\d{2}", t):
        return False
    t = _PRESENT.sub(" ", re.sub(r"\b(?:\d{1,2}[/.-])?(?:19|20)\d{2}(?:[/.-]\d{1,2})?\b", " ", t))
    return all(w.rstrip(".") in _MONTHS or w in _DATE_WORDS for w in re.findall(r"[a-zéèûôàçù']+", t))


def dated_lines(numbered_text: str) -> list[int]:
    """Line numbers of the lines that date an entry: a date range anywhere in the line, or a line that is only a date
    ("2022", "Juin 2023", "2024 - PRÉSENT"). Each dated entry usually has one, before or after its name, so more of
    them than returned entries means the model merged or skipped one (a CV listed degree / school / year three times
    and the model returned two degrees, 2026-10-15)."""
    out = []
    for line in numbered_text.split("\n"):
        if not (m := re.match(r"L(\d+): ?(.*)", line)):
            continue
        text = m.group(2).strip()
        if DATE_RANGE.search(text) or is_only_a_date(text):
            out.append(int(m.group(1)))
    return out


def parse_date(raw: str | None) -> tuple[str | None, bool]:
    """'06/2024' → ('2024-06', False); 'Jan 2022' → ('2022-01', False); '2023' → ('2023', False);
    'présent' → (None, True). Unparseable → (None, False)."""
    if not raw or not raw.strip():
        return None, False
    text = raw.strip().lower()
    if _PRESENT.search(text):
        return None, True
    if m := re.search(r"\b(\d{4})[-/.](\d{1,2})\b", text):  # 2024-06, 2024/6
        year, month = int(m.group(1)), int(m.group(2))
    elif m := re.search(r"\b(\d{1,2})[-/.](\d{4})\b", text):  # 06/2024
        month, year = int(m.group(1)), int(m.group(2))
    elif m := re.search(r"([a-zéûè]+)\.?\s+(\d{4})", text):  # Jan 2022, juin 2024
        month, year = _MONTHS.get(m.group(1).rstrip(".")), int(m.group(2))
        if month is None:
            return (f"{year:04d}", False) if 1950 <= year <= 2100 else (None, False)
    elif m := re.search(r"\b(19[5-9]\d|20\d{2})\b", text):  # 2023
        return m.group(1), False
    else:
        return None, False
    if not (1950 <= year <= 2100 and 1 <= month <= 12):
        return None, False
    return f"{year:04d}-{month:02d}", False


_MONTH_RANGE = re.compile(r"([a-zéûèô]{3,10})\.?\s*[-–—/à]\s*([a-zéûèô]{3,10})\.?\s+((?:19|20)\d{2})", re.IGNORECASE)


def with_split_range(d: dict) -> dict:
    """An entry whose model copied the whole range into `start_date` ("Sep 2022 – Present", "Jui-Août 2024") and
    left `end_date` empty gets the two ends split, so the end date and "present" count (a June–August 2024
    internship had become "2024-08 → current", Tunisian run, 2026-10-15). Code only cuts what was copied."""
    raw = d.get("start_date") or ""
    if not raw.strip() or (d.get("end_date") or "").strip():
        return d
    if m := DATE_RANGE.search(raw):
        return {**d, "start_date": m.group(1), "end_date": m.group(2)}
    if m := _MONTH_RANGE.search(raw):
        return {**d, "start_date": f"{m.group(1)} {m.group(3)}", "end_date": f"{m.group(2)} {m.group(3)}"}
    return d


def _month_index(value: str | None, *, end: bool) -> int | None:
    if not value:
        return None
    parts = value.split("-")
    year = int(parts[0])
    month = int(parts[1]) if len(parts) > 1 else (12 if end else 1)
    return year * 12 + (month - 1)


@dataclass
class Interval:
    start: int  # month index
    end: int  # inclusive month index


def _interval(start: str | None, end: str | None, current: bool, today: date) -> Interval | None:
    s = _month_index(start, end=False)
    e = today.year * 12 + today.month - 1 if current else _month_index(end, end=True)
    if s is None:
        return None
    if e is None:
        e = s
    return Interval(s, e) if e >= s else None


def _union_months(intervals: list[Interval]) -> int:
    total, cursor = 0, -1
    for iv in sorted(intervals, key=lambda i: i.start):
        start = max(iv.start, cursor + 1)
        if iv.end >= start:
            total += iv.end - start + 1
            cursor = iv.end
    return total


def _months_to_str(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


@dataclass
class Resolution:
    """A link result for one normalised mention label (from linking; None = not linked)."""

    concept_uri: str | None
    preferred_label: str | None
    status: str = "unresolved"
    method: str = "no_match"
    confidence: float = 0.0
    candidates: list[LinkCandidate] | None = None


def aggregate_skills(
    mentions: list[SkillMention],
    segment_dates: dict[str, Interval],
    today: date,
    resolutions: dict[str, Resolution] | None = None,
) -> list[Skill]:
    """Mentions → canonical skills. Resolved mentions merge by concept, unresolved ones by normalised label."""
    resolutions = resolutions or {}
    groups: dict[str, list[SkillMention]] = defaultdict(list)
    for m in mentions:
        key = normalize_label(m.surface_form)
        res = resolutions.get(key)
        groups[f"uri:{res.concept_uri}" if res and res.concept_uri else f"label:{key}"].append(m)

    current_month = today.year * 12 + today.month - 1
    skills: list[Skill] = []
    for group in groups.values():
        res = resolutions.get(normalize_label(group[0].surface_form))
        names = Counter(m.surface_form for m in group)
        intervals = [
            segment_dates[m.source_ref.segment_id]
            for m in group
            if m.source_ref and m.source_ref.segment_id in segment_dates
        ]
        months = _union_months(intervals)
        last = max((iv.end for iv in intervals), default=None)
        first = min((iv.start for iv in intervals), default=None)
        recency = None if last is None else round(math.exp(-max(0, current_month - last) / 36), 3)
        evidence_count = len(group)
        years = round(months / 12, 1) if months else None
        strength = round(
            0.4 * min(1.0, evidence_count / 3) + 0.35 * min(1.0, (years or 0) / 5) + 0.25 * (recency or 0.0), 3
        )
        kinds = Counter(m.kind for m in group)
        skills.append(
            Skill(
                name=(
                    res.preferred_label
                    if res and res.concept_uri and res.preferred_label
                    else names.most_common(1)[0][0]
                ),
                kind=kinds.most_common(1)[0][0],
                aliases=sorted(set(names) - {names.most_common(1)[0][0]}),
                concept_uri=res.concept_uri if res else None,
                link_status=res.status if res else "unresolved",
                link_method=res.method if res else "no_match",
                link_confidence=res.confidence if res else 0.0,
                link_candidates=(res.candidates or []) if res else [],
                explicit=any(m.explicit for m in group),
                evidence_count=evidence_count,
                sources=sorted({m.source_stage for m in group if m.source_stage}),
                first_used=_months_to_str(first) if first is not None else None,
                last_used=_months_to_str(last) if last is not None else None,
                years_estimated=years,
                recency=recency,
                strength=strength,
                confidence=max(m.confidence for m in group),
                mentions=group,
            )
        )
    skills.sort(key=lambda s: (-(s.strength or 0), s.name.casefold()))
    return skills


def spoken_languages_out(
    skills: list[Skill], language_concepts: dict[str, str], languages: list[SpokenLanguage]
) -> tuple[list[Skill], list[SpokenLanguage]]:
    """Validation, not extraction: a skill linked to a concept ESCO files under its languages (`language_concepts`,
    concept uri → kind) is a spoken language, which the rules say is never a skill. The extract.skills model put
    "ARABE", "Anglais", "Français" among a CV's skills instead of in `languages` (16 English, 12 French, 8 Arabic
    competencies in recruit_dev, 2026-10-21). A language itself (Knowledge) moves to `languages` under its ESCO
    name unless already there; a use of one ("write Arabic") is dropped."""
    kept, languages = [], list(languages)
    known = {l.language.casefold() for l in languages}
    for s in skills:
        kind = language_concepts.get(s.concept_uri or "")
        if kind is None:
            kept.append(s)
        elif kind == "Knowledge" and s.name.casefold() not in known:
            known.add(s.name.casefold())
            languages.append(
                SpokenLanguage(
                    language=s.name, raw=next((m.proficiency_hint for m in s.mentions if m.proficiency_hint), None)
                )
            )
    return kept, languages


def gate_of(split: SplitLLM) -> tuple[ResumeGate, bool]:
    gate = ResumeGate(
        document_type=split.document_type,
        confidence=split.gate_confidence,
        reason=split.gate_reason[:500] or "-",
        signals=[],
    )
    review = not (split.document_type == "resume" and split.gate_confidence >= GATE_MIN_CONF)
    return gate, review


def place_of(place, source: str) -> Location | None:
    """The model's city / region / country (LLMPlace) as a Location, each part kept only if `source` (the lines it
    came from, without prefixes) contains it: for "Data analyst · Sousse" the model had added region "Tunis" and
    country "Tunisia" (data_fr fixture, 2026-10-14). The ISO country code is the model's judgement and is kept."""
    if place is None:
        return None
    parts = {
        k: v.strip()
        for k in ("city", "region", "country")
        if (v := getattr(place, k)) and v.strip() and find_evidence(source, v.strip())
    }
    if not parts:
        raw = (place.raw or "").strip()  # a location stored as one string by an older version
        return Location(raw=raw) if raw and find_evidence(source, raw) else None
    return Location(
        city=parts.get("city"),
        state_or_region=parts.get("region"),
        country=parts.get("country"),
        country_code=getattr(place, "country_code", None),
        raw=", ".join(dict.fromkeys(parts.values())),
    )


def metadata_of(
    split: SplitLLM, total_years: float | None, header_headline: str | None = None, header_text: str = ""
) -> DocumentMetadata:
    c = split.contact
    links = c.links or []
    linkedin = next((l for l in links if "linkedin" in l.lower()), None)
    github = next((l for l in links if "github" in l.lower()), None)
    others = [l for l in links if l not in (linkedin, github)]
    return DocumentMetadata(
        contact=ContactInfo(
            full_name=c.full_name or "",
            email=c.email,
            phone=c.phone,
            location=place_of(c.location, header_text),
            linkedin_url=linkedin,
            github_url=github,
            other_links=others,
        ),
        # The header extraction's headline first: its prompt strips the place and contact details, which the split
        # copied along ("Full-stack developer · Tunis, Tunisia", golden run 2026-10-14).
        headline=header_headline or split.headline,
        cv_language=(split.cv_language or "en")[:2].lower(),
        seniority_estimate=split.seniority,
        total_years_estimate=total_years,
    )


def expand_segments(segments: list[Segment], extracted: list[ExtractedSegment]) -> list[Segment]:
    """A part that held several entries came back as seg_N, seg_N.2, seg_N.3 …: each extra entry gets a copy of
    its part's Segment, right after it, so it is merged, dated and linked as an entry of its own."""
    known = {s.segment_id for s in segments}
    by_id = {e.segment_id: e for e in extracted}
    extra: dict[str, list[str]] = defaultdict(list)
    for e in extracted:
        if e.segment_id not in known and "." in e.segment_id:
            extra[e.segment_id.rsplit(".", 1)[0]].append(e.segment_id)

    def narrowed(seg: Segment, segment_id: str) -> Segment:
        ranges = by_id[segment_id].ranges if segment_id in by_id else None
        update = {"segment_id": segment_id}
        if ranges:
            keep = [
                l
                for l in seg.numbered_text.split("\n")
                if (m := re.match(r"L(\d+):", l)) and any(a <= int(m.group(1)) <= b for a, b in ranges)
            ]
            update |= {
                "start_line": ranges[0][0],
                "end_line": ranges[-1][1],
                "numbered_text": "\n".join(keep),
                "ranges": ranges if len(ranges) > 1 else [],
            }
        return seg.model_copy(update=update)

    out: list[Segment] = []
    for s in segments:
        out.append(narrowed(s, s.segment_id) if extra.get(s.segment_id) else s)
        out.extend(narrowed(s, sub) for sub in extra.get(s.segment_id, []))
    return out


def is_current(d: dict) -> bool:
    """Ongoing if the end date the model copied says so ("présent", "Present"), or the model marked it current and
    copied no end date. A current flag contradicted by a copied end date loses to the date: a club written
    "2023 – 2024" but marked current had credited Git with 3.8 years (golden run, 2026-10-14)."""
    end, ongoing = parse_date(d.get("end_date"))
    return ongoing or (bool(d.get("is_current")) and end is None)


def segment_intervals(segments: list[Segment], extracted: list[ExtractedSegment], today: date) -> dict[str, Interval]:
    """segment_id → the date range of its experience, project, education or activity entry (skill years/recency)."""
    segments = expand_segments(segments, extracted)
    by_id = {e.segment_id: e for e in extracted}
    out: dict[str, Interval] = {}
    for seg in segments:
        d = by_id[seg.segment_id].data if seg.segment_id in by_id else None
        d = with_split_range(d) if d else d
        if not d or seg.matter not in ("experience", "projects", "education", *ACTIVITY_MATTERS):
            continue
        start, _ = parse_date(d.get("start_date"))
        end, _ = parse_date(d.get("end_date"))
        current = seg.matter != "education" and is_current(d)
        if iv := _interval(start, end, current, today):
            out[seg.segment_id] = iv
    return out


def build_profile(
    *,
    job_id: str,
    pipeline_version: str,
    source_sha256: str,
    split: SplitLLM,
    segments: list[Segment],
    extracted: list[ExtractedSegment],
    split_mentions: list[SkillMention],
    summaries: Summaries | None = None,
    summary_mentions: list[SkillMention] | None = None,
    resolutions: dict[str, Resolution] | None = None,
    ontology_revision: int | None = None,
    today: date | None = None,
    warnings: list[str] | None = None,
) -> CandidateProfile:
    today = today or date.today()
    segments = expand_segments(segments, extracted)
    by_id = {e.segment_id: e for e in extracted}
    seg_lines = {s.segment_id: (s.start_line, s.end_line) for s in segments}
    gate, review = gate_of(split)
    profile_warnings = list(warnings or [])
    if review:
        profile_warnings.append(f"Document check: {gate.document_type} ({gate.confidence:.2f}): {gate.reason}")

    experiences, education, projects, certifications, languages, activities = [], [], [], [], [], []
    lists: dict[str, list[str]] = defaultdict(list)
    failed: list[FailedSegment] = []
    segment_dates = segment_intervals(segments, extracted, today)
    work_intervals = [
        segment_dates[s.segment_id] for s in segments if s.matter == "experience" and s.segment_id in segment_dates
    ]

    for seg in segments:
        out = by_id.get(seg.segment_id)
        if out is None:
            failed.append(
                FailedSegment(
                    segment_id=seg.segment_id,
                    matter=seg.matter,
                    lines=seg_lines[seg.segment_id],
                    reason="extraction_failed",
                )
            )
            lists["other"].extend(l.split(": ", 1)[-1] for l in seg.numbered_text.split("\n"))
            continue
        d = with_split_range(out.data) if out.data else out.data
        if seg.matter == "experience" and d:
            start, _ = parse_date(d.get("start_date"))
            end, _ = parse_date(d.get("end_date"))
            current = is_current(d)
            experiences.append(
                Experience(**{**d, "start_date": start, "end_date": None if current else end, "is_current": current})
            )
        elif seg.matter == "projects" and d:
            start, _ = parse_date(d.get("start_date"))
            end, _ = parse_date(d.get("end_date"))
            projects.append(Project(**{**d, "start_date": start, "end_date": end}))
        elif seg.matter == "education" and d:
            start, _ = parse_date(d.get("start_date"))
            end, _ = parse_date(d.get("end_date"))
            education.append(Education(**{**d, "start_date": start, "end_date": end}))
        elif seg.matter in ("languages", "skills"):
            # A language named in both a languages section and a skills list is one language: the first wins.
            seen = {(l.code or l.language.casefold()) for l in languages}
            for item in d.get("languages", []):
                lang = SpokenLanguage(**item)
                if (lang.code or lang.language.casefold()) not in seen:
                    languages.append(lang)
                    seen.add(lang.code or lang.language.casefold())
        elif seg.matter == "certifications":
            certifications.extend(Certification(**c) for c in d.get("certifications", []))
        elif seg.matter in ACTIVITY_MATTERS and d:
            start, _ = parse_date(d.get("start_date"))
            end, _ = parse_date(d.get("end_date"))
            current = is_current(d)
            activities.append(
                Activity(**{**d, "start_date": start, "end_date": None if current else end, "is_current": current})
            )
        elif seg.matter in ("interests", "other"):
            lists[seg.matter].extend(d.get("items", []))

    experiences.sort(key=lambda e: e.start_date or "", reverse=True)
    months = _union_months(work_intervals)
    header = next((e.data for e in extracted if e.matter == "header" and e.data), {})
    header_headline = header.get("headline")
    header_text = "\n".join(strip_line_numbers(s.numbered_text) for s in segments if s.matter == "header")
    split_meta = metadata_of(
        split, None, header_headline, header_text or "\n".join(strip_line_numbers(s.numbered_text) for s in segments)
    )

    # Consistency, not judgement: a string the model gave as the headline, a job's title, or the name of a project or
    # activity is not also a skill ("Full-stack developer" from the header had been linked to an ESCO activity; a
    # course title, "Deep Learning Specialization", came back as a skill of that course).
    # Degrees and certificates too, compared without accents ("BACCALAURÉAT EN MATHÉMATIQUES" and "ELEVE INGENIEUR EN
    # INFORMATIQUE …" came back as skills, Tunisian run, 2026-10-15).
    def key(text: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKD", normalize_label(text)) if not unicodedata.combining(c))

    titles = {
        key(t)
        for t in [
            split_meta.headline,
            *(e.title for e in experiences),
            *(p.name for p in projects),
            *(a.name for a in activities),
            *(e.degree for e in education),
            *(c.name for c in certifications),
        ]
        if t
    }
    # Nor the candidate's own name or town: 21 of ~115 profiles had the student's name as a header "skill", which
    # was then embedded and linked to ESCO (Tunisian run, 2026-10-15). A mention made only of name words is dropped.
    contact = split_meta.contact
    own = [
        contact.full_name,
        header.get("first_name"),
        header.get("last_name"),
        contact.location.city if contact.location else None,
        contact.location.country if contact.location else None,
    ]
    own_words = {w for t in own if t for w in re.findall(r"\w+", key(t))}

    def personal(form: str) -> bool:
        words = re.findall(r"\w+", key(form))
        return bool(words) and all(w in own_words for w in words)

    mentions = [
        m
        for m in list(split_mentions) + [m for e in extracted for m in e.skill_mentions] + list(summary_mentions or [])
        if key(m.surface_form) not in titles and not personal(m.surface_form)
    ]
    # Nor a school, company or title that is only the candidate's town and country ("Sfax, Tunisia" as two degrees'
    # institution, Tunisian run, 2026-10-15): the line next to the name, copied into the wrong field.
    experiences = [
        e.model_copy(update={f: None for f in ("company", "title") if getattr(e, f) and personal(getattr(e, f))})
        for e in experiences
    ]
    education = [
        e.model_copy(update={"institution": None}) if e.institution and personal(e.institution) else e
        for e in education
    ]
    # The same degree, school and dates twice is one entry (a CV gave two identical entries, 2026-10-15).
    seen_degrees: set[tuple] = set()
    unique = []
    for e in education:
        k = (key(e.degree or ""), key(e.institution or ""), e.start_date, e.end_date)
        if k in seen_degrees and (e.degree or e.institution):
            continue
        seen_degrees.add(k)
        unique.append(e)
    education = unique
    # A technology from the skills list that an entry names but its extraction left out is a mention of that entry
    # (core/placement.py): it then counts that entry's dates.
    entry_texts = {
        seg.segment_id: (seg.matter, strip_line_numbers(seg.numbered_text))
        for seg in segments
        if seg.segment_id in by_id
    }
    mentions += stated_mentions(mentions, entry_texts, seg_lines)
    skills = aggregate_skills(mentions, segment_dates, today, resolutions)

    status, institution = academic_status(education, today)
    works = [
        *((" ".join(filter(None, (e.title, e.company))), e.start_date, e.end_date) for e in experiences),
        *((" ".join(filter(None, (p.name, p.role, p.description))), p.start_date, p.end_date) for p in projects),
    ]
    year = study_year(education, today, works) if status != "graduate" else None
    contact = split_meta.contact.model_copy(
        update={"first_name": header.get("first_name"), "last_name": header.get("last_name")}
    )
    return CandidateProfile(
        job_id=job_id,
        pipeline_version=pipeline_version,
        source_sha256=source_sha256,
        ontology_revision=ontology_revision,
        gate=gate,
        review_required=review,
        metadata=split_meta.model_copy(
            update={
                "total_years_estimate": round(months / 12, 1) if months else None,
                "contact": contact,
                "academic_status": status,
                "study_year": year,
                "institution": institution,
            }
        ),
        experiences=experiences,
        education=education,
        projects=projects,
        certifications=certifications,
        languages=languages,
        activities=activities,
        interests=lists["interests"],
        other=lists["other"],
        skills=skills,
        summaries=summaries or Summaries(),
        failed_segments=failed,
        warnings=profile_warnings,
        provenance={
            s.segment_id: {"lines": seg_lines[s.segment_id], "ranges": s.spans(), "matter": s.matter} for s in segments
        },
    )


def profile_digest(profile: CandidateProfile, kind: str) -> str:
    """Structured, name-free digest used as summarize input: never the raw CV (README §4, stage 5)."""
    lines: list[str] = []
    if profile.metadata.headline and kind != "activity":  # the activity summary is not about the career
        lines.append(f"Headline: {profile.metadata.headline}")
    if profile.metadata.total_years_estimate and kind != "activity":
        lines.append(f"Total professional experience: ~{profile.metadata.total_years_estimate} years")
    if kind in ("experience", "profile"):
        for e in profile.experiences:
            period = f"{e.start_date or '?'} – {'present' if e.is_current else (e.end_date or '?')}"
            lines.append(f"Role: {' at '.join(x for x in (e.title, e.company) if x) or 'role'} ({period})")
            lines.extend(f"  - {b}" for b in (e.achievements + e.responsibilities)[:6])
        for ed in profile.education:
            field = ed.field_of_study if ed.field_of_study and ed.field_of_study not in (ed.degree or "") else None
            lines.append(
                "Education: "
                + " ".join(x for x in (ed.degree, field, f"at {ed.institution}" if ed.institution else None) if x)
            )
    if kind in ("activity", "profile"):
        for p in profile.projects:
            lines.append("Project: " + ": ".join(x for x in (p.name, p.description) if x))
        for a in profile.activities:
            lines.append(f"{ACTIVITY_LABELS[a.kind]}: {activity_line(a)}")
    if kind == "profile":
        # The CV's own words ("React"), not ESCO labels ("implement front-end website design"), and few of them:
        # a long list gets copied into the summary.
        names = [(s.mentions[0].surface_form if s.mentions else s.name) for s in profile.skills[:8]]
        if names:
            lines.append("Main skills: " + ", ".join(names))
    return "\n".join(lines) or "(no information)"


ACTIVITY_LABELS = {
    "association": "Club or association",
    "volunteering": "Volunteering",
    "competition": "Competition",
    "award": "Award",
    "training": "Training",
    "publication": "Publication",
}


def activity_line(a: Activity) -> str:
    """'Vice-president, IEEE Student Branch Exemple (2023 – 2024): Organised 6 Git and Linux workshops …'"""
    who = ", ".join(x for x in (a.role, a.name, a.organization) if x) or "untitled"
    period = " – ".join(x for x in (a.start_date, "present" if a.is_current else a.end_date) if x)
    text = "; ".join(x for x in (a.description, *a.highlights[:3]) if x)
    return who + (f" ({period})" if period else "") + (f": {text}" if text else "")


def skill_phrase(skill: Skill) -> str:
    """'Python (4.5 years, current)': the CV's own word for the skill, with the facts computed from its dates."""
    name = skill.mentions[0].surface_form if skill.mentions else skill.name
    facts = []
    if skill.years_estimated:
        facts.append(f"{skill.years_estimated:g} year{'s' if skill.years_estimated != 1 else ''}")
    if skill.recency is not None and skill.recency >= 0.99:
        facts.append("current")
    return f"{name} ({', '.join(facts)})" if facts else name


def candidate_embed_texts(profile: CandidateProfile, summaries: Summaries, max_skills: int = 30) -> dict[str, str]:
    """The texts of the candidate-level vectors, built from the summaries and the skills (not from raw CV text):
    `candidate`, the default "find people like this / match this job" vector, and `skills`, for skill-led queries.
    Skills go strongest first, with their years and whether they are current, so two candidates who both list
    Python but used it for five years versus one course land in different places."""
    ranked = sorted(profile.skills, key=lambda s: (s.strength or 0, s.evidence_count), reverse=True)[:max_skills]
    skills = ", ".join(skill_phrase(s) for s in ranked)
    parts = [summaries.profile, summaries.experience, summaries.activity]
    if profile.metadata.headline:
        parts.insert(0, profile.metadata.headline)
    out = {}
    if skills:
        out["skills"] = f"Skills: {skills}"
    candidate = "\n".join(x for x in [*parts, out.get("skills", "")] if x)
    if candidate:
        out["candidate"] = candidate
    return out


# The model's degree level of the degree being studied, as the profile's academic status.
_STATUS_OF_LEVEL = {
    "engineering": "engineering_cycle",
    "bachelor": "licence",
    "master": "master",
    "doctorate": "doctorate",
}


def _end_month(e: Education) -> str:
    return e.end_date if e.end_date and len(e.end_date) >= 7 else (f"{e.end_date}-12" if e.end_date else "9999-12")


# Which degree comes after which, for an entry the CV gives no dates: one above every dated entry is being studied.
_RANK = {
    "secondary": 0,
    "vocational": 1,
    "associate": 1,
    "preparatory": 1,
    "bachelor": 2,
    "engineering": 3,
    "master": 3,
    "doctorate": 4,
}


def _ended(e: Education, education: list[Education], today: date) -> bool:
    """Whether an entry has ended: its end is past; or it has a start alone ("2022 –") past its degree's length, under a
    higher degree on the same CV (a prépa the CV leaves open before its engineering cycle)."""
    if _end_month(e) < f"{today.year:04d}-{today.month:02d}":
        return True
    first, length = _academic_year(e.start_date, end=False), _YEARS_OF_LEVEL.get(_level(e))
    this = today.year if today.month >= 8 else today.year - 1
    return (
        not e.end_date
        and first is not None
        and length is not None
        and first + length - 1 < this
        and _RANK.get(_level(e), -1) < max(_RANK.get(_level(o), -1) for o in education)
    )


def current_degree(education: list[Education], today: date) -> Education | None:
    """The degree being studied: the latest-started entry that hasn't ended (or "en cours"); else one written without
    dates whose level comes after every dated entry's ("Cycle ingénieur" under a prépa that ended), the highest when no
    entry has dates (most of the pool are students; the site's own status, the student's word, overrides it). An
    engineering cycle studied alongside a master (a double diploma) is the one taken, whichever started later: the
    filters (status, year, school) read only the engineering diploma (the user, 2026-11-06)."""
    ongoing = [e for e in education if (e.start_date or e.end_date) and not _ended(e, education, today)]
    if ongoing:
        engineering = [e for e in ongoing if _level(e) == "engineering"]
        return max(engineering or ongoing, key=lambda e: e.start_date or "")
    dated = [_RANK.get(_level(e), -1) for e in education if e.start_date or e.end_date]
    undated = [e for e in education if not (e.start_date or e.end_date) and _level(e) in _RANK]
    above = [e for e in undated if not dated or _RANK[_level(e)] > max(dated)]  # no dates at all: the highest
    # The highest; engineering over a master of the same rank.
    return max(above, key=lambda e: (_RANK[_level(e)], _level(e) == "engineering")) if above else None


def academic_status(education: list[Education], today: date) -> tuple[str | None, str | None]:
    """(status, institution) from the education entries: the degree still being studied (its end date is after
    today, or "en cours") gives the status; once every degree has ended, `graduate`. The degree levels are the
    model's; code only compares dates. The student confirms it on their profile."""
    if (current := current_degree(education, today)) is not None:
        return _STATUS_OF_LEVEL.get(current.degree_level or "", "other"), current.institution
    if education:
        latest = max(education, key=lambda e: e.end_date or e.start_date or "")
        return "graduate", latest.institution
    return None, None


_ORDINALS = {
    1: ("premiere", "première", "1ere", "1ère", "first"),
    2: ("deuxieme", "deuxième", "seconde", "second"),
    3: ("troisieme", "troisième", "third"),
    4: ("quatrieme", "quatrième", "fourth"),
    5: ("cinquieme", "cinquième", "fifth"),
}


# How many years a degree lasts in Tunisia, at most: a count past it is a date misread, not a year of study. The
# classes préparatoires (2 years) have no level of their own: the model gives them `associate` or `other`.
_YEARS_OF_LEVEL = {
    "engineering": 3,
    "bachelor": 3,
    "master": 2,
    "doctorate": 6,
    "associate": 2,
    "vocational": 3,
    "preparatory": 2,
}
# The usual path after the BAC, for a step the CV leaves out: an engineering cycle or a master comes after a prépa (2
# years) or a licence (3), the prépa being the norm before an engineering cycle and the licence before a master.
_YEARS_BEFORE = {"engineering": 2, "master": 3, "doctorate": 5}
_PREPA = re.compile(r"pr[ée]pa|pr[ée]paratoire|preparatory|(?-i:\b(?:MPSI|PCSI|MP|PC|PT|BG)\b)", re.I)
# A PFE ends a degree: a licence's, before an engineering cycle or a master. A PFA is an engineering cycle's 2nd year.
# Both in the second semester (the user, 2026-11-03): a year written alone ("PFE 2024") is the 2023/24 academic year.
_PFE = re.compile(
    r"(?-i:\bPFE\b)|projet\s+de\s+fin\s+d['’]?\s*[ée]tudes?|end[- ]of[- ]studies|graduation\s+project"
    r"|final[- ]year\s+project",
    re.I,
)
_PFA = re.compile(r"(?-i:\bPFA\b)|projet\s+de\s+fin\s+d['’]?\s*ann[ée]e|end[- ]of[- ]year\s+project", re.I)


def written_year(year: int | None, source: str) -> bool:
    """Whether an entry's lines write that year of study: "3ème année", "3e année", "3rd year", "troisième année",
    "3A", "3ING". The model reads it; code only checks it is there."""
    if not year:
        return False
    text = source.casefold()
    words = "|".join(re.escape(w) for w in _ORDINALS.get(year, ()))
    patterns = [
        rf"(?<!\d){year}\s*(?:e|è|ème|eme|er|ère|ere|re|st|nd|rd|th|°)?\.?\s*(?:année|annee|an\b|year)",
        rf"(?<![\w]){year}\s*(?:a|ing|ème|eme)(?![\w])",
        *([rf"(?<!\w)(?:{words})\s+(?:année|annee|year)"] if words else []),
    ]
    return any(re.search(p, text) for p in patterns)


def _level(e: Education) -> str:
    """An entry's level, a prépa told apart by its own words."""
    words = " ".join(filter(None, (e.degree, e.field_of_study, e.institution)))
    if e.degree_level not in ("engineering", "bachelor", "master", "doctorate", "secondary") and _PREPA.search(words):
        return "preparatory"
    return e.degree_level or ""


def _academic_year(d: str | None, *, end: bool) -> int | None:
    """The academic year (by the year it starts in) a YYYY or YYYY-MM date falls in: from August on, the year that
    begins. A start written as a year alone is its September; an end, its June (the last year studied)."""
    if not d or not re.match(r"^\d{4}(-\d{2})?$", d):
        return None
    month = int(d[5:7]) if len(d) >= 7 else (6 if end else 9)
    return int(d[:4]) if month >= 8 else int(d[:4]) - 1


def _years(e: Education, before: list[Education]) -> tuple[int | None, int | None]:
    """(first, last) academic years of an entry: its dates, else counted from its length, else from where the entries
    before it end, a step the CV leaves out between the BAC and it taken as the usual one."""
    length = _YEARS_OF_LEVEL.get(_level(e))
    first, last = _academic_year(e.start_date, end=False), _academic_year(e.end_date, end=True)
    if first is None and last is not None and length:
        first = last - length + 1
    if first is None:
        ends = [y for i, b in enumerate(before) if (y := _years(b, before[:i])[1]) is not None]
        if ends:
            after_bac = {_level(b) for b in before} & {"preparatory", "bachelor", "engineering", "master"}
            first = max(ends) + 1 + (0 if after_bac else _YEARS_BEFORE.get(_level(e), 0))
    if last is None and first is not None and length:
        last = first + length - 1
    return first, last


def study_year(
    education: list[Education], today: date, works: list[tuple[str, str | None, str | None]] = ()
) -> int | None:
    """The year of study of the degree still being studied (the latest-started one whose end is not past, as for the
    status): as the CV writes it, else counted (the user, 2026-11-03: "figure it out using any means necessary"):
    from its start, else back from its expected end, else from the end of the diploma before it, a step the CV leaves
    out taken as the usual one (prépa 2 years, licence 3, then engineering 3, master 2), else from a dated PFE or PFA
    among `works` (each internship's and project's text, start and end): a PFE this year is the degree's last year, a
    past one the licence's; a PFA is the engineering cycle's 2nd year, so one listed at all means the 2nd year at
    least. Counted once, at extraction (the user, 2026-11-03). A count well past the degree's length is an old CV:
    None. An academic year starts in August: a
    degree started 2024-09 (or 2025-02) is in its 3rd year in 2026/27."""
    current = current_degree(education, today)
    if current is None:
        return None
    if current.study_year:
        return current.study_year
    length = _YEARS_OF_LEVEL.get(_level(current), 5)
    this = today.year if today.month >= 8 else today.year - 1
    # The entries that ended before it, oldest first: where it started, when its own dates don't say.
    before = sorted(
        (
            e
            for e in education
            if e is not current
            and _ended(e, education, today)
            and (e.end_date or e.start_date or "") <= (current.start_date or current.end_date or "9999")
        ),
        key=lambda e: e.end_date or e.start_date or "",
    )
    counts = []
    if (start := _academic_year(current.start_date, end=False)) is not None:
        counts.append(this - start + 1)
    level = _level(current)
    if (last := _academic_year(current.end_date, end=True)) is not None and level in _YEARS_OF_LEVEL:
        counts.append(length - (last - this))
    least = 1
    for text, start, end in works:
        at = _academic_year(end or start, end=True)
        if level in ("engineering", "master") and _PFE.search(text) and at is not None:
            counts.append(length if at == this else this - at)  # this year: the last; before: the licence's
        if level == "engineering" and _PFA.search(text):
            least = 2
            if at is not None and at <= this:
                counts.append(2 + this - at)
    if (first := _years(current, before)[0]) is not None:  # last: a step left out is only the usual one
        counts.append(this - first + 1)
    if (n := next((n for n in counts if least <= n <= length), None)) is not None:
        return n
    # A best effort (the user, 2026-11-03): a year or two past the degree's length is a year repeated or taken off,
    # still its last year; further past is an old CV.
    return length if any(length < n <= length + 2 for n in counts) else None


def summary_names(profile: CandidateProfile, kind: str) -> list[str]:
    """The names a summary of this kind must write as the profile does: the employers, in the experience summary."""
    if kind != "experience":
        return []
    return list(dict.fromkeys(e.company for e in profile.experiences if e.company))


def review_view(profile: CandidateProfile) -> str:
    """The profile as the reviewer reads it: what the models extracted, and nothing it can't check against the CV
    lines. Values code computed from them (skill years, technology lists, the split of bullets between
    responsibilities and achievements) are left out: a 4B reviewer, not knowing how they are derived, reported them
    as invented (golden run, 2026-10-14)."""
    import json

    m = profile.metadata
    experiences = []
    for e in profile.experiences:
        # employment_type left out too: the reviewer flagged the model's "other" as wrong in most profiles
        # (Tunisian run, 2026-10-15), and nothing depends on it.
        entry = e.model_dump(
            exclude_none=True, exclude={"responsibilities", "achievements", "technologies", "employment_type"}
        )
        entry["bullets"] = e.responsibilities + e.achievements
        experiences.append(entry)
    view = {
        "headline": m.headline,
        "location": m.contact.location.model_dump(exclude_none=True) if m.contact.location else None,
        "experiences": experiences,
        "education": [e.model_dump(exclude_none=True) for e in profile.education],
        "projects": [p.model_dump(exclude_none=True, exclude={"technologies"}) for p in profile.projects],
        "activities": [a.model_dump(exclude_none=True) for a in profile.activities],
        "certifications": [c.model_dump(exclude_none=True) for c in profile.certifications],
        "languages": [l.model_dump(exclude_none=True) for l in profile.languages],
        "skills": sorted(
            {x.surface_form for s in profile.skills for x in s.mentions} or {s.name for s in profile.skills}
        ),
        "summaries": profile.summaries.model_dump(),
    }
    return json.dumps(view, ensure_ascii=False)
