"""Pydantic response schemas for Studio's Storage sheet. No schema carries a bucket key."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from podcast_mcp.services.media import FileProblem, StorageReportWire


class StorageBucketResponse(BaseModel):
    """One connected bucket: where it is, never its key."""

    name: str
    bucket: str
    endpoint_url: str
    region: str
    has_key: bool


class StorageJobRef(BaseModel):
    id: str
    kind: Literal["storage_sync", "storage_restore", "storage_release"]
    #: A copy job that only re-checks what is already in the bucket.
    verify_only: bool
    #: Studio started it by itself; a person's action stops it.
    automatic: bool


class StoragePanelResponse(BaseModel):
    """``GET /api/project/storage``: the status, its problems and this computer's buckets."""

    status: StorageReportWire
    problems: list[FileProblem]
    free_bytes: int | None
    #: How many originals "Free up space" would delete; ``status.files.freeable_bytes`` is their size.
    freeable_count: int
    buckets: list[StorageBucketResponse]
    #: The key file to make private, set only while it is readable by other users.
    secrets_file: str | None
    #: False on a browser that is not on the computer that runs ShareCut.
    can_manage_keys: bool
    recording_open: bool
    job: StorageJobRef | None
    #: Another episode whose copy holds the one copy slot, by folder name.
    other_copy: str | None


class StorageModeResponse(BaseModel):
    applied: bool
    changed: bool


class StorageJobStartedResponse(BaseModel):
    job_id: str


class StorageBucketSavedResponse(BaseModel):
    name: str
    has_key: bool


class StorageBucketRemovedResponse(BaseModel):
    removed: bool


class StorageBucketCheckResponse(BaseModel):
    name: str
    reachable: bool
