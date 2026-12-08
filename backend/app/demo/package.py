"""Read and validate the approved local content pack before installation."""

from contextlib import contextmanager
from hashlib import file_digest, sha256
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
from struct import unpack
import stat
from typing import Annotated, BinaryIO, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.channels.images import IMAGE_LIMITS, normalized_jpeg
from app.commands.bootstrap import AUTHOR_SLOTS, DEMO_ROLES
from app.demo.catalog import Clip
from app.demo.manifest import DemoError
from app.media.source import MAX_SOURCE_BYTES

Key = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
Title = Annotated[str, Field(min_length=1, max_length=120)]
Description = Annotated[str, Field(min_length=1, max_length=2000)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Visibility = Literal["PUBLIC", "PRIVATE"]
THUMBNAIL_LIMIT = 512 * 1024
MANIFEST_LIMIT = 512 * 1024


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Asset(Record):
    kind: Literal["avatars", "banners", "thumbnails", "video", "evidence"]
    bytes: int = Field(gt=0, le=MAX_SOURCE_BYTES)
    sha256: Digest
    evidence: str | None
    original: str = Field(min_length=1)


class Channel(Record):
    key: Key
    slot: str
    name: str = Field(min_length=1, max_length=80)
    description: Description
    avatar: str
    banner: str


class Attribution(Record):
    author: Description
    url: str = Field(pattern=r"^https://")
    license: Description
    licenseUrl: str = Field(pattern=r"^https://")


class Edit(Record):
    startSeconds: float = Field(ge=0)
    video: Description
    audio: Description


class Media(Record):
    durationSeconds: float = Field(gt=0, le=600)
    audioCodec: Literal["aac"]
    width: int = Field(gt=0, le=3840)
    height: int = Field(gt=0, le=3840)
    videoCodec: Literal["h264"]
    sizeBytes: int = Field(gt=0, le=MAX_SOURCE_BYTES)


class Video(Record):
    key: Key
    channel: Key
    title: Title
    description: Description
    visibility: Visibility
    original: str
    thumbnail: str
    attribution: Attribution
    edit: Edit
    media: Media

    def clip(self, channel: Channel) -> Clip:
        source = self.attribution
        description = (
            f"{self.description}\n\n"
            f"{source.author} · {source.license}\n{source.url}\n{source.licenseUrl}\n"
            f"{self.edit.video}. {self.edit.audio}."
        )
        if len(description) > 5000:
            raise ValueError("Video description with attribution exceeds the video limit")
        return Clip(self.key, channel.slot, self.title, description, ("", "", ""), "", visibility=self.visibility)


class Comment(Record):
    key: Key
    video: Key
    author: Key
    text: str = Field(min_length=1, max_length=4000)
    root: Key | None = None
    target: Key | None = None


class Reaction(Record):
    video: Key
    author: Key
    kind: Literal["LIKE", "DISLIKE"]


class Subscription(Record):
    author: Key
    target: Key


class Playlist(Record):
    key: Key
    owner: Key
    title: Title
    description: Description
    visibility: Visibility
    items: list[Key] = Field(min_length=1)


class Grant(Record):
    video: Key
    viewer: Key


class Report(Record):
    video: Key
    author: Key
    resolve: bool
    text: Description


def unique(values) -> None:
    seen = set()
    for value in values:
        if value in seen:
            raise ValueError(f"Duplicate catalogue reference: {value}")
        seen.add(value)


class Catalogue(Record):
    version: Literal[1]
    catalog: Literal["clonetube-demo"]
    revision: str = Field(pattern=r"^[0-9]+\.[0-9]+$")
    channels: list[Channel] = Field(min_length=12, max_length=12)
    videos: list[Video] = Field(min_length=36, max_length=36)
    comments: list[Comment] = Field(max_length=150)
    reactions: list[Reaction]
    subscriptions: list[Subscription]
    playlists: list[Playlist] = Field(min_length=8, max_length=12)
    grants: list[Grant]
    reports: list[Report]
    files: dict[str, Asset]

    def check_references(self) -> None:
        unique(c.key for c in self.channels)
        unique(v.key for v in self.videos)
        unique(c.key for c in self.comments)
        unique(p.key for p in self.playlists)
        unique((r.video, r.author) for r in self.reactions)
        unique((s.author, s.target) for s in self.subscriptions)
        unique((g.video, g.viewer) for g in self.grants)
        unique(r.video for r in self.reports)
        if {c.slot for c in self.channels} != set((*DEMO_ROLES, *AUTHOR_SLOTS)):
            raise ValueError("Invalid bootstrap slots")
        channels = {c.key: c for c in self.channels}
        videos = {v.key: v for v in self.videos}
        if any(sum(v.channel == key for v in self.videos) != 3 for key in channels):
            raise ValueError("Each channel needs three videos")
        files = [(c.avatar, "avatars") for c in self.channels] + [(c.banner, "banners") for c in self.channels]
        files += [(v.original, "video") for v in self.videos] + [(v.thumbnail, "thumbnails") for v in self.videos]
        unique(path for path, _ in files)
        evidence = {path for path, entry in self.files.items() if entry.kind == "evidence"}
        if self.files.keys() != evidence.union(path for path, _ in files):
            raise ValueError("Unexpected package assets")
        for path, kind in files:
            asset = self.files[path]
            if asset.kind != kind or asset.evidence not in evidence:
                raise ValueError(f"Missing evidence for {path}")
        for video in self.videos:
            video.clip(channels[video.channel])
            if video.media.sizeBytes != self.files[video.original].bytes or min(video.media.width, video.media.height) > 2160:
                raise ValueError(f"Invalid MP4 limits for {video.key}")

        grants = {(g.video, g.viewer) for g in self.grants}
        for key, viewer in grants:
            video = videos[key]
            if video.visibility != "PRIVATE" or viewer not in channels or viewer == video.channel:
                raise ValueError(f"Invalid grant for {key}")

        def require_viewer(key: str, viewer: str) -> Video:
            video = videos[key]
            if viewer not in channels or (
                video.visibility == "PRIVATE" and viewer != video.channel and (key, viewer) not in grants
            ):
                raise ValueError(f"Invalid viewer for {key}")
            return video

        seen: dict[str, Comment] = {}
        roots = 0
        for comment in self.comments:
            require_viewer(comment.video, comment.author)
            if comment.root is None and comment.target is None:
                roots += 1
            elif (
                comment.root not in seen or comment.target not in seen
                or seen[comment.root].root is not None
                or seen[comment.root].video != comment.video
                or (seen[comment.target].root or comment.target) != comment.root
            ):
                raise ValueError(f"Invalid reply {comment.key}")
            seen[comment.key] = comment
        if not (80 <= roots <= 120 and 20 <= len(seen) - roots <= 30):
            raise ValueError("Invalid comment or reply count")
        for reaction in self.reactions:
            require_viewer(reaction.video, reaction.author)
        for sub in self.subscriptions:
            if sub.author not in channels or sub.target not in channels or sub.author == sub.target:
                raise ValueError("Invalid subscription")
        for playlist in self.playlists:
            unique(playlist.items)
            for key in playlist.items:
                video = require_viewer(key, playlist.owner)
                if playlist.visibility == "PUBLIC" and video.visibility != "PUBLIC":
                    raise ValueError(f"Private video in public playlist {playlist.key}")
        for report in self.reports:
            video = require_viewer(report.video, report.author)
            if video.visibility != "PUBLIC" or video.channel == report.author:
                raise ValueError(f"Invalid report for {report.video}")

    def social_keys(self) -> set[str]:
        return {
            *(f"playlist:{row.key}" for row in self.playlists),
            *(f"comment:{row.key}" for row in self.comments),
            *(f"report:{row.video}" for row in self.reports),
        }


@contextmanager
def open_asset(root: Path, name: str):
    relative = PurePosixPath(name)
    if relative.is_absolute() or str(relative) != name or any(part in (".", "..") for part in relative.parts) or not relative.parts:
        raise ValueError("Invalid package path")
    directory_flags = os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(root, directory_flags)
    try:
        for part in relative.parts[:-1]:
            child = os.open(part, directory_flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Package path must be a regular file")
            yield stream
    finally:
        os.close(descriptor)


def check_mp4(stream: BinaryIO, length: int) -> None:
    position = 0
    types: set[bytes] = set()
    # Scan only the outer ISO BMFF boxes. The codec validates actual streams.
    for _ in range(1024):
        if position == length:
            break
        header = stream.read(8)
        if len(header) != 8:
            raise ValueError("Truncated MP4 header")
        size, kind = unpack(">I4s", header)
        header_size = 8
        if size == 1:
            extended = stream.read(8)
            if len(extended) != 8:
                raise ValueError("Truncated MP4 extended size")
            size = unpack(">Q", extended)[0]
            header_size = 16
        elif size == 0:
            size = length - position
        if size < header_size or position + size > length:
            raise ValueError("Invalid MP4 box size")
        if position == 0 and kind != b"ftyp":
            raise ValueError("Invalid MP4 file type")
        types.add(kind)
        position += size
        stream.seek(position)
    if position != length or not {b"ftyp", b"moov", b"mdat"} <= types:
        raise ValueError("Incomplete MP4 container")
    stream.seek(0)


def verify_jpeg(data: bytes, kind: str) -> None:
    from PIL import Image

    if kind == "thumbnails":
        with Image.open(BytesIO(data), formats=("JPEG",)) as image:
            if max(image.size) > 640 or getattr(image, "n_frames", 1) != 1:
                raise ValueError("Invalid thumbnail dimensions")
            image.verify()
        with Image.open(BytesIO(data), formats=("JPEG",)) as image:
            image.load()
    else:
        with normalized_jpeg(BytesIO(data), "JPEG"):
            pass


class Package:
    def __init__(self, root: Path):
        self.root = root
        self.images: dict[str, bytes] = {}
        try:
            self._read()
        except (OSError, ValueError, KeyError) as error:
            raise DemoError(f"Демопакет не прошёл проверку: {error}") from None
        except Exception as error:
            raise DemoError("Демопакет содержит повреждённое изображение.") from error

    def _read(self) -> None:
        with open_asset(self.root, "manifest.json") as stream:
            wire = stream.read(MANIFEST_LIMIT + 1)
        if len(wire) > MANIFEST_LIMIT:
            raise ValueError("Manifest exceeds the size limit")
        self.digest = sha256(wire).hexdigest()
        self.catalogue = Catalogue.model_validate_json(wire)
        self.catalogue.check_references()
        listing = f"{self.digest}  manifest.json\n" + "".join(
            f"{asset.sha256}  {name}\n" for name, asset in sorted(self.catalogue.files.items())
        )
        with open_asset(self.root, "SHA256SUMS") as stream:
            if stream.read(len(listing) + 1) != listing.encode():
                raise ValueError("SHA256SUMS does not match the manifest")
        limits = {"avatars": IMAGE_LIMITS["avatar"], "banners": IMAGE_LIMITS["banner"],
                  "thumbnails": THUMBNAIL_LIMIT, "evidence": MANIFEST_LIMIT}
        for name, asset in self.catalogue.files.items():
            with open_asset(self.root, name) as stream:
                if os.fstat(stream.fileno()).st_size != asset.bytes:
                    raise ValueError(f"Incorrect file length: {name}")
                if asset.kind == "video":
                    try:
                        check_mp4(stream, asset.bytes)
                    except ValueError as error:
                        raise ValueError(f"{name}: {error}") from None
                    digest = file_digest(stream, "sha256").hexdigest()
                else:
                    limit = limits[asset.kind]
                    data = stream.read(limit + 1)
                    if len(data) != asset.bytes or len(data) > limit:
                        raise ValueError(f"Invalid file size: {name}")
                    digest = sha256(data).hexdigest()
                    if asset.kind != "evidence":
                        verify_jpeg(data, asset.kind)
                        self.images[name] = data
                if digest != asset.sha256:
                    raise ValueError(f"Incorrect SHA-256: {name}")
