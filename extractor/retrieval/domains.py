"""The skills filter as domains: ESCO's hierarchy (BROADER links), cut where it tells students apart.

ESCO is deep and lopsided for a room of IT students: nearly everyone sits under "ICT" and "software and applications
development and analysis", so those levels filter nothing, while "computer programming", "web programming" or
"database management systems" (four levels down) do; and for the few business or electronics profiles a level two
or three group already does. So the cut adapts to each pool:

- a domain is a group (a concept with concepts under it, never a single skill) that at least MIN_STUDENTS students
  and at most MAX_SHARE of the pool have: one nearly everyone has narrows nothing, so its more specific groups take
  its place (unless it holds only skills, like Databases → MySQL, MongoDB…: then it stays, as the way to them); ESCO's roots ("skills", "knowledge", "transversal skills…") are never domains, too vague to read;
- of those, the most general on each path: a group under another domain shown is left to it;
- each domain opens one level further (its child groups and skills), for detail on demand.

A student is in a domain when one of their skills is linked to a concept at or under it. Skills linked to nothing
(or to a local concept with no ESCO parent) are in no domain; the search box still finds them by name.

Display names: ESCO's own labels are long ("information and communication technologies not elsewhere classified"),
so retrieval/domain_labels.json gives short ones, by URI; anything not there uses the ESCO label.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

import asyncpg

MAX_SHARE = 0.8  # a group more of the pool has narrows nothing: its more specific groups are shown instead
MIN_STUDENTS = 2  # a group fewer students have isn't shown
MAX_DOMAINS = 24
MAX_CHILDREN = 12

LABELS_FILE = Path(__file__).parent / "domain_labels.json"


class Hierarchy:
    def __init__(self, parents: dict[str, frozenset[str]], labels: dict[str, str]) -> None:
        self.parents = parents
        self.labels = labels
        self.short = (
            {k: v for k, v in json.loads(LABELS_FILE.read_text(encoding="utf-8")).items() if not k.startswith("_")}
            if LABELS_FILE.exists()
            else {}
        )
        self.ancestors = lru_cache(maxsize=None)(self._ancestors)

    def _ancestors(self, uri: str) -> frozenset[str]:
        """The concept and everything above it (ESCO is a polyhierarchy: every path up)."""
        seen: set[str] = set()
        stack = [uri]
        while stack:
            u = stack.pop()
            if u in seen:
                continue
            seen.add(u)
            stack.extend(self.parents.get(u, ()))
        return frozenset(seen)

    def label(self, uri: str) -> str:
        if uri in self.short:
            return self.short[uri]
        text = self.labels.get(uri, uri)
        return text[:1].upper() + text[1:]

    def of_student(self, skills: list[dict]) -> frozenset[str]:
        """Every concept a student's linked skills are, or sit under."""
        out: set[str] = set()
        for s in skills:
            if s.get("concept_uri"):
                out |= self.ancestors(s["concept_uri"])
        return frozenset(out)


async def load(pool: asyncpg.Pool) -> Hierarchy:
    parents: dict[str, set[str]] = defaultdict(set)
    # ESCO's own links, the approved ones of broader_proposals (orchestrator/broader.py) and approved group members
    # (orchestrator/groups.py), as matching uses them (retrieval/skills.py): OCR under computer vision in the filters
    # too, once an admin or the model approved it.
    for r in await pool.fetch("SELECT subject, object FROM skill_hierarchy"):
        parents[r["subject"]].add(r["object"])
    uris = list({u for ps in parents.values() for u in ps} | set(parents))
    labels = {
        r["concept_uri"]: r["label"]
        for r in await pool.fetch(
            """SELECT DISTINCT ON (concept_uri) concept_uri, label FROM concept_labels
           WHERE concept_uri = ANY($1::text[]) AND label_type = 'preferred' ORDER BY concept_uri, language <> 'en'""",
            uris,
        )
    }
    return Hierarchy({k: frozenset(v) for k, v in parents.items()}, labels)


def tree(h: Hierarchy, students: list[frozenset[str]]) -> list[dict]:
    """The pool's domains, most students first, each with its children one level down:
    [{id, label, count, children: [{id, label, count}]}]."""
    n = len(students)
    if not n:
        return []
    counts = Counter(u for concepts in students for u in concepts)
    kids: dict[str, set[str]] = defaultdict(set)
    for u in counts:
        for p in h.parents.get(u, ()):
            if p in counts:
                kids[p].add(u)
    big = lambda u: counts[u] >= MIN_STUDENTS  # noqa: E731
    is_group = lambda u: any(big(k) for k in kids.get(u, ()))  # noqa: E731
    # A group nearly everyone has narrows nothing, and gives way to its sub-groups; but one that holds only skills
    # (Databases → MySQL, MongoDB…) has nothing to give way to, so it stays: opening it is how its skills are reached.
    only_skills = lambda g: not any(is_group(k) for k in kids.get(g, ()) if big(k))  # noqa: E731
    candidates = {
        g
        for g in counts
        if big(g) and is_group(g) and h.parents.get(g) and (counts[g] <= MAX_SHARE * n or only_skills(g))
    }
    # The most general candidate on each path (polyhierarchy: a group under another candidate is left to it).
    shown = [g for g in candidates if not any(a != g and a in candidates for a in h.ancestors(g))]
    shown.sort(key=lambda g: (-counts[g], h.label(g).casefold()))

    def node(g: str) -> dict:
        children = sorted((k for k in kids.get(g, ()) if big(k)), key=lambda k: (-counts[k], h.label(k).casefold()))
        return {
            "id": g,
            "label": h.label(g),
            "count": counts[g],
            "children": [{"id": k, "label": h.label(k), "count": counts[k]} for k in children[:MAX_CHILDREN]],
        }

    return [node(g) for g in shown[:MAX_DOMAINS]]
