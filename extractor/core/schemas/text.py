"""Input and output of the `extract_text` task (file → numbered text). See spec 01 §12.5 and §16.2."""

from typing import Literal

from pydantic import BaseModel, Field


class SourceFile(BaseModel):
    path: str = Field(..., description="Node API path the file is streamed from")
    content_type: str
    size_bytes: int = Field(..., gt=0)
    sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")


class ExtractLimits(BaseModel):
    max_pages: int = 15
    max_lines: int = 1500
    max_line_chars: int = 300


class ExtractTextInput(BaseModel):
    source: SourceFile
    limits: ExtractLimits = Field(default_factory=ExtractLimits)
    ocr_mode: Literal["auto", "always", "off"] = "auto"
    ocr_languages: list[str] = Field(default_factory=lambda: ["eng", "fra"])
    ocr_dpi: int = Field(300, ge=72, le=600)
    reject_active_content: bool = Field(
        True, description="Refuse PDFs with JavaScript, launch actions, embedded files, RichMedia or XFA"
    )
    split: bool = Field(True, description="Run the LLM split after extraction (false for one_shot jobs)")


PageMethod = Literal["native", "ocr", "native+ocr", "blank", "docx", "text"]


class PageInfo(BaseModel):
    page_number: int
    first_line: int | None = Field(
        None, description="First numbered line from this page; null if the page gave no text"
    )
    last_line: int | None = None
    extraction_method: PageMethod
    ocr_confidence: float | None = Field(
        None, description="Mean Tesseract word confidence 0–100; not a calibrated accuracy"
    )
    needs_ocr: bool = False
    warnings: list[str] = Field(default_factory=list)


class ExtractTextOutput(BaseModel):
    source_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    format: Literal["pdf", "docx", "text"]
    numbered_text: str = Field(..., description="'L001: …' lines joined with '\\n'")
    line_count: int = Field(..., ge=1)
    page_count: int | None = Field(None, description="Null for DOCX, which has no reliable page count")
    pages: list[PageInfo]
    status: Literal["success", "partial"] = Field(
        ...,
        description="'partial' when some non-blank pages could not be read even with OCR; the text is still usable",
    )
    ocr_used: bool
    warnings: list[str] = Field(default_factory=list)
    extractor: dict[str, str | None] = Field(default_factory=dict, description="Library versions, for reproducibility")
