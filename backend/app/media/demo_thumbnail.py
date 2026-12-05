"""Apply a privately bound demo JPEG before a video attempt is published."""

from hashlib import file_digest
import os
from pathlib import Path
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine


def apply_demo_thumbnail(engine: Engine, video_id: UUID, source: Path, output_fd: int) -> bool:
    with engine.connect() as connection:
        poster = connection.execute(text("""
            SELECT source_sha, jpeg FROM clonetube_demo.thumbnails WHERE video_id = :id
        """), {"id": video_id}).one_or_none()
    if poster is None:
        return True

    with source.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != poster.source_sha:
            return False

    # Replace the directory entry without opening or truncating codec output.
    name = "thumbnail.jpg"
    os.unlink(name, dir_fd=output_fd)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    descriptor = os.open(name, flags, 0o600, dir_fd=output_fd)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(poster.jpeg)
    return True
