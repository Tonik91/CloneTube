#!/usr/bin/env bash
set -euo pipefail

if (( EUID != 0 )) || (( $# != 1 )); then
    printf 'Usage: sudo bash %s CODEC_IMAGE\n' "$0" >&2
    exit 2
fi

image=$1
docker image inspect "$image" >/dev/null
source "$(dirname -- "${BASH_SOURCE[0]}")/loop-scratch.sh"
test_dir=$(mktemp -d /tmp/clonetube-loop-test.XXXXXXXX)
backing=$test_dir/scratch.ext4
scratch=$test_dir/scratch
loop=
cleanup() {
    status=$?
    trap - EXIT
    if ! scratch_release; then
        printf 'Test files retained in %s for cleanup.\n' "$test_dir" >&2
        exit 1
    fi
    rm -f -- "$backing"
    if [[ -d $scratch ]]; then rmdir -- "$scratch"; fi
    rmdir -- "$test_dir"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

scratch_create
original_allocation=$(stat -c '%s %b' -- "$backing")
printf 'Backing before container (bytes, 512-byte blocks): %s\n' "$original_allocation"
findmnt -n -o SOURCE,FSTYPE,OPTIONS -M "$scratch"

container_status=0
docker run --rm --interactive --platform linux/amd64 --network none --read-only \
    --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges \
    --cpus 1.75 --memory 2g --memory-swap 2g --pids-limit 128 \
    --mount "type=bind,src=$scratch,dst=/scratch,bind-propagation=rprivate" \
    --entrypoint python3 "$image" - <<'PY' || container_status=$?
import errno
import os
import sys
from pathlib import Path

sys.path.insert(0, "/opt/codec")
from supervisor import check_container, check_scratch

check_container()
check_scratch()
target = Path("/scratch/quota-test")
written = 0
chunk = b"\0" * (8 * 1024 * 1024)
try:
    with target.open("xb", buffering=0) as stream:
        while written < 2**31:
            written += stream.write(chunk)
            os.fsync(stream.fileno())
except OSError as exc:
    if exc.errno != errno.ENOSPC:
        raise
    assert 1800 * 1024**2 < written < 2**31, written
    print(f"Scratch returned ENOSPC after {written} bytes")
else:
    raise AssertionError("Scratch accepted 2 GiB or more of new data")
finally:
    target.unlink(missing_ok=True)

with target.open("xb") as stream:
    stream.write(b"recovered")
    stream.flush()
    os.fsync(stream.fileno())
target.unlink()
print("Writes resume after removing the test file")
PY

printf 'Quota container exit: %s\n' "$container_status"
container_allocation=$(stat -c '%s %b' -- "$backing")
printf 'Backing after container (bytes, 512-byte blocks): %s\n' "$container_allocation"
scratch_release
sync -- "$backing"
final_allocation=$(stat -c '%s %b' -- "$backing")
printf 'Backing after unmount (bytes, 512-byte blocks): %s\n' "$final_allocation"
scratch_allocation_unchanged "$original_allocation" "$container_allocation" "$final_allocation"
if (( container_status != 0 )); then exit "$container_status"; fi
printf 'The backing file size and allocation stayed fixed.\n'
