#!/usr/bin/env bash
set -euo pipefail
umask 077

cd -- "$(dirname -- "$0")/../.."
if (( EUID == 0 )); then
    echo 'Run this Quick Preview test as a regular user.' >&2
    exit 1
fi
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
real_docker=$(command -v docker)
mkdir "$fixture/bin" "$fixture/volumes"
export XDG_STATE_HOME=$fixture/state CLONETUBE_TEMPORARY=1
export CLONETUBE_PROJECT_NAME=clonetube-desktop CLONETUBE_PORT=18093
export CLONETUBE_STATE_DIR=$fixture/foreign CLONETUBE_PROFILE=production
export CLONETUBE_ORIGIN=https://example.invalid CLONETUBE_DEMO_LAN_IP=192.168.1.20
export PREVIEW_TEST_FIXTURE=$fixture PREVIEW_TEST_REAL_DOCKER=$real_docker
export PATH="$fixture/bin:$PATH"

cat >"$fixture/bin/docker" <<'DOCKER'
#!/bin/bash
set -euo pipefail
fixture=$PREVIEW_TEST_FIXTURE
[[ $CLONETUBE_STATE_DIR == "$fixture/state/youtube-clone-preview" && ! -e $fixture/foreign ]]
[[ $CLONETUBE_PROFILE == demo && $CLONETUBE_PORT == 18094 ]]
[[ $CLONETUBE_ORIGIN == http://localhost:18094 && -z $CLONETUBE_DEMO_LAN_IP ]]
case "$1" in
    info) printf 'Docker Desktop\n' ;;
    image)
        [[ $2 == inspect && $3 == --format ]]
        [[ ${MISSING_IMAGE:-} != "$5" ]] || exit 1
        printf '%s\n' "${IMAGE_PLATFORM:-linux/amd64}"
        ;;
    inspect)
        [[ $2 == --format && $4 == preview-codec ]]
        printf 'unhealthy\n'
        ;;
    ps)
        [[ $* == 'ps -aq --filter label=com.docker.compose.project=clonetube-preview' ]]
        if [[ ${FOREIGN_CONTAINER:-} == 1 ]]; then echo foreign-container; fi
        ;;
    network)
        [[ $* == 'network ls --quiet --filter label=com.docker.compose.project=clonetube-preview' ]]
        if [[ ${RETAIN_NETWORK:-} == 1 ]]; then echo preview-network; fi
        ;;
    volume)
        case "$2" in
            ls) find "$fixture/volumes" -mindepth 1 -maxdepth 1 -printf '%f\n' ;;
            create)
                [[ $5 == clonetube-preview_installation ]]
                printf '%s\n' "${4#*=}" >"$fixture/volumes/$5"
                ;;
            inspect)
                if [[ $3 == --format ]]; then
                    cat "$fixture/volumes/$5"
                else
                    [[ $3 == clonetube-preview_postgres_data && $4 == clonetube-preview_minio_data ]]
                    [[ -f $fixture/volumes/$3 && -f $fixture/volumes/$4 ]]
                fi
                ;;
            rm)
                [[ $3 == clonetube-preview_installation ]]
                [[ ${FAIL_MARKER_REMOVAL:-} != 1 ]] || exit 1
                rm -- "$fixture/volumes/$3"
                ;;
            *) exit 1 ;;
        esac
        ;;
    compose)
        if [[ $2 == version ]]; then exit 0; fi
        [[ ${*:2:8} == '--project-name clonetube-preview --env-file /dev/null -f compose.yaml -f compose.preview.yaml' ]]
        command=$1
        shift 9
        case "$1" in
            config)
                exec "$PREVIEW_TEST_REAL_DOCKER" "$command" --project-name clonetube-preview \
                    --env-file /dev/null -f compose.yaml -f compose.preview.yaml "$@"
                ;;
            up)
                [[ $2 == --no-build && $3 == --pull && $4 == never ]]
                [[ " $* " != *' --build '* ]]
                printf 'up %s\n' "${*:5}" >>"$fixture/trace"
                printf 'clonetube-preview\n' >"$fixture/volumes/clonetube-preview_postgres_data"
                printf 'clonetube-preview\n' >"$fixture/volumes/clonetube-preview_minio_data"
                ;;
            run)
                [[ $2 == --pull && $3 == never && $4 == --rm && $5 == --no-deps && $6 == -T ]]
                [[ " $* " != *' --build '* ]]
                case "$*" in
                    *--extend-demo) printf 'extend\n' ;;
                    *app.commands.bootstrap*) printf 'bootstrap\n' ;;
                    *app.commands.demo*) printf 'demo\n' ;;
                    *) exit 1 ;;
                esac >>"$fixture/trace"
                ;;
            ps)
                if [[ $* == 'ps --all --quiet codec worker' ]]; then
                    echo preview-codec
                fi
                ;;
            wait) [[ $2 == migrate ]] ;;
            stop) printf 'stop\n' >>"$fixture/trace" ;;
            port) printf '127.0.0.1:18094\n' ;;
            down)
                [[ $# == 2 && $2 == --volumes ]]
                if [[ ${RETAIN_DATA_VOLUME:-} != 1 ]]; then
                    rm -f -- "$fixture/volumes/clonetube-preview_postgres_data"
                fi
                rm -f -- "$fixture/volumes/clonetube-preview_minio_data"
                printf 'down\n' >>"$fixture/trace"
                ;;
            *) exit 1 ;;
        esac
        ;;
    *) exit 1 ;;
esac
DOCKER
cat >"$fixture/bin/uname" <<'UNAME'
#!/bin/sh
echo mock-microsoft-standard-WSL2
UNAME
cat >"$fixture/bin/sudo" <<'SUDO'
#!/usr/bin/env bash
set -eu
[[ $1 == -- && $2 == bash && $3 == */infra/codec/desktop-scratch.sh ]]
hash=$(printf '%s' "$CLONETUBE_STATE_DIR" | sha256sum)
[[ $5 == "${hash%% *}" && ${CLONETUBE_CODEC_STATE_DIR##*/} == "$5" ]]
if flock -xn "$CLONETUBE_STATE_DIR/deploy.lock" true; then exit 1; fi
if [[ $4 == purge-preview ]]; then
    [[ $(tail -n1 "$PREVIEW_TEST_FIXTURE/trace") == down ]]
    [[ ! -e $PREVIEW_TEST_FIXTURE/volumes/clonetube-preview_postgres_data ]]
fi
printf 'scratch %s\n' "$4" >>"$PREVIEW_TEST_FIXTURE/trace"
SUDO
chmod 0700 "$fixture/bin/"*

state=$XDG_STATE_HOME/youtube-clone-preview
if MISSING_IMAGE=clonetube/codec:9.1 ./deploy.sh --preview >"$fixture/missing.log" 2>&1; then
    echo 'Preview accepted a missing image.' >&2; exit 1
fi
grep -Fq 'Required preview image is missing locally: clonetube/codec:9.1' "$fixture/missing.log"
if IMAGE_PLATFORM=linux/arm64 ./deploy.sh --preview >"$fixture/platform.log" 2>&1; then
    echo 'Preview accepted an image for a different platform.' >&2; exit 1
fi
grep -Fq 'Preview requires a linux/amd64 image' "$fixture/platform.log"
[[ ! -e $state && ! -e $fixture/trace ]]
if FOREIGN_CONTAINER=1 ./deploy.sh --preview >"$fixture/foreign.log" 2>&1; then
    echo 'Preview adopted a container without a receipt.' >&2; exit 1
fi
grep -Fq 'Preview containers exist without an installation receipt' "$fixture/foreign.log"
[[ ! -e $state/compose-project && ! -e $fixture/trace ]]

./deploy.sh --preview >"$fixture/start.log"
grep -Eq '^CloneTube: preview services reached readiness in [0-9]+ s$' "$fixture/start.log"
grep -Eq '^CloneTube: preview demo preparation took [0-9]+ s$' "$fixture/start.log"
grep -Fxq 'CloneTube: http://localhost:18094' "$fixture/start.log"
[[ $(<"$state/compose-project") == clonetube-preview ]]
seed_hash=$(sha256sum <"$state/credentials/seed.json")
secret_hashes=$(sha256sum "$state"/secrets/*)
diff -u <(cat <<'TRACE'
scratch up
up -d migrate
extend
bootstrap
up --no-deps --force-recreate -d codec worker
up -d --wait --wait-timeout 180
demo
TRACE
) "$fixture/trace"

./deploy.sh --preview --compose config --format json >"$fixture/preview.json"
CLONETUBE_STATE_DIR="$state" CLONETUBE_PROFILE=demo CLONETUBE_PORT=18094 CLONETUBE_SECRET_GID="$(id -g)" \
    CLONETUBE_DEMO_LAN_IP= CLONETUBE_ORIGIN=http://localhost:18094 \
    CLONETUBE_CODEC_STATE_DIR="/var/lib/youtube-clone-desktop-codec/$(printf '%s' "$state" | sha256sum | cut -d ' ' -f1)" \
    "$real_docker" compose --project-name clonetube-preview --env-file /dev/null -f compose.yaml \
    config --format json >"$fixture/base.json"
python3 - "$fixture/preview.json" "$fixture/base.json" <<'PY'
import json
import sys
from pathlib import Path

preview, base = [json.loads(Path(path).read_bytes()) for path in sys.argv[1:]]
assert len(preview["services"]) == 9
assert len({service["image"] for service in preview["services"].values()}) == 6
for service in preview["services"].values():
    assert "build" not in service
    assert service.pop("pull_policy") == "never"
for service in base["services"].values():
    service.pop("build", None)
preview.pop("x-local-image")
preview.pop("x-prebuilt-service")
if preview != base:
    import difflib

    expected = json.dumps(base, indent=2, sort_keys=True).splitlines(keepends=True)
    actual = json.dumps(preview, indent=2, sort_keys=True).splitlines(keepends=True)
    print("".join(difflib.unified_diff(expected, actual, "base", "preview")), file=sys.stderr)
    raise SystemExit("Preview altered runtime settings")
port = preview["services"]["nginx"]["ports"][0]
assert (port["host_ip"], port["published"]) == ("127.0.0.1", "18094")
PY

if ./deploy.sh --preview --compose build >"$fixture/build.log" 2>&1; then
    echo 'The preview diagnostics exposed a build command.' >&2; exit 1
fi
grep -Fq 'Preview Compose diagnostics support' "$fixture/build.log"
if CLONETUBE_PROJECT_NAME=clonetube-preview ./deploy.sh >"$fixture/reserved.log" 2>&1; then
    echo 'The standard deploy accepted the reserved preview project.' >&2; exit 1
fi
grep -Fq 'reserved preview project' "$fixture/reserved.log"

: >"$fixture/trace"
./deploy.sh --preview --desktop-scratch up
diff -u <(printf 'scratch up\nup --no-deps --force-recreate -d codec worker\nup -d --wait --wait-timeout 180 worker codec api nginx\n') "$fixture/trace"
./deploy.sh --preview --stop
[[ $(tail -n1 "$fixture/trace") == stop ]]
./deploy.sh --preview >"$fixture/restart.log"
[[ $(sha256sum <"$state/credentials/seed.json") == "$seed_hash" ]]
[[ $(sha256sum "$state"/secrets/*) == "$secret_hashes" ]]

touch "$fixture/volumes/clonetube-desktop_postgres_data"
printf 'unrelated\n' >"$fixture/volumes/clonetube-preview_postgres_data"
for command in start desktop; do
    arguments=(--preview)
    if [[ $command == desktop ]]; then arguments+=(--desktop-scratch up); fi
    if ./deploy.sh "${arguments[@]}" >"$fixture/bad-volume-$command.log" 2>&1; then
        echo 'Preview started with a volume belonging to another project.' >&2; exit 1
    fi
    grep -Fq 'Volume does not belong to preview' "$fixture/bad-volume-$command.log"
done
if ./deploy.sh --preview --purge >"$fixture/bad-volume.log" 2>&1; then
    echo 'Preview purge accepted a volume belonging to another project.' >&2; exit 1
fi
grep -Fq 'Volume does not belong to preview' "$fixture/bad-volume.log"
[[ -f $state/credentials/seed.json && -f $fixture/volumes/clonetube-preview_postgres_data ]]
printf 'clonetube-preview\n' >"$fixture/volumes/clonetube-preview_postgres_data"
for retained_resource in RETAIN_DATA_VOLUME RETAIN_NETWORK; do
    if env "$retained_resource=1" ./deploy.sh --preview --purge >"$fixture/retained.log" 2>&1; then
        echo 'Preview purge continued with retained Docker resources.' >&2; exit 1
    fi
    grep -Fq 'Preview containers, networks or data volumes remain after shutdown' "$fixture/retained.log"
    [[ -f $fixture/volumes/clonetube-preview_installation && -f $state/credentials/seed.json ]]
    [[ $(tail -n1 "$fixture/trace") == down ]]
done
if FAIL_MARKER_REMOVAL=1 ./deploy.sh --preview --purge >"$fixture/partial.log" 2>&1; then
    echo 'Preview ignored failure to remove its installation marker.' >&2; exit 1
fi
[[ -f $fixture/volumes/clonetube-preview_installation && -f $state/compose-project ]]
./deploy.sh --preview --purge
[[ -f $fixture/volumes/clonetube-desktop_postgres_data && -f $state/deploy.lock ]]
[[ ! -e $fixture/volumes/clonetube-preview_installation ]]
[[ ! -e $state/compose-project && ! -e $state/credentials && ! -e $state/secrets ]]
diff -u <(printf 'down\nscratch purge-preview\n') <(tail -n2 "$fixture/trace")
printf 'Проверены конфигурация Quick Preview, запрет сборки, повтор, восстановление пары WSL и очистка проекта.\n'
