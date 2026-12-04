#!/bin/sh
set -eu
wget -qO - http://127.0.0.1:8080/ | grep -Fq 'CloneTube'
wget -qO - http://127.0.0.1:8080/docs | grep -Fq 'Swagger UI'
wget -qO - http://127.0.0.1:8080/docs/assets/swagger-ui-bundle.js >/dev/null
wget -qO - http://127.0.0.1:8080/openapi.json | grep -Eq '"version":[[:space:]]*"0\.3\.1"'
