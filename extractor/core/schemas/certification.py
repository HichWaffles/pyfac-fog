from pydantic import BaseModel, Field


class Certification(BaseModel):
    """Professional certification or licence. Output of `extract.certifications`."""

    name: str = Field(..., description="Certification name, e.g. 'AWS Certified Solutions Architect – Associate'")
    issuer: str | None = Field(None, description="Issuing organisation, e.g. 'Amazon Web Services'")
    issue_date: str | None = Field(None, description="YYYY-MM or YYYY")
    expiration_date: str | None = Field(None, description="YYYY-MM or YYYY, if it expires")
    credential_id: str | None = Field(None, description="Credential or licence number, if shown")
    credential_url: str | None = Field(None, description="Verification URL, if shown")
