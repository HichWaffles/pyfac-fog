# pyfac-retrieval (retrieval/__main__.py). Build from resume_extractor/:
#   docker build -f retrieval/Dockerfile -t pyfac-retrieval .
# No OCR, no models of its own: it reads the database and the blob store, and asks the extractor's models (Azure
# OpenAI or Ollama) to embed sponsors' descriptions and to read recruiters' searches.
FROM python:3.12-slim-bookworm

WORKDIR /app
RUN pip install --no-cache-dir "fastapi>=0.115,<1" "uvicorn[standard]>=0.30,<1" "asyncpg>=0.29,<1" \
      "python-multipart>=0.0.9,<1" \
      "pgvector>=0.3,<1" "numpy>=1.26,<3" "httpx>=0.27,<1" "pydantic>=2.7,<3" \
      "azure-storage-blob>=12.20,<13" "azure-identity>=1.17,<2" "aiohttp>=3.9,<4"

# Shared with the orchestrator: the blob store, the model clients (core/llm), label normalisation (core/evidence.py),
# the site's school list (core/cleanup.py), and how offers are read and checked (the prompts, the schemas,
# core/offer_check.py), for a team's own postings. Nothing else of core.
COPY orchestrator/__init__.py orchestrator/blobs.py ./orchestrator/
COPY core/llm ./core/llm
COPY core/prompts ./core/prompts
COPY core/schemas ./core/schemas
COPY core/evidence.py core/cleanup.py core/offer_check.py ./core/
COPY retrieval ./retrieval
RUN touch core/__init__.py

RUN useradd --uid 10001 --create-home api
USER api
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PORT=8080
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8080\")}/healthz', timeout=3).status == 200 else 1)"
CMD ["python", "-m", "retrieval"]
