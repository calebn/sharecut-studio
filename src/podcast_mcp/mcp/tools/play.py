from __future__ import annotations

from typing import Any

from mcp.server import MCPServer
from mcp.types import AudioContent, TextContent

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    EditService,
    PlayRequest,
    PlayService,
    extract_bounded_audio_clip,
    to_mcp_audio_content,
)
from podcast_mcp.services.media import restore_freed


def play_audio_tool(
    project_path: str,
    source: str = "processed:host",
    start_sec: float = 0.0,
    end_sec: float = 10.0,
    query: str | None = None,
    match_index: int = 0,
    padding_sec: float = 1.0,
    dry_run: bool = True,
    raw: bool = False,
    rerender: bool = False,
    compare: bool = False,
    follow_transcript: bool = False,
) -> str:
    """Extract and optionally play audio (processed:<id>, track:<id>, premix, export)."""
    ws = ProjectWorkspace.open(project_path)
    restore_freed(ws)
    result = PlayService(ws).play(
        PlayRequest(
            source=source,
            start_sec=start_sec,
            end_sec=end_sec,
            query=query,
            match_index=match_index,
            padding_sec=padding_sec,
            raw=raw,
            rerender=rerender,
            compare=compare,
            follow_transcript=follow_transcript,
        ),
        dry_run=dry_run,
    )
    payload = {
        "wav": str(result.wav_path),
        "source": result.source_label,
        "tier": result.tier,
        "render_busy": result.render_busy,
        "start_sec": result.start_sec,
        "end_sec": result.end_sec,
        "player": result.player_cmd,
    }
    if result.compare_segments:
        payload["compare_segments"] = result.compare_segments
    return to_json(payload)


def play_transcript_query_tool(
    project_path: str,
    query: str,
    match_index: int = 0,
    padding_sec: float = 1.5,
    *,
    processed: bool = True,
    dry_run: bool = False,
    rerender: bool = False,
) -> str:
    """Search transcript for query and play that span (NL: play where they talk about X)."""
    ws = ProjectWorkspace.open(project_path)
    matches = EditService(ws).search(query)
    if not matches:
        return to_json(
            {
                "ok": False,
                "query": query,
                "error_code": "no_transcript_matches",
                "error": (
                    f"no transcript matches for {query!r}; "
                    "try broader keywords or call search_transcript_tool first"
                ),
            },
        )
    if match_index < 0 or match_index >= len(matches):
        return to_json(
            {
                "ok": False,
                "query": query,
                "error_code": "match_index_out_of_range",
                "error": (
                    f"match_index {match_index} out of range "
                    f"(valid: 0..{len(matches) - 1}); "
                    "call search_transcript_tool to inspect all matches"
                ),
                "match_index": match_index,
                "match_count": len(matches),
            },
        )
    m = matches[match_index]
    if m.timeline_start is None or m.timeline_end is None:
        if processed:
            return to_json(
                {
                    "ok": False,
                    "query": query,
                    "error_code": "match_removed_from_timeline",
                    "error": (
                        "match falls in removed timeline material; "
                        "pass processed=False to play the uncut source recording or call "
                        "search_transcript_tool for remaining matches"
                    ),
                    "match_index": match_index,
                    "match_count": len(matches),
                },
            )
        restore_freed(ws)
        result = PlayService(ws).play_source_span(
            m.track_id,
            m.source_id,
            max(0.0, m.start - padding_sec),
            max(m.start + 0.05, m.end) + padding_sec,
            dry_run=dry_run,
            rerender=rerender,
        )
    else:
        source = f"processed:{m.track_id}" if processed else f"track:{m.track_id}"
        restore_freed(ws)
        result = PlayService(ws).play(
            PlayRequest(
                source=source,
                start_sec=max(0.0, m.timeline_start - padding_sec),
                end_sec=m.timeline_end + padding_sec,
                raw=not processed,
                rerender=rerender,
            ),
            dry_run=dry_run,
        )
    return to_json(
        {
            "ok": True,
            "query": query,
            "match_index": match_index,
            "match_count": len(matches),
            "match": {
                "track_id": m.track_id,
                "start": m.start,
                "end": m.end,
                "timeline_start": m.timeline_start,
                "timeline_end": m.timeline_end,
                "text": m.text,
                "speaker": m.speaker,
            },
            "play": {
                "wav": str(result.wav_path),
                "source": result.source_label,
                "tier": result.tier,
                "render_busy": result.render_busy,
                "start_sec": result.start_sec,
                "end_sec": result.end_sec,
                "player": result.player_cmd,
            },
        },
    )


def play_compose_tool(
    project_path: str,
    track_ids: list[str],
    start_sec: float,
    end_sec: float,
    tier: str = "processed",
    dry_run: bool = True,
    rerender: bool = False,
) -> str:
    """Mix selected tracks for a timeline window and optionally play (no project mutation).

    ``tier`` is ``processed`` (edits+FX stems) or ``raw`` (source media). Times are
    timeline (session) seconds. Does not change mute/solo/FX on the project.
    """
    ws = ProjectWorkspace.open(project_path)
    restore_freed(ws)
    result = PlayService(ws).play_compose(
        track_ids,
        start_sec,
        end_sec,
        tier=tier,
        dry_run=dry_run,
        rerender=rerender,
    )
    return to_json(
        {
            "wav": str(result.wav_path),
            "source": result.source_label,
            "tier": result.tier,
            "start_sec": result.start_sec,
            "end_sec": result.end_sec,
            "track_ids": list(track_ids),
            "player": result.player_cmd,
        },
    )


def audition_context_tool(
    project_path: str,
    start_sec: float = 0.0,
    end_sec: float = 0.0,
    skew_warn_sec: float = 0.05,
    detail: str = "summary",
    fresh: bool = False,
    compare_edit_id: str | None = None,
    include_audio: bool = False,
    boost_db: float = 0.0,
    windows: list[dict[str, Any]] | None = None,
) -> str | list[TextContent | AudioContent]:
    """Caption each dialogue track in a timeline window + clip-skew / render freshness.

    ``detail``: ``summary`` (default) includes comments, active effects, edits, and
    windowed hum/clip hypotheses. ``full`` expands edit/comment payloads and
    adds ``tracks[].speech_activity`` (32 ms levels and detected speech from fresh stems).
    ``edits.pending[].cut_edges`` gives pending cut placements and nearby audio evidence.
    ``visual`` adds per-lane waveform/spectrogram PNGs, placed word boundaries, and a shared
    dialogue waveform. Returns ``audition_context.v2`` with explicit clocks and suggested listens.
    ``auxiliary_tracks`` lists music and sound-effect placements in the window.
    Pass ``windows`` (up to 20 items, each ``{"start_sec": ..., "end_sec": ...}`` or
    ``{"edit_id": "...", "pad_sec": 0.5}``) for a compact ``audition_context_batch.v1``
    report with top-level ``verdict`` (``clean`` / ``needs_attention`` / ``stale_blind``),
    ``actionable_issues``, and episode-level ``shared`` metadata (``render_status``,
    ``effects_by_track``, ``limits``, deduplicated ``prosody_hints``) emitted once.
    Set ``fresh`` for visual evidence rendered from the current timeline. Set
    ``compare_edit_id`` for the same evidence before and after hypothetically applying
    one pending remove or mute inside the requested window. Neither changes the project.
    Each dialogue track carries a ``prosody`` window (pitch, rate, energy, prominent
    words, phrase boundaries) read from the pipeline's cached profile
    (``analyze_prosody`` step); ``status`` is ``missing``/``stale`` with a hint
    when no fresh profile is cached yet, or ``unavailable`` (redacted ``error``)
    when the cache cannot be read. Top-level ``prosody_notes`` has up to
    8 one-line summaries. Set ``include_audio=true`` (not for guests, window ``<= 6.0 s``) to
    attach a bounded 16 kHz mono WAV MCP ``AudioContent`` clip (optionally gained by
    ``boost_db`` in ``[-24, +24]`` dB with peak-safe ceiling protection). Times are timeline
    (session) seconds. Does not play audio.
    """
    ws = ProjectWorkspace.open(project_path)
    if windows is not None:
        if fresh or compare_edit_id is not None or include_audio:
            from podcast_mcp.util.coded_error import CodedValueError

            raise CodedValueError(
                "Batch windows cannot be combined with fresh, compare_edit_id, or include_audio.",
                code="invalid_batch_options",
            )
        return to_json(
            PlayService(ws).audition_context_batch(
                windows=windows,
                skew_warn_sec=skew_warn_sec,
                detail=detail,
            ),
        )
    report = PlayService(ws).audition_context(
        start_sec,
        end_sec,
        skew_warn_sec=skew_warn_sec,
        detail=detail,
        fresh=fresh,
        compare_edit_id=compare_edit_id,
    )
    if not include_audio:
        return to_json(report)
    clip = extract_bounded_audio_clip(
        ws,
        start_sec,
        end_sec,
        timebase="timeline",
        boost_db=boost_db,
        clamp_duration=False,
    )
    payload = dict(report)
    payload["audio_clip"] = clip.summary()
    return [TextContent(type="text", text=to_json(payload)), to_mcp_audio_content(clip)]


def play_ab_tool(
    project_path: str,
    before_index: int,
    after_index: int,
    source: str = "premix",
    start_sec: float = 0.0,
    end_sec: float = 10.0,
    gap_sec: float = 0.4,
    rerender: bool = False,
    dry_run: bool = False,
) -> str:
    """Extract the same range at two history indices, then play A→gap→B once.

    Prefer this over history_restore_tool → play → undo → play for before/after probes.
    Leaves the history cursor on ``after_index``. Default gap is 0.4s.
    """
    ws = ProjectWorkspace.open(project_path)
    restore_freed(ws)
    result = PlayService(ws).play_history_ab(
        before_index,
        after_index,
        PlayRequest(
            source=source,
            start_sec=start_sec,
            end_sec=end_sec,
            rerender=rerender,
        ),
        gap_sec=gap_sec,
        dry_run=dry_run,
    )
    payload = {
        "wav": str(result.wav_path),
        "source": result.source_label,
        "tier": result.tier,
        "start_sec": result.start_sec,
        "end_sec": result.end_sec,
        "gap_sec": gap_sec,
        "before_index": before_index,
        "after_index": after_index,
        "player": result.player_cmd,
    }
    if result.compare_segments:
        payload["compare_segments"] = result.compare_segments
    return to_json(payload)


def play_ab_wavs_tool(
    project_path: str,
    wav_a: str,
    wav_b: str,
    gap_sec: float = 0.4,
    dry_run: bool = False,
) -> str:
    """Play two existing WAVs back-to-back with a short silence gap (one concat)."""
    ws = ProjectWorkspace.open(project_path)
    result = PlayService(ws).play_ab_wavs(
        wav_a,
        wav_b,
        gap_sec=gap_sec,
        dry_run=dry_run,
    )
    payload = {
        "wav": str(result.wav_path),
        "source": result.source_label,
        "tier": result.tier,
        "gap_sec": gap_sec,
        "player": result.player_cmd,
    }
    if result.compare_segments:
        payload["compare_segments"] = result.compare_segments
    return to_json(payload)


def play_pending_preview_tool(
    project_path: str,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = 0.5,
    gap_sec: float = 0.4,
    dry_run: bool = False,
    rerender: bool = False,
) -> str:
    """Hear Current vs Suggested vs A/B full mix for a pending remove or mute.

    Suggested renders the window after approving the edit on a snapshot: the same
    ripple, paced pad, fades and mute that approving ships. Splits have no Suggested
    side. ``pad_sec`` is the audio either side of the edit, 0 to 10 seconds (default 0.5);
    outside that range it is refused with ``pending_preview_pad_out_of_range``.
    Does not mutate the project.
    """
    ws = ProjectWorkspace.open(project_path)
    restore_freed(ws)
    result = PlayService(ws).play_pending_preview(
        edit_id,
        mode=mode,
        pad_sec=pad_sec,
        gap_sec=gap_sec,
        dry_run=dry_run,
        rerender=rerender,
    )
    payload = {
        "wav": str(result.wav_path),
        "source": result.source_label,
        "tier": result.tier,
        "start_sec": result.start_sec,
        "end_sec": result.end_sec,
        "mode": mode,
        "edit_id": edit_id,
        "player": result.player_cmd,
    }
    if result.compare_segments:
        payload["compare_segments"] = result.compare_segments
    return to_json(payload)


def register(mcp: MCPServer) -> None:
    """Register audio audition tools on the MCP server."""
    mcp.tool()(play_audio_tool)
    mcp.tool()(play_transcript_query_tool)
    mcp.tool()(audition_context_tool)
    mcp.tool()(play_compose_tool)
    mcp.tool()(play_ab_tool)
    mcp.tool()(play_ab_wavs_tool)
    mcp.tool()(play_pending_preview_tool)
