"""HTTP routes for discussion roots and paged comment threads."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.auth.http import Viewer, parse_json, require_mutation
from app.auth.repository import Actor
from app.comments import repository
from app.comments.cursor import decode_reply_cursor, encode_reply_cursor
from app.videos.cursor import decode_cursor, encode_cursor
from app.videos.repository import lock_watchable_video


router = APIRouter(prefix="/api/v1/videos")
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(alias="cursor", min_length=1, max_length=2048)]
VerifiedActor = Annotated[Actor, Depends(require_mutation)]


class CommentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    content: str = Field(min_length=1, max_length=4000)

    @field_validator("content")
    @classmethod
    def check_content(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("Expected nonempty text without NUL")
        return value


class ReplyInput(CommentInput):
    reply_to_id: UUID


async def read_comment(request: Request) -> CommentInput:
    return await parse_json(request, CommentInput)


async def read_reply(request: Request) -> ReplyInput:
    return await parse_json(request, ReplyInput)


def page(
    request: Request, video_id: UUID, viewer: UUID | None,
    limit: int, token: str | None, root_id: UUID | None = None,
):
    key = request.app.state.auth.csrf_key
    scope = (f"listComments-v1:{video_id}:None:{viewer}" if root_id is None
             else f"listReplies-v2:{video_id}:{root_id}:{viewer}").encode("ascii")
    try:
        decode = decode_cursor if root_id is None else decode_reply_cursor
        after = decode(key, scope, token) if token else None
        with request.app.state.engine.connect() as connection:
            items = repository.list_comments(connection, video_id, viewer, root_id, limit + 1, after)
    except ValueError as error:
        raise HTTPException(422) from error
    except repository.CommentNotFound:
        raise HTTPException(404) from None

    next_cursor = None
    if len(items) > limit:
        items.pop()
        last = items[-1]
        next_cursor = (encode_cursor(key, scope, last["created_at"], last["id"]) if root_id is None
                       else encode_reply_cursor(key, scope, last["id"]))
    return {"items": items, "next_cursor": next_cursor}


@router.get("/{video_id}/comments", operation_id="listComments")
def list_comments(request: Request, video_id: UUID, viewer: Viewer,
                  limit: Limit = 20, cursor: Cursor = None):
    return page(request, video_id, viewer, limit, cursor)


@router.get("/{video_id}/comments/{comment_id}/replies", operation_id="listReplies")
def list_replies(request: Request, video_id: UUID, comment_id: UUID, viewer: Viewer,
                 limit: Limit = 20, cursor: Cursor = None):
    return page(request, video_id, viewer, limit, cursor, comment_id)


def create(
    request: Request, video_id: UUID, actor: Actor, content: str,
    root_id: UUID | None = None, parent_id: UUID | None = None,
):
    try:
        with request.app.state.engine.begin() as connection:
            if not lock_watchable_video(connection, video_id, actor.id):
                raise HTTPException(404)
            return repository.add_comment(connection, video_id, actor.id, content, root_id, parent_id)
    except repository.CommentNotFound:
        raise HTTPException(404) from None
    except repository.DepthLimit:
        raise HTTPException(422, detail=f"Максимальная глубина обсуждения — {repository.MAX_DEPTH} уровней ответов.") from None
    except repository.InvalidThread:
        raise HTTPException(422) from None


@router.post("/{video_id}/comments", status_code=201, operation_id="addComment")
def add_comment(request: Request, video_id: UUID, actor: VerifiedActor,
                comment: Annotated[CommentInput, Depends(read_comment)]):
    return create(request, video_id, actor, comment.content)


@router.post("/{video_id}/comments/{comment_id}/replies", status_code=201, operation_id="reply")
def reply(request: Request, video_id: UUID, comment_id: UUID, actor: VerifiedActor,
          comment: Annotated[ReplyInput, Depends(read_reply)]):
    return create(request, video_id, actor, comment.content, comment_id, comment.reply_to_id)


@router.patch("/{video_id}/comments/{comment_id}", operation_id="updateComment")
def update_comment(request: Request, video_id: UUID, comment_id: UUID, actor: VerifiedActor,
                   comment: Annotated[CommentInput, Depends(read_comment)]):
    try:
        with request.app.state.engine.begin() as connection:
            if not lock_watchable_video(connection, video_id, actor.id):
                raise HTTPException(404)
            return repository.update_comment(connection, video_id, comment_id, actor.id, comment.content)
    except repository.CommentNotFound:
        raise HTTPException(404) from None


@router.delete("/{video_id}/comments/{comment_id}", status_code=204, operation_id="deleteComment")
def delete_comment(request: Request, video_id: UUID, comment_id: UUID, actor: VerifiedActor,
                   include_changes: bool = False):
    try:
        with request.app.state.engine.begin() as connection:
            if not lock_watchable_video(connection, video_id, actor.id):
                raise HTTPException(404)
            changes = repository.delete_comment(
                connection, video_id, comment_id, actor.id, include_changes=include_changes,
            )
    except repository.CommentNotFound:
        raise HTTPException(404) from None
    if changes is not None:
        return JSONResponse(jsonable_encoder({"items": changes}))
    return Response(status_code=204)
