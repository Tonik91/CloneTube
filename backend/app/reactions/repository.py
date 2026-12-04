"""Persist the single reaction of each viewer and return the public count."""

from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection


Reaction = Literal["LIKE", "DISLIKE"]


def change_reaction(
    connection: Connection, video_id: UUID, viewer_id: UUID, kind: Reaction | None,
) -> dict:
    params = {"video_id": video_id, "viewer_id": viewer_id, "kind": kind}
    # Serialize this viewer's writes even when DELETE finds no existing row.
    # Other viewers can mutate their own reactions under the shared video lock.
    connection.execute(text("""
        SELECT pg_advisory_xact_lock(
            hashtextextended('reaction:' || CAST(:video_id AS text) || ':' || CAST(:viewer_id AS text), 0)
        )
    """), params)

    if kind is None:
        connection.execute(text("""
            DELETE FROM public.video_reactions WHERE video_id = :video_id AND user_id = :viewer_id
        """), params)
    else:
        connection.execute(text("""
            INSERT INTO public.video_reactions (video_id, user_id, kind)
            VALUES (:video_id, :viewer_id, :kind)
            ON CONFLICT (video_id, user_id) DO UPDATE SET kind = EXCLUDED.kind
        """), params)

    count = connection.execute(text("""
        SELECT count(*) FROM public.video_reactions WHERE video_id = :video_id AND kind = 'LIKE'
    """), params).scalar_one()
    return {"like_count": count, "my_reaction": kind}
