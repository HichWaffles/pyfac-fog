"""A recruiter's search, read by the model once per wording into structured requirements (schema SearchIntent, prompt
retrieval/prompts/search.md): skills it must have and skills that help, where the students should be, what they
study and where, what the work is about, the roles hired for, the spoken languages and levels asked, the certificates
asked, and names to find as written. The model reads; code checks and matches.

- Checked: a status or school must be one of the site's keys (the schema allows nothing else); a location, topic,
  role or name must be in the search as typed (case and accents aside), or it is dropped; no item twice, none over 60
  characters, a skill never both required and optional, nor a spoken language asked. Where each item was read from (`said`) is kept only for words
  that are in the search: the page underlines them there.
- Cached: in memory (LRU) and in search_intents, by the search folded (case, accents, spacing), the model and the
  prompt's version, so a wording is read once, ever, until the prompt or the model changes. Identical searches made at
  the same time share one call.
- Bounded: searches are at most MAX_QUERY characters; uncached reads are limited per recruiter and in all per hour.
  Past a limit, or if the model fails, the search runs on the words as typed (no model), which is never an error.
- Checked against the students: a must-have nobody has is shown back to the model once (`recheck`, retrieval/
  ranking.py settle): "nobody lists these as skills: is each one really a skill?". The answer is cached like a reading,
  under the reading's key and the skills questioned.
- Quick: a search waits at most WAIT_S for a reading. A slower one (a cold model) goes on in the background, up to
  READ_TIMEOUT_S, and is cached for the next time; this time the search runs on the words as typed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import unicodedata
from collections import OrderedDict, deque
from pathlib import Path
from typing import Literal

import asyncpg
from pydantic import BaseModel, Field

from core.cleanup import ESTABLISHMENTS
from core.schemas.tasks import IsoLanguage

log = logging.getLogger("retrieval.intent")

MAX_QUERY = 600  # characters: a brief or a project's description, not a full job post
MEMORY_ENTRIES = 5000
LLM_PER_RECRUITER_HOUR = 60  # uncached reads; cached ones are free and unlimited
LLM_PER_HOUR = 600
WAIT_S = 8.0  # a search never waits longer than this for its reading
READ_TIMEOUT_S = 180.0  # a reading still finishing in the background is dropped after this

StatusKey = Literal["engineering_cycle", "licence", "master", "doctorate", "graduate", "other"]
SchoolKey = Literal[tuple(key for key, _ in ESTABLISHMENTS)]  # type: ignore[valid-type]

PROMPT = (
    (Path(__file__).parent / "prompts" / "search.md")
    .read_text(encoding="utf-8")
    .replace("{schools}", "\n".join(f"- {key}: {', '.join(names)}" for key, names in ESTABLISHMENTS))
)


class Said(BaseModel):
    item: str = Field(description="An item of one of the other fields, exactly as written there")
    words: str = Field(description="The words of the search it was read from, copied exactly")


Cefr = Literal["A1", "A2", "B1", "B2", "C1", "C2"]
Proficiency = Literal["native", "fluent", "professional", "conversational", "basic"]
LEVEL_WORD = re.compile(
    r"^(.*?)[\s,]*\(?\b(A1|A2|B1|B2|C1|C2|native|fluent|professional|conversational|basic)\b\)?$", re.IGNORECASE
)


class Spoken(BaseModel):
    """A spoken language a search asks for, on the CV extraction's scales (core/schemas/tasks.py LanguageLLM)."""

    language: str = Field(description="The language's name in English, e.g. English, French, Arabic")
    code: IsoLanguage | None = Field(None, description="Its ISO 639 code: en for English, fr for French, ar for Arabic")
    cefr: Cefr | None = Field(
        None, description="The CEFR level asked, only if the search gives one or it is " "unambiguous (TOEIC 900 → C1)"
    )
    proficiency: Proficiency | None = Field(None, description="The level asked in words, only when no CEFR level is")
    # A plus, not "required": qwen3:4b read "must be able to speak English C1" as required = false (2026-10-28).
    plus: bool = Field(False, description="True only when the search marks the language as a plus or optional")
    # qwen3:4b gave "ENIS engineering students for a PFE" an English nobody typed (2026-10-28): what it copies is checked.
    words: str = Field(
        "", description="The words of the search that ask for it, copied exactly, e.g. 'anglais courant'"
    )

    @property
    def required(self) -> bool:
        return not self.plus

    @property
    def label(self) -> str:
        """How the page names it: "English C1", "French (fluent)", "German"."""
        return (
            f"{self.language} {self.cefr}"
            if self.cefr
            else f"{self.language} ({self.proficiency})"
            if self.proficiency
            else self.language
        )

    def sent(self) -> str:
        """As the page sends it back with an edited reading: its label, after its code ("en:English C1")."""
        return f"{self.code}:{self.label}" if self.code else self.label

    @classmethod
    def from_sent(cls, text: str, required: bool) -> Spoken | None:
        """A language the page sent back (`sent`), or one the recruiter typed ("English C1", "french fluent")."""
        code, _, rest = (
            text.strip().partition(":") if re.match(r"^[a-z]{2,3}:", text.strip()) else ("", "", text.strip())
        )
        m = LEVEL_WORD.match(rest)
        name, level = (m.group(1), m.group(2)) if m and m.group(1).strip() else (rest, None)
        name = re.sub(r"\s+", " ", name).strip()[:40]
        if not name:
            return None
        cefr = level.upper() if level and level.upper() in Cefr.__args__ else None
        return cls(
            language=name,
            code=code if code in IsoLanguage.__args__ else None,
            cefr=cefr,
            proficiency=level.lower() if level and not cefr else None,
            plus=not required,
        )


class Certified(BaseModel):
    """A certificate a search asks for, by the name the recruiter gives it (matched against the catalogue:
    retrieval/certificates.py)."""

    name: str = Field(
        description="The certificate as the search names it, by its usual name or code: 'CCNA', "
        "'AZ-900', 'PMP', or the issuer for any of its certificates: 'AWS'"
    )
    plus: bool = Field(False, description="True only when the search marks the certificate as a plus or optional")
    words: str = Field("", description="The words of the search that ask for it, copied exactly, e.g. 'AWS certified'")

    @property
    def required(self) -> bool:
        return not self.plus

    def sent(self) -> str:
        return self.name


class SearchIntent(BaseModel):
    must_have: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Skills the students must have, each by its usual name, one per item",
    )
    nice_to_have: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Skills that are a plus but not required, each by its usual name",
    )
    locations: list[str] = Field(
        default_factory=list,
        max_length=4,
        description="Cities, regions or countries where the students should be, as typed",
    )
    statuses: list[StatusKey] = Field(
        default_factory=list, max_length=3, description="What the students study or are, only if said"
    )
    schools: list[SchoolKey] = Field(
        default_factory=list,
        max_length=5,  # type: ignore[valid-type]
        description="Schools named, as their key",
    )
    topics: list[str] = Field(
        default_factory=list, max_length=6, description="What the work is about (a domain or kind of product), as typed"
    )
    names: list[str] = Field(default_factory=list, max_length=4, description="People or companies to find as written")
    roles: list[str] = Field(
        default_factory=list, max_length=3, description="Job titles or kinds of role hired for, as typed"
    )
    languages: list[Spoken] = Field(
        default_factory=list,
        max_length=4,
        description="Spoken languages the students should speak, with the level asked",
    )
    certifications: list[Certified] = Field(
        default_factory=list, max_length=4, description="Certificates the students should hold"
    )
    stressed: list[str] = Field(
        default_factory=list,
        max_length=4,
        description="Skills of must_have or nice_to_have the search stresses as the most "
        "important, copied as in those lists; usually empty",
    )
    said: list[Said] = Field(
        default_factory=list,
        max_length=20,
        description="For each item of the fields above, the words of the search it was read from",
    )

    @property
    def skills(self) -> list[str]:
        """Every skill asked for, required first."""
        return [*self.must_have, *self.nice_to_have]

    def empty(self) -> bool:
        return not (
            self.must_have
            or self.nice_to_have
            or self.locations
            or self.statuses
            or self.schools
            or self.topics
            or self.names
            or self.roles
            or self.languages
            or self.certifications
        )


VERSION = hashlib.sha256((PROMPT + json.dumps(SearchIntent.model_json_schema(), sort_keys=True)).encode()).hexdigest()[
    :16
]


def fold(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(ch))


def normalize_query(q: str) -> str:
    """The cache's view of a search: case, accents, spacing and edge punctuation don't make it another search."""
    return re.sub(r"\s+", " ", fold(q[:MAX_QUERY])).strip(" .,;:!?\"'")


def checked(intent: SearchIntent, q: str) -> SearchIntent:
    """The model's reading, kept only where it can be checked: words it copied from the search, short items, no
    duplicates."""
    folded = fold(q)

    def clean(items: list[str]) -> list[str]:
        out: list[str] = []
        for item in items:
            item = re.sub(r"\s+", " ", item).strip()[:60]
            if item and fold(item) not in (fold(x) for x in out):
                out.append(item)
        return out[:8]

    def typed(items: list[str]) -> list[str]:
        return [x for x in clean(items) if fold(x) in folded]

    spaced = re.sub(r"\s+", " ", folded)
    languages = spoken(
        [
            x
            for x in intent.languages  # asked in words of the search, or dropped
            if x.words.strip() and re.sub(r"\s+", " ", fold(x.words)).strip() in spaced
        ]
    )
    spoken_keys = {fold(x.language) for x in languages}
    certified = certificates_asked(
        [x for x in intent.certifications if x.words.strip() and re.sub(r"\s+", " ", fold(x.words)).strip() in spaced]
    )
    # A language is never a skill, nor a certificate asked ("AWS certified" is a certificate, not the skill AWS).
    spoken_keys |= {fold(x.name) for x in certified}
    must = [x for x in clean(intent.must_have) if fold(x) not in spoken_keys]
    must_keys = {fold(x) for x in must}
    nice = [x for x in clean(intent.nice_to_have) if fold(x) not in must_keys | spoken_keys]
    skill_keys = must_keys | {fold(x) for x in nice}
    stressed = [x for x in clean(intent.stressed) if fold(x) in skill_keys][:4]
    out = SearchIntent(
        must_have=must,
        nice_to_have=nice,
        stressed=stressed,
        locations=typed(intent.locations)[:4],
        statuses=list(dict.fromkeys(intent.statuses)),
        schools=list(dict.fromkeys(intent.schools)),
        topics=[x for x in typed(intent.topics) if fold(x) not in skill_keys][:6],
        names=[x for x in typed(intent.names) if fold(x) not in skill_keys][:4],
        roles=typed(intent.roles)[:3],
        languages=languages,
        certifications=certified,
    )
    return out.model_copy(update={"said": said_in(intent.said, out, q)})


def certificates_asked(items: list[Certified]) -> list[Certified]:
    """Certificates asked, each once (a required one wins over the same as a plus), names at most 60 characters."""
    out: dict[str, Certified] = {}
    for x in items:
        name = re.sub(r"\s+", " ", x.name).strip()[:60]
        if not name:
            continue
        x = x.model_copy(update={"name": name})
        if fold(name) not in out or (x.required and not out[fold(name)].required):
            out[fold(name)] = x
    return list(out.values())[:4]


def spoken(items: list[Spoken]) -> list[Spoken]:
    """Languages asked, each once (by code, else name; a required one wins over the same as a plus), names at most 40
    characters, a CEFR level winning over a level in words."""
    out: dict[str, Spoken] = {}
    for x in items:
        name = re.sub(r"\s+", " ", x.language).strip()[:40]
        if not name:
            continue
        x = x.model_copy(update={"language": name, "proficiency": None if x.cefr else x.proficiency})
        key = x.code or fold(name)
        if key not in out or (x.required and not out[key].required):
            out[key] = x
    return list(out.values())[:4]


def said_in(said: list[Said], intent: SearchIntent, q: str, also: list[str] = ()) -> list[Said]:
    """Where each item was read from, kept only for the items the reading still has (or `also`: the ticks a search's
    statuses and schools became) and words that are in the search (case, accents and spacing aside): the page underlines
    them there."""
    spaced = lambda s: re.sub(r"\s+", " ", fold(s)).strip()  # noqa: E731
    items = {
        fold(x): x
        for x in [
            *intent.must_have,
            *intent.nice_to_have,
            *intent.locations,
            *intent.statuses,
            *intent.schools,
            *intent.topics,
            *intent.names,
            *intent.roles,
            *(x.language for x in intent.languages),
            *(x.name for x in intent.certifications),
            *also,
        ]
    }
    typed, out, seen = spaced(q), [], set()
    for s in said:
        item, words = items.get(fold(s.item.strip())), re.sub(r"\s+", " ", s.words).strip()[:60]
        key = (fold(item or ""), spaced(words))
        if item and words and spaced(words) in typed and key not in seen:
            seen.add(key)
            out.append(Said(item=item, words=words))
    return out[:20]


class SearchReader:
    def __init__(self, pool: asyncpg.Pool, llm) -> None:
        self.pool, self.llm = pool, llm
        self.memory: OrderedDict[str, SearchIntent] = OrderedDict()
        self.flying: dict[str, asyncio.Task] = {}
        self.calls: dict[str, deque] = {}
        self.all_calls: deque = deque()

    def key(self, normal: str) -> str:
        return hashlib.sha256(f"{VERSION}|{self.llm.model}|{normal}".encode()).hexdigest()

    def _budget(self, recruiter: str) -> bool:
        """Room for one more uncached read this hour, for this recruiter and in all (counted when it is made)."""
        now = time.monotonic()
        mine = self.calls.setdefault(recruiter, deque())
        for d in (mine, self.all_calls):
            while d and now - d[0] > 3600:
                d.popleft()
        if len(mine) >= LLM_PER_RECRUITER_HOUR or len(self.all_calls) >= LLM_PER_HOUR:
            return False
        mine.append(now)
        self.all_calls.append(now)
        return True

    def _remember(self, key: str, intent: SearchIntent) -> None:
        self.memory[key] = intent
        self.memory.move_to_end(key)
        while len(self.memory) > MEMORY_ENTRIES:
            self.memory.popitem(last=False)

    async def read(self, q: str, recruiter: str) -> tuple[SearchIntent | None, str]:
        """(the search's reading, where it came from: memory | database | model | none). None: search the words as
        typed (no model configured, over the hour's budget, or the model failed)."""
        normal = normalize_query(q)
        if not normal or self.llm is None:
            return None, "none"
        key = self.key(normal)
        if key in self.memory:
            self.memory.move_to_end(key)
            asyncio.get_running_loop().create_task(self._touch(key))
            return self.memory[key], "memory"
        row = await self.pool.fetchrow("SELECT intent FROM search_intents WHERE key = $1", key)
        if row is not None:
            intent = SearchIntent.model_validate(row["intent"])
            self._remember(key, intent)
            asyncio.get_running_loop().create_task(self._touch(key))
            return intent, "database"
        task = self.flying.get(key)  # the same search, being read right now: share it
        if task is None:
            if not self._budget(recruiter):
                log.warning("search reading budget reached (%s): searching the words as typed", recruiter)
                return None, "none"
            task = asyncio.get_running_loop().create_task(self._read_and_keep(key, normal, q))
            self.flying[key] = task
            task.add_done_callback(lambda _: self.flying.pop(key, None))
        try:
            intent = await asyncio.wait_for(asyncio.shield(task), WAIT_S)
        except TimeoutError:
            log.info(
                "the reading of %r is slow: searching the words as typed, the reading is kept for next time", normal
            )
            return None, "none"
        return intent, "model" if intent is not None else "none"

    async def cached(self, q: str) -> SearchIntent | None:
        """The reading of these words if one was kept (memory, then database), never asking the model: for an edited
        reading, where its words were read from."""
        normal = normalize_query(q)
        if not normal or self.llm is None:
            return None
        key = self.key(normal)
        if key in self.memory:
            return self.memory[key]
        try:
            row = await self.pool.fetchrow("SELECT intent FROM search_intents WHERE key = $1", key)
        except Exception:
            return None
        return SearchIntent.model_validate(row["intent"]) if row is not None else None

    async def _read_and_keep(self, key: str, normal: str, q: str) -> SearchIntent | None:
        """Asks the model, and keeps its reading (memory and database) even when nobody waits for it any more."""
        try:
            result = await asyncio.wait_for(
                self.llm.structured(
                    system=PROMPT, user=f"Search: {q[:MAX_QUERY]}", schema=SearchIntent, max_output_tokens=600
                ),
                READ_TIMEOUT_S,
            )
        except Exception as exc:  # never fail a search on the reading
            log.warning("the model could not read the search %r: %s", normal, exc)
            return None
        intent = checked(result.value, q[:MAX_QUERY])
        self._remember(key, intent)
        try:
            await self.pool.execute(
                """INSERT INTO search_intents(key, query, intent, model) VALUES($1,$2,$3,$4)
                                       ON CONFLICT (key) DO NOTHING""",
                key,
                normal[:MAX_QUERY],
                intent.model_dump(),
                self.llm.model,
            )
        except Exception:
            log.exception("could not keep the reading of %r", normal)
        return intent

    async def recheck(self, q: str, intent: SearchIntent, unmatched: list[str], recruiter: str) -> SearchIntent | None:
        """The model's second look at must-haves no student has (ranking.settle): it moves a status, degree, kind of
        experience or domain it took for a skill to its field, and keeps a real skill. Cached for good per wording and
        skills questioned; None (search with the first reading) without a model, over budget, slow or failing."""
        normal = normalize_query(q)
        if not normal or self.llm is None or not unmatched:
            return None
        key = hashlib.sha256(
            f"{self.key(normal)}|recheck|{'|'.join(sorted(fold(x) for x in unmatched))}".encode()
        ).hexdigest()
        if key in self.memory:
            self.memory.move_to_end(key)
            return self.memory[key]
        row = await self.pool.fetchrow("SELECT intent FROM search_intents WHERE key = $1", key)
        if row is not None:
            again = SearchIntent.model_validate(row["intent"])
            self._remember(key, again)
            return again
        task = self.flying.get(key)
        if task is None:
            if not self._budget(recruiter):
                return None
            user = (
                f"Search: {q[:MAX_QUERY]}\n\nYour reading: {intent.model_dump_json()}\n\n"
                f"No student's profile lists these as skills: {', '.join(unmatched)}. Look at each again. A "
                "status, a degree, a school, a kind of experience (an internship, a PFE, a first job), a job title "
                "or role, or a domain is not a skill: put it in its own field, or leave it out. A real skill stays a must-have even "
                "if nobody has it. Answer with the whole reading."
            )
            task = asyncio.get_running_loop().create_task(self._recheck_and_keep(key, normal, q, user))
            self.flying[key] = task
            task.add_done_callback(lambda _: self.flying.pop(key, None))
        try:
            return await asyncio.wait_for(asyncio.shield(task), WAIT_S)
        except TimeoutError:
            return None

    async def _recheck_and_keep(self, key: str, normal: str, q: str, user: str) -> SearchIntent | None:
        try:
            result = await asyncio.wait_for(
                self.llm.structured(system=PROMPT, user=user, schema=SearchIntent, max_output_tokens=600),
                READ_TIMEOUT_S,
            )
        except Exception as exc:
            log.warning("the model could not look again at the search %r: %s", normal, exc)
            return None
        again = checked(result.value, q[:MAX_QUERY])
        self._remember(key, again)
        try:
            await self.pool.execute(
                """INSERT INTO search_intents(key, query, intent, model) VALUES($1,$2,$3,$4)
                                       ON CONFLICT (key) DO NOTHING""",
                key,
                normal[:MAX_QUERY],
                again.model_dump(),
                self.llm.model,
            )
        except Exception:
            log.exception("could not keep the second reading of %r", normal)
        return again

    async def _touch(self, key: str) -> None:
        try:
            await self.pool.execute(
                "UPDATE search_intents SET uses = uses + 1, last_used_at = now() WHERE key = $1", key
            )
        except Exception:
            pass
