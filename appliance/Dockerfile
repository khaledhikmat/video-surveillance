# Multi-stage build for the Go Video Detectors edge appliance & camera simulator.
FROM golang:1.24-alpine AS builder

WORKDIR /src

COPY go.mod ./
RUN go mod download

COPY . .

RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/appliance ./cmd/appliance && \
    CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/sim-camera ./cmd/sim-camera

FROM alpine:3.21

RUN apk add --no-cache ffmpeg ca-certificates tzdata && \
    mkdir -p /tmp/video-detectors-appliance

COPY --from=builder /out/appliance /usr/local/bin/appliance
COPY --from=builder /out/sim-camera /usr/local/bin/sim-camera

ENV STORAGE_DIR=/tmp/video-detectors-appliance \
    APPLIANCE_ROLE=hybrid \
    MAX_CAMERAS=40

ENTRYPOINT ["/usr/local/bin/appliance"]
