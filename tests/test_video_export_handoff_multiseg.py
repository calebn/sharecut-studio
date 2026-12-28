"""Regression tests for multi-segment camera resolution, rotated display dimensions, and lip-sync offsets in hand-off export (#6454)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from typing import Literal

import pytest
from tests.video_master_fixtures import trust_planted_master

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_handoff import render_otio
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    FrameBox,
    MediaAsset,
    Overlay,
    Shot,
    SourceRecording,
    SyncStep,
    Track,
    TrackRole,
    VideoStreamInfo,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import export_video_handoff
from podcast_mcp.services.media._video_export_handoff import build_handoff_spec


@pytest.fixture(autouse=True)
def _planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    trust_planted_master(monkeypatch)


def _seed_multiseg_workspace(
    tmp_path: Path,
    *,
    rotation: Literal[0, 90, 180, 270] = 0,
    with_clips: bool = False,
    synced: bool = True,
) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ep", name="VID-11 Multiseg Ep")
    root = ws.path.parent
    (root / "raw" / "video").mkdir(parents=True, exist_ok=True)
    for fname in (
        "cam1_seg0.mp4",
        "cam1_seg1.mp4",
        "cam2_seg0.mp4",
        "cam2_seg1.mp4",
        "broll_rot.mp4",
    ):
        (root / "raw" / "video" / fname).write_bytes(b"mp4-fixture")
    (root / "export").mkdir(parents=True, exist_ok=True)
    (root / "artifacts" / "mastered.wav").write_bytes(b"RIFF-master")

    def seed(project: EpisodeProject) -> None:
        project.timeline.duration_sec = 20.0
        project.sources.extend(
            [
                SourceRecording(
                    id="audio_host",
                    path="raw/host.wav",
                    speaker="Host",
                    duration_sec=30.0,
                    sample_rate=48000,
                    channels=1,
                ),
                SourceRecording(
                    id="src_cam1_0",
                    path="raw/video/cam1_seg0.mp4",
                    label="Cam1 Seg0",
                    duration_sec=10.0,
                    sample_rate=48000,
                    channels=2,
                    video=VideoStreamInfo(
                        codec="h264",
                        width=1920,
                        height=1080,
                        fps_num=30,
                        fps_den=1,
                        duration_sec=10.0,
                        rotation=rotation,
                    ),
                ),
                SourceRecording(
                    id="src_cam1_1",
                    path="raw/video/cam1_seg1.mp4",
                    label="Cam1 Seg1",
                    duration_sec=10.0,
                    sample_rate=48000,
                    channels=2,
                    video=VideoStreamInfo(
                        codec="h264",
                        width=1920,
                        height=1080,
                        fps_num=30,
                        fps_den=1,
                        duration_sec=10.0,
                        rotation=rotation,
                    ),
                ),
                SourceRecording(
                    id="src_cam2_0",
                    path="raw/video/cam2_seg0.mp4",
                    label="Cam2 Seg0",
                    duration_sec=10.0,
                    video=VideoStreamInfo(
                        codec="h264",
                        width=1920,
                        height=1080,
                        fps_num=30,
                        fps_den=1,
                        duration_sec=10.0,
                    ),
                ),
                SourceRecording(
                    id="src_cam2_1",
                    path="raw/video/cam2_seg1.mp4",
                    label="Cam2 Seg1",
                    duration_sec=10.0,
                    video=VideoStreamInfo(
                        codec="h264",
                        width=1920,
                        height=1080,
                        fps_num=30,
                        fps_den=1,
                        duration_sec=10.0,
                    ),
                ),
            ]
        )
        project.timeline.tracks.extend(
            [
                Track(
                    id="t_host",
                    label="Host",
                    role=TrackRole.DIALOGUE,
                    speaker="Host",
                    media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
                ),
                Track(
                    id="t_guest",
                    label="Guest",
                    role=TrackRole.DIALOGUE,
                    speaker="Guest",
                    media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
                ),
            ]
        )
        if with_clips:
            project.timeline.clips.append(
                Clip(
                    id="c_lead",
                    track_id="t_host",
                    source_id="audio_host",
                    source_start=0.0,
                    source_end=20.0,
                    timeline_start=0.0,
                )
            )
        cam1_m0_sync = (
            [
                CameraSync(
                    id="s1_0",
                    lead_source_id="audio_host",
                    offset_sec=0.0,
                    method="audio",
                    confidence=5.0,
                )
            ]
            if synced
            else []
        )
        cam1_m1_sync = (
            [
                CameraSync(
                    id="s1_1",
                    lead_source_id="audio_host",
                    offset_sec=-10.0,
                    method="audio",
                    confidence=5.0,
                )
            ]
            if synced
            else []
        )
        cam2_m0_sync = (
            [
                CameraSync(
                    id="s2_0",
                    lead_source_id="audio_host",
                    offset_sec=0.0,
                    method="audio",
                    confidence=5.0,
                )
            ]
            if synced
            else []
        )
        cam2_m1_sync = (
            [
                CameraSync(
                    id="s2_1",
                    lead_source_id="audio_host",
                    offset_sec=-10.0,
                    method="audio",
                    confidence=5.0,
                )
            ]
            if synced
            else []
        )
        project.timeline.cameras.extend(
            [
                Camera(
                    id="cam1",
                    label="Host Cam",
                    follows_track_id="t_host",
                    media=[
                        CameraMedia(id="cam1_m0", source_id="src_cam1_0", sync=cam1_m0_sync),
                        CameraMedia(id="cam1_m1", source_id="src_cam1_1", sync=cam1_m1_sync),
                    ],
                ),
                Camera(
                    id="cam2",
                    label="Guest Cam",
                    follows_track_id="t_guest",
                    media=[
                        CameraMedia(id="cam2_m0", source_id="src_cam2_0", sync=cam2_m0_sync),
                        CameraMedia(id="cam2_m1", source_id="src_cam2_1", sync=cam2_m1_sync),
                    ],
                ),
            ]
        )

    submit_system_mutation(ws, "seed multiseg", seed, client_id="test:6454")
    return ws


@pytest.mark.parametrize("synced", [True, False])
def test_multiseg_camera_resolves_second_segment_and_splits_across_boundary(
    tmp_path: Path, synced: bool
) -> None:
    ws = _seed_multiseg_workspace(tmp_path, synced=synced)
    ws.project.timeline.program.shots = [
        Shot(id="sh_cross", start=8.0, end=13.0, cam="cam1", also=["cam2"]),
        Shot(id="sh_seg1", start=13.0, end=18.0, cam="cam1", also=["cam2"]),
    ]
    # Around the shots the edit still shows a camera, as the exported video does.
    before = ("angle_0", "src_cam1_0", 0.0, 8.0, 0.0)
    after = ("angle_3", "src_cam1_1", 18.0, 2.0, 8.0)

    spec = build_handoff_spec(ws.project, ws.path.parent, None)
    assert [
        (c.clip_id, c.asset_id, c.timeline_start_sec, c.duration_sec, c.source_start_sec)
        for c in spec.video_clips
    ] == [
        before,
        ("sh_cross", "src_cam1_0", 8.0, 2.0, 8.0),
        ("sh_cross__part2", "src_cam1_1", 10.0, 3.0, 0.0),
        ("sh_seg1", "src_cam1_1", 13.0, 5.0, 3.0),
        after,
    ]
    assert len(spec.extra_video_tracks) == 1
    assert [
        (c.clip_id, c.asset_id, c.timeline_start_sec, c.duration_sec, c.source_start_sec)
        for c in spec.extra_video_tracks[0].clips
    ] == [
        ("sh_cross__also_cam2", "src_cam2_0", 8.0, 2.0, 8.0),
        ("sh_cross__also_cam2__part2", "src_cam2_1", 10.0, 3.0, 0.0),
        ("sh_seg1__also_cam2", "src_cam2_1", 13.0, 5.0, 3.0),
    ]

    otio_res = export_video_handoff(ws, fmt="otio", output_path="multiseg.otio")
    otio_doc = json.loads(Path(otio_res.output_path).read_text(encoding="utf-8"))
    v1_clips = [
        c for c in otio_doc["tracks"]["children"][0]["children"] if c["OTIO_SCHEMA"] == "Clip.1"
    ]
    v2_clips = [
        c for c in otio_doc["tracks"]["children"][1]["children"] if c["OTIO_SCHEMA"] == "Clip.1"
    ]
    assert [v1_clips[0]["metadata"]["clip_id"], v1_clips[-1]["metadata"]["clip_id"]] == [
        before[0],
        after[0],
    ]
    v1_clips = v1_clips[1:-1]
    assert [(c["metadata"]["clip_id"], c["metadata"]["asset_id"]) for c in v1_clips] == [
        ("sh_cross", "src_cam1_0"),
        ("sh_cross__part2", "src_cam1_1"),
        ("sh_seg1", "src_cam1_1"),
    ]
    assert v1_clips[0]["source_range"]["start_time"]["value"] == pytest.approx(240.0)
    assert v1_clips[0]["source_range"]["duration"]["value"] == pytest.approx(60.0)
    assert v1_clips[1]["source_range"]["start_time"]["value"] == pytest.approx(0.0)
    assert v1_clips[1]["source_range"]["duration"]["value"] == pytest.approx(90.0)
    assert v1_clips[2]["source_range"]["start_time"]["value"] == pytest.approx(90.0)
    assert [(c["metadata"]["clip_id"], c["metadata"]["asset_id"]) for c in v2_clips] == [
        ("sh_cross__also_cam2", "src_cam2_0"),
        ("sh_cross__also_cam2__part2", "src_cam2_1"),
        ("sh_seg1__also_cam2", "src_cam2_1"),
    ]

    fcp_res = export_video_handoff(ws, fmt="fcpxml", output_path="multiseg.fcpxml")
    root = ET.fromstring(
        Path(fcp_res.output_path).read_text(encoding="utf-8").split("<!DOCTYPE fcpxml>\n", 1)[1]
    )
    id_by_name = {el.attrib["name"]: el.attrib["id"] for el in root.findall("./resources/asset")}
    spine_clips = root.findall("./library/event/project/sequence/spine/asset-clip")
    assert [el.attrib["ref"] for el in spine_clips[1:-1]] == [
        id_by_name["Cam1 Seg0"],
        id_by_name["Cam1 Seg1"],
        id_by_name["Cam1 Seg1"],
    ]
    lane1_clips = root.findall(".//asset-clip[@lane='1']")
    assert [el.attrib["ref"] for el in lane1_clips] == [
        id_by_name["Cam2 Seg0"],
        id_by_name["Cam2 Seg1"],
        id_by_name["Cam2 Seg1"],
    ]


@pytest.mark.parametrize("rotation", [90, 270])
def test_rotated_camera_and_broll_overlay_export_portrait_display_dimensions(
    tmp_path: Path, rotation: Literal[0, 90, 180, 270]
) -> None:
    ws = _seed_multiseg_workspace(tmp_path, rotation=rotation)
    ws.project.sources.append(
        SourceRecording(
            id="src_broll_rot",
            path="raw/video/broll_rot.mp4",
            label="Portrait B-roll",
            duration_sec=8.0,
            video=VideoStreamInfo(
                codec="h264",
                width=1920,
                height=1080,
                fps_num=30,
                fps_den=1,
                duration_sec=8.0,
                rotation=rotation,
            ),
        )
    )
    ws.project.timeline.program.shots = [
        Shot(
            id="sh_port",
            start=0.0,
            end=8.0,
            cam="cam1",
            framing={
                "16:9": FrameBox(aspect="16:9", cx=0.2, cy=0.2, zoom=1.1),
                "9:16": FrameBox(aspect="9:16", cx=0.55, cy=0.45, zoom=1.25),
            },
        )
    ]
    ws.project.timeline.program.overlays = [
        Overlay(id="ov_port", kind="broll", start=1.0, end=5.0, ref="src_broll_rot", z=1)
    ]

    spec = build_handoff_spec(ws.project, ws.path.parent, None)
    assert (spec.width, spec.height) == (1080, 1920)
    assets_by_id = {a.asset_id: a for a in spec.assets}
    assert (assets_by_id["src_cam1_0"].width, assets_by_id["src_cam1_0"].height) == (1080, 1920)
    assert (assets_by_id["src_broll_rot"].width, assets_by_id["src_broll_rot"].height) == (
        1080,
        1920,
    )
    assert spec.video_clips[0].metadata is not None
    assert spec.video_clips[0].metadata["framing_aspect"] == "9:16"
    assert spec.video_clips[0].metadata["framing_zoom"] == 1.25

    otio_res = export_video_handoff(ws, fmt="otio", output_path="portrait.otio")
    otio_doc = json.loads(Path(otio_res.output_path).read_text(encoding="utf-8"))
    v1_clip = otio_doc["tracks"]["children"][0]["children"][0]
    assert v1_clip["metadata"]["sharecut"]["framing_aspect"] == "9:16"
    assert v1_clip["metadata"]["sharecut"]["framing_zoom"] == 1.25

    fcp_res = export_video_handoff(ws, fmt="fcpxml", output_path="portrait.fcpxml")
    root = ET.fromstring(
        Path(fcp_res.output_path).read_text(encoding="utf-8").split("<!DOCTYPE fcpxml>\n", 1)[1]
    )
    fmt_r1 = root.find("./resources/format[@id='r1']")
    assert fmt_r1 is not None
    assert (fmt_r1.attrib["width"], fmt_r1.attrib["height"]) == ("1080", "1920")


def test_lip_offset_ms_multi_anchor_sync_steps_and_clamping(tmp_path: Path) -> None:
    ws = _seed_multiseg_workspace(tmp_path, with_clips=False)

    def configure(project: EpisodeProject) -> None:
        src0 = project.source_by_id("src_cam1_0")
        assert src0 is not None and src0.video is not None
        src0.duration_sec = 20.0
        src0.video.duration_sec = 20.0
        project.timeline.clips = [
            Clip(
                id="c_edited",
                track_id="t_host",
                source_id="audio_host",
                source_start=2.0,
                source_end=22.0,
                timeline_start=0.0,
            )
        ]
        project.timeline.cameras[0].media = [
            CameraMedia(
                id="cam1_m0",
                source_id="src_cam1_0",
                sync=[
                    CameraSync(
                        id="s1_multi",
                        lead_source_id="audio_host",
                        offset_sec=1.0,
                        lip_offset_ms=40.0,
                        steps=[SyncStep(at_sec=10.0, delta_sec=1.5)],
                        method="audio",
                        confidence=5.0,
                    )
                ],
            )
        ]
        project.timeline.program.shots = [
            Shot(id="sh_early", start=4.0, end=6.0, cam="cam1"),
            Shot(id="sh_step", start=7.0, end=11.0, cam="cam1"),
            Shot(id="sh_clamp", start=1.0, end=3.0, cam="cam2"),
        ]
        project.timeline.cameras[1].media = [
            CameraMedia(
                id="cam2_m0",
                source_id="src_cam2_0",
                sync=[
                    CameraSync(
                        id="s2_neg",
                        lead_source_id="audio_host",
                        offset_sec=-5.0,
                        lip_offset_ms=-250.0,
                        method="audio",
                        confidence=5.0,
                    )
                ],
            )
        ]

    submit_system_mutation(ws, "configure lip and steps", configure, client_id="test:6454")
    spec = build_handoff_spec(ws.project, ws.path.parent, None)

    by_id = {c.clip_id: c for c in spec.video_clips}
    # At tl=1..3s cam2 had not started (offset -5.25), so cam1 shows, as in the exported video.
    assert "sh_clamp" not in by_id
    assert [c.camera_id for c in spec.video_clips if c.timeline_start_sec < 4.0] == ["cam1"] * 3
    # At tl=4.0, lead=2.0+4.0=6.0 (<10.0 step): 6.0 + 1.0 + 0.04 = 7.04s.
    assert by_id["sh_early"].source_start_sec == pytest.approx(7.04)
    # Step at lead=10.0 falls at timeline=8.0, splitting sh_step [7.0, 11.0) at 8.0.
    assert (by_id["sh_step"].timeline_start_sec, by_id["sh_step"].duration_sec) == (7.0, 1.0)
    assert by_id["sh_step"].source_start_sec == pytest.approx(10.04)
    assert (by_id["sh_step__part2"].timeline_start_sec, by_id["sh_step__part2"].duration_sec) == (
        8.0,
        3.0,
    )
    assert by_id["sh_step__part2"].source_start_sec == pytest.approx(12.54)


def test_unclipped_project_applies_offset_lip_offset_ms_and_upper_clamping(tmp_path: Path) -> None:
    ws = _seed_multiseg_workspace(tmp_path, with_clips=False)

    def configure(project: EpisodeProject) -> None:
        assert project.timeline.clips == []
        src1 = project.source_by_id("src_cam1_0")
        assert src1 is not None and src1.video is not None
        src1.duration_sec = 20.0
        src1.video.duration_sec = 20.0
        project.timeline.cameras[0].media = [
            CameraMedia(
                id="cam1_m0",
                source_id="src_cam1_0",
                sync=[
                    CameraSync(
                        id="s1_lip",
                        lead_source_id="audio_host",
                        offset_sec=2.0,
                        lip_offset_ms=40.0,
                        method="audio",
                        confidence=5.0,
                    )
                ],
            )
        ]
        project.timeline.cameras[1].media = [
            CameraMedia(
                id="cam2_m0",
                source_id="src_cam2_0",
                sync=[
                    CameraSync(
                        id="s2_upper",
                        lead_source_id="audio_host",
                        offset_sec=8.0,
                        method="audio",
                        confidence=5.0,
                    )
                ],
            )
        ]
        project.timeline.program.shots = [
            Shot(id="sh_unclipped_lip", start=4.0, end=6.0, cam="cam1"),
            Shot(id="sh_upper_clamp", start=6.0, end=8.0, cam="cam2"),
        ]

    submit_system_mutation(
        ws, "configure unclipped lip and upper clamp", configure, client_id="test:6454"
    )
    spec = build_handoff_spec(ws.project, ws.path.parent, None)
    by_id = {c.clip_id: c for c in spec.video_clips}
    assert by_id["sh_unclipped_lip"].source_start_sec == pytest.approx(6.04)
    # cam2's 10 s file ended before 6.0 on the timeline, so cam1 shows instead.
    assert "sh_upper_clamp" not in by_id
    [stand_in] = [c for c in spec.video_clips if c.timeline_start_sec == pytest.approx(6.0)]
    assert stand_in.camera_id == "cam1"
    assert stand_in.source_start_sec == pytest.approx(8.04)


def test_a_higher_overlay_row_stays_on_top_when_it_starts_first(tmp_path: Path) -> None:
    ws = _seed_multiseg_workspace(tmp_path)

    def stack(project: EpisodeProject) -> None:
        project.sources.append(
            SourceRecording(id="broll", path="raw/video/broll_rot.mp4", duration_sec=30.0)
        )
        project.timeline.program.overlays = [
            Overlay(id="low", kind="broll", start=3.0, end=5.0, ref="broll", z=0),
            Overlay(id="top", kind="broll", start=1.0, end=6.0, ref="broll", z=1),
            Overlay(id="low_later", kind="broll", start=7.0, end=8.0, ref="broll", z=0),
        ]

    submit_system_mutation(ws, "stack overlays", stack, client_id="test:6038")
    tracks = build_handoff_spec(ws.project, ws.path.parent, None).extra_video_tracks
    overlays = [track for track in tracks if track.name.startswith("Overlay")]
    assert [[clip.name for clip in track.clips] for track in overlays] == [
        ["low", "low_later"],
        ["top"],
    ]


def test_a_phone_with_a_drifting_rate_hands_off_at_the_usual_one(tmp_path: Path) -> None:
    ws = _seed_multiseg_workspace(tmp_path)

    def drift(project: EpisodeProject) -> None:
        for source in project.sources:
            if source.video is not None:
                source.video.fps_num, source.video.fps_den, source.video.vfr = 297, 10, True

    submit_system_mutation(ws, "drift", drift, client_id="test:6038")
    spec = build_handoff_spec(ws.project, ws.path.parent, None)
    assert spec.frame_rate == Fraction(30000, 1001)
    assert {asset.frame_rate for asset in spec.assets if asset.has_video} == {spec.frame_rate}


@pytest.mark.parametrize(
    ("timecode", "start"),
    [("01:00:00:15", 3600.5), (None, 0.0), ("01:00:00:45", 0.0)],  # 45 of 30 frames is no time
)
def test_clips_count_from_the_timecode_a_camera_wrote(
    tmp_path: Path, timecode: str | None, start: float
) -> None:
    ws = _seed_multiseg_workspace(tmp_path)

    def stamp(project: EpisodeProject) -> None:
        for source in project.sources:
            if source.video is not None:
                source.video.timecode = timecode

    submit_system_mutation(ws, "stamp", stamp, client_id="test:6038")
    spec = build_handoff_spec(ws.project, ws.path.parent, None)
    otio = json.loads(render_otio(spec))["tracks"]["children"][0]["children"]
    clip, expected = otio[0], spec.video_clips[0]
    available = clip["media_reference"]["available_range"]["start_time"]
    assert available["value"] / available["rate"] == pytest.approx(start)
    first = clip["source_range"]["start_time"]
    assert first["value"] / first["rate"] == pytest.approx(
        start + expected.source_start_sec, abs=0.02
    )


def test_a_camera_whose_clock_drifts_stays_in_step_over_a_long_shot(tmp_path: Path) -> None:
    ws = _seed_multiseg_workspace(tmp_path, with_clips=True)

    def long_show(project: EpisodeProject) -> None:
        project.timeline.duration_sec = 7200.0
        project.timeline.clips[0].source_end = 7200.0
        for source in project.sources:
            source.duration_sec = 7300.0
            if source.video is not None:
                source.video.duration_sec = 7300.0
        for camera in project.timeline.cameras:
            camera.media = camera.media[:1]
            for sync in camera.media[0].sync:
                sync.drift_ppm, sync.offset_sec = 40.0, 3.0

    submit_system_mutation(ws, "long_show", long_show, client_id="system:test")
    spec = build_handoff_spec(ws.project, ws.path.parent, None)
    timeline = SessionTimeline(ws.project)
    leads = {s.id: s.video.start_pts_sec for s in ws.project.sources if s.video is not None}

    assert 5 < len(spec.video_clips) < 20
    for clip in spec.video_clips:
        end = clip.timeline_start_sec + clip.duration_sec
        for at in (clip.timeline_start_sec + 0.01, end - 0.01):
            shown = timeline.picture_at(at).frame
            assert shown is not None
            played = clip.source_start_sec + at - clip.timeline_start_sec
            assert played == pytest.approx(shown.pts_sec - leads[clip.asset_id], abs=0.05)
