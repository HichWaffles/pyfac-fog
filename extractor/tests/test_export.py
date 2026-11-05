"""The TalentMatch export is accepted by TalentMatch's own code: its Phase 2 `Profile` model and its phase 3
`import_profile` (which checks full_text[start:end] == quote for every span and the relation types)."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from orchestrator.export import talentmatch_export
from tests.test_orchestrator_flow import app, cv_pdf, submit, wait_done  # noqa: F401

pytestmark = pytest.mark.postgres
TALENT_MATCHER = Path(__file__).resolve().parents[2] / "talent-matcher"


@pytest.mark.skipif(not TALENT_MATCHER.exists(), reason="talent-matcher clone not present")
async def test_export_is_accepted_by_talentmatch_phase3(app):
    job_id = await submit(app, cv_pdf())
    job = await wait_done(app, job_id)
    assert job["status"] == "completed"
    async with app.pool.acquire() as conn:
        export = await talentmatch_export(app, conn, job_id)

    sys.path.insert(0, str(TALENT_MATCHER))
    try:
        from modules.phase2.schemas import Profile
        from modules.phase3.graph import import_profile
        from modules.phase3.storage import initialize
    finally:
        sys.path.remove(str(TALENT_MATCHER))
    profile = Profile.model_validate(export["phase2"])
    full_text = export["phase1"]["full_text"]
    conn = sqlite3.connect(":memory:")
    initialize(conn)
    assert import_profile(conn, profile, source_text=full_text) is True     # raises on any invalid span/relation
    types = {e.type for e in profile.entities}
    assert {"Candidate", "Experience", "Skill"} <= types
    skill = next(e for e in profile.entities if e.type == "Skill" and e.label == "FastAPI")
    assert skill.attributes["concept_uri"] == "custom:it:fastapi"          # our ESCO/IT links travel with the export
    assert export["phase1"]["resume_verification"]["status"] == "accepted"
    assert all(full_text[ev.start:ev.end] == ev.quote for e in profile.entities for ev in e.evidence)
