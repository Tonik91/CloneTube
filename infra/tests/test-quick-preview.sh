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
if [[ ${CLONETUBE_PREVIEW_INSTANCE:-} == lifecycle-qa ]]; then
    [[ $CLONETUBE_STATE_DIR == "$fixture/state/youtube-clone-preview-lifecycle-qa" ]]
    [[ $CLONETUBE_PORT == 18095 && $CLONETUBE_ORIGIN == http://localhost:18095 ]]
    case "$*" in
        'info --format {{.OperatingSystem}}') echo 'Docker Desktop' ;;
        info|'compose version') ;;
        *) exit 1 ;;
    esac
    exit
fi
[[ $CLONETUBE_STATE_DIR == "$fixture/state/youtube-clone-preview" && ! -e $fixture/foreign ]]
[[ $CLONETUBE_PROFILE == demo && $CLONETUBE_PORT == 18094 ]]
[[ $CLONETUBE_ORIGIN == http://localhost:18094 && -z $CLONETUBE_DEMO_LAN_IP ]]
case "$1" in
    info) printf 'Docker Desktop\n' ;;
    context)
        [[ $* == 'context inspect --format {{.Endpoints.docker.Host}}' ]]
        printf '%s\n' "${PREVIEW_TEST_ENDPOINT:-unix:///var/run/docker.sock}"
        ;;
    image)
        case "$2" in
            inspect)
                [[ $3 == --format ]]
                if [[ ${MISSING_IMAGE:-} == "$5" ]]; then
                    printf 'Error response from daemon: No such image: %s\n' "$5" >&2
                    exit 1
                fi
                case $4 in
                    '{{.Os}}/{{.Architecture}}') printf '%s\n' "${IMAGE_PLATFORM:-linux/amd64}" ;;
                    '{{.Id}}{{range .RepoTags}}{{"\n"}}{{.}}{{end}}{{range .RepoDigests}}{{"\n"}}{{.}}{{end}}')
                        printf 'sha256:%s\n' "$(printf '%s' "$5" | sha256sum | cut -d ' ' -f1)"
                        printf '%s\n' "$5"
                        if [[ ${SHARED_REFERENCES:-} == 1 ]]; then
                            case $5 in
                                clonetube/minio-ce:2025-10-15) printf 'external/minio:latest\n' ;;
                                clonetube/minio-client:2025-08-13) printf 'external/minio@sha256:%064d\n' 0 ;;
                            esac
                        fi
                        ;;
                    *) exit 1 ;;
                esac
                ;;
            rm)
                [[ $# == 4 && $3 == --no-prune && $4 =~ ^sha256:[0-9a-f]{64}$ ]]
                if [[ ${RACE_IMAGE_ID:-} == "$4" ]]; then
                    printf 'Docker rejected image removal because a container appeared\n' >&2
                    exit 1
                fi
                printf '%s\n' "$4" >>"$fixture/image-removal"
                ;;
            *) exit 1 ;;
        esac
        ;;
    container)
        if [[ $4 == *'.Config.Labels'* && $5 == stopped-container ]]; then
            if [[ ${SHARED_SCRATCH:-} == 1 ]]; then printf '%s\n' "$CLONETUBE_CODEC_STATE_DIR/scratch"; fi
            exit 0
        fi
        [[ $* == 'container inspect --format {{.Image}}{{"\n"}}{{.Config.Image}} stopped-container' ]]
        printf 'sha256:%s\n' "$(printf '%s' 'clonetube/backend:foundation' | sha256sum | cut -d ' ' -f1)"
        # The container uses the old backend image ID. Its original Docker ref
        # must also protect the current frontend image after a tag was changed.
        printf 'clonetube/frontend:foundation\n'
        ;;
    inspect)
        [[ $2 == --format && $4 == preview-codec ]]
        printf 'unhealthy\n'
        ;;
    ps)
        if [[ $* == 'ps -aq --no-trunc' ]]; then
            if [[ ${STOPPED_CONTAINER:-} == 1 ]]; then echo stopped-container; fi
            exit 0
        fi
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
                if [[ ${EXTRA_IMAGE_REFS:-} == 1 && $* == 'config --images' ]]; then
                    "$PREVIEW_TEST_REAL_DOCKER" "$command" --project-name clonetube-preview \
                        --env-file /dev/null -f compose.yaml -f compose.preview.yaml "$@"
                    printf 'ghcr.io/tonik91/clonetube-codec@sha256:%064d\n' 1
                    printf 'ghcr.io/tonik91/clonetube-codec:latest\n'
                    printf 'ghcr.io/external/clonetube-codec@sha256:%064d\n' 2
                    printf 'ghcr.io/tonik91/clonetube-extra@sha256:%064d\n' 3
                    printf 'external/custom:latest\n'
                    exit
                fi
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
                elif [[ $* == 'ps --all' ]]; then
                    echo 'Preview containers listed'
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
if [ "${TEST_NATIVE:-}" = 1 ]; then echo native; else echo mock-microsoft-standard-WSL2; fi
UNAME
cat >"$fixture/bin/sudo" <<'SUDO'
#!/usr/bin/env bash
set -eu
[[ $1 == -- && $2 == bash && $3 == */infra/codec/desktop-scratch.sh ]]
hash=$(printf '%s' "$CLONETUBE_STATE_DIR" | sha256sum)
[[ $5 == "${hash%% *}" && ${CLONETUBE_CODEC_STATE_DIR##*/} == "$5" ]]
if flock -xn "${CLONETUBE_STATE_DIR%/*}/.clonetube-preview-locks" true; then exit 1; fi
if [[ -f $CLONETUBE_STATE_DIR/deploy.lock ]] && flock -xn "$CLONETUBE_STATE_DIR/deploy.lock" true; then exit 1; fi
if [[ $4 == purge-preview ]]; then
    [[ ! -e $PREVIEW_TEST_FIXTURE/volumes/clonetube-preview_postgres_data ]]
fi
printf 'scratch %s\n' "$4" >>"$PREVIEW_TEST_FIXTURE/trace"
SUDO
chmod 0700 "$fixture/bin/"*

state=$XDG_STATE_HOME/youtube-clone-preview
clean_preview() {
    printf 'clonetube-preview\n' | ./deploy.sh --preview "$@"
}
./deploy.sh --preview status | grep -Fxq 'CloneTube: no initialized preview installation for clonetube-preview'
CLONETUBE_PREVIEW_INSTANCE=lifecycle-qa ./deploy.sh --preview status |
    grep -Fxq 'CloneTube: no initialized preview installation for clonetube-preview-lifecycle-qa'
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
./deploy.sh --preview status | grep -Fxq 'Preview containers listed'
./deploy.sh --preview --stop
./deploy.sh --preview stop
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
if clean_preview --purge >"$fixture/bad-volume.log" 2>&1; then
    echo 'Preview purge accepted a volume belonging to another project.' >&2; exit 1
fi
grep -Fq 'Volume does not belong to preview' "$fixture/bad-volume.log"
[[ -f $state/credentials/seed.json && -f $fixture/volumes/clonetube-preview_postgres_data ]]
printf 'clonetube-preview\n' >"$fixture/volumes/clonetube-preview_postgres_data"
before_clean=$(sha256sum <"$fixture/trace")
if printf 'wrong-project\n' | ./deploy.sh --preview clean >"$fixture/confirmation.log" 2>&1 ||
    ./deploy.sh --preview --purge </dev/null >"$fixture/no-confirmation.log" 2>&1; then
    echo 'Preview cleaned the project without confirmation.' >&2; exit 1
fi
grep -Fq 'Preview cleanup canceled' "$fixture/confirmation.log"
grep -Fq 'Preview cleanup canceled' "$fixture/no-confirmation.log"
if TEST_NATIVE=1 clean_preview clean >"$fixture/native.log" 2>&1; then
    echo 'Preview cleaned an unsupported native installation.' >&2; exit 1
fi
grep -Fq 'cleanup requires WSL2' "$fixture/native.log"
touch "$state/credentials/keep.txt"
if clean_preview clean >"$fixture/unknown.log" 2>&1; then
    echo 'Preview ignored an unexpected user file.' >&2; exit 1
fi
grep -Fq 'Unexpected file in preview state' "$fixture/unknown.log"
[[ -f $state/credentials/keep.txt && $(sha256sum <"$fixture/trace") == "$before_clean" ]]
rm -- "$state/credentials/keep.txt"
for retained_resource in RETAIN_DATA_VOLUME RETAIN_NETWORK; do
    if printf 'clonetube-preview\n' | env "$retained_resource=1" ./deploy.sh --preview clean >"$fixture/retained.log" 2>&1; then
        echo 'Preview purge continued with retained Docker resources.' >&2; exit 1
    fi
    grep -Fq 'Preview containers, networks or data volumes remain after shutdown' "$fixture/retained.log"
    [[ -f $fixture/volumes/clonetube-preview_installation && -f $state/credentials/seed.json ]]
    [[ $(tail -n1 "$fixture/trace") == down ]]
done
if FAIL_MARKER_REMOVAL=1 clean_preview clean >"$fixture/partial.log" 2>&1; then
    echo 'Preview ignored failure to remove its installation marker.' >&2; exit 1
fi
[[ -f $fixture/volumes/clonetube-preview_installation && -f $state/compose-project ]]
STOPPED_CONTAINER=1 SHARED_REFERENCES=1 EXTRA_IMAGE_REFS=1 clean_preview clean --images >"$fixture/clean.log"
grep -Fq 'retained preview image used by a Docker container: clonetube/backend:foundation' "$fixture/clean.log"
grep -Fq 'retained preview image used by a Docker container: clonetube/frontend:foundation' "$fixture/clean.log"
grep -Fq 'retained preview image with another repository reference: clonetube/minio-ce:2025-10-15' "$fixture/clean.log"
grep -Fq 'retained preview image with another repository reference: clonetube/minio-client:2025-08-13' "$fixture/clean.log"
image_id() { printf 'sha256:%s\n' "$(printf '%s' "$1" | sha256sum | cut -d ' ' -f1)"; }
diff -u <(
    image_id clonetube/codec:9.1
    image_id "$(printf 'ghcr.io/tonik91/clonetube-codec@sha256:%064d' 1)"
) "$fixture/image-removal"
[[ -f $fixture/volumes/clonetube-desktop_postgres_data && ! -e $state ]]
[[ ! -e $fixture/volumes/clonetube-preview_installation ]]
diff -u <(printf 'down\nscratch purge-preview\n') <(tail -n2 "$fixture/trace")

mkdir -p "$state/secrets"
printf 'unrelated\n' >"$fixture/volumes/clonetube-preview_installation"
touch "$state/secrets/db_admin_password"
if clean_preview --purge >"$fixture/invalid-marker.log" 2>&1; then
    echo 'Preview purged a partial setup with an unrelated marker.' >&2; exit 1
fi
grep -Fq 'bound to another installation state' "$fixture/invalid-marker.log"
[[ -f $state/secrets/db_admin_password && -f $fixture/volumes/clonetube-preview_installation ]]
printf '%s' "$state" | sha256sum | cut -d ' ' -f1 >"$fixture/volumes/clonetube-preview_installation"
clean_preview --purge
[[ ! -e $state && ! -e $fixture/volumes/clonetube-preview_installation ]]
clean_preview clean
[[ ! -e $state && -f $fixture/volumes/clonetube-desktop_postgres_data ]]
if RACE_IMAGE_ID=$(image_id clonetube/backend:foundation) clean_preview clean --images >"$fixture/race.log" 2>&1; then
    echo 'Preview ignored Docker rejection of an image now used by a container.' >&2; exit 1
fi
grep -Fq 'Cannot remove preview image: clonetube/backend:foundation' "$fixture/race.log"
[[ $(wc -l <"$fixture/image-removal") == 2 ]]

if PREVIEW_TEST_ENDPOINT=ssh://other bash ./deploy.sh --preview clean </dev/null >"$fixture/remote.log" 2>&1; then
    echo 'Remote preview cleanup should fail' >&2
    exit 1
fi
grep -Fq 'requires a local Docker socket' "$fixture/remote.log"
if STOPPED_CONTAINER=1 SHARED_SCRATCH=1 bash ./deploy.sh --preview clean </dev/null >"$fixture/shared-scratch.log" 2>&1; then
    echo 'Shared scratch cleanup should fail' >&2
    exit 1
fi
grep -Fq 'Another Docker container uses the preview scratch' "$fixture/shared-scratch.log"
printf 'Проверены конфигурация Quick Preview, запрет сборки, повтор, восстановление пары WSL и очистка проекта.\n'
