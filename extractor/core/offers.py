"""Job postings and PFE books → offers (schemas: core/schemas/offers.py). Two model steps, each checked by code:

- `offer_split`: which lines are context (the organisation, how to apply) and which are each offer, every range of
  it. Checked: ranges inside the document, offers' ranges not overlapping, each title found in its own lines.
  Rejected splits are asked again once with what was wrong.
- `offer_extract`: one offer from its lines and the context. Checked: every requirement, either-or group, field of
  study and language must quote the document; topics must be written in it. What isn't found is dropped and
  reported; when more than half the requirements go, the model is asked once more with the quotes it got wrong.

The model reads and decides; code only checks what it copied (README: the model extracts, code validates).
"""

from __future__ import annotations

import re

from core import prompts
from core.evidence import strip_line_numbers
from core.handlers import Context, _structured
from core.llm.base import InvalidOutput
from core.offer_check import _fold, verify_offer
from core.schemas.offers import (
    OfferExtractInput,
    OfferExtractOutput,
    OfferLLM,
    OfferSplitInput,
    OfferSplitLLM,
    OfferSplitResult,
)

SPLIT_RETRIES = 2
EXTRACT_RETRIES = 1


def numbered_lines(numbered_text: str) -> dict[int, str]:
    """{line number: the whole numbered line}."""
    out = {}
    for line in numbered_text.split("\n"):
        m = re.match(r"^L(\d+): ", line)
        if m:
            out[int(m.group(1))] = line
    return out


def lines_of(numbered_text: str, ranges) -> str:
    """The numbered lines of `ranges`, in document order, each once."""
    lines = numbered_lines(numbered_text)
    keep = sorted({n for r in ranges for n in range(r.first, r.last + 1) if n in lines})
    return "\n".join(lines[n] for n in keep)


def with_pages(numbered_text: str, pages: list[tuple[int, int, int]]) -> str:
    """The numbered text with `--- page N ---` before each page's first line (the split's strongest hint: a PFE book
    gives each project its own page). `pages`: (page number, first line, last line)."""
    starts = {first: number for number, first, _ in pages if first}
    out = []
    for line in numbered_text.split("\n"):
        m = re.match(r"^L(\d+): ", line)
        if m and int(m.group(1)) in starts:
            out.append(f"--- page {starts[int(m.group(1))]} ---")
        out.append(line)
    return "\n".join(out)


def check_offer_split(split: OfferSplitLLM, numbered_text: str) -> list[str]:
    """What is wrong with a split, or nothing."""
    lines = numbered_lines(numbered_text)
    last = max(lines) if lines else 0
    errors = []
    for r in [*split.context, *(r for o in split.offers for r in o.ranges)]:
        if r.first > r.last or r.last > last:
            errors.append(f"range L{r.first}–L{r.last} is not inside the document (L1–L{last})")
    owner: dict[int, str] = {}
    for o in split.offers:
        for r in o.ranges:
            for n in range(r.first, min(r.last, last) + 1):
                if n in owner and owner[n] != o.title:
                    errors.append(f"L{n} is in both “{owner[n]}” and “{o.title}”: a line belongs to one offer")
                    break
                owner[n] = o.title
        own = _fold(strip_line_numbers(lines_of(numbered_text, o.ranges)))
        if _fold(o.title) not in own:
            errors.append(f"the title “{o.title}” is not in its own lines: copy it exactly and include its line")
    return errors[:8]


async def handle_offer_split(inp: OfferSplitInput, ctx: Context) -> OfferSplitResult:
    system = prompts.system_prompt("offer_split", with_skills=False)
    user = inp.numbered_text
    # Room for about one offer per page (a PFE book gives each project its own): a long book's split is long too.
    max_tokens = 2000 + 120 * inp.numbered_text.count("\n--- page ")
    for attempt in range(SPLIT_RETRIES + 1):
        split = await _structured(ctx, system, user, OfferSplitLLM, max_tokens)
        errors = check_offer_split(split, inp.numbered_text)
        if not errors:
            return OfferSplitResult(split=split, attempts=attempt + 1)
        user = (
            inp.numbered_text
            + "\n\nYour previous answer was rejected:\n- "
            + "\n- ".join(errors)
            + "\nAnswer again, whole."
        )
    raise InvalidOutput("offer split rejected: " + "; ".join(errors[:3]))


async def handle_offer_extract(inp: OfferExtractInput, ctx: Context) -> OfferExtractOutput:
    system = prompts.system_prompt("offer_extract", with_skills=False)
    base = (
        f"Organisation: {inp.organization or 'not said'}\n\nContext lines (true of every offer):\n"
        f"{inp.context_text or '(none)'}\n\nThis offer's lines:\n{inp.offer_text}"
    )
    source = strip_line_numbers(inp.context_text + "\n" + inp.offer_text)
    user, best = base, None
    for attempt in range(EXTRACT_RETRIES + 1):
        offer = await _structured(ctx, system, user, OfferLLM, 2500)
        kept, dropped = verify_offer(offer, source)
        # Lost: a requirement whose quote isn't in the document. A domain or feature moved to the topics, or the same
        # skill twice, is not lost, and asking again would not bring it back.
        asked = sum(r.kind not in ("domain", "feature") for r in offer.requirements)
        lost = sum(d.startswith("requirement ") for d in dropped)
        if best is None or len(kept.requirements) > len(best[0].requirements):
            best = (kept, dropped, attempt + 1)
        if not (lost >= 2 and lost * 2 > asked):
            break
        user = (
            base
            + "\n\nIn your previous answer these quotes are not in the document:\n- "
            + "\n- ".join(dropped[:10])
            + "\nCopy each quote exactly from the lines above. Answer again, whole."
        )
    kept, dropped, attempts = best
    return OfferExtractOutput(offer=kept, dropped=dropped, attempts=attempts)


def offer_embed_text(offer: OfferLLM) -> str:
    """What an offer's vector is made of: the same kind of text as a candidate's (role, summary, skills), so the two
    compare well."""
    parts = [
        offer.title,
        offer.role or "",
        offer.summary,
        "Skills: " + ", ".join(r.skill for r in offer.requirements) if offer.requirements else "",
        "Topics: " + ", ".join(offer.topics) if offer.topics else "",
    ]
    return "\n".join(p for p in parts if p)
