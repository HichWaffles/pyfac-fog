from typing import Literal

from pydantic import BaseModel, Field

# ISO 3166-1 alpha-2: the model picks one, so profiles index by country however the CV spells it.
CountryCode = Literal[
    "AD",
    "AE",
    "AF",
    "AG",
    "AI",
    "AL",
    "AM",
    "AO",
    "AQ",
    "AR",
    "AS",
    "AT",
    "AU",
    "AW",
    "AX",
    "AZ",
    "BA",
    "BB",
    "BD",
    "BE",
    "BF",
    "BG",
    "BH",
    "BI",
    "BJ",
    "BL",
    "BM",
    "BN",
    "BO",
    "BQ",
    "BR",
    "BS",
    "BT",
    "BV",
    "BW",
    "BY",
    "BZ",
    "CA",
    "CC",
    "CD",
    "CF",
    "CG",
    "CH",
    "CI",
    "CK",
    "CL",
    "CM",
    "CN",
    "CO",
    "CR",
    "CU",
    "CV",
    "CW",
    "CX",
    "CY",
    "CZ",
    "DE",
    "DJ",
    "DK",
    "DM",
    "DO",
    "DZ",
    "EC",
    "EE",
    "EG",
    "EH",
    "ER",
    "ES",
    "ET",
    "FI",
    "FJ",
    "FK",
    "FM",
    "FO",
    "FR",
    "GA",
    "GB",
    "GD",
    "GE",
    "GF",
    "GG",
    "GH",
    "GI",
    "GL",
    "GM",
    "GN",
    "GP",
    "GQ",
    "GR",
    "GS",
    "GT",
    "GU",
    "GW",
    "GY",
    "HK",
    "HM",
    "HN",
    "HR",
    "HT",
    "HU",
    "ID",
    "IE",
    "IL",
    "IM",
    "IN",
    "IO",
    "IQ",
    "IR",
    "IS",
    "IT",
    "JE",
    "JM",
    "JO",
    "JP",
    "KE",
    "KG",
    "KH",
    "KI",
    "KM",
    "KN",
    "KP",
    "KR",
    "KW",
    "KY",
    "KZ",
    "LA",
    "LB",
    "LC",
    "LI",
    "LK",
    "LR",
    "LS",
    "LT",
    "LU",
    "LV",
    "LY",
    "MA",
    "MC",
    "MD",
    "ME",
    "MF",
    "MG",
    "MH",
    "MK",
    "ML",
    "MM",
    "MN",
    "MO",
    "MP",
    "MQ",
    "MR",
    "MS",
    "MT",
    "MU",
    "MV",
    "MW",
    "MX",
    "MY",
    "MZ",
    "NA",
    "NC",
    "NE",
    "NF",
    "NG",
    "NI",
    "NL",
    "NO",
    "NP",
    "NR",
    "NU",
    "NZ",
    "OM",
    "PA",
    "PE",
    "PF",
    "PG",
    "PH",
    "PK",
    "PL",
    "PM",
    "PN",
    "PR",
    "PS",
    "PT",
    "PW",
    "PY",
    "QA",
    "RE",
    "RO",
    "RS",
    "RU",
    "RW",
    "SA",
    "SB",
    "SC",
    "SD",
    "SE",
    "SG",
    "SH",
    "SI",
    "SJ",
    "SK",
    "SL",
    "SM",
    "SN",
    "SO",
    "SR",
    "SS",
    "ST",
    "SV",
    "SX",
    "SY",
    "SZ",
    "TC",
    "TD",
    "TF",
    "TG",
    "TH",
    "TJ",
    "TK",
    "TL",
    "TM",
    "TN",
    "TO",
    "TR",
    "TT",
    "TV",
    "TW",
    "TZ",
    "UA",
    "UG",
    "UM",
    "US",
    "UY",
    "UZ",
    "VA",
    "VC",
    "VE",
    "VG",
    "VI",
    "VN",
    "VU",
    "WF",
    "WS",
    "YE",
    "YT",
    "ZA",
    "ZM",
    "ZW",
]


class Location(BaseModel):
    """Geographic location as written in the CV, plus its parsed parts."""

    city: str | None = Field(None, description="City name, e.g. 'Tunis', 'Paris'")
    state_or_region: str | None = Field(None, description="State, province or region, e.g. 'Ile-de-France'")
    country: str | None = Field(None, description="Country name as written, e.g. 'Tunisia', 'Tunisie'")
    country_code: CountryCode | None = Field(None, description="ISO 3166-1 alpha-2 code of the country, for indexing")
    raw: str | None = Field(None, description="Original unparsed location string as written in the CV")


# The pyfac site's profile card uses the same keys (pyfac/lib/profile/options.ts).
AcademicStatus = Literal["engineering_cycle", "licence", "master", "doctorate", "graduate", "other"]


class ContactInfo(BaseModel):
    """Contact details and public profiles. Personal data: never sent to non-trusted nodes."""

    full_name: str = Field(..., description="Full name of the candidate as written")
    first_name: str | None = None
    last_name: str | None = None
    email: str | None = Field(None, description="Primary email address")
    phone: str | None = Field(None, description="Primary phone number, with country code if available")
    location: Location | None = Field(None, description="Current or preferred work location")
    linkedin_url: str | None = None
    github_url: str | None = None
    portfolio_url: str | None = Field(None, description="Personal website, portfolio or blog")
    other_links: list[str] = Field(
        default_factory=list,
        description="Any other profile links (Kaggle, Medium, X, LeetCode, Behance, ...)",
    )


Seniority = Literal["student", "intern", "junior", "mid", "senior", "lead", "principal", "executive"]


class ResumeGate(BaseModel):
    """Is this document a CV at all? Decided by the split (`ingest` / `segment`, prompt: core/prompts/segment.md, item 1)."""

    document_type: Literal["resume", "not_resume", "uncertain"]
    confidence: float = Field(..., ge=0.0, le=1.0)
    reason: str = Field(..., min_length=1, max_length=500)
    signals: list[str] = Field(default_factory=list, max_length=8)


class DocumentMetadata(BaseModel):
    """Produced by the `segment` stage from the whole CV."""

    contact: ContactInfo
    headline: str | None = Field(
        None,
        description="Current professional title or headline, e.g. 'Senior Full-Stack Engineer'",
    )
    summary: str | None = Field(
        None,
        description="The candidate's own summary or objective statement, verbatim",
    )
    cv_language: str = Field(..., description="Main language of the CV as an ISO 639-1 code, e.g. 'en', 'fr'")
    academic_status: AcademicStatus | None = Field(
        None, description="From the education entries: the degree being studied now, or graduate once all have ended"
    )
    study_year: int | None = Field(
        None,
        ge=1,
        le=8,
        description="From the education entries: the year of that degree the student is in, as written "
        "or counted from its start date; null for a graduate",
    )
    institution: str | None = Field(None, description="Where that degree is studied (or the latest one), as written")
    establishment: str | None = Field(
        None,
        description="The pyfac site's key for that school (core/cleanup.py ESTABLISHMENTS), set by the cleanup step",
    )
    seniority_estimate: Seniority | None = None
    total_years_estimate: float | None = Field(
        None,
        description="Rough total years of professional experience. Recomputed exactly at merge time.",
    )
