"""Local Tesseract OCR of one rendered PDF page.

Ported from talent-matcher (modules/phase1/ocr.py). Changes: a missing Tesseract
binary raises `OcrUnavailable` (a node capability problem, not a document problem),
and the language string is passed in by the caller.
"""

import csv
import io
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pymupdf

MAX_RENDER_PIXELS = 40_000_000


class OcrUnavailable(RuntimeError):
    """Tesseract or a requested language pack is not installed on this executor."""


def tesseract_executable() -> str | None:
    executable = os.environ.get("TESSERACT_CMD") or shutil.which("tesseract")
    if not executable:
        candidate = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Tesseract-OCR/tesseract.exe"
        executable = str(candidate) if candidate.is_file() else None
    return executable


def recognize(page, language="eng+fra", dpi=300, timeout=60):
    """Return (words, mean confidence) for a page; words carry bbox in PDF points."""
    executable = tesseract_executable()
    if not executable:
        raise OcrUnavailable("Tesseract not found; install it or set TESSERACT_CMD")
    scale = dpi / 72
    if page.rect.width * page.rect.height * scale * scale > MAX_RENDER_PIXELS:
        raise ValueError("OCR render exceeds 40 million pixels; lower the OCR DPI")
    with tempfile.TemporaryDirectory(prefix="cv-ocr-") as directory:
        image = Path(directory) / "page.png"
        page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False).save(image)
        result = subprocess.run(
            [executable, str(image), "stdout", "-l", language, "--psm", "3", "tsv"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if result.returncode:
        stderr = result.stderr.strip()
        if "Failed loading language" in stderr or "Error opening data file" in stderr:
            raise OcrUnavailable("Tesseract language data missing: " + stderr)
        raise RuntimeError("Tesseract failed: " + stderr)
    words = []
    confidences = []
    for row in csv.DictReader(io.StringIO(result.stdout), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row["level"] != "5" or not row["text"].strip():
            continue
        x, y, w, h = (int(row[k]) for k in ("left", "top", "width", "height"))
        confidence = float(row["conf"])
        words.append(
            {
                "text": row["text"].strip(),
                "bbox": [x / scale, y / scale, (x + w) / scale, (y + h) / scale],
                "line_id": [row["block_num"], row["par_num"], row["line_num"]],
                "confidence": confidence,
            }
        )
        confidences.append(confidence)
    return words, round(sum(confidences) / len(confidences), 2) if confidences else None
