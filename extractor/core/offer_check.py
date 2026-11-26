"""What code keeps of a model's reading of an offer: only what the document says (core/offers.py, and pyfac-retrieval
for a team's own posting). Apart from core/offers.py so pyfac-retrieval can use it without the pipeline."""

from __future__ import annotations

import re
import unicodedata

from core.evidence import find_evidence
from core.schemas.offers import OfferLLM


def _fold(text: str | None) -> str:
    text = unicodedata.normalize("NFKD", (text or "").casefold())
    return re.sub(r"\s+", " ", "".join(ch for ch in text if not unicodedata.combining(ch))).strip()


def verify_offer(offer: OfferLLM, source: str) -> tuple[OfferLLM, list[str]]:
    """The offer with only what the document says (quotes found, topics written in it), and what was dropped."""

    def found(quote: str) -> bool:
        return find_evidence(source, quote) is not None or _fold(quote) in _fold(source)

    dropped, requirements, seen, about = [], [], {}, []
    for r in offer.requirements:
        if r.kind in ("domain", "feature"):  # the model's own call: what the work is about, a topic
            about.append(r.skill if _fold(r.skill) in _fold(source) else r.quote)
            continue
        if not found(r.quote):
            dropped.append(f"requirement “{r.skill}”: “{r.quote}” is not in the document")
            continue
        key = _fold(r.skill)
        if key in seen:  # the same skill twice: must wins
            if r.level == "must":
                requirements[seen[key]] = r
            continue
        seen[key] = len(requirements)
        requirements.append(r)
    either = []
    for g in offer.either_or:
        if found(g.quote):
            either.append(g)
        else:
            dropped.append(f"either-or “{' / '.join(g.skills)}”: “{g.quote}” is not in the document")
    fields = [x for x in offer.fields_of_study if found(x.quote)]
    languages = [x for x in offer.languages if found(x.quote)]
    dropped += [f"field of study “{x.value}”: quote not found" for x in offer.fields_of_study if x not in fields]
    dropped += [f"language “{x.value}”: quote not found" for x in offer.languages if x not in languages]
    folded = _fold(source)
    written = [t for t in dict.fromkeys([*offer.topics, *about]) if _fold(t) and _fold(t) in folded]
    topics = written[:8]
    # Only what is lost: a domain or feature kept as a topic is the reading as meant, not a drop (2026-11-01: a PFE
    # book's offers showed "12 dropped" for features all kept).
    dropped += [
        f"topic “{t}”: " + ("past the 8 kept" if t in written else "not written in the document")
        for t in dict.fromkeys([*offer.topics, *about])
        if t not in topics
    ]
    return offer.model_copy(
        update={
            "requirements": requirements,
            "either_or": either,
            "fields_of_study": fields,
            "languages": languages,
            "topics": topics,
        }
    ), dropped
