"""How a search orders the students it keeps: shared by the recruiting site (retrieval/app.py) and the relevance
benchmark (bench/retrieval.py), so the benchmark measures the code that runs.

Before selecting, `settle` checks the reading against the students (code checks what the model read, the model
decides): a must-have nobody has is shown back to the model once ("nobody lists these as skills: is each one really a
skill?"), which moves a status, degree or kind of experience it took for a skill to its field; a must-have nobody has
after that is searched as a topic instead (and kept as a nice-to-have, for the skills near it), and the search log
says so ("nobody lists X"), rather than finding nobody.

Both orders start from the same selection (`select`): the reading's statuses, schools and locations filter, and its
names must all be found (exactly; only when nobody matches exactly, as near spellings: "Trigi" finds Trigui). Skills
never filter: must-haves order the students, and the rest still follow. A student has a skill only when it is in
their skills list, by ESCO concept or one of the concept's
names (`has_skill`); the extractor fills that list from the skills section and from the tools named in jobs and
projects. A word in a job title, degree, company or school name is not having the skill (the user's rule, 2026-10-21):
it only counts towards the text channels below, like any other word.

Skills are weighed (the user's rule, 2026-10-21): each skill asked counts importance × specificity × match.
- importance: MUST (2) for a must-have, NICE (1) for a nice-to-have, × STRESS (1.5) when the search or offer stresses
  it ("solid Python", "essential": the model's reading, `stressed`);
- specificity: IDF over the students being ranked, ln((N + 1) / (n + 1)) + 1, n of the N having it: a skill everyone
  has (Python) says little, a rare one (OCR) much;
- match: having it, 0.5 + 0.5 × the CV's strength of that skill (how often it is evidenced, for how long, how recently:
  core/merge.py); else the best of a skill near it (NEAR_CREDIT) and what the CV shows of it by meaning (`shown`,
  at most SHOWN); else 0.
Shown by meaning (2026-10-26, the user's "developer" search, where nearly everyone was missing what their CV was all
about): the skill's name, embedded with SKILL_INSTRUCTION, against each of the student's entry vectors (jobs,
projects, summaries, skills). The cosine's scale differs from one skill to the next (Docker's unrelated students sit
near 0.38, Angular's near 0.51), so it is read against the students being ranked: nothing at or under the
SHOWN_FROM-th percentile of their closeness, SHOWN for the closest, linear between. Asked for software development,
a student whose projects and summary are about software engineering gets most of the credit without listing it.
The must-haves' weighted sum is importance × specificity × (1 for having it, else that partial credit): a student
with the rare must-have and without the common one still ranks before one with only the common one. It is the
strongest fused channel (MUST_WEIGHT votes), not a sort key before them: first, it let one listed word outrank a
profile entirely about what was asked (2026-10-26). The CV's strength counts in the skills channel only: ordering by
it first lost relevance on the benchmark (nDCG@10 0.68 → 0.64; bench/results/retrieval-relevance.md). The count of
must-haves had is kept for the log (`with_all`) and for "relaxed" (nobody has them all).

- `lexicographic`: must-haves, then nice-to-haves, then topics found, then names' score, then closeness of the whole
  profile to the query. One criterion settles almost everything, so a student who lists a skill once ranks with one
  whose whole profile is about it.
- `fused`: weighted Reciprocal Rank Fusion (k = 60) of independent channels, each ranking the students on its own:
  the must-haves' weighted sum (MUST_WEIGHT votes), skills (every skill asked, weighed as above, a skill near one
  asked included: computer vision when OCR is asked, retrieval/skills.py), topics, names, BM25 over the profile's
  text, the whole profile's vector (`candidate`) against the query's, the best of the profile's entry vectors (each
  job, project, degree, activity, summary and skill, embedded by the pipeline) against the query's, and the roles
  asked ("developer", "data scientist": the search's reading) against the same entries, and the spoken languages
  asked ("English C1": `language_match`, as many votes as the must-haves when one is required; a level under the one
  asked, or none stated, earns part of the credit), and the certificates asked ("AWS certified", "CCNA":
  retrieval/certificates.py, as many votes as the must-haves when one is required; a certificate near the one asked
  earns half). A skill a student's certificate attests counts as having it in the skill channels, at the
  certificate's kind's strength, and as CERTIFIED of a must-have. RRF needs no score scaling:
  only each channel's order, students with the same score sharing a rank. A channel with nothing to say (no skills
  asked, no vector yet) is left out.
"""

from __future__ import annotations

import difflib
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Awaitable, Callable, Hashable, Iterable
from typing import Any

import numpy as np

RRF_K = 60
NEAR_CREDIT = 0.5  # a skill near one asked (its parent, a sibling)
CERTIFIED = 0.75  # how much of a must-have a skill only a certificate attests counts (the CV's own: 1)
SHOWN = 0.75  # the most a skill shown by meaning only (never listed) is worth
SHOWN_FROM = 75  # percentile of the students' closeness to a skill under which meaning gives nothing
MUST, NICE = 2.0, 1.0  # importance of a must-have and a nice-to-have
STRESS = 1.5  # × for a skill the search or offer stresses
MUST_WEIGHT = 3.0  # channels the must-haves' (a search's words, without a reading) count as in the fusion

# Spoken languages (the user's rule, 2026-10-28: they rank, never filter). A CV's level in words counts as the CEFR
# level it stands for, for the comparison only: the extractor's `fluent` covers C1 and C2, `basic` A1 and A2.
LEVELS = ("A1", "A2", "B1", "B2", "C1", "C2")
PROFICIENCY_LEVEL = {"native": "C2", "fluent": "C1", "professional": "B2", "conversational": "B1", "basic": "A2"}
BELOW_STEP = 0.25  # credit lost per level under the one asked
BELOW_FLOOR = 0.1  # the least a language listed under the level asked is worth
UNSTATED = 0.4  # a language listed with no level, when a level is asked

# Qwen3-Embedding reads a query with its task (its model card): a skill alone, without one, separated the students
# who list it from the others less well (mean AUC 0.73 → 0.77 over 20 skills, 91 students, 2026-10-26).
SKILL_INSTRUCTION = "Instruct: Given a skill a recruiter asks for, retrieve parts of a CV showing that skill\nQuery: "
ROLE_INSTRUCTION = "Instruct: Given a role a recruiter hires for, retrieve parts of a CV of someone fit for it\nQuery: "

# Words that say nothing about who is wanted, in English and French (folded). BM25's idf would push them down anyway;
# leaving them out keeps "students" from matching every profile's summary.
STOP = frozenset(
    """
a an and are as at be by for from has have in is it of on or our the their they this to we who with will want
looking look need needs seeking students student profiles profile people candidates candidate someone good strong
motivated experience experienced years year team junior senior intern interns internship internships pfe
le la les un une des du de d l et ou en au aux pour par sur avec dans qui que nous vous etudiant etudiants etudiante
etudiantes profil profils stage stages cherche cherchons recherche bon bonne bons experience equipe
""".split()
)


def fold(text: str | None) -> str:
    """Lowercase, without accents: "Hédi" and "HEDI" are the same here."""
    if not text:
        return ""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(ch))


def phrase_in(phrase: str, text: str) -> bool:
    """`phrase` (folded) in `text` (folded) as whole words, all of it in that one text."""
    return bool(phrase) and re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text) is not None


def search_words(q: str) -> list[str]:
    return [w for w in re.split(r"[\s,;]+", fold(q)) if w][:12]


_TOKEN = re.compile(r"[a-z0-9][a-z0-9+#]*(?:\.[a-z0-9]+)*")


def tokens(text: str) -> list[str]:
    """BM25's terms of a folded text: words, keeping what tells C, C++, C# and node.js apart; no stop words."""
    return [t for t in _TOKEN.findall(text) if t not in STOP]


def profile_fields(profile: dict) -> list[tuple[int, str]]:
    """(weight, folded text) of what a profile says about the student's work and studies (not who they are): what
    BM25 indexes, a field counting `weight` times (skills and headline most, bullets least)."""
    p, meta = profile, profile.get("metadata") or {}
    skills = p.get("skills") or []
    out = [
        (4, fold(meta.get("headline"))),
        (5, fold(" ".join(s.get("name", "") + " " + " ".join(s.get("aliases") or []) for s in skills))),
    ]
    for e in p.get("experiences") or []:
        out.append((3, fold(f"{e.get('title') or ''} {e.get('company') or ''}")))
        out.append((2, fold(" ".join(e.get("technologies") or []))))
        out.append((1, fold(" ".join((e.get("responsibilities") or []) + (e.get("achievements") or [])))))
    for e in p.get("education") or []:
        out.append((3, fold(f"{e.get('degree') or ''} {e.get('field_of_study') or ''} {e.get('institution') or ''}")))
    for e in p.get("projects") or []:
        out.append((2, fold(f"{e.get('name') or ''} {' '.join(e.get('technologies') or [])}")))
        out.append((1, fold(e.get("description"))))
    for e in (p.get("certifications") or []) + (p.get("activities") or []):
        out.append(
            (2, fold(f"{e.get('name') or ''} {e.get('issuer') or e.get('organization') or ''} {e.get('role') or ''}"))
        )
    out.append((1, fold(" ".join(filter(None, [meta.get("summary"), *(p.get("summaries") or {}).values()])))))
    return [(w, t) for w, t in out if t.strip()]


class BM25:
    """Okapi BM25 over weighted fields (a term in a field of weight w counts w times, as BM25F simplified), with the
    corpus' own statistics: a term most profiles have (Python, here) weighs little, a rare one (Kotlin) much."""

    def __init__(self, docs: dict[Hashable, list[tuple[int, str]]], k1: float = 1.2, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.tf: dict[Hashable, Counter] = {}
        for key, fields in docs.items():
            counts: Counter = Counter()
            for weight, text in fields:
                for t in tokens(text):
                    counts[t] += weight
            self.tf[key] = counts
        self.length = {k: sum(c.values()) for k, c in self.tf.items()}
        self.avg = (sum(self.length.values()) / len(self.length)) if self.length else 1.0
        df: Counter = Counter()
        for c in self.tf.values():
            df.update(c.keys())
        n = len(self.tf)
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def scores(self, terms: Iterable[str], keys: Iterable[Hashable] | None = None) -> dict[Hashable, float]:
        """Each document's score for the terms (repeated terms count once); 0 for documents with none of them."""
        wanted = [t for t in dict.fromkeys(terms) if t in self.idf]
        out = {}
        for key in self.tf if keys is None else keys:
            counts = self.tf.get(key)
            if counts is None:
                continue
            norm = self.k1 * (1 - self.b + self.b * self.length[key] / (self.avg or 1.0))
            out[key] = sum(self.idf[t] * counts[t] * (self.k1 + 1) / (counts[t] + norm) for t in wanted if t in counts)
        return out


def unit_rows(vectors: list[np.ndarray]) -> np.ndarray:
    """The vectors as unit-length rows of one matrix (none: an empty 0 × 0 matrix)."""
    if not vectors:
        return np.zeros((0, 0), dtype=np.float32)
    m = np.stack([np.asarray(v, dtype=np.float32) for v in vectors])
    return m / (np.linalg.norm(m, axis=1, keepdims=True) + 1e-12)


def best_entry(
    entries: dict[Hashable, np.ndarray], query: np.ndarray, keys: Iterable[Hashable]
) -> dict[Hashable, float]:
    """Each student's best cosine between the query and one of their entries (rows of unit vectors)."""
    q = np.asarray(query, dtype=np.float32)
    q = q / (np.linalg.norm(q) or 1.0)
    out = {}
    for key in keys:
        m = entries.get(key)
        if m is not None and m.size and m.shape[1] == q.shape[0]:
            out[key] = float((m @ q).max())
    return out


def rrf(channels: list[list[Hashable]], k: int = RRF_K) -> dict[Hashable, float]:
    """Reciprocal Rank Fusion: Σ over channels of 1 / (k + rank), rank from 1."""
    out: dict[Hashable, float] = {}
    for order in channels:
        for rank, key in enumerate(order, 1):
            out[key] = out.get(key, 0.0) + 1.0 / (k + rank)
    return out


def ranked_by(scores: dict[Hashable, float], keys: list[Hashable]) -> list[Hashable]:
    """`keys` with a positive score, best first (ties: the order of `keys`)."""
    position = {k: i for i, k in enumerate(keys)}
    return sorted((k for k in keys if scores.get(k, 0.0) > 0), key=lambda k: (-scores[k], position[k]))


def matchable(profile: dict) -> list[dict]:
    """The skills a search matches a profile by: the CV's own, then those its certificates attest (`certified_skills`,
    retrieval/certificates.py), which are never listed among its own."""
    return (profile.get("skills") or []) + (profile.get("certified_skills") or [])


def has_skill(student: Any, wanted: Any, links: Any) -> bool:
    """The skill is in the student's skills list, by concept, one of its names or a narrower or implying skill, or a
    certificate of theirs attests it (module docstring)."""
    return links.has(matchable(student.profile), wanted)


def match(student: Any, wanted: Any, links: Any, shown: float = 0.0) -> tuple[float, float]:
    """(credit, had): having the skill, 0.5 + 0.5 × the CV's strength of it, had 1; only through a certificate,
    0.5 + 0.5 × the strength of its kind (retrieval/certificates.py STRENGTH), had CERTIFIED; else the best of one near
    it (NEAR_CREDIT) and `shown`, what the CV shows of it by meaning (`shown_credit`), had 0."""
    skills = student.profile.get("skills") or []
    strength = links.strength(skills, wanted)
    if strength is not None:
        return 0.5 + 0.5 * strength, 1.0
    attested = links.strength(student.profile.get("certified_skills") or [], wanted)
    if attested is not None:
        return 0.5 + 0.5 * attested, CERTIFIED
    return max(NEAR_CREDIT if links.near(matchable(student.profile), wanted) else 0.0, shown), 0.0


def credit(student: Any, wanted: Any, links: Any, shown: float = 0.0) -> float:
    return match(student, wanted, links, shown)[0]


def shown_credit(closeness: dict[Hashable, float]) -> dict[Hashable, float]:
    """Each student's credit for a skill by meaning (module docstring), from their closeness to it (`best_entry` of
    the skill's vector): 0 up to the SHOWN_FROM-th percentile of everyone's, SHOWN for the closest, linear between."""
    if not closeness:
        return {}
    values = np.fromiter(closeness.values(), dtype=np.float64)
    low, high = float(np.percentile(values, SHOWN_FROM)), float(values.max())
    if high <= low:
        return {k: 0.0 for k in closeness}
    return {k: SHOWN * min(max((c - low) / (high - low), 0.0), 1.0) for k, c in closeness.items()}


def specificity(having: int, n: int) -> float:
    """IDF: ln((n + 1) / (having + 1)) + 1, from 1 (everyone has it) up (nobody does)."""
    return math.log((n + 1) / (having + 1)) + 1.0


def near_name(student: Any, words: list[str]) -> bool:
    """Every word of the names asked is one of the student's name words, or close to one (a typo or a
    transliteration: "Trigi", "Mohammed"): difflib's ratio ≥ 0.85 on folded words of 4 letters or more. Short words and
    words with a digit must match exactly ("Amine" is not "Amina", "student3" not "student4")."""
    mine = [w for w in search_words(student.name) if len(w) > 1]

    def close(word: str, m: str) -> bool:
        if word == m:
            return True
        if len(word) < 4 or any(ch.isdigit() for ch in word + m):
            return False
        return difflib.SequenceMatcher(None, word, m).ratio() >= 0.85

    return bool(mine) and all(any(close(word, m) for m in mine) for word in words)


def select(
    found: list[Any], intent: Any, must: list, nice: list, links: Any, shown: list[dict] | None = None
) -> tuple[list[tuple], bool, dict]:
    """The students a reading keeps, as rows (must-haves' weighted sum, nice-to-haves had, topics found, names'
    score, position, student, skill score, must-haves had). Statuses, schools, locations and names filter; skills never
    do: every other student is kept, and must-haves only order them. `shown`: per skill asked (must-haves, then
    nice-to-haves), each student's credit by meaning (`shown_credit`, by job_id); None, no credit by meaning. Relaxed
    when nobody has every must-have. Notes: {"near_names": True} when nobody matched the names exactly and near
    spellings were used."""
    found = [
        s
        for s in found
        if (not intent.statuses or s.status in intent.statuses) and (not intent.schools or s.school in intent.schools)
    ]
    if intent.locations:
        places = [fold(x) for x in intent.locations]
        found = [s for s in found if any(phrase_in(p, s.places()) for p in places)]
    name_keys = [w for x in intent.names for w in search_words(x)]
    topics = [fold(t) for t in intent.topics]
    notes: dict = {}
    named_of = {id(s): (s.match(name_keys) if name_keys else 0) for s in found}
    if name_keys and all(v is None for v in named_of.values()):
        # Nobody by that exact name: near spellings, each scoring as a name match would at its weakest.
        named_of = {id(s): (1 if near_name(s, name_keys) else None) for s in found}
        notes["near_names"] = any(v is not None for v in named_of.values())
    # Each skill asked: its weight (importance × specificity among these students) and each student's match.
    stressed = {fold(x) for x in getattr(intent, "stressed", None) or []}
    asked = [(w, True) for w in must] + [(w, False) for w in nice]
    by_meaning = shown or [{} for _ in asked]
    matches = [
        [match(s, w, links, meant.get(s.job_id, 0.0)) for s in found] for (w, _), meant in zip(asked, by_meaning)
    ]
    weights = [
        (MUST if required else NICE)
        * (STRESS if fold(w.label) in stressed else 1.0)
        * specificity(sum(1 for _, had in m if had), len(found))
        for (w, required), m in zip(asked, matches)
    ]
    rows = []
    for i, s in enumerate(found):
        named = named_of[id(s)]
        if named is None:
            continue
        texts = [text for _, text in s.search_fields()]
        mine = [(m[i], wt, required) for m, wt, (_, required) in zip(matches, weights, asked)]
        # Having a must-have counts in full (through a certificate only, CERTIFIED of it); near it or shown by
        # meaning, its partial credit.
        rows.append(
            (
                round(sum(wt * (max(had, c) if had else c) for (c, had), wt, required in mine if required), 6),
                sum(1 for (_, had), _, required in mine if had and not required),
                sum(1 for t in topics if any(phrase_in(t, text) for text in texts)),
                named,
                i,
                s,
                sum(wt * c for (c, _), wt, _ in mine),
                sum(1 for (_, had), _, required in mine if had and required),
            )
        )
    # Must-haves rank, they don't filter (the user's rule, 2026-10-20): every student stays, the must-haves' weighted
    # sum their strongest channel (2026-10-26). Relaxed: nobody has them all.
    relaxed = bool(must) and not any(row[7] == len(must) for row in rows)
    return rows, relaxed, notes


async def settle(
    intent: Any,
    students: list[Any],
    link: Callable[[list[str]], Awaitable[list]],
    links: Any,
    recheck: Callable[[list[str]], Awaitable[Any]] | None,
) -> tuple[Any, list[str]]:
    """The reading checked against the students (module docstring): (the reading to search with, the must-haves
    nobody has that are searched as topics instead). `recheck(labels)` asks the model once more about them, or is
    None (no model: they become topics straight away)."""
    if not intent.must_have or not students:
        return intent, []

    async def nobody(reading) -> list[str]:
        wanted = await link(reading.must_have)
        return [w.label for w in wanted if not any(has_skill(s, w, links) for s in students)]

    unmatched = await nobody(intent)
    if not unmatched:
        return intent, []
    if recheck is not None:
        again = await recheck(unmatched)
        if again is not None and not again.empty():
            intent = again
            unmatched = await nobody(intent)
            if not unmatched:
                return intent, []
    gone = {fold(x) for x in unmatched}
    topics = list(dict.fromkeys([*intent.topics, *unmatched]))[:6]
    # Also kept as nice-to-haves: nobody has them, so no count changes, but the skills channel still ranks the
    # students with a skill near them (computer vision when nobody lists OCR, retrieval/skills.py) first.
    nice = list(dict.fromkeys([*intent.nice_to_have, *unmatched]))[:8]
    return intent.model_copy(
        update={
            "must_have": [x for x in intent.must_have if fold(x) not in gone],
            "nice_to_have": nice,
            "topics": topics,
        }
    ), unmatched


def level_of(cefr: str | None, proficiency: str | None) -> int | None:
    """A level's place on the CEFR scale (A1 = 0, C2 = 5): a CEFR level as given, else the one a level in words stands
    for; None when neither is known."""
    level = cefr or PROFICIENCY_LEVEL.get(proficiency or "")
    return LEVELS.index(level) if level in LEVELS else None


def language_match(profile: dict, ask: Any) -> dict:
    """A spoken language asked (intent.Spoken), for one student: has it at the level asked or over (or listed, when no
    level is asked), below it, listed with no level (unstated), or missing; their level as the CV gives it (`as`); and
    its credit, from 1 down. The CV's language is the one asked by its ISO code, else by name."""
    key = fold(ask.language)
    own = [
        lang
        for lang in profile.get("languages") or []
        if (ask.code and lang.get("code") == ask.code) or fold(lang.get("language")) == key
    ]
    out: dict = {"language": ask.language, "label": ask.label, "level": "must" if ask.required else "nice"}
    if not own:
        return {**out, "state": "missing", "credit": 0.0}
    best = max(own, key=lambda lang: -1 if (n := level_of(lang.get("cefr"), lang.get("proficiency"))) is None else n)
    theirs = level_of(best.get("cefr"), best.get("proficiency"))
    out["as"] = best.get("cefr") or best.get("proficiency")
    wanted = level_of(ask.cefr, ask.proficiency)
    if wanted is None or (theirs is not None and theirs >= wanted):
        return {**out, "state": "has", "credit": 1.0}
    if theirs is None:
        return {**out, "state": "unstated", "credit": UNSTATED}
    return {**out, "state": "below", "credit": max(BELOW_FLOOR, 1.0 - BELOW_STEP * (wanted - theirs))}


def certificate_scores(students: list[Any], asks: list[tuple[Any, Any]], catalogue: Any) -> tuple[float, dict] | None:
    """The certificates' fused channel: (its weight, each student's sum of importance × credit over the certificates
    asked, `asks` being (intent.Certified, certificates.Asked) pairs). As many votes as the must-haves when one is
    required; None when none is asked."""
    if not asks:
        return None
    weight = MUST_WEIGHT if any(c.required for c, _ in asks) else 1.0
    return weight, {
        s.job_id: sum((MUST if c.required else NICE) * catalogue.match(s.profile, a)["credit"] for c, a in asks)
        for s in students
    }


def language_scores(students: list[Any], asks: list) -> tuple[float, dict] | None:
    """The spoken languages' fused channel: (its weight, each student's sum of importance × credit over the languages
    asked). As many votes as the must-haves when one is required; None when none is asked."""
    if not asks:
        return None
    weight = MUST_WEIGHT if any(a.required for a in asks) else 1.0
    return weight, {
        s.job_id: sum((MUST if a.required else NICE) * language_match(s.profile, a)["credit"] for a in asks)
        for s in students
    }


def lexicographic(rows: list[tuple], relevance: dict) -> list[Any]:
    """Must-haves, nice-to-haves, topics, names' score, the whole profile's closeness to the query, position."""
    ordered = sorted(rows, key=lambda t: (-t[0], -t[1], -t[2], -t[3], -relevance.get(t[5].job_id, 0.0), t[4]))
    return [row[5] for row in ordered]


def query_terms(text: str, intent: Any | None, skill_keys: Callable[[], Iterable[str]] = lambda: ()) -> list[str]:
    """BM25's terms for a search: the words typed, the skills and topics the model read (their usual names, which
    may not be the words typed: "k8s" → "Kubernetes"), and the other names of the skills' concepts."""
    parts = [fold(text)]
    if intent is not None:
        parts += [
            fold(x)
            for x in (*intent.must_have, *intent.nice_to_have, *intent.topics, *(getattr(intent, "roles", None) or []))
        ]
    parts += [fold(k) for k in skill_keys()]
    return [t for part in parts for t in tokens(part)]


def shared_ranks(scores: dict[Hashable, float], keys: list[Hashable]) -> dict[Hashable, int]:
    """Each key with a positive score, its rank from 1, best first; the same score, the same rank (1, 2, 2, 4)."""
    out: dict[Hashable, int] = {}
    last, rank = None, 0
    for i, k in enumerate(ranked_by(scores, keys), 1):
        if scores[k] != last:
            last, rank = scores[k], i
        out[k] = rank
    return out


def weighted_rrf(
    channels: list[tuple[str, float, dict]], keys: list[Hashable], explain: dict | None = None
) -> dict[Hashable, float]:
    """Σ over (name, weight, scores) channels of weight / (k + rank), ranks shared by equal scores (`shared_ranks`);
    `explain`, when given, gets each key's rank in each channel by name."""
    out: dict[Hashable, float] = {}
    for name, weight, scores in channels:
        for k, rank in shared_ranks(scores, keys).items():
            out[k] = out.get(k, 0.0) + weight / (RRF_K + rank)
            if explain is not None:
                explain.setdefault(k, {})[name] = rank
    return out


def fused(
    rows: list[tuple],
    *,
    skills_asked: bool,
    bm25: dict | None,
    dense: dict | None,
    entries: dict | None,
    roles: dict | None = None,
    languages: tuple[float, dict] | None = None,
    languages_only: bool = False,
    certificates: tuple[float, dict] | None = None,
    explain: dict | None = None,
) -> list[Any]:
    """Weighted Reciprocal Rank Fusion of the channels that have something to say about these rows (module
    docstring). `roles`: each student's closeness to the roles asked. `languages`: the spoken languages' channel
    (`language_scores`); `languages_only`: the search asks nothing else (no skill, topic, name or role), so the
    languages order and the fusion only settles ties: the text channels say nothing about a level spoken, and in
    the fusion they put B2 speakers before C1 ones (2026-10-28, "must be able to speak English C1"). `explain`, when
    given, is filled with each student's rank in each channel (for the search log: what a learning-to-rank model
    would later learn from). `certificates`: the certificates' channel (`certificate_scores`); with `languages_only`
    (nothing asked but languages and certificates) they order with the languages."""
    keys = [row[5].job_id for row in rows]
    by_key = {row[5].job_id: row for row in rows}
    channels: list[tuple[str, float, dict]] = []
    if any(row[0] for row in rows):  # the must-haves' weighted sum
        channels.append(("must", MUST_WEIGHT, {k: float(by_key[k][0]) for k in keys}))
    if skills_asked:
        channels.append(
            (
                "skills",
                1.0,
                {k: float(by_key[k][6]) if len(by_key[k]) > 6 else 2.0 * by_key[k][0] + by_key[k][1] for k in keys},
            )
        )
    if any(row[2] for row in rows):  # topics found
        channels.append(("topics", 1.0, {k: float(by_key[k][2]) for k in keys}))
    if any(row[3] for row in rows):  # names' score
        channels.append(("names", 1.0, {k: float(by_key[k][3]) for k in keys}))
    if languages is not None and any(languages[1].get(k) for k in keys):
        channels.append(("languages", languages[0], languages[1]))
    if certificates is not None and any(certificates[1].get(k) for k in keys):
        channels.append(("certificates", certificates[0], certificates[1]))
    for name, scores in (("bm25", bm25), ("dense", dense), ("entries", entries), ("roles", roles)):
        if scores:
            channels.append((name, 1.0, scores))
    fused_score = weighted_rrf(channels, keys, explain)
    position = {k: i for i, k in enumerate(keys)}
    first = (
        {
            k: (languages[1].get(k, 0.0) if languages is not None else 0.0)
            + (certificates[1].get(k, 0.0) if certificates is not None else 0.0)
            for k in keys
        }
        if languages_only
        else {}
    )
    return [
        by_key[k][5] for k in sorted(keys, key=lambda k: (-first.get(k, 0.0), -fused_score.get(k, 0.0), position[k]))
    ]
