"""Detect the real type of an uploaded CV from its bytes.

Never trusts the client's file extension or Content-Type header:
- PDF must start with b"%PDF-".
- DOCX must be a valid ZIP archive containing "word/document.xml".
"""

import io
import zipfile
from dataclasses import dataclass

PDF_MAGIC = b"%PDF-"
ZIP_MAGIC = b"PK\x03\x04"

PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@dataclass(frozen=True)
class FileType:
    mime: str
    extension: str


PDF = FileType(PDF_MIME, "pdf")
DOCX = FileType(DOCX_MIME, "docx")
# Pasted text (job postings only: a CV is always a file). Never detected from bytes: the caller says it is text.
TEXT_MIME = "text/plain"
TEXT = FileType(TEXT_MIME, "txt")


ALLOWED_CONTROLS = {chr(9), chr(10), chr(13)}      # tab, newline, carriage return


def plain_text(data: bytes, max_chars: int = 40_000) -> bool:
    """Pasted text: valid UTF-8, no NUL or other control characters than tab and newlines, not too long."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return 0 < len(text) <= max_chars and not any(ord(c) < 32 and c not in ALLOWED_CONTROLS for c in text)


def detect_file_type(data: bytes) -> FileType | None:
    """Return the detected type, or None if the bytes are not a supported CV format."""
    if not data:
        return None

    if data.startswith(PDF_MAGIC):
        return PDF

    if data.startswith(ZIP_MAGIC):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                if "word/document.xml" in zf.namelist():
                    return DOCX
        except zipfile.BadZipFile:
            return None

    return None
