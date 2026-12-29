"""Timeline, clip, join, and gap subcommands registered on ``podcast edit``."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, cast

import typer

import podcast_mcp.services.document_sync as document_sync
from podcast_mcp.cli.cut_speech import (
    cli_actor,
    cli_override,
    override_audio_checks_option,
    require_cut_applied,
)
from podcast_mcp.cli.edit_submit import cli_submit
from podcast_mcp.cli.edit_summary import ripple_delete_summary
from podcast_mcp.models import EditMode, FadeCurve
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    EditService,
    RollBoundaryTarget,
    TimelineService,
    TrimBoundaryTarget,
)
from podcast_mcp.util.coded_error import CodedValueError


def edit_strip_silence_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    over_voice_floor_db: float = typer.Option(
        0.0,
        "--over-voice-floor-db",
        help=(
            "Silence is audio under the track's own audibility floor (its voice floor) plus "
            "this (dB). A track whose voice does not stand out of its room has none to strip."
        ),
    ),
    min_duration: float = typer.Option(0.5, "--min-duration"),
) -> None:
    result = cli_submit(
        project,
        "StripSilence",
        {
            "track_id": track,
            "speaker": speaker,
            "over_voice_floor_db": over_voice_floor_db,
            "min_duration_sec": min_duration,
        },
    )
    typer.echo(json.dumps(result, indent=2))


def edit_ripple_delete_cmd(
    project: Path = typer.Option(..., "--project"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
    query: str | None = typer.Option(None, "--query"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
    track: list[str] = typer.Option(
        [],
        "--track",
        help="Track whose speech this cut removes (repeatable, with --start and --end)",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the full per-detector result as JSON"),
    override_checks: bool = override_audio_checks_option(),
) -> None:
    """Ripple-delete a range on every dialogue track; the audio checks hold a harsh cut."""
    command_type: Literal["RippleDeleteText", "CutRange"]
    if query:
        if track:
            raise typer.BadParameter(
                "--query cuts the phrase wherever it is said first. Leave out --track, or cut "
                "one speaker's words with cut-text --query --track."
            )
        command_type = "RippleDeleteText"
        payload: dict[str, Any] = {
            "query": query,
            "use_inaudible_opt": inaudible_opt and not override_checks,
            "override_audio_checks": override_checks,
        }
    elif start is not None and end is not None:
        if not end > start:
            raise CodedValueError(
                "timeline_end must be after timeline_start. Pick a timeline_end later than timeline_start.",
                code="range_end_before_start",
            )
        command_type = "CutRange"
        payload = {
            "start": start,
            "end": end,
            "mode": EditMode.RIPPLE.value,
            "track_ids": list(track),
            "use_inaudible_opt": inaudible_opt and not override_checks,
            "override_audio_checks": override_checks,
        }
    else:
        raise typer.BadParameter("provide --start and --end, or --query")

    with cli_override(override_checks):
        result = require_cut_applied(lambda: cli_submit(project, command_type, payload))
    if as_json:
        typer.echo(json.dumps(result, indent=2))
        return
    typer.echo(ripple_delete_summary(result))


def edit_move_cmd(
    project: Path = typer.Option(..., "--project"),
    source_start: float | None = typer.Option(None, "--from-start"),
    source_end: float | None = typer.Option(None, "--from-end"),
    insert_at: float | None = typer.Option(None, "--to"),
    from_query: str | None = typer.Option(None, "--from-query"),
    to_query: str | None = typer.Option(None, "--to-after", "--to-query"),
) -> None:
    if from_query and to_query:
        result = cli_submit(
            project,
            "MoveByText",
            {"source_query": from_query, "destination_query": to_query, "position": "after"},
        )
    elif source_start is not None and source_end is not None and insert_at is not None:
        result = cli_submit(
            project,
            "MoveSegment",
            {"source_start": source_start, "source_end": source_end, "insert_at": insert_at},
        )
    else:
        raise typer.BadParameter("provide time range or --from-query and --to-after")
    typer.echo(json.dumps(result, indent=2))


def edit_move_clips_cmd(
    project: Path = typer.Option(..., "--project"),
    clips_json: str = typer.Option(
        ...,
        "--clips-json",
        help="JSON array of {clip_id, timeline_start, track_id}",
    ),
) -> None:
    raw = json.loads(clips_json)
    if not isinstance(raw, list):
        raise typer.BadParameter("--clips-json must be a JSON array")
    typer.echo(json.dumps(cli_submit(project, "MoveClips", {"clips": raw}), indent=2))


def edit_delete_clips_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: str = typer.Option(..., "--ids", help="Comma-separated clip ids"),
    mode: EditMode = typer.Option(
        EditMode.GAP,
        "--mode",
        help="gap: each clip leaves silence; ripple: every dialogue track closes the span",
    ),
    override_checks: bool = override_audio_checks_option(),
) -> None:
    """Delete whole clips; the audio checks hold a harsh ripple unless overridden."""
    clip_ids = [x.strip() for x in ids.split(",") if x.strip()]

    def delete() -> dict[str, Any]:
        payload: dict[str, Any] = {
            "clip_ids": clip_ids,
            "mode": mode.value,
            "override_audio_checks": override_checks,
        }
        return dict(
            document_sync.host_command_result(
                document_sync.submit_host_document_command(
                    project, "DeleteClip", payload, client_id=cli_actor()
                )
            )
        )

    typer.echo(json.dumps(require_cut_applied(delete), indent=2))


def edit_propose_range_cut_cmd(
    project: Path = typer.Option(..., "--project"),
    start: float = typer.Option(..., "--start", help="Timeline seconds"),
    end: float = typer.Option(..., "--end", help="Timeline seconds"),
    tracks: str | None = typer.Option(
        None, "--tracks", help="Comma-separated lanes (default every dialogue lane)"
    ),
    command_id: str | None = typer.Option(
        None, "--command-id", help="Reuse only to retry the same range"
    ),
    mode: EditMode = typer.Option(
        EditMode.GAP,
        "--mode",
        help="gap leaves a hole; ripple closes the span on every dialogue lane when approved.",
    ),
) -> None:
    """Propose an exact range cut; approve it with `edit approve`."""
    from uuid import uuid4

    from podcast_mcp.util.tracks import dialogue_track_ids

    ws = ProjectWorkspace.open(project)
    track_ids = (
        [t.strip() for t in tracks.split(",") if t.strip()]
        if tracks
        else dialogue_track_ids(ws.project)
    )
    target = EditService(ws).selected_range_target(start, end, track_ids)
    reply = document_sync.submit_host_document_command(
        project,
        "EditSelectedRange",
        {"targets": [target.model_dump(mode="json")], "action": "cut", "mode": mode.value},
        client_id="cli",
        command_id=command_id or f"cli-range-cut-{uuid4().hex}",
    )
    typer.echo(json.dumps(document_sync.host_command_result(reply), indent=2))


def edit_copy_segment_cmd(
    project: Path = typer.Option(..., "--project"),
    start: float = typer.Option(..., "--start", help="Timeline seconds"),
    end: float = typer.Option(..., "--end", help="Timeline seconds"),
    tracks: str | None = typer.Option(
        None, "--tracks", help="Comma-separated tracks (default every track with clips)"
    ),
) -> None:
    """Print the clipboard Studio Copy holds for a range; feed it to `edit paste-segment`."""
    track_ids = [t.strip() for t in tracks.split(",") if t.strip()] if tracks else None
    ws = ProjectWorkspace.open(project)
    clipboard = TimelineService(ws).copy_segment(start, end, track_ids)
    typer.echo(json.dumps(clipboard.model_dump(mode="json"), indent=2))


def edit_paste_segment_cmd(
    project: Path = typer.Option(..., "--project"),
    at: float = typer.Option(..., "--at", help="Timeline seconds to paste at"),
    clipboard: typer.FileText = typer.Option(
        ..., "--clipboard", help="JSON from `edit copy-segment` (- for stdin)"
    ),
    mode: EditMode = typer.Option(
        EditMode.RIPPLE,
        "--mode",
        help=(
            "Use ripple to open time on every dialogue track. "
            "Use gap to paste over dialogue, music or SFX tracks in place."
        ),
    ),
) -> None:
    """Paste a copied range at --at, as Studio Paste does; undoable."""
    raw = json.load(clipboard)
    if not isinstance(raw, dict):
        raise typer.BadParameter("--clipboard must hold the object `edit copy-segment` prints")
    typer.echo(
        json.dumps(
            document_sync.submit_paste_segment(project, at, raw, mode=mode, client_id="cli"),
            indent=2,
        )
    )


def edit_insert_gap_cmd(
    project: Path = typer.Option(..., "--project"),
    at: float = typer.Option(..., "--at"),
    duration: float = typer.Option(1.0, "--duration"),
) -> None:
    result = cli_submit(project, "InsertGap", {"at_time": at, "duration_sec": duration})
    typer.echo(json.dumps(result, indent=2))


def edit_fade_joins_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    fade_ms: int | None = typer.Option(
        None,
        "--fade-ms",
        help="Fade length for every join, held to the Longest automatic join fade. Left out, each join gets its own recommended fade up to that limit",
    ),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    result: Mapping[str, Any]
    if dry_run:
        ws = ProjectWorkspace.open(project)
        result = (
            TimelineService(ws)
            .preview_fade_joins(track_id=track, speaker=speaker, fade_ms=fade_ms)
            .model_dump()
        )
    else:
        result = cli_submit(
            project, "FadeJoins", {"track_id": track, "speaker": speaker, "fade_ms": fade_ms}
        )
    typer.echo(json.dumps(result, indent=2))


def edit_crossfade_joins_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    fade_ms: int | None = typer.Option(None, "--fade-ms"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    result: Mapping[str, Any]
    if dry_run:
        ws = ProjectWorkspace.open(project)
        result = (
            TimelineService(ws)
            .preview_crossfade_joins(track_id=track, speaker=speaker, fade_ms=fade_ms)
            .model_dump()
        )
    else:
        result = cli_submit(
            project,
            "CrossfadeJoins",
            {"track_id": track, "speaker": speaker, "fade_ms": fade_ms},
        )
    typer.echo(json.dumps(result, indent=2))


def edit_set_clip_fade_cmd(
    project: Path = typer.Option(..., "--project"),
    clip: str = typer.Option(..., "--clip", help="Clip id"),
    fade_in_ms: int | None = typer.Option(
        None, "--fade-in-ms", min=0, help="Fade-in length in ms; left out keeps the current one"
    ),
    fade_out_ms: int | None = typer.Option(
        None, "--fade-out-ms", min=0, help="Fade-out length in ms; left out keeps the current one"
    ),
    fade_in_curve: FadeCurve | None = typer.Option(
        None, "--fade-in-curve", help="linear | equal_power | s; left out keeps the current shape"
    ),
    fade_out_curve: FadeCurve | None = typer.Option(
        None, "--fade-out-curve", help="linear | equal_power | s; left out keeps the current shape"
    ),
) -> None:
    """Set one clip's fades by hand. Bounded only by the clip, not by the Longest automatic join fade.

    The result reports the applied fade_in_ms / fade_out_ms and clamped (true when the clip
    shortened a request). The same edit as the set_clip_fade_tool MCP tool.
    """
    if (
        fade_in_ms is None
        and fade_out_ms is None
        and fade_in_curve is None
        and fade_out_curve is None
    ):
        raise typer.BadParameter("Pass at least one of --fade-in-ms, --fade-out-ms or a curve.")

    ws = ProjectWorkspace.open(project)
    current = next((c for c in ws.project.clips if c.id == clip), None)
    if current is None:
        raise CodedValueError(f"unknown clip_id: {clip!r}", code="clip_not_found")
    payload: dict[str, Any] = {
        "clip_id": clip,
        "fade_in_ms": current.fade_in_ms if fade_in_ms is None else fade_in_ms,
        "fade_out_ms": current.fade_out_ms if fade_out_ms is None else fade_out_ms,
        "expected": {
            "fade_in_ms": current.fade_in_ms,
            "fade_out_ms": current.fade_out_ms,
            "fade_in_curve": current.fade_in_curve.value,
            "fade_out_curve": current.fade_out_curve.value,
        },
    }
    if fade_in_curve is not None:
        payload["fade_in_curve"] = fade_in_curve.value
    if fade_out_curve is not None:
        payload["fade_out_curve"] = fade_out_curve.value
    result = document_sync.submit_host_command_result(
        project, "SetClipFade", payload, client_id="cli"
    )
    typer.echo(json.dumps(result, indent=2))


def edit_set_clip_join_cmd(
    project: Path = typer.Option(..., "--project"),
    left: str = typer.Option(..., "--left", help="Left clip id"),
    right: str = typer.Option(..., "--right", help="Right (next) clip id"),
    mode: str = typer.Option(..., "--mode", help="fade | crossfade | cut"),
    length_ms: int | None = typer.Option(None, "--length-ms"),
) -> None:
    """Set one join's mode and fades (crossfade needs fades to blend)."""
    result = cli_submit(
        project,
        "SetClipJoin",
        {"left_clip_id": left, "right_clip_id": right, "mode": mode, "length_ms": length_ms},
    )
    typer.echo(json.dumps(result, indent=2))


def edit_trim_clip_cmd(
    project: Path = typer.Option(..., "--project"),
    clip: str = typer.Option(..., "--clip", help="Clip id"),
    edge: str = typer.Option(..., "--edge", help="in | out"),
    source_sec: float = typer.Option(
        ..., "--source-sec", help="New edge position in source-media seconds"
    ),
    mode: EditMode = typer.Option(
        EditMode.RIPPLE,
        "--mode",
        help="ripple: every dialogue track moves with the edge; gap: only this edge moves",
    ),
    override_checks: bool = override_audio_checks_option(),
) -> None:
    """Move one clip edge; `play context` suggests the value."""
    if edge not in ("in", "out"):
        raise typer.BadParameter("--edge must be in or out")
    if not math.isfinite(source_sec):
        raise CodedValueError("source_sec must be finite", code="source_sec_not_finite")
    trim_edge = cast(Literal["in", "out"], edge)
    ws = ProjectWorkspace.open(project)
    with ws.transaction():
        revision = (
            EditService(ws)
            .boundary_context(TrimBoundaryTarget(clip_id=clip, edge=trim_edge, mode=mode))
            .token
        )

    def trim() -> dict[str, Any]:
        return cli_submit(
            project,
            "TrimClipEdge",
            {
                "clip_id": clip,
                "edge": trim_edge,
                "source_sec": source_sec,
                "mode": mode.value,
                "expected_token": revision,
                "override_audio_checks": override_checks,
            },
        )

    with cli_override(override_checks):
        result = require_cut_applied(trim)
    typer.echo(json.dumps(result, indent=2))


def edit_roll_join_cmd(
    project: Path = typer.Option(..., "--project"),
    left: str = typer.Option(..., "--left", help="Left clip id"),
    right: str = typer.Option(..., "--right", help="Right clip id"),
    delta_sec: float = typer.Option(
        ..., "--delta-sec", help="Source seconds to move the join (positive is later)"
    ),
) -> None:
    """Roll a join: both edges move together, the pair keeps its length.

    The clips must touch; with a gap between them it exits 1 with code roll_needs_abutting_clips.
    A timing correction inside a clip can stop the roll short; the output then has
    step_stop saying where and why.
    """
    ws = ProjectWorkspace.open(project)
    target = RollBoundaryTarget(left_clip_id=left, right_clip_id=right)
    reply = document_sync.submit_host_document_command(
        project,
        "RollClipJoin",
        {
            "left_clip_id": left,
            "right_clip_id": right,
            "delta_sec": delta_sec,
            "expected_token": EditService(ws).boundary_context(target).token,
        },
        client_id="cli",
    )
    typer.echo(json.dumps(document_sync.host_command_result(reply), indent=2))


def edit_list_clips_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    include_timing_steps: bool = typer.Option(False, "--timing-steps"),
) -> None:
    ws = ProjectWorkspace.open(project)
    listing = TimelineService(ws).list_clips(track, include_timing_steps=include_timing_steps)
    typer.echo(json.dumps(listing.model_dump(), indent=2))


def edit_list_applied_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(
        json.dumps(
            EditService(ws).list_applied_edits(
                track_id=track,
                timeline_start=start,
                timeline_end=end,
            ),
            indent=2,
        )
    )


def edit_render_status_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(EditService(ws).render_status(), indent=2))


def edit_shorten_gaps_cmd(
    project: Path = typer.Option(..., "--project"),
    max_gap: float = typer.Option(0.35, "--max-gap"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
    override_checks: bool = override_audio_checks_option(),
) -> None:
    def shorten() -> dict[str, Any]:
        return cli_submit(
            project,
            "ShortenWordGaps",
            {
                "max_gap_sec": max_gap,
                "use_inaudible_opt": inaudible_opt,
                "override_audio_checks": override_checks,
            },
        )

    with cli_override(override_checks):
        result = require_cut_applied(shorten)
    typer.echo(json.dumps(result, indent=2))


def register_timeline_commands(edit_app: typer.Typer) -> None:
    """Register timeline, clip, join, and gap subcommands onto ``edit_app``."""
    edit_app.command("strip-silence")(edit_strip_silence_cmd)
    edit_app.command("ripple-delete")(edit_ripple_delete_cmd)
    edit_app.command("move")(edit_move_cmd)
    edit_app.command("move-clips")(edit_move_clips_cmd)
    edit_app.command("delete-clips")(edit_delete_clips_cmd)
    edit_app.command("propose-range-cut")(edit_propose_range_cut_cmd)
    edit_app.command("copy-segment")(edit_copy_segment_cmd)
    edit_app.command("paste-segment")(edit_paste_segment_cmd)
    edit_app.command("insert-gap")(edit_insert_gap_cmd)
    edit_app.command("fade-joins")(edit_fade_joins_cmd)
    edit_app.command("crossfade-joins")(edit_crossfade_joins_cmd)
    edit_app.command("set-clip-fade")(edit_set_clip_fade_cmd)
    edit_app.command("set-clip-join")(edit_set_clip_join_cmd)
    edit_app.command("trim-clip")(edit_trim_clip_cmd)
    edit_app.command("roll-join")(edit_roll_join_cmd)
    edit_app.command("list-clips")(edit_list_clips_cmd)
    edit_app.command("list-applied")(edit_list_applied_cmd)
    edit_app.command("render-status")(edit_render_status_cmd)
    edit_app.command("shorten-gaps")(edit_shorten_gaps_cmd)
