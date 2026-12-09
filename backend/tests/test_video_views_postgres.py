"""View registration against a dedicated PostgreSQL database migrated to head."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from queue import Queue
from threading import Barrier
from time import monotonic, sleep, time
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.auth import http as auth_http
from app.demo.view_history import HISTORICAL_VIEWS, seed_view_history
from app.videos.management import set_grant
from app.videos.views import ViewResult, ViewUnavailable, purge_expired_views, register_view, view_threshold
from test_auth_postgres import ORIGIN, application, assert_problem, csrf, engine, tracked_users
from test_social_postgres import browser, social


def video_id(path):
    return UUID(path.rsplit("/", 1)[-1])


def get_count(connection, video):
    return connection.execute(text("SELECT views_count FROM public.videos WHERE id = :id"), {"id": video}).scalar_one()


@pytest.mark.parametrize(("duration", "threshold"), [(1, 1), (4200, 2100), (4201, 2101), (59_999, 30_000),
                                                     (60_000, 30_000), (180_000, 30_000)])
def test_threshold_rounds_up_and_caps_at_thirty_seconds(duration, threshold):
    assert view_threshold(duration) == threshold


def test_guest_proof_retry_and_authenticated_privacy(application, social, engine):
    ((owner, owner_token), (viewer, viewer_token), (other, other_token)), (public, private) = social
    with (
        TestClient(application, base_url=ORIGIN) as guest,
        browser(application, owner_token) as author,
        browser(application, viewer_token) as recipient,
        browser(application, other_token) as outsider,
    ):
        public_views, private_views = public + "/views", private + "/views"
        guest_headers = csrf(guest)
        assert csrf(guest) == guest_headers  # A second tab can request CSRF without invalidating the first.
        for invalid in (
            {"played_ms": True}, {"played_ms": "2100"}, {"played_ms": 30_001},
            {"played_ms": 2100, "viewer_id": str(owner.id)}, {"played_ms": 2100, "views_count": 123},
        ):
            assert_problem(guest.post(public_views, headers=guest_headers, json=invalid), 422, "INVALID_INPUT")

        def post(client, route, headers, played_ms=2100):
            return client.post(route, headers=headers, json={"played_ms": played_ms})

        assert_problem(post(guest, public_views, {}), 403, "FORBIDDEN")
        assert_problem(post(guest, public_views, guest_headers | {"Origin": "http://different.test"}), 403, "FORBIDDEN")
        assert_problem(post(guest, public_views, guest_headers, 2099), 422, "INVALID_INPUT")
        assert_problem(post(guest, private_views, guest_headers), 404, "NOT_FOUND")
        assert "yc_viewer" not in guest.cookies

        issued = post(guest, public_views, guest_headers)
        assert_problem(issued, 409, "CONFLICT")
        for attribute in ("HttpOnly", "SameSite=lax", "Path=/", "Max-Age=2592000"):
            assert attribute in issued.headers["set-cookie"]
        assert "Domain=" not in issued.headers["set-cookie"]
        assert guest.get(public).json()["views_count"] == "0"
        assert post(guest, public_views, guest_headers).json() == {"counted": True, "views_count": "1"}
        assert post(guest, public_views, guest_headers).json() == {"counted": False, "views_count": "1"}

        # Switching the same browser to a session uses its account identity.
        auth_guest = guest.cookies.get("yc_viewer")
        author.cookies.set("yc_viewer", auth_guest)
        author_headers, recipient_headers = csrf(author), csrf(recipient)
        assert post(author, public_views, author_headers).json() == {"counted": True, "views_count": "2"}
        assert post(author, private_views, author_headers).json() == {"counted": True, "views_count": "1"}
        outsider_headers = csrf(outsider)
        denied = post(outsider, private_views, outsider_headers)
        assert_problem(denied, 404, "NOT_FOUND")
        assert denied.json() == post(guest, private_views, guest_headers).json()

        with engine.begin() as connection:
            set_grant(connection, video_id(private), owner.id, viewer.username, grant=True)
        assert post(recipient, private_views, recipient_headers).json() == {"counted": True, "views_count": "2"}
        with engine.begin() as connection:
            set_grant(connection, video_id(private), owner.id, viewer.username, grant=False)
            connection.execute(text("UPDATE public.videos SET moderation = 'HIDDEN' WHERE id = :id"),
                               {"id": video_id(public)})
        assert_problem(post(recipient, private_views, recipient_headers), 404, "NOT_FOUND")
        assert_problem(post(author, public_views, author_headers), 404, "NOT_FOUND")
        assert_problem(post(guest, public_views, guest_headers), 404, "NOT_FOUND")
        assert author.get(private).json()["views_count"] == "2"

        with engine.begin() as connection:
            set_grant(connection, video_id(private), owner.id, other.username, grant=True)
            connection.execute(text("UPDATE public.videos SET duration_ms = 180000 WHERE id = :id"),
                               {"id": video_id(private)})
        assert_problem(post(outsider, private_views, outsider_headers, 29999), 422, "INVALID_INPUT")
        assert post(outsider, private_views, outsider_headers, 30_000).json() == {"counted": True, "views_count": "3"}


def test_parallel_guest_bootstrap_converges_on_the_same_cookie(application, social):
    _, (public, _) = social
    nonce = uuid4().hex
    with TestClient(application, base_url=ORIGIN) as first, TestClient(application, base_url=ORIGIN) as second:
        def headers(client, nonce):
            return csrf(client) | {"X-View-Bootstrap": nonce}
        url, input_data = public + "/views", {"played_ms": 2100}
        first_headers, second_headers = headers(first, nonce), headers(second, nonce)
        cookie_only = first_headers | {"X-View-Bootstrap": "cookie-only"}
        challenge = first.post(url, headers=cookie_only, json=input_data)
        assert_problem(challenge, 409, "CONFLICT")
        assert "set-cookie" not in challenge.headers
        assert first.post(url, headers=first_headers, json=input_data).status_code == 409
        assert second.post(url, headers=second_headers, json=input_data).status_code == 409
        assert first.cookies.get("yc_viewer") == second.cookies.get("yc_viewer")
        assert second.post(url, headers=second_headers, json=input_data).json() == {"counted": True, "views_count": "1"}
        assert first.post(url, headers=cookie_only, json=input_data).json() == {"counted": False, "views_count": "1"}


def test_csrf_reuses_valid_cookie_and_refreshes_token_near_expiry(application, monkeypatch):
    now = int(time())
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(auth_http, "time", clock)
    with TestClient(application, base_url=ORIGIN) as guest:
        old = csrf(guest)
        assert csrf(guest) == old
        now += 30 * 60 - 5
        fresh = csrf(guest)
        assert fresh != old
        assert csrf(guest) == fresh


def test_window_uses_only_last_accepted_view_and_purge_preserves_total(engine, social):
    _, (public, _) = social
    first = datetime(2026, 12, 1, tzinfo=timezone.utc)
    day = timedelta(hours=24)
    video = video_id(public)
    one, two = b"a" * 32, b"b" * 32
    with engine.begin() as connection:
        assert register_view(connection, video, None, one, 2100, now=first) == ViewResult(True, "1")
    with engine.begin() as connection:
        assert register_view(connection, video, None, one, 2100, now=first + day - timedelta(microseconds=1)) == (
            ViewResult(False, "1")
        )
        assert register_view(connection, video, None, one, 2100, now=first + day) == ViewResult(True, "2")
        assert register_view(connection, video, None, two, 2100, now=first + day) == ViewResult(True, "3")
        # A savepoint rollback demonstrates that deduplication and increment share a transaction.
        trial = connection.begin_nested()
        assert register_view(connection, video, None, b"c" * 32, 2100, now=first + day) == ViewResult(True, "4")
        trial.rollback()
        assert get_count(connection, video) == 3
        assert register_view(connection, video, None, b"c" * 32, 2100, now=first + day) == ViewResult(True, "4")
        purge_expired_views(connection, now=first + 3 * day + timedelta(seconds=1))
        assert connection.execute(
            text("SELECT COUNT(*) FROM public.video_views WHERE video_id = :id"), {"id": video},
        ).scalar_one() == 0
        assert get_count(connection, video) == 4


def test_concurrent_requests_for_equal_and_distinct_viewers(engine, social):
    _, (public, _) = social
    video = video_id(public)
    requests = [bytes([number]) * 32 for number in [1, 1, 1, 1, 2, 2, 3, 4]]
    start = Barrier(len(requests))
    instant = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def call(guest):
        start.wait(timeout=10)
        with engine.begin() as connection:
            return register_view(connection, video, None, guest, 2100, now=instant)

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        results = list(pool.map(call, requests))
    assert sorted(result.views_count for result in results if result.counted) == ["1", "2", "3", "4"]
    with engine.connect() as connection:
        assert get_count(connection, video) == 4
        assert connection.execute(
            text("SELECT count(*) FROM public.video_views WHERE video_id = :id"), {"id": video},
        ).scalar_one() == 4


def test_in_flight_revocation_is_visible_after_waiting_for_the_video_lock(engine, social):
    ((owner, _), (viewer, _), _), (_, private) = social
    video = video_id(private)
    with engine.begin() as connection:
        set_grant(connection, video, owner.id, viewer.username, grant=True)

    process = Queue()

    def register():
        with engine.begin() as connection:
            process.put(connection.execute(text("SELECT pg_backend_pid()")).scalar_one())
            return register_view(connection, video, viewer.id, None, 2100)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with engine.begin() as revocation:
            set_grant(revocation, video, owner.id, viewer.username, grant=False)
            pending = pool.submit(register)
            pid = process.get(timeout=5)
            deadline = monotonic() + 5
            blocked = False
            while monotonic() < deadline:
                blocked = revocation.execute(
                    text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": pid},
                ).scalar_one()
                if blocked or pending.done():
                    break
                sleep(0.01)
        assert blocked
        with pytest.raises(ViewUnavailable):
            pending.result(timeout=5)
    with engine.connect() as connection:
        assert get_count(connection, video) == 0


def test_demo_seed_adds_history_once_and_preserves_earned_views(engine, social):
    ((owner, _), _, _), (public, _) = social
    video = video_id(public)
    key = "dettifoss"
    with engine.begin() as connection:
        register_view(connection, video, owner.id, None, 2100)
        connection.execute(text("""
            INSERT INTO clonetube_demo.thumbnails (video_id, source_sha, jpeg) VALUES (:id, :sha, :jpeg)
        """), {"id": video, "sha": "a" * 64, "jpeg": b"a"})
        seed_view_history(connection, key, video, owner.id)
        assert get_count(connection, video) == HISTORICAL_VIEWS[key] + 1
        register_view(connection, video, None, b"b" * 32, 2100)
    with engine.begin() as connection:
        seed_view_history(connection, key, video, owner.id)
        assert get_count(connection, video) == HISTORICAL_VIEWS[key] + 2
        assert connection.execute(
            text("SELECT count(*) FROM public.video_views WHERE video_id = :id"), {"id": video},
        ).scalar_one() == 2
