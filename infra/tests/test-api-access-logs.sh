#!/bin/sh
# Run with the environment of the dedicated verification deployment.
set -eu

cd "$(dirname "$0")/../.."
origin=${CLONETUBE_ORIGIN:-http://localhost:${CLONETUBE_PORT:-8080}}
marker="clonetube-test-$(openssl rand -hex 12)"
curl -fsS -o /dev/null "$origin/api/v1/auth/csrf?probe=$marker"
for path in "videos/$marker/reports" "moderation/reports/$marker" \
    "moderation/videos/$marker" "admin/users/$marker/role"; do
    curl -sS -o /dev/null "$origin/api/v1/$path"
done
logs=$(./deploy.sh --compose logs --since 1m api nginx 2>&1)
case "$logs" in
    *"$marker"*) echo 'API query string or a protected identifier appeared in access logs' >&2; exit 1 ;;
esac
for route in '/videos/{video_id}/reports' '/moderation/reports/{report_id}' \
    '/moderation/videos/{video_id}' '/admin/users/{username}/role'; do
    printf '%s\n' "$logs" | grep -Fq "GET /api/v1$route\""
done
echo 'API query strings and protected identifiers were omitted from access logs'
