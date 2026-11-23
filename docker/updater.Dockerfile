# The updater (pyfac_fog/updater.py): one per machine, it keeps that machine's fog containers on the `stable` build.
# It needs /var/run/docker.sock (mounted by the compose files), so it runs as root, with nothing else.
#   docker build -f docker/updater.Dockerfile -t pyfac-fog-updater .
FROM python:3.12-slim-bookworm
RUN pip install --no-cache-dir httpx==0.28.1
COPY pyfac_fog/updater.py /app/updater.py
ENV PYTHONUNBUFFERED=1
ARG FOG_BUILD=""
ENV FOG_BUILD=${FOG_BUILD}
ENTRYPOINT ["python", "/app/updater.py"]
