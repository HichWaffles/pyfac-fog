# The class host's orchestrator: the extractor's orchestrator (extractor/orchestrator/Dockerfile, the same steps, from
# the repo root here) with the fog's own parts baked in, so an update carries them too: the fog's planner
# (pyfac_fog/planner.py: merge on the host, cleanup beside skill linking) and the host's one-shot setup (host/init.py).
#   docker build -f host/orchestrator.Dockerfile -t pyfac-class-orchestrator .
FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-fra \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY extractor/pyproject.toml .
RUN python -c "import tomllib; p = tomllib.load(open('pyproject.toml','rb'))['project']; print('\n'.join(p['dependencies'] + p['optional-dependencies']['orchestrator']))" > /tmp/requirements.txt \
 && pip install --no-cache-dir -r /tmp/requirements.txt \
 && rm /tmp/requirements.txt

COPY extractor/core ./core
COPY extractor/orchestrator ./orchestrator
COPY extractor/data/ontology/it_skills.json ./data/ontology/it_skills.json
COPY extractor/data/ontology/certificates.json ./data/ontology/certificates.json
COPY pyfac_fog/planner.py /fog/planner.py
COPY host/init.py /init/init.py

RUN useradd --uid 10001 --create-home orchestrator && mkdir -p /data && chown orchestrator /data
USER orchestrator

ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
    API_HOST=0.0.0.0 PKI_DIR=/data/pki BLOB_DIR=/data/blobs
VOLUME /data
EXPOSE 8080 8443 8444

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"API_PORT\",\"8080\")}/healthz', timeout=3).status == 200 else 1)"

# The commit this image was built from (CI sets it): laptops must run the same one to get work. Last, so a new commit
# changes only this.
ARG FOG_BUILD=""
ENV FOG_BUILD=${FOG_BUILD}
ARG WORKER_VERSION=""
ENV WORKER_VERSION=${WORKER_VERSION}

ENTRYPOINT ["python", "/fog/planner.py"]
