from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from podcast_mcp.edits.align_accept_status import ALIGN_GATE, align_accept_stands
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.edits.transcript_reuse import (
    TranscriptOverwriteRefused,
    plan_transcription,
    requested_jobs,
)
from podcast_mcp.engines.asr_options import AsrOptions
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.pipeline.meta import set_by_path
from podcast_mcp.pipeline.runner import STEP_NAMES, TRANSCRIBE_STEP, select_pipeline_steps
from podcast_mcp.services.pipeline.config import (
    config_store,
    default_enabled_steps,
    merge_pipeline_config,
    reconcile_enabled_steps,
    run_defaults_for,
)
from podcast_mcp.util.coded_error import CodedPermissionError
from podcast_mcp.util.dicts import get_by_path

if TYPE_CHECKING:
    from podcast_mcp.services.app import ProjectWorkspace

_GATE_MODE_PATHS = ("analysis.transcript_refine.mode", "align.accept.mode")
_HOST_SETTING_PATHS = (
    *_GATE_MODE_PATHS,
    "analysis.speaker_id.expected_speaker_count",
    "analysis.speaker_id.speaker_count_source",
)
_GATES = {"require_align_accept": ALIGN_GATE, "require_transcript_refine": REFINE_GATE}
_GATE_STEPS = frozenset(_GATES)
_OVERWRITE_EDITED_PATH = "transcribe.overwrite_edited"
_PROTECT_EDITED_PATH = "transcribe.protect_edited"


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


def _extra_args(config: Mapping[str, Any]) -> list[Any]:
    formats = get_by_path(config, "export.formats")
    rows = formats if isinstance(formats, list) else []
    return [r["extra_args"] for r in rows if isinstance(r, Mapping) and r.get("extra_args")]


def refuse_agent_extra_args(config: Mapping[str, Any]) -> None:
    """Refuse an export with raw FFmpeg arguments: they can name, and replace, any file."""
    if _extra_args(config):
        raise _refuse(
            "extra_args in export formats is the host's to use: it can write any file. "
            "Export with formats that have no extra_args"
        )


def refuse_agent_export_args(ws: ProjectWorkspace, formats: list[dict[str, Any]] | None) -> None:
    """Refuse an agent an export whose formats, passed or staged, carry ``extra_args``."""
    if must_ask(Effect.ANY_FILE):
        asked = {"export": {"formats": formats}}
        refuse_agent_extra_args(run_defaults_for(ws.path) if formats is None else asked)


def _refuse_new_extra_args(merged: Mapping[str, Any], current: Mapping[str, Any]) -> None:
    if _extra_args(merged) != _extra_args(current):
        refuse_agent_extra_args(merged)


def _signs_itself(config: Mapping[str, Any], unattended: bool) -> set[str]:
    gates = _GATES.items() if unattended else ()
    return {step for step, gate in gates if gate.mode(dict(config)) == "waive_unattended"}


def agent_staged_config(
    ws: ProjectWorkspace, overrides: Mapping[str, Any] | None, *, unattended: bool | None = None
) -> Mapping[str, Any] | None:
    """What an assistant's ``config`` leaves staged: the values it names, over those staged now.

    The staged settings have no History, so it loses none it did not name. It cannot change raw
    FFmpeg arguments, which it could not put back, nor make the host's next run sign a review
    that would stop now.
    """
    staged = config_store().peek(ws.path)
    current = run_defaults_for(ws.path)
    merged = None if overrides is None else merge_pipeline_config(overrides, base=dict(current))
    if merged is not None and _extra_args(merged) != _extra_args(current):
        refuse_agent_extra_args(merged)
        raise _refuse(
            "The staged export formats carry extra_args, which only the host can put back. "
            "Leave export.formats out"
        )
    was = True if staged is None else staged.unattended
    after = _signs_itself(
        current if merged is None else merged, was if unattended is None else unattended
    )
    signed = sorted(after - _signs_itself(current, was))
    if signed:
        raise _refuse(
            f"this would let the host's next run waive {', '.join(signed)} by itself, which only "
            "the host can allow"
        )
    return merged


def held_agent_config(
    overrides: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    base: Mapping[str, Any] | None = None,
) -> Mapping[str, Any]:
    """``overrides`` over ``base``, else the defaults, keeping the host's gate modes and speaker count.

    Refuses an override that would change one of them; repeating the current value is fine.
    """
    merged = dict(merge_pipeline_config(overrides, base=None if base is None else dict(base)))
    _refuse_new_extra_args(merged, current)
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
    """A copy of one run's ``config`` with both review gates required, no confirmation to
    replace hand-edited transcripts, and the transcribe step refusing to replace one even
    in an attended run."""
    out = copy.deepcopy(dict(config))
    for path in _GATE_MODE_PATHS:
        set_by_path(out, path, "require")
    set_by_path(out, _OVERWRITE_EDITED_PATH, False)
    set_by_path(out, _PROTECT_EDITED_PATH, True)
    return out


def refuse_held_agent_transcript_overwrite(
    project: EpisodeProject,
    config: Mapping[str, Any],
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
) -> None:
    """Refuse a run whose transcribe step would replace a hand-edited transcript.

    Downloads nothing: while a recording is not on disk (a freed original) it cannot tell,
    and the caller checks again once the run has restored it.
    """
    selected = select_pipeline_steps(from_step, only_step, set(skip_steps or ()))
    if all(name != TRANSCRIBE_STEP for name, _ in selected) or not any(
        t.user_edited for t in project.transcripts
    ):
        return
    transcribe = config.get("transcribe", {})
    jobs = requested_jobs(project, transcribe.get("track_ids"))
    if not all(job.audio.is_file() for job in jobs):
        return
    try:
        plan_transcription(
            project,
            jobs,
            overwrite=bool(transcribe.get("overwrite")),
            unattended=True,
            language=AsrOptions.from_defaults(dict(config)).language,
        )
    except TranscriptOverwriteRefused as exc:
        edited = {t.key for t in project.transcripts if t.user_edited}
        named = ", ".join(job.label for job in exc.refused)
        dialogue = requested_jobs(project, None)
        covered = {job.key for job in dialogue}
        ways = [
            f"{job.label}: `podcast transcribe --project <episode> --track {job.track_id}`"
            for job in exc.refused
            if job.key not in covered
        ]
        if any(job.key in covered for job in exc.refused):
            ways.insert(
                0, "Studio: Prepare, Advanced, More on Transcribe each track, Run again from here"
            )
        message = (
            f"this run would replace hand-edited transcripts ({named}), which only the host "
            f"can confirm ({'; '.join(ways)})"
        )
        others = any(job.source_id is None and job.key not in edited for job in dialogue)
        if only_step == TRANSCRIBE_STEP and others:
            message += ". transcribe_track the other tracks"
        skip = {*(skip_steps or ()), TRANSCRIBE_STEP} - _GATE_STEPS
        if select_pipeline_steps(from_step, only_step, skip):
            message += f". Run the other steps with skip_steps={sorted(skip)}"
        raise _refuse(message) from exc
