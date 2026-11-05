from typing import Literal

from pydantic import BaseModel, Field

DegreeLevel = Literal["secondary", "vocational", "associate", "bachelor", "engineering", "master", "doctorate", "other"]


class Education(BaseModel):
    """Degree, diploma or academic programme. Output of `extract.education` (one task per entry)."""
    institution: str | None = Field(None, description="Name of the school, university or institute, as written")
    degree: str | None = Field(
        None,
        description="Degree level, e.g. 'Bachelor of Science', 'Engineering Diploma', 'Master', 'PhD'",
    )
    degree_level: DegreeLevel | None = Field(None, description="The degree's level, chosen by the model, for indexing")
    field_of_study: str | None = Field(None, description="Major or specialisation, e.g. 'Computer Science'")
    start_date: str | None = Field(None, description="YYYY-MM or YYYY")
    end_date: str | None = Field(None, description="Graduation or expected graduation date, YYYY-MM or YYYY")
    grade: str | None = Field(None, description="GPA, grade or distinction, e.g. '3.8/4.0', 'Mention Très Bien'")
    study_year: int | None = Field(None, ge=1, le=8,
                                   description="The year of this programme the student is in, as the CV writes it "
                                               "('3ème année' → 3); checked against the entry's lines")
    highlights: list[str] = Field(
        default_factory=list,
        description="Thesis topic, notable coursework, clubs, academic honours",
    )
