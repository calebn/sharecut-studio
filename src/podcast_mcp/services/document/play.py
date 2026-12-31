"""The audition and transport service. The themes live in the ``play_*`` modules; this one composes them."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from podcast_mcp.engines.timemap import TimelineMapError
from podcast_mcp.models import TrackRole
from podcast_mcp.services.media import restore_freed
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.process import run
from podcast_mcp.util.tracks import recording_audio_path, track_has_audio

from .play_boundary import _PlayBoundary
from .play_cache import _with_workspace
from .play_follow import _PlayFollow
from .play_session import _PlaySession
from .play_support import (
    PlayRequest,
    PlayResult,
    TranscriptQueryErrorResult,
    TranscriptQueryMatchDict,
    TranscriptQueryPlayInfoDict,
    TranscriptQueryPlayResult,
    TranscriptQuerySuccessResult,
    TransportPath,
    _compose_gain_db,
)


class _TranscriptSearchService(Protocol):
    def search(self, query: str) -> list[Any]: ...


__all__ = [
    "PlayRequest",
    "PlayResult",
    "PlayService",
    "TranscriptQueryErrorResult",
    "TranscriptQueryMatchDict",
    "TranscriptQueryPlayInfoDict",
    "TranscriptQueryPlayResult",
    "TranscriptQuerySuccessResult",
    "TransportPath",
    "_compose_gain_db",
]


class PlayService(_PlaySession, _PlayFollow, _PlayBoundary):
    @_with_workspace
    def play(
        self,
        req: PlayRequest,
        *,
        dry_run: bool = False,
        player: str | None = None,
        publish_audition: bool = True,
    ) -> PlayResult:
        if req.follow_transcript:
            return self._play_follow_transcript(
                req, dry_run=dry_run, player=player, publish_audition=publish_audition
            )
        if req.compare:
            return self._play_compare(
                req, dry_run=dry_run, player=player, publish_audition=publish_audition
            )
        source, start, end = self._resolve_source_and_times(req)
        if req.raw and source.startswith("processed:"):
            source = "track:" + source.split(":", 1)[1]

        wav_path, tier, ext_start, ext_end, busy = self._resolve_audio(
            source, start, end, rerender=req.rerender
        )
        self._mark_play_cache_used(wav_path)

        cmd = None if dry_run else self._player_command(player, wav_path)
        if cmd:
            run(cmd, check=True)
        result = PlayResult(
            wav_path=wav_path,
            player_cmd=cmd,
            source_label=source,
            start_sec=ext_start,
            end_sec=ext_end,
            tier=tier,
            render_busy=busy,
        )
        if publish_audition:
            result.note = self._muted_note(source) if dry_run else None
            # Prefer timeline bounds from the request resolution (start/end),
            # not extract offsets (raw track:* returns source-media seconds).
            timeline_start, timeline_end = start, end
            if source.startswith("track:"):
                timeline_start, timeline_end = start, end
            self._publish_audition(
                req,
                result,
                dry_run=dry_run,
                timeline_start=timeline_start,
                timeline_end=timeline_end,
            )
        return result

    @_with_workspace
    def play_source_span(
        self,
        track_id: str,
        source_id: str | None,
        source_start_sec: float,
        source_end_sec: float,
        *,
        dry_run: bool = False,
        player: str | None = None,
        rerender: bool = False,
    ) -> PlayResult:
        """Extract and optionally play raw source-recording seconds (e.g. removed timeline cuts)."""
        ext_start = max(0.0, float(source_start_sec))
        ext_end = max(ext_start + 0.05, float(source_end_sec))
        media = recording_audio_path(self.project, track_id, source_id)
        if not media.is_file():
            raise CodedFileNotFoundError(
                f"raw media for track {track_id} not found", code="file_not_found"
            )
        wav_path = self._extract_raw_span(
            track_id,
            media.resolve(),
            ext_start,
            ext_end,
            cache_start=ext_start,
            cache_end=ext_end,
            rerender=rerender,
        )
        self._mark_play_cache_used(wav_path)
        cmd = None if dry_run else self._player_command(player, wav_path)
        if cmd:
            run(cmd, check=True)
        return PlayResult(
            wav_path=wav_path,
            player_cmd=cmd,
            source_label=f"source:{source_id}" if source_id is not None else f"track:{track_id}",
            start_sec=ext_start,
            end_sec=ext_end,
            tier="raw",
            render_busy=False,
        )

    def _play_compare(
        self,
        req: PlayRequest,
        *,
        dry_run: bool = False,
        player: str | None = None,
        publish_audition: bool = True,
    ) -> PlayResult:
        if req.end_sec <= req.start_sec:
            raise CodedValueError("end must be after start", code="range_end_before_start")
        dialogue = [
            t
            for t in self.project.tracks
            if t.role == TrackRole.DIALOGUE and track_has_audio(self.project, t) and not t.muted
        ]
        if not dialogue:
            raise CodedValueError("compare requires dialogue tracks", code="compare_needs_dialogue")

        segments: list[dict[str, Any]] = []
        last_wav: Path | None = None
        last_cmd: list[str] | None = None
        busy = False
        first_map_error: TimelineMapError | None = None
        for track in dialogue:
            sub = PlayRequest(
                source=f"track:{track.id}",
                start_sec=req.start_sec,
                end_sec=req.end_sec,
                rerender=req.rerender,
            )
            try:
                sub_result = self.play(sub, dry_run=dry_run, player=player, publish_audition=False)
            except TimelineMapError as exc:
                if first_map_error is None:
                    first_map_error = exc
                continue
            segments.append(
                {
                    "source": sub_result.source_label,
                    "wav": str(sub_result.wav_path),
                    "tier": sub_result.tier,
                }
            )
            last_wav = sub_result.wav_path
            last_cmd = sub_result.player_cmd
            busy = busy or sub_result.render_busy
        if not segments and first_map_error is not None:
            raise first_map_error
        premix_result = self.play(
            PlayRequest(
                source="premix",
                start_sec=req.start_sec,
                end_sec=req.end_sec,
                rerender=req.rerender,
            ),
            dry_run=dry_run,
            player=player,
            publish_audition=False,
        )
        segments.append(
            {
                "source": premix_result.source_label,
                "wav": str(premix_result.wav_path),
                "tier": premix_result.tier,
            }
        )
        last_wav = premix_result.wav_path
        last_cmd = premix_result.player_cmd
        busy = busy or premix_result.render_busy

        result = PlayResult(
            wav_path=last_wav or Path("."),
            player_cmd=last_cmd,
            source_label="compare",
            start_sec=req.start_sec,
            end_sec=req.end_sec,
            tier="compare",
            compare_segments=segments,
            render_busy=busy,
        )
        if publish_audition:
            self._publish_audition(
                req,
                result,
                dry_run=dry_run,
                timeline_start=req.start_sec,
                timeline_end=req.end_sec,
            )
        return result

    @_with_workspace
    def play_history_ab(
        self,
        before_index: int,
        after_index: int,
        req: PlayRequest,
        *,
        gap_sec: float = 0.4,
        dry_run: bool = False,
        player: str | None = None,
    ) -> PlayResult:
        """Extract the same range at two history indices, then play A→gap→B."""
        from .history import HistoryService

        if before_index == after_index:
            raise CodedValueError(
                "before_index and after_index must differ", code="history_indexes_equal"
            )

        hist = HistoryService(self.ws)
        out_dir = self._play_cache_dir()
        # Include snapshot ids so re-recording the same indices cannot reuse
        # stale A/B wavs after history was rewritten (goto + new mutate).
        entries = list(self.project.history.entries)
        before_id = entries[before_index].id if 0 <= before_index < len(entries) else ""
        after_id = entries[after_index].id if 0 <= after_index < len(entries) else ""
        pair_key = (
            f"{before_index}:{before_id}:{after_index}:{after_id}:"
            f"{req.source}:{req.start_sec:.3f}:{req.end_sec:.3f}:"
            f"{req.rerender}:{gap_sec:.3f}"
        )
        digest = short_digest(pair_key)
        stable_a = out_dir / f"ab_hist_{digest}_a.wav"
        stable_b = out_dir / f"ab_hist_{digest}_b.wav"

        # Check both steps exist and are readable before the first jump, so a missing
        # step is refused without moving the project (#6580).
        mgr = self.ws.history()
        total = len(mgr.list_entries(self.project))
        for index in (before_index, after_index):
            if not 0 <= index < total:
                raise CodedValueError(
                    "That step is no longer in History.", code="history_entry_not_found"
                )
            mgr.require_step(self.project, mgr.entry(self.project, index))

        hist.goto(before_index)
        self.project = self.ws.project
        a_result = self.play(req, dry_run=True, publish_audition=False)
        copy_file_atomic(a_result.wav_path, stable_a)
        self._mark_play_cache_used(stable_a)

        hist.goto(after_index)
        self.project = self.ws.project
        b_result = self.play(req, dry_run=True, publish_audition=False)
        copy_file_atomic(b_result.wav_path, stable_b)
        self._mark_play_cache_used(stable_b)

        return self.play_ab_wavs(
            stable_a,
            stable_b,
            gap_sec=gap_sec,
            dry_run=dry_run,
            player=player,
            publish_audition=True,
            start_sec=req.start_sec,
            end_sec=req.end_sec,
        )

    @_with_workspace
    def play_transcript_query(
        self,
        query: str,
        *,
        match_index: int = 0,
        padding_sec: float = 1.5,
        processed: bool = True,
        dry_run: bool = False,
        rerender: bool = False,
        edit_service: _TranscriptSearchService | None = None,
    ) -> TranscriptQueryPlayResult:
        """Search transcript for ``query`` and play that span."""
        if edit_service is None:
            from .edit import EditService

            edit_service = EditService(self.ws)
        matches = edit_service.search(query)
        if not matches:
            return _query_error(
                query,
                error_code="no_transcript_matches",
                error=(
                    f"no transcript matches for {query!r}; "
                    "try broader keywords or call search_transcript_tool first"
                ),
            )
        if match_index < 0 or match_index >= len(matches):
            return _query_error(
                query,
                error_code="match_index_out_of_range",
                error=(
                    f"match_index {match_index} out of range "
                    f"(valid: 0..{len(matches) - 1}); "
                    "call search_transcript_tool to inspect all matches"
                ),
                match_index=match_index,
                match_count=len(matches),
            )
        match = matches[match_index]
        if match.timeline_start is None or match.timeline_end is None:
            if processed:
                return _query_error(
                    query,
                    error_code="match_removed_from_timeline",
                    error=(
                        "match falls in removed timeline material; "
                        "pass processed=False to play the uncut source recording or call "
                        "search_transcript_tool for remaining matches"
                    ),
                    match_index=match_index,
                    match_count=len(matches),
                )
            restore_freed(self.ws)
            result = self.play_source_span(
                match.track_id,
                match.source_id,
                max(0.0, match.start - padding_sec),
                max(match.start + 0.05, match.end) + padding_sec,
                dry_run=dry_run,
                rerender=rerender,
            )
        else:
            source = f"processed:{match.track_id}" if processed else f"track:{match.track_id}"
            restore_freed(self.ws)
            result = self.play(
                PlayRequest(
                    source=source,
                    start_sec=max(0.0, match.timeline_start - padding_sec),
                    end_sec=match.timeline_end + padding_sec,
                    raw=not processed,
                    rerender=rerender,
                ),
                dry_run=dry_run,
            )
        return _transcript_query_success(
            query=query,
            match_index=match_index,
            match_count=len(matches),
            match=match,
            result=result,
        )


def _query_error(
    query: str,
    *,
    error_code: str,
    error: str,
    match_index: int | None = None,
    match_count: int | None = None,
) -> TranscriptQueryErrorResult:
    out: TranscriptQueryErrorResult = {
        "ok": False,
        "query": query,
        "error_code": error_code,
        "error": error,
    }
    if match_index is not None:
        out["match_index"] = match_index
    if match_count is not None:
        out["match_count"] = match_count
    return out


def _transcript_query_success(
    *,
    query: str,
    match_index: int,
    match_count: int,
    match: Any,
    result: PlayResult,
) -> TranscriptQuerySuccessResult:
    match_payload: TranscriptQueryMatchDict = {
        "track_id": match.track_id,
        "start": match.start,
        "end": match.end,
        "timeline_start": match.timeline_start,
        "timeline_end": match.timeline_end,
        "text": match.text,
        "speaker": match.speaker,
    }
    play_payload: TranscriptQueryPlayInfoDict = {
        "wav": str(result.wav_path),
        "source": result.source_label,
        "tier": result.tier,
        "render_busy": result.render_busy,
        "start_sec": result.start_sec,
        "end_sec": result.end_sec,
        "player": result.player_cmd,
    }
    if result.note:
        play_payload["note"] = result.note
    return {
        "ok": True,
        "query": query,
        "match_index": match_index,
        "match_count": match_count,
        "match": match_payload,
        "play": play_payload,
    }
