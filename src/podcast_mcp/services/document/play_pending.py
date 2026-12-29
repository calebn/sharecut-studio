"""Pending-cut preview: the current and suggested windows rendered, cached and warmed."""

from __future__ import annotations

import json
import logging
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from podcast_mcp.edits.pending_preview import (
    DEFAULT_AB_GAP_SEC,
    DEFAULT_PAD_SEC,
    MAX_PAD_SEC,
    MIN_PAD_SEC,
    PendingPreviewSpan,
    PendingPreviewWindow,
    apply_for_suggested,
    resolve_pending_preview,
    suggested_transcript_digest,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.heard_audio import premix_matches_timeline
from podcast_mcp.engines.play_audit import (
    master_source_hash,
    premix_path,
    stem_is_fresh,
)
from podcast_mcp.engines.room_tone_pool import (
    PREVIEW_POOL_WAIT_SEC,
    record_room_tone_pool,
    require_room_tone_pools,
    room_tone_pool_digest,
)
from podcast_mcp.engines.room_tone_recorded_bed import room_tone_bed_digest
from podcast_mcp.engines.room_tone_synth import room_tone_synth_digest
from podcast_mcp.engines.timeline_render import (
    WINDOW_RENDER_SEMANTICS_REV,
)
from podcast_mcp.engines.vad_silero import get_shared_vad
from podcast_mcp.engines.window_render import render_window_segment, window_warmup_sec
from podcast_mcp.models import EpisodeProject, Track
from podcast_mcp.services.document.warm_preview_results import (
    WarmPreviewResult,
    warm_preview_result,
)
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.parallel import (
    long_recording_decode_bytes,
    map_in_order,
    resolve_worker_count,
    spare_core_workers,
)
from podcast_mcp.util.process import run
from podcast_mcp.util.project_state import (
    RENDER_LOCK_TIMEOUT_SEC,
    render_lock,
    snapshot_project,
)
from podcast_mcp.util.tracks import stem_path, tracks_with_audio
from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.workspace_paths import SourceReleasedError

from .play_cache import _with_workspace
from .play_compose import _PlayCompose
from .play_headroom import _PlayHeadroom
from .play_support import PendingPreviewAudio, PlayResult

log = logging.getLogger(__name__)

# Tracks the warm decodes at once on the 4-core floor machine: each decodes its whole recording.
# A machine with more cores and free RAM warms more at once (#4461).
WARM_FLOOR_WORKERS = 3

# The pad range the GUI routes validate against, from the one place the service validates it.
PENDING_PREVIEW_PAD_DEFAULT_SEC: float = DEFAULT_PAD_SEC
PENDING_PREVIEW_PAD_MIN_SEC: float = MIN_PAD_SEC
PENDING_PREVIEW_PAD_MAX_SEC: float = MAX_PAD_SEC


# Pending-preview sides each mode renders.
_PENDING_SIDES = {
    "current": ("current",),
    "suggested": ("suggested",),
    "ab": ("current", "suggested"),
}


_WINDOW_LOCKS: dict[str, threading.Lock] = {}
_WINDOW_LOCKS_GUARD = threading.Lock()


@contextmanager
def _window_render_lock(path: Path) -> Iterator[None]:
    """One render of a content-addressed preview window at a time in this process."""
    with _WINDOW_LOCKS_GUARD:
        lock = _WINDOW_LOCKS.setdefault(str(path), threading.Lock())
    with lock:
        try:
            yield
        finally:
            with _WINDOW_LOCKS_GUARD:
                _WINDOW_LOCKS.pop(str(path), None)


class _PlayPending(_PlayCompose, _PlayHeadroom):
    @_with_workspace
    def play_pending_preview(
        self,
        edit_id: str,
        *,
        mode: str = "suggested",
        pad_sec: float = DEFAULT_PAD_SEC,
        gap_sec: float = DEFAULT_AB_GAP_SEC,
        dry_run: bool = False,
        player: str | None = None,
        rerender: bool = False,
        lock_timeout: float = RENDER_LOCK_TIMEOUT_SEC,
    ) -> PlayResult:
        """Current / Suggested / A/B full mix around a pending edit.

        Current is the window of ``premix.wav`` while the premix is what the mix plays now.
        Otherwise, and for Suggested, each side mixes its window from per-track segment
        renders at the headroom trim the premix gets for the current mix (``mix_trim_db``):
        Current from the project as it is, Suggested after approving the edit on a snapshot,
        so it is what approving ships.

        The window is the edit plus ``pad_sec`` on each side (0 to 10 s, clamped to the
        timeline's ends). The result's ``start_sec`` / ``end_sec`` are where the played
        file sits on its own timeline (the Suggested file ends where the edited timeline
        does); ``pending_preview_span`` says the same for a file already rendered.
        """
        kind = (mode or "suggested").strip().lower()
        if kind not in _PENDING_SIDES:
            raise CodedValueError(
                "mode must be current, suggested, or ab", code="compare_mode_invalid"
            )
        window = resolve_pending_preview(self.project, edit_id, pad_sec=pad_sec)
        if kind != "current" and window.suggest_reason:
            raise CodedValueError(window.suggest_reason, code="pending_preview_unavailable")
        # One scope for the sides: a path resolution or decode of an unchanged file is paid
        # once, not once per word the Suggested side's approval re-optimizes against.
        with batch_scope():
            wavs = [
                self._pending_window_wav(window, side, rerender=rerender, lock_timeout=lock_timeout)
                for side in _PENDING_SIDES[kind]
            ]
        if kind == "ab":
            return self.play_ab_wavs(
                wavs[0],
                wavs[1],
                gap_sec=gap_sec if gap_sec is not None else DEFAULT_AB_GAP_SEC,
                dry_run=dry_run,
                player=player,
                publish_audition=False,
                start_sec=window.play_start,
                end_sec=window.play_end,
            )
        cmd = None if dry_run else self._player_command(player, wavs[0])
        if cmd:
            run(cmd, check=True)
        span = self._span(window, kind, wavs[0])
        return PlayResult(
            wav_path=wavs[0],
            player_cmd=cmd,
            source_label=f"pending:{kind}",
            start_sec=span.start_sec,
            end_sec=span.end_sec,
            tier=f"pending_{kind}",
        )

    @_with_workspace
    def prepare_pending_preview(
        self,
        edit_id: str,
        *,
        mode: str = "suggested",
        pad_sec: float = DEFAULT_PAD_SEC,
    ) -> PendingPreviewAudio:
        """Wait briefly for room-tone pools, read cache or lock-render, and compute the span."""
        # Before any lock or cache read: a preview plays the room-tone pool Approve will use,
        # so a pool still being measured is waited for, briefly (#4874).
        require_room_tone_pools(self.project, wait_sec=PREVIEW_POOL_WAIT_SEC)
        # A preview already rendered (by the warm) is a file read: it waits for no render,
        # approve or other holder of the lock.
        audio = self.pending_preview_cached_wav(edit_id, mode=mode, pad_sec=pad_sec)
        if audio is None:
            with render_lock(self.project), self.ws.transaction():
                audio = self.play_pending_preview(
                    edit_id, mode=mode, pad_sec=pad_sec, dry_run=True
                ).wav_path
        span = self.pending_preview_span(edit_id, audio, mode=mode, pad_sec=pad_sec)
        return PendingPreviewAudio(wav_path=audio, span=span)

    @_with_workspace
    def pending_preview_cached_wav(
        self,
        edit_id: str,
        *,
        mode: str = "suggested",
        pad_sec: float = DEFAULT_PAD_SEC,
        gap_sec: float = DEFAULT_AB_GAP_SEC,
    ) -> Path | None:
        """Return the pending-preview WAV if it already exists (no FFmpeg)."""
        kind = (mode or "suggested").strip().lower()
        if kind not in _PENDING_SIDES:
            raise CodedValueError(
                "mode must be current, suggested, or ab", code="compare_mode_invalid"
            )
        window = resolve_pending_preview(self.project, edit_id, pad_sec=pad_sec)
        if kind != "current" and window.suggest_reason:
            raise CodedValueError(window.suggest_reason, code="pending_preview_unavailable")
        paths = [self._pending_window_path(window, side) for side in _PENDING_SIDES[kind]]
        if not all(path.is_file() for path in paths):
            return None
        if kind == "ab":
            gap = gap_sec if gap_sec is not None else DEFAULT_AB_GAP_SEC
            out = self._ab_concat_path(paths[0], paths[1], max(0.0, float(gap)))
        else:
            out = paths[0]
        self._mark_play_cache_used(out)
        return out if out.is_file() else None

    @_with_workspace
    def pending_preview_span(
        self, edit_id: str, wav: Path, *, mode: str, pad_sec: float = DEFAULT_PAD_SEC
    ) -> PendingPreviewSpan:
        """Where the rendered ``wav`` of ``mode`` sits, so a player can place its playheads."""
        kind = (mode or "suggested").strip().lower()
        if kind not in _PENDING_SIDES:
            raise CodedValueError(
                "mode must be current, suggested, or ab", code="compare_mode_invalid"
            )
        window = resolve_pending_preview(self.project, edit_id, pad_sec=pad_sec)
        return self._span(window, kind, wav)

    @staticmethod
    def _span(window: PendingPreviewWindow, kind: str, wav: Path) -> PendingPreviewSpan:
        with open_wav(wav) as audio:
            length = audio.getnframes() / audio.getframerate()
        now = window.play_end - window.play_start
        # The edited timeline is shorter or longer than the current one by what the edit
        # took out or paced in, and a rendered file is whole samples: its own length says
        # where it ends.
        suggested_at = {"current": length, "suggested": 0.0, "ab": now + DEFAULT_AB_GAP_SEC}[kind]
        return PendingPreviewSpan(
            edit_id=window.edit_id,
            mode=kind,
            pad_sec=window.pad_sec,
            start_sec=window.play_start,
            end_sec=window.play_end if kind == "ab" else window.play_start + length,
            edit_start_sec=window.timeline_start,
            edit_end_sec=window.timeline_end,
            suggested_at_sec=suggested_at,
            shift_sec=0.0 if kind == "current" else length - suggested_at - now,
        )

    @_with_workspace
    def warm_pending_preview(
        self,
        edit_id: str | None = None,
        *,
        pad_sec: float = DEFAULT_PAD_SEC,
        lock_timeout: float = RENDER_LOCK_TIMEOUT_SEC,
    ) -> WarmPreviewResult:
        """Do a pending preview's slow work now, so the first Play around is a cached file.

        That is the mix trim and each track's whole-track level profile (which approving
        the edit on a snapshot reads for the Suggested side), then, for ``edit_id``, the
        Current / Suggested / A/B renders themselves at ``pad_sec`` (a window is cached per
        pad, so warm the pad the Play will ask for).

        Returns the trim and each pre-rendered side's status (``ready``, ``unavailable`` for an
        edit that cannot be previewed that way, ``failed`` for a render that errored), so the
        caller can retry a failure instead of taking it for done. ``lock_timeout`` is the
        render-lock wait of each stem render (the caller holds the lock for the edit renders).
        """
        from podcast_mcp.edits.audio_cache import (
            JUMP_SAMPLE_RATE,
            WAVEFORM_SAMPLE_RATE,
            track_level_profile,
        )

        trim = self.mix_trim_db(lock_timeout=lock_timeout)
        tracks = [track for track in self.project.tracks if track.media is not None]
        # The configured count caps the items first, so a count of 1 never reads free RAM.
        workers = spare_core_workers(
            WARM_FLOOR_WORKERS,
            item_count=resolve_worker_count(
                self._defaults.get("performance", {}).get("max_workers"), len(tracks)
            ),
            bytes_per_worker=long_recording_decode_bytes(WAVEFORM_SAMPLE_RATE),
        )
        if workers > 1:
            # The detector is built unlocked on first use: build it once here, not once per worker.
            get_shared_vad()

        def warm_track(track: Track) -> None:
            for rate in (WAVEFORM_SAMPLE_RATE, JUMP_SAMPLE_RATE):
                try:
                    track_level_profile(self.project, track.id, sample_rate=rate, record=True)
                except (OSError, ValueError, KeyError):
                    log.debug("level profile warm skipped for %s", track.id, exc_info=True)
            try:
                record_room_tone_pool(self.project, track.id)
            except (OSError, ValueError, KeyError):
                log.debug("room tone pool skipped for %s", track.id, exc_info=True)

        map_in_order(
            tracks,
            warm_track,
            max_workers=workers,
        )
        sides: dict[str, str] = {}
        if edit_id is not None:
            for mode in _PENDING_SIDES:
                try:
                    self.play_pending_preview(
                        edit_id,
                        mode=mode,
                        pad_sec=pad_sec,
                        dry_run=True,
                        lock_timeout=lock_timeout,
                    )
                    sides[mode] = "ready"
                except (CodedValueError, KeyError, SourceReleasedError, ValueError):
                    log.debug("pending %s not warmed for %s", mode, edit_id, exc_info=True)
                    sides[mode] = "unavailable"
                except OSError:
                    log.warning("pending %s warm failed for %s", mode, edit_id, exc_info=True)
                    sides[mode] = "failed"
        return warm_preview_result(trim, sides)

    def _fresh_premix(self) -> Path | None:
        """``premix.wav`` when it is what the mix plays now, so the Current side is cut from it."""
        path = premix_path(self.project)
        if premix_matches_timeline(self.project, self._defaults):
            return path
        return None

    def _stem_window_tracks(self, project: EpisodeProject) -> list[str]:
        """Adaptive-effect tracks whose whole-episode stem is fresh, so a window is cut from it."""
        return sorted(
            track.id
            for track in project.tracks
            if not track.muted
            and track.media is not None
            and window_warmup_sec(project, track.id) > 0
            and stem_is_fresh(project, track.id, defaults=self._defaults)
        )

    def _pending_window_path(self, window: PendingPreviewWindow, side: str) -> Path:
        edit = next(e for e in self.project.edit_decisions if e.id == window.edit_id)
        key = json.dumps(
            {
                "window": [round(window.play_start, 3), round(window.play_end, 3)],
                "pad_sec": round(window.pad_sec, 3),
                # Bump when a side renders differently for the same inputs.
                "render_rev": 8 if side == "current" else 7,
                "window_render_rev": WINDOW_RENDER_SEMANTICS_REV,
                # The Current side is cut from a fresh premix, else adaptive tracks from fresh stems.
                "premix": master_source_hash(self.project)
                if side == "current" and self._fresh_premix() is not None
                else None,
                "stem_windows": self._stem_window_tracks(self.project) if side == "current" else [],
                "edit": edit.model_dump(mode="json"),
                "mix": self._mix_key(),
                # The Suggested side re-optimizes the cut against every track's words.
                "transcripts": None
                if side == "current"
                else suggested_transcript_digest(self.project, edit, window, self._defaults),
                "defaults": self._defaults,
                "room_tone_pool": room_tone_pool_digest(self.project),
                "room_tone_bed": room_tone_bed_digest(self.project),
                "room_tone_synth": room_tone_synth_digest(),
            },
            sort_keys=True,
        )
        out_dir = self.project.artifacts_dir() / "play_cache"
        path = out_dir / f"pending_{side}_{short_digest(key)}.wav"
        self._play_cache_dir(path)
        return path

    def _pending_window_wav(
        self,
        window: PendingPreviewWindow,
        side: str,
        *,
        rerender: bool,
        lock_timeout: float = RENDER_LOCK_TIMEOUT_SEC,
    ) -> Path:
        out = self._pending_window_path(window, side)
        if out.is_file() and not rerender:
            self._mark_play_cache_used(out)
            return out
        # The edit warm and the first Play around render the same content-addressed window
        # at once; the second waits for the first and reads its file instead of rendering it.
        with _window_render_lock(out):
            if out.is_file() and not rerender:
                self._mark_play_cache_used(out)
                return out
            return self._render_pending_window(window, side, out, lock_timeout=lock_timeout)

    def _render_pending_window(
        self,
        window: PendingPreviewWindow,
        side: str,
        out: Path,
        *,
        lock_timeout: float,
    ) -> Path:
        if side == "suggested":
            project = snapshot_project(self.project)
            play_end = apply_for_suggested(project, window, defaults=self._defaults)
        else:
            project, play_end = self.project, window.play_end
            premix = self._fresh_premix()
            if premix is not None:
                render_atomic(
                    out,
                    lambda temporary: FFmpegEngine().extract_segment(
                        premix, temporary, window.play_start, play_end
                    ),
                )
                self._mark_play_cache_used(out)
                return out
        trim = self.mix_trim_db(lock_timeout=lock_timeout)
        stems = frozenset(self._stem_window_tracks(project)) if side == "current" else frozenset()
        self._render_mix_window(
            project, window.play_start, play_end, out, trim_db=trim, stems=stems
        )
        self._mark_play_cache_used(out)
        return out

    def _render_mix_window(
        self,
        project: EpisodeProject,
        start: float,
        end: float,
        out: Path,
        *,
        trim_db: float,
        stems: frozenset[str] = frozenset(),
    ) -> None:
        """Mix ``project``'s audible tracks over ``[start, end]`` into ``out`` at ``trim_db``.

        Each track's segment renders on a pool worker, which writes only its own files in the
        per-call directory and never takes ``render_lock`` (the file lock is thread-local, so a
        worker would wait on its caller's hold); the mix takes the segments in track order.
        ``project`` is read as given: the live project for the Current side, as the serial render
        did, and the caller's own snapshot for the Suggested side.
        """
        audible = tracks_with_audio(project)
        tracks = [track for track in project.tracks if not track.muted and track.id in audible]
        with tempfile.TemporaryDirectory(dir=out.parent) as directory:

            def render_segment(track: Track) -> tuple[Path, float]:
                segment = Path(directory) / f"{track.id}.wav"
                if track.id in stems:
                    # The premix is built from this stem: cut the window from it, so a stateful
                    # filter (noise reduction, compressor) sounds exactly as it does there. The
                    # stem is rendered before the staging gain, which the mix applies.
                    FFmpegEngine().extract_segment(
                        stem_path(project, track.id), segment, start, end
                    )
                    return segment, track.output_gain_db
                render_window_segment(project, track.id, start, end, segment, self._defaults)
                # A window render carries the staging gain; the fader is the mix's.
                return segment, track.fader_db

            segments = map_in_order(
                tracks,
                render_segment,
                max_workers=self._defaults.get("performance", {}).get("max_workers"),
            )
            if segments:
                render_atomic(
                    out,
                    lambda temporary: FFmpegEngine().mix_tracks(
                        segments, temporary, trim_db=trim_db
                    ),
                )
            else:
                render_atomic(out, lambda temporary: FFmpegEngine().silence(temporary, end - start))
