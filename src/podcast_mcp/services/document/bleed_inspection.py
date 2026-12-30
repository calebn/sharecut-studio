from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel
from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.bleed_restore_targets import (
    BleedRegionKind,
    BleedRestoreChangedError,
    BleedRestoreTarget,
    OccurrenceKind,
    merged_restore_choice,
    region_fragments,
    selected_occurrence,
    state_digest,
)
from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
from podcast_mcp.engines.debleed_pipeline import current_debleed_path, debleed_payload
from podcast_mcp.engines.dragged_clips import is_primary_track_clip
from podcast_mcp.engines.play_audit import RenderDependencies, stem_is_fresh
from podcast_mcp.engines.session_timeline import shift_at
from podcast_mcp.models import Clip, EpisodeProject, Track, TrackDebleed
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.timeline import SourceSpan
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.project_state import FileRevision, file_revision
from podcast_mcp.util.tracks import stem_path


class BleedRegion(BaseModel):
    model_config = {"extra": "forbid"}

    kind: BleedRegionKind
    actual_source: SourceSpan
    source: SourceSpan
    timeline: RangeInterval
    restore_state: Literal["available", "saved", "unavailable"]
    target: BleedRestoreTarget | None = None


class ClipBleedInspection(BaseModel):
    model_config = {"extra": "forbid"}

    clip_id: str
    track_id: str
    auto_reduction: bool = True
    plan_state: Literal["disabled", "ready", "unavailable_evidence"]
    artifact_state: Literal["missing", "stale", "current"]
    restore_state: Literal["none", "current", "changed_content", "unverified"]
    reasons: list[str]
    fade_sec: float | None
    reduction: Literal["mute", "attenuate"] | None
    attenuation_db: float | None
    saved_source_regions: list[SourceSpan]
    regions: list[BleedRegion]


class BleedRestoreResult(TypedDict):
    clip_id: str
    track_id: str
    history_head_id: str


class BleedGateState(TypedDict):
    gate: dict[str, Any]
    lanes: list[dict[str, Any]]


def _content(path: Path) -> tuple[str, FileRevision]:
    before = file_revision(path)
    digest = sha256_file(path)
    if file_revision(path) != before:
        raise BleedRestoreChangedError("The recording changed. Inspect the clip again.")
    return digest, before


def _gate_state(
    project: EpisodeProject, track_id: str, defaults: EffectiveConfig
) -> BleedGateState:
    _ = defaults
    track = project.track_by_id(track_id)
    payload = debleed_payload(project, track) if track is not None else {"active": False}
    return {
        "gate": payload,
        "lanes": ([track.model_dump(mode="json", exclude={"proxy"})] if track is not None else []),
    }


def _media_seal(
    project: EpisodeProject, track: Track, clip: Clip, path: Path, revision: FileRevision
) -> str:
    selected = project.source_by_id(clip.source_id) if clip.source_id else track.media
    assert selected is not None
    return state_digest(
        {"reference": selected.model_dump(mode="json"), "path": str(path), "revision": revision}
    )


def _clip_debleed(project: EpisodeProject, track: Track, clip: Clip) -> TrackDebleed | None:
    if not is_primary_track_clip(project, track.id, clip):
        return None
    return track.debleed if current_debleed_path(project, track) is not None else None


def _clip_restore_status(
    clip: Clip, sha: str | None
) -> tuple[Literal["none", "current", "changed_content", "unverified"], list[SourceSpan]]:
    restore = clip.bleed_restore
    if restore is None:
        return "none", []
    if sha is None:
        return "unverified", []
    if sha == restore.source_sha256:
        return "current", restore.regions
    return "changed_content", []


@dataclass(frozen=True)
class _InspectSnapshot:
    clip: Clip
    occurrence_kind: OccurrenceKind
    opening_head: str
    opening_clip: dict[str, Any]
    payload_digest: str
    dependencies: RenderDependencies | None
    dependencies_digest: str
    path: Path | None
    sha: str | None
    revision: FileRevision | None
    media_seal: str | None


def _capture_inspect_snapshot(
    project: EpisodeProject,
    clip: Clip,
    occurrence_kind: OccurrenceKind,
    track: Track,
    defaults: EffectiveConfig,
) -> _InspectSnapshot:
    opening_head = project.history.head_id()
    opening_clip = clip.model_dump(mode="json")
    payload = _gate_state(project, track.id, defaults)
    payload_digest = state_digest(payload)
    dependencies: RenderDependencies | None = None
    path: Path | None = None
    sha: str | None = None
    revision: FileRevision | None = None
    media_seal: str | None = None
    try:
        path = resolve_clip_audio_path(project, track, clip).resolve()
        dependencies = RenderDependencies.capture(project, track.id, (path,), defaults=defaults)
        sha, revision = _content(path)
        media_seal = _media_seal(project, track, clip, path, revision)
    except BleedRestoreChangedError:
        raise
    except (OSError, ValueError):
        sha = None
    dependencies_digest = state_digest(
        {
            "gate": payload,
            "render": dependencies.fingerprint if dependencies else None,
            "media": [(str(p), rev) for p, rev in dependencies.media] if dependencies else [],
        }
    )
    return _InspectSnapshot(
        clip=clip,
        occurrence_kind=occurrence_kind,
        opening_head=opening_head,
        opening_clip=opening_clip,
        payload_digest=payload_digest,
        dependencies=dependencies,
        dependencies_digest=dependencies_digest,
        path=path,
        sha=sha,
        revision=revision,
        media_seal=media_seal,
    )


def _build_bleed_regions(
    snap: _InspectSnapshot,
    track_id: str,
    debleed: TrackDebleed | None,
    saved: list[SourceSpan],
) -> list[BleedRegion]:
    candidates: list[tuple[BleedRegionKind, SourceSpan, str, bool]] = []
    if debleed is not None and debleed.spans:
        plan_digest = state_digest(debleed.model_dump(mode="json"))
        candidates.extend(
            (
                "late_gate",
                SourceSpan(start_s=span.start_s, end_s=span.end_s),
                plan_digest,
                True,
            )
            for span in debleed.spans
        )
    regions: list[BleedRegion] = []
    for kind, actual, plan_digest, eligible in candidates:
        covered, available = region_fragments(snap.clip, actual, saved)
        for source, is_saved in sorted(
            [(source, True) for source in covered] + [(source, False) for source in available],
            key=lambda item: item[0].start_s,
        ):
            target = None
            if (
                not is_saved
                and eligible
                and snap.sha
                and snap.media_seal
                and snap.dependencies is not None
            ):
                target = BleedRestoreTarget(
                    track_id=track_id,
                    occurrence_kind=snap.occurrence_kind,
                    clip=snap.clip,
                    kind=kind,
                    region=source,
                    media_seal=snap.media_seal,
                    source_sha256=snap.sha,
                    dependencies_digest=snap.dependencies_digest,
                    plan_digest=plan_digest,
                    expected_head_id=snap.opening_head,
                )
            regions.append(
                BleedRegion(
                    kind=kind,
                    actual_source=SourceSpan(start_s=actual.start_s, end_s=actual.end_s),
                    source=source,
                    timeline=RangeInterval(
                        start=source.start_s + shift_at(snap.clip, source.start_s),
                        end=source.end_s + shift_at(snap.clip, source.end_s - 1e-6),
                    ),
                    restore_state="saved" if is_saved else "available" if target else "unavailable",
                    target=target,
                )
            )
    return regions


def _verify_inspect_unmodified(
    snap: _InspectSnapshot,
    project: EpisodeProject,
    clip_id: str,
    track: Track,
    defaults: EffectiveConfig,
) -> None:
    current_clip, current_kind = selected_occurrence(project, clip_id, track.id)
    if (
        current_clip.model_dump(mode="json") != snap.opening_clip
        or current_kind != snap.occurrence_kind
        or project.history.head_id() != snap.opening_head
        or state_digest(_gate_state(project, track.id, defaults)) != snap.payload_digest
    ):
        raise BleedRestoreChangedError("The selected audio changed. Inspect the clip again.")
    if snap.path is not None and snap.revision is not None:
        try:
            current_path = resolve_clip_audio_path(project, track, current_clip).resolve()
            if (
                current_path != snap.path
                or file_revision(snap.path) != snap.revision
                or _media_seal(project, track, current_clip, snap.path, snap.revision)
                != snap.media_seal
            ):
                raise BleedRestoreChangedError("The recording changed. Inspect the clip again.")
        except OSError as exc:
            raise BleedRestoreChangedError(
                "The recording changed. Inspect the clip again."
            ) from exc
    if snap.dependencies is not None:
        try:
            snap.dependencies.validate(project, track.id, defaults=defaults)
        except ValueError as exc:
            raise BleedRestoreChangedError(
                "The selected audio changed. Inspect the clip again."
            ) from exc


def _inspect_locked(
    project: EpisodeProject, clip_id: str, track_id: str, defaults: EffectiveConfig
) -> ClipBleedInspection:
    clip, occurrence_kind = selected_occurrence(project, clip_id, track_id)
    track = project.track_by_id(track_id)
    assert track is not None
    snap = _capture_inspect_snapshot(project, clip, occurrence_kind, track, defaults)
    debleed = _clip_debleed(project, track, snap.clip)
    plan_state: Literal["disabled", "ready", "unavailable_evidence"] = (
        "ready" if debleed is not None else "disabled"
    )
    restore = snap.clip.bleed_restore
    restore_state, saved = _clip_restore_status(snap.clip, snap.sha)
    regions = _build_bleed_regions(snap, track_id, debleed, saved)
    artifact_state: Literal["missing", "stale", "current"] = "missing"
    if stem_path(project, track_id).is_file():
        artifact_state = (
            "current" if stem_is_fresh(project, track_id, defaults=defaults) else "stale"
        )
    _verify_inspect_unmodified(snap, project, clip_id, track, defaults)
    return ClipBleedInspection(
        clip_id=clip_id,
        track_id=track_id,
        auto_reduction=snap.clip.auto_reduction,
        plan_state=plan_state,
        artifact_state=artifact_state,
        restore_state=restore_state,
        reasons=[],
        fade_sec=0.02 if debleed is not None else None,
        reduction="attenuate" if debleed is not None else None,
        attenuation_db=debleed.reduction_db if debleed is not None else None,
        saved_source_regions=[span.model_copy(deep=True) for span in restore.regions]
        if restore
        else [],
        regions=regions,
    )


def inspect_clip_bleed(ws: ProjectWorkspace, clip_id: str, *, track_id: str) -> ClipBleedInspection:
    with ws.transaction() as project:
        return _inspect_locked(project, clip_id, track_id, ws.effective_config())


def restore_clip_bleed(ws: ProjectWorkspace, target: BleedRestoreTarget) -> BleedRestoreResult:
    if not isinstance(target, BleedRestoreTarget):
        raise BleedRestoreChangedError("Inspect the clip again before restoring audio.")
    with ws.transaction() as project:
        if project.history.head_id() != target.expected_head_id:
            raise BleedRestoreChangedError("The project changed. Inspect the clip again.")
        inspection = _inspect_locked(
            project, target.clip.id, target.track_id, ws.effective_config()
        )
        if not any(region.target == target for region in inspection.regions if region.target):
            raise BleedRestoreChangedError(
                "The selected reduction changed. Inspect the clip again."
            )

        def apply(current: EpisodeProject) -> None:
            clip, occurrence_kind = selected_occurrence(current, target.clip.id, target.track_id)
            clip.bleed_restore = merged_restore_choice(clip, target.source_sha256, target.region)
            if occurrence_kind == "implicit":
                current.clips.append(clip)
            else:
                selected = next(c for c in current.clips if c.id == target.clip.id)
                selected.bleed_restore = clip.bleed_restore

        ws.mutate(
            "before restore clip bleed",
            "after restore clip bleed",
            apply,
            operation="restore_clip_bleed",
            params={"clip_id": target.clip.id, "track_id": target.track_id},
        )
        return {
            "clip_id": target.clip.id,
            "track_id": target.track_id,
            "history_head_id": project.history.head_id(),
        }
