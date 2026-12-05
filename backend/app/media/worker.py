"""Controller for one isolated codec and the PostgreSQL job queue."""

import errno
import fcntl
import json
import logging
import os
import re
import select
import shutil
import socket
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol
from uuid import UUID

from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.media import queue
from app.media.artifacts import (
    DIRECTORY_FLAGS,
    FILE_FLAGS,
    MAX_ARTIFACT_BYTES,
    ArtifactLimitExceeded,
    artifact_directory,
    inspect_artifacts,
    read_artifact,
)
from app.media.demo_thumbnail import apply_demo_thumbnail
from app.media.source import MAX_SOURCE_BYTES
from app.media.storage import ObjectMetadata, Readable
from app.media.upload_repository import source_key


logger = logging.getLogger(__name__)
NANOSECONDS = 1_000_000_000
CODEC_LEASE_NS = 70 * NANOSECONDS
ATTEMPT_TIMEOUT_NS = 30 * 60 * NANOSECONDS
MAX_FRAME = 512
SCRATCH = Path("/scratch")
IPC = Path("/run/clonetube-codec")
ERRORS = {"invalid_media": "INVALID_MEDIA", "limit_exceeded": "LIMIT_EXCEEDED"}
CODEC_DIAGNOSTICS = {
    "invalid_derivatives": ("codec_validation", "INVALID_DERIVATIVES"),
    "segment_video_format": ("codec_validation", "SEGMENT_VIDEO_FORMAT"),
}
UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
READY_PATTERN = re.compile(rf"([1-9][0-9]{{0,19}}) ({UUID_PATTERN})\n")


class Storage(Protocol):
    def read(self, key: str): ...
    def upload(self, key: str, source: Readable, content_type: str) -> None: ...
    def stat(self, key: str) -> ObjectMetadata: ...


class LeaseLost(Exception):
    pass


class ShutdownRequested(Exception):
    pass


class MediaFailure(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class CodecError(Exception):
    diagnostic = ("codec", "CODEC_ERROR")


class Lease:
    def __init__(
        self, engine: Engine, claim: queue.Claim, started_ns: int, stopping: threading.Event,
        report_ready: Callable[[], None],
    ):
        self.engine, self.claim = engine, claim
        self.started_ns = started_ns
        self.deadline_ns = started_ns + CODEC_LEASE_NS
        self.stopping = stopping
        self.report_ready = report_ready
        self.stage = "prepare"
        self.done = threading.Event()
        self.lost = threading.Event()
        self.thread = threading.Thread(target=self._renew, name="media-heartbeat")

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join()

    def _renew(self) -> None:
        next_ns = self.started_ns + queue.HEARTBEAT_SECONDS * NANOSECONDS
        while not self.done.wait(max(0, next_ns - time.monotonic_ns()) / NANOSECONDS):
            next_ns = time.monotonic_ns()
            if self.stopping.is_set() or next_ns >= self.deadline_ns:
                self.lost.set()
                return
            try:
                if queue.heartbeat(self.engine, self.claim.job_id, self.claim.token) is None:
                    self.lost.set()
                    return
            except Exception:
                logger.warning("Media lease renewal failed")
                self.lost.set()
                return
            self.deadline_ns = next_ns + CODEC_LEASE_NS
            try:
                self.report_ready()
            except OSError:
                logger.warning("Could not refresh media worker readiness")
            next_ns += queue.HEARTBEAT_SECONDS * NANOSECONDS

    def check(self) -> int:
        now = time.monotonic_ns()
        if self.stopping.is_set():
            raise ShutdownRequested
        deadline = self.deadline_ns
        if self.lost.is_set() or now >= deadline:
            raise LeaseLost
        if now >= self.started_ns + ATTEMPT_TIMEOUT_NS:
            raise MediaFailure("LIMIT_EXCEEDED")
        return deadline

    def can_finish(self) -> bool:
        return not (self.stopping.is_set() or self.lost.is_set() or time.monotonic_ns() >= self.deadline_ns)


def _send(connection: socket.socket, message: dict) -> None:
    payload = (json.dumps(message, separators=(",", ":")) + "\n").encode("ascii")
    if len(payload) > MAX_FRAME:
        raise CodecError("Oversized outgoing codec frame")
    connection.sendall(payload)


def _unique_json(items: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate codec field")
        result[key] = value
    return result


def _result(frame: bytes, token: str) -> None:
    try:
        message = json.loads(frame.decode("ascii"), object_pairs_hook=_unique_json)
    except (UnicodeDecodeError, ValueError) as error:
        raise CodecError("Invalid codec frame") from error
    if (
        not isinstance(message, dict) or set(message) != {"type", "claim_token", "status"}
        or message["type"] != "result" or message["claim_token"] != token
        or not isinstance(message["status"], str)
    ):
        raise CodecError("Unexpected codec frame")
    status = message["status"]
    if status in ERRORS:
        raise MediaFailure(ERRORS[status])
    if status != "ok":
        error = CodecError("Codec processing failed")
        error.diagnostic = CODEC_DIAGNOSTICS.get(status, ("codec", "CODEC_PROCESSING_ERROR"))
        raise error


def transcode(lease: Lease, token: UUID, generation: str, ipc: Path = IPC) -> None:
    if ready_generation(ipc) != generation:
        raise CodecError("Codec restarted before work began")
    token = str(token)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(1)
        connection.connect(str(ipc / "control.sock"))
        sent_deadline = lease.check()
        _send(connection, {
            "type": "start", "claim_token": token, "profile": "transcode",
            "lease_deadline_ns": sent_deadline,
        })
        frame = bytearray()
        while True:
            deadline = lease.check()
            readable, _, _ = select.select([connection], [], [], 0.25)
            if readable:
                block = connection.recv(MAX_FRAME + 1 - len(frame))
                if not block:
                    raise CodecError("Codec closed before sending a result")
                frame.extend(block)
                if len(frame) > MAX_FRAME or (len(frame) == MAX_FRAME and b"\n" not in frame):
                    raise CodecError("Oversized codec frame")
                if b"\n" in frame:
                    if frame.count(b"\n") != 1 or not frame.endswith(b"\n"):
                        raise CodecError("Unexpected extra codec data")
                    lease.check()
                    _result(frame, token)
                    return
            if deadline > sent_deadline:
                _send(connection, {"type": "renew", "claim_token": token, "lease_deadline_ns": deadline})
                sent_deadline = deadline


def _read_owned(path: Path, limit: int, owner: int | None = None) -> str:
    fd = os.open(path, FILE_FLAGS)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if owner is None:
            owner = os.getuid()
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
            or not 0 < info.st_size <= limit
        ):
            raise ValueError("Unexpected runtime file")
        return file.read(limit + 1).decode("ascii")


def ready_generation(ipc: Path = IPC, *, marker: str = "ready") -> str | None:
    try:
        value = READY_PATTERN.fullmatch(_read_owned(ipc / marker, 64))
        info = (ipc / "control.sock").lstat()
        if value and stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid():
            if info.st_ino == int(value[1]) and stat.S_IMODE(info.st_mode) == 0o600:
                return value[2]
    except (OSError, ValueError):
        pass
    return None


def validate_scratch(pair: str, scratch: Path = SCRATCH) -> None:
    rows = (line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines())
    matching = [row for row in rows if row[4] == str(scratch)]
    if len(matching) != 1:
        raise RuntimeError("Scratch must be mounted separately")
    row = matching[0]
    separator = row.index("-")
    if (
        row[3] != "/" or row[separator + 1] != "ext4"
        or not re.fullmatch(r"/dev/loop[0-9]+", row[separator + 2])
        or not {"rw", "noexec", "nodev", "nosuid"}.issubset(row[5].split(","))
    ):
        raise RuntimeError("Scratch mount does not meet isolation requirements")
    sectors = Path(f"/sys/dev/block/{row[2]}/size").read_text().strip()
    if sectors != str((2 * 1024**3) // 512):
        raise RuntimeError("Scratch device does not have the expected size")
    limits = os.statvfs(scratch)
    size = limits.f_blocks * limits.f_frsize
    if not 1800 * 1024**2 < size <= 2 * 1024**3:
        raise RuntimeError("Scratch size does not meet isolation requirements")
    info = scratch.lstat()
    if (
        not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid) != (os.getuid(), os.getgid())
        or stat.S_IMODE(info.st_mode) != 0o700
        or _read_owned(scratch / ".clonetube-pair", 128, owner=0) != pair + "\n"
    ):
        raise RuntimeError("Scratch identity does not meet isolation requirements")


@contextmanager
def pair_lock(path: Path, *, create: bool = False) -> Iterator[bool]:
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    if create:
        flags |= os.O_CREAT
    try:
        fd = os.open(path, flags, 0o600)
    except FileNotFoundError:
        yield False
        return
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or (info.st_uid, info.st_gid) != (os.getuid(), os.getgid())
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise RuntimeError("Unexpected codec pair lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def clean_scratch(scratch: Path, ipc: Path) -> bool:
    with pair_lock(ipc / "scratch.lock") as acquired:
        if not acquired:
            return False
        for item in scratch.iterdir():
            if re.fullmatch(UUID_PATTERN, item.name):
                if item.is_symlink() or not item.is_dir():
                    raise RuntimeError("Unexpected object in scratch")
                shutil.rmtree(item)
        return True


def _fetch_source(storage: Storage, lease: Lease, path: Path, size: int) -> None:
    if not 0 < size <= MAX_SOURCE_BYTES:
        raise MediaFailure("LIMIT_EXCEEDED")
    space = os.statvfs(path.parent)
    # Leave room for the maximum output and filesystem metadata.
    if space.f_bavail * space.f_frsize < size + MAX_ARTIFACT_BYTES + 16 * 1024**2:
        raise MediaFailure("LIMIT_EXCEEDED")
    received = 0
    with path.open("xb") as file, storage.read(source_key(lease.claim.video_id)) as chunks:
        for chunk in chunks:
            lease.check()
            received += len(chunk)
            if received > MAX_SOURCE_BYTES:
                raise MediaFailure("LIMIT_EXCEEDED")
            if received > size:
                raise CodecError("Stored original exceeds accepted size")
            file.write(chunk)
    if received != size:
        raise CodecError("Stored original size differs from accepted size")
    path.chmod(0o600)


class _LeaseReader:
    def __init__(self, content, lease: Lease):
        self.content, self.lease = content, lease

    def read(self, size: int, /) -> bytes:
        self.lease.check()
        return self.content.read(size)


def process_attempt(
    engine: Engine, storage: Storage, lease: Lease, generation: str,
    *, scratch: Path = SCRATCH, ipc: Path = IPC,
) -> None:
    claim = lease.claim
    lease.check()
    path = scratch / str(claim.token)
    path.mkdir(mode=0o700)
    output = path / "output"
    output.mkdir(mode=0o700)
    size = queue.source_size(engine, claim)
    if size is None:
        raise LeaseLost
    lease.stage = "download"
    _fetch_source(storage, lease, path / "input", size)
    lease.check()
    lease.stage = "codec"
    transcode(lease, claim.token, generation, ipc)
    lease.check()
    with artifact_directory(path) as attempt_fd:
        output_fd = os.open("output", DIRECTORY_FLAGS, dir_fd=attempt_fd)
        try:
            lease.stage = "validate_artifacts"
            if not apply_demo_thumbnail(engine, claim.video_id, path / "input", output_fd):
                raise MediaFailure("PROCESSING_ERROR")
            result = inspect_artifacts(output_fd)
            lease.stage = "upload_artifacts"
            prefix = f"attempts/{claim.video_id}/{claim.token}"
            for artifact in result.files:
                lease.check()
                with read_artifact(output_fd, artifact.name) as (source, info):
                    if info.st_size != artifact.size:
                        raise CodecError("Artifact size changed before upload")
                    key = f"{prefix}/{artifact.name}"
                    storage.upload(key, _LeaseReader(source, lease), artifact.content_type)
                lease.check()
                if storage.stat(key).size != artifact.size:
                    raise CodecError("Uploaded artifact size differs from expected size")
        finally:
            os.close(output_fd)
    lease.check()
    lease.stage = "publish"
    try:
        if not queue.publish_claim(engine, claim, result.duration_ms, result.variants):
            raise LeaseLost
    except SQLAlchemyError:
        if not queue.is_published(engine, claim):
            raise


def finish_failed_attempt(engine: Engine, claim: queue.Claim, code: str | None) -> None:
    try:
        if code:
            queue.fail_claim(engine, claim, code)
        else:
            queue.retry_claim(engine, claim.job_id, claim.token)
    except SQLAlchemyError:
        logger.warning("Failed to record media result; the queue will recover the lease")


def log_attempt_failure(lease: Lease, reason: str, *, stage: str | None = None) -> None:
    claim = lease.claim
    logger.warning("%s", json.dumps({
        "event": "media_attempt_failed",
        "video_id": str(claim.video_id),
        "job_id": str(claim.job_id),
        "attempt": claim.attempt,
        "stage": stage or lease.stage,
        "reason": reason,
    }))


def run_attempt(
    engine: Engine, storage: Storage, claim: queue.Claim, started_ns: int,
    generation: str, stopping: threading.Event, report_ready: Callable[[], None],
) -> None:
    with Lease(engine, claim, started_ns, stopping, report_ready) as lease:
        try:
            process_attempt(engine, storage, lease, generation)
        except (LeaseLost, ShutdownRequested):
            logger.info("Media attempt stopped before publication")
        except (MediaFailure, ArtifactLimitExceeded) as error:
            code = error.code if isinstance(error, MediaFailure) else "LIMIT_EXCEEDED"
            log_attempt_failure(lease, code)
            if lease.can_finish():
                finish_failed_attempt(engine, claim, code)
        except OSError as error:
            code = "LIMIT_EXCEEDED" if error.errno in (errno.ENOSPC, errno.EDQUOT) else None
            log_attempt_failure(lease, code or "IO_ERROR")
            if lease.can_finish():
                finish_failed_attempt(engine, claim, code)
        except Exception as error:
            # Storage and database failures leave unconfirmed prefixes to the sweeper.
            if isinstance(error, CodecError):
                stage, reason = error.diagnostic
                log_attempt_failure(lease, reason, stage=stage if lease.stage == "codec" else None)
            else:
                log_attempt_failure(lease, "PROCESSING_ERROR")
            if lease.can_finish():
                finish_failed_attempt(engine, claim, None)
