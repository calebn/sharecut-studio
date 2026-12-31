"""Deploy download_spike.mjs, measure B2 downloads through it, then delete it.

Usage: python3 live_download_check.py
Needs what live_mover_check.py needs (it is loaded from the same folder).
Downloads about 0.5 GiB from the B2 vault through a temporary workers.dev URL
that requires a random key. Also kills one queue invocation to see the retry.
Refuses to start if the Worker or queue exists, and deletes only what it made.
"""

from __future__ import annotations

import collections
import hashlib
import importlib.util
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from botocore.exceptions import ClientError

# Loaded by path: the sibling script is not an installed package.
_spec = importlib.util.spec_from_file_location(
    "live_mover_check", Path(__file__).with_name("live_mover_check.py")
)
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)

NAME = "sharecut-download-spike"
MIB = 1024 * 1024
SIZES = {"1 MiB": 1 * MIB, "64 MiB": 64 * MIB, "256 MiB": 256 * MIB}
RUNS = {"1 MiB": 5, "64 MiB": 4, "256 MiB": 1}
base.NAME = NAME  # exists(), teardown() and tail() act on this spike's names


def deploy(created: list[str], key: str) -> str:
    boundary = uuid.uuid4().hex
    metadata = {
        "main_module": "spike.mjs",
        "compatibility_date": "2026-12-01",
        "bindings": [
            {"type": "r2_bucket", "name": "R2", "bucket_name": base.R2_BUCKET},
            {"type": "secret_text", "name": "SPIKE_KEY", "text": key},
        ],
    }
    code = Path(__file__).with_name("download_spike.mjs").read_text()
    body = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{name}"'
        f"\r\nContent-Type: {kind}\r\n\r\n{text}\r\n"
        for name, kind, text in (
            ("metadata", "application/json", json.dumps(metadata)),
            ("spike.mjs", "application/javascript+module", code),
        )
    )
    base.api(
        "PUT",
        f"/workers/scripts/{NAME}",
        f"{body}--{boundary}--\r\n".encode(),
        f"multipart/form-data; boundary={boundary}",
    )
    created.append(f"/workers/scripts/{NAME}")
    queue = base.post("/queues", {"queue_name": NAME})["queue_id"]
    created.append(f"/queues/{queue}")
    settings = {"batch_size": 1, "max_retries": 2, "max_wait_time_ms": 0}
    base.post(
        f"/queues/{queue}/consumers",
        {"type": "worker", "script_name": NAME, "settings": settings},
    )
    base.post(f"/workers/scripts/{NAME}/subdomain", {"enabled": True})
    return queue


def fetch(url: str, headers: dict) -> tuple[int, int, str, str]:
    """Status, bytes read, SHA-256 and Content-Range. The body is streamed."""
    headers = {"User-Agent": "sharecut-spike", **headers}
    digest, size = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=300) as r:
            while chunk := r.read(MIB):
                digest.update(chunk)
                size += len(chunk)
            return r.status, size, digest.hexdigest(), r.headers.get("Content-Range", "")
    except urllib.error.HTTPError as exc:
        return exc.code, 0, "", ""
    except (urllib.error.URLError, ConnectionError, TimeoutError):
        return 0, size, "", ""


def main() -> int:
    env = os.environ
    r2 = base.s3_client(
        f"https://{env['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        "auto",
        env["R2_ACCESS_KEY_ID"],
        env["R2_SECRET_ACCESS_KEY"],
    )
    b2 = base.s3_client(
        "https://s3.us-east-005.backblazeb2.com",
        "us-east-005",
        env["B2_KEY_ID"],
        env["B2_APP_KEY"],
    )
    root = f"live-check/{uuid.uuid4().hex}/"
    failures = 0
    if base.exists():
        sys.exit(f"refusing to start: {NAME} already exists, remove the Worker and queue first")
    created: list[str] = []
    try:
        block = os.urandom(MIB)
        digests = {}
        for label, size in SIZES.items():
            data = block * (size // MIB)
            digests[label] = hashlib.sha256(data).hexdigest()
            b2.put_object(Bucket=base.B2_BUCKET, Key=root + str(size), Body=data)
            del data
        key = secrets.token_urlsafe(32)
        queue = deploy(created, key)
        url = f"https://{NAME}.{base.api('GET', '/workers/subdomain')['subdomain']}.workers.dev/"

        def target(size: int) -> str:
            return b2.generate_presigned_url(
                "get_object",
                Params={"Bucket": base.B2_BUCKET, "Key": root + str(size)},
                ExpiresIn=1800,
            )

        small = {"x-spike-key": key, "x-spike-target": target(MIB)}
        deadline = time.time() + 120
        while fetch(url, small)[0] != 200 and time.time() < deadline:
            time.sleep(5)
        events: list = []
        base.tail(events)
        check = fetch(url, {"x-spike-target": target(MIB)})[0]
        print(f"without the key: {check}")
        failures += check != 404
        for label, size in SIZES.items():
            start, seconds, good = len(events), [], 0
            for _ in range(RUNS[label]):
                began = time.time()
                status, read, digest, _range = fetch(
                    url, {"x-spike-key": key, "x-spike-target": target(size)}
                )
                seconds.append(time.time() - began)
                good += status == 200 and read == size and digest == digests[label]
            time.sleep(8)
            seen = [e for e in events[start:] if "cpuTime" in e]
            print(
                f"{label}: {good}/{RUNS[label]} match, seconds {min(seconds):.1f} to {max(seconds):.1f}, "
                f"{dict(collections.Counter(e['outcome'] for e in seen))}, "
                f"cpu ms {sorted(e['cpuTime'] for e in seen)}"
            )
            failures += good != RUNS[label]
        status, read, _digest, content_range = fetch(
            url,
            {"x-spike-key": key, "x-spike-target": target(64 * MIB), "Range": "bytes=100-199"},
        )
        print(f"range: {status}, {read} bytes, {content_range}")
        failures += (status, read) != (206, 100)

        start, out = len(events), root + "retry"
        base.post(f"/queues/{queue}/messages", {"body": {"out": out}, "content_type": "json"})
        result, began = None, time.time()
        while result is None and time.time() - began < 150:
            try:
                result = json.loads(r2.get_object(Bucket=base.R2_BUCKET, Key=out)["Body"].read())
            except ClientError:
                time.sleep(2)
        time.sleep(8)
        outcomes = [e["outcome"] for e in events[start:]]
        print(
            f"killed invocation: outcomes {outcomes}, delivered on attempt {result and result['attempts']}"
        )
        failures += not result
    finally:
        try:
            failures += not base.teardown(created)
        finally:
            failures += not base.clear(r2, b2, root)
            for item in b2.list_object_versions(Bucket=base.B2_BUCKET, Prefix=root).get(
                "Versions", []
            ):
                b2.delete_object(
                    Bucket=base.B2_BUCKET, Key=item["Key"], VersionId=item["VersionId"]
                )
            left = b2.list_object_versions(Bucket=base.B2_BUCKET, Prefix=root)
            left = len(left.get("Versions", [])) + len(left.get("DeleteMarkers", []))
            print(f"B2 versions left: {left}, Worker or queue left: {base.exists()}")
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit(base.describe(exc))
