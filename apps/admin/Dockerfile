# The admin app as a container (Azure Container Apps). From admin/:
#   docker build -t pyfac-admin .
#   docker run --env-file .env.local -p 3100:3100 pyfac-admin
# The image holds no configuration: every setting (AUTH_URL, the orchestrator URL and key, secrets) comes from the environment at run time, so one
# image runs at any address.

FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

# Next.js standalone output: server.js plus only the modules it uses.
FROM node:22-alpine AS run
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3100 HOSTNAME=0.0.0.0
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
USER node
EXPOSE 3100
CMD ["node", "server.js"]
