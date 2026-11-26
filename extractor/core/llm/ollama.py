"""Ollama native client (`/api/chat`, `/api/embed`), the setup validated in talent-matcher:
JSON-schema `format`, `think: false` for Qwen3, temperature 0, explicit num_ctx / num_predict, and
`done_reason == "length"` treated as truncation, never as an answer."""

from __future__ import annotations

import logging
import math
import time

import httpx
from pydantic import ValidationError

from .base import ContextOverflow, InvalidOutput, LLMResult, ModelUnavailable, OutputTruncated, T, grammar_schema

log = logging.getLogger("llm")


class OllamaClient:
    # Ollama reloads the model whenever num_ctx changes, so requests use a few fixed sizes. On a 4 GB laptop GPU,
    # qwen3:4b fits at 8k context but spills to the CPU at 16k (KV cache ≈ 147 KB/token), so 16k is only used
    # when a request needs it.
    CONTEXT_BUCKETS = (4096, 8192, 16384)

    def __init__(
        self,
        model: str = "qwen3:4b",
        base_url: str = "http://127.0.0.1:11434",
        context_tokens: int = 16384,
        timeout_s: float = 600.0,
        keep_alive: str = "10m",
    ):
        self.model = model
        self.context_tokens = context_tokens
        self.keep_alive = keep_alive
        self._http = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s)
        self._close_think: bool | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def closes_think(self) -> bool:
        """Whether answers are prefilled with an empty, closed think block. The `qwen3:4b` tag is
        Qwen3-4B-Thinking-2507: it has no non-thinking mode, its template always opens `<think>`, and `think: false`
        leaves that block open, so the JSON was written inside an unfinished thought. It broke names it copied
        ("Dataly: SARL" for "Datalyse SARL", "d'Ing: Tunis" for "d'Ingénieurs de Tunis"), and an empty closed block
        fixed them (fullstack fixture, 2026-10-14). Qwen3's own non-thinking mode is that same empty block."""
        if self._close_think is None:
            try:
                response = await self._http.post("/api/show", json={"model": self.model})
            except httpx.HTTPError:
                return False  # not cached: asked again once Ollama answers
            if response.status_code != 200:
                return False
            info = response.json()
            self._close_think = "thinking" in (info.get("capabilities") or []) and "<think>" in (
                info.get("template") or ""
            )
            log.info("%s: answers prefilled with a closed think block: %s", self.model, self._close_think)
        return self._close_think

    async def structured(
        self, *, system: str, user: str, schema: type[T], max_output_tokens: int = 2048
    ) -> LLMResult[T]:
        needed = (len(system) + len(user)) / 3.8 + max_output_tokens + 128  # measured ≈ 4.1 chars/token (fr/en CVs)
        num_ctx = next(
            (b for b in self.CONTEXT_BUCKETS if b >= needed and b <= self.context_tokens), self.context_tokens
        )
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        if await self.closes_think():
            messages.append({"role": "assistant", "content": "<think>\n\n</think>\n\n"})
        body = {
            "model": self.model,
            "messages": messages,
            "format": grammar_schema(schema),
            "stream": False,
            "think": False,
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0, "num_ctx": num_ctx, "num_predict": max_output_tokens},
        }
        started = time.perf_counter()
        try:
            response = await self._http.post("/api/chat", json=body)
        except httpx.HTTPError as exc:
            raise ModelUnavailable(f"Ollama unreachable: {exc}") from exc
        if response.status_code != 200:
            raise ModelUnavailable(f"Ollama returned {response.status_code}: {response.text[:200]}")
        payload = response.json()
        input_tokens = int(payload.get("prompt_eval_count") or 0)
        log.info(
            "%s ctx=%d in=%d out=%d %.1fs done=%s",
            schema.__name__,
            num_ctx,
            input_tokens,
            int(payload.get("eval_count") or 0),
            time.perf_counter() - started,
            payload.get("done_reason"),
        )
        if input_tokens >= num_ctx:
            raise ContextOverflow(f"prompt used {input_tokens} of {num_ctx} context tokens")
        if payload.get("done_reason") == "length":
            raise OutputTruncated(f"output hit the {max_output_tokens}-token limit")
        try:
            value = schema.model_validate_json(payload["message"]["content"])
        except (ValidationError, KeyError, ValueError) as exc:
            raise InvalidOutput(f"model output does not match {schema.__name__}") from exc
        return LLMResult(
            value=value,
            input_tokens=input_tokens,
            output_tokens=int(payload.get("eval_count") or 0),
            model=self.model,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )


class OllamaEmbedder:
    """qwen3-embedding supports Matryoshka truncation: vectors are cut to `dim` and re-normalised.

    `keep_alive` is how long Ollama keeps the model loaded after a call. The pipeline passes "0" (EMBED_KEEP_ALIVE):
    on a 4 GB GPU the embedding model's 1.3 GB pushed a third of qwen3:4b onto the CPU, slowing every LLM call, while
    embedding takes seconds per CV, so reloading it each time is cheap (2026-10-15). Bulk indexing keeps it loaded."""

    def __init__(
        self,
        model: str = "qwen3-embedding:0.6b",
        dim: int = 256,
        base_url: str = "http://127.0.0.1:11434",
        timeout_s: float = 300.0,
        batch_size: int = 64,
        keep_alive: str = "10m",
    ):
        self.model_id = model
        self.keep_alive = keep_alive
        self.dim = dim
        self.batch_size = batch_size
        self._http = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            try:
                # Small context: embedded texts are short, and it keeps the model small on a 4 GB GPU.
                response = await self._http.post(
                    "/api/embed",
                    json={
                        "model": self.model_id,
                        "input": batch,
                        "truncate": True,
                        "dimensions": self.dim,
                        "keep_alive": self.keep_alive,
                        "options": {"num_ctx": 1024},
                    },
                )
            except httpx.HTTPError as exc:
                raise ModelUnavailable(f"Ollama unreachable: {exc}") from exc
            if response.status_code != 200:
                raise ModelUnavailable(f"Ollama embed returned {response.status_code}: {response.text[:200]}")
            raw = response.json().get("embeddings") or []
            if len(raw) != len(batch):
                raise InvalidOutput("embedding count does not match input count")
            for vector in raw:
                cut = vector[: self.dim]
                norm = math.sqrt(sum(v * v for v in cut))
                if len(cut) != self.dim or not norm or not all(math.isfinite(v) for v in cut):
                    raise InvalidOutput("invalid embedding vector")
                vectors.append([v / norm for v in cut])
        return vectors
