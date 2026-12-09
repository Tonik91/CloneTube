"""Read channel profiles, image pointers, and subscriptions."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection, RowMapping

from app.videos.repository import PUBLIC_VIDEO


CHANNEL_BY_USERNAME = """
    FROM public.channels AS c
    JOIN public.users AS u ON u.id = c.user_id
    WHERE u.username = :username
"""


def get_channel(
    connection: Connection, username: str, viewer_id: UUID | None,
) -> RowMapping | None:
    return connection.execute(
        text(f"""
            SELECT c.id, u.username, c.display_name, c.description, c.avatar_token, c.banner_token,
                   (SELECT count(*) FROM public.subscriptions AS s
                    WHERE s.channel_id = c.id) AS subscriber_count,
                   EXISTS (SELECT 1 FROM public.subscriptions AS s
                           WHERE s.channel_id = c.id AND s.subscriber_id = :viewer_id) AS subscribed
            {CHANNEL_BY_USERNAME}
        """),
        {"username": username, "viewer_id": viewer_id},
    ).mappings().one_or_none()


def get_channel_images(connection: Connection, username: str) -> RowMapping | None:
    return connection.execute(
        text(f"SELECT c.id, c.avatar_token, c.banner_token {CHANNEL_BY_USERNAME}"),
        {"username": username},
    ).mappings().one_or_none()


def list_subscriptions(
    connection: Connection, subscriber_id: UUID, limit: int,
    after: tuple[datetime, UUID] | None, video_limit: int,
) -> list[dict]:
    cursor_condition = ""
    parameters = dict(subscriber_id=subscriber_id, limit=limit, video_limit=video_limit)
    if after is not None:
        cursor_condition = "AND (s.created_at, s.channel_id) < (:after_time, :after_id)"
        parameters.update(after_time=after[0], after_id=after[1])

    # Page channels first. Fetch bounded previews in the same statement and
    # snapshot, preserving channels that have no matching videos.
    rows = connection.execute(text(f"""
        WITH page AS (
            SELECT s.channel_id, s.created_at
            FROM public.subscriptions AS s
            WHERE s.subscriber_id = :subscriber_id {cursor_condition}
            ORDER BY s.created_at DESC, s.channel_id DESC
            LIMIT :limit
        ), subscriber_counts AS (
            SELECT s.channel_id, count(*) AS subscriber_count
            FROM page JOIN public.subscriptions AS s ON s.channel_id = page.channel_id
            GROUP BY s.channel_id
        )
        SELECT page.created_at, page.channel_id, u.username,
               c.display_name, c.description, c.avatar_token, c.banner_token,
               subscriber_counts.subscriber_count, video.*
        FROM page
        JOIN public.channels AS c ON c.id = page.channel_id
        JOIN public.users AS u ON u.id = c.user_id
        JOIN subscriber_counts ON subscriber_counts.channel_id = page.channel_id
        LEFT JOIN LATERAL (
            SELECT v.id AS video_id, v.title, v.visibility, v.duration_ms, v.views_count::text AS views_count, v.created_at AS video_created_at
            FROM public.videos AS v
            WHERE v.channel_id = page.channel_id AND ({PUBLIC_VIDEO})
            ORDER BY v.created_at DESC, v.id DESC
            LIMIT :video_limit
        ) AS video ON true
        ORDER BY page.created_at DESC, page.channel_id DESC, video.video_created_at DESC, video.video_id DESC
    """), parameters).mappings()

    items = {}
    for row in rows:
        channel_id = row["channel_id"]
        if channel_id not in items:
            profile = {field: row[field] for field in (
                "username", "display_name", "description", "avatar_token", "banner_token", "subscriber_count",
            )}
            items[channel_id] = {
                "id": channel_id, "created_at": row["created_at"],
                "channel": dict(profile, id=channel_id, subscribed=True), "videos": [],
            }
        if row["video_id"] is not None:
            items[channel_id]["videos"].append({
                "id": row["video_id"], "channel_id": channel_id, "channel_name": row["display_name"],
                "channel_username": row["username"], "title": row["title"], "visibility": row["visibility"],
                "duration_ms": row["duration_ms"], "views_count": row["views_count"],
                "created_at": row["video_created_at"],
            })
    return list(items.values())


class ChannelNotFound(Exception):
    pass


class OwnSubscription(Exception):
    pass


def change_subscription(
    connection: Connection, username: str, subscriber_id: UUID, subscribe: bool,
) -> dict:
    channel = connection.execute(text(f"""
        SELECT c.id, c.user_id {CHANNEL_BY_USERNAME} FOR NO KEY UPDATE OF c
    """), {"username": username}).mappings().one_or_none()

    if channel is None:
        raise ChannelNotFound
    if channel["user_id"] == subscriber_id:
        raise OwnSubscription

    parameters = {"channel_id": channel["id"], "subscriber_id": subscriber_id}
    if subscribe:
        connection.execute(text("""
            INSERT INTO public.subscriptions (subscriber_id, channel_id)
            VALUES (:subscriber_id, :channel_id)
            ON CONFLICT (subscriber_id, channel_id) DO NOTHING
        """), parameters)
    else:
        connection.execute(text("""
            DELETE FROM public.subscriptions WHERE subscriber_id = :subscriber_id AND channel_id = :channel_id
        """), parameters)
    count = connection.execute(text("""
        SELECT count(*) FROM public.subscriptions WHERE channel_id = :channel_id
    """), parameters).scalar_one()
    return {"subscribed": subscribe, "subscriber_count": count}


def update_channel(
    connection: Connection, owner_id: UUID, username: str, display_name: str | None, description: str | None,
) -> RowMapping:
    connection.execute(text("""
        UPDATE public.channels SET display_name = COALESCE(:display_name, display_name),
                                   description = COALESCE(:description, description)
        WHERE user_id = :owner_id
    """), dict(owner_id=owner_id, display_name=display_name, description=description))
    return get_channel(connection, username, owner_id)
