"""Viewer-bound cursors for playlist order, independent of physical positions."""

import hmac
from uuid import UUID

from app.auth.security import decode_token, encode_token


def ordered_revision(key: bytes, scope: bytes, visible_ids: list[UUID]) -> bytes:
    signature = hmac.new(key, b"playlist-order-v1" + scope, "sha256")
    for video_id in visible_ids:
        signature.update(video_id.bytes)
    return signature.digest()


def encode_item_cursor(key: bytes, scope: bytes, anchor: UUID, revision: bytes) -> str:
    body = anchor.bytes + revision
    return encode_token(body + hmac.digest(key, scope + body, "sha256"))


def decode_item_cursor(key: bytes, scope: bytes, token: str) -> tuple[UUID, bytes]:
    raw = decode_token(token, 16 + 32 + 32)
    if raw is None:
        raise ValueError("Invalid playlist cursor")
    body, signature = raw[:-32], raw[-32:]
    if not hmac.compare_digest(signature, hmac.digest(key, scope + body, "sha256")):
        raise ValueError("Invalid playlist cursor")
    return UUID(bytes=body[:16]), body[16:]
