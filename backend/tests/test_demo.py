"""Focused tests for the demo generator, private state and upload recovery."""

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from io import BytesIO
from secrets import token_urlsafe
import struct
import sys
from unittest.mock import Mock
from uuid import uuid4

import pytest
from PIL import Image

from app.commands import demo
from app.demo import install as service
from app.demo import videos
from app.demo.catalog import LEGACY_CLIPS as CLIPS
from app.demo.manifest import DemoError, MANIFEST_NAME, lock_state, new_manifest, read_manifest, write_manifest
from app.demo.social import SOCIAL_KEYS
from app.demo.sources import make_source
from app.media.storage import ObjectMetadata


def _atoms(media):
    while media:
        size, kind = struct.unpack_from(">I4s", media)
        assert 8 <= size <= len(media)
        yield kind, media[8:size]
        media = media[size:]


def _first_jpeg(source):
    atoms = dict(_atoms(source))
    assert atoms[b"ftyp"].startswith(b"qt  ")
    payload = atoms[b"mdat"]
    return payload[:payload.index(b"\xff\xd9") + 2]


def test_catalogue_produces_different_jpegs_silent_and_pcm_sources():
    assert sum(clip.visibility == "PUBLIC" for clip in CLIPS) == 8
    assert sum(clip.visibility == "PRIVATE" for clip in CLIPS) == 2
    assert len({clip.owner for clip in CLIPS}) == 3
    assert len({clip.size[0] / clip.size[1] for clip in CLIPS}) >= 3
    thumbnails = {}
    for clip in CLIPS:
        source = make_source(clip)
        assert len(source) < 8 * 1024 * 1024
        movie = dict(_atoms(source))[b"moov"]
        tracks = [value for kind, value in _atoms(movie) if kind == b"trak"]
        assert len(tracks) == (2 if clip.tone else 1)
        if clip.tone:
            samples = tracks[1]
            for name in (b"mdia", b"minf", b"stbl", b"stsd"):
                samples = dict(_atoms(samples))[name]
            pcm = dict(_atoms(samples[8:]))[b"sowt"]
            assert struct.unpack_from(">4HI", pcm, 16) == (1, 16, 0, 0, 16000 << 16)
        thumbnail = thumbnails[clip.key] = _first_jpeg(source)
        with Image.open(BytesIO(thumbnail)) as image:
            assert image.format == "JPEG" and image.size == clip.size
            assert len(set(image.resize((16, 16)).get_flattened_data())) > 16
    assert len(set(thumbnails.values())) == len(CLIPS)
    assert make_source(CLIPS[0]) == make_source(CLIPS[0])


def test_private_manifest_keeps_both_replacement_ids_and_rejects_bad_permissions(tmp_path):
    tmp_path.chmod(0o700)
    identities = {role: uuid4() for role in ("USER", "MODERATOR", "ADMIN")}
    with lock_state(tmp_path) as descriptor:
        assert read_manifest(descriptor) is None
        manifest = new_manifest(identities, SOCIAL_KEYS)
        write_manifest(tmp_path, descriptor, manifest)
        assert read_manifest(descriptor) == manifest
        with pytest.raises(DemoError, match="уже запущена"), lock_state(tmp_path):
            pytest.fail("The same state directory was locked twice")
        clip = CLIPS[0].key
        manifest.videos[clip].replacement = uuid4()
        write_manifest(tmp_path, descriptor, manifest)
        current = read_manifest(descriptor)
        assert current.videos[clip] == manifest.videos[clip]
        assert current.accounts == identities
    path = tmp_path / MANIFEST_NAME
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o640)
    with lock_state(tmp_path) as descriptor, pytest.raises(DemoError, match="закрытый"):
        read_manifest(descriptor)


@pytest.mark.parametrize("arguments,environment", [("production", "demo"), ("demo", "production"), ("demo", None)])
def test_demo_cli_rejects_non_demo_before_opening_credentials(arguments, environment, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["demo", "--profile", arguments, "--state-dir", "/nonexistent", "-"])
    if environment is None:
        monkeypatch.delenv("CLONETUBE_PROFILE", raising=False)
    else:
        monkeypatch.setenv("CLONETUBE_PROFILE", environment)

    def unexpected(*args):
        pytest.fail("Credentials accessed outside the demo profile")

    monkeypatch.setattr(demo, "load_manifest", unexpected)
    with pytest.raises(SystemExit, match="только в профиле demo"):
        demo.main()


def test_demo_cli_does_not_render_unsanitized_errors(monkeypatch, capsys):
    snapshot = token_urlsafe(32)
    monkeypatch.setattr(sys, "argv", ["demo", "--profile", "demo", "--state-dir", "/nonexistent", "-"])
    monkeypatch.setenv("CLONETUBE_PROFILE", "demo")

    def fail(_):
        raise ValueError(snapshot)

    monkeypatch.setattr(demo, "load_manifest", fail)
    with pytest.raises(SystemExit, match="Не удалось подготовить демо") as failure:
        demo.main()
    assert snapshot not in str(failure.value)
    assert failure.value.__suppress_context__
    assert capsys.readouterr() == ("", "")


class MemoryStorage:
    def __init__(self, fail=False):
        self.objects = {}
        self.fail = fail

    def upload(self, key, stream, content_type):
        assert content_type == "application/octet-stream"
        if self.fail:
            raise OSError("Storage interrupted")
        contents = bytearray()
        while data := stream.read(1024):
            contents.extend(data)
        self.objects[key] = bytes(contents)

    def stat(self, key):
        return ObjectMetadata(len(self.objects[key]), "unused")

    @contextmanager
    def read(self, key):
        yield iter([self.objects[key]])


@pytest.mark.parametrize("fail", [False, True])
def test_demo_submission_uses_the_bounded_source_upload_and_records_failure(monkeypatch, fail):
    owner, video_id = uuid4(), uuid4()
    engine = object()
    storage = MemoryStorage(fail)
    clip = replace(CLIPS[0], size=(160, 90), seconds=1)
    events = []

    def reserve(received_engine, lookup, video, actor, token):
        assert (received_engine, video, actor) == (engine, video_id, owner)
        events.append(("reserve", token))
        return 30.0

    def queue(received_engine, lookup, video, actor, token, size):
        assert (received_engine, video, actor) == (engine, video_id, owner)
        assert events == [("reserve", token)]
        assert size == len(storage.objects[videos.source_key(video_id)])
        events.append(("queue", token))

    def fail_source(received_engine, video, token, code):
        assert (received_engine, video, code) == (engine, video_id, "PROCESSING_ERROR")
        assert events == [("reserve", token)]
        events.append(("failure", token))

    monkeypatch.setattr(videos, "reserve_source", reserve)
    monkeypatch.setattr(videos, "queue_source", queue)
    monkeypatch.setattr(videos, "fail_source", fail_source)
    if fail:
        with pytest.raises(DemoError, match="загрузить исходник"):
            videos.submit_source(engine, storage, clip, owner, video_id)
        assert events[-1][0] == "failure"
        assert not storage.objects
    else:
        videos.submit_source(engine, storage, clip, owner, video_id)
        assert events[-1][0] == "queue"
        assert _first_jpeg(storage.objects[videos.source_key(video_id)]).startswith(b"\xff\xd8")


def test_demo_source_generation_error_does_not_reserve_or_queue(monkeypatch):
    def fail(_):
        raise OSError("Synthetic generation failure")

    def unexpected(*args):
        pytest.fail("Video was reserved or queued without an original")

    monkeypatch.setattr(videos, "make_source", fail)
    monkeypatch.setattr(videos, "reserve_source", unexpected)
    monkeypatch.setattr(videos, "queue_source", unexpected)
    with pytest.raises(DemoError, match="сгенерировать исходник"):
        videos.submit_source(object(), MemoryStorage(), CLIPS[0], uuid4(), uuid4())


def test_ready_publication_requires_a_readable_thumbnail_hls_and_segment():
    video = {"id": uuid4(), "published_token": uuid4()}
    prefix = f"attempts/{video['id']}/{video['published_token']}"
    label = "480x270"
    storage = MemoryStorage()
    segment_key = f"{prefix}/{label}/0.ts"
    storage.objects = {
        f"{prefix}/thumbnail.jpg": _first_jpeg(make_source(CLIPS[1])),
        f"{prefix}/master.m3u8": (
            b"#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-INDEPENDENT-SEGMENTS\n"
            b"#EXT-X-STREAM-INF:BANDWIDTH=200000,RESOLUTION=480x270\n480x270/index.m3u8\n"
        ),
        f"{prefix}/{label}/index.m3u8": b"#EXTM3U\n#EXTINF:4.000000,\n0.ts\n#EXT-X-ENDLIST\n",
        segment_key: (b"G" + bytes(187)) * 3,
    }
    connection = Mock()
    connection.execute.return_value.scalars.return_value.all.return_value = [label]
    videos.verify_publication(connection, storage, video)
    del storage.objects[segment_key]
    with pytest.raises(DemoError, match="Не удалось проверить JPEG и HLS"):
        videos.verify_publication(connection, storage, video)


def test_completed_installation_reports_the_actual_ready_count_after_owner_deletion(tmp_path, monkeypatch, capsys):
    identities = {role: uuid4() for role in ("USER", "MODERATOR", "ADMIN")}
    manifest = new_manifest(identities, SOCIAL_KEYS)
    engine = Mock()
    engine.connect.return_value = nullcontext(Mock())
    engine.begin.return_value = nullcontext(Mock())
    published = {
        manifest.videos[clip.key].id: {"id": manifest.videos[clip.key].id, "user_id": identities[clip.owner],
                                       "status": "READY" if clip != CLIPS[0] else "DELETED"}
        for clip in CLIPS
    }
    verify = Mock()
    for name in ("prepare_clip", "finish_social", "wait_ready", "sleep"):
        monkeypatch.setattr(service, name, Mock(side_effect=AssertionError("Completed data were rewritten")))
    monkeypatch.setattr(service, "open_installation", lambda *args: (manifest, True))
    monkeypatch.setattr(service, "installation_lock", lambda _engine: nullcontext())
    monkeypatch.setattr(service, "find_video", lambda _connection, video_id: published[video_id])
    monkeypatch.setattr(service, "verify_publication", verify)
    tmp_path.chmod(0o700)

    service.install(engine, MemoryStorage(), [], tmp_path)

    assert verify.call_count == len(CLIPS) - 1
    assert "Проверено READY: 9/10" in capsys.readouterr().out


def test_demo_throttles_four_incomplete_jobs_without_counting_ready_or_sleeping_after_last(tmp_path, monkeypatch):
    identities = {role: uuid4() for role in ("USER", "MODERATOR", "ADMIN")}
    manifest = new_manifest(identities, SOCIAL_KEYS)
    engine = Mock()
    engine.begin.return_value = nullcontext(Mock())
    tmp_path.chmod(0o700)

    ready = {CLIPS[1].key, CLIPS[6].key}
    activity = []
    monkeypatch.setattr(service, "open_installation", lambda *args: (manifest, 0))
    monkeypatch.setattr(service, "installation_lock", lambda _engine: nullcontext())
    monkeypatch.setattr(
        service, "prepare_clip",
        lambda _engine, _manifest, _directory, _fd, clip: (manifest.videos[clip.key].id, clip.key not in ready),
    )
    monkeypatch.setattr(
        service, "wait_ready",
        lambda _engine, _storage, clip, _owner, _id, _deadline: activity.append(clip.key),
    )
    monkeypatch.setattr(service, "sleep", lambda seconds: activity.append(seconds))
    monkeypatch.setattr(service, "finish_social", Mock())
    monkeypatch.setattr(service, "_check_completed", Mock())

    service.install(engine, MemoryStorage(), [], tmp_path)

    expected = [clip.key for clip in CLIPS]
    expected.insert(5, 12)
    assert activity == expected
