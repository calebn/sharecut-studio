"""Live checks of locally signed R2 temporary credentials on the dev bucket.

Needs: R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY and boto3.
Writes only under live-check/<random>/, deletes it and fails if anything is left.
Never prints a key, the account id or a token.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
import time
import uuid

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

BUCKET = "sharecut-dev"
PART = 5 * 1024 * 1024


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def client(key: str, secret: str, token: str | None = None):
    return boto3.client(
        "s3",
        endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        region_name="auto",
        aws_access_key_id=key,
        aws_secret_access_key=secret,
        aws_session_token=token,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def temporary(paths: list[str], *, scope=None, actions=None, ttl=3600, issued=None):
    """Sign a credential locally: no API call, the parent secret is the HMAC key."""
    account = os.environ["R2_ACCOUNT_ID"]
    parent = os.environ["R2_ACCESS_KEY_ID"]
    now = issued or int(time.time())
    claims = {
        "bucket": BUCKET,
        "paths": {"prefixPaths": paths},
        "sub": account,
        "iss": parent,
        "aud": f"{account}.r2.cloudflarestorage.com",
        "iat": now,
        "exp": now + ttl,
    }
    claims["actions" if actions else "scope"] = actions or scope
    message = ".".join(
        b64url(json.dumps(part).encode()) for part in ({"alg": "HS256", "typ": "JWT"}, claims)
    )
    signature = hmac.new(
        os.environ["R2_SECRET_ACCESS_KEY"].encode(), message.encode(), hashlib.sha256
    ).digest()
    jwt = f"{message}.{b64url(signature)}"
    token = base64.b64encode(f"jwt/{jwt}".encode()).decode()
    return client(parent, hashlib.sha256(jwt.encode()).hexdigest(), token)


def describe(exc: BaseException) -> str:
    """Type and error code only: a message can carry the account id or a signed URL."""
    if isinstance(exc, ClientError):
        return f"{exc.operation_name} {exc.response['Error'].get('Code', '')}"
    if isinstance(exc, KeyError):
        return f"KeyError {exc}"
    return type(exc).__name__


def outcome(fn) -> str:
    try:
        fn()
        return "ok"
    except ClientError as exc:
        return str(exc.response["ResponseMetadata"]["HTTPStatusCode"])


def main() -> int:
    parent = client(os.environ["R2_ACCESS_KEY_ID"], os.environ["R2_SECRET_ACCESS_KEY"])
    root = f"live-check/{uuid.uuid4().hex}/"
    mine, other, inbox = root + "px/t1/", root + "px/t2/", root + "inbox/w1/"
    failures = []

    def check(label: str, got: str, want: str) -> None:
        print(f"{'PASS' if got == want else 'FAIL'} {label}: {got}")
        if got != want:
            failures.append(label)

    def put(s3, key):
        return outcome(lambda: s3.put_object(Bucket=BUCKET, Key=key, Body=b"abc"))

    def get(s3, key):
        return outcome(lambda: s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())

    def listing(s3, **kw):
        return outcome(lambda: s3.list_objects_v2(Bucket=BUCKET, **kw))

    def multipart(s3, key):
        upload = s3.create_multipart_upload(Bucket=BUCKET, Key=key)["UploadId"]
        where = {"Bucket": BUCKET, "Key": key, "UploadId": upload}
        data = os.urandom(PART + 10)
        parts = [
            {"PartNumber": n, "ETag": s3.upload_part(**where, PartNumber=n, Body=chunk)["ETag"]}
            for n, chunk in enumerate((data[:PART], data[PART:]), 1)
        ]
        assert len(s3.list_parts(**where)["Parts"]) == 2
        s3.complete_multipart_upload(**where, MultipartUpload={"Parts": parts})
        assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == data

    try:
        parent.put_object(Bucket=BUCKET, Key=other + "x", Body=b"other")
        parent.put_object(Bucket=BUCKET, Key=inbox + "o", Body=b"part")
        rw = temporary([mine], scope="object-read-write")
        check("write inside prefix", put(rw, mine + "x"), "ok")
        check("multipart and ListParts", outcome(lambda: multipart(rw, mine + "big")), "ok")
        check("read outside prefix", get(rw, other + "x"), "403")
        check("write outside prefix", put(rw, other + "y"), "403")
        check("list without a prefix", listing(rw), "403")
        check("list own prefix", listing(rw, Prefix=mine), "ok")
        narrow = temporary(
            [inbox],
            actions=["GetObject", "HeadObject", "ListObjectsV2", "ListParts", "DeleteObject"],
        )
        check("actions: read", get(narrow, inbox + "o"), "ok")
        check("actions: write refused", put(narrow, inbox + "new"), "403")
        check(
            "actions: delete",
            outcome(lambda: narrow.delete_object(Bucket=BUCKET, Key=inbox + "o")),
            "ok",
        )
        now = int(time.time())
        for label, ttl, age, want in (
            ("expired", 60, 120, "403"),
            ("14 day ttl used after 6 days", 1_209_600, 6 * 86400, "ok"),
            ("14 day ttl used after 10 days", 1_209_600, 10 * 86400, "403"),
            ("issued in the future", 3600, -30 * 86400, "403"),
        ):
            s3 = temporary([mine], scope="object-read-write", ttl=ttl, issued=now - age)
            check(label, get(s3, mine + "x"), want)
    finally:

        def objects() -> list:
            return parent.list_objects_v2(Bucket=BUCKET, Prefix=root).get("Contents", [])

        def uploads() -> list:
            return parent.list_multipart_uploads(Bucket=BUCKET, Prefix=root).get("Uploads", [])

        try:
            for item in objects():
                parent.delete_object(Bucket=BUCKET, Key=item["Key"])
            for item in uploads():
                parent.abort_multipart_upload(
                    Bucket=BUCKET, Key=item["Key"], UploadId=item["UploadId"]
                )
            left = len(objects()) + len(uploads())
            check("cleanup", f"left {left}", "left 0")
        except Exception as exc:
            check("cleanup", describe(exc), "left 0")
        if "cleanup" in failures:
            print(f"remove {root} in {BUCKET} by hand")
    print(f"{len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit(describe(exc))
