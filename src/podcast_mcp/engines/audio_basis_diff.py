"""Source-term diffing and per-track summaries built on top of ``audio_basis``."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig, mix_peak_ceiling_db
from podcast_mcp.engines.audio_identity import _workspace_relative
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.play_audit import mix_gains, track_audio_payload
from podcast_mcp.engines.ranges import (
    SPAN_EPS_S,
    clamp_spans,
    merge_timeline_ranges,
    subtract_ranges_from_intervals,
)
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.tracks import recording_audio_path

BASIS_SNAPSHOT_VERSION = 1
_ROUND_DECIMALS = 4
_MAX_SUMMARY_INTERVALS = 3


class ChangedBand(TypedDict):
    """One human- and machine-readable unit of change since an episode approval."""

    track_id: str
    track_label: str
    kind: Literal["audio", "level_fx", "timing"]
    source_id: str | None
    source: str | None
    source_intervals: list[list[float]]
    summary: str


def _canon_digest(payload: Any) -> str:
    return short_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def _canonical_source(project: EpisodeProject, track: Track | None, clip: Clip) -> str | None:
    tid = track.id if track is not None else clip.track_id
    src = project.source_by_id(clip.source_id) if clip.source_id else None
    raw_path: str | None = None
    if src is not None and src.path:
        raw_path = src.path
    elif track is not None and track.media is not None and track.media.path:
        raw_path = track.media.path
    if raw_path is None:
        try:
            resolved = recording_audio_path(project, tid, clip.source_id, from_project=True)
            return _workspace_relative(project, resolved)
        except (ValueError, KeyError, OSError):
            return clip.source_id
    candidate = Path(raw_path)
    target = candidate if candidate.is_absolute() else (project.workspace_path() / candidate)
    return _workspace_relative(project, target)


def _audible_source_intervals(
    project: EpisodeProject,
    track: Track | None,
    clips: Sequence[Clip],
    ignored_lookup: IgnoredWordRegions,
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str | None, str | None], list[tuple[float, float]]] = {}
    for clip in clips:
        key = (clip.source_id, _canonical_source(project, track, clip))
        span = [(float(clip.source_start), float(clip.source_end))]
        mutes = [(float(r.start_s), float(r.end_s)) for r in clip.mute_regions]
        ignored = [(float(r.start_s), float(r.end_s)) for r in ignored_lookup.for_clip(clip)]
        removes = clamp_spans([*mutes, *ignored], clip.source_start, clip.source_end)
        surviving = subtract_ranges_from_intervals(span, removes) if removes else span
        grouped.setdefault(key, []).extend(surviving)

    entries: list[dict[str, Any]] = []
    for (source_id, source), raw_spans in sorted(
        grouped.items(),
        key=lambda item: (str(item[0][1] or ""), str(item[0][0] or "")),
    ):
        merged = merge_timeline_ranges(raw_spans)
        rounded = [[round(lo, _ROUND_DECIMALS), round(hi, _ROUND_DECIMALS)] for lo, hi in merged]
        if rounded:
            entries.append({"source_id": source_id, "source": source, "intervals": rounded})
    return entries


def _relative_clip_signature(
    clips: Sequence[Clip], stable_clips: Sequence[Mapping[str, Any]]
) -> str:
    """Clip-intrinsic render signature, insensitive to timeline_start or upstream cut gap shifts."""
    items: list[dict[str, Any]] = []
    for _clip, payload in zip(clips, stable_clips, strict=False):
        stripped = {
            k: v
            for k, v in payload.items()
            if k
            not in {"timeline_start", "source_start", "source_end", "mute_regions", "ignored_words"}
        }
        items.append(stripped)
    return _canon_digest(items)


def _absolute_clip_signature(clips: Sequence[Clip]) -> str:
    return _canon_digest(
        [
            {
                "source_id": c.source_id,
                "source_start": round(float(c.source_start), _ROUND_DECIMALS),
                "source_end": round(float(c.source_end), _ROUND_DECIMALS),
                "timeline_start": round(float(c.timeline_start), _ROUND_DECIMALS),
            }
            for c in clips
        ]
    )


def _track_entry(
    project: EpisodeProject,
    track: Track,
    *,
    defaults: EffectiveConfig,
    audible_gains: Mapping[str, float],
    ignored_lookup: IgnoredWordRegions,
    peak_ceiling_db: float,
) -> dict[str, Any]:
    label = track.label.strip() or track.id
    is_audible = track.id in audible_gains
    if not is_audible:
        return {
            "label": label,
            "audible": False,
            "settings_digest": _canon_digest({"audible": False}),
            "clips_rel_sig": _canon_digest([]),
            "clips_abs_sig": _canon_digest([]),
            "sources": [],
        }
    full_payload = track_audio_payload(project, track.id, defaults=defaults, stable=True)
    stable_clips = list(full_payload.get("clips") or [])
    track_clips = clips_for_track(project, track.id)
    settings_payload = {
        **{k: v for k, v in full_payload.items() if k != "clips"},
        "audible": True,
        "output_gain_db": round(float(audible_gains[track.id]), 4),
        "peak_ceiling_db": peak_ceiling_db,
    }
    return {
        "label": label,
        "audible": True,
        "settings_digest": _canon_digest(settings_payload),
        "clips_rel_sig": _relative_clip_signature(track_clips, stable_clips),
        "clips_abs_sig": _absolute_clip_signature(track_clips),
        "sources": _audible_source_intervals(project, track, track_clips, ignored_lookup),
    }


def capture_audio_basis_snapshot(
    project: EpisodeProject, *, defaults: EffectiveConfig
) -> dict[str, Any]:
    """Capture compact per-track digests and source-clock intervals for changed-band diffs."""
    gains = mix_gains(project)
    ceiling = round(mix_peak_ceiling_db(defaults=defaults), 2)
    ignored_lookup = IgnoredWordRegions(project)
    tracks = {
        tr.id: _track_entry(
            project,
            tr,
            defaults=defaults,
            audible_gains=gains,
            ignored_lookup=ignored_lookup,
            peak_ceiling_db=ceiling,
        )
        for tr in project.timeline.tracks
    }
    return {
        "v": BASIS_SNAPSHOT_VERSION,
        "peak_ceiling_db": ceiling,
        "tracks": tracks,
    }


def _format_source_time(sec: float) -> str:
    total = max(0.0, float(sec))
    whole = round(total)
    if abs(total - whole) < 0.05:
        mins, rem = divmod(int(whole), 60)
        hrs, mins = divmod(mins, 60)
        if hrs > 0:
            return f"{hrs}:{mins:02d}:{rem:02d}"
        return f"{mins}:{rem:02d}"
    tenths = round(total, 1)
    mins_f, rem_f = divmod(tenths, 60.0)
    mins_i = int(mins_f)
    hrs_i, mins_i = divmod(mins_i, 60)
    if hrs_i > 0:
        return f"{hrs_i}:{mins_i:02d}:{rem_f:04.1f}"
    return f"{mins_i}:{rem_f:04.1f}"


def _format_intervals(intervals: Sequence[Sequence[float]]) -> str:
    formatted = [f"{_format_source_time(iv[0])}-{_format_source_time(iv[1])}" for iv in intervals]
    if len(formatted) <= _MAX_SUMMARY_INTERVALS:
        return ", ".join(formatted)
    shown = ", ".join(formatted[:_MAX_SUMMARY_INTERVALS])
    return f"{shown} (+{len(formatted) - _MAX_SUMMARY_INTERVALS} more)"


def _source_index(
    entry: Mapping[str, Any] | None,
) -> dict[tuple[str | None, str | None], list[tuple[float, float]]]:
    if not entry:
        return {}
    out: dict[tuple[str | None, str | None], list[tuple[float, float]]] = {}
    for row in entry.get("sources") or ():
        sid = None if row.get("source_id") is None else str(row["source_id"])
        src = None if row.get("source") is None else str(row["source"])
        ivs = [(float(iv[0]), float(iv[1])) for iv in (row.get("intervals") or ())]
        if ivs:
            out[(sid, src)] = merge_timeline_ranges(ivs)
    return out


def _audio_bands_for_track(
    track_id: str,
    track_label: str,
    prev_entry: Mapping[str, Any] | None,
    curr_entry: Mapping[str, Any] | None,
) -> list[ChangedBand]:
    prev_src = _source_index(prev_entry)
    curr_src = _source_index(curr_entry)
    bands: list[ChangedBand] = []
    for key in sorted(
        set(prev_src) | set(curr_src),
        key=lambda item: (str(item[1] or ""), str(item[0] or "")),
    ):
        prev_iv = prev_src.get(key, [])
        curr_iv = curr_src.get(key, [])
        removed = subtract_ranges_from_intervals(prev_iv, curr_iv)
        added = subtract_ranges_from_intervals(curr_iv, prev_iv)
        changed = merge_timeline_ranges([*removed, *added])
        if not changed:
            continue
        source_id, source = key
        rounded = [
            [round(lo, _ROUND_DECIMALS), round(hi, _ROUND_DECIMALS)]
            for lo, hi in changed
            if hi - lo > SPAN_EPS_S
        ]
        if not rounded:
            continue
        prefix = f"{track_label} · {source}" if source else track_label
        bands.append(
            {
                "track_id": track_id,
                "track_label": track_label,
                "kind": "audio",
                "source_id": source_id,
                "source": source,
                "source_intervals": rounded,
                "summary": f"{prefix} {_format_intervals(rounded)}",
            }
        )
    return bands


def _moved_clip_intervals(
    prev_entry: Mapping[str, Any] | None,
    curr_entry: Mapping[str, Any] | None,
) -> tuple[str | None, str | None, list[list[float]]]:
    curr_src = _source_index(curr_entry) or _source_index(prev_entry)
    if not curr_src:
        return None, None, []
    (source_id, source), ivs = next(
        iter(sorted(curr_src.items(), key=lambda i: str(i[0][1] or "")))
    )
    rounded = [[round(lo, _ROUND_DECIMALS), round(hi, _ROUND_DECIMALS)] for lo, hi in ivs]
    return source_id, source, rounded


def _level_fx_band(track_id: str, label: str) -> ChangedBand:
    return {
        "track_id": track_id,
        "track_label": label,
        "kind": "level_fx",
        "source_id": None,
        "source": None,
        "source_intervals": [],
        "summary": f"{label}: level/FX changed",
    }


def _timing_band(
    track_id: str, prev_entry: Mapping[str, Any], curr_entry: Mapping[str, Any]
) -> ChangedBand:
    label = str(curr_entry.get("label") or track_id)
    source_id, source, ivs = _moved_clip_intervals(prev_entry, curr_entry)
    return {
        "track_id": track_id,
        "track_label": label,
        "kind": "timing",
        "source_id": source_id,
        "source": source,
        "source_intervals": ivs,
        "summary": f"{label}: timing changed",
    }


def _collect_track_bands(
    ordered_ids: Sequence[str],
    prev_tracks: Mapping[str, Any],
    curr_tracks: Mapping[str, Any],
) -> tuple[list[ChangedBand], set[str], set[str]]:
    bands: list[ChangedBand] = []
    audio_tracks: set[str] = set()
    fx_tracks: set[str] = set()
    for tid in ordered_ids:
        prev_entry = prev_tracks.get(tid)
        curr_entry = curr_tracks.get(tid)
        label = str((curr_entry or prev_entry or {}).get("label") or tid)
        prev_audible = bool(prev_entry and prev_entry.get("audible"))
        curr_audible = bool(curr_entry and curr_entry.get("audible"))
        if prev_entry is not None and curr_entry is not None:
            if prev_audible != curr_audible:
                fx_tracks.add(tid)
                bands.append(_level_fx_band(tid, label))
                continue
            if prev_audible and curr_audible:
                if prev_entry.get("settings_digest") != curr_entry.get("settings_digest"):
                    fx_tracks.add(tid)
                    bands.append(_level_fx_band(tid, label))
                t_audio = _audio_bands_for_track(tid, label, prev_entry, curr_entry)
                if t_audio:
                    audio_tracks.add(tid)
                    bands.extend(t_audio)
        elif curr_audible or prev_audible:
            t_audio = _audio_bands_for_track(tid, label, prev_entry, curr_entry)
            if t_audio:
                audio_tracks.add(tid)
                bands.extend(t_audio)
            else:
                fx_tracks.add(tid)
                bands.append(_level_fx_band(tid, label))
    return bands, audio_tracks, fx_tracks


def _append_relative_timing_bands(
    bands: list[ChangedBand],
    ordered_ids: Sequence[str],
    prev_tracks: Mapping[str, Any],
    curr_tracks: Mapping[str, Any],
    handled: set[str],
) -> None:
    for tid in ordered_ids:
        if tid in handled:
            continue
        prev_entry = prev_tracks.get(tid)
        curr_entry = curr_tracks.get(tid)
        if not (
            prev_entry and curr_entry and prev_entry.get("audible") and curr_entry.get("audible")
        ):
            continue
        if prev_entry.get("clips_rel_sig") != curr_entry.get("clips_rel_sig"):
            bands.append(_timing_band(tid, prev_entry, curr_entry))


def _append_fallback_bands(
    bands: list[ChangedBand],
    ordered_ids: Sequence[str],
    prev_tracks: Mapping[str, Any],
    curr_tracks: Mapping[str, Any],
    approved_snapshot: Mapping[str, Any],
    curr_snapshot: Mapping[str, Any],
) -> None:
    for tid in ordered_ids:
        prev_entry = prev_tracks.get(tid)
        curr_entry = curr_tracks.get(tid)
        if (
            prev_entry
            and curr_entry
            and prev_entry.get("clips_abs_sig") != curr_entry.get("clips_abs_sig")
        ):
            bands.append(_timing_band(tid, prev_entry, curr_entry))
    if not bands and approved_snapshot.get("peak_ceiling_db") != curr_snapshot.get(
        "peak_ceiling_db"
    ):
        bands.append(_level_fx_band("", "Mix"))


def diff_audio_basis(
    approved_snapshot: Mapping[str, Any] | None,
    current_project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
    approved_digest: str | None = None,
    current_digest: str | None = None,
) -> list[ChangedBand]:
    """Compute source-term changed bands and per-track ``<track>: level/FX changed`` diffs."""
    if not isinstance(approved_snapshot, Mapping):
        return []
    prev_tracks = approved_snapshot.get("tracks")
    if not isinstance(prev_tracks, Mapping):
        return []
    curr_snapshot = capture_audio_basis_snapshot(current_project, defaults=defaults)
    curr_tracks = curr_snapshot["tracks"]

    ordered_ids: list[str] = [tr.id for tr in current_project.timeline.tracks]
    seen_ids = set(ordered_ids)
    for tid in sorted(prev_tracks):
        if tid not in seen_ids:
            ordered_ids.append(str(tid))

    bands, audio_tracks, fx_tracks = _collect_track_bands(ordered_ids, prev_tracks, curr_tracks)
    _append_relative_timing_bands(
        bands, ordered_ids, prev_tracks, curr_tracks, audio_tracks | fx_tracks
    )
    if (
        not bands
        and approved_digest is not None
        and current_digest is not None
        and approved_digest != current_digest
    ):
        _append_fallback_bands(
            bands, ordered_ids, prev_tracks, curr_tracks, approved_snapshot, curr_snapshot
        )
    return bands
