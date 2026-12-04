ARG SOURCE_DATE_EPOCH=1760549395

FROM golang:1.26.11-bookworm@sha256:ea47ee45f1284d60f9cc09cb2c3bb4f508c256b640bd8bb30342ff13d1adcb52 AS build
ENV CGO_ENABLED=0 GOTOOLCHAIN=local

WORKDIR /src/minio
RUN git init -q \
    && git fetch --depth 1 https://github.com/minio/minio.git refs/tags/RELEASE.2025-10-15T17-29-55Z \
    && git checkout -q --detach FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = 9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    go mod download \
    && MINIO_RELEASE=RELEASE go run buildscripts/gen-ldflags.go >/tmp/minio.ldflags \
    && go build -trimpath -buildvcs=false -mod=readonly -ldflags "$(cat /tmp/minio.ldflags)" -o /out/minio . \
    && echo '8e40dbf39a44c3596be43df8b7a6d4c6e338287fe03334d13fb6fe0de7e0f975  /out/minio' | sha256sum --check - \
    && /out/minio --version | grep -F 'RELEASE.2025-10-15T17-29-55Z (commit-id=9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a)'

WORKDIR /src/mc
RUN git init -q \
    && git fetch --depth 1 https://github.com/minio/mc.git refs/tags/RELEASE.2025-08-13T08-35-41Z \
    && git checkout -q --detach FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = 7394ce0dd2a80935aded936b09fa12cbb3cb8096
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    go mod download \
    && MC_RELEASE=RELEASE go run buildscripts/gen-ldflags.go >/tmp/mc.ldflags \
    && go build -trimpath -buildvcs=false -mod=readonly -ldflags "$(cat /tmp/mc.ldflags)" -o /out/mc . \
    && /out/mc --version | grep -F 'RELEASE.2025-08-13T08-35-41Z (commit-id=7394ce0dd2a80935aded936b09fa12cbb3cb8096)'

FROM alpine:3.23.4@sha256:5b10f432ef3da1b8d4c7eb6c487f2f5a8f096bc91145e68878dd4a5019afde11 AS client
COPY --from=build /out/mc /usr/local/bin/mc

FROM alpine:3.23.4@sha256:5b10f432ef3da1b8d4c7eb6c487f2f5a8f096bc91145e68878dd4a5019afde11 AS server
LABEL org.opencontainers.image.source=https://github.com/minio/minio \
      org.opencontainers.image.revision=9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a
ARG SOURCE_DATE_EPOCH
RUN --mount=type=bind,from=build,source=/out/minio,target=/tmp/minio \
    mkdir -p /data /usr/local/bin \
    && chown 10001:10001 /data \
    && cp /tmp/minio /usr/local/bin/minio \
    && touch -d "@${SOURCE_DATE_EPOCH}" / /data /usr /usr/local /usr/local/bin /usr/local/bin/minio
USER 10001:10001
ENTRYPOINT ["minio"]
