"""What a track's new role changes in the project."""

from __future__ import annotations

from podcast_mcp.edits.envelopes import apply_envelopes
from podcast_mcp.engines.ducking import EnvPoint, without_lone_dips
from podcast_mcp.engines.envelope_owner import base_points, is_fade, loosened, settled
from podcast_mcp.models import EpisodeProject, Track
from podcast_mcp.models.edit_inverses import RestoreTrackLevels


def take_back_the_mix(project: EpisodeProject, track: Track) -> None:
    """Take what the music mix and ducking wrote off a track that is a voice from now on.

    Nothing else would: both leave voices alone. Points the person drew stay.
    """
    envelope = project.volume_envelope_for(track.id)
    points = [EnvPoint(p.id, p.time, p.value) for p in envelope.points] if envelope else []
    base = base_points(loosened(points))
    drawn = [point for point in base if not is_fade(point)]
    if (level := _balanced_level(project, track)) is not None:
        track.gain_db = level
    elif len(drawn) < len(base):  # the mix ran, so the level is the music's too
        track.gain_db, track.balance_basis = 0.0, None
    kept = without_lone_dips(settled(drawn))
    if kept != points:
        apply_envelopes(project, {track.id: [point._asdict() for point in kept]})


def _balanced_level(project: EpisodeProject, track: Track) -> float | None:
    """The level that Balance found for the voice. Only a mix changes it while it is music."""
    if track.balance_basis is None:
        return None
    for record in reversed(project.editorial.edit_log):
        if isinstance(record.inverse, RestoreTrackLevels):
            for entry in record.inverse.tracks:
                if (
                    entry.track_id == track.id
                    and entry.applied_balance_basis == track.balance_basis
                ):
                    return entry.applied_gain_db
    return None
