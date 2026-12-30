"""Provider-neutral S3-compatible object-store client."""

from __future__ import annotations

import base64
import hashlib
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO, Literal, Protocol, TypeAlias

from podcast_mcp.config.runtime import ObjectStoreConfig, load_object_store_config

log = logging.getLogger(__name__)

MULTIPART_PART_BYTES = 16 * 1024 * 1024
MULTIPART_MAX_PARTS = 10_000
MULTIPART_PROBE_PREFIX = "rec-uploads/.probe/"
PartChecksumMode = Literal["sha256", "md5"]
SHA256_UNSUPPORTED_CODES = frozenset(
    {"NotImplemented", "InvalidRequest", "InvalidArgument", "XAmzContentSHA256Mismatch"}
)
#: The piece a slowed-down range is read in.
PACED_CHUNK = 64 * 1024
RANGE_REJECTED_STATUSES = frozenset({403, 416})


class ByteSink(Protocol):
    def write(self, data: bytes | memoryview, /) -> int: ...


class ObjectTooLargeError(ValueError):
    """Raised when an object in the bucket exceeds the allowed byte limit."""


class MultipartUploadGoneError(RuntimeError):
    pass


class MultipartIncompleteError(ValueError):
    def __init__(self, missing: list[int]) -> None:
        super().__init__(f"multipart upload is missing parts: {missing}")
        self.missing = missing


class MultipartPartSizeError(ValueError):
    pass


class ObjectChangedError(RuntimeError):
    pass


class RangeReadError(RuntimeError):
    pass


class RangeRejectedError(RuntimeError):
    pass


@dataclass(frozen=True)
class ObjectHead:
    size: int
    etag: str
    metadata: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ObjectRange:
    length: int
    etag: str
    total: int


@dataclass(frozen=True)
class MultipartPart:
    part_number: int
    size: int
    etag: str
    checksum_sha256: str | None = None


@dataclass(frozen=True)
class MultipartUploadRef:
    object_key: str
    upload_id: str


def part_checksum_b64(mode: PartChecksumMode, data: bytes) -> str:
    if mode == "sha256":
        digest = hashlib.sha256(data).digest()
    else:
        digest = hashlib.md5(data, usedforsecurity=False).digest()
    return base64.b64encode(digest).decode("ascii")


def upload_part_headers(
    *, checksum_sha256_b64: str | None = None, content_md5_b64: str | None = None
) -> dict[str, str]:
    if (checksum_sha256_b64 is None) == (content_md5_b64 is None):
        raise ValueError("pass exactly one of checksum_sha256_b64 or content_md5_b64")
    if checksum_sha256_b64 is not None:
        return {"x-amz-checksum-sha256": checksum_sha256_b64}
    return {"Content-MD5": str(content_md5_b64)}


def s3_client_config() -> Any:
    from botocore.client import Config

    try:
        return Config(
            signature_version="s3v4",
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        )
    except TypeError:
        return Config(signature_version="s3v4")


def _quick_config() -> Any:
    from botocore.client import Config

    return s3_client_config().merge(
        Config(connect_timeout=5, read_timeout=15, retries={"max_attempts": 2})
    )


class StoredObjects(Protocol):
    """Whole objects that can be read in ranges and deleted."""

    def head_object(self, object_key: str) -> ObjectHead | None: ...

    def get_range(
        self,
        object_key: str,
        start: int,
        end: int,
        *,
        if_match: str,
        into: memoryview,
        on_read: Callable[[int], None] | None = None,
    ) -> ObjectRange: ...

    def delete_object(self, object_key: str) -> None: ...


class PartStore(StoredObjects, Protocol):
    """Multipart uploads, wherever the parts are kept.

    The video upload services go through this: a bucket (``ObjectStoreClient``) and the
    host's own folder (``services/record/video_peer_store.py``, #6041) both have it.
    """

    def probe_part_checksum_mode(self) -> PartChecksumMode: ...

    def create_multipart(
        self,
        object_key: str,
        *,
        content_type: str = ...,
        checksum: PartChecksumMode = ...,
    ) -> str: ...

    def list_multipart_uploads(self, prefix: str) -> list[MultipartUploadRef]: ...

    def presign_upload_part(
        self,
        object_key: str,
        upload_id: str,
        part_number: int,
        *,
        expires_in: int,
        content_length: int,
        checksum_sha256_b64: str | None = None,
        content_md5_b64: str | None = None,
    ) -> str: ...

    def list_parts(self, object_key: str, upload_id: str) -> list[MultipartPart]: ...

    def complete(
        self,
        object_key: str,
        upload_id: str,
        parts: list[MultipartPart],
        *,
        expected_size: int | None = None,
    ) -> str: ...

    def abort(self, object_key: str, upload_id: str) -> None: ...


class ObjectStoreClient:
    """Thin S3-compatible boto3 wrapper for upload, presign, and delete."""

    def __init__(self, cfg: ObjectStoreConfig, *, quick: bool = False) -> None:
        """``quick`` gives up on a dead endpoint in seconds, for a check a person waits on."""
        self._cfg = cfg
        self._checksum_mode: PartChecksumMode | None = None
        try:
            import boto3
        except ImportError as exc:
            raise RuntimeError(
                "boto3 is required for object-store media; "
                "install with: pip install 'podcast-mcp[object-store]'"
            ) from exc
        self._client = boto3.client(
            "s3",
            endpoint_url=cfg.endpoint_url,
            region_name=cfg.region,
            aws_access_key_id=cfg.access_key_id,
            aws_secret_access_key=cfg.secret_access_key,
            config=_quick_config() if quick else s3_client_config(),
        )

    @property
    def bucket(self) -> str:
        return self._cfg.bucket

    def object_exists(self, object_key: str) -> bool:
        """Return True if ``object_key`` is already in the bucket."""
        try:
            self._client.head_object(Bucket=self._cfg.bucket, Key=object_key)
        except Exception as exc:
            if _is_missing_key_error(exc):
                return False
            raise
        return True

    def upload_file(
        self,
        local_path: Path,
        object_key: str,
        *,
        content_type: str = "audio/mpeg",
        acl: str = "private",
        metadata: Mapping[str, str] | None = None,
        on_bytes: Callable[[int], None] | None = None,
    ) -> None:
        """``on_bytes`` hears each sent chunk; raising from it stops the upload (boto3 aborts)."""
        extra: dict[str, Any] = {"ContentType": content_type, "ACL": acl}
        if metadata:
            extra["Metadata"] = dict(metadata)
        self._client.upload_file(
            str(local_path),
            self._cfg.bucket,
            object_key,
            ExtraArgs=extra,
            Callback=on_bytes,
        )

    def upload_fileobj(
        self,
        source: BinaryIO,
        object_key: str,
        *,
        content_type: str = "audio/mpeg",
        acl: str = "private",
    ) -> None:
        """Upload an already-open source; boto3 must not reopen its pathname."""
        self._client.upload_fileobj(
            source,
            self._cfg.bucket,
            object_key,
            ExtraArgs={"ContentType": content_type, "ACL": acl},
        )

    def presigned_get_url(self, object_key: str, *, expires_in: int) -> str:
        url = self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._cfg.bucket, "Key": object_key},
            ExpiresIn=max(1, int(expires_in)),
        )
        if self._cfg.cdn_endpoint and isinstance(url, str):
            from urllib.parse import urlparse, urlunparse

            parsed = urlparse(url)
            cdn = urlparse(self._cfg.cdn_endpoint)
            url = urlunparse(
                (
                    cdn.scheme or parsed.scheme,
                    cdn.netloc or parsed.netloc,
                    parsed.path,
                    "",
                    parsed.query,
                    "",
                )
            )
        return str(url)

    def presigned_put_url(
        self,
        object_key: str,
        *,
        expires_in: int,
        content_type: str = "application/octet-stream",
        content_length: int | None = None,
    ) -> str:
        """Mint a short-lived presigned PUT URL against the writable store endpoint."""
        params: dict[str, Any] = {
            "Bucket": self._cfg.bucket,
            "Key": object_key,
            "ContentType": content_type,
        }
        if content_length is not None:
            params["ContentLength"] = int(content_length)
        url = self._client.generate_presigned_url(
            "put_object",
            Params=params,
            ExpiresIn=max(1, int(expires_in)),
        )
        return str(url)

    def head_object_size(self, object_key: str) -> int | None:
        """Return the object's ContentLength in bytes, or ``None`` if absent."""
        try:
            resp = self._client.head_object(Bucket=self._cfg.bucket, Key=object_key)
        except Exception as exc:
            if _is_missing_key_error(exc):
                return None
            raise
        return int(resp["ContentLength"])

    def head_object(self, object_key: str) -> ObjectHead | None:
        try:
            resp = self._client.head_object(Bucket=self._cfg.bucket, Key=object_key)
        except Exception as exc:
            if _is_missing_key_error(exc):
                return None
            raise
        return ObjectHead(
            int(resp["ContentLength"]),
            str(resp.get("ETag") or ""),
            {str(k).lower(): str(v) for k, v in (resp.get("Metadata") or {}).items()},
        )

    def get_range(
        self,
        object_key: str,
        start: int,
        end: int,
        *,
        if_match: str,
        into: memoryview,
        on_read: Callable[[int], None] | None = None,
    ) -> ObjectRange:
        """Fill *into* with the range. *on_read* is called after each piece read, which is
        then small, so that the caller can slow the read down."""
        want = end - start + 1
        if start < 0 or want <= 0 or want > len(into):
            raise ValueError("range does not fit the buffer")
        try:
            resp = self._client.get_object(
                Bucket=self._cfg.bucket,
                Key=object_key,
                Range=f"bytes={start}-{end}",
                IfMatch=if_match,
            )
        except Exception as exc:
            if _error_code(exc) == "PreconditionFailed" or _http_status(exc) == 412:
                raise ObjectChangedError(object_key) from exc
            if _is_missing_key_error(exc):
                raise FileNotFoundError(f"object not found: {object_key}") from exc
            if _http_status(exc) in RANGE_REJECTED_STATUSES:
                raise RangeRejectedError(
                    f"the store refused the range ({_http_status(exc)})"
                ) from exc
            if is_transient(exc):
                raise RangeReadError(type(exc).__name__) from exc
            raise
        body = resp["Body"]
        got = 0
        try:
            for chunk in body.iter_chunks(chunk_size=PACED_CHUNK if on_read else 1024 * 1024):
                if got + len(chunk) > want:
                    raise RangeReadError("the store sent more than the range asked for")
                into[got : got + len(chunk)] = chunk
                got += len(chunk)
                if on_read is not None:
                    on_read(len(chunk))
        except RangeReadError:
            raise
        except Exception as exc:
            if is_transient(exc):
                raise RangeReadError(type(exc).__name__) from exc
            raise
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
        if got != want:
            raise RangeReadError(f"short read: {got} of {want} bytes")
        total = str(resp.get("ContentRange") or "").rpartition("/")[2]
        return ObjectRange(got, str(resp.get("ETag") or ""), int(total) if total.isdigit() else -1)

    def download_file(self, object_key: str, dest: ByteSink) -> None:
        """Stream ``object_key`` into ``dest`` in order; ``FileNotFoundError`` when it is absent."""
        try:
            resp = self._client.get_object(Bucket=self._cfg.bucket, Key=object_key)
        except Exception as exc:
            if _is_missing_key_error(exc):
                raise FileNotFoundError(f"object not found: {object_key}") from exc
            raise
        body = resp["Body"]
        try:
            for chunk in body.iter_chunks(chunk_size=1024 * 1024):
                dest.write(chunk)
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()

    def download_bytes(self, object_key: str, *, max_bytes: int) -> bytes:
        """Download ``object_key`` enforcing ``max_bytes`` before and during streaming.

        Raises ``FileNotFoundError`` when the object is missing and ``ObjectTooLargeError``
        when ``ContentLength`` or streamed chunks exceed ``max_bytes``.
        """
        limit = max(0, int(max_bytes))
        try:
            resp = self._client.get_object(Bucket=self._cfg.bucket, Key=object_key)
        except Exception as exc:
            if _is_missing_key_error(exc):
                raise FileNotFoundError(f"object not found: {object_key}") from exc
            raise
        body = resp["Body"]
        try:
            raw_length = resp.get("ContentLength")
            if raw_length is not None and int(raw_length) > limit:
                raise ObjectTooLargeError(f"object exceeds {limit} bytes")
            chunks: list[bytes] = []
            total = 0
            for chunk in body.iter_chunks(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > limit:
                    raise ObjectTooLargeError(f"object exceeds {limit} bytes")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()

    def delete_object(self, object_key: str) -> None:
        self._client.delete_object(Bucket=self._cfg.bucket, Key=object_key)

    def create_multipart(
        self,
        object_key: str,
        *,
        content_type: str = "application/octet-stream",
        checksum: PartChecksumMode = "sha256",
        metadata: Mapping[str, str] | None = None,
    ) -> str:
        params: dict[str, Any] = {
            "Bucket": self._cfg.bucket,
            "Key": object_key,
            "ContentType": content_type,
            "ACL": "private",
        }
        if checksum == "sha256":
            params["ChecksumAlgorithm"] = "SHA256"
        if metadata:
            params["Metadata"] = dict(metadata)
        resp = self._client.create_multipart_upload(**params)
        return str(resp["UploadId"])

    def upload_part(
        self, object_key: str, upload_id: str, part_number: int, body: BytesIO
    ) -> MultipartPart:
        """Send one part of an upload made with ``checksum="md5"``, checked by its MD5."""
        size = body.getbuffer().nbytes
        resp = self._client.upload_part(
            Bucket=self._cfg.bucket,
            Key=object_key,
            UploadId=upload_id,
            PartNumber=part_number,
            Body=body,
            ContentLength=size,
            ContentMD5=part_checksum_b64("md5", body.getvalue()),
        )
        return MultipartPart(part_number, size, str(resp["ETag"]))

    def presign_upload_part(
        self,
        object_key: str,
        upload_id: str,
        part_number: int,
        *,
        expires_in: int,
        content_length: int,
        checksum_sha256_b64: str | None = None,
        content_md5_b64: str | None = None,
    ) -> str:
        if isinstance(part_number, bool) or not 1 <= part_number <= MULTIPART_MAX_PARTS:
            raise MultipartPartSizeError(f"part number must be 1 to {MULTIPART_MAX_PARTS}")
        if isinstance(content_length, bool) or not 0 < content_length <= MULTIPART_PART_BYTES:
            raise MultipartPartSizeError(f"a part must be 1 to {MULTIPART_PART_BYTES} bytes")
        upload_part_headers(
            checksum_sha256_b64=checksum_sha256_b64, content_md5_b64=content_md5_b64
        )
        params: dict[str, Any] = {
            "Bucket": self._cfg.bucket,
            "Key": object_key,
            "UploadId": upload_id,
            "PartNumber": int(part_number),
            "ContentLength": int(content_length),
        }
        if checksum_sha256_b64 is not None:
            params["ChecksumSHA256"] = checksum_sha256_b64
        else:
            params["ContentMD5"] = content_md5_b64
        url = self._client.generate_presigned_url(
            "upload_part", Params=params, ExpiresIn=max(1, int(expires_in))
        )
        return str(url)

    def list_parts(self, object_key: str, upload_id: str) -> list[MultipartPart]:
        found: dict[int, MultipartPart] = {}
        marker = 0
        while True:
            params: dict[str, Any] = {
                "Bucket": self._cfg.bucket,
                "Key": object_key,
                "UploadId": upload_id,
            }
            if marker:
                params["PartNumberMarker"] = marker
            try:
                resp = self._client.list_parts(**params)
            except Exception as exc:
                if _error_code(exc) == "NoSuchUpload":
                    raise MultipartUploadGoneError(object_key) from exc
                raise
            for raw in resp.get("Parts") or []:
                number = int(raw["PartNumber"])
                found[number] = MultipartPart(
                    number,
                    int(raw["Size"]),
                    str(raw["ETag"]),
                    raw.get("ChecksumSHA256") or None,
                )
            if not resp.get("IsTruncated"):
                return [found[number] for number in sorted(found)]
            next_marker = int(resp.get("NextPartNumberMarker") or 0)
            if next_marker <= marker:
                return [found[number] for number in sorted(found)]
            marker = next_marker

    def complete(
        self,
        object_key: str,
        upload_id: str,
        parts: list[MultipartPart],
        *,
        expected_size: int | None = None,
    ) -> str:
        ordered = validated_parts(parts, expected_size)
        payload = []
        for part in ordered:
            entry: dict[str, Any] = {"PartNumber": part.part_number, "ETag": part.etag}
            if part.checksum_sha256:
                entry["ChecksumSHA256"] = part.checksum_sha256
            payload.append(entry)
        try:
            resp = self._client.complete_multipart_upload(
                Bucket=self._cfg.bucket,
                Key=object_key,
                UploadId=upload_id,
                MultipartUpload={"Parts": payload},
            )
        except Exception as exc:
            if _error_code(exc) == "NoSuchUpload":
                raise MultipartUploadGoneError(object_key) from exc
            raise
        if expected_size is not None and self.head_object_size(object_key) != expected_size:
            raise MultipartPartSizeError("completed object size differs from the declared size")
        return str(resp.get("ETag") or "")

    def abort(self, object_key: str, upload_id: str) -> None:
        try:
            self._client.abort_multipart_upload(
                Bucket=self._cfg.bucket, Key=object_key, UploadId=upload_id
            )
        except Exception as exc:
            if _error_code(exc) != "NoSuchUpload":
                raise

    def list_multipart_uploads(self, prefix: str) -> list[MultipartUploadRef]:
        refs: list[MultipartUploadRef] = []
        key_marker = ""
        id_marker = ""
        while True:
            params: dict[str, Any] = {"Bucket": self._cfg.bucket, "Prefix": prefix}
            if key_marker:
                params["KeyMarker"] = key_marker
            if id_marker:
                params["UploadIdMarker"] = id_marker
            resp = self._client.list_multipart_uploads(**params)
            refs.extend(
                MultipartUploadRef(str(item["Key"]), str(item["UploadId"]))
                for item in resp.get("Uploads") or []
            )
            if not resp.get("IsTruncated"):
                return refs
            key_marker = str(resp.get("NextKeyMarker") or "")
            id_marker = str(resp.get("NextUploadIdMarker") or "")
            if not key_marker and not id_marker:
                return refs

    def probe_part_checksum_mode(self) -> PartChecksumMode:
        if self._checksum_mode is not None:
            return self._checksum_mode
        key = f"{MULTIPART_PROBE_PREFIX}{uuid.uuid4().hex}"
        body = b"probe"
        digest = part_checksum_b64("sha256", body)
        upload_id = ""
        mode: PartChecksumMode = "md5"
        try:
            upload_id = self.create_multipart(key, checksum="sha256")
            self._client.upload_part(
                Bucket=self._cfg.bucket,
                Key=key,
                UploadId=upload_id,
                PartNumber=1,
                Body=body,
                ChecksumSHA256=digest,
            )
            listed = self.list_parts(key, upload_id)
            if listed and listed[0].checksum_sha256 == digest:
                mode = "sha256"
        except Exception as exc:
            if _error_code(exc) not in SHA256_UNSUPPORTED_CODES:
                raise
        finally:
            if upload_id:
                try:
                    self.abort(key, upload_id)
                except Exception as exc:
                    log.warning("probe upload not aborted: %s", type(exc).__name__)
        self._checksum_mode = mode
        return mode


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        err = response.get("Error")
        return str(err.get("Code") or "") if isinstance(err, dict) else ""
    return ""


def _http_status(exc: BaseException) -> int:
    response = getattr(exc, "response", None)
    meta = response.get("ResponseMetadata") if isinstance(response, dict) else None
    status = meta.get("HTTPStatusCode") if isinstance(meta, dict) else None
    return int(status) if isinstance(status, int) else 0


def is_transient(exc: BaseException) -> bool:
    from botocore.exceptions import BotoCoreError

    if isinstance(exc, (BotoCoreError, OSError)):
        return True
    status = _http_status(exc)
    return status == 429 or status >= 500


def validated_parts(parts: list[MultipartPart], expected_size: int | None) -> list[MultipartPart]:
    ordered = sorted(parts, key=lambda p: p.part_number)
    if not ordered:
        raise MultipartIncompleteError([1])
    numbers = [p.part_number for p in ordered]
    if len(set(numbers)) != len(numbers):
        raise MultipartPartSizeError("duplicate part numbers")
    missing = sorted(set(range(1, numbers[-1] + 1)) - set(numbers))
    if missing or numbers[0] != 1:
        raise MultipartIncompleteError(missing or [1])
    if numbers[-1] > MULTIPART_MAX_PARTS:
        raise MultipartPartSizeError("too many parts")
    if any(p.size != MULTIPART_PART_BYTES for p in ordered[:-1]):
        raise MultipartPartSizeError(
            f"every part but the last must be {MULTIPART_PART_BYTES} bytes"
        )
    if not 0 < ordered[-1].size <= MULTIPART_PART_BYTES:
        raise MultipartPartSizeError("the last part must be 1 to 16 MiB")
    if expected_size is not None and sum(p.size for p in ordered) != expected_size:
        raise MultipartPartSizeError("parts do not add up to the declared size")
    return ordered


def _is_missing_key_error(exc: BaseException) -> bool:
    """True for S3-compatible ``head_object`` 404 / NoSuchKey responses."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    err = response.get("Error") or {}
    code = str(err.get("Code") or "") if isinstance(err, dict) else ""
    metadata = response.get("ResponseMetadata") or {}
    status = metadata.get("HTTPStatusCode") if isinstance(metadata, dict) else None
    return code in {"404", "NoSuchKey", "NotFound"} or status == 404


ObjectStoreClientInput: TypeAlias = ObjectStoreConfig | ObjectStoreClient | None


def resolve_object_store_client(
    value: ObjectStoreClientInput,
    *,
    config_loader: Callable[[], ObjectStoreConfig | None] = load_object_store_config,
    client_factory: Callable[[ObjectStoreConfig], ObjectStoreClient] = ObjectStoreClient,
) -> ObjectStoreClient | None:
    """Return an existing client, construct one from config, or disable object storage."""
    if value is None:
        config = config_loader()
        return client_factory(config) if config is not None else None
    if isinstance(value, ObjectStoreConfig):
        return client_factory(value)
    return value


__all__ = [
    "MULTIPART_MAX_PARTS",
    "MULTIPART_PART_BYTES",
    "MULTIPART_PROBE_PREFIX",
    "ByteSink",
    "MultipartIncompleteError",
    "MultipartPart",
    "MultipartPartSizeError",
    "MultipartUploadGoneError",
    "MultipartUploadRef",
    "ObjectChangedError",
    "ObjectHead",
    "ObjectRange",
    "ObjectStoreClient",
    "ObjectStoreClientInput",
    "ObjectStoreConfig",
    "ObjectTooLargeError",
    "PartChecksumMode",
    "PartStore",
    "RangeReadError",
    "RangeRejectedError",
    "StoredObjects",
    "is_transient",
    "load_object_store_config",
    "part_checksum_b64",
    "resolve_object_store_client",
    "s3_client_config",
    "upload_part_headers",
    "validated_parts",
]
