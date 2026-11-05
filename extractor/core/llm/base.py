"""LLM and embedding interfaces shared by the orchestrator's local executor and the nodes (README §12)."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Generic, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """Base class; `code` is the node `Fail` code reported to the orchestrator (spec 01 §12.3)."""
    code = "model_error"


class OutputTruncated(LLMError):
    code = "output_truncated"


class InvalidOutput(LLMError):
    code = "parse_error"


class ContextOverflow(LLMError):
    code = "context_overflow"


class ModelUnavailable(LLMError):
    code = "model_error"


def _require_all(node: Any) -> None:
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            node["required"] = list(node["properties"])
        for value in node.values():
            _require_all(value)
    elif isinstance(node, list):
        for value in node:
            _require_all(value)


@lru_cache(maxsize=512)
def grammar_schema(schema: type[BaseModel]) -> dict:
    """The JSON schema the model's output is constrained by, with every field required (nullable ones may still be
    null). Optional keys let a small model close an object early: qwen3:4b left out dates, the degree level and the
    technologies, and wrote them all once each key was required (fullstack fixture, 2026-10-14). Python keeps the
    defaults, so validation is unchanged."""
    out = schema.model_json_schema()
    _require_all(out)
    return out


@dataclass
class LLMResult(Generic[T]):
    value: T
    input_tokens: int
    output_tokens: int
    model: str
    duration_ms: int


class LLMClient(Protocol):
    model: str
    context_tokens: int

    async def structured(self, *, system: str, user: str, schema: type[T],
                         max_output_tokens: int = 2048) -> LLMResult[T]: ...


class Embedder(Protocol):
    model_id: str
    dim: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...
