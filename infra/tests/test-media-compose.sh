#!/usr/bin/env bash
set -euo pipefail
umask 077

if (( EUID != 0 )) || (( $# > 1 )); then
    printf 'Usage: sudo bash %s [HOST_PORT]\n' "$0" >&2
    exit 2
fi
port=${1:-18087}
if ! [[ $port =~ ^[0-9]{4,5}$ ]] || (( 10#$port < 1024 || 10#$port > 65535 )); then
    printf 'Invalid test port\n' >&2
    exit 2
fi
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
cd -- "$repo"
source infra/tests/loop-scratch.sh

test_dir=$(mktemp -d /tmp/clonetube-e2e.XXXXXXXX)
project=clonetube-e2e-${test_dir##*.}
project=${project,,}
export CLONETUBE_STATE_DIR=$test_dir/state CLONETUBE_CODEC_STATE_DIR=$test_dir/pair
export CLONETUBE_SECRET_GID=10001 CLONETUBE_PORT=$port CLONETUBE_ORIGIN=http://localhost:$port
compose=(docker compose --project-name "$project" --file "$repo/compose.yaml")
scratch=$CLONETUBE_CODEC_STATE_DIR/scratch
backing=$CLONETUBE_CODEC_STATE_DIR/scratch.ext4
loop=
started=false

cleanup() {
    status=$?
    trap - EXIT
    if [[ $started == true ]] && ! "${compose[@]}" down --volumes --remove-orphans; then
        printf 'Test resources retained for project %s in %s\n' "$project" "$test_dir" >&2
        exit 1
    fi
    if ! scratch_release; then
        printf 'Test scratch retained in %s\n' "$test_dir" >&2
        exit 1
    fi
    rm -rf -- "$test_dir"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p -- "$CLONETUBE_STATE_DIR/secrets" "$CLONETUBE_CODEC_STATE_DIR" "$test_dir/fixtures"
install -d -m 0700 -o 65532 -g 65532 "$CLONETUBE_CODEC_STATE_DIR/ipc"
scratch_create
findmnt -n -o SOURCE,FSTYPE,OPTIONS -M "$scratch"

make_secret() {
    local secret_path=$CLONETUBE_STATE_DIR/secrets/$1
    openssl rand -hex "$2" >"$secret_path"
    chgrp "$CLONETUBE_SECRET_GID" "$secret_path"
    chmod 0440 "$secret_path"
}
for name in db_admin_password db_owner_password db_app_password csrf_secret; do
    make_secret "$name" 32
done
make_secret minio_root_user 8
for name in minio_root_password s3_api_secret s3_worker_secret; do
    make_secret "$name" 20
done

started=true
printf 'Disposable media project %s on port %s\n' "$project" "$port"
"${compose[@]}" up --build -d --wait --wait-timeout 180
"${compose[@]}" ps

export TMPDIR=$test_dir/fixtures
cat >"$test_dir/ffmpeg" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
# This container generates fixtures and decodes their copies from Nginx.
exec docker run --rm --platform linux/amd64 --network none --read-only --user "$(id -u):$(id -g)" \
    --cap-drop ALL --security-opt no-new-privileges --cpus 1.75 --memory 2g --memory-swap 2g --pids-limit 128 \
    --mount "type=bind,src=$TMPDIR,dst=$TMPDIR" --entrypoint /opt/codec/ffmpeg clonetube/codec:9.1 "$@"
SH
chmod 0700 "$test_dir/ffmpeg"
curl --fail --silent --output /dev/null "$CLONETUBE_ORIGIN/docs"
python3 media/tests/smoke_pipeline.py "$CLONETUBE_ORIGIN" \
    --ffmpeg "$test_dir/ffmpeg" --compose-project "$project"
