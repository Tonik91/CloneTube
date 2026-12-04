#!/usr/bin/env bash
# Requires a test-only FFmpeg with libx265, libvpx, libopus and libmp3lame.
set -euo pipefail

ffmpeg=${1:?Pass the path to the test FFmpeg executable}
directory=${2:?Pass an existing output directory}

generate() {
    local name=$1 video=$2 audio=$3
    shift 3
    "$ffmpeg" -nostdin -n -v error \
        -f lavfi -i testsrc2=s=320x240:r=24:d=1 \
        -f lavfi -i sine=r=48000:d=1 \
        -c:v "$video" -threads:v 2 -c:a "$audio" -ac 2 "$@" "$directory/$name"
}

x265=(-x265-params pools=none:frame-threads=1:log-level=error)
generate hevc-aac.mp4 libx265 aac -tag:v hvc1 "${x265[@]}"
generate hevc-aac.mov libx265 aac -tag:v hvc1 "${x265[@]}"
generate hevc-opus.mkv libx265 libopus "${x265[@]}"
generate vp8-opus.webm libvpx libopus -b:v 500k
generate vp9-opus.webm libvpx-vp9 libopus -b:v 500k
generate mpeg4-mp3.avi mpeg4 libmp3lame
