"""Video management against the migrated PostgreSQL application database."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from app.media.queue import Variant, claim_next, heartbeat, publish_claim, retry_claim, source_size
from app.media.upload_repository import UploadNotFound, queue_source, reserve_source
from app.videos import management, repository
from test_auth_postgres import ORIGIN, PREFIX, application, assert_problem, csrf, engine, tracked_users
from test_social_postgres import browser, social


def studio_url(watch_url):
    return f"{PREFIX}/me/videos/{watch_url.rsplit('/', 1)[-1]}"


def assert_no_content(response):
    assert response.status_code == 204, response.text
    assert response.content == b""
    assert response.headers["cache-control"] == "private, no-store"


def test_edit_visibility_and_reaction_counts(application, social):
    ((owner, owner_token), (_, viewer_token), (_, third_token)), (public, private) = social
    video = studio_url(public)
    shared = f"{PREFIX}/me/shared-videos"
    with (
        browser(application, owner_token) as studio,
        browser(application, viewer_token) as viewer,
        browser(application, third_token) as third,
        TestClient(application, base_url=ORIGIN) as guest,
    ):
        headers = csrf(studio)
        assert viewer.put(public + "/reaction", headers=csrf(viewer), json={"kind": "LIKE"}).status_code == 200
        assert third.put(public + "/reaction", headers=csrf(third), json={"kind": "DISLIKE"}).status_code == 200
        assert_problem(studio.patch(video, json={"title": "valid"}), 403, "FORBIDDEN")
        assert_problem(
            studio.patch(video, headers=headers | {"Origin": "null"}, json={"title": "valid"}),
            403, "FORBIDDEN",
        )
        assert_problem(viewer.patch(video, headers=csrf(viewer), json={"title": "valid"}), 404, "NOT_FOUND")
        for invalid in ({}, {"title": None}, {"description": None}, {"title": " \n"}, {"description": "\x00"},
                        {"title": "x" * 121}, {"visibility": "HIDDEN"}, {"extra": True}):
            assert_problem(studio.patch(video, headers=headers, json=invalid), 422, "INVALID_INPUT")
        assert_problem(studio.patch(video, headers=headers, content="text"), 415, "UNSUPPORTED_MEDIA_TYPE")

        patch = {"title": f"edit-{uuid4().hex}", "description": "Новое описание", "visibility": "PRIVATE"}
        updated = studio.patch(video, headers=headers, json=patch)
        assert updated.status_code == 200, updated.text
        card = updated.json()
        assert {field: card[field] for field in patch} == patch
        assert (card["status"], card["likes_count"], card["dislikes_count"]) == ("READY", 1, 1)
        assert studio.get(video).json() == card
        both_cards = [studio.get(studio_url(private)).json(), card]
        expected_order = sorted(both_cards, key=lambda item: (item["created_at"], item["id"]), reverse=True)
        assert studio.get(f"{PREFIX}/me/videos").json()["items"] == expected_order
        feed = f"{PREFIX}/videos"
        assert guest.get(feed, params={"q": patch["title"]}).json()["items"] == []
        assert guest.get(feed, params={"channel_id": str(owner.channel_id)}).json()["items"] == []
        assert viewer.get(shared).json()["items"] == []
        assert_problem(viewer.get(public), 404, "NOT_FOUND")
        assert studio.get(public).json()["description"] == patch["description"]

        shown = studio.patch(video, headers=headers, json={"visibility": "PUBLIC", "description": ""}).json()
        assert shown["description"] == ""
        assert shown["visibility"] == "PUBLIC"
        assert guest.get(feed, params={"q": patch["title"]}).json()["items"][0]["id"] == card["id"]
        displayed = guest.get(public).json()
        assert displayed["like_count"] == 1
        assert "likes_count" not in displayed and "dislikes_count" not in displayed


def test_grant_pagination_revocation_and_visibility_transitions(application, social, engine):
    ((owner, owner_token), (viewer, viewer_token), (staff, staff_token)), (public, private) = social
    studio_private = studio_url(private)
    grants = studio_private + "/grants"
    invite = f"{grants}/{viewer.username}"
    other = f"{grants}/{staff.username}"
    shared = f"{PREFIX}/me/shared-videos"
    with engine.begin() as connection:
        connection.execute(text("UPDATE public.users SET role = 'ADMIN' WHERE id = :id"), {"id": staff.id})
    with (
        browser(application, owner_token) as studio,
        browser(application, viewer_token) as viewer_client,
        browser(application, staff_token) as staff_client,
        TestClient(application, base_url=ORIGIN) as guest,
    ):
        headers = csrf(studio)
        assert_problem(guest.get(shared), 401, "UNAUTHENTICATED")
        assert_problem(staff_client.get(private), 404, "NOT_FOUND")
        assert_problem(viewer_client.get(grants), 404, "NOT_FOUND")
        assert_problem(viewer_client.put(invite, headers=csrf(viewer_client)), 404, "NOT_FOUND")
        assert_problem(studio.put(f"{grants}/{owner.username}", headers=headers), 409, "CONFLICT")
        assert_problem(studio.put(f"{grants}/unknown_{uuid4().hex[:8]}", headers=headers), 404, "NOT_FOUND")
        assert_problem(studio.put(f"{grants}/InvalidUsername", headers=headers), 422, "INVALID_INPUT")
        assert_problem(studio.put(f"{studio_url(public)}/grants/{viewer.username}", headers=headers), 409, "CONFLICT")
        for _ in range(2):
            assert_no_content(studio.put(invite, headers=headers))
        assert_no_content(studio.put(other, headers=headers))
        first = studio.get(grants, params={"limit": 1}).json()
        assert set(first["items"][0]) == {"username", "created_at"}
        assert first["items"][0]["username"] == staff.username
        token = first["next_cursor"]
        assert token
        assert_problem(studio.get(studio_url(public) + "/grants", params={"cursor": token}), 422, "INVALID_INPUT")
        second = studio.get(grants, params={"limit": 1, "cursor": token}).json()
        assert second["items"][0]["username"] == viewer.username
        assert second["next_cursor"] is None
        assert viewer_client.get(private).status_code == 200
        assert staff_client.get(private).status_code == 200
        assert [item["id"] for item in viewer_client.get(shared).json()["items"]] == [private.rsplit("/", 1)[-1]]
        assert studio.get(shared).json()["items"] == []

        assert studio.patch(studio_private, headers=headers, json={"visibility": "PRIVATE"}).status_code == 200
        assert len(studio.get(grants).json()["items"]) == 2
        for _ in range(2):
            assert_no_content(studio.delete(invite, headers=headers))
        assert_problem(viewer_client.get(private + "/hls/master.m3u8"), 404, "NOT_FOUND")
        assert viewer_client.get(shared).json()["items"] == []

        with engine.begin() as connection:
            connection.execute(
                text("UPDATE public.videos SET moderation = 'HIDDEN' WHERE id = :id"),
                {"id": UUID(private.rsplit("/", 1)[-1])},
            )
        assert_problem(staff_client.get(private), 404, "NOT_FOUND")
        assert staff_client.get(shared).json()["items"] == []
        promoted = studio.patch(studio_private, headers=headers, json={"visibility": "PUBLIC"}).json()
        assert promoted["moderation"] == "HIDDEN"
        assert_problem(guest.get(private), 404, "NOT_FOUND")
        assert studio.get(grants).json()["items"] == []
        studio.patch(studio_private, headers=headers, json={"visibility": "PRIVATE"}).raise_for_status()
        assert studio.get(grants).json()["items"] == []


def test_delete_ready_and_reserved_ongoing_upload(application, social, engine):
    ((owner, owner_token), (_, viewer_token), _), (public, private) = social
    video = studio_url(public)
    with browser(application, owner_token) as studio, browser(application, viewer_token) as outsider:
        headers = csrf(studio)
        external = csrf(outsider)
        unknown = f"{PREFIX}/me/videos/{uuid4()}"
        denied = outsider.delete(video, headers=external)
        assert_problem(denied, 404, "NOT_FOUND")
        assert denied.json() == outsider.delete(unknown, headers=external).json()
        assert_problem(studio.delete(video), 403, "FORBIDDEN")
        assert_no_content(studio.delete(video, headers=headers))
        with engine.connect() as connection:
            original_tombstone = connection.execute(text("""
                SELECT title, description, status, deleted_at, published_token, source_bytes, duration_ms
                FROM public.videos WHERE id = :id
            """), {"id": UUID(video.rsplit("/", 1)[-1])}).one()
        assert original_tombstone[:3] == ("Удалённое видео", "", "DELETED")
        assert original_tombstone.deleted_at is not None
        assert original_tombstone[4:] == (None, None, None)
        assert_no_content(studio.delete(video, headers=headers))
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT deleted_at FROM public.videos WHERE id = :id"),
                {"id": UUID(video.rsplit("/", 1)[-1])},
            ).scalar_one() == original_tombstone.deleted_at
        assert outsider.delete(video, headers=external).json() == denied.json()
        assert [item["id"] for item in studio.get(f"{PREFIX}/me/videos").json()["items"]] == [private.rsplit("/", 1)[-1]]
        for path in (
            video, video + "/grants", public, public + "/thumbnail.jpg", public + "/hls/master.m3u8",
            public + "/comments", public + "/hls/320x240/index.m3u8",
            public + "/hls/320x240/0.ts",
        ):
            assert_problem(studio.get(path), 404, "NOT_FOUND")
        # A late viewer mutation still sees the generic 404 while GC holds a tombstone lock.
        with engine.begin() as connection:
            connection.execute(
                text("SELECT id FROM public.videos WHERE id = :id FOR UPDATE"),
                {"id": UUID(video.rsplit("/", 1)[-1])},
            )
            assert_problem(
                studio.put(public + "/reaction", headers=headers, json={"kind": "LIKE"}), 404, "NOT_FOUND",
            )
        assert_problem(studio.patch(video, headers=headers, json={"title": "new"}), 404, "NOT_FOUND")
        source_headers = headers | {"Content-Type": "application/octet-stream"}
        missing = studio.put(unknown + "/source", headers=source_headers, content=b"video")
        assert_problem(missing, 404, "NOT_FOUND")

        pending = studio.post(
            f"{PREFIX}/me/videos", headers=headers, json={"title": "Uploading", "visibility": "PRIVATE"},
        ).json()
        assert pending["likes_count"] == pending["dislikes_count"] == 0
        pending_id, token = UUID(pending["id"]), uuid4()
        reserve_source(engine, repository.lock_owned_video, pending_id, owner.id, token)
        pending_url = f"{PREFIX}/me/videos/{pending_id}"
        assert_no_content(studio.delete(pending_url, headers=headers))
        with pytest.raises(UploadNotFound):
            queue_source(engine, repository.get_studio_video, pending_id, owner.id, token, 100)
        assert studio.put(pending_url + "/source", headers=source_headers, content=b"video").json() == missing.json()


def test_delete_processing_invalidates_lease_and_prevents_publication(application, social, engine):
    ((owner, owner_token), _, _), _ = social
    with browser(application, owner_token) as studio:
        headers = csrf(studio)
        response = studio.post(
            f"{PREFIX}/me/videos", headers=headers, json={"title": "Processing", "visibility": "PRIVATE"},
        )
        response.raise_for_status()
        video_id, token = UUID(response.json()["id"]), uuid4()
        reserve_source(engine, repository.lock_owned_video, video_id, owner.id, token)
        queue_source(engine, repository.get_studio_video, video_id, owner.id, token, 100)
        claim = claim_next(engine)
        assert claim and claim.video_id == video_id
        assert source_size(engine, claim) == 100
        assert_no_content(studio.delete(f"{PREFIX}/me/videos/{video_id}", headers=headers))
        assert source_size(engine, claim) is None
        assert heartbeat(engine, claim.job_id, claim.token) is None
        assert not retry_claim(engine, claim.job_id, claim.token)
        assert not publish_claim(engine, claim, 1000, (Variant("320x240", 320, 240, 800000, 1),))
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT status FROM public.videos WHERE id = :id"), {"id": video_id},
            ).scalar_one() == "DELETED"


def test_delete_retries_if_source_creates_job_after_initial_job_lookup(application, social, engine):
    ((owner, owner_token), _, _), _ = social
    with browser(application, owner_token) as studio:
        response = studio.post(f"{PREFIX}/me/videos", headers=csrf(studio), json={
            "title": "Upload racing with delete", "visibility": "PRIVATE",
        })
        response.raise_for_status()
        video_id, token = UUID(response.json()["id"]), uuid4()

    reserve_source(engine, repository.lock_owned_video, video_id, owner.id, token)
    lookup_reached = Event()
    allow_delete = Event()
    lock_attempts = []

    def observe_job_lookup(_connection, _cursor, statement, _parameters, _context, _executemany):
        if "SELECT id FROM public.video_processing_jobs" in statement and "FOR UPDATE" in statement:
            lock_attempts.append(statement)
            if len(lock_attempts) == 1:
                lookup_reached.set()
                assert allow_delete.wait(timeout=5)

    event.listen(engine, "after_cursor_execute", observe_job_lookup)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            deletion = pool.submit(management.delete_video, engine, video_id, owner.id)
            try:
                assert lookup_reached.wait(timeout=5)
                queued = queue_source(engine, repository.get_studio_video, video_id, owner.id, token, 100)
                assert queued["status"] == "QUEUED"
            finally:
                allow_delete.set()
            deletion.result(timeout=5)
    finally:
        event.remove(engine, "after_cursor_execute", observe_job_lookup)

    assert len(lock_attempts) == 2
    with engine.connect() as connection:
        state = connection.execute(text("""
            SELECT v.status, j.id FROM public.videos AS v
            LEFT JOIN public.video_processing_jobs AS j ON j.video_id = v.id WHERE v.id = :id
        """), {"id": video_id}).one()
    assert state == ("DELETED", None)
