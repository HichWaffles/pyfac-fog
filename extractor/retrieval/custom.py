"""A team's own job posting or resume, sent as text or as JSON, matched as a stored offer or resume would be.

- A posting as text is read by the model with the prompt that reads offers in PFE books (core/prompts/offer_extract.md,
  schema OfferLLM), and kept only where its quotes are in the text (core/offer_check.py verify_offer).
- A resume as text is read into its headline, a summary and its skills (prompt retrieval/prompts/resume_gist.md),
  each skill kept only if its quote is in the text.
- As JSON, neither is read: the team's fields are used as they are.

A reading is cached for good by the text, the model and the prompt's version (in memory and in search_intents, as
searches are), so the same text is read once. Uncached readings are limited per caller and in all per hour; past a
limit, or if the model fails or no model is set, the call is refused (429 / 503): a posting's words alone would rank
nothing well.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict, deque
from pathlib import Path

import asyncpg
from pydantic import BaseModel, Field

from core import prompts
from core.offer_check import _fold, verify_offer
from core.schemas.offers import OfferLLM
from retrieval.intent import normalize_query

log = logging.getLogger("retrieval.custom")

MAX_TEXT = 12_000  # characters: a full posting or a two-page resume
READS_PER_CALLER_HOUR = 300  # uncached readings; cached ones are free
READS_PER_HOUR = 3000
READ_TIMEOUT_S = 90.0

OFFER_PROMPT = prompts.system_prompt("offer_extract", with_skills=False)
GIST_PROMPT = (Path(__file__).parent / "prompts" / "resume_gist.md").read_text(encoding="utf-8")


class GistSkill(BaseModel):
    name: str = Field(..., min_length=1, max_length=80, description="The skill by its usual name")
    quote: str = Field(
        ..., min_length=1, max_length=200, description="The words of the text that say they have it, copied exactly"
    )


class ResumeGist(BaseModel):
    """One person, read from a short text."""

    headline: str | None = Field(None, max_length=200)
    summary: str = Field("", max_length=800)
    skills: list[GistSkill] = Field(default_factory=list, max_length=30)


class CustomJob(BaseModel):
    """A posting as JSON: what it asks for, as a recruiter's corrections of an offer would say it."""

    title: str = Field(..., min_length=1, max_length=200)
    summary: str = Field("", max_length=2000, description="What the work is, in a few sentences")
    must: list[str] = Field(default_factory=list, max_length=8, description="Skills it needs")
    nice: list[str] = Field(default_factory=list, max_length=8, description="Skills that are a plus")
    topics: list[str] = Field(default_factory=list, max_length=6, description="What the work is about")


class CustomResume(BaseModel):
    """A resume as JSON: what a profile's candidate vector is made of, and its skills, strongest first."""

    headline: str | None = Field(None, max_length=200)
    summary: str = Field("", max_length=2000)
    skills: list[str] = Field(default_factory=list, max_length=40)


def keep_quoted(gist: ResumeGist, text: str) -> ResumeGist:
    """Only the skills whose quote is in the text, each once."""
    folded, seen, kept = _fold(text), set(), []
    for s in gist.skills:
        key = _fold(s.name)
        if key and key not in seen and _fold(s.quote) in folded:
            seen.add(key)
            kept.append(s)
    return gist.model_copy(update={"skills": kept})


def clean(items: list[str], n: int) -> list[str]:
    out: list[str] = []
    for x in items:
        x = re.sub(r"\s+", " ", x).strip()[:80]
        if x and _fold(x) not in {_fold(y) for y in out}:
            out.append(x)
    return out[:n]


class Refused(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


class TextReader:
    """Reads a posting (OfferLLM) or a resume (ResumeGist) once per text, model and prompt."""

    KINDS = {"offer": (OFFER_PROMPT, OfferLLM, 2500), "resume": (GIST_PROMPT, ResumeGist, 1500)}

    def __init__(self, pool: asyncpg.Pool, llm) -> None:
        self.pool, self.llm = pool, llm
        self.memory: OrderedDict[str, BaseModel] = OrderedDict()
        self.flying: dict[str, asyncio.Task] = {}
        self.calls: dict[str, deque] = {}
        self.all_calls: deque = deque()

    def key(self, kind: str, text: str) -> str:
        system, schema, _ = self.KINDS[kind]
        version = hashlib.sha256(
            (system + json.dumps(schema.model_json_schema(), sort_keys=True)).encode()
        ).hexdigest()[:16]
        return hashlib.sha256(f"custom|{kind}|{version}|{self.llm.model}|{normalize_query(text)}".encode()).hexdigest()

    def _budget(self, caller: str) -> bool:
        now = time.monotonic()
        mine = self.calls.setdefault(caller, deque())
        for d in (mine, self.all_calls):
            while d and now - d[0] > 3600:
                d.popleft()
        if len(mine) >= READS_PER_CALLER_HOUR or len(self.all_calls) >= READS_PER_HOUR:
            return False
        mine.append(now)
        self.all_calls.append(now)
        return True

    async def read(self, kind: str, text: str, caller: str) -> tuple[BaseModel, str]:
        """(the reading, where it came from: memory | database | model). Refused: no model, over budget, or failed."""
        if self.llm is None:
            raise Refused(503, "reading texts is not set up: send the JSON form instead")
        system, schema, tokens = self.KINDS[kind]
        key = self.key(kind, text)
        if key in self.memory:
            self.memory.move_to_end(key)
            return self.memory[key], "memory"
        row = await self.pool.fetchrow("SELECT intent FROM search_intents WHERE key = $1", key)
        if row is not None:
            value = schema.model_validate(row["intent"])
            self._remember(key, value)
            return value, "database"
        task = self.flying.get(key)
        if task is None:
            if not self._budget(caller):
                raise Refused(
                    429,
                    f"at most {READS_PER_CALLER_HOUR} new texts read an hour per key: send the JSON "
                    "form, or a text already read",
                )
            task = asyncio.get_running_loop().create_task(self._read_and_keep(kind, key, text))
            self.flying[key] = task
            task.add_done_callback(lambda _: self.flying.pop(key, None))
        value = await asyncio.shield(task)
        if value is None:
            raise Refused(503, "the text could not be read right now, try again in a minute")
        return value, "model"

    def _remember(self, key: str, value: BaseModel) -> None:
        self.memory[key] = value
        self.memory.move_to_end(key)
        while len(self.memory) > 2000:
            self.memory.popitem(last=False)

    async def _read_and_keep(self, kind: str, key: str, text: str) -> BaseModel | None:
        system, schema, tokens = self.KINDS[kind]
        user = (
            f"Organisation: not said\n\nContext lines (true of every offer):\n(none)\n\nThis offer's lines:\n{text}"
            if kind == "offer"
            else f"Text:\n{text}"
        )
        try:
            result = await asyncio.wait_for(
                self.llm.structured(system=system, user=user, schema=schema, max_output_tokens=tokens), READ_TIMEOUT_S
            )
        except Exception as exc:
            log.warning("the model could not read a custom %s: %s", kind, exc)
            return None
        value = verify_offer(result.value, text)[0] if kind == "offer" else keep_quoted(result.value, text)
        self._remember(key, value)
        try:
            await self.pool.execute(
                """INSERT INTO search_intents(key, query, intent, model) VALUES($1,$2,$3,$4)
                                       ON CONFLICT (key) DO NOTHING""",
                key,
                f"[{kind}] {normalize_query(text)}"[:700],
                value.model_dump(),
                self.llm.model,
            )
        except Exception:
            log.exception("could not keep the reading of a custom %s", kind)
        return value
