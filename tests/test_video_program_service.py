"""Tests for the multicam Program direction and shot-editing service (VID-09 Slice 3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    FrameBox,
    Shot,
    SourceRecording,
    TimelineComment,
    Track,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
)
from podcast_mcp.models.episode import MediaAsset, RangeInterval, TrackRole
from podcast_mcp.models.video import Aspect, SyncMethod
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media.video_program import (
    DirectorParamsUpdate,
    direct_project_program,
    mark_shots_reviewed,
    pin_program_shot,
    set_director_params,
    set_program_mode,
    set_shot_angle,
    unpin_program_shots,
)
from podcast_mcp.util.coded_error import CodedValueError


def _video_info(duration_sec: float = 60.0) -> VideoStreamInfo:
    return VideoStreamInfo(
        codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=duration_sec
    )


def _make_camera(
    cam_id: str,
    follows_track_id: str,
    lead_source_id: str,
    *,
    wide: bool = False,
    confidence: float = 8.0,
    confirmed: bool = False,
    method: SyncMethod = "audio",
    include_media: bool = True,
    media_duration: float = 60.0,
) -> tuple[Camera, SourceRecording | None]:
    if not include_media:
        cam = Camera(id=cam_id, label=cam_id, follows_track_id=follows_track_id, wide=wide)
        return cam, None
    src_id = f"{cam_id}_src"
    media_id = f"{cam_id}_m1"
    src = SourceRecording(
        id=src_id,
        path=f"raw/video/{cam_id}.mp4",
        duration_sec=media_duration,
        video=_video_info(media_duration),
    )
    sync = CameraSync(
        id=f"{media_id}_sync",
        lead_source_id=lead_source_id,
        offset_sec=0.0,
        method=method,
        confidence=confidence,
        confirmed=confirmed,
    )
    cam = Camera(
        id=cam_id,
        label=cam_id,
        follows_track_id=follows_track_id,
        media=[CameraMedia(id=media_id, source_id=src_id, sync=[sync])],
        wide=wide,
    )
    return cam, src


def _workspace(tmp_path: Path, seed: Any) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ep")
    submit_system_mutation(ws, "seeded", seed, mode="mutate", client_id="system:test")
    return ws


def _seed_audio_only(project: EpisodeProject) -> None:
    project.sources.append(SourceRecording(id="lead_a", path="raw/a.wav", duration_sec=20.0))
    project.timeline.tracks.append(
        Track(
            id="trk_a",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/a.wav", duration_sec=20.0),
        )
    )
    project.timeline.clips.append(
        Clip(
            id="c_a",
            track_id="trk_a",
            source_id="lead_a",
            source_start=0.0,
            source_end=20.0,
            timeline_start=0.0,
        )
    )
    project.timeline.duration_sec = 20.0


def _seed_multicam(
    project: EpisodeProject,
    *,
    duration: float = 36.0,
    include_wide: bool = True,
    include_unsynced: bool = False,
    include_fourth: bool = False,
    with_clips: bool = True,
    with_transcripts: bool = True,
) -> None:
    project.sources.extend(
        [
            SourceRecording(id="lead_a", path="raw/a.wav", speaker="Host", duration_sec=duration),
            SourceRecording(id="lead_b", path="raw/b.wav", speaker="Guest", duration_sec=duration),
        ]
    )
    project.timeline.tracks.extend(
        [
            Track(
                id="trk_a",
                label="Host",
                speaker="Host",
                media=MediaAsset(path="raw/a.wav", duration_sec=duration),
            ),
            Track(
                id="trk_b",
                label="Guest",
                speaker="Guest",
                media=MediaAsset(path="raw/b.wav", duration_sec=duration),
            ),
            Track(id="music", label="Music", role=TrackRole.MUSIC),
        ]
    )
    if with_clips:
        project.timeline.clips.extend(
            [
                Clip(
                    id="ca1",
                    track_id="trk_a",
                    source_id="lead_a",
                    source_start=0.0,
                    source_end=duration,
                    timeline_start=0.0,
                ),
                Clip(
                    id="cb1",
                    track_id="trk_b",
                    source_id="lead_b",
                    source_start=0.0,
                    source_end=duration,
                    timeline_start=0.0,
                ),
            ]
        )
    project.timeline.duration_sec = duration
    cams: list[tuple[Camera, SourceRecording | None]] = [
        _make_camera("cam_a", "trk_a", "lead_a", media_duration=duration),
        _make_camera("cam_b", "trk_b", "lead_b", media_duration=duration),
    ]
    if include_wide:
        cams.append(_make_camera("cam_wide", "trk_a", "lead_a", wide=True, media_duration=duration))
    if include_fourth:
        cams.append(
            _make_camera(
                "cam_c", "trk_b", "lead_b", method="manual", confidence=0.0, media_duration=duration
            )
        )
    if include_unsynced:
        cams.append(
            _make_camera(
                "cam_bad",
                "trk_a",
                "lead_a",
                confidence=1.2,
                confirmed=False,
                media_duration=duration,
            )
        )
    for cam, src in cams:
        if src is not None:
            project.sources.append(src)
        project.timeline.cameras.append(cam)
    if with_transcripts:
        project.transcripts.extend(
            [
                Transcript(
                    track_id="trk_a",
                    words=[
                        TranscriptWord(text="hello", start=0.2, end=4.5),
                        TranscriptWord(text="bleed", start=12.0, end=16.0, suppressed=True),
                        TranscriptWord(text="wrap", start=24.0, end=35.5),
                    ],
                ),
                Transcript(
                    track_id="trk_b",
                    words=[
                        TranscriptWord(text="uh", start=2.0, end=2.4),  # interjection < 0.8s
                        TranscriptWord(text="answer", start=5.0, end=23.5),
                    ],
                ),
            ]
        )


def _undo(ws: ProjectWorkspace) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()


def _redo(ws: ProjectWorkspace) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.redo()


# ------------------------------------------------------------------ audio-only sovereignty


def test_audio_only_project_refuses_every_operation(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, _seed_audio_only)
    ops = [
        lambda: direct_project_program(ws),
        lambda: set_program_mode(ws, mode="auto_director"),
        lambda: set_director_params(ws, params={"min_shot_sec": 3.0}),
        lambda: pin_program_shot(ws, start_sec=0.0, end_sec=5.0, camera_id="cam_a"),
        lambda: unpin_program_shots(ws, shot_ids=["shot-0001"]),
        lambda: set_shot_angle(ws, shot_id="shot-0001", camera_id="cam_a"),
        lambda: mark_shots_reviewed(ws, shot_ids=["shot-0001"]),
    ]
    for op in ops:
        with pytest.raises(CodedValueError) as exc:
            op()
        assert exc.value.code == "no_video"
        assert "no video" in str(exc.value).lower()
    assert ws.project.timeline.program.shots == []
    assert project_invariant_violations(ws.project) == []


# ------------------------------------------------------------------ direct_project_program


def test_direct_episode_determinism_serialization_and_undo_redo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, lambda p: _seed_multicam(p, include_unsynced=True))
    first = direct_project_program(ws)
    assert first.mode == "auto_director"
    assert first.enabled is True and first.ruleset == "v1"
    assert first.duration_sec == pytest.approx(36.0)
    assert first.shot_count >= 3 and first.switch_count >= 2
    assert first.preserved_shot_count == 0
    assert first.skipped_unsynced_camera_ids == ("cam_bad",)
    assert first.no_camera_spans == ()
    assert all(sh.camera_id != "cam_bad" for sh in first.shots)
    # Long guest turn [5.0, 23.5) (> 12s) triggers wide cutaway
    assert any(sh.camera_id == "cam_wide" for sh in first.shots)
    assert project_invariant_violations(ws.project) == []

    # JSON-roundtrip of to_dict()
    payload = json.loads(json.dumps(first.to_dict()))
    assert payload["mode"] == "auto_director"
    assert payload["skipped_unsynced_camera_ids"] == ["cam_bad"]
    assert len(payload["shots"]) == first.shot_count

    # Determinism on second run
    second = direct_project_program(ws)
    assert second == first

    # Assisted ruleset is preserved across full pass
    set_program_mode(ws, mode="assisted")
    assisted_run = direct_project_program(ws)
    assert (
        assisted_run.mode == "assisted"
        and assisted_run.ruleset == "assisted"
        and assisted_run.enabled is True
    )

    # Reload from disk matches and passes invariants
    reloaded = ProjectWorkspace.open(ws.path).project
    assert len(reloaded.timeline.program.shots) == assisted_run.shot_count
    assert project_invariant_violations(reloaded) == []

    # Undo/redo back through the chain (no-op re-runs don't add duplicate snapshots)
    _undo(ws)
    assert ws.project.timeline.program.director.ruleset == "v1"
    _undo(ws)
    assert ws.project.timeline.program.shots == []
    assert ws.project.timeline.program.director.enabled is False
    _redo(ws)
    assert len(ws.project.timeline.program.shots) == first.shot_count
    assert ws.project.timeline.program.director.enabled is True
    _redo(ws)
    assert ws.project.timeline.program.director.ruleset == "assisted"


def test_direct_fallback_to_clips_without_transcript_and_seams(tmp_path: Path) -> None:
    def seed(project: EpisodeProject) -> None:
        _seed_multicam(project, duration=20.0, with_clips=False, with_transcripts=False)
        project.sources.append(
            SourceRecording(id="room-tone-a", path="raw/rt.wav", duration_sec=2.0)
        )
        # Discontinuous seam at t=8.0 (source jumps from 8.0 -> 12.0), plus continuous blade split at t=14.0
        project.timeline.clips.extend(
            [
                Clip(
                    id="ca1",
                    track_id="trk_a",
                    source_id="lead_a",
                    source_start=0.0,
                    source_end=8.0,
                    timeline_start=0.0,
                ),
                Clip(
                    id="rt1",
                    track_id="trk_a",
                    source_id="room-tone-a",
                    source_start=0.0,
                    source_end=0.2,
                    timeline_start=8.0,
                ),
                Clip(
                    id="ca2",
                    track_id="trk_a",
                    source_id="lead_a",
                    source_start=12.0,
                    source_end=18.0,
                    timeline_start=8.0,
                ),
                Clip(
                    id="ca3",
                    track_id="trk_a",
                    source_id="lead_a",
                    source_start=18.0,
                    source_end=24.0,
                    timeline_start=14.0,
                ),
                Clip(
                    id="cb1",
                    track_id="trk_b",
                    source_id="lead_b",
                    source_start=0.0,
                    source_end=20.0,
                    timeline_start=0.0,
                ),
            ]
        )
        # trk_b has a transcript whose words are all suppressed -> should NOT fall back to clips
        project.transcripts.append(
            Transcript(
                track_id="trk_b",
                words=[TranscriptWord(text="bleed", start=1.0, end=10.0, suppressed=True)],
            )
        )
        # Extend video sources so shifted source_end=24.0 maps inside video
        for src in project.sources:
            if src.video is not None:
                src.video = _video_info(30.0)

    ws = _workspace(tmp_path, seed)
    res = direct_project_program(ws)
    assert res.shot_count >= 2
    assert any(sh.reason == "seam cover" for sh in res.shots)
    assert project_invariant_violations(ws.project) == []


def test_direct_without_clips_and_zero_duration_and_all_unsynced(tmp_path: Path) -> None:
    # No clips -> available_spans is None (full coverage assumed), confirmed=True is usable
    def seed_no_clips(project: EpisodeProject) -> None:
        _seed_multicam(project, duration=10.0, with_clips=False, include_wide=False)
        project.timeline.cameras[0].media[0].sync[0] = CameraSync(
            id="s_conf",
            lead_source_id="lead_a",
            offset_sec=0.0,
            method="audio",
            confidence=1.0,
            confirmed=True,
        )
        project.timeline.cameras[1].media[0].sync[0] = CameraSync(
            id="s_man",
            lead_source_id="lead_b",
            offset_sec=0.0,
            method="manual",
            confidence=0.0,
            confirmed=False,
        )

    ws_no_clips = _workspace(tmp_path / "noclips", seed_no_clips)
    res = direct_project_program(ws_no_clips)
    assert res.skipped_unsynced_camera_ids == ()
    assert res.shot_count >= 2

    # All unsynced (including camera with empty media) -> no_camera spans omitted from program.shots
    def seed_unsynced(project: EpisodeProject) -> None:
        _seed_audio_only(project)
        cam_empty, _ = _make_camera("cam_empty", "trk_a", "lead_a", include_media=False)
        cam_low, src_low = _make_camera(
            "cam_low", "trk_a", "lead_a", confidence=0.5, confirmed=False
        )
        assert src_low is not None
        project.sources.append(src_low)
        project.timeline.cameras.extend([cam_empty, cam_low])

    ws_unsync = _workspace(tmp_path / "unsync", seed_unsynced)
    res_u = direct_project_program(ws_unsync)
    assert res_u.shot_count == 0
    assert res_u.skipped_unsynced_camera_ids == ("cam_empty", "cam_low")
    assert len(res_u.no_camera_spans) == 1
    assert res_u.no_camera_spans[0].start_sec == 0.0 and res_u.no_camera_spans[0].end_sec == 20.0
    assert res_u.to_dict()["no_camera_spans"] == [{"start_sec": 0.0, "end_sec": 20.0}]
    assert ws_unsync.project.timeline.program.shots == []
    assert project_invariant_violations(ws_unsync.project) == []

    # Zero-duration project with a synced camera
    def seed_zero(project: EpisodeProject) -> None:
        project.sources.append(SourceRecording(id="lead_a", path="raw/a.wav"))
        project.timeline.tracks.append(Track(id="trk_a", label="Host"))
        cam, src = _make_camera("cam_a", "trk_a", "lead_a")
        assert src is not None
        project.sources.append(src)
        project.timeline.cameras.append(cam)

    ws_zero = _workspace(tmp_path / "zero", seed_zero)
    res_z = direct_project_program(ws_zero)
    assert res_z.duration_sec == 0.0 and res_z.shot_count == 0 and res_z.switch_count == 0


def test_redirect_window_preserves_outside_pinned_reviewed_and_commented(tmp_path: Path) -> None:
    def seed(project: EpisodeProject) -> None:
        _seed_multicam(project, duration=60.0)
        frame: dict[Aspect, FrameBox] = {"16:9": FrameBox(aspect="16:9", cx=0.4, cy=0.5, zoom=1.2)}
        project.timeline.program.shots = [
            # Outside before window [18, 42]
            Shot(
                id="out-before",
                start=0.0,
                end=10.0,
                cam="cam_a",
                also=["cam_b"],
                framing=frame,
                reason="keep before",
            ),
            # Straddles window left edge (18.0) -> left stub [10, 18) preserved
            Shot(id="straddle-l", start=10.0, end=21.0, cam="cam_a", reason=None),
            # Pinned inside window -> preserved verbatim with also & framing
            Shot(
                id="pin-in",
                start=21.0,
                end=25.0,
                cam="cam_wide",
                also=["cam_a"],
                source="pinned",
                framing=frame,
                reason="manual pin",
            ),
            # Reviewed inside window -> preserved verbatim
            Shot(id="rev-in", start=25.0, end=29.0, cam="cam_b", reviewed=True, reason="ok"),
            # Commented via timeline_spans -> preserved
            Shot(id="cmt-spans", start=29.0, end=33.0, cam="cam_a", reason="span note"),
            # Commented via timeline_end range -> preserved
            Shot(id="cmt-range", start=33.0, end=36.0, cam="cam_b", reason="range note"),
            # Commented via point comment -> preserved
            Shot(id="cmt-point", start=36.0, end=39.0, cam="cam_wide", reason="point note"),
            # Unlocked inside window -> will be re-cut
            Shot(id="free-in", start=39.0, end=42.0, cam="cam_wide", reason="old auto"),
            # Outside after window [18, 42]
            Shot(id="out-after", start=42.0, end=60.0, cam="cam_b", reason="keep after"),
        ]
        project.review.comments.extend(
            [
                TimelineComment(
                    id="c1",
                    body="check span",
                    author="Host",
                    created_at="2026-01-01T00:00:00Z",
                    timeline_start=29.5,
                    timeline_end=31.0,
                    timeline_spans=[RangeInterval(start=29.5, end=31.0)],
                ),
                TimelineComment(
                    id="c2",
                    body="check range",
                    author="Host",
                    created_at="2026-01-01T00:00:00Z",
                    timeline_start=34.0,
                    timeline_end=35.0,
                ),
                TimelineComment(
                    id="c3",
                    body="check point",
                    author="Host",
                    created_at="2026-01-01T00:00:00Z",
                    timeline_start=37.5,
                ),
            ]
        )
        # Make trk_a clearly active during [39, 42] while trk_b spoke earlier
        project.transcripts = [
            Transcript(track_id="trk_a", words=[TranscriptWord(text="talk", start=15.0, end=45.0)]),
            Transcript(track_id="trk_b", words=[TranscriptWord(text="intro", start=0.0, end=8.0)]),
        ]

    ws = _workspace(tmp_path, seed)
    res = direct_project_program(ws, window_seam_sec=30.0, window_radius_sec=12.0)
    by_id = {sh.id: sh for sh in ws.project.timeline.program.shots}
    assert res.preserved_shot_count >= 8
    # Director enabled state unchanged on windowed pass
    assert res.enabled is False and res.mode == "manual"
    # Outside + locked shots kept with metadata
    assert by_id["out-before"].also == ["cam_b"] and by_id["out-before"].framing is not None
    assert by_id["pin-in"].cam == "cam_wide" and by_id["pin-in"].also == ["cam_a"]
    assert by_id["pin-in"].framing is not None and by_id["pin-in"].source == "pinned"
    assert by_id["rev-in"].reviewed is True and by_id["rev-in"].cam == "cam_b"
    assert by_id["cmt-spans"].cam == "cam_a"
    assert by_id["cmt-range"].cam == "cam_b"
    assert by_id["cmt-point"].cam == "cam_wide"
    assert by_id["out-after"].start == pytest.approx(42.0) and by_id[
        "out-after"
    ].end == pytest.approx(60.0)
    # Unlocked span [39, 42) was re-cut to cam_a
    recut = [s for s in ws.project.timeline.program.shots if s.start >= 38.9 and s.end <= 42.1]
    assert recut and all(s.cam == "cam_a" for s in recut)
    assert project_invariant_violations(ws.project) == []

    # Full pass with locked shots still preserves locked shots (pin-in, rev-in, commented)
    full = direct_project_program(ws)
    assert full.enabled is True and full.mode == "auto_director"
    assert full.preserved_shot_count == 5
    full_ids = {s.id for s in ws.project.timeline.program.shots}
    assert {"pin-in", "rev-in", "cmt-spans", "cmt-range", "cmt-point"} <= full_ids


def test_direct_rejects_hostile_window_args(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, _seed_multicam)
    bad_vals: list[Any] = [-1.0, float("nan"), float("inf"), True, "12", 10**400]
    for bad in bad_vals:
        with pytest.raises(CodedValueError) as exc:
            direct_project_program(ws, window_seam_sec=bad)
        assert exc.value.code == "invalid_arguments"
        with pytest.raises(CodedValueError) as exc2:
            direct_project_program(ws, window_seam_sec=5.0, window_radius_sec=bad)
        assert exc2.value.code == "invalid_arguments"


# ------------------------------------------------------------------ set_program_mode & params


def test_set_program_mode_and_undo_redo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, _seed_multicam)
    r1 = set_program_mode(ws, mode="auto_director")
    assert (r1.mode, r1.enabled, r1.ruleset) == ("auto_director", True, "v1")
    r2 = set_program_mode(ws, mode="assisted")
    assert (r2.mode, r2.enabled, r2.ruleset) == ("assisted", True, "assisted")
    r3 = set_program_mode(ws, mode="manual")
    assert (r3.mode, r3.enabled, r3.ruleset) == ("manual", False, "manual")
    assert r3.to_dict()["mode"] == "manual" and r3.affected_shot_ids == ()

    _undo(ws)
    assert ws.project.timeline.program.director.ruleset == "assisted"
    _redo(ws)
    assert ws.project.timeline.program.director.ruleset == "manual"

    bad_modes: list[Any] = ["turbo", "", 123, None]
    for bad in bad_modes:
        with pytest.raises(CodedValueError) as exc:
            set_program_mode(ws, mode=bad)
        assert exc.value.code == "invalid_arguments"


def test_set_director_params_validation_and_undo_redo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, _seed_multicam)
    upd = DirectorParamsUpdate(
        min_shot_sec=3.0, max_shot_sec=15.0, interjection_sec=0.0, lead_in_sec=0.0
    )
    assert upd.to_dict() == {
        "min_shot_sec": 3.0,
        "max_shot_sec": 15.0,
        "interjection_sec": 0.0,
        "lead_in_sec": 0.0,
    }
    res = set_director_params(ws, params=upd)
    assert res.affected_shot_ids == ()
    d = ws.project.timeline.program.director
    assert (d.min_shot_sec, d.max_shot_sec, d.interjection_sec, d.lead_in_sec) == (
        3.0,
        15.0,
        0.0,
        0.0,
    )

    set_director_params(ws, params={"recut_window_sec": 8.0})
    assert ws.project.timeline.program.director.recut_window_sec == 8.0
    _undo(ws)
    assert ws.project.timeline.program.director.recut_window_sec == 12.0
    _redo(ws)
    assert ws.project.timeline.program.director.recut_window_sec == 8.0

    # Hostile inputs
    bad_payloads: list[Any] = [
        {},
        DirectorParamsUpdate(),
        "not-a-mapping",
        {"unknown_key": 1.0},
        {1: 2.0},
        {"min_shot_sec": True},
        {"min_shot_sec": 0.0},
        {"max_shot_sec": -2.0},
        {"interjection_sec": -0.1},
        {"lead_in_sec": float("nan")},
        {"recut_window_sec": float("inf")},
        {"min_shot_sec": 20.0},  # > current max_shot_sec (15.0)
        {"min_shot_sec": 10.0, "max_shot_sec": 5.0},
        DirectorParamsUpdate(min_shot_sec=cast(Any, True)),
    ]
    for bad in bad_payloads:
        with pytest.raises(CodedValueError) as exc:
            set_director_params(ws, params=bad)
        assert exc.value.code == "invalid_arguments"


# ------------------------------------------------------------------ pin, unpin, angle, reviewed


def test_pin_program_shot_splicing_layouts_and_undo_redo(tmp_path: Path) -> None:
    ws = _workspace(
        tmp_path, lambda p: _seed_multicam(p, include_fourth=True, include_unsynced=True)
    )
    # Seed non-overlapping shots to exercise all splice branches:
    # [0, 4) untouched before, [4, 12) straddled both sides, [12, 16) left-trimmed,
    # [16, 18) fully covered, [18, 22) right-trimmed, [22, 30) untouched after
    submit_system_mutation(
        ws,
        "seed shots",
        lambda p: setattr(
            p.timeline.program,
            "shots",
            [
                Shot(id="shot-0001", start=0.0, end=4.0, cam="cam_a"),
                Shot(id="shot-0002", start=4.0, end=12.0, cam="cam_b"),
                Shot(id="shot-0003", start=12.0, end=16.0, cam="cam_a"),
                Shot(id="shot-0004", start=16.0, end=18.0, cam="cam_b"),
                Shot(id="shot-0005", start=18.0, end=22.0, cam="cam_a"),
                Shot(id="shot-0006", start=22.0, end=30.0, cam="cam_b"),
            ],
        ),
        mode="mutate",
        client_id="system:test",
    )
    # 1. Split straddler [4, 12) by pinning [6, 9) with layout="wide" (camera_id=None)
    r_split = pin_program_shot(ws, start_sec=6.0, end_sec=9.0, layout="wide")
    assert len(r_split.affected_shot_ids) == 3  # new pin + left + right split
    pin_id = r_split.affected_shot_ids[0]
    by_id = {s.id: s for s in ws.project.timeline.program.shots}
    assert (
        by_id[pin_id].cam == "cam_wide"
        and by_id[pin_id].also == []
        and by_id[pin_id].source == "pinned"
    )
    assert by_id["shot-0002"].end == pytest.approx(6.0)
    assert by_id[r_split.affected_shot_ids[2]].start == pytest.approx(9.0)
    assert by_id[r_split.affected_shot_ids[2]].end == pytest.approx(12.0)
    assert project_invariant_violations(ws.project) == []

    # 2. Trim left [12, 16) -> [12, 14), cover [16, 18) completely, trim right [18, 22) -> [20, 22)
    r_trim = pin_program_shot(
        ws, start_sec=14.0, end_sec=20.0, camera_id="cam_a", layout="split_2up"
    )
    by_id = {s.id: s for s in ws.project.timeline.program.shots}
    assert "shot-0004" not in by_id
    assert by_id["shot-0003"].end == pytest.approx(14.0)
    assert by_id["shot-0005"].start == pytest.approx(20.0)
    pinned = by_id[r_trim.affected_shot_ids[0]]
    assert pinned.cam == "cam_a" and len(pinned.also) == 1 and pinned.also[0] in ("cam_b", "cam_c")

    # 3. Test pip, grid_3up, grid_4up, single (camera_id=None)
    r_pip = pin_program_shot(ws, start_sec=22.0, end_sec=24.0, camera_id="cam_a", layout="pip")
    pip_shot = next(s for s in r_pip.shots if s.id == r_pip.affected_shot_ids[0])
    assert len(pip_shot.also_camera_ids) == 1

    r_g3 = pin_program_shot(ws, start_sec=24.0, end_sec=26.0, layout="grid_3up")
    g3 = next(s for s in r_g3.shots if s.id == r_g3.affected_shot_ids[0])
    assert len(g3.also_camera_ids) == 2

    r_g4 = pin_program_shot(ws, start_sec=26.0, end_sec=28.0, camera_id="cam_a", layout="grid_4up")
    g4 = next(s for s in r_g4.shots if s.id == r_g4.affected_shot_ids[0])
    assert g4.camera_id == "cam_a" and len(g4.also_camera_ids) == 3

    r_single = pin_program_shot(ws, start_sec=28.0, end_sec=30.0, camera_id="cam_b")
    s_shot = next(s for s in r_single.shots if s.id == r_single.affected_shot_ids[0])
    assert (
        s_shot.camera_id == "cam_b" and s_shot.also_camera_ids == () and s_shot.reason == "pinned"
    )
    assert project_invariant_violations(ws.project) == []

    # Undo/redo on last pin (replaced auto shot-0006 [28, 30) with pinned shot)
    last_pin_id = r_single.affected_shot_ids[0]
    _undo(ws)
    restored = next(s for s in ws.project.timeline.program.shots if s.start == pytest.approx(28.0))
    assert restored.id == "shot-0006" and restored.source == "auto"
    _redo(ws)
    reapplied = next(s for s in ws.project.timeline.program.shots if s.id == last_pin_id)
    assert reapplied.source == "pinned" and reapplied.start == pytest.approx(28.0)


def test_pin_and_angle_error_branches(tmp_path: Path) -> None:
    # 2 synced speaker cameras + 1 unsynced wide camera -> tests wide unsynced, insufficient cameras
    def seed_two(project: EpisodeProject) -> None:
        _seed_multicam(project, include_wide=False)
        cam_w, src_w = _make_camera("cam_wide_bad", "trk_a", "lead_a", wide=True, confidence=0.5)
        assert src_w is not None
        project.sources.append(src_w)
        project.timeline.cameras.append(cam_w)

    ws = _workspace(tmp_path / "two", seed_two)
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws, start_sec=5.0, end_sec=5.0, camera_id="cam_a")
    assert exc.value.code == "invalid_arguments"
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws, start_sec=0.0, end_sec=5.0)  # neither camera_id nor layout
    assert exc.value.code == "invalid_arguments"
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws, start_sec=0.0, end_sec=5.0, layout="quad_9up")
    assert exc.value.code == "invalid_arguments"
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws, start_sec=0.0, end_sec=5.0, camera_id="   ")
    assert exc.value.code == "invalid_arguments"
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws, start_sec=0.0, end_sec=5.0, camera_id="missing_cam")
    assert exc.value.code == "unknown_camera"
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws, start_sec=0.0, end_sec=5.0, camera_id="cam_wide_bad")
    assert exc.value.code == "unsynced_camera"
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws, start_sec=0.0, end_sec=5.0, layout="wide")
    assert exc.value.code == "unsynced_camera"
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws, start_sec=0.0, end_sec=5.0, layout="grid_3up")
    assert exc.value.code == "insufficient_cameras"

    # Project with NO wide camera at all
    ws_no_wide = _workspace(tmp_path / "nowide", lambda p: _seed_multicam(p, include_wide=False))
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws_no_wide, start_sec=0.0, end_sec=5.0, layout="wide")
    assert exc.value.code == "invalid_arguments"

    # Project with ONLY unsynced cameras -> layout="single" fails with unsynced_camera
    def seed_all_bad(project: EpisodeProject) -> None:
        _seed_audio_only(project)
        cam, src = _make_camera("cam_bad", "trk_a", "lead_a", confidence=0.1)
        assert src is not None
        project.sources.append(src)
        project.timeline.cameras.append(cam)

    ws_bad = _workspace(tmp_path / "bad", seed_all_bad)
    with pytest.raises(CodedValueError) as exc:
        pin_program_shot(ws_bad, start_sec=0.0, end_sec=5.0, layout="single")
    assert exc.value.code == "unsynced_camera"


def test_unpin_set_angle_and_mark_reviewed_with_undo_redo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, _seed_multicam)
    directed = direct_project_program(ws)
    first_id = directed.shots[0].id
    second_id = directed.shots[1].id

    # set_shot_angle with explicit camera_id (no layout)
    a1 = set_shot_angle(ws, shot_id=first_id, camera_id="cam_wide")
    assert a1.affected_shot_ids == (first_id,)
    sh1 = next(s for s in ws.project.timeline.program.shots if s.id == first_id)
    assert (
        sh1.cam == "cam_wide"
        and sh1.also == []
        and sh1.source == "pinned"
        and sh1.reason == "angle override"
    )

    # set_shot_angle with layout only (uses existing shot.cam as fallback primary)
    a2 = set_shot_angle(ws, shot_id=first_id, layout="split_2up")
    sh1 = next(s for s in ws.project.timeline.program.shots if s.id == first_id)
    assert sh1.cam == "cam_wide" and len(sh1.also) == 1 and sh1.reason == "angle split_2up"
    assert a2.to_dict()["affected_shot_ids"] == [first_id]

    _undo(ws)
    assert next(s for s in ws.project.timeline.program.shots if s.id == first_id).also == []
    _redo(ws)
    assert len(next(s for s in ws.project.timeline.program.shots if s.id == first_id).also) == 1

    # unpin_program_shots (deduplicates repeated IDs)
    u1 = unpin_program_shots(ws, shot_ids=[first_id, first_id])
    assert u1.affected_shot_ids == (first_id,)
    assert next(s for s in ws.project.timeline.program.shots if s.id == first_id).source == "auto"
    _undo(ws)
    assert next(s for s in ws.project.timeline.program.shots if s.id == first_id).source == "pinned"
    _redo(ws)
    assert next(s for s in ws.project.timeline.program.shots if s.id == first_id).source == "auto"

    # mark_shots_reviewed True and False
    m1 = mark_shots_reviewed(ws, shot_ids=[first_id, second_id], reviewed=True)
    assert m1.affected_shot_ids == (first_id, second_id)
    assert all(
        s.reviewed for s in ws.project.timeline.program.shots if s.id in (first_id, second_id)
    )
    m2 = mark_shots_reviewed(ws, shot_ids=[first_id], reviewed=False)
    assert m2.affected_shot_ids == (first_id,)
    assert next(s for s in ws.project.timeline.program.shots if s.id == first_id).reviewed is False
    _undo(ws)
    assert next(s for s in ws.project.timeline.program.shots if s.id == first_id).reviewed is True
    _redo(ws)
    assert next(s for s in ws.project.timeline.program.shots if s.id == first_id).reviewed is False

    # Hostile inputs for unpin, set_shot_angle, mark_shots_reviewed
    bad_id_inputs: list[Any] = [
        "shot-0001",
        b"shot-0001",
        bytearray(b"x"),
        [],
        [""],
        ["  "],
        [123],
        {first_id},
    ]
    for bad_ids in bad_id_inputs:
        with pytest.raises(CodedValueError) as exc:
            unpin_program_shots(ws, shot_ids=bad_ids)
        assert exc.value.code == "invalid_arguments"
        with pytest.raises(CodedValueError) as exc2:
            mark_shots_reviewed(ws, shot_ids=bad_ids)
        assert exc2.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as exc:
        unpin_program_shots(ws, shot_ids=["does-not-exist"])
    assert exc.value.code == "unknown_shot"

    with pytest.raises(CodedValueError) as exc:
        set_shot_angle(ws, shot_id="", camera_id="cam_a")
    assert exc.value.code == "invalid_arguments"
    with pytest.raises(CodedValueError) as exc:
        set_shot_angle(ws, shot_id="does-not-exist", camera_id="cam_a")
    assert exc.value.code == "unknown_shot"

    bad_bools: list[Any] = [1, "true", None]
    for bad_bool in bad_bools:
        with pytest.raises(CodedValueError) as exc:
            mark_shots_reviewed(ws, shot_ids=[first_id], reviewed=bad_bool)
        assert exc.value.code == "invalid_arguments"
