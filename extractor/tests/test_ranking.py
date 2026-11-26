"""retrieval/ranking.py without a database: BM25's weighting, the best entry, Reciprocal Rank Fusion, and the fused
order against the lexicographic one."""

from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
import pytest
from retrieval import ranking


def test_tokens_keep_what_tells_languages_apart_and_drop_filler():
    assert ranking.tokens("c++ c# node.js students and python") == ["c++", "c#", "node.js", "python"]
    assert ranking.tokens(ranking.fold("Étudiants en génie logiciel")) == ["genie", "logiciel"]


def test_bm25_weighs_rare_terms_and_fields():
    docs = {
        "kotlin": [(5, "kotlin python")],
        "python_skill": [(5, "python")],
        "python_bullet": [(1, "used python once")],
        "nothing": [(5, "java")],
    }
    bm25 = ranking.BM25(docs)
    scores = bm25.scores(["python", "kotlin"])
    assert scores["nothing"] == 0.0
    assert scores["kotlin"] > scores["python_skill"] > scores["python_bullet"] > 0  # rare term, then field weight
    assert bm25.scores(["python", "python"])["python_skill"] == bm25.scores(["python"])["python_skill"]
    assert bm25.scores(["unknown"], keys=["kotlin"]) == {"kotlin": 0.0}


def test_best_entry_is_the_closest_entry():
    entries = {
        "a": ranking.unit_rows([np.array([1.0, 0.0]), np.array([0.0, 1.0])]),
        "b": ranking.unit_rows([np.array([1.0, 1.0])]),
    }
    best = ranking.best_entry(entries, np.array([0.0, 2.0]), ["a", "b", "missing"])
    assert best["a"] == pytest.approx(1.0) and best["b"] == pytest.approx(0.7071, abs=1e-3)
    assert "missing" not in best


def test_rrf_and_ranked_by():
    fused = ranking.rrf([["a", "b"], ["b", "c"]], k=60)
    assert fused["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert fused["a"] == pytest.approx(1 / 61) and fused["c"] == pytest.approx(1 / 62)
    assert ranking.ranked_by({"a": 0.0, "b": 2.0, "c": 2.0, "d": 1.0}, ["a", "b", "c", "d"]) == ["b", "c", "d"]


def student(job: str) -> SimpleNamespace:
    return SimpleNamespace(job_id=job)


def test_fusion_lets_independent_channels_outvote_one_criterion():
    # (must-haves, nice-to-haves, topics, names' score, position, student)
    rows = [
        (1, 1, 0, 0, 0, student("lists_both")),
        (1, 0, 0, 0, 1, student("about_it")),
        (1, 0, 0, 0, 2, student("other")),
    ]
    dense = {"lists_both": 0.2, "about_it": 0.9, "other": 0.5}
    bm25 = {"lists_both": 1.0, "about_it": 5.0, "other": 2.0}
    entries = {"lists_both": 0.3, "about_it": 0.95, "other": 0.4}
    assert [s.job_id for s in ranking.lexicographic(rows, dense)] == ["lists_both", "about_it", "other"]
    fused = ranking.fused(rows, skills_asked=True, bm25=bm25, dense=dense, entries=entries)
    # Skills alone put lists_both first; BM25, the profile's vector and its best entry all prefer about_it, then other.
    assert [s.job_id for s in fused] == ["about_it", "other", "lists_both"]
    # Channels with nothing to say are left out; with none at all, the selection's order stays.
    assert [s.job_id for s in ranking.fused(rows, skills_asked=False, bm25=None, dense=None, entries=None)] == [
        "lists_both",
        "about_it",
        "other",
    ]


def test_query_terms_add_what_the_model_read_and_concept_names():
    intent = SimpleNamespace(must_have=["Kubernetes"], nice_to_have=[], topics=["e-commerce"])
    terms = ranking.query_terms("k8s people", intent, lambda: ["container orchestration"])
    assert terms == ["k8s", "kubernetes", "e", "commerce", "container", "orchestration"]


def test_must_haves_are_the_strongest_channel_not_a_gate():
    """2026-10-26: the must-haves count MUST_WEIGHT channels, not a sort key before them. A profile all about the
    search that doesn't list the skill (partial credit by meaning) passes those who list it and are far from it in
    every other channel, not those who are also close."""
    listed = [(1, 0, 0, 0, i, student(f"lists_{i}")) for i in range(10)]
    rows = [*listed, (0.6, 0, 0, 0, 10, student("about_it"))]
    close = {f"lists_{i}": 1.0 - i / 10 for i in range(10)} | {"about_it": 2.0}
    order = [
        s.job_id for s in ranking.fused(rows, skills_asked=False, bm25=close, dense=close, entries=close, roles=close)
    ]
    assert order.index("lists_0") < order.index("about_it") < order.index("lists_9")
    # With only the must-haves to go by, having them comes first.
    order = [s.job_id for s in ranking.fused(rows, skills_asked=False, bm25=None, dense=None, entries=None)]
    assert order[-1] == "about_it"


def test_shared_ranks_tie_the_same_score():
    assert ranking.shared_ranks({"a": 2.0, "b": 1.0, "c": 1.0, "d": 0.5, "e": 0.0}, list("abcde")) == {
        "a": 1,
        "b": 2,
        "c": 2,
        "d": 4,
    }


def test_credit_by_meaning_is_read_against_the_students():
    """Nothing at or under the SHOWN_FROM-th percentile of the students' closeness, SHOWN for the closest."""
    closeness = {f"s{i}": 0.40 + i / 100 for i in range(20)} | {"close": 0.80}
    shown = ranking.shown_credit(closeness)
    assert shown["close"] == pytest.approx(ranking.SHOWN)
    assert shown["s0"] == shown["s10"] == 0.0 and 0 < shown["s19"] < ranking.SHOWN
    # The same order whatever the skill's scale: closeness is only read against the others'.
    assert ranking.shown_credit({k: v - 0.2 for k, v in closeness.items()}) == pytest.approx(shown)
    assert ranking.shown_credit({"a": 0.5, "b": 0.5}) == {"a": 0.0, "b": 0.0} and ranking.shown_credit({}) == {}


class Links:
    """retrieval/skills.py's `has`, by name only: enough for these tests."""

    @staticmethod
    def has(skills, wanted):
        return any(ranking.fold(s.get("name")) == ranking.fold(wanted.label) for s in skills)

    @staticmethod
    def near(skills, wanted):
        """Near: one of the names in `wanted.near` (a parent or a sibling, as retrieval/skills.py works it out)."""
        return any(ranking.fold(s.get("name")) in getattr(wanted, "near", ()) for s in skills)

    @staticmethod
    def strength(skills, wanted):
        hits = [s.get("strength", 1.0) for s in skills if ranking.fold(s.get("name")) == ranking.fold(wanted.label)]
        return max(hits) if hits else None


def person(job, *, skills=(), title="", bullets="", name="Amine Trigui", strength=None):
    fields = [(5, ranking.fold(" ".join(skills))), (3, ranking.fold(title)), (1, ranking.fold(bullets))]
    profile = {
        "skills": [
            {
                "name": k,
                "mentions": [{"evidence": f"built with {k}"}],
                **({"strength": strength[k]} if strength and k in strength else {}),
            }
            for k in skills
        ]
    }
    return SimpleNamespace(job_id=job, profile=profile, name=name, search_fields=lambda: [f for f in fields if f[1]])


def wanted(label):
    return SimpleNamespace(label=label)


def test_only_the_skills_list_is_having_a_skill():
    """A word in a title or a bullet is not having the skill (the user's rule, 2026-10-21): only the skills list."""
    assert ranking.has_skill(person("a", skills=["Firebase"]), wanted("Firebase"), Links)
    assert not ranking.has_skill(person("b", title="Firebase developer"), wanted("Firebase"), Links)
    assert not ranking.has_skill(person("c", bullets="used firebase once"), wanted("Firebase"), Links)


def test_a_near_skill_is_partial_credit_never_having_it():
    """Asked for OCR: computer vision (its parent) is worth NEAR_CREDIT in the skills channel, and isn't having it."""
    ocr = SimpleNamespace(label="OCR", near={"computer vision"})
    assert ranking.credit(person("a", skills=["OCR"]), ocr, Links) == 1.0
    assert ranking.credit(person("b", skills=["computer vision"]), ocr, Links) == ranking.NEAR_CREDIT
    assert ranking.credit(person("c", skills=["React"]), ocr, Links) == 0.0
    from retrieval.intent import SearchIntent

    rows, _, _ = ranking.select(
        [person("b", skills=["computer vision"]), person("c", skills=["React"])],
        SearchIntent(must_have=["OCR"]),
        [ocr],
        [],
        Links,
    )
    # Nobody has it (none had); b's near skill is partial credit in the must-haves' sum and the skills channel.
    assert [r[7] for r in rows] == [0, 0] and rows[0][0] > 0 == rows[1][0] and rows[0][6] > 0 == rows[1][6]
    assert rows[0][0] == pytest.approx(ranking.NEAR_CREDIT * ranking.MUST * ranking.specificity(0, 2))


def test_a_skill_shown_by_meaning_is_partial_credit_never_having_it():
    """Asked for software development: a student whose CV is about it, without listing it, gets their credit by
    meaning in the must-haves' sum and the skills channel, and never counts as having it."""
    from retrieval.intent import SearchIntent

    dev = wanted("software development")
    lists, about, other = person("lists", skills=["software development"]), person("about"), person("other")
    shown = [{"lists": 0.75, "about": 0.6, "other": 0.0}]
    rows, relaxed, _ = ranking.select(
        [lists, about, other], SearchIntent(must_have=["software development"]), [dev], [], Links, shown
    )
    by = {r[5].job_id: r for r in rows}
    weight = ranking.MUST * ranking.specificity(1, 3)
    assert by["lists"][0] == pytest.approx(weight) and by["about"][0] == pytest.approx(0.6 * weight)
    assert by["other"][0] == 0 and [by[k][7] for k in ("lists", "about", "other")] == [1, 0, 0] and not relaxed
    assert ranking.match(about, dev, Links, 0.6) == (0.6, False)


def test_skills_weigh_importance_specificity_and_strength():
    """importance × specificity × match (module docstring)."""
    from retrieval.intent import SearchIntent

    py, ocr = wanted("Python"), wanted("OCR")
    everyone = [person(f"p{i}", skills=["Python"]) for i in range(8)]
    rare = person("rare", skills=["OCR"])  # the rare must-have, not the common one
    common = person("common", skills=["Python"])
    rows, relaxed, _ = ranking.select(
        [*everyone, rare, common], SearchIntent(must_have=["Python", "OCR"]), [py, ocr], [], Links
    )
    by = {r[5].job_id: r for r in rows}
    assert by["rare"][0] > by["common"][0] and by["rare"][7] == by["common"][7] == 1 and relaxed
    order = ranking.fused(rows, skills_asked=True, bm25=None, dense=None, entries=None)
    assert order[0].job_id == "rare"
    # Specificity: nobody 1 + ln(N+1), everyone 1.
    assert ranking.specificity(0, 9) == 1 + math.log(10) and ranking.specificity(9, 9) == 1.0
    # The CV's strength (listed once vs evidenced for years): the skills channel only, not the must-haves' order.
    weak, strong = (
        person(x, skills=["Flutter"], strength={"Flutter": v}) for x, v in (("weak", 0.13), ("strong", 1.0))
    )
    rows, _, _ = ranking.select([weak, strong], SearchIntent(must_have=["Flutter"]), [wanted("Flutter")], [], Links)
    assert rows[1][0] == rows[0][0] and rows[1][6] > rows[0][6]
    # Stated importance: the same two nice-to-haves, one stressed.
    a, b = person("a", skills=["Docker"]), person("b", skills=["Kubernetes"])
    plain, _, _ = ranking.select(
        [a, b], SearchIntent(nice_to_have=["Docker", "Kubernetes"]), [], [wanted("Docker"), wanted("Kubernetes")], Links
    )
    stressed, _, _ = ranking.select(
        [a, b],
        SearchIntent(nice_to_have=["Docker", "Kubernetes"], stressed=["Kubernetes"]),
        [],
        [wanted("Docker"), wanted("Kubernetes")],
        Links,
    )
    assert plain[0][6] == plain[1][6] and stressed[1][6] == ranking.STRESS * stressed[0][6]


def test_near_names_only_as_a_fallback():
    assert ranking.near_name(person("a"), ["trigi"]) and ranking.near_name(person("a"), ["amin", "trigui"])
    assert not ranking.near_name(person("a"), ["ben", "salah"])
    assert not ranking.near_name(person("a", name="Amina Trigui"), ["amine"])  # another name, not a typo
    assert not ranking.near_name(person("a", name="Student4 Last4"), ["student3"])  # digits match exactly


def reading(**fields):
    from retrieval.intent import SearchIntent

    return SearchIntent(**fields)


async def test_settle_asks_once_then_searches_nobodys_skills_as_topics():
    students = [person("a", skills=["Java"]), person("b", skills=["Python"])]

    async def link(labels):
        return [wanted(x) for x in labels]

    asked = []

    async def recheck(labels):  # the model moves "engineering students" to the status, keeps Kubernetes
        asked.append(labels)
        return reading(must_have=["Java", "Kubernetes"], statuses=["engineering_cycle"])

    first = reading(must_have=["Java", "engineering students", "Kubernetes"])
    settled, dropped = await ranking.settle(first, students, link, Links, recheck)
    assert asked == [["engineering students", "Kubernetes"]]
    assert settled.must_have == ["Java"] and settled.statuses == ["engineering_cycle"]
    assert settled.topics == ["Kubernetes"] and dropped == ["Kubernetes"]
    assert settled.nice_to_have == ["Kubernetes"]  # nobody has it; a skill near it still ranks (skills channel)
    # Without a model: straight to topics. With every must-have held by someone: untouched, nothing asked.
    settled, dropped = await ranking.settle(first, students, link, Links, None)
    assert settled.must_have == ["Java"] and dropped == ["engineering students", "Kubernetes"]
    ok = reading(must_have=["Java"])
    assert await ranking.settle(ok, students, link, Links, recheck) == (ok, []) and len(asked) == 1


def test_fused_reports_each_channel_rank():
    rows = [(1, 0, 0, 0, 0, student("a"), 6), (1, 0, 0, 0, 1, student("b"), 4)]
    explain: dict = {}
    ranking.fused(rows, skills_asked=True, bm25={"a": 1.0, "b": 2.0}, dense=None, entries=None, explain=explain)
    assert explain == {"a": {"must": 1, "skills": 1, "bm25": 2}, "b": {"must": 1, "skills": 2, "bm25": 1}}


def test_an_ambiguous_alternative_label_keeps_the_concept_it_spells_out():
    """ESCO lists "OCR" under OCR software and under computer vision: only the first is OCR."""
    from retrieval.skills import spells_out

    assert spells_out("ocr", {"optical character recognition software"})
    assert not spells_out("ocr", {"computer vision"})
    assert spells_out("vision", {"computer vision"}) and not spells_out("vis", {"computer vision"})


def test_a_language_asked_ranks_by_the_level_spoken():
    """English C1 asked: C1 or over has it, a level in words counts as the CEFR level it stands for, a level under it
    earns less the further under, a level not stated a little, and the CV's language is matched by its ISO code."""
    from retrieval.intent import Spoken

    c1 = Spoken(language="English", code="en", cefr="C1")

    def speaks(**lang) -> dict:
        return {"languages": [{"language": "Anglais", "code": "en", **lang}]}

    states = {
        name: ranking.language_match(prof, c1)
        for name, prof in {
            "c2": speaks(cefr="C2"),
            "fluent": speaks(proficiency="fluent"),
            "b2": speaks(cefr="B2"),
            "b1": speaks(proficiency="conversational"),
            "unstated": speaks(),
            "by_name": {"languages": [{"language": "english", "cefr": "C1"}]},  # no code: by name
            "french": {"languages": [{"language": "French", "code": "fr", "cefr": "C2"}]},
        }.items()
    }
    assert {k: v["state"] for k, v in states.items()} == {
        "c2": "has",
        "fluent": "has",
        "b2": "below",
        "b1": "below",
        "unstated": "unstated",
        "by_name": "has",
        "french": "missing",
    }
    assert states["c2"]["as"] == "C2" and states["fluent"]["as"] == "fluent" and states["b2"]["as"] == "B2"
    assert 1.0 > states["b2"]["credit"] > states["b1"]["credit"] > 0 and states["french"]["credit"] == 0
    # No level asked: listed is enough.
    assert ranking.language_match(speaks(), Spoken(language="English", code="en"))["state"] == "has"

    students = [
        SimpleNamespace(job_id=k, profile=p)
        for k, p in {"c1": speaks(cefr="C1"), "b2": speaks(cefr="B2"), "none": {"languages": []}}.items()
    ]
    weight, scores = ranking.language_scores(students, [c1])
    assert weight == ranking.MUST_WEIGHT and scores["c1"] > scores["b2"] > scores["none"] == 0
    assert ranking.language_scores(students, [c1.model_copy(update={"plus": True})])[0] == 1.0
    assert ranking.language_scores(students, []) is None
    # In the fusion, the language channel outvotes BM25 alone.
    rows = [(0, 0, 0, 0, i, s, 0) for i, s in enumerate(students)]
    order = ranking.fused(
        rows, skills_asked=False, bm25={"none": 2.0}, dense=None, entries=None, languages=(weight, scores)
    )
    assert [s.job_id for s in order] == ["c1", "b2", "none"]
    # Asked alone, the languages order whatever the text channels say.
    noise = {"none": 3.0, "b2": 2.0, "c1": 1.0}
    alone = ranking.fused(
        rows,
        skills_asked=False,
        bm25=noise,
        dense=noise,
        entries=noise,
        languages=(weight, scores),
        languages_only=True,
    )
    assert [s.job_id for s in alone] == ["c1", "b2", "none"]
