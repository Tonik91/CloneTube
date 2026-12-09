"""Viewer routes for discovery, metadata and bytes from published videos."""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Request
from starlette.responses import Response

from app.auth.http import Viewer
from app.media.response import published_media_response
from app.videos import cursor, repository


router = APIRouter(prefix="/api/v1/videos")
logger = logging.getLogger(__name__)
HLS = "application/vnd.apple.mpegurl"
Label = Annotated[str, Path(pattern=r"^[1-9][0-9]{0,3}x[1-9][0-9]{0,3}$")]
Index = Annotated[int, Path(ge=0)]


@router.get("", operation_id="listVideos")
def list_public_videos(
    request: Request,
    viewer: Viewer,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor_token: Annotated[str | None, Query(alias="cursor", min_length=1, max_length=2048)] = None,
    q: Annotated[str | None, Query(min_length=1, max_length=120)] = None,
    channel_id: UUID | None = None,
):
    key = request.app.state.auth.csrf_key
    scope = cursor.public_scope(viewer, q, channel_id)
    try:
        after = cursor.decode_cursor(key, scope, cursor_token) if cursor_token else None
    except ValueError as error:
        raise HTTPException(422) from error
    with request.app.state.engine.connect() as connection:
        items = repository.list_public_videos(connection, limit + 1, after, q, channel_id)

    next_cursor = None
    if len(items) > limit:
        items.pop()
        last = items[-1]
        next_cursor = cursor.encode_cursor(key, scope, last["created_at"], last["id"])
    for card in items:
        card["thumbnail_url"] = str(request.app.url_path_for("getThumbnail", video_id=card["id"]))
    return {"items": items, "next_cursor": next_cursor}


@router.get("/{video_id}", operation_id="watchVideo")
def watch_video(request: Request, video_id: UUID, viewer: Viewer):
    with request.app.state.engine.connect() as connection:
        video = repository.get_watch_details(connection, video_id, viewer)
    if video is None:
        raise HTTPException(404)
    if not video["variants"]:
        logger.error("READY video has no published variants")
        raise HTTPException(503)

    result = dict(video)
    url = request.app.url_path_for
    result["thumbnail_url"] = str(url("getThumbnail", video_id=video_id))
    result["master_url"] = str(url("getMaster", video_id=video_id))
    result["variants"] = [
        variant | {"playlist_url": str(url("getVariant", video_id=video_id, label=variant["label"]))}
        for variant in video["variants"]
    ]
    return result


def media_response(
    request: Request, video_id: UUID, viewer_id: UUID | None, filename: str, media_type: str,
    *, label: str | None = None, index: int | None = None,
) -> Response:
    with request.app.state.engine.connect() as connection:
        if label is None:
            publication = repository.get_watchable_video(connection, video_id, viewer_id)
        else:
            publication = repository.get_watchable_variant(connection, video_id, viewer_id, label)

    if publication is None or (index is not None and index >= publication["segment_count"]):
        raise HTTPException(404)

    # For a variant, the label is taken from the authorized video_variants row.
    artifact = filename if label is None else f"{publication['label']}/{filename}"
    key = f"attempts/{video_id}/{publication['published_token']}/{artifact}"
    return published_media_response(request, key, media_type)


@router.head("/{video_id}/thumbnail.jpg", operation_id="headThumbnail")
@router.get("/{video_id}/thumbnail.jpg", name="getThumbnail", operation_id="getThumbnail")
def get_thumbnail(request: Request, video_id: UUID, viewer: Viewer):
    return media_response(request, video_id, viewer, "thumbnail.jpg", "image/jpeg")


@router.head("/{video_id}/hls/master.m3u8", operation_id="headMaster")
@router.get("/{video_id}/hls/master.m3u8", name="getMaster", operation_id="getMaster")
def get_master(request: Request, video_id: UUID, viewer: Viewer):
    return media_response(request, video_id, viewer, "master.m3u8", HLS)


@router.head("/{video_id}/hls/{label}/index.m3u8", operation_id="headVariant")
@router.get("/{video_id}/hls/{label}/index.m3u8", name="getVariant", operation_id="getVariant")
def get_variant(request: Request, video_id: UUID, viewer: Viewer, label: Label):
    return media_response(request, video_id, viewer, "index.m3u8", HLS, label=label)


@router.head("/{video_id}/hls/{label}/{index}.ts", operation_id="headSegment")
@router.get("/{video_id}/hls/{label}/{index}.ts", name="getSegment", operation_id="getSegment")
def get_segment(request: Request, video_id: UUID, viewer: Viewer, label: Label, index: Index):
    return media_response(request, video_id, viewer, f"{index}.ts", "video/mp2t", label=label, index=index)
