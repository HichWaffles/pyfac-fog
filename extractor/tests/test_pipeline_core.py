"""Pipeline logic without a real model: split checks, segmentation, merge facts, evidence filtering."""

from datetime import date

import pytest

from core.handlers import Context, convert_segment, handle_extract, split_text, to_mentions
from core.llm.base import InvalidOutput, LLMResult
from core.merge import (
    Interval,
    Resolution,
    _union_months,
    aggregate_skills,
    build_profile,
    parse_date,
    spoken_languages_out,
)
from core.schemas.language import SpokenLanguage
from core.schemas.skills import SkillMention, SourceRef
from core.schemas.tasks import (
    ExperienceLLM,
    ExtractInput,
    ItemsLLM,
    LLMBullet,
    LLMContact,
    LLMListedSkill,
    LLMSection,
    LLMSkill,
    SkillsLLM,
    SplitLLM,
)
from core.segmentation import batch_segments, build_segments, check_split

CV = "\n".join(
    [
        "L001: Sami Ben Ali",
        "L002: Backend developer · sami@example.com · Tunis",
        "L003: PROFIL",
        "L004: Passionate about distributed systems and Python.",
        "L005: EXPÉRIENCE",
        "L006: Backend Intern — Acme, Tunis 06/2024 – 09/2024",
        "L007: Built REST APIs with FastAPI and PostgreSQL",
        "L008: Data Analyst (part-time) — Beta Corp 2023 – 2024",
        "L009: Dashboards in Power BI",
        "L010: FORMATION",
        "L011: Engineering degree, Software Engineering — INSAT 2021 – 2026",
        "L012: COMPÉTENCES",
        "L013: Python, Docker, SQL, React",
        "L014: LANGUES",
        "L015: Français (natif), English (B2)",
    ]
)


def split(**overrides) -> SplitLLM:
    base = dict(
        document_type="resume",
        gate_confidence=0.97,
        gate_reason="one person's CV",
        contact=LLMContact(full_name="Sami Ben Ali", email="sami@example.com", location={"city": "Tunis"}),
        headline="Backend developer",
        cv_language="fr",
        sections=[
            LLMSection(matter="summary", title="PROFIL", start_line=3),
            LLMSection(matter="experience", title="EXPÉRIENCE", start_line=5, entry_starts=[6, 8]),
            LLMSection(matter="education", title="FORMATION", start_line=10, entry_starts=[11]),
            LLMSection(matter="skills", title="COMPÉTENCES", start_line=12),
            LLMSection(matter="languages", title="LANGUES", start_line=14),
        ],
    )
    base.update(overrides)
    return SplitLLM(**base)


# ── split check and segmentation ───────────────────────────────────────


def test_ranges_are_derived_from_starts_and_cover_every_line():
    check = check_split(split(), 15)
    assert check.ok
    covered = sorted(n for r in check.ranges for n in range(r.start, r.end + 1))
    assert covered == list(range(1, 16)), "every line in exactly one section"
    assert [(r.matter, r.start, r.end) for r in check.ranges][:3] == [
        ("header", 1, 2),
        ("summary", 3, 4),
        ("experience", 5, 9),
    ]


def test_out_of_range_duplicate_and_stray_entries_are_caught():
    bad = split(
        sections=[
            LLMSection(matter="experience", start_line=5, entry_starts=[6, 30]),
            LLMSection(matter="skills", start_line=5),
            LLMSection(matter="other", start_line=99),
        ]
    )
    check = check_split(bad, 15)
    assert not check.ok
    assert any("outside" in e for e in check.errors) and any("two sections" in e for e in check.errors)


def test_segments_follow_entries_and_keep_headings():
    segs = build_segments(split(), CV)
    kinds = [(s.matter, s.start_line, s.end_line) for s in segs]
    # The heading line goes with the first entry, so nothing is lost; short entries share one segment (the model
    # returns each with its own first_line).
    assert ("experience", 5, 9) in kinds and ("education", 10, 11) in kinds
    assert ("header", 1, 2) in kinds
    assert [s.segment_id for s in segs] == [f"seg_{i}" for i in range(1, len(segs) + 1)]
    assert "L008: Data Analyst" in segs[[k[1] for k in kinds].index(5)].numbered_text


def test_over_marked_entries_are_regrouped_up_to_the_size_limit():
    """8 `education_start` marks in 10 lines had made 8 one-line fragments (Tunisian run, 2026-10-15)."""
    from core.segmentation import group_entries

    assert group_entries([(66, 66), (67, 68), (69, 69), (70, 71), (72, 75)]) == [(66, 75)]
    assert group_entries([(1, 12), (13, 25), (26, 30)], max_lines=20) == [(1, 12), (13, 30)]
    assert group_entries([(1, 30), (31, 32)], max_lines=20) == [(1, 30), (31, 32)], "a long entry stays alone"


def test_small_sections_are_batched_and_big_ones_are_not():
    from core.schemas.tasks import Segment

    def seg(i, matter, lines):
        return Segment(
            segment_id=f"seg_{i}",
            matter=matter,
            start_line=i * 20,
            end_line=i * 20 + lines - 1,
            numbered_text="\n".join(["x"] * lines),
        )

    segs = [
        seg(1, "experience", 3),
        seg(2, "languages", 2),
        seg(3, "awards", 3),
        seg(4, "interests", 1),
        seg(5, "certifications", 2),
        seg(6, "volunteering", 2),
        seg(7, "awards", 30),
    ]
    groups = batch_segments(segs)
    assert [[s.segment_id for s in g] for g in groups] == [
        ["seg_1"],
        ["seg_2", "seg_3", "seg_4", "seg_5"],
        ["seg_7"],
        ["seg_6"],
    ]


# ── dates and skill facts ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("06/2024", ("2024-06", False)),
        ("2024-06", ("2024-06", False)),
        ("Jan 2022", ("2022-01", False)),
        ("juin 2024", ("2024-06", False)),
        ("2023", ("2023", False)),
        ("présent", (None, True)),
        ("Present", (None, True)),
        ("aujourd'hui", (None, True)),
        ("", (None, False)),
        ("soon", (None, False)),
    ],
)
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


def test_overlapping_periods_are_not_double_counted():
    a = Interval(2020 * 12, 2020 * 12 + 11)  # 2020
    b = Interval(2020 * 12 + 6, 2021 * 12 + 5)  # mid-2020 – mid-2021
    assert _union_months([a, b]) == 18


def mention(name, seg, kind="technology"):
    return SkillMention(
        surface_form=name,
        kind=kind,
        evidence=name,
        explicit=True,
        confidence=0.9,
        source_stage="extract.experience",
        source_ref=SourceRef(segment_id=seg, lines=(1, 1)),
    )


def test_skill_years_recency_and_grouping():
    today = date(2026, 10, 12)
    dates = {
        "seg_a": Interval(2024 * 12 + 5, 2024 * 12 + 8),  # 06–09/2024
        "seg_b": Interval(2023 * 12, 2024 * 12 + 11),
    }  # 2023–2024
    skills = aggregate_skills(
        [mention("Python", "seg_a"), mention("python", "seg_b"), mention("Docker", "seg_a")], dates, today
    )
    py = next(s for s in skills if s.name.lower() == "python")
    assert py.evidence_count == 2 and py.years_estimated == 2.0 and py.last_used == "2024-12"
    assert 0 < py.recency < 1 and py.strength > next(s for s in skills if s.name == "Docker").strength


def test_spoken_languages_linked_as_skills_move_to_languages():
    """The model listed "ARABE" and "Anglais" as skills; linked to ESCO languages, they are languages, not skills."""
    esco = "http://data.europa.eu/esco/skill/"
    res = {
        "arabe": Resolution(f"{esco}ar", "Arabic", "resolved", "preferred_label", 1.0),
        "anglais": Resolution(f"{esco}en", "English", "resolved", "preferred_label", 1.0),
        "write arabic": Resolution(f"{esco}write-ar", "write Arabic", "resolved", "preferred_label", 1.0),
        "python": Resolution(f"{esco}py", "Python", "resolved", "preferred_label", 1.0),
    }
    arabe = mention("ARABE", "seg_a", kind="competency").model_copy(update={"proficiency_hint": "maternel"})
    skills = aggregate_skills(
        [
            arabe,
            mention("Anglais", "seg_a", kind="competency"),
            mention("write Arabic", "seg_a", kind="competency"),
            mention("Python", "seg_a"),
        ],
        {},
        date(2026, 10, 21),
        res,
    )
    concepts = {f"{esco}ar": "Knowledge", f"{esco}en": "Knowledge", f"{esco}write-ar": "Skill"}
    kept, languages = spoken_languages_out(skills, concepts, [SpokenLanguage(language="English", code="en", raw="B2")])
    assert [s.name for s in kept] == ["Python"]
    assert [(l.language, l.raw) for l in languages] == [("English", "B2"), ("Arabic", "maternel")]


# ── handlers: only literal evidence survives ───────────────────────────


def test_invented_skills_are_dropped():
    source = "Built REST APIs with FastAPI and PostgreSQL"
    kept, dropped = to_mentions(
        [
            LLMSkill(name="FastAPI", kind="technology", evidence="REST APIs with FastAPI"),
            LLMSkill(name="Kubernetes", kind="technology", evidence="deployed on Kubernetes"),
            LLMSkill(name="C", kind="technology", evidence="C"),
        ],
        source,
        stage="extract.experience",
        segment=None,
    )
    assert [m.surface_form for m in kept] == ["FastAPI"] and dropped == 2


def test_paraphrased_bullets_are_dropped():
    segs = build_segments(split(), CV)
    seg = next(s for s in segs if s.start_line == 5)
    out = convert_segment(
        seg,
        ExperienceLLM(
            company="Acme",
            title="Backend Intern",
            start_date="06/2024",
            end_date="09/2024",
            bullets=[
                LLMBullet(text="Built REST APIs with FastAPI and PostgreSQL", measured_result=False),
                LLMBullet(text="Led a team of 20 engineers", measured_result=True),
            ],
            skills=[LLMSkill(name="FastAPI", kind="technology", evidence="FastAPI")],
        ),
    )
    assert out.data["responsibilities"] == ["Built REST APIs with FastAPI and PostgreSQL"]
    assert out.dropped_items == 1 and out.data["technologies"] == ["FastAPI"]


class FakeLLM:
    model = "fake"
    context_tokens = 16384

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return LLMResult(value=answer, input_tokens=100, output_tokens=50, model="fake", duration_ms=5)


CV_LABELS = [
    "contact",
    "contact",
    "summary",
    "summary",
    "experience",
    "experience_start",
    "experience",
    "experience_start",
    "experience",
    "education",
    "education_start",
    "skills",
    "skills",
    "languages",
    "languages",
]


def labels(names=CV_LABELS, numbers=None):
    from core.schemas.tasks import LineLabel, SplitLabelsLLM

    numbers = numbers or list(range(1, len(names) + 1))
    return SplitLabelsLLM(
        document_type="resume",
        gate_confidence=0.97,
        gate_reason="one person's CV",
        contact=LLMContact(full_name="Sami Ben Ali"),
        headline="Backend developer",
        cv_language="fr",
        labels=[LineLabel(n=n, t=t) for n, t in zip(numbers, names)],
    )


def test_labels_become_the_same_sections_as_a_split():
    from core.segmentation import split_from_labels

    raw = labels()
    derived = split_from_labels(raw, raw.labels)
    assert [(s.matter, s.start_line, s.entry_starts) for s in derived.sections] == [
        ("header", 1, []),
        ("summary", 3, []),
        ("experience", 5, [6, 8]),
        ("education", 10, [11]),
        ("skills", 12, []),
        ("languages", 14, []),
    ]
    assert [s.segment_id for s in build_segments(derived, CV)] == [f"seg_{i}" for i in range(1, 7)]


def test_a_heading_tagged_as_an_entry_start_joins_the_first_entry():
    from core.segmentation import split_from_labels

    names = list(CV_LABELS)
    names[4] = "experience_start"  # the "EXPÉRIENCE" heading tagged as an entry start
    raw = labels(names)
    segs = build_segments(split_from_labels(raw, raw.labels), CV)
    assert [(s.start_line, s.end_line) for s in segs if s.matter == "experience"] == [(5, 9)]


async def test_split_retries_misnumbered_labels_with_feedback():
    bad = labels(numbers=[1, 2, 3, 4, 5, 6, 7, 9, 9, 10, 11, 12, 13, 14, 15])
    llm = FakeLLM([bad, labels()])
    result = await split_text(CV, 15, Context(llm=llm))
    assert result.attempts == 2 and llm.calls == 2
    assert [s.matter for s in result.split.sections] == [
        "header",
        "summary",
        "experience",
        "education",
        "skills",
        "languages",
    ]


async def test_split_gives_up_after_retries():
    bad = labels(numbers=[2] * 15)
    with pytest.raises(InvalidOutput):
        await split_text(CV, 15, Context(llm=FakeLLM([bad, bad, bad])))


async def test_extract_batch_and_unparseable_retry():
    segs = build_segments(split(), CV)
    skills_seg = next(s for s in segs if s.matter == "skills")
    langs_seg = next(s for s in segs if s.matter == "languages")
    llm = FakeLLM(
        [
            InvalidOutput("garbage"),
            SkillsLLM(skills=[LLMListedSkill(name="Docker", kind="technology")]),
            ItemsLLM(items=["unused"]),
        ]
    )
    from core.schemas.tasks import LanguageLLM, LanguagesLLM

    llm.answers[-1] = LanguagesLLM(
        languages=[
            LanguageLLM(language="French", level="natif", proficiency="native"),
            LanguageLLM(language="English", level="B2", cefr="B2", proficiency="professional"),
            LanguageLLM(language="Arabe", code="ar", proficiency="native"),
        ]
    )
    ctx = Context(llm=llm)
    out = await handle_extract(ExtractInput(segments=[skills_seg, langs_seg], cv_language="fr"), ctx)
    assert [s.skill_mentions[0].surface_form for s in out.segments[:1]] == ["Docker"]
    langs = out.segments[1].data["languages"]
    assert langs[1]["cefr"] == "B2"
    assert [l["proficiency"] for l in langs] == ["native", "professional", None]  # no written level, no scale
    assert ctx.usage.llm_calls == 2


def test_build_profile_end_to_end_without_llm():
    segs = build_segments(split(), CV)
    exp = convert_segment(
        next(s for s in segs if s.start_line == 5),
        ExperienceLLM(
            company="Acme",
            title="Backend Intern",
            start_date="06/2024",
            end_date="09/2024",
            skills=[LLMSkill(name="FastAPI", kind="technology", evidence="FastAPI")],
        ),
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split(),
        segments=segs,
        extracted=[exp],
        split_mentions=[],
        today=date(2026, 10, 12),
    )
    assert profile.experiences[0].start_date == "2024-06" and profile.experiences[0].end_date == "2024-09"
    assert profile.skills[0].name == "FastAPI" and profile.skills[0].years_estimated == 0.3
    # Segments that never produced output are reported, and their text is kept.
    assert any(f.segment_id != exp.segment_id for f in profile.failed_segments)
    assert not profile.review_required


def test_link_batches_fit_the_small_context():
    from orchestrator.pipeline import link_batches

    doc = "x" * 550
    mention = {
        "key": "k",
        "mention": "Kubernetes",
        "kind": "technology",
        "context": "c" * 320,
        "candidates": [{"concept_uri": f"custom:{i}", "document": doc} for i in range(6)],
    }
    batches = link_batches([dict(mention, key=f"k{i}") for i in range(7)], 8, 4000)
    assert sum(len(b["mentions"]) for b in batches) == 7
    assert all(len(b["mentions"]) <= 2 for b in batches), "≈ 1 000 tokens a mention: two fit in 4 000"
    small = dict(mention, candidates=mention["candidates"][:1], context="c")
    assert len(link_batches([dict(small, key=f"s{i}") for i in range(20)], 8, 4000)) == 3, "the count cap still applies"


# ── Output-quality regressions found on a real run (2026-10-13) ────────


class _Scripted:
    """Returns the queued values in order, recording what it was asked."""

    model, context_tokens = "scripted", 16384

    def __init__(self, *values):
        self.values, self.calls = list(values), []

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        from core.llm.base import LLMResult

        self.calls.append((system, user))
        return LLMResult(value=self.values.pop(0), input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)


async def test_summary_that_repeats_its_instructions_is_rejected():
    from core.handlers import echoes_instructions, handle_summarize
    from core.prompts import SUMMARY_RULES
    from core.schemas.tasks import SummarizeInput, SummaryLLM

    echoed = SummaryLLM(
        text="one headline-style summary of at most 60 words: who the candidate is and their strongest skills"
    )
    good = SummaryLLM(text="Full-stack developer with three years of React and Node.js work.")
    llm = _Scripted(echoed, good)
    out = await handle_summarize(
        SummarizeInput(kind="profile", digest="Full-stack Developer at Datalyse"), Context(llm=llm, embedder=None)
    )
    assert out.text == good.text and len(llm.calls) == 2, "retried once, kept the real summary"
    assert "repeated the instructions" in llm.calls[1][1]
    assert SUMMARY_RULES["profile"] in llm.calls[0][0], "the brief is in the system prompt, not the user message"
    assert not echoes_instructions(good.text, llm.calls[0][0])

    from core.llm.base import InvalidOutput

    with pytest.raises(InvalidOutput):
        await handle_summarize(
            SummarizeInput(kind="profile", digest="x"), Context(llm=_Scripted(echoed, echoed), embedder=None)
        )


async def test_two_jobs_in_one_experience_part_stay_two_jobs():
    """The split missed where the internship starts: both jobs are one part. They must still come out as two
    experiences, each with its own dates and its own skills."""
    from datetime import date

    from core.handlers import extract_segment
    from core.merge import build_profile
    from core.schemas.tasks import ExperiencesLLM, Segment, SplitLLM

    text = "\n".join(
        f"L{i:03d}: {t}"
        for i, t in enumerate(
            [
                "Full-stack Developer — Datalyse SARL, Tunis   Sep 2022 – Present",
                "• Designed REST APIs with Node.js (Express) and PostgreSQL; cut response time by 35%.",
                "Software Engineering Intern — Medina Soft, Sfax   Feb 2022 – Jul 2022",
                "• Developed a Flutter mobile app for appointment booking.",
            ],
            1,
        )
    )
    seg = Segment(segment_id="seg_3", matter="experience", start_line=1, end_line=4, numbered_text=text)
    value = ExperiencesLLM(
        experiences=[
            ExperienceLLM(
                first_line=1,
                company="Datalyse SARL",
                title="Full-stack Developer",
                start_date="2022-09",
                is_current=True,
                bullets=[
                    LLMBullet(
                        text="Designed REST APIs with Node.js (Express) and PostgreSQL; cut response " "time by 35%.",
                        measured_result=True,
                    )
                ],
                skills=[LLMSkill(name="Node.js", kind="technology", evidence="Node.js (Express)")],
            ),
            ExperienceLLM(
                first_line=3,
                company="Medina Soft",
                title="Software Engineering Intern",
                start_date="2022-02",
                end_date="2022-07",
                bullets=[
                    LLMBullet(text="Developed a Flutter mobile app for appointment booking.", measured_result=False)
                ],
                skills=[LLMSkill(name="Flutter", kind="technology", evidence="Flutter mobile app")],
            ),
        ]
    )
    out = await extract_segment(seg, "en", Context(llm=_Scripted(value), embedder=None))
    assert [e.segment_id for e in out] == ["seg_3", "seg_3.2"]
    assert out[0].data["achievements"] and out[0].data["responsibilities"] == [], "filed by the model's own flag"

    split = SplitLLM(
        document_type="resume",
        gate_confidence=0.95,
        gate_reason="cv",
        contact=LLMContact(full_name="X"),
        cv_language="en",
        sections=[],
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split,
        segments=[seg],
        extracted=out,
        split_mentions=[],
        today=date(2026, 10, 13),
    )
    assert [e.company for e in profile.experiences] == ["Datalyse SARL", "Medina Soft"]
    years = {s.name: s.years_estimated for s in profile.skills}
    assert years["Flutter"] is not None and years["Flutter"] < 1, "the internship's skill gets the internship's months"
    assert years["Node.js"] > 4


def test_quality_checks_catch_the_2026_10_13_failures():
    from core import quality

    text = "\n".join(
        [
            "L001: EXPERIENCE",
            "L002: Developer — Datalyse, Tunis Sep 2022 – Present",
            "L003: • Built APIs.",
            "L004: Intern — Medina Soft Feb 2022 – Jul 2022",
            "L005: • Built an app.",
        ]
    )
    broken = {
        "summaries": {
            "experience": "Write 3 to 6 sentences about the career: its trajectory, domains, seniority.",
            "activity": "",
            "profile": "one headline-style summary of at most 60 words",
        },
        "experiences": [
            {
                "company": "Datalyse",
                "title": "Developer",
                "start_date": "2022-09",
                "responsibilities": ["Built APIs."],
                "achievements": ["Built APIs."],
            }
        ],
        "education": [],
        "provenance": {"seg_1": {"lines": [1, 5], "matter": "experience"}},
    }
    found = quality.issues(broken, text)
    assert any("summary.experience repeats" in f for f in found)
    assert any("summary.profile repeats" in f for f in found)
    assert any("both responsibilities and achievements" in f for f in found)
    fixed = {
        **broken,
        "summaries": {
            "experience": "A developer at Datalyse since 2022, after an internship at Medina Soft.",
            "activity": "",
            "profile": "Backend developer, Node.js and PostgreSQL.",
        },
        "experiences": [
            dict(broken["experiences"][0], responsibilities=[]),
            {"company": "Medina Soft", "title": "Intern", "start_date": "2022-02"},
        ],
    }
    assert quality.issues(fixed, text) == []


async def test_french_part_entries_retry_dates_and_languages():
    """Golden-run failures on a French CV (2026-10-13). The model answers; code only validates, parses what the model
    copied and asks again: one of two degrees dropped → retried with the entry lines; dates copied as written are
    parsed; the language name comes from the ISO code the model picked."""
    from core.handlers import convert_segment, extract_segment
    from core.schemas.tasks import EducationLLM, EducationsLLM, ExperiencesLLM, LanguageLLM, LanguagesLLM, Segment

    edu_text = (
        "L013: FORMATION\nL014: Master en science des données — Université Exemple de Sousse (2018 – 2020)\n"
        "L015: Licence en informatique de gestion — Institut Exemple de Monastir (2015 – 2018)"
    )
    edu = Segment(segment_id="seg_3", matter="education", start_line=13, end_line=15, numbered_text=edu_text)
    one = EducationsLLM(
        education=[
            EducationLLM(
                institution="Université Exemple de Sousse", degree="Master", start_date="2018", end_date="2020"
            )
        ]
    )
    two = EducationsLLM(
        education=[
            EducationLLM(
                first_line=14,
                institution="Université Exemple de Sousse",
                degree="Master",
                start_date="2018",
                end_date="2020",
            ),
            EducationLLM(
                first_line=15,
                institution="Institut Exemple de Monastir",
                degree="Licence",
                start_date="2015",
                end_date="2018",
            ),
        ]
    )
    llm = _Scripted(one, two)
    out = await extract_segment(edu, "fr", Context(llm=llm, embedder=None))
    assert len(llm.calls) == 2 and "L014, L015" in llm.calls[1][1], "retried, naming where the entries start"
    assert [o.data["institution"] for o in out] == ["Université Exemple de Sousse", "Institut Exemple de Monastir"]
    assert out[1].ranges == [[15, 15]], "each entry keeps its own line"

    exp = Segment(
        segment_id="seg_2",
        matter="experience",
        start_line=5,
        end_line=5,
        numbered_text="L005: Data Analyst — Banque Exemple, Tunis (janv. 2023 – aujourd'hui)",
    )
    jobs = ExperiencesLLM(
        experiences=[
            ExperienceLLM(
                company="Banque Exemple",
                title="Data Analyst",
                start_date="janv. 2023",
                end_date="aujourd'hui",
                is_current=True,
            )
        ]
    )
    exp_out = await extract_segment(exp, "fr", Context(llm=_Scripted(jobs), embedder=None))
    from core.merge import parse_date

    assert parse_date(exp_out[0].data["start_date"]) == ("2023-01", False), "the date the model copied is parsed"

    langs = convert_segment(
        Segment(
            segment_id="seg_5",
            matter="languages",
            start_line=19,
            end_line=19,
            numbered_text="L019: Arabe (langue maternelle), Français (C1), Anglais (B2)",
        ),
        LanguagesLLM(
            languages=[
                LanguageLLM(language="Arabe", code="ar"),
                LanguageLLM(language="Français", code="fr", level="C1"),
                LanguageLLM(language="Anglais", code=None),
            ]
        ),
    )
    assert [l["language"] for l in langs.data["languages"]] == [
        "Arabic",
        "French",
        "Anglais",
    ], "the ISO code names it; without a code the name stays as written (and quality flags it)"
    assert langs.data["languages"][1]["cefr"] == "C1", "a CEFR grade in the model's level string fills `cefr`"


async def test_summary_that_copies_its_digest_is_retried():
    from core.handlers import handle_summarize
    from core.schemas.tasks import SummarizeInput, SummaryLLM

    digest = "Project: SmartRecycle: IoT bin monitoring with Raspberry Pi, MQTT and a Vue.js dashboard"
    copied = SummaryLLM(text="Project: SmartRecycle: IoT bin monitoring with Raspberry Pi, MQTT and a Vue.js dashboard")
    written = SummaryLLM(
        text="Built SmartRecycle, an IoT system that monitors bins with a Raspberry Pi and MQTT, "
        "shown on a Vue.js dashboard."
    )
    llm = _Scripted(copied, written)
    out = await handle_summarize(SummarizeInput(kind="activity", digest=digest), Context(llm=llm, embedder=None))
    assert out.text == written.text and "copied the digest" in llm.calls[1][1]


def test_model_fields_for_headline_place_and_bullets_are_kept_as_given():
    """Headline, place and bullet lists come from the model; code checks each is literally in the text and drops
    nothing else. A string the model gave as a job title is not also kept as a skill."""
    from datetime import date

    from core.handlers import convert_segment
    from core.merge import build_profile, profile_digest
    from core.schemas.tasks import HeaderLLM, LLMPlace, Segment, SplitLLM

    header = Segment(
        segment_id="seg_1",
        matter="header",
        start_line=1,
        end_line=3,
        numbered_text=(
            "L001: Nour Haddad\nL002: Full-stack developer · Tunis, Tunisia\nL003: nour.haddad@example.com · +216 20 000 000"
        ),
    )
    head_out = convert_segment(
        header,
        HeaderLLM(headline="Full-stack developer", skills=[LLMSkill(name="Full-stack developer", kind="competency")]),
    )
    assert head_out.data["headline"] == "Full-stack developer"
    invented = convert_segment(header, HeaderLLM(headline="Senior architect"))
    assert invented.data["headline"] is None, "a headline that isn't in the text is dropped"
    job = Segment(
        segment_id="seg_2",
        matter="experience",
        start_line=4,
        end_line=6,
        numbered_text=(
            "L004: Full-stack Developer — Datalyse SARL, Tunis Sep 2022 – Present\n"
            "L005: • Designed REST APIs with Node.js; cut average response time by 35%.\n"
            "L006: • Mentored two interns on code review."
        ),
    )
    job_out = convert_segment(
        job,
        ExperienceLLM(
            company="Datalyse SARL",
            title="Full-stack Developer",
            location=LLMPlace(city="Tunis", country="Tunisia"),
            start_date="Sep 2022",
            end_date="Present",
            is_current=True,
            bullets=[
                LLMBullet(
                    text="Designed REST APIs with Node.js; cut average response time by 35%.", measured_result=False
                ),
                LLMBullet(text="Mentored two interns on code review.", measured_result=False),
            ],
            skills=[LLMSkill(name="Node.js", kind="technology", evidence="Node.js")],
        ),
    )
    assert job_out.data["responsibilities"] == [
        "Designed REST APIs with Node.js; cut average response time by 35%.",
        "Mentored two interns on code review.",
    ], "filed as the model flagged them"
    assert (
        job_out.data["location"]["city"] == "Tunis" and job_out.data["location"]["country"] is None
    ), "a place part that isn't in the job's lines is dropped"

    split = SplitLLM(
        document_type="resume",
        gate_confidence=0.95,
        gate_reason="cv",
        cv_language="en",
        sections=[],
        contact=LLMContact(full_name="Nour Haddad", location=LLMPlace(city="Tunis", country="Tunisia")),
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split,
        segments=[header, job],
        extracted=[head_out, job_out],
        split_mentions=[],
        today=date(2026, 10, 13),
    )
    assert profile.metadata.headline == "Full-stack developer", "the header extraction's headline"
    assert (profile.metadata.contact.location.city, profile.metadata.contact.location.country) == ("Tunis", "Tunisia")
    assert [s.name for s in profile.skills] == ["Node.js"], "the headline the model gave is not also a skill"
    assert "Skills:" not in profile_digest(profile, "experience"), "no skill list for the career summary to copy"


def test_activity_digest_is_not_about_the_career():
    from core.merge import profile_digest
    from core.schemas.experience import Project
    from core.schemas.metadata import ContactInfo, DocumentMetadata
    from core.schemas.profile import CandidateProfile

    profile = CandidateProfile.model_construct(
        experiences=[],
        education=[],
        activities=[],
        skills=[],
        metadata=DocumentMetadata(
            contact=ContactInfo(full_name="X"),
            cv_language="en",
            headline="Full-stack developer",
            total_years_estimate=4.7,
        ),
        projects=[Project(name="SmartRecycle", description="IoT bin monitoring")],
    )
    digest = profile_digest(profile, "activity")
    assert "Headline" not in digest and "experience" not in digest and "SmartRecycle" in digest


def test_semantic_competency_links_must_be_covered_by_the_label():
    from core.evidence import label_covers

    assert not label_covers("teamwork", ["work in a logistics team"])
    assert label_covers("teamwork", ["manage teamwork"])
    assert label_covers("mentoring", ["mentor individual employees"])
    assert label_covers("code review", ["conduct ICT code review"])
    assert not label_covers("cloud infrastructure", ["design cloud architecture"])


async def test_a_summary_the_model_only_copies_fails_instead_of_being_written_by_code():
    from core.handlers import handle_summarize
    from core.llm.base import InvalidOutput
    from core.schemas.tasks import SummarizeInput, SummaryLLM

    digest = "Project: SmartRecycle: IoT bin monitoring with Raspberry Pi, MQTT and a Vue.js dashboard"
    copy = SummaryLLM(text=digest)
    with pytest.raises(InvalidOutput):
        await handle_summarize(
            SummarizeInput(kind="activity", digest=digest), Context(llm=_Scripted(copy, copy), embedder=None)
        )


def test_a_wrong_iso_code_never_overrides_an_english_language_name():
    from core.handlers import convert_segment
    from core.schemas.tasks import LanguageLLM, LanguagesLLM, Segment

    out = convert_segment(
        Segment(
            segment_id="s",
            matter="languages",
            start_line=1,
            end_line=1,
            numbered_text="L001: Arabic (native), French (C1), English (B2)",
        ),
        LanguagesLLM(languages=[LanguageLLM(language=n, code="en") for n in ("Arabic", "French", "English")]),
    )
    assert [l["language"] for l in out.data["languages"]] == ["Arabic", "French", "English"]


def test_quality_flags_garbled_companies_and_unlisted_education_skills():
    from core import quality

    text = "\n".join(
        [
            "L001: EXPERIENCE",
            "L002: Developer — Datalyse SARL Sep 2022 – Present",
            "L003: EDUCATION",
            "L004: Degree — School 2019 – 2022",
            "L005: Project: traffic prediction with TensorFlow",
            "L006: SKILLS",
            "L007: TensorFlow",
        ]
    )
    profile = {
        "summaries": {"experience": "Developer at Dataly: SARL since 2022.", "profile": "Developer.", "activity": ""},
        "experiences": [{"company": "Datalyse SARL", "title": "Developer", "start_date": "2022-09"}],
        "education": [{"institution": "School"}],
        "skills": [
            {"name": "3 years of experience", "mentions": [{"surface_form": "3 years of experience"}]},
            {
                "name": "TensorFlow",
                "mentions": [
                    {
                        "surface_form": "TensorFlow",
                        "source_stage": "extract.skills",
                        "source_ref": {"segment_id": "seg_3"},
                    }
                ],
            },
        ],
        "provenance": {
            "seg_1": {"lines": [1, 2], "matter": "experience"},
            "seg_2": {"lines": [3, 5], "matter": "education"},
            "seg_3": {"lines": [6, 7], "matter": "skills"},
        },
    }
    found = quality.issues(profile, text)
    assert any("does not name 'Datalyse SARL'" in f for f in found)
    assert any("'TensorFlow' is named in seg_2 (education)" in f for f in found)
    assert not any("3 years of experience" in f for f in found), "whether a phrase is a skill is the reviewer's call"


def test_a_split_with_a_section_per_line_is_rejected():
    """qwen3:4b once answered with one section per line (2026-10-13); the check sends it back with the reason."""
    per_line = split(
        sections=[
            LLMSection(matter="experience", title="EXPÉRIENCE", start_line=5),
            LLMSection(matter="experience", start_line=6),
            LLMSection(matter="experience", start_line=7),
        ]
    )
    check = check_split(per_line, 15)
    assert not check.ok and any("line 6 starts a second `experience` section" in e for e in check.errors)
    headed = split(
        sections=[
            LLMSection(matter="experience", title="EXPÉRIENCE", start_line=5, entry_starts=[6]),
            LLMSection(matter="experience", title="STAGES", start_line=8, entry_starts=[8]),
        ]
    )
    assert check_split(headed, 15).ok, "two headed sections of one matter are fine"
    resumed = split(
        sections=[
            LLMSection(matter="experience", title="EXPÉRIENCE", start_line=5, entry_starts=[6]),
            LLMSection(matter="experience", start_line=8, continues=True),
        ]
    )
    assert check_split(resumed, 15).ok


def test_a_section_spread_over_a_page_break_is_one_segment():
    """A job interrupted by a page break: the running header is page furniture, the bullets after it continue the
    job (the model marks that section `continues`), and a second skills section later joins the first."""
    text = "\n".join(
        f"L{i:03d}: {t}"
        for i, t in enumerate(
            [
                "Yassine Trabelsi",
                "SKILLS",
                "Java, Kafka",
                "EXPERIENCE",
                "Backend Engineer — Logistix SA 2021 – Present",
                "• Built an order-tracking service.",
                "Yassine Trabelsi — CV — 2/2",
                "• Introduced contract tests with Pact.",
                "Software Intern — Olive Labs 2020 – 2020",
                "• Wrote a Python ETL.",
                "TOOLS",
                "Docker, Pact",
            ],
            1,
        )
    )
    s = split(
        sections=[
            LLMSection(matter="skills", title="SKILLS", start_line=2),
            LLMSection(matter="experience", title="EXPERIENCE", start_line=4, entry_starts=[5]),
            LLMSection(matter="page_furniture", start_line=7),
            LLMSection(matter="experience", start_line=8, continues=True, entry_starts=[9]),
            LLMSection(matter="skills", title="TOOLS", start_line=11, continues=True),
        ]
    )
    assert check_split(s, 12).ok
    segs = build_segments(s, text)
    by_start = {(seg.matter, seg.start_line): seg for seg in segs}
    assert by_start[("experience", 4)].spans() == [[4, 6], [8, 8]], "the bullet after the page break joins its job"
    assert "CV — 2/2" not in "\n".join(seg.numbered_text for seg in segs), "page furniture is not extracted"
    assert by_start[("experience", 9)].spans() == [[9, 10]], "the next entry is its own segment"
    assert by_start[("skills", 2)].spans() == [[2, 3], [11, 12]], "the second skills section joins the first"


async def test_review_keeps_only_issues_its_quotes_can_show():
    """The reviewer quotes the CV and the profile; an issue whose quotes are not real, or show no difference, is
    dropped (qwen3:4b reported 8 such issues on a correct profile, 2026-10-14), and so is a verdict left with none."""
    from core.handlers import handle_review
    from core.schemas.profile import ReviewIssue
    from core.schemas.tasks import ReviewInput, ReviewLLM

    cv = (
        "L001: Nour Haddad\nL002: Data Analyst — Banque Exemple (Jun 2020 – Sep 2020)\nL003: Intern — Medina Soft, 2019"
    )
    view = (
        '{"experiences": [{"company": "Banque Exemple", "start_date": "2020-06"}], "skills": ["3 years of experience"]}'
    )
    real = [
        ReviewIssue(
            kind="missing_entry",
            where="experiences",
            line=3,
            cv_text="Intern — Medina Soft, 2019",
            detail="The internship at Medina Soft is missing.",
        ),
        ReviewIssue(
            kind="not_a_skill",
            where="skills",
            line=99,
            profile_value="3 years of experience",
            detail="A duration, not a skill.",
        ),
    ]
    false = [
        ReviewIssue(
            kind="wrong_value",
            where="experiences[0].company",
            line=2,
            cv_text="Banque Exemple",
            profile_value="Banque Exemple",
            detail="Company differs.",
        ),
        ReviewIssue(
            kind="wrong_value",
            where="experiences[0].start_date",
            line=2,
            cv_text="Jun 2020 – Sep 2020",
            profile_value="2020-06",
            detail="Start date differs.",
        ),
        ReviewIssue(
            kind="invented_value", where="experiences[0]", profile_value="Datalyse SARL", detail="Not in the CV."
        ),
        ReviewIssue(kind="other", where="experiences", detail="Something."),
        # "missing" though the profile has it; "invented" though the CV has it (Tunisian run, 2026-10-15)
        ReviewIssue(
            kind="missing_entry",
            where="experiences",
            line=2,
            cv_text="Banque Exemple",
            detail="Banque Exemple is listed in CV but not in profile.",
        ),
        ReviewIssue(
            kind="invented_value",
            where="experiences[0].company",
            profile_value="Banque Exemple",
            detail="The CV has no mention of it.",
        ),
    ]
    llm = _Scripted(ReviewLLM(verdict="major", issues=real + false))
    out = await handle_review(
        ReviewInput(numbered_text=cv, profile_view=view, as_of="2026-10-14"), Context(llm=llm, embedder=None)
    )
    assert [i.kind for i in out.issues] == ["missing_entry", "not_a_skill"] and out.verdict == "major"
    assert [i.line for i in out.issues] == [3, None], "line 99 is not a CV line"
    assert "Today's date: 2026-10-14." in llm.calls[0][1] and "Extracted profile:" in llm.calls[0][1]
    out = await handle_review(
        ReviewInput(numbered_text=cv, profile_view=view),
        Context(llm=_Scripted(ReviewLLM(verdict="major", issues=false)), embedder=None),
    )
    assert out.issues == [] and out.verdict == "ok"


async def test_a_miscopied_name_is_asked_again_with_the_value_quoted():
    """qwen3:4b wrote "École Nationale d'Ing: Tunis" for "… d'Ingénieurs de Tunis" (fullstack fixture, 2026-10-14):
    the literal check would drop it, so the model is asked once more, told which value isn't in the lines."""
    from core.handlers import extract_segment
    from core.schemas.tasks import EducationLLM, EducationsLLM, Segment

    text = "L017: Engineering degree — École Nationale d'Ingénieurs de Tunis 2019 – 2022"
    seg = Segment(segment_id="seg_3", matter="education", start_line=17, end_line=17, numbered_text=text)
    broken = EducationsLLM(
        education=[
            EducationLLM(
                first_line=17,
                institution="École Nationale d'Ing: Tunis",
                degree="Engineering degree",
                start_date="2019",
                end_date="2022",
            )
        ]
    )
    fixed = EducationsLLM(
        education=[
            EducationLLM(
                first_line=17,
                institution="École Nationale d'Ingénieurs de Tunis",
                degree="Engineering degree",
                field_of_study="",
                start_date="2019",
                end_date="2022",
            )
        ]
    )
    llm = _Scripted(broken, fixed)
    out = await extract_segment(seg, "en", Context(llm=llm, embedder=None))
    assert len(llm.calls) == 2 and 'institution "École Nationale d\'Ing: Tunis"' in llm.calls[1][1]
    assert out[0].data["institution"] == "École Nationale d'Ingénieurs de Tunis"
    assert out[0].data["field_of_study"] is None


def test_the_grammar_requires_every_field_but_python_keeps_defaults():
    from core.llm.base import grammar_schema
    from core.schemas.tasks import EducationLLM, EducationsLLM

    schema = grammar_schema(EducationsLLM)
    edu = schema["$defs"]["EducationLLM"]
    assert set(edu["required"]) == set(edu["properties"]), "optional keys let the model skip dates"
    assert EducationLLM().start_date is None and "required" not in EducationLLM.model_json_schema().get("$defs", {})


async def test_a_thinking_only_model_gets_a_closed_think_block():
    import json

    import httpx

    from core.llm.ollama import OllamaClient

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path == "/api/show":
            return httpx.Response(
                200, json={"capabilities": ["completion", "thinking"], "template": "<|im_start|>assistant\n<think>\n"}
            )
        seen.append(body["messages"])
        return httpx.Response(
            200,
            json={
                "message": {"content": '{"verdict": "ok", "issues": []}'},
                "done_reason": "stop",
                "prompt_eval_count": 10,
                "eval_count": 5,
            },
        )

    from core.schemas.tasks import ReviewLLM

    client = OllamaClient()
    client._http = httpx.AsyncClient(base_url="http://ollama", transport=httpx.MockTransport(handler))
    await client.structured(system="s", user="u", schema=ReviewLLM)
    assert seen[0][-1] == {"role": "assistant", "content": "<think>\n\n</think>\n\n"}
    await client.aclose()


async def test_a_summary_that_breaks_an_employer_name_is_asked_again():
    from core.handlers import handle_summarize
    from core.schemas.tasks import SummarizeInput, SummaryLLM

    broken = SummaryLLM(text="Full-stack developer at Dataly: SARL since 2022, building analytics dashboards.")
    good = SummaryLLM(text="Full-stack developer at Datalyse SARL since 2022, building analytics dashboards.")
    llm = _Scripted(broken, good)
    out = await handle_summarize(
        SummarizeInput(
            kind="experience", digest="Role: Full-stack Developer at Datalyse SARL", names=["Datalyse SARL"]
        ),
        Context(llm=llm, embedder=None),
    )
    assert out.text == good.text and "these names as the digest does: Datalyse SARL" in llm.calls[1][1]


def test_contact_location_keeps_only_the_parts_the_header_writes():
    """The model added region "Tunis" and country "Tunisia" to a header that only says "Sousse" (2026-10-14)."""
    from core.merge import metadata_of
    from core.schemas.tasks import LLMPlace
    from core.segmentation import split_from_labels

    head = labels()
    head.contact.location = LLMPlace(city="Sousse", region="Tunis", country="Tunisia", country_code="TN")
    meta = metadata_of(split_from_labels(head, head.labels), None, header_text="Inès Gharbi\nData analyst · Sousse")
    loc = meta.contact.location
    assert (loc.city, loc.state_or_region, loc.country, loc.country_code) == ("Sousse", None, None, "TN")


# ── activities, personal details, references, search vectors (2026-10-14) ──

STUDENT_CV = "\n".join(
    [
        "L001: Amine Exemple",
        "L002: Élève ingénieur · amine@example.com",
        "L003: INFORMATIONS PERSONNELLES",
        "L004: Date de naissance : 01/01/2003 · Nationalité : tunisienne",
        "L005: VIE ASSOCIATIVE",
        "L006: Vice-président — Club Exemple 2023 – 2024",
        "L007: Organisation d'ateliers Linux pour 80 étudiants",
        "L008: Membre — Association Exemple 2022 – présent",
        "L009: RÉFÉRENCES",
        "L010: M. Referee Exemple — +216 70 000 000",
    ]
)
STUDENT_LABELS = [
    "contact",
    "contact",
    "personal",
    "personal",
    "associations",
    "associations",
    "associations",
    "associations",
    "references",
    "references",
]


def test_personal_details_and_references_are_labelled_but_never_extracted():
    """Age and nationality must not reach an index used to match people; references are other people's data."""
    from core.segmentation import split_from_labels

    raw = labels(STUDENT_LABELS)
    segs = build_segments(split_from_labels(raw, raw.labels), STUDENT_CV)
    assert [s.matter for s in segs] == ["header", "associations"]
    assert all("01/01/2003" not in s.numbered_text and "Referee" not in s.numbered_text for s in segs)


async def _student_activities():
    from core.handlers import extract_segment
    from core.schemas.tasks import ActivitiesLLM, ActivityLLM, Segment

    text = "\n".join(STUDENT_CV.split("\n")[4:8])
    seg = Segment(segment_id="seg_2", matter="associations", start_line=5, end_line=8, numbered_text=text)
    answer = ActivitiesLLM(
        activities=[
            ActivityLLM(
                first_line=6,
                name="Club Exemple",
                role="Vice-président",
                start_date="2023",
                end_date="2024",
                highlights=["Organisation d'ateliers Linux pour 80 étudiants"],
                skills=[LLMSkill(name="Linux", kind="technology", evidence="ateliers Linux")],
            ),
            ActivityLLM(
                first_line=8,
                name="Association Exemple",
                organization="Fédération Inventée",
                role="Membre",
                start_date="2022",
                end_date="présent",
                is_current=True,
            ),
        ]
    )
    return seg, await extract_segment(seg, "fr", Context(llm=_Scripted(answer, answer), embedder=None))


async def test_activities_are_entries_with_their_own_dates_and_checked_names():
    _, out = await _student_activities()
    assert [o.segment_id for o in out] == ["seg_2", "seg_2.2"], "one entry each, like jobs"
    assert out[0].data["kind"] == "association" and out[0].data["role"] == "Vice-président"
    assert out[1].data["organization"] is None, "a name the lines don't contain is dropped"
    assert [m.surface_form for m in out[0].skill_mentions] == ["Linux"] and not out[1].skill_mentions


async def test_activity_dates_count_for_skill_years_and_reach_the_profile():
    seg, out = await _student_activities()
    split = SplitLLM(
        document_type="resume",
        gate_confidence=0.95,
        gate_reason="cv",
        contact=LLMContact(full_name="X"),
        cv_language="fr",
        sections=[],
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split,
        segments=[seg],
        extracted=out,
        split_mentions=[],
        today=date(2026, 10, 14),
    )
    assert [(a.kind, a.name, a.start_date, a.is_current) for a in profile.activities] == [
        ("association", "Club Exemple", "2023", False),
        ("association", "Association Exemple", "2022", True),
    ]
    linux = next(s for s in profile.skills if s.name == "Linux")
    assert linux.years_estimated and linux.years_estimated >= 1, "the club's dates give the skill its years"


def test_candidate_vectors_are_built_from_summaries_and_skills_with_their_years():
    from core.merge import candidate_embed_texts
    from core.schemas.metadata import ContactInfo, DocumentMetadata
    from core.schemas.profile import CandidateProfile, Summaries
    from core.schemas.skills import Skill

    profile = CandidateProfile.model_construct(
        metadata=DocumentMetadata(contact=ContactInfo(full_name="X"), cv_language="en", headline="Data analyst"),
        skills=[
            Skill(name="Excel", kind="technology", explicit=True, confidence=0.9, strength=0.2),
            Skill(
                name="Python (computer programming)",
                kind="technology",
                explicit=True,
                confidence=0.9,
                strength=0.9,
                years_estimated=4.5,
                recency=1.0,
                mentions=[
                    SkillMention(
                        surface_form="Python", kind="technology", evidence="Python", explicit=True, confidence=0.9
                    )
                ],
            ),
        ],
    )
    texts = candidate_embed_texts(profile, Summaries(profile="Data analyst in banking.", experience="Four years."))
    assert texts["skills"] == "Skills: Python (4.5 years, current), Excel", "strongest first, in the CV's words"
    assert texts["candidate"].startswith("Data analyst\nData analyst in banking.\nFour years.")
    assert texts["candidate"].endswith(texts["skills"])


def test_entry_and_unlinked_skill_vector_texts():
    from core.schemas.skills import Skill
    from orchestrator.pipeline import segment_embed_text, unlinked_skill_items

    club = {
        "matter": "associations",
        "data": {
            "kind": "association",
            "name": "Club Exemple",
            "role": "Vice-président",
            "highlights": ["Organisation d'ateliers Linux"],
        },
    }
    assert (
        segment_embed_text(club) == "Club or association: Vice-président, Club Exemple\nOrganisation d'ateliers Linux"
    )
    degree = {
        "matter": "education",
        "data": {
            "degree": "Master",
            "field_of_study": "Data science",
            "institution": "Université Exemple",
            "highlights": ["Thesis on churn"],
        },
    }
    assert segment_embed_text(degree) == "Master Data science\nUniversité Exemple\nThesis on churn"
    skills = [
        Skill(
            name="Python (computer programming)",
            kind="technology",
            explicit=True,
            confidence=0.9,
            link_status="resolved",
        ),
        Skill(
            name="Odoo",
            kind="technology",
            explicit=True,
            confidence=0.9,
            mentions=[
                SkillMention(surface_form="Odoo", kind="technology", evidence="Odoo", explicit=True, confidence=0.9)
            ],
        ),
    ]
    items = unlinked_skill_items(skills, {"odoo": "customised Odoo modules for invoicing"})
    assert [(i.id, i.text) for i in items] == [
        ("skill:Odoo", "Skill: Odoo\nCV context: customised Odoo modules for invoicing")
    ]


def test_a_current_flag_contradicted_by_a_copied_end_date_loses():
    from core.merge import is_current

    assert not is_current({"is_current": True, "end_date": "2024"}), "the model copied an end date"
    assert is_current({"is_current": True, "end_date": None})
    assert is_current({"is_current": False, "end_date": "présent"})


async def test_an_activity_name_is_not_also_a_skill():
    """A course title came back as a skill of that course (golden run, 2026-10-14)."""
    from core.handlers import extract_segment
    from core.schemas.tasks import ActivitiesLLM, ActivityLLM, Segment

    seg = Segment(
        segment_id="seg_7",
        matter="training",
        start_line=21,
        end_line=21,
        numbered_text="L021: Deep Learning Specialization — Coursera 2023",
    )
    answer = ActivitiesLLM(
        activities=[
            ActivityLLM(
                first_line=21,
                name="Deep Learning Specialization",
                organization="Coursera",
                start_date="2023",
                skills=[
                    LLMSkill(
                        name="Deep Learning Specialization", kind="competency", evidence="Deep Learning Specialization"
                    )
                ],
            )
        ]
    )
    out = await extract_segment(seg, "en", Context(llm=_Scripted(answer), embedder=None))
    split = SplitLLM(
        document_type="resume",
        gate_confidence=0.95,
        gate_reason="cv",
        contact=LLMContact(full_name="X"),
        cv_language="en",
        sections=[],
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split,
        segments=[seg],
        extracted=out,
        split_mentions=[],
        today=date(2026, 10, 15),
    )
    assert profile.activities[0].name == "Deep Learning Specialization" and profile.skills == []


def test_academic_status_comes_from_the_degree_still_being_studied():
    from core.merge import academic_status
    from core.schemas.education import Education

    today = date(2026, 10, 15)
    studying = [
        Education(institution="École Exemple", degree_level="engineering", start_date="2024", end_date="2027"),
        Education(institution="Prépa Exemple", degree_level="other", start_date="2022", end_date="2024"),
    ]
    assert academic_status(studying, today) == ("engineering_cycle", "École Exemple")
    finished = [Education(institution="Université Exemple", degree_level="master", start_date="2018", end_date="2020")]
    assert academic_status(finished, today) == ("graduate", "Université Exemple")
    assert academic_status([], today) == (None, None)


def test_an_engineering_cycle_studied_alongside_a_master_is_the_only_one_the_filters_read():
    from core.merge import academic_status, study_year
    from core.schemas.education import Education

    today = date(2026, 10, 15)
    both = [
        Education(institution="École Exemple", degree_level="engineering", start_date="2024", end_date="2027"),
        Education(institution="Université Exemple", degree_level="master", start_date="2025", end_date="2027"),
    ]
    assert academic_status(both, today) == ("engineering_cycle", "École Exemple")
    assert academic_status(both[::-1], today) == ("engineering_cycle", "École Exemple")
    assert study_year(both, today) == 3
    undated = [
        Education(institution="Université Exemple", degree_level="master"),
        Education(institution="École Exemple", degree_level="engineering"),
    ]
    assert academic_status(undated, today) == ("engineering_cycle", "École Exemple")
    # A finished engineering diploma doesn't hide a master studied after it.
    after = [
        Education(institution="École Exemple", degree_level="engineering", start_date="2021", end_date="2024"),
        Education(institution="Université Exemple", degree_level="master", start_date="2025", end_date="2027"),
    ]
    assert academic_status(after, today) == ("master", "Université Exemple")


def test_study_year_is_written_or_counted_from_the_start_of_the_degree():
    from core.merge import study_year, written_year
    from core.schemas.education import Education

    for year, words in [
        (3, "Élève ingénieur en 3ème année"),
        (3, "3e année cycle ingénieur"),
        (2, "2nd year"),
        (1, "première année"),
        (3, "3A Génie logiciel"),
        (3, "troisième année"),
    ]:
        assert written_year(year, words), words
    for year, words in [(3, "Mai 2023"), (2, "2023 – 2025"), (3, "GL3"), (2, "3ème année")]:
        assert not written_year(year, words), words
    today = date(2026, 11, 2)  # the 2026/27 academic year
    assert study_year([Education(degree_level="engineering", start_date="2024-09", end_date="2027-06")], today) == 3
    assert study_year([Education(start_date="2024", end_date="2027")], today) == 3
    assert study_year([Education(start_date="2025-02", end_date="2028")], today) == 3, "a February intake"
    assert study_year([Education(start_date="2024-09", end_date="2027", study_year=2)], today) == 2, "as written wins"
    assert study_year([Education(start_date="2020", end_date="2023")], today) is None, "graduate"
    assert study_year([Education(end_date="2027")], today) is None, "an end alone, of a degree of unknown length"
    assert (
        study_year([Education(degree_level="engineering", start_date="2022", end_date="2027")], today) == 3
    ), "a 5-year integrated cycle (its prépa within): counted back from its end, the cycle's last year"
    assert (
        study_year([Education(degree_level="engineering", start_date="2022", study_year=3)], today) == 3
    ), "a year written needs no dates"
    # The user, 2026-11-03: "figure it out using any means necessary". A start alone ("2024 – présent").
    assert study_year([Education(degree_level="engineering", start_date="2024")], today) == 3
    assert study_year([Education(degree_level="engineering", start_date="2018")], today) is None, "an old CV"
    assert (
        study_year([Education(degree_level="engineering", start_date="2023")], today) == 3
    ), "a best effort: a 4th year of three is a year repeated, still the last"
    # Back from the expected end ("Promotion 2027"): the last year of three; one more to go is the second.
    assert study_year([Education(degree_level="engineering", end_date="2027")], today) == 3
    assert study_year([Education(degree_level="engineering", end_date="2028-06")], today) == 2
    assert study_year([Education(degree_level="master", end_date="2028")], today) == 1
    # From the diploma before it, when the degree itself has no dates.
    bac = Education(degree="Baccalauréat Mathématiques", degree_level="secondary", end_date="2022")
    prepa = Education(
        degree="Cycle préparatoire MP", institution="IPEIS", degree_level="other", start_date="2022", end_date="2024"
    )
    cycle = Education(degree="Cycle ingénieur", degree_level="engineering", institution="ENIS")
    assert study_year([bac, prepa, cycle], today) == 3, "prépa 2022–2024: the cycle started in 2024"
    assert study_year([bac, cycle], today) == 3, "after a BAC 2022 alone, the prépa is taken as the usual 2 years"
    licence = Education(degree="Licence en informatique", degree_level="bachelor", start_date="2022", end_date="2025")
    assert study_year([bac, licence, Education(degree="Mastère", degree_level="master")], today) == 2
    assert (
        study_year([bac, Education(degree="Prépa", degree_level="associate", start_date="2023"), cycle], today) == 2
    ), "a prépa with a start only ends after its two years"
    assert study_year([cycle], today) is None, "no date anywhere"
    # A PFE or a PFA (the user, 2026-11-03): second semester, a year alone being the academic year it ends.
    assert (
        study_year(
            [cycle, licence.model_copy(update={"start_date": None, "end_date": None})],
            today,
            [("Stage PFE — application mobile", "2025-02", "2025-06")],
        )
        == 2
    ), "the licence's PFE, 2024/25"
    assert (
        study_year(
            [bac.model_copy(update={"end_date": "2023"}), cycle], today, [("Projet de fin d'études", "2027-02", None)]
        )
        == 3
    ), "a PFE this year (2026/27): the last year"
    assert (
        study_year(
            [cycle, prepa.model_copy(update={"end_date": None, "start_date": None})],
            today,
            [("PFA : plateforme de covoiturage", None, "2026")],
        )
        == 3
    ), "a PFA in 2025/26: 2nd year then"
    assert (
        study_year([Education(degree_level="engineering", start_date="2026-09")], today, [("PFA", None, None)]) is None
    ), "a PFA listed: not a 1st year, whatever the dates say"
    assert written_year(3, "3ING") and not written_year(3, "PFA 2026")


def test_header_names_must_be_written_in_the_header():
    from core.schemas.tasks import HeaderLLM, Segment

    seg = Segment(
        segment_id="seg_1",
        matter="header",
        start_line=1,
        end_line=2,
        numbered_text="L001: Amine Ben Salah\nL002: Élève ingénieur · Sfax",
    )
    out = convert_segment(seg, HeaderLLM(first_name="Amine", last_name="Ben Salah", headline="Élève ingénieur"))
    assert (out.data["first_name"], out.data["last_name"]) == ("Amine", "Ben Salah")
    invented = convert_segment(seg, HeaderLLM(first_name="Mohamed", last_name="Ben Salah"))
    assert invented.data["first_name"] is None, "a name the header doesn't write is dropped"


def test_profile_prefill_holds_only_the_students_own_contact_and_status():
    from orchestrator.runtime import profile_prefill

    stored = {
        "metadata": {
            "contact": {
                "full_name": "Amine Ben Salah",
                "first_name": "Amine",
                "last_name": "Ben Salah",
                "email": "amine@example.com",
                "github_url": "github.com/amine-example",
                "phone": None,
            },
            "academic_status": "engineering_cycle",
            "institution": "École Exemple",
        },
        "experiences": [{"company": "Medina Web"}],
    }
    assert profile_prefill(stored) == {
        "first_name": "Amine",
        "last_name": "Ben Salah",
        "email": "amine@example.com",
        "github_url": "github.com/amine-example",
        "academic_status": "engineering_cycle",
        "institution": "École Exemple",
    }
    assert profile_prefill(None) is None


async def test_a_lone_heading_is_not_made_into_an_entry():
    from core.handlers import extract_segment
    from core.schemas.tasks import ProjectLLM, ProjectsLLM, Segment

    seg = Segment(segment_id="seg_3", matter="projects", start_line=9, end_line=9, numbered_text="L009: STAGES")
    out = await extract_segment(
        seg,
        "fr",
        Context(llm=_Scripted(ProjectsLLM(projects=[ProjectLLM(first_line=9, description="STAGES")])), embedder=None),
    )
    assert [o.data for o in out] == [{}] or all(not o.data.get("description") for o in out)


def test_spoken_languages_listed_among_skills_become_languages():
    from core.schemas.tasks import LanguageLLM, Segment

    seg = Segment(
        segment_id="seg_9",
        matter="skills",
        start_line=24,
        end_line=26,
        numbered_text="L024: COMPÉTENCES\nL025: Python, Django\nL026: Langues : Arabe, Français (C1)",
    )
    out = convert_segment(
        seg,
        SkillsLLM(
            skills=[LLMListedSkill(name="Python", kind="technology")],
            languages=[
                LanguageLLM(language="Arabe", code="ar"),
                LanguageLLM(language="Français", code="fr", level="C1"),
                LanguageLLM(language="Allemand", code="de"),
            ],
        ),
    )
    assert [(l["language"], l["cefr"]) for l in out.data["languages"]] == [
        ("Arabic", None),
        ("French", "C1"),
    ], "named in the lines, in English, the invented one dropped"
    split = SplitLLM(
        document_type="resume",
        gate_confidence=0.95,
        gate_reason="cv",
        contact=LLMContact(full_name="X"),
        cv_language="fr",
        sections=[],
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split,
        segments=[seg],
        extracted=[out],
        split_mentions=[],
        today=date(2026, 10, 15),
    )
    assert [l.language for l in profile.languages] == ["Arabic", "French"]


def test_font_separators_and_invisible_characters_are_cleaned():
    from core.text.extract import clean_text

    assert clean_text("Acme Labs ¼​ Tunis") == "Acme Labs | Tunis"
    assert clean_text("Py​thon de­veloper") == "Python developer"


def test_date_ranges_joined_by_a_word_mark_entry_starts():
    from core.merge import date_range_lines

    text = "L001: 03/2019 to 06/2021\nL002: janv. 2020 au présent\nL003: Tunis a 2019\nL004: 2018 - 2019"
    assert date_range_lines(text) == [1, 2, 4]


def test_dated_lines_count_ranges_and_lines_that_are_only_a_date():
    from core.merge import dated_lines

    text = (
        "L001: GÉNIE INFORMATIQUE\nL002: École\nL003: 2024 - PRÉSENT\nL004: CYCLE PRÉPARATOIRE\nL005: Faculté\n"
        "L006: 2022 - 2024\nL007: BACCALAURÉAT\nL008: Lycée\nL009: 2022\nL010: Stage de 2 mois en 2023 chez X"
    )
    assert dated_lines(text) == [3, 6, 9], "three dated degrees; a year inside a sentence dates nothing"


def test_degrees_and_certificates_are_not_also_skills():
    """A degree came back as a skill of its own entry, and the headline as a header skill written without accents
    (Tunisian run, 2026-10-15): consistency, compared without accents."""
    from datetime import date

    from core.handlers import convert_segment
    from core.merge import build_profile
    from core.schemas.tasks import EducationLLM, HeaderLLM, Segment, SplitLLM

    header = Segment(
        segment_id="seg_1",
        matter="header",
        start_line=1,
        end_line=2,
        numbered_text="L001: Nour Haddad\nL002: Élève ingénieur en informatique",
    )
    head_out = convert_segment(
        header,
        HeaderLLM(
            headline="Élève ingénieur en informatique",
            skills=[LLMSkill(name="Eleve ingenieur en informatique", kind="competency")],
        ),
    )
    edu = Segment(
        segment_id="seg_2",
        matter="education",
        start_line=3,
        end_line=5,
        numbered_text=("L003: BACCALAURÉAT EN MATHÉMATIQUES\nL004: Lycée Exemple, Sfax\nL005: 2022 · option Python"),
    )
    edu_out = convert_segment(
        edu,
        EducationLLM(
            first_line=3,
            institution="Lycée Exemple",
            degree="BACCALAURÉAT EN MATHÉMATIQUES",
            end_date="2022",
            skills=[
                LLMSkill(name="BACCALAURÉAT EN MATHÉMATIQUES", kind="competency"),
                LLMSkill(name="Python", kind="technology", evidence="option Python"),
            ],
        ),
    )
    split = SplitLLM(
        document_type="resume",
        gate_confidence=0.95,
        gate_reason="cv",
        cv_language="fr",
        sections=[],
        contact=LLMContact(full_name="Nour Haddad"),
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split,
        segments=[header, edu],
        extracted=[head_out, edu_out],
        split_mentions=[],
        today=date(2026, 10, 15),
    )
    assert [s.name for s in profile.skills] == ["Python"]


def test_the_candidates_own_name_and_town_are_not_skills():
    """The header extraction returned the student's own name as a skill in 21 of ~115 profiles (2026-10-15)."""
    from datetime import date

    from core.handlers import convert_segment
    from core.merge import build_profile
    from core.schemas.tasks import HeaderLLM, LLMPlace, Segment, SplitLLM

    header = Segment(
        segment_id="seg_1",
        matter="header",
        start_line=1,
        end_line=2,
        numbered_text="L001: NOUR HADDAD\nL002: Sfax · Python, Flutter",
    )
    head_out = convert_segment(
        header,
        HeaderLLM(
            first_name="NOUR",
            last_name="HADDAD",
            skills=[
                LLMSkill(name="HADDAD", kind="technology"),
                LLMSkill(name="Nour Haddad", kind="competency"),
                LLMSkill(name="Sfax", kind="technology"),
                LLMSkill(name="Python", kind="technology"),
                LLMSkill(name="Flutter", kind="technology"),
            ],
        ),
    )
    split = SplitLLM(
        document_type="resume",
        gate_confidence=0.95,
        gate_reason="cv",
        cv_language="fr",
        sections=[],
        contact=LLMContact(full_name="Nour Haddad", location=LLMPlace(city="Sfax")),
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split,
        segments=[header],
        extracted=[head_out],
        split_mentions=[],
        today=date(2026, 10, 15),
    )
    assert sorted(s.name for s in profile.skills) == ["Flutter", "Python"]


def test_a_range_copied_into_the_start_date_is_split():
    """ "Jui-Août 2024" in start_date with no end date had become "2024-08 → current" (Tunisian run, 2026-10-15)."""
    from core.merge import is_current, with_split_range

    d = with_split_range({"start_date": "juin - août 2024", "end_date": None, "is_current": True})
    assert (d["start_date"], d["end_date"], is_current(d)) == ("juin 2024", "août 2024", False)
    d = with_split_range({"start_date": "Sep 2022 – Present", "end_date": "", "is_current": False})
    assert (d["start_date"], d["end_date"], is_current(d)) == ("Sep 2022", "Present", True)
    kept = {"start_date": "2021", "end_date": "2023"}
    assert with_split_range(kept) is kept, "an entry with its own end date is left alone"


def test_loose_latex_accents_are_recomposed():
    """LaTeX PDFs gave "Ing´enieurs", "1`ere ann´ee", "Fran¸cais" (Tunisian run, 2026-10-15)."""
    from core.text.extract import clean_text

    assert (
        clean_text("Ecole Nationale d’Ing´enieurs, 1`ere ann´ee, Fran¸cais, Espa~nol, r^ole")
        == "Ecole Nationale d’Ingénieurs, 1ère année, Français, Español, rôle"
    )
    assert clean_text("x^2 + `ls` ~/bin") == "x^2 + `ls` ~/bin", "code-like text is left alone"


async def test_entries_whose_names_lie_outside_their_own_lines_are_asked_again():
    """Degree / school / dates layout: qwen3:4b gave the date lines as first lines, so each degree landed with the
    previous entry's school and dates (Tunisian run, 2026-10-15). The model is asked once more, told which."""
    from core.handlers import extract_segment
    from core.schemas.tasks import EducationLLM, EducationsLLM, Segment

    text = (
        "L001: GÉNIE INFORMATIQUE\nL002: École Nationale d'Ingénieurs de Sfax\nL003: 2024 - Présent\n"
        "L004: CYCLE PRÉPARATOIRE\nL005: Faculté des Sciences de Sfax\nL006: 2022 - 2024"
    )
    seg = Segment(segment_id="seg_4", matter="education", start_line=1, end_line=6, numbered_text=text)
    shifted = EducationsLLM(
        education=[  # the next degree paired with this school, as in the real CV
            EducationLLM(
                first_line=1,
                degree="CYCLE PRÉPARATOIRE",
                institution="École Nationale d'Ingénieurs de Sfax",
                start_date="2024",
                end_date="Présent",
            ),
            EducationLLM(first_line=3, institution="Faculté des Sciences de Sfax", start_date="2022", end_date="2024"),
        ]
    )
    right = EducationsLLM(
        education=[
            EducationLLM(
                first_line=1,
                degree="GÉNIE INFORMATIQUE",
                institution="École Nationale d'Ingénieurs de Sfax",
                start_date="2024",
                end_date="Présent",
            ),
            EducationLLM(
                first_line=4,
                degree="CYCLE PRÉPARATOIRE",
                institution="Faculté des Sciences de Sfax",
                start_date="2022",
                end_date="2024",
            ),
        ]
    )
    llm = _Scripted(shifted, right)
    out = await extract_segment(seg, "fr", Context(llm=llm, embedder=None))
    assert len(llm.calls) == 2 and "not within the lines of their own item" in llm.calls[1][1]
    assert [(o.data.get("degree"), o.data.get("institution")) for o in out] == [
        ("GÉNIE INFORMATIQUE", "École Nationale d'Ingénieurs de Sfax"),
        ("CYCLE PRÉPARATOIRE", "Faculté des Sciences de Sfax"),
    ]


def test_a_date_or_the_entrys_own_place_is_never_a_name():
    """ "Juin-Août 2023" came back as a company and "Sfax" as a job title; told of more dated lines than items, the
    model also added items holding only a date (Tunisian run, 2026-10-15)."""
    from core.merge import is_only_a_date
    from core.schemas.tasks import LLMPlace, Segment

    assert is_only_a_date("Juin-Août 2023") and is_only_a_date("2023 – Présent") and not is_only_a_date("Stage 2023")
    text = "L001: Sfax\nL002: Société PROGED Business Solutions\nL003: Juin-Août 2023"
    seg = Segment(segment_id="seg_2", matter="experience", start_line=1, end_line=3, numbered_text=text)
    out = convert_segment(
        seg,
        ExperienceLLM(title="Sfax", company="Juin-Août 2023", start_date="Juin 2023", location=LLMPlace(city="Sfax")),
    )
    assert out.data["title"] is None and out.data["company"] is None
    from core.handlers import _is_empty_entry

    assert _is_empty_entry(ExperienceLLM(start_date="2023", end_date="2024")), "dates alone are not an entry"


def test_icon_glyphs_read_as_fractions_are_not_text():
    """An icon font gave "½ FashionCloud" at the start of six lines (Tunisian run, 2026-10-15)."""
    from core.text.extract import clean_text

    assert clean_text("½ FashionCloud\nOffice ¾ Sfax\n1½ years") == "FashionCloud\nOffice | Sfax\n1½ years"


def test_one_value_copied_into_two_fields_keeps_only_the_first():
    """ "Baccalauréat @ Baccalauréat" (Tunisian run, 2026-10-15)."""
    from core.schemas.tasks import EducationLLM, Segment

    seg = Segment(
        segment_id="seg_3", matter="education", start_line=1, end_line=2, numbered_text="L001: Baccalauréat\nL002: 2021"
    )
    out = convert_segment(seg, EducationLLM(degree="Baccalauréat", institution="Baccalauréat", end_date="2021"))
    assert out.data["degree"] == "Baccalauréat" and out.data["institution"] is None


def test_letter_spaced_words_are_joined_at_the_wider_gaps():
    from core.text.extract import _join_letter_spaced

    def w(x, t):
        return {"bbox": [x, 0, x + 4, 10], "text": t, "line_id": [0, 0]}

    letters = [w(0, "S"), w(6, "T"), w(12, "A"), w(18, "G"), w(24, "E"), w(40, "A"), w(46, "C"), w(52, "M"), w(58, "E")]
    assert [x["text"] for x in _join_letter_spaced(letters + [w(80, "I"), w(90, "Python")])] == [
        "STAGE",
        "ACME",
        "I",
        "Python",
    ]


async def test_items_with_bullets_but_no_name_are_asked_again():
    """Club roles laid out role / dates / description came back with bullets but no title or company (2026-10-15)."""
    from core.handlers import extract_segment
    from core.schemas.tasks import ExperiencesLLM, Segment

    text = "L001: Webmaster — IEEE ENIS SB\nL002: 2022 - 2023\nL003: • Built the branch website."
    seg = Segment(segment_id="seg_5", matter="experience", start_line=1, end_line=3, numbered_text=text)
    bullet = LLMBullet(text="Built the branch website.", measured_result=False)
    nameless = ExperiencesLLM(
        experiences=[ExperienceLLM(first_line=2, start_date="2022", end_date="2023", bullets=[bullet])]
    )
    named = ExperiencesLLM(
        experiences=[
            ExperienceLLM(
                first_line=1,
                title="Webmaster",
                company="IEEE ENIS SB",
                start_date="2022",
                end_date="2023",
                bullets=[bullet],
            )
        ]
    )
    llm = _Scripted(nameless, named)
    out = await extract_segment(seg, "en", Context(llm=llm, embedder=None))
    assert len(llm.calls) == 2 and "have no name at all" in llm.calls[1][1]
    assert (out[0].data["title"], out[0].data["company"]) == ("Webmaster", "IEEE ENIS SB")


def test_a_school_that_is_only_the_candidates_town_is_dropped():
    """ "Sfax, Tunisia" came back as two degrees' institution (Tunisian run, 2026-10-15)."""
    from datetime import date

    from core.handlers import convert_segment
    from core.merge import build_profile
    from core.schemas.tasks import EducationLLM, LLMPlace, Segment, SplitLLM

    edu = Segment(
        segment_id="seg_2",
        matter="education",
        start_line=1,
        end_line=3,
        numbered_text="L001: Licence en informatique\nL002: Sfax, Tunisia\nL003: 2021 - 2024",
    )
    out = convert_segment(
        edu,
        EducationLLM(
            first_line=1,
            degree="Licence en informatique",
            institution="Sfax, Tunisia",
            start_date="2021",
            end_date="2024",
        ),
    )
    split = SplitLLM(
        document_type="resume",
        gate_confidence=0.95,
        gate_reason="cv",
        cv_language="fr",
        sections=[],
        contact=LLMContact(full_name="Nour Haddad", location=LLMPlace(city="Sfax", country="Tunisia")),
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split,
        segments=[edu],
        extracted=[out],
        split_mentions=[],
        today=date(2026, 10, 15),
    )
    assert profile.education[0].degree == "Licence en informatique" and profile.education[0].institution is None


async def test_the_cloud_client_retries_rate_limits():
    """Azure OpenAI answers 429 to bursts (the ontology index embeds 14,000 documents): waited out, not failed."""
    import httpx

    from core.llm.openai_compat import OpenAICompatEmbedder

    calls = []

    def answer(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, headers={"retry-after": "0"})
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [3.0, 4.0, 9.0]}]})

    emb = OpenAICompatEmbedder("text-embedding-3-large", "https://x/openai/v1", "k", dim=2)
    emb._http = httpx.AsyncClient(base_url="https://x/openai/v1", transport=httpx.MockTransport(answer))
    assert await emb.embed(["Python"]) == [[0.6, 0.8]] and len(calls) == 3


async def test_a_rate_limit_holds_every_call_to_the_deployment():
    """One 429 pauses the other calls too (they don't each re-trip the limit), and a call keeps waiting out 429s past
    the old six attempts, so a busy minute on PYFAC day doesn't fail the task."""
    import asyncio
    import time

    import httpx

    from core.llm.openai_compat import OpenAICompatEmbedder

    sent: list[float] = []
    limited = {"left": 8}

    def answer(request):
        sent.append(time.monotonic())
        if limited["left"]:
            limited["left"] -= 1
            return httpx.Response(429, headers={"retry-after-ms": "50"})
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 0.0]}]})

    emb = OpenAICompatEmbedder("text-embedding-3-large", "https://x/openai/v1", "k", dim=2)
    emb._http = httpx.AsyncClient(base_url="https://x/openai/v1", transport=httpx.MockTransport(answer))
    first = time.monotonic()
    results = await asyncio.gather(*(emb.embed(["Python"]) for _ in range(3)))
    assert results == [[[1.0, 0.0]]] * 3
    assert len(sent) == 8 + 3
    # After the first 429 nobody calls again before the hold (0.5 s at least) has passed.
    assert all(t - first >= 0.5 for t in sent[3:])


async def test_a_rate_limit_that_outlasts_the_patience_fails_the_call():
    import httpx

    from core.llm.openai_compat import _post

    calls = []

    def answer(request):
        calls.append(1)
        return httpx.Response(429, headers={"retry-after": "1"})

    http = httpx.AsyncClient(base_url="https://x", transport=httpx.MockTransport(answer))
    response = await _post(http, "/chat/completions", {}, patience_s=2.5)
    assert response.status_code == 429 and 2 <= len(calls) <= 3


async def test_the_client_remembers_whether_its_latest_call_worked():
    """For the health check: listing models can succeed while every real call fails (2026-10-16, a 400 on each)."""
    import httpx
    from pydantic import BaseModel

    from core.llm.base import ModelUnavailable
    from core.llm.openai_compat import OpenAICompatClient

    class Out(BaseModel):
        name: str

    status = {"code": 400}

    def answer(request):
        if status["code"] != 200:
            return httpx.Response(status["code"], json={"error": {"message": "Unsupported parameter: 'max_tokens'"}})
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": '{"name": "x"}'}}]}
        )

    client = OpenAICompatClient("gpt-5-mini", "https://x/openai/v1", "k")
    client._http = httpx.AsyncClient(base_url="https://x/openai/v1", transport=httpx.MockTransport(answer))
    with pytest.raises(ModelUnavailable):
        await client.structured(system="s", user="u", schema=Out)
    assert client.last_failure and client.last_failure[1].startswith("400") and client.last_success == 0.0
    status["code"] = 200
    await client.structured(system="s", user="u", schema=Out)
    assert client.last_success >= client.last_failure[0], "a tie (same clock tick) reads as recovered"


async def test_reasoning_models_get_the_parameters_they_accept():
    """GPT-5 and the o-series answer 400 to `temperature` and `max_tokens` (every call failed in prod on 2026-10-16):
    they get `max_completion_tokens` with room for the reasoning, and a `reasoning_effort`."""
    import json

    import httpx
    from pydantic import BaseModel

    from core.llm.openai_compat import REASONING_HEADROOM_TOKENS, OpenAICompatClient

    class Out(BaseModel):
        name: str

    bodies = []

    def answer(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"name": "x"}'}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
        )

    for model in ("gpt-5-mini", "gpt-4.1-mini"):
        client = OpenAICompatClient(model, "https://x/openai/v1", "k")
        client._http = httpx.AsyncClient(base_url="https://x/openai/v1", transport=httpx.MockTransport(answer))
        assert (await client.structured(system="s", user="u", schema=Out, max_output_tokens=100)).value.name == "x"
    reasoning, classic = bodies
    assert "temperature" not in reasoning and "max_tokens" not in reasoning
    assert (
        reasoning["max_completion_tokens"] == 100 + REASONING_HEADROOM_TOKENS and reasoning["reasoning_effort"] == "low"
    )
    assert classic["temperature"] == 0 and classic["max_tokens"] == 100 and "reasoning_effort" not in classic


def test_identical_degree_entries_are_one():
    from datetime import date

    from core.handlers import convert_segment
    from core.merge import build_profile
    from core.schemas.tasks import EducationLLM, Segment, SplitLLM

    text = "L001: Computer Engineering\nL002: National Engineering School of Sfax (ENIS)\nL003: 2022 - 2024"
    segs, outs = [], []
    for i in (1, 2):
        seg = Segment(segment_id=f"seg_{i}", matter="education", start_line=1, end_line=3, numbered_text=text)
        segs.append(seg)
        outs.append(
            convert_segment(
                seg,
                EducationLLM(
                    first_line=1,
                    degree="Computer Engineering",
                    institution="National Engineering School of Sfax (ENIS)",
                    start_date="2022",
                    end_date="2024",
                ),
            )
        )
    split = SplitLLM(
        document_type="resume",
        gate_confidence=0.95,
        gate_reason="cv",
        cv_language="en",
        sections=[],
        contact=LLMContact(full_name="X"),
    )
    profile = build_profile(
        job_id="j",
        pipeline_version="t",
        source_sha256="0" * 64,
        split=split,
        segments=segs,
        extracted=outs,
        split_mentions=[],
        today=date(2026, 10, 15),
    )
    assert len(profile.education) == 1
