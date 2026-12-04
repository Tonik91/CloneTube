"""Exercise the native sandbox and FFmpeg 9.1 with generated fixtures only.

Run inside the codec image with its regular non-root, read-only and no-network
settings and an isolated /scratch. A test tmpfs verifies the launcher and
media profile. The normal Compose supervisor separately requires disk-backed ext4.
"""

import json
import os
import sys
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

from transcode import main as transcode


FFMPEG = "/opt/codec/ffmpeg"
FFPROBE = "/opt/codec/ffprobe"


def execute(*args):
    result = subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout


def new_attempt():
    directory = Path("/scratch", str(uuid4()))
    directory.mkdir(mode=0o700)
    (directory / "output").mkdir(mode=0o700)
    return directory


def make_video(directory, width, height, fps, duration, audio=None, container="mp4", sar=1, video_offset=0,
               sample_rate=48000):
    video = f"testsrc2=size={width}x{height}:rate={fps}:duration={duration},setsar={sar},setpts=PTS+{video_offset}[v]"
    sound = f";sine=frequency=900:sample_rate={sample_rate}:duration={audio}[a]" if audio else ""
    maps = ["-map", "[a]", "-c:a", "aac"] if audio else []
    execute(
        FFMPEG, "-hide_banner", "-loglevel", "error", "-filter_complex_threads", "1",
        "-filter_complex", video + sound, "-map", "[v]", *maps, "-threads:v", "1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-f", container, directory / "input",
    )
    (directory / "input").chmod(0o600)


def make_vfr_fixture(path):
    execute(
        FFMPEG, "-hide_banner", "-loglevel", "error", "-filter_complex_threads", "1",
        "-filter_complex",
        "testsrc2=size=1280x720:rate=30:duration=48.44,"
        "select='not(mod(n,4))+not(mod(n-1,168))',scale=out_range=full[v];"
        "sine=frequency=900:sample_rate=48000:duration=48.44[a]",
        "-map", "[v]", "-map", "[a]", "-c:a", "aac", "-ac", "2",
        "-fps_mode", "vfr", "-threads:v", "2", "-c:v", "libx264",
        "-profile:v", "main", "-pix_fmt", "yuvj420p", "-color_range", "pc", "-f", "mp4", path,
    )
    path.chmod(0o600)


def full_range_vfr_regression():
    directory = new_attempt()
    try:
        make_vfr_fixture(directory / "input")
        result = transcode(directory.name)
        assert result == 0, f"Full-range VFR transcode exited with {result}"
        output = directory / "output"
        duration = int((output / ".duration").read_text())
        assert abs(duration - 48440) <= 150
        for label in ("640x360", "1280x720"):
            segments = sorted((output / label).glob("*.ts"))
            assert len(segments) == 9
            for segment in segments:
                execute(FFMPEG, "-v", "error", "-xerror", "-threads", "1",
                        "-i", segment, "-f", "null", "-")
        print(f"Full-range VFR H.264/AAC: {duration} ms, nine decoded segments per variant")
    finally:
        shutil.rmtree(directory)


def audio_tail_regression():
    directory = new_attempt()
    try:
        make_video(directory, 1922, 1400, 30, "5.7333", audio="5.7173", video_offset=1)
        assert transcode(directory.name) == 0
        output = directory / "output"
        assert (output / ".duration").read_text().strip() == "5733"
        labels = ["494x360", "988x720", "1482x1080"]
        master = (output / "master.m3u8").read_text()
        for label in labels:
            assert f"RESOLUTION={label}\n{label}/index.m3u8\n" in master
            segment = output / label / "0.ts"
            streams = json.loads(execute(
                FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,start_time,duration", "-of", "json", segment,
            ))["streams"]
            video, audio = (next(s for s in streams if s["codec_type"] == kind) for kind in ("video", "audio"))
            assert abs(float(video["duration"]) - 172 / 30) < .001
            assert abs(float(audio["duration"]) - 172 / 30) < .05, (label, audio["duration"])
        print("1922x1400 with offset video: 5.733 s and no audio tail in all three variants")
    finally:
        shutil.rmtree(directory)


def quality_case(width, height, rate, duration, expected, audio=None, container="mp4", sample_rate=48000):
    directory = new_attempt()
    try:
        make_video(directory, width, height, rate, duration, audio, container, sample_rate=sample_rate)
        exit_code = transcode(directory.name)
        assert exit_code == 0, f"Expected successful transcode, observed exit {exit_code}"
        output = directory / "output"
        manifest = (output / "master.m3u8").read_text().splitlines()
        variants = [str(item.parent) for item in map(Path, manifest[4::2])]
        assert variants == expected
        assert int((output / ".duration").read_text()) == round(duration * 1000)
        assert (output / "thumbnail.jpg").read_bytes().startswith(b"\xff\xd8\xff")
        for label in variants:
            count = 2 if duration > 6 else 1
            assert len(list((output / label).glob("*.ts"))) == count
            for index in range(count):
                segment = output / label / f"{index}.ts"
                info = json.loads(execute(
                    FFPROBE, "-v", "error", "-show_entries", "stream=width,height,codec_name",
                    "-of", "json", segment,
                ))
                video = next(stream for stream in info["streams"] if stream["codec_name"] == "h264")
                assert f"{video['width']}x{video['height']}" == label
                if audio:
                    assert any(stream["codec_name"] == "aac" for stream in info["streams"])
                execute(FFMPEG, "-v", "error", "-xerror", "-threads", "1", "-i", segment, "-f", "null", "-")
        print(f"{container} {width}x{height} {duration}s: {', '.join(variants)}; {count} segment(s) per variant decoded; JPEG")
    finally:
        shutil.rmtree(directory)


def rejected_cases():
    corrupt = new_attempt()
    unsupported = new_attempt()
    oversized = new_attempt()
    try:
        (corrupt / "input").write_bytes(b"corrupt synthetic MP4")
        (corrupt / "input").chmod(0o600)
        assert transcode(corrupt.name) == 10
        execute(
            FFMPEG, "-v", "error", "-filter_complex", "color=s=128x128:r=1:d=1[v]",
            "-map", "[v]", "-c:v", "libx264", "-threads", "1", "-f", "mpegts", unsupported / "input",
        )
        (unsupported / "input").chmod(0o600)
        assert transcode(unsupported.name) == 10
        make_video(oversized, 3842, 2160, 1, 1)
        assert transcode(oversized.name) == 11
        print("Corrupted, unsupported, and oversized sources rejected")
    finally:
        for directory in (corrupt, unsupported, oversized):
            shutil.rmtree(directory)


def rotated_anamorphic():
    directory = new_attempt()
    try:
        make_video(directory, 480, 360, 10, 0.5, sar=2)
        unrotated = directory / "unrotated.mp4"
        (directory / "input").rename(unrotated)
        execute(FFMPEG, "-v", "error", "-display_rotation", "90", "-i", unrotated,
                "-map", "0:v:0", "-c", "copy", "-f", "mp4", directory / "input")
        assert transcode(directory.name) == 0
        master = (directory / "output/master.m3u8").read_text()
        assert "RESOLUTION=180x480\n180x480/index.m3u8\n" in master
        print("Rotated 480x360 SAR 2:1 MP4: 180x480 square pixels")
    finally:
        shutil.rmtree(directory)


def exhausted_scratch():
    directory = new_attempt()
    reservation = directory / "reservation"
    try:
        make_video(directory, 800, 450, 4, 7, audio=1)
        with reservation.open("xb") as file:
            space = os.statvfs(directory)
            os.posix_fallocate(file.fileno(), 0, space.f_bavail * space.f_frsize - 1280 * 1024)
            assert transcode(directory.name) == 11
            assert not (directory / "output/master.m3u8").exists()
            print("Codec rejected exhausted synthetic scratch without a master manifest")
    finally:
        shutil.rmtree(directory)


def generated_webm(source):
    directory = new_attempt()
    try:
        shutil.copyfile(source, directory / "input")
        assert transcode(directory.name) == 0
        master = (directory / "output/master.m3u8").read_text()
        assert "RESOLUTION=320x240\n320x240/index.m3u8\n" in master
        execute(FFMPEG, "-v", "error", "-xerror", "-threads", "1",
                "-i", directory / "output/320x240/0.ts", "-f", "null", "-")
        print("Browser-generated VP8/WebM: 320x240 with fully decoded TS")
    finally:
        shutil.rmtree(directory)


if __name__ == "__main__":
    os.umask(0o077)
    full_range_vfr_regression()
    audio_tail_regression()
    quality_case(240, 320, 30, 4, ["240x320"], audio=8, sample_rate=44100)
    quality_case(800, 450, 4, 7, ["640x360", "800x450"], audio=1)
    quality_case(320, 240, 10, 0.2, ["320x240"])
    quality_case(320, 240, 10, 1, ["320x240"], container="matroska")
    rotated_anamorphic()
    rejected_cases()
    exhausted_scratch()
    if len(sys.argv) == 2:
        generated_webm(sys.argv[1])
