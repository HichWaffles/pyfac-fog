# The recruiting site as a container (Azure Container Apps). From recruit/:
#   docker build -t pyfac-recruit .
#   docker run --env-file .env.local -p 3200:3200 pyfac-recruit
# The image holds no configuration: every setting (AUTH_URL, the retrieval service and its secret) comes from the environment at run time, so one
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
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3200 HOSTNAME=0.0.0.0
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
COPY --from=build --chown=node:node /app/public ./public
USER node
EXPOSE 3200
CMD ["node", "server.js"]
