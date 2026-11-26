"""OpenAI-compatible client (OpenAI, Groq, Together, vLLM, llama.cpp server…): the cloud LLM of single
mode and the fallback executor (README §12). Uses `response_format: json_schema` (strict)."""

from __future__ import annotations

import asyncio
import math
import random
import time

import httpx
from pydantic import ValidationError

from .base import InvalidOutput, LLMResult, ModelUnavailable, OutputTruncated, T, grammar_schema

# How long one call keeps waiting out rate limits before it fails (the task's attempt gets at least EXEC_MIN_S = 600 s,
# and some tasks make a few calls in a row). Azure's limits are per minute, so a burst clears well within this.
RATE_LIMIT_PATIENCE_S = 180.0
SERVER_ERROR_ATTEMPTS = 6


class RateLimitGate:
    """Shared by every call to one deployment. After a 429, all of them hold off until Azure's Retry-After has passed
    (each with a little jitter), instead of each retrying on its own clock and tripping the limit again."""

    def __init__(self) -> None:
        self.resume_at = 0.0

    def hold(self, seconds: float) -> None:
        self.resume_at = max(self.resume_at, time.monotonic() + seconds)

    async def wait(self) -> None:
        delay = self.resume_at - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay + random.uniform(0, 1.0))


def _retry_after(response: httpx.Response, fallback: float) -> float:
    for header, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        try:
            return float(response.headers[header]) * scale
        except (KeyError, ValueError):
            continue
    return fallback


async def _post(
    http: httpx.AsyncClient,
    path: str,
    body: dict,
    gate: RateLimitGate | None = None,
    patience_s: float = RATE_LIMIT_PATIENCE_S,
) -> httpx.Response:
    """POST through the deployment's gate. Rate limits (429) are waited out for up to `patience_s`, so a busy minute
    doesn't fail the task; server errors (5xx) are retried a few times with a growing wait. Azure OpenAI throttles
    bursts, e.g. many CVs at once on PYFAC day, or the ontology index embedding 14,000 documents."""
    gate = gate or RateLimitGate()
    started = time.monotonic()
    limited = server_errors = 0
    while True:
        await gate.wait()
        response = await http.post(path, json=body)
        if response.status_code == 429:
            wait = max(0.5, _retry_after(response, 2.0 * 2 ** min(limited, 4)))
            if time.monotonic() - started + wait > patience_s:
                return response
            limited += 1
            gate.hold(wait)
            continue
        if response.status_code >= 500 and server_errors < SERVER_ERROR_ATTEMPTS - 1:
            await asyncio.sleep(min(30.0, 2.0 * 2**server_errors))
            server_errors += 1
            continue
        return response


# Reasoning models (OpenAI's o-series, GPT-5) refuse `temperature` and `max_tokens` with a 400: they take
# `max_completion_tokens`, which also pays for the hidden reasoning (hence the headroom), and a `reasoning_effort`.
REASONING_HEADROOM_TOKENS = 2048


def is_reasoning_model(model: str) -> bool:
    name = model.lower().rsplit("/", 1)[-1]
    return name.startswith(("o1", "o3", "o4", "gpt-5")) and not name.startswith("gpt-5-chat")


class OpenAICompatClient:
    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str,
        context_tokens: int = 128000,
        timeout_s: float = 120.0,
        reasoning_effort: str = "low",
    ):
        self.model = model
        self.context_tokens = context_tokens
        self.reasoning = is_reasoning_model(model)
        self.reasoning_effort = reasoning_effort
        # The outcome of real calls, for the health check: listing the models can succeed while every call fails
        # (on 2026-10-16 every gpt-5-mini call returned 400 for hours while the health check said ok).
        self.last_success = 0.0
        self.last_failure: tuple[float, str] | None = None
        self._gate = RateLimitGate()
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout_s,
            headers={"Authorization": f"Bearer {api_key}", "api-key": api_key},
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def structured(
        self, *, system: str, user: str, schema: type[T], max_output_tokens: int = 2048
    ) -> LLMResult[T]:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "schema": grammar_schema(schema)},
            },
        }
        if self.reasoning:
            body["max_completion_tokens"] = max_output_tokens + REASONING_HEADROOM_TOKENS
            if self.reasoning_effort:
                body["reasoning_effort"] = self.reasoning_effort
        else:
            body["temperature"] = 0
            body["max_tokens"] = max_output_tokens
        started = time.perf_counter()
        try:
            response = await _post(self._http, "/chat/completions", body, self._gate)
        except httpx.HTTPError as exc:
            self.last_failure = (time.time(), f"unreachable: {exc}"[:200])
            raise ModelUnavailable(f"LLM endpoint unreachable: {exc}") from exc
        if response.status_code != 200:
            self.last_failure = (time.time(), f"{response.status_code}: {response.text[:150]}")
            raise ModelUnavailable(f"LLM endpoint returned {response.status_code}: {response.text[:200]}")
        self.last_success = time.time()
        payload = response.json()
        choice = payload["choices"][0]
        if choice.get("finish_reason") == "length":
            raise OutputTruncated(f"output hit the {max_output_tokens}-token limit")
        try:
            value = schema.model_validate_json(choice["message"]["content"])
        except (ValidationError, KeyError, ValueError, TypeError) as exc:
            raise InvalidOutput(f"model output does not match {schema.__name__}") from exc
        usage = payload.get("usage") or {}
        return LLMResult(
            value=value,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            model=self.model,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )


class OpenAICompatEmbedder:
    def __init__(self, model: str, base_url: str, api_key: str, dim: int, timeout_s: float = 120.0):
        self.model_id = model
        self.dim = dim
        self._gate = RateLimitGate()
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout_s,
            headers={"Authorization": f"Bearer {api_key}", "api-key": api_key},
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        try:
            response = await _post(
                self._http, "/embeddings", {"model": self.model_id, "input": texts, "dimensions": self.dim}, self._gate
            )
        except httpx.HTTPError as exc:
            raise ModelUnavailable(f"embedding endpoint unreachable: {exc}") from exc
        if response.status_code != 200:
            raise ModelUnavailable(f"embedding endpoint returned {response.status_code}")
        data = sorted(response.json()["data"], key=lambda d: d["index"])
        out = []
        for item in data:
            vector = item["embedding"][: self.dim]
            norm = math.sqrt(sum(v * v for v in vector)) or 1.0
            out.append([v / norm for v in vector])
        return out
