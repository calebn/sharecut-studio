from typing import Literal

from typing_extensions import TypedDict


class UploadedFile(TypedDict):
    rel_path: str
    filename: str
    bytes: int
    duration_sec: float


class UploadChunkDone(UploadedFile):
    complete: Literal[True]
    upload_id: str


class UploadChunkStaged(TypedDict):
    complete: Literal[True]
    upload_id: str
    stage_id: str
    filename: str
    bytes: int
    duration_sec: float
    sample_rate: int | None
    channels: int | None


class UploadChunkPending(TypedDict):
    complete: Literal[False]
    upload_id: str
    chunks_received: int
    total_chunks: int
    bytes: int
