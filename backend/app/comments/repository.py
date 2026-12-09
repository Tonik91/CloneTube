"""Read and update visible discussion threads with PostgreSQL."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.videos.repository import CAN_WATCH, VIDEO_WITH_CHANNEL


MAX_DEPTH = 50
RootPosition = tuple[datetime, UUID]

FIELDS = """
    m.id, m.video_id, m.root_id, m.parent_id, m.parent_id AS reply_to_id, m.depth,
    m.content, m.created_at, m.updated_at, m.deleted_at IS NOT NULL AS deleted,
    u.username AS author, recipient.username AS reply_to_author,
    m.live_subtree_size - CASE WHEN m.deleted_at IS NULL THEN 1 ELSE 0 END AS reply_count
"""
AUTHORS = """
    LEFT JOIN public.users AS u ON u.id = m.author_id AND m.deleted_at IS NULL
    LEFT JOIN public.comments AS parent ON parent.video_id = m.video_id AND parent.id = m.parent_id
        AND parent.deleted_at IS NULL AND m.deleted_at IS NULL
    LEFT JOIN public.users AS recipient ON recipient.id = parent.author_id
"""


class CommentNotFound(Exception):
    pass


class InvalidThread(Exception):
    pass


class DepthLimit(Exception):
    pass


def list_comments(
    connection: Connection,
    video_id: UUID,
    viewer_id: UUID | None,
    root_id: UUID | None,
    limit: int,
    after: RootPosition | UUID | None,
) -> list[dict]:
    params = dict(video_id=video_id, viewer_id=viewer_id, root_id=root_id, limit=limit)
    after_condition = ""
    if root_id is None:
        root_condition = ""
        page_condition = "c.parent_id IS NULL"
        page_order = "c.created_at DESC, c.id DESC"
        result_order = "m.created_at DESC, m.id DESC"
        if after is not None:
            after_condition = "AND (c.created_at, c.id) < (:after_time, :after_id)"
            params.update(after_time=after[0], after_id=after[1])
    else:
        root_condition = """
            AND EXISTS (SELECT 1 FROM public.comments AS root
                        WHERE root.video_id = v.id AND root.id = :root_id
                          AND root.parent_id IS NULL AND root.live_subtree_size > 0)
        """
        page_condition = "c.root_id = :root_id"
        page_order = "c.position"
        result_order = "m.position"
        if after is not None:
            after_condition = """
                AND c.position > (SELECT anchor.position FROM public.comments AS anchor
                    WHERE anchor.video_id = watchable.id AND anchor.root_id = :root_id AND anchor.id = :after_id)
            """
            params["after_id"] = after

    # Access, visibility, and the page share a snapshot. An empty lateral result
    # still yields one row for an accessible video and thread.
    rows = connection.execute(text(f"""
        WITH watchable AS (
            SELECT v.id {VIDEO_WITH_CHANNEL}
            WHERE v.id = :video_id AND ({CAN_WATCH}) {root_condition}
        )
        SELECT {FIELDS} FROM watchable
        LEFT JOIN LATERAL (
            SELECT c.* FROM public.comments AS c
            WHERE c.video_id = watchable.id AND c.live_subtree_size > 0
                AND {page_condition} {after_condition}
            ORDER BY {page_order} LIMIT :limit
        ) AS m ON true
        {AUTHORS}
        ORDER BY {result_order}
    """), params).mappings().all()
    if not rows:
        raise CommentNotFound
    return [dict(row) for row in rows if row["id"] is not None]


def lock_thread(connection: Connection, video_id: UUID, root_id: UUID, *, visible: bool = False) -> None:
    root = connection.execute(text("""
        SELECT id FROM public.comments WHERE video_id = :video_id AND id = :root_id
            AND parent_id IS NULL AND (NOT :visible OR live_subtree_size > 0)
        FOR NO KEY UPDATE
    """), dict(video_id=video_id, root_id=root_id, visible=visible)).scalar_one_or_none()
    if root is None:
        if connection.execute(text("""
            SELECT 1 FROM public.comments WHERE video_id = :video_id AND id = :root_id AND deleted_at IS NULL
        """), dict(video_id=video_id, root_id=root_id)).scalar_one_or_none() is not None:
            raise InvalidThread
        raise CommentNotFound


def add_comment(
    connection: Connection,
    video_id: UUID,
    author_id: UUID,
    content: str,
    root_id: UUID | None = None,
    parent_id: UUID | None = None,
    *,
    entity_id: UUID | None = None,
) -> dict:
    params = dict(video_id=video_id, author_id=author_id, content=content,
                  parent_id=parent_id, entity_id=entity_id)
    if root_id is not None:
        lock_thread(connection, video_id, root_id, visible=True)
        target = connection.execute(text("""
            SELECT COALESCE(root_id, id) AS thread_id, depth, deleted_at
            FROM public.comments WHERE video_id = :video_id AND id = :parent_id
        """), params).one_or_none()
        if target is None or target.deleted_at is not None:
            raise CommentNotFound
        if target.thread_id != root_id:
            raise InvalidThread
        if target.depth >= MAX_DEPTH:
            raise DepthLimit

    row = connection.execute(text(f"""
        WITH inserted AS (
            INSERT INTO public.comments (id, video_id, author_id, content, parent_id)
            VALUES (COALESCE(CAST(:entity_id AS uuid), gen_random_uuid()),
                    :video_id, :author_id, :content, :parent_id)
            RETURNING *
        )
        SELECT {FIELDS} FROM inserted AS m {AUTHORS}
    """), params).mappings().one()
    return dict(row)


def lock_authored_comment(connection: Connection, params: dict):
    root_id = connection.execute(text("""
        SELECT COALESCE(root_id, id) FROM public.comments
        WHERE video_id = :video_id AND id = :comment_id AND author_id = :author_id
    """), params).scalar_one_or_none()
    if root_id is None:
        raise CommentNotFound
    # Reply creation and author mutations acquire the same root lock first.
    lock_thread(connection, params["video_id"], root_id)
    comment = connection.execute(text("""
        SELECT deleted_at, content FROM public.comments
        WHERE video_id = :video_id AND id = :comment_id AND author_id = :author_id
        FOR NO KEY UPDATE
    """), params).one_or_none()
    if comment is None:
        raise CommentNotFound
    return comment


def update_comment(
    connection: Connection, video_id: UUID, comment_id: UUID, author_id: UUID, content: str,
) -> dict:
    params = dict(video_id=video_id, comment_id=comment_id, author_id=author_id, content=content)
    comment = lock_authored_comment(connection, params)
    if comment.deleted_at is not None:
        raise CommentNotFound
    if content != comment.content:
        connection.execute(text("""
            UPDATE public.comments SET content = :content
            WHERE video_id = :video_id AND id = :comment_id
        """), params)
    row = connection.execute(text(f"""
        SELECT {FIELDS} FROM public.comments AS m {AUTHORS}
        WHERE m.video_id = :video_id AND m.id = :comment_id
    """), params).mappings().one()
    return dict(row)


def delete_comment(
    connection: Connection, video_id: UUID, comment_id: UUID, author_id: UUID, *, include_changes: bool = False,
) -> list[dict] | None:
    params = dict(video_id=video_id, comment_id=comment_id, author_id=author_id)
    comment = lock_authored_comment(connection, params)
    if comment.deleted_at is None:
        connection.execute(text("""
            UPDATE public.comments SET deleted_at = clock_timestamp(), content = NULL
            WHERE video_id = :video_id AND id = :comment_id
        """), params)

    if not include_changes:
        return None

    # Return structural state only, in the same transaction as the deletion.
    rows = connection.execute(text("""
        WITH RECURSIVE affected AS (
            SELECT id, parent_id, depth, deleted_at, live_subtree_size FROM public.comments
            WHERE video_id = :video_id AND id = :comment_id
            UNION ALL
            SELECT p.id, p.parent_id, p.depth, p.deleted_at, p.live_subtree_size
            FROM affected AS child
            JOIN public.comments AS p ON p.video_id = :video_id AND p.id = child.parent_id
            WHERE p.depth = child.depth - 1
        )
        SELECT id, deleted_at IS NOT NULL AS deleted,
               live_subtree_size - CASE WHEN deleted_at IS NULL THEN 1 ELSE 0 END AS reply_count
        FROM affected ORDER BY depth DESC
    """), params).mappings()
    return [dict(row) for row in rows]
