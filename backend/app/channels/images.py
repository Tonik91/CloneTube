"""Decode bounded raster uploads and publish an immutable channel JPEG."""

from io import BytesIO, SEEK_END
from struct import error as BinaryFormatError
from threading import Lock
from typing import Protocol
from uuid import UUID, uuid4

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.engine import Engine, RowMapping
from sqlalchemy.exc import DBAPIError

from app.channels import repository
from app.channels.image_repository import ImageKind, ImageSlot, publish_slot


MAX_AXIS = 4096
MAX_PIXELS = MAX_AXIS**2
IMAGE_LIMITS = {"avatar": 2_000_000, "banner": 8_000_000}
FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG"}
PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
decode_slot = Lock()


class ImageStorage(Protocol):
    def upload(self, key: str, source: BytesIO, content_type: str) -> None: ...


class InvalidImage(Exception):
    pass


class ImageConflict(Exception):
    pass


def image_key(channel_id: UUID, kind: ImageKind, token: UUID) -> str:
    return f"channels/{channel_id}/{kind}/{token}.jpg"


def normalized_jpeg(source: BytesIO, expected: str) -> BytesIO:
    try:
        if expected == "PNG":
            # Pillow's verify stops at IEND without checking its CRC.
            source.seek(-len(PNG_END), SEEK_END)
            if source.read(len(PNG_END)) != PNG_END:
                raise InvalidImage
            source.seek(0)
        with Image.open(source, formats=(expected,)) as image:
            width, height = image.size
            if (
                image.format != expected
                or getattr(image, "n_frames", 1) != 1
                or image.get_format_mimetype() == "image/apng"
                or not (1 <= width <= MAX_AXIS and 1 <= height <= MAX_AXIS)
                or width * height > MAX_PIXELS
            ):
                raise InvalidImage
            image.verify()

        source.seek(0)
        with Image.open(source, formats=(expected,)) as image:
            image.load()
            if expected == "JPEG":
                # Apply orientation before discarding metadata.
                ImageOps.exif_transpose(image, in_place=True)
            with image.convert("RGB") as rgb:
                rgb.info.clear()
                result = BytesIO()
                rgb.save(result, format="JPEG", quality=85)
                result.seek(0)
                return result
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError,
            EOFError, SyntaxError, BinaryFormatError) as error:
        raise InvalidImage from error


def replace_image(
    engine: Engine, storage: ImageStorage, owner_id: UUID, username: str,
    kind: ImageKind, slot: ImageSlot, source: BytesIO, expected: str,
) -> RowMapping:
    token = uuid4()
    with decode_slot:
        jpeg = normalized_jpeg(source, expected)
    with jpeg:
        storage.upload(image_key(slot.channel_id, kind, token), jpeg, "image/jpeg")

    try:
        with engine.begin() as connection:
            if not publish_slot(connection, owner_id, kind, slot, token):
                raise ImageConflict
            return repository.get_channel(connection, username, owner_id)
    except DBAPIError:
        # A broken connection during commit may conceal a successful publication.
        with engine.connect() as connection:
            profile = repository.get_channel(connection, username, owner_id)
        if profile is not None and profile[f"{kind}_token"] == token:
            return profile
        raise
    # On any failure orphan housekeeping verifies the current pointer before deleting.
