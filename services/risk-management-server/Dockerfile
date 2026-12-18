# Build context: services/risk-management-server
FROM node:22-slim

ENV NODE_ENV=production
WORKDIR /usr/src/app

COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force

COPY --chown=node:node . ./
# data/data.json is written at runtime, so the data directory must be writable by the non-root user.
RUN mkdir -p data && chown -R node:node data

# "node" is the unprivileged user that ships with the official Node.js images.
USER node

EXPOSE 50051
CMD ["node", "--require", "./otel.js", "index.js"]
