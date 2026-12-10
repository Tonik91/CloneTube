"""Fixed-size preference snapshots, one row per account."""

from dataclasses import asdict
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.preferences.model import AccountPreferences


def get(connection: Connection, user_id: UUID) -> AccountPreferences | None:
    row = connection.execute(
        text("""
            SELECT theme, comment_mode, autoplay, autoplay_next, playback_rate
            FROM public.user_preferences WHERE user_id = :user_id
        """),
        {"user_id": user_id},
    ).mappings().one_or_none()
    return AccountPreferences(**row) if row is not None else None


def save(connection: Connection, user_id: UUID, preferences: AccountPreferences) -> None:
    connection.execute(
        text("""
            INSERT INTO public.user_preferences
                (user_id, theme, comment_mode, autoplay, autoplay_next, playback_rate)
            VALUES (:user_id, :theme, :comment_mode, :autoplay, :autoplay_next, :playback_rate)
            ON CONFLICT (user_id) DO UPDATE SET
                theme = EXCLUDED.theme,
                comment_mode = EXCLUDED.comment_mode,
                autoplay = EXCLUDED.autoplay,
                autoplay_next = EXCLUDED.autoplay_next,
                playback_rate = EXCLUDED.playback_rate
        """),
        dict(user_id=user_id, **asdict(preferences)),
    )
