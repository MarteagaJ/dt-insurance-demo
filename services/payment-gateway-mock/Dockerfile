# syntax=docker/dockerfile:1

# ---- build -------------------------------------------------------------------
FROM golang:1.23-bookworm AS build
WORKDIR /src

# go.sum is not committed: the repo was authored without a Go toolchain, so
# `go mod tidy` resolves the pinned versions from go.mod and writes go.sum here.
# GOTOOLCHAIN=local (the image default) keeps the build on Go 1.23.
COPY . .
RUN go mod tidy

# CGO_ENABLED=1 produces a dynamically linked binary so OneAgent can also
# instrument it (ARCHITECTURE.md §7). Symbols are kept (no -ldflags "-s -w")
# because OneAgent cannot instrument stripped Go binaries.
RUN CGO_ENABLED=1 GOOS=linux go build -trimpath -o /out/payment-gateway-mock .

# ---- runtime -----------------------------------------------------------------
FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

COPY --from=build /out/payment-gateway-mock /usr/local/bin/payment-gateway-mock

ARG APP_VERSION=dev
ENV PORT=8250 \
    APP_VERSION=${APP_VERSION} \
    LOG_FORMAT=json

EXPOSE 8250
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/payment-gateway-mock"]
