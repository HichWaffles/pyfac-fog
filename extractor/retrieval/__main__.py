"""Runs pyfac-retrieval (retrieval/app.py). Settings (environment):
DATABASE_URL                      the extractor's database, as pyfac_retrieval (its password: RETRIEVAL_DB_PASSWORD on
                                  the orchestrator, which gives it to the role at start)
BLOB_BACKEND                      azure (default) | local
AZURE_STORAGE_ACCOUNT_URL         https://<account>.blob.core.windows.net (managed identity: Storage Blob Data Reader
                                  on the `clean` container) — or AZURE_STORAGE_CONNECTION_STRING (Azurite)
BLOB_DIR                          local backend only
EMBED_BACKEND, EMBED_MODEL, EMBED_DIM, EMBED_BASE_URL, EMBED_API_KEY, OLLAMA_URL
                                  the extractor's embedding model, exactly as the orchestrator has it (a sponsor's
                                  description is only compared with vectors of the same model)
LLM_BACKEND, LLM_MODEL, LLM_BASE_URL, LLM_API_KEY, LLM_CONTEXT_TOKENS, LLM_REASONING_EFFORT
                                  the model that reads recruiters' searches (the extractor's own: Azure OpenAI or
                                  Ollama at OLLAMA_URL); LLM_BACKEND=off: searches run on the words as typed
RECRUIT_SECRET                    the recruit app's secret for /internal/recruit/*; empty: off
ADMIN_SECRET                      the admin app's secret for /internal/admin/*; empty: off
ORCHESTRATOR_URL, ORCHESTRATOR_API_KEY
                                  the orchestrator's API and its API_KEY, to send it job postings and PFE books to
                                  read into offers; empty: no offers
MATCH_SECRET                      the data API's secret for /internal/match (POST /v1/match there); empty: off
ADMIN_EMAILS                      the admin app's ADMIN_BOOTSTRAP_EMAILS (comma-separated): they see every student on
                                  the recruiting site, as admins in admin_users do
PORT                              default 8080
"""

from __future__ import annotations

import asyncio
import logging
import os
from types import SimpleNamespace

import uvicorn

from core.llm.ollama import OllamaClient, OllamaEmbedder
from core.llm.openai_compat import OpenAICompatClient, OpenAICompatEmbedder
from orchestrator.blobs import blob_store
from retrieval.app import connect, create_app


def embedder(env):
    model, dim = env.get("EMBED_MODEL", "qwen3-embedding:0.6b"), int(env.get("EMBED_DIM", "256"))
    if env.get("EMBED_BACKEND", "ollama") == "openai":
        return OpenAICompatEmbedder(model, env["EMBED_BASE_URL"], env["EMBED_API_KEY"], dim)
    return OllamaEmbedder(model, dim, base_url=env.get("OLLAMA_URL", "http://127.0.0.1:11434"), keep_alive="0")


def llm(env):
    backend = env.get("LLM_BACKEND", "ollama")
    model, context = env.get("LLM_MODEL", "qwen3:4b"), int(env.get("LLM_CONTEXT_TOKENS", "8192"))
    if backend == "off":
        return None
    if backend == "openai":
        return OpenAICompatClient(
            model,
            env["LLM_BASE_URL"],
            env["LLM_API_KEY"],
            context,
            reasoning_effort=env.get("LLM_REASONING_EFFORT", "low"),
        )
    return OllamaClient(model, env.get("OLLAMA_URL", "http://127.0.0.1:11434"), context)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("azure").setLevel(logging.WARNING)
    env = os.environ
    pool = await connect(env["DATABASE_URL"])
    blobs = blob_store(
        SimpleNamespace(
            blob_backend=env.get("BLOB_BACKEND", "azure"),
            azure_storage_connection_string=env.get("AZURE_STORAGE_CONNECTION_STRING", ""),
            azure_storage_account_url=env.get("AZURE_STORAGE_ACCOUNT_URL", ""),
            blob_dir=env.get("BLOB_DIR", "/data/blobs"),
        )
    )
    app = create_app(
        pool,
        blobs,
        embedder(env),
        llm=llm(env),
        recruit_secret=env.get("RECRUIT_SECRET", ""),
        admin_secret=env.get("ADMIN_SECRET", ""),
        match_secret=env.get("MATCH_SECRET", ""),
        admin_emails=frozenset(env.get("ADMIN_EMAILS", "").split(",")),
        orchestrator_url=env.get("ORCHESTRATOR_URL", ""),
        orchestrator_key=env.get("ORCHESTRATOR_API_KEY", ""),
    )
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=int(env.get("PORT", "8080")), log_level="info"))
    await server.serve()


if __name__ == "__main__":
    asyncio.run(main())
