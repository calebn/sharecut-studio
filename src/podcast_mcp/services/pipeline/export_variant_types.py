from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.engines.mastering import MasterQcLimits, MasterTarget
from podcast_mcp.export.audio import ExportFormatSpec
from podcast_mcp.models import TimelineComment
from podcast_mcp.services.pipeline.service_results import VariantJobResult as VariantJobResult
from podcast_mcp.util.project_state import FileRevision

from .export_config import ExportSettingsEvidence


class _VariantValidationError(ValueError):
    pass


class MasterTargetRecord(TypedDict):
    integrated_lufs: float
    true_peak_db: float
    lra: float


class MasterQcLimitsRecord(TypedDict):
    lufs_tolerance_lu: float
    true_peak_tolerance_db: float


class VariantFormatRecord(TypedDict):
    ext: str
    codec: str | None
    format: str | None
    bitrate_kbps: int | None
    sample_rate: int | None
    channels: int | None
    extra_args: list[str]


class VariantFileRecord(TypedDict):
    sha256: str
    size: int


class VariantQcRecord(TypedDict):
    target: MasterTargetRecord
    limits: MasterQcLimitsRecord
    measured: dict[str, float | None]
    input_stats: dict[str, float] | None
    plan: str
    normalization_type: str | None
    limiter: dict[str, int | float | bool] | None
    issues: list[str]
    within_tolerance: bool


class VariantSourceRecord(TypedDict):
    kind: str
    premix_sha256: str
    master_source: str
    mix_hash: str
    mix_gains: list[list[str | float]]
    stem_state: list[list[str | int]]
    premix_revision: list[int]


class VariantReceipt(TypedDict):
    schema: int
    identity: str
    target: str
    master_target: MasterTargetRecord
    qc_limits: MasterQcLimitsRecord
    source_digest: str
    source: VariantSourceRecord
    master_semantics_rev: int
    variant_semantics_rev: int
    encoding_semantics_rev: int
    formats: list[VariantFormatRecord]
    metadata: dict[str, str]
    edit_head_id: str | None
    qc: VariantQcRecord
    files: dict[str, VariantFileRecord]


class ExportTarget(StrEnum):
    BROADCAST = "broadcast"
    PODCAST = "podcast"
    STREAMING = "streaming"


TARGET_INTEGRATED_LUFS: Mapping[ExportTarget, float] = MappingProxyType(
    {
        ExportTarget.BROADCAST: -23.0,
        ExportTarget.PODCAST: -16.0,
        ExportTarget.STREAMING: -14.0,
    }
)

VARIANT_SEMANTICS_REV = 1
ENCODING_SEMANTICS_REV = 2
RECEIPT_SCHEMA = 1
_BUNDLE_ID = re.compile(r"[0-9a-f]{64}\Z")
_EXT = re.compile(r"[a-z0-9]{1,8}\Z")
_PARTIAL = ".partial-"
_FORMAT_FIELDS = {
    "ext",
    "extension",
    "codec",
    "format",
    "bitrate_kbps",
    "sample_rate",
    "channels",
    "extra_args",
}
_MP3_SAMPLE_RATES = frozenset({44100, 48000, 32000, 22050, 24000, 16000, 11025, 12000, 8000})
_MP3_CHANNEL_COUNTS = frozenset({1, 2})


def _master_target_record(target: MasterTarget) -> MasterTargetRecord:
    return {
        "integrated_lufs": target.integrated_lufs,
        "true_peak_db": target.true_peak_db,
        "lra": target.lra,
    }


def _qc_limits_record(limits: MasterQcLimits) -> MasterQcLimitsRecord:
    return {
        "lufs_tolerance_lu": limits.lufs_tolerance_lu,
        "true_peak_tolerance_db": limits.true_peak_tolerance_db,
    }


def _format_record(spec: ExportFormatSpec) -> VariantFormatRecord:
    return {
        "ext": spec.ext,
        "codec": spec.codec,
        "format": spec.format,
        "bitrate_kbps": spec.bitrate_kbps,
        "sample_rate": spec.sample_rate,
        "channels": spec.channels,
        "extra_args": list(spec.extra_args),
    }


@dataclass(frozen=True)
class VariantQc:
    target: MasterTarget
    limits: MasterQcLimits
    measured: Mapping[str, float | None]
    input_stats: Mapping[str, float] | None
    plan: str
    normalization_type: str | None
    limiter: Mapping[str, Any] | None
    issues: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "measured", MappingProxyType(dict(self.measured)))
        if self.input_stats is not None:
            object.__setattr__(self, "input_stats", MappingProxyType(dict(self.input_stats)))
        if self.limiter is not None:
            object.__setattr__(self, "limiter", MappingProxyType(dict(self.limiter)))

    @property
    def within_tolerance(self) -> bool:
        return not self.issues

    def to_record(self) -> VariantQcRecord:
        return {
            "target": _master_target_record(self.target),
            "limits": _qc_limits_record(self.limits),
            "measured": dict(self.measured),
            "input_stats": dict(self.input_stats) if self.input_stats is not None else None,
            "plan": self.plan,
            "normalization_type": self.normalization_type,
            "limiter": dict(self.limiter) if self.limiter is not None else None,
            "issues": list(self.issues),
            "within_tolerance": self.within_tolerance,
        }


@dataclass(frozen=True)
class VariantExportResult:
    file_ids: tuple[str, ...]
    target: ExportTarget
    master: VariantQc
    edit_head_id: str | None
    applied_settings: ExportSettingsEvidence | None = None

    def job_result(self) -> VariantJobResult:
        from .export_config import variant_job_result

        return variant_job_result(self)


@dataclass(frozen=True)
class VariantFile:
    file_id: str
    name: str
    format: str
    target: ExportTarget
    source_digest: str
    size: int
    content_sha256: str
    path: Path
    tags_current: bool
    """Whether the title and show name in the file are the project's."""


class _SourcePayload(TypedDict):
    source_contract_rev: int
    source: str
    premix_sha256: str
    premix_revision: FileRevision
    master_source: str
    mix_hash: str
    mix_gains: list[tuple[str, float]]
    stems: list[tuple[str, str, FileRevision]]


@dataclass(frozen=True)
class _SourceCertificate:
    digest: str
    premix_sha256: str
    master_source: str
    mix_hash: str
    mix_gains: tuple[tuple[str, float], ...]
    stem_state: tuple[tuple[str, str, FileRevision], ...]
    premix_revision: FileRevision


@dataclass(frozen=True)
class NamedExportSettings:
    master_target: MasterTarget
    limits: MasterQcLimits
    formats: tuple[ExportFormatSpec, ...]


@dataclass(frozen=True)
class _VariantRequest:
    target: ExportTarget
    master_target: MasterTarget
    limits: MasterQcLimits
    formats: tuple[ExportFormatSpec, ...]
    metadata: tuple[tuple[str, str], ...]
    identity: str


@dataclass(frozen=True)
class VariantProjectCheckpoint:
    edit_head_id: str
    other_state: Mapping[str, Any]
    comments: tuple[TimelineComment, ...]
    guest_post_receipts: dict[str, bool]
