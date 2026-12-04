"""Apply a private deployment seed manifest after database migrations."""

import argparse
from fcntl import LOCK_EX, flock
import os
from secrets import token_hex
import stat
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.auth.repository import create_account, lock_account_roles
from app.auth.security import hash_password, normalize_email, normalize_username
from app.db import create_database_engine
from app.settings import DatabaseSettings


class BootstrapError(Exception):
    pass


AUTHOR_SLOTS = tuple(f"AUTHOR{number:02d}" for number in range(1, 10))
DEMO_ROLES = ("ADMIN", "MODERATOR", "USER")
MANIFEST_LIMIT = 16 * 1024


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    username: str = Field(max_length=320)
    email: str = Field(max_length=320)
    password: str = Field(min_length=12, max_length=128, repr=False)
    role: Literal["USER", "MODERATOR", "ADMIN"]
    slot: str | None = None

    @property
    def key(self) -> str:
        return self.slot or self.role


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    profile: Literal["demo", "production"]
    accounts: list[Account] = Field(min_length=1, max_length=12)


def users_exist(connection: Connection) -> bool:
    return connection.execute(text("SELECT EXISTS (SELECT 1 FROM public.users)")).scalar_one()


def check_empty(engine: Engine) -> None:
    with engine.begin() as connection:
        lock_account_roles(connection)
        if users_exist(connection):
            raise BootstrapError("Restore the original bootstrap manifest for the existing database")


def prepare_accounts(manifest: Manifest, profile: str) -> list[Account]:
    roles = DEMO_ROLES if profile == "demo" else ("ADMIN",)
    base = tuple(sorted(account.role for account in manifest.accounts if account.slot is None))
    authors = [account for account in manifest.accounts if account.slot is not None]
    if (
        manifest.profile != profile or base != roles
        or authors and (
            profile != "demo" or any(account.role != "USER" or account.slot not in AUTHOR_SLOTS for account in authors)
            or tuple(sorted(account.slot for account in authors)) != AUTHOR_SLOTS
        )
    ):
        raise BootstrapError("Bootstrap manifest accounts do not match the deployment profile")
    accounts = [
        account.model_copy(update={
            "username": normalize_username(account.username),
            "email": normalize_email(account.email),
        })
        for account in manifest.accounts
    ]
    for attribute in ("id", "email", "username"):
        if len({getattr(account, attribute) for account in accounts}) != len(accounts):
            raise BootstrapError("Duplicate bootstrap account identifiers")
    if any(account.id.version != 4 for account in accounts):
        raise BootstrapError("Bootstrap account IDs must be version 4 UUIDs")
    return accounts


def apply_manifest(engine: Engine, manifest: Manifest, profile: str) -> None:
    accounts = prepare_accounts(manifest, profile)
    with engine.begin() as connection:
        lock_account_roles(connection)
        empty = not users_exist(connection)
        base = [account for account in accounts if account.slot is None]
        for account in base:
            if empty:
                _insert_account(connection, account)
            elif not _matches_account(connection, account):
                raise BootstrapError("Bootstrap manifest conflicts with existing accounts")
        if profile == "demo":
            _apply_author_slots(connection, [account for account in accounts if account.slot is not None])


def _insert_account(connection: Connection, account: Account) -> None:
    create_account(
        connection, user_id=account.id, username=account.username, email=account.email,
        password_hash=hash_password(account.password), role=account.role,
    )


def _matches_account(connection: Connection, account: Account) -> bool:
    matches = connection.execute(
        text("""
            SELECT u.id, u.username, u.email, c.id AS channel_id
            FROM public.users AS u
            LEFT JOIN public.channels AS c ON c.user_id = u.id
            WHERE u.id = :id OR u.username = :username OR u.email = :email
        """),
        dict(id=account.id, username=account.username, email=account.email),
    ).mappings().all()
    if not matches:
        return False
    if len(matches) == 1:
        match = matches[0]
        if (
            match["id"] == account.id and match["username"] == account.username
            and match["email"] == account.email and match["channel_id"] is not None
        ):
            return True
    raise BootstrapError("Bootstrap manifest conflicts with existing accounts")


def _apply_author_slots(connection: Connection, authors: list[Account]) -> None:
    expected = {author.slot: author.id for author in authors}
    existing = dict(connection.execute(text("SELECT slot, user_id FROM clonetube_demo.bootstrap_authors")).all())
    if existing:
        if existing != expected or not all(_matches_account(connection, author) for author in authors):
            raise BootstrapError("Restore the original demo author slots for this installation")
        return
    for author in authors:
        if _matches_account(connection, author):
            raise BootstrapError("Bootstrap author conflicts with an existing account")
        _insert_account(connection, author)
        connection.execute(text("""
            INSERT INTO clonetube_demo.bootstrap_authors (slot, user_id) VALUES (:slot, :user_id)
        """), {"slot": author.slot, "user_id": author.id})


def load_manifest(source: str) -> Manifest:
    if source == "-":
        return Manifest.model_validate_json(sys.stdin.buffer.read(MANIFEST_LIMIT + 1))
    path = Path(source)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        quality = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(quality.st_mode) or stat.S_IMODE(quality.st_mode) != 0o600
            or quality.st_uid != os.getuid() or quality.st_nlink != 1 or quality.st_size > MANIFEST_LIMIT
        ):
            raise BootstrapError("Bootstrap manifest must be an owner-only regular file")
        return Manifest.model_validate_json(stream.read(MANIFEST_LIMIT + 1))


def extend_demo_manifest(path: Path) -> None:
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise BootstrapError("Demo credentials directory must be owner-only")
        flock(directory, LOCK_EX)
        manifest = load_manifest(str(path))
        accounts = prepare_accounts(manifest, "demo")
        if any(account.slot is not None for account in accounts):
            return
        for slot in AUTHOR_SLOTS:
            username = f"{slot.lower()}_{token_hex(4)}"
            manifest.accounts.append(Account(
                id=uuid4(), role="USER", slot=slot, username=username,
                email=f"{username}@clonetube.invalid", password=token_hex(32),
            ))
        prepare_accounts(manifest, "demo")
        temporary = None
        try:
            with NamedTemporaryFile(dir=path.parent, prefix=".new.", delete=False) as stream:
                temporary = Path(stream.name).name
                stream.write((manifest.model_dump_json(exclude_none=True) + "\n").encode())
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
            temporary = None
            os.fsync(directory)
        finally:
            if temporary is not None:
                os.unlink(temporary, dir_fd=directory)
    finally:
        os.close(directory)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", nargs="?", help="Private manifest path or - for standard input")
    parser.add_argument("--profile", choices=("demo", "production"))
    parser.add_argument("--check-empty", action="store_true")
    parser.add_argument("--extend-demo", action="store_true")
    args = parser.parse_args()
    if args.check_empty and (args.manifest or args.profile or args.extend_demo):
        parser.error("--check-empty is a separate operation")
    if not args.check_empty and (args.manifest is None or args.profile is None):
        parser.error("manifest and --profile are required")
    if args.extend_demo and (args.profile != "demo" or args.manifest == "-"):
        parser.error("--extend-demo requires a private demo manifest path")

    try:
        if args.extend_demo:
            extend_demo_manifest(Path(args.manifest))
            return
        engine = create_database_engine(DatabaseSettings(os.environ).url)
        try:
            if args.check_empty:
                check_empty(engine)
            else:
                apply_manifest(engine, load_manifest(args.manifest), args.profile)
        finally:
            engine.dispose()
    except BootstrapError as error:
        raise SystemExit(str(error)) from None
    except Exception:
        raise SystemExit("Bootstrap configuration, manifest, or database is unavailable") from None


if __name__ == "__main__":
    main()
