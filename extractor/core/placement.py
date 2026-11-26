"""Where the technologies a CV only lists were used: advice for the student ("you list Docker, but no project shows
it"), never evidence of the skill.

Two layers, by what each can decide:
- code, at merge: a listed technology whose name is written in an entry the extraction left it out of is a real
  mention of that entry (`check.stated`), dated and counted like any other;
- the model, after linking (`place`): for the listed technologies no entry names, the entries whose own words
  suggest them, each with a quote the code finds in that entry. A placement adds no years, strength or recency.
"""

from __future__ import annotations

import re

from core.evidence import find_evidence, normalize_label, strip_line_numbers
from core.schemas.skills import Placement, Skill, SkillMention, SourceRef
from core.schemas.tasks import ENTRY_EMBED_MATTERS, PlaceEntry, PlaceInput, PlaceLLM, PlaceOutput

# A mention in one of these shows where the skill was used; one in a skills list, the header or the summary doesn't.
PLACED_MATTERS = ENTRY_EMBED_MATTERS
# What the model may place a skill in: the work the student describes.
OFFERED_MATTERS = ("experience", "projects")
ENTRY_TEXT_CHARS = 1500
MAX_QUOTE_WORDS = 15


def named_in(text: str, name: str) -> str | None:
    """The first place `text` writes the technology `name`, or None. A name that is a plain word ("Python", "Word",
    "Express", "C") counts only as the skills list writes it, so "express delivery" or "C'est" is not a mention; a
    name no prose spells ("MySQL", "PHP", "Node.js", "Power BI") counts in any case."""
    words = name.split()
    if not words:
        return None
    plain = name.isalpha() and not (name.isupper() and len(name) > 1) and not any(c.isupper() for c in name[1:])
    pattern = r"(?<![\w+#])" + r"\s+".join(re.escape(w) for w in words) + r"(?![\w+#'’])"
    for m in re.finditer(pattern, text, re.IGNORECASE):
        if not plain or m.group(0) == name:
            return m.group(0)
    return None


def _line_with(text: str, found: str) -> str:
    """The CV line that holds `found`: the quote a stated mention keeps."""
    line = next((l for l in text.split("\n") if found in l), found).strip()
    return line[:160]


def stated_mentions(
    mentions: list[SkillMention], entries: dict[str, tuple[str, str]], lines: dict[str, tuple[int, int]] | None = None
) -> list[SkillMention]:
    """For each technology no entry mentions, a mention of every entry (segment_id → (matter, text)) that names it
    anyway: the extraction of that entry missed it."""

    def anchored(m: SkillMention) -> bool:
        seg = m.source_ref.segment_id if m.source_ref else None
        return seg in entries and entries[seg][0] in PLACED_MATTERS

    shown = {normalize_label(m.surface_form) for m in mentions if anchored(m)}
    out: list[SkillMention] = []
    seen: set[str] = set()
    for m in mentions:
        key = normalize_label(m.surface_form)
        if m.kind != "technology" or not m.explicit or key in shown or key in seen:
            continue
        seen.add(key)
        for seg_id, (matter, text) in entries.items():
            if matter in PLACED_MATTERS and (found := named_in(text, m.surface_form)):
                out.append(
                    SkillMention(
                        surface_form=m.surface_form,
                        kind="technology",
                        evidence=_line_with(text, found),
                        explicit=True,
                        confidence=0.9,
                        source_stage="check.stated",
                        source_ref=SourceRef(segment_id=seg_id, lines=(lines or {}).get(seg_id)),
                    )
                )
    return out


def unplaced(skills: list[Skill], provenance: dict[str, dict]) -> list[Skill]:
    """The technologies the CV names but no entry shows: only in a skills list, the header or the summary."""

    def shown(s: Skill) -> bool:
        return any(
            m.source_ref and provenance.get(m.source_ref.segment_id or "", {}).get("matter") in PLACED_MATTERS
            for m in s.mentions
        )

    return [s for s in skills if s.kind == "technology" and s.explicit and not shown(s)]


def surface(skill: Skill) -> str:
    """The CV's own word for the skill (the one the student wrote, not the ontology's label)."""
    explicit = [m.surface_form for m in skill.mentions if m.explicit]
    return explicit[0] if explicit else skill.name


def entry_label(matter: str, data: dict | None, text: str) -> str:
    """The entry's own words for itself: a project's name, a job's title and company, else its first line."""
    d = data or {}
    if matter == "projects" and d.get("name"):
        label = d["name"]
    elif matter == "experience" and (d.get("title") or d.get("company")):
        label = " — ".join(x for x in (d.get("title"), d.get("company")) if x)
    else:
        label = next((l.strip() for l in text.split("\n") if l.strip()), "")
    return label[:100]


def place_entries(provenance: dict[str, dict], numbered_text: str, data: dict[str, dict]) -> list[PlaceEntry]:
    """The CV's jobs and projects, each over its own lines (`provenance` ranges), for the model to place skills in."""
    lines = {int(m.group(1)): l for l in numbered_text.split("\n") if (m := re.match(r"L(\d+):", l))}
    out = []
    for seg_id, p in provenance.items():
        if p.get("matter") not in OFFERED_MATTERS:
            continue
        ranges = p.get("ranges") or [p["lines"]]
        own = [lines[n] for a, b in ranges for n in range(a, b + 1) if n in lines]
        text = strip_line_numbers("\n".join(own)).strip()[:ENTRY_TEXT_CHARS]
        d = data.get(seg_id) or {}
        if text:
            out.append(
                PlaceEntry(
                    segment_id=seg_id,
                    matter=p["matter"],
                    label=entry_label(p["matter"], d, text),
                    text=text,
                    names=[
                        n
                        for n in (d.get("company"), d.get("title"), d.get("role"))
                        if p["matter"] == "experience" and n
                    ],
                )
            )
    return out


def place_input(
    profile_skills: list[Skill],
    provenance: dict[str, dict],
    numbered_text: str,
    data: dict[str, dict],
    alike: dict[str, list[str]] | None = None,
) -> PlaceInput | None:
    """The `place` task's input, or None when there is nothing to place (no listed-only technology, or no entry).
    `alike`: concept → the names of the skills that do the same job (orchestrator.ontology.alike_names)."""
    listed = unplaced(profile_skills, provenance)
    skills = list(dict.fromkeys(surface(s) for s in listed))
    entries = place_entries(provenance, numbered_text, data)
    names = {surface(s): sorted(set((alike or {}).get(s.concept_uri or "", []))) for s in listed}
    return (
        PlaceInput(skills=skills, entries=entries, alike={k: v for k, v in names.items() if v})
        if skills and entries
        else None
    )


def place_user_message(inp: PlaceInput) -> str:
    kinds = {"experience": "Job", "projects": "Project"}
    skills = "\n".join(f"{i}. {s}" for i, s in enumerate(inp.skills, 1))

    def entry(i: int, e: PlaceEntry) -> str:
        first, _, rest = e.text.partition("\n")
        body = rest if first.strip()[:100] == e.label else e.text  # a label taken from the first line: not twice
        return f"[{i}] {kinds[e.matter]}: {e.label}" + (f"\n{body}" if body.strip() else "")

    entries = "\n\n".join(entry(i, e) for i, e in enumerate(inp.entries, 1))
    return f"Technologies the CV lists:\n{skills}\n\nThe CV's jobs and projects:\n\n{entries}"


# Words that say where or when, not what was done: a quote made only of these and the CV's employers and job titles
# ("DSlab", "Stage d'été : TELNET") describes no work, though qwen3:4b gave such quotes (Tunisian run, 2026-10-28).
_NOT_WORK = {
    "stage",
    "stages",
    "stagiaire",
    "intern",
    "internship",
    "été",
    "ete",
    "summer",
    "pfe",
    "fin",
    "études",
    "etudes",
    "année",
    "annee",
    "projet",
    "projets",
    "project",
    "projects",
    "academic",
    "académique",
    "academique",
    "personal",
    "personnel",
    "freelance",
    "job",
    "chez",
    "at",
    "the",
    "of",
    "in",
    "and",
    "de",
    "du",
    "des",
    "la",
    "le",
    "les",
    "l",
    "d",
    "en",
    "et",
    "a",
    "à",
    "au",
    "an",
    "for",
    "pour",
}
# More placements than this on one entry in one answer, or this many with the same reasoning, is the model listing
# what the student knows, not reading the entry: twelve skills (SolidWorks, Illustrator, PHP…) on one image
# classification project, all "the entry describes a mobile app" (Tunisian run, 2026-10-28). A web project's usual
# stack (HTML, CSS, JavaScript, PHP, MySQL) stays under it.
MAX_PER_ENTRY = 6
SAME_REASON = 4


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.casefold()) if not w.isdigit()}


def check_placements(value: PlaceLLM, inp: PlaceInput) -> PlaceOutput:
    """Keeps a placement only if its skill and entry are in the lists, its quote is literally in that entry and
    describes work, and the entry names no skill that does the same job. Then drops every placement on an entry the
    model crowded. A quote that names the skill itself is `stated` (the CV does show it there), else `plausible`."""
    out: dict[str, list[Placement]] = {}
    dropped = 0
    guarded = {"names_only": 0, "alike_named": 0, "crowded": 0}
    names = set().union(*(_words(n) for e in inp.entries for n in e.names)) if inp.entries else set()
    for p in value.placements:
        if not 1 <= p.skill <= len(inp.skills):
            dropped += len(p.entries)
            continue
        skill = inp.skills[p.skill - 1]
        for i, n in enumerate(p.entries):
            quote = p.evidence[i] if i < len(p.evidence) else ""
            entry = inp.entries[n - 1] if 1 <= n <= len(inp.entries) else None
            span = find_evidence(entry.text, quote) if entry and quote.strip() else None
            if (
                span is None
                or len(quote.split()) > MAX_QUOTE_WORDS
                or any(x.segment_id == entry.segment_id for x in out.get(skill, []))
            ):
                dropped += 1
                continue
            if not _words(span.quote) - _NOT_WORK - names:
                guarded["names_only"] += 1
                continue
            if any(
                named_in(entry.text, a)
                for a in inp.alike.get(skill, [])
                if normalize_label(a) != normalize_label(skill)
            ):
                guarded["alike_named"] += 1
                continue
            out.setdefault(skill, []).append(
                Placement(
                    segment_id=entry.segment_id,
                    entry=entry.label,
                    evidence=span.quote,
                    reason=p.reasoning.strip(),
                    fit="stated" if named_in(span.quote, skill) else "plausible",
                )
            )
    on_entry: dict[str, list[str]] = {}
    for ps in out.values():
        for x in ps:
            on_entry.setdefault(x.segment_id, []).append(x.reason)
    crowded = {
        seg
        for seg, reasons in on_entry.items()
        if len(reasons) > MAX_PER_ENTRY or max(reasons.count(r) for r in reasons) >= SAME_REASON
    }
    for skill in list(out):
        kept = [x for x in out[skill] if x.segment_id not in crowded]
        guarded["crowded"] += len(out[skill]) - len(kept)
        if kept:
            out[skill] = kept
        else:
            del out[skill]
    return PlaceOutput(placements=out, dropped=dropped, guarded=guarded)


def apply_placements(skills: list[Skill], output: PlaceOutput) -> None:
    """The placements onto the profile's skills, by the CV's word for each."""
    for s in skills:
        s.placements = output.placements.get(surface(s), [])


def carry_placements(old: list[Skill], new: list[Skill]) -> None:
    """A relink rebuilds the skills from the same mentions: each keeps the placements its CV word had."""
    by_word = {normalize_label(surface(s)): s.placements for s in old if s.placements}
    for s in new:
        s.placements = by_word.get(normalize_label(surface(s)), [])
