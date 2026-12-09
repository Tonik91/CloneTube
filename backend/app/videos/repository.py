"""Shared video ownership and lifecycle queries."""

from datetime import datetime
from math import ceil
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection, RowMapping


STUDIO_FIELDS = (
    "id", "channel_id", "title", "description", "visibility", "moderation",
    "status", "failure_code", "created_at", "likes_count", "dislikes_count",
)
VIDEO_WITH_CHANNEL = """
    FROM public.videos AS v
    JOIN public.channels AS c ON c.id = v.channel_id
"""
OWNED_VIDEOS = f"""
    {VIDEO_WITH_CHANNEL}
    WHERE c.user_id = :owner_id
"""
PLAYABLE_VIDEO = "v.deleted_at IS NULL AND v.status = 'READY' AND v.moderation = 'VISIBLE'"
PUBLIC_VIDEO = f"{PLAYABLE_VIDEO} AND v.visibility = 'PUBLIC'"
HAS_GRANT = """
    EXISTS (
        SELECT 1 FROM public.video_access_grants AS g
        WHERE g.video_id = v.id AND g.user_id = :viewer_id
    )
"""
CAN_WATCH = f"""
    {PLAYABLE_VIDEO} AND (
        v.visibility = 'PUBLIC' OR c.user_id = :viewer_id OR {HAS_GRANT}
    )
"""
STUDIO_WITH_REACTIONS = """
    , reaction_counts AS (
        SELECT r.video_id,
               count(*) FILTER (WHERE r.kind = 'LIKE') AS likes_count,
               count(*) FILTER (WHERE r.kind = 'DISLIKE') AS dislikes_count
        FROM public.video_reactions AS r
        JOIN page AS p ON p.id = r.video_id
        GROUP BY r.video_id
    )
    SELECT p.*, coalesce(r.likes_count, 0) AS likes_count,
           coalesce(r.dislikes_count, 0) AS dislikes_count
    FROM page AS p LEFT JOIN reaction_counts AS r ON r.video_id = p.id
"""


class CardRateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__(retry_after)
        self.retry_after = retry_after


def studio_video(row: RowMapping) -> dict:
    return {field: row[field] for field in STUDIO_FIELDS}


def lock_owned_video(
    connection: Connection, video_id: UUID, owner_id: UUID, *, include_deleted: bool = False,
) -> RowMapping | None:
    active = "" if include_deleted else "AND v.deleted_at IS NULL"
    return connection.execute(
        text(f"SELECT v.* {OWNED_VIDEOS} AND v.id = :video_id {active} FOR UPDATE OF v"),
        dict(video_id=video_id, owner_id=owner_id),
    ).mappings().one_or_none()


def get_studio_video(connection: Connection, video_id: UUID, owner_id: UUID) -> dict | None:
    row = connection.execute(
        text(f"""
            WITH page AS (
                SELECT v.* {OWNED_VIDEOS} AND v.id = :video_id AND v.deleted_at IS NULL
            )
            {STUDIO_WITH_REACTIONS}
        """),
        dict(video_id=video_id, owner_id=owner_id),
    ).mappings().one_or_none()
    return studio_video(row) if row is not None else None


def get_watchable_video(
    connection: Connection, video_id: UUID, viewer_id: UUID | None, *, lock_counter: bool = False,
) -> RowMapping | None:
    """Select the publication pointer and check access in a single database snapshot."""
    locking = "FOR NO KEY UPDATE OF v" if lock_counter else ""
    return connection.execute(
        text(f"""
            SELECT v.* {VIDEO_WITH_CHANNEL}
            WHERE v.id = :video_id AND ({CAN_WATCH})
            {locking}
        """),
        dict(video_id=video_id, viewer_id=viewer_id),
    ).mappings().one_or_none()


def lock_watchable_video(connection: Connection, video_id: UUID, viewer_id: UUID) -> bool:
    """Hold the video lock before evaluating grants in a fresh snapshot."""
    video = connection.execute(
        text("SELECT id FROM public.videos WHERE id = :video_id AND deleted_at IS NULL FOR SHARE"),
        {"video_id": video_id},
    ).scalar_one_or_none()
    return video is not None and get_watchable_video(connection, video_id, viewer_id) is not None


def get_watch_details(
    connection: Connection, video_id: UUID, viewer_id: UUID | None,
) -> RowMapping | None:
    return connection.execute(
        text(f"""
            SELECT v.id, v.channel_id, c.display_name AS channel_name, u.username AS channel_username,
                   v.title, v.description, v.visibility, v.duration_ms, v.views_count::text AS views_count, v.created_at,
                   (SELECT jsonb_agg(
                       jsonb_build_object('label', label, 'width', width, 'height', height)
                       ORDER BY width * height, label
                    ) FROM public.video_variants WHERE video_id = v.id) AS variants,
                   (SELECT count(*) FROM public.video_reactions
                    WHERE video_id = v.id AND kind = 'LIKE') AS like_count,
                   (SELECT kind FROM public.video_reactions
                    WHERE video_id = v.id AND user_id = :viewer_id) AS my_reaction,
                   (SELECT count(*) FROM public.comments AS m
                    WHERE m.video_id = v.id AND m.deleted_at IS NULL AND (
                        m.parent_id IS NULL OR EXISTS (
                            SELECT 1 FROM public.comments AS root
                            WHERE root.video_id = m.video_id AND root.id = m.parent_id
                              AND root.parent_id IS NULL AND root.deleted_at IS NULL
                        )
                    )) AS comment_count,
                   EXISTS (
                       SELECT 1 FROM public.reports AS r
                       WHERE r.video_id = v.id AND r.reporter_id = :viewer_id AND r.status = 'OPEN'
                   ) AS my_open_report
            {VIDEO_WITH_CHANNEL}
            JOIN public.users AS u ON u.id = c.user_id
            WHERE v.id = :video_id AND ({CAN_WATCH})
        """),
        dict(video_id=video_id, viewer_id=viewer_id),
    ).mappings().one_or_none()


def get_watchable_variant(
    connection: Connection, video_id: UUID, viewer_id: UUID | None, label: str,
) -> RowMapping | None:
    return connection.execute(
        text(f"""
            SELECT v.published_token, q.label, q.segment_count
            {VIDEO_WITH_CHANNEL}
            JOIN public.video_variants AS q ON q.video_id = v.id AND q.label = :label
            WHERE v.id = :video_id AND ({CAN_WATCH})
        """),
        dict(video_id=video_id, viewer_id=viewer_id, label=label),
    ).mappings().one_or_none()


def list_public_videos(
    connection: Connection,
    limit: int,
    after: tuple[datetime, UUID] | None,
    q: str | None,
    channel_id: UUID | None,
) -> list[dict]:
    return _list_cards(connection, limit, after, q, channel_id, shared_to=None)


def list_shared_videos(
    connection: Connection, viewer_id: UUID, limit: int, after: tuple[datetime, UUID] | None,
) -> list[dict]:
    return _list_cards(connection, limit, after, None, None, shared_to=viewer_id)


def list_subscription_videos(
    connection: Connection, viewer_id: UUID, limit: int, after: tuple[datetime, UUID] | None,
) -> list[dict]:
    return _list_cards(connection, limit, after, None, None, shared_to=None, subscribed_by=viewer_id)


def _list_cards(
    connection: Connection,
    limit: int,
    after: tuple[datetime, UUID] | None,
    q: str | None,
    channel_id: UUID | None,
    *,
    shared_to: UUID | None,
    subscribed_by: UUID | None = None,
) -> list[dict]:
    # PostgreSQL titles cannot contain NUL, so a literal search for it has no matches.
    if q is not None and "\x00" in q:
        return []

    parameters = {"limit": limit}
    if shared_to is None:
        conditions = [PUBLIC_VIDEO]
    else:
        conditions = [PLAYABLE_VIDEO, "v.visibility = 'PRIVATE'", HAS_GRANT]
        parameters["viewer_id"] = shared_to
    if subscribed_by is not None:
        conditions.append("""
            EXISTS (SELECT 1 FROM public.subscriptions AS s
                    WHERE s.subscriber_id = :subscriber_id AND s.channel_id = v.channel_id)
        """)
        parameters["subscriber_id"] = subscribed_by
    if q is not None:
        literal = q.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        conditions.append("v.title ILIKE :pattern ESCAPE '!'")
        parameters["pattern"] = f"%{literal}%"
    if channel_id is not None:
        conditions.append("v.channel_id = :channel_id")
        parameters["channel_id"] = channel_id
    if after is not None:
        conditions.append("(v.created_at, v.id) < (:after_time, :after_id)")
        parameters.update(after_time=after[0], after_id=after[1])

    where = " AND ".join(conditions)
    rows = connection.execute(
        text(f"""
            SELECT v.id, v.channel_id, c.display_name AS channel_name, u.username AS channel_username,
                   v.title, v.visibility, v.duration_ms, v.views_count::text AS views_count, v.created_at
            {VIDEO_WITH_CHANNEL}
            JOIN public.users AS u ON u.id = c.user_id
            WHERE {where}
            ORDER BY v.created_at DESC, v.id DESC
            LIMIT :limit
        """),
        parameters,
    ).mappings()
    return [dict(row) for row in rows]


def list_studio_videos(
    connection: Connection,
    owner_id: UUID,
    limit: int,
    after: tuple[datetime, UUID] | None,
) -> list[dict]:
    cursor_condition = ""
    parameters = dict(owner_id=owner_id, limit=limit)
    if after is not None:
        cursor_condition = "AND (v.created_at, v.id) < (:after_time, :after_id)"
        parameters.update(after_time=after[0], after_id=after[1])
    rows = connection.execute(
        text(f"""
            WITH page AS (
                SELECT v.* {OWNED_VIDEOS}
                AND v.deleted_at IS NULL {cursor_condition}
                ORDER BY v.created_at DESC, v.id DESC
                LIMIT :limit
            )
            {STUDIO_WITH_REACTIONS}
            ORDER BY p.created_at DESC, p.id DESC
        """),
        parameters,
    ).mappings()
    return [studio_video(row) for row in rows]


def create_video(
    connection: Connection,
    owner_id: UUID,
    title: str,
    description: str,
    visibility: str,
    *,
    entity_id: UUID | None = None,
) -> dict:
    # Every caller for this account serializes the limits check and insertion.
    connection.execute(
        text("SELECT id FROM public.users WHERE id = :id FOR UPDATE"), {"id": owner_id},
    ).scalar_one()
    limits = connection.execute(
        text("""
            WITH request_time AS (SELECT clock_timestamp() AS at)
            SELECT request_time.at,
                   count(v.id) FILTER (WHERE v.status = 'UPLOADING' AND v.upload_expires_at > request_time.at) AS active,
                   min(v.upload_expires_at) FILTER (WHERE v.status = 'UPLOADING' AND v.upload_expires_at > request_time.at) AS active_until,
                   count(v.id) FILTER (WHERE v.created_at > request_time.at - interval '1 hour') AS recent,
                   min(v.created_at) FILTER (WHERE v.created_at > request_time.at - interval '1 hour') + interval '1 hour' AS recent_until
            FROM request_time
            LEFT JOIN public.videos AS v ON v.channel_id = (
                SELECT id FROM public.channels WHERE user_id = :id
            ) AND (v.created_at > request_time.at - interval '1 hour' OR v.status = 'UPLOADING')
            GROUP BY request_time.at
        """),
        {"id": owner_id},
    ).mappings().one()
    unblock = []
    if limits["active"] >= 2:
        unblock.append(limits["active_until"])
    if limits["recent"] >= 10:
        unblock.append(limits["recent_until"])
    if unblock:
        raise CardRateLimited(max(1, ceil((max(unblock) - limits["at"]).total_seconds())))

    row = connection.execute(
        text("""
            INSERT INTO public.videos
                (id, channel_id, title, description, visibility, created_at, updated_at, upload_expires_at)
            SELECT COALESCE(CAST(:entity_id AS uuid), gen_random_uuid()),
                   id, :title, :description, :visibility, :at, :at, :at + interval '15 minutes'
            FROM public.channels WHERE user_id = :owner_id
            RETURNING *, 0 AS likes_count, 0 AS dislikes_count
        """),
        dict(owner_id=owner_id, title=title, description=description, visibility=visibility,
             at=limits["at"], entity_id=entity_id),
    ).mappings().one()
    return studio_video(row)
