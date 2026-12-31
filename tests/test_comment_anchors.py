"""Tests for source-recording comment anchoring and forward mapping (#3127)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comment_anchors import (
    reanchor_comments_for_replace,
    resolve_comment_from_anchors,
)
from podcast_mcp.edits.comment_remap import remap_review_anchors_for_replace
from podcast_mcp.edits.comment_time_mentions import extract_comment_time_mentions
from podcast_mcp.edits.comments import (
    CommentContext,
    add_comment,
    comments_for_view,
    list_comments,
    resolve_comment,
    update_comment,
)
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.timeline_ops import (
    _write_punch_delete,
    copy_segment,
    duplicate_segment,
    insert_gap,
    move_clips,
    move_segment,
    paste_segment,
    roll_clip_join,
)
from podcast_mcp.models import (
    Clip,
    CommentSourceAnchor,
    CommentTimeMention,
    EditMode,
    EpisodeProject,
    MediaAsset,
    ReinsertClips,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import CommentService, HistoryService
from ripple_helpers import ripple_cut, trim


def _project(tmp_path: Path, duration: float = 12.0) -> EpisodeProject:
    project = EpisodeProject.create("comment anchors", str(tmp_path))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(
                path="raw/host.wav", duration_sec=duration, sample_rate=48000, channels=1
            ),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(
                path="raw/guest.wav", duration_sec=duration, sample_rate=48000, channels=1
            ),
        ),
    ]
    project.timeline.clips = [
        Clip(
            id="c-host", track_id="host", source_start=0.0, source_end=duration, timeline_start=0.0
        ),
        Clip(
            id="c-guest",
            track_id="guest",
            source_start=0.0,
            source_end=duration,
            timeline_start=0.0,
        ),
    ]
    project.timeline.duration_sec = duration
    return project


def test_add_comment_records_source_anchors_and_revision(tmp_path: Path) -> None:
    p = _project(tmp_path)
    pt = add_comment(
        p,
        body="point",
        author="host",
        timeline_start=4.25,
        track_ids=["host"],
        context=CommentContext(comment_id="pt"),
    )
    span = add_comment(
        p,
        body="span",
        author="guest",
        timeline_start=6.0,
        timeline_end=7.5,
        context=CommentContext(comment_id="sp"),
    )

    assert pt.audio_removed is False
    assert pt.anchored_revision is not None
    assert pt.source_anchors == [
        CommentSourceAnchor(track_id="host", source_id=None, source_start=4.25, source_end=None)
    ]
    assert span.source_anchors == [
        CommentSourceAnchor(track_id="host", source_id=None, source_start=6.0, source_end=7.5),
        CommentSourceAnchor(track_id="guest", source_id=None, source_start=6.0, source_end=7.5),
    ]


def test_forward_mapping_follows_ripple_move_insert_and_undo(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=12.0)
    ws = ProjectWorkspace.open(save_project(p))
    svc = CommentService(ws)
    history = HistoryService(ws)

    with write_grant(WriteGrantKind.DISPATCHER):
        moved_pt = svc.add(
            body="inside moved clip",
            author="host",
            timeline_start=2.5,
            track_ids=["host"],
            context=CommentContext(comment_id="moved-pt"),
        )
        assert moved_pt.source_anchors[0].source_start == 2.5

        svc.add(
            body="later span",
            author="host",
            timeline_start=9.0,
            timeline_end=10.0,
            track_ids=["host"],
            context=CommentContext(comment_id="later-span"),
        )

        # Cut [0.5, 1.5) -> both comments shift left by 1.0s
        ws.mutate(
            "before ripple",
            "after ripple",
            lambda proj: ripple_cut(proj, 0.5, 1.5, use_inaudible_opt=False),
        )
        after_cut = {c.id: (c.timeline_start, c.timeline_end, c.audio_removed) for c in svc.list()}
        assert after_cut["moved-pt"] == pytest.approx((1.5, None, False))
        assert after_cut["later-span"] == pytest.approx((8.0, 9.0, False))

        # Move segment [1.0, 2.0) (containing moved-pt at 1.5) to 5.0 -> moved-pt travels
        ws.mutate(
            "before move",
            "after move",
            lambda proj: move_segment(proj, 1.0, 2.0, 5.0, defaults=defaults),
        )
        moved_view = {c["id"]: c["timeline_start"] for c in comments_for_view(ws.project)}
        assert moved_view["moved-pt"] == pytest.approx(4.5)
        assert svc.get("moved-pt").timeline_start == pytest.approx(4.5)

        # Insert 1.5s gap before moved-pt -> shifts to 6.0
        ws.mutate(
            "before insert gap",
            "after insert gap",
            lambda proj: insert_gap(proj, 2.0, 1.5, defaults=defaults, shift_anchors=True),
        )
        assert svc.get("moved-pt").timeline_start == pytest.approx(6.0)

        # Undo gap + move + cut restores original coordinates via both CommentService and view
        history.undo()
        assert svc.get("moved-pt").timeline_start == pytest.approx(4.5)
        history.undo()
        assert svc.get("moved-pt").timeline_start == pytest.approx(1.5)
        history.undo()
        assert svc.get("moved-pt").timeline_start == pytest.approx(2.5)
        assert svc.get("later-span").timeline_end == pytest.approx(10.0)

        # Redo cut again moves them back forward
        history.redo()
        assert svc.get("moved-pt").timeline_start == pytest.approx(1.5)


def test_cut_removing_audio_pins_comment_with_audio_removed_until_resolved_or_undone(
    tmp_path: Path,
) -> None:
    p = _project(tmp_path, duration=12.0)
    ws = ProjectWorkspace.open(save_project(p))
    svc = CommentService(ws)
    history = HistoryService(ws)

    with write_grant(WriteGrantKind.DISPATCHER):
        svc.add(
            body="fix stumble",
            author="guest",
            timeline_start=5.0,
            timeline_end=6.0,
            track_ids=["host"],
            context=CommentContext(comment_id="cut-target"),
        )

        # Cut removes [4.5, 6.5) -> entire anchored span is gone; comment stays pinned at 4.5
        ws.mutate(
            "before cut",
            "after cut",
            lambda proj: ripple_cut(proj, 4.5, 6.5, use_inaudible_opt=False),
        )
        pinned = svc.get("cut-target")
        assert pinned.audio_removed is True
        assert pinned.timeline_start == pytest.approx(4.5)
        assert pinned.timeline_end is None
        assert pinned.timeline_spans == []
        assert comments_for_view(ws.project)[0]["audio_removed"] is True

        # Earlier cut [1.0, 2.0) shifts the pinned cut-point coordinate from 4.5 to 3.5
        ws.mutate(
            "before earlier cut",
            "after earlier cut",
            lambda proj: ripple_cut(proj, 1.0, 2.0, use_inaudible_opt=False),
        )
        shifted_pin = svc.get("cut-target")
        assert shifted_pin.audio_removed is True
        assert shifted_pin.timeline_start == pytest.approx(3.5)

        # Resolving preserves audio_removed=True
        resolved = svc.resolve("cut-target", by="host")
        assert resolved.resolved is True
        assert resolved.audio_removed is True

        # Undoing cuts brings audio back and clears audio_removed
        history.undo()  # undo resolve
        history.undo()  # undo earlier cut
        history.undo()  # undo removing cut
        restored = svc.get("cut-target")
        assert restored.audio_removed is False
        assert (restored.timeline_start, restored.timeline_end) == pytest.approx((5.0, 6.0))


def test_partial_trim_and_extension_update_resolved_comment_bounds(tmp_path: Path) -> None:
    p = _project(tmp_path, duration=10.0)
    add_comment(
        p,
        body="edge trim",
        author="host",
        timeline_start=7.0,
        timeline_end=9.0,
        track_ids=["host"],
        context=CommentContext(comment_id="trim-c"),
    )

    # Non-ripple trim right edge of c-host back from 10.0 to 8.0 -> span shrinks to [7.0, 8.0]
    trim(p, "c-host", "out", 8.0, mode=EditMode.GAP)
    [c] = list_comments(p)
    assert (c.timeline_start, c.timeline_end, c.audio_removed) == pytest.approx((7.0, 8.0, False))

    # Extend edge back out -> comment regains full [7.0, 9.0] because source_anchors kept 7..9!
    trim(p, "c-host", "out", 9.5, mode=EditMode.GAP)
    [c2] = list_comments(p)
    assert (c2.timeline_start, c2.timeline_end, c2.audio_removed) == pytest.approx(
        (7.0, 9.0, False)
    )


def test_multi_source_disambiguation_and_multi_track_partial_cut(tmp_path: Path) -> None:
    p = _project(tmp_path, duration=10.0)
    # Place an inserted segment on host at [10.0, 14.0) with its own source_id
    p.sources.append(
        SourceRecording(
            id="seg-intro",
            path="raw/seg.wav",
            duration_sec=4.0,
            sample_rate=48000,
            channels=1,
        )
    )
    p.timeline.clips.append(
        Clip(
            id="c-seg",
            track_id="host",
            source_id="seg-intro",
            source_start=0.0,
            source_end=4.0,
            timeline_start=10.0,
        )
    )
    p.timeline.duration_sec = 14.0

    seg_pt = add_comment(
        p,
        body="in seg",
        author="host",
        timeline_start=11.5,
        track_ids=["host"],
        context=CommentContext(comment_id="seg-pt"),
    )
    assert seg_pt.source_anchors == [
        CommentSourceAnchor(track_id="host", source_id="seg-intro", source_start=1.5)
    ]

    both_tracks = add_comment(
        p,
        body="both lanes",
        author="host",
        timeline_start=2.0,
        timeline_end=4.0,
        context=CommentContext(comment_id="both"),
    )
    assert len(both_tracks.source_anchors) == 2

    # Trim c-host [0, 10) down to [0, 1.0) on host only; guest still has [2.0, 4.0)
    trim(p, "c-host", "out", 1.0, mode=EditMode.GAP)
    resolved_seg = resolve_comment_from_anchors(p, seg_pt)
    assert resolved_seg.timeline_start == pytest.approx(11.5)

    by_id = {c.id: c for c in list_comments(p)}
    assert by_id["both"].audio_removed is False
    assert (by_id["both"].timeline_start, by_id["both"].timeline_end) == pytest.approx((2.0, 4.0))

    # Update comment body keeps source_anchors; update timeline_start re-anchors
    update_comment(p, "seg-pt", body="renamed")
    assert next(c for c in p.comments if c.id == "seg-pt").source_anchors == seg_pt.source_anchors
    moved = update_comment(p, "seg-pt", timeline_start=12.25, timeline_end=13.0)
    assert moved.source_anchors == [
        CommentSourceAnchor(
            track_id="host", source_id="seg-intro", source_start=2.25, source_end=3.0
        )
    ]

    # Resolve preserves audio_removed on resolved comment
    resolve_comment(p, "seg-pt", by="host")
    assert project_invariant_violations(p) == []


def test_source_anchor_invariants_and_2_18_persistence_round_trip(tmp_path: Path) -> None:
    p = _project(tmp_path)
    c = add_comment(
        p,
        body="persist me",
        author="host",
        timeline_start=1.0,
        timeline_end=2.5,
        context=CommentContext(
            timeline_spans=[RangeInterval(start=1.0, end=2.5)], comment_id="persist"
        ),
        track_ids=["host"],
    )
    path = save_project(p)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == "2.45"
    assert raw["review"]["comments"][0]["source_anchors"][0]["source_start"] == 1.0
    assert load_project(path).comments[0].source_anchors == c.source_anchors

    # Invariants detect bad track_id or inverted source interval
    p.comments[0].source_anchors.append(
        CommentSourceAnchor(track_id="", source_start=3.0, source_end=1.0)
    )
    violations = project_invariant_violations(p)
    assert any("track_id must be non-empty" in msg for msg in violations)
    assert any("source_end must be finite and >= source_start" in msg for msg in violations)


def test_session_wide_comments_prefer_dialogue_tracks_over_unrippled_music(tmp_path: Path) -> None:
    p = _project(tmp_path, duration=8.0)
    p.timeline.tracks.append(
        Track(
            id="music",
            label="Music",
            role=TrackRole.MUSIC,
            media=MediaAsset(
                path="raw/music.wav", duration_sec=12.0, sample_rate=48000, channels=1
            ),
        )
    )
    p.timeline.clips.append(
        Clip(id="c-music", track_id="music", source_start=0.0, source_end=12.0, timeline_start=0.0)
    )
    p.timeline.duration_sec = 12.0

    # Session-wide over both dialogue and music anchors to dialogue lanes
    over_dialogue = add_comment(
        p,
        body="in dialogue",
        author="rev",
        timeline_start=4.0,
        context=CommentContext(comment_id="diag"),
    )
    assert {a.track_id for a in over_dialogue.source_anchors} == {"host", "guest"}

    # Session-wide over music-only region falls back to music track
    over_music_only = add_comment(
        p,
        body="outro bed",
        author="rev",
        timeline_start=10.0,
        context=CommentContext(comment_id="bed"),
    )
    assert [a.track_id for a in over_music_only.source_anchors] == ["music"]


def test_seam_point_comment_binds_to_incoming_clip_and_cross_track_source(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=10.0)
    p.sources.append(
        SourceRecording(
            id="guest-seg",
            path="raw/guest.wav",
            duration_sec=10.0,
            sample_rate=48000,
            channels=1,
        )
    )
    # Contiguous seam at t=5.0 on lane "host", with incoming clip carrying cross-track source_id.
    p.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(
            id="c2",
            track_id="host",
            source_id="guest-seg",
            source_start=2.0,
            source_end=7.0,
            timeline_start=5.0,
        ),
        Clip(id="c-guest", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
    ]

    seam_pt = add_comment(
        p,
        body="at seam",
        author="host",
        timeline_start=5.0,
        track_ids=["host"],
        context=CommentContext(comment_id="seam"),
    )
    assert seam_pt.source_anchors == [
        CommentSourceAnchor(track_id="host", source_id="guest-seg", source_start=2.0)
    ]

    cross_span = add_comment(
        p,
        body="spans seam",
        author="host",
        timeline_start=4.0,
        timeline_end=7.0,
        track_ids=["host"],
        context=CommentContext(comment_id="span-seam"),
    )
    assert cross_span.source_anchors == [
        CommentSourceAnchor(track_id="host", source_id=None, source_start=4.0, source_end=5.0),
        CommentSourceAnchor(
            track_id="host", source_id="guest-seg", source_start=2.0, source_end=4.0
        ),
    ]

    # Insert gap right at seam t=5.0 -> seam point travels with incoming clip c2 to t=7.0
    insert_gap(p, 5.0, 2.0, defaults=defaults, shift_anchors=True)
    by_id = {c.id: c for c in list_comments(p)}
    assert (by_id["seam"].timeline_start, by_id["seam"].audio_removed) == pytest.approx(
        (7.0, False)
    )

    # Cut [0, 7.0) removing c1 + gap -> seam comment on c2 survives at t=0.0 with audio_removed=False
    ripple_cut(p, 0.0, 7.0, use_inaudible_opt=False)
    by_id2 = {c.id: c for c in list_comments(p)}
    assert (by_id2["seam"].timeline_start, by_id2["seam"].audio_removed) == pytest.approx(
        (0.0, False)
    )


def test_right_edge_point_and_duplicate_segment_seam_resolution(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=10.0)
    p.sources.append(
        SourceRecording(
            id="intro-seg",
            path="raw/intro.wav",
            duration_sec=2.0,
            sample_rate=48000,
            channels=1,
        )
    )
    eof_pt = add_comment(
        p,
        body="at eof",
        author="host",
        timeline_start=10.0,
        track_ids=["host"],
        context=CommentContext(comment_id="eof"),
    )
    assert eof_pt.source_anchors[0].source_start == 10.0

    # Adding another clip with a distinct source_id on the same track keeps right-edge point valid
    p.timeline.clips.append(
        Clip(
            id="c-intro",
            track_id="host",
            source_id="intro-seg",
            source_start=0.0,
            source_end=2.0,
            timeline_start=12.0,
        )
    )
    resolved_eof = resolve_comment_from_anchors(p, eof_pt)
    assert (resolved_eof.timeline_start, resolved_eof.audio_removed) == pytest.approx((10.0, False))

    # Duplicate segment + split/gap at seam t=5.0 shifts seam comment on incoming half cleanly
    p.timeline.clips = [
        Clip(id="c-host", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="c-guest", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
    ]
    duplicate_segment(p, 6.0, 8.0, 0.0, defaults=defaults)
    seam_c = add_comment(
        p,
        body="dup seam",
        author="host",
        timeline_start=2.0,
        track_ids=["host"],
        context=CommentContext(comment_id="ds"),
    )
    insert_gap(p, 2.0, 1.5, defaults=defaults, shift_anchors=True)
    assert seam_c.timeline_start == 2.0
    assert resolve_comment_from_anchors(p, seam_c).timeline_start == pytest.approx(3.5)


def test_clip_edit_ops_sync_anchors_and_punch_delete_pins(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=12.0)
    add_comment(
        p,
        body="in move",
        author="host",
        timeline_start=2.0,
        track_ids=["host"],
        context=CommentContext(comment_id="mc"),
    )
    add_comment(
        p,
        body="in punch",
        author="host",
        timeline_start=4.5,
        timeline_end=5.5,
        track_ids=["host"],
        context=CommentContext(comment_id="pc"),
    )

    # move_clips shifts c-host by +3.0 -> stored comments sync, resolve_comment & update_comment see live 5.0
    move_clips(
        p, [{"clip_id": "c-host", "timeline_start": 3.0, "track_id": "host"}], defaults=defaults
    )
    assert next(c for c in p.comments if c.id == "mc").timeline_start == pytest.approx(5.0)
    res = resolve_comment(p, "mc", by="host")
    assert res.timeline_start == pytest.approx(5.0)
    # Moving back to pre-move coordinate (2.0) would fail if compared against stale stored 2.0
    p.timeline.clips.append(
        Clip(id="c-early", track_id="host", source_start=0.0, source_end=3.0, timeline_start=0.0)
    )
    moved_back = update_comment(p, "mc", timeline_start=2.0)
    assert moved_back.source_anchors[0].source_start == pytest.approx(2.0)

    # roll_clip_join, paste_segment, duplicate_segment keep comments synced
    p.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=5.0, source_end=12.0, timeline_start=5.0),
        Clip(id="c-guest", track_id="guest", source_start=0.0, source_end=12.0, timeline_start=0.0),
    ]
    copied = copy_segment(p, 1.0, 2.0)
    paste_segment(
        p, 0.0, copied["duration"], copied["extracts"], mode=EditMode.RIPPLE, defaults=defaults
    )
    assert next(c for c in p.comments if c.id == "mc").timeline_start == pytest.approx(3.0)
    roll_clip_join(p, "c1", "c2", 0.5, defaults=defaults)
    assert list_comments(p)[0].audio_removed is False

    # _write_punch_delete pins removed audio comment to punch_start
    pin_id = add_comment(
        p,
        body="will punch",
        author="host",
        timeline_start=7.5,
        timeline_end=8.5,
        track_ids=["host"],
        context=CommentContext(comment_id="punch-target"),
    ).id
    _write_punch_delete(p, "host", 7.0, 9.0, record_log=False, defaults=defaults)
    punched = next(c for c in p.comments if c.id == pin_id)
    assert (punched.timeline_start, punched.timeline_end, punched.audio_removed) == pytest.approx(
        (7.0, None, True)
    )


def test_clip_timing_steps_and_drift_preserve_span_and_point_anchors(tmp_path: Path) -> None:
    p = _project(tmp_path, duration=10.0)
    # Clip with both negative step (skip [5.0, 5.5)) and positive step (hold 0.5s at 8.0) + drift
    timing = ClipTiming(
        drift_ppm=500.0,
        steps=[
            TimingStep(at=5.0, delta_sec=-0.5, quiet=QuietSpan(start_s=5.0, end_s=5.5)),
            TimingStep(at=8.0, delta_sec=0.5),
        ],
    )
    c_host = Clip(
        id="c-host",
        track_id="host",
        source_start=0.0,
        source_end=10.0,
        timeline_start=0.0,
        timing=timing,
    )
    p.timeline.clips = [
        c_host,
        Clip(id="c-guest", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
    ]
    p.timeline.duration_sec = c_host.timeline_end

    # Straddling both negative step and positive step on aligned clip + out-of-order clip list
    straddle = add_comment(
        p,
        body="straddles timing steps",
        author="host",
        timeline_start=1.0,
        timeline_end=8.5,
        track_ids=["host"],
        context=CommentContext(comment_id="timed-span"),
    )
    assert len(straddle.source_anchors) >= 2
    assert (straddle.timeline_start, straddle.timeline_end) == pytest.approx((1.0, 8.5), abs=1e-4)
    [listed] = list_comments(p)
    assert (listed.timeline_start, listed.timeline_end, listed.audio_removed) == (
        pytest.approx(1.0, abs=1e-4),
        pytest.approx(8.5, abs=1e-4),
        False,
    )

    # Out-of-order clips at a seam still prefer the incoming clip [5.0, 10.0)
    p2 = _project(tmp_path, duration=10.0)
    p2.timeline.clips = [
        Clip(id="c-late", track_id="host", source_start=5.0, source_end=10.0, timeline_start=5.0),
        Clip(id="c-early", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
    ]
    seam = add_comment(
        p2,
        body="unordered seam",
        author="host",
        timeline_start=5.0,
        track_ids=["host"],
        context=CommentContext(comment_id="us"),
    )
    ripple_cut(p2, 0.0, 5.0, use_inaudible_opt=False)
    assert resolve_comment_from_anchors(p2, seam).audio_removed is False


def test_time_mentions_parsing_filtering_and_forward_mapping(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=3800.0)
    # Leave a silence gap [10.0, 15.0) across all tracks so 0:12 stays plain text.
    p.timeline.clips = [
        Clip(id="c-h1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(
            id="c-h2",
            track_id="host",
            source_start=15.0,
            source_end=3800.0,
            timeline_start=15.0,
        ),
        Clip(id="c-g1", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(
            id="c-g2",
            track_id="guest",
            source_start=15.0,
            source_end=3800.0,
            timeline_start=15.0,
        ),
    ]
    body = (
        "Check 0:04 and (1:02:03), skip gap 0:12, beyond 99:00, "
        "12:40 pm, 12:40pm, 0:05.5, 2.18, and http://host:80:00"
    )
    extracted = extract_comment_time_mentions(p, body)
    assert [(m.original_text, m.timeline_sec) for m in extracted] == [
        ("0:04", 4.0),
        ("1:02:03", 3723.0),
    ]
    assert body[extracted[0].char_start : extracted[0].char_end] == "0:04"
    assert body[extracted[1].char_start : extracted[1].char_end] == "1:02:03"

    ws = ProjectWorkspace.open(save_project(p))
    svc = CommentService(ws)
    history = HistoryService(ws)

    with write_grant(WriteGrantKind.DISPATCHER):
        added = svc.add(
            body="Listen at 0:06 and 0:20",
            author="host",
            timeline_start=2.0,
            track_ids=["host"],
            context=CommentContext(comment_id="tm-c"),
        )
        assert [
            (m.original_text, m.timeline_sec, m.audio_removed) for m in added.time_mentions
        ] == [
            ("0:06", 6.0, False),
            ("0:20", 20.0, False),
        ]

        # Reply mentions append with reply_id and return on CommentReplyResult
        reply_res = svc.add_reply("tm-c", body="Also hear 0:25", author="guest")
        assert [(m.reply_id, m.original_text, m.timeline_sec) for m in reply_res.time_mentions] == [
            (reply_res.reply.id, "0:25", 25.0)
        ]
        listed = svc.get("tm-c")
        assert [(m.reply_id, m.original_text, m.timeline_sec) for m in listed.time_mentions] == [
            (None, "0:06", 6.0),
            (None, "0:20", 20.0),
            (reply_res.reply.id, "0:25", 25.0),
        ]

        # Cut [5.0, 7.0) removes 0:06 -> pinned at 5.0 with audio_removed=True; later mentions shift -2s
        ws.mutate(
            "before cut mention",
            "after cut mention",
            lambda proj: ripple_cut(proj, 5.0, 7.0, use_inaudible_opt=False),
        )
        after_cut = svc.get("tm-c")
        assert [
            (m.original_text, m.timeline_sec, m.audio_removed) for m in after_cut.time_mentions
        ] == [
            ("0:06", pytest.approx(5.0), True),
            ("0:20", pytest.approx(18.0), False),
            ("0:25", pytest.approx(23.0), False),
        ]

        # Earlier cut [1.0, 2.0) shifts the pinned removed mention from 5.0 to 4.0
        ws.mutate(
            "before earlier cut",
            "after earlier cut",
            lambda proj: ripple_cut(proj, 1.0, 2.0, use_inaudible_opt=False),
        )
        shifted = svc.get("tm-c")
        assert shifted.time_mentions[0].timeline_sec == pytest.approx(4.0)
        assert shifted.time_mentions[0].audio_removed is True

        # Undo restores both mentions to live audio
        history.undo()
        history.undo()
        undone = svc.get("tm-c")
        assert [
            (m.original_text, m.timeline_sec, m.audio_removed) for m in undone.time_mentions
        ] == [
            ("0:06", pytest.approx(6.0), False),
            ("0:20", pytest.approx(20.0), False),
            ("0:25", pytest.approx(25.0), False),
        ]

        # Update body refreshes root mentions while preserving reply mentions
        updated = svc.update("tm-c", body="Listen at 0:08 instead")
        assert [(m.reply_id, m.original_text, m.timeline_sec) for m in updated.time_mentions] == [
            (None, "0:08", pytest.approx(8.0)),
            (reply_res.reply.id, "0:25", pytest.approx(25.0)),
        ]

        # Insert gap before 0:25 shifts mention forward; punch delete pins removed mention
        ws.mutate(
            "before gap",
            "after gap",
            lambda proj: insert_gap(proj, 16.0, 2.0, defaults=defaults, shift_anchors=True),
        )
        assert svc.get("tm-c").time_mentions[1].timeline_sec == pytest.approx(27.0)


def test_time_mentions_punch_replace_invariants_and_2_18_upgrade(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=15.0)
    c = add_comment(
        p,
        body="Punch check 0:05",
        author="host",
        timeline_start=4.5,
        timeline_end=6.0,
        track_ids=["host"],
        context=CommentContext(comment_id="punch-m"),
    )
    assert len(c.time_mentions) == 1

    # Single-track punch on host + guest leaves 0:05 without audio -> pinned at punch_start=4.0
    _write_punch_delete(p, "host", 4.0, 7.0, record_log=False, defaults=defaults)
    _write_punch_delete(p, "guest", 4.0, 7.0, record_log=False, defaults=defaults)
    punched = next(item for item in p.comments if item.id == "punch-m")
    assert punched.time_mentions[0].audio_removed is True
    assert punched.time_mentions[0].timeline_sec == pytest.approx(4.0)

    # Replace re-anchors live in-range comments & out-of-range in-range-mention comments,
    # without resurrecting pre-existing audio_removed comments or mentions pinned at from_sec.
    p_rep = _project(tmp_path / "rep", duration=15.0)
    p_rep.sources.append(
        SourceRecording(
            id="rep-src", path="raw/rep.wav", duration_sec=3.0, sample_rate=48000, channels=1
        )
    )
    add_comment(
        p_rep,
        body="In-range 0:05",
        author="host",
        timeline_start=4.5,
        timeline_end=6.0,
        track_ids=["host"],
        context=CommentContext(comment_id="in-range"),
    )
    add_comment(
        p_rep,
        body="Outside comment referencing 0:05",
        author="host",
        timeline_start=11.0,
        track_ids=["host"],
        context=CommentContext(comment_id="outside-ref"),
    )
    add_comment(
        p_rep,
        body="Prior cut 0:03",
        author="host",
        timeline_start=3.0,
        track_ids=["host"],
        context=CommentContext(comment_id="prior-removed"),
    )
    ripple_cut(p_rep, 2.5, 4.0, use_inaudible_opt=False)
    prior_before = next(item for item in p_rep.comments if item.id == "prior-removed")
    assert prior_before.audio_removed is True
    assert prior_before.time_mentions[0].audio_removed is True

    from_sec, to_sec = 2.5, 5.5
    touched_ids = {
        item.id
        for item in p_rep.review.comments
        if not item.audio_removed
        and (item.timeline_start if item.timeline_end is None else item.timeline_end) >= from_sec
        and item.timeline_start <= to_sec
    }
    touched_mention_keys = {
        (item.id, m.reply_id, m.char_start, m.char_end)
        for item in p_rep.review.comments
        for m in item.time_mentions
        if not m.audio_removed and from_sec <= m.timeline_sec <= to_sec
    }
    assert "prior-removed" not in touched_ids
    assert "outside-ref" not in touched_ids
    assert any(k[0] == "outside-ref" for k in touched_mention_keys)
    remap_review_anchors_for_replace(p_rep, from_sec, to_sec, 3.0)
    ripple_cut(p_rep, from_sec, to_sec, use_inaudible_opt=False)
    p_rep.timeline.clips.append(
        Clip(
            id="c-rep",
            track_id="host",
            source_id="rep-src",
            source_start=0.0,
            source_end=3.0,
            timeline_start=from_sec,
        )
    )
    reanchor_comments_for_replace(p_rep, touched_ids, touched_mention_keys=touched_mention_keys)
    by_id = {item.id: item for item in p_rep.comments}
    assert by_id["in-range"].audio_removed is False
    assert by_id["in-range"].time_mentions[0].audio_removed is False
    assert by_id["in-range"].time_mentions[0].source_anchors[0].source_id == "rep-src"
    assert by_id["outside-ref"].time_mentions[0].audio_removed is False
    assert by_id["outside-ref"].time_mentions[0].source_anchors[0].source_id == "rep-src"
    assert by_id["prior-removed"].audio_removed is True
    assert by_id["prior-removed"].time_mentions[0].audio_removed is True

    # Model validation + structural invariants
    with pytest.raises(ValueError, match="char_end must be > char_start"):
        CommentTimeMention(char_start=5, char_end=5, original_text="x", timeline_sec=1.0)
    bad = CommentTimeMention.model_construct(
        char_start=4,
        char_end=2,
        original_text="0:05",
        reply_id=None,
        timeline_sec=-1.0,
        audio_removed=False,
        source_anchors=[CommentSourceAnchor(track_id="", source_start=1.0)],
    )
    p.comments[0].time_mentions.append(bad)
    violations = project_invariant_violations(p)
    assert any("char_end must be > char_start >= 0" in msg for msg in violations)
    assert any("timeline_sec must be finite and >= 0" in msg for msg in violations)
    assert any("track_id must be non-empty" in msg for msg in violations)

    # 2.18 project without time_mentions upgrades cleanly to 2.19
    p_old = _project(tmp_path / "u", duration=10.0)
    add_comment(
        p_old,
        body="plain",
        author="host",
        timeline_start=2.0,
        context=CommentContext(comment_id="legacy"),
    )
    saved = save_project(p_old)
    raw = json.loads(saved.read_text(encoding="utf-8"))
    raw["version"] = "2.18"
    raw["review"]["comments"][0].pop("time_mentions", None)
    saved.write_text(json.dumps(raw), encoding="utf-8")
    loaded = load_project(saved)
    assert loaded.version == "2.45"
    assert loaded.comments[0].time_mentions == []


def test_cli_mcp_and_guest_parity_for_live_comments_and_audio_removed_only(
    tmp_path: Path, sample_wav: Path
) -> None:
    from typer.testing import CliRunner

    from actors import CLI_PERSON
    from podcast_mcp.cli.comment import comment_app
    from podcast_mcp.mcp import server as mcp_server
    from podcast_mcp.models.actor import acting_as
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService
    from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc

    p = _project(tmp_path, duration=20.0)
    (tmp_path / "artifacts").mkdir(parents=True, exist_ok=True)
    (tmp_path / "artifacts" / "premix.wav").write_bytes(sample_wav.read_bytes())
    project_file = save_project(p)
    project_str = str(project_file)

    def _cli(*args: str):
        with acting_as(CLI_PERSON):
            result = CliRunner().invoke(comment_app, [*args, "--project", project_str])
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    # Create one comment via MCP (with root time mention 0:08) and add a reply with 0:14
    with write_grant(WriteGrantKind.DISPATCHER):
        added_mcp = json.loads(
            mcp_server.add_comment_tool(
                project_str,
                body="Check 0:08 pacing",
                author="host",
                timeline_start=12.0,
                track_ids=["host"],
            )
        )
        cid_mcp = added_mcp["id"]
        assert added_mcp["timeline_start"] == pytest.approx(12.0)
        assert [
            (m["original_text"], m["timeline_sec"], m["audio_removed"])
            for m in added_mcp["time_mentions"]
        ] == [("0:08", 8.0, False)]

        reply_mcp = json.loads(
            mcp_server.add_comment_reply_tool(
                project_str,
                cid_mcp,
                body="Also compare 0:14",
                author="guest",
            )
        )
        assert [
            (m["original_text"], m["timeline_sec"], m["audio_removed"])
            for m in reply_mcp["time_mentions"]
        ] == [("0:14", 14.0, False)]

    # Create a second comment via CLI whose span will be cut
    cli_added = _cli(
        "add",
        "--author",
        "caleb",
        "--start",
        "5.0",
        "--end",
        "6.0",
        "--tracks",
        "host",
        "--body",
        "Remove stumble at 0:05",
    )
    cid_cli = cli_added["id"]
    cli_reply = _cli("reply", "--id", cid_cli, "--author", "guest", "--body", "See 0:16")
    assert [m["timeline_sec"] for m in cli_reply["time_mentions"]] == [16.0]

    # Publish a live-following review share so guest_list_comments works without modifying remote_mcp
    ws = ProjectWorkspace.open(project_file)
    ver = ReviewService(ws).publish(label="Live pass")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        public_base_url="https://share.example",
        capabilities=["play", "view", "comment", "reply", "mcp"],
        follow_latest=True,
    )

    def _guest_comments() -> dict[str, dict]:
        resp = handle_mcp_jsonrpc(
            share["token"],
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "guest_list_comments", "arguments": {}},
            },
        )
        assert resp is not None and "error" not in resp
        rows = json.loads(resp["result"]["content"][0]["text"])
        return {row["id"]: row for row in rows}

    # Before any cuts: audio-removed-only is empty on CLI and MCP
    assert _cli("list", "--audio-removed-only") == []
    assert json.loads(mcp_server.list_comments_tool(project_str, audio_removed_only=True)) == []

    # 1) Ripple cut [0.0, 2.0) before everything -> live positions & mentions shift -2s
    ws = ProjectWorkspace.open(project_file)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "before early cut",
            "after early cut",
            lambda proj: ripple_cut(proj, 0.0, 2.0, use_inaudible_opt=False),
        )

    got_mcp = json.loads(mcp_server.get_comment_tool(project_str, cid_mcp))
    got_cli = _cli("get", "--id", cid_mcp)
    assert got_mcp["timeline_start"] == pytest.approx(10.0)
    assert got_cli["timeline_start"] == pytest.approx(10.0)
    assert [m["timeline_sec"] for m in got_mcp["time_mentions"]] == pytest.approx([6.0, 12.0])
    assert [m["timeline_sec"] for m in got_cli["time_mentions"]] == pytest.approx([6.0, 12.0])

    # Guest remote MCP sees exact same live projection
    guest_map = _guest_comments()
    assert guest_map[cid_mcp]["timeline_start"] == pytest.approx(10.0)
    assert [m["timeline_sec"] for m in guest_map[cid_mcp]["time_mentions"]] == pytest.approx(
        [6.0, 12.0]
    )

    # 2) Cut [2.5, 4.5) removing cid_cli (was [3.0, 4.0) after -2s) -> audio_removed=True
    ws = ProjectWorkspace.open(project_file)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "before remove comment audio",
            "after remove comment audio",
            lambda proj: ripple_cut(proj, 2.5, 4.5, use_inaudible_opt=False),
        )

    removed_cli = _cli("list", "--audio-removed-only")
    removed_mcp = json.loads(mcp_server.list_comments_tool(project_str, audio_removed_only=True))
    assert [r["id"] for r in removed_cli] == [cid_cli]
    assert [r["id"] for r in removed_mcp] == [cid_cli]
    assert removed_cli[0]["audio_removed"] is True
    assert removed_mcp[0]["audio_removed"] is True
    assert removed_cli[0]["timeline_start"] == pytest.approx(2.5)
    assert removed_cli[0]["time_mentions"][0]["audio_removed"] is True
    assert removed_cli[0]["time_mentions"][1]["timeline_sec"] == pytest.approx(12.0)

    # Resolve preserves live projection + audio_removed
    with write_grant(WriteGrantKind.DISPATCHER):
        resolved_mcp = json.loads(mcp_server.resolve_comment_tool(project_str, cid_cli, by="host"))
    assert resolved_mcp["resolved"] is True
    assert resolved_mcp["audio_removed"] is True
    assert resolved_mcp["timeline_start"] == pytest.approx(2.5)

    # --open-only --audio-removed-only excludes resolved comment
    assert _cli("list", "--open-only", "--audio-removed-only") == []
    assert (
        json.loads(
            mcp_server.list_comments_tool(
                project_str, include_resolved=False, audio_removed_only=True
            )
        )
        == []
    )

    guest_map_removed = _guest_comments()
    assert guest_map_removed[cid_cli]["audio_removed"] is True
    assert guest_map_removed[cid_cli]["time_mentions"][0]["audio_removed"] is True

    # 3) Undo resolve + removing cut -> audio_removed_only clears back to []
    ws = ProjectWorkspace.open(project_file)
    history = HistoryService(ws)
    with write_grant(WriteGrantKind.DISPATCHER):
        history.undo()  # undo resolve
        history.undo()  # undo cut removing cid_cli audio
    assert _cli("list", "--audio-removed-only") == []
    assert json.loads(mcp_server.list_comments_tool(project_str, audio_removed_only=True)) == []
    restored_cli = _cli("get", "--id", cid_cli)
    assert "audio_removed" not in restored_cli
    assert (restored_cli["timeline_start"], restored_cli["timeline_end"]) == pytest.approx(
        (3.0, 4.0)
    )
    assert [(m["timeline_sec"], m["audio_removed"]) for m in restored_cli["time_mentions"]] == [
        (pytest.approx(3.0), False),
        (pytest.approx(14.0), False),
    ]
    assert "audio_removed" not in _guest_comments()[cid_cli]

    # Update body via MCP refreshes root mention while keeping reply mention
    with write_grant(WriteGrantKind.DISPATCHER):
        updated_mcp = json.loads(
            mcp_server.update_comment_tool(project_str, cid_mcp, body="Check 0:04 instead")
        )
    assert [
        (m["reply_id"], m["original_text"], m["timeline_sec"]) for m in updated_mcp["time_mentions"]
    ] == [
        (None, "0:04", pytest.approx(4.0)),
        (reply_mcp["reply"]["id"], "0:14", pytest.approx(12.0)),
    ]


def test_a_comment_stays_where_it_was_put_when_its_audio_is_copied(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path)
    add_comment(
        p,
        body="louder",
        author="h",
        timeline_start=6.0,
        timeline_end=8.0,
        context=CommentContext(comment_id="range"),
    )
    add_comment(
        p,
        body="cough, again at 0:07",
        author="h",
        timeline_start=7.5,
        context=CommentContext(comment_id="point"),
    )

    # The end of the range and both seconds go to the opening too.
    duplicate_segment(p, 7.0, 9.0, 0.0, defaults=defaults)

    span, point = list_comments(p)
    assert (span.timeline_start, span.timeline_end) == pytest.approx((8.0, 10.0))
    assert span.timeline_spans == []
    assert point.timeline_start == pytest.approx(9.5)
    assert point.time_mentions[0].timeline_sec == pytest.approx(9.0)

    # A comment put on the copy stays on the copy, and both stay put when read again.
    add_comment(
        p,
        body="teaser",
        author="h",
        timeline_start=0.5,
        context=CommentContext(comment_id="teaser"),
    )
    insert_gap(p, 4.0, 1.0, defaults=defaults, shift_anchors=True)
    assert [c.timeline_start for c in list_comments(p)] == pytest.approx([0.5, 9.0, 10.5])


def test_a_comment_over_moved_audio_still_shows_both_places(tmp_path: Path) -> None:
    p = _project(tmp_path)
    add_comment(
        p,
        body="x",
        author="h",
        timeline_start=2.0,
        timeline_end=4.0,
        context=CommentContext(comment_id="c"),
    )
    move_segment(p, 3.0, 5.0, 12.0, defaults=load_defaults())
    assert [(s.start, s.end) for s in p.review.comments[0].timeline_spans] == [
        pytest.approx((2.0, 3.0)),
        pytest.approx((10.0, 11.0)),
    ]


def test_a_comment_inside_a_copied_part_moves_along_with_it(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path)
    add_comment(
        p,
        body="x",
        author="h",
        timeline_start=6.0,
        timeline_end=7.0,
        context=CommentContext(comment_id="c"),
    )
    duplicate_segment(p, 6.0, 7.0, 0.0, defaults=defaults)
    move_segment(p, 6.5, 8.5, 11.0, defaults=defaults)
    comment = p.review.comments[0]
    assert (comment.timeline_start, comment.timeline_end) == pytest.approx((9.5, 10.5))


def _comments_around(p: EpisodeProject) -> None:
    add_comment(
        p,
        body="louder",
        author="h",
        timeline_start=6.0,
        timeline_end=7.0,
        context=CommentContext(comment_id="range"),
    )
    add_comment(
        p,
        body="cough at 0:06",
        author="h",
        timeline_start=6.5,
        context=CommentContext(comment_id="point"),
    )


def _places(p: EpisodeProject) -> list[tuple[float, float | None, list[float]]]:
    return [
        (
            round(c.timeline_start, 3),
            None if c.timeline_end is None else round(c.timeline_end, 3),
            [round(m.timeline_sec, 3) for m in c.time_mentions],
        )
        for c in list_comments(p)
    ]


def test_moving_another_part_does_not_throw_a_comment_onto_the_copy(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=20.0)
    _comments_around(p)
    duplicate_segment(p, 6.0, 7.0, 9.0, defaults=defaults)
    # Three seconds from after the comments to before them: the copy is at 12 then.
    move_segment(p, 15.0, 18.0, 2.0, defaults=defaults)
    assert _places(p) == [(9.0, 10.0, []), (9.5, None, [9.0])]


@pytest.mark.parametrize("copy_at", [0.0, 14.0])
def test_restore_brings_a_comment_home_from_the_copy_it_followed(
    tmp_path: Path, copy_at: float
) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=20.0)
    _comments_around(p)
    duplicate_segment(p, 5.0, 8.0, copy_at, defaults=defaults)
    before = _places(p)
    moved = 3.0 if copy_at == 0.0 else 0.0

    ripple_cut(p, 5.0 + moved, 8.0 + moved)
    assert _places(p) != before
    record = p.editorial.edit_log[-1]
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(p, record, record.inverse, defaults=defaults)

    assert _places(p) == before


def test_restore_leaves_a_comment_that_got_new_times_on_the_copy(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=20.0)
    add_comment(
        p,
        body="x",
        author="h",
        timeline_start=5.0,
        timeline_end=8.0,
        context=CommentContext(comment_id="c"),
    )
    duplicate_segment(p, 5.0, 8.0, 14.0, defaults=defaults)
    ripple_cut(p, 5.0, 8.0)
    update_comment(p, "c", timeline_start=12.0, timeline_end=13.0)
    record = p.editorial.edit_log[-1]
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(p, record, record.inverse, defaults=defaults)
    assert _places(p) == [(15.0, 16.0, [])]


def test_restore_keeps_a_comment_with_a_gap_at_its_place(tmp_path: Path) -> None:
    defaults = load_defaults()
    p = _project(tmp_path, duration=20.0)
    add_comment(
        p,
        body="x",
        author="h",
        timeline_start=12.0,
        timeline_end=14.0,
        context=CommentContext(comment_id="c"),
    )
    insert_gap(p, 12.6, 1.0, defaults=defaults, shift_anchors=True)
    duplicate_segment(p, 11.0, 16.0, 8.0, defaults=defaults)
    before = _places(p)

    ripple_cut(p, 1.0, 7.0)
    record = p.editorial.edit_log[-1]
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(p, record, record.inverse, defaults=defaults)

    assert _places(p) == before == [(17.0, 20.0, [])]


def _talk_and_music(
    tmp_path: Path, start: float, end: float, *, talk_at: float = 0.0
) -> EpisodeProject:
    """12 s of speech from ``talk_at``, music at 11 to 19 and a comment on ``start`` to ``end``."""
    p = _project(tmp_path)
    for clip in p.timeline.clips:
        clip.timeline_start = talk_at
    p.timeline.tracks.append(
        Track(id="music", label="Music", role=TrackRole.MUSIC, media=MediaAsset(path="raw/m.wav"))
    )
    p.timeline.clips.append(
        Clip(id="outro", track_id="music", source_start=0.0, source_end=8.0, timeline_start=11.0)
    )
    p.timeline.duration_sec = 19.0
    add_comment(
        p,
        body="outro",
        author="h",
        timeline_start=start,
        timeline_end=end,
        context=CommentContext(comment_id="c"),
    )
    return p


def _restore_last_cut(p: EpisodeProject) -> None:
    record = p.editorial.edit_log[-1]
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(p, record, record.inverse, defaults=load_defaults())


def test_a_range_past_the_last_speech_keeps_its_end(tmp_path: Path) -> None:
    p = _talk_and_music(tmp_path, 10.0, 16.0)
    before = _places(p)
    assert before[-1] == (10.0, 16.0, [])

    ripple_cut(p, 1.0, 3.0)
    assert _places(p)[-1] == (8.0, 14.0, [])
    _restore_last_cut(p)
    assert _places(p) == before

    # Its own last words cut, the range ends at the ones still there.
    ripple_cut(p, 11.0, 12.0)
    assert _places(p)[-1] == (10.0, 11.0, [])


@pytest.mark.parametrize("cut", [(11.0, 12.0), (11.5, 14.0), (10.0, 12.0)])
def test_restore_gives_back_the_end_past_the_last_speech(
    tmp_path: Path, cut: tuple[float, float]
) -> None:
    p = _talk_and_music(tmp_path, 10.0, 16.0)
    before = _places(p)
    ripple_cut(p, *cut)
    assert _places(p) != before
    _restore_last_cut(p)
    assert _places(p) == before


def test_restore_gives_back_the_start_before_the_first_speech(tmp_path: Path) -> None:
    p = _talk_and_music(tmp_path, 3.0, 8.0, talk_at=5.0)
    before = _places(p)
    ripple_cut(p, 5.0, 5.5)
    assert _places(p) == [(5.0, 7.5, [])]
    _restore_last_cut(p)
    assert _places(p) == before == [(3.0, 8.0, [])]


def test_restore_keeps_an_end_someone_set_after_the_cut(tmp_path: Path) -> None:
    p = _talk_and_music(tmp_path, 9.0, 16.0)
    ripple_cut(p, 11.0, 12.0)
    assert _places(p) == [(9.0, 11.0, [])]
    update_comment(p, "c", timeline_end=10.0)
    _restore_last_cut(p)
    assert _places(p) == [(9.0, 10.0, [])]
