"""Stream an application-authorized object's bytes from private storage."""

import logging
from contextlib import ExitStack
from itertools import chain

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException, Request
from starlette.responses import StreamingResponse


logger = logging.getLogger(__name__)


class PublishedObjectMissing(Exception):
    pass


class MediaResponse(StreamingResponse):
    def __init__(self, chunks, storage_body: ExitStack, media_type: str):
        super().__init__(self._read(chunks), media_type=media_type)
        self._storage_body = storage_body

    @staticmethod
    def _read(chunks):
        try:
            yield from chunks
        except (BotoCoreError, ClientError):
            # Once headers are sent, abort the response on a storage failure.
            logger.error("Published media transfer interrupted")
            raise RuntimeError("Published media transfer interrupted") from None

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._storage_body.close()


def published_media_response(
    request: Request, key: str, media_type: str, *, report_missing: bool = False,
) -> MediaResponse:
    with ExitStack() as stream:
        try:
            chunks = stream.enter_context(request.app.state.storage.read(key))
            first_chunk = next(chunks)
        except ClientError as error:
            if report_missing and error.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                raise PublishedObjectMissing from None
            logger.error("Published media object unavailable")
            raise HTTPException(503) from None
        except (BotoCoreError, StopIteration):
            logger.error("Published media object unavailable")
            raise HTTPException(503) from None
        return MediaResponse(chain((first_chunk,), chunks), stream.pop_all(), media_type)
