"""Recover abandoned upload slots during the API lifetime."""

import asyncio
import logging
from contextlib import asynccontextmanager

from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.media.upload_repository import expire_stalled_uploads


logger = logging.getLogger(__name__)


@asynccontextmanager
async def maintain_uploads(engine: Engine, *, interval: float = 60):
    stopping = asyncio.Event()

    async def sweep() -> None:
        while not stopping.is_set():
            try:
                await asyncio.to_thread(expire_stalled_uploads, engine)
            except SQLAlchemyError:
                logger.warning("Could not recover expired original upload slots")

            try:
                await asyncio.wait_for(stopping.wait(), timeout=interval)
            except TimeoutError:
                pass

    task = asyncio.create_task(sweep())
    try:
        yield
    finally:
        stopping.set()
        await task
