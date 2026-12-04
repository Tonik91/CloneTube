"""HTTP adapter for the owner's original upload."""

import asyncio
import logging
from collections.abc import Callable
from typing import Protocol
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import ClientDisconnect

from app.media.source import (
    SOURCE_CONTENT_TYPE,
    UploadEmpty,
    UploadExpired,
    UploadInterrupted,
    UploadStorageError,
    UploadTooLarge,
    transfer_source,
)
from app.media.upload_repository import (
    UploadConflict,
    UploadNotFound,
    VideoLookup,
    fail_source,
    queue_source,
    reserve_source,
    source_key,
)


MAX_CONCURRENT_TRANSFERS = 4
logger = logging.getLogger(__name__)


class Actor(Protocol):
    @property
    def id(self) -> UUID: ...


async def _record_failure(engine: Engine, video_id: UUID, token: UUID, code: str) -> bool:
    try:
        await asyncio.to_thread(fail_source, engine, video_id, token, code)
    except UploadNotFound:
        return False
    except SQLAlchemyError:
        # The expired-card recovery can finish this reservation once PostgreSQL returns.
        logger.warning("Could not record the failed original upload in PostgreSQL")
    return True


async def _upload_failure(
    engine: Engine, video_id: UUID, token: UUID, code: str, status: int, detail: str,
) -> HTTPException:
    if not await _record_failure(engine, video_id, token, code):
        return HTTPException(404)
    return HTTPException(status, detail)


def create_upload_router(
    require_mutation: Callable[[Request], Actor],
    lock_owned_video: VideoLookup,
    get_studio_video: VideoLookup,
) -> APIRouter:
    router = APIRouter()
    capacity = asyncio.Semaphore(MAX_CONCURRENT_TRANSFERS)

    @router.put("/api/v1/me/videos/{video_id}/source", status_code=202, operation_id="uploadSource")
    async def upload_source(
        video_id: UUID, request: Request, response: Response, actor: Actor = Depends(require_mutation)
    ):
        content_types = request.headers.getlist("content-type")
        if len(content_types) != 1 or content_types[0].strip().lower() != SOURCE_CONTENT_TYPE:
            raise HTTPException(415, "Ожидается файл в формате application/octet-stream.")
        if capacity.locked():
            raise HTTPException(429, "Достигнут лимит загрузок.", headers={"Retry-After": "5"})

        async with capacity:
            engine = request.app.state.engine
            token = uuid4()
            started = asyncio.get_running_loop().time()
            try:
                remaining = await asyncio.to_thread(
                    reserve_source, engine, lock_owned_video, video_id, actor.id, token
                )
            except UploadNotFound as exc:
                raise HTTPException(404) from exc
            except UploadConflict as exc:
                raise HTTPException(409, "Приём файла для этого видео недоступен.") from exc
            except SQLAlchemyError as exc:
                raise HTTPException(503, "Загрузка временно недоступна.") from exc

            try:
                size = await transfer_source(
                    request.stream(), request.app.state.storage, source_key(video_id),
                    started + remaining,
                )
                video = await asyncio.to_thread(
                    queue_source, engine, get_studio_video, video_id, actor.id, token, size
                )
            except (UploadExpired, UploadConflict) as exc:
                raise await _upload_failure(
                    engine, video_id, token, "UPLOAD_EXPIRED", 409, "Срок загрузки истёк.",
                ) from exc
            except UploadTooLarge as exc:
                raise await _upload_failure(
                    engine, video_id, token, "LIMIT_EXCEEDED", 413, "Размер файла превышает 200 000 000 байт.",
                ) from exc
            except UploadEmpty as exc:
                raise await _upload_failure(
                    engine, video_id, token, "PROCESSING_ERROR", 422, "Файл пуст.",
                ) from exc
            except (ClientDisconnect, UploadInterrupted, UploadStorageError) as exc:
                raise await _upload_failure(
                    engine, video_id, token, "PROCESSING_ERROR", 503, "Передача файла прервана.",
                ) from exc
            except UploadNotFound as exc:
                raise HTTPException(404) from exc
            except asyncio.CancelledError:
                await _record_failure(engine, video_id, token, "PROCESSING_ERROR")
                raise
            except SQLAlchemyError as exc:
                # A failed commit acknowledgement does not prove PostgreSQL rejected the job.
                raise HTTPException(503, "Итог загрузки недоступен. Обновите сведения о видео.") from exc

        response.headers["Cache-Control"] = "private, no-store"
        return video

    return router
