"""Explicit preview and replacement of an unchanged, single-clip saved segment."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NoReturn

from pydantic import BaseModel, ConfigDict

from podcast_mcp.edits.chapter_rules import chapter_in_second, chapter_title
from podcast_mcp.edits.segment_insert import SegmentAudio, check_layout
from podcast_mcp.engines.track_media import media_asset_from_path
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    FadeCurve,
    ReinsertClips,
    SourceRecording,
    Track,
    TrackRole,
    UnmuteSource,
)
from podcast_mcp.models.timeline import SegmentRef
from podcast_mcp.segments.model import SegmentFile
from podcast_mcp.segments.store import SegmentStore, sha256_file
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.segment_insert import copy_segment_audio
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import SEGMENT_SOURCE_PREFIX


class _SegmentUpdateReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    clip_id: str
    track_id: str
    segment_id: str
    segment_name: str
    installed_version: int
    target_version: int
    installed_content_sha256: str
    target_content_sha256: str
    timeline_start: float
    duration_sec: float
    revision: str


class SegmentUpdatePreview(_SegmentUpdateReport):
    dry_run: Literal[True] = True


class SegmentUpdateApplied(_SegmentUpdateReport):
    dry_run: Literal[False] = False
    operation: Literal["update_segment"] = "update_segment"
    affected_tracks: list[str]


def _unsupported(reason: str) -> NoReturn:
    raise CodedValueError(reason, code="segment_update_unsupported")


def _changed() -> NoReturn:
    raise CodedValueError(
        "The segment or episode changed since the preview. Preview the update again.",
        code="segment_update_changed",
    )


def _span_touches(clip: Clip, start: float, end: float | None) -> bool:
    return start <= clip.timeline_end and (end if end is not None else start) >= clip.timeline_start


def _suggestion_touches(clip: Clip, decision: EditDecision) -> bool:
    held = decision.command_proposal
    if held is not None and held.command_type == "UpdateSegment":
        # An update changes only its own clip, which is alone on its track.
        return False
    if decision.type is EditDecisionType.ADD_CHAPTER:
        return clip.timeline_start < decision.start < clip.timeline_end
    tracks = [*(decision.track_ids or []), *([decision.track_id] if decision.track_id else [])]
    return not tracks or clip.track_id in tracks


def _edit_touched(clip: Clip, edit: AppliedEditRecord) -> bool:
    """Whether the edit changed the clip. A cut names every track, also one it only moved."""
    if not edit.track_ids and edit.timeline_start is not None:  # An approved chapter, say.
        start, end = edit.timeline_start, edit.timeline_end or edit.timeline_start
        return start < clip.timeline_end and end > clip.timeline_start
    if clip.track_id not in edit.track_ids:
        return False
    if isinstance(edit.inverse, UnmuteSource):
        return any(span.track_id == clip.track_id for span in edit.inverse.spans)
    if not isinstance(edit.inverse, ReinsertClips):
        return True
    seams = [seam for seam in edit.inverse.tracks if seam.track_id == clip.track_id]
    return any(seam.pre or seam.post or seam.removed for seam in seams) or any(
        edge.track_id == clip.track_id for edge in edit.inverse.edges
    )


def _has_dependencies(project: EpisodeProject, clip: Clip) -> bool:
    track_id = clip.track_id
    editorial = project.editorial
    return (
        any(_suggestion_touches(clip, decision) for decision in editorial.edit_decisions)
        or any(_edit_touched(clip, row) for row in editorial.edit_log)
        or any(row.track_id == track_id for row in editorial.sound_actions)
        or any(
            track_id in row.lanes or track_id == row.crosstalk_lane
            for row in editorial.speaker_splits
        )
        or any(
            track_id in row.track_ids
            or track_id in row.track_follows.values()
            or any(
                anchor is not None and anchor.track_id == track_id
                for anchor in (row.anchor, row.end_anchor)
            )
            for row in editorial.session_suggestions
        )
        or any(row.track_id == track_id for row in project.transcript_data.per_track)
        or any(row.track_id == track_id for row in project.mix.automation_envelopes)
        or any(row.track_id == track_id for row in project.mix.processing_chains)
        or any(row.track_id == track_id for row in project.social.clip_candidates)
        or any(
            (not row.track_ids or track_id in row.track_ids)
            and (
                _span_touches(clip, row.timeline_start, row.timeline_end)
                or any(_span_touches(clip, span.start, span.end) for span in row.timeline_spans)
            )
            for row in project.review.comments
        )
    )


def _same_length(file_sec: float | None, layout_sec: float) -> bool:
    """A file is a whole number of samples long, and its clip in the layout need not be."""
    return file_sec is not None and abs(file_sec - layout_sec) < 1e-3


def _check_layout(old: SegmentFile, new: SegmentFile) -> None:
    for segment in (old, new):
        check_layout(segment)
        if (
            segment.role is TrackRole.DIALOGUE
            or len(segment.clips) != 1
            or len(segment.media) != 1
            or segment.clips[0].offset_sec != 0
            or segment.clips[0].lane != 0
            or segment.transcript_words
        ):
            _unsupported("Only a single non-dialogue segment clip can be updated here.")
    a, b = old.clips[0], new.clips[0]
    if (
        old.role != new.role
        or old.kind != new.kind
        or old.duck_under_dialogue != new.duck_under_dialogue
        or old.chapter_title != new.chapter_title
        or a.model_dump(exclude={"audio"}) != b.model_dump(exclude={"audio"})
    ):
        _unsupported("The newer version has a different layout or mix. Keep the inserted audio.")


def _check_clip(
    project: EpisodeProject, clip: Clip, track: Track, old: SegmentFile
) -> SourceRecording:
    saved = old.clips[0]
    sha = old.media[saved.audio].sha256
    source = project.source_by_id(clip.source_id or "")
    if (
        track.role != old.role
        or track.media is not None
        or track.room_tone is not None
        or track.gate_fill is not None
        or track.debleed is not None
        or track.debleed_disabled
        or track.proxy is not None
        or track.fader_db != old.fader_db
        or track.gain_db != 0
        or track.muted
        or sum(row.track_id == track.id for row in project.clips) != 1
        or clip.source_id != f"{SEGMENT_SOURCE_PREFIX}{sha}"
        or clip.source_start != 0
        or clip.source_end != saved.duration_sec
        or clip.fade_in_ms != saved.fade_in_ms
        or clip.fade_out_ms != saved.fade_out_ms
        or clip.fade_in_curve != FadeCurve.LINEAR
        or clip.fade_out_curve != FadeCurve.LINEAR
        or clip.join_in_mode != saved.join_in_mode
        or clip.gain_db != 0
        or clip.timing is not None
        or clip.mute_regions
        or not clip.auto_reduction
        or clip.bleed_restore is not None
        or source is None
        or not _same_length(source.duration_sec, saved.duration_sec)
        or source.path != f"raw/segment-{sha}{Path(saved.audio).suffix}"
        or source.offset_sec != 0
        or _has_dependencies(project, clip)
    ):
        _unsupported("This inserted clip or its track has changed. Keep the inserted audio.")
    if (
        chapter_title(old.chapter_title or "")
        and chapter_in_second(project.editorial.chapters, clip.timeline_start) is None
    ):
        _unsupported("The segment's chapter has changed. Keep the inserted audio.")
    if any(
        clip.timeline_start < marker.time < clip.timeline_end
        for marker in project.editorial.chapters
    ):
        _unsupported("The inserted clip contains a chapter. Keep the inserted audio.")
    try:
        actual = sha256_file(Path(project.workspace_dir) / source.path)
    except OSError:
        _unsupported("The inserted audio cannot be read. Keep the inserted audio.")
    if actual != sha:
        _unsupported("The inserted audio has changed. Keep the inserted audio.")
    return source


@dataclass(frozen=True)
class _Plan:
    report: SegmentUpdatePreview
    new: SegmentFile
    clip: Clip
    target: SegmentAudio


def _target_audio(
    project: EpisodeProject, library: SegmentStore, new: SegmentFile, source: SourceRecording
) -> SegmentAudio:
    name = new.clips[0].audio
    sha = new.media[name].sha256
    path = f"raw/segment-{sha}{Path(name).suffix}"
    asset = media_asset_from_path(library.path(new.id, new.version) / name, store_path=path)
    if (
        not _same_length(asset.duration_sec, new.clips[0].duration_sec)
        or asset.sample_rate != source.sample_rate
        or asset.channels != source.channels
        or not asset.sample_rate
        or not asset.channels
    ):
        _unsupported("The newer audio has a different duration or channel layout.")
    intended = SegmentAudio(
        source_id=f"{SEGMENT_SOURCE_PREFIX}{sha}",
        path=path,
        duration_sec=float(asset.duration_sec or 0.0),
        sample_rate=asset.sample_rate,
        channels=asset.channels,
    )
    existing = project.source_by_id(intended.source_id)
    if existing is not None and (
        existing.path != path
        or existing.duration_sec != intended.duration_sec
        or existing.sample_rate != intended.sample_rate
        or existing.channels != intended.channels
    ):
        _unsupported("The newer audio conflicts with a source already in this episode.")
    destination = Path(project.workspace_dir) / path
    if destination.exists():
        if sha256_file(destination) != sha:
            _unsupported("The newer audio conflicts with audio already in this episode.")
    elif existing is not None:
        _unsupported("The newer audio conflicts with a missing source in this episode.")
    return intended


def _plan(project: EpisodeProject, clip_id: str, version: int, library: SegmentStore) -> _Plan:
    clip = next((row for row in project.clips if row.id == clip_id), None)
    if clip is None or clip.segment_ref is None:
        _unsupported("Select an inserted segment clip to update.")
    ref = clip.segment_ref
    track = project.track_by_id(clip.track_id)
    if track is None:
        _unsupported("The inserted segment's track has changed.")
    versions = library.versions(ref.segment_id)
    if not versions or version != versions[-1] or version <= ref.version:
        _changed()
    old = library.read_version(ref.segment_id, ref.version, hash_content=True)
    new = library.read_version(ref.segment_id, version, hash_content=True)
    if old.content_sha256 != ref.content_sha256 or old.content_sha256 == new.content_sha256:
        _changed()
    _check_layout(old, new)
    source = _check_clip(project, clip, track, old)
    target = _target_audio(project, library, new, source)
    state = {
        "clip": clip.model_dump(mode="json"),
        "track": track.model_dump(mode="json"),
        "source": source.model_dump(mode="json"),
        "old": old.model_dump(mode="json"),
        "new": new.model_dump(mode="json"),
        "chapters": [row.model_dump(mode="json") for row in project.editorial.chapters],
        "workspace": str(project.workspace_dir),
    }
    revision = (
        "su-"
        + hashlib.sha256(
            json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    return _Plan(
        report=SegmentUpdatePreview(
            clip_id=clip.id,
            track_id=track.id,
            segment_id=ref.segment_id,
            segment_name=new.name,
            installed_version=ref.version,
            target_version=version,
            installed_content_sha256=ref.content_sha256,
            target_content_sha256=new.content_sha256,
            timeline_start=clip.timeline_start,
            duration_sec=clip.source_end - clip.source_start,
            revision=revision,
        ),
        new=new,
        clip=clip,
        target=target,
    )


def preview_segment_update(
    ws: ProjectWorkspace, clip_id: str, version: int, *, store: SegmentStore | None = None
) -> SegmentUpdatePreview:
    """Verify the installed and target versions without saving anything."""
    return _plan(ws.project, clip_id, version, store or SegmentStore()).report


def update_saved_segment(
    project: EpisodeProject,
    clip_id: str,
    version: int,
    *,
    expected_revision: str,
    store: SegmentStore | None = None,
) -> SegmentUpdateApplied:
    """Replace one independently editable segment on the exact previewed scope."""
    library = store or SegmentStore()
    plan = _plan(project, clip_id, version, library)
    if plan.report.revision != expected_revision:
        _changed()
    audio = plan.target
    if not (Path(project.workspace_dir) / audio.path).exists():
        copied = copy_segment_audio(
            Path(project.workspace_dir), plan.new, library.path(plan.new.id, plan.new.version)
        )[plan.new.clips[0].audio]
        if copied != audio:
            _changed()
    existing = project.source_by_id(audio.source_id)
    if existing is None:
        project.sources.append(
            SourceRecording(
                id=audio.source_id,
                path=audio.path,
                label=f"{plan.new.name} ({plan.new.clips[0].audio})",
                duration_sec=audio.duration_sec,
                sample_rate=audio.sample_rate,
                channels=audio.channels,
            )
        )
    track = project.track_by_id(plan.clip.track_id)
    assert track is not None, "the plan checked it"
    track.fader_db = plan.new.fader_db
    plan.clip.source_id = audio.source_id
    plan.clip.segment_ref = SegmentRef(
        segment_id=plan.new.id,
        version=plan.new.version,
        content_sha256=plan.new.content_sha256,
    )
    return SegmentUpdateApplied(
        **plan.report.model_dump(exclude={"dry_run"}), affected_tracks=[plan.clip.track_id]
    )
