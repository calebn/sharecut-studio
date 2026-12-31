from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.args import JsonObject, JsonObjectList
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.mcp.tools._chapter_tools import add_chapter_tool, update_chapter_tool
from podcast_mcp.mcp.tools._clip_edit_tools import copy_segment_tool as copy_segment_tool
from podcast_mcp.mcp.tools._clip_edit_tools import delete_clips_tool as delete_clips_tool
from podcast_mcp.mcp.tools._clip_edit_tools import duplicate_segment_tool as duplicate_segment_tool
from podcast_mcp.mcp.tools._clip_edit_tools import insert_gap_tool as insert_gap_tool
from podcast_mcp.mcp.tools._clip_edit_tools import (
    list_applied_edits_tool as list_applied_edits_tool,
)
from podcast_mcp.mcp.tools._clip_edit_tools import list_clips_tool as list_clips_tool
from podcast_mcp.mcp.tools._clip_edit_tools import move_by_text_tool as move_by_text_tool
from podcast_mcp.mcp.tools._clip_edit_tools import move_clips_tool as move_clips_tool
from podcast_mcp.mcp.tools._clip_edit_tools import move_segment_tool as move_segment_tool
from podcast_mcp.mcp.tools._clip_edit_tools import paste_segment_tool as paste_segment_tool
from podcast_mcp.mcp.tools._clip_edit_tools import render_status_tool as render_status_tool
from podcast_mcp.mcp.tools._clip_edit_tools import roll_clip_join_tool as roll_clip_join_tool
from podcast_mcp.mcp.tools._clip_edit_tools import trim_clip_edge_tool as trim_clip_edge_tool
from podcast_mcp.mcp.tools._clip_fade_gain_tools import FadeCurveName as FadeCurveName
from podcast_mcp.mcp.tools._clip_fade_gain_tools import crossfade_joins_tool as crossfade_joins_tool
from podcast_mcp.mcp.tools._clip_fade_gain_tools import fade_joins_tool as fade_joins_tool
from podcast_mcp.mcp.tools._clip_fade_gain_tools import set_clip_fade_tool as set_clip_fade_tool
from podcast_mcp.mcp.tools._clip_fade_gain_tools import set_clip_gain_tool as set_clip_gain_tool
from podcast_mcp.mcp.tools._clip_fade_gain_tools import set_clips_fade_tool as set_clips_fade_tool
from podcast_mcp.mcp.tools._clip_fade_gain_tools import set_clips_gain_tool as set_clips_gain_tool
from podcast_mcp.mcp.tools._clip_fade_gain_tools import (
    set_join_fade_limit_tool as set_join_fade_limit_tool,
)
from podcast_mcp.mcp.tools._clip_fade_gain_tools import set_join_mode_tool as set_join_mode_tool
from podcast_mcp.mcp.tools._room_tone_tools import (
    clear_extracted_room_tone_bed_tool,
    extract_room_tone_bed_tool,
    keep_room_tone_bed_tool,
    replace_room_tone_bed_tool,
)
from podcast_mcp.models import EditMode
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    AnalysisService,
    EditService,
    TimelineService,
)
from podcast_mcp.services.document_sync import (
    DEFAULT_SHORTEN_GAP_SEC,
    DEFAULT_STRIP_MIN_DURATION_SEC,
    DEFAULT_STRIP_OVER_VOICE_FLOOR_DB,
    host_command_result,
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import resolve_track


def inspect_clip_bleed_tool(project_path: str, clip_id: str, track_id: str) -> str:
    """Inspect automatic attenuation on one occurrence and return guarded Restore targets."""
    inspection = TimelineService(ProjectWorkspace.open(project_path)).inspect_clip_bleed(
        clip_id, track_id=track_id
    )
    return inspection.model_dump_json()


def restore_clip_bleed_tool(
    project_path: str, target: JsonObject, command_id: str | None = None
) -> str:
    """Save one inspected Restore choice. Reuse command_id when retrying the same submission.

    Does not render audio or restore other occurrences. Changed targets must be inspected again.
    """
    reply = submit_host_document_command(
        project_path,
        "RestoreClipBleed",
        {"target": target},
        client_id="mcp:host",
        command_id=command_id,
    )
    return to_json(host_command_result(reply))


def strip_silence_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    over_voice_floor_db: float = DEFAULT_STRIP_OVER_VOICE_FLOOR_DB,
    min_duration_sec: float = DEFAULT_STRIP_MIN_DURATION_SEC,
) -> str:
    """Take the silences out of one track and close it up; the other tracks do not move.

    It works on the clips as they stand: earlier cuts stay cut, and clips keep their gain,
    clock correction and own fades. ``min_duration_sec`` counts what still plays of a silence.

    Silence is audio under the track's own audibility floor (its voice floor) plus
    ``over_voice_floor_db``. A track whose voice does not stand out of its room has no
    silence to strip, whatever ``over_voice_floor_db`` is.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "StripSilence",
            {
                "track_id": track_id,
                "speaker": speaker,
                "over_voice_floor_db": over_voice_floor_db,
                "min_duration_sec": min_duration_sec,
            },
        )
    )


def ripple_delete_tool(
    project_path: str,
    start: float,
    end: float,
    use_inaudible_opt: bool | None = None,
    track_ids: list[str] | None = None,
    override_audio_checks: bool = False,
) -> str:
    """Ripple-delete a timeline range across every dialogue track.

    Default inaudible opt absorbs trailing quiet air to ~0.4s before the next
    word. For punchline-to-pivot / leave-a-beat handoffs, call
    ``suggest_handoff_cut_tool`` first and pass ``use_inaudible_opt=false`` so
    local snap does not pull mid-silence bounds onto speech. ``track_ids``
    names the tracks whose speech you mean to cut; speech on any
    other track in the range needs confirmation. Omitted, the cut names no track,
    so speech on every track needs confirmation (a whole-session time cut).
    The automatic audio-quality and cut-position checks run first: a cut that lands
    mid-word, makes an audible join or cuts another track's speech stays unchanged and
    comes back with the finding. When the user wants that exact cut anyway (or names the
    position themselves), repeat with ``override_audio_checks=true``; it keeps the bounds as
    given and records who overrode in History and the edit log.
    """
    if not end > start:
        raise CodedValueError(
            "timeline_end must be after timeline_start. Pick a timeline_end later than timeline_start.",
            code="range_end_before_start",
        )
    result = submit_host_command_result(
        project_path,
        "CutRange",
        {
            "start": start,
            "end": end,
            "mode": EditMode.RIPPLE.value,
            "track_ids": track_ids or [],
            "use_inaudible_opt": False if override_audio_checks else use_inaudible_opt,
            "override_audio_checks": override_audio_checks,
        },
        client_id="mcp:host",
    )
    return to_json(result)


def ripple_delete_text_tool(
    project_path: str,
    query: str,
    use_inaudible_opt: bool | None = None,
    override_audio_checks: bool = False,
) -> str:
    """Ripple-delete the words of a phrase, at the first place where the show says it.

    Only those words of their speaker are the cut, not the rest of the turn; other tracks'
    speech in the span needs confirmation.
    The automatic audio checks hold a harsh or other-speaker cut and name the finding;
    ``override_audio_checks=true`` applies it anyway and records the override.
    """
    result = submit_host_command_result(
        project_path,
        "RippleDeleteText",
        {
            "query": query,
            "use_inaudible_opt": False if override_audio_checks else use_inaudible_opt,
            "override_audio_checks": override_audio_checks,
        },
        client_id="mcp:host",
    )
    return to_json(result)


def set_clip_join_tool(
    project_path: str,
    left_clip_id: str,
    right_clip_id: str,
    mode: str,
    length_ms: int | None = None,
) -> str:
    """Set the join between two neighbouring clips: mode plus fades (TOOL_TIMEBASE: na).

    ``mode`` is fade | crossfade | cut. Crossfade sets left fade-out and right fade-in to
    ``length_ms`` (default ``tighten.crossfade_ms``); cut zeroes both fades; fade sets both
    (or keeps them). Prefer this over ``set_join_mode_tool``, which changes the mode only
    and leaves a crossfade with no fades to blend.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "SetClipJoin",
            {
                "left_clip_id": left_clip_id,
                "right_clip_id": right_clip_id,
                "mode": mode,
                "length_ms": length_ms,
            },
        )
    )


def shorten_gaps_tool(
    project_path: str,
    max_gap_sec: float = DEFAULT_SHORTEN_GAP_SEC,
    use_inaudible_opt: bool | None = None,
    override_audio_checks: bool = False,
) -> str:
    """Shorten word gaps longer than max_gap_sec across the timeline.

    Each shortened pause ripples every dialogue track; another speaker talking in a
    pause needs confirmation. A ripple that cuts another track's speech stays unchanged
    until you repeat with ``override_audio_checks=true`` (recorded).
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "ShortenWordGaps",
            {
                "max_gap_sec": max_gap_sec,
                "use_inaudible_opt": use_inaudible_opt,
                "override_audio_checks": override_audio_checks,
            },
        )
    )


def split_clip_tool(
    project_path: str,
    at_time: float,
    track_id: str | None = None,
    speaker: str | None = None,
    track_ids: list[str] | None = None,
) -> str:
    """Split clip(s) at a timeline timecode.

    Pass ``track_ids`` for multi-track blade cuts.
    When omitted, uses ``track_id`` / ``speaker``, or all dialogue tracks.
    Submits ``SplitAtTime`` on the document plane (same path as ShareCut Studio blade).
    """
    from podcast_mcp.util.tracks import dialogue_track_ids

    ws = ProjectWorkspace.open(project_path)
    if track_ids is None:
        if track_id is not None or speaker is not None:
            track_ids = [EditService(ws)._resolve(track_id, speaker)]
        else:
            track_ids = dialogue_track_ids(ws.project)

    result = submit_host_document_command(
        project_path,
        "SplitAtTime",
        {"at_time": float(at_time), "track_ids": track_ids},
    )
    return to_json(host_command_result(result) or {"ok": result.get("ok"), "operation": "split"})


def fill_with_room_tone_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> str:
    """Fill a track's silences with its own room tone.

    With ``track_id`` or ``speaker`` and no range the whole track's gaps are filled.
    With ``start_sec`` and ``end_sec`` (timeline seconds, plus ``track_id``) only the
    clip-free time inside that range is filled; clips are never touched. A whole-track
    fill on fewer than two clips replies ``unchanged``.
    """
    if (start_sec is not None or end_sec is not None) and (
        track_id is None or start_sec is None or end_sec is None
    ):
        raise CodedValueError(
            "a range fill needs track_id, start_sec and end_sec", code="range_incomplete"
        )
    if track_id is None and speaker is None:
        raise CodedValueError("track_id or speaker is required", code="missing_argument")
    payload = {
        key: value
        for key, value in {
            "track_id": track_id,
            "speaker": speaker,
            "start_sec": start_sec,
            "end_sec": end_sec,
        }.items()
        if value is not None
    }
    return to_json(submit_host_command_result(project_path, "FillRoomTone", payload))


def remove_chapter_tool(project_path: str, title: str) -> str:
    """Remove a chapter marker by title."""
    ws = ProjectWorkspace.open(project_path)
    times = [c.time for c in ws.project.chapters if c.title == title]
    for time in times:
        submit_host_command_result(project_path, "DeleteChapter", {"time": time, "title": title})
    return to_json({"removed": bool(times), "title": title})


def list_chapters_tool(project_path: str) -> str:
    """List chapter markers in timeline order."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(TimelineService(ws).list_chapters())


def check_loudness_tool(project_path: str, audio_path: str | None = None) -> str:
    """Measure LUFS and report artifact and dialogue-balance staleness without refreshing.

    ``pass`` judges loudness; ``stale`` and ``stale_reason`` judge known project
    artifact age. ``balance`` reports per-dialogue-track measurement freshness for
    tracked project audio. An explicit unrelated file has ``stale=None``.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(AnalysisService(ws).check_loudness(audio_path).model_dump())


def add_effect_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    preset: str | None = None,
    effect: str | None = None,
    params: JsonObject | None = None,
) -> str:
    """Add an effect (or preset) to a track or speaker's effect chain.

    A preset's gate, noise reduction and compressor levels are set for the recording. One that
    would only harm it is refused (``effect_would_harm``); ``effect`` with ``params`` is not.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        submit_host_command_result(
            project_path,
            "AddEffect",
            {
                "track_id": resolve_track(ws.project, track_id=track_id, speaker=speaker),
                "preset": preset,
                "effect": effect,
                "params": params,
            },
        )
    )


def remove_effect_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    effect: str | None = None,
    effect_index: int | None = None,
) -> str:
    """Remove one effect from a track or speaker's chain, by index or by name.

    A name that several effects have is refused (``effect_ambiguous``) with their indexes, and
    so is an index where another effect is (``effect_changed``). With neither ``effect`` nor
    ``effect_index``, every effect on the track is removed. ``removed_effects`` says which went.
    """
    if effect == "":
        raise CodedValueError(
            "effect is empty. Give a name, or leave it out to remove every effect.",
            code="missing_argument",
        )
    ws = ProjectWorkspace.open(project_path)
    lane = resolve_track(ws.project, track_id=track_id, speaker=speaker)
    picked = None
    if effect_index is not None:
        picked = AnalysisService(ws).picked_effect(lane, effect_index, effect)
    elif effect is not None:
        picked = AnalysisService(ws).only_effect(lane, effect)
    return to_json(
        submit_host_command_result(
            project_path, "RemoveEffect", {"track_id": lane, **(picked or {"effect": effect})}
        )
    )


def change_effect_tool(
    project_path: str,
    effect_index: int,
    params: JsonObject | None = None,
    to_index: int | None = None,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Change one effect's settings where it is in the chain, or move it (TOOL_TIMEBASE: na).

    ``effect_index`` is its place in ``list_effects_tool``, from 0. ``params`` holds only the
    settings to change; null puts one back to its default. ``to_index`` is its new place.
    One of them is needed.
    """
    if not params and to_index is None:
        raise CodedValueError("params or to_index is required", code="missing_argument")
    ws = ProjectWorkspace.open(project_path)
    lane = resolve_track(ws.project, track_id=track_id, speaker=speaker)
    return to_json(
        submit_host_command_result(
            project_path,
            "ChangeEffect",
            {
                "track_id": lane,
                **AnalysisService(ws).picked_effect(lane, effect_index),
                "params": params,
                "to_index": to_index,
            },
        )
    )


def set_effect_bypass_tool(
    project_path: str,
    effect_index: int,
    bypass: bool,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Toggle bypass on one chain effect by index (TOOL_TIMEBASE: na)."""
    ws = ProjectWorkspace.open(project_path)
    lane = resolve_track(ws.project, track_id=track_id, speaker=speaker)
    return to_json(
        submit_host_command_result(
            project_path,
            "SetEffectBypass",
            {
                "track_id": lane,
                "bypass": bypass,
                **AnalysisService(ws).picked_effect(lane, effect_index),
            },
        )
    )


def list_effects_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """List the effect chain for a track or speaker."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        AnalysisService(ws).list_effects(track_id=track_id, speaker=speaker).model_dump()
    )


def analyze_cleanup_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Report cleanup findings per dialogue track: health, gate, low-audibility and bleed words,
    fades, and whether reconciliation is stale.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(AnalysisService(ws).analyze_cleanup(track_id=track_id, speaker=speaker))


def audio_diagnostics_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> str:
    """Run audio diagnostics (clipping, hum, level) on a time window."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        AnalysisService(ws).audio_diagnostics(
            track_id=track_id, speaker=speaker, start_sec=start_sec, end_sec=end_sec
        )
    )


def recommend_fades_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Recommend fades at joins to hide edit artifacts."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AnalysisService(ws).recommend_fades(track_id=track_id, speaker=speaker))


def apply_fade_recommendations_tool(
    project_path: str,
    recommendations: JsonObjectList,
) -> str:
    """Apply a list of fade recommendations (from ``recommend_fades_tool``) to the project."""
    return to_json(
        submit_host_command_result(
            project_path, "ApplyFadeRecommendationList", {"recommendations": recommendations}
        )
    )


def register(mcp: MCPServer) -> None:
    """Register timeline tools on the MCP server."""
    for fn in (
        inspect_clip_bleed_tool,
        restore_clip_bleed_tool,
        strip_silence_tool,
        ripple_delete_tool,
        ripple_delete_text_tool,
        move_segment_tool,
        move_clips_tool,
        move_by_text_tool,
        insert_gap_tool,
        fade_joins_tool,
        crossfade_joins_tool,
        set_clip_fade_tool,
        set_clips_fade_tool,
        set_clip_gain_tool,
        set_clips_gain_tool,
        set_join_fade_limit_tool,
        set_join_mode_tool,
        set_clip_join_tool,
        trim_clip_edge_tool,
        roll_clip_join_tool,
        shorten_gaps_tool,
        split_clip_tool,
        delete_clips_tool,
        duplicate_segment_tool,
        copy_segment_tool,
        paste_segment_tool,
        list_clips_tool,
        list_applied_edits_tool,
        render_status_tool,
        fill_with_room_tone_tool,
        extract_room_tone_bed_tool,
        clear_extracted_room_tone_bed_tool,
        replace_room_tone_bed_tool,
        keep_room_tone_bed_tool,
        add_chapter_tool,
        update_chapter_tool,
        remove_chapter_tool,
        list_chapters_tool,
        check_loudness_tool,
        add_effect_tool,
        remove_effect_tool,
        change_effect_tool,
        set_effect_bypass_tool,
        list_effects_tool,
        analyze_cleanup_tool,
        audio_diagnostics_tool,
        recommend_fades_tool,
        apply_fade_recommendations_tool,
    ):
        mcp.tool()(fn)
