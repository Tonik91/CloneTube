#!/bin/sh
set +x
set -eu

fail() {
    echo "MinIO initialization failed at $1" >&2
    exit 1
}

export MC_HOST_setup MC_CONFIG_DIR=/tmp/mc
access_key=$(cat /run/secrets/minio_root_user)
secret_key=$(cat /run/secrets/minio_root_password)
MC_HOST_setup="http://$access_key:$secret_key@minio:9000"
unset access_key secret_key

mc mb --ignore-existing setup/clonetube >/dev/null 2>&1 || fail 'create-bucket'
mc anonymous set none setup/clonetube >/dev/null 2>&1 || fail 'disable-anonymous-access'

create_service_user() {
    user=$1
    policy=$2
    secret_file=$3
    mc admin policy create setup "$policy" "/etc/clonetube/$policy.json" >/dev/null 2>&1 || fail "$user-create-policy"
    { printf '%s\n' "$user"; cat "$secret_file"; } |
        mc admin user add setup >/dev/null 2>&1 || fail "$user-create-user"
    mc admin policy attach setup "$policy" --user "$user" >/dev/null 2>&1 || fail "$user-attach-policy"
}

create_service_user clonetube-api api-policy /run/secrets/s3_api_secret
create_service_user clonetube-worker worker-policy /run/secrets/s3_worker_secret
