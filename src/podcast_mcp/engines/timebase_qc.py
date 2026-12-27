"""Drift, unmapped transcript words and stacked clips, for export and doctor QC."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.source_overlaps import same_source_timeline_overlaps
from podcast_mcp.models import EpisodeProject

# Whisper stamps words in 20 ms steps; an inversion within one step is a zero-length word,
# a larger one is corrupt timing (a bad merge or manual edit).
_INVERTED_WORD_TOL_SEC = 0.02
_DRIFT_WARN_SEC = 1.0


def timebase_qc_report(project: EpisodeProject) -> dict[str, Any]:
    """Per-track drift, unmapped transcript words and stacked clips for export/doctor QC.

    Source/timeline drift after cuts is expected on edited episodes - reported as
    ``warnings``, not a ship-blocker. Zero-length ASR words (``end <= start``, common in
    Whisper output) map by ``SessionTimeline.map_word_spans`` (1 ms pad; a word at a kept
    clip's source end maps onto that clip); ones that land on the timeline are
    counted as ``zero_length_words`` with a warning (ASR timing flag, #621). Words that
    end more than ``_INVERTED_WORD_TOL_SEC`` before they start are ``inverted_words``, a
    hard issue (corrupt timing). Unmapped transcript words (wrong clock or cut-away) and
    same-source timeline stacks (stacked copies play twice, see #520) remain hard
    ``issues``.
    """
    st = SessionTimeline(project)
    tracks: dict[str, dict[str, float | int]] = {}
    issues: list[str] = []
    warnings: list[str] = []
    track_ids = {c.track_id for c in project.clips} | {tr.track_id for tr in project.transcripts}

    for track_id in sorted(track_ids):
        drift = st.max_drift(track_id)
        tracks[track_id] = {"max_drift_sec": drift}
        if drift > _DRIFT_WARN_SEC:
            warnings.append(
                f"Track {track_id!r} has {drift:.1f}s source/timeline drift "
                "(compressed timeline - ensure consumers use SessionTimeline)"
            )

    for tr in project.transcripts:
        words = [w for w in tr.words if not w.suppressed]
        inverted = sum(1 for w in words if w.end < w.start - _INVERTED_WORD_TOL_SEC)
        timed = [w for w in words if w.end >= w.start - _INVERTED_WORD_TOL_SEC]
        mapped = st.map_word_spans(tr.track_id, [(w.start, w.end) for w in timed])
        unmapped = sum(1 for m in mapped if not m)
        zero_length = sum(1 for w, m in zip(timed, mapped, strict=True) if m and w.end <= w.start)
        tinfo = tracks.setdefault(tr.track_id, {"max_drift_sec": st.max_drift(tr.track_id)})
        if zero_length:
            tinfo["zero_length_words"] = zero_length
            warnings.append(
                f"Track {tr.track_id!r}: {zero_length} transcript word(s) have zero ASR "
                "duration (end <= start); mapped as 1 ms spans - an ASR timing flag, not unmapped"
            )
        if inverted:
            tinfo["inverted_words"] = inverted
            issues.append(
                f"Track {tr.track_id!r}: {inverted} transcript word(s) end more than "
                f"{_INVERTED_WORD_TOL_SEC:g}s before they start (corrupt word timing)"
            )
        if unmapped:
            tinfo["unmapped_words"] = unmapped
            issues.append(
                f"Track {tr.track_id!r}: {unmapped} transcript word(s) fall outside "
                "clip source ranges (may be cut away or stored in wrong clock)"
            )

    stacks = same_source_timeline_overlaps(project)
    for stack in stacks:
        for track_id in set(stack.track_ids):
            tinfo = tracks.setdefault(track_id, {"max_drift_sec": st.max_drift(track_id)})
            tinfo["stacked_clips"] = int(tinfo.get("stacked_clips", 0)) + 1
        a, b = stack.clip_ids
        issues.append(
            f"Tracks {stack.track_ids!r}: clips {a!r} and {b!r} overlap "
            f"{stack.overlap_sec:.2f}s "
            "on the timeline while reading the same source (stacked copies play twice)"
        )

    return {
        "tracks": tracks,
        "warnings": warnings,
        "issues": issues,
        "ok": not issues,
        "stacked_clips": [asdict(s) for s in stacks],
    }
