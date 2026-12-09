"""Browser entry point for qualified video views."""

import hmac
import re
from secrets import token_bytes
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth import security
from app.auth.http import BrowserContext, check_guest_mutation, parse_json, set_cookie
from app.videos import views


router = APIRouter(prefix="/api/v1/videos")
GUEST_COOKIE = "yc_viewer"
GUEST_TTL = 30 * 24 * 3600


class ViewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    played_ms: int = Field(ge=0, le=views.MAX_PLAYED_MS)


async def read_view_input(request: Request) -> ViewInput:
    return await parse_json(request, ViewInput)


def guest_signature(key: bytes, identity: bytes) -> bytes:
    return hmac.digest(key, b"clonetube-video-view-v1:" + identity, "sha256")


def read_guest(request: Request) -> tuple[str | None, bytes | None]:
    values = []
    for header in request.headers.getlist("cookie"):
        for pair in header.split(";"):
            name, _, value = pair.strip().partition("=")
            if name.strip() == GUEST_COOKIE:
                values.append(value)
    if len(values) > 1:
        raise HTTPException(403)
    token = values[0] if values else None
    raw = security.decode_token(token, 64)
    if raw is not None and hmac.compare_digest(raw[32:], guest_signature(request.app.state.auth.csrf_key, raw[:32])):
        return token, raw[:32]
    return None, None


def new_guest_identity(request: Request, key: bytes) -> bytes:
    bootstrap = request.headers.getlist("x-view-bootstrap")
    if not bootstrap:
        return token_bytes(32)
    if bootstrap == ["cookie-only"]:
        raise HTTPException(409, "Для выдачи cookie зрителя требуется идентификатор инициализации")
    if len(bootstrap) != 1 or not re.fullmatch(r"[a-f0-9]{32}", bootstrap[0]):
        raise HTTPException(422)
    # This optional nonce converges simultaneous initializations without exposing
    # a guest key or letting a client select an account identity.
    return hmac.digest(key, b"clonetube-view-bootstrap-v1:" + bytes.fromhex(bootstrap[0]), "sha256")


@router.post("/{video_id}/views", operation_id="registerVideoView")
def register_video_view(
    request: Request,
    response: Response,
    video_id: UUID,
    context: Annotated[BrowserContext, Depends(check_guest_mutation)],
    payload: Annotated[ViewInput, Depends(read_view_input)],
) -> views.ViewResult:
    user_id = context.session.actor.id if context.session is not None else None
    token, guest = read_guest(request) if user_id is None else (None, None)
    try:
        with request.app.state.engine.begin() as connection:
            result = views.register_view(connection, video_id, user_id, guest, payload.played_ms)
    except views.ViewUnavailable as error:
        raise HTTPException(404) from error
    except views.ViewBelowThreshold as error:
        raise HTTPException(422, "Порог просмотра не достигнут") from error

    auth = request.app.state.auth
    if result is None:
        identity = new_guest_identity(request, auth.csrf_key)
        token = security.encode_token(identity + guest_signature(auth.csrf_key, identity))
        set_cookie(response, GUEST_COOKIE, token, GUEST_TTL, auth.secure)
        raise HTTPException(
            409, "Повторите запрос с выданной cookie зрителя",
            headers={"Set-Cookie": response.headers["Set-Cookie"]},
        )
    if token is not None:
        set_cookie(response, GUEST_COOKIE, token, GUEST_TTL, auth.secure)
    return result
