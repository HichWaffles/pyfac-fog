from typing import Literal

from pydantic import BaseModel, Field

from .metadata import Location

EmploymentType = Literal["full_time", "part_time", "internship", "freelance", "contract", "apprenticeship", "other"]


class Experience(BaseModel):
    """One role at one organisation. Output of `extract.experience` (one task per entry)."""

    company: str | None = Field(None, description="Name of the company or organisation, as written in the CV")
    title: str | None = Field(None, description="Job title as written, e.g. 'Backend Software Engineer'")
    employment_type: EmploymentType | None = None
    location: Location | None = Field(None, description="Where the role was based, or 'Remote' in raw")
    start_date: str | None = Field(None, description="YYYY-MM or YYYY")
    end_date: str | None = Field(None, description="YYYY-MM or YYYY; null if current")
    is_current: bool = Field(False, description="True if the candidate still holds this role")
    responsibilities: list[str] = Field(
        default_factory=list,
        description="Responsibilities, one per bullet, close to the original wording",
    )
    achievements: list[str] = Field(
        default_factory=list,
        description="Outcomes with measurable impact (numbers, scale, results), one per bullet",
    )
    technologies: list[str] = Field(
        default_factory=list,
        description="Technologies, languages, tools and frameworks used in this role",
    )


class Project(BaseModel):
    """Personal, academic or open-source project. Output of `extract.projects`."""

    name: str | None = Field(None, description="Project title or repository name, as written in the CV")
    role: str | None = Field(None, description="The candidate's role in the project")
    description: str | None = Field(None, description="What the project does and what the candidate did")
    start_date: str | None = Field(None, description="YYYY-MM or YYYY")
    end_date: str | None = Field(None, description="YYYY-MM or YYYY")
    technologies: list[str] = Field(default_factory=list, description="Stack used in the project")
    url: str | None = Field(None, description="Live link, demo or repository URL")
