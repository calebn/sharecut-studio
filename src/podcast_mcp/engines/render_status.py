from __future__ import annotations

from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.analysis_policy import reconcile_runs_on_render
from podcast_mcp.engines.balance import balance_status
from podcast_mcp.engines.play_audit import (
    STEM_DURATION_TOLERANCE_SEC,
    expected_stem_duration_sec,
    premix_is_stale,
    premix_path,
    premix_stale_vs_mix,
    premix_stale_vs_stems,
    probe_stem_duration_sec,
    read_stem_hash,
    track_render_hash,
)
from podcast_mcp.engines.reconciliation_state import reconciliation_status
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.batch_scope import frozen_state
from podcast_mcp.util.tracks import dialogue_track_ids, stem_path


def render_status_report(project: EpisodeProject, *, defaults: EffectiveConfig) -> dict[str, Any]:
    with frozen_state():
        tracks: dict[str, dict[str, Any]] = {}
        # Muted tracks too: the pipeline renders their stems, and an unmute plays them.
        for tid in dialogue_track_ids(project):
            stem = stem_path(project, tid)
            exists = stem.is_file()
            expected = expected_stem_duration_sec(project, tid) if exists else None
            actual = probe_stem_duration_sec(project, tid) if exists else None
            duration_ok = expected is None or (
                actual is not None and actual <= expected + STEM_DURATION_TOLERANCE_SEC
            )
            render_hash = track_render_hash(project, tid, defaults=defaults)
            stored_hash = read_stem_hash(project, tid)
            fresh = exists and stored_hash == render_hash and duration_ok
            entry = {
                "stem_path": str(stem) if exists else None,
                "stem_exists": exists,
                "stem_is_fresh": fresh,
                "render_hash": render_hash,
                "stored_hash": stored_hash,
                "expected_duration_sec": expected,
                "stem_duration_sec": actual,
                "duration_mismatch": exists and not duration_ok,
            }
            track = project.track_by_id(tid)
            if track is not None:
                balance = balance_status(project, track)
                entry.update(
                    balance_stale=balance["stale"],
                    balance_ungated=(
                        None if balance["speech_gated"] is None else not balance["speech_gated"]
                    ),
                    balance_measured_lufs=balance["measured_lufs"],
                )
            tracks[tid] = entry

        premix = premix_path(project)
        premix_behind = premix_is_stale(project, defaults=defaults)
        premix_info: dict[str, Any] = {
            "path": str(premix) if premix.is_file() else None,
            "exists": premix.is_file(),
            "stale_vs_stems": premix_stale_vs_stems(project),
            # Fader, mute or staging gain changed since the premix was mixed.
            "stale_vs_mix": premix_stale_vs_mix(project, defaults=defaults),
            "is_stale": premix_behind,
            "rebuilding": False,
        }
        if premix.is_file():
            premix_info["mtime_sec"] = premix.stat().st_mtime
            premix_info["size_bytes"] = premix.stat().st_size

        render_hashes = {tid: str(entry["render_hash"]) for tid, entry in tracks.items()}
        reconciliation = {
            **reconciliation_status(project, render_hashes, defaults=defaults),
            "auto": reconcile_runs_on_render(defaults),
        }
        any_stale_stem = any(
            t.get("stem_exists") and not t.get("stem_is_fresh") for t in tracks.values()
        )
        from podcast_mcp.engines.render_invalidations import invalidations_as_dicts

        return {
            "tracks": tracks,
            "premix": premix_info,
            "reconciliation": reconciliation,
            "invalidations": invalidations_as_dicts(project),
            "needs_rerender": (any_stale_stem or not premix.is_file() or premix_behind),
        }
