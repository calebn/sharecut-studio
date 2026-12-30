"""Review-share media: local MP3 + optional object storage upload / presign."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    effective_review_version_id,
    encode_version_mp3,
    get_version,
    list_shares,
    share_holds_media,
    version_audio_path,
    version_mp3_path,
)
from podcast_mcp.services.media.review_results import (
    ReviewCleared,
    ReviewMp3Encoded,
    ReviewObjectStoreUploaded,
)
from podcast_mcp.util.datetime_utils import now_iso as _now_iso
from podcast_mcp.util.object_store import (
    ObjectStoreClient,
    ObjectStoreConfig,
    load_object_store_config,
    resolve_object_store_client,
)
from podcast_mcp.util.pinned_media import open_pinned_media
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger(__name__)

_PRESIGN_MAX_SEC = 900


def _object_store_client(
    object_store: ObjectStoreConfig | ObjectStoreClient | None,
) -> ObjectStoreClient | None:
    return resolve_object_store_client(
        object_store,
        config_loader=load_object_store_config,
        client_factory=ObjectStoreClient,
    )


def review_guest_audio_path(project: EpisodeProject, version_id: str) -> Path:
    """Prefer frozen mix.mp3 for guests; fall back to mix.wav.

    The MP3 is about a tenth of the WAV, so a link's sound fits the relay's monthly traffic
    (#6044) and a slow connection.
    """
    mp3 = version_mp3_path(project, version_id)
    if mp3 is not None:
        return mp3
    return version_audio_path(project, version_id)


def media_type_for_path(path: Path) -> str:
    if path.suffix.lower() == ".mp3":
        return "audio/mpeg"
    return "audio/wav"


def object_store_key_for_version(project: EpisodeProject, version_id: str) -> str:
    ver = get_version(project, version_id)
    digest = (ver.sha256 or version_id)[:64]
    return f"review/{version_id}/{digest}.mp3"


def presign_ttl_seconds(expires_at: str | None) -> int:
    """Seconds a media URL may last: up to 15 minutes, within the share's remaining life.

    0 means the share has expired and nothing is to be signed.
    """
    if not expires_at:
        return _PRESIGN_MAX_SEC
    try:
        exp = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except ValueError:
        return _PRESIGN_MAX_SEC
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=UTC)
    remaining = int((exp - datetime.now(UTC)).total_seconds())
    return max(0, min(_PRESIGN_MAX_SEC, remaining))


def ensure_version_mp3(ws: ProjectWorkspace, version_id: str) -> Path:
    """Encode mix.mp3 when missing and persist ``mp3_relpath``."""
    existing = version_mp3_path(ws.project, version_id)
    if existing is not None:
        return existing

    def mutate(p: EpisodeProject) -> ReviewMp3Encoded:
        path = encode_version_mp3(p, version_id)
        return {"mp3_relpath": get_version(p, version_id).mp3_relpath, "path": str(path)}

    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    result = submit_system_mutation(
        ws,
        "encode review mp3",
        mutate,
        mode="mutate",
        client_id="system:review_media",
        projection="full",
        history=SystemHistorySpec(
            before="before encode review mp3",
            after="after encode review mp3",
        ),
    )
    return Path(result["path"])


def review_version_awaits_upload(project: EpisodeProject, version_id: str) -> bool:
    """Whether object storage is configured and doesn't hold this version's audio yet."""
    if _object_store_client(None) is None:
        return False
    return not get_version(project, version_id).object_store_uploaded_at


def upload_review_version_to_object_store(
    ws: ProjectWorkspace,
    version_id: str,
    *,
    object_store: ObjectStoreConfig | ObjectStoreClient | None = None,
) -> str | None:
    """Upload mix.mp3 to object storage when configured; persist object key on the version.

    Returns the object key, or None when object storage is not configured.
    """
    client = _object_store_client(object_store)
    if client is None:
        return None

    with operation(project_ref(ws.project)):
        mp3 = ensure_version_mp3(ws, version_id)
        ver = get_version(ws.project, version_id)
        key = ver.object_store_key or object_store_key_for_version(ws.project, version_id)
        if ver.object_store_key and ver.object_store_uploaded_at:
            # Already uploaded for this version - skip re-upload.
            return ver.object_store_key

        with open_pinned_media(mp3) as source:
            client.upload_fileobj(source, key, content_type="audio/mpeg")
        uploaded_at = _now_iso()

        def mutate(p: EpisodeProject) -> ReviewObjectStoreUploaded:
            v = get_version(p, version_id)
            v.object_store_key = key
            v.object_store_uploaded_at = uploaded_at
            return {"object_store_key": key, "object_store_uploaded_at": uploaded_at}

        from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

        submit_system_mutation(
            ws,
            "object store upload review mp3",
            mutate,
            mode="mutate",
            client_id="system:review_media",
            projection="full",
            history=SystemHistorySpec(
                before="before object store upload review mp3",
                after="after object store upload review mp3",
            ),
        )
        return key


def presigned_review_audio_url(
    project: EpisodeProject,
    version_id: str,
    *,
    expires_at: str | None = None,
    object_store: ObjectStoreConfig | ObjectStoreClient | None = None,
) -> str | None:
    """Return a short-lived GET URL when the version has an object-store key."""
    ver = get_version(project, version_id)
    if not ver.object_store_key:
        return None
    client = _object_store_client(object_store)
    if client is None:
        return None
    ttl = presign_ttl_seconds(expires_at)
    if not ttl:
        return None
    return client.presigned_get_url(ver.object_store_key, expires_in=ttl)


def delete_object_store_object_if_unused(
    ws: ProjectWorkspace,
    version_id: str,
    *,
    object_store: ObjectStoreConfig | ObjectStoreClient | None = None,
) -> bool:
    """Delete an object-store object when no active shares reference the version."""
    ver = get_version(ws.project, version_id)
    key = ver.object_store_key
    if not key:
        return False
    active = [
        row
        for row in list_shares(ws.project)
        if share_holds_media(row)
        and (
            row.get("review_version_id") == version_id
            or effective_review_version_id(ws.project, row) == version_id
        )
    ]
    if active:
        return False

    client = _object_store_client(object_store)
    if client is None:
        return False

    try:
        client.delete_object(key)
    except Exception:
        log.warning("Failed to delete object storage object %s", key, exc_info=True)
        return False

    def mutate(p: EpisodeProject) -> ReviewCleared:
        v = get_version(p, version_id)
        v.object_store_key = None
        v.object_store_uploaded_at = None
        return {"cleared": True}

    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    try:
        submit_system_mutation(
            ws,
            "clear object store review key",
            mutate,
            mode="mutate",
            client_id="system:review_media",
            projection="full",
            history=SystemHistorySpec(
                before="before clear object store review key",
                after="after clear object store review key",
            ),
        )
    except Exception:
        log.warning("Cleared object storage object but failed to update project", exc_info=True)
    return True
