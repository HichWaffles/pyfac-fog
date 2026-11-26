"""Mechanical output checks on a finished CandidateProfile: literal comparisons only. They never change the profile.

Judgements (is this bullet a measured result, is this phrase a skill, is a job missing, is the summary faithful) are
the LLM reviewer's job (the `review` task, core/prompts/review.md): LLM over code for anything that needs
understanding. What stays here can be decided by comparing strings: a summary that repeats its own instructions or
copies its input, a value listed twice, a company that is not in the CV's experience lines, a skill from the skills
list named in a job's own lines but not listed for it. `issues()` runs in bench.golden and bench.run."""

from __future__ import annotations

from core import prompts
from core.evidence import find_evidence, normalize_label, strip_line_numbers
from core.handlers import copies_input, echoes_instructions
from core.schemas.tasks import ACTIVITY_MATTERS

_ENGLISH_LANGUAGES = {
    "arabic",
    "french",
    "english",
    "german",
    "spanish",
    "italian",
    "portuguese",
    "dutch",
    "turkish",
    "russian",
    "chinese",
    "japanese",
    "korean",
    "hindi",
    "urdu",
    "persian",
    "hebrew",
    "greek",
    "polish",
    "romanian",
    "swedish",
    "norwegian",
    "danish",
    "finnish",
    "czech",
    "hungarian",
    "ukrainian",
    "berber",
    "swahili",
    "malay",
    "indonesian",
    "vietnamese",
    "thai",
}


def _summary_brief(kind: str) -> str:
    return prompts.system_prompt("summarize", with_skills=False, brief=prompts.SUMMARY_RULES[kind])


def issues(profile: dict, numbered_text: str | None = None) -> list[str]:
    """Human-readable problems; an empty list means the profile passed every check."""
    found: list[str] = []
    meta = profile.get("metadata") or {}
    summaries = profile.get("summaries") or {}
    experiences = profile.get("experiences") or []

    # Summaries: present, not the brief, not a copy of the profile, naming each company as written.
    for kind in ("experience", "activity", "profile"):
        text = summaries.get(kind) or ""
        if text and echoes_instructions(text, _summary_brief(kind)):
            found.append(f"summary.{kind} repeats its instructions instead of summarising")
    if experiences and not summaries.get("experience"):
        found.append("summary.experience is empty although the CV has experiences")
    if (experiences or profile.get("education")) and not summaries.get("profile"):
        found.append("summary.profile is empty")
    if profile.get("projects") and not summaries.get("activity"):
        found.append("summary.activity is empty although the CV has projects")
    written = [b for e in experiences for b in (e.get("responsibilities") or []) + (e.get("achievements") or [])]
    written += [f"Project: {p.get('name')}: {p.get('description') or ''}" for p in profile.get("projects") or []]
    for kind, text in summaries.items():
        if text and copies_input(text, "\n".join(written)):
            found.append(f"summary.{kind} copies the profile instead of summarising")
    if summaries.get("experience"):
        for e in experiences:
            if e.get("company") and not find_evidence(summaries["experience"], e["company"]):
                found.append(f"summary.experience does not name {e['company']!r} as written")

    # Duplicates
    for e in experiences:
        both = set(e.get("responsibilities") or []) & set(e.get("achievements") or [])
        if both:
            found.append(
                f"experience at {e.get('company')!r}: {len(both)} bullet(s) in both responsibilities and achievements"
            )
    keys = [(e.get("company"), e.get("title"), e.get("start_date")) for e in experiences]
    if len(keys) != len(set(keys)):
        found.append("the same experience appears twice")
    names = [(lang.get("language") or "").casefold() for lang in profile.get("languages") or []]
    if len(names) != len(set(names)):
        found.append(f"the same language is listed twice ({names})")

    # Consistency between the model's own outputs: a headline or job title is not also a skill.
    titles = {normalize_label(t) for t in [meta.get("headline"), *(e.get("title") for e in experiences)] if t}
    for skill in profile.get("skills") or []:
        forms = {skill.get("name") or ""} | {m.get("surface_form") or "" for m in skill.get("mentions") or []}
        if any(f and normalize_label(f) in titles for f in forms):
            found.append(f"skill {skill.get('name')!r} is the headline or a job title")

    # Languages are named in English (from the ISO code the model picked).
    for lang in profile.get("languages") or []:
        if (lang.get("language") or "").casefold() not in _ENGLISH_LANGUAGES:
            found.append(f"language {lang.get('language')!r} is not an English name (the model gave no ISO code?)")

    if numbered_text:
        lines = numbered_text.split("\n")
        provenance = profile.get("provenance") or {}

        def text_of(prov: dict) -> str:
            return "\n".join(l for x, y in (prov.get("ranges") or [prov["lines"]]) for l in lines[x - 1 : y])

        # A company not in any experience line: a value the literal check should have rejected.
        exp_lines = {
            n
            for p in provenance.values()
            if p.get("matter") == "experience"
            for x, y in (p.get("ranges") or [p["lines"]])
            for n in range(x, y + 1)
        }
        exp_text = strip_line_numbers("\n".join(lines[n - 1] for n in sorted(exp_lines)))
        for e in experiences:
            if e.get("company") and not find_evidence(exp_text, e["company"]):
                found.append(f"experience company {e['company']!r} is not in the CV's experience lines")
        # A skill from the skills list named in a job's own lines but not listed by the model for that job: it then
        # gets no dates from that job.
        listed: dict[str, set[str]] = {}
        for s in profile.get("skills") or []:
            for m in s.get("mentions") or []:
                listed.setdefault((m.get("source_ref") or {}).get("segment_id"), set()).add(
                    normalize_label(m["surface_form"])
                )
        entries = {
            sid: p
            for sid, p in provenance.items()
            if p.get("matter") in ("experience", "projects", "education", *ACTIVITY_MATTERS)
        }
        for s in profile.get("skills") or []:
            for m in s.get("mentions") or []:
                if m.get("source_stage") != "extract.skills":
                    continue
                key = normalize_label(m["surface_form"])
                for sid, prov in entries.items():
                    if key not in listed.get(sid, set()) and find_evidence(
                        strip_line_numbers(text_of(prov)), m["surface_form"]
                    ):
                        found.append(
                            f"skill {m['surface_form']!r} is named in {sid} ({prov['matter']}) but not listed for it"
                        )
    return found
