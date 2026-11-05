# The orchestrator (README §15). Build from resume_extractor/:
#   docker build -f orchestrator/Dockerfile -t resume-extractor-orchestrator .
# Tesseract is included because in single mode (and as a fog fallback) the orchestrator's local executor runs every
# task, ingest included. The ESCO files are not in the image: mount them to import the ontology (see docker-compose.yml).
FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-fra \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml .
RUN python -c "import tomllib; p = tomllib.load(open('pyproject.toml','rb'))['project']; print('\n'.join(p['dependencies'] + p['optional-dependencies']['orchestrator']))" > /tmp/requirements.txt \
 && pip install --no-cache-dir -r /tmp/requirements.txt \
 && rm /tmp/requirements.txt

COPY core ./core
COPY orchestrator ./orchestrator
COPY data/ontology/it_skills.json ./data/ontology/it_skills.json
COPY data/ontology/certificates.json ./data/ontology/certificates.json

RUN useradd --uid 10001 --create-home orchestrator && mkdir -p /data && chown orchestrator /data
USER orchestrator

# /data holds the PKI (CA key, signing key: back it up, never share it) and, with BLOB_BACKEND=local, the CV files.
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
    API_HOST=0.0.0.0 PKI_DIR=/data/pki BLOB_DIR=/data/blobs
VOLUME /data
EXPOSE 8080 8443 8444

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"API_PORT\",\"8080\")}/healthz', timeout=3).status == 200 else 1)"

ENTRYPOINT ["python"]
CMD ["-m", "orchestrator"]
