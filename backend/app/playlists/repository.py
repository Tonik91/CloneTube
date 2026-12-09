"""Read and mutate playlists in PostgreSQL using the shared video access policy."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.videos.repository import CAN_WATCH, VIDEO_WITH_CHANNEL


PLAYLIST_FIELDS = "id, channel_id, title, description, visibility, created_at"
CAN_READ = "(p.visibility = 'PUBLIC' OR owner.user_id = :viewer_id)"


class PlaylistNotFound(Exception):
    pass


def list_playlists(
    connection: Connection, username: str, viewer_id: UUID | None,
    limit: int, after: tuple[datetime, UUID] | None,
) -> list[dict]:
    parameters = dict(username=username, viewer_id=viewer_id, limit=limit)
    after_filter = ""
    if after is not None:
        after_filter = "AND (p.created_at, p.id) < (:after_time, :after_id)"
        parameters.update(after_time=after[0], after_id=after[1])

    rows = connection.execute(text(f"""
        SELECT page.*
        FROM public.users AS u
        JOIN public.channels AS owner ON owner.user_id = u.id
        LEFT JOIN LATERAL (
            SELECT {PLAYLIST_FIELDS}
            FROM public.playlists AS p
            WHERE p.channel_id = owner.id AND {CAN_READ} {after_filter}
            ORDER BY p.created_at DESC, p.id DESC
            LIMIT :limit
        ) AS page ON true
        WHERE u.username = :username
        ORDER BY page.created_at DESC, page.id DESC
    """), parameters).mappings().all()
    if not rows:
        raise PlaylistNotFound
    return [dict(row) for row in rows if row["id"] is not None]


def get_playlist(connection: Connection, playlist_id: UUID, viewer_id: UUID | None) -> dict:
    row = connection.execute(text("""
        SELECT p.id, p.channel_id, p.title, p.description, p.visibility, p.created_at
        FROM public.playlists AS p
        JOIN public.channels AS owner ON owner.id = p.channel_id
        WHERE p.id = :playlist_id AND
              (p.visibility = 'PUBLIC' OR owner.user_id = :viewer_id)
    """), dict(playlist_id=playlist_id, viewer_id=viewer_id)).mappings().one_or_none()
    if row is None:
        raise PlaylistNotFound
    return dict(row)


def list_items(
    connection: Connection, playlist_id: UUID, viewer_id: UUID | None,
    limit: int, anchor: UUID | None,
) -> tuple[list[UUID], list[dict]]:
    # Both the visible revision and the page must use the same fresh ACL snapshot.
    row = connection.execute(text(f"""
        WITH allowed AS (
            SELECT p.id
            FROM public.playlists AS p
            JOIN public.channels AS owner ON owner.id = p.channel_id
            WHERE p.id = :playlist_id AND {CAN_READ}
        ), visible AS MATERIALIZED (
            SELECT v.id, pi.position
            {VIDEO_WITH_CHANNEL}
            JOIN public.playlist_items AS pi ON pi.video_id = v.id
            JOIN allowed AS p ON p.id = pi.playlist_id
            WHERE {CAN_WATCH}
        ), page AS (
            SELECT v.id, v.channel_id, c.display_name AS channel_name,
                   u.username AS channel_username, v.title, v.visibility,
                   v.duration_ms, v.views_count::text AS views_count, v.created_at, visible.position
            FROM visible
            JOIN public.videos AS v ON v.id = visible.id
            JOIN public.channels AS c ON c.id = v.channel_id
            JOIN public.users AS u ON u.id = c.user_id
            WHERE visible.position > CASE WHEN CAST(:anchor AS uuid) IS NULL THEN 0
                ELSE (SELECT position FROM visible WHERE id = :anchor) END
            ORDER BY visible.position
            LIMIT :limit
        )
        SELECT ARRAY(SELECT id FROM visible ORDER BY position) AS visible_ids,
               COALESCE(
                   (SELECT jsonb_agg(to_jsonb(page) - 'position' ORDER BY page.position) FROM page),
                   '[]'::jsonb
               ) AS items
        FROM allowed
    """), dict(playlist_id=playlist_id, viewer_id=viewer_id, limit=limit, anchor=anchor)).mappings().one_or_none()
    if row is None:
        raise PlaylistNotFound
    return row["visible_ids"], row["items"]


def create_playlist(
    connection: Connection, owner_id: UUID, title: str, description: str, visibility: str,
    *, entity_id: UUID | None = None,
) -> dict:
    row = connection.execute(text(f"""
        INSERT INTO public.playlists (id, channel_id, title, description, visibility)
        SELECT COALESCE(CAST(:entity_id AS uuid), gen_random_uuid()), id, :title, :description, :visibility
        FROM public.channels WHERE user_id = :owner_id
        RETURNING {PLAYLIST_FIELDS}
    """), dict(owner_id=owner_id, title=title, description=description, visibility=visibility,
               entity_id=entity_id)).mappings().one()
    return dict(row)


def lock_owned_playlist(connection: Connection, playlist_id: UUID, owner_id: UUID) -> None:
    locked = connection.execute(text("""
        SELECT p.id
        FROM public.playlists AS p
        JOIN public.channels AS c ON c.id = p.channel_id
        WHERE p.id = :playlist_id AND c.user_id = :owner_id
        FOR UPDATE OF p
    """), dict(playlist_id=playlist_id, owner_id=owner_id)).scalar_one_or_none()
    if locked is None:
        raise PlaylistNotFound


def update_playlist(
    connection: Connection, playlist_id: UUID, owner_id: UUID, *,
    title: str | None = None, description: str | None = None, visibility: str | None = None,
) -> dict:
    lock_owned_playlist(connection, playlist_id, owner_id)
    row = connection.execute(text(f"""
        UPDATE public.playlists
        SET title = COALESCE(:title, title),
            description = COALESCE(:description, description),
            visibility = COALESCE(:visibility, visibility)
        WHERE id = :playlist_id
        RETURNING {PLAYLIST_FIELDS}
    """), dict(playlist_id=playlist_id, title=title, description=description, visibility=visibility)).mappings().one()
    return dict(row)


def delete_playlist(connection: Connection, playlist_id: UUID, owner_id: UUID) -> None:
    lock_owned_playlist(connection, playlist_id, owner_id)
    connection.execute(text("DELETE FROM public.playlists WHERE id = :playlist_id"), dict(playlist_id=playlist_id))


def lock_playlist_for_linking(
    connection: Connection, playlist_id: UUID, owner_id: UUID, video_ids: list[UUID],
) -> None:
    # Acquire all video locks in UUID order before the playlist lock, as GC does.
    ids = connection.execute(text("""
        SELECT id FROM public.videos
        WHERE id = ANY(CAST(:video_ids AS uuid[])) AND deleted_at IS NULL
        ORDER BY id
        FOR SHARE
    """), dict(video_ids=video_ids)).scalars().all()
    if len(ids) != len(video_ids):
        raise PlaylistNotFound
    lock_owned_playlist(connection, playlist_id, owner_id)

    # Re-evaluate grants in a new snapshot after acquiring the locks.
    watchable_count = connection.execute(text(f"""
        SELECT count(*) {VIDEO_WITH_CHANNEL}
        WHERE v.id = ANY(CAST(:video_ids AS uuid[])) AND {CAN_WATCH}
    """), dict(video_ids=video_ids, viewer_id=owner_id)).scalar_one()
    if watchable_count != len(video_ids):
        raise PlaylistNotFound


def add_item(connection: Connection, playlist_id: UUID, owner_id: UUID, video_id: UUID) -> None:
    lock_playlist_for_linking(connection, playlist_id, owner_id, [video_id])
    connection.execute(text("""
        INSERT INTO public.playlist_items (playlist_id, video_id, position)
        SELECT :playlist_id, :video_id, COALESCE(
            (SELECT max(position) FROM public.playlist_items WHERE playlist_id = :playlist_id), 0
        ) + 1
        WHERE NOT EXISTS (
            SELECT 1 FROM public.playlist_items WHERE playlist_id = :playlist_id AND video_id = :video_id
        )
    """), dict(playlist_id=playlist_id, video_id=video_id))


def remove_item(connection: Connection, playlist_id: UUID, owner_id: UUID, video_id: UUID) -> None:
    lock_owned_playlist(connection, playlist_id, owner_id)
    connection.execute(text("""
        DELETE FROM public.playlist_items WHERE playlist_id = :playlist_id AND video_id = :video_id
    """), dict(playlist_id=playlist_id, video_id=video_id))


def move_item(
    connection: Connection, playlist_id: UUID, owner_id: UUID,
    video_id: UUID, before_video_id: UUID | None,
) -> None:
    if video_id == before_video_id:
        raise ValueError("A playlist item cannot move before itself")
    video_ids = [video_id] if before_video_id is None else [video_id, before_video_id]
    lock_playlist_for_linking(connection, playlist_id, owner_id, video_ids)
    order = list(connection.execute(text("""
        SELECT video_id FROM public.playlist_items WHERE playlist_id = :playlist_id ORDER BY position
    """), dict(playlist_id=playlist_id)).scalars())
    if video_id not in order or (before_video_id is not None and before_video_id not in order):
        raise PlaylistNotFound

    order.remove(video_id)
    index = order.index(before_video_id) if before_video_id is not None else len(order)
    order.insert(index, video_id)
    # The existing deferred unique constraint permits one atomic renumbering.
    connection.execute(text("""
        UPDATE public.playlist_items AS pi
        SET position = ordered.position
        FROM unnest(CAST(:order AS uuid[])) WITH ORDINALITY AS ordered(video_id, position)
        WHERE pi.playlist_id = :playlist_id AND pi.video_id = ordered.video_id
          AND pi.position <> ordered.position
    """), dict(playlist_id=playlist_id, order=order))


def clear_unavailable_items(connection: Connection, playlist_id: UUID, owner_id: UUID) -> None:
    lock_owned_playlist(connection, playlist_id, owner_id)
    connection.execute(text(f"""
        DELETE FROM public.playlist_items AS pi
        WHERE pi.playlist_id = :playlist_id AND NOT EXISTS (
            SELECT 1 {VIDEO_WITH_CHANNEL}
            WHERE v.id = pi.video_id AND {CAN_WATCH}
        )
    """), dict(playlist_id=playlist_id, viewer_id=owner_id))
