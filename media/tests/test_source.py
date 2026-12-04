import asyncio
from dataclasses import dataclass
from threading import Event

import pytest

from app.media.source import (
    MAX_SOURCE_BYTES,
    SOURCE_CONTENT_TYPE,
    UploadEmpty,
    UploadExpired,
    UploadStorageError,
    UploadTooLarge,
    transfer_source,
)
from app.media.storage import ObjectMetadata, PART_SIZE_BYTES, STREAM_CHUNK_BYTES


@dataclass
class CountingStorage:
    persisted: int | None = None
    metadata_delta: int = 0
    stopped: bool = False

    def upload(self, _key, source, content_type):
        assert content_type == SOURCE_CONTENT_TYPE
        count = 0
        try:
            while True:
                part = source.read(PART_SIZE_BYTES)
                count += len(part)
                if len(part) < PART_SIZE_BYTES:
                    break
            self.persisted = count
        finally:
            self.stopped = True

    def stat(self, _key):
        return ObjectMetadata(self.persisted + self.metadata_delta, '"etag"')


async def body_of_size(size):
    block = b"x" * STREAM_CHUNK_BYTES
    while size:
        chunk = block[:size]
        yield chunk
        size -= len(chunk)


def transfer(body, storage, *, timeout=5):
    async def run():
        return await transfer_source(body, storage, "originals/test/source", asyncio.get_running_loop().time() + timeout)

    return asyncio.run(run())


def test_counts_the_inclusive_limit_without_a_content_length():
    storage = CountingStorage()
    assert transfer(body_of_size(MAX_SOURCE_BYTES), storage) == MAX_SOURCE_BYTES
    assert storage.persisted == MAX_SOURCE_BYTES


@pytest.mark.parametrize(
    ("size", "error"), [(0, UploadEmpty), (MAX_SOURCE_BYTES + 1, UploadTooLarge)]
)
def test_invalid_size_interrupts_storage_before_successful_eof(size, error):
    storage = CountingStorage()
    with pytest.raises(error):
        transfer(body_of_size(size), storage)
    assert storage.stopped
    assert storage.persisted is None


def test_disconnected_stream_never_returns_successful_eof():
    async def body():
        async for chunk in body_of_size(PART_SIZE_BYTES + 1):
            yield chunk
        raise ConnectionError("synthetic disconnect")

    storage = CountingStorage()
    with pytest.raises(ConnectionError):
        transfer(body(), storage)
    assert storage.stopped
    assert storage.persisted is None


def test_deadline_stops_the_wait_for_more_request_data_and_joins_storage():
    async def body():
        yield b"some bytes"
        await asyncio.Future()

    storage = CountingStorage()
    with pytest.raises(UploadExpired):
        transfer(body(), storage, timeout=0.1)
    assert storage.stopped
    assert storage.persisted is None


def test_a_fast_storage_failure_stops_a_client_that_hasnt_sent_the_body():
    class FailedStorage(CountingStorage):
        def upload(self, *_args):
            raise OSError("synthetic S3 failure")

    async def body():
        await asyncio.Future()
        yield b"unreachable"

    with pytest.raises(UploadStorageError):
        transfer(body(), FailedStorage())


def test_size_confirmed_by_storage_must_match_the_counted_bytes():
    with pytest.raises(UploadStorageError):
        transfer(body_of_size(10), CountingStorage(metadata_delta=-1))


def test_transfer_applies_backpressure_after_two_queued_blocks():
    started = Event()
    release = Event()
    produced = 0

    class HoldingStorage(CountingStorage):
        def upload(self, *args):
            started.set()
            assert release.wait(timeout=3)
            super().upload(*args)

    async def body():
        nonlocal produced
        async for chunk in body_of_size(6 * STREAM_CHUNK_BYTES):
            produced += 1
            yield chunk

    async def run():
        task = asyncio.create_task(
            transfer_source(body(), HoldingStorage(), "test", asyncio.get_running_loop().time() + 5)
        )
        try:
            assert await asyncio.to_thread(started.wait, 2)
            # Two queued blocks plus the producer's current request chunk.
            assert produced == 3
        finally:
            release.set()
            await task
        assert produced == 6

    asyncio.run(run())


def test_cancelling_handler_joins_the_blocking_storage_read():
    async def run():
        producer_waiting = asyncio.Event()

        async def body():
            yield b"some bytes"
            producer_waiting.set()
            await asyncio.Future()

        storage = CountingStorage()
        task = asyncio.create_task(
            transfer_source(body(), storage, "test", asyncio.get_running_loop().time() + 3)
        )
        await asyncio.wait_for(producer_waiting.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert storage.stopped
        assert storage.persisted is None

    asyncio.run(run())
