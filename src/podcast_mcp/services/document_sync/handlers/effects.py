"""Change one effect of a track's chain."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.effects import presets
from podcast_mcp.effects.results import ChangeEffectResult
from podcast_mcp.engines.models.registry import require_model
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace


def change_effect(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    """Change an effect's settings where it is in the chain, or move it, as one step."""
    track_id, effect = str(p["track_id"]), str(p["effect"])
    index, settings, params = int(p["effect_index"]), p["effect_params"], p.get("params")
    if params and effect == "arnndn" and not {**settings, **params}.get("model"):
        require_model("rnnoise")

    def result(project: EpisodeProject, at: int, *, unchanged: bool) -> Mapping[str, Any]:
        rows = presets.list_track_effects(project, track_id)
        return ChangeEffectResult(
            track_id=track_id, effect_index=at, effect=effect, unchanged=unchanged, effects=rows
        ).model_dump()

    with ws.transaction() as current:
        change = presets.plan_effect_change(
            current, track_id, index, effect, settings, params=params, to_index=p.get("to_index")
        )
        if change is None:
            at = presets.picked_effect_index(current, track_id, index, effect, settings)
            return result(current, at, unchanged=True)

        def mutate(project: EpisodeProject) -> Mapping[str, Any]:
            presets.change_effect(project, track_id, change)
            return result(project, change.to, unchanged=False)

        return ws.mutate(
            "before change effect",
            "after change effect",
            mutate,
            operation="change_effect",
            params={"track_id": track_id, "effect_index": change.to},
        )
