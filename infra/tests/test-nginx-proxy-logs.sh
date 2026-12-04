#!/bin/sh
# Checks the shipped configuration in a disposable container with no network.
set -eu

cd "$(dirname "$0")/../.."
image=${1:-clonetube/frontend:foundation}
marker="clonetube-test-$(openssl rand -hex 12)"
container=$(docker run --detach --network none --read-only --tmpfs /tmp \
    --cap-drop ALL --security-opt no-new-privileges \
    --mount "type=bind,source=$PWD/infra/nginx/nginx.conf,target=/etc/nginx/nginx.conf,readonly" \
    --entrypoint nginx "$image" -g 'daemon off;')
trap 'docker rm -f "$container" >/dev/null' EXIT

status() {
    docker exec "$container" wget -SO /dev/null -T 5 \
        --header="Cookie: yc_session=$marker" \
        --header="Authorization: Bearer $marker" "$1" 2>&1 |
        awk '$1 ~ /^HTTP\/[0-9.]+$/ && $2 ~ /^[0-9][0-9][0-9]$/ {print $2}'
}

for attempt in 1 2 3 4 5; do
    status_code=$(status "http://127.0.0.1:8080/$marker")
    [ "$status_code" = 200 ] && break
    sleep 1
done
[ "$status_code" = 200 ]
[ "$(status "http://127.0.0.1:8080/api/v1/channels/$marker/avatar?probe=$marker")" = 502 ]

logs=$(docker logs "$container" 2>&1)
case "$logs" in
    *"$marker"*) echo 'HTTP diagnostic log contained a synthetic marker' >&2; exit 1 ;;
esac
printf '%s\n' "$logs" | grep -Eq '"GET /" 200 [0-9]+ request_id=[0-9a-f]{32} upstream_status=-$'
printf '%s\n' "$logs" | grep -Eq '"GET /api/v1/channels/\{username\}/avatar" 502 [0-9]+ request_id=[0-9a-f]{32} upstream_status=502$'
echo 'Nginx logged route, status, and request ID without the synthetic marker'
