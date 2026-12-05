"""Non-dialogue stem refresh helpers for ``mix_with_music``."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

from podcast_mcp.models import EpisodeProject, Track, TrackRole
from podcast_mcp.util.progress import ProgressTask, raise_if_cancel_requested
from podcast_mcp.util.project_state import current_cancel_check, project_state_lock
from podcast_mcp.util.tracks import track_has_audio


def publish_and_clear_stem(
    project: EpisodeProject,
    track: Track,
    eng: Any,
    *,
    defaults: dict[str, Any],
) -> Path:
    """Render and publish ``track``'s stem, then clear its invalidation record under the state lock."""
    from podcast_mcp.engines.play_audit import publish_stem
    from podcast_mcp.engines.render_invalidations import clear_invalidations_for_tracks

    out = publish_stem(
        project,
        track.id,
        functools.partial(eng.render_dialogue_track, project, track, defaults=defaults),
        clear_invalidations=False,
        defaults=defaults,
    )
    with project_state_lock(project):
        clear_invalidations_for_tracks(project, [track.id])
    return out


def refresh_non_dialogue_stems(
    project: EpisodeProject,
    defaults: dict[str, Any],
    rendered: dict[str, Any],
    eng: Any,
    *,
    prog: ProgressTask | None = None,
) -> int:
    """Re-render stale unmuted non-dialogue stems (segment lanes and media-bearing SFX tracks)."""
    from podcast_mcp.engines.play_audit import stem_fingerprint, stem_matches

    candidates = [
        track
        for track in project.tracks
        if track.role != TrackRole.DIALOGUE
        and (track.media is None or track.role == TrackRole.SFX)
        and not track.muted
        and track.id in rendered
        and track_has_audio(project, track)
    ]
    stale = [
        track
        for track in candidates
        if not stem_matches(
            project, track.id, stem_fingerprint(project, track.id, defaults=defaults)
        )
    ]
    if not stale:
        return 0
    if prog is not None:
        prog.set_phase("stems", f"Refreshing {len(stale)} non-dialogue stems…")
    for track in stale:
        raise_if_cancel_requested(current_cancel_check())
        out = publish_and_clear_stem(project, track, eng, defaults=defaults)
        rendered[track.id] = str(out)
    return len(stale)
