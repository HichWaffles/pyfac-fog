"""Writes host/samples/*.pdf from resume_extractor's fictional CVs (examples/fictional_*.source.txt), so the class run
has CVs to send that belong to nobody.

    python host/make_samples.py [path/to/resume_extractor]       (writes only the samples that are missing)"""
from __future__ import annotations

import re
import sys
import textwrap
from pathlib import Path

import pymupdf

HERE = Path(__file__).resolve().parent
TOP, BOTTOM, LEFT, LEADING = 60, 790, 56, 13


def main() -> None:
    extractor = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent / "extractor"
    out = HERE / "samples"
    out.mkdir(exist_ok=True)
    sources = sorted((extractor / "examples").glob("fictional_*.source.txt"))
    if not sources:
        sys.exit(f"no fictional CVs in {extractor / 'examples'}")
    for src in sources:
        name = src.name.removeprefix("fictional_").removesuffix(".source.txt") + ".pdf"
        if (out / name).exists():                         # made once and committed: no new file ids at each run
            continue
        doc = pymupdf.open()
        page, y = doc.new_page(), TOP
        for line in src.read_text(encoding="utf-8").splitlines():
            line = re.sub(r"^L\d+: ?", "", line)              # the sources number their lines
            for part in textwrap.wrap(line, 95) or [""]:
                if y > BOTTOM:
                    page, y = doc.new_page(), TOP
                page.insert_text((LEFT, y), part, fontsize=10, fontname="helv")
                y += LEADING
        doc.save(out / name)
        doc.close()
        print(out / name)


if __name__ == "__main__":
    main()
