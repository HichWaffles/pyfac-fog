"""Task type → (input model, handler, output model). Shared by nodes and the orchestrator's local executor, so a
task runs the same code wherever it lands (spec 01 §4.1)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import BaseModel

from core.handlers import (
    Context,
    handle_cleanup,
    handle_embed,
    handle_extract,
    handle_ingest,
    handle_link,
    handle_merge,
    handle_one_shot,
    handle_place,
    handle_review,
    handle_segment,
    handle_summarize,
)
from core.llm.base import LLMError
from core.offers import handle_offer_extract, handle_offer_split
from core.schemas.offers import OfferExtractInput, OfferExtractOutput, OfferSplitInput, OfferSplitResult
from core.schemas.tasks import (
    CleanupInput,
    CleanupOutput,
    EmbedInput,
    EmbedOutput,
    ExtractInput,
    ExtractOutput,
    IngestOutput,
    LinkInput,
    LinkOutput,
    MergeInput,
    MergeOutput,
    OneShotInput,
    OneShotLLM,
    PlaceInput,
    PlaceOutput,
    ReviewInput,
    ReviewLLM,
    SegmentInput,
    SplitResult,
    SummarizeInput,
    SummarizeOutput,
)
from core.schemas.text import ExtractTextInput
from core.text.extract import DocumentError
from core.text.ocr import OcrUnavailable


@dataclass(frozen=True)
class TaskSpec:
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Callable[[BaseModel, Context], Awaitable[BaseModel]]


SPECS: dict[str, TaskSpec] = {
    "ingest": TaskSpec(ExtractTextInput, IngestOutput, handle_ingest),
    "segment": TaskSpec(SegmentInput, SplitResult, handle_segment),
    "one_shot": TaskSpec(OneShotInput, OneShotLLM, handle_one_shot),
    "extract": TaskSpec(ExtractInput, ExtractOutput, handle_extract),
    "summarize": TaskSpec(SummarizeInput, SummarizeOutput, handle_summarize),
    "embed": TaskSpec(EmbedInput, EmbedOutput, handle_embed),
    "link_skills": TaskSpec(LinkInput, LinkOutput, handle_link),
    "merge": TaskSpec(MergeInput, MergeOutput, handle_merge),
    "review": TaskSpec(ReviewInput, ReviewLLM, handle_review),
    "cleanup": TaskSpec(CleanupInput, CleanupOutput, handle_cleanup),
    "place": TaskSpec(PlaceInput, PlaceOutput, handle_place),
    # Job postings and PFE books (core/offers.py): no personal data, any LLM node can take them.
    "offer_split": TaskSpec(OfferSplitInput, OfferSplitResult, handle_offer_split),
    "offer_extract": TaskSpec(OfferExtractInput, OfferExtractOutput, handle_offer_extract),
}


def spec_for(task_type: str) -> TaskSpec:
    if task_type in SPECS:
        return SPECS[task_type]
    if task_type == "link_embed":
        return SPECS["embed"]
    return SPECS[task_type.split(".")[0]]


@dataclass
class RunResult:
    output: dict | None
    error_code: str | None
    error_detail: str | None
    duration_ms: int
    input_tokens: int
    output_tokens: int
    llm_calls: int
    model: str


async def run_task(task_type: str, input_json: dict, ctx: Context) -> RunResult:
    """Runs one task and maps every failure to a node Fail code (spec 01 §12.3). Never raises."""
    spec = spec_for(task_type)
    started = time.perf_counter()
    try:
        output = await spec.handler(spec.input_model.model_validate(input_json), ctx)
        out_json, code, detail = output.model_dump(mode="json"), None, None
        if task_type == "link_skills":
            out_json["model"] = ctx.usage.model
    except DocumentError as exc:
        out_json, code, detail = None, exc.code, str(exc)
    except OcrUnavailable as exc:
        out_json, code, detail = None, "ocr_unavailable", str(exc)
    except LLMError as exc:
        out_json, code, detail = None, exc.code, str(exc)[:300]
    except Exception as exc:  # anything else is a bug or an environment problem on this executor
        out_json, code, detail = None, "internal", f"{type(exc).__name__}: {str(exc)[:300]}"
    return RunResult(
        out_json,
        code,
        detail,
        int((time.perf_counter() - started) * 1000),
        ctx.usage.input_tokens,
        ctx.usage.output_tokens,
        ctx.usage.llm_calls,
        ctx.usage.model,
    )
