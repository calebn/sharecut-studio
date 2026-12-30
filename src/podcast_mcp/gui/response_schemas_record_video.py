from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

VideoIndex = Annotated[int, Field(strict=True, ge=0, le=4095)]
VideoSha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
StartSec = Annotated[float, Field(strict=True, ge=0, le=86_400, allow_inf_nan=False)]
DurationSec = Annotated[float, Field(strict=True, gt=0, le=900, allow_inf_nan=False)]
RungId = Literal["4k60", "4k30", "1080p60", "1080p30", "720p30", "360p30"]


class VideoPartDigest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    n: Annotated[int, Field(strict=True, ge=1, le=256)]
    digest_b64: Annotated[str, Field(pattern=r"^([A-Za-z0-9+/]{43}=|[A-Za-z0-9+/]{22}==)$")]


class VideoPresignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    take_index: VideoIndex
    segment_index: VideoIndex
    sha256: VideoSha256 | None = None
    declared_bytes: Annotated[int, Field(strict=True, ge=1)]
    start_session_sec: StartSec
    duration_sec: DurationSec
    rung_id: RungId
    parts: Annotated[list[VideoPartDigest], Field(max_length=16)] = Field(default_factory=list)


class VideoPartUrl(BaseModel):
    n: int
    url: str
    content_length: int
    headers: dict[str, str]


class VideoPresignResponse(BaseModel):
    mode: Literal["direct", "unavailable"]
    state: str | None = None
    checksum: Literal["sha256", "md5"] | None = None
    part_bytes: int | None = None
    part_count: int | None = None
    expires_at_ms: int | None = None
    uploaded: list[int] | None = None
    parts: list[VideoPartUrl] | None = None


class VideoPartTicket(BaseModel):
    """A part for the host's page (#6041): ``ticket`` stands in for a bucket's URL."""

    n: int
    content_length: int
    ticket: str


class VideoPeerPresignResponse(BaseModel):
    """The parts go over a data channel to the host's page, which puts them (#6041)."""

    mode: Literal["peer"]
    state: str
    checksum: Literal["sha256"]
    part_bytes: int
    part_count: int
    expires_at_ms: int
    uploaded: list[int]
    parts: list[VideoPartTicket]


class VideoPartStoredResponse(BaseModel):
    stored: Literal[True]


class VideoCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    take_index: VideoIndex
    segment_index: VideoIndex
    sha256: VideoSha256


class VideoCompleteResponse(BaseModel):
    state: str


class VideoSegmentStatus(BaseModel):
    take_index: int
    segment_index: int
    state: str
    file_ack: bool
    landed: bool
    land_failed: bool
    reason: str | None
    file_sha256: str
    byte_length: int
    kept: bool
    on_host: bool


class VideoStatusResponse(BaseModel):
    segments: list[VideoSegmentStatus]


class HostVideoOpenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    take_index: VideoIndex
    start_session_sec: StartSec
    rung_id: RungId


class HostVideoOpenedResponse(BaseModel):
    segment_index: int


class HostVideoFinishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    byte_length: Annotated[int, Field(strict=True, ge=0)]


class CallLinkHealth(BaseModel):
    """One connection the host's page receives on, over the last interval."""

    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, Field(min_length=1, max_length=128)]
    delay_ms: Annotated[float, Field(ge=0, le=600_000, allow_inf_nan=False)] | None
    lost: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    concealed: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class CallHealthRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    links: Annotated[list[CallLinkHealth], Field(max_length=32)]


class CallHealthResponse(BaseModel):
    noted: bool = True


class HostVideoGrownResponse(BaseModel):
    """How long the segment's file is now."""

    size: int


class HostVideoStatusResponse(BaseModel):
    """How many segments of the host's own camera stand where (#6042).

    ``takes`` are those that have some of it. Nothing is recorded once less than
    ``reserve_bytes`` of ``free_bytes`` would be left.
    """

    waiting: int
    on_timeline: int
    failed: int
    takes: list[int]
    free_bytes: int
    reserve_bytes: int
