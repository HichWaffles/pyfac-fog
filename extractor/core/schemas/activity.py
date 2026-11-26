from typing import Literal

from pydantic import BaseModel, Field

# What kind of activity, from the section the split found it in (a lookup, see tasks.ACTIVITY_MATTERS). An index can
# filter on it: "candidates who led a student club", "hackathon finalists".
ActivityKind = Literal["association", "volunteering", "competition", "award", "training", "publication"]


class Activity(BaseModel):
    """Something the candidate did outside jobs and degrees: a club or student organisation, volunteering, a
    competition or hackathon, an award, a training course, a publication. Output of `extract.<matter>` for those
    sections. Its skills are skill mentions like any entry's, and its dates count toward their years."""

    kind: ActivityKind
    name: str | None = Field(None, description="The club, cause, event, award, course or publication title, as written")
    organization: str | None = Field(
        None, description="Who runs, organises, awards, provides or publishes it, as written"
    )
    role: str | None = Field(None, description="The candidate's role or result, as written: vice-president, 2nd place")
    start_date: str | None = Field(None, description="YYYY-MM or YYYY")
    end_date: str | None = Field(None, description="YYYY-MM or YYYY; null if current")
    is_current: bool = False
    description: str | None = Field(None, description="What it is or what the candidate did, verbatim")
    highlights: list[str] = Field(default_factory=list, description="Bullets, verbatim")
