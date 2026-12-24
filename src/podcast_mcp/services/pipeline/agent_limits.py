from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.align_accept_status import ALIGN_GATE, align_accept_stands
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.edits.transcript_reuse import TranscriptOverwriteRefused, plan_transcription
from podcast_mcp.engines.asr_options import AsrOptions
from podcast_mcp.engines.transcribe import TranscribeJob, dialogue_transcribe_jobs
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import HostAgent, peek_actor
from podcast_mcp.pipeline.meta import set_by_path
from podcast_mcp.pipeline.runner import STEP_NAMES, TRANSCRIBE_STEP, select_pipeline_steps
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import restore_freed
from podcast_mcp.services.pipeline.config import (
    default_enabled_steps,
    merge_pipeline_config,
    reconcile_enabled_steps,
)
from podcast_mcp.util.coded_error import CodedPermissionError
from podcast_mcp.util.dicts import get_by_path
from podcast_mcp.util.project_state import current_cancel_check

_GATE_MODE_PATHS = ("analysis.transcript_refine.mode", "align.accept.mode")
_HOST_SETTING_PATHS = (
    *_GATE_MODE_PATHS,
    "analysis.speaker_id.expected_speaker_count",
    "analysis.speaker_id.speaker_count_source",
)
_GATES = {"require_align_accept": ALIGN_GATE, "require_transcript_refine": REFINE_GATE}
_GATE_STEPS = frozenset(_GATES)
_DEBLEED_STEP = "debleed_tracks"
_OVERWRITE_EDITED_PATH = "transcribe.overwrite_edited"


def agent_is_held(project: EpisodeProject) -> bool:
    actor = peek_actor()
    return isinstance(actor, HostAgent) and project.meta.agent_review == "required"


def _refuse(message: str) -> CodedPermissionError:
    return CodedPermissionError(message, code="actor_not_permitted")


def _overridden(overrides: Mapping[str, Any], path: str) -> tuple[bool, Any]:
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
    given, value = _overridden(overrides, _OVERWRITE_EDITED_PATH)
    if given and value and value != get_by_path(current, _OVERWRITE_EDITED_PATH):
        raise _refuse(
            f"{_OVERWRITE_EDITED_PATH} is the host's to set: it replaces hand-edited transcripts"
        )
    for path in _HOST_SETTING_PATHS:
        kept = get_by_path(current, path)
        given, value = _overridden(overrides, path)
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
    before = set(previous if previous is not None else default_enabled_steps(dict(current)))
    dropped = sorted(
        _GATE_STEPS & (before - set(reconcile_enabled_steps(before, set(enabled_steps))))
    )
    if dropped:
        raise _refuse(f"{', '.join(dropped)} is a review gate; only the host can turn it off")


def refuse_held_agent_debleed(
    from_step: str | None, only_step: str | None, skip_steps: list[str] | None
) -> None:
    selected = select_pipeline_steps(from_step, only_step, set(skip_steps or ()))
    if all(name != _DEBLEED_STEP for name, _ in selected):
        return
    message = (
        "this run would de-bleed without the host's approval. Call debleed_tracks_tool, which "
        "waits for the host"
    )
    if only_step != _DEBLEED_STEP:
        skip = sorted({*(skip_steps or ()), _DEBLEED_STEP} - _GATE_STEPS)
        message += f", and run the other steps with skip_steps={skip}"
    raise _refuse(message)


def held_agent_skip_steps(
    project: EpisodeProject,
    config: Mapping[str, Any],
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
) -> list[str] | None:
    """Check each gate the run goes past without its step, then put that step back in the run."""
    skip = set(skip_steps or ())
    selected = {name for name, _ in select_pipeline_steps(from_step, only_step, skip)}
    if only_step:
        positions = [STEP_NAMES.index(only_step)] if selected else []
    else:
        start = STEP_NAMES.index(from_step) if from_step else 0
        positions = [i for i, name in enumerate(STEP_NAMES) if i >= start and name in selected]
    passed = [
        step
        for step in _GATES
        if step not in selected and any(i > STEP_NAMES.index(step) for i in positions)
    ]
    for step in passed:
        if _GATES[step] is ALIGN_GATE and align_accept_stands(project):
            continue
        _GATES[step].assert_clear(project, defaults=dict(config))
    return None if skip_steps is None else [s for s in skip_steps if s not in passed]


def held_agent_run_config(config: Mapping[str, Any]) -> Mapping[str, Any]:
    """A copy of one run's ``config`` with both review gates required and no confirmation
    to replace hand-edited transcripts."""
    out = copy.deepcopy(dict(config))
    for path in _GATE_MODE_PATHS:
        set_by_path(out, path, "require")
    set_by_path(out, _OVERWRITE_EDITED_PATH, False)
    return out


def refuse_held_agent_transcript_overwrite(
    ws: ProjectWorkspace,
    config: Mapping[str, Any],
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
) -> None:
    selected = select_pipeline_steps(from_step, only_step, set(skip_steps or ()))
    if all(name != TRANSCRIBE_STEP for name, _ in selected) or not any(
        t.user_edited for t in ws.project.transcripts
    ):
        return
    project = restore_freed(ws, cancel_check=current_cancel_check())
    try:
        plan_transcription(
            project,
            dialogue_transcribe_jobs(project),
            overwrite=bool(config.get("transcribe", {}).get("overwrite")),
            unattended=True,
            language=AsrOptions.from_defaults(dict(config)).language,
        )
    except TranscriptOverwriteRefused as exc:
        message = (
            "this run would replace hand-edited transcripts, which only the host can confirm "
            "(Studio Re-transcribe)"
        )
        skip = {*(skip_steps or ()), TRANSCRIBE_STEP} - _GATE_STEPS
        if select_pipeline_steps(from_step, only_step, skip):
            message += f". Run the other steps with skip_steps={sorted(skip)}"
        raise _refuse(message) from exc


def refuse_held_agent_retranscribe(project: EpisodeProject, jobs: list[TranscribeJob]) -> None:
    if not agent_is_held(project):
        return
    edited = {t.key for t in project.transcripts if t.user_edited}
    if labels := [job.label for job in jobs if job.key in edited]:
        raise _refuse(
            f"this would replace the hand-edited transcripts of {', '.join(labels)}, which only "
            "the host can confirm (Studio Re-transcribe); transcribe_track the other tracks"
        )
