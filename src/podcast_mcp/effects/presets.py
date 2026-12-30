"""Effect preset registry.

``_BUILTIN_PRESETS`` below is the single source of truth for effect preset
definitions. The ``effects:`` block in a pipeline defaults YAML is a by-name
overlay applied on top of it: it can add new presets, or override a builtin
preset's definition, but only in a custom ``PODCAST_MCP_PIPELINE_DEFAULTS``
file. Repo-tracked YAMLs (any YAML under ``.agents/``, ``config/``,
``deploy/`` or ``tests/fixtures/``, recursive) must not redefine a builtin
preset name -- ``tests/test_effects_presets.py`` enforces this with a parity
test.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.effects.results import EffectBypassResult
from podcast_mcp.engines.dynamics_calibration import (
    calibrated_compressor_params,
    calibrated_denoise_params,
    calibrated_gate_params,
    calibrated_highpass_hz,
)
from podcast_mcp.engines.effect_filters import (
    check_noise_model,
    effect_param_bounds,
    is_supported_effect,
    supported_effect_names,
    validate_effect_params,
)
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.models import EpisodeProject, ProcessingChain, ProcessingEffect
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB

PresetSpec = list[dict[str, Any]]

_BUILTIN_PRESETS: dict[str, PresetSpec] = {
    "noise_reduction": [{"effect": "afftdn", "params": {"nr": 12, "nf": -25}}],
    "noise_reduction_heavy": [{"effect": "afftdn", "params": {"nr": 20, "nf": -25}}],
    "noise_reduction_rnnoise": [{"effect": "arnndn", "params": {}}],
    "deess": [{"effect": "deesser", "params": {"intensity": 0.5, "frequency": 0.5}}],
    "gate": [
        {
            "effect": "agate",
            "params": {
                "threshold_db": -30,
                "range_db": -20,
                "attack_ms": 5,
                "release_ms": 50,
            },
        }
    ],
    "eq_presence": [{"effect": "equalizer", "params": {"f": 4000, "t": "q", "w": 1.5, "g": 3}}],
    "eq_clarity": [
        {"effect": "highpass", "params": {"frequency": 80}},
        {"effect": "equalizer", "params": {"f": 250, "t": "q", "w": 1, "g": -2}},
    ],
    "eq_warm": [{"effect": "equalizer", "params": {"f": 200, "t": "q", "w": 1, "g": 2}}],
    "podcast_standard": [
        {"effect": "highpass", "params": {"frequency": 80}},
        {
            "effect": "acompressor",
            "params": {
                "threshold_db": -18,
                "ratio": 3,
                "attack_ms": 15,
                "release_ms": 150,
                "makeup_db": 0,
            },
        },
        {"effect": "loudnorm", "params": {"integrated_lufs": -16, "true_peak_db": -1.5}},
    ],
}


def _preset_overlay(defaults: Mapping[str, Any]) -> dict[str, PresetSpec]:
    """The ``effects:`` overlay from pipeline defaults ({} when absent or malformed)."""
    raw = defaults.get("effects")
    return dict(raw) if isinstance(raw, Mapping) else {}


def resolve_presets(defaults: Mapping[str, Any]) -> dict[str, PresetSpec]:
    """Builtins merged with the defaults ``effects:`` overlay (overlay wins by name). Deep copies."""
    return copy.deepcopy({**_BUILTIN_PRESETS, **_preset_overlay(defaults)})


def list_presets(*, defaults: EffectiveConfig) -> list[str]:
    """Sorted preset names. Reloads pipeline defaults on every call."""
    return sorted(resolve_presets(defaults=defaults))


def get_preset(name: str, *, defaults: EffectiveConfig) -> PresetSpec:
    """One resolved preset (deep copy). Reloads pipeline defaults on every call.

    In loops or per-request hot paths, call ``resolve_presets(defaults)`` once
    and index the returned map instead.
    """
    presets = resolve_presets(defaults=defaults)
    if name not in presets:
        raise ValueError(f"unknown effect preset: {name!r}")
    return presets[name]


def _chain_for_track(project: EpisodeProject, track_id: str) -> ProcessingChain:
    chain = next(
        (c for c in project.processing_chains if c.track_id == track_id),
        None,
    )
    if chain is None:
        chain = ProcessingChain(track_id=track_id, effects=[])
        project.processing_chains.append(chain)
    return chain


def calibrate_preset_specs(
    specs: PresetSpec,
    *,
    profile: LevelProfile | None = None,
    f0_p10_hz: float | None = None,
) -> PresetSpec:
    """Return a copy of ``specs`` calibrated to ``profile`` and speaker ``f0_p10_hz``.

    When neither ``profile`` nor ``f0_p10_hz`` is provided, returns a deep copy unchanged.
    Effects whose calibration returns ``None`` (``afftdn`` on a clean room with SNR > 35 dB,
    or ``agate`` when contrast is too low to gate without chopping speech) are omitted.
    """
    calibrated: PresetSpec = []
    for raw in specs:
        spec = copy.deepcopy(raw)
        effect = spec.get("effect")
        params = dict(spec.get("params") or {})
        if effect == "highpass" and f0_p10_hz is not None:
            default_hz = round(float(params.get("frequency", 80)))
            params["frequency"] = calibrated_highpass_hz(f0_p10_hz, default_hz=default_hz)
        elif effect == "acompressor" and profile is not None:
            params = calibrated_compressor_params(profile, params)
        elif effect == "agate" and profile is not None:
            gated = calibrated_gate_params(profile, params)
            if gated is None:
                continue
            params = gated
        elif effect == "afftdn" and profile is not None:
            denoised = calibrated_denoise_params(profile, params)
            if denoised is None:
                continue
            params = denoised
        spec["params"] = params
        calibrated.append(spec)
    return calibrated


#: The levels of the built-in presets. Another one is somebody's choice, so it stays.
_MADE_FOR_ANY_TRACK = {"agate": ("threshold_db", -30), "afftdn": ("nf", -25)} | {
    "acompressor": ("threshold_db", -18)
}
_DENOISE_UNDER_VOICE_DB = 12.0


def fits_any_track(spec: Mapping[str, Any]) -> bool:
    key, level = _MADE_FOR_ANY_TRACK.get(spec["effect"], ("", None))
    return level is not None and (spec.get("params") or {}).get(key) == level


def fit_preset_to_recording(specs: PresetSpec, profile: LevelProfile) -> PresetSpec:
    """``specs`` with the levels made for any track set for this one, as Prepare sets them.

    Leaves out what would only harm. Where the noise can't be measured, because the recorder
    muted the pauses or there are none, the noise reducer stays well under the sound.
    """
    fitted: PresetSpec = []
    for spec in specs:
        if not fits_any_track(spec):
            fitted.append(spec)
            continue
        found = calibrate_preset_specs([spec], profile=profile)
        measured = profile.has_contrast and profile.room_db > DIGITAL_SILENCE_DB
        if not found and spec["effect"] == "afftdn" and not measured:
            low, high = effect_param_bounds("afftdn", "nf")
            under = min(spec["params"]["nf"], profile.voice_db - _DENOISE_UNDER_VOICE_DB)
            params = {**spec["params"], "nf": round(min(high, max(low, under)), 1)}
            found = [{**spec, "params": params}]
        fitted += found
    return fitted


def apply_preset_to_chain(
    project: EpisodeProject,
    track_id: str,
    preset: str,
    *,
    defaults: EffectiveConfig,
    profile: LevelProfile | None = None,
    f0_p10_hz: float | None = None,
) -> ProcessingChain:
    specs = get_preset(preset, defaults=defaults)
    if profile is not None or f0_p10_hz is not None:
        specs = calibrate_preset_specs(specs, profile=profile, f0_p10_hz=f0_p10_hz)
    return apply_specs_to_chain(project, track_id, specs)


def apply_specs_to_chain(
    project: EpisodeProject,
    track_id: str,
    specs: PresetSpec,
) -> ProcessingChain:
    _require_supported_specs(specs)
    effects = [_checked_effect(spec["effect"], spec.get("params")) for spec in specs]
    chain = _chain_for_track(project, track_id)
    chain.effects.extend(effects)
    return chain


def _checked_effect(effect: str, params: Mapping[str, Any] | None) -> ProcessingEffect:
    checked = validate_effect_params(effect, params)
    check_noise_model(effect, checked)
    return ProcessingEffect(effect=effect, params=checked)


def add_effect(
    project: EpisodeProject,
    track_id: str,
    effect: str,
    params: dict[str, Any] | None = None,
) -> ProcessingChain:
    _require_supported_effect(effect)
    added = _checked_effect(effect, params)
    chain = _chain_for_track(project, track_id)
    chain.effects.append(added)
    return chain


def remove_effect(
    project: EpisodeProject,
    track_id: str,
    effect: str | None = None,
) -> int:
    chain = next((c for c in project.processing_chains if c.track_id == track_id), None)
    if chain is None:
        return 0
    before = len(chain.effects)
    if effect is None:
        chain.effects.clear()
    else:
        chain.effects = [e for e in chain.effects if e.effect != effect]
    return before - len(chain.effects)


def set_effect_bypass(
    project: EpisodeProject,
    track_id: str,
    effect_index: int,
    bypass: bool,
    effect: str | None = None,
    effect_params: Mapping[str, Any] | None = None,
) -> EffectBypassResult:
    """Toggle bypass on one effect by index without removing it from the chain.

    ``effect`` and ``effect_params`` are the name and settings it had when it was picked:
    the chain may have changed since, and may hold a second effect of the same name.
    """
    chain = next(
        (c for c in project.processing_chains if c.track_id == track_id),
        None,
    )
    if chain is None:
        raise ValueError(f"no processing chain for track_id={track_id!r}")
    picked = [
        index
        for index, row in enumerate(chain.effects)
        if row.effect == effect and effect_params in (None, row.params)
    ]
    if effect is not None and effect_index not in picked:
        if len(picked) != 1:
            raise CodedValueError(
                "That effect was moved or changed on this track since. Pick it again.",
                code="effect_changed",
            )
        effect_index = picked[0]
    if effect_index < 0 or effect_index >= len(chain.effects):
        raise ValueError(
            f"effect_index {effect_index} out of range for track {track_id!r} "
            f"(len={len(chain.effects)})"
        )
    chain.effects[effect_index].bypass = bool(bypass)
    return EffectBypassResult(
        track_id=track_id,
        effect_index=effect_index,
        bypass=chain.effects[effect_index].bypass,
        effect=chain.effects[effect_index].effect,
        effects=list_track_effects(project, track_id),
    )


def list_track_effects(project: EpisodeProject, track_id: str) -> list[dict[str, Any]]:
    chain = next(
        (c for c in project.processing_chains if c.track_id == track_id),
        None,
    )
    if not chain:
        return []
    supported = set(supported_effect_names())
    rows = []
    for e in chain.effects:
        known = e.effect in supported
        warning = _unusable_effect_warning(e) if known else unsupported_effect_warning(e.effect)
        rows.append(
            {
                "effect": e.effect,
                "params": e.params,
                "bypass": e.bypass,
                "supported": known,
                **({"warning": warning} if warning else {}),
            }
        )
    return rows


def _unusable_effect_warning(effect: ProcessingEffect) -> str | None:
    """Why the mix can't be made with this effect's saved values, or None when it can."""
    try:
        check_noise_model(effect.effect, validate_effect_params(effect.effect, effect.params))
    except CodedValueError as exc:
        return f"The mix can't be made with this effect: {exc}. Turn it off or remove it."
    return None


def unsupported_effect_warning(effect: str) -> str:
    return (
        f"Unsupported effect '{effect}' will not be rendered. "
        "Remove it from this chain before export."
    )


def _require_supported_effect(effect: str) -> None:
    if not is_supported_effect(effect):
        supported = ", ".join(supported_effect_names())
        raise ValueError(f"unsupported effect '{effect}'; supported effects: {supported}")


def _require_supported_specs(specs: list[dict[str, Any]]) -> None:
    for spec in specs:
        _require_supported_effect(spec["effect"])
