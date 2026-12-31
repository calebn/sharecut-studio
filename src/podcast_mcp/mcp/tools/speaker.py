from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models import SpeakerSplitCrosstalk
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import (
    submit_host_command_result,
    submit_lane_merge,
    submit_lane_move,
    submit_speaker_plan,
    submit_speaker_split,
)
from podcast_mcp.services.media import (
    PlanKind,
    SpeakerPlanService,
    SpeakerService,
    coerce_enrollment,
    preview_report,
)
from podcast_mcp.util.progress import resolve_progress


def speaker_doctor_tool() -> str:
    """Check the speaker-identification backend is configured and working."""
    return to_json(SpeakerService.doctor_static())


def speaker_enroll_tool(
    project_path: str,
    track_id: str | None = None,
    speaker_id: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
    home_track_id: str | None = None,
) -> str:
    """Enroll voiceprints from a segment, a whole track, or every media-backed track.

    Writes only the voiceprint cache (derived, not the episode), so an agent's call applies at
    once; a profile it replaces changes later attribution, not existing labels. It is refused
    (``actor_not_permitted``) where it would replace a voiceprint made from a chosen segment.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        SpeakerService(ws).enroll(
            track_id=track_id,
            speaker_id=speaker_id,
            start_sec=start_sec,
            end_sec=end_sec,
            home_track_id=home_track_id,
            progress=resolve_progress(),
        )
    )


def speaker_profiles_tool(project_path: str) -> str:
    """List enrolled speaker voiceprint profiles."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(SpeakerService(ws).profiles())


def speaker_score_tool(
    project_path: str,
    track_id: str,
    start_sec: float,
    end_sec: float,
) -> str:
    """Score how strongly a time window matches the expected speaker."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(SpeakerService(ws).score(track_id, start_sec, end_sec))


def speaker_compare_window_tool(
    project_path: str,
    start_sec: float,
    end_sec: float,
) -> str:
    """Compare speaker identity across tracks in a time window."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(SpeakerService(ws).compare_window(start_sec, end_sec))


def speaker_label_tool(
    project_path: str,
    track_id: str,
    start_sec: float,
    end_sec: float,
    dry_run: bool = True,
) -> str:
    """Assign the window's speaker label on a track (dry_run by default).

    An apply submits ``LabelSpeakerWindow``, which saves the labels; undoable. An agent's apply
    is held for the host at agent review `required`.
    """
    if dry_run:
        ws = ProjectWorkspace.open(project_path)
        return to_json(SpeakerService(ws).label(track_id, start_sec, end_sec))
    return to_json(
        submit_host_command_result(
            project_path,
            "LabelSpeakerWindow",
            {"track_id": track_id, "start_sec": start_sec, "end_sec": end_sec},
        )
    )


def speaker_set_count_tool(
    project_path: str,
    expected_speaker_count: int,
) -> str:
    """Set the expected number of speakers in the project.

    expected_speaker_count is 1 to 64.
    An agent's count is recorded with the source ``agent``, so speaker_split_tool does not
    trust it: pass speaker_count to the split yourself. While agent review is `required` (the
    default) an agent's call is held for the host (pending_host_approval; stop and wait, do not
    retry); at `off` it applies. Either way it is one History step, so Undo takes it back.
    """
    return to_json(
        submit_host_command_result(
            project_path, "SetExpectedSpeakerCount", {"count": expected_speaker_count}
        )
    )


def _plan_tool(
    project_path: str,
    kind: PlanKind,
    track_id: str | None,
    dry_run: bool,
    plan_token: str | None,
) -> Mapping[str, Any]:
    ws = ProjectWorkspace.open(project_path)
    plans = SpeakerPlanService(ws)
    plan = (
        plans.stored(kind, track_id, plan_token)
        if plan_token
        else plans.plan(kind, track_id=track_id, progress=resolve_progress())
    )
    if dry_run:
        if plan_token:
            plans.refuse_if_stale(plan)
        return preview_report(plan, plans.preview_token(plan) if plan.changes else None)
    return submit_speaker_plan(plans, plan)


def speaker_attribute_tool(
    project_path: str,
    dry_run: bool = True,
    plan_token: str | None = None,
) -> str:
    """Attribute speaker labels across the project from voiceprints (dry_run by default).

    The dry run returns ``plan_token`` for the words an apply would change (null when the
    project folder cannot be written). Pass it back with ``dry_run=false`` to apply exactly
    that plan; without it the apply computes a new plan. An agent's apply is held for the host at
    agent review `required` (pending_host_approval; stop and wait, do not retry) and applies at once at agent review `off`. A plan the host's edits or a new
    voiceprint made stale is refused as ``speaker_plan_stale``.
    """
    return to_json(_plan_tool(project_path, "attribute", None, dry_run, plan_token))


def speaker_gate_track_tool(
    project_path: str,
    track_id: str | None = None,
    dry_run: bool = True,
    plan_token: str | None = None,
) -> str:
    """Suppress other speakers' words on home tracks; debleed_tracks_tool attenuates the audio.

    The dry run returns ``plan_token`` (null when the project folder cannot be written); pass
    it back with ``dry_run=false`` to apply exactly that plan. An agent's apply is held for the host
    at agent review `required` (pending_host_approval; stop and wait, do not retry) and applies at once at agent review `off`.
    """
    return to_json(_plan_tool(project_path, "gate", track_id, dry_run, plan_token))


def speaker_compare_pair_tool(
    project_path: str,
    track_a: str,
    start_a: float,
    end_a: float,
    track_b: str,
    start_b: float,
    end_b: float,
) -> str:
    """Compare the voices in two time windows to check they are the same speaker."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        SpeakerService(ws).compare_pair(track_a, start_a, end_a, track_b, start_b, end_b)
    )


def speaker_move_lane_span_tool(
    project_path: str,
    from_lane: str,
    to_lane: str,
    source_start: float,
    source_end: float,
) -> str:
    """Move a source span from one speaker-split lane to a sibling lane (one undo step).

    Changes who says the words and nothing one hears: the span's mutes, gaps, levels, comments
    and waiting suggestions go along. The span may hold cuts; Restore then brings their audio
    back on ``to_lane``. Parts that another lane plays stay there. A refused move changes nothing
    and says what to do.

    TOOL_TIMEBASE: source. An agent's call is held for the host at agent review `required`
    (pending_host_approval; stop and wait, do not retry) and applies at once at agent review
    `off`. The move is worked out again when the host approves.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        submit_lane_move(ws, from_lane, to_lane, source_start=source_start, source_end=source_end)
    )


def speaker_merge_lane_tool(project_path: str, from_lane: str, to_lane: str) -> str:
    """Merge one lane of a speaker split into another when one person got two (one undo step).

    Everything on ``from_lane`` goes to ``to_lane`` (audio, words, mutes, cuts, levels, takes,
    comments, waiting suggestions) and ``from_lane`` is removed. It then plays with ``to_lane``'s
    own volume and effects. Crosstalk that both lanes play is heard once. When one lane is left,
    the recording is no longer split (``split_ended``) and can be split again. A refused merge
    changes nothing and says what to do.

    An agent's call is held for the host at agent review `required` (pending_host_approval; stop
    and wait, do not retry) and applies at once at agent review `off`. The merge is worked out
    again when the host approves.
    """
    return to_json(submit_lane_merge(ProjectWorkspace.open(project_path), from_lane, to_lane))


def speaker_split_tool(
    project_path: str,
    track_id: str,
    speaker_count: int | None = None,
    names: list[str] | None = None,
    enrollment: dict[str, list[list[float]]] | None = None,
    crosstalk_mode: SpeakerSplitCrosstalk = "owner",
    room_tone_fill: bool = False,
    dry_run: bool = True,
    plan_token: str | None = None,
) -> str:
    """Split a one-track recording of several speakers into a lane per speaker (dry_run by default).

    Needs the speaker count: pass speaker_count. A count the host set (speaker_count_source
    user) is used when you omit it; a count an agent set with speaker_set_count_tool is not.
    ``names`` go to voices in the order they first speak, except that an enrolled name is seeded from its own
    spans and the others take the remaining voices in that order. ``enrollment`` maps
    a speaker's name to [start, end] source-second spans of only that speaker, for some or
    all speakers; the rest are clustered. Every lane plays the same media, muted where the
    others talk. Flagged crosstalk plays on the likeliest speaker's lane (``owner``), on
    every talking speaker's lane (``both``, twice in the mix) or on a shared lane
    (``lane``). One undo step.

    The dry run returns ``plan_token`` (null when the project folder cannot be written). Pass it
    back with ``dry_run=false`` to split with exactly the voices heard: ``enrollment`` is not
    read again, and another ``speaker_count`` or ``names`` is refused. An agent's apply is held
    for the host at agent review `required` (pending_host_approval; stop and wait, do not retry)
    and applies at once at agent review `off`.
    """
    ws = ProjectWorkspace.open(project_path)
    plans = SpeakerPlanService(ws)
    plan = (
        plans.stored_split(track_id, plan_token, speaker_count=speaker_count, names=names)
        if plan_token
        else plans.split_plan(
            track_id,
            speaker_count=speaker_count,
            names=names,
            enrollment=coerce_enrollment(enrollment),
            progress=resolve_progress(),
        )
    )
    if dry_run:
        if plan_token:
            plans.refuse_if_split_stale(plan)
        return to_json(plans.preview_split(plan))
    return to_json(
        submit_speaker_split(
            plans, plan, crosstalk_mode=crosstalk_mode, room_tone_fill=room_tone_fill
        )
    )


def register(mcp: MCPServer) -> None:
    """Register speaker tools on the MCP server."""
    mcp.tool()(speaker_doctor_tool)
    mcp.tool()(speaker_enroll_tool)
    mcp.tool()(speaker_profiles_tool)
    mcp.tool()(speaker_score_tool)
    mcp.tool()(speaker_compare_window_tool)
    mcp.tool()(speaker_compare_pair_tool)
    mcp.tool()(speaker_label_tool)
    mcp.tool()(speaker_set_count_tool)
    mcp.tool()(speaker_attribute_tool)
    mcp.tool()(speaker_gate_track_tool)
    mcp.tool()(speaker_split_tool)
    mcp.tool()(speaker_move_lane_span_tool)
    mcp.tool()(speaker_merge_lane_tool)
