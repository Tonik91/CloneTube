"""Database operations for one account, its channel, and browser sessions."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection


# Role changes use this same exclusive lock to serialize the last-admin check.
ACCOUNT_ROLES_LOCK = 214_378_613


def lock_account_roles(connection: Connection, *, shared: bool = False) -> None:
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    connection.execute(text(f"SELECT {function}(:id)"), {"id": ACCOUNT_ROLES_LOCK})


@dataclass(frozen=True)
class Actor:
    id: UUID
    username: str
    role: str
    channel_id: UUID


@dataclass(frozen=True)
class Session:
    actor: Actor
    expires_at: datetime


def create_account(
    connection: Connection,
    *,
    email: str,
    username: str,
    password_hash: str,
    user_id: UUID,
    role: str = "USER",
) -> Actor:
    connection.execute(
        text("""
            INSERT INTO public.users (id, email, username, password_hash, role)
            VALUES (:id, :email, :username, :password_hash, :role)
        """),
        dict(id=user_id, email=email, username=username, password_hash=password_hash, role=role),
    )
    channel_id = connection.execute(
        text("""
            INSERT INTO public.channels (user_id, display_name)
            VALUES (:user_id, :username) RETURNING id
        """),
        dict(user_id=user_id, username=username),
    ).scalar_one()
    return Actor(user_id, username, role, channel_id)


def find_credentials(connection: Connection, identifier: str, *, is_email: bool):
    column = "email" if is_email else "username"
    return connection.execute(
        text(f"SELECT id, password_hash FROM public.users WHERE {column} = :identifier"),
        {"identifier": identifier},
    ).mappings().one_or_none()


def find_session(connection: Connection, token_hash: bytes) -> Session | None:
    row = connection.execute(
        text("""
            SELECT u.id, u.username, u.role, c.id AS channel_id, s.expires_at
            FROM public.sessions AS s
            JOIN public.users AS u ON u.id = s.user_id
            JOIN public.channels AS c ON c.user_id = u.id
            WHERE s.token_hash = :token_hash AND s.expires_at > clock_timestamp()
        """),
        {"token_hash": token_hash},
    ).mappings().one_or_none()
    if row is None:
        return None
    actor = Actor(row["id"], row["username"], row["role"], row["channel_id"])
    return Session(actor, row["expires_at"])


def revoke_session(connection: Connection, token_hash: bytes) -> None:
    connection.execute(
        text("DELETE FROM public.sessions WHERE token_hash = :token_hash"),
        {"token_hash": token_hash},
    )


def replace_session(
    connection: Connection, user_id: UUID, new_hash: bytes, old_hash: bytes | None
) -> Actor:
    if old_hash is not None:
        revoke_session(connection, old_hash)
    connection.execute(
        text("""
            INSERT INTO public.sessions (token_hash, user_id, expires_at)
            VALUES (:token_hash, :user_id, now() + interval '168 hours')
        """),
        {"token_hash": new_hash, "user_id": user_id},
    )
    return find_session(connection, new_hash).actor
