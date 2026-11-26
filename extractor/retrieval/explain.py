"""What a student has of what a search asks for, and where their CV shows it: the recruiting site's "has 3 of 4 ·
missing Docker" and the lines under it ("Flutter: Delivery app, project, 2025").

Each skill asked is had (one of the student's skills is it, as retrieval/skills.py `has` counts it: by concept, one
of its names, or a narrower or implying skill: TensorFlow for machine learning, React for JavaScript, shown "as" it),
near (a skill under the same specific parent: computer vision when OCR is asked), related (not listed, but what the CV says is close to it in meaning: at least RELATED of the most a skill shown by
meaning is worth, retrieval/ranking.py `shown_credit`; software engineering projects when software development is
asked), or missing. The evidence for a skill had is the CV's own entries (jobs, projects, activities) that name it: in their
technologies, or as words of their text. A skill only a certificate of theirs attests is had `via` that certificate
(retrieval/certificates.py), with no evidence of its own. Nothing here is written by a model; every line is the CV's.
"""

from __future__ import annotations

from typing import Any

from core.evidence import normalize_label
from retrieval import skills as skill_links
from retrieval.ranking import SHOWN, fold, language_match, matchable, phrase_in

EVIDENCE_PER_SKILL = 3
RELATED = 0.5  # share of ranking.SHOWN from which a skill shown by meaning only is "related"


def _strongest(skills: list[dict], pick) -> dict | None:
    """The strongest of the profile's skills that `pick` keeps."""
    found = [s for s in skills if s.get("name") and pick(s)]
    return max(found, key=lambda s: (s.get("strength") or 0, s.get("evidence_count") or 0)) if found else None


def _entries(profile: dict) -> list[dict]:
    """Every job, project and activity, with what it names: (kind, index in its list, title, dates, technologies,
    text). The index is the student page's (its n-th job, project or activity)."""
    out = []
    for i, e in enumerate(profile.get("experiences") or []):
        out.append(
            {
                "kind": "job",
                "index": i,
                "title": " · ".join(x for x in (e.get("title"), e.get("company")) if x) or "Role",
                "start": e.get("start_date"),
                "end": e.get("end_date"),
                "current": bool(e.get("is_current")),
                "techs": e.get("technologies") or [],
                "text": " ".join((e.get("responsibilities") or []) + (e.get("achievements") or [])),
            }
        )
    for i, e in enumerate(profile.get("projects") or []):
        out.append(
            {
                "kind": "project",
                "index": i,
                "title": e.get("name") or "Project",
                "start": e.get("start_date"),
                "end": e.get("end_date"),
                "current": False,
                "techs": e.get("technologies") or [],
                "text": " ".join(x for x in (e.get("role"), e.get("description")) if x),
            }
        )
    for i, e in enumerate(profile.get("activities") or []):
        out.append(
            {
                "kind": "activity",
                "index": i,
                "title": e.get("name") or e.get("organization") or "Activity",
                "start": e.get("start_date"),
                "end": e.get("end_date"),
                "current": bool(e.get("is_current")),
                "techs": [],
                "text": " ".join(x for x in (e.get("role"), e.get("description")) if x),
            }
        )
    return out


def _recent(entry: dict) -> str:
    """Newest first: a current entry, then by its end (else start) date ("2025-03" and "2025" sort as text)."""
    return "9999" if entry["current"] else (entry["end"] or entry["start"] or "")


def evidence(profile: dict, wanted: Any, own: dict | None) -> list[dict]:
    """The entries of the CV that name `wanted` (a Linked): one of its technologies is it (by its names, or the
    student's own spellings of it, `own`'s name and aliases), or their text says one of those names as whole words.
    Newest first, at most EVIDENCE_PER_SKILL."""
    spellings = [own.get("name") or "", *(own.get("aliases") or [])] if own else []
    keys = {normalize_label(x) for x in spellings if x}
    words = [fold(x) for x in dict.fromkeys([*spellings, wanted.label]) if x and len(x) > 1]
    found = []
    for e in _entries(profile):
        named = any(skill_links.has([{"name": t}], wanted) or normalize_label(t) in keys for t in e["techs"])
        if named or any(phrase_in(w, fold(e["text"])) for w in words):
            found.append(e)
    found.sort(key=_recent, reverse=True)
    return [
        {k: e[k] for k in ("kind", "index", "title", "start", "end", "current")} for e in found[:EVIDENCE_PER_SKILL]
    ]


def skill_match(profile: dict, wanted: Any, level: str, meant: float = 0.0) -> dict:
    """One skill asked, for one student: had, near, related (`meant`: their credit for it by meaning) or missing; as
    which of their skills; and where the CV shows it."""
    skills = profile.get("skills") or []
    own = _strongest(skills, lambda s: skill_links.has([s], wanted))
    out: dict = {"skill": wanted.label, "level": level}
    attested = (
        None
        if own is not None
        else _strongest(profile.get("certified_skills") or [], lambda s: skill_links.has([s], wanted))
    )
    if attested is not None:  # only a certificate of theirs attests it: which one
        out.update(state="has", via=attested["certificate"])
        return out
    if own is not None:
        out.update(
            state="has",
            years=own.get("years_estimated"),
            last_used=own.get("last_used"),
            evidence=evidence(profile, wanted, own),
        )
        if fold(own["name"]) != fold(wanted.label):
            out["as"] = own["name"]  # TensorFlow, for machine learning
        return out
    close = _strongest(matchable(profile), lambda s: skill_links.near([s], wanted))
    if close is not None:
        out.update(state="near", **{"as": close["name"]})
        return out
    out["state"] = "related" if meant >= RELATED * SHOWN else "missing"
    return out


def matches(
    profile: dict,
    must: list,
    nice: list,
    meant: dict[str, float] | None = None,
    languages: list | None = None,
    certificates: list[dict] | None = None,
) -> dict:
    """Every skill asked, must-haves first, and how many of each kind the student has. `meant`: the student's credit
    by meaning for each skill, by label. `languages`: the spoken languages asked (intent.Spoken), each had at the level
    asked, below it, with no level stated, or missing (ranking.language_match), with the student's level.
    `certificates`: each certificate asked as the catalogue matched it for this student (retrieval/certificates.py
    Held.match, with its `level`): had, near or missing, as which of theirs."""
    meant = meant or {}
    rows = [skill_match(profile, w, "must", meant.get(w.label, 0.0)) for w in must] + [
        skill_match(profile, w, "nice", meant.get(w.label, 0.0)) for w in nice
    ]
    return {
        "skills": rows,
        "must": len(must),
        "must_had": sum(1 for r in rows if r["level"] == "must" and r["state"] == "has"),
        "nice": len(nice),
        "nice_had": sum(1 for r in rows if r["level"] == "nice" and r["state"] == "has"),
        "languages": [{k: v for k, v in language_match(profile, x).items() if k != "credit"} for x in languages or []],
        "certificates": [{k: v for k, v in c.items() if k != "credit"} for c in certificates or []],
    }
