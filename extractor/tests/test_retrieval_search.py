"""pyfac-retrieval's skill tags (closeness = 0.7 × cosine + 0.3 × tags covered) and searches read by a model: the
reading's checks, its caches (memory, database, one call for simultaneous identical searches), its fallback to the
words as typed, and the length cap."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from retrieval.app import create_app
from retrieval.intent import MAX_QUERY, Said, SearchIntent, Spoken, checked, normalize_query
from retrieval.skills import closeness

from core.llm.base import LLMResult
from tests.test_retrieval import (
    ADMIN_SECRET,
    SECRET,
    AxisEmbedder,
    add_sponsor,
    as_admin,
    as_recruiter,
    set_tier,
    ten_students,
)

pytestmark = pytest.mark.postgres


class ScriptedLLM:
    """Answers every search with the reading `answers` gives for it (by the search's folded text), counting calls;
    `fail` makes it raise; `delay` holds each answer, so simultaneous searches overlap."""

    model = "fake-reader"
    context_tokens = 8192

    def __init__(self, answers: dict[str, SearchIntent], *, fail: bool = False, delay: float = 0.0) -> None:
        self.answers, self.fail, self.delay, self.calls = answers, fail, delay, 0

    async def structured(self, *, system: str, user: str, schema, max_output_tokens: int = 2048):
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("model down")
        q = normalize_query(user.removeprefix("Search: "))
        return LLMResult(
            value=self.answers.get(q, SearchIntent()), input_tokens=1, output_tokens=1, model=self.model, duration_ms=1
        )


def client(app, llm=None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=create_app(
                app.pool, app.blobs, AxisEmbedder(), llm=llm, recruit_secret=SECRET, admin_secret=ADMIN_SECRET
            )
        ),
        base_url="http://retrieval",
    )


def test_closeness_formula():
    assert closeness(0.8, 0.5, True) == pytest.approx(0.7 * 0.8 + 0.3 * 0.5)
    assert closeness(0.8, 0.0, False) == 0.8


def test_checked_keeps_only_what_can_be_checked():
    intent = checked(
        SearchIntent(
            must_have=["Flutter", "flutter", " Firebase "],
            nice_to_have=["firebase", "Docker"],
            statuses=["master", "master"],
            locations=["Sfax", "Paris"],
            topics=["delivery app", "flutter"],
            names=["Vermeg"],
        ),
        "flutter firebase devs in SFAX for a delivery app, docker a plus",
    )
    assert intent.must_have == ["Flutter", "Firebase"]
    assert intent.nice_to_have == ["Docker"]  # never both required and optional
    assert intent.statuses == ["master"]
    assert intent.locations == ["Sfax"]  # "Paris" isn't in the search
    assert intent.topics == ["delivery app"]  # "flutter" is already a skill
    assert intent.names == []  # "Vermeg" isn't in the search
    assert normalize_query("  Flutter   DÉVS!") == "flutter devs"


def test_said_keeps_the_words_typed_for_items_kept():
    q = "Flutter  devs on k8s, ingénieurs in SFAX"
    intent = checked(
        SearchIntent(
            must_have=["Flutter", "Kubernetes"],
            locations=["Sfax"],
            statuses=["engineering_cycle"],
            said=[
                Said(item="flutter", words="Flutter devs"),
                Said(item="Kubernetes", words="k8s"),
                Said(item="Kubernetes", words="K8S"),  # the same words twice
                Said(item="Sfax", words="in Sfax"),
                Said(item="engineering_cycle", words="ingenieurs"),
                Said(item="Docker", words="k8s"),  # not an item of the reading
                Said(item="Kubernetes", words="kubernetes"),
            ],
        ),  # not in the search
        q,
    )
    assert [(s.item, s.words) for s in intent.said] == [
        ("Flutter", "Flutter devs"),
        ("Kubernetes", "k8s"),
        ("Sfax", "in Sfax"),
        ("engineering_cycle", "ingenieurs"),
    ]


def test_a_spoken_language_is_read_as_one_never_as_a_skill():
    q = "must be able to speak English C1, Python; anglais courant, German B2"
    intent = checked(
        SearchIntent(
            must_have=["English", "Python"],
            nice_to_have=["english"],
            languages=[
                Spoken(language=" English ", code="en", cefr="C1", words="English C1"),
                Spoken(language="English", code="en", proficiency="fluent", plus=True, words="anglais  courant"),
                Spoken(language="German", cefr="B2", proficiency="fluent", words="German B2"),
                Spoken(language="Spanish", code="es", words="espagnol"),
            ],  # not typed
            said=[Said(item="English", words="English C1")],
        ),
        q,
    )
    assert intent.must_have == ["Python"] and intent.nice_to_have == []  # a language is never a skill
    assert [(x.language, x.cefr, x.required) for x in intent.languages] == [
        ("English", "C1", True),
        ("German", "B2", True),
    ]
    assert intent.languages[1].proficiency is None  # a CEFR level wins over words
    # Spanish was never asked: a language the model didn't copy from the search is dropped.
    assert [(s.item, s.words) for s in intent.said] == [("English", "English C1")]
    # As the page sends it back, and as a recruiter types it.
    c1 = intent.languages[0]
    assert (c1.label, c1.sent()) == ("English C1", "en:English C1") and Spoken.from_sent(
        c1.sent(), True
    ) == c1.model_copy(update={"words": ""})
    assert Spoken.from_sent("French (fluent)", False) == Spoken(language="French", proficiency="fluent", plus=True)
    assert Spoken.from_sent("arabic, b2", True).cefr == "B2" and Spoken.from_sent("German", True).cefr is None
    assert Spoken.from_sent("  ", True) is None


async def test_tags_lift_students_who_have_them_into_the_pool(app):
    jobs = await ten_students(app)  # s0 closest to axis 0; s5–s9 know Java
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 30)
    async with client(app) as c:
        r = await c.get("/internal/recruit/students", headers=as_recruiter("gold@example.com"))
        assert [s["job_id"] for s in r.json()["students"]] == [str(jobs[f"s{i}"]) for i in (0, 1, 2)]
        await app.pool.execute("UPDATE recruit_sponsors SET skill_tags = '{Java}' WHERE sponsor_id = 1")
        # s5: 0.7 × cos 50° + 0.3 = 0.75 beats s0's 0.70 and s1's 0.69; s2 (0.66) is now fourth, out of the pool.
        r = await c.get("/internal/recruit/students", headers=as_recruiter("gold@example.com"))
        assert [s["job_id"] for s in r.json()["students"]] == [str(jobs[f"s{i}"]) for i in (5, 0, 1)]
        r = await c.get("/internal/admin/sponsors/1/pool", headers=as_admin())
        body = r.json()
        assert body["tags"][0]["label"] == "Java"
        first = body["members"][0]
        assert first["cover"] == 1.0 and first["closeness"] == pytest.approx(0.7 * first["cosine"] + 0.3, abs=1e-3)


async def logged(app) -> dict:
    """The last search's log entry: how it was read, what nobody had, how many had every must-have. Recruiters see
    none of it (only the order and the skills to highlight); the log keeps it."""
    detail = await app.pool.fetchval("SELECT detail FROM recruit_events WHERE action = 'list' ORDER BY id DESC LIMIT 1")
    return {**detail, "intent": detail.get("intent")}


async def test_search_is_read_once_per_wording_and_matched_by_code(app):
    jobs = await ten_students(app)
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 100)
    llm = ScriptedLLM(
        {
            "java people": SearchIntent(must_have=["Java"]),
            "python and java": SearchIntent(must_have=["Python", "Java"]),
            "student3 at insat": SearchIntent(names=["student3"], schools=["insat"]),
        }
    )
    h = as_recruiter("gold@example.com")
    async with client(app, llm) as c:
        r = await c.get("/internal/recruit/students", params={"q": "Java  PEOPLE"}, headers=h)
        body = r.json()
        # Must-haves rank, they don't filter: the five who know Java first, then the others.
        assert body["count"] == 10
        assert {s["job_id"] for s in body["students"][:5]} == {str(jobs[f"s{i}"]) for i in range(5, 10)}
        # The recruiter sees the order and the skills to highlight, never why.
        assert body["highlight"] == ["Java"] and "understood" not in body
        assert not {"matched", "evidence"} & set(body["students"][0])
        entry = await logged(app)
        assert entry["intent"]["must_have"] == ["Java"] and entry["with_all"] == 5
        assert "relaxed" not in entry and "dropped" not in entry
        for q in ("java people", "Java people.", "JAVA   people"):  # one reading for every way of typing it
            await c.get("/internal/recruit/students", params={"q": q}, headers=h)
        assert llm.calls == 1

        # Nobody knows both: the ones with most of them, said so.
        r = await c.get("/internal/recruit/students", params={"q": "python and java"}, headers=h)
        assert (await logged(app))["relaxed"] is True and r.json()["count"] == 10

        r = await c.get("/internal/recruit/students", params={"q": "student3 at insat"}, headers=h)
        assert r.json()["count"] == 0  # student3 studies at ENIS (odd numbers), not INSAT
        assert llm.calls == 3

        assert (
            await c.get("/internal/recruit/students", params={"q": "x" * (MAX_QUERY + 1)}, headers=h)
        ).status_code == 422
    # Kept in the database: another process (a new app) reads none of them again.
    assert await app.pool.fetchval("SELECT count(*) FROM search_intents") == 3
    llm2 = ScriptedLLM({})
    async with client(app, llm2) as c:
        r = await c.get("/internal/recruit/students", params={"q": "java people"}, headers=h)
        assert r.json()["highlight"] == ["Java"] and llm2.calls == 0
    assert await app.pool.fetchval("SELECT uses FROM search_intents WHERE query = 'java people'") >= 2


async def test_simultaneous_searches_share_one_reading_and_failures_fall_back(app):
    jobs = await ten_students(app)
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 100)
    h = as_recruiter("gold@example.com")
    slow = ScriptedLLM({"sql lovers": SearchIntent(must_have=["SQL"])}, delay=0.3)
    async with client(app, slow) as c:
        results = await asyncio.gather(
            *(c.get("/internal/recruit/students", params={"q": "SQL lovers"}, headers=h) for _ in range(5))
        )
        assert all(r.json()["count"] == 10 for r in results)
        assert slow.calls == 1

    # Too slow to wait for: this search runs on the words as typed, the reading is kept for the next one.
    import retrieval.intent as intent_module

    sluggish = ScriptedLLM({"docker fans": SearchIntent(must_have=["Docker"], topics=["fans"])}, delay=0.5)
    wait = intent_module.WAIT_S
    intent_module.WAIT_S = 0.1
    try:
        async with client(app, sluggish) as c:
            r = await c.get("/internal/recruit/students", params={"q": "docker fans"}, headers=h)
            # Read without the model meanwhile: "docker" is a skill's name in the ontology, so it is a skill; nobody
            # here has it, so it is searched as a topic, and said so.
            assert r.status_code == 200 and (await logged(app))["read"] == "ontology"
            assert (await logged(app))["dropped"] == ["Docker"]
            await asyncio.sleep(0.8)
            r = await c.get("/internal/recruit/students", params={"q": "docker fans"}, headers=h)
            # The model's reading (Docker, a must-have) is asked once more about Docker (nobody has it) ...
            assert (await logged(app))["dropped"] == ["Docker"] and sluggish.calls == 2
            await asyncio.sleep(0.8)
            r = await c.get("/internal/recruit/students", params={"q": "docker fans"}, headers=h)
            # ... and that second look is kept too: no third call.
            assert (await logged(app))["dropped"] == ["Docker"] and sluggish.calls == 2
    finally:
        intent_module.WAIT_S = wait

    down = ScriptedLLM({}, fail=True)
    async with client(app, down) as c:
        r = await c.get("/internal/recruit/students", params={"q": "student7"}, headers=h)
        assert r.status_code == 200 and (await logged(app))["intent"] is None  # the words as typed
        assert r.json()["students"][0]["job_id"] == str(jobs["s7"]) and r.json()["count"] > 1  # never a filter
    # A failed reading isn't cached: the next search asks again.
    assert await app.pool.fetchval("SELECT count(*) FROM search_intents WHERE query = 'student7'") == 0


async def test_pools_are_held_until_the_refresh_but_erasures_leave_at_once(app):
    import retrieval.app as retrieval_app

    from tests.test_retrieval import add_student, profile, unit

    jobs = await ten_students(app)
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 100)
    h = as_recruiter("gold@example.com")

    async def ids(c) -> set[str]:
        return {s["job_id"] for s in (await c.get("/internal/recruit/students", headers=h)).json()["students"]}

    async with client(app) as c:
        assert len(await ids(c)) == 10
        new = await add_student(app, "google:new", profile("New Comer", skills=["Go"]), unit(1))
        assert str(new) not in await ids(c)  # held: new resumes wait for the next refresh
        # Erased (the orchestrator's erase_job: recorded, then the job's rows go): gone at the next click.
        await app.pool.execute("INSERT INTO erased_jobs(job_id) VALUES($1)", jobs["s3"])
        await app.pool.execute("DELETE FROM jobs WHERE id = $1", jobs["s3"])
        now = await ids(c)
        assert str(jobs["s3"]) not in now and str(new) in now  # an erasure reloads everything, the new one too
        newer = await add_student(app, "google:newer", profile("Newer Comer", skills=["Go"]), unit(1))
        assert str(newer) not in await ids(c)
        refresh = retrieval_app.REFRESH_S
        retrieval_app.REFRESH_S = 0  # the 20 minutes have passed
        try:
            assert str(newer) in await ids(c)
        finally:
            retrieval_app.REFRESH_S = refresh


async def test_structured_reading_must_nice_location_topics(app):
    from tests.test_retrieval import add_student, profile, unit

    jobs = await ten_students(app)  # odd: ENIS (Sfax), even: INSAT (Tunis); s5–s9 know Java
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 100)
    llm = ScriptedLLM(
        {
            # SQL is a must (everyone has it), Java only a plus: Java students first, nobody dropped.
            "sql, java is a plus": SearchIntent(must_have=["SQL"], nice_to_have=["Java"]),
            # A location filters, through the school's city ("École Nationale d'Ingénieurs de Sfax").
            "sql people in sfax": SearchIntent(must_have=["SQL"], locations=["Sfax"]),
            # A topic only ranks: nobody is dropped for not mentioning it.
            "sql for a delivery app": SearchIntent(must_have=["SQL"], topics=["delivery app"]),
        }
    )
    h = as_recruiter("gold@example.com")
    async with client(app, llm) as c:
        r = (await c.get("/internal/recruit/students", params={"q": "SQL, Java is a plus"}, headers=h)).json()
        ids = [s["job_id"] for s in r["students"]]
        assert r["count"] == 10 and set(ids[:5]) == {str(jobs[f"s{i}"]) for i in range(5, 10)}
        r = (await c.get("/internal/recruit/students", params={"q": "SQL people in Sfax"}, headers=h)).json()
        assert {s["job_id"] for s in r["students"]} == {str(jobs[f"s{i}"]) for i in (1, 3, 5, 7, 9)}
        r = (await c.get("/internal/recruit/students", params={"q": "SQL for a delivery app"}, headers=h)).json()
        assert r["count"] == 10 and (await logged(app))["intent"]["topics"] == ["delivery app"]

    # Without the model, a skill's other names still find it: "SPRINGBOOT" (a reviewed alias of Spring Boot in the
    # local vocabulary) finds a student whose skill is written "Spring Boot" and was never linked.
    spring = await add_student(
        app, "google:spring", profile("Spring Person", skills=["Spring Boot", "SQL"]), unit(1, 0.2)
    )
    async with client(app, None) as c:
        r = (await c.get("/internal/recruit/students", params={"q": "SPRINGBOOT developers"}, headers=h)).json()
        assert r["highlight"] == ["Spring Boot"]
        assert r["reading"]["said"] == [
            {"item": "Spring Boot", "words": "SPRINGBOOT"}
        ]  # no model: code knows the words
        # Must-haves rank, they don't filter: the one Spring Boot student first, the ten others after.
        assert [s["job_id"] for s in r["students"]][0] == str(spring) and r["count"] == 11
        assert (await logged(app))["with_all"] == 1


async def test_the_reading_is_shown_and_an_edited_one_needs_no_model(app):
    jobs = await ten_students(app)  # s0–s4 know Python, s5–s9 Java; all SQL; odd ENIS, even INSAT
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 100)
    llm = ScriptedLLM(
        {
            "sql, java is a plus": SearchIntent(
                must_have=["SQL"],
                nice_to_have=["Java"],
                said=[Said(item="SQL", words="SQL"), Said(item="Java", words="Java")],
            ),
            "sql engineers": SearchIntent(
                must_have=["SQL"],
                statuses=["engineering_cycle"],
                said=[Said(item="engineering_cycle", words="engineers")],
            ),
        }
    )
    h = as_recruiter("gold@example.com")
    q = "SQL, Java is a plus"
    async with client(app, llm) as c:
        r = (await c.get("/internal/recruit/students", params={"q": q}, headers=h)).json()
        assert r["read"] == "model" and llm.calls == 1
        assert {k: r["reading"][k] for k in ("q", "must", "nice", "relaxed")} == {
            "q": q,
            "must": ["SQL"],
            "nice": ["Java"],
            "relaxed": False,
        }
        first = r["students"][0]["match"]
        assert (first["must"], first["must_had"], first["nice"], first["nice_had"]) == (1, 1, 1, 1)
        assert [m["state"] for m in r["students"][-1]["match"]["skills"]] == ["has", "missing"]  # a Python student

        # The page sends the reading back, edited (Java made a must-have): no model call, Java students first.
        edited = {"q": q, "rq": q, "must": ["SQL", "Java"], "nice": []}
        r = (await c.get("/internal/recruit/students", params=edited, headers=h)).json()
        assert r["read"] == "edited" and llm.calls == 1
        assert r["reading"]["must"] == ["SQL", "Java"]
        # Where the words were read from comes back from the kept reading, without asking the model.
        assert r["reading"]["said"] == [{"item": "SQL", "words": "SQL"}, {"item": "Java", "words": "Java"}]
        # A chip removed takes its words with it.
        r = (await c.get("/internal/recruit/students", params={**edited, "must": ["SQL"]}, headers=h)).json()
        assert r["reading"]["said"] == [{"item": "SQL", "words": "SQL"}] and llm.calls == 1
        assert {s["job_id"] for s in r["students"][:5]} == {str(jobs[f"s{i}"]) for i in range(5, 10)}
        # New words are read again: the reading sent was for other words.
        r = (await c.get("/internal/recruit/students", params={**edited, "q": "SQL engineers"}, headers=h)).json()
        assert r["read"] == "model" and llm.calls == 2
        # What a search says the students study becomes a tick, not part of the reading.
        assert r["filters"]["status"] == ["engineering_cycle"] and "statuses" not in r["reading"]
        assert r["reading"]["said"] == [{"item": "engineering_cycle", "words": "engineers"}]  # underlined as its tick
        # Every chip removed: still a search for those words, ordered by closeness only, nobody left out.
        r = (await c.get("/internal/recruit/students", params={"q": q, "rq": q}, headers=h)).json()
        assert r["read"] == "edited" and r["count"] == 10 and r["reading"]["must"] == [] and llm.calls == 2


async def test_a_language_asked_ranks_by_level_and_shows_on_each_card(app):
    """2026-10-28: "must be able to speak English C1" found nothing to read; it ranks by the level spoken now, and
    nobody is left out."""
    from tests.test_retrieval import add_student, profile, unit

    levels = {
        "c2": {"cefr": "C2"},
        "fluent": {"proficiency": "fluent"},
        "b2": {"cefr": "B2"},
        "unstated": {},
        "none": None,
    }
    jobs = {}
    for i, (name, level) in enumerate(levels.items()):
        prof = profile(f"Speaker{i} {name.title()}", skills=["SQL"])
        prof["languages"] = [] if level is None else [{"language": "Anglais", "code": "en", **level}]
        jobs[name] = await add_student(app, f"google:speaker{i}", prof, unit(1.0, 0.1 * (4 - i)))  # "none" closest
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 100)
    q = "must be able to speak English C1"
    llm = ScriptedLLM(
        {
            normalize_query(q): SearchIntent(
                languages=[Spoken(language="English", code="en", cefr="C1", words="English C1")],
                said=[Said(item="English", words="English C1")],
            )
        }
    )
    h = as_recruiter("gold@example.com")
    async with client(app, llm) as c:
        r = (await c.get("/internal/recruit/students", params={"q": q}, headers=h)).json()
        assert r["read"] == "model" and r["count"] == 5
        assert r["reading"]["languages"] == [
            {
                "label": "English C1",
                "sent": "en:English C1",
                "language": "English",
                "code": "en",
                "cefr": "C1",
                "proficiency": None,
                "required": True,
                "words": "English C1",
            }
        ]
        assert r["having"] == {"English C1": 2}
        order = [s["job_id"] for s in r["students"]]
        assert set(order[:2]) == {str(jobs["c2"]), str(jobs["fluent"])} and order[-1] == str(jobs["none"])
        assert order.index(str(jobs["b2"])) < order.index(str(jobs["unstated"]))
        marks = {s["job_id"]: s["match"]["languages"][0] for s in r["students"]}
        assert {k: marks[str(v)]["state"] for k, v in jobs.items()} == {
            "c2": "has",
            "fluent": "has",
            "b2": "below",
            "unstated": "unstated",
            "none": "missing",
        }
        assert marks[str(jobs["b2"])]["as"] == "B2" and r["students"][0]["match"]["skills"] == []

        # Sent back as a plus, then typed by hand without a code: the pool's CVs give "Anglais" its code.
        for lang in ({"lang_nice": ["en:English C1"]}, {"lang": ["Anglais C1"]}):
            r = (await c.get("/internal/recruit/students", params={"q": q, "rq": q, **lang}, headers=h)).json()
            assert r["read"] == "edited" and llm.calls == 1 and r["count"] == 5
            assert r["reading"]["languages"][0]["code"] == "en"
            assert r["reading"]["languages"][0]["required"] == ("lang" in lang)
            assert r["students"][-1]["job_id"] == str(jobs["none"])


async def test_relaxed_searches_and_empty_ones_say_what_would_find_someone(app):
    await ten_students(app)
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 100)
    h = as_recruiter("gold@example.com")
    async with client(app, None) as c:
        both = {"q": "", "rq": "", "must": ["Python", "Java"]}
        r = (await c.get("/internal/recruit/students", params=both, headers=h)).json()
        assert r["reading"]["relaxed"] is True  # nobody knows both
        assert sorted((x["skill"], x["count"]) for x in r["if_plus"]) == [("Java", 5), ("Python", 5)]
        assert r["without"] == []
        # Each skill asked says how many have it (its chip), and how many have every must-have.
        assert r["having"] == {"Python": 5, "Java": 5} and r["with_all"] == 0
        r = (
            await c.get(
                "/internal/recruit/students", params={"q": "", "rq": "", "must": ["SQL"], "nice": ["Java"]}, headers=h
            )
        ).json()
        assert r["having"] == {"SQL": 10, "Java": 5} and r["with_all"] == 10

        # Nobody in Sousse and at ENIS: each, dropped, would find someone.
        r = (
            await c.get(
                "/internal/recruit/students",
                params={"q": "", "rq": "", "place": ["Sousse"], "school": ["enis"]},
                headers=h,
            )
        ).json()
        assert r["count"] == 0
        assert {(x["kind"], x["value"], x["count"]) for x in r["without"]} == {("place", "Sousse", 5)}
        # Facets count what every other filter keeps, their own ticks aside.
        r = (await c.get("/internal/recruit/students", params={"school": ["enis"]}, headers=h)).json()
        assert r["count"] == 5 and r["facets"]["school"] == {"enis": 5, "insat": 5}
        assert r["facets"]["skill"]["SQL"] == 5


async def test_suggestions_and_matches_stay_within_the_pool(app):
    jobs = await ten_students(app)
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 30)  # s0, s1, s2: Python and SQL
    h = as_recruiter("gold@example.com")
    async with client(app, None) as c:
        assert (await c.get("/internal/recruit/skills", params={"prefix": "py"}, headers=h)).json() == {
            "skills": ["Python"]
        }
        # Java is in the database, not in this pool: never suggested.
        assert (await c.get("/internal/recruit/skills", params={"prefix": "ja"}, headers=h)).json() == {"skills": []}

        r = (await c.get("/internal/recruit/students", params={"q": "", "rq": "", "must": ["Java"]}, headers=h)).json()
        assert r["count"] == 3 and r["if_plus"] == [] and sum(r["facets"]["school"].values()) == 3
        assert "percent" not in json.dumps(r) and "axis 0" not in json.dumps(r)

        r = await c.get(f"/internal/recruit/students/{jobs['s0']}", params={"must": ["Python"]}, headers=h)
        assert r.json()["match"]["must_had"] == 1
        assert (
            await c.get(f"/internal/recruit/students/{jobs['s9']}", params={"must": ["Java"]}, headers=h)
        ).status_code == 404
