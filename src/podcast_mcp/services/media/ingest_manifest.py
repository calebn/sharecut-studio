"""Manifest serialization, YAML snippet, and report payload helpers for media ingest."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from podcast_mcp.ingest.import_folder import (
    FolderScan,
    ScannedFile,
    filename_stem_parts,
)
from podcast_mcp.ingest.manifest import IngestManifest, SessionConfig, SpeakerGroup
from podcast_mcp.models import EPISODE_PROJECT_FILENAME
from podcast_mcp.services.media.ingest_results import (
    ImportedFileRow,
    ImportFolderPayload,
    SuggestPayload,
    VerifyPayload,
    VerifySegment,
)
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.text import free_name, name_key


@dataclass
class SuggestCandidate:
    session_start_in_file_sec: float
    content_align_sec: float
    simultaneous_speech_sec: float
    correlation_peak: float | None = None


@dataclass
class SuggestResult:
    reference_speaker: str
    source_speaker: str
    recommended_session_starts: dict[str, float]
    recommended_content_offsets: dict[str, float]
    candidates: list[SuggestCandidate]
    yaml_snippet: str
    waveform_paths: list[str] = field(default_factory=list)
    drift_warning: str | None = None


@dataclass
class VerifyResult:
    status: str
    simultaneous_speech_sec: float
    window_start_sec: float
    window_end_sec: float
    per_track_segments: list[VerifySegment]
    warnings: list[str]
    play_commands: list[str]
    waveform_paths: list[str] = field(default_factory=list)


@dataclass
class AppliedConsolidation:
    track_ids: list[str]
    warnings: list[str] = field(default_factory=list)


@dataclass
class ImportFolderReport:
    audio_dir: str
    out_manifest: str | None
    dry_run: bool
    vendor_hint: str
    files: list[ImportedFileRow]
    skipped: list[ImportedFileRow]
    warnings: list[str]
    next_steps: list[str]
    written: bool


def _manual_session_start(manifest: IngestManifest, name: str) -> float:
    for g in manifest.speakers:
        if g.name == name and g.session_start_in_file_sec is not None:
            return g.session_start_in_file_sec
    return 0.0


def _frange(start: float, stop: float, step: float) -> list[float]:
    if step <= 0:
        raise CodedValueError("sweep step must be positive", code="ingest_sweep_step_invalid")
    out: list[float] = []
    v = start
    while v <= stop + 1e-9:
        out.append(round(v, 4))
        v += step
    return out


def _yaml_snippet_for_manifest(
    manifest: IngestManifest,
    session_starts: dict[str, float],
    content_offsets: dict[str, float],
    _primary_guest: str,
) -> str:
    data: dict[str, Any] = {}
    if manifest.session:
        data["session"] = manifest.session.model_dump(exclude_none=True)
    speakers: list[dict[str, Any]] = []
    for sp in manifest.speakers:
        row: dict[str, Any] = {"name": sp.name, "sources": list(sp.sources)}
        if sp.name in session_starts:
            row["session_start_in_file_sec"] = session_starts[sp.name]
        off = content_offsets.get(sp.name, 0.0)
        if sp.name != manifest.reference_speaker_name() and off:
            row["session_offset_sec"] = off
        speakers.append(row)
    data["speakers"] = speakers
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def suggest_result_to_dict(result: SuggestResult) -> SuggestPayload:
    return {
        "reference_speaker": result.reference_speaker,
        "source_speaker": result.source_speaker,
        "recommended_session_starts": result.recommended_session_starts,
        "recommended_content_offsets": result.recommended_content_offsets,
        "candidates": [
            {
                "session_start_in_file_sec": c.session_start_in_file_sec,
                "content_align_sec": c.content_align_sec,
                "simultaneous_speech_sec": c.simultaneous_speech_sec,
                "correlation_peak": c.correlation_peak,
            }
            for c in result.candidates
        ],
        "yaml_snippet": result.yaml_snippet,
        "waveform_paths": result.waveform_paths,
        "drift_warning": result.drift_warning,
    }


def import_folder_report_to_dict(result: ImportFolderReport) -> ImportFolderPayload:
    return {
        "audio_dir": result.audio_dir,
        "out_manifest": result.out_manifest,
        "dry_run": result.dry_run,
        "vendor_hint": result.vendor_hint,
        "files": result.files,
        "skipped": result.skipped,
        "warnings": result.warnings,
        "next_steps": result.next_steps,
        "written": result.written,
    }


def _apply_speaker_overrides(
    scan: FolderScan, speakers_override: Mapping[str, str] | None
) -> Mapping[str, str]:
    """Label every scanned file.

    Files given the same explicit label share one speaker (a host who restarted
    a recording has two takes on one mic). Scan-derived labels that collide, or
    that collide with an explicit label, still get a unique suffix.
    """
    explicit = {
        row.filename: _override_label(row.filename, speakers_override) for row in scan.files
    }
    used = {name_key(label) for label in explicit.values() if label}
    labels: dict[str, str] = {}
    for row in scan.files:
        labels[row.filename] = explicit[row.filename] or free_name(row.speaker_label, used)
    return labels


def _override_label(filename: str, speakers_override: Mapping[str, str] | None) -> str | None:
    if not speakers_override:
        return None
    if filename in speakers_override:
        return speakers_override[filename]
    return speakers_override.get(Path(filename).stem)


def _manifest_from_scan(scan: FolderScan, labels: Mapping[str, str]) -> IngestManifest:
    sources_by_label: dict[str, list[str]] = {}
    for row in scan.files:
        sources_by_label.setdefault(labels[row.filename], []).append(row.filename)
    speakers = [
        SpeakerGroup(name=name, sources=sources) for name, sources in sources_by_label.items()
    ]
    reference = _pick_reference_speaker(speakers)
    return IngestManifest(session=SessionConfig(reference_speaker=reference), speakers=speakers)


def _stem_is_host_token(stem: str) -> bool:
    return any(part.lower() == "host" for part in filename_stem_parts(stem))


def _pick_reference_speaker(speakers: list[SpeakerGroup]) -> str:
    for speaker in speakers:
        if any(_stem_is_host_token(Path(src).stem) for src in speaker.sources):
            return speaker.name
    return speakers[0].name


def _write_ingest_manifest(path: Path, manifest: IngestManifest) -> None:
    _assert_manifest_writable(path)
    if (dest := path.expanduser()).is_symlink():
        raise CodedValueError(
            f"refusing to write manifest through symlink: {path}", code="ingest_manifest_symlink"
        )
    data = manifest.model_dump(exclude_none=True)
    for key in ("align_anchors", "exclude"):
        if not data.get(key):
            data.pop(key, None)
    write_text_atomic(dest, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def _normalize_speakers_override(
    speakers_override: dict[str, str] | None,
) -> Mapping[str, str] | None:
    if not speakers_override:
        return None
    out: dict[str, str] = {}
    for key, value in speakers_override.items():
        label_key = key.strip()
        label_value = value.strip()
        if not label_key or not label_value:
            raise CodedValueError(
                "speakers_override keys and values must be non-empty",
                code="ingest_speakers_override_blank",
            )
        out[label_key] = label_value
    return out


def _import_warnings(
    scan: FolderScan,
    dest: Path,
    *,
    dry_run: bool,
) -> list[str]:
    # Colliding scan labels are suffixed and same-label overrides merge takes, so
    # the scan's duplicate-label warning never describes the written manifest.
    warnings = [w for w in scan.warnings if not w.startswith("duplicate speaker labels")]
    resolved_dest = dest.expanduser()
    if not dry_run and resolved_dest.is_file():
        warnings.append(f"overwriting existing manifest at {resolved_dest}")
    return warnings


def _assert_manifest_writable(path: Path) -> None:
    resolved = path.expanduser().resolve()
    for parent in [resolved, *resolved.parents]:
        if parent.name == "fixtures" and parent.parent.name == "tests":
            raise CodedValueError(
                "refusing to write ingest.yaml under tests/fixtures/",
                code="ingest_manifest_fixture_path",
            )


def _file_row(row: ScannedFile, speaker_label: str) -> ImportedFileRow:
    return {
        "filename": row.filename,
        "speaker_label": speaker_label,
        "duration_sec": round(row.duration_sec, 3),
        "sample_rate": row.sample_rate,
        "channels": row.channels,
    }


def _next_steps(audio_dir: Path, manifest: Path, *, dry_run: bool = False) -> list[str]:
    audio, man = str(audio_dir), str(manifest)
    steps = [
        f"podcast ingest suggest --audio-dir {audio!r} --manifest {man!r}",
        "Merge suggested session_start_in_file_sec values into ingest.yaml (suggest prints a fragment only)",
        f"podcast ingest consolidate --audio-dir {audio!r} --manifest {man!r} --project {EPISODE_PROJECT_FILENAME}",
    ]
    if dry_run:
        return ["Re-run without --dry-run to write ingest.yaml, then:", *steps]
    return [*steps, "Or run the pipeline after consolidate (transcribe_tracks → align_tracks)"]


def verify_result_to_dict(result: VerifyResult) -> VerifyPayload:
    return {
        "status": result.status,
        "simultaneous_speech_sec": result.simultaneous_speech_sec,
        "window_start_sec": result.window_start_sec,
        "window_end_sec": result.window_end_sec,
        "per_track_segments": result.per_track_segments,
        "warnings": result.warnings,
        "play_commands": result.play_commands,
        "waveform_paths": result.waveform_paths,
    }
