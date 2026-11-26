# The class host's dashboard and join desk (host/dashboard/) with the React pages, and the classmates' kit to download.
# Built by host/compose.yml from the repo root:  docker build -f host/Dockerfile -t pyfac-class-dashboard .
FROM node:22.11.0-alpine AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund --loglevel=error
COPY ui/ ./
RUN npm run build -- dashboard admin join

# The kit (laptop side only, no secrets: pack.py refuses any), served at /kit.zip on the join desk.
FROM python:3.12-slim-bookworm AS kit
WORKDIR /src
COPY . .
RUN python host/pack.py --out /kit/pyfac-fog-class.zip

FROM python:3.12-slim-bookworm
RUN pip install --no-cache-dir httpx==0.28.1 asyncpg==0.32.0 \
 && useradd --uid 10001 --create-home dashboard && mkdir -p /data && chown dashboard /data
WORKDIR /app
COPY host/dashboard host/dashboard
COPY pyfac_fog/__init__.py pyfac_fog/accounts.py pyfac_fog/
COPY host/samples host/samples
COPY --from=ui /ui/dist ui
COPY --from=kit /kit /app/kit
USER dashboard
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app UI_DIR=/app/ui SAMPLES_DIR=/app/host/samples KIT=/app/kit/pyfac-fog-class.zip \
    JOBS_FILE=/data/jobs.json CA_PATH=/orchestrator/pki/ca.crt PUBLIC_PORT=7900 DASHBOARD_PORT=7999
EXPOSE 7900 7999
HEALTHCHECK --interval=10s --timeout=4s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:7900/join', timeout=3).status == 200 else 1)"
# The commit this image was built from (CI sets it). Last, so a new commit changes only this.
ARG FOG_BUILD=""
ENV FOG_BUILD=${FOG_BUILD}
CMD ["python", "-m", "host.dashboard"]
