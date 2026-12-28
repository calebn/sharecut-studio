"""One digest of what a listener hears, so a review can tell a real edit from a moved file."""

from __future__ import annotations

import json

from podcast_mcp.config.defaults import EffectiveConfig, mix_peak_ceiling_db
from podcast_mcp.engines.audio_identity import media_content_digest
from podcast_mcp.engines.play_audit import mix_gains, track_audio_payload
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.batch_scope import frozen_state
from podcast_mcp.util.hashing import short_digest

__all__ = ["audio_basis", "media_content_digest"]


def audio_basis(project: EpisodeProject, *, defaults: EffectiveConfig) -> str:
    """Digest of every audible track's stable payload plus the mix gains, mutes and premix peak ceiling.

    Unlike a render hash it omits the render and mix revisions and every file stamp and
    absolute path, so a copy, a touch, a moved folder or an app update keep it. Chapters
    and comments are not audio and do not enter it.
    """
    with frozen_state():
        gains = mix_gains(project)
        payload = {
            "peak_ceiling_db": round(mix_peak_ceiling_db(defaults=defaults), 2),
            "gains": sorted((track_id, round(gain, 4)) for track_id, gain in gains.items()),
            "tracks": {
                track_id: track_audio_payload(project, track_id, defaults=defaults, stable=True)
                for track_id in sorted(gains)
            },
        }
    return short_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))
