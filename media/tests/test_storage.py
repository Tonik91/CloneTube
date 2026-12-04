import boto3
from botocore.stub import ANY, Stubber

from app.media.storage import PART_SIZE_BYTES, S3Storage


class BoundedSource:
    def __init__(self, content: bytes):
        self.content = content
        self.read_sizes: list[int] = []

    def read(self, size: int, /) -> bytes:
        assert size > 0
        self.read_sizes.append(size)
        chunk, self.content = self.content[:size], self.content[size:]
        return chunk


def test_small_nonseekable_upload_only_reads_the_source_with_a_bound():
    source = BoundedSource(b"small synthetic original")
    client = boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="stub",
        aws_secret_access_key="stub",
    )
    key = "originals/synthetic/source"
    with Stubber(client) as stub:
        stub.add_response(
            "put_object",
            {"ETag": '"test"'},
            {
                "Bucket": "test",
                "Key": key,
                "Body": ANY,
                "ContentType": "application/octet-stream",
                "ChecksumAlgorithm": "CRC32",
            },
        )
        S3Storage(client, "test").upload(key, source, "application/octet-stream")
        stub.assert_no_pending_responses()
    assert source.read_sizes == [PART_SIZE_BYTES]
    assert source.content == b""
