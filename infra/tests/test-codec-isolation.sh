#!/usr/bin/env bash
set -euo pipefail

image=${1:-clonetube/codec:9.1}
arguments=(
    --rm --platform linux/amd64 --network none --read-only --user 65532:65532
    --cap-drop ALL --security-opt no-new-privileges --cpus 1.75 --memory 2g
    --memory-swap 2g --pids-limit 128
    --tmpfs /scratch:rw,nosuid,nodev,noexec,size=16m,uid=65532,gid=65532,mode=0700
    --tmpfs /run/clonetube-codec:rw,nosuid,nodev,noexec,size=1m,uid=65532,gid=65532,mode=0700
)

# The explicit self-test handles only its internal fixtures and never binds the control socket.
docker run "${arguments[@]}" "$image" --self-test

# The production entrypoint must refuse that same temporary mount.
if output=$(docker run "${arguments[@]}" "$image" 2>&1); then
    echo 'The production codec accepted a tmpfs scratch' >&2
    exit 1
fi
printf '%s\n' "$output" | grep -F 'disk-backed loop ext4 scratch'
