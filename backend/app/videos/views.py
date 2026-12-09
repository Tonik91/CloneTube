"""Qualified views and the rolling PostgreSQL deduplication window."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.videos.repository import get_watchable_video


MAX_PLAYED_MS = 30_000


class ViewUnavailable(Exception):
    pass


class ViewBelowThreshold(Exception):
    pass


@dataclass(frozen=True)
class ViewResult:
    counted: bool
    views_count: str


def view_threshold(duration_ms: int) -> int:
    return min(MAX_PLAYED_MS, (duration_ms + 1) // 2)


def register_view(
    connection: Connection, video_id: UUID, user_id: UUID | None, guest: bytes | None, played_ms: int,
    *, now: datetime | None = None,
) -> ViewResult | None:
    if get_watchable_video(connection, video_id, user_id, lock_counter=True) is None:
        raise ViewUnavailable
    # A grant may have changed while waiting for the row lock. Read a fresh snapshot.
    video = get_watchable_video(connection, video_id, user_id)
    if video is None:
        raise ViewUnavailable
    if played_ms < view_threshold(video["duration_ms"]):
        raise ViewBelowThreshold
    if user_id is not None:
        viewer_key = sha256(b"user:" + user_id.bytes).digest()
    elif guest is not None:
        viewer_key = sha256(b"guest:" + guest).digest()
    else:
        return None

    accepted = connection.execute(text("""
        INSERT INTO public.video_views AS previous (video_id, viewer_key, counted_at)
        VALUES (:video, :viewer, COALESCE(:now, clock_timestamp()))
        ON CONFLICT (video_id, viewer_key) DO UPDATE SET counted_at = EXCLUDED.counted_at
        WHERE previous.counted_at <= EXCLUDED.counted_at - INTERVAL '24 hours'
        RETURNING 1
    """), {"video": video_id, "viewer": viewer_key, "now": now}).scalar_one_or_none()
    if accepted is None:
        return ViewResult(False, str(video["views_count"]))

    count = connection.execute(text("""
        UPDATE public.videos SET views_count = views_count + 1
        WHERE id = :video_id RETURNING views_count
    """), {"video_id": video_id}).scalar_one()
    return ViewResult(True, str(count))


def purge_expired_views(connection: Connection, *, now: datetime | None = None) -> int:
    # Skip in-flight refreshes. Locks on selected records prevent deleting a fresh view.
    return connection.execute(text("""
        WITH expired AS (
            SELECT video_id, viewer_key FROM public.video_views
            WHERE counted_at < COALESCE(:now, statement_timestamp()) - INTERVAL '48 hours'
            ORDER BY counted_at
            LIMIT 10000 FOR UPDATE SKIP LOCKED
        )
        DELETE FROM public.video_views AS views USING expired
        WHERE views.video_id = expired.video_id AND views.viewer_key = expired.viewer_key
    """), {"now": now}).rowcount
