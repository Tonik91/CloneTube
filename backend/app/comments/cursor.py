"""Signed cursor for an append-ordered reply stream."""

import hmac
from uuid import UUID

from app.auth.security import decode_token, encode_token
from app.videos.cursor import sign


UUID_SIZE = 16


def encode_reply_cursor(key: bytes, scope: bytes, comment_id: UUID) -> str:
    body = comment_id.bytes
    return encode_token(body + sign(key, scope, body))


def decode_reply_cursor(key: bytes, scope: bytes, token: str) -> UUID:
    raw = decode_token(token, UUID_SIZE + 32)
    if raw is None:
        raise ValueError("Invalid cursor")
    body, signature = raw[:-32], raw[-32:]
    if not hmac.compare_digest(signature, sign(key, scope, body)):
        raise ValueError("Invalid cursor")
    return UUID(bytes=body)
