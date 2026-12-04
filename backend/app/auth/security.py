"""Identity normalization, password hashing, and CSRF primitives."""

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import struct
from threading import BoundedSemaphore

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.low_level import Type


SESSION_TTL = 7 * 24 * 3600
CSRF_TTL = 30 * 60
CSRF_PAYLOAD = struct.Struct(">BBQ32s")
CSRF_PURPOSE = b"yt-csrf-v1"
CSRF_TOKEN_LENGTH = ((CSRF_PAYLOAD.size + 32) * 8 + 5) // 6

USERNAME = re.compile(r"[a-zA-Z0-9_]{3,32}")
EMAIL_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
EMAIL_LOCAL = re.compile(rf"{EMAIL_ATOM}(?:\.{EMAIL_ATOM})*")
EMAIL_DOMAIN_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
TOKEN_CHARACTERS = re.compile(r"[a-zA-Z0-9_-]+")

PASSWORD_HASHER = PasswordHasher(
    memory_cost=65536, time_cost=3, parallelism=4, hash_len=32, salt_len=16, type=Type.ID
)
# The dummy password/hash only equalizes Argon2 work on unrecognized accounts.
DUMMY_HASH = "$argon2id$v=19$m=65536,t=3,p=4$ZlFD5CI2JFMsj+Lno7PS8A$8r3PcOD4uheGC+DTrsBXK/SjtTbQbczXsmGQ+FwkGsE"
HASH_SLOTS = BoundedSemaphore(4)


class PasswordCapacityExceeded(Exception):
    pass


def normalize_username(raw: str) -> str:
    value = raw.strip()
    if not USERNAME.fullmatch(value):
        raise ValueError("Invalid username")
    return value.lower()


def normalize_email(raw: str) -> str:
    value = raw.strip()
    local, separator, domain = value.partition("@")
    if (
        not separator
        or len(value) > 254
        or len(local) > 64
        or not EMAIL_LOCAL.fullmatch(local)
        or not all(EMAIL_DOMAIN_LABEL.fullmatch(label) for label in domain.split("."))
    ):
        raise ValueError("Invalid email")
    return value.lower()


def encode_token(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def decode_token(value: str | None, size: int) -> bytes | None:
    if not value or len(value) != (size * 8 + 5) // 6 or not TOKEN_CHARACTERS.fullmatch(value):
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except binascii.Error:
        return None
    return raw if len(raw) == size and encode_token(raw) == value else None


def new_browser_token() -> str:
    return encode_token(secrets.token_bytes(32))


def token_hash(value: str | None) -> bytes | None:
    raw = decode_token(value, 32)
    return hashlib.sha256(raw).digest() if raw is not None else None


def csrf_mac(key: bytes, payload: bytes, binding: bytes) -> bytes:
    return hmac.digest(key, CSRF_PURPOSE + payload + binding, "sha256")


def issue_csrf(key: bytes, binding: bytes, session: bool, now: int, expires: int | None) -> str:
    deadline = min(now + CSRF_TTL, expires) if expires is not None else now + CSRF_TTL
    payload = CSRF_PAYLOAD.pack(1, int(session), deadline, secrets.token_bytes(32))
    return encode_token(payload + csrf_mac(key, payload, binding))


def check_csrf(key: bytes, value: str, binding: bytes, session: bool, now: int) -> bool:
    raw = decode_token(value, CSRF_PAYLOAD.size + 32)
    if raw is None:
        return False
    payload, signature = raw[:-32], raw[-32:]
    version, mode, deadline, _ = CSRF_PAYLOAD.unpack(payload)
    return (
        version == 1
        and mode == int(session)
        and now < deadline <= now + CSRF_TTL
        and hmac.compare_digest(signature, csrf_mac(key, payload, binding))
    )


def hash_password(password: str) -> str:
    if not HASH_SLOTS.acquire(blocking=False):
        raise PasswordCapacityExceeded
    try:
        return PASSWORD_HASHER.hash(password)
    finally:
        HASH_SLOTS.release()


def verify_password(stored_hash: str | None, password: str) -> bool:
    if not HASH_SLOTS.acquire(blocking=False):
        raise PasswordCapacityExceeded
    try:
        valid = PASSWORD_HASHER.verify(stored_hash if stored_hash is not None else DUMMY_HASH, password)
        return stored_hash is not None and valid
    except (VerificationError, InvalidHashError):
        return False
    finally:
        HASH_SLOTS.release()
