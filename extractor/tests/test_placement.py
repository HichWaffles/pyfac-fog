"""Where a listed-only technology was used (core/placement.py): the code's stated check, what the model is given, and
which of its placements are kept."""

from __future__ import annotations

import asyncio

from core.handlers import Context, handle_place
from core.llm.base import LLMResult
from core.placement import (
    carry_placements,
    check_placements,
    named_in,
    place_input,
    place_user_message,
    stated_mentions,
    unplaced,
)
from core.schemas.skills import Placement, Skill, SkillMention, SourceRef
from core.schemas.tasks import PlaceEntry, PlaceInput, PlaceLLM, PlacementLLM


def mention(name: str, seg: str | None, kind: str = "technology", explicit: bool = True) -> SkillMention:
    return SkillMention(
        surface_form=name,
        kind=kind,
        evidence="",
        explicit=explicit,
        confidence=0.9,
        source_stage="extract.skills",
        source_ref=SourceRef(segment_id=seg) if seg else None,
    )


def skill(name: str, *segs: str | None, kind: str = "technology") -> Skill:
    return Skill(name=name, kind=kind, explicit=True, confidence=0.9, mentions=[mention(name, s, kind) for s in segs])


def test_a_plain_word_counts_only_as_the_list_writes_it():
    assert named_in("Backend en Python et Django", "Python") == "Python"
    assert named_in("scripts python", "Python") is None
    assert named_in("Express delivery for the shop", "Express") == "Express", "a capitalised word still counts"
    assert named_in("an express delivery", "Express") is None
    assert named_in("C'est une application", "C") is None
    assert named_in("Programmation en C et C++", "C") == "C"
    assert named_in("Interface en C++", "C") is None, "C is never C++"


def test_a_name_no_prose_spells_counts_in_any_case():
    assert named_in("base mysql pour les commandes", "MySQL") == "mysql"
    assert named_in("api en node.js", "Node.js") == "node.js"
    assert named_in("tableaux de bord power bi", "Power BI") == "power bi"
    assert named_in("site en php", "PHP") == "php"


def test_a_listed_technology_an_entry_names_becomes_a_mention_of_it():
    entries = {
        "seg_2": ("projects", "Gestion de stock\nApplication web avec Django et MySQL"),
        "seg_3": ("experience", "Stage chez Sofrecom\nDéveloppement d'une API en Python"),
        "seg_5": ("skills", "Python, Django, MySQL, Docker"),
    }
    mentions = [mention("Django", "seg_2"), *(mention(n, "seg_5") for n in ("Python", "Django", "MySQL", "Docker"))]
    out = stated_mentions(mentions, entries, {"seg_2": (4, 5), "seg_3": (7, 8)})
    got = {(m.surface_form, m.source_ref.segment_id) for m in out}
    assert got == {("MySQL", "seg_2"), ("Python", "seg_3")}, "Django was already there; Docker is in no entry"
    mysql = next(m for m in out if m.surface_form == "MySQL")
    assert mysql.source_stage == "check.stated" and mysql.evidence == "Application web avec Django et MySQL"
    assert mysql.source_ref.lines == (4, 5)


def test_competencies_and_inferred_skills_are_not_checked():
    entries = {"seg_2": ("projects", "Machine learning pour la détection de fraude")}
    assert stated_mentions([mention("Machine learning", "seg_9", kind="competency")], entries) == []
    assert stated_mentions([mention("Kotlin", None, explicit=False)], {"seg_2": ("projects", "App en Kotlin")}) == []


PROVENANCE = {
    "seg_1": {"matter": "header", "lines": [1, 2]},
    "seg_2": {"matter": "projects", "lines": [3, 4]},
    "seg_3": {"matter": "experience", "lines": [5, 6]},
    "seg_4": {"matter": "skills", "lines": [7, 7]},
}
TEXT = "\n".join(
    [
        "L001: Sami Ben Ali",
        "L002: Étudiant ingénieur",
        "L003: Gestion de stock",
        "L004: Application web avec authentification et base de données",
        "L005: Stage — Sofrecom",
        "L006: Maquettes de l'application mobile en Flutter",
        "L007: Docker, MySQL, Figma, Flutter",
    ]
)


def test_only_listed_technologies_no_entry_shows_are_placed_in_jobs_and_projects():
    skills = [
        skill("Docker", "seg_4"),
        skill("MySQL", "seg_4"),
        skill("Flutter", "seg_3", "seg_4"),
        skill("Agile", "seg_4", kind="competency"),
        skill("Figma", "seg_4", "seg_1"),
    ]
    assert [s.name for s in unplaced(skills, PROVENANCE)] == ["Docker", "MySQL", "Figma"]
    inp = place_input(
        skills,
        PROVENANCE,
        TEXT,
        {"seg_2": {"name": "Gestion de stock"}, "seg_3": {"title": "Stage", "company": "Sofrecom"}},
    )
    assert inp.skills == ["Docker", "MySQL", "Figma"]
    assert [(e.segment_id, e.label) for e in inp.entries] == [
        ("seg_2", "Gestion de stock"),
        ("seg_3", "Stage — Sofrecom"),
    ]
    assert inp.entries[0].text == "Gestion de stock\nApplication web avec authentification et base de données"
    message = place_user_message(inp)
    assert "1. Docker\n2. MySQL\n3. Figma" in message and "[2] Job: Stage — Sofrecom\n" in message
    assert place_input([skill("Flutter", "seg_3")], PROVENANCE, TEXT, {}) is None, "nothing to place"


def test_a_placement_is_kept_only_with_a_quote_from_its_own_entry():
    inp = PlaceInput(
        skills=["MySQL", "Figma", "Docker", "Flutter"],
        entries=[
            PlaceEntry(
                segment_id="seg_2",
                matter="projects",
                label="Gestion de stock",
                text="Application web avec authentification et base de données",
            ),
            PlaceEntry(
                segment_id="seg_3",
                matter="experience",
                label="Stage — Sofrecom",
                text="Maquettes de l'application mobile en Flutter",
            ),
        ],
    )
    value = PlaceLLM(
        placements=[
            PlacementLLM(skill=1, reasoning="It stores data.", entries=[1], evidence=["base de données"]),
            PlacementLLM(skill=2, reasoning="Mockups.", entries=[1, 2], evidence=["base de données", "Maquettes"]),
            PlacementLLM(skill=3, reasoning="Nothing fits.", entries=[]),
            PlacementLLM(skill=3, reasoning="Invented.", entries=[2], evidence=["conteneurs Docker"]),
            PlacementLLM(skill=4, reasoning="Named there.", entries=[2], evidence=["application mobile en Flutter"]),
            PlacementLLM(skill=9, reasoning="No such skill.", entries=[1], evidence=["base de données"]),
            PlacementLLM(skill=1, reasoning="No such entry.", entries=[7], evidence=["base de données"]),
        ]
    )
    out = check_placements(value, inp)
    assert {k: [(p.segment_id, p.fit) for p in v] for k, v in out.placements.items()} == {
        "MySQL": [("seg_2", "plausible")],
        "Figma": [("seg_2", "plausible"), ("seg_3", "plausible")],
        "Flutter": [("seg_3", "stated")],
    }
    assert out.dropped == 3
    assert out.placements["MySQL"][0].evidence == "base de données"
    assert out.placements["MySQL"][0].entry == "Gestion de stock"


def test_a_relink_keeps_the_placements_of_the_same_cv_word():
    old = [skill("Docker", "seg_4")]
    old[0].placements = [
        Placement(segment_id="seg_2", entry="Gestion de stock", fit="plausible", evidence="déploiement")
    ]
    new = [skill("Docker", "seg_4").model_copy(update={"name": "Docker (software)"}), skill("MySQL", "seg_4")]
    carry_placements(old, new)
    assert [len(s.placements) for s in new] == [1, 0]


class PlaceFake:
    model = "fake-llm"
    context_tokens = 16384

    def __init__(self) -> None:
        self.users: list[str] = []

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        self.users.append(user)
        value = PlaceLLM(
            placements=[PlacementLLM(skill=1, reasoning="It stores data.", entries=[1], evidence=["base de données"])]
        )
        return LLMResult(value=value, input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)


def test_the_handler_checks_what_the_model_says():
    inp = PlaceInput(
        skills=["MySQL"],
        entries=[
            PlaceEntry(
                segment_id="seg_2", matter="projects", label="Gestion de stock", text="Application avec base de données"
            )
        ],
    )
    llm = PlaceFake()
    out = asyncio.run(handle_place(inp, Context(llm=llm, embedder=None)))
    assert [p.segment_id for p in out.placements["MySQL"]] == ["seg_2"] and "1. MySQL" in llm.users[0]


def guarded(skills: list[str], entries: list[PlaceEntry], placements: list[PlacementLLM], alike=None):
    return check_placements(
        PlaceLLM(placements=placements), PlaceInput(skills=skills, entries=entries, alike=alike or {})
    )


def test_a_quote_naming_only_the_employer_or_a_heading_is_no_work():
    job = PlaceEntry(
        segment_id="seg_3",
        matter="experience",
        label="Intern — DSLab",
        names=["DSLab", "Intern"],
        text="DSlab\nStage d'été : TELNET\nDéveloppement d'une application web de suivi des stocks",
    )
    other = PlaceEntry(
        segment_id="seg_4", matter="experience", label="Stagiaire — TELNET", names=["TELNET"], text="TELNET"
    )
    out = guarded(
        ["MySQL", "Git", "HTML"],
        [job, other],
        [
            PlacementLLM(skill=1, reasoning="A web job.", entries=[1], evidence=["DSlab"]),
            PlacementLLM(skill=2, reasoning="A web job.", entries=[1], evidence=["Stage d'été : TELNET"]),
            PlacementLLM(
                skill=3, reasoning="A web app.", entries=[1], evidence=["application web de suivi des stocks"]
            ),
        ],
    )
    assert list(out.placements) == ["HTML"] and out.guarded["names_only"] == 2


def test_a_skill_alike_one_the_entry_names_is_not_placed():
    app = PlaceEntry(
        segment_id="seg_2",
        matter="projects",
        label="Gestio",
        text="Application web de gestion, développée avec React pour le front et NestJS pour le backend",
    )
    out = guarded(
        ["Angular", "CSS"],
        [app],
        [
            PlacementLLM(skill=1, reasoning="Front end.", entries=[1], evidence=["Application web de gestion"]),
            PlacementLLM(skill=2, reasoning="Styling.", entries=[1], evidence=["Application web de gestion"]),
        ],
        alike={"Angular": ["React", "Vue.js", "Angular"]},
    )
    assert list(out.placements) == ["CSS"] and out.guarded["alike_named"] == 1


def test_an_entry_the_model_crowds_keeps_nothing():
    yolo = PlaceEntry(segment_id="seg_2", matter="projects", label="YOLO", text="classification d'images avec YOLO v9")
    site = PlaceEntry(segment_id="seg_3", matter="projects", label="Resto", text="site de réservation de restaurants")
    many = ["SolidWorks", "Illustrator", "PHP", "C++", "Arduino", "Bootstrap", "JEE"]
    out = guarded(
        [*many, "HTML", "CSS", "JavaScript", "MySQL"],
        [yolo, site],
        [
            *(
                PlacementLLM(skill=i, reasoning=f"Used for {s}.", entries=[1], evidence=["classification d'images"])
                for i, s in enumerate(many, 1)
            ),
            *(
                PlacementLLM(
                    skill=i, reasoning="The entry describes a website.", entries=[2], evidence=["site de réservation"]
                )
                for i in range(8, 12)
            ),
        ],
    )
    assert out.placements == {} and out.guarded["crowded"] == 11, "more than six, then four with one reason"
    out = guarded(
        ["HTML", "CSS", "JavaScript"],
        [site],
        [
            PlacementLLM(skill=i, reasoning=f"A website uses {s}.", entries=[1], evidence=["site de réservation"])
            for i, s in enumerate(["HTML", "CSS", "JavaScript"], 1)
        ],
    )
    assert len(out.placements) == 3, "a website's usual stack stays"
