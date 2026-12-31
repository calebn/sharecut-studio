"""Processed audio, premix and stem resolution, and the transport path (see :mod:`.play`)."""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path

from filelock import Timeout

from podcast_mcp.edits.transcript_search import search_transcript
from podcast_mcp.engines.audio import delay_frames
from podcast_mcp.engines.audio_identity import restore_media_paths
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.play_audit import (
    clear_invalidations_if_current,
    premix_path,
    publish_stem,
    stem_fingerprint,
    stem_hash_path,
    stem_is_fresh,
    stem_matches,
    stem_revision,
    track_render_hash,
)
from podcast_mcp.engines.timeline_render import render_track_segment
from podcast_mcp.engines.timemap import timeline_range_to_source
from podcast_mcp.models import EpisodeProject, Track
from podcast_mcp.pipeline.run_dependencies import run_input_facets
from podcast_mcp.services.document_sync import note_render_metadata_save
from podcast_mcp.services.media import schedule_stem_waveforms
from podcast_mcp.services.pipeline import rerender_preview
from podcast_mcp.services.session_sync import AgentPlaySubmission, publish_agent_play
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.coded_error import (
    CodedError,
    CodedFileNotFoundError,
    CodedKeyError,
    CodedValueError,
)
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.parallel import map_in_order
from podcast_mcp.util.project_state import (
    RENDER_LOCK_TIMEOUT_SEC,
    RenderBusyError,
    render_lock,
    snapshot_project,
)
from podcast_mcp.util.tracks import recording_audio_path, stem_path, unknown_track
from podcast_mcp.util.wav import open_wav, rendered_wav_is_complete

from .play_cache import _SEGMENT_NAME, _cache_label, _PlayCache, _segment_window, _with_workspace
from .play_support import PlayRequest, PlayResult, TransportPath

log = logging.getLogger(__name__)


_FULL_STEM_RERENDER_MIN_SEC = 60.0
# Playback never queues behind an export or Refresh (#482): processed segment play,
# premix rerender and transport stem builds wait this long for the render lock, then
# play a segment render or the premix/stem already on disk instead of rebuilding.
_PLAY_RENDER_LOCK_TIMEOUT_SEC = 2.0
# Sources render at their own rate up to this one; a render above it was resampled
# (loudnorm outputs 192 kHz), from a source no slower than ``_SOURCE_RATE_MIN``.
_NATIVE_RATE_MAX = 48000
_SOURCE_RATE_MIN = 8000
# File times come from a coarse kernel clock that can stamp a write up to a tick before
# the wall clock reads; a source written this close before a render counts as written during it.
_FILE_CLOCK_GRAIN_NS = 10_000_000


def _sha256_or_none(path: Path) -> str | None:
    """The file's hash, None when a concurrent rerender of the track flushed it."""
    try:
        return sha256_file(path)
    except FileNotFoundError:
        return None


def _raw_extract_extra(ext_start: float, ext_end: float, *, several: bool) -> str:
    """The raw audition key's extra: the source range read and, for media with several
    audio streams, the stream marker."""
    return f"src{ext_start:.6f}-{ext_end:.6f}" + (":a0" if several else "")


def _extract_atomic(src: Path, out: Path, start: float, end: float) -> None:
    """Extract ``src[start:end]`` into ``out`` whole or not at all, so a failed extract
    never leaves a partial file that the next play serves as a cache hit (#4886)."""
    render_atomic(out, lambda tmp: FFmpegEngine().extract_segment(src, tmp, start, end))


def _window_file_ok(path: Path, start: float, end: float) -> bool:
    """Whether ``path`` is a complete WAV holding exactly the frames a render of the window has.

    A cache hit is served only when this holds, so a header-only, truncated or wrong-length
    file under a valid name is re-rendered instead of played. Frame counts of real renders
    equal ``delay_frames(end) - delay_frames(start)``, give or take one frame; a render
    resampled above ``_NATIVE_RATE_MAX`` (loudnorm's 192 kHz) carries the rounding of the
    window's frames at the source rate, at most one source frame per edge, so it is given
    ``_slack_frames`` of them.
    """
    if path.is_symlink() or not rendered_wav_is_complete(path):
        return False
    try:
        with open_wav(path) as reader:
            frames, rate = reader.getnframes(), reader.getframerate()
    except (OSError, ValueError, EOFError):
        return False
    expected = delay_frames(end, rate) - delay_frames(start, rate)
    return abs(frames - expected) <= _slack_frames(rate)


def _slack_frames(rate: int) -> int:
    if rate <= _NATIVE_RATE_MAX:
        return 1
    return math.ceil(rate / _SOURCE_RATE_MIN) + 1


def _wav_peak_abs(path: Path) -> float | None:
    """Peak absolute sample in [0, 1], or None if unreadable."""
    try:
        with open_wav(path) as w:
            n = w.getnframes()
            if n <= 0 or w.getsampwidth() != 2:
                return None
            raw = w.readframes(n)
        import struct

        samples = struct.unpack(f"<{len(raw) // 2}h", raw)
        if not samples:
            return None
        return max(abs(s) for s in samples) / 32768.0
    except Exception:
        log.debug("Could not measure WAV peak for %s", path.name, exc_info=True)
        return None


class _PlayStems(_PlayCache):
    def _resolve_premix_transport(self, *, rerender: bool) -> TransportPath:
        # Transport streaming must not rebuild on every GET; use rerender=True
        # (CLI --rerender / ?rerender=1) when a rebuild is intentional.
        busy = False
        if rerender:
            path, busy = self._ensure_premix(rerender=True)
        else:
            path = premix_path(self.project)
            if not path.is_file():
                raise CodedFileNotFoundError(
                    "premix.wav not found; run render-preview or pipeline first",
                    code="no_mix",
                )
        return TransportPath(
            path=path.resolve(),
            source="premix",
            tier="premix",
            render_busy=busy,
        )

    def _resolve_review_transport(self, normalized: str, track_id: str | None) -> TransportPath:
        from podcast_mcp.services.collaboration import version_audio_path

        if normalized.startswith("review:"):
            version_id = normalized.split(":", 1)[1].strip()
        else:
            version_id = (track_id or "").strip() or (self.project.review.active_version_id or "")
        if not version_id:
            raise CodedValueError(
                "review version id required (kind=review:<id>, track_id=, "
                "or set review.active_version_id)",
                code="review_version_required",
            )
        path = version_audio_path(self.project, version_id)
        return TransportPath(
            path=path,
            source=f"review:{version_id}",
            tier="review",
        )

    def _resolve_stem_transport(
        self, track_id: str | None, *, rerender: bool, build_stem: bool
    ) -> TransportPath:
        if not track_id:
            raise CodedValueError(
                "track_id required for stem/processed transport",
                code="transport_track_required",
            )
        if self.project.track_by_id(track_id) is None:
            raise CodedKeyError(f"unknown track {track_id!r}", code="track_not_found")
        busy = False
        if rerender or build_stem:
            try:
                path = self.ensure_stem(track_id, lock_timeout=_PLAY_RENDER_LOCK_TIMEOUT_SEC)
            # RenderBusyError, or the commit-lock timeout from ensure_stem's invalidation
            # clear, which runs after its publish: then the stem on disk is the fresh one.
            except Timeout as exc:
                path = stem_path(self.project, track_id)
                if not path.is_file():
                    raise
                busy = isinstance(exc, RenderBusyError)
                log.info("render or project busy; streaming the existing %s stem", track_id)
        else:
            path = stem_path(self.project, track_id)
            if not path.is_file():
                raise CodedFileNotFoundError(
                    f"processed stem missing for {track_id!r}; "
                    "run assemble_timeline or pass build_stem=True",
                    code="file_not_found",
                )
        return TransportPath(
            path=path.resolve(),
            source=f"processed:{track_id}",
            tier="stem",
            stem_is_fresh=stem_is_fresh(self.project, track_id, defaults=self._defaults),
            render_busy=busy,
        )

    def _resolve_raw_transport(self, track_id: str | None, source_id: str | None) -> TransportPath:
        if not track_id:
            raise CodedValueError(
                "track_id required for raw/track transport", code="transport_track_required"
            )
        path = recording_audio_path(self.project, track_id, source_id)
        if not path.is_file():
            raise CodedFileNotFoundError(
                f"raw media for track {track_id} not found", code="file_not_found"
            )
        return TransportPath(
            path=path.resolve(),
            source=f"source:{source_id}" if source_id is not None else f"track:{track_id}",
            tier="raw",
        )

    @_with_workspace
    def resolve_transport_path(
        self,
        kind: str,
        *,
        track_id: str | None = None,
        source_id: str | None = None,
        rerender: bool = False,
        build_stem: bool = False,
    ) -> TransportPath:
        """Resolve a full WAV for browser/DAW transport (no segment extract).

        ``kind`` mirrors GUI audition modes and CLI ``--source`` families:

        - ``premix`` - ``artifacts/premix.wav`` (same as ``podcast play --source premix``)
        - ``review`` / ``review:<id>`` - frozen review mix under ``artifacts/review/``
        - ``stem`` / ``processed`` - processed stem for ``track_id``
          (``podcast play --source processed:<id>`` artifact)
        - ``raw`` / ``track`` - source media (``podcast play --source track:<id>``)
        """
        normalized = kind.strip().lower()
        if source_id is not None and normalized not in ("raw", "track"):
            raise CodedValueError(
                "source_id is only supported for raw/track transport",
                code="transport_source_id_unsupported",
            )
        if normalized == "premix":
            return self._resolve_premix_transport(rerender=rerender)
        if normalized == "review" or normalized.startswith("review:"):
            return self._resolve_review_transport(normalized, track_id)
        if normalized in ("stem", "processed", "fx"):
            return self._resolve_stem_transport(track_id, rerender=rerender, build_stem=build_stem)
        if normalized in ("raw", "track"):
            return self._resolve_raw_transport(track_id, source_id)
        raise CodedValueError(
            f"unknown transport kind {kind!r}; "
            "use premix, review[:id], stem/processed, or raw/track",
            code="transport_kind_unknown",
        )

    def _publish_audition(
        self,
        req: PlayRequest,
        result: PlayResult,
        *,
        dry_run: bool,
        timeline_start: float,
        timeline_end: float,
    ) -> None:
        publish_agent_play(
            self.project,
            AgentPlaySubmission(
                timeline_start_sec=timeline_start,
                timeline_end_sec=timeline_end,
                source=result.source_label,
                tier=result.tier,
                dry_run=dry_run,
                query=req.query,
                match_index=req.match_index if req.query is not None else None,
                wav=result.wav_path,
                compare_segments=result.compare_segments,
            ),
        )

    def _resolve_source_and_times(self, req: PlayRequest) -> tuple[str, float, float]:
        if req.query:
            matches = search_transcript(self.project, req.query, defaults=self._defaults)
            if not matches:
                raise CodedValueError(
                    f"no transcript match for {req.query!r}", code="no_transcript_match"
                )
            if req.match_index < 0 or req.match_index >= len(matches):
                raise CodedValueError(
                    f"match index {req.match_index} out of range (0..{len(matches) - 1})",
                    code="transcript_match_out_of_range",
                )
            m = matches[req.match_index]
            if m.timeline_start is None or m.timeline_end is None:
                raise CodedValueError(
                    f"transcript match for {req.query!r} falls in removed timeline material",
                    code="transcript_match_removed",
                )
            start = max(0.0, m.timeline_start - req.padding_sec)
            end = m.timeline_end + req.padding_sec
            if req.source in ("premix", "export"):
                return req.source, start, end
            if req.raw or req.source.startswith("track:"):
                return f"track:{m.track_id}", start, end
            return f"processed:{m.track_id}", start, end

        if req.end_sec <= req.start_sec:
            raise CodedValueError("end must be after start", code="range_end_before_start")
        return req.source, req.start_sec, req.end_sec

    def _extract_raw_span(
        self,
        track_id: str,
        media: Path,
        ext_start: float,
        ext_end: float,
        *,
        cache_start: float,
        cache_end: float,
        rerender: bool,
    ) -> Path:
        out = self._cache_path(
            f"raw_{track_id}",
            cache_start,
            cache_end,
            media,
            extra=_raw_extract_extra(ext_start, ext_end, several=has_several_audio_streams(media)),
        )
        if rerender or not out.is_file():
            _extract_atomic(media, out, ext_start, ext_end)
        return out

    def _resolve_audio(
        self,
        source: str,
        timeline_start: float,
        timeline_end: float,
        *,
        rerender: bool,
    ) -> tuple[Path, str, float, float, bool]:
        """Audio for one source; the last item is ``render_busy`` (only a premix rerender sets it)."""
        if source.startswith("processed:"):
            tid = source.split(":", 1)[1]
            path, tier, ext_start, ext_end = self._processed_audio(
                tid, timeline_start, timeline_end, rerender=rerender
            )
            return path, tier, ext_start, ext_end, False
        if source.startswith("track:"):
            tid = source.split(":", 1)[1]
            media, ext_start, ext_end = timeline_range_to_source(
                self.project, tid, timeline_start, timeline_end
            )
            # The key carries the source range read, so moving a clip's source mapping never
            # replays the old bytes for the same timeline window (#4878).
            out = self._extract_raw_span(
                tid,
                media,
                ext_start,
                ext_end,
                cache_start=timeline_start,
                cache_end=timeline_end,
                rerender=rerender,
            )
            return out, "raw", ext_start, ext_end, False
        if source == "premix":
            path, busy = self._ensure_premix(rerender=rerender)
            out = self._cache_path("premix", timeline_start, timeline_end, path)
            if not out.is_file():
                _extract_atomic(path, out, timeline_start, timeline_end)
            return out, "premix", timeline_start, timeline_end, busy
        if source == "export":
            export = self._latest_export_wav()
            out = self._cache_path("export", timeline_start, timeline_end, export)
            if not out.is_file():
                _extract_atomic(export, out, timeline_start, timeline_end)
            return out, "export", timeline_start, timeline_end, False
        raise CodedValueError(
            f"unknown source {source!r}; use processed:<id>, track:<id>, premix, or export",
            code="play_source_unknown",
        )

    def _processed_audio(
        self,
        track_id: str,
        timeline_start: float,
        timeline_end: float,
        *,
        rerender: bool,
    ) -> tuple[Path, str, float, float]:
        # Decide from a bounded fingerprint read under the state lock; deep-copy the
        # project only when a segment must render (#358).
        fingerprint = stem_fingerprint(self.project, track_id, defaults=self._defaults)
        edit_hash = fingerprint.render_hash
        stem = stem_path(self.project, track_id)
        window = max(0.0, timeline_end - timeline_start)

        use_stem = True
        current: Path | None = None
        prior: str | None = None
        if rerender:
            current = self._segment_file(track_id, timeline_start, timeline_end, edit_hash)
            if _window_file_ok(current, timeline_start, timeline_end):
                prior = _sha256_or_none(current)
            try:
                with render_lock(self.project, timeout=_PLAY_RENDER_LOCK_TIMEOUT_SEC):
                    # Short windows: invalidate and segment-render only. Rebuilding a
                    # multi-hour stem for a 3s audition is slow and has produced
                    # all-zero extracts when the stem slice raced the rewrite.
                    long_window = window > _FULL_STEM_RERENDER_MIN_SEC
                    self._invalidate_processed_cache(
                        track_id,
                        None if long_window else (timeline_start, timeline_end),
                        keep=None if long_window else current,
                    )
                    if long_window:
                        self.ensure_stem(track_id)
            except Timeout:
                # RenderBusyError, or the commit-lock timeout from ensure_stem's invalidation clear.
                # The segment render below plays the current edits, so this is not render_busy.
                log.info("render or project busy; playing %s from a segment render", track_id)
                use_stem = False

        # Freshness includes timeline-duration match; mismatched stems fall through
        # to segment render so timeline seconds are never treated as source offsets.
        # Read the stem's identity before its hash: a publish that swaps the stem while we
        # extract must not have its bytes played under this hash (#356).
        revision = stem_revision(self.project, track_id)
        fresh = stem_matches(self.project, track_id, fingerprint)
        if use_stem and fresh and revision is not None:
            out = self._cache_path(
                f"stem_{track_id}_{edit_hash}",
                timeline_start,
                timeline_end,
                stem,
            )
            if not out.is_file() or rerender:
                render_atomic(
                    out,
                    lambda tmp: FFmpegEngine().extract_segment(
                        stem, tmp, timeline_start, timeline_end
                    ),
                )
            if stem_revision(self.project, track_id) == revision:
                peak = _wav_peak_abs(out)
                if peak is not None and peak > 1e-5:
                    return out, "stem", timeline_start, timeline_end
            out.unlink(missing_ok=True)

        cache = self._segment_cache_path(
            track_id, timeline_start, timeline_end, edit_hash, rerender=rerender
        )
        if not rerender and _window_file_ok(cache, timeline_start, timeline_end):
            return cache, "segment_cache", timeline_start, timeline_end

        # Miss: render one snapshot and key the cache by that snapshot's hash, so the key
        # names the rendered bytes even if an edit landed after the fingerprint (#220).
        render_project = snapshot_project(self.project)
        render_hash = track_render_hash(render_project, track_id, defaults=self._defaults)
        if render_hash != edit_hash:
            cache = self._segment_cache_path(
                track_id, timeline_start, timeline_end, render_hash, rerender=rerender
            )
            if not rerender and _window_file_ok(cache, timeline_start, timeline_end):
                return cache, "segment_cache", timeline_start, timeline_end
        started_ns = time.time_ns() - _FILE_CLOCK_GRAIN_NS
        try:
            render_atomic(
                cache,
                lambda tmp: render_track_segment(
                    render_project,
                    track_id,
                    timeline_start,
                    timeline_end,
                    tmp,
                    self._defaults,
                ),
            )
        except BaseException:
            if rerender:
                self._flush_track_play_cache(track_id, keep=None)
            raise
        if rerender:
            self._escalate_unless_proven(
                track_id,
                render_project,
                cache,
                same_key=cache == current,
                prior=prior,
                started_ns=started_ns,
            )
        return cache, "segment_render", timeline_start, timeline_end

    def _ensure_premix(self, *, rerender: bool) -> tuple[Path, bool]:
        """The premix path and ``render_busy`` (a rerender lost the render-lock race)."""
        premix = premix_path(self.project)
        busy = False
        if rerender or not premix.is_file():
            try:
                # Bounded wait; rerender_preview's own @with_render_lock re-enters this hold.
                with render_lock(self.project, timeout=_PLAY_RENDER_LOCK_TIMEOUT_SEC):
                    # A render takes seconds: merge the save so an edit committed meanwhile survives.
                    self.project = self.ws.checkpoint()
                    before = self.ws.loaded_file_revision
                    before_head = self.project.history.head_id()
                    try:
                        rerender_preview(self.project, defaults=self._defaults)
                        after = self.ws.save_merged(
                            required_facets=run_input_facets("render_preview")
                        )
                        if self.project.history.head_id() == before_head:
                            note_render_metadata_save(self.ws.path, before, after)
                    except BaseException:
                        # Drop the failed render's partial in-memory state and the checkpoint
                        # (as HistoryService._move does), so a reused workspace matches the file.
                        self.project = self.ws.discard_changes()
                        raise
            except Timeout as exc:
                if not premix.is_file():
                    raise
                # A commit-lock timeout from save_merged comes after the render: premix is fresh.
                busy = isinstance(exc, RenderBusyError)
                log.info("render or project busy; playing the existing premix")
        if not premix.is_file():
            raise CodedFileNotFoundError(
                "premix.wav not found; run render-preview or pipeline first", code="no_mix"
            )
        return premix, busy

    def _track_cache_files(self, track_id: str) -> list[Path]:
        """The play-cache files named for exactly this track (never another id that contains it).

        Extract names cut the label to 40 characters, so for a long id a track sharing its
        first 40 characters matches too; that costs it a rebuild, never a stale serve.
        """
        cache_dir = self.project.artifacts_dir() / "play_cache"
        if not cache_dir.is_dir():
            return []
        extracts = (
            re.compile(re.escape(_cache_label(f"raw_{track_id}")) + r"_[0-9a-f]{16}\.wav"),
            *(
                re.compile(
                    re.escape(_cache_label(f"{family}_{track_id}_"))
                    + r"[0-9a-f]*_[0-9a-f]{16}\.wav"
                )
                for family in ("stem", "follow")
            ),
        )
        files = []
        for path in cache_dir.iterdir():
            if path.is_symlink() or not path.is_file():
                continue
            segment = _SEGMENT_NAME.fullmatch(path.name)
            if (
                (segment["tid"] == track_id)
                if segment
                else any(e.fullmatch(path.name) for e in extracts)
            ):
                files.append(path)
        return files

    def _flush_track_play_cache(self, track_id: str, *, keep: Path | None) -> None:
        for path in self._track_cache_files(track_id):
            if path != keep:
                path.unlink(missing_ok=True)

    def _invalidate_processed_cache(
        self,
        track_id: str,
        window: tuple[float, float] | None,
        *,
        keep: Path | None,
    ) -> None:
        """Delete the track's stem and hash, its ``stem_`` extracts and the ``seg_`` files a rerender replaces.

        Caller holds ``render_lock``. ``window`` limits the ``seg_`` files to that window (any
        edit hash, except ``keep``); ``None`` takes every file of the track except ``keep``.
        """
        stem_path(self.project, track_id).unlink(missing_ok=True)
        stem_hash_path(self.project, track_id).unlink(missing_ok=True)
        if window is None:
            self._flush_track_play_cache(track_id, keep=keep)
            return
        wanted = _segment_window(*window)
        for path in self._track_cache_files(track_id):
            segment = _SEGMENT_NAME.fullmatch(path.name)
            replaced = segment["window"] == wanted if segment else path.name.startswith("stem_")
            if replaced and path != keep:
                path.unlink(missing_ok=True)

    def _escalate_unless_proven(
        self,
        track_id: str,
        render_project: EpisodeProject,
        fresh: Path,
        *,
        same_key: bool,
        prior: str | None,
        started_ns: int,
    ) -> None:
        """Keep the track's other windows only when the rerender proves the cache key sound.

        The proof is a cached copy of this window, under the same key, that the fresh render
        reproduces byte for byte. Without it, when a source was rewritten since a file was
        written or while this render ran, or when a file the proof reads is gone, the track's
        own files go: the key may be missing an input.
        """
        if prior is None or not same_key or _sha256_or_none(fresh) != prior:
            self._flush_track_play_cache(track_id, keep=fresh)
            return
        try:
            sources = {
                *restore_media_paths(render_project, track_id, defaults=self._defaults),
                recording_audio_path(render_project, track_id, None, from_project=True),
            }
            newest = max(path.stat().st_ctime_ns for path in sources)
        except (OSError, CodedError):
            newest = None
        if newest is None or newest >= started_ns:
            self._flush_track_play_cache(track_id, keep=fresh)
            return
        for path in self._track_cache_files(track_id):
            with suppress(FileNotFoundError):
                if path != fresh and path.stat().st_mtime_ns <= newest:
                    path.unlink(missing_ok=True)

    def ensure_stem(self, track_id: str, *, lock_timeout: float = RENDER_LOCK_TIMEOUT_SEC) -> Path:
        """Render full processed stem (assemble_timeline for one track)."""
        return self.ensure_stems([track_id], lock_timeout=lock_timeout)[0]

    @_with_workspace
    def ensure_stems(
        self, track_ids: Sequence[str], *, lock_timeout: float = RENDER_LOCK_TIMEOUT_SEC
    ) -> list[Path]:
        """Render the full processed stems of ``track_ids`` in parallel under one render-lock hold.

        ``lock_timeout`` bounds the one render-lock wait (playback passes 2 s). An unknown id
        raises before any render. Every stem that finished stays published, has its invalidations
        cleared and its waveform queued, even when another stem fails.

        Returns the stem paths in the order of ``track_ids``; a repeated id repeats its path.
        """
        from podcast_mcp.engines.ffmpeg import FFmpegEngine

        wanted = list(dict.fromkeys(track_ids))
        published: list[tuple[str, Path]] = []
        try:
            with render_lock(self.project, timeout=lock_timeout):
                render_project = snapshot_project(self.project)
                tracks = []
                for track_id in wanted:
                    track = render_project.track_by_id(track_id)
                    if not track:
                        raise unknown_track(track_id)
                    tracks.append(track)

                def render_one(track: Track) -> None:
                    # Runs on a pool worker: never take render_lock here (the file lock is
                    # thread-local, so it would wait on this hold).
                    out = publish_stem(
                        render_project,
                        track.id,
                        lambda tmp: FFmpegEngine().render_dialogue_track(
                            render_project, track, tmp, self._defaults
                        ),
                        clear_invalidations=False,
                        defaults=self._defaults,
                    )
                    published.append((track.id, out))

                try:
                    map_in_order(
                        tracks,
                        render_one,
                        max_workers=self._defaults.get("performance", {}).get("max_workers"),
                    )
                finally:
                    if published and self._records_renders:
                        self._clear_stem_invalidations(
                            render_project, [tid for tid, _out in published]
                        )
        finally:
            if published:
                schedule_stem_waveforms(
                    self.project,
                    [track_id for track_id, _out in published],
                    defaults=self._defaults,
                )
        done = dict(published)
        return [done[track_id] for track_id in track_ids]

    def _clear_stem_invalidations(
        self, render_project: EpisodeProject, track_ids: list[str]
    ) -> None:
        # The transaction takes project_state_lock first, so the clear is serialized
        # with snapshots and pipeline step publishes.
        with self.ws.transaction() as project:
            before = self.ws.loaded_file_revision
            cleared = [
                clear_invalidations_if_current(
                    project, render_project, track_id, defaults=self._defaults
                )
                for track_id in track_ids
            ]
            if any(cleared):
                self.ws.save()
                note_render_metadata_save(self.ws.path, before, self.ws.loaded_file_revision)

    def _follow_transcript_audio(
        self,
        track_id: str,
        start: float,
        end: float,
        *,
        rerender: bool,
    ) -> tuple[Path, str, float, float]:
        track = self.project.track_by_id(track_id)
        if track is None:
            raise unknown_track(track_id)
        return self._processed_audio(track_id, start, end, rerender=rerender)
