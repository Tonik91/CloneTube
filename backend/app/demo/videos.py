"""Submit demo originals through the normal upload and processing path."""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, suppress
from hashlib import sha256
from io import BytesIO
from time import monotonic, sleep
from typing import BinaryIO, Protocol
from uuid import UUID, uuid4

from PIL import Image
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.demo.catalog import Clip
from app.demo.manifest import DemoError
from app.demo.sources import make_source
from app.media.source import STREAM_CHUNK_BYTES, UploadExpired, UploadStorage, UploadStorageError, UploadStreamError, transfer_source
from app.media.upload_repository import UploadConflict, fail_source, queue_source, reserve_source, source_key
from app.videos.repository import create_video, get_studio_video, lock_owned_video


SourceFile = Callable[[], AbstractContextManager[BinaryIO]]
SourceBinding = Callable[[Connection, UUID], None]


class DemoStorage(UploadStorage, Protocol):
    def read(self, key: str) -> AbstractContextManager[Iterator[bytes]]: ...


def find_video(connection: Connection, video_id: UUID, *, lock: bool = False):
    locking = "FOR UPDATE OF v" if lock else ""
    return connection.execute(text(f"""
        SELECT v.*, c.user_id,
               COALESCE(v.upload_expires_at <= clock_timestamp(), FALSE) AS upload_expired
        FROM public.videos AS v
        JOIN public.channels AS c ON c.id = v.channel_id
        WHERE v.id = :id
        {locking}
    """), {"id": video_id}).mappings().one_or_none()


def create_card(connection: Connection, clip: Clip, owner: UUID, video_id: UUID) -> None:
    create_video(connection, owner, clip.title, clip.description, clip.visibility, entity_id=video_id)


def replace_failed(
    connection: Connection, clip: Clip, owner: UUID, old: UUID, new: UUID,
    *, on_created: SourceBinding | None = None,
) -> None:
    params = {"id": old}
    # Lock the job before the video, matching worker transitions and owner deletion.
    job = connection.execute(text("""
        SELECT state FROM public.video_processing_jobs WHERE video_id = :id FOR UPDATE
    """), params).scalar_one_or_none()
    original = find_video(connection, old, lock=True)
    replacement = find_video(connection, new, lock=True)
    if original is None and replacement is not None and replacement["user_id"] == owner:
        # The previous transaction committed before the local manifest could be finalized.
        return
    if (
        original is None or replacement is not None or original["user_id"] != owner
        or original["status"] != "FAILED" or original["moderation"] != "VISIBLE"
        or original["published_token"] is not None or original["deleted_at"] is not None
        or original["title"] != clip.title or original["description"] != clip.description
        or original["visibility"] != clip.visibility or job not in (None, "DONE", "DEAD")
    ):
        raise DemoError(f"Демослот {clip.key} изменён. Автоматическая замена остановлена.")

    has_links = connection.execute(text("""
        SELECT EXISTS (
            SELECT 1 FROM public.video_access_grants WHERE video_id = :id
            UNION ALL SELECT 1 FROM public.video_variants WHERE video_id = :id
            UNION ALL SELECT 1 FROM public.comments WHERE video_id = :id
            UNION ALL SELECT 1 FROM public.video_reactions WHERE video_id = :id
            UNION ALL SELECT 1 FROM public.playlist_items WHERE video_id = :id
            UNION ALL SELECT 1 FROM public.reports WHERE video_id = :id
            UNION ALL SELECT 1 FROM public.moderation_actions WHERE video_id = :id
        )
    """), params).scalar_one()
    if has_links:
        raise DemoError(f"У демослота {clip.key} есть связанные записи. Автоматическая замена остановлена.")
    connection.execute(text("DELETE FROM public.video_processing_jobs WHERE video_id = :id"), params)
    connection.execute(text("DELETE FROM public.videos WHERE id = :id"), params)
    create_card(connection, clip, owner, new)
    if on_created is not None:
        on_created(connection, new)


async def _transfer(
    storage: UploadStorage, video_id: UUID, source: BinaryIO, deadline: float, expected_sha: str | None,
) -> int:
    async def stream():
        digest = sha256() if expected_sha is not None else None
        while chunk := source.read(STREAM_CHUNK_BYTES):
            if digest is not None:
                digest.update(chunk)
            yield chunk
        if digest is not None and digest.hexdigest() != expected_sha:
            raise UploadStreamError("Demo source changed after validation")

    return await transfer_source(stream(), storage, source_key(video_id), deadline)


def submit_source(
    engine: Engine, storage: UploadStorage, clip: Clip, owner: UUID, video_id: UUID,
    *, source_file: SourceFile | None = None, source_sha: str | None = None,
    bind_source: SourceBinding | None = None, reservation: tuple[UUID, float] | None = None,
) -> None:
    if source_file is None:
        try:
            synthetic = make_source(clip)
        except (OSError, ValueError) as error:
            raise DemoError(f"Не удалось сгенерировать исходник для демослота {clip.key}.") from error

        def source_file():
            return BytesIO(synthetic)

    if reservation is None:
        token = uuid4()
        started = monotonic()
        options = {"on_reserved": bind_source} if bind_source is not None else {}
        remaining = reserve_source(engine, lock_owned_video, video_id, owner, token, **options)
        deadline = started + remaining
    else:
        token, deadline = reservation
    try:
        with source_file() as source:
            size = asyncio.run(_transfer(storage, video_id, source, deadline, source_sha))
        queue_source(engine, get_studio_video, video_id, owner, token, size)
    except (UploadExpired, UploadConflict) as error:
        fail_source(engine, video_id, token, "UPLOAD_EXPIRED")
        raise DemoError(f"Срок загрузки демослота {clip.key} истёк. Повторите развёртывание.") from error
    except (OSError, ValueError, UploadStreamError, UploadStorageError) as error:
        fail_source(engine, video_id, token, "PROCESSING_ERROR")
        raise DemoError(f"Не удалось загрузить исходник демослота {clip.key}. Повторите развёртывание.") from error


def wait_ready(
    engine: Engine, storage: DemoStorage, clip: Clip, owner: UUID, video_id: UUID, deadline: float,
    *, source_file: SourceFile | None = None, source_sha: str | None = None,
    bind_source: SourceBinding | None = None, thumbnail_sha: str | None = None,
) -> None:
    while monotonic() < deadline:
        with engine.connect() as connection:
            video = find_video(connection, video_id)
            if video is None or video["user_id"] != owner or video["status"] == "DELETED":
                raise DemoError(f"Демослот {clip.key} изменён или удалён. Существующие данные сохранены.")
            status = video["status"]
            if status == "READY":
                verify_publication(connection, storage, video, thumbnail_sha=thumbnail_sha)
                print(f"Демо {clip.key}: READY", flush=True)
                return
            if status == "FAILED":
                raise DemoError(f"Демо {clip.key}: {video['failure_code']}. Устраните причину и повторите развёртывание.")

        if status == "UPLOADING":
            if video["upload_expired"]:
                # The standard reservation transition expires only this upload.
                with suppress(UploadConflict):
                    reserve_source(engine, lock_owned_video, video_id, owner, uuid4())
                continue
            if video["upload_token"] is None:
                # The owner may have reserved the slot concurrently through the API.
                with suppress(UploadConflict):
                    submit_source(
                        engine, storage, clip, owner, video_id,
                        source_file=source_file, source_sha=source_sha, bind_source=bind_source,
                    )
                continue
        sleep(1)

    raise DemoError(f"Превышено время ожидания READY для демослота {clip.key}. Повторите развёртывание.")


def _small_object(storage: DemoStorage, key: str, limit: int) -> bytes:
    data = bytearray()
    with storage.read(key) as chunks:
        for chunk in chunks:
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("Unexpected artifact size")
    return bytes(data)


def verify_publication(
    connection: Connection, storage: DemoStorage, video, *, thumbnail_sha: str | None = None,
) -> None:
    video_id, token = video["id"], video["published_token"]
    prefix = f"attempts/{video_id}/{token}"
    try:
        labels = connection.execute(text("""
            SELECT label FROM public.video_variants WHERE video_id = :video_id ORDER BY width, height
        """), {"video_id": video_id}).scalars().all()
        thumbnail = _small_object(storage, f"{prefix}/thumbnail.jpg", 512 * 1024)
        if thumbnail_sha is not None and sha256(thumbnail).hexdigest() != thumbnail_sha:
            raise ValueError("Unexpected demo thumbnail checksum")
        with Image.open(BytesIO(thumbnail)) as image:
            if image.format != "JPEG" or max(image.size) > 640:
                raise ValueError("Unexpected thumbnail format")
            image.load()

        master = _small_object(storage, f"{prefix}/master.m3u8", 32 * 1024).decode("ascii").splitlines()
        if not labels or master[:1] != ["#EXTM3U"] or master[4::2] != [f"{label}/index.m3u8" for label in labels]:
            raise ValueError("Unexpected HLS master")
        for label in labels:
            variant = _small_object(storage, f"{prefix}/{label}/index.m3u8", 32 * 1024)
            if not variant.startswith(b"#EXTM3U\n") or b"\n0.ts\n" not in variant:
                raise ValueError("Unexpected HLS variant")
            with storage.read(f"{prefix}/{label}/0.ts") as chunks:
                first = next(chunks, b"")
                if len(first) < 377 or first[0:377:188] != b"GGG":
                    raise ValueError("Unexpected MPEG-TS segment")
    except Exception as error:
        raise DemoError(f"Не удалось проверить JPEG и HLS для готового деморолика {video_id}.") from error
