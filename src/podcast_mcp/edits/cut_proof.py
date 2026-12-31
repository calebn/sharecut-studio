from __future__ import annotations

import copy
import logging
import math
import wave
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.approve_window_log import ApproveTrace
from podcast_mcp.edits.audio_cache import TrackAudioCache, build_track_audio_caches
from podcast_mcp.engines.audio_audit import build_track_rms_caches, has_active_chain
from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.debleed_pipeline import resolve_effective_source_path
from podcast_mcp.engines.level_profile import (
    LevelProfile,
    held_file_profile,
    read_stem_profile,
    recorded_file_profile,
    stem_profile_key,
)
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.pcm_cache import RMS_SAMPLE_RATE, TrackRmsCache, TrackRmsCacheSet
from podcast_mcp.engines.play_audit import (
    read_stem_hash,
    stem_is_fresh,
    stem_path,
    track_render_hash,
)
from podcast_mcp.engines.session_timeline import SessionTimeline, TimelineClipSpan
from podcast_mcp.engines.ungated_audio import held_mono_full
from podcast_mcp.engines.windowed_raw_rms import (
    untouched_recording_spans,
    wav_non_native_info,
    windowed_raw_track_cache,
    windowed_wav_cache,
)
from podcast_mcp.engines.windowed_rms import (
    TimelineWindow,
    WindowedTrackRmsCache,
    windowed_recording_rms_cache,
)
from podcast_mcp.models import EpisodeProject, Track
from podcast_mcp.util.batch_scope import frozen
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.parallel import run_parallel, spare_core_workers
from podcast_mcp.util.project_state import file_revision
from podcast_mcp.util.timebase import TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids, track_audio_path
from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.workspace_paths import source_audio_path as _source_audio_path

_LOG = logging.getLogger(__name__)


def shared_timeline_rms_caches(
    project: EpisodeProject, *, defaults: EffectiveConfig
) -> TrackRmsCacheSet:
    """Timeline stems for every dialogue track, once per read-only proof block.

    This builds on the caller's thread. A tighten pool worker that built a track here would
    wait on the project lock that the thread in ``mutate`` holds (#1471). The batch shares a
    chained track's evidence by content (``track_evidence``), so the next block finds it
    already built.
    """
    tracks = tuple(sorted(dialogue_track_ids(project)))
    active = _ACTIVE_BATCH_BASE.get()
    if active is not None and active._start is project:
        cached = active.timeline_rms_for(tracks, defaults)
        if cached is not None:
            return cached
    built = frozen(
        ("cut_proof_timeline_rms", id(project), tracks),
        lambda: build_track_rms_caches(
            project,
            track_ids=tracks,
            unprocessed=True,
            share_recording_reads=True,
            defaults=defaults,
        ),
        keep=project,
    )
    if active is not None and active._start is project:
        active.remember_timeline_rms(tracks, defaults, built)
    return built


def shared_source_audio_caches(project: EpisodeProject) -> dict[str, TrackAudioCache]:
    """Each dialogue track's raw source audio, once per read-only proof block."""
    tracks = tuple(sorted(dialogue_track_ids(project)))
    active = _ACTIVE_BATCH_BASE.get()
    if active is not None and active._start is project:
        cached = active.source_audio_for(tracks)
        if cached is not None:
            return cached
    built = frozen(
        ("cut_proof_source_audio", id(project), tracks),
        lambda: build_track_audio_caches(project, tracks),
        keep=project,
    )
    if active is not None and active._start is project:
        active.remember_source_audio(tracks, built)
    return built


def _fill_revisions(project: EpisodeProject, track_id: str) -> list[tuple[str, str]]:
    """Path and file revision of each room-tone bed that a mute fill of the track's clips reads."""
    track = project.track_by_id(track_id)
    found: dict[str, str] = {}
    for clip in clips_for_track(project, track_id):
        for region in clip.mute_regions:
            if region.fill is None or track is None:
                continue
            try:
                path = _source_audio_path(
                    project, track, region.fill.source_id, owner=f"clip {clip.id} fill"
                )
                found[str(path)] = repr(file_revision(path))
            except (OSError, ValueError) as exc:  # a missing bed is itself part of the state
                found[f"{clip.id}:{region.fill.source_id}"] = type(exc).__name__
    return sorted(found.items())


def render_state_digest(project: EpisodeProject, *, defaults: EffectiveConfig) -> str:
    """A digest of what determines each dialogue track's render in ``project``; builds no audio.

    It is ``BatchBase.stamp`` of ``project``: the same inputs, read from ``project`` itself.
    """
    curve = str(defaults.get("render", {}).get("crossfade_curve", "tri"))
    parts: list[Any] = [curve]
    for tid in sorted(dialogue_track_ids(project)):
        stem = stem_path(project, tid)
        try:
            revision = repr(file_revision(stem)) if stem.is_file() else None
        except OSError:
            revision = None
        parts.append(
            (
                tid,
                track_render_hash(project, tid, defaults=defaults),
                revision,
                read_stem_hash(project, tid),
                _fill_revisions(project, tid),
            )
        )
    return short_digest(repr(parts))


def _wav_window(
    path: Path, lo: float, hi: float, profile: LevelProfile
) -> WindowedTrackRmsCache | None:
    """``[lo, hi]`` of a non-8 kHz PCM WAV at ``RMS_SAMPLE_RATE``."""
    with open_wav(path) as wf:
        if wf.getframerate() == RMS_SAMPLE_RATE:
            return None
    return windowed_recording_rms_cache(
        path, lo, hi, sample_rate=RMS_SAMPLE_RATE, profile=lambda: profile
    )


def _stem_window(
    path: Path, lo: float, hi: float, record_dir: Path
) -> WindowedTrackRmsCache | None:
    """``[lo, hi]`` of a fresh stem, as a whole read of this file revision holds it.

    ``None`` unless the profile of this revision is already held or recorded in ``record_dir``,
    and the stem is a mono or stereo WAV at another rate than the cache's: a truncated stem at the
    cache's own rate would report the header's length.
    """
    try:
        revision = file_revision(path)
        profile = held_file_profile(path, RMS_SAMPLE_RATE) or read_stem_profile(
            record_dir, path, stem_profile_key(path, RMS_SAMPLE_RATE)
        )
        if profile is None:
            return None
        window = _wav_window(path, lo, hi, profile)
        return window if window is not None and file_revision(path) == revision else None
    except (OSError, EOFError, wave.Error):
        return None


def _resolve_span_paths(
    project: EpisodeProject, track: Track, spans: Sequence[TimelineClipSpan]
) -> list[Path]:
    by_source: dict[str | None, Path] = {}
    paths: list[Path] = []
    for span in spans:
        source_id = span.clip.source_id
        path = by_source.get(source_id)
        if path is None:
            path = by_source[source_id] = resolve_clip_audio_path(project, track, span.clip)
        paths.append(path)
    return paths


def _raw_recording_window(
    project: EpisodeProject, track_id: str, lo: float, hi: float, record_dir: Path
) -> WindowedTrackRmsCache | None:
    """``[lo, hi]`` of a raw track whose recording profile is already held or recorded."""
    track = project.track_by_id(track_id)
    if track is None or track.timeline_empty:
        return None
    try:
        spans = SessionTimeline(project).lane_clip_spans(track_id)
        if not spans:
            path = track_audio_path(project, track_id).resolve()
            profile = recorded_file_profile(path, RMS_SAMPLE_RATE, record_dir=record_dir)
            if profile is None:
                return None
            return windowed_raw_track_cache(
                (), [path], TimelineWindow(lo, hi, {track_id: profile}), profile
            )
        paths = _resolve_span_paths(project, track, spans)
        if len(set(paths)) != 1:
            return None
        path = paths[0]
        profile = recorded_file_profile(path, RMS_SAMPLE_RATE, record_dir=record_dir)
        if profile is None:
            return None
        held = held_mono_full(path, sample_rate=RMS_SAMPLE_RATE)
        if held is not None:
            ok, _ = untouched_recording_spans(
                spans, held.shape[0], sample_rate=RMS_SAMPLE_RATE, require_plain_clips=False
            )
            if not ok:
                return None
            return windowed_raw_track_cache(
                (), [path], TimelineWindow(lo, hi, {track_id: profile}), profile
            )
        info = wav_non_native_info(path, RMS_SAMPLE_RATE)
        if info is None:
            return None
        in_rate, nframes = info
        ok_native, _ = untouched_recording_spans(
            spans, nframes, sample_rate=in_rate, require_plain_clips=False
        )
        if not ok_native:
            return None
        window = windowed_wav_cache(path, lo, hi, profile)
        if window is None:
            return None
        ok_rms, _ = untouched_recording_spans(
            spans, window.total_size, sample_rate=RMS_SAMPLE_RATE, require_plain_clips=False
        )
        return window if ok_rms else None
    except (OSError, EOFError, wave.Error, ValueError):
        return None


def _known_chained_profiles(
    project: EpisodeProject, chained: Sequence[str], record_dir: Path
) -> dict[str, LevelProfile]:
    """Already-recorded unprocessed profiles for chained tracks whose timeline matches one source."""
    profiles: dict[str, LevelProfile] = {}
    ignored_words = IgnoredWordRegions(project)
    timeline = SessionTimeline(project)
    for tid in chained:
        track = project.track_by_id(tid)
        if (
            track is None
            or track.timeline_empty
            or project.volume_envelope_for(tid)
            or track.gate_fill is not None
            or (track.debleed is not None and not track.debleed_disabled)
        ):
            continue
        try:
            spans = timeline.lane_clip_spans(tid)
            if not spans:
                path = track_audio_path(project, tid).resolve()
                if not same_recording(
                    resolve_effective_source_path(project, track, None, path), path
                ):
                    continue
                source_id: str | None = None
            else:
                paths = _resolve_span_paths(project, track, spans)
                if len(set(paths)) != 1:
                    continue
                path = paths[0]
                if any(
                    not same_recording(
                        resolve_effective_source_path(project, track, span.clip, span_path),
                        span_path,
                    )
                    for span, span_path in zip(spans, paths, strict=True)
                ):
                    continue
                held = held_mono_full(path, sample_rate=RMS_SAMPLE_RATE)
                if held is not None:
                    ok, source_id = untouched_recording_spans(
                        spans,
                        held.shape[0],
                        sample_rate=RMS_SAMPLE_RATE,
                        require_plain_clips=True,
                    )
                else:
                    info = wav_non_native_info(path, RMS_SAMPLE_RATE)
                    if info is None:
                        continue
                    in_rate, nframes = info
                    ok, source_id = untouched_recording_spans(
                        spans,
                        nframes,
                        sample_rate=in_rate,
                        require_plain_clips=True,
                    )
                if not ok:
                    continue
            if ignored_words.raw_for_source(tid, source_id):
                continue
            profile = recorded_file_profile(path, RMS_SAMPLE_RATE, record_dir=record_dir)
            if profile is not None:
                profiles[tid] = profile
        except (OSError, EOFError, wave.Error, ValueError):
            continue
    return profiles


class BatchBase:
    """The level profile of each dialogue track before a batch's cuts (#2357), read by every check.

    ``start`` is the project the batch starts from. The profiles are measured on the timeline
    caches of ``start`` the first time a check needs any: from the caches that check builds
    when it is made on ``start`` itself, else from a build of ``start``. A set built after the
    batch applied a cut reports the base profile of each track, in place of one measured from
    its own, shorter samples, so a verdict does not depend on which other cuts of the batch
    were applied before it, and a check on carried caches reads the same profile as one on
    rebuilt caches. The verdict key carries ``stamp``, a digest of the inputs of those profiles
    that builds no audio, so a batch whose checks all reuse a stored verdict builds nothing.
    """

    def __init__(self, start: EpisodeProject) -> None:
        self._start = start
        self._profiles: dict[str, LevelProfile] | None = None
        self._stamp: str | None = None
        self._timeline_rms: tuple[tuple[str, ...], EffectiveConfig, TrackRmsCacheSet] | None = None
        self._source_audio: tuple[tuple[str, ...], dict[str, TrackAudioCache]] | None = None

    def timeline_rms_for(
        self, tracks: tuple[str, ...], defaults: EffectiveConfig
    ) -> TrackRmsCacheSet | None:
        cached = self._timeline_rms
        if cached is not None and cached[0] == tracks and cached[1] == defaults:
            return cached[2]
        return None

    def remember_timeline_rms(
        self, tracks: tuple[str, ...], defaults: EffectiveConfig, built: TrackRmsCacheSet
    ) -> None:
        self._timeline_rms = (tracks, copy.deepcopy(defaults), built)

    def source_audio_for(self, tracks: tuple[str, ...]) -> dict[str, TrackAudioCache] | None:
        cached = self._source_audio
        if cached is not None and cached[0] == tracks:
            return cached[1]
        return None

    def remember_source_audio(
        self, tracks: tuple[str, ...], built: dict[str, TrackAudioCache]
    ) -> None:
        self._source_audio = (tracks, built)

    def profiles(
        self, project: EpisodeProject, built: TrackRmsCacheSet, *, defaults: EffectiveConfig
    ) -> dict[str, LevelProfile]:
        """The base profiles; ``built`` (made from ``project``) is their source for the start."""
        if self._profiles is None:
            source = (
                built
                if project is self._start
                else shared_timeline_rms_caches(self._start, defaults=defaults)
            )
            self._profiles = {tid: cache.profile for tid, cache in source.caches.items()}
        return self._profiles

    def stamp(self, *, defaults: EffectiveConfig) -> str:
        """A digest of what determines each track's base profile, for the verdict key.

        It decodes and builds no audio. A track's timeline samples, and so its profile, are a
        function of its clips (placement, fades, joins, mute regions, ignored words), every file
        they read, its volume envelope, effects chain and gate, the render's crossfade curve, and,
        when its stem is fresh, the stem file. ``track_render_hash`` fingerprints the clips, the
        recordings (path and file revision), the envelope, chain and gate (with the gate fill's
        file stamp). The stamp adds what that hash leaves out: the file revision of each
        room-tone bed a mute fill reads (the hash carries only its source id), the crossfade
        curve, and the stem's file revision and hash sidecar.

        For a gated lane the hash reads the recordings' stream count through a cached probe,
        which runs ffprobe once per file on a cold cache (and on each call while a probe fails).
        Equal digests are equal inputs, so equal profiles, at the stat-based file identity the
        stem freshness check uses (device, inode, size, mtime). A change to any input, such as a
        mute on the track, changes the digest. It covers more than the profile reads (gain, chain
        parameters), which can cost a hit and never a wrong one. The measuring code is versioned
        by ``verdict_cache.SEMANTICS``. It is computed once, at the batch's first check and
        before anything is applied.
        """
        if self._stamp is None:
            self._stamp = render_state_digest(self._start, defaults=defaults)
        return self._stamp

    def adopt(
        self, project: EpisodeProject, built: TrackRmsCacheSet, *, defaults: EffectiveConfig
    ) -> TrackRmsCacheSet:
        """``built`` (made from ``project``) as is for the start, else on the base profiles."""
        profiles = self.profiles(project, built, defaults=defaults)
        if project is self._start:
            return built
        return TrackRmsCacheSet(
            caches={
                tid: cache.with_profile(profiles[tid]) if tid in profiles else cache
                for tid, cache in built.caches.items()
            }
        )


class CarriedTimelineRms:
    """The dialogue tracks' timeline audio, built once for a batch applied from the end backward.

    A cut moves only what plays after it, so a stem built before a later cut was applied is
    still what plays before that cut. A check that reads within ``reach`` of its cut uses the
    carried stems while every applied cut lies beyond that reach. A check that does not reads
    the stretch around its cut from the project as the earlier cuts left it: a chained track
    is evaluated over that stretch only (``WindowedTrackRmsCache``, bit-identical to the whole
    track there) and the other tracks are built whole. A read the stretch
    does not hold raises ``WindowMiss``, and ``whole`` builds every track. A rebuilt set is
    built from the current project but reports each track's profile from the first build (the
    batch base, ``BatchBase``), so carried and rebuilt checks judge loudness by the same
    profile. ``applied`` is told where each kept cut began. ``base`` carries an earlier
    set's batch base over, for a pass of the same batch that resumes partway through. ``trace``
    (the approve window log, #2884) is told each check's route; with none, nothing is recorded.

    With ``one_cut`` (the batch is a single remove), no later cut would reuse a whole build, so
    a check made before one exists reads the stretch of each fresh stem (``_first_window``,
    #6503). That set is not carried, and a miss builds every track as usual.
    """

    def __init__(
        self,
        start: EpisodeProject,
        *,
        base: BatchBase | None = None,
        trace: ApproveTrace | None = None,
        one_cut: bool = False,
    ) -> None:
        self._one_cut = one_cut
        self._caches: TrackRmsCacheSet | None = None
        self._intact_before = math.inf
        self._stems_fresh: tuple[bool, ...] = ()
        self.base = base if base is not None else BatchBase(start)
        self._trace = trace
        if trace is not None:
            trace.new_pass()

    def checking(self, edit_id: str, track_id: str | None) -> None:
        """Name the cut whose checks the next routes belong to, for the trace."""
        if self._trace is not None:
            self._trace.check(edit_id, track_id)

    def caches_for(
        self,
        project: EpisodeProject,
        span: tuple[TimelineSec, TimelineSec],
        *,
        reach: float,
        defaults: EffectiveConfig,
    ) -> TrackRmsCacheSet:
        fresh = self._fresh(project, defaults)
        if self._caches is None:
            if self._one_cut:
                lo, hi = max(0.0, float(span[0]) - reach), float(span[1]) + reach
                served = self._first_window(project, fresh, lo, hi, defaults)
                if served is not None:
                    self._trace_window(project, lo, hi, reach, defaults)
                    return served
            return self._rebuilt(project, fresh, defaults, route="rebuilt")
        if fresh != self._stems_fresh:
            # A stem went stale: its track's loudness now comes from its clips. A chained
            # track never reads its stem, so its carried evidence stands before the first cut.
            if math.isinf(self._intact_before):
                return self._rebuilt(project, fresh, defaults, route="rebuilt")
            self._caches = self._carried_with_current_stems(project, defaults)
            self._stems_fresh = fresh
        if float(span[1]) + reach < self._intact_before:
            if self._trace is not None:
                self._trace.route("carried")
            return self._caches
        lo, hi = float(span[0]) - reach, float(span[1]) + reach
        self._trace_window(project, max(0.0, lo), hi, reach, defaults)
        built = build_track_rms_caches(
            project,
            track_ids=tuple(sorted(dialogue_track_ids(project))),
            unprocessed=True,
            window=TimelineWindow(max(0.0, lo), hi, self._profiles(project, defaults)),
            share_recording_reads=True,
            defaults=defaults,
        )
        return self.base.adopt(project, built, defaults=defaults)

    def whole(self, project: EpisodeProject, *, defaults: EffectiveConfig) -> TrackRmsCacheSet:
        """Every track built whole from the current project, for a check no window served."""
        return self._rebuilt(project, self._fresh(project, defaults), defaults, route="whole")

    def applied(self, timeline_start: float) -> None:
        if self._trace is not None:
            self._trace.applied()
        self._intact_before = min(self._intact_before, timeline_start)

    def _trace_window(
        self,
        project: EpisodeProject,
        lo: float,
        hi: float,
        reach: float,
        defaults: EffectiveConfig,
    ) -> None:
        if self._trace is not None:
            key = self._state_key(project, defaults)
            self._trace.route("windowed", window=(lo, hi), reach=reach, key=key)

    def _first_window(
        self,
        project: EpisodeProject,
        fresh: tuple[bool, ...],
        lo: float,
        hi: float,
        defaults: EffectiveConfig,
    ) -> TrackRmsCacheSet | None:
        """``[lo, hi]`` of every unchained track's stem, beside the chained tracks' evidence.

        All or nothing: a miss reads every stem again, so a set that had read some stem whole
        would read it twice. ``None`` when any unchained track's stem cannot be served.
        """
        tracks = sorted(dialogue_track_ids(project))
        chained = tuple(tid for tid in tracks if has_active_chain(project, tid))
        plain = {tid: ok for tid, ok in zip(tracks, fresh, strict=True) if tid not in chained}
        if not plain and not chained:
            return None
        record_dir = project.artifacts_dir() / "level_profiles"
        chained_profiles = _known_chained_profiles(project, chained, record_dir) if chained else {}
        if not plain and len(chained_profiles) != len(chained):
            return None
        plain_items = list(plain.items())

        def load_plain(item: tuple[str, bool]) -> WindowedTrackRmsCache | None:
            tid, is_fresh = item
            return (
                _stem_window(stem_path(project, tid), lo, hi, record_dir)
                if is_fresh
                else _raw_recording_window(project, tid, lo, hi, record_dir)
            )

        plain_results = (
            run_parallel(
                plain_items,
                load_plain,
                max_workers=spare_core_workers(4, item_count=len(plain_items)),
            )
            if len(plain_items) > 1
            else [load_plain(item) for item in plain_items]
        )
        windows: dict[str, WindowedTrackRmsCache] = {}
        for (tid, _), window in zip(plain_items, plain_results, strict=True):
            if window is None:
                return None
            windows[tid] = window
        caches: dict[str, TrackRmsCache] = dict(windows)
        if chained:
            caches |= build_track_rms_caches(
                project,
                track_ids=chained,
                unprocessed=True,
                window=TimelineWindow(lo, hi, chained_profiles) if chained_profiles else None,
                share_recording_reads=True,
                defaults=defaults,
            ).caches
        built = TrackRmsCacheSet(caches={tid: caches[tid] for tid in tracks if tid in caches})
        return self.base.adopt(project, built, defaults=defaults)

    def _profiles(
        self, project: EpisodeProject, defaults: EffectiveConfig
    ) -> dict[str, LevelProfile]:
        assert self._caches is not None
        return self.base.profiles(project, self._caches, defaults=defaults)

    @staticmethod
    def _state_key(project: EpisodeProject, defaults: EffectiveConfig) -> str | None:
        try:
            return render_state_digest(project, defaults=defaults)
        except Exception:
            _LOG.warning("The approve window log could not build a state key", exc_info=True)
            return None

    @staticmethod
    def _fresh(project: EpisodeProject, defaults: EffectiveConfig) -> tuple[bool, ...]:
        return tuple(
            stem_is_fresh(project, tid, defaults=defaults)
            for tid in sorted(dialogue_track_ids(project))
        )

    def _rebuilt(
        self,
        project: EpisodeProject,
        fresh: tuple[bool, ...],
        defaults: EffectiveConfig,
        *,
        route: str,
    ) -> TrackRmsCacheSet:
        if self._trace is not None:
            self._trace.route(route)
        self._caches = self.base.adopt(
            project, shared_timeline_rms_caches(project, defaults=defaults), defaults=defaults
        )
        self._intact_before = math.inf
        self._stems_fresh = fresh
        return self._caches

    def _carried_with_current_stems(
        self, project: EpisodeProject, defaults: EffectiveConfig
    ) -> TrackRmsCacheSet:
        """The carried caches, each track with no active chain built again from ``project``."""
        assert self._caches is not None
        plain = tuple(
            tid for tid in sorted(dialogue_track_ids(project)) if not has_active_chain(project, tid)
        )
        current = self.base.adopt(
            project,
            build_track_rms_caches(
                project,
                track_ids=plain,
                unprocessed=True,
                share_recording_reads=True,
                defaults=defaults,
            ),
            defaults=defaults,
        ).caches
        # A plain track missing from ``current`` (it has no samples now, or its raw read failed)
        # is absent, as a full rebuild leaves it; its carried stem is not what plays now.
        caches = {
            tid: current[tid] if tid in plain else cache
            for tid, cache in self._caches.caches.items()
            if tid in current or tid not in plain
        }
        return TrackRmsCacheSet(caches=caches)


TimelineRms = CarriedTimelineRms


_ACTIVE_BATCH_BASE: ContextVar[BatchBase | None] = ContextVar("_ACTIVE_BATCH_BASE", default=None)


@contextmanager
def scoped_batch_base(project: EpisodeProject) -> Iterator[BatchBase]:
    """Share one :class:`BatchBase` across a read-only offer-assessment pass on ``project``."""
    base = BatchBase(project)
    token = _ACTIVE_BATCH_BASE.set(base)
    try:
        yield base
    finally:
        _ACTIVE_BATCH_BASE.reset(token)


def base_profile_stamp(
    project: EpisodeProject, timeline: TimelineRms | None, defaults: EffectiveConfig
) -> str | None:
    """The batch-base profile digest a check's verdict key carries; ``None`` if not measurable.

    Every batch (approve, the idle warm, the auto-apply) asks its own ``BatchBase``; a check
    with no batch is a batch of one, whose base is ``project`` itself. The stamp reads the
    project and file stats (and, for a gated lane, a cached ffprobe stream count) and decodes no
    audio; it tolerates what a key tolerates, and with no key the check runs in full.
    """
    active = _ACTIVE_BATCH_BASE.get()
    base = (
        timeline.base
        if timeline is not None
        else (active if active is not None and active._start is project else BatchBase(project))
    )
    try:
        return base.stamp(defaults=defaults)
    except (OSError, ValueError, KeyError):
        return None
