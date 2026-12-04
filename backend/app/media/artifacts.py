"""Validate the codec artifact set before allowing it to leave scratch."""

import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import BinaryIO, Iterator

from app.media.queue import Variant


MAX_ARTIFACT_BYTES = 1536 * 1024 * 1024
MAX_PLAYLIST_BYTES = 32 * 1024
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
STREAM_LINE = re.compile(r"#EXT-X-STREAM-INF:BANDWIDTH=([1-9][0-9]{0,9}),RESOLUTION=([1-9][0-9]{0,3})x([1-9][0-9]{0,3})")
DURATION_LINE = re.compile(r"#EXTINF:([0-9]{1,2}(?:\.[0-9]{1,9})?),")


class InvalidArtifacts(ValueError):
    pass


class ArtifactLimitExceeded(InvalidArtifacts):
    pass


@dataclass(frozen=True)
class Artifact:
    name: str
    size: int
    content_type: str


@dataclass(frozen=True)
class ArtifactSet:
    duration_ms: int
    variants: tuple[Variant, ...]
    files: tuple[Artifact, ...]


@contextmanager
def artifact_directory(path: Path) -> Iterator[int]:
    fd = os.open(path, DIRECTORY_FLAGS)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def read_artifact(root: int, name: str) -> Iterator[tuple[BinaryIO, os.stat_result]]:
    parts = name.split("/")
    if len(parts) > 2 or any(part in ("", ".", "..") for part in parts):
        raise InvalidArtifacts("Unexpected artifact path")
    directory = os.dup(root) if len(parts) == 1 else os.open(parts[0], DIRECTORY_FLAGS, dir_fd=root)
    try:
        fd = os.open(parts[-1], FILE_FLAGS, dir_fd=directory)
        with os.fdopen(fd, "rb") as content:
            info = os.fstat(content.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise InvalidArtifacts("Expected an ordinary artifact owned by the codec")
            yield content, info
    finally:
        os.close(directory)


def _lines(root: int, name: str) -> list[str]:
    with read_artifact(root, name) as (content, info):
        if not 0 < info.st_size <= MAX_PLAYLIST_BYTES:
            raise InvalidArtifacts("Invalid manifest size")
        data = content.read(MAX_PLAYLIST_BYTES + 1)
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError as error:
        raise InvalidArtifacts("Invalid manifest encoding") from error
    if not text.endswith("\n") or any(not line or line.strip() != line for line in text.split("\n")[:-1]):
        raise InvalidArtifacts("Invalid manifest lines")
    return text[:-1].split("\n")


def _describe(root: int, path: str, content_type: str) -> Artifact:
    with read_artifact(root, path) as (file, info):
        if info.st_size <= 0:
            raise InvalidArtifacts("Empty codec output")
        if path == "thumbnail.jpg":
            start = file.read(3)
            file.seek(-2, os.SEEK_END)
            if start != b"\xff\xd8\xff" or file.read(2) != b"\xff\xd9":
                raise InvalidArtifacts("Invalid thumbnail envelope")
        elif path.endswith(".ts") and (info.st_size % 188 or file.read(1) != b"\x47"):
            raise InvalidArtifacts("Invalid MPEG-TS envelope")
        return Artifact(path, info.st_size, content_type)


def _variant(root: int, label: str) -> tuple[tuple[Fraction, ...], list[Artifact], int]:
    name = f"{label}/index.m3u8"
    lines = _lines(root, name)
    if (
        lines[:2] != ["#EXTM3U", "#EXT-X-VERSION:6"]
        or len(lines) < 8 or lines[3:5] != ["#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-INDEPENDENT-SEGMENTS"]
        or not re.fullmatch(r"#EXT-X-TARGETDURATION:[1-6]", lines[2])
        or lines[-1] != "#EXT-X-ENDLIST" or len(lines[5:-1]) % 2
    ):
        raise InvalidArtifacts("Invalid variant manifest")
    target = int(lines[2].rsplit(":", 1)[1])
    durations = []
    files = [_describe(root, name, "application/vnd.apple.mpegurl")]
    bandwidth_bps = 0
    for index, position in enumerate(range(5, len(lines) - 1, 2)):
        duration_match = DURATION_LINE.fullmatch(lines[position])
        if not duration_match or lines[position + 1] != f"{index}.ts":
            raise InvalidArtifacts("Invalid segment reference")
        duration = Fraction(duration_match[1])
        if not 0 < duration <= 6 or duration >= Fraction(target) + Fraction(1, 2):
            raise InvalidArtifacts("Invalid segment duration")
        if position < len(lines) - 3 and duration != 6:
            raise InvalidArtifacts("Unexpected non-final segment duration")
        durations.append(duration)
        segment = _describe(root, f"{label}/{index}.ts", "video/mp2t")
        files.append(segment)
        measured = Fraction(segment.size * 8, 1) / duration
        bandwidth_bps = max(bandwidth_bps, -(-measured.numerator // measured.denominator))
    if not durations or len(durations) > 100 or sum(durations) > 600:
        raise InvalidArtifacts("Unexpected variant runtime")
    folder = os.open(label, DIRECTORY_FLAGS, dir_fd=root)
    try:
        if set(os.listdir(folder)) != {item.name.split("/", 1)[1] for item in files}:
            raise InvalidArtifacts("Unexpected variant files")
    finally:
        os.close(folder)
    return tuple(durations), files, bandwidth_bps


def inspect_artifacts(root: int) -> ArtifactSet:
    master = _lines(root, "master.m3u8")
    if (
        master[:3] != ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-INDEPENDENT-SEGMENTS"]
        or len(master) not in (5, 7, 9)
    ):
        raise InvalidArtifacts("Invalid master manifest")
    metadata = _lines(root, ".duration")
    if len(metadata) != 1 or not re.fullmatch(r"[1-9][0-9]{0,5}", metadata[0]):
        raise InvalidArtifacts("Missing measured runtime")
    duration_ms = int(metadata[0])
    if not 0 < duration_ms <= 600_000:
        raise ArtifactLimitExceeded("Excessive runtime")

    files = [
        _describe(root, "master.m3u8", "application/vnd.apple.mpegurl"),
        _describe(root, "thumbnail.jpg", "image/jpeg"),
    ]
    variants = []
    labels = set()
    boundaries = None
    previous_width, previous_height = 0, 0
    for index in range(3, len(master), 2):
        description = STREAM_LINE.fullmatch(master[index])
        if description is None:
            raise InvalidArtifacts("Invalid variant description")
        bandwidth, width, height = map(int, description.groups())
        label = f"{width}x{height}"
        if (
            master[index + 1] != f"{label}/index.m3u8" or label in labels
            or width % 2 or height % 2 or max(width, height) > 1920 or min(width, height) > 1080
            or width < previous_width or height < previous_height
        ):
            raise InvalidArtifacts("Invalid variant dimensions")
        labels.add(label)
        previous_width, previous_height = width, height
        durations, assets, measured_bandwidth = _variant(root, label)
        if measured_bandwidth != bandwidth:
            raise InvalidArtifacts("Variant bandwidth does not match segments")
        if boundaries is not None and durations != boundaries:
            raise InvalidArtifacts("Variant boundaries differ")
        boundaries = durations
        variants.append(Variant(label, width, height, bandwidth, len(durations)))
        files.extend(assets)
    if set(os.listdir(root)) != {"master.m3u8", "thumbnail.jpg", ".duration", *labels}:
        raise InvalidArtifacts("Unexpected output files")
    # MPEG-TS timestamps are compared to EXTINF by the isolated checker.
    if abs(Fraction(duration_ms, 1000) - sum(boundaries)) > Fraction(1, 500):
        raise InvalidArtifacts("Published runtime does not match the manifests")
    if sum(file.size for file in files) > MAX_ARTIFACT_BYTES:
        raise ArtifactLimitExceeded("Output exceeds the artifact limit")
    return ArtifactSet(duration_ms, tuple(variants), tuple(files))
