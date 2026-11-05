"""Prompt assembly. Each segment type has its own extraction prompt (core/prompts/extract/<matter>.md); the shared
skill rules are appended to the prompts whose output carries skills. Bump PROMPT_VERSION whenever a prompt file
changes: it is part of `pipeline_version` (and so of every cached result)."""
from __future__ import annotations

from functools import cache
from pathlib import Path

PROMPT_VERSION = "2026.11.03.1"
_DIR = Path(__file__).parent

# Instructions, not field descriptions: worded as a field spec ("`text`: one summary of …") and placed in the user
# message, qwen3:4b returned the spec itself as the summary, in every profile (found 2026-10-13).
SUMMARY_RULES: dict[str, str] = {
    "experience": ("Write 3 to 6 sentences about the career: its trajectory, domains, seniority and scale of "
                   "responsibility. Name each employer exactly as the digest writes it. Do not list skills or "
                   "technologies one after another: the profile lists them."),
    "activity": (
        "Write 2 to 4 full sentences, in your own words, about activity outside employment: projects, open source, "
        "clubs and associations, volunteering, competitions, awards, training, publications: what was built, led or "
        "done and with what. Never copy a digest line: for "
        "\"Project: Atlas: route planner in Go with PostGIS\" write \"Built Atlas, a route planner written in Go on "
        "PostGIS.\" If the digest has none, write nothing (empty text)."
    ),
    "profile": "Write one headline-style summary of at most 60 words: who the candidate is and their strongest skills.",
}


@cache
def _read(name: str) -> str:
    text = (_DIR / f"{name}.md").read_text(encoding="utf-8").strip()
    if text.startswith("<!--"):           # provenance comment, not part of the prompt
        text = text.split("-->", 1)[1].strip()
    return text


def system_prompt(task: str, *, with_skills: bool = True, **fields: str) -> str:
    parts = [_read(task).format(**fields) if fields else _read(task)]
    if with_skills:
        parts.append(_read("skills_rules"))
    return "\n\n".join(parts)


def link_prompt() -> str:
    return _read("link_validation")


_NO_SKILLS = ("languages", "interests")


def extract_prompt(matter: str) -> str:
    """The segment type's own prompt, plus the skill rules when that type reports skills."""
    parts = [_read(f"extract/{matter}")]
    if matter not in _NO_SKILLS:
        parts.append(_read("skills_rules"))
    return "\n\n".join(parts)
