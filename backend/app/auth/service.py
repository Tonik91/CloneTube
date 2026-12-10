"""Account registration and credential exchange."""

from uuid import uuid4

from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from app.auth import repository, security
from app.preferences import repository as preferences_repository
from app.preferences.model import AccountPreferences


class AccountConflict(Exception):
    pass


def register(
    engine: Engine, email: str, username: str, password: str, *, preferences: AccountPreferences | None = None,
) -> repository.Actor:
    email = security.normalize_email(email)
    username = security.normalize_username(username)
    password_hash = security.hash_password(password)
    try:
        with engine.begin() as connection:
            repository.lock_account_roles(connection, shared=True)
            actor = repository.create_account(
                connection, email=email, username=username, password_hash=password_hash,
                user_id=uuid4(),
            )
            if preferences is not None:
                preferences_repository.save(connection, actor.id, preferences)
            return actor
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23505":
            raise
        raise AccountConflict from error


def login(
    engine: Engine, identifier: str, password: str, old_browser_token: str | None
) -> tuple[repository.Actor, str] | None:
    is_email = "@" in identifier
    normalize = security.normalize_email if is_email else security.normalize_username
    try:
        identifier = normalize(identifier)
    except ValueError:
        security.verify_password(None, password)
        return None
    with engine.connect() as connection:
        credentials = repository.find_credentials(connection, identifier, is_email=is_email)
    if not security.verify_password(credentials["password_hash"] if credentials else None, password):
        return None

    new_browser_token = security.new_browser_token()
    with engine.begin() as connection:
        actor = repository.replace_session(
            connection, credentials["id"], security.token_hash(new_browser_token),
            security.token_hash(old_browser_token),
        )
    return actor, new_browser_token
