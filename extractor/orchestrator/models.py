"""The LLM and the embedder the orchestrator uses, from its settings: one place, so the server and the ontology index
command always embed with the same model (vectors from two models cannot be compared)."""
from __future__ import annotations

from core.llm.ollama import OllamaClient, OllamaEmbedder
from core.llm.openai_compat import OpenAICompatClient, OpenAICompatEmbedder
from orchestrator.settings import Settings


def make_llm(s: Settings):
    if s.llm_backend == "openai":
        return OpenAICompatClient(s.llm_model, s.llm_base_url, s.llm_api_key, s.llm_context_tokens,
                                  reasoning_effort=s.llm_reasoning_effort)
    return OllamaClient(s.llm_model, s.ollama_url, s.llm_context_tokens)


def make_embedder(s: Settings, *, keep_alive: str | None = None):
    """EMBED_BACKEND (empty = the LLM's backend): `openai` for an OpenAI-compatible endpoint (Azure OpenAI's
    text-embedding-3-large, cut to EMBED_DIM), `ollama` for a local model at OLLAMA_URL."""
    if (s.embed_backend or s.llm_backend) == "openai":
        return OpenAICompatEmbedder(s.embed_model, s.embed_base_url or s.llm_base_url, s.embed_api_key or s.llm_api_key,
                                    s.embed_dim)
    return OllamaEmbedder(s.embed_model, s.embed_dim, base_url=s.ollama_url,
                          keep_alive=keep_alive if keep_alive is not None else s.embed_keep_alive)
