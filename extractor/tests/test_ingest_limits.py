"""The ingest output is checked against the limits its task was given: a PFE book (profile `offers`) longer than a
CV is accepted, a CV that long is not (2026-10-31: two PFE books retried until stalled on 'limits exceeded'; one,
ELIXIA's, was 17 pages against the CV cap of 15). A book's caps are set where no real book reaches them."""

from types import SimpleNamespace

from orchestrator import pipeline
from orchestrator.runtime import App
from orchestrator.settings import Settings

SHA = "a" * 64


def _output(lines: int, pages: int) -> dict:
    text = "\n".join(f"L{i:04d}: line {i}" for i in range(1, lines + 1))
    return {
        "text": {
            "source_sha256": SHA,
            "format": "pdf",
            "numbered_text": text,
            "line_count": lines,
            "page_count": pages,
            "pages": [],
            "status": "success",
            "ocr_used": False,
        }
    }


def _errors(profile: str, lines: int, pages: int) -> list[str]:
    app = SimpleNamespace(settings=Settings())
    _, errors = App._validate(app, "ingest", _output(lines, pages), {"source_sha256": SHA, "profile": profile})
    return errors


def test_offers_get_their_own_limits():
    s = Settings()
    assert pipeline.ingest_limits(s, "offers") == (1000, 100_000)
    assert pipeline.ingest_limits(s, "default") == (s.max_pages, s.max_lines)


def test_a_seventeen_page_book_passes():
    assert _errors("offers", 418, 17) == []


def test_a_pfe_book_far_longer_than_a_cv_passes():
    assert _errors("offers", 9000, 300) == []


def test_a_cv_that_long_is_refused():
    assert _errors("default", 2500, 40) == ["limits exceeded"]


def test_a_pfe_book_past_its_own_limits_is_refused():
    assert _errors("offers", 100_001, 1001) == ["limits exceeded"]


def test_a_book_may_be_a_bigger_file_and_take_longer_than_a_cv():
    s = Settings()
    assert pipeline.max_file_bytes(s, "offers") == 50 * 1024 * 1024
    assert pipeline.max_file_bytes(s, "staged") == s.max_file_bytes == 8 * 1024 * 1024
    assert pipeline.job_deadline_s(s, "offers") == 6 * 3600
    assert pipeline.job_deadline_s(s, "staged") == s.job_deadline_s
