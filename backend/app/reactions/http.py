"""HTTP boundary for video reactions."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from app.auth.http import parse_json, require_mutation
from app.auth.repository import Actor
from app.reactions.repository import Reaction, change_reaction
from app.videos.repository import lock_watchable_video


router = APIRouter(prefix="/api/v1/videos")


class ReactionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Reaction


async def read_reaction(request: Request) -> ReactionInput:
    return await parse_json(request, ReactionInput)


def mutate(request: Request, video_id: UUID, actor: Actor, kind: Reaction | None):
    with request.app.state.engine.begin() as connection:
        if not lock_watchable_video(connection, video_id, actor.id):
            raise HTTPException(404)
        return change_reaction(connection, video_id, actor.id, kind)


@router.put("/{video_id}/reaction", operation_id="setReaction")
def set_reaction(
    request: Request, video_id: UUID,
    actor: Annotated[Actor, Depends(require_mutation)],
    reaction: Annotated[ReactionInput, Depends(read_reaction)],
):
    return mutate(request, video_id, actor, reaction.kind)


@router.delete("/{video_id}/reaction", operation_id="clearReaction")
def clear_reaction(
    request: Request, video_id: UUID,
    actor: Annotated[Actor, Depends(require_mutation)],
):
    return mutate(request, video_id, actor, None)
