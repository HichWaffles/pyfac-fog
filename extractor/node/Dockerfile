# The laptop LLM worker (README §8.4): reads documents, splits, extracts, summarises, reviews and judges skill links.
# Embeddings run in the other laptop image (node/Dockerfile.embed), so each laptop can run either or both.
# Build from resume_extractor/:
#   docker build -f node/Dockerfile -t resume-node-llm .
# The model runs in Ollama, outside this image (see node/docker-compose.yml); this image only holds the agent,
# the pipeline core and Tesseract for scanned CVs.
FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-fra \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml .
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > /tmp/requirements.txt \
 && pip install --no-cache-dir -r /tmp/requirements.txt \
 && rm /tmp/requirements.txt

COPY core ./core
COPY node ./node

RUN useradd --uid 10001 --create-home agent && mkdir -p /data && chown agent /data
USER agent

# Identity (node.key, node.crt) lives in /data: keep it on a volume so the laptop stays the same node.
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
    NODE_DATA_DIR=/data HEALTH_FILE=/data/health ORCHESTRATOR_CA=/config/ca.crt PULL_MODELS=true \
    TASK_TYPES=ingest,segment,one_shot,extract.*,merge,summarize.*,review,cleanup,place,link_skills
VOLUME /data

# Healthy = a heartbeat went out in the last 90 s (only while connected to the orchestrator).
HEALTHCHECK --interval=30s --timeout=5s --start-period=15m \
  CMD python -c "import os,sys,time; sys.exit(0 if time.time()-os.path.getmtime('/data/health')<90 else 1)"

ENTRYPOINT ["python", "-m", "node.agent"]
