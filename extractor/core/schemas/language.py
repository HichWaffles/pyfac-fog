from enum import Enum

from pydantic import BaseModel, Field


class LanguageProficiency(str, Enum):
    NATIVE = "native"
    FLUENT = "fluent"
    PROFESSIONAL = "professional"
    CONVERSATIONAL = "conversational"
    BASIC = "basic"


class CEFRLevel(str, Enum):
    A1 = "A1"
    A2 = "A2"
    B1 = "B1"
    B2 = "B2"
    C1 = "C1"
    C2 = "C2"


class SpokenLanguage(BaseModel):
    """Natural (human) language. Output of `extract.languages`."""

    language: str = Field(..., description="Language name in English, e.g. 'French', 'Arabic'")
    code: str | None = Field(None, description="ISO 639 code chosen by the model, for indexing")
    proficiency: LanguageProficiency | None = None
    cefr: CEFRLevel | None = Field(
        None, description="CEFR level, only if stated or unambiguous (e.g. 'TOEIC 950' → C1)"
    )
    raw: str | None = Field(None, description="Level as written in the CV, e.g. 'Bilingue', 'TOEFL 105'")
