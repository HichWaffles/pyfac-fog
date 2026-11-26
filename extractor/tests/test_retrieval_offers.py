"""pyfac-retrieval's offers (migration 0015): a recruiter sees their sponsor's documents and offers only, an offer
ranks the sponsor's pool like a search (must-haves first), corrections replace what the reading asks for, a hidden
document is gone, and an upload is handed to the orchestrator and recorded."""

from __future__ import annotations

import uuid

import httpx
import numpy as np
import pytest
from retrieval.app import create_app

from tests.test_retrieval import (
    ADMIN_SECRET,
    SECRET,
    AxisEmbedder,
    add_sponsor,
    as_recruiter,
    set_tier,
    ten_students,
    unit,
)

pytestmark = pytest.mark.postgres


async def add_book(app, sponsor_id: int | None, offers: list[dict]) -> tuple[uuid.UUID, list[uuid.UUID]]:
    job_id = uuid.uuid4()
    async with app.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO jobs(id, source, status, profile, pipeline_version, source_sha256, blob_key,
            content_type, size_bytes, deadline_at, completed_at) VALUES($1,'recruit','completed','offers','test',$2,$3,
            'text/plain',10,now(),now())""",
            job_id,
            "0" * 64,
            f"clean/{job_id}.txt",
        )
        book = await conn.fetchval(
            """INSERT INTO offer_books(job_id, sponsor_id, uploaded_by, filename)
                                      VALUES($1,$2,'gold@example.com','Book.pdf') RETURNING id""",
            job_id,
            sponsor_id,
        )
        ids = []
        for i, o in enumerate(offers, 1):
            ids.append(
                await conn.fetchval(
                    """INSERT INTO offers(job_id, position, ref, title, organization, data, model, vec)
                   VALUES($1,$2,$3,$4,'ACME',$5,'fake-embed',$6) RETURNING id""",
                    job_id,
                    i,
                    f"{i:02d}",
                    o["title"],
                    {
                        "title": o["title"],
                        "role": o.get("role"),
                        "summary": o.get("summary", "A project for students."),
                        "requirements": o.get("requirements", []),
                        "topics": o.get("topics", []),
                        "contract": o.get("contract", "pfe"),
                    },
                    np.array(o["vec"], dtype=np.float32),
                )
            )
    return book, ids


def client(app, **kw) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=create_app(app.pool, app.blobs, AxisEmbedder(), recruit_secret=SECRET, admin_secret=ADMIN_SECRET, **kw)
        ),
        base_url="http://retrieval",
    )


async def test_offers_rank_the_pool_and_stay_with_their_sponsor(app):
    jobs = await ten_students(app)  # s5–s9 know Java; s0 closest to axis 0
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await add_sponsor(app, 2, "Other Co", "GOLD", "axis 0", "other@example.com")
    await set_tier(app, "GOLD", 100)
    book, [java_offer, plain_offer] = await add_book(
        app,
        1,
        [
            {
                "title": "Java backend PFE",
                "role": "Software Engineer",
                "vec": unit(1),
                "requirements": [{"skill": "Java", "level": "must", "quote": "Java"}],
            },
            {"title": "Anything", "vec": unit(1, 0)},
        ],
    )
    h = as_recruiter("gold@example.com")
    async with client(app) as c:
        r = (await c.get("/internal/recruit/offers", headers=h)).json()
        assert [b["filename"] for b in r["books"]] == ["Book.pdf"]
        assert [o["title"] for o in r["books"][0]["offers"]] == ["Java backend PFE", "Anything"]
        assert r["books"][0]["offers"][0]["wants"] == {"must": ["Java"], "nice": [], "topics": [], "stressed": []}
        # Another sponsor's recruiter sees none of it.
        assert (await c.get("/internal/recruit/offers", headers=as_recruiter("other@example.com"))).json()[
            "books"
        ] == []
        assert (
            await c.get(f"/internal/recruit/offers/{java_offer}", headers=as_recruiter("other@example.com"))
        ).status_code == 404

        # Java first (s5–s9), the others after: a must-have ranks, it doesn't filter.
        r = (await c.get(f"/internal/recruit/offers/{java_offer}/students", headers=h)).json()
        ids = [s["job_id"] for s in r["students"]]
        assert r["count"] == 10 and set(ids[:5]) == {str(jobs[f"s{i}"]) for i in range(5, 10)}
        # The order only: no counts, no reasons per student.
        assert not {"with_all", "relaxed", "dropped", "understood"} & set(r) and "matched" not in r["students"][0]
        # An offer with no skills ranks by its vector: closest to axis 0 first.
        r = (await c.get(f"/internal/recruit/offers/{plain_offer}/students", headers=h)).json()
        assert r["students"][0]["job_id"] == str(jobs["s0"])

        # Corrections: Python instead of Java; then back to the reading.
        r = (
            await c.put(
                f"/internal/recruit/offers/{java_offer}/wants",
                headers=h,
                json={"must": ["Python"], "nice": [], "topics": []},
            )
        ).json()
        assert r["wants"]["must"] == ["Python"] and r["edited"] is True
        r = (await c.get(f"/internal/recruit/offers/{java_offer}/students", headers=h)).json()
        assert set(s["job_id"] for s in r["students"][:5]) == {str(jobs[f"s{i}"]) for i in range(5)}
        r = (await c.delete(f"/internal/recruit/offers/{java_offer}/wants", headers=h)).json()
        assert r["wants"]["must"] == ["Java"] and r["edited"] is False

        assert (
            await c.delete(f"/internal/recruit/offers/books/{book}", headers=as_recruiter("other@example.com"))
        ).status_code == 404
        assert (await c.delete(f"/internal/recruit/offers/books/{book}", headers=h)).json() == {"hidden": True}
        assert (await c.get("/internal/recruit/offers", headers=h)).json()["books"] == []
    actions = [
        r["action"]
        for r in await app.pool.fetch(
            "SELECT action FROM recruit_events WHERE recruiter = 'gold@example.com' ORDER BY id"
        )
    ]
    assert {"offer_match", "offer_edit", "offer_hide"} <= set(actions)


async def test_a_pfe_ranks_third_year_students_unless_told_otherwise(app):
    """The user, 2026-11-02: a PFE book is for 3rd-year students; the recruiter can pick other years or every year.
    Students whose CV gives no year stay, after the others. The students page filters by year too."""
    jobs = await ten_students(app)
    years = {"s0": 2, "s1": 3, "s2": 3, "s3": 1, "s5": 3}  # the others: no year on their CV
    for s, n in years.items():
        await app.pool.execute(
            """UPDATE profiles SET profile = jsonb_set(profile, '{metadata,study_year}', to_jsonb($2::int))
                                  WHERE job_id = $1""",
            jobs[s],
            n,
        )
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 100)
    _, [pfe, job] = await add_book(
        app, 1, [{"title": "A PFE", "vec": unit(1, 0)}, {"title": "A job", "vec": unit(1, 0), "contract": "job"}]
    )
    h = as_recruiter("gold@example.com")
    ids = lambda r: [s["job_id"] for s in r["students"]]  # noqa: E731
    third = {str(jobs[s]) for s in ("s1", "s2", "s5")}
    unknown = {str(jobs[f"s{i}"]) for i in (4, 6, 7, 8, 9)}
    async with client(app) as c:
        r = (await c.get(f"/internal/recruit/offers/{pfe}/students", headers=h)).json()
        assert r["year"] == {"kept": ["3"], "preset": True, "counts": {"3": 3, "2": 1, "1": 1}, "unknown": 5}
        assert set(ids(r)[:3]) == third and set(ids(r)[3:]) == unknown and r["count"] == 8
        assert r["students"][0]["study_year"] == 3

        r = (
            await c.get(f"/internal/recruit/offers/{pfe}/students", headers=h, params={"year": ["any", "1", "2"]})
        ).json()
        assert r["year"]["kept"] == ["1", "2"] and not r["year"]["preset"]
        assert set(ids(r)[:2]) == {str(jobs["s0"]), str(jobs["s3"])} and r["count"] == 7
        r = (await c.get(f"/internal/recruit/offers/{pfe}/students", headers=h, params={"year": "any"})).json()
        assert r["year"]["kept"] == [] and r["count"] == 10

        r = (await c.get(f"/internal/recruit/offers/{job}/students", headers=h)).json()
        assert r["year"]["kept"] == [] and r["count"] == 10, "not a PFE: every year"

        r = (await c.get("/internal/recruit/students", headers=h, params={"year": "3"})).json()
        assert {s["job_id"] for s in r["students"]} == third and r["filters"]["year"] == ["3"]
        assert r["facets"]["year"] == {"3": 3, "2": 1, "1": 1}

    # A student who says they have graduated has no year, whatever their CV's dates. (A service started afresh: the
    # one above holds the candidates it loaded until its next check.)
    await app.pool.execute(
        """UPDATE profiles SET profile = jsonb_set(profile, '{metadata,academic_status}', '"graduate"')
                              WHERE job_id = $1""",
        jobs["s5"],
    )
    async with client(app) as c:
        r = (await c.get("/internal/recruit/students", headers=h, params={"year": "3"})).json()
        assert {s["job_id"] for s in r["students"]} == third - {str(jobs["s5"])}


async def test_upload_goes_to_the_orchestrator_and_is_recorded(app, monkeypatch):
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    job_id = uuid.uuid4()
    seen = {}

    async def orchestrator(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = request.content
        async with app.pool.acquire() as conn:  # what the orchestrator's submit would have created
            await conn.execute(
                """INSERT INTO jobs(id, source, status, profile, pipeline_version, source_sha256, blob_key,
                content_type, size_bytes, deadline_at) VALUES($1,'recruit','queued','offers','test',$2,'q','text/plain',
                10,now())""",
                job_id,
                "0" * 64,
            )
        return httpx.Response(202, json={"job_id": str(job_id), "status": "queued"})

    h = as_recruiter("gold@example.com")
    test_client = client(app, orchestrator_url="http://orchestrator", orchestrator_key="k")
    real = httpx.AsyncClient  # the service's own client to the orchestrator, stubbed
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real(
            transport=httpx.MockTransport(orchestrator), **{k: v for k, v in kw.items() if k != "transport"}
        ),
    )
    async with test_client as c:
        r = await c.post(
            "/internal/recruit/offers", headers=h, data={"text": "Stage PFE Flutter à Sfax", "name": "Flutter PFE"}
        )
        assert r.status_code == 200, r.text
        assert seen["auth"] == "Bearer k" and b'name="profile"\r\n\r\noffers' in seen["body"]
        books = (await c.get("/internal/recruit/offers", headers=h)).json()["books"]
        assert books[0]["filename"] == "Flutter PFE" and books[0]["status"] == "queued"
        assert (await c.post("/internal/recruit/offers", headers=h, data={})).status_code == 400
    monkeypatch.setattr(httpx, "AsyncClient", real)
    async with client(app) as c:  # not set up: no orchestrator configured
        assert (await c.post("/internal/recruit/offers", headers=h, data={"text": "x"})).status_code == 503


async def test_deleting_a_document_still_being_read_erases_its_job(app, monkeypatch):
    """A document deleted before its reading ends is erased by the orchestrator (2026-10-31: two deleted PFE books
    kept retrying until they stalled); a read one is only hidden, its offers kept behind it."""
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    read, _ = await add_book(app, 1, [{"title": "Done", "vec": unit(1)}])
    reading, _ = await add_book(app, 1, [])
    reading_job = await app.pool.fetchval("SELECT job_id FROM offer_books WHERE id = $1", reading)
    await app.pool.execute("UPDATE jobs SET status = 'running', completed_at = NULL WHERE id = $1", reading_job)
    erased = []

    async def orchestrator(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE" and request.headers.get("authorization") == "Bearer k"
        job_id = uuid.UUID(request.url.path.rsplit("/", 1)[1])
        erased.append(job_id)
        await app.erase_job(job_id)  # what the orchestrator's DELETE does
        return httpx.Response(204)

    h = as_recruiter("gold@example.com")
    test_client = client(app, orchestrator_url="http://orchestrator", orchestrator_key="k")
    real = httpx.AsyncClient  # the service's own client to the orchestrator, stubbed
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real(
            transport=httpx.MockTransport(orchestrator), **{k: v for k, v in kw.items() if k != "transport"}
        ),
    )
    async with test_client as c:
        assert (await c.delete(f"/internal/recruit/offers/books/{reading}", headers=h)).json() == {"hidden": True}
        assert (await c.delete(f"/internal/recruit/offers/books/{read}", headers=h)).json() == {"hidden": True}
        assert (await c.delete(f"/internal/recruit/offers/books/{reading}", headers=h)).status_code == 404
    assert erased == [reading_job]
    assert await app.pool.fetchval("SELECT count(*) FROM jobs WHERE id = $1", reading_job) == 0
    assert await app.pool.fetchval("SELECT hidden_at IS NOT NULL FROM offer_books WHERE id = $1", read)
    assert (
        await app.pool.fetchval("SELECT count(*) FROM offers o JOIN offer_books b USING (job_id) WHERE b.id = $1", read)
        == 1
    )
