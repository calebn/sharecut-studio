from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

import yaml
from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig, join_micro_fade_ms, mix_peak_ceiling_db
from podcast_mcp.engines.asr_options import AsrOptions
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.mastering import MasterQcLimits, MasterTarget
from podcast_mcp.engines.play_audit import mastered_path, mix_gains
from podcast_mcp.export.audio import ExportFormatSpec
from podcast_mcp.export.episode import resolve_episode_audio_plan
from podcast_mcp.export.render_record import (
    ExportRenderEvidence,
    _typed_recipe,
    build_settings_evidence_record,
    cached_file_sha256,
    inspect_export_currency,
)
from podcast_mcp.export.transcript import CaptionLimits, resolve_caption_limits
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import export_in_progress

if TYPE_CHECKING:
    from podcast_mcp.services.pipeline.service_results import (
        DeliverExportStatus,
        ExportMasterQcStatus,
        VariantJobResult,
    )

    from .export_variant import ExportTarget, VariantExportResult

log = logging.getLogger(__name__)


class MasterTargetRecord(TypedDict):
    integrated_lufs: float
    true_peak_db: float
    lra: float


class MasterQcLimitsRecord(TypedDict):
    lufs_tolerance_lu: float
    true_peak_tolerance_db: float


AudioFormat = Literal["mp3", "m4a", "aac", "opus", "ogg", "flac", "wav", "other"]


_PUBLIC_AUDIO_FORMATS: dict[str, AudioFormat] = {
    value: cast(AudioFormat, value) for value in get_args(AudioFormat) if value != "other"
}


class ExportSettingsRecord(TypedDict):
    version: Literal[1]
    basis: str
    target: Literal["broadcast", "podcast", "streaming"] | None
    master_target: MasterTargetRecord
    qc_limits: MasterQcLimitsRecord
    audio_formats: list[AudioFormat]


class ExportSettingsAvailableRecord(TypedDict):
    status: Literal["available"]
    settings: ExportSettingsRecord


class ExportSettingsUnavailableRecord(TypedDict):
    status: Literal["unavailable"]
    code: Literal["export_settings_unavailable"]


ExportSettingsReadRecord = ExportSettingsAvailableRecord | ExportSettingsUnavailableRecord


@dataclass(frozen=True)
class ExportSettingsEvidence:
    basis: str
    target: ExportTarget | None
    master_target: MasterTarget
    qc_limits: MasterQcLimits
    audio_formats: tuple[AudioFormat, ...]

    def to_record(self) -> ExportSettingsRecord:
        return {
            "version": 1,
            "basis": self.basis,
            "target": self.target.value if self.target is not None else None,
            "master_target": {
                "integrated_lufs": self.master_target.integrated_lufs,
                "true_peak_db": self.master_target.true_peak_db,
                "lra": self.master_target.lra,
            },
            "qc_limits": {
                "lufs_tolerance_lu": self.qc_limits.lufs_tolerance_lu,
                "true_peak_tolerance_db": self.qc_limits.true_peak_tolerance_db,
            },
            "audio_formats": list(self.audio_formats),
        }


def export_settings_evidence(
    target: ExportTarget | None,
    master_target: MasterTarget,
    limits: MasterQcLimits,
    formats: tuple[ExportFormatSpec, ...],
) -> ExportSettingsEvidence | None:
    try:
        built = build_settings_evidence_record(
            target.value if target is not None else None,
            master_target,
            limits,
            formats,
            _PUBLIC_AUDIO_FORMATS,
            recipe_encoder=_typed_recipe,
        )
        if built is None:
            return None
        basis, record = built
        return ExportSettingsEvidence(
            basis,
            target,
            master_target,
            limits,
            tuple(cast(list[AudioFormat], record["audio_formats"])),
        )
    except Exception:
        log.debug("Failed to build export settings evidence", exc_info=True)
        return None


def canonical_export_defaults(
    defaults: EffectiveConfig, formats: list[dict[str, Any]] | None
) -> EffectiveConfig:
    if formats is not None:
        return {**defaults, "export": {**defaults.get("export", {}), "formats": deepcopy(formats)}}
    return defaults


def canonical_settings_evidence(
    defaults: EffectiveConfig, formats: tuple[ExportFormatSpec, ...]
) -> ExportSettingsEvidence | None:
    try:
        return export_settings_evidence(
            None,
            MasterTarget.from_defaults(defaults),
            MasterQcLimits.from_defaults(defaults),
            formats,
        )
    except Exception:
        log.debug("Failed to build canonical export settings evidence", exc_info=True)
        return None


def read_export_settings(
    path: Path, formats: list[dict[str, Any]] | None = None, target: ExportTarget | None = None
) -> ExportSettingsReadRecord:
    from .config import run_defaults_for
    from .export_variant import resolve_named_settings

    try:
        defaults = dict(run_defaults_for(path))
        if target is None:
            defaults = canonical_export_defaults(defaults, formats)
            evidence = canonical_settings_evidence(
                defaults, resolve_episode_audio_plan(defaults.get("export", {}))
            )
        else:
            settings = resolve_named_settings(target, defaults, formats)
            evidence = export_settings_evidence(
                target, settings.master_target, settings.limits, settings.formats
            )
        if evidence is not None:
            return {"status": "available", "settings": evidence.to_record()}
    except Exception:
        log.debug("Failed to read export settings for %s", path.name, exc_info=True)
    return {"status": "unavailable", "code": "export_settings_unavailable"}


def export_config_snapshot(load_config: Callable[[], EffectiveConfig]) -> EffectiveConfig | None:
    try:
        return deepcopy(load_config())
    except (OSError, UnicodeError, yaml.YAMLError):
        return None


def require_source_config(project: EpisodeProject, defaults: EffectiveConfig) -> None:
    try:
        mix = defaults.get("mix")
        if mix is not None and not isinstance(mix, Mapping):
            raise TypeError("mix must be a mapping or null")
        mix_peak_ceiling_db(defaults)
        for track_id in mix_gains(project):
            if any(clip.timing is not None for clip in clips_for_track(project, track_id)):
                cuts = defaults.get("inaudible_cuts")
                if cuts is not None and not isinstance(cuts, Mapping):
                    raise TypeError("inaudible_cuts must be a mapping or null")
                join_micro_fade_ms(defaults)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CodedValueError(
            "The mix settings are invalid. Correct the pipeline settings and retry.",
            code="pipeline_config_value_invalid",
        ) from exc


def transcript_comparison_limits(
    project: EpisodeProject, defaults: EffectiveConfig | None, formats: Sequence[str]
) -> CaptionLimits | None:
    if defaults is None:
        return None
    try:
        export = defaults.get("export", {})
        if not isinstance(export, Mapping):
            return None
        captions = export.get("captions")
        if captions is not None and not isinstance(captions, Mapping):
            return None
        limits = resolve_caption_limits(export)
        if any(fmt in ("txt", "md") for fmt in formats) and (
            project.transcripts or project.combined_transcript is None
        ):
            AsrOptions.from_defaults(defaults, strict_inputs=True)
    except (TypeError, ValueError, OverflowError):
        return None
    return limits


def variant_job_result(variant: VariantExportResult) -> VariantJobResult:
    """Serialize a variant export outcome into the typed job-result dict."""
    out: VariantJobResult = {
        "file_ids": list(variant.file_ids),
        "target": variant.target.value,
        "master": variant.master.to_record(),
        "edit_head_id": variant.edit_head_id,
    }
    if variant.applied_settings is not None:
        out["applied_settings"] = variant.applied_settings.to_record()
    return out


def parse_export_target(target: str | None) -> ExportTarget | None:
    """Parse an optional named loudness target or raise ``export_target_invalid``."""
    from .export_variant import ExportTarget

    if target is None:
        return None
    normalized = target.strip().lower()
    if not normalized:
        return None
    try:
        return ExportTarget(normalized)
    except ValueError as exc:
        allowed = ", ".join(item.value for item in ExportTarget)
        raise CodedValueError(
            f"Unknown export loudness target {target!r}. Choose one of: {allowed}.",
            code="export_target_invalid",
        ) from exc


def _finite_number(value: object) -> float | None:
    return (
        float(value)
        if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
        else None
    )


def _another_master(project: EpisodeProject, evidence: ExportRenderEvidence | None) -> bool:
    """Whether a master made later, for a video or a clip, took the place of the exported one."""
    if evidence is None:
        return False
    digest = cached_file_sha256(mastered_path(project))
    return digest is not None and digest != evidence.mastered_sha256


def deliver_export_status(
    ws: ProjectWorkspace,
    *,
    server_export_running: bool = False,
) -> DeliverExportStatus:
    """Whole-episode export currency, master QC peak status, and cross-process marker state."""
    from podcast_mcp.pipeline import steps as pipeline_steps

    ws.reload()
    project = ws.project
    marker_held = export_in_progress(project.workspace_path())
    running = server_export_running or marker_held
    marker_only = marker_held and not server_export_running
    currency = inspect_export_currency(project, running=running)
    evidence = currency.evidence
    applied = evidence.applied_settings if evidence is not None else None
    settings_res = read_export_settings(ws.path)
    configured = settings_res["settings"] if settings_res["status"] == "available" else None
    unavailable_code = settings_res["code"] if settings_res["status"] == "unavailable" else None

    raw_qc = pipeline_steps.read_master_qc(project)
    defaults = ws.effective_config()
    try:
        default_tolerance = MasterQcLimits.from_defaults(defaults).true_peak_tolerance_db
    except (TypeError, ValueError, OverflowError):
        default_tolerance = MasterQcLimits().true_peak_tolerance_db
    try:
        default_target = MasterTarget.from_defaults(defaults)
    except (TypeError, ValueError, OverflowError):
        default_target = MasterTarget()
    qc_summary: ExportMasterQcStatus | None = None
    if raw_qc is not None or applied is not None:
        applied_target = applied["master_target"] if applied is not None else {}
        applied_limits = applied["qc_limits"] if applied is not None else {}
        target_lufs = _finite_number(
            applied_target.get("integrated_lufs") if isinstance(applied_target, Mapping) else None
        )
        if target_lufs is None and raw_qc is not None:
            target_lufs = _finite_number(raw_qc.get("target_integrated_lufs"))
        target_peak = _finite_number(
            applied_target.get("true_peak_db") if isinstance(applied_target, Mapping) else None
        )
        if target_peak is None and raw_qc is not None:
            target_peak = _finite_number(raw_qc.get("target_true_peak_db"))
        if target_peak is None:
            target_peak = default_target.true_peak_db
        tol = _finite_number(
            applied_limits.get("true_peak_tolerance_db")
            if isinstance(applied_limits, Mapping)
            else None
        )
        tolerance = tol if tol is not None else default_tolerance
        measured = raw_qc.get("measured") if isinstance(raw_qc, Mapping) else None
        if _another_master(project, evidence):
            measured = None
        measured_lufs = (
            _finite_number(measured.get("integrated_lufs"))
            if isinstance(measured, Mapping)
            else None
        )
        measured_peak = (
            _finite_number(measured.get("true_peak_db")) if isinstance(measured, Mapping) else None
        )
        too_loud = (
            measured_peak is not None
            and target_peak is not None
            and measured_peak > target_peak + tolerance
        )
        configured_lufs = (
            float(configured["master_target"]["integrated_lufs"])
            if configured is not None
            else None
        )
        loudness_changed_lufs = (
            configured_lufs
            if configured_lufs is not None
            and target_lufs is not None
            and not math.isclose(configured_lufs, target_lufs, abs_tol=1e-6)
            else None
        )
        qc_summary = {
            "target_integrated_lufs": target_lufs,
            "target_true_peak_db": target_peak,
            "qc_true_peak_tolerance_db": tolerance,
            "measured_integrated_lufs": measured_lufs,
            "measured_true_peak_db": measured_peak,
            "too_loud": too_loud,
            "loudness_changed_lufs": loudness_changed_lufs,
        }

    return {
        "exporting": running,
        "marker_only_exporting": marker_only,
        "currency": currency.status,
        "export_id": evidence.export_id if evidence is not None else None,
        "finished_at": evidence.finished_at if evidence is not None else None,
        "edit_head_id": evidence.edit_head_id
        if evidence is not None
        else (str(currency.record["edit_head_id"]) if currency.record is not None else None),
        "applied_settings": applied,
        "configured_settings": configured,
        "configured_unavailable_code": unavailable_code,
        "master_qc": qc_summary,
    }
