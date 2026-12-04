"""FastAPI endpoints for channel playlists and their visible video order."""

import hmac
from contextlib import contextmanager
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.auth.http import Viewer, parse_json, require_mutation
from app.auth.repository import Actor
from app.playlists import cursor, repository
from app.videos import cursor as chronological_cursor


router = APIRouter(prefix="/api/v1")
VerifiedOwner = Annotated[Actor, Depends(require_mutation)]
Username = Annotated[str, Path(pattern=r"^[a-z0-9_]{3,32}$")]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(alias="cursor", min_length=1, max_length=2048)]
Title = Annotated[str, Field(min_length=1, max_length=120)]
Description = Annotated[str, Field(max_length=2000)]
Visibility = Literal["PUBLIC", "PRIVATE"]


class PlaylistInput(BaseModel):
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


class PlaylistPatch(PlaylistInput):
    title: Title | None = None
    description: Description | None = None
    visibility: Visibility | None = None

    @model_validator(mode="after")
    def check_fields(self):
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Expected at least one non-null field")
        return self


class PositionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    before_video_id: UUID | None


async def read_playlist(request: Request) -> PlaylistInput:
    return await parse_json(request, PlaylistInput)


async def read_patch(request: Request) -> PlaylistPatch:
    return await parse_json(request, PlaylistPatch)


async def read_position(request: Request) -> PositionInput:
    return await parse_json(request, PositionInput)


@contextmanager
def playlist_connection(request: Request, *, write: bool = False):
    engine = request.app.state.engine
    try:
        with (engine.begin() if write else engine.connect()) as connection:
            yield connection
    except repository.PlaylistNotFound:
        raise HTTPException(404) from None


@router.get("/channels/{username}/playlists", operation_id="listPlaylists")
def list_playlists(
    request: Request, username: Username, viewer: Viewer, limit: Limit = 20, cursor_token: Cursor = None,
):
    key = request.app.state.auth.csrf_key
    scope = b"listPlaylists-v1:" + username.encode("ascii") + b":" + (viewer.bytes if viewer else b"")
    try:
        after = chronological_cursor.decode_cursor(key, scope, cursor_token) if cursor_token else None
    except ValueError:
        raise HTTPException(422) from None

    with playlist_connection(request) as connection:
        items = repository.list_playlists(connection, username, viewer, limit + 1, after)
    next_cursor = None
    if len(items) > limit:
        items.pop()
        last = items[-1]
        next_cursor = chronological_cursor.encode_cursor(key, scope, last["created_at"], last["id"])
    return {"items": items, "next_cursor": next_cursor}


@router.post("/playlists", status_code=201, operation_id="createPlaylist")
def create_playlist(request: Request, actor: VerifiedOwner, payload: Annotated[PlaylistInput, Depends(read_playlist)]):
    with playlist_connection(request, write=True) as connection:
        return repository.create_playlist(connection, actor.id, **payload.model_dump())


@router.get("/playlists/{playlist_id}", operation_id="getPlaylist")
def get_playlist(request: Request, playlist_id: UUID, viewer: Viewer):
    with playlist_connection(request) as connection:
        return repository.get_playlist(connection, playlist_id, viewer)


@router.patch("/playlists/{playlist_id}", operation_id="updatePlaylist")
def update_playlist(
    request: Request, playlist_id: UUID, actor: VerifiedOwner,
    patch: Annotated[PlaylistPatch, Depends(read_patch)],
):
    with playlist_connection(request, write=True) as connection:
        return repository.update_playlist(connection, playlist_id, actor.id, **patch.model_dump(exclude_unset=True))


@router.delete("/playlists/{playlist_id}", status_code=204, operation_id="deletePlaylist")
def delete_playlist(request: Request, playlist_id: UUID, actor: VerifiedOwner):
    with playlist_connection(request, write=True) as connection:
        repository.delete_playlist(connection, playlist_id, actor.id)
    return Response(status_code=204)


@router.get("/playlists/{playlist_id}/items", operation_id="listItems")
def list_items(
    request: Request, playlist_id: UUID, viewer: Viewer, limit: Limit = 20, cursor_token: Cursor = None,
):
    key = request.app.state.auth.csrf_key
    scope = b"listItems-v1:" + playlist_id.bytes + (viewer.bytes if viewer else b"")
    try:
        anchor, expected = cursor.decode_item_cursor(key, scope, cursor_token) if cursor_token else (None, None)
    except ValueError:
        raise HTTPException(422) from None

    with playlist_connection(request) as connection:
        visible_ids, items = repository.list_items(connection, playlist_id, viewer, limit + 1, anchor)

    revision = cursor.ordered_revision(key, scope, visible_ids)
    if expected is not None and not hmac.compare_digest(expected, revision):
        raise HTTPException(409, "Доступный порядок изменился. Начните с первой страницы.")

    next_cursor = None
    if len(items) > limit:
        items.pop()
        next_cursor = cursor.encode_item_cursor(key, scope, UUID(items[-1]["id"]), revision)
    for item in items:
        item["thumbnail_url"] = str(request.app.url_path_for("getThumbnail", video_id=item["id"]))
    return {"items": items, "next_cursor": next_cursor}


@router.put("/playlists/{playlist_id}/items/{video_id}", status_code=204, operation_id="addItem")
def add_item(request: Request, playlist_id: UUID, video_id: UUID, actor: VerifiedOwner):
    with playlist_connection(request, write=True) as connection:
        repository.add_item(connection, playlist_id, actor.id, video_id)
    return Response(status_code=204)


@router.delete("/playlists/{playlist_id}/items/{video_id}", status_code=204, operation_id="removeItem")
def remove_item(request: Request, playlist_id: UUID, video_id: UUID, actor: VerifiedOwner):
    with playlist_connection(request, write=True) as connection:
        repository.remove_item(connection, playlist_id, actor.id, video_id)
    return Response(status_code=204)


@router.put("/playlists/{playlist_id}/items/{video_id}/position", status_code=204, operation_id="moveItem")
def move_item(
    request: Request, playlist_id: UUID, video_id: UUID, actor: VerifiedOwner,
    position: Annotated[PositionInput, Depends(read_position)],
):
    try:
        with playlist_connection(request, write=True) as connection:
            repository.move_item(connection, playlist_id, actor.id, video_id, position.before_video_id)
    except ValueError:
        raise HTTPException(422) from None
    return Response(status_code=204)


@router.delete("/playlists/{playlist_id}/unavailable-items", status_code=204, operation_id="clearUnavailableItems")
def clear_unavailable_items(request: Request, playlist_id: UUID, actor: VerifiedOwner):
    with playlist_connection(request, write=True) as connection:
        repository.clear_unavailable_items(connection, playlist_id, actor.id)
    return Response(status_code=204)
