"""retrieval/explain.py: what a student has of a search's skills (had, near, missing), as which of their skills, and
the CV entries that show it."""

from __future__ import annotations

from retrieval import explain
from retrieval.skills import Linked


def wanted(label: str, *, also: tuple[str, ...] = (), near: tuple[str, ...] = ()) -> Linked:
    """A skill asked, linked by name only: `also`, its other names; `near`, the names of skills near it."""
    keys = frozenset({label.lower(), *(x.lower() for x in also)})
    return Linked(
        label=label, key=label.lower(), keys=keys, having_keys=keys, near_keys=frozenset(x.lower() for x in near)
    )


PROFILE = {
    "skills": [
        {"name": "Flutter", "strength": 0.9, "years_estimated": 1.5, "last_used": "2025-06"},
        {"name": "Computer Vision", "strength": 0.4},
        {"name": "TensorFlow", "aliases": ["tensorflow 2"], "strength": 0.6},
    ],
    "experiences": [
        {
            "title": "Mobile intern",
            "company": "Vermeg",
            "start_date": "2024-07",
            "end_date": "2024-09",
            "technologies": ["Flutter", "Firebase"],
        }
    ],
    "projects": [
        {"name": "Delivery app", "start_date": "2025-02", "end_date": "2025-06", "technologies": ["flutter"]},
        {"name": "Plant classifier", "description": "Trained a CNN with TensorFlow 2 on 4,000 photos"},
    ],
    "activities": [
        {
            "kind": "association",
            "name": "IEEE ENIS",
            "is_current": True,
            "description": "Taught Flutter to first-year students",
        }
    ],
}


def test_had_near_and_missing_with_counts():
    out = explain.matches(PROFILE, [wanted("Flutter"), wanted("Docker")], [wanted("OCR", near=("computer vision",))])
    by = {r["skill"]: r for r in out["skills"]}
    assert [r["skill"] for r in out["skills"]] == ["Flutter", "Docker", "OCR"]  # must-haves first
    assert by["Flutter"]["state"] == "has" and by["Flutter"]["years"] == 1.5
    assert by["Docker"] == {"skill": "Docker", "level": "must", "state": "missing"}
    assert by["OCR"]["state"] == "near" and by["OCR"]["as"] == "Computer Vision"  # never counted as had
    assert (out["must"], out["must_had"], out["nice"], out["nice_had"]) == (2, 1, 1, 0)


def test_evidence_is_the_cvs_entries_newest_first():
    flutter = explain.skill_match(PROFILE, wanted("Flutter"), "must")
    # In a technologies list (any spelling of it), or as words of an entry's text; a current entry first.
    assert [(e["kind"], e["title"]) for e in flutter["evidence"]] == [
        ("activity", "IEEE ENIS"),
        ("project", "Delivery app"),
        ("job", "Mobile intern · Vermeg"),
    ]
    assert flutter["evidence"][1]["index"] == 0 and flutter["evidence"][1]["end"] == "2025-06"
    assert "as" not in flutter  # asked as it is written


def test_a_skill_had_as_another_of_its_names():
    ml = explain.skill_match(PROFILE, wanted("Machine learning", also=("tensorflow",)), "nice")
    assert ml["state"] == "has" and ml["as"] == "TensorFlow"
    # The student's own spelling ("tensorflow 2") in the project's text is evidence too.
    assert [e["title"] for e in ml["evidence"]] == ["Plant classifier"]


def test_a_listed_skill_with_nothing_to_show_has_no_evidence():
    out = explain.skill_match({"skills": [{"name": "Docker"}]}, wanted("Docker"), "must")
    assert out["state"] == "has" and out["evidence"] == []


def test_suggested_skills_drop_their_version_but_short_names_keep_it():
    from retrieval.app import unversioned

    assert [unversioned(x) for x in ("Angular 16", "Angular17", "Python3", "Spring Boot 3.2", "Docker")] == [
        "Angular",
        "Angular",
        "Python",
        "Spring Boot",
        "Docker",
    ]
    assert [unversioned(x) for x in ("ES6", "S3", "Web3", "EC2", "C++17")] == ["ES6", "S3", "Web3", "EC2", "C++17"]
