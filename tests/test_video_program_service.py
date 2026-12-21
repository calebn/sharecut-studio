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
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.timeline import MediaAsset, TrackRole
from podcast_mcp.models.video import Aspect, SyncMethod
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media.video_program import (
    DirectorParamsUpdate,
    direct_project_program,
    set_director_params,
    set_program_mode,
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
        lambda: set_program_mode(ws, mode="auto"),
        lambda: set_director_params(ws, params={"min_shot_sec": 3.0}),
    ]
    for op in ops:
        with pytest.raises(CodedValueError) as exc:
            op()
        assert exc.value.code == "project_has_no_video"
        assert "no video" in str(exc.value).lower()
    assert ws.project.timeline.program.shots == []
    assert project_invariant_violations(ws.project) == []


# ------------------------------------------------------------------ direct_project_program


def test_direct_episode_determinism_serialization_and_undo_redo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, lambda p: _seed_multicam(p, include_unsynced=True))
    first = direct_project_program(ws)
    assert first.mode == "auto"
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
    assert payload["mode"] == "auto"
    assert payload["skipped_unsynced_camera_ids"] == ["cam_bad"]
    assert len(payload["shots"]) == first.shot_count

    # Determinism on second run
    second = direct_project_program(ws)
    assert second.shots == first.shots and second.switch_count == first.switch_count
    assert second.preserved_shot_count == second.shot_count

    reloaded = ProjectWorkspace.open(ws.path).project
    assert len(reloaded.timeline.program.shots) == first.shot_count
    assert project_invariant_violations(reloaded) == []

    _undo(ws)
    assert ws.project.timeline.program.shots == []
    assert ws.project.timeline.program.director.enabled is False
    _redo(ws)
    assert len(ws.project.timeline.program.shots) == first.shot_count
    assert ws.project.timeline.program.director.enabled is True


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
    assert any(sh.reason == "seam_cover" for sh in res.shots)
    assert project_invariant_violations(ws.project) == []


def test_direct_without_clips_and_zero_duration_and_all_unsynced(tmp_path: Path) -> None:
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
    assert (res.duration_sec, res.shot_count) == (0.0, 0)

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
    assert full.enabled is True and full.mode == "auto"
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
    r1 = set_program_mode(ws, mode="auto")
    assert (r1.mode, r1.enabled, r1.ruleset) == ("auto", True, "v1")
    assert r1.shot_count >= 2
    r2 = set_program_mode(ws, mode="manual")
    assert (r2.mode, r2.enabled, r2.shots) == ("manual", False, r1.shots)
    assert r2.to_dict()["mode"] == "manual" and r2.affected_shot_ids == ()

    _undo(ws)
    assert ws.project.timeline.program.director.enabled is True
    _redo(ws)
    assert ws.project.timeline.program.director.enabled is False

    bad_modes: list[Any] = ["turbo", "assisted", "auto_director", "", 123, None]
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
    bad_payloads: list[tuple[Any, str]] = [
        ({}, "director_params_empty"),
        (DirectorParamsUpdate(), "director_params_empty"),
        ("not-a-mapping", "invalid_arguments"),
        ({"unknown_key": 1.0}, "invalid_arguments"),
        ({1: 2.0}, "invalid_arguments"),
        ({"min_shot_sec": True}, "invalid_arguments"),
        ({"min_shot_sec": 0.0}, "invalid_arguments"),
        ({"max_shot_sec": -2.0}, "invalid_arguments"),
        ({"interjection_sec": -0.1}, "invalid_arguments"),
        ({"lead_in_sec": float("nan")}, "invalid_arguments"),
        ({"recut_window_sec": float("inf")}, "invalid_arguments"),
        ({"min_shot_sec": 20.0}, "invalid_director_params"),
        ({"min_shot_sec": 10.0, "max_shot_sec": 5.0}, "invalid_director_params"),
        ({"min_shot_sec": 8.0}, "invalid_director_params"),
        (DirectorParamsUpdate(min_shot_sec=cast(Any, True)), "invalid_arguments"),
    ]
    for bad, code in bad_payloads:
        with pytest.raises(CodedValueError) as exc:
            set_director_params(ws, params=bad)
        assert exc.value.code == code
