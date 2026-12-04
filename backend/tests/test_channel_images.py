"""Bounded and metadata-free normalization of synthetic channel images."""

from io import BytesIO
from struct import pack
from zlib import crc32

import pytest
from PIL import Image, PngImagePlugin

from app.channels.images import InvalidImage, normalized_jpeg


def raster(format_name, size=(12, 6), **save_kwargs):
    with Image.new("RGB", size, "purple") as image:
        output = BytesIO()
        image.save(output, format=format_name, **save_kwargs)
        output.seek(0)
        return output


def png_chunk(kind, data):
    return pack(">I", len(data)) + kind + data + pack(">I", crc32(kind + data))


def one_frame_apng():
    original = raster("PNG").getvalue()
    animation = png_chunk(b"acTL", pack(">II", 1, 0))
    frame = png_chunk(b"fcTL", pack(">IIIIIHHBB", 0, 12, 6, 0, 0, 1, 1, 0, 0))
    # PNG signature and IHDR occupy the first 33 bytes.
    return BytesIO(original[:33] + animation + frame + original[33:])


def test_png_is_fully_decoded_and_saved_without_metadata():
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("description", "synthetic metadata")
    with normalized_jpeg(raster("PNG", pnginfo=metadata), "PNG") as jpeg, Image.open(jpeg) as image:
        assert image.format == "JPEG" and image.size == (12, 6)
        assert "description" not in image.info and not image.getexif()
        image.load()


def test_jpeg_orientation_is_applied_before_removing_exif():
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "synthetic metadata"
    with normalized_jpeg(raster("JPEG", exif=exif), "JPEG") as jpeg, Image.open(jpeg) as image:
        assert image.format == "JPEG" and image.size == (6, 12)
        assert not image.getexif()


def test_only_complete_static_images_in_the_declared_format_are_accepted():
    with Image.new("RGB", (12, 6), "white") as second:
        animation = raster("PNG", save_all=True, append_images=[second], duration=100)
    single_frame_apng = one_frame_apng()
    big = raster("PNG", size=(4097, 1))
    truncated_jpeg = BytesIO(raster("JPEG").getvalue()[:-12])
    truncated_png = BytesIO(raster("PNG").getvalue()[:-20])
    damaged_png_end = BytesIO(raster("PNG").getvalue()[:-1] + b"\x00")
    for source, declared in (
        (animation, "PNG"), (single_frame_apng, "PNG"), (big, "PNG"),
        (truncated_jpeg, "JPEG"), (truncated_png, "PNG"), (damaged_png_end, "PNG"),
        (raster("JPEG"), "PNG"),
        (BytesIO(b'<svg xmlns="http://www.w3.org/2000/svg"/>'), "PNG"),
    ):
        with pytest.raises(InvalidImage):
            normalized_jpeg(source, declared)
