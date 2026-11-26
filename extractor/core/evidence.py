"""Literal evidence matching and label normalisation.

Ported from talent-matcher (`_evidence` in modules/phase2/extractor.py and
`normalize` in modules/phase3/linking.py). A claim is only kept if its quote
occurs literally in the source text. Whitespace may differ, and case is
ignored, but words may not be changed. Boundaries treat `+` and `#` as part of
a word, so "C" is not evidence for "C++" or "C#".
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_LINE_PREFIX = re.compile(r"^L\d+: ", re.MULTILINE)


@dataclass(frozen=True)
class Span:
    quote: str  # the source text exactly as it appears (original spacing and case)
    start: int  # character offsets into the searched text
    end: int


def find_evidence(text: str, phrase: str) -> Span | None:
    """Return the first literal occurrence of `phrase` in `text`, or None."""
    if not phrase or not phrase.strip():
        return None
    pattern = r"\s+".join(re.escape(part) for part in phrase.split())
    pattern = r"(?<![\w+#])" + pattern + r"(?![\w+#])"
    match = re.search(pattern, text, re.IGNORECASE)
    return Span(text[match.start() : match.end()], match.start(), match.end()) if match else None


def strip_line_numbers(numbered_text: str) -> str:
    """'L001: foo\\nL002: bar' → 'foo\\nbar', so quotes spanning lines can be matched."""
    return _LINE_PREFIX.sub("", numbered_text)


def normalize_label(label: str) -> str:
    """Key for exact skill lookups. Keeps accents and the punctuation that tells C, C++, C# and .NET apart."""
    label = unicodedata.normalize("NFKC", label).casefold()
    label = label.translate(str.maketrans({"’": "'", "‘": "'", "–": "-", "—": "-"}))
    return re.sub(r"\s+", " ", label).strip()


def spells_out(key: str, names) -> bool:
    """Whether a normalised label `key` is one of `names`' initials ("ocr": optical character recognition software) or
    words of it: how a short label that is only an alternative of several concepts picks the one it names (ESCO
    lists "OCR" under OCR software and under computer vision)."""
    for name in names:
        words = [w for w in re.split(r"[^\w+#]+", name) if w]
        initials = "".join(w[0] for w in words)
        if (len(key) >= 2 and initials.startswith(key)) or re.search(rf"(?<!\w){re.escape(key)}(?!\w)", name):
            return True
    return False


_STOP = {
    "and",
    "the",
    "for",
    "with",
    "des",
    "les",
    "une",
    "pour",
    "avec",
    "aux",
    "of",
    "in",
    "to",
    "de",
    "du",
    "la",
    "le",
    "et",
    "en",
    "a",
    "an",
    "on",
    "d",
    "l",
}


def _stem(word: str) -> str:
    for suffix in ("ings", "ing", "ments", "ment", "ies", "es", "s", "ion", "ions"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def label_covers(mention: str, labels: list[str]) -> bool:
    """True when one of the concept's labels covers every content word of the mention ("mentoring" → "mentor
    individual employees"). Guards semantic links against a concept that only shares the topic: "teamwork" was
    validated as "work in a logistics team" (golden run, 2026-10-13)."""
    words = [w for w in re.findall(r"[^\W_]+", mention.casefold()) if w not in _STOP]
    compact = "".join(words)
    for label in labels:
        lw = [w for w in re.findall(r"[^\W_]+", label.casefold()) if w not in _STOP]
        stems = {_stem(w) for w in lw}
        if compact and any(compact == w or compact == _stem(w) for w in lw):
            return True
        if words and all(
            any(_stem(w) == s or (len(_stem(w)) >= 4 and s.startswith(_stem(w))) for s in stems) for w in words
        ):
            return True
    return False
