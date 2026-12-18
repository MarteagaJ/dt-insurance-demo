# Build stage: react-scripts 5 (webpack 5) builds on Node 20 LTS without
# any OpenSSL workaround.
FROM node:20-bookworm-slim AS build
WORKDIR /usr/src/app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund --loglevel=error
COPY . ./
# env.defaults is the tracked copy of .env (the repo .gitignore excludes .env)
RUN cp env.defaults .env && npm run build

# Runtime: plain nginx serving the static bundle with an SPA fallback.
# /docker-entrypoint.d/40-runtime-env.sh writes __ENV.js from env.defaults
# and REACT_APP_* container variables at start (no Node.js needed at runtime).
# nginx keeps the image default (master as root, workers as "nginx") so that it
# can listen on port 80 in Docker and Kubernetes alike.
FROM nginx:1.27-alpine
COPY nginx.vh.default.conf /etc/nginx/conf.d/default.conf
COPY --from=build /usr/src/app/build /usr/share/nginx/html
COPY env.defaults /etc/runtime-env/defaults.env
COPY entrypoint.sh /docker-entrypoint.d/40-runtime-env.sh
RUN chmod 0755 /docker-entrypoint.d/40-runtime-env.sh
EXPOSE 80
