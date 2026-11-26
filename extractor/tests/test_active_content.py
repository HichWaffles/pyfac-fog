import io
import zipfile

import pymupdf
import pytest
from docx import Document

from core.text.active_content import docx_findings, pdf_findings
from core.text.extract import DocumentError, extract_document
from core.text.file_type import DOCX_MIME, PDF_MIME

HYPERLINK = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
TEMPLATE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate"


def plain_docx() -> bytes:
    doc = Document()
    doc.add_paragraph("Python developer")
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def with_extra_parts(base: bytes, parts: dict[str, bytes | str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        for name, content in parts.items():
            dst.writestr(name, content)
    return out.getvalue()


def rels(rel_type: str, target: str) -> str:
    return (
        '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId99" Type="{rel_type}" Target="{target}" TargetMode="External"/></Relationships>'
    )


def pdf_with(build) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Jane Doe - Python developer")
    build(doc, page)
    data = doc.tobytes()
    doc.close()
    return data


# ── DOCX ────────────────────────────────────────────────────────────────


def test_plain_docx_and_hyperlinks_are_fine():
    assert docx_findings(plain_docx()) == []
    linked = with_extra_parts(
        plain_docx(), {"word/_rels/extra.xml.rels": rels(HYPERLINK, "https://linkedin.com/in/jane")}
    )
    assert docx_findings(linked) == []


def test_macros_activex_embedded_objects_and_remote_templates_are_rejected():
    assert docx_findings(with_extra_parts(plain_docx(), {"word/vbaProject.bin": b"\x00" * 10})) == ["macros"]
    assert docx_findings(with_extra_parts(plain_docx(), {"word/activeX/activeX1.xml": "<x/>"})) == ["activex"]
    assert docx_findings(with_extra_parts(plain_docx(), {"word/embeddings/oleObject1.bin": b"MZ"})) == [
        "embedded_object"
    ]
    template = with_extra_parts(
        plain_docx(), {"word/_rels/settings.xml.rels": rels(TEMPLATE, "http://evil.example/t.dotm")}
    )
    assert docx_findings(template) == ["external_relationship"]


def test_local_template_path_is_fine_but_network_templates_are_not():
    # Word records the author's own template like this; seen in a real CV of the eval set.
    local = "file:///C:/Users/someone/AppData/Roaming/Microsoft/Templates/Resume.dotx"
    assert docx_findings(with_extra_parts(plain_docx(), {"word/_rels/settings.xml.rels": rels(TEMPLATE, local)})) == []
    for remote in (
        "https://evil.example/t.dotm",
        "\\\\evil.example\\share\\t.dotm",
        "file://evil.example/share/t.dotm",
    ):
        data = with_extra_parts(plain_docx(), {"word/_rels/settings.xml.rels": rels(TEMPLATE, remote)})
        assert docx_findings(data) == ["external_relationship"], remote


def test_embedded_images_are_fine():
    assert docx_findings(with_extra_parts(plain_docx(), {"word/embeddings/chart.png": b"\x89PNG"})) == []


def test_zip_bomb_is_rejected():
    bomb = with_extra_parts(plain_docx(), {"word/media/pad.bin": b"\x00" * (5 * 1024 * 1024)})
    assert docx_findings(bomb) == ["zip_bomb"]


def test_extract_refuses_active_docx_before_reading_text():
    with pytest.raises(DocumentError) as err:
        extract_document(with_extra_parts(plain_docx(), {"word/vbaProject.bin": b"\x00"}), DOCX_MIME)
    assert err.value.code == "active_content"


# ── PDF ─────────────────────────────────────────────────────────────────


def test_plain_pdf_and_uri_links_are_fine():
    data = pdf_with(
        lambda doc, page: page.insert_link(
            {"kind": pymupdf.LINK_URI, "uri": "https://github.com/jane", "from": pymupdf.Rect(72, 60, 200, 80)}
        )
    )
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        assert pdf_findings(doc) == []


def test_embedded_plain_data_is_allowed():
    # Diagram/design tools embed their XML source; seen in a real CV of the eval set.
    data = pdf_with(lambda doc, page: doc.embfile_add("diagram.xml", b"<mxfile/>"))
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        assert pdf_findings(doc) == []


def test_embedded_file_and_launch_action_are_found():
    embedded = pdf_with(lambda doc, page: doc.embfile_add("payload.exe", b"MZ\x90\x00"))
    launch = pdf_with(
        lambda doc, page: page.insert_link(
            {"kind": pymupdf.LINK_LAUNCH, "file": "calc.exe", "from": pymupdf.Rect(72, 60, 200, 80)}
        )
    )
    with pymupdf.open(stream=embedded, filetype="pdf") as doc:
        assert "embedded_file" in pdf_findings(doc)
    with pymupdf.open(stream=launch, filetype="pdf") as doc:
        assert pdf_findings(doc) == ["launch"]


def test_javascript_is_found():
    def add_script(doc, page):
        widget = pymupdf.Widget()
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_BUTTON
        widget.field_name = "b"
        widget.rect = pymupdf.Rect(72, 100, 150, 120)
        widget.script = 'app.alert("hi")'
        page.add_widget(widget)

    with pymupdf.open(stream=pdf_with(add_script), filetype="pdf") as doc:
        assert "javascript" in pdf_findings(doc)


def test_extract_refuses_active_pdf_before_ocr(monkeypatch):
    monkeypatch.setattr("core.text.extract.recognize", lambda *a, **k: pytest.fail("no OCR on rejected files"))
    data = pdf_with(lambda doc, page: doc.embfile_add("payload.exe", b"MZ"))
    with pytest.raises(DocumentError) as err:
        extract_document(data, PDF_MIME)
    assert err.value.code == "active_content"
    assert extract_document(data, PDF_MIME, reject_active_content=False).line_count == 1
