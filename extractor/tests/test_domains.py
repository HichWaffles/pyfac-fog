"""retrieval/domains.py on a small made-up hierarchy: where the cut lands (groups some but not most students have, the
most general on each path, never a root nor a single skill), a too-broad group of skills only that still shows, and
students placed under every group above their linked skills."""

from __future__ import annotations

from retrieval.domains import Hierarchy, tree

#   root
#   ├── ict                       (a group nearly everyone is under: gives way to its sub-groups)
#   │   ├── programming
#   │   │   ├── python            (skill)
#   │   │   └── java              (skill)
#   │   ├── web                   (a group of skills only; everyone has it, it still shows)
#   │   │   ├── html
#   │   │   └── react
#   │   └── ai
#   │       └── ml
#   │           └── pytorch
#   └── business
#       └── accounting
PARENTS = {
    "ict": {"root"},
    "business": {"root"},
    "programming": {"ict"},
    "web": {"ict"},
    "ai": {"ict"},
    "python": {"programming"},
    "java": {"programming"},
    "html": {"web"},
    "react": {"web"},
    "ml": {"ai"},
    "pytorch": {"ml"},
    "accounting": {"business"},
}


def hierarchy() -> Hierarchy:
    h = Hierarchy({k: frozenset(v) for k, v in PARENTS.items()}, {})
    h.short = {}
    return h


def students(h: Hierarchy, *skill_sets: list[str]) -> list[frozenset[str]]:
    return [h.of_student([{"concept_uri": u} for u in skills]) for skills in skill_sets]


def test_the_cut_lands_on_groups_that_tell_students_apart():
    h = hierarchy()
    pool = students(
        h,
        ["python", "html"],
        ["java", "react"],
        ["python", "html", "pytorch"],
        ["java", "react", "pytorch"],
        ["html"],
        ["html", "accounting"],
        ["react", "accounting"],
        ["html"],
        ["react"],
        ["html"],
    )
    domains = {d["id"]: d for d in tree(h, pool)}
    # ICT (everyone) and the root never show; their sub-groups do.
    assert "ict" not in domains and "root" not in domains
    assert {"programming", "web", "ai", "business"} <= set(domains)
    # Web: everyone, but only skills under it, so it stays as the way to them.
    assert domains["web"]["count"] == 10 and {c["id"] for c in domains["web"]["children"]} == {"html", "react"}
    # The most general on each path: ML sits under AI, so it opens from AI instead of showing beside it.
    assert "ml" not in domains and [c["id"] for c in domains["ai"]["children"]] == ["ml"]
    # Single skills are never domains.
    assert not {"python", "java", "html", "react", "pytorch", "accounting"} & set(domains)
    assert domains["programming"]["count"] == 4 and domains["business"]["count"] == 2


def test_students_are_under_every_group_above_their_skills():
    h = hierarchy()
    [s] = students(h, ["pytorch"])
    assert {"pytorch", "ml", "ai", "ict", "root"} <= s
    assert not students(h, [])[0]
