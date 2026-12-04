"""Bounded bridge from an async request body to a blocking object upload."""

import asyncio
from collections.abc import AsyncIterable
from contextlib import suppress
from typing import Protocol

from app.media.storage import ObjectMetadata, Readable, STREAM_CHUNK_BYTES


MAX_SOURCE_BYTES = 200_000_000
SOURCE_CONTENT_TYPE = "application/octet-stream"


class UploadStreamError(Exception):
    pass


class UploadTooLarge(UploadStreamError):
    pass


class UploadEmpty(UploadStreamError):
    pass


class UploadExpired(UploadStreamError):
    pass


class UploadInterrupted(UploadStreamError):
    pass


class UploadStorageError(Exception):
    pass


class UploadStorage(Protocol):
    def upload(self, key: str, source: Readable, content_type: str) -> None: ...

    def stat(self, key: str) -> ObjectMetadata: ...


class _TransferBuffer:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.blocks: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=2)
        self.pending = memoryview(b"")
        self.eof = False
        self.aborted = False

    def abort(self) -> None:
        self.aborted = True
        with suppress(asyncio.QueueEmpty):
            while True:
                self.blocks.get_nowait()
        self.blocks.put_nowait(None)

    async def _next_block(self) -> bytes | None:
        block = await self.blocks.get()
        if self.aborted:
            raise UploadInterrupted
        return block

    def read(self, size: int, /) -> bytes:
        result = bytearray()
        while len(result) < size and not self.eof:
            if not self.pending:
                future = asyncio.run_coroutine_threadsafe(self._next_block(), self.loop)
                block = future.result()
                if block is None:
                    self.eof = True
                    break
                self.pending = memoryview(block)
            needed = min(size - len(result), len(self.pending))
            result.extend(self.pending[:needed])
            self.pending = self.pending[needed:]
        return bytes(result)


async def _feed(
    body: AsyncIterable[bytes], transfer: _TransferBuffer, max_bytes: int
) -> int:
    received = 0
    async for chunk in body:
        received += len(chunk)
        if received > max_bytes:
            raise UploadTooLarge
        for offset in range(0, len(chunk), STREAM_CHUNK_BYTES):
            await transfer.blocks.put(chunk[offset : offset + STREAM_CHUNK_BYTES])
    if received == 0:
        raise UploadEmpty
    await transfer.blocks.put(None)
    return received


def _store(storage: UploadStorage, key: str, transfer: _TransferBuffer) -> int:
    try:
        storage.upload(key, transfer, SOURCE_CONTENT_TYPE)
        if not transfer.eof:
            raise UploadStorageError
        return storage.stat(key).size
    except UploadInterrupted:
        raise
    except Exception as exc:
        raise UploadStorageError from exc


async def transfer_source(
    body: AsyncIterable[bytes],
    storage: UploadStorage,
    key: str,
    deadline: float,
    *,
    max_bytes: int = MAX_SOURCE_BYTES,
) -> int:
    loop = asyncio.get_running_loop()
    if deadline <= loop.time():
        raise UploadExpired
    transfer = _TransferBuffer(loop)
    producer = asyncio.create_task(_feed(body, transfer, max_bytes))
    store = loop.run_in_executor(None, _store, storage, key, transfer)
    try:
        async with asyncio.timeout_at(deadline):
            done, _ = await asyncio.wait((producer, store), return_when=asyncio.FIRST_COMPLETED)
            if producer not in done:
                # A failed storage operation can finish while the client is still sending.
                store.result()
            received = await producer
            stored = await asyncio.shield(store)
            if received != stored:
                raise UploadStorageError
            return received
    except TimeoutError as exc:
        raise UploadExpired from exc
    finally:
        if not producer.done():
            producer.cancel()
        if not store.done():
            transfer.abort()
        # The bridge must close before waiting for the blocking reader to stop.
        await asyncio.shield(asyncio.gather(producer, store, return_exceptions=True))
