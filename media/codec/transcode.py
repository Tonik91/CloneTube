"""Fixed media processing profile. Native launcher confines every codec invocation."""

import errno
import json
import math
import os
import re
import selectors
import subprocess
import sys
import time
from collections import deque
from fractions import Fraction
from pathlib import Path
from uuid import UUID


SANDBOX = "/opt/codec/sandbox"
SOURCE_FORMATS = "mov,matroska,webm"
BOXES = ((640, 360, 800_000), (1280, 720, 2_800_000), (1920, 1080, 5_000_000))
MAX_DURATION = 600
MAX_PIXELS = 3840 * 2160
MAX_OUTPUT_BYTES = 1536 * 1024 * 1024
MAX_PROBE_BYTES = 512 * 1024
AUDIO_RATE = 48_000
AAC_EDGE_TOLERANCE = Fraction(2048, AUDIO_RATE)
SHOWINFO = re.compile(rb"\bn:\s*([0-9]+)\s+pts:\s*(-?[0-9]+)\s+pts_time:\s*(\S+).*?\bs:([0-9]+)x([0-9]+)")
TIME_BASE = re.compile(rb"\bconfig in time_base: ([0-9]+/[0-9]+)")


class InvalidMedia(Exception):
    pass


class ResourceLimit(Exception):
    pass


class ProcessingError(Exception):
    pass


class SegmentVideoFormatError(ProcessingError):
    pass


class CodecFailure(ProcessingError):
    pass


def run_codec(program, source, output, args, *, timeout=15, line_handler=None):
    command = [SANDBOX, program, str(source), str(output) if output else "-", "--", *map(str, args)]
    deadline = time.monotonic() + timeout
    diagnostics = bytearray()
    result = bytearray()
    pending = bytearray()
    limit_reported = False
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            with selectors.DefaultSelector() as poll:
                poll.register(process.stdout, selectors.EVENT_READ)
                poll.register(process.stderr, selectors.EVENT_READ)
                while poll.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ResourceLimit
                    for event, _ in poll.select(min(remaining, 0.5)):
                        buffer = os.read(event.fd, 16_384)
                        if not buffer:
                            poll.unregister(event.fileobj)
                            continue
                        if event.fileobj == process.stdout:
                            result.extend(buffer)
                            if len(result) > MAX_PROBE_BYTES:
                                raise ResourceLimit
                        else:
                            recent = diagnostics[-128:] + buffer
                            limit_reported |= any(message in recent for message in (
                                b": No space left on device", b": Disk quota exceeded",
                                b"exceeds specified max pixel count",
                            ))
                            diagnostics = (diagnostics + buffer)[-16_384:]
                            if line_handler:
                                pending.extend(buffer)
                                while (end := pending.find(b"\n")) != -1:
                                    line = bytes(pending[:end])
                                    del pending[:end + 1]
                                    line_handler(line)
                                if len(pending) > 32_768:
                                    raise ResourceLimit
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as error:
            raise ResourceLimit from error
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    if limit_reported:
        raise ResourceLimit
    if process.returncode:
        if process.returncode < 0 or process.returncode == 125:
            raise ProcessingError
        raise CodecFailure
    return bytes(result)


def as_fraction(value, default=None):
    if value in ("N/A", "", None, "0:1"):
        if default is not None:
            return default
        raise InvalidMedia
    if not isinstance(value, (str, int)) or len(str(value)) > 32:
        raise InvalidMedia
    try:
        return Fraction(str(value).replace(":", "/"))
    except (ValueError, ZeroDivisionError) as error:
        raise InvalidMedia from error


def enforce_dimensions(width, height):
    if min(width, height) < 2:
        raise InvalidMedia
    if max(width, height) > 3840 or min(width, height) > 2160 or width * height > MAX_PIXELS:
        raise ResourceLimit


def parse_source(info):
    container = info["format"]
    demuxer = container["format_name"].split(",")[0]
    if demuxer not in ("mov", "matroska"):
        raise InvalidMedia
    brand = container.get("tags", {}).get("major_brand", "").strip().lower()
    if brand.startswith(("3g", "mj2", "mjp2")) or brand in ("avif", "avis", "heic", "heix", "mif1", "msf1"):
        raise InvalidMedia
    if "duration" in container and as_fraction(container["duration"], 0) > MAX_DURATION:
        raise ResourceLimit
    video = next(
        (s for s in info["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")),
        None,
    )
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    if video is None:
        raise InvalidMedia
    for stream in (video, audio):
        if stream is not None and as_fraction(stream.get("duration"), 0) > MAX_DURATION:
            raise ResourceLimit
    width, height = video["width"], video["height"]
    enforce_dimensions(width, height)
    enforce_dimensions(video.get("coded_width") or width, video.get("coded_height") or height)
    sar = as_fraction(video.get("sample_aspect_ratio"), Fraction(1))
    if sar <= 0:
        raise InvalidMedia
    rotation = next((entry["rotation"] for entry in video.get("side_data_list", []) if "rotation" in entry), 0)
    if not isinstance(rotation, (int, float)) or not math.isfinite(rotation) or rotation % 90:
        raise InvalidMedia
    display_width, display_height = width * sar, Fraction(height)
    if rotation % 180:
        width, height = height, width
        display_width, display_height = display_height, display_width
    enforce_dimensions(display_width, display_height)
    fps = as_fraction(video.get("avg_frame_rate"), Fraction(0))
    if fps == 0:
        fps = as_fraction(video.get("r_frame_rate"))
    if not 1 <= fps <= 120:
        raise ResourceLimit
    scale = min(Fraction(1), Fraction(width) / display_width, Fraction(height) / display_height)
    normalized = display_width * scale, display_height * scale
    return demuxer, video["index"], audio["index"] if audio else None, min(30, int(fps)), normalized


def dimensions(box, normalized):
    width, height = normalized
    bound_width, bound_height = box if width >= height else box[::-1]
    scale = min(Fraction(1), Fraction(bound_width) / width, Fraction(bound_height) / height)
    return int(width * scale) // 2 * 2, int(height * scale) // 2 * 2


def variants(normalized):
    result = {}
    for width, height, bitrate in BOXES:
        size = dimensions((width, height), normalized)
        if min(size) > 0:
            result.setdefault(size, bitrate)
    if not result:
        raise InvalidMedia
    return result


def input_args(source, demuxer=None):
    args = ["-protocol_whitelist", "file", "-format_whitelist", SOURCE_FORMATS]
    if demuxer is not None:
        args.extend(["-f", demuxer])
    if demuxer in (None, "mov"):
        args.extend(["-enable_drefs", "0", "-use_absolute_path", "0"])
    return [*args, "-i", source]


def source_info(source):
    try:
        raw = run_codec("ffprobe", source, None, [
            "-v", "error", "-max_alloc", "268435456", "-max_pixels", MAX_PIXELS,
            *input_args(source),
            "-show_entries",
            "format=format_name,duration:format_tags=major_brand:"
            "stream=index,codec_type,width,height,coded_width,coded_height,sample_aspect_ratio,"
            "avg_frame_rate,r_frame_rate,duration:stream_disposition=attached_pic:stream_side_data=rotation",
            "-of", "json",
        ])
        return parse_source(json.loads(raw))
    except (CodecFailure, KeyError, TypeError, ValueError) as error:
        raise InvalidMedia from error


def encode(source, output, demuxer, video, audio, fps, normalized, ladder):
    first_pts = None
    previous_pts = None
    frames = 0
    time_base = None
    recent_frames = deque()

    def check_input(line):
        nonlocal first_pts, previous_pts, frames, time_base
        config = TIME_BASE.search(line)
        if config:
            time_base = as_fraction(config[1].decode("ascii"))
        match = SHOWINFO.search(line)
        if match is None:
            return
        enforce_dimensions(int(match[4]), int(match[5]))
        if time_base is None:
            raise ProcessingError
        pts = int(match[2]) * time_base
        if first_pts is None:
            first_pts = pts
        if pts - first_pts >= MAX_DURATION or frames >= MAX_DURATION * 120:
            raise ResourceLimit
        if previous_pts is not None and pts < previous_pts:
            raise InvalidMedia
        previous_pts = pts
        while recent_frames and pts - recent_frames[0] >= 1:
            recent_frames.popleft()
        recent_frames.append(pts)
        if len(recent_frames) > 120:
            raise ResourceLimit
        frames += 1
        if frames % 120 == 1:
            limits = os.statvfs(output)
            if limits.f_bavail * limits.f_frsize < 1024**2:
                raise ResourceLimit

    decode = [
        "-hide_banner", "-nostdin", "-v", "info", "-nostats", "-xerror",
        "-max_alloc", "268435456",
    ]
    input_options = [
        "-max_pixels", MAX_PIXELS, "-threads", "2", "-err_detect", "explode",
        *input_args(source, demuxer),
    ]
    filter_threads = ["-filter_complex_threads", "1"]
    timeline = f"[0:{video}]showinfo,setpts=PTS-STARTPTS,fps={fps}:round=down"
    audio_samples = None
    if audio is not None:
        # Count frames on the same filter timeline used for encoding. An unbounded apad
        # with per-output -shortest can overrun when FFmpeg schedules multiple HLS outputs.
        try:
            progress = run_codec("ffmpeg", source, None, [
                *decode, "-an", *input_options, *filter_threads,
                "-filter_complex", timeline + "[counted]", "-map", "[counted]",
                "-stats_period", "3600", "-progress", "pipe:1", "-f", "null", "-",
            ], timeout=30 * 60, line_handler=check_input)
        except CodecFailure as error:
            raise InvalidMedia from error
        frame_counts = re.findall(rb"^frame=([0-9]+)$", progress, re.MULTILINE)
        if not frame_counts or int(frame_counts[-1]) < 1:
            raise InvalidMedia
        video_duration = Fraction(int(frame_counts[-1]), fps)
        if video_duration > MAX_DURATION:
            raise ResourceLimit
        audio_samples = round(video_duration * AUDIO_RATE)

    # Keep all video variants on one normalized frame timeline.
    labels = [f"v{index}" for index in range(len(ladder))]
    split_labels = "".join(f"[{label}]" for label in labels + ["thumb"])
    filters = [f"{timeline},split={len(ladder)+1}{split_labels}"]
    # Pixel format alone does not clear the full-range H.264 signal.
    for index, (width, height) in enumerate(ladder):
        filters.append(f"[v{index}]scale={width}:{height}:out_range=tv,setsar=1,format=yuv420p[o{index}]")
    thumb_width, thumb_height = dimensions((640, 640), normalized)
    filters.append(f"[thumb]scale={thumb_width}:{thumb_height},setsar=1[preview]")
    if audio is None:
        command = [*decode, *input_options]
    else:
        # A late first audio packet can stall a shared demuxer behind queued video packets.
        # Read both streams from the same authorized file on independent inputs.
        command = [*decode, "-an", *input_options, "-vn", *input_options]
    command.extend([*filter_threads, "-filter_complex", ";".join(filters)])
    for index, ((width, height), bitrate) in enumerate(ladder.items()):
        directory = output / f"{width}x{height}"
        directory.mkdir(mode=0o700)
        command.extend([
            "-map", f"[o{index}]", "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
            "-c:v", "libx264", "-preset", "veryfast", "-threads:v", "2",
            "-flags:v", "+cgop", "-g", 6 * fps, "-keyint_min", 6 * fps, "-sc_threshold", "0",
            "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", 2 * bitrate,
        ])
        if audio is not None:
            command.extend([
                "-map", f"1:{audio}", "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "128k",
                "-ac", "2", "-af", f"aresample={AUDIO_RATE}:async=1:first_pts=0,apad,atrim=end_sample={audio_samples}",
            ])
        command.extend([
            "-f", "hls", "-hls_time", "6", "-hls_list_size", "0", "-start_number", "0",
            "-hls_flags", "independent_segments+temp_file",
            "-hls_segment_filename", directory / "%d.ts", directory / "index.m3u8",
        ])
    command.extend([
        "-map", "[preview]", "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1", "-frames:v", "1",
        "-threads:v", "1", "-c:v", "mjpeg", "-q:v", "3", "-update", "1", output / "thumbnail.jpg",
    ])
    try:
        run_codec("ffmpeg", source, output, command, timeout=30 * 60,
                  line_handler=check_input if audio is None else None)
    except CodecFailure as error:
        raise InvalidMedia from error
    if os.statvfs(output).f_bavail == 0:
        raise ResourceLimit
    if not frames:
        raise InvalidMedia


def derivative_args(path, formats, demuxer):
    format_options = ["-pattern_type", "none"] if demuxer == "image2" else []
    return ["-protocol_whitelist", "file", "-format_whitelist", formats, "-f", demuxer, *format_options, "-i", path]


def decode_first(path, formats, demuxer):
    run_codec("ffmpeg", path, None, [
        "-hide_banner", "-nostdin", "-v", "error", "-xerror", "-threads", "1", "-err_detect", "explode",
        "-abort_on", "empty_output",
        *derivative_args(path, formats, demuxer), "-map", "0:v:0", "-frames:v", "1", "-f", "null", "-",
    ])


def check_segment(path, width, height, fps):
    wire = run_codec("ffprobe", path, None, [
        "-v", "error", *derivative_args(path, "mpegts", "mpegts"),
        "-show_streams", "-show_packets",
        "-show_entries", "stream=index,codec_type,codec_name,pix_fmt,width,height,sample_rate:"
        "packet=stream_index,pts_time,duration_time,flags", "-of", "json",
    ])
    checked = json.loads(wire)
    stream, = (item for item in checked["streams"] if item["codec_type"] == "video")
    if (stream["width"], stream["height"], stream["codec_name"], stream["pix_fmt"]) != (width, height, "h264", "yuv420p"):
        raise SegmentVideoFormatError
    packets = [packet for packet in checked["packets"] if packet["stream_index"] == stream["index"]]
    if not packets or "K" not in packets[0]["flags"]:
        raise ProcessingError
    times = sorted((as_fraction(packet["pts_time"]) for packet in packets))
    interval = Fraction(1, fps)
    epsilon = Fraction(1, 30_000)
    if any(abs(value - times[0] - index * interval) > epsilon for index, value in enumerate(times)):
        raise ProcessingError
    if any(abs(as_fraction(packet["duration_time"]) - interval) > epsilon for packet in packets):
        raise ProcessingError
    decode_first(path, "mpegts", "mpegts")
    audio_streams = [item for item in checked["streams"] if item["codec_type"] == "audio"]
    audio_span = None
    if audio_streams:
        audio, = audio_streams
        if audio["codec_name"] != "aac" or audio["sample_rate"] != str(AUDIO_RATE):
            raise ProcessingError
        audio_times = [
            (as_fraction(packet["pts_time"]), as_fraction(packet["duration_time"]))
            for packet in checked["packets"] if packet["stream_index"] == audio["index"]
        ]
        if audio_times:
            audio_span = min(pts for pts, _ in audio_times), max(pts + length for pts, length in audio_times)
    return times[0], interval * len(times), audio_span


def publish_manifest(output, fps, ladder, *, has_audio=False):
    master = ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-INDEPENDENT-SEGMENTS"]
    measured = None
    # Bound cumulative artifacts before invoking hundreds of verification passes.
    if sum(item.stat().st_size for item in output.glob("*/*") if item.is_file()) > MAX_OUTPUT_BYTES:
        raise ResourceLimit
    for width, height in ladder:
        label = f"{width}x{height}"
        directory = output / label
        manifest = directory / "index.m3u8"
        playlist = manifest.read_text(encoding="ascii").splitlines()
        if "#EXT-X-TARGETDURATION:0" in playlist:
            playlist[playlist.index("#EXT-X-TARGETDURATION:0")] = "#EXT-X-TARGETDURATION:1"
        durations = []
        peak = 0
        first_pts = None
        audio_spans = []
        segment_positions = [position for position, line in enumerate(playlist) if line.startswith("#EXTINF:")]
        for position in segment_positions:
            line = playlist[position]
            duration = as_fraction(line[8:].rstrip(","))
            index = len(durations)
            if playlist[position + 1] != f"{index}.ts" or index >= 100:
                raise ProcessingError
            path = directory / f"{index}.ts"
            pts, length, audio_span = check_segment(path, width, height, fps)
            if audio_span:
                audio_spans.append(audio_span)
            if first_pts is None:
                first_pts = pts
            if abs(pts - first_pts - sum(durations)) > Fraction(1, 30_000):
                raise ProcessingError
            final = position == segment_positions[-1]
            # FFmpeg's trailing EXTINF can differ slightly from the verified video frame count.
            tolerance = Fraction(1, 1000) if final else Fraction(1, 100_000)
            if (abs(length - duration) > tolerance or not 0 < length <= 6
                    or (not final and length != 6)):
                raise ProcessingError
            micros = round(length * 1_000_000)
            duration = Fraction(micros, 1_000_000)
            playlist[position] = f"#EXTINF:{micros // 1_000_000}.{micros % 1_000_000:06d},"
            peak = max(peak, math.ceil(Fraction(path.stat().st_size * 8) / duration))
            durations.append(length)
        timing = (first_pts, tuple(durations))
        if not durations or measured is not None and timing != measured:
            raise ProcessingError
        if sum(durations) > MAX_DURATION:
            raise ResourceLimit
        if has_audio != bool(audio_spans):
            raise ProcessingError
        if audio_spans:
            audio_start = min(start for start, _ in audio_spans)
            audio_end = max(end for _, end in audio_spans)
            if (abs(audio_start - first_pts) > AAC_EDGE_TOLERANCE
                    or abs(audio_end - (first_pts + sum(durations))) > AAC_EDGE_TOLERANCE):
                raise ProcessingError
        measured = timing
        manifest.write_text("\n".join(playlist) + "\n", encoding="ascii")
        master.extend([f"#EXT-X-STREAM-INF:BANDWIDTH={peak},RESOLUTION={label}", f"{label}/index.m3u8"])
    thumbnail = output / "thumbnail.jpg"
    wire = run_codec("ffprobe", thumbnail, None, [
        "-v", "error", *derivative_args(thumbnail, "image2", "image2"),
        "-show_entries", "stream=width,height,codec_name", "-of", "json",
    ])
    picture, = json.loads(wire)["streams"]
    if picture["codec_name"] != "mjpeg" or not 1 <= max(picture["width"], picture["height"]) <= 640:
        raise ProcessingError
    decode_first(thumbnail, "image2", "image2")
    (output / "master.m3u8").write_text("\n".join(master) + "\n", encoding="ascii")
    (output / ".duration").write_text(f"{max(1, round(1000 * sum(measured[1])))}\n", encoding="ascii")


def main(raw_token):
    if str(UUID(raw_token)) != raw_token:
        return 12
    work = Path("/scratch", raw_token)
    source, output = work / "input", work / "output"
    try:
        demuxer, video, audio, fps, normalized = source_info(source)
        ladder = variants(normalized)
        encode(source, output, demuxer, video, audio, fps, normalized, ladder)
        try:
            publish_manifest(output, fps, ladder, has_audio=audio is not None)
        except SegmentVideoFormatError:
            return 14
        except (InvalidMedia, ProcessingError, ValueError, KeyError, IndexError):
            return 13
    except InvalidMedia:
        return 10
    except ResourceLimit:
        return 11
    except OSError as error:
        return 11 if error.errno in (errno.ENOSPC, errno.EDQUOT) else 12
    except (ProcessingError, ValueError, KeyError, IndexError):
        return 12
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
