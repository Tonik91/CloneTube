"""Short PostgreSQL transactions for an original's upload slot."""

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine


VideoLookup = Callable[[Connection, UUID, UUID], Mapping[str, Any] | None]


class UploadNotFound(Exception):
    pass


class UploadConflict(Exception):
    pass


def source_key(video_id: UUID) -> str:
    return f"originals/{video_id}/source"


def reserve_source(
    engine: Engine, lock_owned_video: VideoLookup, video_id: UUID, owner_id: UUID, token: UUID,
    *, on_reserved: Callable[[Connection, UUID], None] | None = None,
) -> float:
    with engine.begin() as connection:
        remaining = reserve_upload_slot(connection, lock_owned_video, video_id, owner_id, token, on_reserved=on_reserved)
    if remaining is None:
        raise UploadConflict
    return remaining


def reserve_upload_slot(
    connection: Connection, lock_owned_video: VideoLookup, video_id: UUID, owner_id: UUID, token: UUID,
    *, on_reserved: Callable[[Connection, UUID], None] | None = None,
) -> float | None:
    if lock_owned_video(connection, video_id, owner_id) is None:
        raise UploadNotFound
    remaining = connection.execute(
        text("""
            UPDATE public.videos SET upload_token = :token
            WHERE id = :id AND status = 'UPLOADING' AND upload_token IS NULL
              AND upload_expires_at > clock_timestamp()
            RETURNING extract(epoch FROM upload_expires_at - clock_timestamp())
        """),
        {"id": video_id, "token": token},
    ).scalar_one_or_none()
    if remaining is None:
        connection.execute(
            text("""
                UPDATE public.videos
                SET status = 'FAILED', failure_code = 'UPLOAD_EXPIRED',
                    upload_token = NULL, upload_expires_at = NULL
                WHERE id = :id AND status = 'UPLOADING'
                  AND upload_expires_at <= clock_timestamp()
            """),
            {"id": video_id},
        )
        return None
    if on_reserved is not None:
        on_reserved(connection, video_id)
    return float(remaining)


def queue_source(
    engine: Engine,
    get_studio_video: VideoLookup,
    video_id: UUID,
    owner_id: UUID,
    token: UUID,
    size: int,
) -> Mapping[str, Any]:
    with engine.begin() as connection:
        _lock_reserved_slot(connection, video_id, token)
        accepted = connection.execute(
            text("""
                UPDATE public.videos
                SET status = 'QUEUED', source_bytes = :size,
                    upload_token = NULL, upload_expires_at = NULL
                WHERE id = :id AND status = 'UPLOADING' AND upload_token = :token
                  AND upload_expires_at > clock_timestamp()
                RETURNING id
            """),
            {"id": video_id, "token": token, "size": size},
        ).scalar_one_or_none()
        if accepted is None:
            raise UploadConflict
        connection.execute(
            text("""
                INSERT INTO public.video_processing_jobs (id, video_id, state, available_at)
                VALUES (:id, :video_id, 'WAITING', clock_timestamp())
            """),
            {"id": uuid4(), "video_id": video_id},
        )
        video = get_studio_video(connection, video_id, owner_id)
        if video is None:
            raise UploadNotFound
        return video


def fail_source(engine: Engine, video_id: UUID, token: UUID, code: str) -> None:
    with engine.begin() as connection:
        _lock_reserved_slot(connection, video_id, token)
        connection.execute(
            text("""
                UPDATE public.videos
                SET status = 'FAILED',
                    failure_code = CASE WHEN upload_expires_at <= clock_timestamp()
                                        THEN 'UPLOAD_EXPIRED' ELSE :code END,
                    upload_token = NULL, upload_expires_at = NULL
                WHERE id = :id AND status = 'UPLOADING' AND upload_token = :token
            """),
            {"id": video_id, "token": token, "code": code},
        )


def _lock_reserved_slot(connection: Connection, video_id: UUID, token: UUID) -> None:
    slot = connection.execute(
        text("""
            SELECT id FROM public.videos WHERE id = :id AND upload_token = :token
            FOR UPDATE
        """),
        {"id": video_id, "token": token},
    ).scalar_one_or_none()
    if slot is None and connection.execute(
        text("SELECT 1 FROM public.videos WHERE id = :id AND deleted_at IS NOT NULL"),
        {"id": video_id},
    ).scalar_one_or_none() is not None:
        raise UploadNotFound


def expire_stalled_uploads(engine: Engine, *, batch_size: int = 50) -> int:
    """Recover expired cards, including reservations left by an API crash."""
    with engine.begin() as connection:
        return connection.execute(
            text("""
                WITH expired AS (
                    SELECT id FROM public.videos
                    WHERE status = 'UPLOADING' AND upload_expires_at <= statement_timestamp()
                    ORDER BY upload_expires_at, id LIMIT :limit
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE public.videos AS video
                SET status = 'FAILED', failure_code = 'UPLOAD_EXPIRED',
                    upload_token = NULL, upload_expires_at = NULL
                FROM expired WHERE video.id = expired.id
            """),
            {"limit": batch_size},
        ).rowcount
