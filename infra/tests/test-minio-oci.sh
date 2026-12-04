#!/bin/sh
set -eu
unset SOURCE_DATE_EPOCH

cd "$(dirname "$0")/../.."
work_dir=$(mktemp -d)
run_id=${work_dir##*/}
cleanup() {
    docker image rm "clonetube/minio-ce:repro-$run_id-1" "clonetube/minio-ce:repro-$run_id-2" >/dev/null 2>&1 || true
    rmdir -- "$work_dir"
}
trap cleanup EXIT

build_manifest() {
    number=$1
    image="clonetube/minio-ce:repro-$run_id-$number"
    docker build --platform linux/amd64 --target server --no-cache --provenance=false \
        --build-arg "BUILDKIT_CACHE_MOUNT_NS=$run_id-$number" \
        --file infra/minio/Dockerfile --tag "$image" . >&2
    docker image inspect "$image" --format '{{.Descriptor.MediaType}} {{.Descriptor.Digest}}'
}

first=$(build_manifest 1)
second=$(build_manifest 2)
printf 'First manifest   %s\nSecond manifest  %s\n' "$first" "$second"
test "$first" = "$second"
case "$first" in
    "application/vnd.oci.image.manifest.v1+json sha256:"*) ;;
    *) echo 'Expected an OCI image manifest' >&2; exit 1 ;;
esac
