"""What an assistant's pipeline call may not change while its edits wait for the host."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.transcript_reuse import TranscriptOverwriteRefused, plan_transcription
from podcast_mcp.engines.asr_options import AsrOptions
from podcast_mcp.engines.transcribe import dialogue_transcribe_jobs, track_transcribe_job
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import HostAgent, peek_actor
from podcast_mcp.pipeline.meta import set_by_path
from podcast_mcp.pipeline.runner import TRANSCRIBE_STEP, select_pipeline_steps
from podcast_mcp.services.document_sync import actor_class
from podcast_mcp.services.pipeline.config import (
    default_enabled_steps,
    merge_pipeline_config,
    reconcile_enabled_steps,
)
from podcast_mcp.util.coded_error import CodedPermissionError
from podcast_mcp.util.dicts import get_by_path

_GATE_MODE_PATHS = ("analysis.transcript_refine.mode", "align.accept.mode")
_HOST_SETTING_PATHS = (
    *_GATE_MODE_PATHS,
    "analysis.speaker_id.expected_speaker_count",
    "analysis.speaker_id.speaker_count_source",
)
_GATE_STEPS = frozenset({"require_align_accept", "require_transcript_refine"})
_DEBLEED_STEP = "debleed_tracks"
_OVERWRITE_EDITED_PATH = "transcribe.overwrite_edited"


def agent_is_held(project: EpisodeProject) -> bool:
    """Whether the caller is a host assistant and its edits wait for the host."""
    actor = peek_actor()
    return (
        isinstance(actor, HostAgent)
        and actor_class(actor) == "host_agent"
        and project.meta.agent_review == "required"
    )


def _refuse(message: str) -> CodedPermissionError:
    return CodedPermissionError(message, code="actor_not_permitted")


def _given(overrides: Mapping[str, Any], path: str) -> tuple[bool, Any]:
    """Whether ``overrides`` sets ``path`` or replaces a section above it, and the value."""
    cur: Any = overrides
    for part in path.split("."):
        if not isinstance(cur, Mapping):
            return True, cur
        if part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def held_agent_config(
    overrides: Mapping[str, Any], current: Mapping[str, Any]
) -> Mapping[str, Any]:
    """``overrides`` over the defaults, keeping the host's gate modes and speaker count.

    Refuses an override that would change one of them; repeating the current value is fine.
    """
    merged = dict(merge_pipeline_config(overrides))
    given, value = _given(overrides, _OVERWRITE_EDITED_PATH)
    if given and value and value != get_by_path(current, _OVERWRITE_EDITED_PATH):
        raise _refuse(
            f"{_OVERWRITE_EDITED_PATH} is the host's to set: it replaces hand-edited transcripts"
        )
    for path in _HOST_SETTING_PATHS:
        kept = get_by_path(current, path)
        given, value = _given(overrides, path)
        if given and value != kept:
            hint = (
                "record a count with speaker_set_count_tool"
                if "speaker_id" in path
                else "clear the review with the align or transcript refine tools"
            )
            raise _refuse(f"{path} is the host's to set; {hint}")
        if kept is not None:
            set_by_path(merged, path, kept)
    return merged


def refuse_held_agent_run_settings(
    *, unattended: bool | None, reset: bool = False, skip_steps: list[str] | None = None
) -> None:
    """Refuse Batch mode, a working-set reset and a skipped review gate."""
    if unattended:
        raise _refuse("unattended is the host's to set: it waives the review gates")
    if reset:
        raise _refuse("reset is the host's to run: it discards the host's review gate settings")
    skipped = sorted(_GATE_STEPS.intersection(skip_steps or ()))
    if skipped:
        raise _refuse(f"{', '.join(skipped)} is a review gate; only the host can skip it")


def refuse_held_agent_dropped_gates(
    enabled_steps: list[str], previous: list[str] | None, current: Mapping[str, Any]
) -> None:
    """Refuse a step checklist that would turn a review gate off."""
    before = set(previous if previous is not None else default_enabled_steps(dict(current)))
    dropped = sorted(
        _GATE_STEPS & (before - set(reconcile_enabled_steps(before, set(enabled_steps))))
    )
    if dropped:
        raise _refuse(f"{', '.join(dropped)} is a review gate; only the host can turn it off")


def refuse_held_agent_debleed(
    from_step: str | None, only_step: str | None, skip_steps: list[str] | None
) -> None:
    """Refuse a run that would de-bleed without the host's approval."""
    selected = select_pipeline_steps(from_step, only_step, set(skip_steps or ()))
    if all(name != _DEBLEED_STEP for name, _ in selected):
        return
    skip = sorted({*(skip_steps or ()), _DEBLEED_STEP})
    raise _refuse(
        f"this run would de-bleed without the host's approval. Call debleed_tracks_tool, which "
        f"waits for the host, and run the other steps with skip_steps={skip}"
    )


def held_agent_run_config(config: Mapping[str, Any]) -> Mapping[str, Any]:
    """A copy of one run's ``config`` with both review gates required and no confirmation
    to replace hand-edited transcripts."""
    out = copy.deepcopy(dict(config))
    for path in _GATE_MODE_PATHS:
        set_by_path(out, path, "require")
    set_by_path(out, _OVERWRITE_EDITED_PATH, False)
    return out


def refuse_held_agent_transcript_overwrite(
    project: EpisodeProject,
    config: Mapping[str, Any],
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
) -> None:
    """Refuse a run whose ``config`` would replace a hand-edited transcript."""
    selected = select_pipeline_steps(from_step, only_step, set(skip_steps or ()))
    if all(name != TRANSCRIBE_STEP for name, _ in selected) or not any(
        t.user_edited for t in project.transcripts
    ):
        return
    try:
        plan_transcription(
            project,
            dialogue_transcribe_jobs(project),
            overwrite=bool(config.get("transcribe", {}).get("overwrite")),
            unattended=True,
            language=AsrOptions.from_defaults(dict(config)).language,
        )
    except TranscriptOverwriteRefused as exc:
        skip = sorted({*(skip_steps or ()), TRANSCRIBE_STEP})
        raise _refuse(
            "this run would replace hand-edited transcripts, which only the host can confirm "
            f"(Studio Re-transcribe). Run the other steps with skip_steps={skip}"
        ) from exc


def refuse_held_agent_retranscribe(project: EpisodeProject, track_id: str | None) -> None:
    """Refuse an assistant's direct transcribe of a hand-edited transcript."""
    if not agent_is_held(project):
        return
    jobs = (
        [track_transcribe_job(project, track_id)] if track_id else dialogue_transcribe_jobs(project)
    )
    edited = {t.key for t in project.transcripts if t.user_edited}
    if labels := [job.label for job in jobs if job.key in edited]:
        raise _refuse(
            f"this would replace the hand-edited transcripts of {', '.join(labels)}, which only "
            "the host can confirm (Studio Re-transcribe); transcribe_track the other tracks"
        )
