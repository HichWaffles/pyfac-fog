# A laptop worker: the node image built from extractor/ (unchanged agent, pipeline core, Tesseract) plus pyfac_fog, the local
# status page and pause/resume. One Dockerfile for both workers; NODE_IMAGE picks which:
#   docker build -f docker/Dockerfile --build-arg NODE_IMAGE=ghcr.io/hichwaffles/resume-node-llm:latest   -t pyfac-fog-llm .
#   docker build -f docker/Dockerfile --build-arg NODE_IMAGE=ghcr.io/hichwaffles/resume-node-embed:latest -t pyfac-fog-embed .
ARG NODE_IMAGE=ghcr.io/hichwaffles/resume-node-llm:latest
FROM ${NODE_IMAGE}

COPY pyfac_fog /app/pyfac_fog

# The status page's port inside the container; docker-compose.yml publishes it on the laptop's 127.0.0.1 only.
ENV STATUS_PORT=7801
EXPOSE 7801

ENTRYPOINT ["python", "-m", "pyfac_fog.agent"]
