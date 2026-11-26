"""Ported from talent-matcher tests/test_phase1.py, adapted to bytes input and numbered output."""

import io
import shutil
from pathlib import Path

import pymupdf
import pytest
from docx import Document

from core.text.extract import DocumentError, _additional_ocr_words, extract_document
from core.text.file_type import DOCX_MIME, PDF_MIME
from core.text.ocr import OcrUnavailable

HAS_TESSERACT = bool(shutil.which("tesseract") or Path("C:/Program Files/Tesseract-OCR/tesseract.exe").exists())


def pdf_bytes(build) -> bytes:
    doc = pymupdf.open()
    build(doc)
    data = doc.tobytes(deflate=True)
    doc.close()
    return data


def plain(result) -> str:
    return "\n".join(line.split(": ", 1)[1] for line in result.numbered_text.split("\n"))


def make_columns(scanned=False) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 50), "JANE DOE - SOFTWARE ENGINEER", fontsize=22)
    for x, lines in [
        (50, ["SKILLS", "Python SQL Docker", "LANGUAGES", "English French"]),
        (320, ["EXPERIENCE", "Backend developer", "EDUCATION", "Computer science"]),
    ]:
        for i, line in enumerate(lines):
            page.insert_text((x, 130 + i * 35), line, fontsize=14)
    if scanned:
        image = page.get_pixmap(matrix=pymupdf.Matrix(3, 3)).tobytes("png")
        raster = pymupdf.open()
        raster.new_page().insert_image(page.rect, stream=image)
        data = raster.tobytes(deflate=True)
        raster.close()
    else:
        data = doc.tobytes()
    doc.close()
    return data


def assert_column_order(text):
    assert text.index("JANE DOE") < text.index("SKILLS")
    assert text.index("LANGUAGES") < text.index("EXPERIENCE")
    assert text.index("EXPERIENCE") < text.index("EDUCATION")


def test_pdf_is_numbered():
    data = pdf_bytes(lambda d: d.new_page().insert_text((72, 72), "Python developer CV"))
    result = extract_document(data, PDF_MIME)
    assert result.status == "success" and result.page_count == 1
    assert result.numbered_text == "L001: Python developer CV"
    assert result.pages[0].first_line == 1 and result.pages[0].last_line == 1


def test_docx_tables_are_kept():
    doc = Document()
    doc.add_paragraph("Machine learning intern")
    doc.add_table(rows=1, cols=2).rows[0].cells[0].text = "PyTorch"
    buffer = io.BytesIO()
    doc.save(buffer)
    result = extract_document(buffer.getvalue(), DOCX_MIME)
    assert "PyTorch" in result.numbered_text
    assert result.page_count is None and result.format == "docx"


def test_native_columns_with_spanning_header():
    result = extract_document(make_columns(), PDF_MIME)
    assert_column_order(plain(result))
    assert result.pages[0].extraction_method == "native"


def test_three_columns():
    def build(doc):
        page = doc.new_page()
        for x, prefix in [(40, "LEFT"), (220, "CENTER"), (410, "RIGHT")]:
            for i in range(4):
                page.insert_text((x, 100 + i * 25), f"{prefix} section {i}")

    text = plain(extract_document(pdf_bytes(build), PDF_MIME))
    assert text.index("LEFT section 3") < text.index("CENTER section 0")
    assert text.index("CENTER section 3") < text.index("RIGHT section 0")


@pytest.mark.skipif(not HAS_TESSERACT, reason="Tesseract is needed for real OCR integration")
def test_scanned_columns_real_ocr():
    result = extract_document(make_columns(scanned=True), PDF_MIME, ocr_languages=["eng"])
    assert result.status == "success" and result.ocr_used
    assert_column_order(plain(result))
    assert result.pages[0].extraction_method == "ocr"
    assert result.pages[0].ocr_confidence > 75


def test_empty_pdf_is_a_document_error(monkeypatch):
    monkeypatch.setattr("core.text.extract.recognize", lambda *a, **k: ([], None))
    with pytest.raises(DocumentError) as err:
        extract_document(pdf_bytes(lambda d: d.new_page()), PDF_MIME)
    assert err.value.code == "empty_document"


def test_ocr_failure_keeps_other_pages_and_marks_partial(monkeypatch):
    def build(doc):
        doc.new_page().insert_text((72, 72), "Native text survives")
        doc.new_page().draw_rect(pymupdf.Rect(72, 72, 130, 95), fill=(0, 0, 0))

    def fail(*args, **kwargs):
        raise RuntimeError("OCR crashed")

    monkeypatch.setattr("core.text.extract.recognize", fail)
    result = extract_document(pdf_bytes(build), PDF_MIME)
    assert "Native text survives" in result.numbered_text
    assert result.status == "partial"
    assert "Page 2: OCR crashed" in result.warnings


def test_missing_tesseract_is_an_executor_problem_not_a_document_problem(monkeypatch):
    def unavailable(*args, **kwargs):
        raise OcrUnavailable("Tesseract not found")

    monkeypatch.setattr("core.text.extract.recognize", unavailable)
    with pytest.raises(OcrUnavailable):
        extract_document(make_columns(scanned=True), PDF_MIME)


def test_ocr_disabled_never_calls_tesseract(monkeypatch):
    monkeypatch.setattr("core.text.extract.recognize", lambda *a, **k: pytest.fail("OCR should not run"))
    with pytest.raises(DocumentError) as err:
        extract_document(make_columns(scanned=True), PDF_MIME, ocr_mode="off")
    assert err.value.code == "empty_document"


def test_mixed_page_merges_ocr_words_once(monkeypatch):
    source = pymupdf.open()
    source.new_page().insert_text((72, 72), "Scanned experience")
    image = source[0].get_pixmap().tobytes("png")
    source.close()

    def build(doc):
        page = doc.new_page()
        page.insert_text((50, 50), "Native heading")
        page.insert_image(pymupdf.Rect(0, 100, 595, 842), stream=image)

    words = [
        {"bbox": [50, 30, 150, 50], "text": "Native heading", "line_id": [0, 0]},
        {"bbox": [50, 130, 180, 150], "text": "Scanned experience", "line_id": [1, 0]},
    ]
    monkeypatch.setattr("core.text.extract.recognize", lambda *a, **k: (words, 92))
    result = extract_document(pdf_bytes(build), PDF_MIME)
    text = plain(result)
    assert text.count("Native heading") == 1 and "Scanned experience" in text
    assert result.pages[0].extraction_method == "native+ocr"


def test_icon_noise_is_ignored_but_c_is_kept():
    native = [{"bbox": [0, 0, 30, 12], "text": "Python"}]
    icon = {"bbox": [100, 100, 106, 106], "text": "e"}
    assert not _additional_ocr_words(native, [icon])
    assert _additional_ocr_words(native, [dict(icon, text="C")])


def test_blank_trailing_page_does_not_block(monkeypatch):
    def build(doc):
        doc.new_page().insert_text((72, 72), "Python SQL internship project")
        doc.new_page()

    monkeypatch.setattr("core.text.extract.recognize", lambda *a, **k: pytest.fail("blank page needs no OCR"))
    result = extract_document(pdf_bytes(build), PDF_MIME)
    assert result.status == "success" and result.page_count == 2
    assert result.pages[1].extraction_method == "blank" and result.pages[1].first_line is None


def test_limits_and_bad_files():
    with pytest.raises(DocumentError) as err:
        extract_document(
            pdf_bytes(lambda d: [d.new_page().insert_text((72, 72), f"p{i}") for i in range(3)]), PDF_MIME, max_pages=2
        )
    assert err.value.code == "too_many_pages"

    def forty_lines(doc):
        page = doc.new_page()
        for i in range(40):
            page.insert_text((72, 60 + 14 * i), f"line {i}")

    many_lines = pdf_bytes(forty_lines)
    with pytest.raises(DocumentError) as err:
        extract_document(many_lines, PDF_MIME, max_lines=10)
    assert err.value.code == "document_too_long"

    with pytest.raises(DocumentError) as err:
        extract_document(b"%PDF-1.4 garbage", PDF_MIME)
    assert err.value.code == "corrupt_document"


def test_encrypted_pdf():
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret")
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    doc.close()
    with pytest.raises(DocumentError) as err:
        extract_document(data, PDF_MIME)
    assert err.value.code == "encrypted_document"


def test_long_lines_are_wrapped():
    data = pdf_bytes(lambda d: d.new_page().insert_text((10, 72), "word " * 30, fontsize=6))
    result = extract_document(data, PDF_MIME, max_line_chars=40)
    assert result.line_count > 1
    assert all(len(line.split(": ", 1)[1]) <= 40 for line in result.numbered_text.split("\n"))


def test_ligatures_become_letters():
    from core.text.extract import clean_text

    assert clean_text("AWS Certi\ufb01ed, tra\ufb03c, \ufb02ow") == "AWS Certified, traffic, flow"
