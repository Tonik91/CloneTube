#!/bin/sh
# Run with the environment of a dedicated foundation deployment.
set -eu

cd "$(dirname "$0")/../.."
./deploy.sh --compose run --rm --no-deps -T minio-init
./deploy.sh --compose run --rm --no-deps -T minio-init
