"""An assistant's pipeline run that waits for the host: what it asks for, and the checks."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.transcript_reuse import requested_jobs
from podcast_mcp.models import EpisodeProject
from podcast_mcp.pipeline.meta import step_meta, step_noop_reason
from podcast_mcp.pipeline.runner import STEP_NAMES, TRANSCRIBE_STEP, select_pipeline_steps
from podcast_mcp.services.pipeline.agent_limits import (
    held_agent_run_config,
    held_agent_skip_steps,
    refuse_held_agent_transcript_overwrite,
)
from podcast_mcp.services.pipeline.config import (
    ensure_whisper_cached_for_run,
    ensure_word_aligner_for_run,
    ensure_word_aligner_override_supported_for_run,
    merge_pipeline_config,
)
from podcast_mcp.util.coded_error import CodedValueError

_EFFECTS = (
    ("debleed_tracks", "removes bleed"),
    ("apply_sound_actions", "applies sound cuts"),
    ("export_deliverables", "exports files and the feed"),
)


class AgentRunPlan(TypedDict):
    """The ``RunPipeline`` payload."""

    from_step: str | None
    only_step: str | None
    skip_steps: list[str]
    steps: list[str]
    settings: Mapping[str, Any]
    track_label: NotRequired[str]


def _step_names(
    from_step: str | None, only_step: str | None, skip_steps: list[str] | None
) -> list[str]:
    return [name for name, _ in select_pipeline_steps(from_step, only_step, set(skip_steps or ()))]


def _diff(run: Mapping[str, Any], base: Mapping[str, Any]) -> Mapping[str, Any]:
    out: dict[str, Any] = {}
    for key, value in run.items():
        was = base.get(key)
        if isinstance(value, Mapping) and isinstance(was, Mapping):
            if nested := _diff(value, was):
                out[key] = nested
        elif key not in base or value != was:
            out[key] = value
    return out


def rebuild_config(settings: Mapping[str, Any]) -> Mapping[str, Any]:
    """The config a held run uses: ``load_defaults()`` plus ``settings``, under the gate
    and transcript rules an assistant's run always has."""
    return held_agent_run_config(merge_pipeline_config(settings))


def plan_agent_run(
    run_config: Mapping[str, Any],
    *,
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
) -> AgentRunPlan:
    """The ``RunPipeline`` payload for a checked run. Downloads nothing and writes nothing.

    ``settings`` holds only what differs from ``load_defaults()`` (the shipped defaults with
    the host's Whisper model pick), whoever staged it.
    """
    ensure_word_aligner_override_supported_for_run(
        run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
    )
    ensure_whisper_cached_for_run(
        config=run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
    )
    ensure_word_aligner_for_run(
        run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
    )
    steps = _step_names(from_step, only_step, skip_steps)
    if not steps:
        raise CodedValueError("no pipeline steps selected to run", code="pipeline_no_steps")
    return {
        "from_step": from_step,
        "only_step": only_step,
        "skip_steps": list(skip_steps or []),
        "steps": steps,
        "settings": _diff(
            held_agent_run_config(run_config), held_agent_run_config(load_defaults())
        ),
    }


def plan_track_transcribe(
    project: EpisodeProject, current: Mapping[str, Any], track_id: str | None
) -> AgentRunPlan:
    """The ``RunPipeline`` payload for ``transcribe_track``: the transcribe step alone over
    ``current``, running again over existing transcripts but reusing the ASR cache."""
    if track_id:
        requested_jobs(project, [track_id])
    transcribe: dict[str, Any] = {"overwrite": True, "reuse_asr_cache": True}
    if track_id:
        transcribe["track_ids"] = [track_id]
    staged = dict(current.get("transcribe", {}))
    staged.pop("track_ids", None)
    staged.pop("retime_words", None)
    config = held_agent_run_config({**current, "transcribe": {**staged, **transcribe}})
    refuse_held_agent_transcript_overwrite(project, config, None, TRANSCRIBE_STEP, None)
    plan = plan_agent_run(config, from_step=None, only_step=TRANSCRIBE_STEP, skip_steps=None)
    if track_id:
        track = project.track_by_id(track_id)
        assert track is not None
        plan["track_label"] = track.label or track_id
    return plan


def admit_agent_run(project: EpisodeProject, payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Check an approved run against the project it starts on; the config it runs with."""
    from_step, only_step = payload["from_step"], payload["only_step"]
    skip_steps = list(payload["skip_steps"])
    if _step_names(from_step, only_step, skip_steps) != list(payload["steps"]):
        raise CodedValueError(
            "The pipeline's steps changed since this was proposed. Reject it and ask again.",
            code="pipeline_run_changed",
        )
    config = rebuild_config(payload["settings"])
    if track_ids := config.get("transcribe", {}).get("track_ids"):
        requested_jobs(project, track_ids)
    held_agent_skip_steps(project, config, from_step, only_step, skip_steps)
    refuse_held_agent_transcript_overwrite(project, config, from_step, only_step, skip_steps)
    return config


def _transcribes_again(payload: Mapping[str, Any]) -> str | None:
    """The summary of a run that only transcribes again, as ``transcribe_track`` plans it."""
    transcribe = payload["settings"].get("transcribe", {})
    label = payload.get("track_label")
    if (
        payload["steps"] != [TRANSCRIBE_STEP]
        or not (transcribe.get("overwrite") and transcribe.get("reuse_asr_cache"))
        or bool(transcribe.get("track_ids")) != bool(label)
    ):
        return None
    return f"Transcribe {label or 'all dialogue tracks'} again"


def run_summary(payload: Mapping[str, Any]) -> str:
    """One line for the host: which steps, and the effects of those that are switched on."""
    if again := _transcribes_again(payload):
        return again
    steps, settings = list(payload["steps"]), payload["settings"]
    if len(steps) == 1:
        text = f"Run the pipeline step {step_meta(steps[0]).title}"
    else:
        first, last = step_meta(steps[0]).title, step_meta(steps[-1]).title
        text = f"Run the pipeline from {first} to {last} ({len(steps)} steps)"
    config = dict(merge_pipeline_config(settings))
    effects = [
        said for step, said in _EFFECTS if step in steps and step_noop_reason(step, config) is None
    ]
    return f"{text}: {', '.join(effects)}" if effects else text


def run_doing(payload: Mapping[str, Any]) -> str:
    """What the host reads once the run has started."""
    if list(payload["steps"]) != [TRANSCRIBE_STEP]:
        return "Running the pipeline"
    label = payload.get("track_label")
    return f"Transcribing {label}" if label else "Transcribing"


def run_details(payload: Mapping[str, Any]) -> list[str]:
    """The card's lines: the steps the run leaves out, then each changed setting. A run that
    only transcribes again says what it replaces, not the settings that encode that."""
    skipped, settings = payload["skip_steps"], payload["settings"]
    left_out = [step_meta(n).title for n in dict.fromkeys(STEP_NAMES) if n in skipped]
    lines = [f"Leaves out: {', '.join(left_out)}"] if left_out else []
    if _transcribes_again(payload):
        plural = "" if payload.get("track_label") else "s"
        lines.append(f"Replaces the current transcript{plural}")
        transcribe = {
            key: value
            for key, value in settings["transcribe"].items()
            if key not in ("overwrite", "reuse_asr_cache", "track_ids")
        }
        settings = {k: v for k, v in {**settings, "transcribe": transcribe}.items() if v != {}}
    return lines + settings_lines(settings)


def settings_lines(settings: Mapping[str, Any], prefix: str = "") -> list[str]:
    """``settings`` as one ``a.b = value`` line per setting."""
    lines: list[str] = []
    for key, value in settings.items():
        name = key if re.fullmatch(r"[\w-]+", key) else json.dumps(key)
        if isinstance(value, Mapping) and value:
            lines.extend(settings_lines(value, f"{prefix}{name}."))
        else:
            lines.append(f"{prefix}{name} = {json.dumps(value)}")
    return lines
