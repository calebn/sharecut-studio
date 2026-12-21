from __future__ import annotations

import logging
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.types import AudioContent, TextContent

from podcast_mcp.edits.edit_reasons import NL_RANGE_REASON
from podcast_mcp.mcp.actor_boundary import refuse_host_agent
from podcast_mcp.mcp.args import JsonObject, JsonObjectList
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    AnalysisService,
    EditService,
    ReviewTriageService,
    TimelineService,
    to_mcp_audio_content,
    with_audio_check,
)
from podcast_mcp.services.document_sync import (
    host_command_result,
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.util.coded_error import CodedValueError

log = logging.getLogger(__name__)


def propose_range_mute_tool(project_path: str, target: dict[str, Any], command_id: str) -> str:
    """Propose an exact range mute for host review, with replay-safe command identity.

    Pass a serialized ExactRangeTarget from bleed preview or the range editor.
    This never applies audio or approves the proposal. Reuse command_id only
    when retrying the same target. The host auditions and approves or rejects it.
    """
    return to_json(
        submit_host_document_command(
            project_path,
            "EditSelectedRange",
            {"targets": [target], "action": "mute"},
            command_id=command_id,
        )
    )


def propose_range_cut_tool(
    project_path: str,
    start: float,
    end: float,
    command_id: str,
    track_ids: list[str] | None = None,
    mode: Literal["gap", "ripple"] = "gap",
) -> str:
    """Propose an exact range cut for host review (Studio range Cut), replay-safe.

    ``start`` / ``end`` are timeline seconds; ``track_ids`` lists the lanes
    (default every dialogue lane). ``mode="gap"`` leaves a hole: later clips keep their
    places. ``mode="ripple"`` closes the span on every dialogue lane when the host
    approves it, as a Script cut does. This never applies audio: it creates a pending
    exact cut that the host auditions and approves (``podcast edit approve`` also can).
    Reuse command_id only when retrying the same range.
    """
    from podcast_mcp.util.tracks import dialogue_track_ids

    ws = ProjectWorkspace.open(project_path)
    lanes = track_ids if track_ids is not None else dialogue_track_ids(ws.project)
    target = EditService(ws).selected_range_target(start, end, lanes)
    reply = submit_host_document_command(
        project_path,
        "EditSelectedRange",
        {"targets": [target.model_dump(mode="json")], "action": "cut", "mode": mode},
        command_id=command_id,
    )
    return to_json(host_command_result(reply))


def build_edit_context(project_path: str, max_utterances: int = 200) -> str:
    """Build the JSON edit-planning context: utterances with word indexes for cut_* tools."""
    ws = ProjectWorkspace.open(project_path)
    return EditService(ws).build_context(max_utterances=max_utterances)


def search_transcript_tool(
    project_path: str,
    query: str,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Search the transcript for text, optionally scoped to a track or speaker."""
    ws = ProjectWorkspace.open(project_path)
    matches = EditService(ws).search(query, track_id=track_id, speaker=speaker)
    return to_json([m.__dict__ for m in matches])


def _stage_status(result: Any) -> dict[str, Any]:
    """The ``status`` (applied or pending_host_approval) and ``edit_ids`` of a staged cut."""
    return {"status": result["status"], "edit_ids": result["edit_ids"]}


def cut_time_range_tool(
    project_path: str,
    track_id: str,
    start: float,
    end: float,
    reason: str = NL_RANGE_REASON,
    use_inaudible_opt: bool | None = None,
) -> str:
    """Stage a cut of a time range on a track.

    The reply carries ``status`` (``pending_host_approval`` while any listed id waits, else
    ``applied``) and ``edit_ids``.
    It waits for the host unless the host lets assistants apply directly (agent review ``off``).
    """
    result = submit_host_command_result(
        project_path,
        "StageTimeRangeCut",
        {
            "track_id": track_id,
            "start": start,
            "end": end,
            "reason": reason,
            "use_inaudible_opt": use_inaudible_opt,
        },
    )
    return to_json({"track_id": track_id, "start": start, "end": end, **_stage_status(result)})


def cut_text_match_tool(
    project_path: str,
    query: str,
    track_id: str | None = None,
    speaker: str | None = None,
    match_all: bool = False,
    use_inaudible_opt: bool | None = None,
) -> str:
    """Stage a cut for the first text match, or every match with match_all=True.

    Replies ``{edits, status, edit_ids}``: ``edits`` are the cuts this call staged (every match
    with ``match_all``), each with ``applied``. ``status`` is ``pending_host_approval`` while any
    of them waits, and ``applied`` when the host lets assistants apply directly (agent review
    ``off``). A query with no match replies ``{edits: [], unchanged: true}``.
    """
    result = submit_host_command_result(
        project_path,
        "StageTextMatchCut",
        {
            "query": query,
            "track_id": track_id,
            "speaker": speaker,
            "match_all": match_all,
            "use_inaudible_opt": use_inaudible_opt,
        },
    )
    return to_json(result)


def cut_utterance_tool(
    project_path: str,
    utterance_index: int,
    use_inaudible_opt: bool | None = None,
) -> str:
    """Stage a cut of one utterance by its index.

    The reply carries ``status`` (``pending_host_approval`` while any listed id waits, else
    ``applied``) and ``edit_ids``.
    """
    result = submit_host_command_result(
        project_path,
        "StageUtteranceCut",
        {
            "utterance_index": utterance_index,
            "use_inaudible_opt": use_inaudible_opt,
        },
    )
    return to_json(
        {
            "operation": "cut_utterance",
            "utterance_index": utterance_index,
            "use_inaudible_opt": use_inaudible_opt,
            **_stage_status(result),
        }
    )


def cut_words_tool(
    project_path: str,
    track_id: str,
    start_word_index: int,
    end_word_index: int,
    use_inaudible_opt: bool | None = None,
    source_id: str | None = None,
) -> str:
    """Stage a cut of a word-index range.

    The reply carries ``status`` (``pending_host_approval`` while any listed id waits, else
    ``applied``) and ``edit_ids``.
    """
    result = submit_host_command_result(
        project_path,
        "StageWordsCut",
        {
            "track_id": track_id,
            "start_word_index": start_word_index,
            "end_word_index": end_word_index,
            "source_id": source_id,
            "use_inaudible_opt": use_inaudible_opt,
        },
    )
    return to_json(
        {
            "operation": "cut_words",
            "track_id": track_id,
            "source_id": source_id,
            "start_word_index": start_word_index,
            "end_word_index": end_word_index,
            "use_inaudible_opt": use_inaudible_opt,
            **_stage_status(result),
        }
    )


def apply_edit_plan_tool(
    project_path: str,
    edits: JsonObjectList,
    use_inaudible_opt: bool | None = None,
) -> str:
    """Stage cuts from an edit-plan list, freshly assessed.

    An agent's entries wait for the host, unless the host lets assistants apply directly: then an
    entry applies in the same step unless it asks for review. The reply says which in ``status``.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "ApplyEditPlan",
            {
                "edits": edits,
                "use_inaudible_opt": use_inaudible_opt,
            },
        )
    )


def preview_inaudible_cut_tool(
    project_path: str,
    start: float,
    end: float,
    track_id: str | None = None,
    speaker: str | None = None,
    timeline: bool = False,
) -> str:
    """Dry-run local inaudible-cut snap (~±80ms) for a proposed range.

    Not a multi-second narrative handoff planner. For leave-a-beat / clean-up-the-
    transition / punchline-to-pivot bounds use ``suggest_handoff_cut_tool``.
    """
    ws = ProjectWorkspace.open(project_path)
    out = AnalysisService(ws).preview_inaudible_cut(
        track_id=track_id,
        speaker=speaker,
        start=start,
        end=end,
        timeline=timeline,
    )
    return to_json(out)


def suggest_handoff_cut_tool(
    project_path: str,
    keep_left_end: float,
    keep_right_start: float,
    track_id: str | None = None,
    speaker: str | None = None,
    min_island_sec: float = 0.12,
    hop_ms: int = 20,
    retain_sec: float = 1.0,
) -> str:
    """Propose retain-then-snap ripple bounds for a narrative handoff.

    Omit track_id and speaker to require quiet across every dialogue lane,
    including muted lanes. Either selector limits analysis to one lane.

    Use when cleaning up a transition, leaving a beat, or punchline-to-pivot —
    not word timestamps and not ``preview_inaudible_cut_tool`` (local snap +
    ~0.4s absorb). Times are **timeline** seconds. Keeps about ``retain_sec``
    of existing air on each keep, snaps onto RMS silence islands (not
    transcript gaps), and returns ``use_inaudible_opt: false`` — lock those
    bounds on ``ripple_delete_tool``.
    """
    ws = ProjectWorkspace.open(project_path)
    out = AnalysisService(ws).suggest_handoff_cut(
        track_id=track_id,
        speaker=speaker,
        keep_left_end=keep_left_end,
        keep_right_start=keep_right_start,
        min_island_sec=min_island_sec,
        hop_ms=hop_ms,
        retain_sec=retain_sec,
    )
    return to_json(out)


def join_quality_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    join_sec: float | None = None,
    cut_start: float | None = None,
    cut_end: float | None = None,
    timebase: str = "timeline",
) -> str:
    """Score an existing or proposed cut join for audibility artifacts (clicks, glitches)."""
    ws = ProjectWorkspace.open(project_path)
    out = TimelineService(ws).join_quality(
        track_id=track_id,
        speaker=speaker,
        join_sec=join_sec,
        cut_start=cut_start,
        cut_end=cut_end,
        timebase=timebase,
    )
    return to_json(out.model_dump())


def join_qa_sweep_tool(
    project_path: str,
    track_id: str | None = None,
) -> str:
    """Score all joins on a track (or the whole project) for QA review."""
    ws = ProjectWorkspace.open(project_path)
    out = TimelineService(ws).join_qa_sweep(track_id=track_id)
    return to_json(out.model_dump())


def join_label_tool(
    project_path: str,
    join_sec: float,
    verdict: str,
    track_id: str | None = None,
    speaker: str | None = None,
    timebase: str = "source",
    note: str = "",
    play: bool = False,
    cut_start: float | None = None,
    cut_end: float | None = None,
) -> str:
    """Host only (an agent call is refused): record a pass/fail join label for the ranker."""
    refuse_host_agent("join_label_tool")
    ws = ProjectWorkspace.open(project_path)
    out = TimelineService(ws).join_label(
        track_id=track_id,
        speaker=speaker,
        join_sec=join_sec,
        verdict=verdict,
        timebase=timebase,
        note=note,
        play=play,
        cut_start=cut_start,
        cut_end=cut_end,
    )
    return to_json(out.model_dump())


def list_edit_decisions_tool(
    project_path: str,
    applied: bool | None = None,
    review_required: bool | None = None,
    reason_prefix: str | None = None,
) -> str:
    """List pending decisions with Review fields; archived edits are in list_applied_edits_tool."""
    ws = ProjectWorkspace.open(project_path)
    rows = EditService(ws).list_decision_rows(
        applied=applied,
        review_required=review_required,
        reason_prefix=reason_prefix,
    )
    return to_json(rows)


def reject_edits_tool(project_path: str, ids: list[str]) -> str:
    """Reject pending edits by id, your own proposals only, discarding them without applying."""
    result = submit_host_command_result(project_path, "RejectEdits", {"ids": ids})
    return to_json({"operation": "reject_edits", "rejected_count": result["count"], "ids": ids})


def update_pending_edit_tool(
    project_path: str,
    edit_id: str,
    start: float,
    end: float,
    expected: JsonObject,
    snap: bool = True,
    override_audio_checks: bool = False,
) -> str:
    """Adjust the start/end bounds of a pending edit before approval.

    ``expected`` is required: the edit as you last read it (``track_id``, ``type``, ``timebase``,
    ``start``, ``end`` from ``list_edit_decisions_tool``). If the saved edit differs, nothing
    changes (``pending_edit_changed``). By default an agent's call is held for the host, and the
    baseline is checked when the host approves (a changed edit then stays in the Review Queue with
    ``pending_edit_changed`` for the host to reject). At agent review ``off`` it is checked at once.

    ``override_audio_checks=true`` keeps the exact bounds given (no snapping or holds from the
    automatic cut-position checks) and records the override.
    """
    result = submit_host_command_result(
        project_path,
        "UpdatePendingEdit",
        {
            "id": edit_id,
            "start": start,
            "end": end,
            "expected": expected,
            "snap": snap,
            "override_audio_checks": override_audio_checks,
        },
        client_id="mcp:host",
    )
    return to_json({"operation": "update_pending_edit", "edit": result["edit"]})


def revert_applied_edit_tool(
    project_path: str, record_ids: list[str], dry_run: bool = False
) -> str:
    """Restore applied edits as one History step; ``dry_run`` plans without writing.

    Returns a RestoreResult. Records with ``restore.state`` history_only need the host to undo them.
    An agent's restore waits for the host unless the host lets assistants apply directly, and
    then covers only edits that agent applied.
    """
    return to_json(
        submit_host_command_result(
            project_path, "RestoreAppliedEdit", {"ids": record_ids, "dry_run": dry_run}
        )
    )


def edit_impact_report_tool(project_path: str, markdown: bool = False) -> str:
    """Report pending-review and applied edits, with net seconds shortened in total and by track."""
    ws = ProjectWorkspace.open(project_path)
    report = EditService(ws).impact_report(markdown=markdown)
    return report if isinstance(report, str) else to_json(report)


def _audit(project_path: str, ids: list[str]) -> tuple[dict[str, str], bool]:
    try:
        return EditService(ProjectWorkspace.open(project_path)).check_proposed(ids)
    except Exception:  # advisory: the proposal is committed, the check must not fail the call
        log.debug("Advisory edit audit failed", exc_info=True)
        return {}, False


def propose_edits(
    project_path: str, edit_mode: str | None = None, intensity: str | None = None
) -> str:
    """Propose filler/pause tighten edits; an agent's run waits for the host by default.

    Returns a JSON object ``{operation, edits, skip_counts, summary}`` (not a
    bare array — breaking vs older list-of-decisions clients). ``operation`` is
    ``propose_edits``. Each edit also carries ``label`` (plain words, e.g. "Laugh"),
    ``kind`` (``filler`` / ``pause`` / ``repeat`` / ``false-start`` / ``sound`` / ``other``),
    ``sound_kind`` (the raw kind, e.g. ``laugh``; null for ``other``)
    and ``suggested_action`` (``cut`` / ``shorten`` / ``lower`` / ``leave``) from
    one table (``edits/cut_policy.py``) and ``audio_check`` (``clean``, or ``held`` with the reason
    Approve all would give, found on a scratch copy; absent when the audio could not be read).
    ``skip_counts`` maps ``discourse:{token}`` to kept uses
    and ``backchannel:{phrase}`` to kept acknowledgments (``uh huh``).
    ``word_probe:unavailable`` is a missing Whisper model; ``word_probe:failed``
    is a span whose decode raised; ``word_probe:language_unsupported`` is a track
    an English-only model refused, counted once per track. The ``summary`` names all three.
    ``edit_mode`` is ``ripple`` (default, from ``tighten.edit_mode``) or ``mute``.
    Mute proposes ``EditDecisionType.MUTE`` filler hits and skips pause
    candidates (muting a pause is a no-op). A ``pause:`` trim is shrunk to the air inside
    the pause, labelled ``:air_edges`` when an edge moved more than 10 ms off the span pacing proposed, and
    proposed only when it removes at least a tenth of its pause (``imperceptible`` skips
    the rest). It is reviewed or applied by the checks a filler gets. ``intensity`` is ``light`` /
    ``medium`` / ``aggressive`` (default from ``tighten.intensity``, else medium):
    a deterministic preset over existing tighten keys (light = clustered um/uh
    only and >=0.5 s pause air; medium also proposes a lone um/uh; aggressive =
    isolated and borderline discourse markers, 0.3 s solo pauses). Unknown
    values raise. Suggest a tier from the episode (interview -> light, solo
    monologue -> aggressive); the pipeline itself never chooses. Pipeline
    auto-tighten stays off; the host reviews and approves in Studio before apply_edits.
    Not NL cut-by-text (cut_* tools) or narrative focus (focus tools).
    """
    result = submit_host_command_result(
        project_path, "ProposeTighten", {"edit_mode": edit_mode, "intensity": intensity}
    )
    held, checked = _audit(project_path, [e["id"] for e in result["edits"]])
    return to_json(with_audio_check(dict(result), held, checked))


def apply_edits(project_path: str) -> str:
    """Apply non-review REMOVE/MUTE decisions whose reason starts filler: or pause:.

    An agent call is held for host approval by default (it applies when the host set agent review off).
    """
    r = submit_host_command_result(project_path, "ApplyAutoEdits", {})
    return to_json({"operation": r["operation"], "applied_count": r["applied_count"]})


def triage_review_queue_tool(
    project_path: str,
    limit: int = 50,
    buckets: list[str] | None = None,
    include_audio: bool = False,
    boost_db: float = 0.0,
    audio_item_ids: list[str] | None = None,
    max_audio_clips: int = 3,
) -> str | list[TextContent | AudioContent]:
    """Return a single-call ranked review triage bundle across edits, deferred words, and low-confidence ASR.

    Aggregates pending reviewable edits (possible_word, unsure_word holds, filler:acoustic,
    repetitions, restarts, review_required), precorrect deferred_queue items, and low-confidence
    or suspect transcript words. Each item includes surrounding cross-track captions (audible
    and suppressed bleed text), LevelProfile floor margin, multi-track RMS, Whisper segment
    uncertainty, speaker attribution, cached prosody, and optional join QA, ranked
    ``human_recommended`` -> ``agent_triage`` -> ``auto_clearable``. Set ``include_audio=true``
    (not for guests) to attach up to ``max_audio_clips`` (<= 5) bounded 16 kHz mono WAV MCP
    ``AudioContent`` clips (<= 6.0 s each, optional peak-safe ``boost_db`` in ``[-24, +24]`` dB).
    """
    ws = ProjectWorkspace.open(project_path)
    bundle, clips = ReviewTriageService(ws).triage(
        limit=limit,
        buckets=buckets,
        include_audio=include_audio,
        boost_db=boost_db,
        audio_item_ids=audio_item_ids,
        max_audio_clips=max_audio_clips,
    )
    if not include_audio:
        return to_json(bundle)
    return [
        TextContent(type="text", text=to_json(bundle)),
        *(to_mcp_audio_content(clip) for clip in clips),
    ]


def resolve_triage_item_tool(
    project_path: str,
    item_id: str,
    action: str,
    rationale: str,
    replacement_text: str | None = None,
    source: str = "agent",
    expected_text: str | None = None,
) -> str:
    """Host only (an agent call is refused): record a pre-resolution for a review triage item.

    For pending edit items (``edit:<id>``): ``clear_unsure`` / ``corroborate`` stamps
    ``triage_rationale`` and ``triage_source`` while keeping ``review_required`` unchanged
    (clearing the bulk ``unsure_word`` hold so the host's bulk approve can
    apply it, while never bypassing ``speech_crosses_cut`` safety gates); ``dismiss`` /
    ``reject`` removes a false-positive pending edit with rationale in History.
    For transcript word items (``word:<track_id>[:<source_id>]:<word_index>``): ``keep_word``,
    ``suppress_word``, or ``correct_word`` (with ``replacement_text``). Pass the listing's
    ``item_ref`` (``item_id#fingerprint``) as ``item_id``, or ``expected_text`` with a bare id:
    a word that moved, was retimed or reworded refuses with ``triage_item_stale``; re-run
    ``triage_review_queue_tool``. A bare ``item_id`` alone is applied by index, unchecked.
    ``keep_word`` and ``correct_word`` record the confirmer in the word's ``text_source``
    (``person`` for ``source=human``, ``agent`` otherwise; a person's mark is never
    downgraded), which keeps the word-list pass from rewriting it; every word action marks
    the track as hand-edited for Re-transcribe.
    """
    refuse_host_agent("resolve_triage_item_tool")
    if source not in ("agent", "human"):
        raise CodedValueError(f"Unsupported triage source {source!r}", code="invalid_arguments")
    ws = ProjectWorkspace.open(project_path)
    result = ReviewTriageService(ws).resolve_item(
        item_id,
        action,
        rationale,
        replacement_text=replacement_text,
        expected_text=expected_text,
        source="human" if source == "human" else "agent",
    )
    return to_json(result)


def register(mcp: MCPServer) -> None:
    """Register edit tools on the MCP server."""
    for fn in (
        build_edit_context,
        search_transcript_tool,
        propose_range_mute_tool,
        propose_range_cut_tool,
        cut_time_range_tool,
        cut_text_match_tool,
        cut_utterance_tool,
        cut_words_tool,
        apply_edit_plan_tool,
        preview_inaudible_cut_tool,
        suggest_handoff_cut_tool,
        join_quality_tool,
        join_qa_sweep_tool,
        join_label_tool,
        list_edit_decisions_tool,
        reject_edits_tool,
        update_pending_edit_tool,
        revert_applied_edit_tool,
        edit_impact_report_tool,
        propose_edits,
        apply_edits,
        triage_review_queue_tool,
        resolve_triage_item_tool,
    ):
        mcp.tool()(fn)
