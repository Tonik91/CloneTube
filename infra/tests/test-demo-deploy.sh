#!/usr/bin/env bash
set -euo pipefail
umask 077

cd -- "$(dirname -- "$0")/../.."
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
mkdir "$fixture/bin" "$fixture/volumes"
export CLONETUBE_TEMPORARY=1
export DEMO_TEST_FIXTURE=$fixture
export PATH="$fixture/bin:$PATH"

cat >"$fixture/bin/docker" <<'DOCKER'
#!/bin/bash
set -euo pipefail
case "$1" in
    info) printf 'Ubuntu\n' ;;
    volume)
        case "$2" in
            ls) find "$DEMO_TEST_FIXTURE/volumes" -mindepth 1 -maxdepth 1 -printf '%f\n' ;;
            create) printf '%s\n' "${4#*=}" >"$DEMO_TEST_FIXTURE/volumes/$5" ;;
            inspect) cat "$DEMO_TEST_FIXTURE/volumes/$5" ;;
            *) exit 1 ;;
        esac
        ;;
    compose)
        if [[ $2 == version ]]; then exit 0; fi
        [[ $2 == --project-name && $3 == "$CLONETUBE_PROJECT_NAME" ]]
        case "$4" in
            config) [[ $5 == --quiet ]] ;;
            up)
                if [[ ${*: -1} == migrate ]]; then
                    printf 'migrate\n'
                else
                    [[ $* == *' --wait --wait-timeout 180' ]]
                    printf 'ready\n'
                fi >>"$DEMO_TEST_FIXTURE/trace"
                ;;
            wait) [[ $5 == migrate ]] ;;
            run)
                credentials="$CLONETUBE_STATE_DIR/credentials"
                seed="$credentials/seed.json"
                if [[ ${*: -1} == --extend-demo ]]; then
                    [[ $5 == --rm && $6 == --no-deps && $7 == -T && $8 == --user && ${10} == --volume ]]
                    [[ ${11} == "$credentials:/run/clonetube-credentials" ]]
                    [[ ${*:12} == 'api python -m app.commands.bootstrap /run/clonetube-credentials/seed.json --profile demo --extend-demo' ]]
                    [[ $CLONETUBE_PROFILE == demo && ${9%:*} == "$(stat -c '%u' "$seed")" ]]
                    [[ $(stat -c '%a' "$seed") == 600 && $(stat -c '%a' "$credentials") == 700 ]]
                    cmp -s /dev/null -
                    if flock -xn "$CLONETUBE_STATE_DIR/deploy.lock" true; then
                        printf 'Deployment lock missing during credential extension\n' >&2
                        exit 1
                    fi
                    printf 'extend\n' >>"$DEMO_TEST_FIXTURE/trace"
                    if [[ ${DEMO_TEST_FAIL_EXTEND:-} == 1 ]]; then exit 1; fi
                    # Model an atomic change by the CLI without emitting credentials.
                    if [[ $(wc -l <"$seed") == 1 ]]; then
                        temporary=$(mktemp "$credentials/.test.XXXXXXXX")
                        cat "$seed" >"$temporary"
                        printf '\n' >>"$temporary"
                        mv -T -- "$temporary" "$seed"
                    fi
                    exit 0
                fi
                cmp -s - "$seed"
                if [[ $* == *'app.commands.bootstrap'* ]]; then
                    [[ ${*: -3} == "- --profile $CLONETUBE_PROFILE" ]]
                    if [[ $CLONETUBE_PROFILE == demo ]]; then
                        [[ $(wc -l <"$seed") == 2 ]]
                    fi
                    printf 'bootstrap\n' >>"$DEMO_TEST_FIXTURE/trace"
                else
                    [[ $5 == --rm && $6 == --no-deps && $7 == -T && $8 == --user && ${10} == --volume ]]
                    [[ ${11} == "$CLONETUBE_STATE_DIR/credentials/demo:/run/clonetube-demo" ]]
                    [[ ${*:12} == 'api python -m app.commands.demo --profile demo --state-dir /run/clonetube-demo -' ]]
                    [[ $CLONETUBE_PROFILE == demo ]]
                    [[ $(stat -c '%u:%g %a' "$CLONETUBE_STATE_DIR/credentials/demo") == "$9 700" ]]
                    if flock -xn "$CLONETUBE_STATE_DIR/deploy.lock" true; then
                        printf 'Deployment lock missing during demo preparation\n' >&2
                        exit 1
                    fi
                    printf 'demo\n' >>"$DEMO_TEST_FIXTURE/trace"
                    if [[ ${DEMO_TEST_FAIL:-} == 1 ]]; then exit 1; fi
                    if [[ ${DEMO_TEST_DELETED:-} == 1 ]]; then
                        printf 'Демо ранее установлено. Проверено READY: 9/10. Пользовательские изменения сохранены.\n'
                    else
                        printf 'Демо готово: 10/10 роликов READY, социальные данные сохранены.\n'
                    fi
                fi
                ;;
            port) printf '127.0.0.1:8080\n' ;;
            *) exit 1 ;;
        esac
        ;;
    *) exit 1 ;;
esac
DOCKER
cat >"$fixture/bin/bash" <<'BASH'
#!/bin/sh
case "$1" in
    */infra/codec/prepare-scratch.sh) exit 0 ;;
esac
exec /bin/bash "$@"
BASH
cat >"$fixture/bin/sudo" <<'SUDO'
#!/bin/sh
test "$1" = -- && shift
test "$1" = bash && shift
case "$1" in
    */infra/codec/prepare-scratch.sh) exit 0 ;;
esac
exit 1
SUDO
chmod +x "$fixture/bin/"*

export CLONETUBE_PROJECT_NAME=clonetube-demo-fixture
export CLONETUBE_STATE_DIR="$fixture/demo"
unset CLONETUBE_PROFILE CLONETUBE_ORIGIN CLONETUBE_DEMO_LAN_IP
if DEMO_TEST_FAIL_EXTEND=1 bash -x ./deploy.sh >"$fixture/failed-extension" 2>&1; then
    printf 'Deployment continued after the demo credential extension failed\n' >&2
    exit 1
fi
grep -Fq 'Cannot prepare demo account credentials' "$fixture/failed-extension"
python3 - "$CLONETUBE_STATE_DIR" "$fixture/failed-extension" <<'PY'
import json
import sys
from pathlib import Path

state = Path(sys.argv[1])
logs = Path(sys.argv[2]).read_bytes()
seed = json.loads((state / "credentials/seed.json").read_bytes())
values = [account["password"].encode() for account in seed["accounts"]]
values.extend(path.read_bytes().strip() for path in (state / "secrets").iterdir())
if not values or any(not value or value in logs for value in values):
    raise SystemExit("Synthetic deployment credentials appeared in the trace")
PY
printf 'migrate\nextend\n' | cmp -s - "$fixture/trace"
original_seed_hash=$(sha256sum <"$CLONETUBE_STATE_DIR/credentials/seed.json")
: >"$fixture/trace"
if DEMO_TEST_FAIL=1 ./deploy.sh >"$fixture/failed" 2>&1; then
    printf 'Deployment reported success before demo readiness\n' >&2
    exit 1
fi
grep -Fq 'Demo content is not ready' "$fixture/failed"
if grep -Fq 'demo content is ready' "$fixture/failed"; then exit 1; fi
test "$original_seed_hash" = "$(head -n 1 "$CLONETUBE_STATE_DIR/credentials/seed.json" | sha256sum)"
seed_hash=$(sha256sum <"$CLONETUBE_STATE_DIR/credentials/seed.json")
./deploy.sh >"$fixture/retry" 2>&1
grep -Fxq 'Демо готово: 10/10 роликов READY, социальные данные сохранены.' "$fixture/retry"
DEMO_TEST_DELETED=1 ./deploy.sh >"$fixture/deleted" 2>&1
grep -Fxq 'Демо ранее установлено. Проверено READY: 9/10. Пользовательские изменения сохранены.' "$fixture/deleted"
if grep -Fq 'demo content is ready' "$fixture/deleted"; then
    printf 'Deployment reported full readiness after a demo video was deleted\n' >&2
    exit 1
fi
test "$seed_hash" = "$(sha256sum <"$CLONETUBE_STATE_DIR/credentials/seed.json")"
for _ in 1 2 3; do printf 'migrate\nextend\nbootstrap\nready\ndemo\n'; done | cmp -s - "$fixture/trace"

export CLONETUBE_PROJECT_NAME=clonetube-production-fixture
export CLONETUBE_STATE_DIR="$fixture/production"
export CLONETUBE_PROFILE=production
export CLONETUBE_ORIGIN=https://clonetube.invalid
: >"$fixture/trace"
./deploy.sh >"$fixture/production.log" 2>&1
grep -Fxq 'CloneTube: https://clonetube.invalid' "$fixture/production.log"
test ! -e "$CLONETUBE_STATE_DIR/credentials/demo"
printf 'migrate\nbootstrap\nready\n' | cmp -s - "$fixture/trace"
if CLONETUBE_DEMO_LAN_IP=192.168.1.20 ./deploy.sh >"$fixture/lan.log" 2>&1; then exit 1; fi
grep -Fxq 'Demo LAN publishing is unavailable in production' "$fixture/lan.log"
printf 'Проверены порядок запуска, расширение учётных данных, повтор после ошибки и разделение профилей.\n'
