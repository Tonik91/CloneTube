"""FastAPI routes and request guards for browser authentication."""

import hmac
import time
from dataclasses import asdict, dataclass
from typing import Annotated, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.auth import repository, security, service
from app.preferences.schemas import PreferencesInput


COOKIE_NAMES = frozenset(("yc_session", "yc_pre", "yc_csrf"))
router = APIRouter(prefix="/api/v1")
Input = TypeVar("Input", bound=BaseModel)


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    email: str = Field(min_length=3, max_length=320)
    username: str = Field(max_length=320)
    password: str = Field(min_length=12, max_length=128)
    preferences: PreferencesInput | None = None


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    identifier: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=128)


@dataclass(frozen=True)
class BrowserContext:
    cookies: dict[str, str]
    session: repository.Session | None
    session_hash: bytes | None


def read_browser_context(
    request: Request, *, required: bool = False, reject_duplicates: bool = False,
) -> BrowserContext:
    cookies = {}
    duplicate_names = set()
    for header in request.headers.getlist("cookie"):
        for pair in header.split(";"):
            name, separator, value = pair.strip().partition("=")
            name = name.strip()
            if name not in COOKIE_NAMES:
                continue
            if name in cookies:
                duplicate_names.add(name)
            cookies[name] = value if separator else ""

    for name in duplicate_names:
        del cookies[name]
    if "yc_session" in duplicate_names:
        # Issue fresh pre-auth cookies for a guest context with ambiguous identity.
        cookies.clear()
    session_hash = security.token_hash(cookies.get("yc_session"))
    session = None
    if session_hash is not None:
        with request.app.state.engine.connect() as connection:
            session = repository.find_session(connection, session_hash)
    if required and session is None:
        raise HTTPException(401)
    if reject_duplicates and duplicate_names:
        raise HTTPException(403)
    return BrowserContext(cookies, session, session_hash)


def check_origin_csrf(request: Request, context: BrowserContext) -> None:
    settings = request.app.state.auth
    if request.headers.getlist("origin") != [settings.origin]:
        raise HTTPException(403)

    tokens = request.headers.getlist("x-csrf-token")
    cookie_token = context.cookies.get("yc_csrf", "")
    if (
        len(tokens) != 1
        or len(cookie_token) != security.CSRF_TOKEN_LENGTH
        or not cookie_token.isascii()
        or not tokens[0].isascii()
        or not hmac.compare_digest(tokens[0], cookie_token)
    ):
        raise HTTPException(403)
    binding = (
        context.session_hash if context.session is not None
        else security.token_hash(context.cookies.get("yc_pre"))
    )
    if binding is None or not security.check_csrf(
        settings.csrf_key, cookie_token, binding, context.session is not None, int(time.time())
    ):
        raise HTTPException(403)


def current_actor(request: Request) -> repository.Actor:
    return read_browser_context(request, required=True).session.actor


def read_viewer(request: Request) -> UUID | None:
    session = read_browser_context(request).session
    return session.actor.id if session is not None else None


Viewer = Annotated[UUID | None, Depends(read_viewer)]


def require_mutation(request: Request) -> repository.Actor:
    context = read_browser_context(request, required=True, reject_duplicates=True)
    check_origin_csrf(request, context)
    return context.session.actor


def check_guest_mutation(request: Request) -> BrowserContext:
    context = read_browser_context(request, reject_duplicates=True)
    check_origin_csrf(request, context)
    return context


async def parse_json(request: Request, model: type[Input]) -> Input:
    values = request.headers.getlist("content-type")
    if len(values) != 1 or values[0].partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415)

    body = bytearray()
    async for chunk in request.stream():
        # Covers all contract-valid bodies, including maximally escaped Unicode.
        if len(body) + len(chunk) > 64 * 1024:
            raise HTTPException(422)
        body.extend(chunk)
    try:
        return model.model_validate_json(body)
    except ValidationError as error:
        raise HTTPException(422) from error


async def read_credentials(request: Request) -> Credentials:
    return await parse_json(request, Credentials)


async def read_login(request: Request) -> Login:
    return await parse_json(request, Login)


def set_cookie(response: Response, name: str, value: str, ttl: int, secure: bool) -> None:
    response.set_cookie(
        name, value, max_age=ttl, secure=secure, httponly=True, samesite="lax", path="/",
    )


@router.get("/auth/csrf")
def get_csrf(request: Request, response: Response):
    context = read_browser_context(request)
    settings = request.app.state.auth
    if context.session is not None:
        binding = context.session_hash
        expires = int(context.session.expires_at.timestamp())
    else:
        expires = None
        binding = security.token_hash(context.cookies.get("yc_pre"))
        if binding is None:
            preauth = security.new_browser_token()
            binding = security.token_hash(preauth)
            set_cookie(response, "yc_pre", preauth, security.CSRF_TTL, settings.secure)

    now = int(time.time())
    authenticated = context.session is not None
    existing = context.cookies.get("yc_csrf", "")
    # Avoid rotating a token another request can use, except near its deadline.
    check_at = now + 15 if expires is None or expires > now + 15 else now
    if security.check_csrf(settings.csrf_key, existing, binding, authenticated, check_at):
        return {"csrf_token": existing}

    token = security.issue_csrf(settings.csrf_key, binding, authenticated, now, expires)
    max_age = security.CSRF_TTL if expires is None else min(security.CSRF_TTL, max(0, expires - now))
    set_cookie(response, "yc_csrf", token, max_age, settings.secure)
    return {"csrf_token": token}


@router.post("/auth/register", status_code=201)
def register(
    request: Request,
    _context: Annotated[BrowserContext, Depends(check_guest_mutation)],
    credentials: Annotated[Credentials, Depends(read_credentials)],
):
    try:
        actor = service.register(
            request.app.state.engine, credentials.email, credentials.username, credentials.password,
            preferences=credentials.preferences.snapshot() if credentials.preferences is not None else None,
        )
    except ValueError as error:
        raise HTTPException(422) from error
    except service.AccountConflict as error:
        raise HTTPException(409, "Email или имя пользователя уже заняты") from error
    return asdict(actor)


@router.post("/auth/login")
def login(
    request: Request,
    response: Response,
    context: Annotated[BrowserContext, Depends(check_guest_mutation)],
    credentials: Annotated[Login, Depends(read_login)],
):
    result = service.login(
        request.app.state.engine, credentials.identifier, credentials.password,
        context.cookies.get("yc_session"),
    )
    if result is None:
        raise HTTPException(401, "Неверный идентификатор или пароль")
    actor, token = result
    secure = request.app.state.auth.secure
    set_cookie(response, "yc_session", token, security.SESSION_TTL, secure)
    for name in ("yc_pre", "yc_csrf"):
        set_cookie(response, name, "", 0, secure)
    return asdict(actor)


@router.post("/auth/logout", status_code=204)
def logout(request: Request):
    context = read_browser_context(request, required=True, reject_duplicates=True)
    check_origin_csrf(request, context)
    with request.app.state.engine.begin() as connection:
        repository.revoke_session(connection, context.session_hash)
    response = Response(status_code=204)
    for name in sorted(COOKIE_NAMES):
        set_cookie(response, name, "", 0, request.app.state.auth.secure)
    return response


@router.get("/me")
def me(actor: Annotated[repository.Actor, Depends(current_actor)]):
    return asdict(actor)
