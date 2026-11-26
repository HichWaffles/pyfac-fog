"""PFE books students see (migration 0030): a book is public or private; an admin's upload is public, a recruiter's
private until switched; a recruiter switches only their sponsor's books; students get the public, read books only,
ranked for their resume when they have one, and a public book's original file."""

from __future__ import annotations

import uuid

import httpx
import pytest
from retrieval.app import create_app

from tests.test_retrieval import (
    ADMIN_SECRET,
    SECRET,
    AxisEmbedder,
    add_sponsor,
    as_admin,
    as_recruiter,
    ten_students,
    unit,
)
from tests.test_retrieval_offers import add_book

pytestmark = pytest.mark.postgres

MATCH = "match-secret"
SITE = {"Authorization": f"Bearer {MATCH}"}


def client(app, **kw) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=create_app(
                app.pool,
                app.blobs,
                AxisEmbedder(),
                recruit_secret=SECRET,
                admin_secret=ADMIN_SECRET,
                match_secret=MATCH,
                **kw,
            )
        ),
        base_url="http://retrieval",
    )


async def test_private_until_public_and_only_by_its_sponsor(app):
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await add_sponsor(app, 2, "Other Co", "GOLD", "axis 0", "other@example.com")
    book, _ = await add_book(app, 1, [{"title": "Java backend PFE", "vec": unit(1)}])
    h = as_recruiter("gold@example.com")
    async with client(app) as c:
        assert (await c.get("/internal/recruit/offers", headers=h)).json()["books"][0]["public"] is False
        assert (await c.get("/internal/books", headers=SITE)).json() == {"ranked": False, "books": []}
        # Another sponsor's recruiter can't switch it.
        r = await c.put(
            f"/internal/recruit/offers/books/{book}/public",
            headers=as_recruiter("other@example.com"),
            json={"public": True},
        )
        assert r.status_code == 404
        assert (
            await c.put(f"/internal/recruit/offers/books/{book}/public", headers=h, json={"public": True})
        ).json() == {"public": True}
        listed = (await c.get("/internal/recruit/offers", headers=h)).json()["books"][0]
        assert listed["public"] is True and listed["public_by"] == "gold@example.com"
        r = (await c.get("/internal/books", headers=SITE)).json()
        assert [b["sponsor"] for b in r["books"]] == ["Gold Co"] and r["books"][0]["offers"][0][
            "title"
        ] == "Java backend PFE"
        # Nothing about who uploaded it.
        assert "uploaded_by" not in r["books"][0] and "public_by" not in r["books"][0]
        # An admin switches it back from the admin app.
        assert (
            await c.put(f"/internal/admin/offers/books/{book}/public", headers=as_admin(), json={"public": False})
        ).json() == {"public": False}
        assert (await c.get("/internal/books", headers=SITE)).json()["books"] == []
        # The students' list needs the match secret.
        assert (await c.get("/internal/books")).status_code == 401
    actions = [r["action"] for r in await app.pool.fetch("SELECT action FROM recruit_events ORDER BY id")]
    assert actions.count("offer_visibility") == 2


async def test_students_see_public_read_books_ranked_for_their_resume(app):
    jobs = await ten_students(app)  # s0–s4 know Python, s5–s9 Java; s0 closest to axis 0
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await add_sponsor(app, 2, "Silver Co", "SILVER", "axis 1")
    java, _ = await add_book(
        app,
        1,
        [
            {"title": "Plain", "vec": unit(0, 1)},
            {
                "title": "Java PFE",
                "vec": unit(1, 0),
                "requirements": [{"skill": "Java", "level": "must", "quote": "Java"}],
            },
        ],
    )
    python, _ = await add_book(
        app,
        2,
        [
            {
                "title": "Python PFE",
                "vec": unit(1, 0),
                "requirements": [{"skill": "Python", "level": "must", "quote": "Python"}],
            }
        ],
    )
    private, _ = await add_book(app, 2, [{"title": "Private one", "vec": unit(1, 0)}])
    reading, _ = await add_book(app, 2, [])
    await app.pool.execute("UPDATE offer_books SET public = true WHERE id = ANY($1::uuid[])", [java, python, reading])
    async with client(app) as c:
        # Nobody named: newest first, each book in its own order.
        r = (await c.get("/internal/books", headers=SITE)).json()
        assert r["ranked"] is False and [b["id"] for b in r["books"]] == [str(python), str(java)]
        assert [o["title"] for o in r["books"][1]["offers"]] == ["Plain", "Java PFE"] and "score" not in r["books"][1][
            "offers"
        ][0]
        assert r["books"][1]["offers"][1]["must"] == ["Java"]
        # s0 (Python, on axis 0): the Python book first, then in the Java book the offer closest to axis 0 first.
        r = (await c.get("/internal/books", headers=SITE, params={"student_id": "google:0"})).json()
        assert r["ranked"] is True and [b["id"] for b in r["books"]] == [str(python), str(java)]
        assert r["books"][0]["offers"][0]["matched_skills"] == ["Python"]
        assert [o["title"] for o in r["books"][1]["offers"]] == ["Java PFE", "Plain"]
        # s9 (Java, on axis 1): the Java book first, its offer on axis 1 ("Plain", no skills asked) ahead.
        r = (await c.get("/internal/books", headers=SITE, params={"student_id": "google:9"})).json()
        assert r["books"][0]["id"] == str(java) and [o["title"] for o in r["books"][0]["offers"]] == [
            "Plain",
            "Java PFE",
        ]
        assert r["books"][0]["offers"][1]["matched_skills"] == ["Java"]
        # A student without a reviewed resume: the same as nobody named.
        assert (await c.get("/internal/books", headers=SITE, params={"student_id": "google:none"})).json()[
            "ranked"
        ] is False
    assert jobs


async def test_a_public_books_file_and_the_admins_uploads(app, monkeypatch):
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    book, _ = await add_book(app, 1, [{"title": "A PFE", "vec": unit(1)}])
    job_id = await app.pool.fetchval("SELECT job_id FROM offer_books WHERE id = $1", book)
    await app.pool.execute(
        "UPDATE jobs SET content_type = 'application/pdf', blob_key = $2 WHERE id = $1", job_id, f"clean/{job_id}.pdf"
    )
    await app.blobs.put(f"clean/{job_id}.pdf", b"%PDF-1.7 book")
    async with client(app) as c:
        assert (await c.get(f"/internal/books/{book}/file", headers=SITE)).status_code == 404  # private
        await app.pool.execute("UPDATE offer_books SET public = true WHERE id = $1", book)
        r = await c.get(f"/internal/books/{book}/file", headers=SITE)
        assert r.status_code == 200 and r.content == b"%PDF-1.7 book" and "Book.pdf" in r.headers["content-disposition"]
        assert (await c.get(f"/internal/books/{uuid.uuid4()}/file", headers=SITE)).status_code == 404

    # An admin's upload for a sponsor: public at once, the sponsor's book; a recruiter's: private.
    queued = []

    async def orchestrator(request: httpx.Request) -> httpx.Response:
        new = uuid.uuid4()
        queued.append(new)
        await app.pool.execute(
            """INSERT INTO jobs(id, source, status, profile, pipeline_version, source_sha256, blob_key,
            content_type, size_bytes, deadline_at) VALUES($1,'recruit','queued','offers','test',$2,'q','text/plain',
            10,now())""",
            new,
            "0" * 64,
        )
        return httpx.Response(202, json={"job_id": str(new), "status": "queued"})

    real = httpx.AsyncClient
    test_client = client(app, orchestrator_url="http://orchestrator", orchestrator_key="k")
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real(
            transport=httpx.MockTransport(orchestrator), **{k: v for k, v in kw.items() if k != "transport"}
        ),
    )
    async with test_client as c:
        r = await c.post(
            "/internal/admin/sponsors/1/offers", headers=as_admin(), data={"text": "Stage PFE", "name": "Book 2"}
        )
        assert r.status_code == 200, r.text
        assert (
            await c.post("/internal/admin/sponsors/9/offers", headers=as_admin(), data={"text": "x"})
        ).status_code == 404
        r = await c.post(
            "/internal/recruit/offers", headers=as_recruiter("gold@example.com"), data={"text": "Stage", "name": "Mine"}
        )
        assert r.status_code == 200
        books = {
            b["filename"]: b
            for b in (await c.get("/internal/admin/sponsors/1/offers", headers=as_admin())).json()["books"]
        }
        assert books["Book 2"]["public"] is True and books["Book 2"]["sponsor_id"] == 1
        assert books["Mine"]["public"] is False
        assert (await c.delete(f"/internal/admin/offers/books/{books['Book 2']['id']}", headers=as_admin())).json() == {
            "hidden": True
        }
        assert "Book 2" not in {
            b["filename"]
            for b in (await c.get("/internal/admin/sponsors/1/offers", headers=as_admin())).json()["books"]
        }
