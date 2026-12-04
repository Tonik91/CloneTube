"""Exercise storage with API service credentials and synthetic, unique objects."""

import hashlib
import os
from dataclasses import dataclass
from uuid import uuid4

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError

from app.media.storage import PART_SIZE_BYTES, S3Storage
from app.settings import read_secret


@dataclass
class Source:
    remaining: int
    interrupt: bool = False

    def read(self, size: int, /) -> bytes:
        if size < 0:
            raise ValueError("The smoke stream requires explicitly bounded reads")
        if self.interrupt and not self.remaining:
            raise OSError("synthetic stream interruption")
        count = min(size, self.remaining)
        self.remaining -= count
        return b"x" * count


def expect_status(s3_call, expected: set[int], *, code: str | None = None, **parameters) -> None:
    try:
        s3_call(**parameters)
    except ClientError as error:
        actual = error.response["ResponseMetadata"]["HTTPStatusCode"]
        if actual in expected and (code is None or error.response["Error"]["Code"] == code):
            return
        raise AssertionError(
            f"Expected HTTP {sorted(expected)} ({code}), "
            f"received {actual} ({error.response['Error']['Code']})"
        ) from error
    raise AssertionError(f"Expected S3 operation to fail with HTTP {sorted(expected)}")


def smoke() -> None:
    environment = os.environ
    endpoint = environment["S3_ENDPOINT_URL"]
    bucket = environment["S3_BUCKET"]
    region = environment.get("S3_REGION", "us-east-1")
    prefix = f"originals/{uuid4()}/"
    key = prefix + "source"
    failed_key = prefix + "interrupted"
    anonymous_key = prefix + "unsigned"
    anonymous = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        config=Config(signature_version=UNSIGNED, s3={"addressing_style": "path"}),
    )
    service = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=environment["S3_ACCESS_KEY_ID"],
        aws_secret_access_key=read_secret(
            environment["S3_SECRET_ACCESS_KEY_FILE"]
        ).get_secret_value(),
        config=Config(s3={"addressing_style": "path"}),
    )

    S3Storage.from_environment(environment).check_ready()
    storage = S3Storage(service, bucket)
    multipart_calls: list[tuple[str, int]] = []
    upload_id = None

    def record_multipart(model, http_response, parsed, **_event) -> None:
        nonlocal upload_id
        multipart_calls.append((model.name, http_response.status_code))
        if model.name == "CreateMultipartUpload" and parsed.get("Key") == failed_key:
            upload_id = parsed.get("UploadId")

    for operation in ("CreateMultipartUpload", "UploadPart", "AbortMultipartUpload"):
        service.meta.events.register(f"after-call.s3.{operation}", record_multipart)

    try:
        expect_status(service.list_objects_v2, {403}, Bucket=bucket, Prefix="outside/")
        for size, multipart in ((65536, False), (PART_SIZE_BYTES + 263, True)):
            storage.upload(key, Source(size), "application/octet-stream")
            metadata = storage.stat(key)
            assert metadata.size == size
            assert ("-" in metadata.etag) == multipart
            expected_digest = hashlib.sha256(b"x" * size).digest()
            observed = hashlib.sha256()
            with storage.read(key) as chunks:
                for chunk in chunks:
                    observed.update(chunk)
            assert observed.digest() == expected_digest
            assert list(storage.keys(prefix)) == [key]

        expect_status(anonymous.get_object, {403}, Bucket=bucket, Key=key)
        expect_status(anonymous.head_object, {403}, Bucket=bucket, Key=key)
        expect_status(anonymous.list_objects_v2, {403}, Bucket=bucket, Prefix=prefix)
        expect_status(anonymous.put_object, {403}, Bucket=bucket, Key=anonymous_key, Body=b"x")
        expect_status(anonymous.delete_object, {403}, Bucket=bucket, Key=key)
        assert storage.stat(key).size == PART_SIZE_BYTES + 263
        assert list(storage.keys(prefix)) == [key]

        multipart_calls.clear()
        upload_id = None
        try:
            storage.upload(
                failed_key, Source(PART_SIZE_BYTES, interrupt=True), "application/octet-stream"
            )
        except OSError as error:
            if str(error) != "synthetic stream interruption":
                raise
        else:
            raise AssertionError("Expected synthetic interruption to reach the caller")
        assert multipart_calls == [
            ("CreateMultipartUpload", 200),
            ("UploadPart", 200),
            ("AbortMultipartUpload", 204),
        ]
        assert list(storage.keys(prefix)) == [key]
        assert upload_id is not None
        expect_status(
            service.list_parts, {404}, code="NoSuchUpload",
            Bucket=bucket, Key=failed_key, UploadId=upload_id,
        )
        upload_id = None

        storage.delete(key)
        assert list(storage.keys(prefix)) == []
        expect_status(service.head_object, {403, 404}, Bucket=bucket, Key=key)
    finally:
        if upload_id is not None:
            try:
                service.abort_multipart_upload(Bucket=bucket, Key=failed_key, UploadId=upload_id)
            except ClientError as error:
                if error.response["Error"]["Code"] != "NoSuchUpload":
                    raise
        storage.delete(key)
        storage.delete(failed_key)
        storage.delete(anonymous_key)
    print("S3 smoke passed: scoped read/list, PUT, multipart/abort, HEAD, DELETE, anonymous 403")


if __name__ == "__main__":
    smoke()
