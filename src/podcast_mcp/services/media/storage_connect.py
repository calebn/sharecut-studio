"""Check a bucket before it is saved, and save it only when the check passes.

Every copy depends on the bucket keeping the sha256 ShareCut puts in an object's metadata, so
the check writes a small object with that metadata, reads both back and deletes it. A refused
delete is not a failure: a key that may not delete can still copy and get back. Upstream errors
are reported and logged by type only, since their text can carry the endpoint or the key id.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.services.media.bucket_setup import BucketSetupError
from podcast_mcp.services.media.storage_profiles import (
    ByoCredentials,
    ByoProfile,
    ByoProfileError,
    ByoProfileStore,
)
from podcast_mcp.services.media.storage_relocate import add_profile
from podcast_mcp.services.media.storage_sync import SHA256_METADATA, SyncStore
from podcast_mcp.util.object_store import ObjectStoreClient

log = logging.getLogger(__name__)

PROBE_PREFIX = "sharecut-probe/"
PROBE_OK = "The bucket stores and returns files with their checksum."
_PROBE_BYTES = 64


class ProbeStore(SyncStore, Protocol):
    def download_bytes(self, object_key: str, *, max_bytes: int) -> bytes: ...


ProbeFactory = Callable[[ObjectStoreConfig], ProbeStore]


def _quick_client(config: ObjectStoreConfig) -> ProbeStore:
    return ObjectStoreClient(config, quick=True)


def probe_bucket(config: ObjectStoreConfig, client_factory: ProbeFactory | None = None) -> str:
    """Write, check, read and delete one small object. Raises ``BucketSetupError``."""
    data = os.urandom(_PROBE_BYTES)
    sha256 = hashlib.sha256(data).hexdigest()
    key = f"{PROBE_PREFIX}{uuid.uuid4().hex}"
    step = "connect"
    try:
        client = (client_factory or _quick_client)(config)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "probe"
            source.write_bytes(data)
            step = "write"
            client.upload_file(
                source,
                key,
                content_type="application/octet-stream",
                metadata={SHA256_METADATA: sha256},
            )
        step = "check"
        head = client.head_object(key)
        kept = (
            head is not None
            and head.size == len(data)
            and head.metadata.get(SHA256_METADATA) == sha256
        )
        step = "read"
        read = client.download_bytes(key, max_bytes=len(data))
    except Exception as exc:
        log.warning("storage bucket check failed at %s: %s", step, type(exc).__name__)
        raise BucketSetupError(
            f"The bucket could not be used: the {step} step failed ({type(exc).__name__})."
        ) from None
    try:
        client.delete_object(key)
    except Exception as exc:
        log.warning("storage bucket check could not delete its file: %s", type(exc).__name__)
    if not kept or read != data:
        raise BucketSetupError(
            "The bucket could not be used: it did not keep the file and its checksum."
        )
    return PROBE_OK


def connect_profile(
    profile: ByoProfile,
    credentials: ByoCredentials,
    *,
    replace: bool = False,
    profiles: ByoProfileStore | None = None,
    probe: Callable[[ObjectStoreConfig], str] | None = None,
) -> None:
    """Check the bucket, then save the profile. A failed check saves nothing."""
    store = profiles or ByoProfileStore()
    if not replace and store.get(profile.name) is not None:
        raise ByoProfileError(
            f"A profile named {profile.name} already exists.", code="storage_profile_exists"
        )
    config = ObjectStoreConfig(
        endpoint_url=profile.endpoint_url.strip(),
        region=profile.region.strip(),
        bucket=profile.bucket.strip(),
        access_key_id=credentials.access_key_id.strip(),
        secret_access_key=credentials.secret_access_key.strip(),
    )
    try:
        (probe or probe_bucket)(config)
    except BucketSetupError as exc:
        raise ByoProfileError(str(exc), code="storage_check_failed") from None
    add_profile(profile, credentials, replace=replace, profiles=store)


__all__ = ["PROBE_OK", "PROBE_PREFIX", "connect_profile", "probe_bucket"]
