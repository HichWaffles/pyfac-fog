# A laptop worker: the node image built from extractor/ (unchanged agent, pipeline core, Tesseract) plus pyfac_fog, the
# local status page (React, built here from ui/) and pause/resume. One Dockerfile for both workers; NODE_IMAGE picks:
#   docker build -f docker/Dockerfile --build-arg NODE_IMAGE=ghcr.io/hichwaffles/resume-node-llm:latest   -t pyfac-fog-llm .
#   docker build -f docker/Dockerfile --build-arg NODE_IMAGE=ghcr.io/hichwaffles/resume-node-embed:latest -t pyfac-fog-embed .
ARG NODE_IMAGE=ghcr.io/hichwaffles/resume-node-llm:latest

FROM node:22.11.0-alpine AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund --loglevel=error
COPY ui/ ./
RUN npm run build -- status

FROM ${NODE_IMAGE}
# Only what the worker runs: docker/worker_version.py fingerprints these same files.
COPY pyfac_fog/__init__.py pyfac_fog/agent.py pyfac_fog/control.py /app/pyfac_fog/
COPY --from=ui /ui/dist/status.html /app/pyfac_fog/status.html

# The status page's port inside the container; docker-compose.yml publishes it on the laptop's 127.0.0.1 only.
ENV STATUS_PORT=7801
EXPOSE 7801

# The commit this image was built from (CI sets it). Last, so a new commit changes only this.
ARG FOG_BUILD=""
ENV FOG_BUILD=${FOG_BUILD}
ARG WORKER_VERSION=""
ENV WORKER_VERSION=${WORKER_VERSION}
ENTRYPOINT ["python", "-m", "pyfac_fog.agent"]
