#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
export CLONETUBE_STATE_DIR=$work/state CLONETUBE_PROJECT_NAME=clonetube-desktop-test
export DESKTOP_TEST_TRACE=$work/trace
export CLONETUBE_TEMPORARY=1
mkdir "$work/bin" "$CLONETUBE_STATE_DIR"
mkdir "$CLONETUBE_STATE_DIR/secrets"
secret_gid=$(id -g)
for spec in db_admin_password:32 db_owner_password:32 db_app_password:32 minio_root_user:8 \
    minio_root_password:20 s3_api_secret:20 s3_worker_secret:20 csrf_secret:32; do
    secret="$CLONETUBE_STATE_DIR/secrets/${spec%:*}"
    openssl rand -hex "${spec#*:}" >"$secret"
    chgrp "$secret_gid" "$secret"
    chmod 0440 "$secret"
done
printf '%s\n' "$CLONETUBE_PROJECT_NAME" >"$CLONETUBE_STATE_DIR/compose-project"
export PATH=$work/bin:$PATH

cat >"$work/bin/uname" <<'SH'
#!/bin/sh
echo mock-microsoft-standard-WSL2
SH
cat >"$work/bin/docker" <<'SH'
#!/usr/bin/env bash
set -eu
case "$*" in
    'info --format {{.OperatingSystem}}') echo 'Docker Desktop' ;;
    'info'|'compose version') ;;
    *org.clonetube.installation-state*)
        if [[ ${BAD_RECEIPT:-} == yes ]]; then echo invalid
        else printf '%s' "$CLONETUBE_STATE_DIR" | sha256sum | cut -d ' ' -f1; fi ;;
    'volume inspect clonetube-desktop-test_postgres_data clonetube-desktop-test_minio_data') ;;
    'compose --project-name clonetube-desktop-test ps --all --quiet codec worker')
        if [[ ${REFRESH_BIND:-} == yes ]]; then echo existing-codec; fi ;;
    'compose --project-name clonetube-desktop-test up --build --no-deps --force-recreate -d codec worker')
        printf 'recreate-pair\n' >>"$DESKTOP_TEST_TRACE" ;;
    'compose --project-name clonetube-desktop-test '*)
        [[ $CLONETUBE_CODEC_STATE_DIR == /var/lib/youtube-clone-desktop-codec/* ]]
        printf '%s\n' "$4" >>"$DESKTOP_TEST_TRACE"
        [[ $4 != stop || ${FAIL_STOP:-} != yes ]] ;;
    *) exit 1 ;;
esac
SH
cat >"$work/bin/sudo" <<'SH'
#!/usr/bin/env bash
set -eu
[[ $1 == -- && $2 == bash && $3 == */infra/codec/desktop-scratch.sh && $5 =~ ^[a-f0-9]{64}$ ]]
# Up and down must both keep the installation lock through privileged operations.
if flock -n "$CLONETUBE_STATE_DIR/deploy.lock" true; then exit 1; fi
printf 'sudo %s\n' "$4" >>"$DESKTOP_TEST_TRACE"
if [[ ${FAIL_PREPARE:-} == yes ]]; then exit 1; fi
if [[ ${REFRESH_BIND:-} == yes ]]; then echo refreshed-desktop-scratch-bind; fi
exit 0
SH
chmod 0700 "$work/bin/"*

if BAD_RECEIPT=yes ./deploy.sh --desktop-scratch up 2>/dev/null; then exit 1; fi
[[ ! -e $DESKTOP_TEST_TRACE ]]
if FAIL_STOP=yes ./deploy.sh --desktop-scratch down; then exit 1; fi
diff -u <(printf 'stop\n') "$DESKTOP_TEST_TRACE"
: >"$DESKTOP_TEST_TRACE"
./deploy.sh --desktop-scratch up
./deploy.sh --desktop-scratch down
diff -u <(printf 'sudo up\nup\nstop\nrm\nsudo down\n') "$DESKTOP_TEST_TRACE"

# Geometry and alias selection run without real mounts or root access.
source infra/codec/loop-geometry.sh
mkdir -p "$work/sys/loop2/loop"
printf '4194304\n' >"$work/sys/loop2/size"
printf '0\n' >"$work/sys/loop2/loop/offset"
verify_loop_geometry /dev/loop2 "$work/sys"
printf '512\n' >"$work/sys/loop2/loop/offset"
if verify_loop_geometry /dev/loop2 "$work/sys"; then exit 1; fi
printf '0\n' >"$work/sys/loop2/loop/offset"
printf '4194303\n' >"$work/sys/loop2/size"
if verify_loop_geometry /dev/loop2 "$work/sys"; then exit 1; fi

scratch=/var/lib/youtube-clone-desktop-codec/example/scratch
hash=$(printf '%s' "$scratch" | sha256sum)
alias="/mnt/wsl/docker-desktop-bind-mounts/Ubuntu-24.04/${hash%% *}"
findmnt() {
    printf '%s %s\n' / "$scratch" "$scratch" "$alias" / "$alias" "$scratch" /unrelated
}
umount() {
    [[ $1 == -- && $2 == "$alias" ]]
    printf '%s\n' "$2" >>"$work/unmounted"
}
[[ $(refresh_desktop_scratch_bind "$scratch") == refreshed-desktop-scratch-bind ]]
diff -u <(printf '%s\n' "$alias") "$work/unmounted"

: >"$DESKTOP_TEST_TRACE"
if FAIL_PREPARE=yes ./deploy.sh --desktop-scratch up; then exit 1; fi
diff -u <(printf 'sudo up\n') "$DESKTOP_TEST_TRACE"

: >"$DESKTOP_TEST_TRACE"
REFRESH_BIND=yes ./deploy.sh --desktop-scratch up
diff -u <(printf 'sudo up\nrecreate-pair\nup\n') "$DESKTOP_TEST_TRACE"

if (( EUID != 0 )); then
    if bash infra/codec/desktop-scratch.sh up "$(printf '%064d' 0)" 2>/dev/null; then exit 1; fi
fi
