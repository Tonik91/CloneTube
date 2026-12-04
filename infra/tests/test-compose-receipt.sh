#!/bin/sh
set -eu
umask 077
export CLONETUBE_TEMPORARY=1

cd "$(dirname "$0")/../.."
CLONETUBE_STATE_DIR=$(mktemp -d)
export CLONETUBE_STATE_DIR
project=clonetube-receipt-$(printf '%s' "${CLONETUBE_STATE_DIR##*.}" | tr '[:upper:]' '[:lower:]')
cleanup() {
    docker volume rm "${project}_installation" >/dev/null 2>&1 || true
    rm -f -- "$CLONETUBE_STATE_DIR/compose-project"
    rm -rf -- "$CLONETUBE_STATE_DIR"
}
trap cleanup EXIT

mkdir "$CLONETUBE_STATE_DIR/secrets"
secret_gid=$(id -g)
if [ "$(id -u)" = 0 ]; then secret_gid=10001; fi
for spec in db_admin_password:32 db_owner_password:32 db_app_password:32 minio_root_user:8 \
    minio_root_password:20 s3_api_secret:20 s3_worker_secret:20 csrf_secret:32; do
    secret="$CLONETUBE_STATE_DIR/secrets/${spec%:*}"
    openssl rand -hex "${spec#*:}" >"$secret"
    chgrp "$secret_gid" "$secret"
    chmod 0440 "$secret"
done
printf '%s\n' "$project" >"$CLONETUBE_STATE_DIR/compose-project"
state_hash=$(printf '%s' "$CLONETUBE_STATE_DIR" | sha256sum)
docker volume create --label "org.clonetube.installation-state=${state_hash%% *}" "${project}_installation" >/dev/null
CLONETUBE_PROJECT_NAME="$project" ./deploy.sh --compose config --quiet

if message=$(CLONETUBE_PROJECT_NAME=other-project ./deploy.sh --compose config --quiet 2>&1); then
    echo 'A different Compose project accepted the installation state' >&2
    exit 1
fi
printf '%s\n' "$message" | grep -Fq 'Installation state belongs to a different Compose project'
