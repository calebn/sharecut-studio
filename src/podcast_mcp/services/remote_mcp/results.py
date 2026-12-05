"""Typed result shapes for ``podcast_mcp.services.remote_mcp``."""

from collections.abc import Mapping
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.services.jobs import GuestJob


class JsonRpcErrorObj(TypedDict):
    code: int
    message: str
    data: NotRequired[Mapping[str, Any]]


class JsonRpcErrorResponse(TypedDict):
    jsonrpc: Literal["2.0"]
    id: Any
    error: JsonRpcErrorObj


class JsonRpcResultResponse(TypedDict):
    jsonrpc: Literal["2.0"]
    id: Any
    result: Any


JsonRpcResponse = JsonRpcResultResponse | JsonRpcErrorResponse


class GuestAudioInfoResult(TypedDict):
    review_audio_path: str
    daw_premix_path: str
    note: str


class GuestCommentResult(TypedDict):
    comment: Mapping[str, Any]


class GuestJobEnvelopeResult(TypedDict):
    job: GuestJob
