"""Whether a run that stopped for a model can still resume when its retry is admitted."""

from __future__ import annotations

from pathlib import Path

from podcast_mcp.services.pipeline import PipelineRunIntent
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import file_revision


def check_retry_still_valid(path: Path, state: PipelineRunIntent) -> None:
    try:
        unchanged = file_revision(path) == state.saved_revision
    except OSError:
        unchanged = False
    if not unchanged:
        raise CodedValueError(
            "The project changed. Review it before starting the run again.",
            code="pipeline_retry_stale",
        )
    from podcast_mcp.services.pipeline import (
        ensure_whisper_cached_for_run,
        ensure_word_aligner_for_run,
        ensure_word_aligner_override_supported_for_run,
    )

    ensure_word_aligner_override_supported_for_run(
        state.config,
        from_step=state.from_step,
        only_step=state.only_step,
        skip_steps=list(state.skip_steps),
        resolved=True,
    )
    ensure_whisper_cached_for_run(
        config=state.config,
        from_step=state.from_step,
        only_step=state.only_step,
        skip_steps=list(state.skip_steps),
        resolved=True,
    )
    ensure_word_aligner_for_run(
        state.config,
        from_step=state.from_step,
        only_step=state.only_step,
        skip_steps=list(state.skip_steps),
        resolved=True,
    )
