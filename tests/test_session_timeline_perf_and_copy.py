"""Targeted unit and parity tests for SessionTimeline lookup caching and shell_copy_clip (#7469)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from clip_copy_support import full_clip, shared_objects
from podcast_mcp.engines import session_timeline
from podcast_mcp.engines.clips_ranges import shell_copy_clip
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    SpeakerSplit,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)


def _touch_wav(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF")


def test_recording_clips_handles_dragged_siblings_and_workspace_errors(tmp_path: Path) -> None:
    shared = tmp_path / "shared.wav"
    other = tmp_path / "other.wav"
    _touch_wav(shared)
    _touch_wav(other)
    hardlink = tmp_path / "shared_link.wav"
    os.link(shared, hardlink)

    project = EpisodeProject.create("rec-clips", str(tmp_path))
    project.tracks = [
        Track(
            id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="shared.wav")
        ),
        Track(
            id="guest", label="Guest", role=TrackRole.DIALOGUE, media=MediaAsset(path="shared.wav")
        ),
        Track(
            id="other", label="Other", role=TrackRole.DIALOGUE, media=MediaAsset(path="other.wav")
        ),
        Track(id="nomedia", label="NoMedia", role=TrackRole.DIALOGUE),
    ]
    project.sources = [
        SourceRecording(
            id="src_shared", track_id="host", path="shared_link.wav", duration_sec=30.0
        ),
        SourceRecording(id="src_other", track_id="other", path="other.wav", duration_sec=30.0),
        SourceRecording(
            id="src_outside", track_id="other", path="../outside.wav", duration_sec=10.0
        ),
    ]
    project.editorial.speaker_splits = [
        SpeakerSplit(
            id="split1",
            media_path="shared.wav",
            lanes=["host", "guest"],
            crosstalk_mode="both",
            backend="test",
            method="cluster",
        )
    ]
    project.clips = [
        # Host's own clip with source_id=None
        Clip(id="h_own", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0),
        # Split sibling's own copy (source_id=None on guest) -> excluded
        Clip(
            id="g_sibling", track_id="guest", source_start=2.0, source_end=4.0, timeline_start=2.0
        ),
        # Pasted clip on sibling with explicit source_id playing same recording -> kept
        Clip(
            id="g_pasted",
            track_id="guest",
            source_id="src_shared",
            source_start=4.0,
            source_end=6.0,
            timeline_start=4.0,
        ),
        # Dragged clip onto another lane with same recording (hardlink) -> kept
        Clip(
            id="o_dragged",
            track_id="other",
            source_id="src_shared",
            source_start=6.0,
            source_end=8.0,
            timeline_start=6.0,
        ),
        # Different recording on other lane -> excluded
        Clip(
            id="o_other",
            track_id="other",
            source_id="src_other",
            source_start=0.0,
            source_end=2.0,
            timeline_start=8.0,
        ),
        # Lane with no media and source_id=None -> excluded (empty path)
        Clip(id="n_none", track_id="nomedia", source_start=0.0, source_end=1.0, timeline_start=9.0),
        # Invalid workspace path on foreign lane -> skipped when querying "host"
        Clip(
            id="o_outside",
            track_id="other",
            source_id="src_outside",
            source_start=0.0,
            source_end=1.0,
            timeline_start=10.0,
        ),
    ]

    st = SessionTimeline(project)
    assert [c.id for c in st._recording_clips("host")] == ["h_own", "g_pasted", "o_dragged"]

    # Repeated foreign invalid-path clips also skip without raising; own-lane raises ValueError.
    project.clips.append(
        Clip(
            id="o_outside_2",
            track_id="other",
            source_id="src_outside",
            source_start=1.0,
            source_end=2.0,
            timeline_start=11.0,
        )
    )
    assert [c.id for c in SessionTimeline(project)._recording_clips("host")] == [
        "h_own",
        "g_pasted",
        "o_dragged",
    ]
    with pytest.raises(ValueError, match="path must be under workspace"):
        SessionTimeline(project)._recording_clips("other")


def test_recording_clips_calls_clip_path_once_per_unique_pair_across_1000_clips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _touch_wav(tmp_path / "a.wav")
    _touch_wav(tmp_path / "b.wav")
    project = EpisodeProject.create("pair-cache", str(tmp_path))
    project.tracks = [
        Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="a.wav")),
        Track(id="guest", label="Guest", role=TrackRole.DIALOGUE, media=MediaAsset(path="b.wav")),
    ]
    project.sources = [
        SourceRecording(id="sa", track_id="host", path="a.wav", duration_sec=3000.0),
        SourceRecording(id="sb", track_id="guest", path="b.wav", duration_sec=3000.0),
    ]
    pairs = [("host", None), ("host", "sa"), ("guest", None), ("guest", "sb"), ("guest", "sa")]
    project.clips = [
        Clip(
            id=f"c{i}",
            track_id=pairs[i % len(pairs)][0],
            source_id=pairs[i % len(pairs)][1],
            source_start=float(i),
            source_end=float(i + 1),
            timeline_start=float(i),
        )
        for i in range(1000)
    ]

    seen_calls = 0
    orig_clip_path = session_timeline._clip_path

    def counted_clip_path(proj: EpisodeProject, clip: Clip) -> str | None:
        nonlocal seen_calls
        seen_calls += 1
        return orig_clip_path(proj, clip)

    monkeypatch.setattr(session_timeline, "_clip_path", counted_clip_path)

    result = SessionTimeline(project)._recording_clips("host")
    assert len(result) == 600
    assert seen_calls == len(pairs)


def test_implicit_recording_lanes_frozen_caching_vs_dynamic_unfrozen(tmp_path: Path) -> None:
    _touch_wav(tmp_path / "shared.wav")
    _touch_wav(tmp_path / "other.wav")
    project = EpisodeProject.create("implicit", str(tmp_path))
    project.tracks = [
        Track(
            id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="shared.wav")
        ),
        Track(
            id="implicit_match",
            label="ImplicitMatch",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="shared.wav"),
            timeline_empty=False,
        ),
        Track(
            id="explicit_empty",
            label="ExplicitEmpty",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="shared.wav"),
            timeline_empty=True,
        ),
        Track(
            id="other",
            label="Other",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="other.wav"),
            timeline_empty=False,
        ),
    ]
    project.clips = [
        Clip(id="h1", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0),
    ]

    st_frozen = SessionTimeline(project, frozen=True)
    st_unfrozen = SessionTimeline(project, frozen=False)

    assert st_frozen._implicit_recording_lanes("host") == frozenset({"implicit_match"})
    assert st_unfrozen._implicit_recording_lanes("host") == frozenset({"implicit_match"})

    # Adding a clip on implicit_match updates _stored_lanes when unfrozen, stays cached when frozen.
    project.clips.append(
        Clip(
            id="m1", track_id="implicit_match", source_start=0.0, source_end=1.0, timeline_start=2.0
        )
    )
    assert st_frozen._stored_lanes() == frozenset({"host"})
    assert st_frozen._implicit_recording_lanes("host") == frozenset({"implicit_match"})
    assert st_unfrozen._stored_lanes() == frozenset({"host", "implicit_match"})
    assert st_unfrozen._implicit_recording_lanes("host") == frozenset()


def test_shell_copy_clip_isolation_and_exclude_unset_parity() -> None:
    clip = full_clip()
    before_json = clip.model_dump_json()

    copied = shell_copy_clip(clip)
    assert shared_objects(clip, copied) == []
    assert copied.model_dump(exclude_unset=True) == clip.model_dump(exclude_unset=True)

    assert copied.bleed_restore is not None
    assert copied.timing is not None
    assert copied.segment_ref is not None
    assert copied.segment_ref is not clip.segment_ref
    assert copied.segment_ref == clip.segment_ref
    copied.mute_regions[0].start_s = 0.25
    copied.bleed_restore.regions[0].end_s = 6.9
    copied.timing.steps[0].delta_sec = 1.2
    assert clip.model_dump_json() == before_json

    updated = shell_copy_clip(clip, {"timeline_start": 44.0, "gain_db": -1.0})
    deep = clip.model_copy(deep=True, update={"timeline_start": 44.0, "gain_db": -1.0})
    assert updated.model_dump(exclude_unset=True) == deep.model_dump(exclude_unset=True)
    assert updated.mute_regions is not clip.mute_regions
    assert updated.bleed_restore is not clip.bleed_restore
    assert updated.timing is not clip.timing
    assert updated.segment_ref is not clip.segment_ref
    assert shared_objects(clip, updated) == []

    replaced_restore = clip.bleed_restore.model_copy(deep=True)
    updated_restore = shell_copy_clip(clip, {"bleed_restore": replaced_restore})
    assert updated_restore.bleed_restore is replaced_restore
    assert updated_restore.timing is not clip.timing
    assert updated_restore.segment_ref is not clip.segment_ref

    bare = Clip(id="bare", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    bare_copy = shell_copy_clip(bare)
    bare_updated = shell_copy_clip(bare, {"timeline_start": 5.0})
    assert bare_copy.model_dump(exclude_unset=True) == bare.model_dump(exclude_unset=True)
    assert bare_updated.model_dump(exclude_unset=True) == bare.model_copy(
        deep=True, update={"timeline_start": 5.0}
    ).model_dump(exclude_unset=True)
    bare_copy.mute_regions.append(clip.mute_regions[0])
    assert bare.mute_regions == []


def test_frozen_lane_clips_single_pass_parity_and_multi_track_eligibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _touch_wav(tmp_path / "host.wav")
    _touch_wav(tmp_path / "guest.wav")
    _touch_wav(tmp_path / "alt.wav")
    project = EpisodeProject.create("lane-clips", str(tmp_path))
    project.sources = [
        SourceRecording(id="host_src", path="host.wav"),
        SourceRecording(id="guest_src", path="guest.wav"),
        SourceRecording(id="take_src", path="alt.wav"),
    ]
    project.tracks = [
        Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="host.wav")),
        Track(
            id="guest", label="Guest", role=TrackRole.DIALOGUE, media=MediaAsset(path="guest.wav")
        ),
        Track(
            id="extra",
            label="Extra",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="alt.wav"),
        ),
        Track(id="empty", label="Empty", role=TrackRole.DIALOGUE, timeline_empty=True),
    ]
    # Include: source_id=None, take transcript match, dragged clip with own words on origin,
    # and dragged clip where origin lacks words so fallback first.get(source_id) also receives it.
    project.clips = [
        Clip(id="c_none", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0),
        Clip(
            id="c_take",
            track_id="extra",
            source_id="take_src",
            source_start=0.0,
            source_end=1.0,
            timeline_start=1.0,
        ),
        Clip(
            id="c_drag_owned",
            track_id="extra",
            source_id="host_src",
            source_start=1.0,
            source_end=2.0,
            timeline_start=2.0,
        ),
        Clip(
            id="c_drag_fallback",
            track_id="extra",
            source_id="guest_src",
            source_start=0.0,
            source_end=1.0,
            timeline_start=3.0,
        ),
        Clip(
            id="c_guest",
            track_id="guest",
            source_id="guest_src",
            source_start=1.0,
            source_end=2.0,
            timeline_start=4.0,
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            source_id="host_src",
            words=[TranscriptWord(text="hw", start=1.2, end=1.5)],
        ),
        Transcript(
            track_id="extra",
            source_id="take_src",
            words=[TranscriptWord(text="tw", start=0.2, end=0.5)],
        ),
        Transcript(
            track_id="empty",
            source_id="guest_src",
            words=[TranscriptWord(text="gw", start=0.2, end=0.5)],
        ),
    ]

    unfrozen = SessionTimeline(project, frozen=False)
    frozen = SessionTimeline(project, frozen=True)
    expected_unfrozen = {
        tid: unfrozen.lane_clips(tid) for tid in ("host", "guest", "extra", "empty")
    }
    origin_calls = 0
    orig_resolver = SessionTimeline.clip_origin

    def counted_origin(self: SessionTimeline):
        nonlocal origin_calls
        origin_calls += 1
        return orig_resolver(self)

    monkeypatch.setattr(SessionTimeline, "clip_origin", counted_origin)

    for tid in ("host", "guest", "extra", "empty"):
        assert frozen.lane_clips(tid) == expected_unfrozen[tid]
    # _lane_clips_by_track builds clip_origin() once for all 4 tracks when frozen.
    assert origin_calls == 1
    assert [c.id for c in frozen.lane_clips("host")] == ["c_none", "c_drag_owned"]
    assert [c.id for c in frozen.lane_clips("guest")] == ["c_drag_fallback", "c_guest"]
    assert [c.id for c in frozen.lane_clips("empty")] == ["c_drag_fallback", "c_guest"]
    assert [c.id for c in frozen.lane_clips("extra")] == ["c_take"]
