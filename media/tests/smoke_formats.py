"""Generate compatibility fixtures and run them through the production sandbox."""

import json
import os
import re
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

from smoke_codec import FFMPEG, FFPROBE, execute, make_video, new_attempt, transcode
from transcode import check_segment


def assert_limited_range(segment, video):
    if "color_range" in video:
        assert video["color_range"] == "tv"
        return
    # ITU-T H.264 Annex E infers limited range when the SPS omits video signal type.
    trace = subprocess.run(
        [FFMPEG, "-v", "info", "-i", segment, "-map", "0:v:0", "-c", "copy",
         "-bsf:v", "trace_headers", "-f", "null", "-"],
        check=True, capture_output=True, text=True,
    ).stderr
    signal = re.findall(r"video_signal_type_present_flag\s+\d+ = (\d+)", trace)
    assert signal and set(signal) == {"0"}


def validate(output, labels, fps, seconds, has_audio):
    master = (output / "master.m3u8").read_text().splitlines()
    assert [line for line in master if line.endswith(".m3u8")] == [
        f"{label}/index.m3u8" for label in labels
    ]
    assert abs(int((output / ".duration").read_text()) - 1000 * seconds) <= 1
    assert (output / "thumbnail.jpg").read_bytes().startswith(b"\xff\xd8")
    for label in labels:
        width, height = map(int, label.split("x"))
        playlist = (output / label / "index.m3u8").read_text().splitlines()
        assert playlist[-1] == "#EXT-X-ENDLIST"
        durations = [Fraction(line[8:-1]) for line in playlist if line.startswith("#EXTINF:")]
        assert durations and all(length == 6 for length in durations[:-1])
        assert abs(sum(durations) - seconds) <= Fraction(1, 1000)
        audio_spans = []
        first_pts = None
        for index, expected in enumerate(durations):
            segment = output / label / f"{index}.ts"
            pts, length, audio_span = check_segment(segment, width, height, fps)
            if first_pts is None:
                first_pts = pts
            assert abs(pts - first_pts - sum(durations[:index])) <= Fraction(1, 30_000)
            assert abs(length - expected) <= Fraction(1, 1_000_000)
            if audio_span is not None:
                audio_spans.append(audio_span)
            streams = json.loads(execute(
                FFPROBE, "-v", "error", "-show_entries",
                "stream=codec_type,codec_name,color_range,sample_aspect_ratio,channels",
                "-of", "json", segment,
            ))["streams"]
            video = next(track for track in streams if track["codec_type"] == "video")
            assert_limited_range(segment, video)
            assert video["sample_aspect_ratio"] == "1:1"
            audio = [track for track in streams if track["codec_type"] == "audio"]
            assert len(audio) == int(has_audio)
            if audio:
                assert audio[0]["codec_name"] == "aac" and audio[0]["channels"] == 2
        if has_audio:
            tolerance = Fraction(2048, 48000)
            assert abs(min(start for start, _ in audio_spans) - first_pts) <= tolerance
            assert abs(max(end for _, end in audio_spans) - first_pts - seconds) <= tolerance


def case(name, prepare, expected, labels=(), fps=0, seconds=0, audio=False):
    directory = new_attempt()
    try:
        prepare(directory)
        (directory / "input").chmod(0o600)
        result = transcode(directory.name)
        assert result == expected, f"{name}: ожидается {expected}, получено {result}"
        output = directory / "output"
        if expected == 0:
            validate(output, labels, fps, Fraction(seconds), audio)
        else:
            assert not (output / "master.m3u8").exists()
        print(f"{name}: {result}", flush=True)
    finally:
        shutil.rmtree(directory)


def generated_cases():
    clips = [
        ("MP4 H.264/AAC mono 24 fps", 320, 240, 24, "1", "mp4", ["320x240"], True),
        ("MOV H.264/AAC mono 24 fps", 320, 240, 24, "1", "mov", ["320x240"], True),
        ("MKV H.264/AAC mono 24 fps", 320, 240, 24, "1", "matroska", ["320x240"], True),
        ("MP4 60 fps, no audio", 320, 240, 60, "1", "mp4", ["320x240"], False),
        ("MP4 1 fps, 4K", 3840, 2160, 1, "1", "mp4", ["640x360", "1280x720", "1920x1080"], False),
        ("MP4 4:1, short", 800, 200, 24, "0.5", "mp4", ["640x160", "800x200"], False),
    ]
    for name, width, height, rate, length, container, labels, audio in clips:
        case(name, lambda d: make_video(d, width, height, rate, length, length if audio else None, container),
             0, labels, min(30, rate), length, audio)


def truncated(directory):
    make_video(directory, 320, 240, 24, 1)
    source = directory / "input"
    with source.open("r+b") as handle:
        handle.truncate(source.stat().st_size // 2)


def audio_only(directory):
    execute(FFMPEG, "-v", "error", "-filter_complex", "sine=duration=1[a]",
            "-map", "[a]", "-c:a", "aac", "-f", "mp4", directory / "input")


def malformed_cases():
    cases = [
        ("Empty MP4", lambda d: (d / "input").touch(), 10),
        ("Text pretending to be MP4", lambda d: (d / "input").write_text("synthetic text"), 10),
        ("Truncated MP4", truncated, 10),
        ("MP4 AAC without video", audio_only, 10),
        ("MP4 greater than 600 s", lambda d: make_video(d, 16, 16, 1, 601), 11),
    ]
    for name, prepare, expected in cases:
        case(name, prepare, expected)


def external_cases(root):
    fixtures = {
        "hevc-aac.mp4": 0, "hevc-aac.mov": 0, "vp8-opus.webm": 0,
        "vp9-opus.webm": 0, "hevc-opus.mkv": 0, "mpeg4-mp3.avi": 10,
    }
    for name, expected in fixtures.items():
        case(name, lambda d: shutil.copyfile(root / name, d / "input"),
             expected, ["320x240"], 24, 1, True)


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) == 3 and sys.argv[1] == "--late-audio":
        source = Path(sys.argv[2])
        case(
            "MP4 with late first AAC packet", lambda directory: shutil.copyfile(source, directory / "input"),
            0, ["640x360", "1280x720"], 30, Fraction(389, 30), True,
        )
    else:
        generated_cases()
        malformed_cases()
        if len(sys.argv) > 1:
            external_cases(Path(sys.argv[1]))
