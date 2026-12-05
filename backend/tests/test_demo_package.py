from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.demo.package import Package, open_asset
from app.media.demo_thumbnail import apply_demo_thumbnail


def test_catalogue_contains_the_verified_artistic_previews_and_two_private_scenarios():
    root = Path(__file__).resolve().parents[2] / "demo-content"
    package = Package(root)
    catalogue = package.catalogue
    assert len(package.images) == 60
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
