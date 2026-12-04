"""Run isolated acceptance steps in a worker image with test PostgreSQL and MinIO."""

from dataclasses import replace
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
from threading import Event
from uuid import UUID, uuid4

from botocore.exceptions import ClientError
from sqlalchemy import text

from app.db import create_database_engine
from app.media import maintenance, queue
from app.media.artifacts import artifact_directory, inspect_artifacts, read_artifact
from app.media.storage import S3Storage
from app.settings import DatabaseSettings


def publish(engine, storage, video_id):
    claim = queue.claim_next(engine)
    assert claim and claim.video_id == video_id, claim
    with artifact_directory(Path("/qa-fixture")) as directory:
        artifacts = inspect_artifacts(directory)
        for file in artifacts.files:
            key = f"attempts/{video_id}/{claim.token}/{file.name}"
            with read_artifact(directory, file.name) as (source, _):
                storage.upload(key, source, file.content_type)
    assert queue.publish_claim(engine, claim, artifacts.duration_ms, artifacts.variants)
    assert queue.is_published(engine, claim)


def stale_completion(engine, storage, video_id, fields):
    job, token, attempt, lease_until = fields
    claim = queue.Claim(UUID(job), video_id, UUID(token), int(attempt), datetime.fromisoformat(lease_until))
    assert queue.heartbeat(engine, claim.job_id, claim.token) is None
    assert queue.source_size(engine, claim) is None
    assert not queue.publish_claim(engine, claim, 8000, (queue.Variant("320x240", 320, 240, 100000, 2),))
    assert not queue.is_published(engine, claim)
    with (Path("/qa-fixture") / "thumbnail.jpg").open("rb") as source:
        storage.upload(f"attempts/{video_id}/{claim.token}/thumbnail.jpg", source, "image/jpeg")


def media_keys(storage, video_ids):
    return set().union(*(set(storage.keys(f"{prefix}/{video_id}/"))
                         for video_id in video_ids for prefix in ("originals", "attempts")))


def cleanup(engine, storage, action, deleted, live, late):
    deleted_ids = (deleted, late)
    protected = media_keys(storage, (live,))
    before = media_keys(storage, deleted_ids)
    assert protected and before, (len(protected), len(before))
    checker = maintenance.Maintenance(engine, storage, Event())

    if action == "inspect":
        pass
    elif action == "fresh":
        checker.sweep()
        assert media_keys(storage, deleted_ids) == before
    else:
        list_recent = storage.list_batch

        def list_old(prefix, after, limit):
            # Keep actual S3 keys and use a controlled LastModified only for the fixture objects.
            return tuple(
                replace(obj, modified_at=obj.modified_at - timedelta(hours=3)) if obj.key in before | protected else obj
                for obj in list_recent(prefix, after, limit)
            )

        storage.list_batch = list_old
        delete_object = storage.delete
        if action == "locked":
            with engine.begin() as blocker:
                blocker.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": maintenance.SWEEP_LOCK})
                checker.sweep()
                assert media_keys(storage, deleted_ids) == before
        elif action == "partial":
            calls = []

            def interrupted(key):
                calls.append(key)
                if len(calls) == 2:
                    # Real MinIO response to a denied S3 delete, after one successful deletion.
                    storage._client.delete_object(Bucket="clonetube-qa-denied", Key=key)
                    raise AssertionError("The worker unexpectedly deleted from another bucket")
                delete_object(key)

            storage.delete = interrupted
            try:
                checker.sweep()
            except ClientError as error:
                assert error.response["Error"]["Code"] in {"AccessDenied", "NoSuchBucket"}
            else:
                raise AssertionError("Expected actual MinIO deletion failure")
            assert len(calls) == 2 and set(calls) <= before
            assert media_keys(storage, deleted_ids) == before - {calls[0]}
        elif action == "crash":
            def delete_and_exit(key):
                assert key in before
                with engine.connect() as observer:
                    marker = observer.execute(text("""
                        SELECT metadata_purged_at FROM public.videos WHERE id = :video
                    """), {"video": deleted}).scalar_one()
                    assert marker is not None, "SQL purge must be committed before the first S3 delete"
                delete_object(key)
                os._exit(73)

            storage.delete = delete_and_exit
            checker.sweep()
            raise AssertionError("The GC process did not delete an eligible object")
        elif action == "retry":
            checker.sweep()
            checker.sweep()
            assert media_keys(storage, deleted_ids) == set()
        else:
            raise AssertionError(action)
    assert media_keys(storage, (live,)) == protected
    print(json.dumps({"stage": action, "initial": len(before),
                      "remaining": len(media_keys(storage, deleted_ids)), "unrelated": len(protected)}))


def main():
    action, video, *parameters = sys.argv[1:]
    video_id = UUID(video)
    engine = create_database_engine(DatabaseSettings(os.environ).url)
    storage = S3Storage.from_environment(os.environ)
    try:
        if action == "publish":
            publish(engine, storage, video_id)
        elif action == "claim":
            claim = queue.claim_next(engine)
            assert claim and claim.video_id == video_id, claim
            print(json.dumps([str(claim.job_id), str(claim.token), claim.attempt, claim.lease_until.isoformat()]))
        elif action == "late":
            stale_completion(engine, storage, video_id, json.loads(parameters[0]))
        elif action == "late-object":
            with (Path("/qa-fixture") / "thumbnail.jpg").open("rb") as source:
                storage.upload(f"attempts/{video_id}/{uuid4()}/thumbnail.jpg", source, "image/jpeg")
        else:
            cleanup(engine, storage, action, video_id, *map(UUID, parameters))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
