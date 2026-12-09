from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.demo.package import Package, open_asset
from app.demo.view_history import HISTORICAL_VIEWS
from app.media.demo_thumbnail import apply_demo_thumbnail


def test_catalogue_contains_the_verified_artistic_previews_and_two_private_scenarios():
    root = Path(__file__).resolve().parents[2] / "demo-content"
    package = Package(root)
    catalogue = package.catalogue
    assert len(package.images) == 60
    assert {video.key for video in catalogue.videos} == HISTORICAL_VIEWS.keys()
    assert len(set(HISTORICAL_VIEWS.values())) == 36
    assert 0 < min(HISTORICAL_VIEWS.values()) < 100
    assert 50_000 < max(HISTORICAL_VIEWS.values())
    assert len({catalogue.files[v.thumbnail].sha256 for v in catalogue.videos}) == 36
    assert {v.key for v in catalogue.videos if v.visibility == "PRIVATE"} == {"moka", "nodecore-wood"}
    assert [(g.video, g.viewer) for g in catalogue.grants] == [("moka", "kadr")]
    assert {r.resolve for r in catalogue.reports} == {True, False}


@pytest.mark.parametrize("name", ["../outside", "/etc/passwd", "link", "linked-dir/file"])
def test_asset_open_rejects_escape_and_symlinks(tmp_path, name):
    package = tmp_path / "package"
    package.mkdir()
    target = tmp_path / "outside"
    target.write_bytes(b"example")
    (package / "link").symlink_to(target)
    (package / "linked-dir").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises((OSError, ValueError)):
        with open_asset(package, name):
            pytest.fail("An asset outside the package was opened")


@pytest.mark.parametrize("binding,expected", [("missing", True), ("other", False), ("matching", True)])
def test_worker_applies_a_poster_only_for_its_bound_original(tmp_path, binding, expected):
    source = tmp_path / "input"
    source.write_bytes(b"uploaded original")
    output = tmp_path / "output"
    output.mkdir()
    artwork = output / "thumbnail.jpg"
    artwork.write_bytes(b"codec frame")
    video_id = uuid4()
    source_digest = sha256(b"uploaded original" if binding == "matching" else b"other original").hexdigest()
    poster = None if binding == "missing" else SimpleNamespace(source_sha=source_digest, jpeg=b"individual poster")

    class Engine:
        @contextmanager
        def connect(self):
            yield self

        def execute(self, query, parameters):
            assert "FROM clonetube_demo.thumbnails" in str(query)
            assert parameters == {"id": video_id}
            return SimpleNamespace(one_or_none=lambda: poster)

    fd = os.open(output, os.O_DIRECTORY)
    try:
        assert apply_demo_thumbnail(Engine(), video_id, source, fd) is expected
    finally:
        os.close(fd)
    assert artwork.read_bytes() == (b"individual poster" if binding == "matching" else b"codec frame")


def test_truncated_mp4_is_rejected_during_package_preflight():
    from io import BytesIO

    from app.demo.package import check_mp4

    valid = b"\x00\x00\x00\x10ftypabcdefgh\x00\x00\x00\x0cmoovxxxx\x00\x00\x00\x0cmdatyyyy"
    check_mp4(BytesIO(valid), len(valid))
    with pytest.raises(ValueError, match="box size"):
        check_mp4(BytesIO(valid[:-1]), len(valid) - 1)


@pytest.mark.parametrize("reservation_won", [True, False])
def test_thumbnail_binding_runs_only_inside_a_winning_reservation(reservation_won):
    from app.media.upload_repository import UploadConflict, reserve_source

    class Connection:
        in_transaction = False

        def execute(self, query, parameters):
            assert self.in_transaction
            if "RETURNING" in str(query):
                return SimpleNamespace(scalar_one_or_none=lambda: 15 if reservation_won else None)

    connection = Connection()

    class Engine:
        @contextmanager
        def begin(self):
            connection.in_transaction = True
            try:
                yield connection
            finally:
                connection.in_transaction = False

    calls = []
    video_id = uuid4()

    def bind(current, reserved_id):
        assert current is connection and current.in_transaction
        calls.append(reserved_id)

    args = (Engine(), lambda *_: {}, video_id, uuid4(), uuid4())
    if reservation_won:
        assert reserve_source(*args, on_reserved=bind) == 15
        assert calls == [video_id]
    else:
        with pytest.raises(UploadConflict):
            reserve_source(*args, on_reserved=bind)
        assert calls == []


def test_packaged_card_is_reserved_before_the_new_card_transaction_commits(tmp_path, monkeypatch):
    from app.demo import install
    from app.demo.catalog import LEGACY_CLIPS
    from app.demo.manifest import VideoSlot

    events = []
    video_id = uuid4()
    clip = LEGACY_CLIPS[0]
    owner = uuid4()
    manifest = SimpleNamespace(accounts={clip.owner: owner}, videos={clip.key: VideoSlot(id=video_id)})
    transaction = object()

    class Engine:
        @contextmanager
        def begin(self):
            yield transaction
            events.append("commit")

    monkeypatch.setattr(install, "find_video", lambda *_: None)

    def create(connection, entry, owner_id, created_id):
        assert (connection, entry, owner_id, created_id) == (transaction, clip, owner, video_id)
        events.append("create")

    def reserve(connection, created_id):
        assert (connection, created_id) == (transaction, video_id)
        events.append("reserve")

    monkeypatch.setattr(install, "create_card", create)
    assert install.prepare_clip(Engine(), manifest, tmp_path, -1, clip, on_created=reserve) == (video_id, True)
    assert events == ["create", "reserve", "commit"]
