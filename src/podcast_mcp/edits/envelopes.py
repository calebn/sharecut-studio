"""Pure envelope rules shared by document commands and MCP tools."""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any
from uuid import uuid4

from podcast_mcp.edits.interval_remap import start_after_insert
from podcast_mcp.engines.envelope_fades import shift_fade_point_id
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import AutomationEnvelope, AutomationPoint, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError


def volume_envelope_baseline(project: EpisodeProject, track_id: str) -> list[dict[str, Any]]:
    """Current volume points as a ``SetEnvelope`` ``expected_points`` baseline."""
    envelope = project.volume_envelope_for(track_id)
    if envelope is None:
        return []
    return [{"id": p.id, "time": p.time, "value": p.value} for p in envelope.points]


def envelope_matches_baseline(
    project: EpisodeProject,
    track_id: str,
    expected_points: Iterable[Mapping[str, Any]],
) -> bool:
    """True when *expected_points* is exactly the track's current volume envelope.

    Floats compare exactly on purpose: clients must echo the baseline verbatim
    from the server's JSON (doubles round-trip unchanged). Rounding or clamping
    a baseline before sending it would turn every edit into a permanent conflict.
    Callers reject duplicate point IDs before this check (payload validation).
    """
    expected = [
        {"id": str(point["id"]), "time": float(point["time"]), "value": float(point["value"])}
        for point in expected_points
    ]
    return expected == volume_envelope_baseline(project, track_id)


def envelope_time_range_message(timeline_end: float) -> str:
    """The one sentence every caller shows for an out-of-range envelope point time.

    The end is floored to a millisecond so the text never names a time the check refuses.
    """
    end = math.floor(max(timeline_end, 0.0) * 1000) / 1000
    return f"Time must be from 0 to {end:.12g} seconds, the end of the timeline."


def validate_envelope_point_times(
    project: EpisodeProject,
    track_id: str,
    points: Iterable[Mapping[str, Any]],
    timeline_end: float,
) -> None:
    """Refuse a point whose time is outside ``[0, timeline_end]``.

    A point at a time already saved on the track is exempt, whatever its id: a cut can
    shorten the timeline under saved points, and a restored point keeps its time under
    a new id. Neither may block edits to the rest of the envelope.
    """
    saved = {p["time"] for p in volume_envelope_baseline(project, track_id)}
    for point in points:
        time = float(point["time"])
        if time in saved:
            continue
        if not 0.0 <= time <= timeline_end:
            raise CodedValueError(envelope_time_range_message(timeline_end), code="out_of_range")


def _shift_envelope(env: AutomationEnvelope, at_sec: float, span_s: float) -> AutomationEnvelope:
    points = []
    for point in env.points:
        new_time = max(start_after_insert(point.time, at_sec, span_s), 0.0)
        new_id = shift_fade_point_id(point.id, point.time, new_time, point.value)
        points.append(point.model_copy(update={"id": new_id, "time": new_time}))
    return env.model_copy(update={"points": points})


def shift_envelopes_for_insert(
    project: EpisodeProject,
    at_sec: float,
    span_s: float,
    track_ids: Collection[str],
) -> None:
    """Shift volume-envelope points on ``track_ids`` when time opens or closes at ``at_sec``."""
    tracks = set(track_ids)
    if not tracks:
        return
    project.mix.automation_envelopes = [
        _shift_envelope(env, at_sec, span_s) if env.track_id in tracks else env
        for env in project.mix.automation_envelopes
    ]


def write_volume_envelope(
    project: EpisodeProject,
    track_id: str,
    points: Sequence[Mapping[str, Any]],
    duration: float,
) -> int:
    """Validate and write a single track's volume automation envelope."""
    if project.track_by_id(track_id) is None:
        raise CodedValueError(
            f"Volume envelope track {track_id!r} no longer exists",
            code="envelope_track_missing",
        )
    validate_envelope_point_times(project, track_id, points, duration)
    pts = [
        AutomationPoint(
            id=str(point["id"]) if "id" in point else str(uuid4()),
            time=float(point["time"]),
            value=float(point["value"]),
        )
        for point in points
    ]
    ids = [point.id for point in pts]
    if len(ids) != len(set(ids)):
        duplicate = next(i for i in ids if ids.count(i) > 1)
        raise CodedValueError(
            f"Volume envelope for {track_id!r} has more than one point with id "
            f"{duplicate!r}; envelope point IDs must be unique.",
            code="envelope_duplicate_point_id",
        )
    current = project.volume_envelope_for(track_id)
    if current is None:
        project.automation_envelopes.append(AutomationEnvelope(track_id=track_id, points=pts))
    else:
        index = next(i for i, e in enumerate(project.automation_envelopes) if e is current)
        project.automation_envelopes[index] = AutomationEnvelope(
            track_id=track_id, parameter=current.parameter, points=pts
        )
    return len(pts)


def apply_envelopes(
    project: EpisodeProject,
    envelopes: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, int]:
    """Validate and apply volume envelopes for one or more tracks."""
    duration = timeline_duration_sec(project)
    return {
        track_id: write_volume_envelope(project, track_id, points, duration)
        for track_id, points in envelopes.items()
    }
