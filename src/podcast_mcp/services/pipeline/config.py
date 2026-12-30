"""Effective pipeline config, staging, merge, and heuristic Analyze suggestions."""

from __future__ import annotations

import copy
import dataclasses
import logging
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from podcast_mcp.config.defaults import EffectiveConfig, load_defaults
from podcast_mcp.edits.filler_pacing import filler_pad_mode
from podcast_mcp.edits.speech_energy_guard import validate_speech_energy_on_conflict
from podcast_mcp.engines.asr_options import AsrOptions
from podcast_mcp.export.presets import studio_export_presets
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.pipeline.meta import (
    ALLOWED_CONFIG_TOP_KEYS,
    cascade_disable,
    expand_enable,
    ordered_step_metas,
    param_fields_payload,
    step_meta,
    step_noop_reason,
)
from podcast_mcp.pipeline.runner import ORDERED_STEP_NAMES, STEP_NAMES
from podcast_mcp.pipeline.working_set import WorkingSet
from podcast_mcp.services.pipeline.config_results import (
    AnalyzeWorkingSetResult,
    ComponentStatuses,
    ConfigPayload,
    FfmpegStatus,
    PipelineTuning,
)
from podcast_mcp.services.pipeline.loudness_limits import require_possible_loudness
from podcast_mcp.services.pipeline.project_settings import with_saved_settings
from podcast_mcp.services.pipeline.staged_limits import (
    refuse_agent_staged,
    validate_review_settings,
)
from podcast_mcp.services.pipeline.tuning import (
    ANALYZE_CANCELLED,
    _dialogue_silence_fractions,
    _measure_analyze_inputs,
    _reason,
    _track_evidence,
    _track_silence_fraction,
    suggest_pipeline_tuning,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dicts import config_diff, deep_merge
from podcast_mcp.util.progress import raise_if_cancel_requested

if TYPE_CHECKING:
    from podcast_mcp.engines.prosody import ProsodyParams

log = logging.getLogger(__name__)


def whitelist_overrides(overrides: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """Keep only ``ALLOWED_CONFIG_TOP_KEYS``. MCP ``config`` / GUI config PUT use this
    filter only; ``effects`` may name custom presets. CLI ``--set`` validates further
    (``parse_config_assignments``).
    """
    if not overrides:
        return {}
    return {k: v for k, v in overrides.items() if k in ALLOWED_CONFIG_TOP_KEYS}


def merge_pipeline_config(
    overrides: Mapping[str, Any] | None = None,
    *,
    base: dict[str, Any] | None = None,
) -> Mapping[str, Any]:
    """Defaults (or ``base``) with whitelisted ``overrides`` merged on top, validated.

    The one place MCP ``config``, GUI config PUT / run, the CLI and the working-set
    store turn a config into a run's config, so a bad value raises ``ValueError`` here
    instead of reaching the pipeline.
    """
    root = copy.deepcopy(base) if base is not None else load_defaults()
    merged = deep_merge(root, dict(whitelist_overrides(overrides)))
    filler_pad_mode(merged)
    validate_speech_energy_on_conflict(merged)
    validate_review_settings(merged)
    require_possible_loudness(merged)
    return merged


def project_defaults(project_path: Path | str) -> EffectiveConfig:
    return with_saved_settings(project_path, load_defaults())


def merge_project_config(
    project_path: Path | str, overrides: Mapping[str, Any] | None
) -> Mapping[str, Any]:
    return merge_pipeline_config(overrides, base=project_defaults(project_path))


def transcribe_run_config(
    config: Mapping[str, Any] | None,
    *,
    force: bool,
    overwrite_edited: bool = False,
    retime_words: bool = False,
    base: dict[str, Any] | None = None,
) -> Mapping[str, Any] | None:
    """Run-only config for one pipeline run (never persisted); ``config`` unchanged unless
    ``force`` or ``retime_words``.

    ``force`` re-runs ASR over existing transcripts. ``retime_words`` re-times stored
    transcripts from the ASR cache (forced alignment on for that run; no Whisper).
    ``overwrite_edited`` is the confirmation for either ``force`` or ``retime_words``: only for
    an explicit user confirmation (Studio Re-transcribe / Re-time words).
    ``force`` and ``retime_words`` together raise ``ValueError``.
    """
    if force and retime_words:
        raise CodedValueError(
            "retime_words re-times stored transcripts without Whisper; it cannot be combined "
            "with force (force_transcribe / --force re-runs Whisper on every track)",
            code="pipeline_retime_with_force",
        )
    if not force and not retime_words:
        return config
    transcribe: dict[str, Any] = {"overwrite_edited": overwrite_edited}
    if force:
        transcribe["overwrite"] = True
    if retime_words:
        transcribe["retime_words"] = True
        transcribe["forced_alignment"] = {"enabled": True}
    return deep_merge(dict(merge_pipeline_config(config, base=base)), {"transcribe": transcribe})


FOCUS_STEPS = ("analyze_focus_cuts", "focus_from_transcript")
TIGHTEN_STEPS = ("analyze_fillers_pauses", "tighten_from_transcript")
# Gated by tighten.apply_non_speech, not tighten.enabled (#1434).
SOUND_ACTION_STEP = "apply_sound_actions"
ROOM_TONE_STEP = "extract_room_tone_beds"
SWITCHED_STEPS = (SOUND_ACTION_STEP, ROOM_TONE_STEP)

# Re-export private tuning helpers imported or patched through this module.
_TUNING_REEXPORTS = (
    PipelineTuning,
    _dialogue_silence_fractions,
    _measure_analyze_inputs,
    _reason,
    _track_evidence,
    _track_silence_fraction,
    ANALYZE_CANCELLED,
)


def default_enabled_steps(config: dict[str, Any] | None = None) -> list[str]:
    cfg = config if config is not None else load_defaults()
    focus_on, tighten_on = editorial_enabled_flags(cfg)
    enabled: set[str] = set()
    for name in ORDERED_STEP_NAMES:
        if name in FOCUS_STEPS:
            if focus_on:
                enabled.add(name)
            continue
        if name in TIGHTEN_STEPS:
            if tighten_on:
                enabled.add(name)
            continue
        if name in SWITCHED_STEPS:
            if step_noop_reason(name, cfg) is None:
                enabled.add(name)
            continue
        if step_meta(name).enabled_by_default:
            enabled.add(name)
    return order_enabled_steps(enabled)


def pipeline_step_states(config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """`ordered_step_metas()` rows plus `enabled` and `noop_reason` under `config`."""
    cfg = config if config is not None else load_defaults()
    enabled_ids = set(default_enabled_steps(cfg))
    rows = ordered_step_metas()
    out: list[dict[str, Any]] = []
    for row in rows:
        step_id = row["id"]
        out.append(
            {
                **row,
                "enabled": step_id in enabled_ids,
                "noop_reason": step_noop_reason(step_id, cfg),
            }
        )
    return out


def order_enabled_steps(enabled: set[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for name in ORDERED_STEP_NAMES:
        if name in enabled and name not in seen:
            ordered.append(name)
            seen.add(name)
    return ordered


def reconcile_enabled_steps(
    previous: set[str],
    requested: set[str],
) -> list[str]:
    """Honor checklist unchecks via cascade-disable, then expand remaining deps.

    If the client drops a dependency but still lists a dependent, the dependent
    is cascade-cleared so the uncheck sticks.
    """
    removed = previous - requested
    result = set(requested)
    for step_id in removed:
        result = cascade_disable(result | {step_id}, step_id)
    result = expand_enable(result)
    return order_enabled_steps(result)


def editorial_enabled_flags(config: dict[str, Any]) -> tuple[bool, bool]:
    """Return ``(focus.enabled, tighten.enabled)``: each group's first step ``noop_unless`` gate."""
    focus_on = step_noop_reason(FOCUS_STEPS[0], config) is None
    tighten_on = step_noop_reason(TIGHTEN_STEPS[0], config) is None
    return focus_on, tighten_on


def _step_switches(config: dict[str, Any]) -> tuple[bool, ...]:
    """The settings that turn steps of the checklist on and off."""
    switched = (step_noop_reason(step_id, config) is None for step_id in SWITCHED_STEPS)
    return (*editorial_enabled_flags(config), *switched)


def sync_editorial_enabled_steps(
    enabled: set[str],
    config: dict[str, Any],
) -> list[str]:
    """Keep focus/tighten checklist steps aligned with their enabled flags."""
    focus_on, tighten_on = editorial_enabled_flags(config)
    result = set(enabled)
    if focus_on:
        result = expand_enable(result | set(FOCUS_STEPS))
    else:
        for step_id in FOCUS_STEPS:
            result = cascade_disable(result, step_id)
    if tighten_on:
        result = expand_enable(result | set(TIGHTEN_STEPS))
    else:
        for step_id in TIGHTEN_STEPS:
            result = cascade_disable(result, step_id)
    for step_id in SWITCHED_STEPS:
        if step_noop_reason(step_id, config) is None:
            result = expand_enable(result | {step_id})
        else:
            result = cascade_disable(result, step_id)
    return order_enabled_steps(result)


def skip_steps_from_enabled(enabled: list[str] | set[str]) -> list[str]:
    enabled_set = set(enabled)
    unique = []
    seen: set[str] = set()
    for name in ORDERED_STEP_NAMES:
        if name not in seen:
            seen.add(name)
            unique.append(name)
    return [n for n in unique if n not in enabled_set]


def _selected_whisper_model(config: Mapping[str, Any] | None, *, resolved: bool = False) -> str:
    """Model id the runner would use for this config (merged defaults).

    Matches ``PipelineRunner`` / ``load_defaults``: YAML ``transcribe.model``
    wins when env/prefs are unset; env/prefs overlay when set.
    """
    from podcast_mcp.engines.models.whisper import (
        DEFAULT_WHISPER_MODEL,
        validate_whisper_model,
    )

    merged = config if resolved and config is not None else merge_pipeline_config(config)
    section = merged.get("transcribe")
    raw = section.get("model") if isinstance(section, dict) else None
    if raw is not None and str(raw).strip():
        try:
            return validate_whisper_model(str(raw))
        except ValueError:
            pass
    return DEFAULT_WHISPER_MODEL


def ensure_whisper_cached_for_run(
    *,
    config: Mapping[str, Any] | None = None,
    from_step: str | None = None,
    only_step: str | None = None,
    skip_steps: list[str] | None = None,
    memoize: bool = False,
    resolved: bool = False,
) -> None:
    """Raise ``ModelMissing`` when selected steps include transcription without weights.

    No-op when ``transcribe_tracks`` is not among the steps that would run.
    ``memoize=True`` is only for Studio's early 409 in the Run route;
    ``PipelineService.run`` re-checks uncached before its checkpoint.
    """
    from podcast_mcp.engines.models.registry import require_model

    if _transcribes(from_step, only_step, skip_steps):
        require_model(
            "whisper", _selected_whisper_model(config, resolved=resolved), memoize=memoize
        )


def ensure_word_aligner_for_run(
    config: Mapping[str, Any] | None = None,
    *,
    from_step: str | None = None,
    only_step: str | None = None,
    skip_steps: list[str] | None = None,
    resolved: bool = False,
) -> None:
    """Raise ``ModelMissing`` when the run transcribes with forced alignment explicitly on.

    An unset flag falls back to Whisper's times and never raises. No-op when
    ``transcribe_tracks`` is not among the steps that would run.
    """
    if _transcribes(from_step, only_step, skip_steps):
        AsrOptions.from_defaults(
            dict(config if resolved and config is not None else merge_pipeline_config(config))
        ).forced_alignment.require()


def ensure_word_aligner_override_supported_for_run(
    config: Mapping[str, Any] | None = None,
    *,
    from_step: str | None = None,
    only_step: str | None = None,
    skip_steps: list[str] | None = None,
    resolved: bool = False,
) -> None:
    from podcast_mcp.engines.models.word_aligner import word_aligner_override_restriction

    if word_aligner_override_restriction() is not None:
        ensure_word_aligner_for_run(
            config,
            from_step=from_step,
            only_step=only_step,
            skip_steps=skip_steps,
            resolved=resolved,
        )


def run_lacks_word_aligner(
    config: Mapping[str, Any] | None = None, *, skip_steps: list[str] | None = None
) -> bool:
    """Whether this run would time words with the aligner if it were installed."""
    alignment = AsrOptions.from_defaults(dict(merge_pipeline_config(config))).forced_alignment
    return (
        _transcribes(None, None, skip_steps)
        and alignment.requested is not False
        and not alignment.installed
    )


def _transcribes(
    from_step: str | None, only_step: str | None, skip_steps: list[str] | None
) -> bool:
    from podcast_mcp.pipeline.runner import TRANSCRIBE_STEP, select_pipeline_steps

    selected = select_pipeline_steps(from_step, only_step, set(skip_steps or []))
    return TRANSCRIBE_STEP in {name for name, _ in selected}


def component_status(*, whisper_model: str | None = None) -> ComponentStatuses:
    """Host component readiness for Pipeline badges.

    ``whisper.state`` is ``installed`` only with both the faster-whisper import **and** on-disk
    weights for ``whisper_model`` (working-set / resolved preference).
    ``word-aligner`` is a recommended download (``tier: recommended``); the Precise word boundaries
    toggle follows ``build_config_payload()["forced_alignment"]`` for its effective state.
    """
    from podcast_mcp.engines.models.whisper import resolve_whisper_model
    from podcast_mcp.services.pipeline.bootstrap import model_status

    ffmpeg: FfmpegStatus
    try:
        from podcast_mcp.util.binaries import (
            IN_PROCESS_SOURCE,
            FFmpegPairResolutionError,
            in_process_problem,
            resolve_ffmpeg_pair,
        )

        pair = resolve_ffmpeg_pair(force_refresh=True)
        path = pair.ffmpeg
        if pair.is_in_process:
            problem = in_process_problem()
            ok = problem is None
            ffmpeg = {
                "state": "installed" if ok else "missing",
                "source": IN_PROCESS_SOURCE,
            }
            if problem is not None:
                ffmpeg["hint"] = problem
        else:
            ok = pair.is_available()
            ffmpeg = {
                "state": "installed" if ok else "missing",
                "path": path,
            }
            if not ok:
                ffmpeg["hint"] = (
                    "Install a matching FFmpeg 9.0.2 or later 9.x pair; see docs/setup.md"
                )
    except FFmpegPairResolutionError as exc:
        ffmpeg = {"state": "missing", "hint": str(exc)}

    whisper: Mapping[str, Any]
    try:
        import faster_whisper  # noqa: F401

        whisper = model_status("whisper", resolve_whisper_model(requested=whisper_model))
    except Exception as exc:
        log.debug("Whisper component status probe failed", exc_info=True)
        whisper = {
            "state": "missing",
            "hint": f"faster-whisper unavailable: {exc}",
        }

    rnnoise = model_status("rnnoise")

    # A recommended model: Studio lists it as missing only when forced alignment is
    # explicitly on without it (`forced_alignment.blocked`).
    word_aligner = model_status("word-aligner")

    return {
        "ffmpeg": ffmpeg,
        "whisper": whisper,
        "rnnoise": rnnoise,
        "word-aligner": word_aligner,
    }


def _untouched(defaults: dict[str, Any]) -> WorkingSet:
    return WorkingSet(
        config=copy.deepcopy(defaults),
        enabled_steps=default_enabled_steps(defaults),
        unattended=True,
        defaults=defaults,
    )


class PipelineConfigStore:
    """In-memory working-set staging keyed by resolved project path."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_path: dict[str, WorkingSet] = {}

    def _key(self, project_path: Path | str) -> str:
        return str(Path(project_path).expanduser().resolve())

    def get(self, project_path: Path | str, *, stage: bool = True) -> WorkingSet:
        """The staged working set, else the defaults (staged too unless ``stage`` is false).

        With ``stage`` false the result is a copy taken under the lock, so a caller reads one
        consistent set that it cannot change the staged one through.
        """
        key = self._key(project_path)
        with self._lock:
            ws = self._current(key)
            if ws is None:
                ws = _untouched(project_defaults(key))
                if stage:
                    self._by_path[key] = ws
            elif not stage:
                return copy.deepcopy(ws)
            return ws

    def peek(self, project_path: Path | str) -> WorkingSet | None:
        """The staged working set, or ``None`` when nothing is staged (never creates one)."""
        with self._lock:
            return self._current(self._key(project_path))

    def moved(self, old: Path | str, new: Path | str) -> None:
        """Keep what is staged for the episode at *old*, which is now at *new*."""
        with self._lock:
            staged = self._by_path.pop(self._key(old), None)
            self._by_path.pop(self._key(new), None)
            if staged is not None:
                self._by_path[self._key(new)] = staged

    def forget(self, project_path: Path | str) -> None:
        """Drop what an episode that was at this path before has staged: a new one starts there."""
        with self._lock:
            self._by_path.pop(self._key(project_path), None)

    def _current(self, key: str) -> WorkingSet | None:
        """The staged working set on today's defaults; the caller holds the lock.

        The defaults file and the Whisper model can change while Studio is open. What someone
        changed in this set stays, and everything else follows.
        """
        ws = self._by_path.get(key)
        if ws is None:
            return None
        defaults = project_defaults(key)
        if defaults == ws.defaults:
            return ws
        if ws.edited:
            changed = config_diff(ws.config, ws.defaults)
            config = deep_merge(defaults, changed, skip_private=False)
            steps = ws.enabled_steps
            if steps is not None and _step_switches(config) != _step_switches(ws.config):
                steps = sync_editorial_enabled_steps(set(steps), config)
            ws = dataclasses.replace(ws, config=config, enabled_steps=steps, defaults=defaults)
        else:
            ws = _untouched(defaults)
        self._by_path[key] = ws
        return ws

    def put(
        self,
        project_path: Path | str,
        *,
        config: Mapping[str, Any] | None = None,
        enabled_steps: list[str] | None = None,
        unattended: bool | None = None,
        reset: bool = False,
    ) -> WorkingSet:
        key = self._key(project_path)
        with self._lock:
            return self._put_locked(
                key,
                config=config,
                enabled_steps=enabled_steps,
                unattended=unattended,
                reset=reset,
            )

    def _put_locked(
        self,
        key: str,
        *,
        config: Mapping[str, Any] | None,
        enabled_steps: list[str] | None,
        unattended: bool | None,
        reset: bool,
    ) -> WorkingSet:
        """``put`` body; caller holds ``self._lock``. Run-only transcribe keys are not kept."""
        base = project_defaults(key)
        merged = None if config is None else dict(merge_pipeline_config(config, base=base))
        if merged is not None and isinstance(transcribe := merged.get("transcribe"), dict):
            for name in ("track_ids", "reuse_asr_cache", "retime_words", "protect_edited"):
                transcribe.pop(name, None)
        previous = self._current(key)
        fresh = _untouched(base)
        before = previous or fresh
        ws = dataclasses.replace(fresh if reset else before, edited=True)
        if ws.enabled_steps is None:
            previous_enabled = set(default_enabled_steps(ws.config))
        else:
            previous_enabled = set(ws.enabled_steps)
        switches = _step_switches(ws.config)
        if merged is not None:
            ws.config = merged
        if enabled_steps is not None:
            ws.enabled_steps = reconcile_enabled_steps(
                previous_enabled,
                set(enabled_steps),
            )
        elif config is not None and switches != _step_switches(ws.config):
            ws.enabled_steps = sync_editorial_enabled_steps(
                previous_enabled,
                ws.config,
            )
        if unattended is not None:
            ws.unattended = unattended
        if must_ask(Effect.STAGED_SETTINGS):
            refuse_agent_staged(
                before.config,
                ws.config,
                steps=(_steps_of(before), _steps_of(ws)),
                unattended=(before.unattended, ws.unattended),
            )
        self._by_path[key] = ws
        return ws

    def apply_patches(self, project_path: Path | str, patches: dict[str, Any]) -> WorkingSet:
        """Deep-merge ``patches`` onto the config staged *now*, in one locked step.

        Analyze measures against an earlier snapshot and can run for a while (it decodes
        audio). Merging only its patches keeps a config edit that landed during the scan
        (GUI ``PUT /api/pipeline/config``, MCP ``pipeline_set_config_tool``) instead of
        overwriting it with the stale snapshot.
        """
        key = self._key(project_path)
        with self._lock:
            current = self._current(key)
            base = current.config if current is not None else project_defaults(key)
            return self._put_locked(
                key,
                config=merge_pipeline_config(patches, base=base),
                enabled_steps=None,
                unattended=None,
                reset=False,
            )


def _steps_of(working: WorkingSet) -> list[str]:
    if working.enabled_steps is not None:
        return working.enabled_steps
    return default_enabled_steps(working.config)


_STORE = PipelineConfigStore()


def config_store() -> PipelineConfigStore:
    return _STORE


def _staged_config(project_path: Path | str) -> Mapping[str, Any] | None:
    """The config staged by an explicit write, or ``None`` (never creates a working set).

    A working set that ``get()`` auto-created for a read (``GET /api/pipeline/config``,
    ``pipeline_get_config_tool``) holds only shipped defaults and does not count as staged.
    """
    staged = config_store().peek(project_path)
    return staged.config if staged is not None and staged.edited else None


def run_defaults_for(project_path: Path | str) -> Mapping[str, Any]:
    """Config ``pipeline_run`` would use: the staged working set, else shipped defaults."""
    staged = _staged_config(project_path)
    return copy.deepcopy(staged) if staged is not None else project_defaults(project_path)


def asr_options_for(project_path: Path | str) -> AsrOptions:
    """ASR options ``pipeline_run`` would use: the staged working set, else shipped defaults.

    Read-only: an unstaged project gets no working-set entry.
    """
    return AsrOptions.from_defaults(dict(run_defaults_for(project_path)))


def prosody_params_for(project_path: Path | str) -> ProsodyParams | None:
    """The staged working set's ``prosody.*`` params, or ``None`` when nothing was staged by a write.

    Reading the config (``build_config_payload``) auto-creates an unedited working set,
    which does not count as staged (#721).

    ``None`` tells the prosody reader to trust the params stored in the cached profile:
    the working set is process-local, so an unstaged process cannot know which params
    the last run used (#721). Read-only: an unstaged project gets no working-set entry.
    """
    from podcast_mcp.engines.prosody import ProsodyParams

    staged = _staged_config(project_path)
    return ProsodyParams.from_defaults(dict(staged)) if staged is not None else None


def build_config_payload(project_path: Path | str) -> ConfigPayload:
    from podcast_mcp.engines.models.whisper import catalog_payload

    ws = config_store().get(project_path)
    defaults = load_defaults()
    selected = _selected_whisper_model(ws.config, resolved=True)
    components = component_status(whisper_model=selected)
    return {
        "defaults": defaults,
        "config": ws.config,
        "enabled_steps": list(
            ws.enabled_steps if ws.enabled_steps is not None else default_enabled_steps(ws.config)
        ),
        "unattended": ws.unattended,
        "steps": ordered_step_metas(),
        "params": param_fields_payload(),
        "components": components,
        # The Precise word boundaries toggle shows this resolved state, not the raw config
        # value: unset means on when the aligner is installed (#780).
        "forced_alignment": AsrOptions.from_defaults(ws.config).forced_alignment.report(),
        "whisper_models": catalog_payload(),
        "step_names": list(STEP_NAMES),
        "export_presets": studio_export_presets(
            ffmpeg_ready=components["ffmpeg"]["state"] == "installed"
        ),
    }


def analyze_working_set(
    project_path: Path,
    project: Any,
    *,
    apply: bool,
    cancel_check: Callable[[], bool] | None = None,
) -> AnalyzeWorkingSetResult:
    """Analyze against the staged working set; with ``apply``, merge only its patches back.

    Shared by the GUI ``kind=analyze`` job (``POST /api/pipeline/analyze``) and MCP
    ``pipeline_analyze_tool``. ``cancel_check`` stops the scan between dialogue tracks and
    is checked again before ``apply`` so a cancelled Analyze never patches the working set.
    """
    store = config_store()
    result = suggest_pipeline_tuning(
        project, base_config=store.get(project_path).config, cancel_check=cancel_check
    )
    if apply:
        # A cancel after this check still applies; the job keeps result (applied) on its cancelled snapshot.
        raise_if_cancel_requested(cancel_check, ANALYZE_CANCELLED)
        store.apply_patches(project_path, result["patches"])
        applied: AnalyzeWorkingSetResult = {
            "proposed_config": result["proposed_config"],
            "patches": result["patches"],
            "reasons": result["reasons"],
            "report_summary": result["report_summary"],
            "applied": True,
        }
        applied["config"] = build_config_payload(project_path)
        return applied
    return {
        "proposed_config": result["proposed_config"],
        "patches": result["patches"],
        "reasons": result["reasons"],
        "report_summary": result["report_summary"],
        "applied": False,
    }
