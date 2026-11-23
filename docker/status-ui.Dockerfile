# The laptop's own page, on its own: http://127.0.0.1:7800 shows every worker on this laptop (it reads their /status
# on 7801 and 7802, which allow localhost pages to) and pauses or resumes them. A static React page behind an
# unprivileged nginx; docker-compose.yml publishes it on 127.0.0.1 only.
#   docker build -f docker/status-ui.Dockerfile -t pyfac-fog-status .
FROM node:22.11.0-alpine AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund --loglevel=error
COPY ui/ ./
RUN npm run build -- status

FROM nginxinc/nginx-unprivileged:1.27.3-alpine
COPY docker/status-ui.nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=ui /ui/dist/status.html /usr/share/nginx/html/index.html
EXPOSE 8080
# The commit this image was built from (CI sets it). Last, so a new commit changes only this.
ARG FOG_BUILD=""
ENV FOG_BUILD=${FOG_BUILD}
