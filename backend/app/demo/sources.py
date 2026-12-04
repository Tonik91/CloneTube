"""Generate bounded synthetic QuickTime originals using the existing JPEG encoder."""

from array import array
from io import BytesIO
from math import cos, pi, sin, tau
from random import Random
import struct
import sys

from PIL import Image, ImageDraw

from app.demo.catalog import Clip


FPS = 12
AUDIO_RATE = 16_000
# Identity transform in QuickTime 16.16/2.30 fixed-point format.
MATRIX = struct.pack(">9I", 65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)


def _atom(name: bytes, data: bytes = b"") -> bytes:
    return struct.pack(">I4s", len(data) + 8, name) + data


def _full(name: bytes, format: str, *fields: int, flags: int = 0) -> bytes:
    return _atom(name, struct.pack(">I" + format, flags, *fields))


def _track(
    track_id: int, duration_ms: int, media_type: bytes, rate: int, count: int,
    entry: bytes, offset: int, sizes: list[int], width: int = 0, height: int = 0,
) -> bytes:
    video = media_type == b"vide"
    header = _atom(
        b"tkhd",
        struct.pack(">8I4H", 7, 0, 0, track_id, 0, duration_ms, 0, 0, 0, 0, 0 if video else 256, 0)
        + MATRIX + struct.pack(">2I", width << 16, height << 16),
    )
    handler = _atom(b"hdlr", bytes(8) + media_type + bytes(12) + b"\0")
    data_reference = _atom(b"dinf", _atom(b"dref", struct.pack(">2I", 0, 1) + _full(b"url ", "", flags=1)))
    descriptions = _atom(b"stsd", struct.pack(">2I", 0, 1) + entry)
    timing = _full(b"stts", "3I", 1, count, 1)
    chunks = _full(b"stsc", "4I", 1, 1, count, 1)
    sample_sizes = _full(b"stsz", "I" * (2 + len(sizes)), 0 if video else 2, count, *sizes)
    positions = _full(b"stco", "2I", 1, offset)
    information = _full(b"vmhd", "4H", 0, 0, 0, 0, flags=1) if video else _full(b"smhd", "2H", 0, 0)
    samples = _atom(b"stbl", descriptions + timing + chunks + sample_sizes + positions)
    media = _full(b"mdhd", "4I2H", 0, 0, rate, count, 0, 0) + handler
    return _atom(b"trak", header + _atom(b"mdia", media + _atom(b"minf", information + data_reference + samples)))


def _video_entry(width: int, height: int) -> bytes:
    return _atom(b"jpeg", struct.pack(
        ">6x3H3I2H3IH32sHh", 1, 0, 0, 0, 0, 0, width, height,
        72 << 16, 72 << 16, 0, 1, b"\x04JPEG", 24, -1,
    ))


def _audio_entry() -> bytes:
    return _atom(b"sowt", struct.pack(">6x3HI4HI", 1, 0, 0, 0, 1, 16, 0, 0, AUDIO_RATE << 16))


def _tone(frequency: int, seconds: int) -> bytes:
    count = seconds * AUDIO_RATE
    fade = AUDIO_RATE // 5
    samples = array("h", (
        round(1800 * min(index, count - index, fade) / fade * sin(tau * frequency * index / AUDIO_RATE))
        for index in range(count)
    ))
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def _frame(clip: Clip, frame_index: int) -> bytes:
    width, height = clip.size
    background, light, accent = clip.hue
    phase = tau * frame_index / (FPS * clip.seconds)
    image = Image.new("RGB", clip.size, background)
    draw = ImageDraw.Draw(image)

    def xy(x: float, y: float) -> tuple[float, float]:
        return x * width, y * height

    def disk(x: float, y: float, radius: float, color: str) -> None:
        rx = radius * min(width, height)
        cx, cy = xy(x, y)
        draw.ellipse((cx - rx, cy - rx, cx + rx, cy + rx), fill=color)

    def line(points, color: str, weight: int = 2):
        draw.line([xy(x, y) for x, y in points], fill=color, width=weight)

    def polygon(points, color: str):
        draw.polygon([xy(x, y) for x, y in points], fill=color)

    if clip.motif == "horizon":
        disk(.64, .50 - .15 * sin(phase / 2), .18, light)
        polygon([(0, .74), (.25, .48), (.58, .71), (.84, .55), (1, .66), (1, 1), (0, 1)], accent)
        polygon([(0, .94), (.28, .71), (.48, .82), (.80, .66), (1, .78), (1, 1), (0, 1)], "#7d405d")
    elif clip.motif == "rain":
        for drop in range(34):
            x = ((drop * 37 + 9) % 97) / 97
            y = ((drop * 43) / 37 + phase / (pi * (2 + drop % 3))) % 1
            color = light if drop % 4 == 0 else accent
            line([(x, y), (x - .035, y + .06)], color, 3)
            disk(x - .035, y + .06, .012 if drop % 4 == 0 else .006, color)
    elif clip.motif == "garden":
        for stalk in range(9):
            x = (stalk + 1) / 10
            shift = .065 * sin(phase + stalk)
            tip = .28 + .24 * (.5 + .5 * cos(stalk * 2))
            line([(x, .91), (x, .76), (x + shift, tip)], accent, 4)
            disk(x + shift, tip, .031, light)
            disk(x + shift / 2, tip + .18, .018, accent)
    elif clip.motif == "waves":
        for crest in range(8):
            line([
                (x / 72, .29 + crest * .08 + .048 * sin(x / 8 + phase + crest / 2))
                for x in range(73)
            ], light if crest % 3 == 0 else accent, 5)
    elif clip.motif == "paper":
        for index, (x, y, color) in enumerate(((.30, .51, light), (.52, .47, accent), (.72, .55, "#e1a3b1"))):
            polygon([
                (x + .16 * cos(phase + index + corner * tau / (3 + index)),
                 y + .24 * sin(phase + index + corner * tau / (3 + index)))
                for corner in range(3 + index)
            ], color)
        disk(.52, .51, .045, background)
    elif clip.motif == "orbit":
        for index in range(3):
            rx, ry = .14 + index * .10, .09 + index * .09
            draw.ellipse((xy(.5 - rx, .52 - ry), xy(.5 + rx, .52 + ry)), outline=accent, width=2)
            step = phase * (index + 1) + index
            disk(.5 + rx * cos(step), .52 + ry * sin(step), .032 - index * .005, light)
        disk(.50, .52, .048, light)
    elif clip.motif == "city":
        for block in range(11):
            x, top = .02 + block * .09, .27 + ((block * 31) % 53) / 160
            draw.rectangle((xy(x, top), xy(x + .074, .90)), fill=accent)
            for column in range(2):
                for row in range(4):
                    left, high = x + .012 + column * .034, top + .04 + row * .08
                    filled = cos(phase + block * 3 + row + column) > -.35
                    draw.rectangle((xy(left, high), xy(left + .016, high + .035)), fill=light if filled else background)
    elif clip.motif == "signal":
        for index in range(3):
            line([
                (x / 96, .31 + index * .20 + (.04 + .03 * sin(phase + index)) * sin(x / (3 + index) + phase))
                for x in range(97)
            ], light if index == 1 else accent, 4)
    elif clip.motif == "beacon":
        for stripe in range(10):
            y = .18 + stripe * .078
            offset = .07 * sin(phase + stripe)
            line([(offset, y), (1 + offset, y + .035)], accent, 5)
        polygon([(.47, .83), (.53, .83), (.52, .42), (.48, .42)], light)
        disk(.50, .42, .065, light)
        polygon([(.50, .42), (.93, .26 + .14 * sin(phase)), (.93, .42 + .14 * sin(phase))], light)
    elif clip.motif == "starfield":
        rng = Random(clip.key)
        for _ in range(110 if width >= 1000 else 55):
            x, y, blend = rng.random(), rng.random() * .75, rng.random()
            disk(x, y, .002 + .004 * blend, light if cos(phase + x * 12) > blend else accent)
        polygon([(0, .87), (.18, .66), (.34, .82), (.51, .67), (.76, .83), (1, .72), (1, 1), (0, 1)], accent)
        line([(.30, .30), (.42, .36), (.51, .27), (.62, .32)], light)
    elif clip.motif == "observatory":
        center = .68 if clip.key == "harbor-clock" else .50
        disk(center, .54, .23, accent)
        disk(center, .54, .19, background)
        for step in range(12):
            angle = step * tau / 12
            disk(center + .13 * cos(angle), .54 + .20 * sin(angle), .008, light)
        line([(center, .54), (center + .13 * cos(phase), .54 + .18 * sin(phase))], light, 3)
        polygon([(0, .81), (1, .77), (1, 1), (0, 1)], accent)
        for step in range(8):
            if cos(phase + step) > -.35:
                disk(.15 + step * .1, .82, .012, light)
    elif clip.motif == "lunar":
        disk(.50, .49, .30, light)
        rng = Random(clip.key)
        for _ in range(22):
            angle, distance = rng.random() * tau, rng.random() * .25
            disk(.5 + distance * cos(angle) * min(1, height / width),
                 .49 + distance * sin(angle) * min(1, width / height), .013 + .028 * rng.random(), accent)
        x = .5 + .18 * sin(phase)
        line([(x, .16), (.5, .49), (1 - x, .82)], background, 2)
    elif clip.motif == "comet":
        rng = Random(clip.key)
        for _ in range(44):
            disk(rng.random(), rng.random(), .004, accent)
        x = .20 + .61 * (frame_index / (FPS * clip.seconds))
        y = .63 - .35 * sin(phase / 2)
        polygon([(x, y), (x - .37, y + .24), (x - .24, y + .03)], accent)
        line([(x, y), (x - .25, y + .13)], light, 3)
        disk(x, y, .039, light)
    elif clip.motif == "clouds":
        for layer in range(3):
            points = [(step / 48, .25 + .22 * layer + .06 * sin(step / 6 + phase / (layer + 1)))
                      for step in range(49)]
            polygon([*points, (1, 1), (0, 1)], accent if layer != 1 else light)
            line(points, light if layer != 1 else background, 2)
    elif clip.motif == "trail":
        horizon = .54
        polygon([(0, horizon), (1, horizon), (1, 1), (0, 1)], accent)
        polygon([(.48, horizon), (.53, horizon), (.83, 1), (.20, 1)], light)
        for index in range(13):
            x = ((index * 19) % 39 + 1) / 40
            high = .21 + .15 * cos(index)
            line([(x, .75), (x, high)], background, 3)
            polygon([(x - .09, .65), (x + .02 * sin(phase + index), high), (x + .09, .65)], background)
        disk(.80, .24, .10, light)
    elif clip.motif == "prism":
        polygon([(.37, .68), (.51, .20), (.68, .68)], accent)
        line([(.06, .52), (.43, .47), (.59, .43)], light, 3)
        for band, color in enumerate((light, accent, "#dcb979", "#91a7dc", "#86bfb1")):
            line([(.59, .43), (.93, .37 + band * .077 + .02 * sin(phase))], color, 3)
    elif clip.motif == "grid":
        for step in range(1, 12):
            line([(step / 12, .17), (step / 12, .80)], accent)
        for step in range(1, 7):
            y = .11 + step / 10
            line([(.08, y), (.92, y)], accent)
        for step in range(11):
            x = .12 + .075 * step
            height_ratio = .14 + .26 * (1 + sin(phase + step * .8))
            line([(x, .78), (x, .78 - height_ratio)], light, 3)
    else:
        for index in range(15):
            x, y = (index % 3 + .5) / 3, (index // 3 + .6) / 5.4
            angle = phase + index + pi / 4
            polygon([
                (x + .14 * cos(angle + corner * pi / 2), y + .09 * sin(angle + corner * pi / 2))
                for corner in range(4)
            ], light if index % 4 == 0 else accent)

    # A border and markers give quiet scenes visible context at thumbnail size.
    draw.rectangle((xy(.035, .06), xy(.965, .94)), outline=light, width=2)
    for index in range(5):
        disk(.07 + .028 * index, .89, .006, light)
    output = BytesIO()
    image.save(output, "JPEG", quality=80)
    return output.getvalue()


def make_source(clip: Clip) -> bytes:
    """Return one small in-memory MOV with MJPEG and an optional mono PCM track."""
    frames = [_frame(clip, index) for index in range(FPS * clip.seconds)]
    sizes = [len(frame) for frame in frames]
    video = b"".join(frames)
    audio = _tone(clip.tone, clip.seconds) if clip.tone else b""
    file_type = _atom(b"ftyp", b"qt  " + bytes(4) + b"qt  ")
    video_offset = len(file_type) + 8
    width, height = clip.size
    duration = clip.seconds * 1000
    tracks = _track(1, duration, b"vide", FPS, len(frames), _video_entry(width, height), video_offset,
                    sizes, width, height)
    if audio:
        tracks += _track(2, duration, b"soun", AUDIO_RATE, len(audio) // 2, _audio_entry(),
                         video_offset + len(video), [])
    movie_header = _atom(
        b"mvhd", struct.pack(">6I", 0, 0, 0, 1000, duration, 1 << 16) + struct.pack(">H", 256)
        + bytes(10) + MATRIX + bytes(24) + struct.pack(">I", 3 if audio else 2),
    )
    return file_type + _atom(b"mdat", video + audio) + _atom(b"moov", movie_header + tracks)
