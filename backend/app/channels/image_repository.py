"""Compare and swap channel image pointers after the new object is stored."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection


ImageKind = Literal["avatar", "banner"]
IMAGE_COLUMNS = {"avatar": "avatar_token", "banner": "banner_token"}


@dataclass(frozen=True)
class ImageSlot:
    channel_id: UUID
    token: UUID | None
    expires_at: datetime


def read_slot(connection: Connection, owner_id: UUID, kind: ImageKind) -> ImageSlot:
    column = IMAGE_COLUMNS[kind]
    return ImageSlot(*connection.execute(text(f"""
        SELECT id, {column}, clock_timestamp() + interval '1 minute'
        FROM public.channels WHERE user_id = :owner_id
    """), {"owner_id": owner_id}).one())


def publish_slot(
    connection: Connection, owner_id: UUID, kind: ImageKind, slot: ImageSlot, new_token: UUID,
) -> bool:
    column = IMAGE_COLUMNS[kind]
    # Explicit row lock ensures the deadline is evaluated after a competing writer releases it.
    channel = connection.execute(text("""
        SELECT id FROM public.channels WHERE id = :channel_id AND user_id = :owner_id FOR NO KEY UPDATE
    """), dict(channel_id=slot.channel_id, owner_id=owner_id)).scalar_one_or_none()
    if channel is None:
        return False
    result = connection.execute(text(f"""
        UPDATE public.channels SET {column} = :new_token
        WHERE id = :channel_id AND user_id = :owner_id
        AND {column} IS NOT DISTINCT FROM :previous AND clock_timestamp() < :expires_at
        RETURNING id
    """), dict(channel_id=slot.channel_id, owner_id=owner_id, new_token=new_token,
               previous=slot.token, expires_at=slot.expires_at))
    return result.scalar_one_or_none() is not None
