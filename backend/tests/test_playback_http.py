from contextlib import contextmanager, nullcontext
from traceback import format_exception
from types import SimpleNamespace
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError, ResponseStreamingError
from fastapi.testclient import TestClient

from app import main
from app.auth.http import read_viewer
from app.channels import repository as channels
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
        self.opens = []
        self.closes = []
        self.issue = None

    @contextmanager
    def read(self, key):
        self.opens.append(key)
        if self.issue == "missing":
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": key}}, "GetObject")
        try:
            yield self.chunks(key)
        finally:
            self.closes.append(key)

    def chunks(self, key):
        if self.issue == "empty":
            return
        if self.issue == "failed_initial_read":
            raise ResponseStreamingError(error=key)
        yield b"first "
        if self.issue == "failed_late_read":
            raise ResponseStreamingError(error=key)
        yield b"second"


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
        denied = client.get(base + suffix)
        assert denied.status_code == missing.status_code == 404
        assert denied.json() == missing.json()
        assert denied.headers == missing.headers
    assert storage.opens == []

    app.dependency_overrides[read_viewer] = lambda: viewer_id
    for suffix, (filename, mime) in ARTIFACTS.items():
        response = client.get(base + suffix, headers={"Range": "bytes=0-1"})
        assert response.status_code == 200
        assert response.content == b"first second"
        assert response.headers["Content-Type"] == mime
        assert response.headers["Cache-Control"] == "private, no-store"
        assert "location" not in response.headers
        assert "content-range" not in response.headers
        assert storage.opens[-1] == f"attempts/{video_id}/{token}/{filename}"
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
