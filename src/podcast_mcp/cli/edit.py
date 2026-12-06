from __future__ import annotations

import json
import logging
import math
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, cast

import typer

import podcast_mcp.services.document_sync as document_sync
from podcast_mcp.cli.context import get_progress
from podcast_mcp.cli.cut_speech import (
    cli_actor,
    cli_override,
    override_audio_checks_option,
    require_cut_applied,
)
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation
from podcast_mcp.edits.decisions import UNSURE_WORD_REASON, AskedEdits, HeldEdit
from podcast_mcp.edits.edit_reasons import NL_RANGE_REASON
from podcast_mcp.edits.source_removals import STALE_REASON, cut_label
from podcast_mcp.edits.tighten_intensity import normalize_tighten_intensity
from podcast_mcp.models import EditMode, FadeCurve
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    POOL_WAIT_SEC,
    AnalysisService,
    EditService,
    TimelineService,
    TrimBoundaryTarget,
    await_room_tone_pools,
    with_audio_check,
)
from podcast_mcp.services.jobs import run_audio_edit
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import RENDER_LOCK_TIMEOUT_SEC

log = logging.getLogger(__name__)
edit_app = typer.Typer(help="Transcript-driven cuts for natural language editing.")


def _cli_submit(
    project: Path,
    command_type: document_sync.DocumentCommandType,
    payload: dict[str, Any],
    *,
    range_policy: str = "propose",
) -> dict[str, Any]:
    return dict(
        document_sync.submit_host_command_result(
            project,
            command_type,
            payload,
            client_id=cli_actor(),
            role="cli",
            range_policy=range_policy,
        )
    )


@edit_app.command("inspect-clip-bleed")
def inspect_clip_bleed_cmd(
    project: Path = typer.Option(..., "--project"),
    clip: str = typer.Option(..., "--clip"),
    track: str = typer.Option(..., "--track"),
) -> None:
    """Inspect automatic attenuation on one clip and return guarded Restore targets."""
    inspection = TimelineService(ProjectWorkspace.open(project)).inspect_clip_bleed(
        clip, track_id=track
    )
    typer.echo(inspection.model_dump_json(indent=2))


@edit_app.command("restore-clip-bleed")
def restore_clip_bleed_cmd(
    project: Path = typer.Option(..., "--project"),
    target: Path = typer.Option(..., "--target", help="JSON file containing one inspected target."),
    command_id: str | None = typer.Option(
        None, "--command-id", help="Reuse this ID to retry the same submitted Restore."
    ),
) -> None:
    """Save Restore for the inspected occurrence without rendering audio."""
    from podcast_mcp.edits.bleed_restore_targets import BleedRestoreTarget

    parsed = BleedRestoreTarget.model_validate_json(target.read_text())
    reply = document_sync.submit_host_document_command(
        project,
        "RestoreClipBleed",
        {"target": parsed.model_dump(mode="json")},
        client_id="cli:host",
        command_id=command_id,
    )
    typer.echo(json.dumps(document_sync.host_command_result(reply), indent=2))


@edit_app.command("applied")
def applied_edits_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    as_json: bool = typer.Option(False, "--json", help="Emit the records as JSON"),
) -> None:
    """List applied edits with the server's Restore state for each."""
    listing = EditService(ProjectWorkspace.open(project)).list_applied_edits(track_id=track)
    if as_json:
        typer.echo(json.dumps(listing, indent=2, default=str))
        return
    for record in listing["records"]:
        typer.echo(f"{record['id']}\t{record['operation']}\t{record['restore']['state']}")


@edit_app.command("restore-edit")
def restore_edit_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: list[str] = typer.Option(..., "--id", help="Applied edit id. Repeat for several."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Plan the Restore and write nothing."),
    as_json: bool = typer.Option(False, "--json", help="Emit the RestoreResult as JSON"),
    command_id: str | None = typer.Option(
        None, "--command-id", help="Reuse this ID to retry the same submitted Restore."
    ),
) -> None:
    """Restore applied edits as one History step. Exit 0 ok, 2 conflict, 3 forbidden."""
    try:
        reply = document_sync.submit_host_document_command(
            project,
            "RestoreAppliedEdit",
            {"ids": ids, "dry_run": dry_run},
            client_id="cli:host",
            command_id=command_id,
        )
    except PermissionError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(3) from exc
    result = document_sync.host_command_result(reply)
    if as_json:
        typer.echo(json.dumps(result, indent=2))
    else:
        typer.echo(f"{result['status']}: {', '.join(ids)}")
        for conflict in result["conflicts"]:
            typer.echo(f"  {conflict['code']}: {conflict['message']}", err=True)
    if result["status"] == "conflict":
        raise typer.Exit(2)


def _audit_proposed(project: Path, ids: list[str]) -> tuple[dict[str, str], bool]:
    try:
        return EditService(ProjectWorkspace.open(project)).check_proposed(ids)
    except (OSError, ValueError):
        log.debug("Advisory edit audit failed", exc_info=True)
        return {}, False


def propose_edits_cmd(
    project: Path = typer.Option(..., "--project"),
    edit_mode: str | None = typer.Option(
        None,
        "--edit-mode",
        help="ripple (default from config) or mute (silence in place).",
    ),
    intensity: str | None = typer.Option(
        None,
        "--intensity",
        help="light, medium (default from tighten.intensity), or aggressive preset.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the proposal as JSON"),
) -> None:
    if intensity is not None:
        try:
            intensity = normalize_tighten_intensity(intensity)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--intensity") from exc
    result = _cli_submit(
        project, "ProposeTighten", {"edit_mode": edit_mode, "intensity": intensity}
    )
    held, checked = _audit_proposed(project, [e["id"] for e in result["edits"]])
    payload = with_audio_check(result, held, checked)
    if as_json:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    typer.echo(payload["summary"])


def apply_edits_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    result = _cli_submit(project, "ApplyAutoEdits", {})
    typer.echo(f"Applied {result['applied_count']} auto edit decisions.")


def edit_context_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(EditService(ws).build_context())


@edit_app.command("search")
def edit_search_cmd(
    project: Path = typer.Option(..., "--project"),
    query: str = typer.Option(..., "--query"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    ws = ProjectWorkspace.open(project)
    matches = EditService(ws).search(query, track_id=track, speaker=speaker)
    typer.echo(json.dumps([m.__dict__ for m in matches], indent=2))


@edit_app.command("cut-range")
def edit_cut_range_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
    start: float = typer.Option(..., "--start"),
    end: float = typer.Option(..., "--end"),
    reason: str = typer.Option(NL_RANGE_REASON, "--reason"),
    review: bool = typer.Option(True, "--review/--no-review"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
) -> None:
    _cli_submit(
        project,
        "StageTimeRangeCut",
        {
            "track_id": track,
            "start": start,
            "end": end,
            "reason": reason,
            "review_required": review,
            "use_inaudible_opt": inaudible_opt,
        },
    )
    typer.echo(f"Cut {track} {start}-{end}s")


@edit_app.command("cut-text")
def edit_cut_text_cmd(
    project: Path = typer.Option(..., "--project"),
    query: str = typer.Option(..., "--query"),
    track: str | None = typer.Option(None, "--track"),
    all_matches: bool = typer.Option(False, "--all"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
) -> None:
    result = _cli_submit(
        project,
        "StageTextMatchCut",
        {
            "query": query,
            "track_id": track,
            "match_all": all_matches,
            "review_required": True,
            "use_inaudible_opt": inaudible_opt,
        },
    )
    typer.echo(f"Created {len(result['edits'])} cut(s)")


@edit_app.command("cut-utterance")
def edit_cut_utterance_cmd(
    project: Path = typer.Option(..., "--project"),
    index: int = typer.Option(..., "--index"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
) -> None:
    _cli_submit(
        project,
        "StageUtteranceCut",
        {"utterance_index": index, "review_required": True, "use_inaudible_opt": inaudible_opt},
    )
    typer.echo(f"Cut utterance {index}")


@edit_app.command("approve")
def edit_approve_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: str | None = typer.Option(None, "--ids", help="Comma-separated edit ids"),
    all_pending: bool = typer.Option(
        False, "--all", help="Approve every pending proposal (a held one is named and stays)"
    ),
    override: bool = override_audio_checks_option(),
) -> None:
    """Approve pending proposals; checks hold unclear ones unless --override-audio-checks."""
    ws = ProjectWorkspace.open(project)
    if all_pending == (ids is not None):
        raise typer.BadParameter("pass --ids or --all (apply-suggested gives each its own action)")
    if all_pending:
        edit_ids = [
            e.id for e in EditService(ws).list_decisions(applied=False, review_required=True)
        ]
    else:
        edit_ids = [x.strip() for x in (ids or "").split(",") if x.strip()]

    # More than one edit is a bulk approve: cuts over an unsure word stay pending (name one with --ids).
    bulk = all_pending or len(set(edit_ids)) > 1

    # Measure missing room tone first, outside the project lock, so the cuts fill as they preview (#4874).
    await_room_tone_pools(ws.project, wait_sec=POOL_WAIT_SEC)
    with cli_override(override):
        result = _cli_submit(
            project,
            "ApproveEdits",
            {
                "ids": edit_ids,
                "hold_blocked": True,
                "override_audio_checks": override,
                "skip_unsure": bulk,
            },
            range_policy="apply",
        )
    if "count" not in result:
        require_cut_applied(lambda: result)
    n = int(result["count"])
    held_all = [
        HeldEdit(h["id"], h["label"], h["reason"], h.get("code")) for h in result.get("held", [])
    ]
    unsure = [h for h in held_all if h.reason == UNSURE_WORD_REASON]
    held = [h for h in held_all if h.reason != UNSURE_WORD_REASON]
    asked = (
        [
            AskedEdits(
                tuple(result["confirm_ids"]),
                CutSpeechConfirmation.model_validate(result["needs_confirmation"]),
            )
        ]
        if "needs_confirmation" in result
        else []
    )
    typer.echo(f"Approved {n} edit(s).")
    _echo_held(held_all, asked)
    if unsure:
        typer.echo(
            "Edits over an unsure word stay pending. Check the words (`podcast transcript review`), "
            "then approve one by name: --ids <id>.",
            err=True,
        )
    if asked or any(item.reason not in (STALE_REASON, UNSURE_WORD_REASON) for item in held):
        typer.echo(
            "Held edits stay pending. Repeat with --ids <id,...> --override-audio-checks "
            "to apply them as they are.",
            err=True,
        )
    if n == 0 and not (held_all or asked):
        typer.echo("Warning: no edits were approved — check the edit ids.", err=True)
    if n == 0 and (held_all or asked) and not all_pending:
        raise typer.Exit(1)


_HELD_LINES_SHOWN = 8


def _echo_held(held: list[HeldEdit], asked: list[AskedEdits]) -> None:
    """A few held edits are listed one by one; many are summed up by reason."""
    total = len(held) + sum(len(group.edit_ids) for group in asked)
    if total <= _HELD_LINES_SHOWN:
        for item in held:
            typer.echo(f"Held {item.edit_id}: {item.label} ({item.reason}).", err=True)
        for group in asked:
            typer.echo(f"Held {', '.join(group.edit_ids)}: {group.confirmation.message}", err=True)
        return
    reasons = Counter(item.reason for item in held)
    reasons.update({group.confirmation.message: len(group.edit_ids) for group in asked})
    typer.echo(f"Held {total} edit(s):", err=True)
    for reason, count in reasons.most_common():
        typer.echo(f"  {count} x {reason}", err=True)
    typer.echo("Run `podcast edit held` to list each one.", err=True)


@edit_app.command("held")
def edit_held_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: str | None = typer.Option(None, "--ids", help="Comma-separated edit ids (default: all)"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List the pending proposals the audio checks would hold, and why. Changes nothing."""
    ws = ProjectWorkspace.open(project)
    id_list = [x.strip() for x in ids.split(",") if x.strip()] if ids else None
    held, asked = EditService(ws).held_by_checks(id_list)
    rows = [{"id": h.edit_id, "label": h.label, "reason": h.reason} for h in held]
    rows += [
        {"id": i, "label": "cuts other speech", "reason": group.confirmation.message}
        for group in asked
        for i in group.edit_ids
    ]
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        typer.echo("Nothing is held: approve --all would apply every pending proposal.")
        return
    for row in rows:
        typer.echo(f"{row['id']}: {row['label']} ({row['reason']})")
    typer.echo(
        f"{len(rows)} held. Apply them as they are with: "
        "edit approve --ids <id,...> --override-audio-checks"
    )


@edit_app.command("apply-suggested")
def edit_apply_suggested_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: str | None = typer.Option(
        None, "--ids", help="Comma-separated edit ids (default: every pending tighten proposal)"
    ),
    override: list[str] = typer.Option(
        [], "--override", help="ID=ACTION (cut, shorten, lower or leave) for one sound; repeatable"
    ),
    revise: bool = typer.Option(
        False,
        "--revise",
        help="Change sounds of the latest batch: step back to before it and apply it again "
        "with --override on top, as one undo step (takes no --ids)",
    ),
    override_checks: bool = override_audio_checks_option(),
) -> None:
    """Apply every pending sound's suggested action in one undo step.

    All pending sounds, or several --ids, leave a cut over an unsure word pending; --ids <id>
    for one cut applies it.
    """
    overrides: dict[str, str] = {}
    for item in override:
        edit_id, _, action = item.partition("=")
        if not edit_id or not action:
            raise typer.BadParameter(f"--override wants ID=ACTION, got {item!r}")
        overrides[edit_id] = action
    ws = ProjectWorkspace.open(project)
    id_list = [x.strip() for x in ids.split(",") if x.strip()] if ids else None
    # Every pending sound or several ids is a bulk apply: cuts over an unsure word stay pending
    # (name one with --ids <id>). A revise re-applies the latest batch and keeps its own cuts.
    bulk = not revise and (id_list is None or len(set(id_list)) > 1)
    await_room_tone_pools(ws.project, wait_sec=POOL_WAIT_SEC)  # outside the lock (#4874)
    with cli_override(override_checks):
        result = _cli_submit(
            project,
            "ApplySuggestedActions",
            {
                "ids": id_list,
                "overrides": overrides,
                "revise": revise,
                "override_audio_checks": override_checks,
                "skip_unsure": bulk,
            },
        )
    typer.echo(result["summary"])
    held_unsure = result.get("held_unsure") or []
    if held_unsure:
        saved_project = ProjectWorkspace.open(project).project
        pending = {e.id: e for e in saved_project.edit_decisions}
        _echo_held(
            [
                HeldEdit(i, cut_label(saved_project, pending[i]), UNSURE_WORD_REASON)
                for i in held_unsure
                if i in pending
            ],
            [],
        )
        typer.echo(
            "Edits over an unsure word stay pending. Check the words (`podcast transcript review`), "
            "then apply one by name: --ids <id>.",
            err=True,
        )


@edit_app.command("reject")
def edit_reject_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: str = typer.Option(..., "--ids", help="Comma-separated edit ids"),
) -> None:
    result = _cli_submit(
        project,
        "RejectEdits",
        {"ids": [x.strip() for x in ids.split(",") if x.strip()]},
        range_policy="apply",
    )
    typer.echo(f"Removed {result['count']} edit(s).")


@edit_app.command("list")
def edit_list_cmd(
    project: Path = typer.Option(..., "--project"),
    pending: bool = typer.Option(False, "--pending"),
) -> None:
    ws = ProjectWorkspace.open(project)
    rows = EditService(ws).list_decision_rows(review_required=True if pending else None)
    typer.echo(json.dumps(rows, indent=2))


@edit_app.command("list-envelope")
def edit_list_envelope_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
) -> None:
    """Print a track's volume envelope points with their ids: the `expected_points` baseline."""
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps({"points": EditService(ws).envelope_points(track)}, indent=2))


@edit_app.command("duck")
def edit_duck_cmd(
    project: Path = typer.Option(..., "--project"),
    track: list[str] | None = typer.Option(
        None,
        "--track",
        help="Track to duck; repeat for several. Omitted: every unmuted music track "
        "(including a music segment lane) and every track with a duck-under-dialogue segment.",
    ),
    dialogue_track: list[str] | None = typer.Option(
        None,
        "--dialogue-track",
        help="Dialogue track whose speech ducks the bed; repeat for several. Omitted: all.",
    ),
    depth_db: float | None = typer.Option(
        None,
        "--depth-db",
        min=-40.0,
        max=0.0,
        help="Dip depth in dB. Omitted: the project's mix.music_under_vo_db (-18 by default).",
    ),
    attack: float | None = typer.Option(None, "--attack", min=0.0, max=10.0),
    hold: float | None = typer.Option(None, "--hold", min=0.0, max=10.0),
    release: float | None = typer.Option(None, "--release", min=0.0, max=10.0),
    min_gap: float | None = typer.Option(None, "--min-gap", min=0.0, max=10.0),
    min_speech: float | None = typer.Option(None, "--min-speech", min=0.0, max=10.0),
    dry_run: bool = typer.Option(False, "--dry-run", help="Plan only; write nothing."),
    plan_token: str | None = typer.Option(
        None, "--plan-token", help="Apply only if the plan still matches this dry run's token."
    ),
) -> None:
    """Duck music under speech: one undo step writes the dip as volume keyframes.

    Prints the result as JSON. A dry run also prints each track's points and speech regions.
    """
    given = {
        "track_ids": track or None,
        "dialogue_track_ids": dialogue_track or None,
        "depth_db": depth_db,
        "attack_sec": attack,
        "hold_sec": hold,
        "release_sec": release,
        "min_gap_sec": min_gap,
        "min_speech_sec": min_speech,
        "expected_plan_token": plan_token,
    }
    payload: dict[str, Any] = {k: v for k, v in given.items() if v is not None}
    payload["dry_run"] = dry_run
    result = document_sync.submit_host_command_result(str(project), "ApplyDucking", payload)
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("impact")
def edit_impact_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    report = EditService(ws).impact_report(markdown=True)
    typer.echo(report)


@edit_app.command("transcript")
def edit_transcript_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(EditService(ws).transcript_timestamps())


@edit_app.command("preview-cut")
def edit_preview_cut_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    start: float = typer.Option(..., "--start"),
    end: float = typer.Option(..., "--end"),
    timeline: bool = typer.Option(False, "--timeline"),
) -> None:
    ws = ProjectWorkspace.open(project)
    out = AnalysisService(ws).preview_inaudible_cut(
        track_id=track,
        speaker=speaker,
        start=start,
        end=end,
        timeline=timeline,
    )
    typer.echo(json.dumps(out, indent=2))


@edit_app.command("suggest-handoff-cut")
def edit_suggest_handoff_cut_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    keep_left_end: float = typer.Option(
        ...,
        "--keep-left-end",
        help="Timeline end of material to keep on the left (e.g. punchline).",
    ),
    keep_right_start: float = typer.Option(
        ...,
        "--keep-right-start",
        help="Timeline start of material to keep on the right (e.g. closing pivot).",
    ),
    min_island_sec: float = typer.Option(0.12, "--min-island-sec"),
    hop_ms: int = typer.Option(20, "--hop-ms"),
    retain_sec: float = typer.Option(
        1.0,
        "--retain-sec",
        help="Target room-tone beat to keep after punchline / before pivot.",
    ),
) -> None:
    """Propose quiet handoff bounds across all dialogue lanes, including muted lanes.

    Use --track or --speaker to analyze only one lane.
    """
    ws = ProjectWorkspace.open(project)
    out = AnalysisService(ws).suggest_handoff_cut(
        track_id=track,
        speaker=speaker,
        keep_left_end=keep_left_end,
        keep_right_start=keep_right_start,
        min_island_sec=min_island_sec,
        hop_ms=hop_ms,
        retain_sec=retain_sec,
    )
    typer.echo(json.dumps(out, indent=2))


@edit_app.command("join-quality")
def edit_join_quality_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    join: float | None = typer.Option(None, "--join"),
    cut_start: float | None = typer.Option(None, "--cut-start"),
    cut_end: float | None = typer.Option(None, "--cut-end"),
    timebase: str = typer.Option("timeline", "--timebase"),
) -> None:
    ws = ProjectWorkspace.open(project)
    out = TimelineService(ws).join_quality(
        track_id=track,
        speaker=speaker,
        join_sec=join,
        cut_start=cut_start,
        cut_end=cut_end,
        timebase=timebase,
    )
    typer.echo(json.dumps(out.model_dump(), indent=2))


@edit_app.command("join-sweep")
def edit_join_sweep_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
) -> None:
    ws = ProjectWorkspace.open(project)
    out = TimelineService(ws).join_qa_sweep(track_id=track)
    typer.echo(json.dumps(out.model_dump(), indent=2))


@edit_app.command("join-label")
def edit_join_label_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    join: float = typer.Option(..., "--join"),
    verdict: str = typer.Option(..., "--verdict"),
    note: str = typer.Option("", "--note"),
    timebase: str = typer.Option("source", "--timebase"),
    play: bool = typer.Option(False, "--play/--no-play"),
) -> None:
    ws = ProjectWorkspace.open(project)
    out = TimelineService(ws).join_label(
        track_id=track,
        speaker=speaker,
        join_sec=join,
        verdict=verdict,
        timebase=timebase,
        note=note,
        play=play,
    )
    typer.echo(json.dumps(out.model_dump(), indent=2))


@edit_app.command("join-train")
def edit_join_train_cmd(
    project: Path = typer.Option(..., "--project"),
    labels: Path | None = typer.Option(None, "--labels"),
    out: Path | None = typer.Option(None, "--out"),
) -> None:
    ws = ProjectWorkspace.open(project)
    result = TimelineService(ws).join_train(labels_path=labels, out_path=out)
    typer.echo(json.dumps(result.model_dump(), indent=2))


@edit_app.command("strip-silence")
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
    inaudible_opt: bool = typer.Option(
        True,
        "--inaudible-opt/--no-inaudible-opt",
        help="Ignored for strip-silence (API compatibility only).",
    ),
) -> None:
    result = _cli_submit(
        project,
        "StripSilence",
        {
            "track_id": track,
            "speaker": speaker,
            "over_voice_floor_db": over_voice_floor_db,
            "min_duration_sec": min_duration,
            "use_inaudible_opt": inaudible_opt,
        },
    )
    typer.echo(json.dumps(result, indent=2))


def _ripple_delete_summary(result: dict[str, Any]) -> str:
    """One-line verdict for a ripple-delete result (``--json`` has the rest).

    ``ripple-delete`` otherwise prints ~200 lines of per-detector JSON with no
    verdict up front, so an agent has to pull `verdict` / `risk` /
    `timeline_duration_sec` out by hand.
    """
    bits: list[str] = []
    duration = result.get("timeline_duration_sec")
    if duration is not None:
        bits.append(f"timeline now {duration:.2f}s")
    tracks = result.get("affected_tracks")
    if tracks:
        bits.append(f"{len(tracks)} track(s)")
    join_quality = result.get("join_quality")
    if isinstance(join_quality, dict) and join_quality.get("verdict") is not None:
        risk = join_quality.get("risk")
        verdict_bit = f"join {join_quality['verdict']}"
        if risk is not None:
            verdict_bit += f" (risk {risk})"
        bits.append(verdict_bit)
    if not bits:
        return "Ripple-deleted."
    return "Ripple-deleted: " + ", ".join(bits) + "."


@edit_app.command("ripple-delete")
def edit_ripple_delete_cmd(
    project: Path = typer.Option(..., "--project"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
    query: str | None = typer.Option(None, "--query"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
    track: list[str] = typer.Option(
        [], "--track", help="Track whose speech this cut removes (repeatable)"
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the full per-detector result as JSON"),
    override_checks: bool = override_audio_checks_option(),
) -> None:
    """Ripple-delete a range on every dialogue track; the audio checks hold a harsh cut."""
    command_type: Literal["RippleDeleteText", "CutRange"]
    if query:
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
        result = require_cut_applied(lambda: _cli_submit(project, command_type, payload))
    if as_json:
        typer.echo(json.dumps(result, indent=2))
        return
    typer.echo(_ripple_delete_summary(result))


@edit_app.command("move")
def edit_move_cmd(
    project: Path = typer.Option(..., "--project"),
    source_start: float | None = typer.Option(None, "--from-start"),
    source_end: float | None = typer.Option(None, "--from-end"),
    insert_at: float | None = typer.Option(None, "--to"),
    from_query: str | None = typer.Option(None, "--from-query"),
    to_query: str | None = typer.Option(None, "--to-after", "--to-query"),
) -> None:
    if from_query and to_query:
        result = _cli_submit(
            project,
            "MoveByText",
            {"source_query": from_query, "destination_query": to_query, "position": "after"},
        )
    elif source_start is not None and source_end is not None and insert_at is not None:
        result = _cli_submit(
            project,
            "MoveSegment",
            {"source_start": source_start, "source_end": source_end, "insert_at": insert_at},
        )
    else:
        raise typer.BadParameter("provide time range or --from-query and --to-after")
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("move-clips")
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
    typer.echo(json.dumps(_cli_submit(project, "MoveClips", {"clips": raw}), indent=2))


@edit_app.command("delete-clips")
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
                    project, "DeleteClip", payload, client_id=cli_actor(), role="cli"
                )
            )
        )

    typer.echo(json.dumps(require_cut_applied(delete), indent=2))


@edit_app.command("propose-range-cut")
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
) -> None:
    """Propose an exact range cut (leaves a hole); approve it with `edit approve`."""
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
        {"targets": [target.model_dump(mode="json")], "action": "cut"},
        client_id="cli",
        command_id=command_id or f"cli-range-cut-{uuid4().hex}",
    )
    typer.echo(json.dumps(document_sync.host_command_result(reply), indent=2))


@edit_app.command("copy-segment")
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


@edit_app.command("paste-segment")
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


@edit_app.command("insert-gap")
def edit_insert_gap_cmd(
    project: Path = typer.Option(..., "--project"),
    at: float = typer.Option(..., "--at"),
    duration: float = typer.Option(1.0, "--duration"),
) -> None:
    result = _cli_submit(project, "InsertGap", {"at_time": at, "duration_sec": duration})
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("fade-joins")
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
        result = _cli_submit(
            project, "FadeJoins", {"track_id": track, "speaker": speaker, "fade_ms": fade_ms}
        )
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("crossfade-joins")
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
        result = _cli_submit(
            project,
            "CrossfadeJoins",
            {"track_id": track, "speaker": speaker, "fade_ms": fade_ms},
        )
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("set-clip-fade")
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


@edit_app.command("set-clip-join")
def edit_set_clip_join_cmd(
    project: Path = typer.Option(..., "--project"),
    left: str = typer.Option(..., "--left", help="Left clip id"),
    right: str = typer.Option(..., "--right", help="Right (next) clip id"),
    mode: str = typer.Option(..., "--mode", help="fade | crossfade | cut"),
    length_ms: int | None = typer.Option(None, "--length-ms"),
) -> None:
    """Set one join's mode and fades (crossfade needs fades to blend)."""
    result = _cli_submit(
        project,
        "SetClipJoin",
        {"left_clip_id": left, "right_clip_id": right, "mode": mode, "length_ms": length_ms},
    )
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("trim-clip")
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
        return _cli_submit(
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


@edit_app.command("roll-join")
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
    from podcast_mcp.services.document import RollBoundaryTarget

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


@edit_app.command("add-chapter")
def edit_add_chapter_cmd(
    project: Path = typer.Option(..., "--project"),
    at_time: float = typer.Option(..., "--at-time"),
    title: str = typer.Option(..., "--title"),
) -> None:
    result = document_sync.submit_host_command_result(
        project, "AddChapter", {"time": at_time, "title": title}, client_id="cli"
    )
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("remove-chapter")
def edit_remove_chapter_cmd(
    project: Path = typer.Option(..., "--project"),
    title: str = typer.Option(..., "--title"),
) -> None:
    ws = ProjectWorkspace.open(project)
    times = [c.time for c in ws.project.chapters if c.title == title]
    for time in times:
        _cli_submit(project, "DeleteChapter", {"time": time, "title": title})
    typer.echo(json.dumps({"removed": bool(times), "title": title}, indent=2))


@edit_app.command("list-chapters")
def edit_list_chapters_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(TimelineService(ws).list_chapters(), indent=2))


@edit_app.command("list-clips")
def edit_list_clips_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    include_timing_steps: bool = typer.Option(False, "--timing-steps"),
) -> None:
    ws = ProjectWorkspace.open(project)
    listing = TimelineService(ws).list_clips(track, include_timing_steps=include_timing_steps)
    typer.echo(json.dumps(listing.model_dump(), indent=2))


@edit_app.command("list-applied")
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


@edit_app.command("render-status")
def edit_render_status_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(EditService(ws).render_status(), indent=2))


@edit_app.command("shorten-gaps")
def edit_shorten_gaps_cmd(
    project: Path = typer.Option(..., "--project"),
    max_gap: float = typer.Option(0.35, "--max-gap"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
    override_checks: bool = override_audio_checks_option(),
) -> None:
    def shorten() -> dict[str, Any]:
        return _cli_submit(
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


@edit_app.command("analyze-cleanup")
def edit_analyze_cleanup_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.analyze_cleanup(track_id=track, speaker=speaker, progress=get_progress()), indent=2
        )
    )


@edit_app.command("audio-diagnostics")
def edit_audio_diagnostics_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.audio_diagnostics(track_id=track, speaker=speaker, start_sec=start, end_sec=end),
            indent=2,
        )
    )


@edit_app.command("recommend-fades")
def edit_recommend_fades_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(json.dumps(svc.recommend_fades(track_id=track, speaker=speaker), indent=2))


@edit_app.command("low-audibility")
def edit_low_audibility_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.low_audibility_words(track_id=track, speaker=speaker, progress=get_progress()),
            indent=2,
        )
    )


@edit_app.command("suppress-low-audibility")
def edit_suppress_low_audibility_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    reply = document_sync.submit_host_document_command(
        project,
        "SuppressLowAudibility",
        {"track_id": track, "speaker": speaker},
        client_id="cli:host",
    )
    typer.echo(json.dumps(document_sync.host_command_result(reply), indent=2))


@edit_app.command("gate-overreach")
def edit_gate_overreach_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.gate_overreach(track_id=track, speaker=speaker, progress=get_progress()), indent=2
        )
    )


@edit_app.command("audibility-map")
def edit_audibility_map_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.audibility_map(track_id=track, speaker=speaker, progress=get_progress()), indent=2
        )
    )


@edit_app.command("flagged-words")
def edit_flagged_words_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.flagged_words(track_id=track, speaker=speaker, progress=get_progress()), indent=2
        )
    )


@edit_app.command("reconciliation-status")
def edit_reconciliation_status_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(AnalysisService(ws).reconciliation_status(), indent=2))


@edit_app.command("reconcile-transcript")
def edit_reconcile_transcript_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview suppressions without applying (default applies per transcript_mode)",
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Force apply even when transcript_mode is flag or suggest",
    ),
    start: float | None = typer.Option(None, "--start", help="Limit to words at/after (sec)"),
    end: float | None = typer.Option(None, "--end", help="Limit to words before (sec)"),
) -> None:
    result: Mapping[str, Any]
    if dry_run:
        ws = ProjectWorkspace.open(project)
        result = AnalysisService(ws).preview_reconcile_transcript(
            track_id=track,
            speaker=speaker,
            start_sec=start,
            end_sec=end,
            progress=get_progress(),
        )
    else:
        dry_run_param: Literal[False] | None = False if apply else None
        result = _cli_submit(
            project,
            "ReconcileTranscript",
            {
                "track_id": track,
                "speaker": speaker,
                "dry_run": dry_run_param,
                "start_sec": start,
                "end_sec": end,
            },
        )
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("bleed-words")
def edit_bleed_words_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(
        json.dumps(
            AnalysisService(ws).list_bleed_words(
                track_id=track,
                speaker=speaker,
                start_sec=start,
                end_sec=end,
                progress=get_progress(),
            ),
            indent=2,
        )
    )


@edit_app.command("suppress-bleed")
def edit_suppress_bleed_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview candidates without applying (default applies suppressions)",
    ),
    words_json: str | None = typer.Option(
        None,
        "--words-json",
        help="JSON array of {track_id, source_id?, word_index}; source_id is required on a multi-take lane",
    ),
    exclude_words_json: str | None = typer.Option(
        None, "--exclude-words-json", help="JSON array of word keys to skip"
    ),
) -> None:
    words = json.loads(words_json) if words_json else None
    exclude = json.loads(exclude_words_json) if exclude_words_json else None
    if words is not None and not isinstance(words, list):
        raise typer.BadParameter("--words-json must be a JSON array")
    if exclude is not None and not isinstance(exclude, list):
        raise typer.BadParameter("--exclude-words-json must be a JSON array")

    payload = {
        "track_id": track,
        "speaker": speaker,
        "words": words,
        "exclude_words": exclude,
        "start_sec": start,
        "end_sec": end,
    }
    result: Mapping[str, Any]
    if dry_run:
        checked = document_sync.validate_payload("SuppressBleed", payload)
        ws = ProjectWorkspace.open(project)
        result = AnalysisService(ws).suppress_bleed(
            track_id=track,
            speaker=speaker,
            word_keys=checked["words"],
            exclude_word_keys=checked["exclude_words"],
            start_sec=start,
            end_sec=end,
            apply=False,
            progress=get_progress(),
        )
    else:
        result = document_sync.host_command_result(
            document_sync.submit_host_document_command(
                project, "SuppressBleed", payload, client_id="cli:host"
            )
        )
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("apply-bleed-mute")
def edit_apply_bleed_mute_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
    align_retained_bleed: bool = typer.Option(
        True, "--align-retained-bleed/--no-align-retained-bleed"
    ),
    override_placement_lock: bool = typer.Option(False, "--override-placement-lock"),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview gate spans without rewriting stems",
    ),
) -> None:
    ws = ProjectWorkspace.open(project)
    params: dict[str, Any] = {
        "track_id": track,
        "speaker": speaker,
        "start_sec": start,
        "end_sec": end,
        "align_retained_bleed": align_retained_bleed,
        "override_placement_lock": override_placement_lock,
    }
    result: Mapping[str, Any]
    if dry_run:
        result = AnalysisService(ws).preview_bleed_mute(**params, progress=get_progress())
    else:
        result = run_audio_edit(
            ws,
            "apply_bleed_mute",
            params,
            lock_timeout=RENDER_LOCK_TIMEOUT_SEC,
            progress=get_progress(),
        )
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("mute-off-speaker")
def edit_mute_off_speaker_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="List the stretches without muting them",
    ),
) -> None:
    """Mute a track wherever another speaker talks and its own speaker does not."""
    ws = ProjectWorkspace.open(project)
    params: dict[str, Any] = {"track_id": track, "speaker": speaker}
    result: Mapping[str, Any]
    if dry_run:
        result = dict(
            AnalysisService(ws).preview_off_speaker_mute(**params, progress=get_progress())
        )
    else:
        result = run_audio_edit(
            ws,
            "mute_off_speaker",
            params,
            lock_timeout=RENDER_LOCK_TIMEOUT_SEC,
            progress=get_progress(),
        )
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("overlap-duplicates")
def edit_overlap_duplicates_cmd(
    project: Path = typer.Option(..., "--project"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(
        json.dumps(
            AnalysisService(ws)
            .overlap_duplicates(
                start_sec=start,
                end_sec=end,
                progress=get_progress(),
            )
            .model_dump(),
            indent=2,
        )
    )


@edit_app.command("align-retained-bleed")
def edit_align_retained_bleed_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    override_placement_lock: bool = typer.Option(False, "--override-placement-lock"),
) -> None:
    """Align supported complete phrases only where uncertain bleed remains."""
    ws = ProjectWorkspace.open(project)
    params: dict[str, Any] = {
        "track_id": track,
        "start_sec": start,
        "end_sec": end,
        "override_placement_lock": override_placement_lock,
    }
    result: Mapping[str, Any]
    if dry_run:
        result = AnalysisService(ws).preview_retained_bleed_alignment(**params).model_dump()
    else:
        result = run_audio_edit(
            ws, "align_retained_bleed", params, lock_timeout=RENDER_LOCK_TIMEOUT_SEC
        )
    typer.echo(json.dumps(result, indent=2))


@edit_app.command("bleed-alignment-choice")
def edit_bleed_alignment_choice_cmd(
    project: Path = typer.Option(..., "--project"),
    decision: str = typer.Option(..., "--decision"),
    mode: str = typer.Option(..., "--mode", help="auto, manual, or declined"),
    track: str | None = typer.Option(None, "--track"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
    override_placement_lock: bool = typer.Option(False, "--override-placement-lock"),
) -> None:
    """Save or reset a source-scoped timing choice, including a preview proposal."""
    if mode not in ("auto", "manual", "declined"):
        raise typer.BadParameter("mode must be auto, manual, or declined", param_hint="--mode")

    reply = document_sync.submit_host_document_command(
        project,
        "SetBleedAlignmentMode",
        {
            "decision_id": decision,
            "mode": mode,
            "track_id": track,
            "start_sec": start,
            "end_sec": end,
            "override_placement_lock": override_placement_lock,
        },
        client_id="cli:host",
    )
    typer.echo(json.dumps(document_sync.host_command_result(reply), indent=2))
