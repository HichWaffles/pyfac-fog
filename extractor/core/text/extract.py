"""File bytes → line-numbered text. This is the work of the `extract_text` task.

PDF handling (word coordinates, column reading order, OCR of scanned or mixed
pages, merging of OCR words that the native layer lacks, blank-page detection,
native-word-gap cross-check) is ported from talent-matcher
(modules/phase1/parser.py). Changes: input is bytes rather than a path, problems
with the file raise `DocumentError` with a spec 01 §16.3 code, and the result is
numbered lines instead of one free-text blob.

Runs on nodes, or in the local executor's process pool. Never in the orchestrator's
event loop.
"""

from __future__ import annotations

import io
import re
import subprocess
import textwrap
import unicodedata
import zipfile
from collections import Counter
from hashlib import sha256

import pymupdf
from docx import Document

from core.schemas.text import ExtractTextOutput, PageInfo

from .active_content import docx_findings, pdf_findings
from .file_type import DOCX_MIME, PDF_MIME
from .layout import ordered_regions
from .ocr import OcrUnavailable, recognize, tesseract_executable

LOW_OCR_CONFIDENCE = 75


class DocumentError(ValueError):
    """The file itself is unusable. `code` is one of the spec 01 §16.3 document error codes."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


# Typographic ligatures (ﬁ, ﬂ, ﬃ …): PDFs keep them as single characters, so "Certified" would never match.
_LIGATURES = str.maketrans(
    {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}
)


# Some PDF fonts map their separator glyph to "¼" followed by a zero-width space ("Company ¼ City"): a real CV put
# it in every company name (2026-10-15). A fraction is never followed by one, so the pair is a separator.
_FONT_SEPARATOR = re.compile("\u00bc\u200b")
_FRACTIONS = "¼-¾⅐-⅞"
_ICON_AT_START = re.compile(rf"(?m)^[ \t]*[{_FRACTIONS}](?!\d)[ \t]*")
_ICON_FRACTION = re.compile(rf"(?<!\d)[{_FRACTIONS}](?!\d)")
# Invisible characters (zero-width spaces and joiners, word joiner, BOM, soft hyphen) break literal matching.
_INVISIBLE = str.maketrans("", "", "\u200b\u200c\u200d\u2060\ufeff\u00ad")


# LaTeX PDFs often give an accent as its own spacing character before the letter: "Ing´enieurs", "1`ere ann´ee",
# "Fran¸cais" (a Tunisian CV, 2026-10-15). Recomposed, so names match and read as written: only an accent before (or a
# cedilla beside) a letter that takes it in French or Spanish, so a lone backquote or caret elsewhere is left alone.
_SPACING_ACCENTS = {
    "´": ("́", "aeiouAEIOU"),
    "`": ("̀", "aeuAEU"),
    "^": ("̂", "aeiouAEIOU"),
    "ˆ": ("̂", "aeiouAEIOU"),
    "¨": ("̈", "eiuyEIUY"),
    "~": ("̃", "nN"),
    "˜": ("̃", "nN"),
}
_LOOSE_ACCENT = re.compile(r"([´`^ˆ¨~˜])\s?([A-Za-z])")
_LOOSE_CEDILLA = re.compile(r"¸\s?([cC])|([cC])\s?¸")


def _compose_accents(text: str) -> str:
    def accent(m: re.Match) -> str:
        mark, letters = _SPACING_ACCENTS[m.group(1)]
        return unicodedata.normalize("NFC", m.group(2) + mark) if m.group(2) in letters else m.group(0)

    text = _LOOSE_ACCENT.sub(accent, text)
    return _LOOSE_CEDILLA.sub(lambda m: unicodedata.normalize("NFC", (m.group(1) or m.group(2)) + "̧"), text)


def clean_text(text: str) -> str:
    """Remove control characters and normalize whitespace without merging lines."""
    text = _FONT_SEPARATOR.sub("|", text).translate(_INVISIBLE)
    # Icon fonts (a pin, a building) come out as fraction signs: "½ FashionCloud" opened six lines of one CV
    # (2026-10-15). Not beside a digit, a fraction sign is an icon: dropped at a line's start, a separator elsewhere.
    text = _ICON_AT_START.sub("", text)
    text = _ICON_FRACTION.sub("|", text)
    text = _compose_accents(text)
    text = text.translate(_LIGATURES).replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _additional_ocr_words(native: list[dict], recognized: list[dict]) -> list[dict]:
    """Keep OCR words outside the native layer, allowing small glyph-box offsets."""

    def token(value):
        return "".join(c for c in value.casefold() if c.isalnum())

    boxes = [(pymupdf.Rect(w["bbox"]), token(w["text"])) for w in native]
    additions = []
    for word in recognized:
        key = token(word["text"])
        if not key:
            continue
        box = pymupdf.Rect(word["bbox"])
        # Tiny lower-case single glyphs on decorated pages are often icon noise.
        # Upper-case C/R and other possible technical names still count as text.
        if len(key) == 1 and word["text"].islower() and box.height < 8:
            continue
        area = max(box.get_area(), 1)
        covered = sum((box & other).get_area() for other, _ in boxes) / area
        if covered >= 0.4:
            continue
        # PDF glyph metrics can shift a word relative to its rendered position.
        if any(
            key == name and box.intersects(other + (-margin, -margin, margin, margin))
            for other, name in boxes
            for margin in [max(4, other.height * 2)]
        ):
            continue
        additions.append(word)
    return additions


def _blank_page(page) -> bool:
    """Conservatively confirm an empty rendered page, including annotation checks."""
    if page.get_image_info() or page.get_drawings() or page.first_annot is not None:
        return False
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(1, 1), colorspace=pymupdf.csGRAY, alpha=False)
    return bool(pixmap.samples) and min(pixmap.samples) >= 254


def _join_letter_spaced(words: list[dict]) -> list[dict]:
    """Letter-spaced headings and names ("S T A G E   C H E Z   A C M E") come out of the PDF as one word per letter
    (a Tunisian CV, 2026-10-15). Runs of 3+ single letters on one line are joined back, split into words where the
    gap is clearly wider than the gap between letters."""
    out: list[dict] = []
    i = 0
    while i < len(words):
        j = i
        while (
            j < len(words)
            and len(words[j]["text"]) == 1
            and words[j]["text"].isalpha()
            and words[j]["line_id"] == words[i]["line_id"]
        ):
            j += 1
        if j - i < 3:
            out.append(words[i])
            i += 1
            continue
        run = words[i:j]
        gaps = [b["bbox"][0] - a["bbox"][2] for a, b in zip(run, run[1:])]
        letter_gap = sorted(gaps)[len(gaps) // 2]
        group = [run[0]]
        for gap, w in zip(gaps, run[1:]):
            if gap > max(1.8 * letter_gap, letter_gap + 1.5):
                out.append(_merged(group))
                group = []
            group.append(w)
        out.append(_merged(group))
        i = j
    return out


def _merged(group: list[dict]) -> dict:
    boxes = [w["bbox"] for w in group]
    return {
        **group[0],
        "text": "".join(w["text"] for w in group),
        "bbox": [
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        ],
    }


def _native_word_gap(page, words) -> int:
    """Detect substantial text missing from coordinate-word extraction."""

    def tokens(text):
        return Counter(re.findall(r"\w+(?:[+#]+)?", text.casefold()))

    plain = tokens(page.get_text("text"))
    positioned = tokens(" ".join(w["text"] for w in words))
    missing = sum((plain - positioned).values())
    return missing if missing >= 3 and missing / max(sum(plain.values()), 1) >= 0.02 else 0


def _pdf_pages(
    data: bytes, *, ocr_mode: str, ocr_language: str, ocr_dpi: int, max_pages: int, reject_active_content: bool
) -> list[dict]:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # pymupdf raises several exception types for broken files
        raise DocumentError("corrupt_document", "The PDF cannot be opened") from exc
    pages = []
    with doc:
        if doc.needs_pass:
            raise DocumentError("encrypted_document", "Password-protected PDF is unsupported")
        # Before any page is read or rendered for OCR.
        if reject_active_content and (findings := pdf_findings(doc)):
            raise DocumentError("active_content", "PDF contains active content: " + ", ".join(findings))
        if len(doc) > max_pages:
            raise DocumentError("too_many_pages", f"The PDF has {len(doc)} pages; the limit is {max_pages}")
        for number in range(1, len(doc) + 1):
            page = doc[number - 1]
            words = _join_letter_spaced(
                [{"bbox": list(w[:4]), "text": w[4], "line_id": list(w[5:7])} for w in page.get_text("words")]
            )
            substantial_image = any(
                pymupdf.Rect(info["bbox"]).get_area() >= page.rect.get_area() * 0.2 for info in page.get_image_info()
            )
            native_gap = _native_word_gap(page, words) if words else 0
            warnings = []
            if native_gap:
                warnings.append(
                    f"Coordinate word extraction omits {native_gap} native text tokens; OCR cross-check applied"
                )
            source, confidence = "native", None
            needs_ocr = False
            # A verified blank separator/trailing page must not block a readable CV.
            blank = not words and len(doc) > 1 and _blank_page(page)
            if blank:
                source = "blank"
            elif ocr_mode == "always" or (ocr_mode == "auto" and (not words or substantial_image or native_gap)):
                try:
                    recognized, confidence = recognize(page, language=ocr_language, dpi=ocr_dpi)
                    if ocr_mode == "auto" and words and recognized:
                        additions = _additional_ocr_words(words, recognized)
                        if additions:
                            words = words + [dict(w, line_id=["ocr", *w.get("line_id", [])]) for w in additions]
                            source = "native+ocr"
                            warnings.append("Merged additional OCR words with native text")
                            if any(w.get("confidence", confidence or 0) < LOW_OCR_CONFIDENCE for w in additions):
                                warnings.append("Additional OCR words have low confidence")
                    elif recognized and (ocr_mode == "always" or len(recognized) >= len(words)):
                        words, source = recognized, "ocr"
                    elif words:
                        warnings.append("OCR returned less text than the native layer; kept native text")
                        needs_ocr = True
                    else:
                        source = "ocr"
                        warnings.append("OCR found no readable text")
                    if "ocr" in source and confidence is not None and confidence < LOW_OCR_CONFIDENCE:
                        warnings.append("Low OCR confidence")
                except OcrUnavailable:
                    raise
                except (RuntimeError, ValueError, OSError) as exc:
                    warnings.append(str(exc))
                    needs_ocr = True
                except subprocess.TimeoutExpired:
                    warnings.append("OCR timed out after 60 seconds")
                    needs_ocr = True
            elif ocr_mode == "off" and (not words or substantial_image or native_gap):
                warnings.append("OCR disabled; scanned content may be missing")
                needs_ocr = True
            regions = ordered_regions(words)
            text = clean_text("\n".join(r["text"] for r in regions))
            pages.append(
                {
                    "page_number": number,
                    "text": text,
                    "extraction_method": source,
                    "ocr_confidence": confidence if "ocr" in source else None,
                    "warnings": warnings,
                    "needs_ocr": needs_ocr or (not text and not blank),
                }
            )
    return pages


def _docx_pages(data: bytes, *, reject_active_content: bool) -> list[dict]:
    # DOCX is flow-based: one logical section, NOT a real page count.
    # The orchestrator already ran this check at upload; repeating it keeps the handler safe on its own.
    if reject_active_content and (findings := docx_findings(data)):
        code = "corrupt_document" if findings in (["zip_bomb"], ["corrupt_container"]) else "active_content"
        raise DocumentError(code, "DOCX rejected: " + ", ".join(findings))
    try:
        doc = Document(io.BytesIO(data))
    except (zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise DocumentError("corrupt_document", "The DOCX cannot be opened") from exc
    chunks = []
    for block in doc.iter_inner_content():
        if hasattr(block, "rows"):
            for row in block.rows:
                chunks.append(" | ".join(cell.text for cell in row.cells))
        else:
            chunks.append(block.text)
    text = clean_text("\n".join(chunks))
    return [
        {
            "page_number": 1,
            "text": text,
            "extraction_method": "docx",
            "ocr_confidence": None,
            "warnings": [],
            "needs_ocr": False,
        }
    ]


def _number(pages: list[dict], max_line_chars: int) -> tuple[list[str], list[PageInfo]]:
    """Split page text into non-empty lines, wrap long ones, and record each page's line range."""
    lines: list[str] = []
    infos: list[PageInfo] = []
    for page in pages:
        first = len(lines) + 1
        for raw in page["text"].split("\n"):
            raw = raw.strip()
            if raw:
                lines.extend(textwrap.wrap(raw, width=max_line_chars, break_on_hyphens=False) or [raw])
        produced = len(lines) >= first
        infos.append(
            PageInfo(
                page_number=page["page_number"],
                first_line=first if produced else None,
                last_line=len(lines) if produced else None,
                extraction_method=page["extraction_method"],
                ocr_confidence=page["ocr_confidence"],
                needs_ocr=page["needs_ocr"],
                warnings=page["warnings"],
            )
        )
    return lines, infos


def extract_document(
    data: bytes,
    content_type: str,
    *,
    max_pages: int = 15,
    max_lines: int = 1500,
    max_line_chars: int = 300,
    ocr_mode: str = "auto",
    ocr_languages: list[str] | None = None,
    ocr_dpi: int = 300,
    reject_active_content: bool = True,
) -> ExtractTextOutput:
    """Turn a PDF/DOCX into numbered text. Raises DocumentError for unusable files and
    OcrUnavailable when OCR is needed but this executor can't do it."""
    if ocr_mode not in {"auto", "always", "off"}:
        raise ValueError("OCR mode must be auto, always or off")
    if content_type == PDF_MIME:
        fmt = "pdf"
        pages = _pdf_pages(
            data,
            ocr_mode=ocr_mode,
            ocr_language="+".join(ocr_languages or ["eng", "fra"]),
            ocr_dpi=ocr_dpi,
            max_pages=max_pages,
            reject_active_content=reject_active_content,
        )
    elif content_type == DOCX_MIME:
        fmt = "docx"
        pages = _docx_pages(data, reject_active_content=reject_active_content)
    elif content_type == "text/plain":
        # Pasted text (job postings): checked to be plain UTF-8 at upload; nothing in it can run.
        fmt = "text"
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DocumentError("corrupt_document", "The text is not UTF-8") from exc
        pages = [
            {
                "page_number": 1,
                "text": clean_text(text),
                "extraction_method": "text",
                "ocr_confidence": None,
                "warnings": [],
                "needs_ocr": False,
            }
        ]
    else:
        raise DocumentError("corrupt_document", f"Unsupported content type {content_type!r}")

    lines, infos = _number(pages, max_line_chars)
    if not lines:
        raise DocumentError("empty_document", "No readable text, even after OCR")
    if len(lines) > max_lines:
        raise DocumentError("document_too_long", f"{len(lines)} lines after normalisation; the limit is {max_lines}")

    width = max(3, len(str(len(lines))))
    numbered = "\n".join(f"L{i:0{width}d}: {line}" for i, line in enumerate(lines, 1))
    warnings = [f"Page {p.page_number}: {w}" for p in infos for w in p.warnings]
    if fmt == "docx":
        warnings.append("DOCX has no reliable page count; embedded images are not OCRed")
    return ExtractTextOutput(
        source_sha256=sha256(data).hexdigest(),
        format=fmt,
        numbered_text=numbered,
        line_count=len(lines),
        page_count=len(pages) if fmt == "pdf" else None,
        pages=infos,
        status="partial" if any(p.needs_ocr for p in infos) else "success",
        ocr_used=any("ocr" in p.extraction_method for p in infos),
        warnings=warnings,
        extractor={"pymupdf": pymupdf.VersionBind, "tesseract": "available" if tesseract_executable() else None},
    )
