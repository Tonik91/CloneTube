"""Studio endpoints for the current owner."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.auth.http import current_actor, parse_json, require_mutation
from app.auth.repository import Actor
from app.videos import cursor, management, repository


router = APIRouter(prefix="/api/v1/me")
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(alias="cursor", min_length=1, max_length=2048)]
Username = Annotated[str, Path(pattern=r"^[a-z0-9_]{3,32}$")]
Owner = Annotated[Actor, Depends(current_actor)]
VerifiedOwner = Annotated[Actor, Depends(require_mutation)]
Title = Annotated[str, Field(min_length=1, max_length=120)]
Description = Annotated[str, Field(max_length=5000)]
Visibility = Literal["PUBLIC", "PRIVATE"]


class VideoInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: Title
    description: Description = ""
    visibility: Visibility

    @field_validator("title", "description")
    @classmethod
    def check_text(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Text cannot contain NUL")
        return value

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Title cannot be blank")
        return value


class VideoPatch(VideoInput):
    title: Title | None = None
    description: Description | None = None
    visibility: Visibility | None = None

    @model_validator(mode="after")
    def check_fields(self):
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Expected at least one non-null field")
        return self


async def read_video_input(request: Request) -> VideoInput:
    return await parse_json(request, VideoInput)


async def read_video_patch(request: Request) -> VideoPatch:
    return await parse_json(request, VideoPatch)


def read_cursor(key: bytes, scope: bytes, token: str | None):
    try:
        return cursor.decode_cursor(key, scope, token) if token else None
    except ValueError as error:
        raise HTTPException(422) from error


def page_result(key: bytes, scope: bytes, items: list[dict], limit: int, *, cursor_id: str = "id") -> dict:
    next_cursor = None
    if len(items) > limit:
        items.pop()
        last = items[-1]
        next_cursor = cursor.encode_cursor(key, scope, last["created_at"], last[cursor_id])
    return {"items": items, "next_cursor": next_cursor}


@router.post("/videos", status_code=201, operation_id="createVideo")
def create_video(
    request: Request,
    actor: VerifiedOwner,
    video: Annotated[VideoInput, Depends(read_video_input)],
):
    try:
        with request.app.state.engine.begin() as connection:
            return repository.create_video(
                connection, actor.id, video.title, video.description, video.visibility,
            )
    except repository.CardRateLimited as error:
        raise HTTPException(429, headers={"Retry-After": str(error.retry_after)}) from error


@router.get("/videos", operation_id="listStudio")
def list_videos(
    request: Request,
    actor: Owner,
    limit: Limit = 20,
    cursor_token: Cursor = None,
):
    key = request.app.state.auth.csrf_key
    scope = cursor.studio_scope(actor.id)
    after = read_cursor(key, scope, cursor_token)
    with request.app.state.engine.connect() as connection:
        items = repository.list_studio_videos(connection, actor.id, limit + 1, after)
    return page_result(key, scope, items, limit)


@router.get("/videos/{video_id}", operation_id="getStudio")
def get_video(
    request: Request,
    actor: Owner,
    video_id: UUID,
):
    with request.app.state.engine.connect() as connection:
        video = repository.get_studio_video(connection, video_id, actor.id)
    if video is None:
        raise HTTPException(404)
    return video


@router.patch("/videos/{video_id}", operation_id="updateVideo")
def update_video(
    request: Request, actor: VerifiedOwner, video_id: UUID,
    patch: Annotated[VideoPatch, Depends(read_video_patch)],
):
    try:
        with request.app.state.engine.begin() as connection:
            return management.update_video(connection, video_id, actor.id, **patch.model_dump(exclude_unset=True))
    except management.VideoNotFound:
        raise HTTPException(404) from None


@router.delete("/videos/{video_id}", status_code=204, operation_id="deleteVideo")
def delete_video(request: Request, actor: VerifiedOwner, video_id: UUID):
    try:
        management.delete_video(request.app.state.engine, video_id, actor.id)
    except management.VideoNotFound:
        raise HTTPException(404) from None
    except management.DeleteUnavailable:
        raise HTTPException(503) from None
    return Response(status_code=204)


@router.get("/videos/{video_id}/grants", operation_id="listGrants")
def list_grants(
    request: Request, actor: Owner, video_id: UUID, limit: Limit = 20, cursor_token: Cursor = None,
):
    key = request.app.state.auth.csrf_key
    scope = b"listGrants-v1" + actor.id.bytes + video_id.bytes
    after = read_cursor(key, scope, cursor_token)
    try:
        with request.app.state.engine.connect() as connection:
            items = management.list_grants(connection, video_id, actor.id, limit + 1, after)
    except management.VideoNotFound:
        raise HTTPException(404) from None
    result = page_result(key, scope, items, limit, cursor_id="user_id")
    for item in items:
        del item["user_id"]
    return result


def set_grant(request: Request, actor: Actor, video_id: UUID, username: str, *, grant: bool) -> Response:
    try:
        with request.app.state.engine.begin() as connection:
            management.set_grant(connection, video_id, actor.id, username, grant=grant)
    except management.VideoNotFound:
        raise HTTPException(404) from None
    except management.GrantConflict:
        raise HTTPException(409, "Доступ можно выдать или отозвать только для другого пользователя приватного видео.") from None
    return Response(status_code=204)


@router.put("/videos/{video_id}/grants/{username}", status_code=204, operation_id="grantAccess")
def grant_access(request: Request, actor: VerifiedOwner, video_id: UUID, username: Username):
    return set_grant(request, actor, video_id, username, grant=True)


@router.delete("/videos/{video_id}/grants/{username}", status_code=204, operation_id="revokeAccess")
def revoke_access(request: Request, actor: VerifiedOwner, video_id: UUID, username: Username):
    return set_grant(request, actor, video_id, username, grant=False)


@router.get("/shared-videos", operation_id="listShared")
def list_shared_videos(request: Request, actor: Owner, limit: Limit = 20, cursor_token: Cursor = None):
    key = request.app.state.auth.csrf_key
    scope = b"listShared-v1" + actor.id.bytes
    after = read_cursor(key, scope, cursor_token)
    with request.app.state.engine.connect() as connection:
        items = repository.list_shared_videos(connection, actor.id, limit + 1, after)
    for card in items:
        card["thumbnail_url"] = str(request.app.url_path_for("getThumbnail", video_id=card["id"]))
    return page_result(key, scope, items, limit)
