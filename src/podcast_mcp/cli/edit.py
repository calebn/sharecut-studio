"""Transcript-driven cuts, holds, and subcommand registration for ``podcast edit``."""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import typer

import podcast_mcp.services.document_sync as document_sync
from podcast_mcp.cli.cut_speech import (
    cli_override,
    override_audio_checks_option,
    require_cut_applied,
)
from podcast_mcp.cli.edit_audio import register_audio_commands
from podcast_mcp.cli.edit_markers import register_marker_commands
from podcast_mcp.cli.edit_submit import cli_submit
from podcast_mcp.cli.edit_timeline import register_timeline_commands
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    NL_RANGE_REASON,
    POOL_WAIT_SEC,
    STALE_REASON,
    UNSURE_WORD_REASON,
    AnalysisService,
    AskedEdits,
    CutSpeechConfirmation,
    EditService,
    HeldEdit,
    TimelineService,
    await_room_tone_pools,
    cut_label,
    normalize_tighten_intensity,
    with_audio_check,
)
from podcast_mcp.util.chapter_title import dropped_chapters_sentence

log = logging.getLogger(__name__)
edit_app = typer.Typer(help="Transcript-driven cuts for natural language editing.")
register_marker_commands(edit_app)
register_timeline_commands(edit_app)
register_audio_commands(edit_app)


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
    from podcast_mcp.services.document import BleedRestoreTarget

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


def _audit_proposed(project: Path, ids: list[str]) -> tuple[dict[str, str | None], bool]:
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
    result = cli_submit(project, "ProposeTighten", {"edit_mode": edit_mode, "intensity": intensity})
    held, checked = _audit_proposed(project, [e["id"] for e in result["edits"]])
    payload = with_audio_check(result, held, checked)
    if as_json:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    typer.echo(payload["summary"])


def apply_edits_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    result = cli_submit(project, "ApplyAutoEdits", {})
    typer.echo(f"Applied {result['applied_count']} auto edit decisions.")


def edit_context_cmd(
    project: Path = typer.Option(..., "--project"),
    max_utterances: int = typer.Option(200, "--max-utterances", min=0, help="Turns to print."),
    offset: int = typer.Option(
        0, "--offset", min=0, help="First turn: transcript_page.next_offset of the part before."
    ),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(EditService(ws).build_context(max_utterances=max_utterances, offset=offset))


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


def _cut_reply(result: Mapping[str, Any], what: str) -> str:
    """What a cut command did: most only suggest the cut, for the host to approve."""
    if result.get("status") == "applied":
        return f"Cut {what}"
    ids = ",".join(result.get("edit_ids", ()))
    return f"Suggested cutting {what}. Approve with: podcast edit approve --ids {ids}"


_RECORDING_SECONDS = (
    "Seconds in the track's own recording, not in the episode. "
    "For episode times use propose-range-cut or ripple-delete."
)


@edit_app.command("cut-range")
def edit_cut_range_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
    start: float = typer.Option(..., "--start", help=_RECORDING_SECONDS),
    end: float = typer.Option(..., "--end", help=_RECORDING_SECONDS),
    reason: str = typer.Option(NL_RANGE_REASON, "--reason"),
    review: bool = typer.Option(True, "--review/--no-review"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
) -> None:
    """Suggest cutting a stretch of one track's recording."""
    result = cli_submit(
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
    typer.echo(_cut_reply(result, f"{start}-{end}s of the {track} recording"))


@edit_app.command("cut-text")
def edit_cut_text_cmd(
    project: Path = typer.Option(..., "--project"),
    query: str = typer.Option(..., "--query"),
    track: str | None = typer.Option(None, "--track"),
    all_matches: bool = typer.Option(False, "--all"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
) -> None:
    result = cli_submit(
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
    count = len(result["edits"])
    typer.echo(_cut_reply(result, f"{count} match(es)") if count else "Nothing to cut")


@edit_app.command("cut-utterance")
def edit_cut_utterance_cmd(
    project: Path = typer.Option(..., "--project"),
    index: int = typer.Option(..., "--index"),
    inaudible_opt: bool = typer.Option(True, "--inaudible-opt/--no-inaudible-opt"),
) -> None:
    result = cli_submit(
        project,
        "StageUtteranceCut",
        {"utterance_index": index, "review_required": True, "use_inaudible_opt": inaudible_opt},
    )
    typer.echo(_cut_reply(result, f"utterance {index}"))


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
        result = cli_submit(
            project,
            "ApproveEdits",
            {
                "ids": edit_ids,
                "hold_blocked": True,
                "override_audio_checks": override,
                "skip_unsure": bulk,
            },
            intent="apply",
        )
    if "count" not in result:
        require_cut_applied(lambda: result)
    n = int(result["count"])
    held_all = [
        HeldEdit(h["id"], h["label"], h["reason"], h.get("code")) for h in result.get("held", [])
    ]
    running = [h for h in held_all if h.code == "running"]
    held_all = [h for h in held_all if h.code != "running"]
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
    unknown = [] if all_pending else list(result.get("unknown_ids", []))
    summary = f"Approved {n} edit(s)."
    dropped = result.get("dropped_chapter_titles")
    if dropped:
        summary += " " + dropped_chapters_sentence(dropped)
    if n or not unknown:
        typer.echo(summary)
    for item in running:
        typer.echo(f"Started {item.edit_id}: {item.label}. It is running in ShareCut Studio.")
    _echo_held(held_all, asked)
    if unsure:
        typer.echo(
            "Edits over an unsure word stay pending. Check the words (`podcast transcript review`), "
            "then approve one by name: --ids <id>.",
            err=True,
        )
    if asked or any(
        item.reason not in (STALE_REASON, UNSURE_WORD_REASON)
        and item.code not in ("approval_needs_studio", "job_slot_busy")
        for item in held
    ):
        typer.echo(
            "Held edits stay pending. Repeat with --ids <id,...> --override-audio-checks "
            "to apply them as they are.",
            err=True,
        )
    _refuse_unknown_ids(unknown)
    if n == 0 and not (held_all or asked or running):
        typer.echo("Warning: no edits were approved — check the edit ids.", err=True)
    if n == 0 and (held_all or asked) and not all_pending:
        raise typer.Exit(1)


def _refuse_unknown_ids(unknown: list[str]) -> None:
    """Exit 1 for ids that name no edit, after the others are done and told."""
    if unknown:
        typer.echo(
            f"Error: no pending edit has the id {', '.join(unknown)}. "
            "List them with `podcast edit list --pending`.",
            err=True,
        )
        raise typer.Exit(1)


_HELD_LINES_SHOWN = 8


def _echo_held(held: list[HeldEdit], asked: list[AskedEdits]) -> None:
    """A few held edits are listed one by one; many are summed up by reason."""
    total = len(held) + sum(len(group.edit_ids) for group in asked)
    if total <= _HELD_LINES_SHOWN:
        for item in held:
            reason = item.reason.removesuffix(".")
            typer.echo(f"Held {item.edit_id}: {item.label} ({reason}).", err=True)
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
    """List the pending proposals approval would hold, and why. Changes nothing.

    With held agent commands, also lists what approving would drop, and what was not checked.
    """
    ws = ProjectWorkspace.open(project)
    id_list = [x.strip() for x in ids.split(",") if x.strip()] if ids else None
    unchecked: list[HeldEdit] = []
    held, asked = EditService(ws).held_by_checks(
        id_list,
        unchecked_out=unchecked,
        skip_unsure=id_list is None or len(set(id_list)) > 1,
    )
    rows = [{"id": h.edit_id, "label": h.label, "reason": h.reason, "status": "held"} for h in held]
    rows += [
        {
            "id": i,
            "label": "cuts other speech",
            "reason": group.confirmation.message,
            "status": "held",
        }
        for group in asked
        for i in group.edit_ids
    ]
    skipped = [
        {"id": h.edit_id, "label": h.label, "reason": h.reason, "status": h.code} for h in unchecked
    ]
    if as_json:
        typer.echo(json.dumps(rows + skipped, indent=2))
        return
    for row in rows:
        typer.echo(f"{row['id']}: {row['label']} ({row['reason']})")
    unsure = any(h.reason == UNSURE_WORD_REASON for h in held)
    overridable = len(asked) > 0 or any(
        h.reason not in (STALE_REASON, UNSURE_WORD_REASON)
        and h.code != "transcript_refine_required"
        for h in held
    )
    if overridable:
        typer.echo(
            f"{len(rows)} held. Apply them as they are with: "
            "edit approve --ids <id,...> --override-audio-checks"
        )
    elif rows:
        typer.echo(f"{len(rows)} held.")
    if unsure:
        typer.echo(
            "Edits over an unsure word stay pending. Check the words (`podcast transcript review`), "
            "then approve one by name: --ids <id>."
        )
    for row in skipped:
        verb = "Dropped" if row["status"] == document_sync.DROPPED else "Not checked"
        typer.echo(f"{verb} {row['id']}: {row['label']} ({row['reason']})")
    if any(
        row["status"] != document_sync.DROPPED and row["reason"] != document_sync.STOPPED_REASON
        for row in skipped
    ):
        typer.echo(
            "Approving still runs what was not checked, and one that cannot apply stays pending."
        )
    elif not rows and not skipped:
        typer.echo("Nothing is held: approve --all would apply every pending proposal.")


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
        result = cli_submit(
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
    result = cli_submit(
        project,
        "RejectEdits",
        {"ids": [x.strip() for x in ids.split(",") if x.strip()]},
        intent="apply",
    )
    unknown = list(result.get("unknown_ids", []))
    if result["count"] or not unknown:
        typer.echo(f"Removed {result['count']} edit(s).")
    _refuse_unknown_ids(unknown)


@edit_app.command("list")
def edit_list_cmd(
    project: Path = typer.Option(..., "--project"),
    pending: bool = typer.Option(False, "--pending"),
) -> None:
    ws = ProjectWorkspace.open(project)
    rows = EditService(ws).list_decision_rows(review_required=True if pending else None)
    typer.echo(json.dumps(rows, indent=2))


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
