"""Auth and studio integration with a dedicated PostgreSQL test database."""

import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from urllib.error import HTTPError
from urllib.request import urlopen
from uuid import UUID, uuid4

import pytest
from httpx import Client
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import main
from app.auth import repository as accounts, security, service
from app.preferences import repository as preferences_repository
from app.preferences.model import AccountPreferences
from app.commands import bootstrap
from app.db import create_database_engine
from app.media.storage import ObjectMetadata
from app.settings import DatabaseSettings
from app.videos import repository as videos

from test_playback_http import ARTIFACTS


ORIGIN = "http://localhost:8080"
PASSWORD = " Demo password не тест "
PREFIX = "/api/v1"


def test_public_feed_search_and_channel(application, engine, tracked_users):
    marker = uuid4().hex[:12]
    known_at = datetime(2026, 11, 30, 9, tzinfo=timezone.utc)
    later = known_at + timedelta(seconds=1)
    with engine.begin() as connection:
        actors = []
        for role in ("USER", "USER", "MODERATOR", "ADMIN"):
            user_id = uuid4()
            username = f"user_{user_id.hex[:12]}"
            actor = accounts.create_account(
                connection, email=f"{username}@example.test", username=username,
                password_hash=security.hash_password(PASSWORD), user_id=user_id, role=role,
            )
            token = security.new_browser_token()
            accounts.replace_session(connection, user_id, security.token_hash(token), None)
            tracked_users.append(user_id)
            actors.append((actor, token))

        (channel_owner, owner_token), (other, other_token), (_, moderator_token), (_, admin_token) = actors

        def add_video(title, channel, *, visibility="PUBLIC", moderation="VISIBLE", status="READY",
                      description="", created_at=known_at):
            ready = status == "READY"
            return connection.execute(
                text("""
                    INSERT INTO public.videos (
                        channel_id, title, description, visibility, moderation, status, created_at,
                        source_bytes, duration_ms, published_token
                    ) VALUES (
                        :channel, :title, :description, :visibility, :moderation, :status, :at,
                        1234, :duration, :published
                    ) RETURNING id
                """),
                dict(channel=channel, title=title, description=description, visibility=visibility,
                     moderation=moderation, status=status, at=created_at,
                     duration=4200 if ready else None, published=uuid4() if ready else None),
            ).scalar_one()

        literal = add_video(f"{marker} 20%_! OFF", channel_owner.channel_id)
        plain = add_video(f"{marker} 20%X! OFF and {marker} 20a_! OFF", channel_owner.channel_id)
        independent = add_video(f"{marker} Другой канал", other.channel_id)
        private = add_video(f"{marker} Private", channel_owner.channel_id, visibility="PRIVATE", created_at=later)
        hidden = add_video(f"{marker} Hidden", channel_owner.channel_id, moderation="HIDDEN", created_at=later)
        add_video(f"{marker} Queued", channel_owner.channel_id, status="QUEUED", created_at=later)
        add_video("Different title", channel_owner.channel_id, description=marker, created_at=later)
        connection.execute(
            text("INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:video, :viewer)"),
            dict(video=private, viewer=other.id),
        )
        connection.execute(
            text("INSERT INTO public.subscriptions (channel_id, subscriber_id) VALUES (:channel, :viewer)"),
            dict(channel=channel_owner.channel_id, viewer=other.id),
        )

    query = {"q": marker.upper(), "limit": 1}
    feed_url = f"{PREFIX}/videos"
    with TestClient(application, base_url=ORIGIN) as client:
        first = client.get(feed_url, params=query)
        assert first.status_code == 200, first.text
        assert first.headers["cache-control"] == "private, no-store"
        assert set(first.json()) == {"items", "next_cursor"}
        first_token = first.json()["next_cursor"]
        assert first_token
        page = first.json()
        cards = list(page["items"])
        for _ in range(2):
            response = client.get(feed_url, params=query | {"cursor": page["next_cursor"]})
            assert response.status_code == 200, response.text
            page = response.json()
            assert len(page["items"]) == 1
            cards.extend(page["items"])
        assert page["next_cursor"] is None
        assert [UUID(card["id"]) for card in cards] == sorted((literal, plain, independent), reverse=True)

        expected_card = {
            "id": str(literal),
            "channel_id": str(channel_owner.channel_id),
            "channel_name": channel_owner.username,
            "channel_username": channel_owner.username,
            "title": f"{marker} 20%_! OFF",
            "visibility": "PUBLIC",
            "duration_ms": 4200,
            "views_count": "0",
            "thumbnail_url": f"{feed_url}/{literal}/thumbnail.jpg",
            "created_at": known_at.isoformat(),
        }
        assert next(card for card in cards if card["id"] == str(literal)) == expected_card
        assert client.get(feed_url, params={"q": f"{marker} 20%_! off"}).json() == {
            "items": [expected_card], "next_cursor": None,
        }
        international = client.get(feed_url, params={"q": f"{marker.upper()} ДРУГОЙ КАНАЛ"})
        assert international.status_code == 200
        assert [card["id"] for card in international.json()["items"]] == [str(independent)]
        assert client.get(feed_url, params={"q": "\x00"}).json() == {"items": [], "next_cursor": None}
        # Filter context is part of the cursor signature.
        for changed in (
            {"q": "different"}, {"channel_id": str(channel_owner.channel_id)},
            {"cursor": "invalid"}, {"q": ""}, {"q": "x" * 121}, {"channel_id": "no"},
        ):
            assert_problem(client.get(feed_url, params=query | {"cursor": first_token} | changed),
                           422, "INVALID_INPUT")

        channel_query = {"channel_id": str(channel_owner.channel_id), "q": marker}
        expected_ids = [str(id_) for id_ in sorted((literal, plain), reverse=True)]
        for token in (None, "invalid-session", owner_token, other_token, moderator_token, admin_token):
            headers = {"Cookie": f"yc_session={token}"} if token is not None else {}
            listing = client.get(feed_url, params=channel_query, headers=headers)
            assert listing.status_code == 200
            assert [item["id"] for item in listing.json()["items"]] == expected_ids
            assert listing.json()["next_cursor"] is None
        assert_problem(
            client.get(feed_url, params=query | {"cursor": first_token},
                       headers={"Cookie": f"yc_session={owner_token}"}),
            422, "INVALID_INPUT",
        )
        for id_, title_suffix in ((private, "Private"), (hidden, "Hidden")):
            assert_problem(client.get(f"{feed_url}/{id_}"), 404, "NOT_FOUND")
            assert client.get(feed_url, params={"q": f"{marker} {title_suffix}"}).json() == {
                "items": [], "next_cursor": None,
            }

        channel_url = f"{PREFIX}/channels/{channel_owner.username}"
        guest_channel = client.get(channel_url)
        assert guest_channel.status_code == 200
        assert guest_channel.headers["cache-control"] == "private, no-store"
        assert guest_channel.json() == {
            "id": str(channel_owner.channel_id),
            "username": channel_owner.username,
            "display_name": channel_owner.username,
            "description": "",
            "avatar_url": None,
            "banner_url": None,
            "subscriber_count": 1,
            "subscribed": False,
        }
        assert client.get(channel_url, headers={"Cookie": f"yc_session={other_token}"}).json() == (
            guest_channel.json() | {"subscribed": True}
        )
        assert_problem(client.get(f"{PREFIX}/channels/absent_{marker}"), 404, "NOT_FOUND")
        assert_problem(client.get(f"{PREFIX}/channels/INVALID"), 422, "INVALID_INPUT")
        for image in ("avatar", "banner"):
            assert_problem(client.get(f"{channel_url}/{image}"), 404, "NOT_FOUND")


@pytest.mark.parametrize("transport", ["asgi", "nginx"])
def test_playback_permissions_from_current_postgres_state(application, engine, tracked_users, monkeypatch, transport):
    if transport == "nginx" and not os.environ.get("TEST_PLAYBACK_NGINX_URL"):
        pytest.skip("Set TEST_PLAYBACK_NGINX_URL for the isolated HTTP Range stack")
    video_id, published, earlier_attempt = uuid4(), uuid4(), uuid4()
    viewers = []
    with engine.begin() as connection:
        for role in ("USER", "USER", "USER", "MODERATOR", "ADMIN"):
            user_id = uuid4()
            username = f"user_{user_id.hex[:12]}"
            actor = accounts.create_account(
                connection, email=f"{username}@example.test", username=username,
                password_hash=security.hash_password(PASSWORD), user_id=user_id, role=role,
            )
            token = security.new_browser_token()
            accounts.replace_session(connection, user_id, security.token_hash(token), None)
            tracked_users.append(user_id)
            viewers.append((actor, token))

        owner = viewers[0][0]
        grantee = viewers[1][0]
        connection.execute(
            text("""
                INSERT INTO public.videos
                    (id, channel_id, title, description, visibility, status, source_bytes,
                     duration_ms, published_token)
                VALUES (:video, :channel, 'Private fixture', 'Synthetic test video',
                        'PRIVATE', 'READY', 1234, 4200, :token)
            """),
            {"video": video_id, "channel": owner.channel_id, "token": published},
        )
        connection.execute(
            text("""
                INSERT INTO public.video_variants (video_id, label, width, height, bandwidth_bps, segment_count)
                VALUES (:video, '320x240', 320, 240, 800000, 1)
            """),
            {"video": video_id},
        )
        connection.execute(
            text("INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:video, :viewer)"),
            {"video": video_id, "viewer": grantee.id},
        )
        connection.execute(
            text("""
                INSERT INTO public.video_reactions (video_id, user_id, kind)
                VALUES (:video, :owner, 'LIKE'), (:video, :viewer, 'DISLIKE')
            """),
            {"video": video_id, "owner": owner.id, "viewer": grantee.id},
        )

    payload = bytes(range(256)) * 1025
    artifacts = {
        f"attempts/{video_id}/{token}/{name}": (marker, mime)
        for name, mime in ARTIFACTS.values()
        for token, marker in ((published, payload), (earlier_attempt, b"earlier"))
    }
    base = f"{PREFIX}/videos/{video_id}"

    if transport == "nginx":
        assert os.environ.get("TEST_PLAYBACK_S3_WORKER_SECRET_FILE"), "The Nginx run requires real MinIO"
        assert os.environ["TEST_PLAYBACK_NGINX_URL"] == "http://clonetube-http-range-nginx-1:8080"
        http = Client(base_url=os.environ["TEST_PLAYBACK_NGINX_URL"], trust_env=False)
    else:
        http = TestClient(application, base_url=ORIGIN)

    with playback_storage(artifacts, monkeypatch) as storage, http as client:
        absent = client.get(f"{PREFIX}/videos/{uuid4()}")

        def denied(token=None):
            headers = {"Cookie": f"yc_session={token}"} if token is not None else {}
            count_before = len(storage.keys)
            rejected = client.get(base, headers=headers)
            assert rejected.status_code == absent.status_code == 404
            assert rejected.json() == absent.json()
            for suffix in ARTIFACTS:
                for method, conditional in (
                    ("GET", {}), ("GET", {"Range": "bytes=0-0"}),
                    ("GET", {"Range": f"bytes={len(payload)}-"}),
                    ("GET", {"Range": "bytes=0-0", "If-None-Match": "*"}),
                    ("HEAD", {"Range": "bytes=0-0"}),
                ):
                    rejected = client.request(method, base + suffix, headers=headers | conditional)
                    assert rejected.status_code == 404
                    assert rejected.content == (b"" if method == "HEAD" else absent.content)
                    assert rejected.headers["cache-control"] == absent.headers["cache-control"] == "private, no-store"
                    assert "content-range" not in rejected.headers
                    assert "accept-ranges" not in rejected.headers
                    assert "etag" not in rejected.headers
                    assert rejected.headers["content-length"] == absent.headers["content-length"]
            assert len(storage.keys) == count_before

        def allowed(visibility, reaction, token=None):
            headers = {"Cookie": f"yc_session={token}"} if token is not None else {}
            watch = client.get(base, headers=headers)
            assert watch.status_code == 200
            assert watch.json() == {
                "id": str(video_id),
                "channel_id": str(owner.channel_id),
                "channel_name": owner.username,
                "channel_username": owner.username,
                "title": "Private fixture",
                "description": "Synthetic test video",
                "visibility": visibility,
                "duration_ms": 4200,
                "views_count": "0",
                "created_at": watch.json()["created_at"],
                "thumbnail_url": base + "/thumbnail.jpg",
                "master_url": base + "/hls/master.m3u8",
                "variants": [{
                    "label": "320x240", "width": 320, "height": 240,
                    "playlist_url": base + "/hls/320x240/index.m3u8",
                }],
                "like_count": 1,
                "my_reaction": reaction,
                "comment_count": 0,
                "my_open_report": False,
            }
            for suffix, (_, mime) in ARTIFACTS.items():
                response = client.get(base + suffix, headers=headers)
                assert response.status_code == 200
                assert response.content == payload
                assert response.headers["content-length"] == str(len(payload))
                assert response.headers["accept-ranges"] == "bytes"
                assert response.headers["Content-Type"] == mime
                assert response.headers["Cache-Control"] == "private, no-store"

                for requested, start, end in (
                    ("bytes=11-262160", 11, 262160),
                    ("bytes=262159-", 262159, len(payload) - 1),
                    ("bytes=-29", len(payload) - 29, len(payload) - 1),
                    (f"bytes={len(payload) - 1}-{len(payload)}", len(payload) - 1, len(payload) - 1),
                ):
                    partial = client.get(base + suffix, headers=headers | {"Range": requested})
                    assert partial.status_code == 206
                    assert partial.content == payload[start:end + 1]
                    assert partial.headers["content-range"] == f"bytes {start}-{end}/{len(payload)}"
                    assert partial.headers["content-length"] == str(end - start + 1)
                    assert partial.headers.get_list("accept-ranges") == ["bytes"]
                    assert partial.headers["content-type"] == mime
                    assert partial.headers["cache-control"] == "private, no-store"
                invalid = client.get(base + suffix, headers=headers | {"Range": f"bytes={len(payload)}-"})
                assert invalid.status_code == 416
                assert invalid.headers["content-range"] == f"bytes */{len(payload)}"
                assert invalid.headers["content-length"] == "0"
                assert invalid.content == b""

                head = client.head(base + suffix, headers=headers | {"Range": f"bytes={len(payload)}-"})
                assert head.status_code == 200
                assert head.content == b""
                assert head.headers["content-length"] == str(len(payload))
                assert head.headers["accept-ranges"] == "bytes"
                assert head.headers["content-type"] == mime
                assert head.headers["cache-control"] == "private, no-store"
                assert "content-range" not in head.headers

                for condition, expected in (({"If-None-Match": "*"}, 304), ({"If-Match": '"stale"'}, 412)):
                    result = client.get(base + suffix, headers=headers | {"Range": "bytes=0-2"} | condition)
                    assert result.status_code == expected
                    assert result.content == b""
                    assert result.headers["cache-control"] == "private, no-store"
                    assert "content-range" not in result.headers

        owner_token, grantee_token, viewer_token, moderator_token, admin_token = [token for _, token in viewers]
        for token in (None, "invalid-session", viewer_token, moderator_token, admin_token):
            denied(token)
        allowed("PRIVATE", "LIKE", owner_token)
        allowed("PRIVATE", "DISLIKE", grantee_token)

        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM public.video_access_grants WHERE video_id=:video"),
                {"video": video_id},
            )
        denied(grantee_token)
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE public.videos SET visibility='PUBLIC' WHERE id=:video"),
                {"video": video_id},
            )
        allowed("PUBLIC", None)
        allowed("PUBLIC", None, "invalid-session")
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE public.videos SET moderation='HIDDEN' WHERE id=:video"),
                {"video": video_id},
            )
        for token in (None, owner_token, grantee_token, moderator_token, admin_token):
            denied(token)

        with engine.begin() as connection:
            connection.execute(
                text("""
                    UPDATE public.videos
                    SET moderation='VISIBLE', status='QUEUED', duration_ms=NULL, published_token=NULL
                    WHERE id=:video
                """),
                {"video": video_id},
            )
        denied()
        denied(owner_token)


@contextmanager
def playback_storage(artifacts, monkeypatch):
    """Use isolated in-memory objects by default or the opted-in test bucket."""
    worker = None
    api_storage = None
    if worker_secret := os.environ.get("TEST_PLAYBACK_S3_WORKER_SECRET_FILE"):
        api_storage = main.S3Storage.from_environment(os.environ)
        worker = main.S3Storage.from_environment(dict(os.environ) | {
            "S3_ACCESS_KEY_ID": "clonetube-worker",
            "S3_SECRET_ACCESS_KEY_FILE": worker_secret,
        })

    class Storage:
        def __init__(self):
            self.keys = []

        def stat(self, key):
            self.keys.append(key)
            if api_storage is not None:
                return api_storage.stat(key)
            return ObjectMetadata(len(artifacts[key][0]), '"synthetic"')

        @contextmanager
        def open_read(self, key, *, selection=None):
            self.keys.append(key)
            if api_storage is not None:
                with api_storage.open_read(key, selection=selection) as stream:
                    yield stream
            else:
                data = artifacts[key][0]
                if selection is not None:
                    byte_range, _ = selection
                    data = data[byte_range.start:byte_range.end + 1]
                yield len(data), iter((data,))

    store = Storage()
    monkeypatch.setattr(main.S3Storage, "from_environment", lambda _: store)
    staged = []
    try:
        if worker is not None:
            for key, (data, mime) in artifacts.items():
                staged.append(key)
                worker.upload(key, BytesIO(data), mime)
            # The anonymous S3 request must also deny access to the stored bytes.
            with pytest.raises(HTTPError) as rejection:
                urlopen(f"{os.environ['S3_ENDPOINT_URL']}/{os.environ['S3_BUCKET']}/{staged[0]}", timeout=5)
            with rejection.value as denied:
                assert denied.code == 403
        yield store
    finally:
        if worker is not None:
            for key in staged:
                worker.delete(key)


@pytest.fixture
def application(monkeypatch, tmp_path):
    signing_key = tmp_path / "csrf"
    signing_key.write_text("6c" * 32, encoding="utf-8")
    monkeypatch.setenv("CSRF_SECRET_FILE", str(signing_key))
    monkeypatch.setenv("CLONETUBE_ORIGIN", ORIGIN)
    if os.environ.get("TEST_PLAYBACK_S3_WORKER_SECRET_FILE"):
        assert any(
            os.environ.get("DB_HOST") == f"{project}-postgres-1"
            and os.environ.get("S3_ENDPOINT_URL") == f"http://{project}-minio-1:9000"
            for project in ("clonetube-media-acceptance", "clonetube-http-range")
        ), "Real playback fixtures require dedicated Compose services"
    else:
        monkeypatch.setattr(main.S3Storage, "from_environment", lambda _: None)
    return main.create_app()


@pytest.fixture
def engine():
    engine = create_database_engine(DatabaseSettings(os.environ).url)
    try:
        yield engine
    finally:
        engine.dispose()


def csrf(client):
    response = client.get(f"{PREFIX}/auth/csrf")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


def credentials():
    username = f"user_{uuid4().hex[:12]}"
    return {"username": f" {username.upper()}  ", "email": f" {username.upper()}@EXAMPLE.TEST ", "password": PASSWORD}


def register(client, details, tracked_users):
    response = client.post(f"{PREFIX}/auth/register", headers=csrf(client), json=details)
    assert response.status_code == 201, response.text
    actor = response.json()
    tracked_users.append(UUID(actor["id"]))
    return actor


@pytest.fixture
def tracked_users(engine):
    user_ids = []
    yield user_ids
    with engine.begin() as connection:
        for user_id in user_ids:
            connection.execute(
                text("""
                    DELETE FROM public.videos WHERE channel_id IN (
                        SELECT id FROM public.channels WHERE user_id = :id
                    )
                """),
                {"id": user_id},
            )
            connection.execute(text("DELETE FROM public.channels WHERE user_id = :id"), {"id": user_id})
            connection.execute(text("DELETE FROM public.users WHERE id = :id"), {"id": user_id})


def assert_problem(response, status, code):
    assert response.status_code == status, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json()["code"] == code
    assert set(response.json()) == {"code", "message"}


def test_account_preferences_registration_upsert_and_session_isolation(application, engine, tracked_users):
    endpoint = f"{PREFIX}/me/preferences"
    seeded = {"theme": "dark", "comment_mode": "tree", "autoplay": False, "autoplay_next": True, "playback_rate": 1.25}
    updated = seeded | {"theme": "light", "playback_rate": 2}
    first_details, second_details = credentials(), credentials()

    def login_headers(client, details, actor):
        response = client.post(
            f"{PREFIX}/auth/login", headers=csrf(client),
            json={"identifier": details["username"], "password": PASSWORD},
        )
        assert response.json() == actor
        return {"X-Preferences-Account": actor["id"]}

    with TestClient(application, base_url=ORIGIN) as browser, TestClient(application, base_url=ORIGIN) as other:
        assert_problem(browser.get(endpoint), 401, "UNAUTHENTICATED")
        assert_problem(browser.put(endpoint, headers=csrf(browser), json=updated), 401, "UNAUTHENTICATED")
        invalid_registration = browser.post(
            f"{PREFIX}/auth/register", headers=csrf(browser),
            json=first_details | {"preferences": seeded | {"volume": 20}},
        )
        assert_problem(invalid_registration, 422, "INVALID_INPUT")
        first = register(browser, first_details | {"preferences": seeded}, tracked_users)
        second = register(browser, second_details, tracked_users)
        first_guard = login_headers(browser, first_details, first)
        initial = browser.get(endpoint, headers=first_guard)
        assert initial.status_code == 200 and initial.json() == seeded
        assert initial.headers["cache-control"] == "private, no-store"
        assert_problem(browser.get(endpoint), 422, "INVALID_INPUT")
        malformed = {"X-Preferences-Account": "invalid"}
        assert_problem(browser.get(endpoint, headers=malformed), 422, "INVALID_INPUT")
        duplicated = list(first_guard.items()) * 2
        assert_problem(browser.get(endpoint, headers=duplicated), 422, "INVALID_INPUT")

        csrf_headers = csrf(browser)
        assert_problem(browser.put(endpoint, headers=first_guard, json=updated), 403, "FORBIDDEN")
        for invalid in [
            {"theme": "light"}, updated | {"comment_mode": "nested"}, updated | {"theme": None},
            updated | {"autoplay": 1}, updated | {"playback_rate": True}, updated | {"playback_rate": "1"},
            updated | {"playback_rate": 1.1}, updated | {"quality": "auto"}, updated | {"user_id": second["id"]},
        ]:
            assert_problem(browser.put(endpoint, headers=first_guard | csrf_headers, json=invalid), 422, "INVALID_INPUT")
        rejected_media_type = browser.put(endpoint, headers=first_guard | csrf_headers, content="theme=light")
        assert_problem(rejected_media_type, 415, "UNSUPPORTED_MEDIA_TYPE")
        assert browser.get(endpoint, headers=first_guard).json() == seeded

        for _ in range(2):
            result = browser.put(endpoint, headers=first_guard | csrf_headers, json=updated)
            assert result.status_code == 200 and result.json() == updated
            assert result.headers["cache-control"] == "private, no-store"
        with engine.connect() as connection:
            rows = connection.execute(
                text("SELECT user_id FROM public.user_preferences WHERE user_id IN (:first, :second)"),
                {"first": UUID(first["id"]), "second": UUID(second["id"])},
            ).scalars().all()
        assert rows == [UUID(first["id"])]

        second_guard = login_headers(browser, second_details, second)
        empty = browser.get(endpoint, headers=second_guard)
        assert empty.status_code == 200 and empty.json() is None
        assert_problem(browser.get(endpoint, headers=first_guard), 409, "CONFLICT")
        new_csrf = csrf(browser)
        assert_problem(browser.put(endpoint, headers=new_csrf | first_guard, json=seeded), 409, "CONFLICT")
        assert_problem(browser.put(endpoint, headers=csrf_headers | second_guard, json=seeded), 403, "FORBIDDEN")
        assert browser.get(endpoint, headers=second_guard).json() is None

        other_guard = login_headers(other, first_details, first)
        assert other.get(endpoint, headers=other_guard).json() == updated
        assert browser.post(f"{PREFIX}/auth/logout", headers=new_csrf).status_code == 204
        assert_problem(browser.get(endpoint, headers=second_guard), 401, "UNAUTHENTICATED")


def test_registration_rolls_back_preferences_with_account_and_channel(engine, monkeypatch):
    details = credentials()
    preferences = AccountPreferences("dark", "tree", True, False, 1.5)
    save = preferences_repository.save
    written_ids = []

    def fail_after_save(connection, user_id, snapshot):
        save(connection, user_id, snapshot)
        assert preferences_repository.get(connection, user_id) == preferences
        written_ids.append(user_id)
        raise RuntimeError("synthetic preference write interruption")

    monkeypatch.setattr(preferences_repository, "save", fail_after_save)
    with pytest.raises(RuntimeError, match="preference write interruption"):
        service.register(engine, **details, preferences=preferences)
    user_id, = written_ids
    with engine.connect() as connection:
        remaining = connection.execute(
            text("""
                SELECT EXISTS (SELECT 1 FROM public.users WHERE id = :id)
                    OR EXISTS (SELECT 1 FROM public.channels WHERE user_id = :id)
                    OR EXISTS (SELECT 1 FROM public.user_preferences WHERE user_id = :id)
            """), {"id": user_id},
        ).scalar_one()
    assert remaining is False


def test_registration_session_rotation_current_role_and_logout(application, engine, tracked_users):
    details = credentials()
    login_data = {"identifier": details["email"], "password": PASSWORD}
    client_transport = dict(base_url=ORIGIN)
    with TestClient(application, **client_transport) as client:
        assert_problem(client.get(f"{PREFIX}/me"), 401, "UNAUTHENTICATED")
        anonymous_csrf = csrf(client)
        response = client.post(f"{PREFIX}/auth/register", headers=anonymous_csrf, json=details | {"role": "ADMIN"})
        assert_problem(response, 422, "INVALID_INPUT")

        actor = register(client, details, tracked_users)
        assert set(actor) == {"id", "username", "role", "channel_id"}
        assert actor["role"] == "USER"
        with engine.connect() as connection:
            account = connection.execute(
                text("""
                    SELECT u.email, u.password_hash, c.id AS channel_id, c.display_name
                    FROM public.users u JOIN public.channels c ON c.user_id=u.id
                    WHERE u.id=:id
                """),
                {"id": tracked_users[-1]},
            ).mappings().one()
        assert account["email"] == details["email"].strip().lower()
        assert account["display_name"] == details["username"].strip().lower()
        assert str(account["channel_id"]) == actor["channel_id"]
        assert account["password_hash"].startswith("$argon2id$")
        assert "yc_session" not in client.cookies

        for duplicate in [details | {"username": "other_user"}, details | {"email": "different@example.test"}]:
            duplicate_response = client.post(f"{PREFIX}/auth/register", headers=csrf(client), json=duplicate)
            assert_problem(duplicate_response, 409, "CONFLICT")

        actual_failure = client.post(f"{PREFIX}/auth/login", headers=csrf(client), json=login_data | {"password": PASSWORD.strip()})
        missing_account = client.post(f"{PREFIX}/auth/login", headers=csrf(client), json=login_data | {"identifier": "missing@example.test"})
        assert_problem(actual_failure, 401, "UNAUTHENTICATED")
        assert actual_failure.json() == missing_account.json()
        login = client.post(f"{PREFIX}/auth/login", headers=csrf(client), json=login_data)
        assert login.status_code == 200, login.text
        assert login.json() == actor
        set_cookies = login.headers.get_list("set-cookie")
        session_cookie = next(cookie for cookie in set_cookies if cookie.startswith("yc_session="))
        assert "HttpOnly" in session_cookie and "Path=/" in session_cookie and "SameSite=lax" in session_cookie
        assert "Max-Age=604800" in session_cookie and "Domain=" not in session_cookie
        assert "yc_csrf" not in client.cookies and "yc_pre" not in client.cookies
        old_token = client.cookies["yc_session"]
        with engine.connect() as connection:
            stored = connection.execute(
                text("SELECT token_hash, extract(epoch from (expires_at - created_at)) FROM public.sessions WHERE user_id=:id"),
                {"id": tracked_users[-1]},
            ).one()
        assert stored == (security.token_hash(old_token), 604800)

        username_login = client.post(
            f"{PREFIX}/auth/login", headers=csrf(client),
            json=login_data | {"identifier": details["username"]},
        )
        assert username_login.json() == actor
        new_token = client.cookies["yc_session"]
        assert old_token != new_token
        assert_problem(client.get(f"{PREFIX}/me", headers={"Cookie": f"yc_session={old_token}"}), 401, "UNAUTHENTICATED")
        with engine.begin() as connection:
            connection.execute(text("UPDATE public.users SET role='MODERATOR' WHERE id=:id"), {"id": tracked_users[-1]})
        assert client.get(f"{PREFIX}/me").json() == actor | {"role": "MODERATOR"}

        token_headers = csrf(client)
        csrf_token = token_headers["X-CSRF-Token"]
        duplicate_csrf = f"yc_session={new_token}; yc_csrf={csrf_token}; yc_csrf={csrf_token}"
        assert client.get(f"{PREFIX}/me", headers={"Cookie": duplicate_csrf}).status_code == 200
        assert client.get(f"{PREFIX}/me/videos", headers={"Cookie": duplicate_csrf}).status_code == 200
        assert_problem(
            client.post(f"{PREFIX}/auth/logout", headers=token_headers | {"Cookie": duplicate_csrf}),
            403, "FORBIDDEN",
        )
        duplicate_session = f"yc_session={new_token}; yc_session={new_token}"
        assert_problem(
            client.get(f"{PREFIX}/me", headers={"Cookie": duplicate_session}),
            401, "UNAUTHENTICATED",
        )
        blocked = client.post(f"{PREFIX}/auth/logout", headers=token_headers | {"Origin": "null"})
        assert_problem(blocked, 403, "FORBIDDEN")
        assert client.get(f"{PREFIX}/me").status_code == 200
        logout = client.post(f"{PREFIX}/auth/logout", headers=token_headers)
        assert logout.status_code == 204 and not logout.content
        assert all("Max-Age=0" in cookie for cookie in logout.headers.get_list("set-cookie"))
        assert len(logout.headers.get_list("set-cookie")) == 3
        assert_problem(client.get(f"{PREFIX}/me", headers={"Cookie": f"yc_session={new_token}"}), 401, "UNAUTHENTICATED")
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT count(*) FROM public.sessions WHERE user_id=:id"), {"id": tracked_users[-1]},
            ).scalar_one() == 0


def test_origin_and_csrf_precede_registration(application):
    with TestClient(application, base_url=ORIGIN) as client:
        details = credentials()
        token = csrf(client)["X-CSRF-Token"]
        for headers in [
            {"X-CSRF-Token": token},
            {"Origin": "https://example.test", "X-CSRF-Token": token},
            {"Origin": ORIGIN},
            {"Origin": ORIGIN, "X-CSRF-Token": token[:-1]},
            [("Origin", ORIGIN), ("Origin", ORIGIN), ("X-CSRF-Token", token)],
            {"Origin": ORIGIN, "X-CSRF-Token": token, "Cookie": f"yc_pre=x; yc_pre=x; yc_csrf={token}"},
        ]:
            assert_problem(client.post(f"{PREFIX}/auth/register", json=details, headers=headers), 403, "FORBIDDEN")

        with TestClient(main.create_app(), base_url=ORIGIN) as another:
            csrf(another)
            other_preauth = another.cookies["yc_pre"]
            assert_problem(another.post(
                f"{PREFIX}/auth/register",
                json=details,
                headers={
                    "Origin": ORIGIN, "X-CSRF-Token": token,
                    "Cookie": f"yc_pre={other_preauth}; yc_csrf={token}",
                },
            ), 403, "FORBIDDEN")
        assert_problem(client.post(
            f"{PREFIX}/auth/register", headers={"Origin": ORIGIN, "X-CSRF-Token": token},
            content=b"ordinary form",
        ), 415, "UNSUPPORTED_MEDIA_TYPE")


def test_csrf_reissue_discards_ambiguous_guest_cookies(application):
    with TestClient(application, base_url=ORIGIN) as client:
        csrf(client)
        first = client.cookies["yc_pre"]
        duplicate_preauth = f"yc_pre={first}; yc_pre={first}"
        response = client.get(f"{PREFIX}/auth/csrf", headers={"Cookie": duplicate_preauth})
        assert response.status_code == 200
        assert client.cookies["yc_pre"] != first


def test_account_and_channel_rollback_when_channel_insert_fails(engine, monkeypatch):
    details = credentials()
    username = details["username"].strip().lower()
    original_create = accounts.create_account

    def fail_after_insert(connection, **values):
        original_create(connection, **values)
        raise RuntimeError("synthetic transaction interruption")

    monkeypatch.setattr(accounts, "create_account", fail_after_insert)
    with pytest.raises(RuntimeError, match="interruption"):
        service.register(engine, **details)
    with engine.connect() as connection:
        assert not connection.execute(
            text("SELECT 1 FROM public.users WHERE username=:username"), {"username": username},
        ).first()
        assert not connection.execute(
            text("SELECT 1 FROM public.channels WHERE display_name=:username"), {"username": username},
        ).first()


def test_studio_ownership_status_cursor_and_card_limits(application, engine, tracked_users):
    with TestClient(application, base_url=ORIGIN) as client:
        owner = credentials()
        register(client, owner, tracked_users)
        assert client.post(
            f"{PREFIX}/auth/login", headers=csrf(client),
            json={"identifier": owner["username"], "password": PASSWORD},
        ).status_code == 200
        owner_headers = csrf(client)
        endpoint = f"{PREFIX}/me/videos"
        invalid = client.post(endpoint, headers=owner_headers, json={"title": " \t ", "visibility": "PRIVATE"})
        assert_problem(invalid, 422, "INVALID_INPUT")
        first = client.post(endpoint, headers=owner_headers, json={"title": "First", "visibility": "PRIVATE"})
        second = client.post(endpoint, headers=owner_headers, json={
            "title": "Second", "visibility": "PUBLIC", "description": "A description",
        })
        assert first.status_code == second.status_code == 201, (first.text, second.text)
        assert set(first.json()) == set(videos.STUDIO_FIELDS)
        assert first.json()["status"] == "UPLOADING" and first.json()["failure_code"] is None
        assert first.json()["description"] == ""
        assert second.json()["description"] == "A description"
        blocked = client.post(endpoint, headers=owner_headers, json={"title": "Third", "visibility": "PRIVATE"})
        assert_problem(blocked, 429, "RATE_LIMITED")
        assert 1 <= int(blocked.headers["retry-after"]) <= 900

        page = client.get(f"{endpoint}?limit=1").json()
        assert page["items"] == [second.json()]
        last = client.get(endpoint, params={"limit": 1, "cursor": page["next_cursor"]}).json()
        assert last == {"items": [first.json()], "next_cursor": None}
        video_url = f"{endpoint}/{first.json()['id']}"
        assert client.get(video_url).json() == first.json()
        assert_problem(client.get(f"{endpoint}/not-a-uuid"), 422, "INVALID_INPUT")

        viewer = credentials()
        with TestClient(main.create_app(), base_url=ORIGIN) as outsider:
            register(outsider, viewer, tracked_users)
            with engine.begin() as connection:
                connection.execute(text("UPDATE public.users SET role='ADMIN' WHERE id=:id"), {"id": tracked_users[-1]})
            outsider_login = outsider.post(
                f"{PREFIX}/auth/login", headers=csrf(outsider),
                json={"identifier": viewer["username"], "password": PASSWORD},
            )
            assert outsider_login.json()["role"] == "ADMIN"
            invisible = outsider.get(video_url)
            assert_problem(invisible, 404, "NOT_FOUND")
            assert invisible.json() == outsider.get(f"{endpoint}/{uuid4()}").json()
            assert outsider.get(endpoint).json() == {"items": [], "next_cursor": None}
            assert_problem(outsider.get(endpoint, params={"cursor": page["next_cursor"]}), 422, "INVALID_INPUT")

        with engine.begin() as connection:
            owned_video = videos.lock_owned_video(connection, UUID(first.json()["id"]), tracked_users[0])
            assert owned_video["upload_expires_at"] > owned_video["created_at"]
            assert videos.get_watchable_video(connection, UUID(first.json()["id"]), tracked_users[0]) is None
            assert videos.lock_owned_video(connection, UUID(first.json()["id"]), tracked_users[1]) is None
            connection.execute(text("""
                UPDATE public.videos SET status='FAILED', upload_expires_at=NULL, failure_code='UPLOAD_EXPIRED',
                        moderation='HIDDEN'
                WHERE id=:id
            """), {"id": owned_video["id"]})
        failed = client.get(video_url).json()
        assert (failed["status"], failed["failure_code"], failed["moderation"]) == ("FAILED", "UPLOAD_EXPIRED", "HIDDEN")


def test_bootstrap_is_atomic_repeatable_and_rejects_conflicting_manifest(engine, tracked_users, monkeypatch):
    bootstrap.check_empty(engine)
    demo_accounts = []
    for role in ("ADMIN", "MODERATOR", "USER"):
        demo_id = uuid4()
        tracked_users.append(demo_id)
        demo_accounts.append(bootstrap.Account(
            id=demo_id, username=f"demo_{role.lower()}", email=f"{role.lower()}@example.test",
            role=role, password=f"{PASSWORD} {role}",
        ))
    manifest = bootstrap.Manifest(profile="demo", accounts=demo_accounts)

    original_hash = bootstrap.hash_password

    def fail_second_hash(password):
        if password.endswith("MODERATOR"):
            raise RuntimeError("synthetic bootstrap interruption")
        return original_hash(password)

    with monkeypatch.context() as patch:
        patch.setattr(bootstrap, "hash_password", fail_second_hash)
        with pytest.raises(RuntimeError, match="interruption"):
            bootstrap.apply_manifest(engine, manifest, "demo")
    bootstrap.check_empty(engine)
    bootstrap.apply_manifest(engine, manifest, "demo")
    with pytest.raises(bootstrap.BootstrapError, match="Restore"):
        bootstrap.check_empty(engine)
    with pytest.raises(bootstrap.BootstrapError, match="profile"):
        bootstrap.apply_manifest(engine, manifest, "production")

    for demo_user in demo_accounts:
        actor, _ = service.login(engine, demo_user.username, demo_user.password, None)
        assert actor.id == demo_user.id and actor.role == demo_user.role

    moderator = demo_accounts[1]
    replacement_hash = security.hash_password("separate synthetic password")
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE public.users SET role='USER', password_hash=:password_hash WHERE id=:id"),
            {"id": moderator.id, "password_hash": replacement_hash},
        )
    bootstrap.apply_manifest(engine, manifest, "demo")
    with engine.connect() as connection:
        persisted = connection.execute(
            text("SELECT role, password_hash FROM public.users WHERE id=:id"), {"id": moderator.id},
        ).one()
    assert persisted == ("USER", replacement_hash)

    foreign_account = demo_accounts[0].model_copy(update={"id": uuid4()})
    conflict = manifest.model_copy(update={"accounts": [foreign_account, *demo_accounts[1:]]})
    with pytest.raises(bootstrap.BootstrapError, match="conflicts"):
        bootstrap.apply_manifest(engine, conflict, "demo")
