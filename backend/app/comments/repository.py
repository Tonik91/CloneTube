"""Read and update visible discussion threads with PostgreSQL."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.videos.repository import CAN_WATCH, VIDEO_WITH_CHANNEL


FIELDS = """
    m.id, m.video_id, m.parent_id, m.reply_to_id, m.content, m.created_at, m.updated_at,
    m.deleted_at IS NOT NULL AS deleted,
    CASE WHEN m.deleted_at IS NULL THEN u.username END AS author
"""
REPLY_COUNT = """
    CASE WHEN m.parent_id IS NULL THEN (
        SELECT count(*) FROM public.comments AS reply
        WHERE reply.video_id = m.video_id AND reply.parent_id = m.id AND reply.deleted_at IS NULL
    ) ELSE 0 END AS reply_count
"""


class CommentNotFound(Exception):
    pass


class InvalidThread(Exception):
    pass


def list_comments(
    connection: Connection,
    video_id: UUID,
    viewer_id: UUID | None,
    parent_id: UUID | None,
    limit: int,
    after: tuple[datetime, UUID] | None,
) -> list[dict]:
    parameters = dict(video_id=video_id, viewer_id=viewer_id, parent_id=parent_id, limit=limit)
    if parent_id is None:
        root_condition = ""
        parent_condition = "m.parent_id IS NULL AND m.deleted_at IS NULL"
    else:
        root_condition = """
            AND EXISTS (SELECT 1 FROM public.comments AS root
                        WHERE root.video_id = v.id AND root.id = :parent_id
                          AND root.parent_id IS NULL AND root.deleted_at IS NULL)
        """
        parent_condition = "m.parent_id = :parent_id"
    after_condition = ""
    if after is not None:
        after_condition = "AND (m.created_at, m.id) < (:after_time, :after_id)"
        parameters.update(after_time=after[0], after_id=after[1])

    # One snapshot for access, the parent, and the page. The outer join
    # distinguishes an empty page from a video or parent the viewer cannot read.
    rows = connection.execute(text(f"""
        WITH watchable AS (
            SELECT v.id {VIDEO_WITH_CHANNEL}
            WHERE v.id = :video_id AND ({CAN_WATCH}) {root_condition}
        )
        SELECT page.* FROM watchable
        LEFT JOIN LATERAL (
            SELECT {FIELDS}, {REPLY_COUNT}
            FROM public.comments AS m
            JOIN public.users AS u ON u.id = m.author_id
            WHERE m.video_id = watchable.id AND {parent_condition} {after_condition}
            ORDER BY m.created_at DESC, m.id DESC
            LIMIT :limit
        ) AS page ON true
        ORDER BY page.created_at DESC, page.id DESC
    """), parameters).mappings().all()
    if not rows:
        raise CommentNotFound
    return [dict(row) for row in rows if row["id"] is not None]


def add_comment(
    connection: Connection,
    video_id: UUID,
    author_id: UUID,
    content: str,
    parent_id: UUID | None = None,
    reply_to_id: UUID | None = None,
    *,
    entity_id: UUID | None = None,
) -> dict:
    params = dict(video_id=video_id, author_id=author_id, content=content,
                  parent_id=parent_id, reply_to_id=reply_to_id, entity_id=entity_id)
    if parent_id is not None:
        targets = connection.execute(text("""
            SELECT id, parent_id, deleted_at FROM public.comments
            WHERE video_id = :video_id AND id IN (:parent_id, :reply_to_id)
            ORDER BY id FOR SHARE
        """), params).mappings()
        live = {row["id"]: row for row in targets if row["deleted_at"] is None}
        root, target = live.get(parent_id), live.get(reply_to_id)
        if root is None or target is None:
            raise CommentNotFound
        if root["parent_id"] is not None or (reply_to_id != parent_id and target["parent_id"] != parent_id):
            raise InvalidThread

    row = connection.execute(text(f"""
        WITH inserted AS (
            INSERT INTO public.comments (id, video_id, author_id, content, parent_id, reply_to_id)
            VALUES (COALESCE(CAST(:entity_id AS uuid), gen_random_uuid()),
                    :video_id, :author_id, :content, :parent_id, :reply_to_id)
            RETURNING *
        )
        SELECT {FIELDS}, 0 AS reply_count FROM inserted AS m
        JOIN public.users AS u ON u.id = m.author_id
    """), params).mappings().one()
    return dict(row)


def lock_authored_comment(connection: Connection, params: dict):
    # Thread links are immutable. Lock the target and its root in the same
    # order as reply creation, then test visibility on the locked versions.
    rows = connection.execute(text("""
        SELECT id, parent_id, deleted_at, content FROM public.comments
        WHERE video_id = :video_id AND (
            (id = :comment_id AND author_id = :author_id)
            OR id = (
                SELECT parent_id FROM public.comments
                WHERE video_id = :video_id AND id = :comment_id AND author_id = :author_id
            )
        )
        ORDER BY id FOR NO KEY UPDATE
    """), params).mappings()
    locked = {row["id"]: row for row in rows}
    comment = locked.get(params["comment_id"])
    if comment is None:
        raise CommentNotFound
    if comment["parent_id"] is not None:
        root = locked.get(comment["parent_id"])
        if root is None or root["parent_id"] is not None or root["deleted_at"] is not None:
            raise CommentNotFound
    return comment


def update_comment(
    connection: Connection, video_id: UUID, comment_id: UUID, author_id: UUID, content: str,
) -> dict:
    params = dict(video_id=video_id, comment_id=comment_id, author_id=author_id, content=content)
    comment = lock_authored_comment(connection, params)
    if comment["deleted_at"] is not None:
        raise CommentNotFound
    if content != comment["content"]:
        connection.execute(text("""
            UPDATE public.comments SET content = :content
            WHERE video_id = :video_id AND id = :comment_id
        """), params)
    row = connection.execute(text(f"""
        SELECT {FIELDS}, {REPLY_COUNT}
        FROM public.comments AS m
        JOIN public.users AS u ON u.id = m.author_id
        WHERE m.video_id = :video_id AND m.id = :comment_id
    """), params).mappings().one()
    return dict(row)


def delete_comment(connection: Connection, video_id: UUID, comment_id: UUID, author_id: UUID) -> None:
    params = dict(video_id=video_id, comment_id=comment_id, author_id=author_id)
    comment = lock_authored_comment(connection, params)
    if comment["deleted_at"] is None:
        connection.execute(text("""
            UPDATE public.comments SET deleted_at = clock_timestamp(), content = NULL
            WHERE video_id = :video_id AND id = :comment_id
        """), params)
