"""PostgreSQL delivery and retry operations for the media controller."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine


LEASE_SECONDS = 90
HEARTBEAT_SECONDS = 20
RETRY_SECONDS = (10, 60)
MAX_ATTEMPTS = len(RETRY_SECONDS) + 1


class QueueStateError(RuntimeError):
    """A job and its video have inconsistent states."""


class _LeaseLost(Exception):
    pass


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    video_id: UUID
    token: UUID
    attempt: int
    lease_until: datetime


@dataclass(frozen=True)
class Variant:
    label: str
    width: int
    height: int
    bandwidth_bps: int
    segment_count: int


def source_size(engine: Engine, claim: Claim) -> int | None:
    with engine.connect() as connection:
        return connection.execute(
            text("""
                SELECT video.source_bytes
                FROM public.video_processing_jobs AS job
                JOIN public.videos AS video ON video.id = job.video_id
                WHERE job.id = :id AND job.claim_token = :token AND job.state = 'RUNNING'
                  AND job.lease_until > clock_timestamp() AND video.status = 'PROCESSING'
            """),
            {"id": claim.job_id, "token": claim.token},
        ).scalar_one_or_none()


def fail_claim(engine: Engine, claim: Claim, code: str) -> bool:
    if code not in ("INVALID_MEDIA", "LIMIT_EXCEEDED"):
        raise ValueError("Expected a terminal media error code")
    return _finish_claim(engine, claim, code, None, ())


def publish_claim(engine: Engine, claim: Claim, duration_ms: int, variants: tuple[Variant, ...]) -> bool:
    if not variants or not 0 < duration_ms <= 600_000:
        raise ValueError("Expected validated runtime and variants")
    return _finish_claim(engine, claim, None, duration_ms, variants)


def is_published(engine: Engine, claim: Claim) -> bool:
    """Read authoritative state after an uncertain response to publication."""
    with engine.connect() as connection:
        return connection.execute(
            text("""
                SELECT 1 FROM public.video_processing_jobs AS job
                JOIN public.videos AS video ON video.id = job.video_id
                WHERE job.id = :id AND job.state = 'DONE'
                  AND video.status = 'READY' AND video.published_token = :token
            """),
            {"id": claim.job_id, "token": claim.token},
        ).scalar_one_or_none() is not None


def _finish_claim(
    engine: Engine, claim: Claim, failure: str | None,
    duration_ms: int | None, variants: tuple[Variant, ...],
) -> bool:
    identity = {"id": claim.job_id, "token": claim.token, "video": claim.video_id}
    try:
        with engine.begin() as connection:
            owner = connection.execute(
                text("""
                    SELECT id FROM public.video_processing_jobs
                    WHERE id = :id AND video_id = :video AND state = 'RUNNING'
                      AND claim_token = :token AND lease_until > clock_timestamp()
                    FOR UPDATE
                """), identity,
            ).scalar_one_or_none()
            if owner is None:
                return False
            video = connection.execute(
                text("""
                    UPDATE public.videos
                    SET status = :status, failure_code = :failure, duration_ms = :duration,
                        published_token = :published
                    WHERE id = :video AND status = 'PROCESSING'
                    RETURNING id
                """),
                {
                    "video": claim.video_id, "status": "FAILED" if failure else "READY",
                    "failure": failure, "duration": duration_ms,
                    "published": None if failure else claim.token,
                },
            ).scalar_one_or_none()
            if video is None:
                raise QueueStateError("Video is missing or in an unexpected processing state")
            if variants:
                connection.execute(
                    text("""
                        INSERT INTO public.video_variants
                            (video_id, label, width, height, bandwidth_bps, segment_count)
                        VALUES (:video, :label, :width, :height, :bandwidth, :segments)
                    """),
                    [
                        {
                            "video": claim.video_id, "label": item.label, "width": item.width,
                            "height": item.height, "bandwidth": item.bandwidth_bps,
                            "segments": item.segment_count,
                        }
                        for item in variants
                    ],
                )
            finished = connection.execute(
                text("""
                    UPDATE public.video_processing_jobs
                    SET state = :state, claim_token = NULL, lease_until = NULL
                    WHERE id = :id AND state = 'RUNNING' AND claim_token = :token
                      AND lease_until > clock_timestamp()
                    RETURNING id
                """),
                {**identity, "state": "DEAD" if failure else "DONE"},
            ).scalar_one_or_none()
            if finished is None:
                raise _LeaseLost
    except _LeaseLost:
        return False
    return True


def claim_next(engine: Engine) -> Claim | None:
    """Claim the first available job when the codec is ready for new work."""
    with engine.begin() as connection:
        row = connection.execute(
            text("""
                SELECT id, video_id FROM public.video_processing_jobs
                WHERE state = 'WAITING' AND available_at <= statement_timestamp()
                  AND attempt < :max_attempts
                ORDER BY available_at, id LIMIT 1
                FOR UPDATE SKIP LOCKED
            """),
            {"max_attempts": MAX_ATTEMPTS},
        ).mappings().one_or_none()
        if row is None:
            return None
        token = uuid4()
        attempt, lease_until = connection.execute(
            text("""
                UPDATE public.video_processing_jobs
                SET state = 'RUNNING', attempt = attempt + 1, claim_token = :token,
                    lease_until = clock_timestamp() + make_interval(secs => :seconds)
                WHERE id = :id
                RETURNING attempt, lease_until
            """),
            {"id": row["id"], "token": token, "seconds": LEASE_SECONDS},
        ).one()
        _move_video(connection, row["video_id"], "QUEUED", "PROCESSING")
        return Claim(row["id"], row["video_id"], token, attempt, lease_until)


def heartbeat(engine: Engine, job_id: UUID, token: UUID) -> datetime | None:
    with engine.begin() as connection:
        connection.execute(
            text("SELECT id FROM public.video_processing_jobs WHERE id = :id FOR UPDATE"),
            {"id": job_id},
        )
        return connection.execute(
            text("""
                UPDATE public.video_processing_jobs
                SET lease_until = clock_timestamp() + make_interval(secs => :seconds)
                WHERE id = :id AND state = 'RUNNING' AND claim_token = :token
                  AND lease_until > clock_timestamp()
                RETURNING lease_until
            """),
            {"id": job_id, "token": token, "seconds": LEASE_SECONDS},
        ).scalar_one_or_none()


def retry_claim(engine: Engine, job_id: UUID, token: UUID) -> bool:
    """Report a transient failure if this attempt still owns the job."""
    try:
        with engine.begin() as connection:
            row = connection.execute(
                text("""
                    SELECT id, video_id, claim_token, attempt FROM public.video_processing_jobs
                    WHERE id = :id AND state = 'RUNNING' AND claim_token = :token
                      AND lease_until > clock_timestamp()
                    FOR UPDATE
                """),
                {"id": job_id, "token": token},
            ).mappings().one_or_none()
            if row is None:
                return False
            _schedule_retry(connection, row, expired=False)
    except _LeaseLost:
        return False
    return True


def recover_expired_claims(engine: Engine, *, batch_size: int = 50) -> int:
    """Reschedule or terminate expired jobs independently of active workers."""
    for count in range(batch_size):
        with engine.begin() as connection:
            row = connection.execute(
                text("""
                    SELECT id, video_id, claim_token, attempt FROM public.video_processing_jobs
                    WHERE state = 'RUNNING' AND lease_until <= statement_timestamp()
                    ORDER BY lease_until, id LIMIT 1
                    FOR UPDATE SKIP LOCKED
                """)
            ).mappings().one_or_none()
            if row is None:
                return count
            _schedule_retry(connection, row, expired=True)
    return batch_size


def _schedule_retry(connection: Connection, row: Mapping[str, Any], *, expired: bool) -> None:
    attempt = row["attempt"]
    exhausted = attempt >= MAX_ATTEMPTS
    if exhausted:
        _move_video(connection, row["video_id"], "PROCESSING", "FAILED", "PROCESSING_ERROR")
    else:
        _move_video(connection, row["video_id"], "PROCESSING", "QUEUED")
    job = connection.execute(
        text("""
            UPDATE public.video_processing_jobs
            SET state = :state, claim_token = NULL, lease_until = NULL,
                available_at = clock_timestamp() + make_interval(secs => :delay)
            WHERE id = :id AND state = 'RUNNING' AND claim_token = :token
              AND (lease_until <= clock_timestamp()) = :expired
            RETURNING id
        """),
        {
            "id": row["id"],
            "token": row["claim_token"],
            "state": "DEAD" if exhausted else "WAITING",
            "delay": 0 if exhausted else RETRY_SECONDS[attempt - 1],
            "expired": expired,
        },
    ).scalar_one_or_none()
    if job is None:
        raise _LeaseLost


def _move_video(
    connection: Connection, video_id: UUID, previous: str, new: str, failure: str | None = None
) -> None:
    changed = connection.execute(
        text("""
            UPDATE public.videos SET status = :new, failure_code = :failure
            WHERE id = :id AND status = :previous
            RETURNING id
        """),
        {"id": video_id, "previous": previous, "new": new, "failure": failure},
    ).scalar_one_or_none()
    if changed is None:
        raise QueueStateError("Video is missing or in an unexpected processing state")
