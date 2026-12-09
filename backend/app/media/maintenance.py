"""Bounded recovery and object cleanup using the primary database."""

import logging
import re
import time
from datetime import datetime, timedelta
from threading import Event
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.channels.image_repository import IMAGE_COLUMNS
from app.media.storage import S3Storage
from app.media.upload_repository import expire_stalled_uploads
from app.videos.management import purge_deleted_video
from app.videos.views import purge_expired_views


logger = logging.getLogger(__name__)
SWEEP_SECONDS = 600
ORPHAN_AGE = timedelta(hours=2)
BATCH_SIZE = 200
METADATA_BATCH_SIZE = 50
SWEEP_LOCK = 0x434C4F4E45545542

UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
ATTEMPT_KEY = re.compile(rf"attempts/({UUID_PATTERN})/({UUID_PATTERN})/.+")
ORIGINAL_KEY = re.compile(rf"originals/({UUID_PATTERN})/source")
CHANNEL_KEY = re.compile(rf"channels/({UUID_PATTERN})/(avatar|banner)/({UUID_PATTERN})\.jpg")


def _orphan(engine: Engine, key: str, modified_at: datetime) -> bool:
    channel = CHANNEL_KEY.fullmatch(key)
    if channel:
        column = IMAGE_COLUMNS[channel[2]]
        with engine.begin() as connection:
            # Wait for an in-flight publication to commit before checking its pointer.
            current = connection.execute(text(f"""
                SELECT {column} FROM public.channels WHERE id = :channel FOR SHARE
            """), {"channel": UUID(channel[1])}).scalar_one_or_none()
            now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
            # A new CAS for this UUID cannot start after its one-minute deadline.
            return current != UUID(channel[3]) and now - modified_at >= ORPHAN_AGE
    attempt = ATTEMPT_KEY.fullmatch(key)
    original = ORIGINAL_KEY.fullmatch(key)
    if not attempt and not original:
        return False
    video = UUID((attempt or original)[1])
    with engine.begin() as connection:
        if attempt:
            # The publication transaction locks the job before the video.
            job = connection.execute(
                text("""
                    SELECT state, claim_token, lease_until FROM public.video_processing_jobs
                    WHERE video_id = :video FOR UPDATE
                """),
                {"video": video},
            ).mappings().one_or_none()
        record = connection.execute(
            text("""
                SELECT published_token, status, source_bytes FROM public.videos
                WHERE id = :video FOR UPDATE
            """),
            {"video": video},
        ).mappings().one_or_none()
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        if now - modified_at < ORPHAN_AGE:
            return False
        if record is not None and record["status"] == "DELETED":
            return True
        if original:
            return record is not None and record["status"] != "UPLOADING" and record["source_bytes"] is None
        token = UUID(attempt[2])
        if record is not None and record["published_token"] == token:
            return False
        return not (
            job is not None and job["state"] == "RUNNING" and job["claim_token"] == token
            and job["lease_until"] > now
        )


class Maintenance:
    def __init__(self, engine: Engine, storage: S3Storage, stopping: Event):
        self.engine = engine
        self.storage = storage
        self.stopping = stopping
        self.cursors = {"originals/": "", "attempts/": "", "channels/": ""}

    def sweep(self) -> None:
        with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as lock:
            acquired = lock.execute(text("SELECT pg_try_advisory_lock(:id)"), {"id": SWEEP_LOCK}).scalar_one()
            if not acquired:
                return
            try:
                expire_stalled_uploads(self.engine)
                with self.engine.begin() as connection:
                    purge_expired_views(connection)
                for _ in range(METADATA_BATCH_SIZE):
                    if self.stopping.is_set():
                        return
                    with self.engine.begin() as connection:
                        if not purge_deleted_video(connection):
                            break
                for prefix, cursor in self.cursors.items():
                    objects = self.storage.list_batch(prefix, cursor, BATCH_SIZE)
                    for item in objects:
                        if self.stopping.is_set():
                            return
                        if _orphan(self.engine, item.key, item.modified_at):
                            self.storage.delete(item.key)
                        self.cursors[prefix] = item.key
                    self.cursors[prefix] = objects[-1].key if len(objects) == BATCH_SIZE else ""
            finally:
                try:
                    lock.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": SWEEP_LOCK})
                except Exception:
                    # Do not send a connection possibly holding the session lock back to the pool.
                    lock.invalidate()
                    raise

    def run(self) -> None:
        while not self.stopping.is_set():
            start = time.monotonic()
            try:
                self.sweep()
            except Exception as error:
                logger.warning("Media housekeeping failed (%s)", type(error).__name__)
            self.stopping.wait(max(0, SWEEP_SECONDS - (time.monotonic() - start)))
