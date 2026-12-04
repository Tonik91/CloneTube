"""Run against a dedicated, migrated PostgreSQL database with no other queue users."""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.db import create_database_engine
from app.media.maintenance import _orphan
from app.media.queue import (
    Variant,
    claim_next,
    fail_claim,
    heartbeat,
    is_published,
    publish_claim,
    recover_expired_claims,
    retry_claim,
)
from app.media.upload_maintenance import maintain_uploads
from app.media.upload_repository import (
    UploadConflict,
    UploadNotFound,
    expire_stalled_uploads,
    fail_source,
    queue_source,
    reserve_source,
)
from app.settings import DatabaseSettings
from app.videos.repository import get_studio_video, lock_owned_video


TEST_PHC = "$argon2id$v=19$m=65536,t=3,p=4$U3ludGhldGlj$U3ludGhldGlj"


def execute(connection, query, **parameters):
    return connection.execute(text(query), parameters)


@pytest.fixture
def engine():
    test_engine = create_database_engine(DatabaseSettings(os.environ).url)
    try:
        with test_engine.connect() as connection:
            assert execute(connection, "SELECT count(*) FROM public.video_processing_jobs").scalar_one() == 0
        yield test_engine
    finally:
        test_engine.dispose()


@pytest.fixture
def owner_and_channel(engine):
    identifier = f"media_{uuid4().hex[:16]}"
    with engine.begin() as connection:
        owner_id = execute(
            connection,
            """
            INSERT INTO public.users (email, username, password_hash)
            VALUES (:email, :name, :phc) RETURNING id
            """,
            email=f"{identifier}@example.test",
            name=identifier,
            phc=TEST_PHC,
        ).scalar_one()
        channel_id = execute(
            connection,
            "INSERT INTO public.channels (user_id, display_name) VALUES (:id, 'Media tests') RETURNING id",
            id=owner_id,
        ).scalar_one()
    try:
        yield owner_id, channel_id
    finally:
        with engine.begin() as connection:
            execute(connection, "DELETE FROM public.videos WHERE channel_id = :id", id=channel_id)
            execute(connection, "DELETE FROM public.channels WHERE id = :id", id=channel_id)
            execute(connection, "DELETE FROM public.users WHERE id = :id", id=owner_id)


def create_card(engine, channel_id):
    with engine.begin() as connection:
        return execute(
            connection,
            """
            INSERT INTO public.videos (channel_id, title, visibility, upload_expires_at)
            VALUES (:id, 'Synthetic original', 'PRIVATE', now() + interval '5 minutes')
            RETURNING id
            """,
            id=channel_id,
        ).scalar_one()


def read_video(engine, video_id):
    with engine.connect() as connection:
        return execute(
            connection, "SELECT * FROM public.videos WHERE id = :id", id=video_id
        ).mappings().one()


def read_job(engine, video_id):
    with engine.connect() as connection:
        return execute(
            connection,
            """
            SELECT *, extract(epoch FROM (available_at - clock_timestamp())) AS delay
            FROM public.video_processing_jobs WHERE video_id = :id
            """,
            id=video_id,
        ).mappings().one_or_none()


def create_waiting_job(engine, owner_and_channel):
    owner_id, channel_id = owner_and_channel
    video_id, token = create_card(engine, channel_id), uuid4()
    reserve_source(engine, lock_owned_video, video_id, owner_id, token)
    queue_source(engine, get_studio_video, video_id, owner_id, token, size=10)
    return video_id


def test_concurrent_reservations_and_atomic_commit(engine, owner_and_channel):
    owner_id, channel_id = owner_and_channel
    video_id = create_card(engine, channel_id)
    barrier = Barrier(2, timeout=2)

    with pytest.raises(UploadNotFound):
        reserve_source(engine, lock_owned_video, video_id, uuid4(), uuid4())

    def reserve(token):
        barrier.wait()
        try:
            reserve_source(engine, lock_owned_video, video_id, owner_id, token)
        except UploadConflict:
            return None
        return token

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, [uuid4(), uuid4()]))
    assert results.count(None) == 1
    winning_token = next(token for token in results if token is not None)
    assert read_video(engine, video_id)["upload_token"] == winning_token

    def unavailable_read(*_args):
        raise RuntimeError("synthetic failure before commit")

    with pytest.raises(RuntimeError, match="before commit"):
        queue_source(engine, unavailable_read, video_id, owner_id, winning_token, size=10)
    assert read_video(engine, video_id)["status"] == "UPLOADING"
    assert read_job(engine, video_id) is None

    queued = queue_source(engine, get_studio_video, video_id, owner_id, winning_token, size=10)
    assert queued["status"] == "QUEUED"
    assert queued["failure_code"] is None
    assert read_video(engine, video_id)["source_bytes"] == 10
    assert read_job(engine, video_id)["state"] == "WAITING"

    with pytest.raises(UploadConflict):
        reserve_source(engine, lock_owned_video, video_id, owner_id, uuid4())
    with pytest.raises(UploadConflict):
        queue_source(engine, get_studio_video, video_id, owner_id, winning_token, size=10)


def test_failed_upload_is_fenced_and_expired_slots_are_recovered(engine, owner_and_channel):
    owner_id, channel_id = owner_and_channel
    video_id, token = create_card(engine, channel_id), uuid4()
    reserve_source(engine, lock_owned_video, video_id, owner_id, token)
    fail_source(engine, video_id, uuid4(), "PROCESSING_ERROR")
    assert read_video(engine, video_id)["status"] == "UPLOADING"
    fail_source(engine, video_id, token, "LIMIT_EXCEEDED")
    failed = read_video(engine, video_id)
    assert failed["status"] == "FAILED"
    assert failed["failure_code"] == "LIMIT_EXCEEDED"
    assert failed["upload_token"] is None
    assert read_job(engine, video_id) is None

    expired_id = create_card(engine, channel_id)
    reserve_source(engine, lock_owned_video, expired_id, owner_id, token)
    with engine.begin() as connection:
        execute(
            connection, "UPDATE public.videos SET upload_expires_at = now() WHERE id = :id", id=expired_id
        )
    with pytest.raises(UploadConflict):
        queue_source(engine, get_studio_video, expired_id, owner_id, token, size=10)
    assert expire_stalled_uploads(engine) == 1
    expired = read_video(engine, expired_id)
    assert expired["status"] == "FAILED"
    assert expired["failure_code"] == "UPLOAD_EXPIRED"
    assert expired["upload_token"] is None
    assert read_job(engine, expired_id) is None


def test_claim_skips_locked_job_and_uses_distinct_tokens(engine, owner_and_channel):
    first = create_waiting_job(engine, owner_and_channel)
    second = create_waiting_job(engine, owner_and_channel)
    with engine.begin() as connection:
        execute(
            connection,
            "SELECT id FROM public.video_processing_jobs WHERE video_id = :id FOR UPDATE",
            id=first,
        )
        claimed = claim_next(engine)
        assert claimed.video_id == second
        assert claimed.attempt == 1
    assert read_video(engine, first)["status"] == "QUEUED"
    assert read_video(engine, second)["status"] == "PROCESSING"
    another = claim_next(engine)
    assert another.video_id == first
    assert another.token != claimed.token
    assert claim_next(engine) is None


def test_maintenance_recovers_abandoned_uploads_and_preserves_queued_jobs(engine, owner_and_channel):
    owner_id, channel_id = owner_and_channel
    queued_id = create_waiting_job(engine, owner_and_channel)
    abandoned_id = create_card(engine, channel_id)
    reserve_source(engine, lock_owned_video, abandoned_id, owner_id, uuid4())

    async def observe_recovery():
        async with maintain_uploads(engine, interval=0.03):
            with engine.begin() as connection:
                execute(connection, "UPDATE public.videos SET upload_expires_at = now() WHERE id = :id", id=abandoned_id)
            async with asyncio.timeout(3):
                while (await asyncio.to_thread(read_video, engine, abandoned_id))["status"] == "UPLOADING":
                    await asyncio.sleep(0.02)

    asyncio.run(observe_recovery())
    recovered = read_video(engine, abandoned_id)
    assert recovered["failure_code"] == "UPLOAD_EXPIRED"
    assert recovered["upload_token"] is None
    assert read_job(engine, abandoned_id) is None
    assert read_video(engine, queued_id)["status"] == "QUEUED"
    assert read_job(engine, queued_id)["state"] == "WAITING"


def expire_lease(engine, job_id):
    with engine.begin() as connection:
        execute(
            connection, "UPDATE public.video_processing_jobs SET lease_until = now() WHERE id = :id", id=job_id
        )


def make_available(engine, job_id):
    with engine.begin() as connection:
        execute(
            connection, "UPDATE public.video_processing_jobs SET available_at = now() WHERE id = :id", id=job_id
        )


def test_recovery_and_retries_stop_after_three_attempts(engine, owner_and_channel):
    video_id = create_waiting_job(engine, owner_and_channel)
    first = claim_next(engine)
    assert heartbeat(engine, first.job_id, first.token) > first.lease_until
    assert heartbeat(engine, first.job_id, uuid4()) is None
    expire_lease(engine, first.job_id)
    assert heartbeat(engine, first.job_id, first.token) is None
    assert not retry_claim(engine, first.job_id, first.token)

    assert recover_expired_claims(engine) == 1
    assert recover_expired_claims(engine) == 0
    assert read_video(engine, video_id)["status"] == "QUEUED"
    waiting = read_job(engine, video_id)
    assert waiting["state"] == "WAITING"
    assert 8 < waiting["delay"] <= 10
    assert claim_next(engine) is None

    make_available(engine, first.job_id)
    second = claim_next(engine)
    assert second.attempt == 2
    assert second.token != first.token
    assert not retry_claim(engine, first.job_id, first.token)
    assert retry_claim(engine, second.job_id, second.token)
    assert 58 < read_job(engine, video_id)["delay"] <= 60
    assert claim_next(engine) is None

    make_available(engine, first.job_id)
    third = claim_next(engine)
    assert third.attempt == 3
    expire_lease(engine, third.job_id)
    assert recover_expired_claims(engine) == 1
    dead = read_job(engine, video_id)
    assert (dead["state"], dead["claim_token"], dead["lease_until"]) == ("DEAD", None, None)
    failed = read_video(engine, video_id)
    assert failed["status"] == "FAILED"
    assert failed["failure_code"] == "PROCESSING_ERROR"
    assert failed["source_bytes"] == 10
    assert claim_next(engine) is None


def test_heartbeat_cannot_revive_lease_after_waiting_for_row_lock(engine, owner_and_channel):
    create_waiting_job(engine, owner_and_channel)
    claimed = claim_next(engine)
    with engine.begin() as connection:
        execute(
            connection,
            """
            UPDATE public.video_processing_jobs
            SET lease_until = clock_timestamp() + interval '2 seconds' WHERE id = :id
            """,
            id=claimed.job_id,
        )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with (
            engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer,
            engine.begin() as connection,
        ):
            blocker = execute(connection, "SELECT pg_backend_pid()").scalar_one()
            execute(
                connection, "SELECT id FROM public.video_processing_jobs WHERE id = :id FOR UPDATE",
                id=claimed.job_id,
            )
            result = pool.submit(heartbeat, engine, claimed.job_id, claimed.token)
            deadline = monotonic() + 1.5
            while monotonic() < deadline:
                observed = execute(
                    observer,
                    """
                    SELECT EXISTS (
                        SELECT FROM pg_stat_activity WHERE :blocker = ANY(pg_blocking_pids(pid))
                    ), lease_until > clock_timestamp()
                    FROM public.video_processing_jobs WHERE id = :id
                    """,
                    blocker=blocker,
                    id=claimed.job_id,
                ).one()
                blocked, lease_live = observed
                if blocked:
                    assert lease_live, "heartbeat did not reach a live lease before blocking"
                    break
                sleep(0.01)
            else:
                pytest.fail("heartbeat did not wait for the job lock")
            execute(
                connection,
                """
                SELECT pg_sleep(GREATEST(0, extract(epoch FROM lease_until - clock_timestamp())) + 0.05)
                FROM public.video_processing_jobs WHERE id = :id
                """,
                id=claimed.job_id,
            )
        assert result.result(timeout=3) is None


def test_expired_worker_cannot_publish_or_fail_reclaimed_video(engine, owner_and_channel):
    video = create_waiting_job(engine, owner_and_channel)
    old = claim_next(engine)
    variants = (Variant("320x240", 320, 240, 425_000, 2),)
    key = f"attempts/{video}/{old.token}/master.m3u8"
    old_time = datetime.now(UTC) - timedelta(hours=3)
    assert not _orphan(engine, key, old_time)

    expire_lease(engine, old.job_id)
    assert not publish_claim(engine, old, 7000, variants)
    assert not fail_claim(engine, old, "INVALID_MEDIA")
    assert recover_expired_claims(engine) == 1
    make_available(engine, old.job_id)
    current = claim_next(engine)
    assert current.attempt == 2 and current.token != old.token
    assert not publish_claim(engine, old, 7000, variants)
    assert _orphan(engine, key, old_time)
    assert not _orphan(engine, key, datetime.now(UTC))

    assert publish_claim(engine, current, 7000, variants)
    assert is_published(engine, current)
    assert not is_published(engine, old)
    assert not publish_claim(engine, current, 7000, variants)
    stored = read_video(engine, video)
    assert (stored["status"], stored["published_token"], stored["duration_ms"]) == (
        "READY", current.token, 7000,
    )
    assert (stored["visibility"], stored["moderation"]) == ("PRIVATE", "VISIBLE")
    assert read_job(engine, video)["state"] == "DONE"
    current_key = f"attempts/{video}/{current.token}/320x240/1.ts"
    assert not _orphan(engine, current_key, old_time)
    assert not _orphan(engine, f"originals/{video}/source", old_time)
    with engine.connect() as connection:
        assert execute(
            connection, "SELECT label, segment_count FROM public.video_variants WHERE video_id = :id", id=video
        ).one() == ("320x240", 2)


def test_terminal_media_error_preserves_accepted_source(engine, owner_and_channel):
    video = create_waiting_job(engine, owner_and_channel)
    claim = claim_next(engine)
    assert fail_claim(engine, claim, "INVALID_MEDIA")
    stored = read_video(engine, video)
    job = read_job(engine, video)
    assert (stored["status"], stored["failure_code"], stored["source_bytes"]) == ("FAILED", "INVALID_MEDIA", 10)
    assert (job["state"], job["claim_token"], job["lease_until"]) == ("DEAD", None, None)
    assert not _orphan(engine, f"originals/{video}/source", datetime.now(UTC) - timedelta(hours=3))
    assert claim_next(engine) is None


def test_publication_rolls_back_if_lease_expires_waiting_for_video_lock(engine, owner_and_channel):
    video = create_waiting_job(engine, owner_and_channel)
    claim = claim_next(engine)
    variants = (Variant("320x240", 320, 240, 425_000, 2),)
    with engine.begin() as connection:
        execute(
            connection,
            """UPDATE public.video_processing_jobs
               SET lease_until = clock_timestamp() + interval '1 second' WHERE id = :id""",
            id=claim.job_id,
        )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with (
            engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer,
            engine.begin() as connection,
        ):
            blocker = execute(connection, "SELECT pg_backend_pid()").scalar_one()
            execute(connection, "SELECT id FROM public.videos WHERE id = :id FOR UPDATE", id=video)
            result = pool.submit(publish_claim, engine, claim, 7000, variants)
            until = monotonic() + 0.75
            while monotonic() < until:
                blocked, live = execute(
                    observer,
                    """SELECT EXISTS (
                           SELECT FROM pg_stat_activity WHERE :blocker = ANY(pg_blocking_pids(pid))
                       ), lease_until > clock_timestamp()
                       FROM public.video_processing_jobs WHERE id = :id""",
                    blocker=blocker,
                    id=claim.job_id,
                ).one()
                if blocked:
                    assert live, "publisher must first wait with an active lease"
                    break
                sleep(0.01)
            else:
                pytest.fail("publisher did not reach the video lock")
            execute(
                connection,
                """SELECT pg_sleep(GREATEST(0, extract(epoch FROM lease_until - clock_timestamp())) + 0.05)
                   FROM public.video_processing_jobs WHERE id = :id""",
                id=claim.job_id,
            )
        assert result.result(timeout=3) is False
    assert read_video(engine, video)["status"] == "PROCESSING"
    assert read_video(engine, video)["published_token"] is None
    with engine.connect() as connection:
        assert execute(
            connection, "SELECT count(*) FROM public.video_variants WHERE video_id = :id", id=video
        ).scalar_one() == 0
