#!/usr/bin/env bash
set -euo pipefail

# Run inside a disposable, offline test container with the checkout mounted read-only.
[[ -f /.dockerenv && $EUID == 0 ]] || exit 1
cd -- "$(dirname -- "$0")/../.."
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
export BOOTSTRAP_FIXTURE=$fixture
export CLONETUBE_STATE_DIR=$fixture/state CLONETUBE_TEMPORARY=1
mkdir -p "$fixture/bin" /run/systemd/system
export PATH="$fixture/bin:$PATH"
test ! -x /usr/bin/docker
pending=/var/lib/youtube-clone-docker/pending
test ! -e "$pending"
printf 'ID=ubuntu\nVERSION_ID=24.04\n' >/etc/os-release

cat >"$fixture/bin/uname" <<'UNAME'
#!/bin/bash
[[ $* == -r ]]
printf '6.8.0-generic\n'
UNAME
cat >"$fixture/bin/curl" <<'CURL'
#!/bin/bash
set -eu
[[ ${*: -3:1} == --output && ${*: -1} == https://download.docker.com/linux/ubuntu/gpg ]]
printf 'fixture-key\n' >"${*: -2:1}"
CURL
cat >"$fixture/bin/apt-get" <<'APT'
#!/bin/bash
set -eu
printf '%s\n' "$*" >>"$BOOTSTRAP_FIXTURE/trace"
if [[ $* == *'docker-ce='* ]]; then
    test -r /etc/apt/keyrings/docker.asc
    grep -Fxq 'Signed-By: /etc/apt/keyrings/docker.asc' /etc/apt/sources.list.d/docker.sources
    cat >"$BOOTSTRAP_FIXTURE/bin/docker" <<'DOCKER'
#!/bin/bash
printf 'docker %s\n' "$*" >>"$BOOTSTRAP_FIXTURE/trace"
[[ -f /var/lib/youtube-clone-docker/pending ]]
DOCKER
    chmod +x "$BOOTSTRAP_FIXTURE/bin/docker"
    if [[ ${INTERRUPT_INSTALL:-} == 1 ]]; then exit 42; fi
fi
APT
cat >"$fixture/bin/systemctl" <<'SYSTEMCTL'
#!/bin/bash
printf 'systemctl %s\n' "$*" >>"$BOOTSTRAP_FIXTURE/trace"
SYSTEMCTL
chmod +x "$fixture/bin/"*

if bash ./deploy.sh --compose ps >"$fixture/compose.log" 2>&1; then exit 1; fi
[[ ! -e $fixture/trace && ! -e $CLONETUBE_STATE_DIR && ! -e $pending ]]

status=0
INTERRUPT_INSTALL=1 bash ./deploy.sh >"$fixture/interrupted.log" 2>&1 || status=$?
if [[ $status != 42 || ! -f $pending || ! -x $fixture/bin/docker ]]; then
    printf 'Expected the interrupted install to leave the Docker CLI and a recovery marker, got exit %s\n' "$status" >&2
    exit 1
fi
cat >"$fixture/apt-expected" <<'TRACE'
-o DPkg::Lock::Timeout=120 update --error-on=any
-o DPkg::Lock::Timeout=120 install -y --no-install-recommends ca-certificates curl openssl util-linux e2fsprogs
-o DPkg::Lock::Timeout=120 update --error-on=any
-o DPkg::Lock::Timeout=120 install -y --no-install-recommends docker-ce=5:29.10.1-1~ubuntu.24.04~noble docker-ce-cli=5:29.10.1-1~ubuntu.24.04~noble docker-compose-plugin=5.8.1-1~ubuntu.24.04~noble docker-buildx-plugin=0.39.1-1~ubuntu.24.04~noble containerd.io=2.4.2-4~ubuntu.24.04~noble
TRACE
diff -u "$fixture/apt-expected" "$fixture/trace"

: >"$fixture/trace"
if bash ./deploy.sh >"$fixture/deploy.log" 2>&1; then exit 1; fi
grep -Fxq 'Docker Engine is unavailable to the current user' "$fixture/deploy.log"
cat >>"$fixture/apt-expected" <<'TRACE'
systemctl enable --now docker.service
docker info
docker compose version
docker info
TRACE
diff -u "$fixture/apt-expected" "$fixture/trace"
[[ ! -e $CLONETUBE_STATE_DIR && ! -e $pending ]]

# A pre-existing Docker CLI that cannot contact its daemon must not rerun APT.
: >"$fixture/trace"
if bash ./deploy.sh >"$fixture/existing.log" 2>&1; then exit 1; fi
[[ $(<"$fixture/trace") == 'docker info' ]]
printf 'Docker bootstrap control flow passed\n'
