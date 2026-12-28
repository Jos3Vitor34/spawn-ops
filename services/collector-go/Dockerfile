# syntax=docker/dockerfile:1
# collector-go: static Go 1.27 binary on distroless, non-root, for Cloud Run (min-instances=0).
# Base images are pinned by digest, which Dependabot updates.

# ---------------------------------------------------------------------------- build stage
FROM --platform=$BUILDPLATFORM golang:1.27@sha256:3e9fdd830830e9c6005d172aefd8a14aa1fd193c9975c6cb244b7810173f6d1a AS builder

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
FROM gcr.io/distroless/static-debian12@sha256:d75cdd72874d4790092fcb1b058493ecf6bb5bf2b2b897045b00ff01d91843f2 AS runtime

COPY --from=builder --chown=root:root --chmod=0555 /out/collector /collector

ENV PORT=8080

USER 10001:10001
EXPOSE 8080

# Exec form: the binary is PID 1 and receives Cloud Run's SIGTERM for graceful shutdown.
ENTRYPOINT ["/collector"]
