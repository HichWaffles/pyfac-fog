"""The certificates catalogue (orchestrator/certificates.py, migration 0025) and how recruiting reads it
(retrieval/certificates.py): the seed, a name settled once (by a certificate's own names, else by the model), what a
search's certificate asks for, and the skills a certificate attests."""

from __future__ import annotations

from retrieval import certificates as catalogue

from core.llm.base import LLMResult
from orchestrator import certificates
from tests.test_retrieval import add_student, profile, unit


class CertLLM:
    """MS900 is the seed's MS-900; "Kubeflow Pipelines Badge" is new; anything else is not a certificate. The reviewer
    approves only what has skills."""

    model = "fake-llm"
    context_tokens = 16384

    def __init__(self) -> None:
        self.users: list[str] = []

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        if schema is certificates.CertificateReview:
            value = certificates.CertificateReview(reason="Checked.", approve="Skills: (none)" not in user)
            return LLMResult(value=value, input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)
        self.users.append(user)
        name = user.split("\n")[0].removeprefix("The name: ")
        options = user.split("catalogue:\n")[1].splitlines()
        if name.startswith("MS900"):
            number = next(i for i, line in enumerate(options, 1) if "(MS-900)" in line)
            value = certificates.CertificateAnswer(
                reason="MS-900 written without its dash.", verdict="same", same_number=number, same_words="MS900"
            )
        elif name.startswith("Formation Marketing"):  # a broad subject the model takes for a course
            number = next(i for i, line in enumerate(options, 1) if "Digital Marketing" in line)
            value = certificates.CertificateAnswer(
                reason="Digital marketing.", verdict="same", same_number=number, same_words="Formation"
            )
        elif name.startswith("Kubeflow"):
            value = certificates.CertificateAnswer(
                reason="A course badge.",
                verdict="new",
                name="Kubeflow Pipelines Badge",
                issuer="Kubeflow",
                kind="course",
                description="A badge for building ML pipelines with Kubeflow.",
                skills=["Docker", "Kubernetes", "machine learning ops"],
            )
        else:
            value = certificates.CertificateAnswer(reason="A fragment of a line.", verdict="not_a_certificate")
        return LLMResult(value=value, input_tokens=1, output_tokens=1, model=self.model, duration_ms=1)


def certs(*items: tuple[str, str | None]) -> dict:
    p = profile("Cert Holder", skills=["Python"])
    p["certifications"] = [{"name": n, "issuer": i} for n, i in items]
    return p


async def test_the_seed_loads_once_with_its_skills_linked(app):
    assert await certificates.load_seed(app.pool) > 50
    assert await certificates.load_seed(app.pool) == 0  # nothing twice
    row = await app.pool.fetchrow("SELECT status, reviewed_by, kind FROM certificates WHERE id = 'cert:cisco-ccna'")
    assert dict(row) == {"status": "approved", "reviewed_by": "seed", "kind": "exam"}
    # Its skills linked by exact label where the ontology has them (the test DB has the local IT vocabulary only).
    docker = await app.pool.fetchval("""SELECT concept_uri FROM certificate_skills
                                        WHERE certificate = 'cert:kodekloud-docker-absolute-beginner'""")
    assert docker == "custom:it:docker"
    # Its own names settle the names students write.
    key = await app.pool.fetchval("SELECT certificate FROM certificate_names WHERE key = 'az900'")
    assert key == "cert:microsoft-azure-fundamentals"


async def test_names_are_settled_once_by_their_own_names_or_by_the_model(app):
    await add_student(
        app, "google:a", certs(("AZ900", "Microsoft"), ("MS900 certificate", "Microsoft"), ("des", None)), unit(1)
    )
    await add_student(
        app,
        "google:b",
        certs(
            ("MS900 certificate", None), ("Kubeflow Pipelines Badge", "Kubeflow"), ("Formation Marketing Digital", None)
        ),
        unit(1),
    )
    app.llm = CertLLM()
    result = await certificates.run(app, limit=50)
    # AZ900 is one of AZ-900's own names, settled with the seed: never asked. The rest are, most written first.
    # A `same` whose words don't name the certificate ("Formation") is not trusted.
    assert result["names"] == 4 and result["same"] == 1 and result["new"] == 1 and result["not_a_certificate"] == 2
    assert len(app.llm.users) == 4 and app.llm.users[0].startswith("The name: MS900 certificate")
    assert "Written by 2 students." in app.llm.users[0]
    names = {r["key"]: dict(r) for r in await app.pool.fetch("SELECT key, certificate, outcome FROM certificate_names")}
    assert names["ms900 certificate"]["certificate"] == "cert:microsoft-365-fundamentals"
    assert names["des"] == {"key": "des", "certificate": None, "outcome": "not_a_certificate"}
    new = await app.pool.fetchrow("SELECT * FROM certificates WHERE id = 'cert:kubeflow-pipelines-badge'")
    assert new["status"] == "approved" and new["reviewed_by"] == "auto" and new["kind"] == "course"
    skills = {
        r["label"]: r["concept_uri"]
        for r in await app.pool.fetch(
            "SELECT label, concept_uri FROM certificate_skills WHERE certificate = 'cert:kubeflow-pipelines-badge'"
        )
    }
    assert skills["Docker"] == "custom:it:docker" and skills["machine learning ops"] is None
    # Nobody asked twice.
    again = await certificates.propose(app, limit=50)
    assert again["names"] == 0 and len(app.llm.users) == 4


async def test_a_second_call_reviews_new_certificates_and_an_admins_decision_is_final(app):
    await certificates.load_seed(app.pool)
    for cid, skills in (("cert:x-with-skills", ["Docker"]), ("cert:x-without", []), ("cert:x-admin", ["Docker"])):
        async with app.pool.acquire() as conn:
            await certificates._store(
                conn,
                {"id": cid, "name": cid, "issuer": "X", "kind": "course", "description": "A test.", "skills": skills},
                status="proposed",
                reason="test",
                model="fake-llm",
                reviewed_by=None,
            )
    await app.pool.execute("""UPDATE certificates SET status = 'rejected', reviewed_by = 'admin@example.com'
                              WHERE id = 'cert:x-admin'""")
    app.llm = CertLLM()
    assert await certificates.review(app) == {"approved": 1, "rejected": 1}
    status = {
        r["id"]: (r["status"], r["reviewed_by"])
        for r in await app.pool.fetch("SELECT id, status, reviewed_by FROM certificates WHERE id LIKE 'cert:x-%'")
    }
    assert status == {
        "cert:x-with-skills": ("approved", "model:fake-llm"),
        "cert:x-without": ("rejected", "model:fake-llm"),
        "cert:x-admin": ("rejected", "admin@example.com"),
    }


async def test_recruiting_reads_what_a_certificate_asked_is_and_what_one_attests(app, monkeypatch):
    monkeypatch.setattr(catalogue, "CHECK_S", 0)
    catalogue.forget()
    await certificates.load_seed(app.pool)
    held = await catalogue.catalogue(app.pool)
    # "CCNA" names exactly one certificate; the Networking Academy's CCNA courses are only near it.
    ccna = held.asked("CCNA")
    assert ccna.certs == {"cert:cisco-ccna"} and ccna.exact == "Cisco Certified Network Associate"
    assert "cert:cisco-netacad-ccna-itn" in ccna.near
    # An issuer is every certificate it grants; other words, every certificate that has them all.
    aws = held.asked("AWS")
    assert {"cert:aws-certified-cloud-practitioner", "cert:aws-certified-developer-associate"} <= aws.certs
    azure = held.asked("Azure certified")
    assert azure.words == {"azure"} and "cert:microsoft-azure-fundamentals" in azure.certs
    assert "cert:aws-certified-cloud-practitioner" not in azure.certs

    student = certs(
        ("CCNA1 : Introduction aux Réseaux", None),
        ("AWS Cloud Practitioner", "Amazon"),
        ("Some Unknown Cloud Certificate", "Acme"),
    )
    student["certifications"][1]["credential_url"] = "https://example.com/verify/1"
    assert held.match(student, ccna)["state"] == "near"
    has_aws = held.match(student, aws)
    assert has_aws["state"] == "has" and has_aws["as"] == "AWS Cloud Practitioner"
    assert has_aws["credential_url"] == "https://example.com/verify/1"
    assert held.match(student, held.asked("Acme"))["state"] == "has"  # unknown to the catalogue: by its words
    assert held.match(student, held.asked("CKA"))["state"] == "missing"

    # Attested skills: matched like the student's own, at the certificate's kind's strength; never listed.
    attested = {s["name"]: s for s in held.skills_of(student)}
    assert attested["AWS"]["strength"] == catalogue.STRENGTH["exam"]
    assert attested["networking"]["strength"] == catalogue.STRENGTH["course"]
    assert [s["name"] for s in student["skills"]] == ["Python"]
    # A language test attests nothing.
    assert held.skills_of(certs(("TOEIC", None))) == []

    # Rejected, a certificate counts for nothing within the next check.
    await app.pool.execute(
        "UPDATE certificates SET status = 'rejected', reviewed_at = now() WHERE id = 'cert:cisco-ccna'"
    )
    held = await catalogue.catalogue(app.pool)
    assert held.asked("CCNA").exact is None and "cert:cisco-ccna" not in held.asked("CCNA").certs


def test_a_credentials_number_and_link_are_kept_only_as_written():
    from core.handlers import convert_segment
    from core.schemas.tasks import CertificationLLM, CertificationsLLM, Segment

    text = (
        "L020: CERTIFICATIONS\nL021: AWS Certified Cloud Practitioner — Amazon Web Services (2025)\n"
        "L022: Credential ID ABC-123 · https://www.credly.com/badges/abc-123"
    )
    seg = Segment(segment_id="seg_9", matter="certifications", start_line=20, end_line=22, numbered_text=text)
    out = convert_segment(
        seg,
        CertificationsLLM(
            certifications=[
                CertificationLLM(
                    name="AWS Certified Cloud Practitioner",
                    issuer="Amazon Web Services",
                    date="2025",
                    credential_id="ABC-123",
                    credential_url="https://www.credly.com/badges/abc-123",
                ),
                CertificationLLM(
                    name="Cloud Practitioner", credential_id="ZZZ-999", credential_url="https://example.com/made-up"
                ),
            ]
        ),
    )
    first, second = out.data["certifications"]
    assert first["credential_id"] == "ABC-123" and first["credential_url"] == "https://www.credly.com/badges/abc-123"
    assert second["credential_id"] is None and second["credential_url"] is None  # not in the lines: dropped


async def test_a_search_asks_for_a_certificate_and_its_skills_count_less_than_shown_ones(app):
    """ "AWS certified, CCNA a plus": certificates rank and show on each card; the skills one attests count as having
    them, less than the CV's own."""
    from retrieval.intent import Certified, SearchIntent, normalize_query

    from tests.test_retrieval import add_sponsor, as_recruiter, set_tier
    from tests.test_retrieval_search import ScriptedLLM, client

    await certificates.load_seed(app.pool)
    catalogue.forget()
    people = {
        "aws": [("AWS Certified Cloud Practitioner", "Amazon Web Services")],
        "ccna1": [("CCNA1 : Introduction aux Réseaux", None)],
        "both": [("AWS Cloud Practitioner", None), ("Cisco Certified Network Associate", "Cisco")],
        "none": [],
    }
    jobs = {}
    for i, (who, held) in enumerate(people.items()):
        p = profile(f"Holder{i} {who.title()}", skills=["SQL"])
        p["certifications"] = [{"name": n, "issuer": iss} for n, iss in held]
        jobs[who] = await add_student(app, f"google:cert{i}", p, unit(1.0, 0.1 * (3 - i)))  # "none" closest
    await add_sponsor(app, 1, "Gold Co", "GOLD", "axis 0", "gold@example.com")
    await set_tier(app, "GOLD", 100)
    q = "AWS certified, CCNA a plus"
    llm = ScriptedLLM(
        {
            normalize_query(q): SearchIntent(
                certifications=[
                    Certified(name="AWS", words="AWS certified"),
                    Certified(name="CCNA", plus=True, words="CCNA a plus"),
                ]
            )
        }
    )
    h = as_recruiter("gold@example.com")
    async with client(app, llm) as c:
        r = (await c.get("/internal/recruit/students", params={"q": q}, headers=h)).json()
        assert r["reading"]["certifications"] == [
            {"name": "AWS", "sent": "AWS", "required": True, "certificate": None},
            {"name": "CCNA", "sent": "CCNA", "required": False, "certificate": "Cisco Certified Network Associate"},
        ]
        assert r["having"] == {"AWS": 2, "CCNA": 1}
        order = [s["job_id"] for s in r["students"]]
        assert order[0] == str(jobs["both"]) and order[1] == str(jobs["aws"]) and order[-1] == str(jobs["none"])
        marks = {s["job_id"]: {m["certificate"]: m for m in s["match"]["certificates"]} for s in r["students"]}
        assert marks[str(jobs["ccna1"])]["CCNA"]["state"] == "near"  # a course of the curriculum
        assert marks[str(jobs["aws"])]["AWS"] == {
            "certificate": "AWS",
            "state": "has",
            "as": "AWS Certified Cloud Practitioner",
            "level": "must",
        }

        # Asked for the skill AWS: a certificate attests it, once, as a certificate's (never as a listed skill).
        r = (
            await c.get("/internal/recruit/students", params={"q": "aws", "rq": "aws", "must": ["AWS"]}, headers=h)
        ).json()
        assert r["having"] == {"AWS": 2} and r["reading"]["certifications"] == []
        card = next(s for s in r["students"] if s["job_id"] == str(jobs["aws"]))
        assert card["match"]["skills"][0] == {
            "skill": "AWS",
            "level": "must",
            "state": "has",
            "via": "AWS Certified Cloud Practitioner",
        }
        assert "AWS" not in card["skills"]

        # The student's page names the catalogue's certificate, and its verification link when the CV gives one.
        page = (await c.get(f"/internal/recruit/students/{jobs['ccna1']}", params={"cert": ["CCNA"]}, headers=h)).json()
        assert page["profile"]["certifications"][0]["known"] == {
            "name": "CCNA: Introduction to Networks",
            "short": "CCNA 1",
            "issuer": "Cisco Networking Academy",
            "kind": "course",
        }
        assert page["match"]["certificates"][0]["state"] == "near"
