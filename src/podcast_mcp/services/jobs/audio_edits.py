from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import ProgressReporter

AudioEditOp = Literal["debleed_tracks", "set_track_debleed"]
AUDIO_EDIT_OPS: frozenset[str] = frozenset({"debleed_tracks", "set_track_debleed"})


def run_audio_edit(
    ws: ProjectWorkspace,
    op: AudioEditOp,
    params: dict[str, Any],
    *,
    lock_timeout: float,
    progress: ProgressReporter | None = None,
) -> Mapping[str, Any]:
    if op not in AUDIO_EDIT_OPS:
        raise CodedValueError(
            f"unsupported audio edit op {op!r}; expected one of {sorted(AUDIO_EDIT_OPS)}",
            code="unsupported_audio_edit_op",
        )
    # Imported here because document_sync's marker handlers import the jobs package.
    from podcast_mcp.services.document_sync import after_agent_mutation

    kwargs: dict[str, Any] = {**params, "lock_timeout": lock_timeout}
    service = AnalysisService(ws)
    result: Mapping[str, Any]
    if op == "debleed_tracks":
        if progress is not None:
            kwargs["progress"] = progress
        result = dict(service.debleed_tracks(**kwargs))
    else:
        result = dict(service.set_track_debleed(**kwargs))
    after_agent_mutation(ws)
    return result
