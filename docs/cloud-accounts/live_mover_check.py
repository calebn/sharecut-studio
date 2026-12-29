"""Deploy mover_spike.mjs, move test data from R2 to B2 through it, then delete it.

Usage: python3 live_mover_check.py
Needs: R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, B2_KEY_ID,
B2_APP_KEY, CLOUDFLARE_API_TOKEN (any placeholder in a Claude cloud session),
boto3 and websocket-client. The account needs a workers.dev subdomain.
Moves 1 GiB twice: without and with hashing in the Worker. No B2 key is given
to the Worker; each message carries one presigned part URL.
"""

from __future__ import annotations

import collections
import hashlib
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlparse

import boto3
import websocket
from botocore.client import Config
from botocore.exceptions import ClientError

NAME = "sharecut-mover-spike"
PART = 64 * 1024 * 1024
PARTS = 16
R2_BUCKET, B2_BUCKET = "sharecut-dev", "sharecut-vault-dev"


def s3_client(endpoint: str, region: str, key: str, secret: str):
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=key,
        aws_secret_access_key=secret,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def api(method: str, path: str, body: bytes | None = None, kind="application/json"):
    account = os.environ["R2_ACCOUNT_ID"]
    request = urllib.request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{account}{path}",
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {os.environ['CLOUDFLARE_API_TOKEN']}",
            "Content-Type": kind,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)["result"]
    except urllib.error.HTTPError as exc:
        # The path holds the account id, so report only the method and errors.
        raise RuntimeError(f"{method} {exc.code} {exc.read().decode()[:300]}") from None


def post(path: str, value: dict):
    return api("POST", path, json.dumps(value).encode())


def deploy() -> str:
    boundary = uuid.uuid4().hex
    metadata = {
        "main_module": "mover.mjs",
        "compatibility_date": "2026-12-01",
        "bindings": [{"type": "r2_bucket", "name": "R2", "bucket_name": R2_BUCKET}],
    }
    code = Path(__file__).with_name("mover_spike.mjs").read_text()
    body = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{name}"'
        f"\r\nContent-Type: {kind}\r\n\r\n{text}\r\n"
        for name, kind, text in (
            ("metadata", "application/json", json.dumps(metadata)),
            ("mover.mjs", "application/javascript+module", code),
        )
    )
    api(
        "PUT",
        f"/workers/scripts/{NAME}",
        f"{body}--{boundary}--\r\n".encode(),
        f"multipart/form-data; boundary={boundary}",
    )
    queue = post("/queues", {"queue_name": NAME})["queue_id"]
    settings = {"batch_size": 1, "max_retries": 0, "max_wait_time_ms": 0}
    post(
        f"/queues/{queue}/consumers",
        {"type": "worker", "script_name": NAME, "settings": settings},
    )
    return queue


def teardown() -> None:
    for queue in api("GET", "/queues"):
        if queue["queue_name"] == NAME:
            for consumer in api("GET", f"/queues/{queue['queue_id']}/consumers"):
                api("DELETE", f"/queues/{queue['queue_id']}/consumers/{consumer['consumer_id']}")
            api("DELETE", f"/queues/{queue['queue_id']}")
    api("DELETE", f"/workers/scripts/{NAME}")


def tail(events: list) -> None:
    """Collect one event per invocation: outcome and CPU time."""
    proxy = urlparse(os.environ.get("HTTPS_PROXY", ""))
    options = {}
    if proxy.hostname:
        options = {"http_proxy_host": proxy.hostname, "http_proxy_port": proxy.port}
        options["proxy_type"] = "http"
    if ca := os.environ.get("SSL_CERT_FILE"):
        options["sslopt"] = {"ca_certs": ca}
    url = post(f"/workers/scripts/{NAME}/tails", {})["url"]
    socket = websocket.create_connection(url, subprotocols=["trace-v1"], timeout=600, **options)

    def read() -> None:
        try:
            while True:
                if message := socket.recv():
                    events.append(json.loads(message))
        except (websocket.WebSocketException, OSError):
            return

    threading.Thread(target=read, daemon=True).start()
    time.sleep(8)


def main() -> int:
    env = os.environ
    r2 = s3_client(
        f"https://{env['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        "auto",
        env["R2_ACCESS_KEY_ID"],
        env["R2_SECRET_ACCESS_KEY"],
    )
    b2 = s3_client(
        "https://s3.us-east-005.backblazeb2.com",
        "us-east-005",
        env["B2_KEY_ID"],
        env["B2_APP_KEY"],
    )
    root = f"live-check/{uuid.uuid4().hex}/"
    source = root + "source"
    base = os.urandom(PART)
    failures = 0
    try:
        upload = r2.create_multipart_upload(Bucket=R2_BUCKET, Key=source)["UploadId"]
        md5, sha, parts = [], [], []
        for index in range(PARTS):
            chunk = index.to_bytes(4, "big") + base[4:]
            md5.append(hashlib.md5(chunk, usedforsecurity=False).hexdigest())
            sha.append(hashlib.sha256(chunk).hexdigest())
            done = r2.upload_part(
                Bucket=R2_BUCKET, Key=source, UploadId=upload, PartNumber=index + 1, Body=chunk
            )
            parts.append({"PartNumber": index + 1, "ETag": done["ETag"]})
        r2.complete_multipart_upload(
            Bucket=R2_BUCKET, Key=source, UploadId=upload, MultipartUpload={"Parts": parts}
        )
        queue = deploy()
        time.sleep(45)
        events: list = []
        tail(events)
        for hashing in (False, True):
            start = len(events)
            key = f"{root}target-{int(hashing)}"
            target = b2.create_multipart_upload(Bucket=B2_BUCKET, Key=key)["UploadId"]
            where = {"Bucket": B2_BUCKET, "Key": key, "UploadId": target}
            outputs = []
            began = time.time()
            for index in range(PARTS):
                url = b2.generate_presigned_url(
                    "upload_part",
                    Params={**where, "PartNumber": index + 1, "ContentLength": PART},
                    ExpiresIn=1800,
                )
                output = f"{root}out/{int(hashing)}-{index}"
                outputs.append(output)
                message = {"url": url, "key": source, "offset": index * PART, "length": PART}
                message |= {"hash": hashing, "out": output}
                post(f"/queues/{queue}/messages", {"body": message, "content_type": "json"})
            results: dict = {}
            while len(results) < PARTS and time.time() - began < 150:
                for output in outputs:
                    if output not in results:
                        try:
                            body = r2.get_object(Bucket=R2_BUCKET, Key=output)["Body"].read()
                            results[output] = json.loads(body)
                        except ClientError:
                            pass
                time.sleep(2)
            listed = b2.list_parts(**where).get("Parts", [])
            good = sum(
                p["Size"] == PART and p["ETag"].strip('"') == md5[p["PartNumber"] - 1]
                for p in listed
            )
            time.sleep(8)
            seen = events[start:]
            cpu = sorted(e["cpuTime"] for e in seen if "cpuTime" in e)
            digests = sum(results.get(o, {}).get("sha256") == sha[i] for i, o in enumerate(outputs))
            print(
                f"{'sha256' if hashing else 'no hash'}: {good}/{PARTS} parts match, "
                f"{time.time() - began:.0f}s, {dict(collections.Counter(e['outcome'] for e in seen))}, "
                f"cpu ms min/median/max {(cpu[0], cpu[len(cpu) // 2], cpu[-1]) if cpu else None}"
                + (f", digests {digests}/{PARTS}" if hashing else "")
            )
            # Hashing is expected to fail on the free plan; the plain move must not.
            failures += not hashing and good != PARTS
            b2.abort_multipart_upload(**where)
    finally:
        teardown()
        for bucket, s3 in ((R2_BUCKET, r2), (B2_BUCKET, b2)):
            for item in s3.list_multipart_uploads(Bucket=bucket, Prefix=root).get("Uploads", []):
                s3.abort_multipart_upload(Bucket=bucket, Key=item["Key"], UploadId=item["UploadId"])
        for item in r2.list_objects_v2(Bucket=R2_BUCKET, Prefix=root).get("Contents", []):
            r2.delete_object(Bucket=R2_BUCKET, Key=item["Key"])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
