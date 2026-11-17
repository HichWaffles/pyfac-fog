"""Skills named outside a CV (a sponsor's tags, a skill read in a recruiter's search), linked to the ontology by exact
label, and whether a student has them.

Linking is the pipeline's exact lookup (orchestrator/ontology.py exact_lookup), without its model step: a skill's
preferred labels in ESCO or the local IT vocabulary first, then a reviewed local alias, then alternative and hidden
labels. Every concept the winning kind of label names counts, so "Java" counts whichever Java concept a student's CV
was linked to. No model call: the skills are short and the labels are the ontology's own.

One exception: a label that is only an alternative name of concepts keeps those whose name it spells out (its
initials, or words of it), and none otherwise (it is then matched by name only). ESCO lists "OCR" under "optical
character recognition software" and under "computer vision" (whose alternatives also include TensorFlow and Keras):
"OCR" is the first, not every TensorFlow student. And it lists examples as other names: "Kotlin" of "computer
programming", "AWS" of "cloud technologies"; taken as those concepts, with the hierarchy, every language would be
Kotlin.

A student has a skill when one of their skills is linked to one of its concepts, or, for a skill of theirs that is
not linked, when its name is one of the concepts' names (preferred, alternative, or a reviewed alias: "ML" for
"machine learning"), or the same label as asked when the ontology doesn't know it.

The hierarchy (skill_hierarchy: ESCO's BROADER links, the approved ones of broader_proposals, orchestrator/broader.py,
and the approved members of groups of alike skills, orchestrator/groups.py) adds two things. A narrower skill implies
the broader one: TensorFlow is machine learning, so a student who lists TensorFlow has machine learning (`implied`, up
to IMPLIED_DEPTH levels down). And skills under the same specific parent are near each other, as is the parent
itself: asked for OCR, a student with computer vision or another kind of it is near (`near`), which ranks them above
one with React but never counts as having OCR. A group of alike skills is such a parent: asked for Supabase, a student
with Firebase (both backend-as-a-service) is near. A catch-all parent makes nothing near: ESCO's education-field
groups (ISCED-F: "ICT not elsewhere classified" holds computer vision and blockchain alike) and any parent of more
than GENERIC_FANOUT children.

Implies links (skill_implications: the approved ones of implies_proposals, orchestrator/implies.py) say a skill needs
another without being a kind of it: React is built on JavaScript. They count exactly like a narrower skill: asked for
JavaScript, a student who lists React has it (`implied`, followed through both kinds of link up to IMPLIED_DEPTH:
Next.js → React → JavaScript → computer programming). They make nothing near: React and Node.js both need JavaScript
without being alike.

Everything ontological is held in memory, per database pool: the hierarchy (skill_hierarchy, some 20,000 links) with
its concepts' preferred names and the implies links, loaded once, and each label's linking once linked. A search touches no ontology table:
at most every CHECK_S seconds one small query checks whether an ontology import or a skill-link decision changed
anything, and only then is it all loaded again (an approved link counts within a minute).
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

import asyncpg

from core.evidence import normalize_label, spells_out

SKILL_KINDS = ("Skill", "Knowledge", "Competence")
GENERIC_FANOUT = 40          # as orchestrator/broader.py: a parent with more children is a catch-all group
FIELD_GROUPS = "http://data.europa.eu/esco/isced-f/"      # ESCO's education fields: catch-alls whatever their size
IMPLIED_DEPTH = 3
CHECK_S = 60                 # how often the held ontology is checked against the database
MAX_LABELS = 20_000          # labels' linkings held per pool before the oldest half goes

# How much a pool's closeness owes to a sponsor's tags (the rest is the description's cosine). Without tags: all cosine.
TAG_WEIGHT = 0.3


@dataclass
class Linked:
    label: str                                    # as written
    key: str                                      # normalize_label(label)
    concepts: frozenset[str] = field(default_factory=frozenset)
    names: dict[str, str] = field(default_factory=dict)   # concept → its English preferred label, for display
    keys: frozenset[str] = field(default_factory=frozenset)   # every normalised name of it and its concepts
    implied: frozenset[str] = field(default_factory=frozenset)       # narrower or implying: having one is having it
    implied_keys: frozenset[str] = field(default_factory=frozenset)  # their preferred names (unlinked CV skills)
    near: frozenset[str] = field(default_factory=frozenset)          # its specific parents and their other children
    near_keys: frozenset[str] = field(default_factory=frozenset)
    having: frozenset[str] = field(default_factory=frozenset)        # concepts | implied, worked out once
    having_keys: frozenset[str] = field(default_factory=frozenset)   # keys | implied_keys

    def to_json(self) -> dict:
        return {"label": self.label, "concepts": [{"uri": u, "label": self.names.get(u)} for u in sorted(self.concepts)]}


@dataclass
class _Held:
    """One pool's ontology in memory: the hierarchy and the labels linked so far."""
    pool: object = None          # held, so that its id is never another pool's
    version: tuple = ()
    checked: float = 0.0
    children: dict[str, set[str]] = field(default_factory=dict)
    parents: dict[str, set[str]] = field(default_factory=dict)
    implied_by: dict[str, set[str]] = field(default_factory=dict)        # JavaScript → {React, TypeScript…}
    preferred: dict[str, frozenset[str]] = field(default_factory=dict)   # concept → its normalised preferred labels
    labels: dict[str, Linked] = field(default_factory=dict)              # normalised label → its linking
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_held: dict[int, _Held] = {}


def forget() -> None:
    """Drop everything held (tests; the next link loads it again)."""
    _held.clear()


async def _ontology(pool: asyncpg.Pool) -> _Held:
    """This pool's held ontology, checked at most every CHECK_S seconds and loaded again only when it changed."""
    held = _held.get(id(pool))
    if held is None or held.pool is not pool:
        held = _held[id(pool)] = _Held(pool=pool)
    if held.version and time.monotonic() - held.checked < CHECK_S:
        return held
    async with held.lock:
        if held.version and time.monotonic() - held.checked < CHECK_S:
            return held
        row = await pool.fetchrow(
            """SELECT (SELECT max(id) FROM ontology_revisions) AS revision,
                      (SELECT count(*) FROM skill_hierarchy) AS approved,
                      (SELECT count(*) FROM skill_implications) AS implications,
                      greatest((SELECT max(reviewed_at) FROM broader_proposals),
                               (SELECT max(reviewed_at) FROM implies_proposals),
                               (SELECT max(reviewed_at) FROM group_members),
                               (SELECT max(reviewed_at) FROM skill_groups)) AS reviewed""")
        version = ("v", row["revision"], row["approved"], row["implications"], row["reviewed"])
        if version != held.version:
            children: dict[str, set[str]] = {}
            parents: dict[str, set[str]] = {}
            for r in await pool.fetch("SELECT subject, object FROM skill_hierarchy"):
                children.setdefault(r["object"], set()).add(r["subject"])
                parents.setdefault(r["subject"], set()).add(r["object"])
            implied_by: dict[str, set[str]] = {}
            for r in await pool.fetch("SELECT subject, object FROM skill_implications"):
                implied_by.setdefault(r["object"], set()).add(r["subject"])
            preferred: dict[str, set[str]] = {}
            for r in await pool.fetch(
                    """SELECT concept_uri, normalized FROM concept_labels WHERE label_type = 'preferred'
                       AND concept_uri = ANY($1::text[])""",
                    sorted(children.keys() | parents.keys() | {u for v in implied_by.values() for u in v})):
                preferred.setdefault(r["concept_uri"], set()).add(r["normalized"])
            held.children, held.parents, held.implied_by = children, parents, implied_by
            held.preferred = {u: frozenset(v) for u, v in preferred.items()}
            held.labels = {}
            held.version = version
        held.checked = time.monotonic()
    return held


async def version(pool: asyncpg.Pool) -> tuple:
    """What the held hierarchy was built from (ontology revision, approved links): anything worked out from it (a
    sponsor's pool, the domain tree) is kept only while this stays the same."""
    return (await _ontology(pool)).version


async def link(pool: asyncpg.Pool, labels: list[str]) -> list[Linked]:
    """Each label with the concepts it names (none: matched by name only), and what is under and beside them. Held in
    memory once linked (module docstring)."""
    keys = [normalize_label(x) for x in labels]
    if not keys:
        return []
    held = await _ontology(pool)
    missing = sorted({k for k in keys if k not in held.labels})
    if missing:
        for x in await _link(pool, held, missing):
            held.labels[x.key] = x
        if len(held.labels) > MAX_LABELS:
            for k in list(held.labels)[:MAX_LABELS // 2]:
                del held.labels[k]
    out = []
    for label, key in zip(labels, keys):
        x = held.labels[key]
        out.append(x if x.label == label else Linked(**{**x.__dict__, "label": label}))
    return out


async def _link(pool: asyncpg.Pool, held: _Held, keys: list[str]) -> list[Linked]:
    """The database part of linking: which concepts each normalised label names, and their names."""
    rows = await pool.fetch(
        """SELECT l.normalized AS key, l.concept_uri, l.label_type FROM concept_labels l
           JOIN concepts c ON c.uri = l.concept_uri WHERE l.normalized = ANY($1::text[]) AND c.kind = ANY($2::text[])
           UNION ALL
           SELECT a.normalized, a.concept_uri, 'local_alias' FROM alias_bindings a WHERE a.normalized = ANY($1::text[])""",
        keys, list(SKILL_KINDS))
    by_key: dict[str, dict[str, set[str]]] = {}
    for r in rows:
        by_key.setdefault(r["key"], {}).setdefault(r["label_type"], set()).add(r["concept_uri"])
    preferred: dict[str, set[str]] = {}
    for r in await pool.fetch("SELECT concept_uri, normalized FROM concept_labels WHERE label_type = 'preferred' "
                              "AND concept_uri = ANY($1::text[])", sorted({r["concept_uri"] for r in rows})):
        preferred.setdefault(r["concept_uri"], set()).add(r["normalized"])
    out = []
    for key in keys:
        found = by_key.get(key, {})
        concepts = found.get("preferred") or found.get("local_alias") or (found.get("alternative", set())
                                                                           | found.get("hidden", set()))
        if not (found.get("preferred") or found.get("local_alias")):
            # Only another name of the concepts: kept where it spells the concept out ("OCR": optical character
            # recognition software), else matched by name only. ESCO lists examples as other names ("Kotlin" of
            # computer programming, "AWS" of cloud technologies): taken as the concept, every language would be Kotlin.
            concepts = {u for u in concepts if spells_out(key, preferred.get(u, ()))}
        out.append(Linked(key, key, frozenset(concepts), keys=frozenset({key})))
    uris = sorted({u for x in out for u in x.concepts})
    if uris:
        known: dict[str, set[str]] = {}
        for row in await pool.fetch(
                """SELECT concept_uri, normalized FROM concept_labels WHERE concept_uri = ANY($1::text[])
                   UNION SELECT concept_uri, normalized FROM alias_bindings WHERE concept_uri = ANY($1::text[])""", uris):
            known.setdefault(row["concept_uri"], set()).add(row["normalized"])
        names = {r["concept_uri"]: r["label"] for r in await pool.fetch(
            """SELECT DISTINCT ON (concept_uri) concept_uri, label FROM concept_labels
               WHERE concept_uri = ANY($1::text[]) AND label_type = 'preferred' ORDER BY concept_uri, language <> 'en'""",
            uris)}
        for x in out:
            x.keys = frozenset({x.key, *(k for u in x.concepts for k in known.get(u, ()))})
            x.names = {u: names.get(u, u) for u in x.concepts}
            around(held, x)
    for x in out:
        x.having, x.having_keys = x.concepts | x.implied, x.keys | x.implied_keys
    return out


def around(held: _Held, x: Linked) -> None:
    """A linked label's narrower and implying concepts (implied) and near ones (module docstring), with their preferred
    names: from the hierarchy and the implies links in memory."""
    below: set[str] = set()
    frontier = set(x.concepts)
    for _ in range(IMPLIED_DEPTH):
        frontier = {c for u in frontier for c in (*held.children.get(u, ()), *held.implied_by.get(u, ()))}             - below - x.concepts
        if not frontier:
            break
        below |= frontier
    beside: set[str] = set()
    for c in x.concepts:
        for p in held.parents.get(c, ()):
            siblings = held.children.get(p, set())
            if len(siblings) <= GENERIC_FANOUT and not p.startswith(FIELD_GROUPS):
                beside |= {p, *siblings}
    x.implied = frozenset(below)
    x.near = frozenset(beside - x.concepts - below)
    x.implied_keys = frozenset(k for u in x.implied for k in held.preferred.get(u, ()))
    x.near_keys = frozenset(k for u in x.near for k in held.preferred.get(u, ())) - x.keys - x.implied_keys


def _meets(skills: list[dict], concepts: frozenset[str], keys: frozenset[str]) -> bool:
    for s in skills:
        if s.get("concept_uri") and s["concept_uri"] in concepts:
            return True
        if normalize_label(s.get("name") or "") in keys or any(normalize_label(a) in keys for a in s.get("aliases") or []):
            return True
    return False


def has(skills: list[dict], wanted: Linked) -> bool:
    """Whether a profile's skills include `wanted`: by concept, by one of its names (the CV's own spelling), or by a
    narrower or implying skill (TensorFlow for machine learning, React for JavaScript)."""
    return _meets(skills, wanted.having, wanted.having_keys)


def strength(skills: list[dict], wanted: Linked) -> float | None:
    """The CV's strength (0–1, core/merge.py) of the strongest of a profile's skills that is `wanted` (as `has`
    counts it), or None when it has none. A skill without a strength counts 1."""
    best = None
    for s in skills:
        if _meets([s], wanted.having, wanted.having_keys):
            value = s.get("strength")
            value = 1.0 if value is None else float(value)
            best = value if best is None else max(best, value)
    return best


def near(skills: list[dict], wanted: Linked) -> bool:
    """Whether a profile's skills include one near `wanted` (its specific parent or another kind of it), without
    having it. Ranks a student higher; never counts as having the skill."""
    return not has(skills, wanted) and _meets(skills, wanted.near, wanted.near_keys)


def coverage(skills: list[dict], tags: list[Linked], weights: list[float] | None = None,
             shown: list[float] | None = None) -> float:
    """The share of tags a profile's skills cover (0–1), each tag counting its weight (default 1); a tag the profile
    doesn't have counts its credit by meaning (`shown`, per tag, retrieval/ranking.py) when given; 0 without tags."""
    if not tags:
        return 0.0
    weights = weights or [1.0] * len(tags)
    shown = shown or [0.0] * len(tags)
    return sum(w * (1.0 if has(skills, t) else s) for t, w, s in zip(tags, weights, shown)) / sum(weights)


def closeness(cosine: float, cover: float, tagged: bool) -> float:
    """A pool's ranking: the description's cosine, and with tags, the share of them covered."""
    return (1 - TAG_WEIGHT) * cosine + TAG_WEIGHT * cover if tagged else cosine
