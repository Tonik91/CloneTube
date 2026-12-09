"""Private object storage used by the API and media processes."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config

from app.media.byte_ranges import ByteRange
from app.settings import read_secret


PART_SIZE_BYTES = 8 * 1024 * 1024
STREAM_CHUNK_BYTES = 256 * 1024


class Readable(Protocol):
    """A source that fills a bounded read unless it reaches EOF."""

    def read(self, size: int, /) -> bytes: ...


class _UploadReader:
    def __init__(self, source: Readable) -> None:
        self._source = source
        self._eof = False

    def read(self, size: int = -1, /) -> bytes:
        if self._eof or size == 0:
            return b""
        # The SDK calls read() after sampling a single-PUT stream to EOF.
        # A call before EOF must still have an explicit bound.
        if not 0 < size <= PART_SIZE_BYTES:
            raise ValueError("S3 upload reads must be bounded to one part before EOF")
        chunk = self._source.read(size)
        if len(chunk) > size:
            raise ValueError("S3 upload source exceeded the requested read size")
        self._eof = len(chunk) < size
        return chunk


@dataclass(frozen=True)
class ObjectMetadata:
    size: int
    etag: str


@dataclass(frozen=True)
class ListedObject:
    key: str
    modified_at: datetime


class InvalidObjectRange(Exception):
    pass


class S3Storage:
    def __init__(self, client, bucket: str) -> None:
        self._client = client
        self._bucket = bucket
        self._upload_config = TransferConfig(
            multipart_threshold=PART_SIZE_BYTES,
            multipart_chunksize=PART_SIZE_BYTES,
            use_threads=False,
            preferred_transfer_client="classic",
        )

    @classmethod
    def from_environment(cls, environment: Mapping[str, str]) -> "S3Storage":
        secret = read_secret(environment["S3_SECRET_ACCESS_KEY_FILE"])
        client = boto3.client(
            "s3",
            endpoint_url=environment["S3_ENDPOINT_URL"],
            region_name=environment.get("S3_REGION", "us-east-1"),
            aws_access_key_id=environment["S3_ACCESS_KEY_ID"],
            aws_secret_access_key=secret.get_secret_value(),
            config=Config(
                connect_timeout=3,
                read_timeout=10,
                retries={"total_max_attempts": 2},
                s3={"addressing_style": "path"},
            ),
        )
        return cls(client, environment["S3_BUCKET"])

    def check_ready(self) -> None:
        self._client.list_objects_v2(Bucket=self._bucket, Prefix="originals/", MaxKeys=1)

    def upload(self, key: str, source: Readable, content_type: str) -> None:
        # The caller bounds the input and signals interruption by raising on read.
        self._client.upload_fileobj(
            _UploadReader(source),
            self._bucket,
            key,
            ExtraArgs={"ContentType": content_type},
            Config=self._upload_config,
        )

    def stat(self, key: str) -> ObjectMetadata:
        response = self._client.head_object(Bucket=self._bucket, Key=key)
        return ObjectMetadata(size=response["ContentLength"], etag=response["ETag"])

    @contextmanager
    def read(self, key: str) -> Iterator[Iterator[bytes]]:
        with self.open_read(key) as (_, chunks):
            yield chunks

    @contextmanager
    def open_read(
        self, key: str, *, selection: tuple[ByteRange, ObjectMetadata] | None = None,
    ) -> Iterator[tuple[int, Iterator[bytes]]]:
        params = {"Bucket": self._bucket, "Key": key}
        if selection is not None:
            byte_range, metadata = selection
            params["Range"] = f"bytes={byte_range.start}-{byte_range.end}"
            params["IfMatch"] = metadata.etag

        response = self._client.get_object(**params)
        body = response["Body"]
        try:
            length = response["ContentLength"]
            if selection is not None and (
                length != byte_range.length
                or response.get("ContentRange") != f"bytes {byte_range.start}-{byte_range.end}/{metadata.size}"
            ):
                raise InvalidObjectRange
            yield length, body.iter_chunks(chunk_size=STREAM_CHUNK_BYTES)
        finally:
            body.close()

    def keys(self, prefix: str) -> Iterator[str]:
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                yield item["Key"]

    def list_batch(self, prefix: str, after: str, limit: int) -> tuple[ListedObject, ...]:
        response = self._client.list_objects_v2(
            Bucket=self._bucket, Prefix=prefix, StartAfter=after, MaxKeys=limit
        )
        return tuple(ListedObject(item["Key"], item["LastModified"]) for item in response.get("Contents", []))

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=key)
