"""Lightweight range / stem bounce to ``export/bounces/`` (no master QC)."""

from __future__ import annotations

import logging
import math
import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import count
from pathlib import Path

from podcast_mcp.config.defaults import EffectiveConfig, mix_peak_ceiling_db
from podcast_mcp.edits.range_target import resolve_range, selected_ranges
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.mix import logged_headroom_trim_db, shared_rate
from podcast_mcp.engines.play_audit import mix_gains
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.export.audio import (
    AUDIO_EXPORT_MEDIA,
    EXPORT_PRESETS,
    ExportFormatSpec,
    can_write_format,
    require_preset_encoder,
    specs_from_extensions,
    write_audio_formats,
)
from podcast_mcp.export.names import BOUNCES_DIRNAME, sanitize_export_stem
from podcast_mcp.feed.audio_tags import audio_tags
from podcast_mcp.models import EpisodeProject, Track, TrackRole
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.pipeline.helpers import ffmpeg
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.range_audio import append_range_gap
from podcast_mcp.services.media.restore_on_demand import restore_freed
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import raise_if_cancel_requested, resolve_progress_task
from podcast_mcp.util.project_state import RenderBusyError, snapshot_project
from podcast_mcp.util.tracks import tracks_with_audio

log = logging.getLogger(__name__)

BOUNCE_CANCELLED = "Bounce cancelled"


@dataclass(frozen=True)
class BounceRequest:
    """Shared bounce params for GUI, CLI, and MCP."""

    track_ids: list[str] | None = None
    start_s: float | None = None
    end_s: float | None = None
    formats: list[str] | None = None
    exact_range: ExactRangeTarget | None = None


_BOUNCEABLE_ROLES = (
    TrackRole.DIALOGUE,
    TrackRole.MUSIC,
    TrackRole.INTRO,
    TrackRole.OUTRO,
    TrackRole.SFX,
)


def _slug(parts: list[str]) -> str:
    raw = "_".join(p for p in parts if p)
    return sanitize_export_stem(raw, fallback="bounce", replacement="-", ascii_only=True)


def _bounceable_tracks(project: EpisodeProject, wanted: set[str] | None) -> list[Track]:
    tracks: list[Track] = []
    audible = tracks_with_audio(project)
    for track in project.tracks:
        if wanted is not None and track.id not in wanted:
            continue
        if wanted is None and track.muted:
            continue
        if track.role not in _BOUNCEABLE_ROLES or track.id not in audible:
            continue
        tracks.append(track)
    return tracks


def _render_private_stems(
    project: EpisodeProject,
    tracks: list[Track],
    stem_dir: Path,
    *,
    defaults: EffectiveConfig,
    eng: FFmpegEngine,
    on_stem: Callable[[str, int, int], None] | None = None,
) -> list[tuple[Path, float]]:
    """Render bounce stems into ``stem_dir`` — never touch shared ``artifacts/tracks/``.

    Deliberately not ``publish_stem`` / ``render_lock``: these stems are private to this
    bounce (no ``.hash``, no other reader or writer), so the #356/#482 publish rules for
    the shared stem cache do not apply. Never point ``stem_dir`` at ``artifacts/tracks``.
    """
    stem_dir.mkdir(parents=True, exist_ok=True)

    def render_one(track: Track) -> tuple[str, Path, float]:
        out = stem_dir / f"{track.id}.wav"
        eng.render_dialogue_track(project, track, out, defaults)
        return track.id, out, float(track.output_gain_db)

    max_workers = defaults.get("performance", {}).get("max_workers")
    rendered: dict[str, tuple[Path, float]] = {}
    n = len(tracks)
    for done, (tid, path, gain) in enumerate(
        run_parallel(tracks, render_one, max_workers=max_workers),
        start=1,
    ):
        rendered[tid] = (path, gain)
        if on_stem is not None:
            on_stem(tid, done, n)
    return [rendered[t.id] for t in tracks if t.id in rendered]


def _episode_trim_db(ws: ProjectWorkspace, tracks: list[Track]) -> float:
    """The trim the episode's mix gets, or 0 for a bounce of all it plays, which needs its own."""
    from podcast_mcp.services.document import PlayService

    if {track.id for track in tracks} == set(mix_gains(ws.project)):
        return 0.0
    try:
        return PlayService(ws).mix_trim_db()
    except (CalledProcessError, OSError, RenderBusyError, ValueError):
        # Another track that can't be rendered now must not stop this bounce.
        log.warning("bounce at its own level: the episode's was not measured", exc_info=True)
        return 0.0


def _mix_bounce(
    episode_trim_db: float,
    mix_inputs: list[tuple[Path, float]],
    mixed: Path,
    defaults: EffectiveConfig,
    eng: FFmpegEngine,
) -> None:
    """Mix the stems at the trim the episode's mix gets, or lower where they would clip.

    A trim of its own per bounce would change how loud the tracks are beside each other when
    they are bounced one at a time.
    """
    ceiling = mix_peak_ceiling_db(defaults)
    peak = eng.mix_peak_db(mix_inputs, ceiling)
    trim = min(logged_headroom_trim_db(peak, ceiling), episode_trim_db)
    safety = ceiling if peak is None else None
    eng.mix_tracks(mix_inputs, mixed, trim_db=trim, safety_ceiling_db=safety)


def _at_episode_rate(
    project: EpisodeProject, tracks: list[Track], specs: list[ExportFormatSpec]
) -> list[ExportFormatSpec]:
    """*specs* at the sample rate of the episode, so tracks bounced one at a time have the same.

    A bounce of some tracks is mixed at the rate of their own recordings.
    """
    in_episode = {t.id for t in (*_bounceable_tracks(project, None), *tracks)}
    played = {c.source_id for c in project.clips if c.track_id in in_episode and c.source_id}
    rates = {t.id: t.media.sample_rate for t in project.tracks if t.id in in_episode and t.media}
    rates |= {s.id: s.sample_rate for s in project.sources if s.id in played}
    known = [rate for rate in rates.values() if rate]
    if len(set(known)) < 2:
        return specs
    rate = shared_rate(known)
    return [
        replace(
            spec, codec=spec.codec or ("pcm_s16le" if spec.ext == "wav" else None), sample_rate=rate
        )
        if spec.sample_rate is None and spec.ext != "opus"  # it plays at 48 kHz always
        else spec
        for spec in specs
    ]


def _fill_to(eng: FFmpegEngine, mixed: Path, end_sec: float, scratch: Path) -> None:
    """Silence after the last clip up to ``end_sec``, so a range is as long as it was asked."""
    if eng.probe(mixed).require_duration_sec() < end_sec - 1e-3:
        filled = eng.pad_end_silence(mixed, scratch / "filled.wav", end_sec)
        filled.replace(mixed)


def _claim_stem(out_dir: Path, stem: str) -> tuple[str, Path]:
    """``stem``, numbered when a bounce of the same second has it, and its scratch folder.

    Making the folder is the claim, so two bounces at once never share one.
    """
    for number in count(1):
        name = stem if number == 1 else f"{stem}-{number}"
        scratch = out_dir / f".{name}.stems"
        if any(path.stem == name for path in out_dir.iterdir()):
            continue
        try:
            scratch.mkdir()
        except FileExistsError:
            continue
        return name, scratch
    raise AssertionError("count() never ends")


def _writable_specs(formats: list[str] | None) -> list[ExportFormatSpec]:
    """The specs of *formats*, after one that FFmpeg can't write is refused by name.

    Any other extension than those of an export is tried on a moment of silence, since each
    FFmpeg build has its own.
    """
    specs = specs_from_extensions(formats)
    unwritable = []
    for spec in specs:
        if spec.ext in EXPORT_PRESETS:
            require_preset_encoder(ffmpeg(), spec)
        elif spec.ext not in AUDIO_EXPORT_MEDIA and not can_write_format(ffmpeg(), spec):
            unwritable.append(spec.ext)
    if unwritable:
        raise CodedValueError(
            f"ShareCut can't write {', '.join(unwritable)}. Choose from: "
            f"{', '.join(AUDIO_EXPORT_MEDIA)}.",
            code="bounce_format_unknown",
        )
    return specs


class BounceService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    def validate(self, req: BounceRequest | None = None) -> None:
        """Raise ``ValueError`` when the request cannot bounce."""
        req = req or BounceRequest()
        _writable_specs(req.formats)
        self._tracks(req)

    def _tracks(self, req: BounceRequest) -> list[Track]:
        project = self.ws.project
        if any(at is not None and not 0 <= at < math.inf for at in (req.start_s, req.end_s)):
            raise CodedValueError(
                "The range can't start or end before the show does. Use seconds from 0 up.",
                code="bounce_range_invalid",
            )
        if req.start_s is not None and req.end_s is not None and req.end_s <= req.start_s:
            raise CodedValueError("end_s must be greater than start_s", code="bounce_range_invalid")

        if req.exact_range is not None:
            if req.track_ids is not None or req.start_s is not None or req.end_s is not None:
                raise CodedValueError(
                    "Exact range cannot be combined with track_ids or start/end",
                    code="bounce_range_conflict",
                )
            resolve_range(project, *selected_ranges(project, [req.exact_range]))
        ids = req.exact_range.track_ids if req.exact_range is not None else req.track_ids
        wanted = set(ids) if ids is not None else None
        if wanted is not None:
            unknown = wanted - {t.id for t in project.tracks}
            if unknown:
                raise CodedValueError(
                    f"unknown track_ids: {sorted(unknown)}", code="bounce_tracks_unknown"
                )

        tracks = _bounceable_tracks(project, wanted)
        if not tracks:
            if wanted is None and _bounceable_tracks(project, {t.id for t in project.tracks}):
                raise CodedValueError(
                    "every track is muted in the mix; unmute one, or name the tracks to bounce",
                    code="bounce_all_tracks_muted",
                )
            raise CodedValueError(
                "no bounceable tracks (missing media or empty selection)", code="bounce_no_tracks"
            )
        return tracks

    def bounce(
        self,
        req: BounceRequest | None = None,
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> list[Path]:
        req = req or BounceRequest()
        specs = _writable_specs(req.formats)
        restore_freed(self.ws, cancel_check=cancel_check)
        with self.ws.transaction():
            tracks = self._tracks(req)
            project = snapshot_project(self.ws.project)
        tracks = [t for t in project.tracks if t.id in {track.id for track in tracks}]

        raise_if_cancel_requested(cancel_check, BOUNCE_CANCELLED)

        out_dir = project.export_dir() / BOUNCES_DIRNAME
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        stem_label = _slug(
            [
                project.name,
                "bounce",
                "-".join(t.id for t in tracks[:4]),
                stamp,
            ]
        )
        defaults = self.ws.effective_config()
        tags = audio_tags(project)
        eng = ffmpeg()
        stem_label, stem_dir = _claim_stem(out_dir, stem_label)
        mixed = out_dir / f".{stem_label}.mix.wav"
        trimmed: Path | None = None
        formats = [spec.ext for spec in specs]
        with resolve_progress_task(
            "bounce",
            "Bouncing stems",
            total=max(1, len(tracks) + 2 + len(formats)),
            prefer_parent=True,
        ) as prog:
            try:
                prog.set_phase("render_stems", f"Rendering {len(tracks)} stems…")
                mix_inputs = _render_private_stems(
                    project,
                    tracks,
                    stem_dir,
                    defaults=defaults,
                    eng=eng,
                    on_stem=lambda tid, done, n: prog.advance(
                        1, message=f"Stem {tid} ({done}/{n})"
                    ),
                )
                if not mix_inputs:
                    raise CodedValueError(
                        "no bounceable tracks (missing media or empty selection)",
                        code="bounce_no_tracks",
                    )
                raise_if_cancel_requested(cancel_check, BOUNCE_CANCELLED)

                prog.set_phase("mix", "Mixing bounce…")
                _mix_bounce(_episode_trim_db(self.ws, tracks), mix_inputs, mixed, defaults, eng)
                prog.advance(1, message="Mix ready")
                raise_if_cancel_requested(cancel_check, BOUNCE_CANCELLED)
                source = mixed
                if req.exact_range is not None:
                    prog.set_phase("trim", "Preparing selected intervals…")
                    _fill_to(eng, mixed, max(i.end for i in req.exact_range.intervals), stem_dir)
                    parts: list[Path] = []
                    for index, interval in enumerate(req.exact_range.intervals):
                        raise_if_cancel_requested(cancel_check, BOUNCE_CANCELLED)
                        append_range_gap(eng, parts, stem_dir, index, req.exact_range.intervals)
                        part = stem_dir / f"range-{index}.wav"
                        eng.extract_segment(mixed, part, interval.start, interval.end)
                        parts.append(part)
                    trimmed = out_dir / f".{stem_label}.trim.wav"
                    eng.join_audio_parts(parts, trimmed)
                    source = trimmed
                else:
                    start = float(req.start_s) if req.start_s is not None else 0.0
                    mixed_dur = eng.probe(mixed).require_duration_sec()
                    extent = float(timeline_duration_sec(project) or 0.0) or mixed_dur
                    if req.end_s is not None or start >= mixed_dur:
                        asked = extent if req.end_s is None else float(req.end_s)
                        end = min(asked, max(extent, mixed_dur))
                        _fill_to(eng, mixed, end, stem_dir)
                        mixed_dur = max(mixed_dur, end)
                    else:
                        end = min(extent, mixed_dur)
                    needs_trim = start > 1e-3 or end < mixed_dur - 1e-3
                    if needs_trim:
                        if end <= start:
                            raise CodedValueError(
                                f"The range starts at {start:g} s, and the show ends at {end:g} s.",
                                code="bounce_range_invalid",
                            )
                        prog.set_phase("trim", "Trimming bounce range…")
                        trimmed = out_dir / f".{stem_label}.trim.wav"
                        eng.extract_segment(mixed, trimmed, start, end)
                        source = trimmed
                prog.advance(1, message="Range ready")
                raise_if_cancel_requested(cancel_check, BOUNCE_CANCELLED)

                prog.set_phase("encode", f"Writing {', '.join(formats)}…")
                written = write_audio_formats(
                    eng,
                    source,
                    out_dir / stem_label,
                    _at_episode_rate(project, tracks, specs),
                    metadata={**tags, "title": f"{tags['title']} bounce"},
                    cancel_check=cancel_check,
                )
                prog.advance(len(formats), message="Bounce complete")
                return written
            finally:
                mixed.unlink(missing_ok=True)
                if trimmed is not None:
                    trimmed.unlink(missing_ok=True)
                shutil.rmtree(stem_dir, ignore_errors=True)
