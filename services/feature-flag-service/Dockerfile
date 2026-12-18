# syntax=docker/dockerfile:1
# Build context: services/feature-flag-service

FROM node:22-slim AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force

FROM node:22-slim
ENV NODE_ENV=production \
    PORT=8200 \
    LOG_FORMAT=json
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY package.json otel.js server.js ./
COPY lib ./lib
COPY flags.json ./
COPY public ./public
# Writable location for FLAG_STATE_FILE (e.g. FLAG_STATE_FILE=/data/flag-state.json, mount a volume there).
RUN mkdir -p /data && chown node:node /data
USER node
EXPOSE 8200
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:'+(process.env.PORT||8200)+'/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
CMD ["node","--require","./otel.js","server.js"]
