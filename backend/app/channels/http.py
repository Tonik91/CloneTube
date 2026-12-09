"""Public channel profiles, channel mutations, and personal subscriptions."""

from io import BytesIO
from threading import BoundedSemaphore
from typing import Annotated, Self

from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from app.auth.http import Viewer, current_actor, parse_json, require_mutation
from app.auth.repository import Actor
from app.channels import images, repository
from app.channels.image_repository import ImageKind, read_slot
from app.media.response import PublishedObjectMissing, published_media_response
from app.videos.cursor import public_scope
from app.videos.http import Cursor, page_result, read_cursor
from app.videos.repository import list_subscription_videos as subscription_videos


router = APIRouter(prefix="/api/v1")
Username = Annotated[str, Path(pattern=r"^[a-z0-9_]{3,32}$")]
CurrentActor = Annotated[Actor, Depends(current_actor)]
VerifiedActor = Annotated[Actor, Depends(require_mutation)]
PREVIEW_LIMIT = 8
# Bounds streaming input and the number of pending decodes per process.
image_slots = BoundedSemaphore(2)


class ChannelPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        values = self.model_dump(exclude_unset=True)
        if not values or any(value is None or "\x00" in value for value in values.values()):
            raise ValueError("Expected at least one valid profile field")
        if self.display_name is not None and not self.display_name.strip():
            raise ValueError("Display name cannot be blank")
        return self


async def read_patch(request: Request) -> ChannelPatch:
    return await parse_json(request, ChannelPatch)


def profile_response(request: Request, row):
    profile = dict(row)
    for kind, route in (("avatar", "getAvatar"), ("banner", "getBanner")):
        token = profile.pop(f"{kind}_token")
        profile[f"{kind}_url"] = (
            str(request.app.url_path_for(route, username=profile["username"])) if token else None
        )
    return profile


@router.get("/channels/{username}", operation_id="getChannel")
def get_channel(request: Request, username: Username, viewer: Viewer):
    with request.app.state.engine.connect() as connection:
        row = repository.get_channel(connection, username, viewer)
    if row is None:
        raise HTTPException(404)
    return profile_response(request, row)


@router.patch("/me/channel", operation_id="updateChannel")
def update_channel(request: Request, actor: VerifiedActor,
                   patch: Annotated[ChannelPatch, Depends(read_patch)]):
    with request.app.state.engine.begin() as connection:
        row = repository.update_channel(connection, actor.id, actor.username, patch.display_name, patch.description)
    return profile_response(request, row)


def change_subscription(request: Request, username: str, actor: Actor, subscribe: bool):
    try:
        with request.app.state.engine.begin() as connection:
            return repository.change_subscription(connection, username, actor.id, subscribe)
    except repository.ChannelNotFound:
        raise HTTPException(404) from None
    except repository.OwnSubscription:
        raise HTTPException(403) from None


@router.put("/channels/{username}/subscription", operation_id="subscribe")
def subscribe(request: Request, username: Username, actor: VerifiedActor):
    return change_subscription(request, username, actor, True)


@router.delete("/channels/{username}/subscription", operation_id="unsubscribe")
def unsubscribe(request: Request, username: Username, actor: VerifiedActor):
    return change_subscription(request, username, actor, False)


def video_page(request: Request, key: bytes, scope: bytes, items: list[dict], limit: int) -> dict:
    page = page_result(key, scope, items, limit)
    for card in page["items"]:
        card["thumbnail_url"] = str(request.app.url_path_for("getThumbnail", video_id=card["id"]))
    return page


@router.get("/me/subscriptions", operation_id="listSubscriptions")
def list_subscriptions(
    request: Request,
    actor: CurrentActor,
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
    cursor_token: Cursor = None,
):
    key = request.app.state.auth.csrf_key
    scope = b"listSubscriptions-v1" + actor.id.bytes
    after = read_cursor(key, scope, cursor_token)
    with request.app.state.engine.connect() as connection:
        items = repository.list_subscriptions(connection, actor.id, limit + 1, after, PREVIEW_LIMIT + 1)

    page = page_result(key, scope, items, limit)
    page["items"] = [
        {
            "channel": profile_response(request, item["channel"]),
            "videos": video_page(request, key, public_scope(actor.id, None, item["id"]), item["videos"], PREVIEW_LIMIT),
        }
        for item in page["items"]
    ]
    return page


@router.get("/me/subscriptions/videos", operation_id="listSubscriptionVideos")
def list_subscription_videos(
    request: Request,
    actor: CurrentActor,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor_token: Cursor = None,
):
    key = request.app.state.auth.csrf_key
    scope = b"listSubscriptionVideos-v1" + actor.id.bytes
    after = read_cursor(key, scope, cursor_token)
    with request.app.state.engine.connect() as connection:
        items = subscription_videos(connection, actor.id, limit + 1, after)
    return video_page(request, key, scope, items, limit)


def channel_image_key(request: Request, username: str, kind: ImageKind) -> str:
    with request.app.state.engine.connect() as connection:
        row = repository.get_channel_images(connection, username)
    if row is None or row[f"{kind}_token"] is None:
        raise HTTPException(404)
    return images.image_key(row["id"], kind, row[f"{kind}_token"])


def channel_image(request: Request, username: str, kind: ImageKind):
    key = channel_image_key(request, username, kind)
    try:
        return published_media_response(request, key, "image/jpeg", report_missing=True)
    except PublishedObjectMissing:
        current = channel_image_key(request, username, kind)
        if current == key:
            raise HTTPException(503) from None
        return published_media_response(request, current, "image/jpeg")


@router.head("/channels/{username}/avatar", operation_id="headAvatar")
@router.get("/channels/{username}/avatar", name="getAvatar", operation_id="getAvatar")
def get_avatar(request: Request, username: Username):
    return channel_image(request, username, "avatar")


@router.head("/channels/{username}/banner", operation_id="headBanner")
@router.get("/channels/{username}/banner", name="getBanner", operation_id="getBanner")
def get_banner(request: Request, username: Username):
    return channel_image(request, username, "banner")


async def upload_image(request: Request, actor: Actor, kind: ImageKind):
    types = request.headers.getlist("content-type")
    format_name = images.FORMATS.get(types[0].partition(";")[0].strip().lower()) if len(types) == 1 else None
    if format_name is None:
        raise HTTPException(415)
    if not image_slots.acquire(blocking=False):
        raise HTTPException(429, headers={"Retry-After": "1"})
    engine = request.app.state.engine

    def current_slot():
        with engine.connect() as connection:
            return read_slot(connection, actor.id, kind)

    try:
        slot = await run_in_threadpool(current_slot)
        with BytesIO() as body:
            async for chunk in request.stream():
                if body.tell() + len(chunk) > images.IMAGE_LIMITS[kind]:
                    raise HTTPException(413)
                body.write(chunk)
            body.seek(0)
            row = await run_in_threadpool(
                images.replace_image, engine, request.app.state.storage,
                actor.id, actor.username, kind, slot, body, format_name,
            )
    except images.InvalidImage:
        raise HTTPException(422) from None
    except images.ImageConflict:
        raise HTTPException(409) from None
    except (BotoCoreError, ClientError, S3UploadFailedError):
        raise HTTPException(503) from None
    finally:
        image_slots.release()
    return profile_response(request, row)


@router.put("/me/channel/avatar", operation_id="setAvatar")
async def set_avatar(request: Request, actor: VerifiedActor):
    return await upload_image(request, actor, "avatar")


@router.put("/me/channel/banner", operation_id="setBanner")
async def set_banner(request: Request, actor: VerifiedActor):
    return await upload_image(request, actor, "banner")
