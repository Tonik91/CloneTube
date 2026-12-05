#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

die() {
    printf '%s\n' "$*" >&2
    exit 1
}

repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd -- "$repo_dir"
preview=false
if [[ ${1:-} == --preview ]]; then
    preview=true
    shift
    case ${CLONETUBE_PREVIEW_INSTANCE:-} in
        '') preview_suffix=; preview_port=18094 ;;
        lifecycle-qa) preview_suffix=-lifecycle-qa; preview_port=18095 ;;
        *) die 'Invalid CLONETUBE_PREVIEW_INSTANCE' ;;
    esac
    project=clonetube-preview$preview_suffix
    export CLONETUBE_PROFILE=demo CLONETUBE_PORT=$preview_port
    export CLONETUBE_ORIGIN=http://localhost:$preview_port CLONETUBE_DEMO_LAN_IP=
else
    project=${CLONETUBE_PROJECT_NAME:-clonetube}
    [[ $project != clonetube-preview && $project != clonetube-preview-lifecycle-qa ]] ||
        die 'Use ./deploy.sh --preview for the reserved preview project'
fi
[[ $project =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die 'Invalid CLONETUBE_PROJECT_NAME'
profile=${CLONETUBE_PROFILE:-demo}
CLONETUBE_DEMO_LAN_IP=${CLONETUBE_DEMO_LAN_IP:-}
case $profile in
    demo) ;;
    production)
        [[ ${CLONETUBE_ORIGIN:-} == https://* ]] || die 'Production requires an explicit HTTPS origin'
        [[ -z ${CLONETUBE_DEMO_LAN_IP:-} ]] || die 'Demo LAN publishing is unavailable in production'
        ;;
    *) die 'Invalid CLONETUBE_PROFILE' ;;
esac
export CLONETUBE_PROFILE=$profile CLONETUBE_DEMO_LAN_IP
demo_content_args=()
demo_content_mount=()
if [[ -n ${CLONETUBE_DEMO_CONTENT:-} ]]; then
    [[ $profile == demo && -d $CLONETUBE_DEMO_CONTENT && ! -L $CLONETUBE_DEMO_CONTENT ]] ||
        die 'CLONETUBE_DEMO_CONTENT must name a local directory in the demo profile'
    demo_content=$(realpath -- "$CLONETUBE_DEMO_CONTENT")
    [[ $demo_content != *:* && -f $demo_content/manifest.json && -f $demo_content/SHA256SUMS ]] ||
        die 'CLONETUBE_DEMO_CONTENT must contain manifest.json and SHA256SUMS'
    demo_content_mount=(--volume "$demo_content:/run/clonetube-demo-content:ro")
    demo_content_args=(--content-dir /run/clonetube-demo-content)
fi

if (( EUID == 0 )); then
    default_state=/var/lib/youtube-clone
    CLONETUBE_SECRET_GID=10001
else
    default_state=${XDG_STATE_HOME:-"$HOME/.local/state"}/youtube-clone
    CLONETUBE_SECRET_GID=$(id -g)
fi
if [[ $project == clonetube-dev ]]; then
    default_state=/var/lib/youtube-clone/dev
fi
if [[ $preview == true ]]; then
    preview_state=${default_state}-preview$preview_suffix
    [[ ! -L $preview_state ]] || die 'Preview installation state may not be a symlink'
    CLONETUBE_STATE_DIR=$preview_state
fi
CLONETUBE_STATE_DIR=$(realpath -m -- "${CLONETUBE_STATE_DIR:-$default_state}")
case "$CLONETUBE_STATE_DIR/" in
    "$repo_dir/"*) die 'Store installation state outside the checkout' ;;
    /tmp/*|/var/tmp/*|/run/*|/dev/shm/*)
        [[ ${CLONETUBE_TEMPORARY:-0} == 1 && $project != clonetube-dev ]] ||
            die 'Use persistent installation state, or CLONETUBE_TEMPORARY=1 with a disposable project'
        ;;
esac
export CLONETUBE_STATE_DIR CLONETUBE_SECRET_GID

docker_bootstrap_pending=/var/lib/youtube-clone-docker/pending
if [[ $preview == false ]] && (( EUID == 0 && $# == 0 )) && [[ -f $docker_bootstrap_pending ]]; then
    bash "$repo_dir/infra/docker/install-ubuntu.sh"
elif ! command -v docker >/dev/null; then
    [[ $preview == false && $# == 0 ]] || die 'Docker Engine is required for this command'
    (( EUID == 0 )) || die 'On a clean Ubuntu Server, run sudo ./deploy.sh to install Docker Engine'
    bash "$repo_dir/infra/docker/install-ubuntu.sh"
fi
docker info >/dev/null 2>&1 || die 'Docker Engine is unavailable to the current user'
docker compose version >/dev/null || die 'Docker Compose plugin is required'
compose=(docker compose --project-name "$project")
compose_up=(up --build)
compose_run=(run)
if [[ $preview == true ]]; then
    compose+=(--env-file /dev/null -f compose.yaml -f compose.preview.yaml)
    compose_up=(up --no-build --pull never)
    compose_run=(run --pull never)
fi

private_directory() {
    local path=$1
    mkdir -p -- "$path"
    [[ ! -L $path && $(stat -c '%u %a' -- "$path") == "$EUID 700" ]] ||
        die "Expected an owner-only directory: $path"
}

lock_installation_state() {
    local lock=$CLONETUBE_STATE_DIR/deploy.lock
    [[ ! -L $lock && ( ! -e $lock || ( -f $lock && $(stat -c '%u %h' -- "$lock") == "$EUID 1" ) ) ]] ||
        die 'Invalid installation lock'
    exec {lock_fd}>>"$lock"
    flock -x "$lock_fd"
}

receipt=$CLONETUBE_STATE_DIR/compose-project
installation_volume=${project}_installation
postgres_volume=${project}_postgres_data
minio_volume=${project}_minio_data
state_hash=$(printf '%s' "$CLONETUBE_STATE_DIR" | sha256sum)
state_hash=${state_hash%% *}
desktop=false
if [[ $(uname -r) == *WSL2* && $(docker info --format '{{.OperatingSystem}}') == 'Docker Desktop' ]]; then
    desktop=true
    export CLONETUBE_CODEC_STATE_DIR=/var/lib/youtube-clone-desktop-codec/$state_hash
else
    export CLONETUBE_CODEC_STATE_DIR=/var/lib/youtube-clone-codec/$state_hash
fi

secret_specs=(
    db_admin_password:32 db_owner_password:32 db_app_password:32
    minio_root_user:8 minio_root_password:20 s3_api_secret:20 s3_worker_secret:20 csrf_secret:32
)

validate_secrets() {
    local spec name bytes path
    for path in "$CLONETUBE_STATE_DIR" "$CLONETUBE_STATE_DIR/secrets"; do
        [[ -d $path && ! -L $path && $(stat -c '%u %a' -- "$path") == "$EUID 700" ]] ||
            die "Restore the owner-only installation directory: $path"
    done
    for spec in "${secret_specs[@]}"; do
        name=${spec%:*}
        bytes=${spec#*:}
        path=$CLONETUBE_STATE_DIR/secrets/$name
        validate_secret "$path" "$bytes"
    done
}

validate_secret() {
    local path=$1 bytes=$2
    [[ -e $path || -L $path ]] || die "Restore the missing service secret: ${path##*/}"
    [[ -f $path && ! -L $path && $(stat -c '%u %g %a %s' -- "$path") == "$EUID $CLONETUBE_SECRET_GID 440 $((2 * bytes + 1))" ]] &&
        LC_ALL=C grep -Eq "^[a-f0-9]{$((bytes * 2))}$" "$path" ||
        die "Invalid service secret file: ${path##*/}"
}

validate_project_receipt() {
    [[ -f $receipt && ! -L $receipt && $(stat -c '%u %a' -- "$receipt") == "$EUID 600" &&
        $(<"$receipt") == "$project" ]] ||
        die 'Installation state belongs to a different Compose project or has an invalid receipt'
}

validate_installation_volume() {
    local label
    label=$(docker volume inspect --format '{{index .Labels "org.clonetube.installation-state"}}' "$installation_volume" 2>/dev/null) ||
        die 'Compose project has no installation marker. Run ./deploy.sh first.'
    [[ $label == "$state_hash" ]] || die 'Compose project is already bound to another installation state'
}

prepare_desktop_scratch() {
    local output
    output=$("${privileged[@]}" bash "$repo_dir/infra/codec/desktop-scratch.sh" up "$state_hash") ||
        die 'Docker Desktop scratch preparation failed'
    desktop_bind_refreshed=false
    if [[ $output == *refreshed-desktop-scratch-bind* ]]; then desktop_bind_refreshed=true; fi
}

reconcile_desktop_pair() {
    local containers container health
    containers=$("${compose[@]}" ps --all --quiet codec worker) || return
    [[ -n $containers ]] || return 0
    if [[ $desktop_bind_refreshed == false ]]; then
        while read -r container; do
            health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container") || return
            if [[ $health != healthy ]]; then desktop_bind_refreshed=true; break; fi
        done <<<"$containers"
    fi
    if [[ $desktop_bind_refreshed == true ]]; then
        "${compose[@]}" "${compose_up[@]}" --no-deps --force-recreate -d codec worker || return
    fi
}

validate_preview_images() {
    [[ $preview == true ]] || return 0
    local images image platform
    images=$("${compose[@]}" config --images) ||
        die 'Preview requires Compose support for !reset and the preview configuration'
    while IFS= read -r image; do
        platform=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image" 2>/dev/null) ||
            die "Required preview image is missing locally: $image"
        [[ $platform == linux/amd64 ]] || die "Preview requires a linux/amd64 image: $image"
    done < <(sort -u <<<"$images")
}

validate_preview_data_volumes() {
    local volume owner
    for volume in "$postgres_volume" "$minio_volume"; do
        if grep -Fxq "$volume" <<<"$1"; then
            owner=$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$volume") ||
                die "Cannot verify preview volume: $volume"
            [[ $owner == "$project" ]] || die "Volume does not belong to preview: $volume"
        fi
    done
}

privileged=()
if (( EUID != 0 )); then privileged=(sudo --); fi

inspect_preview_state() {
    local dir=$1 uid=$EUID entry relative name spec
    if [[ $dir == "$CLONETUBE_STATE_DIR/credentials/demo" ]] && (( EUID == 0 )); then uid=10001; fi
    [[ -d $dir && ! -L $dir && $(stat -c '%u %a' -- "$dir") == "$uid 700" ]] ||
        die "Invalid preview state directory: $dir"
    if mountpoint -q -- "$dir"; then die "Unexpected preview state mount: $dir"; fi

    for entry in "$dir"/*; do
        relative=${entry#"$CLONETUBE_STATE_DIR/"}
        case $relative in
            secrets|credentials|credentials/demo)
                inspect_preview_state "$entry"
                continue
                ;;
            compose-project|deploy.lock|credentials/seed.json|credentials/demo/manifest.json) ;;
            *)
                name=${entry##*/}
                if [[ ! $name =~ ^\.new\.[a-zA-Z0-9_]{8}$ ]]; then
                    for spec in "${secret_specs[@]}"; do
                        [[ $relative != "secrets/${spec%:*}" ]] || break
                    done
                    [[ $relative == "secrets/${spec%:*}" ]] ||
                        die "Unexpected file in preview state. Move it outside this directory before cleaning: $dir"
                fi
                ;;
        esac
        [[ -f $entry && ! -L $entry && $(stat -c '%u' -- "$entry") == "$uid" ]] ||
            die "Invalid preview state file in: $dir"
        preview_files+=("$entry")
    done
    preview_directories+=("$dir")
}

remove_unused_preview_images() {
    local images image metadata id alias used_images containers
    local -a container_ids aliases
    images=$("${compose[@]}" config --images) || die 'Cannot list configured preview images'

    containers=$(docker ps -aq --no-trunc) || die 'Cannot list Docker containers'
    used_images=
    if [[ -n $containers ]]; then
        mapfile -t container_ids <<<"$containers"
        used_images=$(docker container inspect --format '{{.Image}}{{"\n"}}{{.Config.Image}}' "${container_ids[@]}") ||
            die 'Cannot determine which images are used by Docker containers'
    fi
    while IFS= read -r image; do
        case $image in
            clonetube/backend:foundation|clonetube/frontend:foundation|clonetube/codec:9.1|\
            clonetube/minio-ce:2025-10-15|clonetube/minio-client:2025-08-13) ;;
            *)
                [[ $image =~ ^ghcr\.io/tonik91/clonetube-(backend|frontend|codec|minio|mc)@sha256:[0-9a-f]{64}$ ]] ||
                    continue
                ;;
        esac
        if ! metadata=$(docker image inspect --format \
            '{{.Id}}{{range .RepoTags}}{{"\n"}}{{.}}{{end}}{{range .RepoDigests}}{{"\n"}}{{.}}{{end}}' "$image" 2>&1); then
            case $metadata in
                *'No such image:'*|*'No such object:'*) continue ;;
                *) die "Cannot inspect preview image: $image" ;;
            esac
        fi
        mapfile -t aliases <<<"$metadata"
        id=${aliases[0]}
        [[ $id =~ ^sha256:[0-9a-f]{64}$ ]] || die "Invalid preview image ID: $image"
        if grep -Fxq -e "$id" -e "$image" <<<"$used_images"; then
            printf 'CloneTube: retained preview image used by a Docker container: %s\n' "$image"
            continue
        fi
        for alias in "${aliases[@]:1}"; do
            if [[ $alias != "$image" ]]; then
                printf 'CloneTube: retained preview image with another repository reference: %s\n' "$image"
                continue 2
            fi
        done
        # Removing by ID without force makes the daemon check current container
        # use and tag conflicts, including after the inspect calls above.
        if ! docker image rm --no-prune "$id"; then
            die "Cannot remove preview image: $image"
        fi
    done < <(sort -u <<<"$images")
}

validate_local_preview_cleanup() {
    local endpoint containers source
    local -a container_ids
    endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}') ||
        die 'Cannot determine the Docker endpoint for preview cleanup'
    [[ $endpoint == unix:///* && ${DOCKER_HOST:-$endpoint} == unix:///* ]] ||
        die 'Preview cleanup requires a local Docker socket'

    containers=$(docker ps -aq --no-trunc) || die 'Cannot list Docker containers'
    [[ -n $containers ]] || return 0
    mapfile -t container_ids <<<"$containers"
    local format='{{if ne (index .Config.Labels "com.docker.compose.project") "'"$project"'"}}{{range .Mounts}}{{println .Source}}{{end}}{{end}}'
    local mounts
    mounts=$(docker container inspect --format "$format" "${container_ids[@]}") ||
        die 'Cannot verify that the preview scratch is unused by other containers'
    while IFS= read -r source; do
        [[ -n $source ]] || continue
        if [[ $source == / || $source == "$CLONETUBE_CODEC_STATE_DIR" || $source == "$CLONETUBE_CODEC_STATE_DIR/"* ||
              $CLONETUBE_CODEC_STATE_DIR == "$source/"* ]]; then
            die 'Another Docker container uses the preview scratch or its parent'
        fi
    done <<<"$mounts"
}

if [[ $preview == true && ${1:-} != --compose ]]; then
    # Keep a stable lock outside the directory removed by clean. New preview
    # commands therefore cannot acquire a replacement lock during cleanup.
    preview_parent=${CLONETUBE_STATE_DIR%/*}
    mkdir -p -- "$preview_parent"
    read -r parent_uid parent_mode < <(stat -c '%u %a' -- "$preview_parent")
    [[ -d $preview_parent && $parent_uid == "$EUID" && $parent_mode =~ ^[0-7]{3,4}$ ]] &&
        (( (8#$parent_mode & 0022) == 0 )) || die 'Preview state parent must be controlled by the installation owner'
    preview_locks=$preview_parent/.clonetube-preview-locks
    private_directory "$preview_locks"
    exec {preview_lock_fd}<"$preview_locks"
    flock -x "$preview_lock_fd"
    [[ ! -L $CLONETUBE_STATE_DIR ]] || die 'Preview installation state may not be a symlink'

    case ${1:-} in
        status)
            [[ $# == 1 ]] || die 'Usage: ./deploy.sh --preview status'
            if [[ -e $receipt || -L $receipt ]]; then
                validate_project_receipt
                validate_installation_volume
                "${compose[@]}" ps --all
            else
                printf 'CloneTube: no initialized preview installation for %s\n' "$project"
            fi
            exit
            ;;
        stop|--stop)
            [[ $# == 1 ]] || die 'Usage: ./deploy.sh --preview stop'
            [[ -d $CLONETUBE_STATE_DIR && $(stat -c '%u %a' -- "$CLONETUBE_STATE_DIR") == "$EUID 700" ]] ||
                die 'Use the existing owner-only preview installation state'
            lock_installation_state
            validate_project_receipt
            validate_installation_volume
            "${compose[@]}" stop
            exit
            ;;
        clean|--purge)
            [[ $# == 1 || ( $# == 2 && $1 == clean && $2 == --images ) ]] ||
                die 'Usage: ./deploy.sh --preview clean [--images]'
            [[ $desktop == true ]] ||
                die 'Complete Quick Preview cleanup requires WSL2 with Docker Desktop. Use stop on this host.'
            validate_local_preview_cleanup
            preview_files=()
            preview_directories=()
            if [[ -e $CLONETUBE_STATE_DIR ]]; then
                if [[ -e $CLONETUBE_STATE_DIR/deploy.lock || -L $CLONETUBE_STATE_DIR/deploy.lock ]]; then
                    [[ -d $CLONETUBE_STATE_DIR && $(stat -c '%u %a' -- "$CLONETUBE_STATE_DIR") == "$EUID 700" ]] ||
                        die 'Invalid preview state directory'
                    lock_installation_state
                fi
                shopt -s dotglob nullglob
                inspect_preview_state "$CLONETUBE_STATE_DIR"
                shopt -u dotglob nullglob
            fi
            receipt_found=false
            if [[ -e $receipt || -L $receipt ]]; then
                validate_project_receipt
                receipt_found=true
            fi
            volume_names=$(docker volume ls --format '{{.Name}}') || die 'Cannot list Docker volumes'
            installation_found=false
            if grep -Fxq "$installation_volume" <<<"$volume_names"; then
                validate_installation_volume
                validate_preview_data_volumes "$volume_names"
                installation_found=true
            fi

            printf 'Remove all data for %s? Type the project name to confirm: ' "$project" >&2
            if ! IFS= read -r confirmation || [[ $confirmation != "$project" ]]; then
                die 'Preview cleanup canceled'
            fi
            if [[ $installation_found == true && $receipt_found == true ]]; then
                "${compose[@]}" down --volumes
                volume_names=$(docker volume ls --format '{{.Name}}') || die 'Cannot list Docker volumes'
            fi

            # Compose can warn about a resource in use and still exit successfully.
            containers=$(docker ps -aq --filter "label=com.docker.compose.project=$project") ||
                die 'Cannot list preview containers'
            networks=$(docker network ls --quiet --filter "label=com.docker.compose.project=$project") ||
                die 'Cannot list preview networks'
            if [[ -n $containers || -n $networks ]] || grep -Fxq -e "$postgres_volume" -e "$minio_volume" <<<"$volume_names"; then
                die 'Preview containers, networks or data volumes remain after shutdown'
            fi

            if [[ $installation_found == true ]]; then
                "${privileged[@]}" bash "$repo_dir/infra/codec/desktop-scratch.sh" purge-preview "$state_hash" "$CLONETUBE_STATE_DIR" ||
                    die 'Preview scratch release failed'
                docker volume rm "$installation_volume" >/dev/null
            fi
            if (( ${#preview_files[@]} )); then rm -f -- "${preview_files[@]}"; fi
            if (( ${#preview_directories[@]} )); then rmdir -- "${preview_directories[@]}"; fi
            printf 'CloneTube: preview data removed\n'
            if [[ ${2:-} == --images ]]; then remove_unused_preview_images; fi
            exit
            ;;
    esac
fi

if [[ ${1:-} == --compose ]]; then
    shift
    [[ $# -gt 0 ]] || die "Pass a Compose command after --compose"
    if [[ $preview == true ]]; then
        case $1 in
            config|images|logs|port|ps) ;;
            *) die 'Preview Compose diagnostics support config, images, logs, port and ps' ;;
        esac
    fi
    validate_project_receipt
    validate_installation_volume
    validate_secrets
    exec "${compose[@]}" "$@"
fi
if [[ ${1:-} == --desktop-scratch ]]; then
    [[ $# == 2 && ( $2 == up || $2 == down ) ]] ||
        die 'Usage: ./deploy.sh --desktop-scratch {up|down}'
    [[ $desktop == true ]] ||
        die 'Desktop scratch requires Docker Desktop on WSL2'
    [[ -d $CLONETUBE_STATE_DIR && $(stat -c '%u %a' -- "$CLONETUBE_STATE_DIR") == "$EUID 700" ]] ||
        die 'Use the existing owner-only installation state'
    lock_installation_state
    validate_project_receipt
    validate_installation_volume
    export CLONETUBE_CODEC_STATE_DIR=/var/lib/youtube-clone-desktop-codec/$state_hash
    helper=$repo_dir/infra/codec/desktop-scratch.sh
    if [[ $2 == up ]]; then
        validate_secrets
        validate_preview_images
        docker volume inspect "$postgres_volume" "$minio_volume" >/dev/null
        if [[ $preview == true ]]; then
            validate_preview_data_volumes "$(printf '%s\n' "$postgres_volume" "$minio_volume")"
        fi
        prepare_desktop_scratch
        reconcile_desktop_pair || die 'Cannot recreate the Docker Desktop codec pair'
        "${compose[@]}" "${compose_up[@]}" -d --wait --wait-timeout 180 worker codec api nginx
    else
        "${compose[@]}" stop worker codec
        "${compose[@]}" rm -f worker codec
        "${privileged[@]}" bash "$helper" down "$state_hash"
    fi
    exit
fi
resume_init=false
if [[ ${1:-} == --resume-init ]]; then
    resume_init=true
    shift
fi
(( $# == 0 )) || die 'Usage: ./deploy.sh [--preview] [--resume-init | --compose COMMAND... | --desktop-scratch {up|down}]'

validate_preview_images

verify_legacy_mounts() {
    local service=$1 volume=$2 data_dir=$3 container error secret
    shift 3
    error="Cannot establish legacy installation state for $service. Restore its original state and container metadata."
    container=$(docker container ls --all --quiet \
        --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$service" \
        --filter 'label=com.docker.compose.oneoff=False') || die "$error"
    [[ -n $container && $container != *$'\n'* ]] || die "$error"
    [[ $(docker container inspect --format "{{range .Mounts}}{{if and (eq .Type \"volume\") (eq .Destination \"$data_dir\")}}{{.Name}}{{end}}{{end}}" "$container") == "$volume" ]] ||
        die "$error"
    for secret in "$@"; do
        [[ $(docker container inspect --format "{{range .Mounts}}{{if and (eq .Type \"bind\") (eq .Destination \"/run/secrets/$secret\")}}{{.Source}}{{end}}{{end}}" "$container") == "$CLONETUBE_STATE_DIR/secrets/$secret" ]] ||
            die "$error"
    done
}

private_directory "$CLONETUBE_STATE_DIR"
lock_installation_state

volume_names=$(docker volume ls --format '{{.Name}}') || die 'Cannot list Docker volumes'
if [[ $preview == true ]]; then
    validate_preview_data_volumes "$volume_names"
fi
datastores_exist=false
if grep -Fxq -e "$postgres_volume" -e "$minio_volume" <<<"$volume_names"; then
    datastores_exist=true
fi

existing=false
if [[ $resume_init == true ]]; then
    validate_installation_volume
    [[ $datastores_exist == false && ! -e $receipt && ! -L $receipt ]] ||
        die 'Cannot resume initialization with existing data volumes or a project receipt'
    containers=$(docker ps -aq --filter "label=com.docker.compose.project=$project") ||
        die 'Cannot list project containers'
    [[ -z $containers ]] || die 'Cannot resume initialization with existing project containers'
elif [[ -e $receipt || -L $receipt ]]; then
    validate_project_receipt
    if [[ $preview == true ]]; then validate_installation_volume; fi
    validate_secrets
    existing=true
elif [[ $datastores_exist == true ]] || grep -Fxq "$installation_volume" <<<"$volume_names"; then
    die 'Installation volumes already exist. Restore their original installation state and project receipt.'
elif [[ $preview == true ]]; then
    containers=$(docker ps -aq --filter "label=com.docker.compose.project=$project") ||
        die 'Cannot list preview containers'
    [[ -z $containers ]] || die 'Preview containers exist without an installation receipt'
fi

if ! grep -Fxq "$installation_volume" <<<"$volume_names"; then
    if grep -Fxq "$postgres_volume" <<<"$volume_names"; then
        verify_legacy_mounts postgres "$postgres_volume" /var/lib/postgresql/data db_admin_password
    fi
    if grep -Fxq "$minio_volume" <<<"$volume_names"; then
        verify_legacy_mounts minio "$minio_volume" /data minio_root_user minio_root_password
    fi
    # Docker keeps the existing volume's labels when its name is already in use.
    docker volume create --label "org.clonetube.installation-state=$state_hash" "$installation_volume" >/dev/null
fi
validate_installation_volume

temp_file=
trap 'if [[ -n $temp_file ]]; then rm -f -- "$temp_file"; fi' EXIT
publish_file() {
    local path=$1
    sync -d "$temp_file"
    ln -T -- "$temp_file" "$path"
    rm -f -- "$temp_file"
    temp_file=
    sync -f "$(dirname -- "$path")"
}

if [[ $existing == false ]]; then
    private_directory "$CLONETUBE_STATE_DIR/secrets"
    for spec in "${secret_specs[@]}"; do
        path=$CLONETUBE_STATE_DIR/secrets/${spec%:*}
        if [[ -e $path || -L $path ]]; then
            [[ $resume_init == true ]] || die "Unexpected preexisting service secret: ${spec%:*}"
            validate_secret "$path" "${spec#*:}"
        fi
    done
    for spec in "${secret_specs[@]}"; do
        path=$CLONETUBE_STATE_DIR/secrets/${spec%:*}
        if [[ -e $path || -L $path ]]; then continue; fi
        temp_file=$(mktemp -- "$CLONETUBE_STATE_DIR/secrets/.new.XXXXXXXX")
        openssl rand -hex "${spec#*:}" >"$temp_file"
        chgrp -- "$CLONETUBE_SECRET_GID" "$temp_file"
        chmod 0440 "$temp_file"
        publish_file "$CLONETUBE_STATE_DIR/secrets/${spec%:*}"
    done
    validate_secrets
    temp_file=$(mktemp -- "$CLONETUBE_STATE_DIR/.new.XXXXXXXX")
    printf '%s\n' "$project" >"$temp_file"
    publish_file "$receipt"
fi

write_bootstrap_manifest() {
    local role account_id username suffix password separator= roles=(ADMIN)
    if [[ $profile == demo ]]; then
        roles+=(MODERATOR USER)
    fi
    printf '{"profile":"%s","accounts":[' "$profile"
    for role in "${roles[@]}"; do
        read -r account_id </proc/sys/kernel/random/uuid
        suffix=$(openssl rand -hex 4)
        username="${role,,}_$suffix"
        password=$(openssl rand -hex 32)
        printf '%s{"id":"%s","username":"%s","email":"%s@clonetube.invalid","password":"%s","role":"%s"}' \
            "$separator" "$account_id" "$username" "$username" "$password" "$role"
        separator=,
    done
    printf ']}\n'
}

credentials_dir=$CLONETUBE_STATE_DIR/credentials
private_directory "$credentials_dir"
seed_file=$credentials_dir/seed.json
bootstrap=("${compose[@]}" "${compose_run[@]}" --rm --no-deps -T api python -m app.commands.bootstrap)

if [[ ! -e $seed_file && ! -L $seed_file ]]; then
    [[ $datastores_exist == false ]] || die 'Restore the missing bootstrap manifest for this installation'
    temp_file=$(mktemp -- "$credentials_dir/.new.XXXXXXXX")
    write_bootstrap_manifest >"$temp_file"
    publish_file "$seed_file"
fi
[[ -f $seed_file && ! -L $seed_file && $(stat -c '%u %a' -- "$seed_file") == "$EUID 600" ]] ||
    die 'Restore the owner-only bootstrap manifest'
# Keep the codec isolation and choose the existing host-specific provisioning helper.
if [[ $desktop == true ]]; then
    prepare_desktop_scratch
else
    "${privileged[@]}" bash "$repo_dir/infra/codec/prepare-scratch.sh" "$state_hash" ||
        die 'Codec scratch preparation failed'
fi

"${compose[@]}" config --quiet
printf 'CloneTube: applying migrations and account bootstrap\n'
"${compose[@]}" "${compose_up[@]}" -d migrate
"${compose[@]}" wait migrate
if [[ $profile == demo ]]; then
    "${compose[@]}" "${compose_run[@]}" --rm --no-deps -T --user "$EUID:$CLONETUBE_SECRET_GID" \
        --volume "$credentials_dir:/run/clonetube-credentials" api python -m app.commands.bootstrap \
        /run/clonetube-credentials/seed.json --profile demo --extend-demo </dev/null ||
        die 'Cannot prepare demo account credentials. Check the original owner-only seed manifest.'
fi
"${bootstrap[@]}" - --profile "$profile" <"$seed_file"

if [[ $desktop == true ]]; then
    reconcile_desktop_pair || die 'Cannot recreate the Docker Desktop codec pair'
fi

printf 'CloneTube: waiting for the application and media worker\n'
if ! "${compose[@]}" "${compose_up[@]}" -d --wait --wait-timeout 180; then
    "${compose[@]}" ps --all
    die 'CloneTube did not reach readiness'
fi
if [[ $preview == true ]]; then
    printf 'CloneTube: preview services reached readiness in %s s\n' "$SECONDS"
fi
if [[ $profile == demo ]]; then
    demo_started=$SECONDS
    demo_state=$credentials_dir/demo
    demo_uid=$EUID
    if (( demo_uid == 0 )); then demo_uid=10001; fi
    if [[ ! -e $demo_state && ! -L $demo_state ]]; then
        install -d -m 0700 -o "$demo_uid" -g "$CLONETUBE_SECRET_GID" -- "$demo_state"
    fi
    [[ -d $demo_state && ! -L $demo_state && $(stat -c '%u %a' -- "$demo_state") == "$demo_uid 700" ]] ||
        die 'Restore the owner-only demo content directory'
    printf 'CloneTube: preparing demo content and waiting for READY videos\n'
    if ! "${compose[@]}" "${compose_run[@]}" --rm --no-deps -T --user "$demo_uid:$CLONETUBE_SECRET_GID" \
        --volume "$demo_state:/run/clonetube-demo" "${demo_content_mount[@]}" api \
        python -m app.commands.demo --profile demo --state-dir /run/clonetube-demo "${demo_content_args[@]}" - <"$seed_file"; then
        die 'Demo content is not ready. Check the stage above and the worker/codec logs, then rerun ./deploy.sh.'
    fi
    if [[ $preview == true ]]; then
        printf 'CloneTube: preview demo preparation took %s s\n' "$((SECONDS - demo_started))"
    fi
fi
binding=$("${compose[@]}" port nginx 8080)
origin=${CLONETUBE_ORIGIN:-http://localhost:${binding##*:}}
printf 'CloneTube: %s\nInstallation state: %s\n' "$origin" "$CLONETUBE_STATE_DIR"
printf 'Bootstrap credentials: %s\n' "$seed_file"
