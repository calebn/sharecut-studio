"""A range selected in Studio, whose clips carry only what its clip rows show (#1449)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from actors import HOST_PERSON
from podcast_mcp.edits.clip_range_seal import UNSENT_CLIP_FIELDS, clip_range_seal
from podcast_mcp.edits.range_target import RangeChangedError, resolve_range, selected_ranges
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    load_project,
    save_project,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.models.timeline import ClipBleedRestore, SegmentRef, SourceSpan
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PlayService, TimelineService
from podcast_mcp.services.document_sync import (
    INTERACTIVE_COMMAND,
    DocumentCommand,
    DocumentSyncService,
)
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.projection_assembler import build_track_views
from podcast_mcp.services.media.bounce import BounceRequest, BounceService

# What ``makeRangeTarget`` (gui/web/src/edit/rangeSelection.ts) puts in each clip.
_SELECTED = (
    "id",
    "track_id",
    "source_id",
    "source_start",
    "source_end",
    "timeline_start",
    "fade_in_ms",
    "fade_out_ms",
    "fade_in_curve",
    "fade_out_curve",
    "gain_db",
    "join_in_mode",
    "mute_regions",
)
_HIDDEN: dict[str, Any] = {
    "timing": ClipTiming(steps=[], drift_ppm=80.0),
    "auto_reduction": False,
    "bleed_restore": ClipBleedRestore(
        source_sha256="b" * 64, regions=[SourceSpan(start_s=0.1, end_s=0.2)]
    ),
    "segment_ref": SegmentRef(segment_id="seg_1", version=1, content_sha256="a" * 64),
}


@pytest.fixture
def path(minimal_project: Path) -> Path:
    project = load_project(minimal_project)
    project.tracks = [
        Track(id=t, label=t, media=MediaAsset(path="raw/host.wav", duration_sec=1.0))
        for t in ("host", "guest")
    ]
    project.clips = [
        Clip(id=t, track_id=t, source_start=0, source_end=1, timeline_start=0)
        for t in ("host", "guest")
    ]
    project.timeline.duration_sec = 1.0
    return save_project(project)


def _change(path: Path, **fields: Any) -> None:
    project = load_project(path)
    guest = next(clip for clip in project.clips if clip.id == "guest")
    for name, value in fields.items():
        setattr(guest, name, value)
    save_project(project)


def _selected(path: Path, start: float = 0.4, end: float = 0.6) -> ExactRangeTarget:
    ws = ProjectWorkspace.open(path)
    rows = TimelineService(ws).list_clips(include_timing_steps=True).model_dump()["tracks"]
    seals = {}
    for track in build_track_views(ws):
        unsent = [row["range_seal"] for row in rows[track.id] if "range_seal" in row]
        seals[track.id] = "+".join(
            [track.range_media_seal, *([".".join(unsent)] if unsent else [])]
        )
    return ExactRangeTarget.model_validate(
        {
            "intervals": [{"start": start, "end": end}],
            "track_ids": ["guest", "host"],
            "clips": [
                {key: row[key] for key in _SELECTED if row.get(key) is not None}
                for lane in ("guest", "host")
                for row in rows[lane]
            ],
            "media_seals": seals,
        }
    )


def _submit(path: Path, target: ExactRangeTarget, action: str, mode: str) -> EpisodeProject:
    DocumentSyncService.open(path).submit(
        DocumentCommand(
            type="EditSelectedRange",
            payload={"targets": [target.model_dump(mode="json")], "action": action, "mode": mode},
            client_id="studio",
            role="host",
            client_seq=None,
        ),
        trusted_context=INTERACTIVE_COMMAND,
        actor=HOST_PERSON,
        intent="apply",
    )
    return load_project(path)


def test_every_clip_field_is_selected_or_filled_in() -> None:
    assert set(Clip.model_fields) == {*_SELECTED, *UNSENT_CLIP_FIELDS}


@pytest.mark.parametrize("field", _HIDDEN)
@pytest.mark.parametrize(("action", "mode"), [("cut", "ripple"), ("cut", "gap"), ("mute", "gap")])
def test_a_range_is_edited_on_a_clip_with_more_than_its_row_shows(
    path: Path, field: str, action: str, mode: str
) -> None:
    _change(path, **{field: _HIDDEN[field]})
    project = _submit(path, _selected(path), action, mode)
    guest = [clip for clip in project.clips if clip.track_id == "guest"]
    assert len(guest) == (2 if action == "cut" else 1)
    assert all(getattr(clip, field) == _HIDDEN[field] for clip in guest)
    if mode == "gap":
        saved = project.editorial.edit_log[-1].params["exact_range"]
        assert field in next(clip for clip in saved["clips"] if clip["id"] == "guest")


@pytest.mark.parametrize("before", [{}, _HIDDEN], ids=["plain", "hidden"])
@pytest.mark.parametrize(
    "change",
    [
        {"gain_db": -3.0},
        {"timing": ClipTiming(steps=[TimingStep(at=0.3, delta_sec=0.2)])},
        {"auto_reduction": False, "timing": None},
        {"bleed_restore": None, "segment_ref": _HIDDEN["segment_ref"]},
    ],
    ids=["gain", "timing", "reduction", "bleed"],
)
def test_a_selection_is_still_refused_once_the_clip_changed(
    path: Path, before: dict[str, Any], change: dict[str, Any]
) -> None:
    _change(path, **before)
    target = _selected(path)
    _change(path, **change)
    with pytest.raises(DocumentConflictError, match="Selected audio changed"):
        _submit(path, target, "cut", "gap")


def test_every_unsent_field_is_sealed() -> None:
    plain = Clip(id="a", track_id="a", source_start=0, source_end=1, timeline_start=0)
    assert clip_range_seal(plain) is None
    seals = {clip_range_seal(plain.model_copy(update={f: v})) for f, v in _HIDDEN.items()}
    assert set(_HIDDEN) == set(UNSENT_CLIP_FIELDS)
    assert None not in seals and len(seals) == len(_HIDDEN)


def test_a_field_the_selection_does_carry_is_compared(path: Path) -> None:
    target = _selected(path)
    sent = target.model_dump(mode="json")
    sent["clips"][0]["auto_reduction"] = False
    with pytest.raises(RangeChangedError):
        project = load_project(path)
        resolve_range(project, *selected_ranges(project, [ExactRangeTarget.model_validate(sent)]))


def test_the_range_can_be_played_and_exported(path: Path) -> None:
    _change(path, **_HIDDEN)
    target = _selected(path)
    ws = ProjectWorkspace.open(path)
    BounceService(ws).validate(BounceRequest(exact_range=target))
    assert PlayService(ws).play_selected_range(target).is_file()
