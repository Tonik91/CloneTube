"""Package the existing no-build preview deployment for a published amd64 release."""

import json
import os
from pathlib import Path
import re
import shutil
import sys


RUNTIME_FILES = (
    "deploy.sh",
    "compose.yaml",
    "infra/postgres/init.sh",
    "infra/minio/init.sh",
    "infra/minio/api-policy.json",
    "infra/minio/worker-policy.json",
    "infra/codec/prepare-scratch.sh",
    "infra/codec/desktop-scratch.sh",
    "infra/codec/loop-geometry.sh",
    "infra/tests/loop-scratch.sh",
)
SERVICES = {
    "backend": ("api", "worker", "migrate"),
    "frontend": ("nginx",),
    "codec": ("codec",),
    "minio": ("minio",),
    "mc": ("minio-init",),
}
DIGEST = r"sha256:[0-9a-f]{64}"


def package(destination):
    metadata = json.loads(os.environ["BUILD_METADATA"])
    if (metadata.keys() - {"buildx.build.warnings"}) != SERVICES.keys():
        raise ValueError("Build metadata must contain exactly the five release targets")
    images = {}
    prefix = os.environ["IMAGE_PREFIX"]
    template = Path("compose.preview.yaml").read_text()
    for target, services in SERVICES.items():
        digest = metadata[target]["containerimage.digest"]
        if not re.fullmatch(DIGEST, digest):
            raise ValueError(f"Invalid digest for {target}")
        images[target] = f"{prefix}-{target}@{digest}"
        for service in services:
            original = f"  {service}: *prebuilt-service\n"
            if template.count(original) != 1:
                raise ValueError(f"Unexpected preview service definition: {service}")
            template = template.replace(
                original,
                f"  {service}:\n    <<: *prebuilt-service\n    image: {json.dumps(images[target])}\n",
            )

    compose = Path("compose.yaml").read_text()
    postgres = re.findall(rf"^x-postgres-image: &postgres-image (postgres:[^\s@]+@{DIGEST})$", compose, re.M)
    if len(postgres) != 1:
        raise ValueError("A pinned upstream PostgreSQL image is required")
    images["postgres"] = postgres[0]
    release = {
        "platform": "linux/amd64",
        "version": os.environ["RELEASE_TAG"],
        "revision": os.environ["RELEASE_REVISION"],
        "sources": {"url": os.environ["SOURCE_URL"], "sha256": os.environ["SOURCE_SHA256"]},
        "images": images,
    }

    destination.mkdir()
    for name in RUNTIME_FILES:
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(name, path)
    (destination / "compose.preview.yaml").write_text(template)
    (destination / "images.lock").write_text("".join(f"{image}\n" for image in images.values()))
    (destination / "release.json").write_text(json.dumps(release, indent=2) + "\n")


if __name__ == "__main__":
    package(Path(sys.argv[1]))
