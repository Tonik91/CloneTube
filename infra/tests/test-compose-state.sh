#!/bin/sh
set -eu
umask 077
export CLONETUBE_TEMPORARY=1

cd "$(dirname "$0")/../.."
work_dir=$(mktemp -d)
project=clonetube-state-$(printf '%s' "${work_dir##*.}" | tr '[:upper:]' '[:lower:]')
real_docker=$(command -v docker)
cleanup() {
    "$real_docker" volume rm "${project}_installation" "${project}-legacy_postgres_data" \
        "${project}-legacy_installation" "${project}-recover_installation" >/dev/null 2>&1 || true
    rm -rf -- "$work_dir"
}
trap cleanup EXIT

mkdir "$work_dir/bin"
cat >"$work_dir/bin/docker" <<'DOCKER'
#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-} == compose ]]; then
    case ${4:-} in
        port) echo '127.0.0.1:8080' ;;
        up) touch "$CLONETUBE_STATE_DIR/test-up" ;;
        run)
            if [[ ${*: -1} == --check-empty && ${TEST_NONEMPTY:-} == true ]]; then
                exit 1
            fi
            ;;
    esac
    exit 0
fi
if [[ ${1:-} == volume && ${2:-} == create && ${*: -1} == "${TEST_PROJECT}_installation" ]]; then
    touch "$TEST_WORK_DIR/ready-${CLONETUBE_STATE_DIR##*/}"
    for ((attempt = 0; attempt < 100; attempt++)); do
        if [[ -e $TEST_WORK_DIR/ready-first && -e $TEST_WORK_DIR/ready-second ]]; then
            exec "$TEST_REAL_DOCKER" "$@"
        fi
        sleep 0.1
    done
    echo 'Both tests must reach Docker marker creation' >&2
    exit 1
fi
exec "$TEST_REAL_DOCKER" "$@"
DOCKER
chmod +x "$work_dir/bin/docker"
cat >"$work_dir/bin/bash" <<'BASH'
#!/bin/sh
case ${1:-} in
    */infra/codec/prepare-scratch.sh|*/infra/codec/desktop-scratch.sh) exit 0 ;;
esac
exec /bin/bash "$@"
BASH
cat >"$work_dir/bin/sudo" <<'SUDO'
#!/bin/sh
# The fixture exercises installation receipts without provisioning host mounts.
test "$1" = -- && shift
test "$1" = bash && shift
case ${1:-} in
    */infra/codec/prepare-scratch.sh|*/infra/codec/desktop-scratch.sh) exit 0 ;;
esac
exit 1
SUDO
chmod +x "$work_dir/bin/bash" "$work_dir/bin/sudo"
cat >"$work_dir/bin/rm" <<'RM'
#!/bin/sh
# Model the terminal prompt for a protected publication tempfile.
if [ "$1" = -- ] && [ "$(stat -c '%a' -- "$2")" = 440 ]; then
    echo 'Would prompt for removal of protected tempfile' >&2
    exit 1
fi
exec /bin/rm "$@"
RM
chmod +x "$work_dir/bin/rm"
export TEST_WORK_DIR="$work_dir" TEST_PROJECT="$project" TEST_REAL_DOCKER="$real_docker"
export PATH="$work_dir/bin:$PATH"

CLONETUBE_PROJECT_NAME="$project" CLONETUBE_STATE_DIR="$work_dir/first" ./deploy.sh >"$work_dir/first.log" 2>&1 &
first=$!
CLONETUBE_PROJECT_NAME="$project" CLONETUBE_STATE_DIR="$work_dir/second" ./deploy.sh >"$work_dir/second.log" 2>&1 &
second=$!
first_result=failed
second_result=failed
if wait "$first"; then first_result=passed; fi
if wait "$second"; then second_result=passed; fi

case "$first_result:$second_result" in
    passed:failed) winner=first; loser=second ;;
    failed:passed) winner=second; loser=first ;;
    *) echo "Expected one owner, got first=$first_result second=$second_result" >&2; exit 1 ;;
esac

test -f "$work_dir/$winner/test-up"
test ! -e "$work_dir/$loser/test-up"
grep -Fq 'Compose project is already bound to another installation state' "$work_dir/$loser.log"

seed="$work_dir/$winner/credentials/seed.json"
test "$(stat -c '%a' "$seed")" = 600
seed_hash=$(sha256sum <"$seed")
CLONETUBE_PROJECT_NAME="$project" CLONETUBE_STATE_DIR="$work_dir/$winner" ./deploy.sh
test "$seed_hash" = "$(sha256sum <"$seed")"
CLONETUBE_PROJECT_NAME="$project" CLONETUBE_STATE_DIR="$work_dir/$winner" ./deploy.sh --compose config --quiet
printf '%s\n' "$project" >"$work_dir/$loser/compose-project"
if CLONETUBE_PROJECT_NAME="$project" CLONETUBE_STATE_DIR="$work_dir/$loser" ./deploy.sh --compose config --quiet >"$work_dir/wrapper.log" 2>&1; then
    echo 'A copied receipt granted Compose access to another project state' >&2
    exit 1
fi
grep -Fq 'Compose project is already bound to another installation state' "$work_dir/wrapper.log"

mkdir "$work_dir/legacy" "$work_dir/recover"
printf '%s\n' "${project}-legacy" >"$work_dir/legacy/compose-project"
cp -a "$work_dir/$winner/secrets" "$work_dir/legacy/secrets"
"$real_docker" volume create "${project}-legacy_postgres_data" >/dev/null
if CLONETUBE_PROJECT_NAME="${project}-legacy" CLONETUBE_STATE_DIR="$work_dir/legacy" ./deploy.sh >"$work_dir/legacy.log" 2>&1; then
    echo 'Unverified legacy volume was adopted' >&2
    exit 1
fi
grep -Fq 'Cannot establish legacy installation state for' "$work_dir/legacy.log"
test ! -e "$work_dir/legacy/test-up"

state_hash=$(printf '%s' "$work_dir/recover" | sha256sum)
"$real_docker" volume create --label "org.clonetube.installation-state=${state_hash%% *}" "${project}-recover_installation" >/dev/null
if CLONETUBE_PROJECT_NAME="${project}-recover" CLONETUBE_STATE_DIR="$work_dir/recover" ./deploy.sh >"$work_dir/recover.log" 2>&1; then
    echo 'A project with an existing installation marker was reinitialized' >&2; exit 1
fi
grep -Fq 'Installation volumes already exist' "$work_dir/recover.log"
test ! -e "$work_dir/recover/secrets"

# Simulate Ctrl+C after the first secret was published, before the receipt.
partial="$work_dir/recover"
mkdir "$partial/secrets"
cp -a "$work_dir/$winner/secrets/db_admin_password" "$partial/secrets/"
cp -a "$partial/secrets/db_admin_password" "$work_dir/first-secret"
identity=$(stat -c '%d:%i %a' "$partial/secrets/db_admin_password")
CLONETUBE_PROJECT_NAME="${project}-recover" CLONETUBE_STATE_DIR="$partial" ./deploy.sh --resume-init
cmp -s "$work_dir/first-secret" "$partial/secrets/db_admin_password"
test "$identity" = "$(stat -c '%d:%i %a' "$partial/secrets/db_admin_password")"
test -f "$partial/compose-project"
test -f "$partial/test-up"
if CLONETUBE_PROJECT_NAME="${project}-recover" CLONETUBE_STATE_DIR="$partial" ./deploy.sh --resume-init >"$work_dir/resume-again.log" 2>&1; then
    echo 'Resume accepted an initialized installation' >&2; exit 1
fi
grep -Fq 'Cannot resume initialization with existing data volumes or a project receipt' "$work_dir/resume-again.log"

state="$work_dir/$winner"
export CLONETUBE_PROJECT_NAME="$project" CLONETUBE_STATE_DIR="$state"
backup=$(mktemp -d "$work_dir/backup.XXXXXXXX")
flock -s "$state/deploy.lock" cp -a -- "$state" "$backup/"
secret="$state/secrets/db_admin_password"
mv "$secret" "$work_dir/missing-secret"
rm -f "$state/test-up"
if ./deploy.sh >"$work_dir/missing.log" 2>&1; then
    echo 'Deployment accepted a missing service secret' >&2; exit 1
fi
grep -Fq 'Restore the missing service secret: db_admin_password' "$work_dir/missing.log"
test ! -e "$secret"
test ! -e "$state/test-up"

mkdir "$secret"
if ./deploy.sh --compose up >"$work_dir/directory.log" 2>&1; then
    echo 'Deployment accepted a directory as a service secret' >&2; exit 1
fi
grep -Fq 'Invalid service secret file: db_admin_password' "$work_dir/directory.log"
test ! -e "$state/test-up"

mv "$state" "$work_dir/damaged"
cp -a -- "$backup/$winner" "$state"
cmp -s "$secret" "$work_dir/missing-secret"
test "$seed_hash" = "$(sha256sum <"$seed")"
rm -f "$state/test-up"
./deploy.sh
test -f "$state/test-up"
