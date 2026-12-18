from collections.abc import Mapping
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.util.host_platform import MediaTools, Transcription


class UninstallModelResult(TypedDict):
    ok: Literal[True]
    freed_bytes: int
    model: Mapping[str, Any]


class VersionProblemFound(TypedDict):
    ffmpeg: str | None
    ffprobe: str | None


class VersionProblemStatus(TypedDict):
    kind: Literal["unsupported", "mismatch"]
    found: VersionProblemFound
    needed: str


class BootstrapHost(TypedDict):
    name: str
    can_spawn_processes: bool
    loopback_is_trusted: bool
    media_tools: MediaTools
    transcription: Transcription
    folder_picker: bool
    video: bool


class FfmpegToolStatus(TypedDict):
    state: str
    source: str
    hint: str | None
    version_problem: VersionProblemStatus | None


class BootstrapTools(TypedDict):
    ffmpeg: FfmpegToolStatus


class ComponentStatus(TypedDict):
    ready: bool
    cdn_base: bool
    whisper_model: str
    whisper_models: list[dict[str, Any]]
    host: BootstrapHost
    tools: BootstrapTools
    models: list[Mapping[str, Any]]


class BootstrapRunResult(ComponentStatus):
    ok: bool
    results: dict[str, Mapping[str, Any]]
