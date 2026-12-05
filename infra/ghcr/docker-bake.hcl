variable "IMAGE_PREFIX" {
  default = "ghcr.io/tonik91/clonetube"
}

variable "RELEASE_TAG" {
  default = "local-plan"
}

variable "RELEASE_REVISION" {
  default = "local-plan"
}

variable "SOURCE_URL" {
  default = "https://github.com/Tonik91/CloneTube"
}

group "default" {
  targets = ["backend", "frontend", "codec", "minio", "mc"]
}

target "release" {
  context = "."
  platforms = ["linux/amd64"]
  labels = {
    "org.opencontainers.image.source" = "https://github.com/Tonik91/CloneTube"
    "org.opencontainers.image.revision" = RELEASE_REVISION
    "org.opencontainers.image.version" = RELEASE_TAG
    "org.opencontainers.image.documentation" = SOURCE_URL
  }
  attest = ["type=provenance,mode=min", "type=sbom,generator=docker/buildkit-syft-scanner@sha256:a190379321cf51fba8c284a1834555b55e7bf58d577d574db23370461defc430"]
}

target "images" {
  inherits = ["release"]
  matrix = {
    image = [
      { name = "backend", dockerfile = "infra/backend/Dockerfile", stage = null },
      { name = "frontend", dockerfile = "infra/nginx/Dockerfile", stage = null },
      { name = "codec", dockerfile = "infra/codec/Dockerfile", stage = null },
      { name = "minio", dockerfile = "infra/minio/Dockerfile", stage = "server" },
      { name = "mc", dockerfile = "infra/minio/Dockerfile", stage = "client" }
    ]
  }
  name = image.name
  dockerfile = image.dockerfile
  target = image.stage
  tags = ["${IMAGE_PREFIX}-${image.name}:${RELEASE_TAG}", "${IMAGE_PREFIX}-${image.name}:sha-${RELEASE_REVISION}"]
  cache-from = ["type=registry,ref=${IMAGE_PREFIX}-${image.name}:buildcache"]
  cache-to = ["type=registry,ref=${IMAGE_PREFIX}-${image.name}:buildcache,mode=min"]
}
