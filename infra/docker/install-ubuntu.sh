#!/usr/bin/env bash
set -euo pipefail
umask 022

if (( EUID != 0 )); then
    printf 'Docker installation requires root\n' >&2
    exit 1
fi

. /etc/os-release
if [[ ${ID:-} != ubuntu || ${VERSION_ID:-} != 24.04 || $(dpkg --print-architecture) != amd64 ||
    ! -d /run/systemd/system || ! -f /sys/fs/cgroup/cgroup.controllers || $(uname -r) == *microsoft* ]]; then
    printf 'Automatic Docker installation requires native Ubuntu Server 24.04 amd64 with systemd and cgroup v2\n' >&2
    exit 1
fi

bootstrap_dir=/var/lib/youtube-clone-docker
mkdir -p -m 0700 -- "$bootstrap_dir"
if [[ ! -d $bootstrap_dir || -L $bootstrap_dir || $(stat -c '%u %a' "$bootstrap_dir") != '0 700' ]]; then
    printf 'Invalid Docker installation state directory: %s\n' "$bootstrap_dir" >&2
    exit 1
fi
exec {bootstrap_lock}>"$bootstrap_dir/lock"
flock -x "$bootstrap_lock"
pending=$bootstrap_dir/pending
if [[ ! -f $pending ]] && command -v docker >/dev/null; then
    exit 0
fi
touch -- "$pending"

printf 'CloneTube: installing host dependencies and Docker Engine\n'
apt=(apt-get -o DPkg::Lock::Timeout=120)
export DEBIAN_FRONTEND=noninteractive
"${apt[@]}" update --error-on=any
"${apt[@]}" install -y --no-install-recommends ca-certificates curl openssl util-linux e2fsprogs

apt_key=/etc/apt/keyrings/docker.asc
apt_source=/etc/apt/sources.list.d/docker.sources
install -d -m 0755 /etc/apt/keyrings

work_dir=$(mktemp -d)
staged_file=
trap 'rm -rf -- "$work_dir"; if [[ -n $staged_file ]]; then rm -f -- "$staged_file"; fi' EXIT
curl --fail --silent --show-error --proto '=https' --retry 3 \
    --output "$work_dir/docker.asc" https://download.docker.com/linux/ubuntu/gpg
cat >"$work_dir/docker.sources" <<'SOURCE'
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: noble
Components: stable
Architectures: amd64
Signed-By: /etc/apt/keyrings/docker.asc
SOURCE

publish_apt_file() {
    local source=$1 target=$2
    if [[ -e $target || -L $target ]]; then
        if [[ -L $target || ! -f $target ]] || ! cmp -s -- "$source" "$target"; then
            printf 'Review the existing Docker APT configuration at %s\n' "$target" >&2
            exit 1
        fi
    else
        staged_file=$(mktemp -- "${target%/*}/.clonetube.XXXXXXXX")
        install -m 0644 -- "$source" "$staged_file"
        ln -T -- "$staged_file" "$target"
        rm -- "$staged_file"
        staged_file=
    fi
}

publish_apt_file "$work_dir/docker.asc" "$apt_key"
publish_apt_file "$work_dir/docker.sources" "$apt_source"
"${apt[@]}" update --error-on=any
"${apt[@]}" install -y --no-install-recommends \
    docker-ce='5:29.10.1-1~ubuntu.24.04~noble' \
    docker-ce-cli='5:29.10.1-1~ubuntu.24.04~noble' \
    docker-compose-plugin='5.8.1-1~ubuntu.24.04~noble' \
    docker-buildx-plugin='0.39.1-1~ubuntu.24.04~noble' \
    containerd.io='2.4.2-4~ubuntu.24.04~noble'

systemctl enable --now docker.service
docker info >/dev/null
docker compose version >/dev/null
rm -- "$pending"
