"""Signed keyset cursors for video lists."""

import hmac
import json
import struct
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.auth.security import decode_token, encode_token


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
CURSOR_FIELDS = struct.Struct(">q16s")


def studio_scope(owner_id: UUID) -> bytes:
    return b"listStudio-v1" + owner_id.bytes


def public_scope(viewer_id: UUID | None, q: str | None, channel_id: UUID | None) -> bytes:
    return b"listVideos-v1" + json.dumps([viewer_id, q, channel_id], default=str).encode("ascii")


def encode_cursor(key: bytes, scope: bytes, created_at: datetime, video_id: UUID) -> str:
    microseconds = (created_at - EPOCH) // timedelta(microseconds=1)
    body = CURSOR_FIELDS.pack(microseconds, video_id.bytes)
    return encode_token(body + sign(key, scope, body))


def decode_cursor(key: bytes, scope: bytes, cursor: str) -> tuple[datetime, UUID]:
    raw = decode_token(cursor, CURSOR_FIELDS.size + 32)
    if raw is None:
        raise ValueError("Invalid cursor")
    body, signature = raw[:-32], raw[-32:]
    if not hmac.compare_digest(signature, sign(key, scope, body)):
        raise ValueError("Invalid cursor")
    microseconds, video_id = CURSOR_FIELDS.unpack(body)
    return EPOCH + timedelta(microseconds=microseconds), UUID(bytes=video_id)


def sign(key: bytes, scope: bytes, body: bytes) -> bytes:
    return hmac.digest(key, scope + body, "sha256")
