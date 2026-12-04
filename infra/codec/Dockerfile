FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc libc6-dev libx264-dev=2:0.164.3095+gitbaee400-3 linux-libc-dev make nasm pkg-config xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Official release with verified FFmpeg signing-key fingerprint FCF986EA15E6E293A5644F10B4322F04D67658D8.
ADD --checksum=sha256:1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433 https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz /tmp/ffmpeg-9.1.tar.xz
RUN mkdir -p /src /out \
    && tar -xJf /tmp/ffmpeg-9.1.tar.xz -C /src --strip-components=1

WORKDIR /src
RUN ./configure \
        --prefix=/opt/codec --enable-gpl --enable-libx264 \
        --disable-shared --enable-static --pkg-config-flags=--static --extra-ldflags=-static \
        --disable-avdevice --disable-ffplay --disable-doc --disable-debug \
        --disable-autodetect --disable-network \
        --disable-protocols --enable-protocol=file,pipe \
        --disable-demuxers --enable-demuxer=mov,matroska,mpegts,jpeg_pipe,image2 \
    && make -j4 ffmpeg ffprobe \
    && install -m 0555 ffmpeg ffprobe /out/ \
    && install -m 0444 COPYING.GPLv2 /out/FFmpeg-LICENSE \
    && install -m 0444 /usr/share/doc/libx264-dev/copyright /out/x264-LICENSE \
    && /out/ffmpeg -version | grep '^ffmpeg version 9\.1 ' \
    && /out/ffprobe -version | grep '^ffprobe version 9\.1 ' \
    && for binary in /out/ffmpeg /out/ffprobe; do \
        ! readelf -l "$binary" | grep -q 'INTERP' || exit 1; \
    done

COPY media/codec/sandbox.c media/codec/sandbox_selftest.c /src/sandbox/
RUN gcc -static -O2 -Wall -Wextra -Werror -o /out/sandbox /src/sandbox/sandbox.c \
    && gcc -static -O2 -Wall -Wextra -Werror -o /out/sandbox-selftest /src/sandbox/sandbox_selftest.c

FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ENV LANG=C LC_ALL=C PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /out/ /opt/codec/
COPY media/codec/supervisor.py media/codec/transcode.py /opt/codec/
RUN install -d -m 0700 -o 65532 -g 65532 /scratch /run/clonetube-codec \
    && printf '%s\n' 'synthetic fixture' >/opt/codec/isolation-fixture
WORKDIR /
USER 65532:65532
ENTRYPOINT ["python3", "/opt/codec/supervisor.py"]
