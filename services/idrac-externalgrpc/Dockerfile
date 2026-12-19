# syntax=docker/dockerfile:1

FROM golang:1.26-alpine AS builder

WORKDIR /src

COPY go.mod go.sum ./
RUN go mod download

COPY cmd/ ./cmd/
COPY internal/ ./internal/
COPY pkg/ ./pkg/

RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
    go build -trimpath -ldflags="-s -w" -o /out/idrac-externalgrpc ./cmd/idrac-externalgrpc

FROM gcr.io/distroless/static-debian12:nonroot

COPY --from=builder /out/idrac-externalgrpc /usr/local/bin/idrac-externalgrpc

USER 65532:65532
EXPOSE 50051 8080

ENTRYPOINT ["/usr/local/bin/idrac-externalgrpc"]
