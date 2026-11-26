"""Turns a split into line ranges, checks it, cuts the numbered text into segments, and batches small ones
(spec 01 §6.2–6.3). Pure and deterministic: run by the ingest node (self-check) and again by the orchestrator.

The model only reports where sections (and experience/education/project entries) START; every range ends just
before the next start. So every line belongs to exactly one section and coverage is complete by construction."""

from __future__ import annotations

from dataclasses import dataclass, field

from core.schemas.tasks import (
    BATCHABLE_MATTERS,
    NOT_EXTRACTED,
    SPLIT_ENTRY_MATTERS,
    LLMSection,
    Segment,
    SplitLabelsLLM,
    SplitLLM,
)

BATCH_MAX_LINES = 12
BATCH_MAX_PARTS = 4
# Entries the split marked are grouped into segments of up to this many lines, cut only at marked starts. The
# extraction model returns every entry of its lines with its own first_line, so the marks only bound the prompt:
# a CV whose 10 education lines carried 8 `education_start` marks came back as 8 one-line fragments when each mark
# opened a segment of its own (Tunisian run, 2026-10-15).
ENTRY_GROUP_MAX_LINES = 20


@dataclass
class Range:
    matter: str
    title: str
    start: int
    end: int
    entries: list[tuple[int, int]] = field(default_factory=list)
    continues: bool = False


@dataclass
class SplitCheck:
    ok: bool
    errors: list[str]
    ranges: list[Range]


def resolve(split: SplitLLM, line_count: int) -> SplitCheck:
    """Section starts → ranges. Lines before the first section are the header."""
    errors: list[str] = []
    by_start = {}
    for s in split.sections:
        if not 1 <= s.start_line <= line_count:
            errors.append(f"section {s.matter} starts at line {s.start_line}, outside 1-{line_count}")
            continue
        if s.start_line in by_start:
            errors.append(f"two sections start at line {s.start_line}")
            continue
        by_start[s.start_line] = s
    starts = sorted(by_start)
    if not starts:
        errors.append("no sections")
        return SplitCheck(False, errors, [])
    # A section is a whole block under one heading. One without a heading right after a section of the same matter,
    # and not marked `continues`, contradicts that: qwen3:4b once returned a section per line (2026-10-13), which
    # left each extraction call one line to invent a job from. Two headed sections in a row stay valid
    # ("Experience" then "Internships").
    for prev, cur in zip(starts, starts[1:]):
        p, c = by_start[prev], by_start[cur]
        if c.matter == p.matter and not c.title.strip() and not c.continues:
            errors.append(
                f"line {cur} starts a second `{c.matter}` section right after the one at line {prev}, without "
                f"a heading: a section is the whole block under one heading, so line {cur} belongs to the "
                f"section at line {prev} (a new job, degree or project there is an entry_start)"
            )
    ranges: list[Range] = []
    if starts[0] > 1:
        ranges.append(Range("header", "", 1, starts[0] - 1))
    for i, a in enumerate(starts):
        b = starts[i + 1] - 1 if i + 1 < len(starts) else line_count
        s = by_start[a]
        r = Range(s.matter, s.title, a, b, continues=s.continues)
        if s.matter in SPLIT_ENTRY_MATTERS:
            entry_starts = sorted({e for e in s.entry_starts if a <= e <= b})
            if len(entry_starts) != len(set(s.entry_starts)):
                errors.append(f"{s.matter} section at line {a} has entries outside it")
            for j, e in enumerate(entry_starts):
                r.entries.append((e, entry_starts[j + 1] - 1 if j + 1 < len(entry_starts) else b))
        ranges.append(r)
    return SplitCheck(not errors, errors, ranges)


def check_labels(labels: list, first: int, count: int) -> list[str]:
    """The model numbers each label: they must be lines first … first+count-1, in order."""
    wrong = [(i, item.n) for i, item in enumerate(labels, first) if item.n != i]
    return [f"label {k} carries line number {n}: give exactly one label per line, in order" for k, n in wrong[:3]]


def split_from_labels(head: SplitLabelsLLM, labels: list) -> SplitLLM:
    """Per-line labels → sections, mechanically: a run of lines with the same label is a section; `<x>_start`
    lines are its entry starts; `contact` is the header; a matter that comes back after something else (a page
    break, another section) is a continuation of it."""
    sections: list[LLMSection] = []
    seen: set[str] = set()
    previous = None
    for item in labels:
        base = "header" if item.t == "contact" else item.t.removesuffix("_start")
        if base != previous:
            sections.append(
                LLMSection(
                    matter=base, title="", start_line=item.n, continues=base in seen and base not in NOT_EXTRACTED
                )
            )
            seen.add(base)
            previous = base
        if item.t.endswith("_start"):
            sections[-1].entry_starts.append(item.n)
    fields = head.model_dump(exclude={"labels"})
    return SplitLLM(**fields, sections=sections, labels=[item.t for item in labels])


def check_split(split: SplitLLM, line_count: int) -> SplitCheck:
    return resolve(split, line_count)


def group_entries(entries: list[tuple[int, int]], max_lines: int = ENTRY_GROUP_MAX_LINES) -> list[tuple[int, int]]:
    """Consecutive entries joined while the group stays within max_lines; an entry longer than that stays alone."""
    groups: list[tuple[int, int]] = []
    for a, b in entries:
        if groups and b - groups[-1][0] + 1 <= max_lines:
            groups[-1] = (groups[-1][0], b)
        else:
            groups.append((a, b))
    return groups


def build_segments(split: SplitLLM, numbered_text: str) -> list[Segment]:
    """One segment per section, or per group of consecutive entries (up to ENTRY_GROUP_MAX_LINES) for marked entries
    (lines between the heading and the first entry stay with the first entry, so nothing is lost). A section the model marked `continues` is joined
    to the last segment of that matter: lines before its first entry (or all of them) extend that segment, and its
    entries become segments of their own. A segment can therefore span several places in the CV. `page_furniture`
    (running headers, page numbers), `personal` (age, nationality, marital status) and `references` (other people's
    details) are never extracted (NOT_EXTRACTED)."""
    lines = numbered_text.split("\n")
    parts: list[dict] = []
    last_of: dict[str, int] = {}
    for r in resolve(split, len(lines)).ranges:
        if r.matter in NOT_EXTRACTED:
            continue
        joined = last_of.get(r.matter) if r.continues else None
        entries = list(r.entries)
        # A one-line first entry on the section's own first line is its heading tagged `_start` (data_fr fixture,
        # 2026-10-14): it joins the next entry instead of costing an extraction call on its own. Were it a real
        # one-line entry, that call still returns it as an item of its own (`first_line`).
        if len(entries) > 1 and entries[0] == (r.start, r.start):
            entries[:2] = [(r.start, entries[1][1])]
        if joined is not None:
            lead_end = entries[0][0] - 1 if entries else r.end
            if lead_end >= r.start:
                parts[joined]["ranges"].append([r.start, lead_end])
        elif entries and entries[0][0] > r.start:
            entries[0] = (r.start, entries[0][1])
        entries = group_entries(entries)
        spans = entries if entries else ([] if joined is not None else [(r.start, r.end)])
        for a, b in spans:
            parts.append({"matter": r.matter, "title": r.title, "ranges": [[a, b]]})
            last_of[r.matter] = len(parts) - 1
    parts.sort(key=lambda p: p["ranges"][0][0])
    segments = []
    for i, part in enumerate(parts, 1):
        ranges = part["ranges"]
        text = "\n".join(line for a, b in ranges for line in lines[a - 1 : b])
        segments.append(
            Segment(
                segment_id=f"seg_{i}",
                matter=part["matter"],
                title=part["title"],
                start_line=ranges[0][0],
                end_line=max(b for _, b in ranges),
                numbered_text=text,
                ranges=ranges if len(ranges) > 1 else [],
            )
        )
    return segments


def batch_segments(segments: list[Segment]) -> list[list[Segment]]:
    """Groups small sections of batchable matters into one extract.batch task each (max BATCH_MAX_PARTS)."""
    groups: list[list[Segment]] = []
    small: list[Segment] = []
    for seg in segments:
        size = seg.numbered_text.count("\n") + 1
        if seg.matter in BATCHABLE_MATTERS and size < BATCH_MAX_LINES:
            small.append(seg)
            if len(small) == BATCH_MAX_PARTS:
                groups.append(small)
                small = []
        else:
            groups.append([seg])
    if small:
        groups.append(small)
    return groups
