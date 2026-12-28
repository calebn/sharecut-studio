from __future__ import annotations

import json
from pathlib import Path

import pytest

from history_helpers import snapshot_document
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    RoomToneFill,
    SocialClipCandidate,
    Track,
    load_project,
    save_project,
)
from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
from podcast_mcp.models.editorial import AppliedEditRecord
from podcast_mcp.models.project_format import (
    apply_editable_snapshot,
    clip_json_dict,
    pack_project,
    snapshot_editable_state,
    timeline_json_dict,
)
from podcast_mcp.models.timeline import (
    ClipBleedRestore,
    ClipJoinMode,
    FadeCurve,
    SegmentRef,
    SourceSpan,
)
from podcast_mcp.project.object_store import MemoryObjects
from podcast_mcp.services.app import ProjectWorkspace


@pytest.mark.parametrize(
    "automatic_fields",
    [
        {},
        {"bleed_restore": None},
        {
            "bleed_restore": {
                "source_sha256": "a" * 64,
                "regions": [{"start_s": 1.0, "end_s": 2.0}],
            },
        },
    ],
)
def test_unrelated_save_and_history_keep_clip_field_presence(tmp_path: Path, automatic_fields):
    clip = Clip(id="clip", track_id="host", source_start=0, source_end=4, timeline_start=0)
    original = clip.model_dump(mode="json", exclude={"bleed_restore"}) | automatic_fields
    project = EpisodeProject.create("before", str(tmp_path))
    project.clips = [Clip.model_validate(original)]

    snapshot, blobs = snapshot_editable_state(project)
    assert snapshot["timeline"]["clips"] == [original]
    project.meta.name = "unrelated change"
    path = save_project(project)
    assert json.loads(path.read_text())["timeline"]["clips"] == [original]

    loaded = load_project(path)
    apply_editable_snapshot(loaded, snapshot, MemoryObjects(blobs))
    save_project(loaded)
    assert json.loads(path.read_text())["timeline"]["clips"] == [original]


def test_in_place_automatic_mask_and_restore_survive_save_and_history(tmp_path: Path):
    project = EpisodeProject.create("automatic choices", str(tmp_path))
    clip = Clip(id="clip", track_id="host", source_start=0, source_end=4, timeline_start=0)
    project.clips = [clip]
    clip.bleed_restore = ClipBleedRestore(
        source_sha256="a" * 64, regions=[SourceSpan(start_s=1, end_s=2)]
    )
    path = save_project(project)
    saved = json.loads(path.read_text())["timeline"]["clips"][0]
    assert saved["bleed_restore"]["source_sha256"] == "a" * 64
    snapshot, blobs = snapshot_editable_state(project)
    loaded = load_project(path)
    apply_editable_snapshot(loaded, snapshot, MemoryObjects(blobs))
    assert loaded.clips[0].bleed_restore == clip.bleed_restore


def test_workspace_undo_and_redo_preserve_absence_and_automatic_choices(tmp_path: Path):
    project = EpisodeProject.create("history presence", str(tmp_path))
    project.tracks = [Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav"))]
    project.clips = [
        Clip(id="clip", track_id="host", source_start=0, source_end=4, timeline_start=0)
    ]
    path = save_project(project)
    original = json.loads(path.read_text())["timeline"]["clips"]
    assert "bleed_restore" not in original[0]
    workspace = ProjectWorkspace.open(path)

    def change_choice(current: EpisodeProject) -> None:
        current.clips[0].bleed_restore = ClipBleedRestore(
            source_sha256="a" * 64, regions=[SourceSpan(start_s=1, end_s=2)]
        )

    workspace.mutate("before automatic choice", "after automatic choice", change_choice)
    changed = json.loads(path.read_text())["timeline"]["clips"]
    initial = workspace.project.history.entries[0]
    assert snapshot_document(tmp_path / initial.snapshot_file)["timeline"]["clips"] == original

    workspace.undo(expected_head_id=workspace.project.history.head_id())
    assert json.loads(path.read_text())["timeline"]["clips"] == original
    workspace.redo(expected_head_id=workspace.project.history.head_id())
    assert json.loads(path.read_text())["timeline"]["clips"] == changed


def test_direct_clip_and_project_serialization_matches_pydantic_output(tmp_path: Path):
    project = EpisodeProject.create("parity", str(tmp_path))
    project.tracks = [Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav"))]
    sha = "b" * 64
    clips = [
        Clip(
            id="plain",
            track_id="host",
            source_start=0,
            source_end=5,
            timeline_start=0,
        ),
        Clip(
            id="rich",
            track_id="host",
            source_id="src-1",
            source_start=1.5,
            source_end=12.5,
            timeline_start=2.0,
            fade_in_ms=15,
            fade_out_ms=25,
            fade_in_curve=FadeCurve.EQUAL_POWER,
            fade_out_curve=FadeCurve.S,
            gain_db=-3.25,
            join_in_mode=ClipJoinMode.CROSSFADE,
            auto_reduction=False,
            bleed_restore=ClipBleedRestore(
                source_sha256=sha,
                regions=[SourceSpan(start_s=2.0, end_s=3.0)],
            ),
            mute_regions=[
                ClipMuteRegion(
                    start_s=4.0,
                    end_s=5.0,
                    fill=RoomToneFill(start_s=10.0, end_s=11.0, source_id="room-src"),
                    fade_out_ms=8,
                    fade_in_ms=12,
                ),
                ClipMuteRegion(
                    start_s=6.0,
                    end_s=7.0,
                    fade_out_ms=5,
                    fade_in_ms=5,
                    gain_db=-12.0,
                ),
            ],
            timing=ClipTiming(
                steps=[
                    TimingStep(
                        at=3.0,
                        delta_sec=-0.05,
                        quiet=QuietSpan(start_s=2.9, end_s=3.2),
                    ),
                    TimingStep(at=8.0, delta_sec=0.02),
                ],
                evidence="fit",
                drift_ppm=0.0,
            ),
            segment_ref=SegmentRef(segment_id="seg-1", version=2, content_sha256=sha),
        ),
        Clip(
            id="drifted",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=20.0,
            timing=ClipTiming(steps=[TimingStep(at=4.0, delta_sec=0.01)], drift_ppm=4.5),
        ),
    ]
    project.timeline.clips = clips
    project.timeline.duration_sec = 30.0
    project.editorial.edit_decisions = [
        EditDecision(
            id="ed-unset",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=2.0,
        ),
        EditDecision(
            id="ed-set",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=2.0,
            end=3.0,
            triage_rationale="clear",
            triage_source="agent",
        ),
    ]
    project.editorial.edit_log = [
        AppliedEditRecord(
            id="log-unset",
            history_head_id="h-0",
            operation="cut",
            applied_at="2026-01-01T00:00:00Z",
            command_type="CutRange",
            summary="cut",
        ),
        AppliedEditRecord(
            id="log-set",
            history_head_id="h-1",
            operation="cut",
            applied_at="2026-01-01T00:00:01Z",
            command_type="CutRange",
            summary="cut",
            applied_by="host",
            triage_rationale="kept",
            triage_source="human",
        ),
    ]
    project.social.clip_candidates = [
        SocialClipCandidate(id="sc-none", track_id="host", start=0.0, end=4.0),
        SocialClipCandidate(id="sc-set", track_id="host", start=4.0, end=8.0, author="host"),
    ]

    for clip in clips:
        assert clip_json_dict(clip) == clip.model_dump(mode="json")
    assert timeline_json_dict(project.timeline) == project.timeline.model_dump(mode="json")

    snap, _ = snapshot_editable_state(project)
    assert snap["timeline"] == project.timeline.model_dump(mode="json")
    assert snap["editorial"] == project.editorial.model_dump(mode="json")

    packed = pack_project(project)
    expected_dict = project.model_dump(mode="json", by_alias=True)
    expected_dict["meta"]["workspace_dir"] = "."
    expected_dict.pop("storage", None)
    assert json.loads(packed.data) == expected_dict
