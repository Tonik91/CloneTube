from asyncio import Event as AsyncEvent
from contextlib import contextmanager, nullcontext
from traceback import format_exception
from types import SimpleNamespace
from uuid import uuid4

import pytest
from anyio import fail_after
from botocore.exceptions import ClientError, ResponseStreamingError
from fastapi.testclient import TestClient

from app import main
from app.auth.http import read_viewer
from app.channels import repository as channels
from app.media.storage import ObjectMetadata
from app.videos import repository


ARTIFACTS = {
    "/thumbnail.jpg": ("thumbnail.jpg", "image/jpeg"),
    "/hls/master.m3u8": ("master.m3u8", "application/vnd.apple.mpegurl"),
    "/hls/320x240/index.m3u8": ("320x240/index.m3u8", "application/vnd.apple.mpegurl"),
    "/hls/320x240/0.ts": ("320x240/0.ts", "video/mp2t"),
}


class TestStorage:
    __test__ = False

    def __init__(self):
        self.stats = []
        self.opens = []
        self.closes = []
        self.issue = None

    def stat(self, key):
        self.stats.append(key)
        if self.issue == "missing":
            raise ClientError({"Error": {"Code": "404", "Message": key}}, "HeadObject")
        return ObjectMetadata(0 if self.issue == "empty" else 12, '"synthetic"')

    @contextmanager
    def open_read(self, key, *, selection=None):
        self.opens.append(key)
        if self.issue == "missing":
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": key}}, "GetObject")
        try:
            if selection is None:
                yield 12, self.chunks(key)
            else:
                byte_range, _ = selection
                yield byte_range.length, self.chunks(key, byte_range.start, byte_range.end + 1)
        finally:
            self.closes.append(key)

    def chunks(self, key, start=0, stop=12):
        if self.issue == "empty":
            return
        if self.issue == "failed_initial_read":
            raise ResponseStreamingError(error=key)
        if first := b"first second"[start:min(stop, 6)]:
            yield first
        if self.issue == "failed_late_read":
            raise ResponseStreamingError(error=key)
        if second := b"first second"[max(start, 6):stop]:
            yield second


@pytest.fixture
def playback(monkeypatch):
    app = main.create_app()
    video_id, token, viewer_id = uuid4(), uuid4(), uuid4()
    app.state.engine = SimpleNamespace(connect=nullcontext)
    storage = app.state.storage = TestStorage()

    def published(_, id_, viewer):
        if id_ == video_id and viewer == viewer_id:
            return {"published_token": token}

    def variant(connection, id_, viewer, label):
        publication = published(connection, id_, viewer)
        if publication and label == "320x240":
            return publication | {"label": label, "segment_count": 1}

    monkeypatch.setattr(repository, "get_watchable_video", published)
    monkeypatch.setattr(repository, "get_watchable_variant", variant)
    client = TestClient(app)
    return app, client, video_id, token, viewer_id, storage


def test_each_media_get_checks_access_before_opening_exact_published_key(playback):
    app, client, video_id, token, viewer_id, storage = playback
    base = f"/api/v1/videos/{video_id}"
    missing = client.get(f"/api/v1/videos/{uuid4()}/thumbnail.jpg")
    for suffix in ARTIFACTS:
        for header in ({}, {"Range": "bytes=0-1"}, {"Range": "bytes=12-"}, {"If-None-Match": "*"}):
            denied = client.get(base + suffix, headers=header)
            assert denied.status_code == missing.status_code == 404
            assert denied.json() == missing.json()
            assert denied.headers == missing.headers
        head = client.head(base + suffix, headers={"Range": "bytes=0-1"})
        assert head.status_code == 404
        assert head.content == b""
        assert head.headers == missing.headers
    assert storage.stats == storage.opens == []

    app.dependency_overrides[read_viewer] = lambda: viewer_id
    for suffix, (filename, mime) in ARTIFACTS.items():
        response = client.get(base + suffix)
        assert response.status_code == 200
        assert response.content == b"first second"
        assert response.headers["Content-Length"] == "12"
        assert response.headers["Accept-Ranges"] == "bytes"
        assert response.headers["Content-Type"] == mime
        assert response.headers["Cache-Control"] == "private, no-store"
        assert "location" not in response.headers
        assert "content-range" not in response.headers
        key = f"attempts/{video_id}/{token}/{filename}"
        assert storage.opens[-1] == key
        response = client.get(base + suffix, headers={"Range": "bytes=0-1"})
        assert response.status_code == 206
        assert response.content == b"fi"
        assert response.headers["Content-Range"] == "bytes 0-1/12"
        assert response.headers["Content-Length"] == "2"
        assert response.headers["Accept-Ranges"] == "bytes"
        assert response.headers["Content-Type"] == mime
        assert response.headers["Cache-Control"] == "private, no-store"
        assert storage.stats[-1] == storage.opens[-1] == key
    assert storage.closes == storage.opens

    opened = list(storage.opens)
    for suffix in ("/hls/320x240/1.ts", "/hls/720x480/0.ts", "/hls/720x480/index.m3u8"):
        response = client.get(base + suffix)
        assert response.status_code == 404
        assert response.json() == missing.json()
    for suffix in ("/hls/320x240/-1.ts", "/hls/00320x240/index.m3u8", "/hls/320x240/x.ts"):
        response = client.get(base + suffix)
        assert response.status_code == 422
        assert response.json()["code"] == "INVALID_INPUT"
    assert client.get(base + "/source").status_code == 404
    assert storage.opens == opened

    del app.dependency_overrides[read_viewer]
    assert client.get(base + "/hls/320x240/0.ts").status_code == 404
    assert storage.opens == opened


@pytest.mark.parametrize("issue", ["missing", "empty", "failed_initial_read"])
def test_unavailable_published_object_returns_generic_503(playback, caplog, issue):
    app, client, video_id, token, viewer_id, storage = playback
    storage.issue = issue
    app.dependency_overrides[read_viewer] = lambda: viewer_id
    response = client.get(f"/api/v1/videos/{video_id}/hls/master.m3u8")
    assert response.status_code == 503
    assert response.json()["code"] == "SERVICE_UNAVAILABLE"
    assert response.headers["Cache-Control"] == "private, no-store"
    assert str(token) not in response.text + caplog.text
    if issue != "missing":
        assert storage.closes == storage.opens


def test_transfer_failure_after_headers_closes_the_storage_stream(playback, caplog):
    app, client, video_id, token, viewer_id, storage = playback
    storage.issue = "failed_late_read"
    app.dependency_overrides[read_viewer] = lambda: viewer_id
    with pytest.raises(RuntimeError, match="^HTTP response interrupted$") as failure:
        client.get(f"/api/v1/videos/{video_id}/hls/320x240/0.ts")
    assert storage.closes == storage.opens
    assert str(token) not in "".join(format_exception(failure.value))
    assert str(token) not in caplog.text
    assert "route=/api/v1/videos/{video_id}/hls/{label}/{index}.ts status=200 code=RESPONSE_INTERRUPTED" in caplog.text


def test_channel_image_uses_the_current_pointer_and_hides_storage_keys(playback, monkeypatch):
    _, client, channel_id, token, _, storage = playback
    profile = {
        "id": channel_id, "username": "public_channel", "display_name": "Public Channel",
        "description": "", "subscriber_count": 0, "subscribed": False,
        "avatar_token": token, "banner_token": None,
    }
    monkeypatch.setattr(channels, "get_channel", lambda _, username, viewer: profile)
    monkeypatch.setattr(channels, "get_channel_images", lambda _, username: profile)

    path = "/api/v1/channels/public_channel"
    response = client.get(path)
    assert response.status_code == 200
    assert response.json()["avatar_url"] == path + "/avatar"
    assert response.json()["banner_url"] is None
    assert "avatar_token" not in response.json()
    assert str(token) not in response.text

    image = client.get(response.json()["avatar_url"])
    assert image.status_code == 200
    assert image.headers["cache-control"] == "private, no-store"
    assert image.headers["content-type"] == "image/jpeg"
    assert image.content == b"first second"
    key = f"channels/{channel_id}/avatar/{token}.jpg"
    assert storage.opens == storage.closes == [key]

    profile["avatar_token"] = None
    assert client.get(path + "/avatar").status_code == 404
    assert client.get(path + "/banner").status_code == 404
    assert storage.opens == [key]


@pytest.mark.parametrize(("method", "headers", "status", "stats", "reads"), [
    ("HEAD", {"Range": "bytes=99-", "If-Range": '"stale"'}, 200, 1, 0),
    ("GET", {"Range": "bytes=12-"}, 416, 1, 0),
    ("GET", {"Range": "bytes=-0"}, 416, 1, 0),
    ("GET", {"Range": "bytes=5-3"}, 200, 0, 1),
    ("GET", {"Range": "bytes=0-1,4-5"}, 200, 0, 1),
    ("GET", {"Range": "pages=0-1"}, 200, 0, 1),
    ("GET", [("Range", "bytes=0-1"), ("Range", "bytes=4-5")], 200, 0, 1),
    ("GET", {"Range": "bytes=12-", "If-Range": '"stale"'}, 200, 0, 1),
    ("GET", {"Range": "bytes=0-1", "If-Range": "Tue, 08 Dec 2026 10:00:00 GMT"}, 200, 0, 1),
    ("GET", {"Range": "bytes=12-", "If-None-Match": "*"}, 304, 1, 0),
    ("HEAD", {"If-None-Match": "*"}, 304, 1, 0),
    ("GET", {"Range": "bytes=12-", "If-Range": '"stale"', "If-None-Match": "*"}, 304, 1, 0),
    ("GET", {"Range": "bytes=12-", "If-Range": '"stale"', "If-Match": '"stale"'}, 412, 1, 0),
    ("GET", {"Range": "bytes=12-", "If-Range": '"stale"', "If-Match": "*"}, 200, 1, 1),
    ("HEAD", {"Range": "bytes=12-", "If-Match": '"stale"'}, 412, 1, 0),
    ("GET", {"Range": "bytes=0-1", "If-Unmodified-Since": "Sun, 06 Nov 1994 08:49:37 GMT"}, 206, 1, 1),
    ("GET", {"Range": "bytes=0-1", "If-Match": '"stale"', "If-None-Match": "*"}, 412, 1, 0),
    ("GET", {"Range": "bytes=0-1", "If-Match": "*", "If-None-Match": '"stale"'}, 206, 1, 1),
])
def test_range_fallbacks_and_preconditions(playback, method, headers, status, stats, reads):
    app, client, video_id, _, viewer_id, storage = playback
    app.dependency_overrides[read_viewer] = lambda: viewer_id
    response = client.request(method, f"/api/v1/videos/{video_id}/hls/320x240/0.ts", headers=headers)
    assert response.status_code == status
    assert len(storage.stats) == stats
    assert len(storage.opens) == reads
    assert storage.opens == storage.closes
    assert response.headers["cache-control"] == "private, no-store"
    if status == 416:
        assert response.content == b""
        assert response.headers["accept-ranges"] == "bytes"
        assert response.headers["content-range"] == "bytes */12"
        assert response.headers["content-length"] == "0"
        assert "content-type" not in response.headers
    elif status in (304, 412):
        assert response.content == b""
        assert "content-range" not in response.headers
        assert "accept-ranges" not in response.headers
        assert "content-type" not in response.headers
        assert response.headers.get("content-length") == ("0" if status == 412 else None)
    elif status == 206:
        assert response.content == b"fi"
        assert response.headers["content-range"] == "bytes 0-1/12"
    else:
        assert response.content == (b"" if method == "HEAD" else b"first second")
        assert response.headers["content-length"] == "12"
        assert response.headers["content-type"] == "video/mp2t"
        assert response.headers["accept-ranges"] == "bytes"
        assert "content-range" not in response.headers


@pytest.mark.anyio
async def test_partial_transfer_disconnect_closes_storage(playback):
    app, _, video_id, _, viewer_id, storage = playback
    app.dependency_overrides[read_viewer] = lambda: viewer_id
    path = f"/api/v1/videos/{video_id}/hls/320x240/0.ts"
    sent = []
    first_chunk = AsyncEvent()

    async def receive():
        await first_chunk.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)
        if message["type"] == "http.response.body":
            first_chunk.set()
            await AsyncEvent().wait()

    with fail_after(5):
        await app({
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1", "method": "GET", "scheme": "http", "path": path,
            "query_string": b"", "headers": [(b"range", b"bytes=2-9")],
        }, receive, send)
    assert sent[0]["status"] == 206
    assert sent[1]["body"] == b"rst "
    assert storage.opens == storage.closes
    assert len(storage.closes) == 1


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize("kind", ["avatar", "banner"])
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_channel_image_retries_range_or_head_on_replaced_pointer(playback, monkeypatch, kind, method):
    _, client, channel_id, token, _, storage = playback
    old_token = uuid4()
    pointers = iter((old_token, token))
    monkeypatch.setattr(channels, "get_channel_images", lambda *_: {"id": channel_id, f"{kind}_token": next(pointers)})
    original_stat = storage.stat

    def stat(key):
        storage.issue = "missing" if str(old_token) in key else None
        return original_stat(key)

    monkeypatch.setattr(storage, "stat", stat)
    response = client.request(method, f"/api/v1/channels/public_channel/{kind}", headers={"Range": "bytes=-3"})
    old = f"channels/{channel_id}/{kind}/{old_token}.jpg"
    current = f"channels/{channel_id}/{kind}/{token}.jpg"
    assert storage.stats == [old, current]
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["cache-control"] == "private, no-store"
    if method == "GET":
        assert response.status_code == 206
        assert response.content == b"ond"
        assert response.headers["content-range"] == "bytes 9-11/12"
        assert response.headers["content-length"] == "3"
        assert storage.opens == storage.closes == [current]
    else:
        assert response.status_code == 200
        assert response.content == b""
        assert response.headers["content-length"] == "12"
        assert "content-range" not in response.headers
        assert storage.opens == storage.closes == []
