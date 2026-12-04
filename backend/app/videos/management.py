"""Transactions for owner-side video changes and access grants."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.videos.repository import OWNED_VIDEOS, get_studio_video, lock_owned_video


DELETE_ATTEMPTS = 3


class VideoNotFound(Exception):
    pass


class GrantConflict(Exception):
    pass


class DeleteUnavailable(Exception):
    pass


class _JobAppeared(Exception):
    """Retry DELETE from the job lock after rolling back the video lock."""


def update_video(
    connection: Connection, video_id: UUID, owner_id: UUID, *,
    title: str | None = None, description: str | None = None, visibility: str | None = None,
) -> dict:
    current = lock_owned_video(connection, video_id, owner_id)
    if current is None:
        raise VideoNotFound
    parameters = dict(video_id=video_id, title=title, description=description, visibility=visibility)
    if visibility is not None and visibility != current["visibility"]:
        connection.execute(
            text("DELETE FROM public.video_access_grants WHERE video_id = :video_id"), parameters,
        )
    connection.execute(text("""
        UPDATE public.videos
        SET title = coalesce(:title, title), description = coalesce(:description, description),
            visibility = coalesce(:visibility, visibility)
        WHERE id = :video_id
    """), parameters)
    return get_studio_video(connection, video_id, owner_id)


def delete_video(engine: Engine, video_id: UUID, owner_id: UUID) -> None:
    parameters = dict(video_id=video_id, owner_id=owner_id)
    with engine.connect() as connection:
        owns_video = connection.execute(
            text(f"SELECT v.id {OWNED_VIDEOS} AND v.id = :video_id"), parameters,
        ).scalar_one_or_none()
    if owns_video is None:
        raise VideoNotFound

    for _ in range(DELETE_ATTEMPTS):
        try:
            with engine.begin() as connection:
                _delete_video(connection, video_id, owner_id)
            return
        except _JobAppeared:
            continue
    raise DeleteUnavailable


def _delete_video(connection: Connection, video_id: UUID, owner_id: UUID) -> None:
    parameters = {"video_id": video_id}
    job = connection.execute(text("""
        SELECT id FROM public.video_processing_jobs WHERE video_id = :video_id FOR UPDATE
    """), parameters).scalar_one_or_none()
    video = lock_owned_video(connection, video_id, owner_id, include_deleted=True)
    if video is None:
        raise VideoNotFound
    if video["deleted_at"] is not None:
        return

    if job is None:
        # An upload can insert its first job while DELETE waits for the video lock.
        if connection.execute(text("""
            SELECT EXISTS (SELECT 1 FROM public.video_processing_jobs WHERE video_id = :video_id)
        """), parameters).scalar_one():
            raise _JobAppeared
    else:
        connection.execute(
            text("DELETE FROM public.video_processing_jobs WHERE id = :id"), {"id": job},
        )

    connection.execute(text("""
        UPDATE public.videos
        SET status = 'DELETED', deleted_at = clock_timestamp(),
            title = 'Удалённое видео', description = '',
            upload_token = NULL, upload_expires_at = NULL,
            published_token = NULL, source_bytes = NULL, duration_ms = NULL, failure_code = NULL
        WHERE id = :video_id
    """), parameters)


def purge_deleted_video(connection: Connection) -> bool:
    """Remove a single video's dependent metadata and retain its audit references."""
    video_id = connection.execute(text("""
        SELECT v.id FROM public.videos AS v
        WHERE v.deleted_at IS NOT NULL AND v.metadata_purged_at IS NULL AND v.status = 'DELETED'
          AND NOT EXISTS (SELECT 1 FROM public.video_processing_jobs AS j WHERE j.video_id = v.id)
        ORDER BY v.deleted_at, v.id
        LIMIT 1 FOR UPDATE OF v SKIP LOCKED
    """)).scalar_one_or_none()
    if video_id is None:
        return False
    parameters = {"video_id": video_id}
    # The job check uses a fresh snapshot without taking a job lock after the video.
    if connection.execute(text("""
        SELECT EXISTS (SELECT 1 FROM public.video_processing_jobs WHERE video_id = :video_id)
    """), parameters).scalar_one():
        return False

    connection.execute(text("""
        SELECT p.id FROM public.playlists AS p
        WHERE EXISTS (
            SELECT 1 FROM public.playlist_items AS i WHERE i.video_id = :video_id AND i.playlist_id = p.id
        )
        ORDER BY p.id FOR UPDATE OF p
    """), parameters).all()
    for table in ("playlist_items", "video_access_grants", "video_variants", "video_reactions", "comments"):
        connection.execute(text(f"DELETE FROM public.{table} WHERE video_id = :video_id"), parameters)

    connection.execute(text("""
        SELECT id FROM public.reports WHERE video_id = :video_id ORDER BY id FOR UPDATE
    """), parameters).all()
    connection.execute(text("""
        UPDATE public.reports SET description = NULL WHERE video_id = :video_id AND description IS NOT NULL
    """), parameters)
    connection.execute(text("""
        UPDATE public.videos SET metadata_purged_at = greatest(clock_timestamp(), deleted_at)
        WHERE id = :video_id
    """), parameters)
    return True


def list_grants(
    connection: Connection, video_id: UUID, owner_id: UUID, limit: int,
    after: tuple[datetime, UUID] | None,
) -> list[dict]:
    parameters = dict(video_id=video_id, owner_id=owner_id, limit=limit)
    cursor_condition = ""
    if after is not None:
        cursor_condition = "AND (g.created_at, g.user_id) < (:after_time, :after_id)"
        parameters.update(after_time=after[0], after_id=after[1])
    rows = connection.execute(text(f"""
        WITH owned AS (
            SELECT v.id, v.visibility {OWNED_VIDEOS}
            AND v.id = :video_id AND v.deleted_at IS NULL
        )
        SELECT page.* FROM owned
        LEFT JOIN LATERAL (
            SELECT u.username, g.created_at, g.user_id
            FROM public.video_access_grants AS g
            JOIN public.users AS u ON u.id = g.user_id
            WHERE g.video_id = owned.id AND owned.visibility = 'PRIVATE' {cursor_condition}
            ORDER BY g.created_at DESC, g.user_id DESC
            LIMIT :limit
        ) AS page ON true
        ORDER BY page.created_at DESC, page.user_id DESC
    """), parameters).mappings().all()
    if not rows:
        raise VideoNotFound
    return [dict(row) for row in rows if row["user_id"] is not None]


def set_grant(
    connection: Connection, video_id: UUID, owner_id: UUID, username: str, *, grant: bool,
) -> None:
    video = lock_owned_video(connection, video_id, owner_id)
    if video is None:
        raise VideoNotFound
    if video["visibility"] != "PRIVATE":
        raise GrantConflict
    recipient = connection.execute(
        text("SELECT id FROM public.users WHERE username = :username"), {"username": username},
    ).scalar_one_or_none()
    if recipient is None:
        raise VideoNotFound
    if recipient == owner_id:
        raise GrantConflict
    statement = (
        """
        INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:video_id, :user_id)
        ON CONFLICT (video_id, user_id) DO NOTHING
        """ if grant else
        "DELETE FROM public.video_access_grants WHERE video_id = :video_id AND user_id = :user_id"
    )
    connection.execute(text(statement), dict(video_id=video_id, user_id=recipient))
