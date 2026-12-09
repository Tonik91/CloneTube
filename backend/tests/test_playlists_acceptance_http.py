"""Independent socket-level acceptance on a disposable CloneTube PostgreSQL/MinIO installation.

Run with python -m tests.test_playlists_acceptance_http, CLONETUBE_PLAYLIST_QA_URL, CLONETUBE_PLAYLIST_QA_ORIGIN,
CLONETUBE_PLAYLIST_QA_ISOLATED=1 and the database-owner settings. Pass
--browser-state and --artifacts together to seed the separate browser scenario.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
from secrets import token_hex
from threading import Barrier, Event
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import UUID, uuid4


PROBLEM_CODES = {
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "INVALID_INPUT",
}
PLAYLIST_FIELDS = {"id", "channel_id", "title", "description", "visibility", "created_at"}
CARD_FIELDS = {
    "id", "channel_id", "channel_name", "channel_username", "title", "visibility",
    "duration_ms", "views_count", "thumbnail_url", "created_at",
}


class Client:
    def __init__(self, url, origin):
        self.url = url
        self.origin = origin
        self.cookies = CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.cookies))
        self.token = None

    def request(self, path, method="GET", status=200, data=None, *, csrf=True, origin=True):
        route = path if path == "/openapi.json" else "/api/v1" + path
        headers = {}
        if method != "GET":
            if origin:
                headers["Origin"] = self.origin if origin is True else origin
            if csrf:
                if self.token is None:
                    self.token = self.request("/auth/csrf")["csrf_token"]
                headers["X-CSRF-Token"] = self.token
        if isinstance(data, dict):
            data = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        request = Request(self.url + route, data=data, headers=headers, method=method)
        try:
            response = self.opener.open(request, timeout=12)
        except HTTPError as http_error:
            response = http_error
        with response:
            body = response.read()
            assert response.status == status, (method, path, status, response.status, body[:500])
            if route.startswith("/api/v1"):
                assert response.headers.get("Cache-Control") == "private, no-store", (method, path)
            if status == 204:
                assert body == b"", (method, path)
                return None
            if response.headers.get_content_type() != "application/json":
                return body
            payload = json.loads(body)
            if status in PROBLEM_CODES:
                assert set(payload) == {"code", "message"}, (method, path, payload)
                assert payload["code"] == PROBLEM_CODES[status]
            return payload

    def register(self):
        username, password = "qa_" + token_hex(7), token_hex(16)
        self.request("/auth/register", "POST", 201, {
            "email": f"{username}@example.test", "username": username, "password": password,
        })
        credential = {"username": username, "password": password}
        return self.login(credential), credential

    def login(self, credential):
        user = self.request("/auth/login", "POST", 200, {
            "identifier": credential["username"], "password": credential["password"],
        })
        self.token = self.request("/auth/csrf")["csrf_token"]
        assert self.request("/me") == user
        return user

    def create_playlist(self, title, visibility="PUBLIC"):
        playlist = self.request("/playlists", "POST", 201, {"title": title, "visibility": visibility})
        assert set(playlist) == PLAYLIST_FIELDS and playlist["description"] == ""
        return f"/playlists/{playlist['id']}"

    def items(self, playlist, **query):
        page = self.request(playlist + "/items" + ("?" + urlencode(query) if query else ""))
        assert set(page) == {"items", "next_cursor"}
        for item in page["items"]:
            assert set(item) == CARD_FIELDS
        return [item["id"] for item in page["items"]], page["next_cursor"]


def seed_video(client, engine, title, visibility="PUBLIC", artifacts=None):
    from sqlalchemy import text

    from app.media.queue import Variant

    result = client.request("/me/videos", "POST", 201, {"title": title, "visibility": visibility})
    video_id, token = UUID(result["id"]), uuid4()
    if artifacts is not None:
        from app.media.artifacts import artifact_directory, inspect_artifacts, read_artifact
        from app.media.storage import S3Storage

        storage = S3Storage.from_environment(os.environ)
        with artifact_directory(artifacts) as root:
            assets = inspect_artifacts(root)
            for asset in assets.files:
                with read_artifact(root, asset.name) as (stream, _):
                    storage.upload(f"attempts/{video_id}/{token}/{asset.name}", stream, asset.content_type)
        duration, variants = assets.duration_ms, assets.variants
    else:
        duration, variants = 7319, [Variant("320x240", 320, 240, 100000, 2)]
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE public.videos
            SET status = 'READY', upload_expires_at = NULL, source_bytes = 4096,
                published_token = :token, duration_ms = :duration
            WHERE id = :id
        """), {"token": token, "duration": duration, "id": video_id})
        conn.execute(text("""
            INSERT INTO public.video_variants (video_id, label, width, height, bandwidth_bps, segment_count)
            VALUES (:id, :label, :width, :height, :bandwidth, :segments)
        """), [
            {"id": video_id, "label": variant.label, "width": variant.width, "height": variant.height,
             "bandwidth": variant.bandwidth_bps, "segments": variant.segment_count}
            for variant in variants
        ])
    return str(video_id)


def check_routes(guest):
    schema = guest.request("/openapi.json")
    expected = {
        ("/channels/{username}/playlists", "get", "listPlaylists"),
        ("/playlists", "post", "createPlaylist"),
        ("/playlists/{playlist_id}", "get", "getPlaylist"),
        ("/playlists/{playlist_id}", "patch", "updatePlaylist"),
        ("/playlists/{playlist_id}", "delete", "deletePlaylist"),
        ("/playlists/{playlist_id}/items", "get", "listItems"),
        ("/playlists/{playlist_id}/items/{video_id}", "put", "addItem"),
        ("/playlists/{playlist_id}/items/{video_id}", "delete", "removeItem"),
        ("/playlists/{playlist_id}/items/{video_id}/position", "put", "moveItem"),
        ("/playlists/{playlist_id}/unavailable-items", "delete", "clearUnavailableItems"),
    }
    assert schema["info"]["version"] == "0.3.1"
    actual = {
        (path.removeprefix("/api/v1"), method, operation["operationId"])
        for path, methods in schema["paths"].items()
        for method, operation in methods.items()
        if isinstance(operation, dict) and "playlists" in operation.get("tags", ())
    }
    assert actual == expected, (expected - actual, actual - expected)


def check_identity(owner, owner_account, viewer, staff, guest, public, private):
    assert owner.request(private)["visibility"] == "PRIVATE"
    assert guest.request(public)["visibility"] == "PUBLIC"
    absent = guest.request(f"/playlists/{uuid4()}", status=404)
    for actor in (guest, viewer, *staff):
        assert actor.request(private, status=404) == absent
        assert actor.request(private + "/items", status=404) == absent
    for actor in (viewer, *staff):
        other = f"/playlists/{uuid4()}"
        for method, suffix, data in (
            ("PATCH", "", {"title": "forbidden"}),
            ("DELETE", "", None),
            ("PUT", f"/items/{uuid4()}", None),
            ("DELETE", f"/items/{uuid4()}", None),
            ("PUT", f"/items/{uuid4()}/position", {"before_video_id": None}),
            ("DELETE", "/unavailable-items", None),
        ):
            assert actor.request(public + suffix, method, 404, data) == (
                actor.request(other + suffix, method, 404, data)
            )
    catalog = f"/channels/{owner_account['username']}/playlists"
    expected_public = public.rsplit("/", 1)[-1]
    expected_private = private.rsplit("/", 1)[-1]
    assert [item["id"] for item in guest.request(catalog)["items"]] == [expected_public]
    assert [item["id"] for item in viewer.request(catalog)["items"]] == [expected_public]
    assert [item["id"] for item in staff[0].request(catalog)["items"]] == [expected_public]
    first = owner.request(catalog + "?limit=1")
    assert [item["id"] for item in first["items"]] == [expected_private]
    second = owner.request(catalog + "?" + urlencode({"limit": 1, "cursor": first["next_cursor"]}))
    assert [item["id"] for item in second["items"]] == [expected_public]
    assert second["next_cursor"] is None
    guest.request("/channels/missing_qa_channel/playlists", status=404)
    guest.request(catalog + "?limit=101", status=422)
    for invalid in ({}, {"title": None}, {"title": "  "}, {"description": None}, {"extra": "field"}):
        owner.request(public, "PATCH", 422, invalid)
    patch = {"title": "Переименовано", "description": "Описание QA", "visibility": "PRIVATE"}
    updated = owner.request(public, "PATCH", 200, patch)
    assert set(updated) == PLAYLIST_FIELDS
    assert {key: updated[key] for key in patch} == patch
    assert guest.request(public, status=404) == absent
    assert guest.request(catalog)["items"] == []
    owner.request(public, "PATCH", 200, {"visibility": "PUBLIC"})
    assert guest.request(public)["title"] == patch["title"]


def check_mutation_security(owner, guest, playlist, video):
    item = playlist + "/items/" + video
    for method, path, data in (
        ("POST", "/playlists", {"title": "Forbidden", "visibility": "PUBLIC"}),
        ("PATCH", playlist, {"title": "Forbidden"}),
        ("DELETE", playlist, None),
        ("PUT", item, None),
        ("DELETE", item, None),
        ("PUT", item + "/position", {"before_video_id": None}),
        ("DELETE", playlist + "/unavailable-items", None),
    ):
        guest.request(path, method, 401, data)
        owner.request(path, method, 403, data, csrf=False)
        owner.request(path, method, 403, data, origin=False)
        owner.request(path, method, 403, data, origin="https://example.test")
    owner.request("/playlists", "POST", 415, b"not json")
    owner.request(playlist + "/items/" + video + "/position", "PUT", 415, b"not json")
    print("PASS all seven mutating operations require session, CSRF and exact Origin", flush=True)


def check_privacy(engine, owner, author, owner_account, viewer, viewer_account, staff, guest):
    from sqlalchemy import text

    from app.media.maintenance import Maintenance
    from app.media.storage import S3Storage

    left = seed_video(owner, engine, "Visible first")
    middle = seed_video(author, engine, "Private title and thumbnail")
    right = seed_video(owner, engine, "Visible last")
    ready = seed_video(author, engine, "Hidden by moderation")
    playlist = owner.create_playlist("Privacy")
    item = lambda video: f"{playlist}/items/{video}"
    for video in (left, middle, right, ready):
        owner.request(item(video), "PUT", 204)

    studio = f"/me/videos/{middle}"
    author.request(studio, "PATCH", 200, {"visibility": "PRIVATE"})
    with engine.begin() as conn:
        conn.execute(text("UPDATE public.videos SET moderation = 'HIDDEN' WHERE id = :id"), {"id": UUID(ready)})

    base, owner_cursor = owner.items(playlist, limit=1)
    assert base == [left] and owner_cursor
    absent = owner.request(item(str(uuid4())), "PUT", 404)
    for video in (middle, ready):
        assert owner.request(item(video), "PUT", 404) == absent
        assert owner.request(item(left) + "/position", "PUT", 404, {"before_video_id": video}) == absent
        assert owner.request(item(video) + "/position", "PUT", 404, {"before_video_id": None}) == absent
    for client in (guest, owner, viewer, *staff):
        assert client.items(playlist, limit=1)[0] == [left]
        cursor = client.items(playlist, limit=1)[1]
        assert cursor
        assert client.items(playlist, limit=1, cursor=cursor) == ([right], None)
        assert client.items(playlist) == ([left, right], None)
        assert set(client.request(playlist)) == PLAYLIST_FIELDS
        assert client.request(f"/videos/{middle}/thumbnail.jpg", status=404) == absent
        assert client.request(f"/videos/{ready}/thumbnail.jpg", status=404) == absent

    viewer_grant = f"{studio}/grants/{viewer_account['username']}"
    owner_grant = f"{studio}/grants/{owner_account['username']}"
    guest_cursor = guest.items(playlist, limit=1)[1]
    viewer_cursor = viewer.items(playlist, limit=1)[1]
    viewer.request(playlist + "/items?" + urlencode({"cursor": guest_cursor}), status=422)
    author.request(viewer_grant, "PUT", 204)
    assert viewer.items(playlist) == ([left, middle, right], None)
    viewer.request(playlist + "/items?" + urlencode({"cursor": viewer_cursor}), status=409)
    assert guest.items(playlist, limit=1, cursor=guest_cursor) == ([right], None)
    author.request(owner_grant, "PUT", 204)
    assert owner.items(playlist) == ([left, middle, right], None)
    owner.request(playlist + "/items?" + urlencode({"cursor": owner_cursor}), status=409)
    owner.request(item(middle), "PUT", 204)
    assert owner.items(playlist) == ([left, middle, right], None)
    author.request(viewer_grant, "DELETE", 204)
    author.request(owner_grant, "DELETE", 204)
    assert viewer.items(playlist) == ([left, right], None)
    assert owner.items(playlist) == ([left, right], None)

    for video in (middle, str(uuid4()), middle):
        owner.request(item(video), "DELETE", 204)
    owner.request(playlist + "/unavailable-items", "DELETE", 204)
    owner.request(playlist + "/unavailable-items", "DELETE", 204)
    with engine.begin() as conn:
        conn.execute(text("UPDATE public.videos SET moderation = 'VISIBLE' WHERE id = :id"), {"id": UUID(ready)})
    assert owner.items(playlist) == ([left, right], None), "clear must remove the hidden link"

    owner.request(item(ready), "PUT", 204)
    before_delete = guest.items(playlist, limit=1)[1]
    author.request(f"/me/videos/{ready}", "DELETE", 204)
    guest.request(playlist + "/items?" + urlencode({"cursor": before_delete}), status=409)
    assert owner.items(playlist) == ([left, right], None)
    assert owner.request(item(ready), "PUT", 404) == absent
    owner.request(item(ready) + "/position", "PUT", 404, {"before_video_id": None})
    owner.request(item(right) + "/position", "PUT", 404, {"before_video_id": ready})
    observer = lambda conn: conn.execute(text("""
        SELECT count(*) FROM public.playlist_items WHERE playlist_id = :playlist AND video_id = :video
    """), {"playlist": UUID(playlist.rsplit("/", 1)[-1]), "video": UUID(ready)}).scalar_one()
    with engine.connect() as conn:
        assert observer(conn) == 1, "tombstone should still have an invisible link before GC"
    stable = guest.items(playlist, limit=1)[1]
    Maintenance(engine, S3Storage.from_environment(os.environ), Event()).sweep()
    assert guest.items(playlist, limit=1, cursor=stable) == ([right], None)
    with engine.connect() as conn:
        assert observer(conn) == 0
    owner.request(item(ready), "DELETE", 204)
    owner.request(playlist, "DELETE", 204)
    assert guest.request(playlist, status=404) == absent
    assert guest.request(f"/videos/{left}")["id"] == left
    assert guest.request(f"/videos/{right}")["id"] == right
    print("PASS visibility, grant/revoke, moderator hidden state, deletion and actual GC; filtered pages and cursors", flush=True)


def check_order(engine, owner, peer, guest, public):
    from sqlalchemy import text

    a, b, c, d, e = (seed_video(owner, engine, f"Order {index}") for index in range(5))
    item = lambda vid: public + "/items/" + vid
    for video in (a, b, c):
        owner.request(item(video), "PUT", 204)
    owner.request(item(b), "PUT", 204)
    assert guest.items(public) == ([a, b, c], None)
    owner.request(item(a) + "/position", "PUT", 422, {"before_video_id": a})
    owner.request(item(a) + "/position", "PUT", 422, {})
    assert guest.items(public) == ([a, b, c], None)
    first, previous = guest.items(public, limit=2)
    assert first == [a, b] and previous
    owner.request(item(c) + "/position", "PUT", 204, {"before_video_id": a})
    guest.request(public + "/items?" + urlencode({"cursor": previous}), status=409)
    assert guest.items(public) == ([c, a, b], None)

    def race(*operations):
        barrier = Barrier(len(operations))

        def run(operation):
            barrier.wait(timeout=6)
            operation()

        with ThreadPoolExecutor(max_workers=len(operations)) as pool:
            list(pool.map(run, operations))

    # Each client is a separate HTTP connection. Reuse the enrolled session cookies so that
    # all writes come from the same owner, with no concurrent mutation of a client cookie jar.
    race(lambda: owner.request(item(d), "PUT", 204), lambda: peer.request(item(d), "PUT", 204))
    assert guest.items(public) == ([c, a, b, d], None)
    race(lambda: owner.request(item(e), "PUT", 204),
         lambda: peer.request(item(c) + "/position", "PUT", 204, {"before_video_id": None}))
    observed = guest.items(public)[0]
    assert observed in ([a, b, d, c, e], [a, b, d, e, c]), observed
    race(lambda: owner.request(item(d), "DELETE", 204),
         lambda: peer.request(item(a) + "/position", "PUT", 204, {"before_video_id": b}))
    assert guest.items(public)[0] == [video for video in observed if video != d]
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT video_id, position FROM public.playlist_items WHERE playlist_id = :id ORDER BY position
        """), {"id": UUID(public.rsplit("/", 1)[-1])}).all()
    assert [str(row.video_id) for row in rows] == guest.items(public)[0]
    assert len({row.position for row in rows}) == len(rows)
    owner.request(item(d), "DELETE", 204)
    assert guest.request(f"/videos/{d}")["id"] == d
    print("PASS repeat add, exact reorder, stale cursor, parallel duplicate add, add/reorder and delete/reorder", flush=True)


def check_http(url, origin, engine):
    from sqlalchemy import text

    clients = [Client(url, origin) for _ in range(7)]
    owner, peer, author, viewer, moderator, admin, guest = clients
    owner_account, _ = owner.register()
    author.register()
    viewer_account, _ = viewer.register()
    for client, role in ((moderator, "MODERATOR"), (admin, "ADMIN")):
        account, _ = client.register()
        with engine.begin() as conn:
            conn.execute(text("UPDATE public.users SET role = :role WHERE id = :id"),
                         {"id": UUID(account["id"]), "role": role})
        assert client.request("/me")["role"] == role
    for cookie in owner.cookies:
        peer.cookies.set_cookie(copy(cookie))
    peer.token = owner.token

    check_routes(guest)
    public = owner.create_playlist("Public")
    private = owner.create_playlist("Private", "PRIVATE")
    check_identity(owner, owner_account, viewer, (moderator, admin), guest, public, private)
    print("PASS 10 operations in Swagger; create/list/get/update and ownership for user, moderator and admin", flush=True)
    check_mutation_security(owner, guest, public, str(uuid4()))
    check_order(engine, owner, peer, guest, public)
    check_privacy(engine, owner, author, owner_account, viewer, viewer_account, (moderator, admin), guest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-state", type=Path)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    assert (args.browser_state is None) == (args.artifacts is None)
    assert os.environ.get("CLONETUBE_PLAYLIST_QA_ISOLATED") == "1", "Use a disposable installation"
    url, origin = (os.environ[key] for key in ("CLONETUBE_PLAYLIST_QA_URL", "CLONETUBE_PLAYLIST_QA_ORIGIN"))
    assert urlsplit(origin).hostname in {"127.0.0.1", "localhost"} and urlsplit(origin).port not in {None, 8080}
    from app.db import create_database_engine
    from app.settings import DatabaseSettings

    engine = create_database_engine(DatabaseSettings(os.environ).url)
    try:
        if args.browser_state is None:
            check_http(url, origin, engine)
        else:
            args.browser_state.parent.mkdir(parents=True, exist_ok=True)
            owner = Client(url, origin)
            _, credential = owner.register()
            videos = [{
                "title": title,
                "id": seed_video(owner, engine, title, artifacts=args.artifacts),
            } for title in ("Первое QA видео", "Второе QA видео")]
            with open(args.browser_state, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
                json.dump({"origin": origin, "credential": credential, "videos": videos}, stream)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
