"""Tests for video export readiness, hand-off, chunk planning, and social clips (VID-11)."""

from __future__ import annotations

import hashlib
import json
import math
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.video_master_fixtures import trust_planted_master

from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import PresetId
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    ChapterMarker,
    Clip,
    EpisodeProject,
    FrameBox,
    MediaAsset,
    MediaStorage,
    Overlay,
    ProgramOutput,
    Shot,
    SourceRecording,
    Track,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
)
from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import video_export as ve
from podcast_mcp.services.media._video_export_paths import _episode_duration_sec
from podcast_mcp.services.media.video_export import (
    ProjectChunkExportPlanResult,
    SocialVideoClipPlanResult,
    VideoExportReadinessResult,
    VideoHandoffExportResult,
    check_video_export_readiness,
    export_video_handoff,
    plan_project_social_clip,
    plan_project_video_export,
)
from podcast_mcp.util.coded_error import CodedValueError


@pytest.fixture(autouse=True)
def _planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    trust_planted_master(monkeypatch)


HW_PROBE = VideoEncoderProbe(
    tier="hw",
    encoder="h264_videotoolbox",
    hw_status="hw: h264_videotoolbox",
    candidates_listed=("h264_videotoolbox", "libopenh264"),
    failed_candidates=(),
    ffmpeg_sha256="a" * 64,
)
OPENH264_PROBE = VideoEncoderProbe(
    tier="openh264",
    encoder="libopenh264",
    hw_status="hw: none",
    candidates_listed=("libopenh264",),
    failed_candidates=(),
    ffmpeg_sha256="b" * 64,
)
NONE_PROBE = VideoEncoderProbe(
    tier="none",
    encoder=None,
    hw_status="hw: none",
    candidates_listed=(),
    failed_candidates=(),
    ffmpeg_sha256="",
)


def _disk(free_bytes: int) -> Callable[[Path], Any]:
    return lambda _path: SimpleNamespace(total=free_bytes * 2, used=free_bytes, free=free_bytes)


def _make_workspace(
    tmp_path: Path,
    *,
    name: str = "Episode 1",
    with_video: bool = True,
    with_master_audio: bool = True,
    duration_sec: float | None = 135.0,
    synced: bool = True,
    confirmed: bool = False,
    with_shots: bool = True,
    with_chapters: bool = True,
    with_overlays: bool = False,
    captions_enabled: bool = False,
) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ep", name=name)
    ws_root = ws.path.parent
    cam1_file = ws_root / "raw" / "video" / "cam1.mp4"
    cam2_file = ws_root / "raw" / "video" / "cam2.mp4"
    cam1_file.parent.mkdir(parents=True, exist_ok=True)
    cam1_file.write_bytes(b"cam1-video-bytes")
    cam2_file.write_bytes(b"cam2-video-bytes")
    if with_master_audio:
        master = ws_root / "artifacts" / "mastered.wav"
        master.parent.mkdir(parents=True, exist_ok=True)
        master.write_bytes(b"RIFF-fake-master-audio")

    def seed(project: EpisodeProject) -> None:
        project.timeline.duration_sec = duration_sec
        project.sources.append(
            SourceRecording(
                id="audio_host",
                path="raw/host.wav",
                speaker="Host",
                duration_sec=duration_sec or 135.0,
                sample_rate=48000,
                channels=1,
            )
        )
        project.timeline.tracks.append(
            Track(
                id="t_host",
                label="Host",
                role=TrackRole.DIALOGUE,
                speaker="Host",
                media=MediaAsset(path="raw/host.wav", duration_sec=135.0),
            )
        )
        project.timeline.tracks.append(
            Track(
                id="t_guest",
                label="Guest",
                role=TrackRole.DIALOGUE,
                speaker="Guest",
                media=MediaAsset(path="raw/host.wav", duration_sec=135.0),
            )
        )
        if not with_video:
            return
        vid_dur = duration_sec if duration_sec and duration_sec > 0 else 135.0
        project.sources.append(
            SourceRecording(
                id="src_cam1",
                path="raw/video/cam1.mp4",
                label="Cam 1",
                duration_sec=vid_dur,
                sample_rate=48000,
                channels=2,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=vid_dur,
                ),
                storage=MediaStorage(mode="copy", quick_fp="fp-cam1"),
            )
        )
        project.sources.append(
            SourceRecording(
                id="src_cam2",
                path="raw/video/cam2.mp4",
                label="Cam 2",
                duration_sec=vid_dur,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=vid_dur,
                ),
            )
        )
        conf = 5.0 if synced else 1.0
        project.timeline.cameras.append(
            Camera(
                id="cam1",
                label="Host Cam",
                follows_track_id="t_host",
                framing={"16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0)},
                media=[
                    CameraMedia(
                        id="cam1_m1",
                        source_id="src_cam1",
                        sync=[
                            CameraSync(
                                id="sync1",
                                lead_source_id="audio_host",
                                offset_sec=0.0,
                                method="audio",
                                confidence=conf,
                                confirmed=confirmed,
                            )
                        ],
                    )
                ],
            )
        )
        project.timeline.cameras.append(
            Camera(
                id="cam2",
                label="Guest Cam",
                follows_track_id="t_guest",
                media=[
                    CameraMedia(
                        id="cam2_m1",
                        source_id="src_cam2",
                        sync=[
                            CameraSync(
                                id="sync2",
                                lead_source_id="audio_host",
                                offset_sec=0.0,
                                method="audio",
                                confidence=conf,
                                confirmed=confirmed,
                            )
                        ],
                    )
                ],
            )
        )
        if with_shots:
            project.timeline.program.shots = [
                Shot(
                    id="s1",
                    start=0.0,
                    end=65.0,
                    cam="cam1",
                    framing={"9:16": FrameBox(aspect="9:16", cx=0.4, cy=0.5, zoom=1.2)},
                ),
                Shot(id="s2", start=65.0, end=135.0, cam="cam2", also=["cam1"]),
            ]
        if with_chapters:
            project.editorial.chapters = [
                ChapterMarker(time=0.0, title="Intro"),
                ChapterMarker(time=65.0, title="Deep Dive"),
                ChapterMarker(time=999.0, title="Past End"),
            ]
        if with_overlays:
            project.timeline.program.overlays = [
                Overlay(
                    id="ov1",
                    kind="lower_third",
                    start=55.0,
                    end=70.0,
                    ref="asset_lt",
                    z=1,
                    framing={"16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.8, zoom=1.0)},
                )
            ]
        if captions_enabled:
            project.timeline.program.captions.enabled = True
            project.timeline.program.captions.style_id = "clean"
            project.transcript_data.per_track = [
                Transcript(
                    track_id="t_host",
                    words=[
                        TranscriptWord(text="hello", start=5.0, end=6.0),
                        TranscriptWord(text="world", start=70.0, end=71.0),
                        TranscriptWord(text="bleed", start=72.0, end=73.0, suppressed=True),
                    ],
                )
            ]

    submit_system_mutation(ws, "seeded", seed, mode="mutate", client_id="system:test")
    return ws


class TestAudioOnlySovereignty:
    def test_all_public_operations_refuse_audio_only_project(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path, with_video=False)
        for fn in (
            lambda: check_video_export_readiness(ws, probe=HW_PROBE),
            lambda: export_video_handoff(ws),
            lambda: plan_project_video_export(ws, probe=HW_PROBE),
            lambda: plan_project_social_clip(ws, clip_id="c1", start_sec=0.0, end_sec=10.0),
        ):
            with pytest.raises(CodedValueError, match=r"This project has no video\.") as exc:
                fn()
            assert exc.value.code == "no_video"


class TestCheckVideoExportReadiness:
    def test_ready_with_hw_probe_and_callable_probe(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        res = check_video_export_readiness(
            ws, preset_id="youtube_1080p", probe=HW_PROBE, disk_usage=_disk(10**11)
        )
        assert isinstance(res, VideoExportReadinessResult)
        assert res.status == "ready"
        assert res.blockers == ()
        assert res.warnings == ()
        assert res.master_audio_present is True
        assert res.unsynced_cameras == 0
        assert res.missing_media_count == 0
        assert res.encoder_tier == "hw"
        assert res.encoder_name == "h264_videotoolbox"
        assert res.duration_sec == 135.0
        assert res.estimated_output_bytes == math.ceil(135.0 * (10_000 + 192) * 1000 / 8)
        as_dict = res.to_dict()
        assert as_dict["preset_id"] == "youtube_1080p"
        assert as_dict["status"] == "ready"

        res2 = check_video_export_readiness(ws, probe=lambda: HW_PROBE, disk_usage=_disk(10**11))
        assert res2.status == "ready"

    def test_default_probe_and_invalid_probe_inputs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ws = _make_workspace(tmp_path)
        monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda: HW_PROBE)
        assert check_video_export_readiness(ws, disk_usage=_disk(10**11)).status == "ready"

        def bad_probe_fn() -> Any:
            return "nope"

        with pytest.raises(CodedValueError) as bad_call:
            check_video_export_readiness(ws, probe=bad_probe_fn)
        assert bad_call.value.code == "invalid_arguments"

        bad_probe_val: Any = 123
        with pytest.raises(CodedValueError) as bad_type:
            check_video_export_readiness(ws, probe=bad_probe_val)
        assert bad_type.value.code == "invalid_arguments"

    def test_openh264_warns_on_1080p_and_blocks_on_4k(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        r1080 = check_video_export_readiness(
            ws, preset_id="youtube_1080p", probe=OPENH264_PROBE, disk_usage=_disk(10**11)
        )
        assert r1080.status == "warning"
        assert any("OpenH264" in w for w in r1080.warnings)

        r4k = check_video_export_readiness(
            ws, preset_id="youtube_4k", probe=OPENH264_PROBE, disk_usage=_disk(10**11)
        )
        assert r4k.status == "blocked"
        assert any("4K export requires a hardware" in b for b in r4k.blockers)

        rnone = check_video_export_readiness(ws, probe=NONE_PROBE, disk_usage=_disk(10**11))
        assert rnone.status == "blocked"
        assert len(rnone.blockers) == 1

    def test_master_audio_resolution_and_containment(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path, with_master_audio=False)
        res_missing = check_video_export_readiness(ws, probe=HW_PROBE, disk_usage=_disk(10**11))
        assert res_missing.status == "blocked"
        assert res_missing.master_audio_present is False

        alt = ws.path.parent / "export" / "alt_master.wav"
        alt.parent.mkdir(parents=True, exist_ok=True)
        alt.write_bytes(b"alt-wav")
        res_explicit_ok = check_video_export_readiness(
            ws, probe=HW_PROBE, disk_usage=_disk(10**11), master_audio_path=alt
        )
        assert res_explicit_ok.master_audio_present is True

        res_explicit_missing = check_video_export_readiness(
            ws, probe=HW_PROBE, disk_usage=_disk(10**11), master_audio_path="export/absent.wav"
        )
        assert res_explicit_missing.master_audio_present is False

        with pytest.raises(CodedValueError) as exc:
            check_video_export_readiness(ws, probe=HW_PROBE, master_audio_path="../secret.wav")
        assert exc.value.code == "invalid_path"

    def test_unsynced_active_cameras_missing_files_and_disk_thresholds(
        self, tmp_path: Path
    ) -> None:
        ws = _make_workspace(tmp_path, synced=False, confirmed=False)
        res = check_video_export_readiness(ws, probe=HW_PROBE, disk_usage=_disk(10**11))
        assert res.unsynced_cameras == 2
        assert res.status == "blocked"
        names = " and ".join(camera.label for camera in ws.project.timeline.cameras)
        assert res.episode_blockers == (f"First sync {names} in Cameras.",)
        # Without a sync there is no picture either, and once is enough to say so.
        assert not any("black" in warning for warning in res.warnings)

        # Confirmed low-confidence or manual sync counts as synced via CameraSync.usable.
        ws_conf = _make_workspace(tmp_path / "c", synced=False, confirmed=True)
        assert (
            check_video_export_readiness(ws_conf, probe=HW_PROBE, disk_usage=_disk(10**11)).status
            == "ready"
        )
        ws_man = _make_workspace(tmp_path / "man", synced=False, confirmed=False)
        for cam in ws_man.project.timeline.cameras:
            cam.media[0].sync[0].method = "manual"
        assert (
            check_video_export_readiness(
                ws_man, probe=HW_PROBE, disk_usage=_disk(10**11)
            ).unsynced_cameras
            == 0
        )

        # Inactive unsynced camera is ignored when program.shots only uses cam1.
        ws_inact = _make_workspace(tmp_path / "i", synced=True)
        ws_inact.project.timeline.program.shots = [Shot(id="s1", start=0.0, end=10.0, cam="cam1")]
        ws_inact.project.timeline.cameras[1].media[0].sync[0].confidence = 0.0
        assert (
            check_video_export_readiness(
                ws_inact, probe=HW_PROBE, disk_usage=_disk(10**11)
            ).unsynced_cameras
            == 0
        )

        # No shots => the first camera is the show; missing/escaping files that the show needs are counted.
        ws_miss = _make_workspace(tmp_path / "m", with_shots=False)
        ws_miss.project.timeline.cameras.append(
            Camera(id="cam_empty", label="Empty", follows_track_id="t_host", media=[])
        )
        (ws_miss.path.parent / "raw" / "video" / "cam1.mp4").unlink()
        src2 = ws_miss.project.source_by_id("src_cam2")
        assert src2 is not None
        src2.path = "../outside.mp4"
        ws_miss.project.timeline.cameras[0].media.append(
            CameraMedia(id="m_dup", source_id="src_cam1")
        )
        ws_miss.project.timeline.cameras[0].media.append(
            CameraMedia(id="m_absent", source_id="missing_src")
        )
        r_miss = check_video_export_readiness(ws_miss, probe=HW_PROBE, disk_usage=_disk(10**11))
        # m_dup and m_absent of cam1 have no sync, but its first file has all of the picture.
        assert r_miss.unsynced_cameras == 0
        # The show has its picture from cam1, so only that file has to be there.
        assert r_miss.missing_media_count == 1
        ws_miss.project.timeline.program.shots = [
            Shot(id="s1", start=0.0, end=65.0, cam="cam1"),
            Shot(id="s2", start=65.0, end=135.0, cam="cam2", also=["cam_empty"]),
        ]
        r_both = check_video_export_readiness(ws_miss, probe=HW_PROBE, disk_usage=_disk(10**11))
        assert r_both.missing_media_count == 2  # src_cam1 is gone, src_cam2 escapes the project
        assert r_both.episode_blockers[0].startswith("Files of ")
        assert r_both.episode_blockers[1].startswith("Empty has no video.")
        assert set(r_both.episode_blockers) <= set(r_both.blockers)

        # Disk warning (between 1.0x and 1.2x) and disk blocker (< 1.0x).
        ws_disk = _make_workspace(tmp_path / "d")
        wanted = check_video_export_readiness(
            ws_disk, probe=HW_PROBE, disk_usage=_disk(10**11)
        ).required_disk_bytes
        r_warn = check_video_export_readiness(
            ws_disk, probe=HW_PROBE, disk_usage=_disk(wanted - 10)
        )
        assert r_warn.status == "warning"
        assert r_warn.warnings[0].startswith("Little free disk space: this may need ")
        r_block = check_video_export_readiness(ws_disk, probe=HW_PROBE, disk_usage=_disk(100))
        assert r_block.status == "blocked"

    def test_duration_fallbacks_and_unknown_preset(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path, duration_sec=None, with_shots=True)
        assert (
            check_video_export_readiness(ws, probe=HW_PROBE, disk_usage=_disk(10**11)).duration_sec
            == 135.0
        )

        ws.project.timeline.program.shots = []
        ws.project.timeline.clips = [
            Clip(id="c1", track_id="t_host", source_start=0.0, source_end=42.0, timeline_start=0.0)
        ]
        assert (
            check_video_export_readiness(ws, probe=HW_PROBE, disk_usage=_disk(10**11)).duration_sec
            == 42.0
        )

        ws.project.timeline.clips = []
        assert (
            check_video_export_readiness(ws, probe=HW_PROBE, disk_usage=_disk(10**11)).duration_sec
            == 135.0
        )

        ws.project.sources = []
        ws.project.timeline.tracks = []
        r_zero = check_video_export_readiness(ws, probe=HW_PROBE, disk_usage=_disk(10**11))
        assert r_zero.duration_sec == 0.0
        assert r_zero.estimated_output_bytes == 0

        with pytest.raises(CodedValueError) as bad_preset:
            check_video_export_readiness(ws, preset_id="bogus", probe=HW_PROBE)
        assert bad_preset.value.code == "unknown_export_preset"

        bad_preset_val: Any = 42
        with pytest.raises(CodedValueError) as non_str_preset:
            check_video_export_readiness(ws, preset_id=bad_preset_val, probe=HW_PROBE)
        assert non_str_preset.value.code == "unknown_export_preset"


class TestExportVideoHandoff:
    def test_export_otio_and_fcpxml_with_shots_chapters_and_audio(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        ws.project.timeline.cameras[0].media[0].sync[0].offset_sec = 2.0
        otio_res = export_video_handoff(ws, fmt="otio")
        assert isinstance(otio_res, VideoHandoffExportResult)
        assert otio_res.format == "otio"
        assert otio_res.output_relpath == "export/handoff.otio"
        assert otio_res.video_clip_count == 2
        assert otio_res.audio_clip_count == 1
        assert otio_res.marker_count == 2
        raw_otio = Path(otio_res.output_path).read_bytes()
        assert otio_res.bytes_written == len(raw_otio)
        assert otio_res.handoff_digest == hashlib.sha256(raw_otio).hexdigest()
        doc = json.loads(raw_otio.decode("utf-8"))
        assert doc["OTIO_SCHEMA"] == "Timeline.1"
        assert otio_res.to_dict()["format"] == "otio"

        fcpxml_res = export_video_handoff(
            ws,
            fmt="fcpxml",
            output_path=ws.path.parent / "export" / "nested" / "cut.fcpxml",
        )
        assert fcpxml_res.format == "fcpxml"
        assert fcpxml_res.output_relpath == "export/nested/cut.fcpxml"
        xml_text = Path(fcpxml_res.output_path).read_text(encoding="utf-8")
        assert "<!DOCTYPE fcpxml>" in xml_text
        root = ET.fromstring(xml_text.split("<!DOCTYPE fcpxml>\n", 1)[1])
        assert root.attrib["version"] == "1.11"
        assert fcpxml_res.handoff_digest == hashlib.sha256(xml_text.encode("utf-8")).hexdigest()

    def test_fallback_to_first_camera_when_no_shots_and_optional_master_audio(
        self, tmp_path: Path
    ) -> None:
        ws = _make_workspace(
            tmp_path, with_shots=False, with_master_audio=False, with_chapters=False
        )
        # Also test geometry fallback when source.video is None, and blank title chapter.
        s1 = ws.project.source_by_id("src_cam1")
        s2 = ws.project.source_by_id("src_cam2")
        assert s1 is not None and s2 is not None
        s1.video = None
        s2.video = None
        ws.project.editorial.chapters = [ChapterMarker(time=5.0, title="   ")]
        res = export_video_handoff(ws, fmt="otio", output_path="single.otio")
        assert res.video_clip_count == 1
        assert res.audio_clip_count == 0
        assert res.marker_count == 1

        # Explicit master_audio_path and master_audio ID collision.
        alt = ws.path.parent / "export" / "mix.wav"
        alt.write_bytes(b"mix")
        s1.id = "master_audio"
        ws.project.timeline.cameras[0].media[0].source_id = "master_audio"
        res_explicit = export_video_handoff(
            ws, fmt="otio", output_path="with_audio.otio", master_audio_path=alt.as_uri()
        )
        assert res_explicit.audio_clip_count == 1

    @pytest.mark.parametrize(
        "bad_uri",
        [
            "file:foo.mov",
            "FILE:foo.mov",
            "file:/foo.mov",
            "file://remote/foo.mov",
            "file:///tmp/foo.mov?q=1",
            "file:///tmp/foo.mov#frag",
            "http://example.com/foo.mov",
            "raw/\x00cam.mov",
            "   ",
        ],
    )
    def test_rejects_opaque_file_uris_and_bad_schemes(self, tmp_path: Path, bad_uri: str) -> None:
        ws = _make_workspace(tmp_path)
        src_cam1 = ws.project.source_by_id("src_cam1")
        assert src_cam1 is not None
        src_cam1.path = bad_uri
        with pytest.raises(CodedValueError) as exc:
            export_video_handoff(ws)
        assert exc.value.code == "invalid_path"

        ws2 = _make_workspace(tmp_path / "m")
        with pytest.raises(CodedValueError) as exc2:
            export_video_handoff(ws2, master_audio_path=bad_uri)
        assert exc2.value.code == "invalid_path"

    def test_rejects_escapes_symlinks_and_invalid_inputs(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        outside = tmp_path / "outside.otio"
        outside.write_text("do-not-overwrite", encoding="utf-8")

        bad_outputs: tuple[Any, ...] = (
            "../escape.otio",
            outside,
            ".",
            ws.path.parent / "export",
            123,
        )
        for bad_out in bad_outputs:
            with pytest.raises(CodedValueError) as exc:
                export_video_handoff(ws, output_path=bad_out)
            assert exc.value.code == "invalid_path"

        # Symlink inside export pointing outside AND internal symlink inside export.
        real_in_export = ws.path.parent / "export" / "real.otio"
        real_in_export.write_text("ok", encoding="utf-8")
        internal_link = ws.path.parent / "export" / "internal_link.otio"
        internal_link.symlink_to(real_in_export)
        with pytest.raises(CodedValueError) as exc_int:
            export_video_handoff(ws, output_path="internal_link.otio")
        assert exc_int.value.code == "invalid_path"

        # External symlink pointing INTO export (resolved inside, raw outside).
        ext_link = tmp_path / "ext_into_export.otio"
        ext_link.symlink_to(real_in_export)
        with pytest.raises(CodedValueError) as exc_ext:
            export_video_handoff(ws, output_path=ext_link)
        assert exc_ext.value.code == "invalid_path"

        # Symlinked camera source rejected.
        cam_link = ws.path.parent / "raw" / "video" / "cam_link.mp4"
        cam_link.symlink_to(ws.path.parent / "raw" / "video" / "cam1.mp4")
        src_cam1 = ws.project.source_by_id("src_cam1")
        assert src_cam1 is not None
        src_cam1.path = "raw/video/cam_link.mp4"
        with pytest.raises(CodedValueError) as exc_cam:
            export_video_handoff(ws)
        assert exc_cam.value.code == "invalid_path"
        src_cam1.path = "raw/video/cam1.mp4"

        # Symlinked export directory rejected.
        ws_sym = _make_workspace(tmp_path / "sym", with_master_audio=False)
        (ws_sym.path.parent / "export").rmdir()
        target_dir = tmp_path / "sym_target"
        target_dir.mkdir()
        (ws_sym.path.parent / "export").symlink_to(target_dir)
        with pytest.raises(CodedValueError) as exc_dir:
            export_video_handoff(ws_sym)
        assert exc_dir.value.code == "invalid_path"

        # Invalid format, unknown camera, missing media/source, zero duration.
        with pytest.raises(CodedValueError) as bad_fmt:
            export_video_handoff(ws, fmt="edl")
        assert bad_fmt.value.code == "invalid_arguments"

        ws_bad = _make_workspace(tmp_path / "bad")
        ws_bad.project.timeline.program.shots = [Shot(id="s_x", start=0.0, end=5.0, cam="ghost")]
        with pytest.raises(CodedValueError):
            export_video_handoff(ws_bad)

        ws_bad.project.timeline.program.shots = []
        ws_bad.project.timeline.cameras[0].media = []
        with pytest.raises(CodedValueError):
            export_video_handoff(ws_bad)

        ws_bad2 = _make_workspace(tmp_path / "bad2", with_shots=False)
        ws_bad2.project.sources = []
        with pytest.raises(CodedValueError):
            export_video_handoff(ws_bad2)

        ws_zero = _make_workspace(tmp_path / "zero", duration_sec=None, with_shots=False)
        ws_zero.project.sources = []
        ws_zero.project.timeline.tracks = []
        with pytest.raises(CodedValueError):
            export_video_handoff(ws_zero)

        # Missing camera source file and stale/absent master audio files fail closed.
        ws_abs = _make_workspace(tmp_path / "absent")
        (ws_abs.path.parent / "raw" / "video" / "cam1.mp4").unlink()
        with pytest.raises(CodedValueError) as exc_abs_cam:
            export_video_handoff(ws_abs)
        assert exc_abs_cam.value.code == "missing_media"

        ws_abs_aud = _make_workspace(tmp_path / "absent_aud", with_master_audio=False)
        with pytest.raises(CodedValueError) as exc_abs_master:
            export_video_handoff(ws_abs_aud, master_audio_path="export/missing_master.wav")
        assert exc_abs_master.value.code == "missing_media"

    def test_handoff_gives_a_six_camera_grid_a_track_per_camera(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path / "ep_grid6", duration_sec=30.0, with_shots=False)
        extra = [f"cam{n}" for n in range(3, 7)]
        for cam_id in extra:
            (ws.path.parent / "raw" / "video" / f"{cam_id}.mp4").write_bytes(b"video-bytes")
            ws.project.sources.append(
                SourceRecording(
                    id=f"src_{cam_id}",
                    path=f"raw/video/{cam_id}.mp4",
                    label=cam_id,
                    duration_sec=30.0,
                    video=VideoStreamInfo(
                        codec="h264", width=1920, height=1080, fps_num=30, duration_sec=30.0
                    ),
                )
            )
            ws.project.timeline.cameras.append(
                Camera(
                    id=cam_id,
                    label=cam_id,
                    follows_track_id="t_host",
                    media=[CameraMedia(id=f"{cam_id}_m1", source_id=f"src_{cam_id}")],
                )
            )
        ws.project.timeline.program.shots = [
            Shot(id="s1", start=0.0, end=30.0, cam="cam1", also=["cam2", *extra])
        ]

        res = export_video_handoff(ws, fmt="otio", output_path="grid6.otio")
        tracks = json.loads(Path(res.output_path).read_text(encoding="utf-8"))["tracks"]
        video = [t for t in tracks["children"] if t["kind"] == "Video"]
        assert [t["name"] for t in video] == [f"V{n}" for n in range(1, 7)]
        firsts = [t["children"][0]["metadata"]["sharecut"] for t in video]
        assert {m["layout"] for m in firsts} == {"grid_6up"}
        assert [m["camera_id"] for m in firsts] == ["cam1", "cam2", *extra]

    def test_handoff_preserves_multicam_overlays_framing_and_containment(
        self, tmp_path: Path
    ) -> None:
        ws = _make_workspace(tmp_path / "ep_full", duration_sec=30.0, with_shots=False)
        ws_root = ws.path.parent
        cam3_file = ws_root / "raw" / "video" / "cam3.mp4"
        cam3_file.write_bytes(b"cam3-video-bytes")
        broll_file = ws_root / "raw" / "video" / "broll.mp4"
        broll_file.write_bytes(b"broll-video-bytes")
        still_file = ws_root / "raw" / "badge.png"
        still_file.write_bytes(b"fake-png-bytes")

        ws.project.sources.extend(
            [
                SourceRecording(
                    id="src_cam3",
                    path="raw/video/cam3.mp4",
                    label="Wide Cam 3",
                    duration_sec=30.0,
                    video=VideoStreamInfo(
                        codec="h264",
                        width=1920,
                        height=1080,
                        fps_num=30,
                        fps_den=1,
                        duration_sec=30.0,
                    ),
                ),
                SourceRecording(
                    id="src_broll",
                    path="raw/video/broll.mp4",
                    label="B-Roll Clip",
                    duration_sec=12.0,
                    video=VideoStreamInfo(
                        codec="h264",
                        width=1920,
                        height=1080,
                        fps_num=30,
                        fps_den=1,
                        duration_sec=12.0,
                    ),
                ),
                SourceRecording(
                    id="src_still",
                    path="raw/badge.png",
                    label="Badge Still",
                    duration_sec=0.0,
                ),
            ]
        )
        ws.project.timeline.cameras[1].framing = {
            "16:9": FrameBox(aspect="16:9", cx=0.7, cy=0.5, zoom=1.3)
        }
        ws.project.timeline.cameras.append(
            Camera(
                id="cam3",
                label="Wide",
                follows_track_id="t_host",
                media=[CameraMedia(id="cam3_m1", source_id="src_cam3")],
            )
        )
        ws.project.timeline.program.shots = [
            Shot(
                id="s1",
                start=0.0,
                end=20.0,
                cam="cam1",
                also=["cam_ghost", "cam2", "cam3"],
                framing={"16:9": FrameBox(aspect="16:9", cx=0.35, cy=0.5, zoom=1.4)},
            ),
            Shot(id="s2", start=20.0, end=30.0, cam="cam2"),
        ]
        ws.project.timeline.program.overlays = [
            Overlay(
                id="ov_broll",
                kind="broll",
                start=2.0,
                end=8.0,
                ref="src_broll",
                z=1,
                framing={"16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.4, zoom=1.1)},
            ),
            Overlay(id="ov_still", kind="still", start=4.0, end=7.0, ref="src_still", z=2),
            Overlay(id="ov_lt", kind="lower_third", start=5.0, end=10.0, ref="t_host", z=5),
        ]

        otio_res = export_video_handoff(ws, fmt="otio", output_path="multicam.otio")
        otio = json.loads(Path(otio_res.output_path).read_text(encoding="utf-8"))
        tracks = otio["tracks"]["children"]
        assert [(t["name"], t["kind"]) for t in tracks] == [
            ("V1", "Video"),
            ("V2", "Video"),
            ("V3", "Video"),
            ("Overlay 1", "Video"),
            ("Overlay 2", "Video"),
            ("A1", "Audio"),
        ]
        v1_s1 = tracks[0]["children"][0]
        assert v1_s1["metadata"]["sharecut"]["layout"] == "grid_3up"
        assert v1_s1["metadata"]["sharecut"]["framing_zoom"] == 1.4
        v2_cam2 = tracks[1]["children"][0]
        assert v2_cam2["metadata"]["sharecut"]["camera_id"] == "cam2"
        assert v2_cam2["metadata"]["sharecut"]["framing_cx"] == 0.7
        ov1_clips = [c for c in tracks[3]["children"] if c["OTIO_SCHEMA"] == "Clip.1"]
        ov2_clips = [c for c in tracks[4]["children"] if c["OTIO_SCHEMA"] == "Clip.1"]
        assert (
            len(ov1_clips) == 1 and ov1_clips[0]["metadata"]["sharecut"]["overlay_kind"] == "broll"
        )
        assert (
            len(ov2_clips) == 1 and ov2_clips[0]["metadata"]["sharecut"]["overlay_kind"] == "still"
        )
        lt_markers = [m for m in tracks[0]["markers"] if m["name"].startswith("Lower Third:")]
        assert len(lt_markers) == 1
        assert lt_markers[0]["name"] == "Lower Third: Host"
        assert lt_markers[0]["marked_range"]["duration"]["value"] == 150.0
        assert lt_markers[0]["metadata"]["sharecut"]["speaker"] == "Host"

        fcp_res = export_video_handoff(ws, fmt="fcpxml", output_path="multicam.fcpxml")
        xml_str = Path(fcp_res.output_path).read_text(encoding="utf-8")
        root = ET.fromstring(xml_str.split("<!DOCTYPE fcpxml>\n", 1)[1])
        asset_ids = {el.attrib["id"] for el in root.findall("./resources/asset")}
        all_clips = root.findall(".//asset-clip")
        assert all_clips and all(el.attrib["ref"] in asset_ids for el in all_clips)
        for lane in ("-1", "1", "2", "3", "4"):
            assert root.find(f".//asset-clip[@lane='{lane}']") is not None
        assert root.find(".//md[@key='sharecut.framing_zoom'][@value='1.4']") is not None
        assert root.find(".//md[@key='sharecut.overlay_kind'][@value='still']") is not None
        lt_xml = root.find(".//marker[@value='Lower Third: Host']")
        assert lt_xml is not None and lt_xml.attrib["duration"] == "5s"

        # An overlay whose file is gone is named, as in the export, instead of left out.
        broll_file.unlink()
        with pytest.raises(CodedValueError, match="ov_broll") as gone:
            export_video_handoff(ws, fmt="otio", output_path="gone.otio")
        assert gone.value.code == "missing_media"
        broll_file.write_bytes(b"broll-video-bytes")

        # Path-traversal overlay source is rejected instead of skipped silently.
        ws.project.sources.append(SourceRecording(id="src_evil", path="../secret.png"))
        ws.project.timeline.program.overlays.append(
            Overlay(id="ov_evil", kind="still", start=0.0, end=2.0, ref="src_evil", z=9)
        )
        with pytest.raises(CodedValueError) as bad_ov:
            export_video_handoff(ws, fmt="otio", output_path="evil.otio")
        assert bad_ov.value.code == "invalid_path"

        # Sub-frame back-to-back overlays [1.02, 2.04] + [2.04, 5.0] and end-clamped overlays/markers
        # at non-frame-aligned episode duration (20.04s) quantize onto exact frame grid without overlap/overrun.
        ws_frac = _make_workspace(tmp_path / "ep_frac", duration_sec=20.04, with_shots=False)
        frac_root = ws_frac.path.parent
        (frac_root / "raw" / "still_a.png").write_bytes(b"png-a")
        ws_frac.project.sources.append(
            SourceRecording(id="src_still_a", path="raw/still_a.png", duration_sec=0.0)
        )
        ws_frac.project.timeline.program.shots = [Shot(id="sf1", start=0.0, end=20.04, cam="cam1")]
        ws_frac.project.timeline.program.overlays = [
            Overlay(id="ov_f1", kind="still", start=1.02, end=2.04, ref="src_still_a", z=1),
            Overlay(id="ov_f2", kind="still", start=2.04, end=5.0, ref="src_still_a", z=1),
            Overlay(id="ov_f3", kind="still", start=19.02, end=25.0, ref="src_still_a", z=1),
            Overlay(id="ov_lt_end", kind="lower_third", start=19.02, end=25.0, ref="t_host", z=2),
        ]
        frac_otio_res = export_video_handoff(ws_frac, fmt="otio", output_path="frac.otio")
        frac_otio = json.loads(Path(frac_otio_res.output_path).read_text(encoding="utf-8"))
        frac_tracks = frac_otio["tracks"]["children"]
        assert [(t["name"], t["kind"]) for t in frac_tracks] == [
            ("V1", "Video"),
            ("Overlay 1", "Video"),
            ("A1", "Audio"),
        ]
        assert [c.get("metadata", {}).get("clip_id") for c in frac_tracks[1]["children"]] == [
            None,
            "ov_ov_f1",
            "ov_ov_f2",
            None,
            "ov_ov_f3",
        ]
        frac_fcpxml = export_video_handoff(ws_frac, fmt="fcpxml", output_path="frac.fcpxml")
        assert (
            ET.fromstring(
                Path(frac_fcpxml.output_path)
                .read_text(encoding="utf-8")
                .split("<!DOCTYPE fcpxml>\n", 1)[1]
            )
            is not None
        )


class TestPlanProjectVideoExport:
    def test_60s_chunks_incremental_cache_overlays_captions_and_hevc(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path, with_overlays=True, captions_enabled=True)
        ws.project.timeline.program.outputs = [
            ProgramOutput(id="out0", aspect="1:1", preset="social_square", fps_num=24, fps_den=1),
            ProgramOutput(id="out1", aspect="16:9", preset="youtube_1080p", fps_num=30, fps_den=1),
        ]
        # Add a gap between shots so chunk 1 exercises the fallback span too.
        ws.project.timeline.program.shots = [
            Shot(id="s1", start=0.0, end=50.0, cam="cam1"),
            Shot(id="s2", start=125.0, end=135.0, cam="cam2", also=["cam1"]),
        ]
        plan1 = plan_project_video_export(ws, preset_id="youtube_1080p", probe=HW_PROBE)
        assert isinstance(plan1, ProjectChunkExportPlanResult)
        assert plan1.total_chunks == 3
        assert plan1.cached_chunks == 0
        assert plan1.chunks_to_render == 3
        assert plan1.chunks[0].start_sec == 0.0 and plan1.chunks[0].end_sec == 60.0
        assert plan1.chunks[1].start_sec == 60.0 and plan1.chunks[1].end_sec == 120.0
        assert plan1.chunks[2].start_sec == 120.0 and plan1.chunks[2].end_sec == 135.0
        assert plan1.chunks[0].overlays and plan1.chunks[1].overlays
        assert plan1.chunks[2].overlays == ()
        assert plan1.active_encoder.encoder_name == "h264_videotoolbox"
        assert len(plan1.encoder_ladder) == 2
        assert plan1.to_dict()["total_chunks"] == 3

        # Pass chunk 0 hash as a set and verify incremental cache hit.
        h0 = plan1.render_plan.entries[0].chunk_hash
        plan_cached_set = plan_project_video_export(
            ws, preset_id="youtube_1080p", probe=HW_PROBE, cached_chunk_hashes={h0}
        )
        assert plan_cached_set.cached_chunks == 1
        assert plan_cached_set.chunks_to_render == 2

        # Pass mapping of all hashes -> 0 chunks to render.
        all_map = {e.chunk_hash: e.artifact_relpath for e in plan1.render_plan.entries}
        plan_cached_map = plan_project_video_export(
            ws, preset_id="youtube_1080p", probe=HW_PROBE, cached_chunk_hashes=all_map
        )
        assert plan_cached_map.cached_chunks == 3
        assert plan_cached_map.chunks_to_render == 0

        # Mutate transcript word in chunk 1 -> only chunk 1 invalidates!
        ws.project.transcript_data.per_track[0].words[1].text = "universe"
        plan_after_edit = plan_project_video_export(
            ws, preset_id="youtube_1080p", probe=HW_PROBE, cached_chunk_hashes=all_map
        )
        assert plan_after_edit.cached_chunks == 2
        assert [e.index for e in plan_after_edit.render_plan.chunks_to_render] == [1]

        # allow_hevc_hardware=True puts hevc_videotoolbox at the top of the ladder.
        plan_hevc = plan_project_video_export(
            ws, preset_id="youtube_1080p", probe=HW_PROBE, allow_hevc_hardware=True
        )
        assert plan_hevc.active_encoder.codec == "hevc"
        assert plan_hevc.active_encoder.encoder_name == "hevc_videotoolbox"

    def test_no_encoder_and_validation_errors(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        with pytest.raises(CodedValueError) as exc_none:
            plan_project_video_export(ws, probe=NONE_PROBE)
        assert exc_none.value.code == "no_encoder"

        with pytest.raises(CodedValueError) as exc_4k_sw:
            plan_project_video_export(ws, preset_id="youtube_4k", probe=OPENH264_PROBE)
        assert exc_4k_sw.value.code == "no_encoder"

        with pytest.raises(CodedValueError):
            plan_project_video_export(ws, probe=HW_PROBE, allow_hevc_hardware=cast(Any, "yes"))

        with pytest.raises(CodedValueError):
            plan_project_video_export(ws, probe=HW_PROBE, cached_chunk_hashes="not-a-seq")

        with pytest.raises(CodedValueError):
            plan_project_video_export(ws, probe=HW_PROBE, cached_chunk_hashes=cast(Any, [123]))

        ws.project.timeline.program.shots = [Shot(id="bad", start=0.0, end=10.0, cam="ghost")]
        with pytest.raises(CodedValueError):
            plan_project_video_export(ws, probe=HW_PROBE)

        ws_zero = _make_workspace(tmp_path / "z", duration_sec=None, with_shots=False)
        ws_zero.project.sources = []
        ws_zero.project.timeline.tracks = []
        with pytest.raises(CodedValueError):
            plan_project_video_export(ws_zero, probe=HW_PROBE)


class TestPlanProjectSocialClip:
    @pytest.mark.parametrize(
        "preset_id",
        ["social_vertical", "social_square", "social_portrait", "youtube_1080p", "youtube_4k"],
    )
    def test_plans_all_valid_presets_and_atomic_sidecar(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        preset_id: PresetId,
    ) -> None:
        monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda: HW_PROBE)
        ws = _make_workspace(
            tmp_path / preset_id, captions_enabled=(preset_id == "social_vertical")
        )
        res = plan_project_social_clip(
            ws,
            clip_id="hook_01",
            start_sec=10.0,
            end_sec=40.0,
            preset_id=preset_id,
            write_sidecar=False,
        )
        assert isinstance(res, SocialVideoClipPlanResult)
        assert res.preset_id == preset_id
        assert res.duration_sec == 30.0
        assert res.video_relpath == "export/clips/hook_01.mp4"
        assert res.sidecar_relpath == "export/clips/hook_01.json"
        assert res.sidecar_written is False
        assert res.sidecar_path is None
        assert not (ws.path.parent / "export" / "clips" / "hook_01.json").exists()
        assert res.to_dict()["clip_id"] == "hook_01"

        res_written = plan_project_social_clip(
            ws,
            clip_id="hook_01",
            start_sec=10.0,
            end_sec=40.0,
            preset_id=preset_id,
            write_sidecar=True,
        )
        assert res_written.sidecar_written is True
        assert res_written.sidecar_path is not None
        sidecar_file = Path(res_written.sidecar_path)
        assert sidecar_file.is_file()
        loaded = json.loads(sidecar_file.read_text(encoding="utf-8"))
        assert loaded == res_written.plan.sidecar
        expected_audio_sha = hashlib.sha256(b"RIFF-fake-master-audio").hexdigest()
        assert loaded["master_audio_sha256"] == expected_audio_sha
        expected_cap = "burned_in" if preset_id == "social_vertical" else "none"
        assert loaded["captions_format"] == expected_cap

    def test_validation_symlinks_missing_audio_and_no_encoder(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda: HW_PROBE)
        ws = _make_workspace(tmp_path, with_master_audio=False)
        res = plan_project_social_clip(ws, clip_id="clipA", start_sec=0.0, end_sec=15.0)
        assert res.plan.sidecar["master_audio_sha256"] == hashlib.sha256(b"").hexdigest()

        bad_clip_ids: tuple[Any, ...] = ("", "../evil", "a/b", "bad clip", 123)
        for bad_clip_id in bad_clip_ids:
            with pytest.raises(CodedValueError):
                plan_project_social_clip(ws, clip_id=bad_clip_id, start_sec=0.0, end_sec=10.0)

        bad_windows: tuple[tuple[Any, Any], ...] = (
            (-1.0, 5.0),
            (10.0, 10.0),
            (20.0, 10.0),
            (0.0, 200.0),
            (math.nan, 5.0),
            (0.0, math.inf),
            (True, 5.0),
            (0.0, False),
            ("0", 5.0),
        )
        for start, end in bad_windows:
            with pytest.raises(CodedValueError):
                plan_project_social_clip(ws, clip_id="ok1", start_sec=start, end_sec=end)

        with pytest.raises(CodedValueError) as bad_preset:
            plan_project_social_clip(
                ws, clip_id="ok1", start_sec=0.0, end_sec=10.0, preset_id="nope"
            )
        assert bad_preset.value.code == "unknown_export_preset"

        with pytest.raises(CodedValueError):
            plan_project_social_clip(
                ws, clip_id="ok1", start_sec=0.0, end_sec=10.0, write_sidecar=cast(Any, "yes")
            )

        # Symlinked export/clips/ directory is refused before writing.
        clips_dir = ws.path.parent / "export" / "clips"
        outside_dir = tmp_path / "outside_clips"
        outside_dir.mkdir()
        clips_dir.symlink_to(outside_dir)
        with pytest.raises(CodedValueError) as sym_dir:
            plan_project_social_clip(
                ws, clip_id="ok1", start_sec=0.0, end_sec=10.0, write_sidecar=True
            )
        assert sym_dir.value.code == "invalid_path"
        assert not (outside_dir / "ok1.json").exists()
        clips_dir.unlink()

        # Symlinked sidecar target file is refused without overwriting target.
        clips_dir.mkdir(parents=True)
        outside_file = tmp_path / "victim.json"
        outside_file.write_text("safe", encoding="utf-8")
        (clips_dir / "ok1.json").symlink_to(outside_file)
        with pytest.raises(CodedValueError) as sym_file:
            plan_project_social_clip(
                ws, clip_id="ok1", start_sec=0.0, end_sec=10.0, write_sidecar=True
            )
        assert sym_file.value.code == "invalid_path"
        assert outside_file.read_text(encoding="utf-8") == "safe"

        # No encoder raises CodedValueError(code="no_encoder").
        monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda: NONE_PROBE)
        with pytest.raises(CodedValueError) as exc_none:
            plan_project_social_clip(ws, clip_id="ok1", start_sec=0.0, end_sec=10.0)
        assert exc_none.value.code == "no_encoder"

    def test_probe_allow_hevc_and_custom_master_audio_parity(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _fail_probe(*_a: object) -> VideoEncoderProbe:
            raise AssertionError("probe_video_encoder_tier must not be called when probe is passed")

        monkeypatch.setattr(ve, "probe_video_encoder_tier", _fail_probe)
        ws = _make_workspace(tmp_path / "ep_parity")
        custom_audio = ws.path.parent / "export" / "custom_clip_master.wav"
        custom_bytes = b"RIFF-custom-clip-master-wav"
        custom_audio.write_bytes(custom_bytes)

        h264_plan = plan_project_social_clip(
            ws,
            clip_id="clip_h264",
            start_sec=0.0,
            end_sec=15.0,
            probe=HW_PROBE,
            allow_hevc_hardware=False,
            master_audio_path="export/custom_clip_master.wav",
            write_sidecar=True,
        )
        assert h264_plan.plan.sidecar["encoder"]["encoder_name"] == "h264_videotoolbox"
        assert (
            h264_plan.plan.sidecar["master_audio_sha256"]
            == hashlib.sha256(custom_bytes).hexdigest()
        )

        hevc_plan = plan_project_social_clip(
            ws,
            clip_id="clip_hevc",
            start_sec=0.0,
            end_sec=15.0,
            probe=HW_PROBE,
            allow_hevc_hardware=True,
            master_audio_path=custom_audio,
            write_sidecar=True,
        )
        assert hevc_plan.plan.sidecar["encoder"]["encoder_name"] == "hevc_videotoolbox"
        assert (
            hevc_plan.plan.sidecar["master_audio_sha256"]
            == hashlib.sha256(custom_bytes).hexdigest()
        )

        with pytest.raises(CodedValueError):
            plan_project_social_clip(
                ws, clip_id="bad_probe", start_sec=0.0, end_sec=10.0, probe=cast(Any, "bad")
            )
        with pytest.raises(CodedValueError):
            plan_project_social_clip(
                ws,
                clip_id="bad_hevc",
                start_sec=0.0,
                end_sec=10.0,
                probe=HW_PROBE,
                allow_hevc_hardware=cast(Any, "yes"),
            )
        with pytest.raises(CodedValueError) as bad_audio:
            plan_project_social_clip(
                ws,
                clip_id="bad_audio",
                start_sec=0.0,
                end_sec=10.0,
                probe=HW_PROBE,
                master_audio_path="../outside.wav",
            )
        assert bad_audio.value.code == "invalid_path"


def test_plan_subplan_hash_tracks_shot_also_normalization_and_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda: HW_PROBE)
    ws = _make_workspace(tmp_path / "ep_also", duration_sec=20.0, with_shots=False)
    for idx in range(3, 12):
        cam_id = f"cam{idx}"
        src_id = f"src_{cam_id}"
        ws.project.sources.append(
            SourceRecording(
                id=src_id,
                path=f"raw/video/{cam_id}.mp4",
                duration_sec=20.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=20.0
                ),
            )
        )
        track_id = ws.project.timeline.cameras[0].follows_track_id
        ws.project.timeline.cameras.append(
            Camera(
                id=cam_id,
                label=cam_id,
                follows_track_id=track_id,
                media=[CameraMedia(id=f"cm_{idx}", source_id=src_id)],
            )
        )

    def _plan_with(also: list[str]) -> tuple[str, str, str]:
        ws.project.timeline.program.shots = [
            Shot(id="s1", start=0.0, end=20.0, cam="cam1", also=also)
        ]
        proj_plan = plan_project_video_export(ws, probe=HW_PROBE)
        clip_plan = plan_project_social_clip(ws, clip_id="c1", start_sec=0.0, end_sec=15.0)
        return (
            proj_plan.chunks[0].shot_spans[0].layout,
            proj_plan.render_plan.entries[0].chunk_hash,
            str(clip_plan.plan.sidecar["subplan_hash"]),
        )

    lay_single, h_single, c_single = _plan_with([])
    assert lay_single == "single"
    assert _plan_with(["", "   ", "cam1"]) == ("single", h_single, c_single)

    lay_b, h_b, c_b = _plan_with(["cam2"])
    lay_c, h_c, c_c = _plan_with(["cam3"])
    assert lay_b == "split:cam2"
    assert lay_c == "split:cam3"
    assert len({h_single, h_b, h_c}) == 3
    assert len({c_single, c_b, c_c}) == 3

    lay_bc, h_bc, _ = _plan_with(["cam2", "cam3"])
    lay_cb, h_cb, _ = _plan_with(["cam3", "cam2"])
    assert (lay_bc, lay_cb) == ("split:cam2,cam3", "split:cam3,cam2")
    assert h_bc != h_cb

    nine = [f"cam{n}" for n in range(2, 10)]
    lay_cap9, h_cap9, _ = _plan_with(nine)
    lay_cap11, h_cap11, _ = _plan_with(["cam2", *nine, "cam10", "cam11"])
    assert lay_cap9 == "split:" + ",".join(nine)
    assert (lay_cap11, h_cap11) == (lay_cap9, h_cap9)


def test_plan_subplan_hash_tracks_co_camera_framing_and_single_invariance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda: HW_PROBE)
    ws = _make_workspace(tmp_path / "ep_framing_also", duration_sec=20.0, with_shots=False)

    # Single-camera shot hash and crop_key stay invariant when cam2.framing mutates.
    ws.project.timeline.program.shots = [Shot(id="s1", start=0.0, end=20.0, cam="cam1")]
    base_single = plan_project_video_export(ws, probe=HW_PROBE)
    base_crop_key = base_single.chunks[0].shot_spans[0].crop_key
    ws.project.timeline.cameras[1].framing = {
        "16:9": FrameBox(aspect="16:9", cx=0.2, cy=0.5, zoom=2.0)
    }
    after_single = plan_project_video_export(ws, probe=HW_PROBE)
    assert after_single.chunks[0].shot_spans[0].crop_key == base_crop_key
    assert after_single.render_plan.entries[0].chunk_hash == (
        base_single.render_plan.entries[0].chunk_hash
    )

    # Multi-camera shot folds cam2.framing cleanly and invalidates subplan_hash.
    ws.project.timeline.program.shots = [
        Shot(id="s1", start=0.0, end=20.0, cam="cam1", also=["cam2"])
    ]
    split_left = plan_project_video_export(ws, probe=HW_PROBE)
    ws.project.timeline.cameras[1].framing = {
        "16:9": FrameBox(aspect="16:9", cx=0.8, cy=0.5, zoom=2.0)
    }
    split_right = plan_project_video_export(ws, probe=HW_PROBE)
    assert "cam2=16:9:0.2000:0.5000:2.0000" in split_left.chunks[0].shot_spans[0].crop_key
    assert "cam2=16:9:0.8000:0.5000:2.0000" in split_right.chunks[0].shot_spans[0].crop_key
    assert split_left.render_plan.entries[0].chunk_hash != (
        split_right.render_plan.entries[0].chunk_hash
    )

    # Unknown co-camera encodes slate without raising; social_portrait maps 9:16 framing cleanly.
    ws.project.timeline.program.shots = [
        Shot(
            id="s1",
            start=0.0,
            end=20.0,
            cam="cam1",
            also=["cam_ghost"],
            framing={"9:16": FrameBox(aspect="9:16", cx=0.3, cy=0.4, zoom=1.2)},
        )
    ]
    portrait = plan_project_video_export(ws, preset_id="social_portrait", probe=HW_PROBE)
    span_p = portrait.chunks[0].shot_spans[0]
    assert span_p.layout == "split:cam_ghost"
    assert span_p.crop_key == "9:16:0.3000:0.4000:1.2000;cam_ghost=slate"


def test_the_show_is_as_long_as_its_lanes_when_nothing_has_clips(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path, duration_sec=None, with_shots=False)
    project = ws.project
    assert project.timeline.clips == [] and project.timeline.program.shots == []
    for source in project.sources:
        if source.video is not None:
            source.duration_sec = 700.0
    assert _episode_duration_sec(project) == 135.0
