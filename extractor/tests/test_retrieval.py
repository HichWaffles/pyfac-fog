"""pyfac-retrieval (retrieval/app.py) against the dev Postgres: recruiters see only their sponsor's pool (the tier's
share, closest first to the admin-only description), search and download only within it, and every read is recorded;
plus the pyfac_retrieval / pyfac_admin grants of migration 0011."""

from __future__ import annotations

import datetime as dt
import io
import math
import secrets
import uuid
import zipfile

import asyncpg
import httpx
import numpy as np
import pytest
from retrieval.app import create_app, safe_filename

from tests.test_orchestrator_flow import TEST_DSN

pytestmark = pytest.mark.postgres
NOW = dt.datetime.now(dt.UTC)
DIM = 256
SECRET, ADMIN_SECRET = "recruit-secret", "admin-secret"


def unit(*weights: float) -> list[float]:
    """A unit vector whose first coordinates are `weights`: students closer to (1, 0) are closer to a sponsor
    described by "axis 0"."""
    v = np.zeros(DIM, dtype=np.float32)
    v[: len(weights)] = weights
    return list(v / np.linalg.norm(v))


class AxisEmbedder:
    """Embeds "axis N" as the unit vector N, and anything else as axis 1. Counts its calls."""

    model_id = "fake-embed"
    dim = DIM

    def __init__(self) -> None:
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        out = []
        for t in texts:
            axis = int(t.split()[1]) if t.startswith("axis ") else 1
            out.append(unit(*([0.0] * axis + [1.0])))
        return out


def profile(name: str, *, skills: list[str], school: str = "ENIS", headline: str | None = None) -> dict:
    first, last = name.split(" ", 1)
    return {
        "metadata": {
            "contact": {
                "full_name": name,
                "first_name": first,
                "last_name": last,
                "email": f"{first.lower()}@example.com",
            },
            "headline": headline,
            "academic_status": "engineering_cycle",
            "institution": school,
            "establishment": school.lower(),
        },
        "skills": [
            {"name": s, "kind": "technology", "strength": 1 - i / 10, "evidence_count": 1} for i, s in enumerate(skills)
        ],
        "experiences": [],
        "education": [{"institution": school, "degree": "Engineering Diploma"}],
        "languages": [{"language": "English", "cefr": "B2"}],
    }


async def add_student(
    app, student: str, prof: dict, vec: list[float], *, model: str = "fake-embed", completed_at: dt.datetime = NOW
) -> uuid.UUID:
    job_id = uuid.uuid4()
    key = f"clean/{job_id}.pdf"
    await app.blobs.put(key, b"%PDF-1.7 " + student.encode())
    async with app.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO jobs(id, source, client_ref, status, pipeline_version, source_sha256, blob_key,
            content_type, size_bytes, deadline_at, completed_at) VALUES($1,'pyfac-site',$2,'completed','test',$3,$4,
            'application/pdf',100,now(),$5)""",
            job_id,
            student,
            "0" * 64,
            key,
            completed_at,
        )
        await conn.execute("INSERT INTO profiles(job_id, profile) VALUES($1, $2)", job_id, prof)
        await conn.execute(
            "INSERT INTO embeddings(job_id, kind, ref, model, vec) VALUES($1,'candidate','',$2,$3)",
            job_id,
            model,
            np.array(vec, dtype=np.float32),
        )
    return job_id


async def add_sponsor(app, sponsor_id: int, name: str, tier: str, description: str, *recruiters: str) -> None:
    async with app.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO recruit_sponsors(sponsor_id, name, tier, description, updated_by)
                              VALUES($1,$2,$3,$4,'admin@example.com')""",
            sponsor_id,
            name,
            tier,
            description,
        )
        for email in recruiters:
            await conn.execute(
                "INSERT INTO recruiters(email, sponsor_id, added_by) VALUES($1,$2,'admin@example.com')",
                email,
                sponsor_id,
            )


async def set_tier(app, tier: str, percent: float) -> None:
    await app.pool.execute(
        """INSERT INTO recruit_tiers(tier, pool_percent, updated_by) VALUES($1,$2,'admin@example.com')
                              ON CONFLICT (tier) DO UPDATE SET pool_percent = $2""",
        tier,
        percent,
    )


def client(app, embedder) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=create_app(
                app.pool,
                app.blobs,
                embedder,
                recruit_secret=SECRET,
                admin_secret=ADMIN_SECRET,
                admin_emails=frozenset({"Owner@example.com"}),
            )
        ),
        base_url="http://retrieval",
    )


def as_recruiter(email: str) -> dict:
    return {"Authorization": f"Bearer {SECRET}", "X-Recruiter-Email": email}


def as_admin() -> dict:
    return {"Authorization": f"Bearer {ADMIN_SECRET}", "X-Admin-Email": "admin@example.com"}


async def ten_students(app) -> dict[str, uuid.UUID]:
    """Ten students, s0 closest to axis 0 and s9 furthest; s0–s4 know Python, s5–s9 Java."""
    jobs = {}
    for i in range(10):
        angle = i * (math.pi / 2) / 9
        skills = ["Python", "SQL"] if i < 5 else ["Java", "SQL"]
        jobs[f"s{i}"] = await add_student(
            app,
            f"google:{i}",
            profile(f"Student{i} Last{i}", skills=skills, school="ENIS" if i % 2 else "INSAT"),
            unit(math.cos(angle), math.sin(angle)),
        )
    return jobs


async def test_pool_is_the_tiers_share_closest_to_the_description(app):
    jobs = await ten_students(app)
    await add_student(app, "google:other-model", profile("Other Model", skills=["Python"]), unit(1), model="another")
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await add_sponsor(app, 2, "Bronze Co", "BRONZE", "axis 1", "bronze@example.com")
    await set_tier(app, "GOLD", 30)
    embedder = AxisEmbedder()
    async with client(app, embedder) as c:
        # BRONZE has no share yet: its recruiters see nobody (and nothing says why).
        r = await c.get("/internal/recruit/students", headers=as_recruiter("bronze@example.com"))
        assert r.status_code == 200 and r.json()["count"] == 0 and r.json()["students"] == []

        r = await c.get("/internal/recruit/students", headers=as_recruiter("gold@example.com"))
        body = r.json()
        # 30 % of the 10 students embedded by the sponsor's model, closest to axis 0 first.
        assert [s["job_id"] for s in body["students"]] == [str(jobs[f"s{i}"]) for i in range(3)]
        assert body["pool"] == 3
        # Nothing about the pool's making reaches the recruiter: no closeness, no share, no description.
        text = r.text
        assert "closeness" not in text and "axis 0" not in text and "percent" not in text
        assert embedder.calls == 1
        await c.get("/internal/recruit/students", headers=as_recruiter("gold@example.com"))
        assert embedder.calls == 1  # the description's vector is kept until the description changes

        await set_tier(app, "BRONZE", 20)
        r = await c.get("/internal/recruit/students", headers=as_recruiter("bronze@example.com"))
        assert [s["job_id"] for s in r.json()["students"]] == [str(jobs["s9"]), str(jobs["s8"])]

        # A changed description is embedded again at the next request.
        await app.pool.execute("UPDATE recruit_sponsors SET description = 'axis 1' WHERE sponsor_id = 1")
        r = await c.get("/internal/recruit/students", headers=as_recruiter("gold@example.com"))
        assert [s["job_id"] for s in r.json()["students"]] == [str(jobs[f"s{i}"]) for i in (9, 8, 7)]
        assert embedder.calls == 3

        # The admin app sees the pool with its closeness.
        r = await c.get("/internal/admin/sponsors/1/pool", headers=as_admin())
        body = r.json()
        assert body["total"] == 10 and body["size"] == 3 and body["percent"] == 30
        assert body["members"][0]["closeness"] == pytest.approx(1.0, abs=1e-3)
        assert (
            await c.get("/internal/admin/sponsors/1/pool", headers=as_recruiter("gold@example.com"))
        ).status_code == 401


async def test_search_filters_profile_and_file_stay_inside_the_pool(app):
    jobs = await ten_students(app)
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 60)  # s0–s5: five Python students and s5 (Java)
    async with client(app, AxisEmbedder()) as c:
        h = as_recruiter("gold@example.com")
        # Words as typed rank, they never filter (2026-10-26): s5 first, the rest of the pool after it.
        r = await c.get("/internal/recruit/students", params={"q": "java"}, headers=h)
        ids = [s["job_id"] for s in r.json()["students"]]
        assert ids[0] == str(jobs["s5"]) and set(ids) == {str(jobs[f"s{i}"]) for i in range(6)}  # s6–s9: not in pool
        r = await c.get("/internal/recruit/students", params={"q": "student3 python"}, headers=h)
        assert r.json()["students"][0]["job_id"] == str(jobs["s3"])
        r = await c.get("/internal/recruit/students", params={"skill": "Python", "school": "insat"}, headers=h)
        assert {s["job_id"] for s in r.json()["students"]} == {str(jobs[f"s{i}"]) for i in (0, 2, 4)}
        # Skills are counted within the results (the three Python students at INSAT), never beyond the pool.
        assert r.json()["facets"]["skill"] == {"SQL": 3, "Python": 3}

        r = await c.get(f"/internal/recruit/students/{jobs['s1']}", headers=h)
        assert r.status_code == 200 and r.json()["name"] == "Student1 Last1" and r.json()["has_file"] is True
        assert "closeness" not in r.text
        assert (await c.get(f"/internal/recruit/students/{jobs['s9']}", headers=h)).status_code == 404
        r = await c.get(f"/internal/recruit/students/{jobs['s1']}/file", headers=h)
        assert r.status_code == 200 and r.content == b"%PDF-1.7 google:1"
        assert "Student1%20Last1.pdf" in r.headers["content-disposition"]
        assert (await c.get(f"/internal/recruit/students/{jobs['s9']}/file", headers=h)).status_code == 404


async def test_download_all_is_the_whole_pool(app):
    jobs = await ten_students(app)
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 30)
    async with client(app, AxisEmbedder()) as c:
        h = as_recruiter("gold@example.com")
        r = await c.get("/internal/recruit/download", params={"q": "student9"}, headers=h)  # a search changes nothing
        assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
        z = zipfile.ZipFile(io.BytesIO(r.content))
        assert sorted(z.namelist()) == [
            "CVs/Student0 Last0.pdf",
            "CVs/Student1 Last1.pdf",
            "CVs/Student2 Last2.pdf",
            "students.csv",
        ]
        assert z.read("CVs/Student1 Last1.pdf") == b"%PDF-1.7 google:1"
        table = z.read("students.csv").decode("utf-8-sig")
        assert table.splitlines()[0].startswith("name,email,academic_status") and "student2@example.com" in table
        for _ in range(2):
            assert (await c.get("/internal/recruit/download", headers=h)).status_code == 200
        assert (await c.get("/internal/recruit/download", headers=h)).status_code == 429  # 3 an hour
    assert len(jobs) == 10


async def test_admins_see_every_student_newest_first(app):
    jobs = await ten_students(app)
    summarized = {
        **profile("No Vector", skills=["Go"]),
        "summaries": {"profile": "Final-year student building Go services."},
    }
    no_vector = await add_student(
        app, "google:no-vector", summarized, unit(1), model="another", completed_at=NOW + dt.timedelta(minutes=5)
    )
    await app.pool.execute("DELETE FROM embeddings WHERE job_id = $1", no_vector)
    await app.pool.execute("INSERT INTO admin_users(email, added_by) VALUES('listed@example.com', 'owner@example.com')")
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 10)
    async with client(app, AxisEmbedder()) as c:
        for email in ("owner@example.com", "listed@example.com"):  # bootstrap (any case) and the allowlist
            r = await c.get("/internal/recruit/me", headers=as_recruiter(email))
            assert r.json() == {"email": email, "admin": True, "sponsor": None}
            r = await c.get("/internal/recruit/students", params={"q": "java"}, headers=as_recruiter(email))
            assert r.json()["pool"] == 11 and r.json()["count"] == 11  # words rank, they never filter
            assert {s["job_id"] for s in r.json()["students"][:5]} == {str(jobs[f"s{i}"]) for i in range(5, 10)}
        r = await c.get("/internal/recruit/students", headers=as_recruiter("owner@example.com"))
        first, second = r.json()["students"][:2]
        assert first["job_id"] == str(no_vector)  # newest first, with or without a vector
        assert first["summary"] == "Final-year student building Go services." and second["summary"] is None
        assert (
            await c.get(f"/internal/recruit/students/{jobs['s9']}/file", headers=as_recruiter("listed@example.com"))
        ).status_code == 200
        z = zipfile.ZipFile(
            io.BytesIO((await c.get("/internal/recruit/download", headers=as_recruiter("owner@example.com"))).content)
        )
        assert len([n for n in z.namelist() if n.startswith("CVs/")]) == 11
    rows = await app.pool.fetch("SELECT sponsor_id FROM recruit_events WHERE recruiter = 'owner@example.com'")
    assert rows and all(r["sponsor_id"] is None for r in rows)


async def test_access_is_the_list_and_every_read_is_recorded(app):
    jobs = await ten_students(app)
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 30)
    async with client(app, AxisEmbedder()) as c:
        assert (
            await c.get("/internal/recruit/me", headers={"X-Recruiter-Email": "gold@example.com"})
        ).status_code == 401
        assert (await c.get("/internal/recruit/me", headers=as_recruiter("nobody@example.com"))).status_code == 403
        r = await c.get("/internal/recruit/me", params={"signin": 1}, headers=as_recruiter("GOLD@example.com"))
        assert r.json() == {"email": "gold@example.com", "admin": False, "sponsor": {"id": 1, "name": "Gold Co"}}
        await c.get(f"/internal/recruit/students/{jobs['s0']}", headers=as_recruiter("gold@example.com"))
        # Removed: access ends at the next request.
        await app.pool.execute("DELETE FROM recruiters WHERE email = 'gold@example.com'")
        assert (await c.get("/internal/recruit/students", headers=as_recruiter("gold@example.com"))).status_code == 403
    rows = await app.pool.fetch("SELECT recruiter, action, status, job_id FROM recruit_events ORDER BY id")
    assert [(r["recruiter"], r["action"], r["status"]) for r in rows] == [
        ("nobody@example.com", "denied", 403),
        ("gold@example.com", "signin", 200),
        ("gold@example.com", "profile", 200),
        ("gold@example.com", "denied", 403),
    ]
    assert rows[2]["job_id"] == jobs["s0"]


async def test_a_sponsors_email_domain_lets_its_people_join(app):
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0")
    await add_sponsor(app, 2, "Other Co", "GOLD", "axis 1")
    await app.pool.execute("""INSERT INTO recruit_domains(domain, sponsor_id, workspace_only, added_by)
                              VALUES('gold.example', 1, true, 'a'), ('m365.example', 2, false, 'a')""")
    await app.pool.execute("UPDATE recruit_sponsors SET seat_cap = 2 WHERE sponsor_id = 1")
    await app.pool.execute(
        "INSERT INTO recruit_blocked(email, sponsor_id, blocked_by) VALUES('gone@gold.example', 1, 'a')"
    )

    async def signin(c, email: str, hd: str = ""):
        return await c.get("/internal/recruit/me", params={"signin": 1, "hd": hd}, headers=as_recruiter(email))

    async with client(app, AxisEmbedder()) as c:
        # A personal Google account with the work address (no hd, or another one) does not join a Workspace-only domain.
        assert (await signin(c, "ann@gold.example")).status_code == 403
        assert (await signin(c, "ann@gold.example", "elsewhere.example")).status_code == 403
        r = await signin(c, "Ann@gold.example", "gold.example")
        assert r.json() == {"email": "ann@gold.example", "admin": False, "sponsor": {"id": 1, "name": "Gold Co"}}
        # Only at sign-in, and only that exact domain.
        assert (await c.get("/internal/recruit/me", headers=as_recruiter("bob@gold.example"))).status_code == 403
        assert (await signin(c, "bob@eu.gold.example", "eu.gold.example")).status_code == 403
        assert (await signin(c, "gone@gold.example", "gold.example")).status_code == 403  # removed by an admin
        assert (await signin(c, "bob@gold.example", "gold.example")).status_code == 200
        assert (await signin(c, "cat@gold.example", "gold.example")).status_code == 403  # seat cap of 2
        assert (await signin(c, "bob@gold.example", "gold.example")).status_code == 200  # already in: fine
        # A domain that also takes plain verified addresses (Microsoft 365).
        assert (await signin(c, "dan@m365.example")).json()["sponsor"]["id"] == 2
        # Admins stay admins, whatever their domain.
        await app.pool.execute("INSERT INTO admin_users(email, added_by) VALUES('boss@gold.example', 'a')")
        assert (await signin(c, "boss@gold.example", "gold.example")).json()["admin"] is True
    rows = await app.pool.fetch("SELECT email, via_domain FROM recruiters ORDER BY email")
    assert [(r["email"], r["via_domain"]) for r in rows] == [
        ("ann@gold.example", "gold.example"),
        ("bob@gold.example", "gold.example"),
        ("dan@m365.example", "m365.example"),
    ]
    reasons = await app.pool.fetch("""SELECT recruiter, detail->>'reason' AS reason FROM recruit_events
                                      WHERE action = 'denied' ORDER BY id""")
    assert [(r["recruiter"], r["reason"]) for r in reasons] == [
        ("ann@gold.example", "not a Google Workspace account of the domain"),
        ("ann@gold.example", "not a Google Workspace account of the domain"),
        ("bob@gold.example", None),
        ("bob@eu.gold.example", None),
        ("gone@gold.example", "removed by an admin"),
        ("cat@gold.example", "the sponsor's seat cap is reached"),
    ]
    assert await app.pool.fetchval("SELECT count(*) FROM recruit_events WHERE action = 'joined'") == 3


async def test_roles_of_migration_0011(app):
    await ten_students(app)
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    password = secrets.token_hex(16)
    for role in ("pyfac_retrieval", "pyfac_admin"):
        await app.pool.execute(f"ALTER ROLE {role} LOGIN PASSWORD '{password}'")
    retrieval = await asyncpg.connect(
        TEST_DSN.replace("://resume:resume@", f"://pyfac_retrieval:{password}@"),
        server_settings={"search_path": "resume_extractor,public"},
    )
    admin = await asyncpg.connect(
        TEST_DSN.replace("://resume:resume@", f"://pyfac_admin:{password}@"),
        server_settings={"search_path": "resume_extractor,public"},
    )
    try:
        assert await retrieval.fetchval("SELECT count(*) FROM recruit_resumes") == 10
        await retrieval.execute("UPDATE recruit_sponsors SET vec_model = 'x' WHERE sponsor_id = 1")
        # It adds recruiters only through a sponsor's domain (migration 0026), never changes them otherwise.
        for statement in (
            "UPDATE recruit_sponsors SET description = 'x'",
            "SELECT * FROM profiles",
            "UPDATE recruiters SET sponsor_id = 2",
            "DELETE FROM recruiters",
            "INSERT INTO recruit_domains(domain, sponsor_id, added_by) VALUES('b.c', 1, 'x')",
            "DELETE FROM recruit_blocked",
            "UPDATE recruit_tiers SET pool_percent = 100",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await retrieval.execute(statement)
        await admin.execute("INSERT INTO recruit_tiers(tier, pool_percent, updated_by) VALUES('GOLD', 25, 'a')")
        await admin.execute("INSERT INTO recruiters(email, sponsor_id, added_by) VALUES('new@example.com', 1, 'a')")
        await admin.execute("UPDATE recruit_sponsors SET description = 'axis 2' WHERE sponsor_id = 1")
        await admin.execute("INSERT INTO admin_events(actor, action) VALUES('a', 'test')")
        for statement in (
            "UPDATE recruit_sponsors SET description_vec = NULL",
            "SELECT * FROM recruit_resumes",
            "DELETE FROM admin_events",
            "INSERT INTO recruit_events(recruiter, action, status) " "VALUES('a', 'list', 200)",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await admin.execute(statement)
    finally:
        await retrieval.close()
        await admin.close()


def test_safe_filename():
    assert safe_filename("Hédi Ben Salah") == "Hédi Ben Salah"
    assert safe_filename("../../etc/passwd") == "etcpasswd"
    assert safe_filename("a/b\\c:d*e") == "abcde"
    assert safe_filename("  ") == "student"
