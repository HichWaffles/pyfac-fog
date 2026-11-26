"""The last step before a profile is stored: its contact and school fields, cleaned (spec 01 §6.8).

CVs built with icon fonts leave their icons in the extracted text as stray letters or symbols ("ć mohamed@enis.tn",
"× +216 99 930 145", found 2026-10-17), names come in capitals, and the school is written in whatever language the CV
is in ("National Engineering School of Sfax" for ENIS). Two layers:

- `clean_fields`: code, always applied. Keeps only what an email, phone number or link can be, drops private-use and
  control characters, and turns all-capital names into "Mohamed Yassine".
- the `cleanup` task (handlers.handle_cleanup, prompt core/prompts/cleanup.md): a model tidies the same fields and
  maps the school to one of the pyfac site's choices. Its answers are kept only when `accept_cleanup` finds they say
  what the CV says (same letters and digits, other casing or fewer symbols); the school choice is a fixed list.
"""

from __future__ import annotations

import re
import unicodedata

# The pyfac site's schools (pyfac/lib/profile/options.ts and admin/lib/profile-options.ts: keep the keys in sync).
# `names`: how each is written, in French and English, for the model to recognise it in either language.
ESTABLISHMENTS: list[tuple[str, list[str]]] = [
    ("enis", ["ENIS", "École Nationale d'Ingénieurs de Sfax", "National Engineering School of Sfax"]),
    (
        "isims",
        [
            "ISIMS",
            "Institut Supérieur d'Informatique et de Multimédia de Sfax",
            "Higher Institute of Computer Science and Multimedia of Sfax",
        ],
    ),
    ("fss", ["FSS", "Faculté des Sciences de Sfax", "Faculty of Sciences of Sfax"]),
    (
        "iset-sfax",
        [
            "ISET Sfax",
            "Institut Supérieur des Études Technologiques de Sfax",
            "Higher Institute of Technological Studies of Sfax",
        ],
    ),
    ("iit", ["IIT", "Institut International de Technologie", "International Institute of Technology (Sfax)"]),
    ("polytech-sfax", ["Polytech Sfax", "Polytechnique Sfax"]),
    (
        "insat",
        [
            "INSAT",
            "Institut National des Sciences Appliquées et de Technologie",
            "National Institute of Applied Science and Technology (Tunis)",
        ],
    ),
    (
        "ensi",
        ["ENSI", "École Nationale des Sciences de l'Informatique", "National School of Computer Science (Manouba)"],
    ),
    ("enit", ["ENIT", "École Nationale d'Ingénieurs de Tunis", "National Engineering School of Tunis"]),
    ("isi", ["ISI", "Institut Supérieur d'Informatique", "Higher Institute of Computer Science (Ariana)"]),
    (
        "supcom",
        [
            "SUP'COM",
            "SUPCOM",
            "École Supérieure des Communications de Tunis",
            "Higher School of Communication of Tunis",
        ],
    ),
    ("fst", ["FST", "Faculté des Sciences de Tunis", "Faculty of Sciences of Tunis"]),
    (
        "enicarthage",
        [
            "ENICarthage",
            "ENICar",
            "École Nationale d'Ingénieurs de Carthage",
            "National Engineering School of Carthage",
        ],
    ),
    ("esprit", ["ESPRIT", "École Supérieure Privée d'Ingénierie et de Technologies"]),
    ("smu-medtech", ["MedTech", "South Mediterranean University", "SMU"]),
    ("tek-up", ["TEK-UP", "TEKUP"]),
    ("sesame", ["SESAME", "SESAME University"]),
    ("eniso", ["ENISO", "École Nationale d'Ingénieurs de Sousse", "National Engineering School of Sousse"]),
    (
        "isitcom",
        ["ISITCom", "ISITCOM", "Institut Supérieur d'Informatique et des Techniques de Communication de Hammam Sousse"],
    ),
    ("enim", ["ENIM", "École Nationale d'Ingénieurs de Monastir", "National Engineering School of Monastir"]),
    ("fsm", ["FSM", "Faculté des Sciences de Monastir", "Faculty of Sciences of Monastir"]),
    ("enib", ["ENIB", "École Nationale d'Ingénieurs de Bizerte", "National Engineering School of Bizerte"]),
    ("enig", ["ENIG", "École Nationale d'Ingénieurs de Gabès", "National Engineering School of Gabès"]),
]
ESTABLISHMENT_KEYS = frozenset(key for key, _ in ESTABLISHMENTS)

# The contact and school fields this step owns (ContactInfo / DocumentMetadata names).
NAME_FIELDS = ("full_name", "first_name", "last_name")
FIELDS = (*NAME_FIELDS, "email", "phone", "linkedin_url", "github_url", "institution")

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PHONE_START_RE = re.compile(r"[+(0-9]")
URL_RE = re.compile(r"(?:https?://)?(?:www\.)?[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s]*)?")


def _drop_unprintable(text: str) -> str:
    """NFC, without private-use (icon font) characters, control and format characters (zero-width spaces)."""
    out = []
    for ch in unicodedata.normalize("NFC", text):
        cat = unicodedata.category(ch)
        if cat in ("Co", "Cc", "Cf", "Cs") and ch not in "\n\t":
            continue
        out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _trim_symbols(text: str) -> str:
    """Without symbols at either end ("× ", " •"): a value starts with a letter, digit, + or ( and ends with a letter,
    digit, ) or ."""
    start = 0
    while start < len(text) and not (text[start].isalnum() or text[start] in "+("):
        start += 1
    end = len(text)
    while end > start and not (text[end - 1].isalnum() or text[end - 1] in ")."):
        end -= 1
    return text[start:end].strip()


def _name_case(text: str) -> str:
    """'MOHAMED YASSINE' → 'Mohamed Yassine'; a name with any lowercase letter is left as written."""
    if not any(ch.isalpha() for ch in text) or any(ch.islower() for ch in text):
        return text
    return re.sub(r"[^\W\d_]+", lambda m: m.group(0)[0] + m.group(0)[1:].lower(), text)


def clean_name(value: str | None) -> str | None:
    if not value:
        return None
    text = _trim_symbols(_drop_unprintable(value))
    # A name has letters and no digits or @: anything else is a mis-read field.
    if not text or not any(ch.isalpha() for ch in text) or any(ch.isdigit() for ch in text) or "@" in text:
        return None
    return _name_case(text)


def clean_email(value: str | None) -> str | None:
    if not value:
        return None
    match = EMAIL_RE.search(_drop_unprintable(value))
    return match.group(0).lower() if match else None


def clean_phone(value: str | None) -> str | None:
    """From the first +, ( or digit; only digits, spaces, + ( ) - . kept; at least 8 digits, at most 15 (E.164)."""
    if not value:
        return None
    text = _drop_unprintable(value)
    start = PHONE_START_RE.search(text)
    if not start:
        return None
    kept = re.sub(r"[^0-9+()\-. ]", "", text[start.start() :])
    kept = re.sub(r"\s+", " ", kept).strip(" -.")
    digits = re.sub(r"\D", "", kept)
    return kept if 8 <= len(digits) <= 15 else None


def clean_url(value: str | None, host: str) -> str | None:
    """A link on `host` (linkedin.com, github.com), without the symbols around it."""
    if not value:
        return None
    text = _drop_unprintable(value)
    for match in URL_RE.finditer(text):
        url = match.group(0).rstrip(".,;)")
        if host in url.lower():
            return url
    return None


def clean_institution(value: str | None) -> str | None:
    if not value:
        return None
    text = _trim_symbols(_drop_unprintable(value))
    return text or None


def clean_fields(fields: dict[str, str | None]) -> dict[str, str | None]:
    """The code layer: each field as it can only be (see the module docstring). Unknown keys are dropped."""
    out: dict[str, str | None] = {k: clean_name(fields.get(k)) for k in NAME_FIELDS}
    out["email"] = clean_email(fields.get("email"))
    out["phone"] = clean_phone(fields.get("phone"))
    out["linkedin_url"] = clean_url(fields.get("linkedin_url"), "linkedin.com")
    out["github_url"] = clean_url(fields.get("github_url"), "github.com")
    out["institution"] = clean_institution(fields.get("institution"))
    return out


def _letters(text: str) -> str:
    """Letters and digits only, without case or accents: what must not change when a value is only tidied."""
    folded = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in folded if ch.isalnum() and not unicodedata.combining(ch))


def _same_value(new: str, old: str) -> bool:
    """The model's value is the CV's, tidied: its letters and digits are all there, in order, in the CV's value
    (other casing, accents, or fewer stray symbols), and it keeps most of them (nothing important cut off)."""
    a, b = _letters(new), _letters(old)
    return bool(a) and a in b and len(a) >= 0.6 * len(b)


def establishment_for(institution: str | None) -> str | None:
    """The code's own guess, when the model gave none: a known acronym as a whole word, or a known full name."""
    if not institution:
        return None
    folded = _letters(institution)
    for key, names in ESTABLISHMENTS:
        for name in names:
            if len(name) <= 12 and name.upper() == name and " " not in name:
                if re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", institution):
                    return key
            elif len(_letters(name)) >= 8 and _letters(name) in folded:
                return key
    return None


def accept_cleanup(
    original: dict[str, str | None], cleaned: dict[str, str | None], proposed: dict[str, str | None]
) -> tuple[dict[str, str | None], list[str]]:
    """The model's answer, field by field, over the code layer's (`cleaned`): kept only where it is the CV's value
    tidied (`_same_value` against the CV's own text), or a valid email / phone / link found in it. Returns the
    fields and what the model changed (for the profile's warnings, never personal data)."""
    out = dict(cleaned)
    changed: list[str] = []
    for field in FIELDS:
        value = (proposed.get(field) or "").strip()
        source = original.get(field) or ""
        if not value or not source:
            continue
        if field == "email":
            ok = clean_email(value) == value.lower() and value.lower() in _drop_unprintable(source).lower()
            value = value.lower()
        elif field == "phone":
            ok = clean_phone(value) is not None and re.sub(r"\D", "", value) in re.sub(r"\D", "", source)
        elif field in ("linkedin_url", "github_url"):
            ok = clean_url(value, "linkedin.com" if field == "linkedin_url" else "github.com") == value and _same_value(
                value, source
            )
        else:
            ok = _same_value(value, source) and (field not in NAME_FIELDS or clean_name(value) is not None)
        if ok and value != out.get(field):
            out[field] = value
            changed.append(field)
    return out, changed
