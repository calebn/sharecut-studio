"""Live upload, download, multipart and presigned-URL checks for the dev buckets.

Usage: python3 live_storage_check.py r2 | b2

Reads keys from the environment and never prints them, the account id or any
signed URL.
r2: R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY (bucket sharecut-dev)
b2: B2_KEY_ID, B2_APP_KEY (bucket sharecut-vault-dev)
Writes only under live-check/<random>/ and deletes what it wrote. It fails if
anything is left.
S3_ENDPOINT and S3_BUCKET override the target (for a local S3 server).
Needs: pip install boto3
"""

from __future__ import annotations

import base64
import hashlib
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

PART = 5 * 1024 * 1024


def target(name: str) -> tuple[str, str, str, str, str]:
    env = os.environ
    if name == "r2":
        account = "" if "S3_ENDPOINT" in env else env["R2_ACCOUNT_ID"]
        endpoint = f"https://{account}.r2.cloudflarestorage.com"
        region, bucket = "auto", "sharecut-dev"
        key, secret = env["R2_ACCESS_KEY_ID"], env["R2_SECRET_ACCESS_KEY"]
    elif name == "b2":
        endpoint = "https://s3.us-east-005.backblazeb2.com"
        region, bucket = "us-east-005", "sharecut-vault-dev"
        key, secret = env["B2_KEY_ID"], env["B2_APP_KEY"]
    else:
        sys.exit("usage: live_storage_check.py r2|b2")
    return env.get("S3_ENDPOINT", endpoint), region, env.get("S3_BUCKET", bucket), key, secret


def http(method: str, url: str, body: bytes | None = None, headers: dict | None = None):
    """Status, body and ETag. A status of 0 means the server dropped the request."""
    headers = {"Content-Type": "application/octet-stream", **(headers or {})}
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read(), resp.headers.get("ETag", "")
    except urllib.error.HTTPError as exc:
        return exc.code, b"", ""
    except (urllib.error.URLError, ConnectionError, TimeoutError):
        return 0, b"", ""


def run(name: str) -> int:
    endpoint, region, bucket, key, secret = target(name)
    s3 = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=key,
        aws_secret_access_key=secret,
        config=Config(
            signature_version="s3v4",
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            # Bucket subdomains. Claude cloud sessions fail on path-style R2 and B2 URLs.
            s3={"addressing_style": "path" if "S3_ENDPOINT" in os.environ else "virtual"},
        ),
    )
    prefix = f"live-check/{uuid.uuid4().hex}/"
    failures = []

    def check(label: str, ok: bool, detail: str = "") -> None:
        print(f"{'PASS' if ok else 'FAIL'} {label} {detail}".rstrip())
        if not ok:
            failures.append(label)

    def info(label: str, value: object) -> None:
        print(f"INFO {label}: {value}")

    def code(fn) -> str:
        try:
            fn()
            return "accepted"
        except ClientError as exc:
            status = exc.response["ResponseMetadata"]["HTTPStatusCode"]
            return f"{status} {exc.response['Error'].get('Code', '')}".rstrip()
        except BotoCoreError as exc:
            # B2 can drop the connection instead of answering a header it refuses.
            return type(exc).__name__

    def sign(op: str, expires: int = 900, **params) -> str:
        return s3.generate_presigned_url(op, Params={"Bucket": bucket, **params}, ExpiresIn=expires)

    data = os.urandom(PART + 1234)
    try:
        small = prefix + "small.bin"
        s3.put_object(Bucket=bucket, Key=small, Body=data[:4096])
        got = s3.get_object(Bucket=bucket, Key=small)["Body"].read()
        check("upload and download", got == data[:4096])
        got = s3.get_object(Bucket=bucket, Key=small, Range="bytes=100-199")["Body"].read()
        check("ranged download", got == data[100:200])

        put_key = prefix + "presigned.bin"
        url = sign("put_object", Key=put_key, ContentLength=4096)
        status, _, _ = http("PUT", url, data[:4096])
        check("presigned PUT", status == 200, str(status))
        status, body, _ = http("GET", sign("get_object", Key=put_key))
        check("presigned GET", status == 200 and body == data[:4096], str(status))
        url = sign("put_object", Key=prefix + "short.bin", ContentLength=4096)
        status, _, _ = http("PUT", url, data[:4000])
        check("signed length refuses a short body", 400 <= status < 500, str(status))
        info(
            "create-only PUT onto an existing object (If-None-Match)",
            code(lambda: s3.put_object(Bucket=bucket, Key=small, Body=b"x", IfNoneMatch="*")),
        )
        wrong = base64.b64encode(hashlib.sha256(b"other").digest()).decode()
        info(
            "wrong x-amz-checksum-sha256",
            code(
                lambda: s3.put_object(
                    Bucket=bucket, Key=prefix + "sum.bin", Body=b"x", ChecksumSHA256=wrong
                )
            ),
        )

        big = prefix + "multipart.bin"
        upload = s3.create_multipart_upload(Bucket=bucket, Key=big)["UploadId"]
        chunks = [data[:PART], data[PART:]]
        parts = []
        for number, chunk in enumerate(chunks, 1):
            url = sign(
                "upload_part",
                Key=big,
                UploadId=upload,
                PartNumber=number,
                ContentLength=len(chunk),
            )
            status, _, etag = http("PUT", url, chunk)
            check(f"presigned UploadPart {number}", status == 200 and bool(etag), str(status))
            parts.append({"PartNumber": number, "ETag": etag})
        listed = s3.list_parts(Bucket=bucket, Key=big, UploadId=upload).get("Parts", [])
        check("ListParts sizes", [p["Size"] for p in listed] == [len(c) for c in chunks])
        s3.complete_multipart_upload(
            Bucket=bucket, Key=big, UploadId=upload, MultipartUpload={"Parts": parts}
        )
        got = s3.get_object(Bucket=bucket, Key=big)["Body"].read()
        check("multipart object matches", got == data)

        dead = s3.create_multipart_upload(Bucket=bucket, Key=prefix + "abort.bin")["UploadId"]
        url = sign("upload_part", Key=prefix + "abort.bin", UploadId=dead, PartNumber=1)
        status, _, _ = http("PUT", url, data[:PART])
        check("presigned UploadPart before abort", status == 200, str(status))
        s3.abort_multipart_upload(Bucket=bucket, Key=prefix + "abort.bin", UploadId=dead)
        status = code(lambda: s3.list_parts(Bucket=bucket, Key=prefix + "abort.bin", UploadId=dead))
        check("abort removes the upload", status.startswith("404"), status)

        url = sign("get_object", expires=1, Key=small)
        time.sleep(3)
        status, _, _ = http("GET", url)
        # R2 answers 403 and B2 answers 401.
        check("expired URL refused", status in (401, 403), str(status))
    except Exception as exc:
        # The message can carry the endpoint, which holds the R2 account id.
        detail = type(exc).__name__
        if isinstance(exc, ClientError):
            detail = f"{exc.operation_name} {exc.response['Error'].get('Code', '')}"
        check("run stopped early", False, detail)
    finally:
        try:
            left = cleanup(s3, bucket, prefix, versioned=name == "b2")
            check("cleanup", left == 0, f"left {left} under {prefix}")
        except Exception as exc:
            check("cleanup", False, f"{type(exc).__name__}, remove {prefix} by hand")
    print(f"{len(failures)} failed")
    return 1 if failures else 0


def cleanup(s3, bucket: str, prefix: str, *, versioned: bool) -> int:
    """Delete everything under prefix and return how much is still there."""

    def uploads() -> list:
        return s3.list_multipart_uploads(Bucket=bucket, Prefix=prefix).get("Uploads", [])

    def objects() -> list:
        if not versioned:
            found = s3.list_objects_v2(Bucket=bucket, Prefix=prefix)
            return [{"Key": i["Key"]} for i in found.get("Contents", [])]
        # B2 keeps hidden versions, which a plain listing does not show.
        found = s3.list_object_versions(Bucket=bucket, Prefix=prefix)
        items = found.get("Versions", []) + found.get("DeleteMarkers", [])
        return [{"Key": i["Key"], "VersionId": i["VersionId"]} for i in items]

    for upload in uploads():
        s3.abort_multipart_upload(Bucket=bucket, Key=upload["Key"], UploadId=upload["UploadId"])
    found = objects()
    for item in found:
        s3.delete_object(Bucket=bucket, **item)
    print(f"INFO cleanup: deleted {len(found)}")
    return len(objects()) + len(uploads())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: live_storage_check.py r2|b2")
    sys.exit(run(sys.argv[1]))
