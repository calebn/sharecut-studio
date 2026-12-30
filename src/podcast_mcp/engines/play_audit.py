from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig, mix_peak_ceiling_db
from podcast_mcp.engines import audio_identity as identity
from podcast_mcp.engines import premix_record as _premix
from podcast_mcp.engines.bleed_restore import RESTORE_RENDER_REV
from podcast_mcp.engines.clips_ops import MuteIndex, clips_for_track
from podcast_mcp.engines.ffmpeg import MASTER_SEMANTICS_REV, MIX_SEMANTICS_REV
from podcast_mcp.engines.mastering import MasterTarget
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.play_audit_payload import (
    build_hole_room_tone_identity,
    build_proxy_render_hash,
    build_selected_media_identity,
    build_track_audio_payload,
    clips_with_hole_blend,
    track_render_digest,
)
from podcast_mcp.engines.play_audit_payload import (
    envelope_audio_payload as envelope_audio_payload,
)
from podcast_mcp.engines.timeline_render import RENDER_SEMANTICS_REV
from podcast_mcp.models import Clip, EpisodeProject, Track, TrackRole
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.batch_scope import frozen, frozen_state
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.project_state import FileRevision, file_revision, project_state_lock
from podcast_mcp.util.tracks import dialogue_track_ids, stem_path, tracks_with_audio
from podcast_mcp.util.wav import rendered_wav_is_complete

# Stems are timeline-clock WAVs; tolerate encoder/container rounding.
STEM_DURATION_TOLERANCE_SEC = 0.25


def track_render_hash(project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig) -> str:
    """Fingerprint selected media, edits, clips, and FX baked into a track render.

    Includes ``RENDER_SEMANTICS_REV`` so stems and play segments rendered under
    older renderer rules are treated as stale after a semantics change. Inside a
    :func:`~podcast_mcp.util.batch_scope.frozen_state` block (a cut's read-only proof) a
    repeat call for the same project and track returns the first result.
    """
    return frozen(
        ("track_render_hash", id(project), track_id),
        lambda: _track_render_hash(project, track_id, defaults=defaults),
        keep=project,
    )


_DEFAULT_SHORT_DIGEST = short_digest


def _track_render_hash(project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig) -> str:
    if short_digest is not _DEFAULT_SHORT_DIGEST:
        payload = track_audio_payload(project, track_id, defaults=defaults)
        return short_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))
    return track_render_digest(
        project,
        track_id,
        defaults=defaults,
        render_rev=RENDER_SEMANTICS_REV,
        restore_rev=RESTORE_RENDER_REV,
        hole_room_tone_fn=_hole_room_tone_identity,
        media_identity_fn=_media_identity,
        media_revision_fn=_media_revision,
    )


def _media_identity(
    project: EpisodeProject, track: Track | None, clip: Clip | None = None, *, stable: bool = False
) -> dict[str, Any]:
    tid = track.id if track else None
    sid = clip.source_id if clip is not None else None
    key = ("selected_media_identity", id(project), tid, sid, clip is not None, stable)
    return frozen(
        key, lambda: _selected_media_identity(project, track, clip, stable=stable), keep=project
    )


def track_audio_payload(
    project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig, stable: bool = False
) -> dict[str, Any]:
    """A track's render inputs; ``stable`` drops revisions, edit ids, file stamps and absolute paths."""
    return build_track_audio_payload(
        project,
        track_id,
        defaults=defaults,
        stable=stable,
        render_rev=RENDER_SEMANTICS_REV,
        restore_rev=RESTORE_RENDER_REV,
        hole_room_tone_fn=_hole_room_tone_identity,
        media_identity_fn=_media_identity,
        media_revision_fn=_media_revision,
    )


def _hole_room_tone_identity(
    project: EpisodeProject, track_id: str, *, stable: bool = False
) -> dict[str, Any] | None:
    """The room-tone pool and recorded bed a timing hole of ``track_id`` fills from, None
    when it has neither."""
    return build_hole_room_tone_identity(
        project, track_id, stable=stable, media_revision_fn=_media_revision
    )


def _clips_with_hole_blend(
    project: EpisodeProject, clips: list[Clip], mutes: MuteIndex, defaults: EffectiveConfig
) -> set[str]:
    """Ids of timed clips whose step hole is directly followed by a borrowing blend."""
    return clips_with_hole_blend(project, clips, mutes, defaults)


def _media_revision(path: Path) -> FileRevision | None:
    try:
        return file_revision(path)
    except OSError:
        return None


@dataclass(frozen=True)
class RenderDependencies:
    fingerprint: str
    media: tuple[tuple[Path, FileRevision | None], ...]

    @classmethod
    def capture(
        cls,
        project: EpisodeProject,
        track_id: str,
        paths: tuple[Path, ...] = (),
        *,
        defaults: EffectiveConfig,
    ) -> RenderDependencies:
        media = tuple(
            (path, _media_revision(path))
            for path in sorted(
                {
                    *identity.restore_media_paths(project, track_id, defaults=defaults),
                    *(p.resolve() for p in paths),
                }
            )
        )
        result = cls(_track_render_hash(project, track_id, defaults=defaults), media)
        result.validate(project, track_id, defaults=defaults)
        return result

    def validate(
        self, project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig
    ) -> None:
        if (
            any(_media_revision(path) != revision for path, revision in self.media)
            or _track_render_hash(project, track_id, defaults=defaults) != self.fingerprint
        ):
            raise CodedValueError(
                "Inputs changed during bleed Restore rendering", code="bleed_restore_inputs_changed"
            )


def _selected_media_identity(
    project: EpisodeProject, track: Track | None, clip: Clip | None = None, *, stable: bool = False
) -> dict[str, Any]:
    return build_selected_media_identity(
        project, track, clip, stable=stable, media_revision_fn=_media_revision
    )


def dialogue_render_hashes(project: EpisodeProject, *, defaults: EffectiveConfig) -> dict[str, str]:
    """``track_render_hash`` of every dialogue track (muted too), by id."""
    with frozen_state():
        return {
            tid: track_render_hash(project, tid, defaults=defaults)
            for tid in dialogue_track_ids(project)
        }


def changed_render_hashes(before: Mapping[str, str], after: Mapping[str, str]) -> list[str]:
    """Track ids in ``after`` whose render hash differs from (or is missing in) ``before``."""
    return [tid for tid, h in after.items() if before.get(tid) != h]


def proxy_render_hash(project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig) -> str:
    """16-hex fingerprint of FX source-clock render inputs.

    Includes: source media identity (path name, size, mtime_ns),
    processing chain, and active pre-compression de-bleed artifact.
    Excludes: clips, edit decisions, envelope, gain_db, muted.
    """
    return build_proxy_render_hash(
        project, track_id, defaults=defaults, stamp_fn=file_stamp, digest_fn=short_digest
    )


PREMIX_NAME = "premix.wav"
PREMIX_HASH_NAME = "premix.hash"


def _read_hash(path: Path) -> str | None:
    """A render's hash sidecar, or None when it's missing or empty."""
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


def _write_hash(path: Path, h: str) -> str:
    """Write a hash sidecar atomically, so a reader never sees half of it."""
    write_text_atomic(path, h + "\n")
    return h


def _clear_hash(path: Path) -> None:
    """Delete a hash sidecar, so the render beside it reads as stale."""
    path.unlink(missing_ok=True)


def _hash_sidecar_matches(render: Path, sidecar: Path, expected: str | None) -> bool:
    """The render file exists and its hash sidecar names ``expected`` (a None never matches)."""
    return expected is not None and render.is_file() and _read_hash(sidecar) == expected


def stem_hash_path(project: EpisodeProject, track_id: str) -> Path:
    return project.artifacts_dir() / "tracks" / f"{track_id}.hash"


def read_stem_hash(project: EpisodeProject, track_id: str) -> str | None:
    return _read_hash(stem_hash_path(project, track_id))


def clear_stem_hash(project: EpisodeProject, track_id: str) -> None:
    _clear_hash(stem_hash_path(project, track_id))


def stem_revision(project: EpisodeProject, track_id: str) -> FileRevision | None:
    """The stem's file identity (replaced whole on every publish), or None when missing."""
    try:
        return file_revision(stem_path(project, track_id))
    except FileNotFoundError:
        return None


def publish_stem(
    project: EpisodeProject,
    track_id: str,
    render: Callable[[Path], object],
    *,
    clear_invalidations: bool = True,
    defaults: EffectiveConfig,
) -> Path:
    """Render ``artifacts/tracks/<id>.wav`` from ``project`` and publish it with its hash (#356).

    ``project`` is the snapshot ``render`` reads; the hash is computed from the same one.
    Order: render into a unique sibling temp, drop the old hash, swap the WAV in, write
    the new hash. A hash on disk only ever names the bytes beside it, and a reader holding
    the old file keeps reading it whole. ``engines.history_stale.mark_history_move_stale``
    reads a sidecar without ``render_lock`` and relies on this order; do not reorder it.
    Callers hold ``render_lock`` (worker threads of a holder excepted); that is what keeps
    two publishes of one stem from interleaving.
    """
    track = project.track_by_id(track_id)
    dependencies = (
        RenderDependencies.capture(project, track_id, defaults=defaults)
        if track is not None
        and track.debleed is not None
        and not track.debleed_disabled
        and any(c.bleed_restore for c in clips_for_track(project, track_id))
        else None
    )

    def before_replace() -> None:
        if dependencies is not None:
            dependencies.validate(project, track_id, defaults=defaults)
        clear_stem_hash(project, track_id)

    render_atomic(
        stem_path(project, track_id),
        render,
        before_replace=before_replace,
        reap_partials=True,
    )
    validated = dependencies.fingerprint if dependencies is not None else None
    write_stem_hash(
        project,
        track_id,
        clear_invalidations=clear_invalidations,
        validated_hash=validated,
        defaults=defaults,
    )
    return stem_path(project, track_id)


def write_stem_hash(
    project: EpisodeProject,
    track_id: str,
    *,
    clear_invalidations: bool = True,
    validated_hash: str | None = None,
    defaults: EffectiveConfig,
) -> str:
    """Persist stem content hash; optionally clear diagnostic invalidations.

    When rendering stems in parallel, pass ``clear_invalidations=False`` and
    clear on the main thread after ``run_parallel`` so the cause journal is
    not mutated concurrently.
    """
    h = _write_hash(
        stem_hash_path(project, track_id),
        validated_hash
        if validated_hash is not None
        else track_render_hash(project, track_id, defaults=defaults),
    )
    if clear_invalidations:
        from podcast_mcp.engines.render_invalidations import clear_invalidations_for_tracks

        clear_invalidations_for_tracks(project, [track_id])
    return h


def clear_invalidations_if_current(
    project: EpisodeProject,
    snapshot: EpisodeProject,
    track_id: str,
    *,
    current: EpisodeProject | None = None,
    defaults: EffectiveConfig,
) -> bool:
    """Clear ``project``'s invalidations for ``track_id`` if a stem from ``snapshot`` is current.

    Current means ``track_render_hash`` of ``current`` (default ``project``) equals the
    snapshot's, so an edit made while the stem rendered keeps its cause journal. Returns
    whether the journal changed.
    """
    from podcast_mcp.engines.render_invalidations import clear_invalidations_for_tracks

    reference = current if current is not None else project
    if track_render_hash(reference, track_id, defaults=defaults) != track_render_hash(
        snapshot, track_id, defaults=defaults
    ):
        return False
    before = [(inv.id, tuple(inv.track_ids)) for inv in project.render.invalidations]
    clear_invalidations_for_tracks(project, [track_id])
    return [(inv.id, tuple(inv.track_ids)) for inv in project.render.invalidations] != before


def expected_stem_duration_sec(project: EpisodeProject, track_id: str) -> float | None:
    """Timeline end of the last placed clip (stem length when assemble is correct)."""
    ends = [float(clip.timeline_end) for clip in project.clips if clip.track_id == track_id]
    return max(ends, default=None)


def probe_wav_duration_sec(path: Path) -> float | None:
    """Duration of the WAV at ``path`` in seconds, or None when missing or unreadable.

    Probes through ffprobe, so it reads any encoding a render writes. The header-only
    readers ``services.document.golden_ear._wav_frames_and_rate`` (stdlib ``wave``) and
    ``services.record.landing_drift._wav_duration_s`` (PCM uploads it already validates)
    stay separate on purpose: they avoid a subprocess per file.

    Successful probe metadata is shared through ``media_probe`` per resolved path and
    ``file_revision`` (device, inode, size, mtime). Render status and freshness checks on an
    unchanged stem spawn no ffprobe (#427). Stems, premix and master are swapped in whole
    (``render_atomic``), so a publish always re-probes. Failures are not cached. Every caller
    (stems, premix, master, the ingest WAVs in ``edits/align_acoustic``) must write a new file
    or change its size or mtime: an in-place rewrite that keeps both (possible with coarse
    filesystem timestamps) is unsupported and keeps the old duration. ``duration_sec`` is the
    first audio stream's extent; strict first-audio checks also require it known and
    unestimated.
    """
    info = probe_media(path)
    return float(info.duration_sec) if info is not None else None


def probe_stem_duration_sec(project: EpisodeProject, track_id: str) -> float | None:
    return probe_wav_duration_sec(stem_path(project, track_id))


def _stem_duration_ok(
    project: EpisodeProject,
    track_id: str,
    expected: float | None,
    tolerance_sec: float = STEM_DURATION_TOLERANCE_SEC,
) -> bool:
    if expected is None:
        return True
    actual = probe_stem_duration_sec(project, track_id)
    return actual is not None and actual <= expected + tolerance_sec


def stem_duration_matches_timeline(
    project: EpisodeProject,
    track_id: str,
    *,
    tolerance_sec: float = STEM_DURATION_TOLERANCE_SEC,
) -> bool:
    """True when stem is not longer than the session timeline (wrong timebase).

    Applied edit decisions can shorten a stem before clips are rewritten, so a
    shorter stem is allowed. A stem *longer* than ``timeline_extent`` is the
    classic source-length / wrong-clock failure mode.
    """
    return _stem_duration_ok(
        project, track_id, expected_stem_duration_sec(project, track_id), tolerance_sec
    )


def stem_is_fresh(project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig) -> bool:
    """Hash matches current edit state and stem is not longer than timeline (#2359)."""
    return fresh_stem_hash(project, track_id, defaults=defaults) is not None


def fresh_stem_hash(
    project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig
) -> str | None:
    """Return the current stem hash so a reader can validate it again after extraction."""
    stem = stem_path(project, track_id)
    if not stem.is_file():
        return None
    duration_error: Exception | None = None
    try:
        if not stem_duration_matches_timeline(project, track_id):
            return None
    except Exception as exc:
        # The old order reached the duration check only after a hash match: a stale stem
        # answers False, a fresh one raises.
        duration_error = exc
    stored = read_stem_hash(project, track_id)
    if stored != track_render_hash(project, track_id, defaults=defaults):
        return None
    if duration_error is not None:
        raise duration_error
    return stored


def stem_hash_matches(project: EpisodeProject, track_id: str, render_hash: str) -> bool:
    """The stem WAV exists and its hash sidecar names ``render_hash``."""
    return _hash_sidecar_matches(
        stem_path(project, track_id), stem_hash_path(project, track_id), render_hash
    )


@dataclass(frozen=True)
class StemFingerprint:
    """What a track's stem must match to be fresh, read without copying the project (#358)."""

    render_hash: str
    expected_duration_sec: float | None


def stem_fingerprint(
    project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig
) -> StemFingerprint:
    """``track_render_hash`` and the expected stem length, read together under the state lock.

    Costs what this track's clips, edits, FX and transcript words cost, not a deep copy
    of the project (transcripts of other tracks, history). A mutation cannot tear it.
    Callers may already hold ``project_state_lock`` (the stem step reads every track's
    fingerprint and the file revision in one hold): this relies on it being an ``RLock``;
    a non-reentrant lock would deadlock them.
    """
    with project_state_lock(project):
        return StemFingerprint(
            track_render_hash(project, track_id, defaults=defaults),
            expected_stem_duration_sec(project, track_id),
        )


def stem_matches(project: EpisodeProject, track_id: str, fingerprint: StemFingerprint) -> bool:
    """``stem_is_fresh`` against ``fingerprint`` instead of the live project.

    Reads only files: the stem, its hash sidecar, and its (cached) probed duration.
    """
    if not stem_hash_matches(project, track_id, fingerprint.render_hash):
        return False
    return _stem_duration_ok(project, track_id, fingerprint.expected_duration_sec)


def mix_gains(project: EpisodeProject) -> dict[str, float]:
    """The tracks the mix step mixes (audible, not muted) and each one's output gain."""
    audible = tracks_with_audio(project)
    return {t.id: t.output_gain_db for t in project.tracks if t.id in audible and not t.muted}


def _effective_ceiling_db(defaults: EffectiveConfig, peak_ceiling_db: float | None) -> float:
    if peak_ceiling_db is None:
        return mix_peak_ceiling_db(defaults=defaults)
    return float(peak_ceiling_db)


def mix_render_hash(
    gains: Mapping[str, float], peak_ceiling_db: float | None = None, *, defaults: EffectiveConfig
) -> str:
    """Fingerprint a mix: which tracks, at what output gain, in any order.

    Stem audio is covered by each stem's own hash and the premix-vs-stem mtime
    check. The mix step adds only this, so a volume or mute change stales the
    premix without staling any stem. Includes ``MIX_SEMANTICS_REV``, so premixes
    made under older summing or peak-measurement rules re-mix once. Also includes
    the premix true-peak ceiling (None reads the configured default), so changing
    ``mix.premix_peak_ceiling_db`` re-mixes.
    """
    ceiling = _effective_ceiling_db(defaults, peak_ceiling_db)
    payload = {
        "mix_rev": MIX_SEMANTICS_REV,
        "peak_ceiling_db": round(ceiling, 2),
        "gains": sorted((track_id, round(float(gain), 4)) for track_id, gain in gains.items()),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return short_digest(raw)


def premix_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / PREMIX_NAME


def premix_hash_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / PREMIX_HASH_NAME


def read_premix_hash(project: EpisodeProject) -> str | None:
    return _premix.read_premix_record(premix_hash_path(project)).mix_hash


def read_premix_ceiling_db(project: EpisodeProject) -> float | None:
    """The true-peak ceiling ``premix.wav`` was mixed under, or None when not recorded."""
    return _premix.read_premix_record(premix_hash_path(project)).ceiling_db


def read_premix_trim_db(project: EpisodeProject) -> float | None:
    """The headroom trim ``premix.wav`` was mixed at, or None when not recorded."""
    return _premix.read_premix_record(premix_hash_path(project)).trim_db


def _mixed_other_stems(project: EpisodeProject, defaults: EffectiveConfig) -> bool:
    """Whether the tracks play other stems now than ``premix.wav`` holds; no if not recorded."""
    recorded = _premix.read_premix_record(premix_hash_path(project)).stems
    if recorded is None:
        return False
    now = {tid: track_render_hash(project, tid, defaults=defaults) for tid in mix_gains(project)}
    return recorded != _premix.stems_digest(now)


def write_premix_hash(
    project: EpisodeProject,
    gains: Mapping[str, float],
    *,
    trim_db: float | None,
    peak_ceiling_db: float | None = None,
    defaults: EffectiveConfig,
) -> str:
    """Record the mix ``premix.wav`` was just mixed from (``track id -> gain``).

    The sidecar holds the mix hash, then the peak ceiling it was mixed under, so a
    caller without the run's config can still judge the premix (``premix_stale_vs_mix``),
    then the headroom trim the whole mix got, so a window mixed from segments plays at
    the premix's level, then which stems it played, so the premix can still be judged
    after a replay has dropped one of them. ``trim_db`` is None when the mix's true peak was not measured
    (it mixed untrimmed); no trim is recorded, so the premix is never reused.
    """
    ceiling = _effective_ceiling_db(defaults, peak_ceiling_db)
    h = mix_render_hash(gains, ceiling, defaults=defaults)
    stems = {tid: digest for tid in gains if (digest := read_stem_hash(project, tid))}
    played = _premix.stems_digest(stems) if len(stems) == len(gains) else None
    record = _premix.PremixRecord(h, round(ceiling, 2), trim_db, played)
    _premix.write_premix_record(premix_hash_path(project), record)
    return h


def clear_premix_hash(project: EpisodeProject) -> None:
    _clear_hash(premix_hash_path(project))


def premix_stale_vs_mix(project: EpisodeProject, defaults: EffectiveConfig) -> bool:
    """True when saved mix settings or unhashed segment lanes make ``premix.wav`` stale.

    Hashless premixes are stale if muted, non-0 dB, or a media-less non-dialogue lane.
    """
    if not premix_path(project).is_file():
        return False
    if (stored := read_premix_hash(project)) is None:
        audible = tracks_with_audio(project)
        return any(
            t.fader_db or t.muted or (t.media is None and t.role != TrackRole.DIALOGUE)
            for t in project.tracks
            if t.id in audible
        )
    return stored != mix_render_hash(
        mix_gains(project), mix_peak_ceiling_db(defaults), defaults=defaults
    )


def _mtime(path: Path) -> float | None:
    """A file's mtime, or None when it's missing (or swapped out mid-check)."""
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return None


def _stem_newer_than(project: EpisodeProject, track_id: str, premix_mtime: float) -> bool | None:
    """Whether a track's stem was rendered after the premix, or None when it's missing."""
    stem_mtime = _mtime(stem_path(project, track_id))
    if stem_mtime is None:
        return None
    return stem_mtime > premix_mtime


def stem_blocks_premix_reuse(project: EpisodeProject, track_id: str) -> bool:
    """Whether a stem is missing or was written at or after ``premix.wav``."""
    stem_mtime, premix_mtime = _mtime(stem_path(project, track_id)), _mtime(premix_path(project))
    return stem_mtime is None or premix_mtime is None or stem_mtime >= premix_mtime


def premix_stale_vs_stems(project: EpisodeProject) -> bool:
    """True when a stem the mix plays was rendered after ``premix.wav``."""
    premix_mtime = _mtime(premix_path(project))
    if premix_mtime is None:
        return False
    return any(_stem_newer_than(project, tid, premix_mtime) for tid in mix_gains(project))


def premix_is_stale(project: EpisodeProject, defaults: EffectiveConfig) -> bool:
    """True when ``premix.wav`` no longer matches what the mix would play now.

    Covers the saved mix (volume, mute), a stem rendered after the premix, and a
    rendered stem the mix plays that's behind its media, edits, clips, or FX, in one pass
    over all included stems. A missing stem is judged by what the mix recorded, and is
    unknown rather than stale when it recorded nothing. No premix is not stale: callers
    check that it exists. ``defaults`` works as in
    ``premix_stale_vs_mix``.
    """
    premix_mtime = _mtime(premix_path(project))
    if premix_mtime is None:
        return False
    if not rendered_wav_is_complete(premix_path(project)) or premix_stale_vs_mix(project, defaults):
        return True
    a_stem_is_gone = False
    for tid in mix_gains(project):
        newer = _stem_newer_than(project, tid, premix_mtime)
        if newer is None:
            a_stem_is_gone = True
        elif newer or not stem_is_fresh(project, tid, defaults=defaults):
            return True
    return a_stem_is_gone and _mixed_other_stems(project, defaults)


MASTERED_NAME = "mastered.wav"
MASTERED_HASH_NAME = "mastered.hash"


def mastered_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / MASTERED_NAME


def mastered_hash_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / MASTERED_HASH_NAME


def master_source_hash(project: EpisodeProject) -> str | None:
    """Fingerprint the premix a master is built from, or None with no premix.

    Every mix swaps ``premix.wav`` in whole, so its size and mtime move with
    each one; the mix hash adds which tracks it played and at what gain.
    """
    try:
        stamp = file_stamp(premix_path(project))
    except FileNotFoundError:
        return None
    payload = {"mix": read_premix_hash(project), "size": stamp.size, "mtime_ns": stamp.mtime_ns}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return short_digest(raw)


def master_fingerprint(project: EpisodeProject, target: MasterTarget) -> str | None:
    """Fingerprint everything the master is built from, or None with no premix.

    The premix (``master_source_hash``), the ``master.*`` settings that change the
    audio (``target``) and ``MASTER_SEMANTICS_REV``. The one place that decides whether
    ``mastered.wav`` is current.
    """
    source = master_source_hash(project)
    if source is None:
        return None
    return short_digest(f"{MASTER_SEMANTICS_REV}\n{source}\n{target.to_json()}")


def _mastered_sidecar(project: EpisodeProject) -> list[str]:
    """``mastered.hash`` split into ``[fingerprint, the target it was mastered at]``."""
    raw = _read_hash(mastered_hash_path(project))
    return raw.split() if raw else []


def read_mastered_hash(project: EpisodeProject) -> str | None:
    parts = _mastered_sidecar(project)
    return parts[0] if parts else None


def read_mastered_target(project: EpisodeProject) -> MasterTarget | None:
    """The ``master.*`` settings ``mastered.wav`` was mastered at, or None when not recorded."""
    parts = _mastered_sidecar(project)
    return MasterTarget.from_json(parts[1]) if len(parts) > 1 else None


def clear_mastered_hash(project: EpisodeProject) -> None:
    _clear_hash(mastered_hash_path(project))


def write_mastered_hash(
    project: EpisodeProject, target: MasterTarget, fingerprint: str | None
) -> str | None:
    """Record what ``mastered.wav`` was mastered from, and at which ``target``.

    ``fingerprint`` is ``master_fingerprint(project, target)`` captured before
    mastering. If the premix changed since (a Refresh while loudnorm ran), nothing is
    recorded, so the master stays stale instead of vouching for a premix it never read.
    """
    if fingerprint is None or master_fingerprint(project, target) != fingerprint:
        clear_mastered_hash(project)
        return None
    _write_hash(mastered_hash_path(project), f"{fingerprint}\n{target.to_json()}")
    return fingerprint


def mastered_is_fresh(project: EpisodeProject, target: MasterTarget | None = None) -> bool:
    """True when ``mastered.wav`` was mastered from the current ``premix.wav`` at ``target``.

    ``target`` is the ``master.*`` config the next master would use. With None (review
    publish, loudness check: no run config at hand) the target recorded in
    ``mastered.hash`` is used, so only the premix is judged, as ``premix_stale_vs_mix``
    does with the recorded ceiling.

    A master with no hash (mastered before it existed, or whose last master
    failed) is stale: export re-masters it, and publishing refuses it until then
    while ``premix.wav`` exists (with no premix, publish ships ``mastered.wav``).
    """
    target = target or read_mastered_target(project)
    if target is None or not mastered_path(project).is_file():
        return False
    fingerprint = master_fingerprint(project, target)
    return (
        fingerprint is not None
        and read_mastered_hash(project) == fingerprint
        and rendered_wav_is_complete(mastered_path(project))
    )
