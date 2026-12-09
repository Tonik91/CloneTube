"""Stream an application-authorized object's bytes from private storage."""

import logging
from contextlib import ExitStack
from itertools import chain

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException, Request
from starlette.responses import Response, StreamingResponse

from app.media.byte_ranges import RangeNotSatisfiable, parse_byte_range
from app.media.storage import InvalidObjectRange


logger = logging.getLogger(__name__)


class PublishedObjectMissing(Exception):
    pass


class MediaResponse(StreamingResponse):
    def __init__(self, chunks, storage_body: ExitStack, media_type: str, status: int, headers: dict[str, str]):
        super().__init__(self._read(chunks), status_code=status, headers=headers, media_type=media_type)
        self._storage_body = storage_body.pop_all()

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
) -> Response:
    storage = request.app.state.storage
    headers = {"Accept-Ranges": "bytes"}
    head = request.method == "HEAD"
    range_values = request.headers.getlist("range")
    if_match = request.headers.getlist("if-match")
    if_none_match = request.headers.getlist("if-none-match")
    # No public representation validators are issued. If-Range cannot match one.
    spec = None
    if not head and len(range_values) == 1 and "if-range" not in request.headers:
        spec = parse_byte_range(range_values[0])

    with ExitStack() as stream:
        try:
            selection = None
            status = 200
            needs_metadata = head or spec is not None or if_match or if_none_match
            metadata = storage.stat(key) if needs_metadata else None
            if metadata is not None:
                if metadata.size == 0:
                    raise StopIteration
                if if_match and not _matches_existing_representation(if_match):
                    return Response(status_code=412)
                if _matches_existing_representation(if_none_match):
                    return Response(status_code=304)
                if head:
                    headers["Content-Length"] = str(metadata.size)
                    return Response(headers=headers, media_type=media_type)
                if spec is not None:
                    try:
                        byte_range = spec.resolve(metadata.size)
                    except RangeNotSatisfiable:
                        headers["Content-Range"] = f"bytes */{metadata.size}"
                        return Response(status_code=416, headers=headers)
                    selection = byte_range, metadata
                    headers["Content-Range"] = f"bytes {byte_range.start}-{byte_range.end}/{metadata.size}"
                    status = 206

            length, chunks = stream.enter_context(storage.open_read(key, selection=selection))
            first_chunk = next(chunks)
        except ClientError as error:
            if report_missing and error.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                raise PublishedObjectMissing from None
            logger.error("Published media object unavailable")
            raise HTTPException(503) from None
        except (BotoCoreError, InvalidObjectRange, StopIteration):
            logger.error("Published media object unavailable")
            raise HTTPException(503) from None
        headers["Content-Length"] = str(length)
        return MediaResponse(chain((first_chunk,), chunks), stream, media_type, status, headers)


def _matches_existing_representation(values: list[str]) -> bool:
    # The wildcard tests existence. Entity tags cannot match without a public ETag.
    return len(values) == 1 and values[0].strip(" \t") == "*"
