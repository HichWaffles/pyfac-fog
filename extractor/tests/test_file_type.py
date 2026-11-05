import io
import zipfile

from core.text.file_type import DOCX, PDF, detect_file_type


def make_pdf_bytes() -> bytes:
    return b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"


def make_zip_bytes(entries: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buffer.getvalue()


def test_pdf_detected():
    assert detect_file_type(make_pdf_bytes()) == PDF


def test_docx_detected():
    data = make_zip_bytes({"word/document.xml": "<w:document><w:body><w:p/></w:body></w:document>"})
    assert detect_file_type(data) == DOCX


def test_plain_zip_rejected():
    assert detect_file_type(make_zip_bytes({"readme.txt": "hi"})) is None


def test_corrupt_zip_rejected():
    assert detect_file_type(b"PK\x03\x04not really a zip") is None


def test_executable_rejected():
    assert detect_file_type(b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xffThis is an executable") is None


def test_empty_rejected():
    assert detect_file_type(b"") is None
