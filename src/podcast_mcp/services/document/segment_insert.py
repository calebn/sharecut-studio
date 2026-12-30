"""Insert a saved segment into an episode, as one undoable edit."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from functools import partial
from pathlib import Path

from podcast_mcp.edits.segment_insert import (
    Placement,
    SegmentAudio,
    check_layout,
    check_placement,
    check_position,
    insert_segment,
    segment_chapter,
    timeline_end,
)
from podcast_mcp.engines.track_media import media_asset_from_path
from podcast_mcp.models import EpisodeProject
from podcast_mcp.segments.model import SegmentFile
from podcast_mcp.segments.position import parse_position
from podcast_mcp.segments.store import SegmentStore, sha256_file
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.segment_insert_results import (
    ChapterMove,
    CommentMove,
    SegmentInsertApplied,
    SegmentInsertPreview,
)
from podcast_mcp.util.atomic_file import retry_windows_sharing
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import SEGMENT_SOURCE_PREFIX


def _mismatch(segment: SegmentFile, name: str) -> CodedValueError:
    return CodedValueError(
        f"The audio file {name} of segment {segment.name!r} does not match its recorded hash.",
        code="segment_hash_mismatch",
    )


def copy_segment_audio(
    workspace_dir: Path, segment: SegmentFile, folder: Path
) -> Mapping[str, SegmentAudio]:
    """Copy each audio file of a stored segment into ``raw/`` and check the copy's hash.

    The name is the content hash, so inserting the same segment twice stores its audio once.
    The hash is checked on the copy, not the library file, so a file changed after the
    library read it cannot get in. A refused insert can leave already verified copies in
    ``raw/``; a later insert reuses their names.
    """
    raw = workspace_dir / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    out: dict[str, SegmentAudio] = {}
    for name, entry in segment.media.items():
        dest = raw / f"segment-{entry.sha256}{Path(name).suffix}"
        # Always a fresh copy: a file already at the name is never trusted or probed.
        fd, tmp_name = tempfile.mkstemp(prefix=".segment-", suffix=Path(name).suffix, dir=raw)
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            shutil.copyfile(folder / name, tmp)
            if sha256_file(tmp) != entry.sha256:
                raise _mismatch(segment, name)
            asset = media_asset_from_path(tmp, store_path=f"raw/{dest.name}")
            retry_windows_sharing(partial(os.replace, tmp, dest))
        except OSError as exc:
            raise CodedValueError(
                f"The audio file {name} of segment {segment.name!r} could not be copied: "
                f"{exc.strerror or exc}.",
                code="segment_write_failed",
            ) from exc
        finally:
            tmp.unlink(missing_ok=True)
        out[name] = SegmentAudio(
            source_id=f"{SEGMENT_SOURCE_PREFIX}{entry.sha256}",
            path=asset.path,
            duration_sec=float(asset.duration_sec or 0.0),
            sample_rate=int(asset.sample_rate or 0),
            channels=int(asset.channels or 0),
        )
    return out


def timeline_revision(project: EpisodeProject) -> str:
    """A short token for what a segment insert reads and moves on ``project``.

    It covers every clip's place (track, timeline and source span); each track's id, role,
    label and speaker (they pick the lane a segment lands on, the names of new tracks and which
    tracks ripple); the chapters; each review comment's span and spans; and each pending edit's
    tracks, span, timebase, whether it is applied or exact, and the witnesses that move with it.
    A dry run reports it as ``timeline_revision``; an insert given it as ``expected_revision`` is
    refused with ``segment_timeline_changed`` when any of those changed since, so it never applies
    to a timeline its dry run did not see. A comment's text, a clip's level and other edits that
    leave all of that alone do not change it.
    """
    state = {
        "clips": sorted(
            (c.id, c.track_id, c.timeline_start, c.timeline_end, c.source_start, c.source_end)
            for c in project.clips
        ),
        "tracks": [(t.id, t.role.value, t.label, t.speaker) for t in project.tracks],
        "chapters": sorted((c.time, c.title) for c in project.editorial.chapters),
        "comments": sorted(
            (
                c.id,
                c.timeline_start,
                c.timeline_end,
                [(r.start, r.end) for r in c.timeline_spans],
            )
            for c in project.review.comments
        ),
        # Sorted by id and track alone: the rest mixes None, lists and dicts.
        "pending": sorted(
            [
                (
                    e.id,
                    e.track_id,
                    e.track_ids,
                    e.start,
                    e.end,
                    e.timebase,
                    e.applied,
                    e.exact_range is not None,
                    e.source_timeline_span.model_dump(mode="json")
                    if e.source_timeline_span
                    else None,
                    e.cut_speech.model_dump(mode="json") if e.cut_speech else None,
                )
                for e in project.editorial.edit_decisions
            ],
            key=lambda entry: (entry[0], entry[1]),
        ),
    }
    digest = hashlib.sha256(json.dumps(state, separators=(",", ":")).encode()).hexdigest()
    return f"tl-{digest[:16]}"


def check_timeline_revision(project: EpisodeProject, expected: str | None) -> None:
    """Refuse with ``segment_timeline_changed`` unless ``expected`` is ``project``'s revision.

    ``None`` means the caller did not ask for the check (an insert without a dry run).
    """
    if expected is None:
        return
    current = timeline_revision(project)
    if current != expected:
        raise CodedValueError(
            f"The timeline changed since the dry run that reported {expected!r} (it is now "
            f"{current!r}). Run the dry run again, check what would move, then insert with "
            "the new revision.",
            code="segment_timeline_changed",
        )


def resolve_insert_position(project: EpisodeProject, at: object) -> float:
    """``start``, ``end`` or seconds, as a second on ``project``'s timeline.

    The one place the words are read: ``end`` is the end of ``project`` as it is now, so call
    it on the project you are about to edit. Raises ``segment_position_out_of_range`` for
    anything else (see :func:`podcast_mcp.segments.position.parse_position`).
    """
    parsed = parse_position(at)
    if parsed == "start":
        return 0.0
    if parsed == "end":
        return timeline_end(project)
    return parsed


def insert_saved_segment(
    ws: ProjectWorkspace,
    segment_id: str,
    at: float | str,
    *,
    version: int | None = None,
    store: SegmentStore | None = None,
    placement: Placement = "ripple",
    expected_revision: str | None = None,
) -> SegmentInsertApplied:
    """Insert a library segment at ``at`` (seconds, ``start`` or ``end``); later content moves.

    ``placement="own_lane"`` moves nothing and puts every lane on a new track (refused for a
    dialogue segment with ``segment_placement_unsupported``; an unknown value is
    ``segment_placement_invalid``). The new lane plays at the level the segment was saved with (its `fader_db`); only ducking lowers it.

    ``end`` is read inside the document lock, so an edit saved meanwhile is not split. The audio is copied into the project and its hash checked. The edit is one undo step.
    ``expected_revision`` is the ``timeline_revision`` a dry run reported: it is checked before
    the copy and again under the lock, and a timeline that changed since is refused.
    Errors: ``segment_unknown``, ``segment_hash_mismatch``, ``segment_media_invalid``,
    ``segment_write_failed``, ``segment_position_out_of_range``, ``segment_timeline_changed``.
    """
    library = store or SegmentStore()
    segment = library.get(segment_id, version)
    check_placement(segment, placement)
    check_timeline_revision(ws.project, expected_revision)
    early = resolve_insert_position(ws.project, at)
    check_position(ws.project, early)
    check_layout(segment)
    audio = copy_segment_audio(
        Path(ws.project.workspace_dir), segment, library.path(segment.id, segment.version)
    )
    return ws.mutate(
        f"before insert segment {segment.name}",
        f"after insert segment {segment.name}",
        lambda p: _apply_insert(p, ws, segment, audio, at, placement, expected_revision),
        operation="insert_segment",
        params={
            "segment_id": segment.id,
            "version": segment.version,
            "at": early,
            **({} if placement == "ripple" else {"placement": placement}),
        },
    )


def _apply_insert(
    project: EpisodeProject,
    ws: ProjectWorkspace,
    segment: SegmentFile,
    audio: Mapping[str, SegmentAudio],
    at: float | str,
    placement: Placement,
    expected_revision: str | None,
) -> SegmentInsertApplied:
    """The insert itself, on the project as it is under the lock."""
    check_timeline_revision(project, expected_revision)
    return SegmentInsertApplied.model_validate(
        insert_segment(
            project,
            segment,
            audio,
            resolve_insert_position(project, at),
            defaults=ws.effective_config(),
            placement=placement,
        )
    )


def _chapters_moved(
    project: EpisodeProject, trial: EpisodeProject, added_title: str | None, at: float
) -> list[ChapterMove]:
    """Chapters the insert shifted. ``added_title`` is the chapter the insert put on the list, or
    None when it added none: then no chapter of ``trial`` is the insert's own, and one that
    sits at ``at`` is an existing chapter that must stay in the comparison."""
    after = sorted(trial.editorial.chapters, key=lambda chapter: chapter.time)
    if added_title is not None:
        added = next((c for c in after if c.title == added_title and c.time == at), None)
        if added is not None:
            after.remove(added)
    before = sorted(project.editorial.chapters, key=lambda chapter: chapter.time)
    return [
        ChapterMove(title=new.title, from_sec=old.time, to=new.time)
        for old, new in zip(before, after, strict=False)
        if old.time != new.time
    ]


def preview_segment_insert(
    ws: ProjectWorkspace,
    segment_id: str,
    at: float | str,
    *,
    version: int | None = None,
    store: SegmentStore | None = None,
    placement: Placement = "ripple",
) -> SegmentInsertPreview:
    """What an insert would do on ``ws.project``, with the ``timeline_revision`` it read.

    Pass that revision to the insert as ``expected_revision`` so it is refused if the
    timeline changed in between. See :func:`preview_segment_insert_on`.
    """
    report, _trial = preview_segment_insert_on(
        ws, ws.project, segment_id, at, version=version, store=store, placement=placement
    )
    return report.model_copy(update={"timeline_revision": timeline_revision(ws.project)})


def preview_segment_insert_on(
    ws: ProjectWorkspace,
    project: EpisodeProject,
    segment_id: str,
    at: float | str,
    *,
    version: int | None = None,
    store: SegmentStore | None = None,
    placement: Placement = "ripple",
) -> tuple[SegmentInsertPreview, EpisodeProject]:
    """:func:`preview_segment_insert` on ``project`` (a copy the caller owns) and the result.

    Returns the report and the project as it would be after the insert, so a kit's dry run
    can feed one entry's result to the next. ``ws`` only supplies the config defaults.
    Nothing is written. ``at`` is read as for an insert. The library audio is hash-checked and
    probed in place, so audio shorter than its layout is refused as an insert refuses it. The
    report holds the new duration and what would move; same errors as an insert, bar the
    copy failing. The preview decides from this unlocked project, and an apply decides again
    under the project lock, so a writer in between can make the two differ (a chapter added).
    """
    library = store or SegmentStore()
    segment = library.get(segment_id, version)
    check_placement(segment, placement)
    at = resolve_insert_position(project, at)
    check_position(project, at)
    check_layout(segment)
    folder = library.path(segment.id, segment.version)
    audio = {}
    for name, entry in segment.media.items():
        try:
            asset = media_asset_from_path(
                folder / name, store_path=f"raw/segment-{entry.sha256}{Path(name).suffix}"
            )
        except OSError as exc:
            raise CodedValueError(
                f"The audio file {name} of segment {segment.name!r} could not be read: "
                f"{exc.strerror or exc}.",
                code="segment_write_failed",
            ) from exc
        audio[name] = SegmentAudio(
            source_id=f"{SEGMENT_SOURCE_PREFIX}{entry.sha256}",
            path=asset.path,
            duration_sec=float(asset.duration_sec or 0.0),
            sample_rate=int(asset.sample_rate or 0),
            channels=int(asset.channels or 0),
        )
    chapter = segment_chapter(project, segment, at, placement)
    trial = project.model_copy(deep=True)
    summary = insert_segment(
        trial, segment, audio, at, defaults=ws.effective_config(), placement=placement
    )
    before = {clip.id: clip.timeline_start for clip in project.clips}
    kept = [clip for clip in trial.clips if clip.id in before]
    old_tracks = {track.id for track in project.tracks}
    old_comments = {c.id: c.timeline_start for c in project.review.comments}
    old_pending = {e.id: (e.start, e.end) for e in project.editorial.edit_decisions}
    report = SegmentInsertPreview(
        segment_id=segment.id,
        segment_version=segment.version,
        at=at,
        duration_sec=segment.duration_sec,
        placement=placement,
        timeline_duration_before_sec=timeline_end(project),
        timeline_duration_after_sec=timeline_end(trial),
        clips_moved=sum(1 for clip in kept if clip.timeline_start != before[clip.id]),
        clips_added=len(trial.clips) - len(before),
        clips_from_segment=len(segment.clips),
        chapters_moved=_chapters_moved(project, trial, chapter.added, at),
        chapter_added=chapter.added,
        chapter_skipped=chapter.skipped,
        comments_moved=[
            CommentMove(id=c.id, from_sec=old_comments[c.id], to=c.timeline_start)
            for c in trial.review.comments
            if c.id in old_comments and c.timeline_start != old_comments[c.id]
        ],
        pending_edits_moved=sum(
            1
            for e in trial.editorial.edit_decisions
            if e.id in old_pending and (e.start, e.end) != old_pending[e.id]
        ),
        tracks_added=[t.id for t in trial.tracks if t.id not in old_tracks],
        tracks=summary["tracks"],
    )
    return report, trial
