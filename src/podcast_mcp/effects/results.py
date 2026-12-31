from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict
from typing_extensions import TypedDict


class _EffectResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AddEffectResult(_EffectResult):
    track_id: str
    effects: list[dict[str, Any]]


class RemovedEffect(TypedDict):
    """An effect that went, and the place it had in the chain."""

    effect_index: int
    effect: str


class RemoveEffectResult(_EffectResult):
    track_id: str
    removed: int
    removed_effects: list[RemovedEffect]


class EffectBypassResult(_EffectResult):
    track_id: str
    effect_index: int
    bypass: bool
    effect: str
    effects: list[dict[str, Any]]


class ChangeEffectResult(_EffectResult):
    track_id: str
    effect_index: int
    effect: str
    unchanged: bool
    effects: list[dict[str, Any]]


class PickedEffect(TypedDict):
    """One effect as the commands name it, so that a later approval finds it again."""

    effect_index: int
    effect: str
    effect_params: dict[str, Any]


class EffectTrackListResult(_EffectResult):
    track_id: str
    effects: list[dict[str, Any]]
    supported_effects: list[str]


class EffectPresetListResult(_EffectResult):
    presets: list[str]
    supported_effects: list[str]
