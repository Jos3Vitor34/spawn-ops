# syntax=docker/dockerfile:1
# collector-go: static Go 1.26 binary on distroless, non-root, for Cloud Run (min-instances=0).

# ---------------------------------------------------------------------------- build stage
FROM --platform=$BUILDPLATFORM golang:1.26 AS builder

ARG TARGETOS=linux
ARG TARGETARCH=amd64

WORKDIR /src

ENV CGO_ENABLED=0 \
    GOFLAGS=-mod=readonly

# Dependencies first (cached layer), verified against the committed go.sum.
COPY go.mod go.sum ./
RUN go mod download && go mod verify

COPY cmd ./cmd
COPY internal ./internal
RUN GOOS=$TARGETOS GOARCH=$TARGETARCH \
    go build -trimpath -buildvcs=false -ldflags="-s -w" -o /out/collector ./cmd/collector

# -------------------------------------------------------------------------- runtime stage
# distroless/static: no shell or package manager; ships CA certificates for HTTPS to
# storefronts and Google APIs.
FROM gcr.io/distroless/static-debian12 AS runtime

COPY --from=builder --chown=root:root --chmod=0555 /out/collector /collector

ENV PORT=8080

USER 10001:10001
EXPOSE 8080

# Exec form: the binary is PID 1 and receives Cloud Run's SIGTERM for graceful shutdown.
ENTRYPOINT ["/collector"]
