from typing import Any

from typing_extensions import TypedDict


class UploadFileRow(TypedDict):
    file_sha256: str
    byte_length: int
    expected_parts: int | None
    acked_ns: int
    join_offset_ms: int
    clipping_regions: list[list[int]] | None
    clipping_truncated: bool
    landed: bool
    land_failed: bool
    held: bool


class UploadStatus(TypedDict):
    session_id: str
    segments: list[dict[str, Any]]
    room_tone_status: list[dict[str, Any]]


class UploadPartAck(TypedDict):
    acked: bool
    take_index: int
    participant_id: str
    segment_index: int
    part_seq: int
    file_ack: bool
    landed: bool
    land_failed: bool
    newly_acked: bool
    rearmed: bool
    kind: str
