from io import BytesIO
from unittest.mock import Mock

import pytest
from botocore.response import StreamingBody

from app.media.byte_ranges import ByteRange, RangeNotSatisfiable, parse_byte_range
from app.media.storage import InvalidObjectRange, ObjectMetadata, S3Storage


@pytest.mark.parametrize(("value", "expected"), [
    ("bytes=0-0", (0, 0)),
    ("ByTeS=0-3", (0, 3)),
    ("bytes=4-", (4, 9)),
    ("bytes=9-", (9, 9)),
    ("bytes=9-10", (9, 9)),
    ("bytes=2-999", (2, 9)),
    ("bytes=-1", (9, 9)),
    ("bytes=-10", (0, 9)),
    ("bytes=-11", (0, 9)),
    ("bytes=0003-0004", (3, 4)),
    ("bytes=, 3-4,,", (3, 4)),
    ("bytes=2-" + "9" * 5000, (2, 9)),
    ("bytes=-" + "9" * 5000, (0, 9)),
    ("bytes=" + "0" * 5000 + "3-4", (3, 4)),
])
def test_resolve_byte_range(value, expected):
    assert parse_byte_range(value).resolve(10) == ByteRange(*expected)


@pytest.mark.parametrize("value", [
    "", "bytes=", "bytes=-", "bytes=0", "pages=0-1", "bytes=2-1", "bytes=12-9",
    "bytes=1-2,3-4", "bytes=1-2, bytes=3-4", "bytes=1-+2", "bytes=1 - 2",
    "bytes=١-٢", "bytes=1-2.0", "bytes=" + "9" * 5000 + "-4",
])
def test_ignore_unsupported_or_malformed_range(value):
    assert parse_byte_range(value) is None


@pytest.mark.parametrize(("value", "size"), [
    ("bytes=10-", 10), ("bytes=10-12", 10), ("bytes=-0", 10),
    ("bytes=-0000", 10), ("bytes=" + "9" * 5000 + "-", 10), ("bytes=0-0", 0),
])
def test_unsatisfiable_byte_range(value, size):
    with pytest.raises(RangeNotSatisfiable):
        parse_byte_range(value).resolve(size)


@pytest.mark.parametrize("correct_range", [True, False])
def test_s3_requests_only_selected_bytes_and_closes_body(correct_range):
    content = b"bc" if correct_range else b"abcde"
    body = BytesIO(content)
    client = Mock()
    client.get_object.return_value = {
        "Body": StreamingBody(body, len(content)),
        "ContentLength": len(content),
        "ContentRange": "bytes 1-2/5" if correct_range else None,
    }
    storage = S3Storage(client, "bucket")
    selection = ByteRange(1, 2), ObjectMetadata(5, '"test-etag"')
    if correct_range:
        with storage.open_read("key", selection=selection) as (length, chunks):
            assert length == 2
            assert b"".join(chunks) == b"bc"
    else:
        with pytest.raises(InvalidObjectRange), storage.open_read("key", selection=selection):
            pytest.fail("Unexpected S3 response became available to the caller")
    client.get_object.assert_called_once_with(Bucket="bucket", Key="key", Range="bytes=1-2", IfMatch='"test-etag"')
    assert body.closed
