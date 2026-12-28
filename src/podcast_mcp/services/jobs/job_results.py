from collections.abc import Mapping
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.pipeline.results import StepReuse


class GuestJob(TypedDict):
    id: str
    status: str
    current: int | None
    total: int | None
    message: str | None
    error: str | None


class GuestJobsStatus(TypedDict):
    running: bool
    job: GuestJob | None
    jobs: list[GuestJob]


SlotJobKind = Literal[
    "pipeline",
    "render_preview",
    "storage_release",
    "storage_restore",
    "storage_sync",
    "bounce",
    "daw_export",
    "export",
    "analyze",
    "split_speakers",
    "video_export",
    "video_collect",
    "video_sync",
    "video_import",
    "video_relink",
    "video_frame",
    "debleed",
    "agent",
]


class StepTimingView(TypedDict):
    name: str
    status: str
    elapsed_sec: float
    error: str | None
    summary: str | None
    reuse: NotRequired[StepReuse]


class StepProgress(TypedDict):
    step: str
    unit: Literal["tracks", "items", "seconds"]
    current: int
    total: int
    fraction: float
    eta_sec: int | None


class RetryOf(TypedDict, total=False):
    retry_of: str


class LiveStepProgress(TypedDict, total=False):
    step_progress: StepProgress


class HeldItemRef(TypedDict, total=False):
    item_id: str


class AgentRunRef(TypedDict, total=False):
    agent_run: bool


class AutomaticRef(TypedDict, total=False):
    automatic: bool


class SlotJobSnapshot(TypedDict):
    id: str
    retry_of: NotRequired[str]
    item_id: NotRequired[str]
    agent_run: NotRequired[bool]
    automatic: NotRequired[bool]
    project_path: str
    from_step: str | None
    only_step: str | None
    kind: SlotJobKind
    label: str | None
    tool_id: str | None
    status: str
    current: int | None
    total: int | None
    message: str | None
    error: str | None
    error_code: str | None
    error_model: Mapping[str, Any] | None
    result: Mapping[str, Any] | None
    last_progress_at: float | None
    elapsed_sec: float
    unattended: bool
    skip_steps: list[str]
    steps: list[StepTimingView]
    step_progress: NotRequired[StepProgress]


class BootstrapJobSnapshot(TypedDict):
    id: str
    kind: Literal["bootstrap"]
    components: list[str]
    failed_components: list[str]
    whisper_model: str
    status: str
    current: int | None
    total: int | None
    message: str | None
    error: str | None
    download: Mapping[str, Any] | None
    failure: Mapping[str, Any] | None
    elapsed_sec: float
    result: Mapping[str, Any] | None


JobSnapshot = SlotJobSnapshot | BootstrapJobSnapshot
