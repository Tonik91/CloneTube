#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/loop-scratch.sh"

# Both formatters must initialize inode tables before the first mount.
for formatter in "$(dirname -- "${BASH_SOURCE[0]}")"/{loop-scratch.sh,../codec/prepare-scratch.sh}; do
    grep -qE '^[[:space:]]*mkfs\.ext4 .* -E nodiscard,lazy_itable_init=0([[:space:]]|$)' "$formatter"
done

test_dir=$(mktemp -d)
trap 'rm -rf -- "$test_dir"' EXIT
scratch=$test_dir/scratch
backing=$test_dir/scratch.ext4
loop=/dev/loop-test
staging=/mnt/wsl/docker-desktop-bind-mounts/Ubuntu-test/owned-mount
alias_to_report=$staging
current_backing=$backing

mountpoint() { [[ $2 == "$scratch" ]]; }
umount() { printf 'unmount %s\n' "$2" >>"$test_dir/events"; }
findmnt() { printf '%s /\n' "$alias_to_report"; }
loop_backing() { printf '%s\n' "$current_backing"; }
losetup() {
    [[ $1 == --detach && $2 == "$loop" ]]
    printf 'detach %s\n' "$loop" >>"$test_dir/events"
    current_backing=
}

scratch_release
[[ -z $loop ]]
diff -u <(printf 'unmount %s\nunmount %s\ndetach /dev/loop-test\n' "$scratch" "$staging") "$test_dir/events"

loop=/dev/loop-test
current_backing=$backing
alias_to_report=/unrelated
: >"$test_dir/events"
if scratch_release 2>"$test_dir/error"; then exit 1; fi
diff -u <(printf 'unmount %s\n' "$scratch") "$test_dir/events"
[[ $loop == /dev/loop-test ]]
grep -F 'Test loop retains an unexpected mount' "$test_dir/error"

fixed='2147483648 4194312'
changed='2147483648 4194320'
scratch_allocation_unchanged "$fixed" "$fixed" "$fixed"
if scratch_allocation_unchanged "$fixed" "$changed" "$fixed" 2>"$test_dir/error"; then exit 1; fi
grep -F 'Backing size or allocation changed' "$test_dir/error"
