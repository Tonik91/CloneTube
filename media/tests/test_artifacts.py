"""Exercise the publication gate with small, untrusted artifact envelopes."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.media.artifacts import InvalidArtifacts, artifact_directory, inspect_artifacts
from app.media import worker
from app.media.queue import Claim
from app.media.storage import ObjectMetadata
from app.media.worker import CodecError, MediaFailure, _result


def package(root: Path) -> None:
    (root / "master.m3u8").write_text(
        "#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-INDEPENDENT-SEGMENTS\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=1504,RESOLUTION=320x240\n320x240/index.m3u8\n",
    )
    (root / ".duration").write_text("1000\n")
    (root / "thumbnail.jpg").write_bytes(b"\xff\xd8\xff\xff\xd9")
    variant = root / "320x240"
    variant.mkdir()
    (variant / "index.m3u8").write_text(
        "#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-TARGETDURATION:1\n"
        "#EXT-X-MEDIA-SEQUENCE:0\n#EXT-X-INDEPENDENT-SEGMENTS\n#EXTINF:1.000000,\n0.ts\n#EXT-X-ENDLIST\n",
    )
    (variant / "0.ts").write_bytes(b"\x47" + b"\x00" * 187)


def test_artifact_gate_requires_validated_manifest_and_all_named_objects(tmp_path):
    package(tmp_path)
    with artifact_directory(tmp_path) as directory:
        verified = inspect_artifacts(directory)
    assert verified.duration_ms == 1000
    assert [(v.label, v.segment_count, v.bandwidth_bps) for v in verified.variants] == [("320x240", 1, 1504)]
    assert {f.name for f in verified.files} == {
        "master.m3u8", "thumbnail.jpg", "320x240/index.m3u8", "320x240/0.ts",
    }


@pytest.mark.parametrize("reference", ["../0.ts", "https://other.test/0.ts", "00.ts", "1.ts"])
def test_artifact_gate_refuses_unexpected_segment_reference(tmp_path, reference):
    package(tmp_path)
    path = tmp_path / "320x240" / "index.m3u8"
    path.write_text(path.read_text().replace("\n0.ts\n", f"\n{reference}\n"))
    with artifact_directory(tmp_path) as directory, pytest.raises(InvalidArtifacts, match="segment reference"):
        inspect_artifacts(directory)


@pytest.mark.parametrize("path", ["320x240", "320x240/0.ts"])
def test_artifact_gate_refuses_symlink_at_each_component(tmp_path, path):
    package(tmp_path)
    original = tmp_path / path
    relocated = tmp_path / "relocated"
    original.rename(relocated)
    original.symlink_to(relocated)
    with artifact_directory(tmp_path) as directory, pytest.raises(OSError):
        inspect_artifacts(directory)


def test_artifact_gate_refuses_incomplete_or_extra_output(tmp_path):
    package(tmp_path)
    segment = tmp_path / "320x240" / "0.ts"
    data = segment.read_bytes()
    segment.unlink()
    with artifact_directory(tmp_path) as directory, pytest.raises(FileNotFoundError):
        inspect_artifacts(directory)
    segment.write_bytes(data)
    (segment.parent / "1.ts").write_bytes(data)
    with artifact_directory(tmp_path) as directory, pytest.raises(InvalidArtifacts, match="Unexpected variant files"):
        inspect_artifacts(directory)


def test_codec_result_requires_known_status_and_exact_claim_token():
    token = "00000000-0000-0000-0000-000000000000"
    valid = f'{{"type":"result","claim_token":"{token}","status":"ok"}}\n'.encode()
    _result(valid, token)
    with pytest.raises(MediaFailure, match="INVALID_MEDIA"):
        _result(valid.replace(b'"ok"', b'"invalid_media"'), token)
    with pytest.raises(CodecError):
        _result(valid, "different")
    with pytest.raises(CodecError):
        _result(valid.replace(b'"ok"', b'[]'), token)
    with pytest.raises(CodecError):
        _result(valid.replace(b'"status"', b'"status":"ok","status"'), token)


@pytest.mark.parametrize(
    ("status", "stage", "reason"),
    [
        ("segment_video_format", "codec_validation", "SEGMENT_VIDEO_FORMAT"),
        ("invalid_derivatives", "codec_validation", "INVALID_DERIVATIVES"),
        ("untrusted text", "codec", "CODEC_PROCESSING_ERROR"),
    ],
)
def test_worker_logs_allowlisted_codec_diagnostic(status, stage, reason, caplog, monkeypatch):
    claim = Claim(uuid4(), uuid4(), uuid4(), 2, datetime.now(UTC))
    lease = SimpleNamespace(claim=claim, stage="codec")
    frame = json.dumps({"type": "result", "claim_token": str(claim.token), "status": status}).encode()
    @contextmanager
    def active_lease(*args):
        lease.can_finish = lambda: True
        yield lease

    def rejected_attempt(*args):
        _result(frame, str(claim.token))

    results = []
    monkeypatch.setattr(worker, "Lease", active_lease)
    monkeypatch.setattr(worker, "process_attempt", rejected_attempt)
    monkeypatch.setattr(worker, "finish_failed_attempt", lambda *args: results.append(args))
    worker.run_attempt(None, None, claim, 0, "generation", None, None)
    assert results == [(None, claim, None)]
    assert json.loads(caplog.records[-1].getMessage()) == {
        "event": "media_attempt_failed",
        "video_id": str(claim.video_id),
        "job_id": str(claim.job_id),
        "attempt": 2,
        "stage": stage,
        "reason": reason,
    }


@pytest.mark.parametrize("short_upload", [False, True])
def test_worker_checks_each_uploaded_object_before_setting_ready(tmp_path, monkeypatch, short_upload):
    claim = Claim(uuid4(), uuid4(), uuid4(), 1, datetime.now(UTC))

    class ActiveLease:
        def __init__(self):
            self.claim = claim

        def check(self):
            return 0

    class MemoryStorage:
        def __init__(self):
            self.uploaded = {}
            self.checked = set()

        @contextmanager
        def read(self, key):
            assert key == f"originals/{claim.video_id}/source"
            yield iter((b"synthetic original",))

        def upload(self, key, source, content_type):
            assert content_type
            data = source.read(1024)
            self.uploaded[key] = data[:-1] if short_upload else data

        def stat(self, key):
            self.checked.add(key)
            return ObjectMetadata(len(self.uploaded[key]), '"synthetic"')

    storage = MemoryStorage()
    published = []
    monkeypatch.setattr(worker.queue, "source_size", lambda *_: len(b"synthetic original"))
    monkeypatch.setattr(worker, "transcode", lambda *_: package(tmp_path / str(claim.token) / "output"))
    monkeypatch.setattr(worker, "apply_demo_thumbnail", lambda *_: True)
    capacity = SimpleNamespace(f_bavail=2 * 1024**3 // 4096, f_frsize=4096)
    monkeypatch.setattr(worker.os, "statvfs", lambda _: capacity)

    def publish(_engine, current, duration, variants):
        prefix = f"attempts/{claim.video_id}/{claim.token}"
        assert current == claim
        assert set(storage.uploaded) == storage.checked == {
            f"{prefix}/{name}" for name in ("master.m3u8", "thumbnail.jpg", "320x240/index.m3u8", "320x240/0.ts")
        }
        published.append((duration, variants[0].label))
        return True

    monkeypatch.setattr(worker.queue, "publish_claim", publish)
    if short_upload:
        with pytest.raises(CodecError, match="size differs"):
            worker.process_attempt(None, storage, ActiveLease(), "test", scratch=tmp_path)
        assert published == []
    else:
        worker.process_attempt(None, storage, ActiveLease(), "test", scratch=tmp_path)
        assert published == [(1000, "320x240")]
