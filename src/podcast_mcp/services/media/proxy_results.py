from typing import Any

from typing_extensions import NotRequired, TypedDict


class ObjectStoreUploaded(TypedDict):
    object_store_prefix: str


class ProxyCleared(TypedDict):
    cleared: bool


class ProxyGeometry(TypedDict):
    chunk_sec: float
    overlap_ms: int
    chunk_count: int
    duration_sec: float
    codec: str
    bitrate_kbps: int


class ProxyDescriptor(TypedDict):
    hash: str
    chunk_sec: float
    overlap_ms: int
    chunk_count: int
    duration_sec: float
    urls: list[str]
    chunk_hashes: NotRequired[list[str]]


class ProxyOccurrence(TypedDict):
    artifactId: str
    outputTrackId: str
    bakesMutes: bool


class ProxyManifest(TypedDict):
    revision: str
    project_basis: dict[str, Any]
    tracks: dict[str, ProxyDescriptor]
    artifacts: dict[str, ProxyDescriptor]
    occurrences: dict[str, ProxyOccurrence]
