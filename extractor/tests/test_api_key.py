"""The orchestrator's API key check (orchestrator/api.py require_key): constant-time, and every wrong or odd header is a
plain 401 (never a 500). No database needed: /admin/decisions only reads the in-memory decision log."""

from __future__ import annotations

from types import SimpleNamespace

import httpx

from orchestrator.api import build_api
from orchestrator.traffic import Traffic

KEY = "k" * 48


def _client(api_key: str = KEY) -> httpx.AsyncClient:
    app = SimpleNamespace(
        settings=SimpleNamespace(api_key=api_key), decisions=[{"decision": "test"}], traffic=Traffic()
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=build_api(app)), base_url="http://admin")


async def test_right_key_passes():
    async with _client() as client:
        res = await client.get("/admin/decisions", headers={"Authorization": f"Bearer {KEY}"})
        assert res.status_code == 200 and res.json() == [{"decision": "test"}]


async def test_wrong_missing_or_odd_keys_are_refused():
    async with _client() as client:
        for headers in (
            {},
            {"Authorization": f"Bearer {KEY[:-1]}"},
            {"Authorization": f"Bearer {KEY}x"},
            {"Authorization": KEY},
            {"Authorization": f"bearer {KEY}"},
            {"Authorization": "Bearer é".encode()},
        ):
            assert (await client.get("/admin/decisions", headers=headers)).status_code == 401, headers


def test_key_is_compared_in_constant_time():
    """Timing can't be measured reliably in a test, so this guards the code itself: no plain == / != on the key."""
    import inspect

    source = inspect.getsource(build_api)
    check = source[source.index("def require_key") : source.index("raise HTTPException(401")]
    assert "compare_digest" in check and '!= f"Bearer' not in check and '== f"Bearer' not in check


async def test_no_key_configured_means_no_check():
    """Local development without API_KEY: the endpoints are open, as before."""
    async with _client(api_key="") as client:
        assert (await client.get("/admin/decisions")).status_code == 200


async def test_delete_erases_the_job_behind_the_key():
    """DELETE /v1/jobs/{id} (spec 01 §17) hands the job to erase_job: cancelled if active, then gone."""
    erased = []

    async def erase_job(job_id):
        erased.append(job_id)

    app = SimpleNamespace(settings=SimpleNamespace(api_key=KEY), erase_job=erase_job, traffic=Traffic())
    job_id = "6e407c4d-70e8-442a-aae7-43a2d9f7c5ce"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=build_api(app)), base_url="http://admin") as client:
        assert (await client.delete(f"/v1/jobs/{job_id}")).status_code == 401 and erased == []
        res = await client.delete(f"/v1/jobs/{job_id}", headers={"Authorization": f"Bearer {KEY}"})
        assert res.status_code == 204 and [str(j) for j in erased] == [job_id]
