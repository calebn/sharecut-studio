from __future__ import annotations

import base64
import contextlib
import hashlib
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
from xml.sax.saxutils import escape

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.util.object_store import ObjectStoreClient

MIB = 1024 * 1024
BLOCK = MIB
NS = "http://s3.amazonaws.com/doc/2006-03-01/"
BUCKET = "fake-bucket"


@dataclass(frozen=True)
class Profile:
    name: str
    echoes_part_checksums: bool
    requires_checksums_at_complete: bool
    equal_parts: bool
    lifecycle_needs_filter: bool
    rejects_trailer_checksums: bool
    min_part_bytes: int = 5 * MIB
    lifecycle_needs_md5: bool = False


S3 = Profile("s3", True, True, False, False, False)
R2 = Profile("r2", True, True, True, True, True, lifecycle_needs_md5=True)
MINIO = Profile("minio", False, False, False, False, True, lifecycle_needs_md5=True)
PROFILES = {p.name: p for p in (S3, R2, MINIO)}


@dataclass
class Fault:
    method: str = ""
    path_contains: str = ""
    kind: str = "drop"
    after_bytes: int = 0
    status: int = 500
    times: int = 1
    hits: int = 0

    def matches(self, method: str, target: str) -> bool:
        return (
            self.hits < self.times
            and (not self.method or self.method == method)
            and self.path_contains in target
        )


@dataclass
class StoredPart:
    path: Path
    size: int
    md5_hex: str
    sha256_b64: str | None


@dataclass
class Upload:
    key: str
    upload_id: str
    algorithm: str
    metadata: dict[str, str]
    parts: dict[int, StoredPart] = field(default_factory=dict)


@dataclass
class StoredObject:
    size: int
    etag: str
    sha256_hex: str
    path: Path | None = None
    seed: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)


def synthetic_bytes(seed: str, start: int, length: int) -> bytes:
    out = bytearray()
    pos = start
    end = start + length
    while pos < end:
        index, offset = divmod(pos, BLOCK)
        block = hashlib.sha256(f"{seed}:{index}".encode()).digest() * (BLOCK // 32)
        take = min(BLOCK - offset, end - pos)
        out += block[offset : offset + take]
        pos += take
    return bytes(out)


def synthetic_sha256(seed: str, size: int) -> str:
    digest = hashlib.sha256()
    pos = 0
    while pos < size:
        take = min(8 * MIB, size - pos)
        digest.update(synthetic_bytes(seed, pos, take))
        pos += take
    return digest.hexdigest()


def b64_sha256(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


def b64_md5(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode("ascii")


def put_url(url: str, data: bytes, headers: dict[str, str] | None = None) -> int:
    req = urllib.request.Request(url, data=data, method="PUT", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def write_relay_config(tmp_path: Path, endpoint_url: str, bucket: str, origin: str) -> Path:
    path = tmp_path / "relay.yaml"
    path.write_text(
        f"public_base_url: {origin}\n"
        "object_store:\n"
        f"  endpoint_url: {endpoint_url}\n"
        "  region: auto\n"
        f"  bucket: {bucket}\n"
        "  access_key_id: upload-id\n"
        "  secret_access_key: upload-secret\n",
        encoding="utf-8",
    )
    return path


def _xml(tag: str, body: str) -> bytes:
    return f'<?xml version="1.0" encoding="UTF-8"?><{tag} xmlns="{NS}">{body}</{tag}>'.encode()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(node: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in node if _local(c.tag) == name]


def _text(node: ET.Element, name: str) -> str:
    found = _children(node, name)
    return (found[0].text or "") if found else ""


class _Abort(Exception):
    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message or code


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        return None


class FakeS3Server:
    def __init__(
        self,
        profile: str | Profile = "s3",
        *,
        bucket: str = BUCKET,
        list_page_size: int = 1000,
        keep_object_bytes: bool = True,
        browser_origin: str | None = None,
    ) -> None:
        self.profile = PROFILES[profile] if isinstance(profile, str) else profile
        self.bucket = bucket
        self.list_page_size = list_page_size
        self.keep_object_bytes = keep_object_bytes
        self.browser_origin = browser_origin
        self.clock: Callable[[], float] = time.time
        self.faults: list[Fault] = []
        self.requests: list[tuple[str, str]] = []
        self.objects: dict[str, StoredObject] = {}
        self.uploads: dict[str, Upload] = {}
        self.lifecycle_xml: bytes | None = None
        self.cors_xml: bytes | None = None
        self.deny_bucket_config = False
        self.ignore_lifecycle_puts = False
        self.ignore_if_match = False
        self.ignore_range = False
        self.omit_etag = False
        self.reject_checksum_algorithm = False
        self.get_concurrency = 0
        self.max_get_concurrency = 0
        self.get_order: list[int] = []
        self.lock = threading.RLock()
        self._tmp = Path(tempfile.mkdtemp(prefix="fake-s3-"))
        self._server = _QuietServer(("127.0.0.1", 0), _make_handler(self))
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def endpoint_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def config(self) -> ObjectStoreConfig:
        return ObjectStoreConfig(
            endpoint_url=self.endpoint_url,
            region="auto",
            bucket=self.bucket,
            access_key_id="fake-key",
            secret_access_key="fake-secret",
        )

    def client(self) -> ObjectStoreClient:
        return ObjectStoreClient(self.config())

    def start(self) -> FakeS3Server:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
        shutil.rmtree(self._tmp, ignore_errors=True)

    def __enter__(self) -> FakeS3Server:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def inject(self, **kwargs: Any) -> Fault:
        fault = Fault(**kwargs)
        with self.lock:
            self.faults.append(fault)
        return fault

    def take_fault(self, method: str, target: str) -> Fault | None:
        with self.lock:
            for fault in self.faults:
                if fault.matches(method, target):
                    fault.hits += 1
                    return fault
        return None

    def add_generated_object(self, key: str, size: int, seed: str) -> StoredObject:
        obj = StoredObject(
            size,
            uuid.uuid4().hex,
            synthetic_sha256(seed, size) if size <= 64 * MIB else "",
            seed=seed,
        )
        with self.lock:
            self.objects[key] = obj
        return obj

    def open_uploads(self, prefix: str = "") -> list[Upload]:
        with self.lock:
            return [u for u in self.uploads.values() if u.key.startswith(prefix)]

    def count(self, method: str, needle: str) -> int:
        with self.lock:
            return sum(1 for m, t in self.requests if m == method and needle in t)

    def new_path(self) -> Path:
        return self._tmp / uuid.uuid4().hex

    def read_object(self, key: str) -> bytes:
        obj = self.objects[key]
        if obj.seed is not None:
            return synthetic_bytes(obj.seed, 0, obj.size)
        assert obj.path is not None
        return obj.path.read_bytes()


def _make_handler(srv: FakeS3Server) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: object) -> None:
            return None

        def _dispatch(self, method: str) -> None:
            parsed = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
            target = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
            with srv.lock:
                srv.requests.append((method, target))
            try:
                self._route(method, parsed.path, query, target)
            except _Abort as err:
                self._error(err.status, err.code, err.message)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def end_headers(self) -> None:
            if srv.browser_origin is not None:
                asked = self.headers.get("Access-Control-Request-Headers")
                self.send_header("Access-Control-Allow-Origin", srv.browser_origin)
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, PUT")
                self.send_header("Access-Control-Allow-Headers", asked or "*")
                self.send_header("Access-Control-Expose-Headers", "ETag")
            super().end_headers()

        def do_OPTIONS(self) -> None:
            if srv.browser_origin is None:
                self._error(403, "AccessForbidden", "CORS is not enabled for this bucket")
                return
            self.send_response(204)
            self.end_headers()

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_PUT(self) -> None:
            self._dispatch("PUT")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

        def do_HEAD(self) -> None:
            self._dispatch("HEAD")

        def _send(
            self,
            status: int,
            body: bytes = b"",
            headers: dict[str, str] | None = None,
            *,
            send_body: bool = True,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Date", formatdate(usegmt=True))
            if body and send_body:
                self.send_header("Content-Type", "application/xml")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if send_body:
                self.wfile.write(body)

        def _error(self, status: int, code: str, message: str) -> None:
            body = (
                f"<?xml version='1.0' encoding='UTF-8'?><Error><Code>{escape(code)}</Code>"
                f"<Message>{escape(message)}</Message></Error>"
            ).encode()
            self._send(status, body, send_body=self.command != "HEAD")
            if self.command != "HEAD":
                return

        def _hang_up(self) -> None:
            self.close_connection = True
            with contextlib.suppress(OSError):
                self.connection.shutdown(2)
            self.connection.close()

        def _body_chunks(self, fault: Fault | None) -> Iterator[bytes]:
            remaining = int(self.headers.get("Content-Length") or 0)
            received = 0
            while remaining > 0:
                if fault is not None and fault.kind == "drop" and received >= fault.after_bytes:
                    raise _Dropped
                limit = min(MIB, remaining)
                if fault is not None and fault.kind == "drop":
                    limit = min(limit, fault.after_bytes - received)
                chunk = self.rfile.read(limit)
                if not chunk:
                    raise _Dropped
                remaining -= len(chunk)
                received += len(chunk)
                yield chunk

        def _read_all(self, fault: Fault | None = None) -> bytes:
            return b"".join(self._body_chunks(fault))

        def _supplied(self, query: dict[str, str], name: str) -> str:
            return self.headers.get(name) or query.get(name, "")

        def _check_presign(self, query: dict[str, str]) -> None:
            stamp = query.get("X-Amz-Date")
            expires = query.get("X-Amz-Expires")
            if not stamp or not expires:
                return
            issued = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            if srv.clock() > issued.timestamp() + int(expires):
                raise _Abort(403, "AccessDenied", "Request has expired")

        def _route(self, method: str, path: str, query: dict[str, str], target: str) -> None:
            fault = srv.take_fault(method, target)
            if fault is not None and fault.kind == "status":
                self._read_all()
                raise _Abort(fault.status, "InternalError" if fault.status >= 500 else "Denied")
            self._check_presign(query)
            parts = unquote(path).lstrip("/").split("/", 1)
            if parts[0] != srv.bucket:
                raise _Abort(404, "NoSuchBucket")
            key = parts[1] if len(parts) > 1 else ""
            if (
                srv.profile.rejects_trailer_checksums
                and key
                and (
                    self.headers.get("x-amz-trailer")
                    or self.headers.get("x-amz-checksum-crc32")
                    or str(self.headers.get("x-amz-content-sha256", "")).startswith("STREAMING-")
                )
            ):
                self._read_all()
                raise _Abort(501, "NotImplemented", "trailing checksums are not supported")
            try:
                if not key:
                    self._bucket_op(method, query)
                else:
                    self._object_op(method, key, query, fault)
            except _Dropped:
                self._hang_up()

        def _bucket_op(self, method: str, query: dict[str, str]) -> None:
            if "lifecycle" in query or "cors" in query:
                self._config_op(method, "lifecycle" if "lifecycle" in query else "cors")
            elif method == "GET" and "uploads" in query:
                self._list_uploads(query)
            else:
                raise _Abort(405, "MethodNotAllowed")

        def _config_op(self, method: str, which: str) -> None:
            if srv.deny_bucket_config:
                self._read_all()
                raise _Abort(403, "AccessDenied")
            absent = (
                ("NoSuchLifecycleConfiguration", srv.lifecycle_xml)
                if which == "lifecycle"
                else ("NoSuchCORSConfiguration", srv.cors_xml)
            )
            if method == "GET":
                if absent[1] is None:
                    raise _Abort(404, absent[0])
                self._send(200, absent[1])
                return
            if method != "PUT":
                raise _Abort(405, "MethodNotAllowed")
            raw = self._read_all()
            if which == "lifecycle" and srv.profile.lifecycle_needs_md5:
                sent = self.headers.get("Content-MD5", "")
                if not sent:
                    raise _Abort(400, "MissingContentMD5", "Content-MD5 is required")
                if sent != b64_md5(raw):
                    raise _Abort(400, "BadDigest", "Content-MD5 mismatch")
            try:
                root = ET.fromstring(raw)
            except ET.ParseError as exc:
                raise _Abort(400, "MalformedXML") from exc
            if which == "lifecycle":
                self._validate_lifecycle(root)
                if not srv.ignore_lifecycle_puts:
                    srv.lifecycle_xml = raw
            else:
                srv.cors_xml = raw
            self._send(200)

        def _validate_lifecycle(self, root: ET.Element) -> None:
            for rule in _children(root, "Rule"):
                if srv.profile.lifecycle_needs_filter and _children(rule, "Prefix"):
                    raise _Abort(400, "MalformedXML", "legacy top-level Prefix is not supported")
                if not _children(rule, "Status"):
                    raise _Abort(400, "MalformedXML", "Rule needs a Status")

        def _list_uploads(self, query: dict[str, str]) -> None:
            prefix = query.get("prefix", "")
            ordered = sorted(srv.open_uploads(prefix), key=lambda u: (u.key, u.upload_id))
            marker = (query.get("key-marker", ""), query.get("upload-id-marker", ""))
            if marker[0]:
                ordered = [u for u in ordered if (u.key, u.upload_id) > marker]
            page = ordered[: max(1, srv.list_page_size)]
            truncated = len(ordered) > len(page)
            body = f"<Bucket>{escape(srv.bucket)}</Bucket><Prefix>{escape(prefix)}</Prefix>"
            body += f"<IsTruncated>{str(truncated).lower()}</IsTruncated>"
            if truncated and page:
                body += f"<NextKeyMarker>{escape(page[-1].key)}</NextKeyMarker>"
                body += f"<NextUploadIdMarker>{page[-1].upload_id}</NextUploadIdMarker>"
            for up in page:
                body += (
                    f"<Upload><Key>{escape(up.key)}</Key><UploadId>{up.upload_id}</UploadId>"
                    "<Initiated>2026-01-01T00:00:00.000Z</Initiated></Upload>"
                )
            self._send(200, _xml("ListMultipartUploadsResult", body))

        def _object_op(
            self, method: str, key: str, query: dict[str, str], fault: Fault | None
        ) -> None:
            if method == "POST" and "uploads" in query:
                self._create(key)
            elif method == "POST" and "uploadId" in query:
                self._complete(key, query["uploadId"])
            elif method == "PUT" and "uploadId" in query:
                self._upload_part(key, query, fault)
            elif method == "GET" and "uploadId" in query:
                self._list_parts(key, query)
            elif method == "DELETE" and "uploadId" in query:
                self._abort(key, query["uploadId"])
            elif method == "PUT":
                self._put_object(key, fault)
            elif method in {"GET", "HEAD"}:
                self._get(method, key, fault)
            elif method == "DELETE":
                with srv.lock:
                    obj = srv.objects.pop(key, None)
                if obj is not None and obj.path is not None:
                    obj.path.unlink(missing_ok=True)
                self._send(204)
            else:
                raise _Abort(405, "MethodNotAllowed")

        def _metadata(self) -> dict[str, str]:
            found = {name.lower(): value for name, value in self.headers.items()}
            return {name: value for name, value in found.items() if name.startswith("x-amz-meta-")}

        def _create(self, key: str) -> None:
            algorithm = self.headers.get("x-amz-checksum-algorithm", "")
            if algorithm and srv.reject_checksum_algorithm:
                raise _Abort(501, "NotImplemented", "checksum algorithms are not supported")
            if algorithm and algorithm != "SHA256":
                raise _Abort(400, "InvalidRequest", "only SHA256 is modelled")
            upload = Upload(key, uuid.uuid4().hex, algorithm, self._metadata())
            with srv.lock:
                srv.uploads[upload.upload_id] = upload
            body = (
                f"<Bucket>{escape(srv.bucket)}</Bucket><Key>{escape(key)}</Key>"
                f"<UploadId>{upload.upload_id}</UploadId>"
            )
            self._send(200, _xml("InitiateMultipartUploadResult", body))

        def _upload(self, key: str, upload_id: str) -> Upload:
            with srv.lock:
                upload = srv.uploads.get(upload_id)
            if upload is None or upload.key != key:
                raise _Abort(404, "NoSuchUpload")
            return upload

        def _upload_part(self, key: str, query: dict[str, str], fault: Fault | None) -> None:
            upload = self._upload(key, query["uploadId"])
            try:
                number = int(query.get("partNumber", ""))
            except ValueError as exc:
                raise _Abort(400, "InvalidArgument", "partNumber") from exc
            if not 1 <= number <= 10_000:
                raise _Abort(400, "InvalidArgument", "partNumber")
            path = srv.new_path()
            md5 = hashlib.md5(usedforsecurity=False)
            sha = hashlib.sha256()
            size = 0
            try:
                with path.open("wb") as out:
                    for chunk in self._body_chunks(fault):
                        out.write(chunk)
                        md5.update(chunk)
                        sha.update(chunk)
                        size += len(chunk)
            except _Dropped:
                path.unlink(missing_ok=True)
                raise
            sha_b64 = base64.b64encode(sha.digest()).decode("ascii")
            claimed = self._supplied(query, "x-amz-checksum-sha256")
            if claimed and claimed != sha_b64:
                path.unlink(missing_ok=True)
                raise _Abort(400, "BadDigest", "x-amz-checksum-sha256 mismatch")
            content_md5 = self.headers.get("Content-MD5", "")
            if content_md5 and content_md5 != base64.b64encode(md5.digest()).decode("ascii"):
                path.unlink(missing_ok=True)
                raise _Abort(400, "BadDigest", "Content-MD5 mismatch")
            if upload.algorithm == "SHA256" and not claimed:
                path.unlink(missing_ok=True)
                raise _Abort(400, "InvalidRequest", "part needs x-amz-checksum-sha256")
            stored = StoredPart(path, size, md5.hexdigest(), sha_b64 if claimed else None)
            with srv.lock:
                old = upload.parts.get(number)
                upload.parts[number] = stored
            if old is not None:
                old.path.unlink(missing_ok=True)
            self._send(200, headers={"ETag": f'"{stored.md5_hex}"'})

        def _list_parts(self, key: str, query: dict[str, str]) -> None:
            upload = self._upload(key, query["uploadId"])
            marker = int(query.get("part-number-marker") or 0)
            limit = min(int(query.get("max-parts") or 1000), srv.list_page_size)
            with srv.lock:
                numbers = sorted(n for n in upload.parts if n > marker)
                snapshot = {n: upload.parts[n] for n in numbers[:limit]}
            truncated = len(numbers) > limit
            body = (
                f"<Bucket>{escape(srv.bucket)}</Bucket><Key>{escape(key)}</Key>"
                f"<UploadId>{upload.upload_id}</UploadId>"
                f"<IsTruncated>{str(truncated).lower()}</IsTruncated>"
            )
            if truncated:
                body += f"<NextPartNumberMarker>{max(snapshot)}</NextPartNumberMarker>"
            for number, part in snapshot.items():
                body += (
                    f"<Part><PartNumber>{number}</PartNumber>"
                    "<LastModified>2026-01-01T00:00:00.000Z</LastModified>"
                    f'<ETag>"{part.md5_hex}"</ETag><Size>{part.size}</Size>'
                )
                if part.sha256_b64 and srv.profile.echoes_part_checksums:
                    body += f"<ChecksumSHA256>{part.sha256_b64}</ChecksumSHA256>"
                body += "</Part>"
            self._send(200, _xml("ListPartsResult", body))

        def _complete(self, key: str, upload_id: str) -> None:
            body = self._read_all()
            upload = self._upload(key, upload_id)
            try:
                root = ET.fromstring(body)
            except ET.ParseError as exc:
                raise _Abort(400, "MalformedXML") from exc
            claimed: list[tuple[int, str, str]] = []
            for node in _children(root, "Part"):
                claimed.append(
                    (
                        int(_text(node, "PartNumber") or 0),
                        _text(node, "ETag").strip('"'),
                        _text(node, "ChecksumSHA256"),
                    )
                )
            if not claimed:
                raise _Abort(400, "MalformedXML", "no parts")
            numbers = [c[0] for c in claimed]
            if numbers != sorted(set(numbers)):
                raise _Abort(400, "InvalidPartOrder")
            with srv.lock:
                stored = dict(upload.parts)
            sizes: list[int] = []
            for number, etag, checksum in claimed:
                part = stored.get(number)
                if part is None or part.md5_hex != etag:
                    raise _Abort(400, "InvalidPart", f"part {number}")
                if checksum and part.sha256_b64 != checksum:
                    raise _Abort(400, "InvalidPart", f"part {number} checksum")
                if (
                    srv.profile.requires_checksums_at_complete
                    and upload.algorithm == "SHA256"
                    and not checksum
                ):
                    raise _Abort(400, "InvalidRequest", f"part {number} needs ChecksumSHA256")
                sizes.append(part.size)
            for size in sizes[:-1]:
                if size < srv.profile.min_part_bytes:
                    raise _Abort(400, "EntityTooSmall")
            if srv.profile.equal_parts and (
                len(set(sizes[:-1])) > 1 or (len(sizes) > 1 and sizes[-1] > sizes[0])
            ):
                raise _Abort(400, "InvalidPart", "all non-trailing parts must have the same length")
            obj = self._assemble(upload, claimed)
            with srv.lock:
                srv.uploads.pop(upload_id, None)
                srv.objects[key] = obj
                for part in upload.parts.values():
                    part.path.unlink(missing_ok=True)
            body = f'<Bucket>{escape(srv.bucket)}</Bucket><Key>{escape(key)}</Key><ETag>"{obj.etag}"</ETag>'
            self._send(200, _xml("CompleteMultipartUploadResult", body))

        def _assemble(self, upload: Upload, claimed: list[tuple[int, str, str]]) -> StoredObject:
            digest = hashlib.sha256()
            etags = hashlib.md5(usedforsecurity=False)
            total = 0
            target = srv.new_path() if srv.keep_object_bytes else None
            out = target.open("wb") if target is not None else None
            try:
                for number, _etag, _checksum in claimed:
                    part = upload.parts[number]
                    etags.update(bytes.fromhex(part.md5_hex))
                    with part.path.open("rb") as src:
                        while chunk := src.read(MIB):
                            digest.update(chunk)
                            total += len(chunk)
                            if out is not None:
                                out.write(chunk)
            finally:
                if out is not None:
                    out.close()
            return StoredObject(
                total,
                f"{etags.hexdigest()}-{len(claimed)}",
                digest.hexdigest(),
                path=target,
                metadata=upload.metadata,
            )

        def _abort(self, key: str, upload_id: str) -> None:
            upload = self._upload(key, upload_id)
            with srv.lock:
                srv.uploads.pop(upload_id, None)
            for part in upload.parts.values():
                part.path.unlink(missing_ok=True)
            self._send(204)

        def _put_object(self, key: str, fault: Fault | None) -> None:
            path = srv.new_path()
            digest = hashlib.sha256()
            md5 = hashlib.md5(usedforsecurity=False)
            size = 0
            try:
                with path.open("wb") as out:
                    for chunk in self._body_chunks(fault):
                        out.write(chunk)
                        digest.update(chunk)
                        md5.update(chunk)
                        size += len(chunk)
            except _Dropped:
                path.unlink(missing_ok=True)
                raise
            obj = StoredObject(
                size, md5.hexdigest(), digest.hexdigest(), path=path, metadata=self._metadata()
            )
            with srv.lock:
                srv.objects[key] = obj
            self._send(200, headers={"ETag": f'"{obj.etag}"'})

        def _range(self, spec: str, size: int) -> tuple[int, int]:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", spec)
            if match is None or not (match.group(1) or match.group(2)):
                raise _Abort(416, "InvalidRange")
            if not match.group(1):
                start = max(0, size - int(match.group(2)))
                return start, size - 1
            start = int(match.group(1))
            end = min(int(match.group(2)), size - 1) if match.group(2) else size - 1
            if start >= size or end < start:
                raise _Abort(416, "InvalidRange")
            return start, end

        def _get(self, method: str, key: str, fault: Fault | None) -> None:
            with srv.lock:
                obj = srv.objects.get(key)
            if obj is None:
                raise _Abort(404, "NoSuchKey")
            etag = f'"{obj.etag}"'
            match = self.headers.get("If-Match")
            if match and not srv.ignore_if_match and match.strip('"') != obj.etag:
                raise _Abort(412, "PreconditionFailed")
            headers = {"ETag": etag, "Accept-Ranges": "bytes", **obj.metadata}
            if srv.omit_etag:
                del headers["ETag"]
            start, end, status = 0, obj.size - 1, 200
            spec = self.headers.get("Range")
            if spec and obj.size and not srv.ignore_range:
                start, end = self._range(spec, obj.size)
                status = 206
                headers["Content-Range"] = f"bytes {start}-{end}/{obj.size}"
            length = end - start + 1 if obj.size else 0
            if method == "HEAD":
                self.send_response(status)
                self.send_header("Content-Length", str(length))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                return
            self.send_response(status)
            self.send_header("Content-Length", str(length))
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self._stream(obj, start, length, fault)

        def _stream(self, obj: StoredObject, start: int, length: int, fault: Fault | None) -> None:
            with srv.lock:
                srv.get_concurrency += 1
                srv.max_get_concurrency = max(srv.max_get_concurrency, srv.get_concurrency)
                srv.get_order.append(start)
            try:
                limit = length
                if fault is not None and fault.kind == "drop":
                    limit = min(length, fault.after_bytes)
                sent = 0
                handle = obj.path.open("rb") if obj.path is not None else None
                try:
                    if handle is not None:
                        handle.seek(start)
                    while sent < limit:
                        take = min(MIB, limit - sent)
                        if handle is not None:
                            chunk = handle.read(take)
                        else:
                            assert obj.seed is not None
                            chunk = synthetic_bytes(obj.seed, start + sent, take)
                        self.wfile.write(chunk)
                        sent += len(chunk)
                finally:
                    if handle is not None:
                        handle.close()
                if limit < length:
                    raise _Dropped
            finally:
                with srv.lock:
                    srv.get_concurrency -= 1

    return Handler


class _Dropped(Exception):
    pass
