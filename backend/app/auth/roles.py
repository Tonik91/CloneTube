"""Role reads, assignments, and transaction-level privilege checks."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.auth.repository import lock_account_roles


Role = Literal["USER", "MODERATOR", "ADMIN"]
STAFF_ROLES = ("MODERATOR", "ADMIN")
TARGET_ACCOUNT = "SELECT id, role FROM public.users WHERE username = :username"


@dataclass(frozen=True)
class RoleChange:
    target_id: UUID
    previous_role: str


class ForbiddenRole(Exception):
    pass


class AccountNotFound(Exception):
    pass


class LastAdmin(Exception):
    pass


def lock_role(connection: Connection, actor_id: UUID, *, admin_only: bool = False) -> None:
    lock_account_roles(connection, shared=not admin_only)
    role = connection.execute(
        text("SELECT role FROM public.users WHERE id = :id"), {"id": actor_id},
    ).scalar_one_or_none()
    if role not in (("ADMIN",) if admin_only else STAFF_ROLES):
        raise ForbiddenRole


def get_user_role(connection: Connection, actor_id: UUID, username: str) -> Role:
    # Check privileges and read the target role in the same PostgreSQL snapshot.
    # The outer join distinguishes a forbidden request from an unknown target.
    target = connection.execute(text(f"""
        SELECT target.role FROM public.users AS admin
        LEFT JOIN ({TARGET_ACCOUNT}) AS target ON true
        WHERE admin.id = :actor_id AND admin.role = 'ADMIN'
    """), {"actor_id": actor_id, "username": username}).one_or_none()
    if target is None:
        raise ForbiddenRole
    if target.role is None:
        raise AccountNotFound
    return target.role


def assign_role(connection: Connection, actor_id: UUID, username: str, role: Role) -> RoleChange | None:
    lock_role(connection, actor_id, admin_only=True)
    target = connection.execute(text(TARGET_ACCOUNT), {"username": username}).mappings().one_or_none()
    if target is None:
        raise AccountNotFound
    previous_role = target["role"]
    if previous_role == role:
        return None
    if previous_role == "ADMIN":
        other_admin = connection.execute(text("""
            SELECT EXISTS (SELECT 1 FROM public.users WHERE role = 'ADMIN' AND id <> :id)
        """), {"id": target["id"]}).scalar_one()
        if not other_admin:
            raise LastAdmin

    connection.execute(
        text("UPDATE public.users SET role = :role WHERE id = :id"),
        {"id": target["id"], "role": role},
    )
    return RoleChange(target["id"], previous_role)
