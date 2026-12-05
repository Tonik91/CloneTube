"""Publish original synthetic channel artwork through the normal image service."""

from collections.abc import Callable, Iterable
from io import BytesIO
from math import cos, sin, tau

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy.engine import Engine

from app.channels.image_repository import ImageKind, read_slot
from app.channels.images import ImageConflict, ImageStorage, replace_image
from app.demo.catalog import CHANNELS, CLIPS
from app.demo.manifest import DemoError, DemoManifest


def channel_art(key: str, kind: ImageKind) -> BytesIO:
    index = tuple(CHANNELS).index(key)
    background, light, accent = next(clip.hue for clip in CLIPS if clip.owner == key)
    width, height = (256, 256) if kind == "avatar" else (960, 304)
    image = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(image)
    margin = max(10, height // 12)

    for line in range(7):
        x = width * (line + 1) / 8
        offset = (index % 5 - 2) * 5
        draw.line((x - height * .32, height - margin, x + height * .32 + offset, margin),
                  fill=accent, width=2 + (line + index) % 4)

    center_x = width * (.50 if kind == "avatar" else .28 + .04 * (index % 4))
    center_y = height * .51
    radius = height * (.27 if kind == "avatar" else .30)
    edges = 3 + index % 6
    points = [
        (center_x + radius * cos(tau * (edge + index / 24) / edges),
         center_y + radius * sin(tau * (edge + index / 24) / edges))
        for edge in range(edges)
    ]
    draw.polygon(points, fill=light)
    badge = {"USER": "H", "MODERATOR": "F", "ADMIN": "S"}.get(key, key[-2:])
    draw.text((center_x, center_y), badge, font=ImageFont.load_default(size=height // 7),
              fill=background, anchor="mm")
    draw.rectangle((margin, margin, width - margin - 1, height - margin - 1), outline=light, width=2)
    if kind == "banner":
        for mark in range(index % 5 + 2):
            x = width * (.62 + .037 * mark)
            draw.rectangle((x, height * .45, x + height / 24, height * .55), fill=light)
    result = BytesIO()
    image.save(result, format="PNG")
    result.seek(0)
    return result


def seed_channel_art(
    engine: Engine, storage: ImageStorage, manifest: DemoManifest, usernames: dict[str, str],
) -> None:
    publish_channel_art(engine, storage, manifest, usernames, CHANNELS, channel_art)


def publish_channel_art(
    engine: Engine, storage: ImageStorage, manifest: DemoManifest, usernames: dict[str, str],
    slots: Iterable[str], image: Callable[[str, ImageKind], BytesIO], *, expected: str = "PNG",
) -> None:
    for key in slots:
        owner = manifest.accounts[key]
        for kind in ("avatar", "banner"):
            with engine.connect() as connection:
                slot = read_slot(connection, owner, kind)
            if slot.token is not None:
                continue
            try:
                with image(key, kind) as source:
                    replace_image(engine, storage, owner, usernames[key], kind, slot, source, expected)
            except ImageConflict:
                with engine.connect() as connection:
                    if read_slot(connection, owner, kind).token is not None:
                        # A concurrent user upload owns the slot.
                        continue
                raise DemoError(f"Не удалось сохранить оформление канала {key}. Повторите развёртывание.") from None
