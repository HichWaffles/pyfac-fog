"""The cleanup step (core/cleanup.py, handlers.handle_cleanup): stray icons out, names in normal case, the school
mapped to the site's list in either language, and nothing the model invents kept. No database."""

from __future__ import annotations

from core.cleanup import ESTABLISHMENTS, accept_cleanup, clean_fields, clean_phone, establishment_for
from core.handlers import Context, handle_cleanup
from core.llm.base import LLMResult
from core.schemas.tasks import CleanupFields, CleanupInput

# Two real CVs (2026-10-17): icon-font letters before the email and phone, names in capitals, ENIS in French and in
# English.
TRIGUI = {
    "full_name": "MOHAMED YASSINE TRIGUI",
    "first_name": "MOHAMED YASSINE",
    "last_name": "TRIGUI",
    "email": "ć mohamed-yassine.trigui@enis.tn",
    "phone": "× +216 99 930 145",
    "institution": "École Nationale d’Ingénieurs de Sfax (ENIS)",
}
KHARROUBI = {
    "full_name": "Hadil Kharroubi",
    "first_name": "Hadil",
    "last_name": "Kharroubi",
    "email": "hadil.kharroubi@enis.tn",
    "phone": "+216 26 139 116",
    "institution": "National Engineering School of Sfax",
}


def test_code_layer_removes_icons_and_capitals():
    out = clean_fields(TRIGUI)
    assert out["email"] == "mohamed-yassine.trigui@enis.tn"
    assert out["phone"] == "+216 99 930 145"
    assert (out["first_name"], out["last_name"]) == ("Mohamed Yassine", "Trigui")
    assert out["institution"] == "École Nationale d’Ingénieurs de Sfax (ENIS)"


def test_code_layer_drops_values_that_are_not_that_kind():
    out = clean_fields(
        {
            "first_name": "+216 55 000 111",
            "email": "not an email",
            "phone": "call me",
            "linkedin_url": "github.com/someone",
            "github_url": "• github.com/someone",
        }
    )
    assert out["first_name"] is None and out["email"] is None and out["phone"] is None
    assert out["linkedin_url"] is None and out["github_url"] == "github.com/someone"
    assert clean_phone("1234") is None, "too short for a phone number"


def test_school_in_either_language():
    assert establishment_for(TRIGUI["institution"]) == "enis"
    assert establishment_for(KHARROUBI["institution"]) == "enis", "English name, no acronym"
    assert establishment_for("ENSI, Manouba") == "ensi"
    assert establishment_for("Genis Academy") is None, "an acronym only as a whole word"
    assert establishment_for("Some Other School") is None


def test_invented_or_translated_values_are_not_kept():
    cleaned = clean_fields(TRIGUI)
    proposed = {
        "first_name": "Mohamed Yassine",
        "last_name": "Ben Ali",
        "email": "someone.else@gmail.com",
        "phone": "+216 11 111 111",
        "institution": "National Engineering School of Sfax",
    }
    out, changed = accept_cleanup(TRIGUI, cleaned, proposed)
    assert out["last_name"] == "Trigui", "a different name is not a tidied one"
    assert out["email"] == "mohamed-yassine.trigui@enis.tn" and out["phone"] == "+216 99 930 145"
    assert out["institution"] == TRIGUI["institution"], "the school stays as the CV writes it"
    assert "last_name" not in changed and "email" not in changed


class CleanupModel:
    model = "fake"
    context_tokens = 8000

    def __init__(self, answer: dict):
        self.answer, self.prompts = answer, []

    async def structured(self, *, system, user, schema, max_output_tokens=2048):
        self.prompts.append((system, user))
        return LLMResult(
            value=schema.model_validate(self.answer), input_tokens=1, output_tokens=1, model="fake", duration_ms=1
        )


def _input(fields: dict) -> CleanupInput:
    return CleanupInput(fields=CleanupFields(**fields), cv_language="en", establishments=ESTABLISHMENTS)


async def test_handler_keeps_tidied_answers_and_the_school():
    llm = CleanupModel(
        {
            "first_name": "Mohamed Yassine",
            "last_name": "Trigui",
            "full_name": "Mohamed Yassine Trigui",
            "email": "mohamed-yassine.trigui@enis.tn",
            "phone": "+216 99 930 145",
            "institution": "École Nationale d'Ingénieurs de Sfax (ENIS)",
            "establishment": "enis",
        }
    )
    out = await handle_cleanup(_input(TRIGUI), Context(llm=llm))
    assert out.establishment == "enis"
    assert out.fields.email == "mohamed-yassine.trigui@enis.tn" and out.fields.first_name == "Mohamed Yassine"
    assert "National Engineering School of Sfax" in llm.prompts[0][0], "the school list reaches the model"


async def test_handler_falls_back_to_the_code_when_the_model_has_no_school():
    out = await handle_cleanup(_input(KHARROUBI), Context(llm=CleanupModel({})))
    assert out.establishment == "enis", "the model said nothing: the code's own match"
    assert out.fields.email == "hadil.kharroubi@enis.tn" and out.changed == []


def test_the_model_can_only_answer_a_school_from_the_list():
    import pydantic
    import pytest

    from core.handlers import _cleanup_model

    schema = _cleanup_model([key for key, _ in ESTABLISHMENTS])
    assert schema.model_validate({"establishment": "enis"}).establishment == "enis"
    with pytest.raises(pydantic.ValidationError):
        schema.model_validate({"establishment": "harvard"})
